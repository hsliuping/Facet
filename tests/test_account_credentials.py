"""账号弹窗「测试凭据」：/api/accounts/test 与 App.test_account_credentials。"""

from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from facet.gateway import mode_meta, ui
from facet.gateway.server import App

AK, SK = "LTAI5i62ExampleKey", "KFIMoExampleSecretRju"


def _fetch(ak, sk, **_):
    """记录入参并返回钱包快照的假 fetcher。"""
    _fetch.calls.append((ak, sk))
    return {"summary": "余额 ¥1.00"}


_fetch.calls = []


def run(provider, credentials):
    # The method touches no instance state; an unbound call keeps the test
    # free of a gateway config.
    return App.test_account_credentials(None, provider, credentials)


class TestAccountCredentialsTests(unittest.TestCase):
    def setUp(self):
        _fetch.calls = []
        patcher = mock.patch.dict(
            mode_meta.MGMT_WALLET_FETCHERS, {"stub": (_fetch, "STUB_AK", "STUB_SK")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_valid_pair_calls_wallet_and_returns_summary(self):
        out = run("stub", {"STUB_AK": AK, "STUB_SK": SK})
        self.assertTrue(out["ok"])
        self.assertTrue(out["supported"])
        self.assertEqual(out["message"], "余额 ¥1.00")
        self.assertEqual(_fetch.calls, [(AK, SK)])

    def test_vendor_without_wallet_fetcher_is_unsupported(self):
        out = run("volcengine", {"A": "1", "B": "2"})
        self.assertFalse(out["ok"])
        self.assertFalse(out["supported"])
        self.assertIn("暂无", out["message"])
        self.assertEqual(_fetch.calls, [])

    def test_masked_saved_value_asks_for_retype(self):
        out = run("stub", {"STUB_AK": "***", "STUB_SK": SK})
        self.assertFalse(out["ok"])
        self.assertIn("重新输入", out["message"])
        self.assertEqual(_fetch.calls, [])

    def test_incomplete_pair_is_rejected_before_the_call(self):
        for creds in ({"STUB_AK": AK}, {"STUB_SK": SK}, {}):
            out = run("stub", creds)
            self.assertFalse(out["ok"])
            self.assertIn("STUB_AK", out["message"])
        self.assertEqual(_fetch.calls, [])

    def test_env_reference_is_resolved(self):
        with mock.patch.dict("os.environ", {"STUB_TEST_SK": SK}):
            out = run("stub", {"STUB_AK": AK, "STUB_SK": "env:STUB_TEST_SK"})
        self.assertTrue(out["ok"])
        self.assertEqual(_fetch.calls, [(AK, SK)])

    def test_vendor_error_never_echoes_the_pair(self):
        def boom(ak, sk, **_):
            raise RuntimeError(f"SignatureDoesNotMatch for {ak} / {sk}")

        with mock.patch.dict(mode_meta.MGMT_WALLET_FETCHERS,
                             {"stub": (boom, "STUB_AK", "STUB_SK")}):
            out = run("stub", {"STUB_AK": AK, "STUB_SK": SK})
        self.assertFalse(out["ok"])
        self.assertIn("SignatureDoesNotMatch", out["message"])
        self.assertNotIn(AK, out["message"])
        self.assertNotIn(SK, out["message"])

    def test_non_dict_credentials_is_a_value_error(self):
        with self.assertRaises(ValueError):
            run("stub", [AK, SK])


class _FakeHandler:
    headers = {}

    def __init__(self):
        self.status = None
        self.wfile = io.BytesIO()

    def send_response(self, status):
        self.status = status

    def send_header(self, key, value):
        pass

    def end_headers(self):
        pass


class _StubApp:
    def __init__(self, exc=None):
        self._exc = exc
        self.calls = []

    def _authorized_admin(self, h):
        return True

    def test_account_credentials(self, provider, credentials):
        self.calls.append({"provider": provider, "credentials": credentials})
        if self._exc:
            raise self._exc
        return {"ok": True, "supported": True, "message": "余额 ¥1.00"}


class AccountsTestEndpointTests(unittest.TestCase):
    def _post(self, app, raw):
        h = _FakeHandler()
        ui.handle(app, h, "POST", "/api/accounts/test", raw)
        return h, json.loads(h.wfile.getvalue())

    def test_passes_provider_and_credentials(self):
        app = _StubApp()
        h, body = self._post(
            app, json.dumps({"provider": "bailian",
                             "credentials": {"AK": "a", "SK": "s"}}).encode())
        self.assertEqual(h.status, 200)
        self.assertEqual(app.calls, [{"provider": "bailian",
                                      "credentials": {"AK": "a", "SK": "s"}}])
        self.assertTrue(body["ok"])

    def test_invalid_json_is_400(self):
        h, body = self._post(_StubApp(), b"{not json")
        self.assertEqual(h.status, 400)
        self.assertIn("error", body)

    def test_non_object_body_is_400(self):
        h, _ = self._post(_StubApp(), b"[1, 2]")
        self.assertEqual(h.status, 400)

    def test_value_error_is_400(self):
        h, body = self._post(_StubApp(exc=ValueError("credentials 必须是对象")), b"{}")
        self.assertEqual(h.status, 400)
        self.assertEqual(body, {"error": {"message": "credentials 必须是对象"}})

    def test_rejects_get(self):
        h = _FakeHandler()
        ui.handle(_StubApp(), h, "GET", "/api/accounts/test", b"")
        self.assertEqual(h.status, 404)


if __name__ == "__main__":
    unittest.main()
