"""Center client: installer download gate, message center, prefill merge."""
from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from facet.gateway import center as center_mod
from facet.gateway import ed25519


def _seed_key(client: center_mod.CenterClient) -> bytes:
    key_seed = b"s" * 32
    client.save_settings({"public_key": base64.b64encode(
        ed25519.public_key(key_seed)).decode()})
    return key_seed


class InstallerDownloadTests(unittest.TestCase):
    def _client_with_update(self, tmp: Path) -> tuple[center_mod.CenterClient, bytes]:
        client = center_mod.CenterClient(tmp / "c.json", tmp / "c.state.json")
        key_seed = _seed_key(client)
        installer = {"url": "https://center.example/facet-setup.exe",
                     "sig_url": "https://center.example/facet-setup.exe.sig"}
        client._state["pending"] = [{
            "kind": "update", "id": "update:1", "unread": True,
            "payload": {"version": "1.1.0", "installer": installer}}]
        return client, key_seed

    def test_verified_signature_returns_url(self):
        with tempfile.TemporaryDirectory() as d:
            client, key_seed = self._client_with_update(Path(d))
            data = b"fake-installer-bytes"
            client._http_get_text = lambda url: base64.b64encode(
                ed25519.sign(key_seed, data)).decode()
            client._http_get_bytes = lambda url: data
            result = client.download_installer()
            self.assertEqual(result, {"url": "https://center.example/facet-setup.exe",
                                      "verified": True})

    def test_bad_signature_refuses_download(self):
        with tempfile.TemporaryDirectory() as d:
            client, key_seed = self._client_with_update(Path(d))
            data = b"fake-installer-bytes"
            client._http_get_text = lambda url: base64.b64encode(
                ed25519.sign(key_seed, b"tampered")).decode()
            client._http_get_bytes = lambda url: data
            with self.assertRaises(RuntimeError):
                client.download_installer()

    def test_missing_installer_payload_is_unverified(self):
        with tempfile.TemporaryDirectory() as d:
            client, _ = self._client_with_update(Path(d))
            client._state["pending"][0]["payload"] = {"version": "1.1.0"}
            self.assertEqual(client.download_installer(),
                             {"url": "", "verified": False})

    def test_no_update_pending_raises(self):
        with tempfile.TemporaryDirectory() as d:
            client, _ = self._client_with_update(Path(d))
            client._state["pending"] = []
            with self.assertRaises(RuntimeError):
                client.download_installer()


class MessageCenterTests(unittest.TestCase):
    def _client(self, tmp: Path, raw: dict | None = None):
        raw = raw or {}
        applied = []

        def apply_config(new_raw):
            applied.append(json.loads(json.dumps(new_raw)))

        client = center_mod.CenterClient(
            tmp / "c.json", tmp / "c.state.json",
            get_raw=lambda: raw, apply_config=apply_config)
        return client, raw, applied

    def test_mark_all_read_moves_unread_to_archive(self):
        with tempfile.TemporaryDirectory() as d:
            client, _, _ = self._client(Path(d))
            client._state["pending"] = [
                {"kind": "vendor_new", "id": "vendor_new:a", "unread": True,
                 "payload": {"provider": "acme"}},
                {"kind": "intel", "id": "intel:1", "unread": False}]
            moved = client.mark_all_read()
            self.assertEqual(moved, 1)
            self.assertEqual([i["id"] for i in client._state["pending"]],
                             ["intel:1"])
            self.assertEqual(client._state["archive"][0]["id"], "vendor_new:a")

    def test_dismiss_item_ignores_vendor_and_blocks_repush(self):
        with tempfile.TemporaryDirectory() as d:
            client, _, _ = self._client(Path(d))
            client._state["pending"] = [
                {"kind": "vendor_new", "id": "vendor_new:acme", "unread": True,
                 "payload": {"provider": "acme"}}]
            self.assertTrue(client.dismiss_item("vendor_new:acme"))
            self.assertEqual(client._state["pending"], [])
            self.assertIn("acme", client._state["dismissed_vendors"])

    def test_apply_vendor_new_appends_channel_without_api_key(self):
        with tempfile.TemporaryDirectory() as d:
            client, raw, applied = self._client(Path(d))
            client._cache["registry.json"] = {"payload": {"vendors": [{
                "id": "acme", "name": "Acme",
                "endpoints": {"openai": "https://api.acme.example/v1"},
                "models": [{"id": "acme-lite"}]}]}}
            client._state["pending"] = [
                {"kind": "vendor_new", "id": "vendor_new:acme", "unread": True,
                 "payload": {"provider": "acme"}}]
            item = client.apply_item("vendor_new:acme")
            self.assertEqual(item["summary"], "已添加渠道 acme")
            channel = applied[0]["channels"][0]
            self.assertEqual(channel["name"], "acme")
            self.assertEqual(channel["provider"], "acme")
            self.assertEqual(channel["base_url"], "https://api.acme.example/v1")
            self.assertEqual(channel["api_key"], "")
            self.assertEqual(client._state["pending"], [])

    def test_apply_preset_modified_merges_template_fields(self):
        with tempfile.TemporaryDirectory() as d:
            client, raw, applied = self._client(Path(d))
            raw["channels"] = [{"name": "acme免费", "provider": "acme",
                                "models": {"old": "old"}}]
            client._state["pending"] = [
                {"kind": "preset_modified", "id": "preset:acme免费", "unread": True,
                 "channel": "acme免费",
                 "payload": {"template": {"models": {"new": "new"},
                                         "preset_fingerprint": "fp2"}}}]
            client.apply_item("preset:acme免费")
            merged = applied[0]["channels"][0]
            self.assertEqual(merged["models"], {"new": "new"})
            self.assertEqual(merged["preset_fingerprint"], "fp2")

    def test_apply_unknown_kind_raises(self):
        with tempfile.TemporaryDirectory() as d:
            client, _, _ = self._client(Path(d))
            client._state["pending"] = [
                {"kind": "intel", "id": "intel:1", "unread": True}]
            with self.assertRaises(RuntimeError):
                client.apply_item("intel:1")

    def test_ui_payload_shape(self):
        with tempfile.TemporaryDirectory() as d:
            client, _, _ = self._client(Path(d))
            payload = client.ui_payload()
            self.assertIn("version", payload)
            self.assertIn("settings", payload)
            self.assertIn("status", payload)
            self.assertIn("items", payload)
            self.assertIn("update", payload)
            self.assertFalse(payload["notice_ack"])


if __name__ == "__main__":
    unittest.main()
