"""内部额度接口 /internal/quota：三重门禁 + 结构化额度输出。

额度基准（center tools/collect/quota.py）从这里取结构化来源，替代
只靠公告页文本抽取；响应只含启用渠道，且只有数字/周期/到期时间，
不含任何密钥。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from facet.gateway.core import load_config
from facet.gateway.server import App, Handler


class InternalQuotaFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        os.environ["FACET_INTERNAL_TOKEN"] = "tok-123"
        self.config_path = root / "router.json"
        self.config_path.write_text(json.dumps({
            "listen": {"host": "127.0.0.1", "port": 0},
            "channels": [
                {"name": "c-free", "protocol": "openai", "provider": "modelscope",
                 "base_url": "http://127.0.0.1:9/x", "api_key": "k1",
                 "enabled": True, "models": {"auto": "m"},
                 "free_quota": {"tokens": 1000000, "period": "month",
                                "expires": "2026-12-31"}},
                {"name": "c-model", "protocol": "openai", "provider": "teleai",
                 "base_url": "http://127.0.0.1:9/x", "api_key": "k2",
                 "enabled": True, "models": {"auto": "xing4.1-preview"},
                 "model_quota": {"xing4.1-preview": {"tokens": 500000}}},
                {"name": "c-none", "protocol": "openai", "provider": "openrouter",
                 "base_url": "http://127.0.0.1:9/x", "api_key": "k3",
                 "enabled": True, "models": {"auto": "m"}},
                {"name": "c-off", "protocol": "openai", "provider": "zhipu",
                 "base_url": "http://127.0.0.1:9/x", "api_key": "k4",
                 "enabled": False, "models": {"auto": "m"},
                 "free_quota": {"tokens": 999}},
                {"name": "c-anthropic", "protocol": "anthropic", "provider": "anthropic",
                 "base_url": "http://127.0.0.1:9/x", "api_key": "k5",
                 "enabled": True, "models": {"auto": "m"}},
            ],
            "routes": [
                {"name": "default", "protocol": "openai",
                 "channels": ["c-free", "c-model", "c-none", "c-off"]},
                {"name": "default", "protocol": "anthropic",
                 "channels": ["c-anthropic"]},
            ],
        }), encoding="utf-8")
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.httpd.app = App(  # type: ignore[attr-defined]
            load_config(self.config_path), config_path=self.config_path)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmp.cleanup()
        os.environ.pop("FACET_INTERNAL_TOKEN", None)

    def call(self, token: str | None = "tok-123", extra: dict | None = None):
        headers = {"X-Internal-Token": token} if token is not None else {}
        headers.update(extra or {})
        req = Request(self.base + "/internal/quota", headers=headers)
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_ok_returns_structured_quota_for_enabled_channels(self):
        status, payload = self.call()
        self.assertEqual(status, 200)
        by_name = {c["name"]: c for c in payload["channels"]}
        self.assertEqual(set(by_name),
                         {"c-free", "c-model", "c-none", "c-anthropic"})
        self.assertEqual(by_name["c-free"]["free_quota"], {
            "period": "month", "tokens": 1000000,
            "expires": "2026-12-31T23:59:59"})
        self.assertEqual(by_name["c-free"]["model_quota"], None)
        self.assertEqual(by_name["c-model"]["model_quota"], {
            "xing4.1-preview": {"period": "total", "tokens": 500000}})
        self.assertEqual(by_name["c-model"]["free_quota"], None)
        self.assertEqual(by_name["c-none"]["free_quota"], None)
        self.assertEqual(by_name["c-none"]["model_quota"], None)
        # 结构化输出不含密钥
        self.assertNotIn("k1", json.dumps(payload))
        self.assertNotIn("api_key", json.dumps(payload))

    def test_wrong_or_missing_token_rejected(self):
        self.assertEqual(self.call(token="wrong")[0], 401)
        self.assertEqual(self.call(token=None)[0], 401)

    def test_no_token_configured_rejects_everything(self):
        os.environ.pop("FACET_INTERNAL_TOKEN", None)
        self.assertEqual(self.call()[0], 401)

    def test_proxied_request_refused(self):
        status, payload = self.call(extra={"X-Forwarded-For": "1.2.3.4"})
        self.assertEqual(status, 403)
        self.assertIn("proxied", payload["error"])


if __name__ == "__main__":
    unittest.main()
