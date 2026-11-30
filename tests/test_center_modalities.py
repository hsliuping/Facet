"""center 账本模态 → 网关视觉门禁：center 优先于捆绑快照，交付与缓存回填。"""
from __future__ import annotations

import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from facet.gateway import benchmarks as bench  # noqa: E402
from facet.gateway import center as center_mod  # noqa: E402
from facet.gateway import ed25519  # noqa: E402

REGISTRY = {"vendors": [
    {"id": "teleai", "models": [
        {"id": "xing4.1-preview", "tier": "free",
         "modalities": {"input": ["text", "image"]}}]},
    {"id": "niche", "models": [
        {"id": "text-only-pro", "tier": "free",
         "modalities": {"input": ["text"]}},
        {"id": "no-modality", "tier": "free"}]},
    {"id": "copies", "models": [
        {"id": "acme/deepseek-flash", "tier": "free",
         "modalities": {"input": ["text"]}},
        {"id": "deepseek/deepseek-flash", "tier": "free",
         "modalities": {"input": ["text", "image", "pdf"]}}]},
]}


def bundle(base: str, inputs: list[str]) -> dict:
    return {"models": {"bundled/" + base: {"modalities": {"input": inputs}}}}


class VisionLookupTests(unittest.TestCase):
    def setUp(self):
        # 别的模块可能已用真实注册表预热了捆绑快照缓存；每个用例都从空缓存起步，
        # 否则下面替换 _load 后读到的仍是旧缓存。
        bench.set_center_registry(None)
        bench._registry_vision_map.cache_clear()

    def tearDown(self):
        bench.set_center_registry(None)
        bench._registry_vision_map.cache_clear()

    def test_center_verdict_and_source(self):
        bench.set_center_registry(REGISTRY)
        # 小众 id：捆绑快照没有，center 账本给出结论
        self.assertEqual(bench.vision_lookup("xing4.1-preview"),
                         ("capable", "center:teleai"))
        self.assertEqual(bench.vision_lookup("text-only-pro"),
                         ("text_only", "center:niche"))
        # 带 provider 前缀的账本 id 归一后同样命中；多家副本 capable 优先
        self.assertEqual(bench.vision_lookup("deepseek/deepseek-flash")[0],
                         "capable")
        self.assertEqual(bench.registry_vision("deepseek-flash"), "capable")
        # 账本条目没写模态 → 不算 center 数据
        self.assertEqual(bench.vision_lookup("no-modality"), (None, ""))

    def test_center_overrides_bundled(self):
        # 必须用 patch.object：裸赋值 bench._load = … 测完不还原，会把后续模块
        # （benchmarks 等）的数据加载全部替换成空 fallback。
        with mock.patch.object(bench, "_load", lambda name, fallback: (
                bundle("flash-pro", ["text"]) if name == "model-registry.json"
                else fallback)):
            self.assertEqual(bench.vision_lookup("flash-pro"),
                             ("text_only", "bundled"))
            bench.set_center_registry({"vendors": [
                {"id": "acme", "models": [
                    {"id": "flash-pro", "modalities": {"input": ["text", "image"]}}]}]})
            self.assertEqual(bench.vision_lookup("some/flash-pro:free"),
                             ("capable", "center:acme"))

    def test_without_center_falls_back_to_bundled(self):
        with mock.patch.object(bench, "_load", lambda name, fallback: (
                bundle("gpt-x", ["text", "image"]) if name == "model-registry.json"
                else fallback)):
            self.assertEqual(bench.vision_lookup("gpt-x"), ("capable", "bundled"))
            self.assertEqual(bench.vision_lookup("unknown"), (None, ""))


class RegistryDeliveryTests(unittest.TestCase):
    """走真实验签路径：签名对得上的 registry 才会被交付并写入缓存。"""

    def _client(self, tmp: Path, delivered: list, bad_sig: bool = False):
        settings_path, state_path = tmp / "c.json", tmp / "c.state.json"
        client = center_mod.CenterClient(
            settings_path, state_path, on_registry=delivered.append)
        seed = b"m" * 32
        client.save_settings({
            "enabled": True, "sync_registry": True, "push_intel": False,
            "check_updates": False,
            "public_key": base64.b64encode(
                ed25519.public_key(seed)).decode()})
        body = json.dumps(REGISTRY).encode()
        registry_sig = b"bad-signature" if bad_sig else ed25519.sign(seed, body)
        signatures = {"registry.json": registry_sig,
                      "intel.json": b"irrelevant"}

        def respond(request, timeout=None):
            name = request.full_url.rsplit("/", 1)[-1].removesuffix(".sig")
            # .sig 在真实世界是 base64 文本（_http_get_text 按 UTF-8 解码），
            # 不能回原始签名字节，否则会破坏验签输入。
            if request.full_url.endswith(".sig"):
                data = base64.b64encode(signatures[name])
            elif name == "releases/latest":
                raise OSError("不检查更新")
            else:
                data = body
            return mock.Mock(status=200, read=lambda: data,
                             headers={"ETag": "e1"})
        client.sender = respond
        return client

    def test_sync_delivers_verified_registry_and_caches_it(self):
        delivered = []
        with tempfile.TemporaryDirectory() as d:
            client = self._client(Path(d), delivered)
            summary = client.sync_now()
            self.assertEqual(summary["errors"], [])
            self.assertEqual(delivered, [REGISTRY])
            # 重启后仍能从缓存回填
            again = center_mod.CenterClient(
                Path(d) / "c.json", Path(d) / "c.state.json")
            self.assertEqual(again.cached_registry(), REGISTRY)

    def test_tampered_registry_is_not_delivered(self):
        delivered = []
        with tempfile.TemporaryDirectory() as d:
            client = self._client(Path(d), delivered, bad_sig=True)
            summary = client.sync_now()
            self.assertTrue(any("校验失败" in e for e in summary["errors"]),
                            summary)
            self.assertEqual(delivered, [])

    def test_subscriber_failure_does_not_break_sync(self):
        def boom(_registry):
            raise RuntimeError("订阅方出错")
        with tempfile.TemporaryDirectory() as d:
            client = self._client(Path(d), [])
            client.on_registry = boom
            summary = client.sync_now()
            self.assertTrue(summary["ok"], summary)


if __name__ == "__main__":
    unittest.main()
