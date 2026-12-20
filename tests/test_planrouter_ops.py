"""Expired-plan channel blocking, usage trends and renewal notifications."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from facet.gateway import subscriptions as subs
from facet.gateway.core import load_config
from facet.gateway.notifier import ReminderService, alert_message
from facet.gateway.server import App, Handler
from facet.gateway.usage import UsageRecorder


class Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        data = json.dumps({
            "choices": [{"message": {"role": "assistant", "content": "ok"}}],
            "usage": {"total_tokens": 21},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        pass


def start_upstream():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def subscription(expires_delta: int, channels: list[str], plan: str = "coding plan") -> dict:
    return {
        "vendor": "火山引擎", "account": "账号 A", "plan": plan,
        "price": 199, "currency": "CNY", "billing_cycle": "monthly",
        "started_at": (date.today() - timedelta(days=30)).isoformat(),
        "expires_at": (date.today() + timedelta(days=expires_delta)).isoformat(),
        "remind_days": 7, "channels": channels,
    }


class OpsFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.upstream = start_upstream()
        self.config_path = self.root / "router.json"
        self.subs_path = self.root / "subscriptions.json"
        self.config_path.write_text(json.dumps({
            "listen": {"host": "127.0.0.1", "port": 0},
            "channels": [
                {"name": "plan-a", "protocol": "openai",
                 "base_url": f"http://127.0.0.1:{self.upstream.server_address[1]}",
                 "models": {"auto": "model-a", "exposed-a": "model-a"}},
                {"name": "claude", "protocol": "anthropic",
                 "base_url": f"http://127.0.0.1:{self.upstream.server_address[1]}",
                 "models": {"auto": "model-b"}},
            ],
            "routes": [
                {"name": "default", "protocol": "openai", "channels": ["plan-a"]},
                {"name": "default", "protocol": "anthropic", "channels": ["claude"]},
            ],
        }), encoding="utf-8")
        self.httpd = None

    def write_subscriptions(self, records, settings=None):
        subs.save_file(self.subs_path, subs.normalize_all(records), settings)

    def start(self, records=None, settings=None):
        if records is not None:
            self.write_subscriptions(records, settings)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.httpd.app = App(  # type: ignore[attr-defined]
            load_config(self.config_path),
            config_path=self.config_path,
            subscriptions_file=self.subs_path,
            usage_file=self.root / "usage.json",
            notifications_file=self.root / "notifications.json",
        )
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        return self.httpd.app  # type: ignore[union-attr]

    def tearDown(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
        self.upstream.shutdown()
        self.upstream.server_close()
        self.tmp.cleanup()

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"} if data else {}
        req = Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, resp.headers, json.loads(resp.read())
        except HTTPError as exc:
            return exc.code, exc.headers, json.loads(exc.read())

    def completion(self):
        return self.call("POST", "/v1/chat/completions", {
            "model": "auto", "messages": [{"role": "user", "content": "hi"}],
        })


class SettingsAndBlockingTests(OpsFixture):
    def test_settings_round_trip_and_validation(self):
        self.write_subscriptions([], {"block_expired_channels": False, "interval_minutes": 15})
        settings = subs.load_settings(self.subs_path)
        self.assertFalse(settings["block_expired_channels"])
        self.assertEqual(settings["interval_minutes"], 15)
        with self.assertRaisesRegex(ValueError, "webhook_url"):
            subs.normalize_settings({"webhook_url": "ftp://bad"})
        with self.assertRaisesRegex(ValueError, "interval_minutes"):
            subs.normalize_settings({"interval_minutes": 5000})

    def test_masked_webhook_is_preserved_on_save(self):
        app = self.start([], {"webhook_url": "https://example.com/hook"})
        app.save_subscription_settings({
            "webhook_url": "***", "notify_enabled": True, "interval_minutes": 30,
        })
        self.assertEqual(app.subscription_settings["webhook_url"], "https://example.com/hook")
        self.assertEqual(subs.load_settings(self.subs_path)["webhook_url"],
                         "https://example.com/hook")

    def test_expired_subscription_blocks_its_channels(self):
        app = self.start([
            subscription(-2, ["plan-a"]),
            subscription(20, ["claude"]),
        ])
        # 关闭跨协议回退：claude 渠道是活的，回退会让请求得到服务；本用例
        # 验证的是过期订阅的阻断本身，需要如实 503。
        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        raw["defaults"] = {"cross_protocol_fallback": False}
        app.apply_config(raw, persist=False)
        blocked = app.blocked_channels()
        self.assertIn("plan-a", blocked)
        self.assertIn("订阅已过期", blocked["plan-a"])
        self.assertNotIn("claude", blocked)

        status, _, payload = self.completion()
        self.assertEqual(status, 503)
        self.assertIn("plan-a", payload["error"]["blocked_channels"])

        status, _, health = self.call("GET", "/health")
        self.assertEqual(status, 200)
        self.assertNotIn("plan-a", health["available"])
        self.assertIn("plan-a", health["blocked_channels"])
        status, _, models = self.call("GET", "/v1/models")
        self.assertNotIn("exposed-a", [m["id"] for m in models["data"]])

    def test_any_live_subscription_keeps_channel_usable(self):
        self.start([
            subscription(-2, ["plan-a"], plan="old plan"),
            subscription(20, ["plan-a"], plan="renewed plan"),
        ])
        status, _, _ = self.completion()
        self.assertEqual(status, 200)

    def test_switch_disables_blocking(self):
        self.start([subscription(-2, ["plan-a"])], {"block_expired_channels": False})
        status, _, _ = self.completion()
        self.assertEqual(status, 200)

    def test_blocked_flag_reported_in_state(self):
        self.start([subscription(-2, ["plan-a"])])
        _, _, payload = self.call("GET", "/api/state")
        channel = next(c for c in payload["channels"] if c["name"] == "plan-a")
        self.assertTrue(channel["blocked"])
        self.assertIn("订阅已过期", channel["blocked_reason"])

    def test_mute_reminder_keeps_expiry_block_and_can_unmute(self):
        app = self.start([subscription(-2, ["plan-a"])])
        sub_id = app.subscriptions[0]["id"]

        status, _, payload = self.call(
            "POST", f"/api/subscriptions/{sub_id}/reminder", {"muted": True})
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["subscription"]["reminder_muted"])
        self.assertEqual(app.subscription_summary()["alerts"], [])
        # 静音不等于删除/续费/启用：过期渠道仍然被阻断。
        self.assertIn("plan-a", app.blocked_channels())
        self.assertTrue(subs.load_file(self.subs_path)[0]["reminder_muted"])

        status, _, payload = self.call(
            "POST", f"/api/subscriptions/{sub_id}/reminder", {"muted": False})
        self.assertEqual(status, 200)
        self.assertFalse(payload["subscription"]["reminder_muted"])
        self.assertEqual(len(app.subscription_summary()["alerts"]), 1)

        status, _, payload = self.call(
            "POST", f"/api/subscriptions/{sub_id}/reminder", {})
        self.assertEqual(status, 400)
        status, _, _ = self.call(
            "POST", "/api/subscriptions/missing/reminder", {"muted": True})
        self.assertEqual(status, 400)


class UsageTests(OpsFixture):
    def test_recorder_series_and_persistence(self):
        path = self.root / "usage.json"
        recorder = UsageRecorder(path)
        today = date.today()
        recorder.record("plan-a", True, 100, on=today)
        recorder.record("plan-a", False, 0, on=today)
        recorder.record("claude", True, 50, on=today - timedelta(days=1))
        series = recorder.series(7, on=today)
        self.assertEqual(len(series["days"]), 7)
        self.assertEqual(series["days"][-1]["requests"], 2)
        self.assertEqual(series["days"][-1]["tokens"], 100)
        self.assertEqual(series["channels"][0]["name"], "plan-a")
        recorder.flush()
        self.assertEqual(UsageRecorder(path).series(7, on=today)["days"][-1]["requests"], 2)

    def test_flush_failure_keeps_data_dirty_and_alerts(self):
        # 写盘失败（目录不存在等）必须保持 dirty 等下一轮重试，并触发
        # on_error 告警——账本增量不能无声消失。
        errors = []
        recorder = UsageRecorder(self.root / "no-such-dir" / "usage.json",
                                 on_error=lambda kind, exc: errors.append(kind))
        recorder.record("plan-a", True, 10, on=date.today())
        recorder.flush()
        self.assertEqual(errors, ["usage"])
        self.assertTrue(recorder.dirty)
        self.assertTrue(recorder.data["days"])  # 内存增量完好，只等重试
        # 内存数据完好：修好路径后重试 flush 能把增量写出去
        recovered = UsageRecorder(self.root / "usage.json")
        recovered.data = recorder.data
        recovered.dirty = True
        recovered.flush()
        self.assertFalse(recovered.dirty)
        self.assertEqual(
            UsageRecorder(self.root / "usage.json").series(7)["days"][-1]["tokens"], 10)

    def test_corrupt_usage_falls_back_to_bak(self):
        # 损坏的 usage.json 是数据事故，不是"从零开始"：回退到上一次
        # 落盘的 .bak 并发 usage_corrupt 告警，而不是静默清零账本。
        path = self.root / "usage-bak.json"
        recorder = UsageRecorder(path)
        today = date.today()
        recorder.record("plan-a", True, 10, on=today)
        recorder.flush()               # 首次落盘（尚无 .bak）
        recorder.record("plan-a", True, 20, on=today)
        recorder.flush()               # 旧文件轮转为 .bak
        self.assertTrue((self.root / "usage-bak.json.bak").is_file())
        path.write_text("{damaged", encoding="utf-8")
        errors = []
        revived = UsageRecorder(path, on_error=lambda kind, exc: errors.append(kind))
        # 回退到 .bak 的账本：首日 10 tokens，而非清零
        self.assertEqual(revived.series(7, on=today)["days"][-1]["tokens"], 10)
        self.assertEqual(errors, ["usage_corrupt"])

    def test_api_usage_and_request_recording(self):
        app = self.start([])
        status, _, payload = self.call("GET", "/api/usage/7")
        self.assertEqual(status, 200)
        self.assertEqual(payload["range"], 7)
        self.assertEqual(len(payload["days"]), 7)
        self.assertEqual(self.completion()[0], 200)
        self.assertEqual(app.usage.series(7)["days"][-1]["requests"], 1)
        self.assertEqual(app.usage.series(7)["days"][-1]["tokens"], 21)

    def test_api_usage_day_filter(self):
        """?day=YYYY-MM-DD 按天筛选：窗口收窄到该日，非法日期回退到范围模式。"""
        app = self.start([])
        today = date.today()
        older = today - timedelta(days=3)
        app.usage.record("plan-a", True, tokens=30, on=today)
        app.usage.record("plan-a", True, tokens=70, on=older)
        status, _, payload = self.call("GET", f"/api/usage/30?day={older.isoformat()}")
        self.assertEqual(status, 200)
        self.assertEqual(payload["day"], older.isoformat())
        self.assertEqual(len(payload["days"]), 1)
        self.assertEqual(payload["days"][0]["date"], older.isoformat())
        self.assertEqual(payload["days"][0]["tokens"], 70)
        status, _, payload = self.call("GET", "/api/usage/7?day=not-a-date")
        self.assertEqual(status, 200)
        self.assertIsNone(payload["day"])
        self.assertEqual(payload["range"], 7)
        self.assertEqual(len(payload["days"]), 7)

    def test_model_stats_and_cache_counters(self):
        path = self.root / "usage-models.json"
        recorder = UsageRecorder(path)
        today = date.today()
        recorder.record("plan-a", True, 120, on=today, model="model-a",
                        input_tokens=100, cached_tokens=60)
        recorder.record("plan-a", False, 0, on=today, model="model-a")
        recorder.record("claude", True, 40, on=today, model="model-b",
                        input_tokens=30, cached_tokens=0)
        stats = recorder.model_stats(7, on=today)
        row = next(r for r in stats["models"] if r["model"] == "model-a")
        self.assertEqual((row["requests"], row["success"], row["failed"],
                          row["tokens"], row["input_tokens"], row["cached_tokens"]),
                         (2, 1, 1, 120, 100, 60))
        cache = next(r for r in stats["cache"] if r["name"] == "plan-a")
        self.assertEqual((cache["input_tokens"], cache["cached_tokens"]), (100, 60))

    def test_usage_parses_upstream_cache_fields(self):
        from facet.gateway.server import _usage
        openai_shape = json.dumps({"usage": {
            "prompt_tokens": 100, "completion_tokens": 5, "total_tokens": 105,
            "prompt_tokens_details": {"cached_tokens": 40}}}).encode()
        self.assertEqual(_usage(openai_shape), (105, 100, 40))
        anthropic_shape = json.dumps({"usage": {
            "input_tokens": 10, "output_tokens": 5,
            "cache_read_input_tokens": 90}}).encode()
        self.assertEqual(_usage(anthropic_shape), (105, 100, 90))
        self.assertEqual(_usage(b"not json"), (0, 0, 0))

    def test_maintenance_direct_call_tolerates_empty_choices(self):
        # 上游回 200 但空 choices（内容过滤等）：直调返回空串让调用方标
        # "空回复（无法判定）"，不能抛 KeyError 把健康渠道误判成 dead。
        from unittest import mock

        app = self.start([])
        channel = app.config.channel("plan-a")

        class _Resp:
            def read(self):
                return b'{"choices": [], "usage": {"total_tokens": 1}}'

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with mock.patch("facet.gateway.server.open_with_proxy", return_value=_Resp()):
            reply = app._maintenance_direct_call(channel, "model-a", "ping",
                                                 max_tokens=16)
        self.assertEqual(reply, "")

    def test_page_contains_chart_and_notification_controls(self):
        self.start([])
        with urlopen(self.base + "/", timeout=5) as resp:
            html = resp.read().decode()
        self.assertIn("chart-body", html)
        self.assertIn("btn-test-notify", html)
        self.assertIn("set-block", html)


class NotifierTests(OpsFixture):
    def test_dedup_and_payload(self):
        sent = []

        def sender(request):
            sent.append(json.loads(request.data.decode("utf-8"))["text"]["content"])

        # The App hands the notifier rows already labeled with the vendor
        # derived from each linked channel's provider.
        records = [dict(r, vendor="火山引擎方舟")
                   for r in subs.normalize_all([subscription(3, [])])]
        service = ReminderService(
            self.subs_path, self.root / "notifications.json",
            lambda: records,
            lambda: {"notify_enabled": True, "webhook_url": "https://example.com/hook",
                     "interval_minutes": 60},
            sender=sender,
        )
        first = service.check()
        self.assertEqual(first["sent"], 1)
        self.assertEqual(len(sent), 1)
        self.assertIn("火山引擎", sent[0])
        self.assertIn("coding plan", sent[0])
        self.assertEqual(service.check()["sent"], 0)
        self.assertEqual(len(sent), 1)
        self.assertEqual(service.check(force=True)["sent"], 1)

    def test_disabled_does_not_send_and_status_masks_url(self):
        def sender(request):
            raise AssertionError("should not send")

        service = ReminderService(
            self.subs_path, self.root / "notifications.json",
            lambda: subs.normalize_all([subscription(3, [])]),
            lambda: {"notify_enabled": False, "webhook_url": "https://secret.example/hook",
                     "interval_minutes": 60},
            sender=sender,
        )
        self.assertEqual(service.check()["skipped"], "disabled")
        self.assertEqual(service.status()["settings"]["webhook_url"], "***")
        with self.assertRaisesRegex(ValueError, "webhook_url"):
            ReminderService(
                None, None, lambda: [], lambda: {"notify_enabled": True, "webhook_url": ""},
                sender=sender,
            ).send_test()

    def test_alert_message_contains_expiry_and_price(self):
        alert = subs.summarize(subs.normalize_all([subscription(3, [])]))["alerts"][0]
        message = alert_message(alert)
        self.assertIn("199", message)
        self.assertIn(alert["expires_at"], message)

    def test_runtime_alert_throttle_and_resolve(self):
        sent = []

        def sender(request):
            sent.append(json.loads(request.data.decode("utf-8"))["text"]["content"])

        conditions = [{
            "kind": "route_all_cooling", "key": "route:openai:cheap",
            "title": "渠道链全冷却：openai:cheap",
            "message": "[PlanRouter 运行告警] 渠道链全冷却",
        }]
        service = ReminderService(
            self.subs_path, self.root / "notifications.json",
            lambda: [],
            lambda: {"notify_enabled": True, "webhook_url": "https://example.com/hook",
                     "interval_minutes": 60},
            sender=sender, get_health=lambda: list(conditions),
        )
        self.assertEqual(service.check_runtime()["sent"], 1)
        self.assertEqual(len(sent), 1)
        self.assertIn("渠道链全冷却", sent[0])
        # throttled: the same cause stays silent inside the window
        self.assertEqual(service.check_runtime()["sent"], 0)
        self.assertEqual(len(sent), 1)
        # recovery closes the alert with one resolved message + history entry
        conditions.clear()
        done = service.check_runtime()
        self.assertEqual(done["resolved"], 1)
        self.assertEqual(len(sent), 2)
        self.assertIn("恢复", sent[1])
        self.assertFalse(service.status()["runtime"]["route:openai:cheap"]["active"])
        self.assertTrue(service.status()["history"][0]["resolved"])

    def test_runtime_alert_flap_stays_inside_the_window(self):
        sent = []

        def sender(request):
            sent.append(json.loads(request.data.decode("utf-8"))["text"]["content"])

        conditions: list[dict] = [{
            "kind": "probe_failing", "key": "probe:plan-a",
            "title": "渠道连续失败：plan-a", "message": "x",
        }]
        service = ReminderService(
            self.subs_path, self.root / "notifications.json",
            lambda: [],
            lambda: {"notify_enabled": True, "webhook_url": "https://example.com/hook",
                     "interval_minutes": 60},
            sender=sender, get_health=lambda: list(conditions),
        )
        self.assertEqual(service.check_runtime()["sent"], 1)
        # the alert resolves, then re-arms within the throttle window (a
        # counter flapping around its threshold): the re-arm must not bypass
        # the window, or every 60s loop pass would push the alert again
        conditions.clear()
        self.assertEqual(service.check_runtime()["resolved"], 1)
        conditions.append({"kind": "probe_failing", "key": "probe:plan-a",
                           "title": "渠道连续失败：plan-a", "message": "x"})
        self.assertEqual(service.check_runtime()["sent"], 0)
        self.assertEqual(len(sent), 2)  # initial alert + resolved, no re-push
        self.assertTrue(service.status()["runtime"]["probe:plan-a"]["active"])

    def test_runtime_alert_records_history_without_webhook(self):
        def sender(request):
            raise AssertionError("should not send")

        service = ReminderService(
            self.subs_path, self.root / "notifications.json",
            lambda: [],
            lambda: {"notify_enabled": False, "webhook_url": "https://secret.example/hook",
                     "interval_minutes": 60},
            sender=sender,
            get_health=lambda: [{
                "kind": "probe_failing", "key": "probe:plan-a",
                "title": "渠道连续失败：plan-a", "message": "x",
            }],
        )
        self.assertEqual(service.check_runtime()["sent"], 0)
        history = service.status()["history"]
        self.assertEqual(history[0]["title"], "渠道连续失败：plan-a")
        self.assertTrue(service.status()["runtime"]["probe:plan-a"]["active"])

    def test_notifications_api(self):
        self.start([subscription(3, [])])
        status, _, payload = self.call("GET", "/api/notifications")
        self.assertEqual(status, 200)
        self.assertFalse(payload["enabled"])
        self.assertEqual(len(payload["pending"]), 1)

        status, _, payload = self.call("POST", "/api/notifications", {
            "settings": {
                "block_expired_channels": False, "notify_enabled": False,
                "webhook_url": "env:MY_HOOK", "interval_minutes": 25,
            },
        })
        self.assertEqual(status, 200)
        self.assertEqual(payload["settings"]["webhook_url"], "env:MY_HOOK")
        settings = subs.load_settings(self.subs_path)
        self.assertFalse(settings["block_expired_channels"])
        self.assertEqual(settings["interval_minutes"], 25)

        status, _, payload = self.call("POST", "/api/notifications/check")
        self.assertEqual(status, 200)
        self.assertEqual(payload["sent"], 0)

    def test_bad_settings_return_400(self):
        self.start([])
        status, _, payload = self.call("POST", "/api/notifications", {
            "settings": {"webhook_url": "not-a-url"},
        })
        self.assertEqual(status, 400)
        self.assertIn("webhook_url", payload["error"]["message"])


if __name__ == "__main__":
    unittest.main()
