"""内部 key 共享接口 /internal/vendor-keys 的门禁测试。

三条硬规则（见 server.py dispatch 注释）：仅本机直连、拒绝代理请求
（X-Forwarded-For）、X-Internal-Token 常数时间比对。响应只含启用渠道
且 key 能实际解析出来的条目（env: 引用缺失值的不放进去）。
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


class InternalKeysFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        os.environ["FACET_INTERNAL_TOKEN"] = "tok-123"
        os.environ["FACET_TEST_ENV_KEY"] = "env-resolved-key"
        self.config_path = root / "router.json"
        self.config_path.write_text(json.dumps({
            "listen": {"host": "127.0.0.1", "port": 0},
            "channels": [
                {"name": "c-inline", "protocol": "openai", "provider": "modelscope",
                 "base_url": "http://127.0.0.1:9/x", "api_key": "ms-inline-key",
                 "enabled": True, "models": {"auto": "m"}},
                {"name": "c-env", "protocol": "openai", "provider": "openrouter",
                 "base_url": "http://127.0.0.1:9/x", "api_key": "env:FACET_TEST_ENV_KEY",
                 "enabled": True, "models": {"auto": "m"}},
                {"name": "c-off", "protocol": "openai", "provider": "zhipu",
                 "base_url": "http://127.0.0.1:9/x", "api_key": "should-not-appear",
                 "enabled": False, "models": {"auto": "m"}},
                {"name": "c-anthropic", "protocol": "anthropic", "provider": "anthropic",
                 "base_url": "http://127.0.0.1:9/x", "api_key": "anthropic-key",
                 "enabled": True, "models": {"auto": "m"}},
            ],
            "routes": [
                {"name": "default", "protocol": "openai",
                 "channels": ["c-inline", "c-env", "c-off"]},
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
        os.environ.pop("FACET_TEST_ENV_KEY", None)

    def call(self, token: str | None = None, extra: dict | None = None):
        headers = {"X-Internal-Token": token} if token is not None else {}
        headers.update(extra or {})
        req = Request(self.base + "/internal/vendor-keys", headers=headers)
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_token_ok_returns_enabled_resolved_keys(self):
        status, payload = self.call(token="tok-123")
        self.assertEqual(status, 200)
        self.assertEqual(payload["keys"], {
            "modelscope": "ms-inline-key",
            "openrouter": "env-resolved-key",
            "anthropic": "anthropic-key",
        })

    def test_wrong_token_rejected(self):
        status, payload = self.call(token="wrong")
        self.assertEqual(status, 401)
        self.assertIn("token", payload["error"])

    def test_missing_token_rejected(self):
        status, payload = self.call()
        self.assertEqual(status, 401)

    def test_no_token_configured_rejects_everything(self):
        os.environ.pop("FACET_INTERNAL_TOKEN", None)
        status, _ = self.call(token="tok-123")
        self.assertEqual(status, 401)

    def test_proxied_request_refused(self):
        status, payload = self.call(token="tok-123", extra={"X-Forwarded-For": "1.2.3.4"})
        self.assertEqual(status, 403)
        self.assertIn("proxied", payload["error"])

    def test_docker_gateway_peer_is_local(self):
        # 容器部署：宿主机经 docker-proxy 访问发布端口，容器内对端是
        # 网桥默认网关而非 127.0.0.1；解析 /proc/net/route 应把它认成本机。
        import facet.gateway.server as server_mod
        route = self.tmp.name + "/route"
        Path(route).write_text(
            "Iface\tDestination\tGateway\n"
            "eth0\t00000000\t010013AC\t0003\n"
            "eth0\t000013AC\t00000000\t0001\n",
            encoding="utf-8")
        old = server_mod._ROUTE_FILE
        server_mod._ROUTE_FILE = Path(route)
        try:
            self.assertEqual(server_mod._docker_host_peers(), {"172.19.0.1"})
        finally:
            server_mod._ROUTE_FILE = old

    def test_missing_route_file_yields_no_extra_peers(self):
        import facet.gateway.server as server_mod
        old = server_mod._ROUTE_FILE
        server_mod._ROUTE_FILE = Path(self.tmp.name) / "no-such-route"
        try:
            self.assertEqual(server_mod._docker_host_peers(), set())
        finally:
            server_mod._ROUTE_FILE = old


if __name__ == "__main__":
    unittest.main()
