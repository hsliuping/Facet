"""意图路由配置、轮次/预算运行时和网关 E2E。"""
from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from facet.gateway.core import parse_config, resolve_model
from facet.gateway.intent import (
    IntentConfig, IntentRule, IntentRouter, IntentTimeout,
    candidate_intents, extract_turn, parse_classifier_answer,
    parse_intent_config,
)
from facet.gateway.server import App, Handler


def base_config() -> dict:
    return {
        "listen": {"host": "127.0.0.1", "port": 0},
        "defaults": {"nonstream_via_stream": False, "sticky_minutes": 30},
        "channels": [
            {"name": "main-a", "protocol": "openai",
             "base_url": "http://127.0.0.1:9001", "tier": "paid",
             "models": {"auto": "main-a-wire"}},
            {"name": "main-b", "protocol": "openai",
             "base_url": "http://127.0.0.1:9002", "tier": "paid",
             "models": {"auto": "main-b-wire"}},
            {"name": "classifier", "protocol": "openai",
             "base_url": "http://127.0.0.1:9003", "tier": "paid",
             "models": {"class-model": "class-wire"}},
            {"name": "claude", "protocol": "anthropic",
             "base_url": "http://127.0.0.1:9005", "tier": "paid",
             "models": {"auto": "claude-wire"}},
        ],
        "routes": [
            {"name": "default", "protocol": "openai", "channels": ["main-a"]},
            {"name": "cheap", "protocol": "openai", "channels": ["main-b"]},
            {"name": "default", "protocol": "anthropic", "channels": ["claude"]},
        ],
    }


def intent_raw(mode="shadow", **overrides) -> dict:
    value = {
        "mode": mode,
        "classifier": "class-model",
        "timeout": 2,
        "min_confidence": 0.6,
        "cache_minutes": 10,
        "daily_global_budget": 0,
        "daily_member_budget": 0,
        "rules": [
            {"name": "编写或修复测试", "route": "cheap"},
            {"name": "长上下文分析", "route": "default", "min_tokens": 100000},
        ],
    }
    value.update(overrides)
    return value


class IntentConfigTests(unittest.TestCase):
    def test_missing_section_is_off_and_compatible(self):
        cfg = parse_config(base_config())
        self.assertEqual(cfg.models.intent.mode, "off")
        self.assertEqual(cfg.models.fallback_unknown, False)
        self.assertEqual(cfg.models.fallback_route, "default")

    def test_valid_config_and_route_validation(self):
        raw = base_config()
        raw["models"] = {"intent": intent_raw("on")}
        cfg = parse_config(raw)
        self.assertEqual(cfg.models.intent.mode, "on")
        self.assertEqual(len(cfg.models.intent.rules), 2)
        bad = base_config()
        bad["models"] = {"intent": intent_raw(rules=[
            {"name": "测试", "route": "missing-chain"}])}
        with self.assertRaisesRegex(ValueError, "不存在"):
            parse_config(bad)

    def test_invalid_fields(self):
        cases = [
            ({"mode": "yes"}, "mode"),
            ({"classifier": ""}, "classifier"),
            ({"timeout": 0}, "timeout"),
            ({"timeout": 16}, "timeout"),
            ({"min_confidence": 1.2}, "min_confidence"),
            ({"daily_global_budget": -1}, "daily_global_budget"),
            ({"daily_global_budget": 1.9}, "daily_global_budget"),
            ({"timeout": float("nan")}, "timeout"),
            ({"prompt": "x" * 4001}, "prompt"),
            ({"rules": "nope"}, "rules"),
            ({"rules": [{"name": "", "route": "cheap"}]}, "name"),
            ({"rules": [{"name": "x", "route": ""}]}, "route"),
            ({"rules": [{"name": "x", "route": "cheap",
                          "min_tokens": 10, "max_tokens": 5}]}, "max_tokens"),
        ]
        for patch, field in cases:
            with self.subTest(field=field):
                with self.assertRaisesRegex(ValueError, field):
                    parse_intent_config(intent_raw(**patch))

    def test_resolve_priority(self):
        raw = base_config()
        raw["models"] = {"intent": intent_raw("on")}
        cfg = parse_config(raw)
        auto = resolve_model(cfg, "openai", "facet-auto", intent_hint="cheap")
        self.assertEqual(auto.hint, "cheap")
        self.assertEqual(auto.mode, "auto")
        expected = {
            "facet-cheap": "cheap", "facet-free": "free",
            "facet-agent": "default", "auto:default": "default",
            "facet:default": "default",
        }
        for name, hint in expected.items():
            decision = resolve_model(cfg, "openai", name, intent_hint="cheap")
            self.assertEqual(decision.hint, hint, name)
        header = resolve_model(cfg, "openai", "facet-auto", "default",
                               intent_hint="cheap")
        self.assertEqual(header.hint, "default")
        # 显式模型即使带意图 hint，也在全部启用渠道精确匹配。
        raw["channels"].append({"name": "exact-x", "protocol": "openai",
                                "base_url": "http://127.0.0.1:9004",
                                "models": {"exact-name": "wire-x"}})
        cfg = parse_config(raw)
        exact = resolve_model(cfg, "openai", "exact-name", intent_hint="cheap")
        self.assertEqual(exact.mode, "exact")
        self.assertEqual(exact.exact_channels, ("exact-x",))


class IntentPureTests(unittest.TestCase):
    def test_extract_openai_and_anthropic_blocks(self):
        body = {"messages": [{"role": "user", "content": [
            {"type": "text", "text": "<system-reminder>secret</system-reminder>hello"},
            {"type": "image_url", "image_url": {"url": "x"}},
        ]}]}
        turn = extract_turn(body)
        self.assertTrue(turn.is_new_turn)
        self.assertTrue(turn.has_images)
        self.assertEqual(turn.text, "hello")
        self.assertTrue(turn.fingerprint)

        tool = {"messages": body["messages"] + [
            {"role": "assistant", "content": "calling"},
            {"role": "user", "content": [
                {"type": "tool_result", "content": "result"}]},
        ]}
        self.assertFalse(extract_turn(tool).is_new_turn)

    def test_truncate_keeps_head_and_tail(self):
        text = "a" * 3000 + "MIDDLE" + "b" * 1500
        body = {"messages": [{"role": "user", "content": text}]}
        extracted = extract_turn(body).text
        self.assertEqual(len(extracted), 4003)  # 3000 + "\n…\n" + 1000
        self.assertNotIn("MIDDLE", extracted)
        self.assertTrue(extracted.startswith("a"))
        self.assertTrue(extracted.endswith("b"))

    def test_candidates_token_ranges(self):
        rules = (IntentRule("small", "cheap", 0, 100),
                 IntentRule("large", "default", 101, 0),
                 IntentRule("small", "default", 0, 100))
        names, first = candidate_intents(rules, 50)
        self.assertEqual(names, ["small"])
        self.assertEqual(first["small"].route, "cheap")
        self.assertEqual(candidate_intents(rules, 500)[0], ["large"])

    def test_answer_parsing(self):
        self.assertEqual(parse_classifier_answer("2", 2).index, 2)
        self.assertEqual(parse_classifier_answer("0", 2).index, 0)
        parsed = parse_classifier_answer('{"intent":1,"confidence":0.91}', 2)
        self.assertEqual((parsed.index, parsed.confidence), (1, 0.91))
        self.assertEqual(parse_classifier_answer("3", 2).error, "out_of_range")
        self.assertEqual(parse_classifier_answer("nope", 2).error, "no_number")
        bad_json = parse_classifier_answer('{"intent":"x","confidence":0}', 2)
        self.assertEqual(bad_json.error, "invalid")
        self.assertIsNone(bad_json.index)


class RuntimeTests(unittest.TestCase):
    def config(self, **patch) -> IntentConfig:
        raw = intent_raw(**patch)
        return parse_intent_config(raw)

    def router(self, answers=None, config=None):
        calls = []
        answers = list(answers or ["1"])

        def transport(system, user, timeout, member=""):
            calls.append({"system": system, "user": user, "timeout": timeout,
                          "member": member})
            value = answers[min(len(calls) - 1, len(answers) - 1)]
            if isinstance(value, BaseException):
                raise value
            if callable(value):
                return value()
            return value

        clock = [1000.0]
        runtime = IntentRouter(config or self.config(), transport,
                               clock=lambda: clock[0])
        return runtime, calls, clock

    def body(self, text="请为 parse 函数编写单元测试", session="s1"):
        return {"messages": [{"role": "user", "content": text}], "user": session}

    def test_success_and_low_confidence(self):
        runtime, calls, _ = self.router(['{"intent":1,"confidence":0.95}'])
        decision = runtime.evaluate(self.body(), "openai", 20)
        self.assertEqual(decision.status, "success")
        self.assertEqual(decision.route, "cheap")
        self.assertEqual(decision.intent, "编写或修复测试")
        self.assertEqual(len(calls), 1)
        low, _, _ = self.router(['{"intent":1,"confidence":0.2}'])
        decision = low.evaluate(self.body(), "openai", 20)
        self.assertEqual(decision.status, "low_confidence")
        self.assertFalse(decision.suggested)

    def test_timeout_error_invalid_and_circuit(self):
        def slow():
            time.sleep(0.2)
            return "1"

        cfg = IntentConfig(mode="shadow", classifier="m", timeout=0.03,
                           rules=(IntentRule("x", "cheap"),))
        runtime, _, _ = self.router([slow], config=cfg)
        decision = runtime.evaluate(self.body("第一个长消息用于超时"), "openai", 20)
        self.assertEqual(decision.status, "timeout")
        second = runtime.evaluate(self.body("第二个不同的长消息"), "openai", 20)
        self.assertEqual(second.status, "circuit_open")

        bad, calls, _ = self.router(["not-a-number"])
        self.assertEqual(bad.evaluate(self.body(), "openai", 20).status,
                         "no_number")
        failing, _, _ = self.router([RuntimeError("boom")])
        self.assertEqual(failing.evaluate(self.body(), "openai", 20).status,
                         "error")

    def test_session_short_followup_and_cache(self):
        runtime, calls, _ = self.router(["1", "1"])
        first = runtime.evaluate(self.body(), "openai", 20, session="s1")
        self.assertEqual(first.route, "cheap")
        tool_body = {"user": "s1", "messages": [
            {"role": "user", "content": "请为 parse 函数编写单元测试"},
            {"role": "assistant", "content": [{"type": "tool_use"}]},
            {"role": "user", "content": [
                {"type": "tool_result", "content": "ok"}]},
        ]}
        second = runtime.evaluate(tool_body, "openai", 2000, session="s1")
        self.assertEqual(second.status, "session")
        self.assertEqual(second.route, "cheap")
        third = runtime.evaluate(self.body("继续"), "openai", 30, session="s1")
        self.assertEqual(third.status, "short_followup")
        self.assertEqual(len(calls), 1)
        # 新的长消息再次分类；相同文本走缓存而不是传输层。
        long_text = "另一个不同的长问题，请重构整个模块。" + "需要仔细分析调用链和失败路径。" * 20
        fourth = runtime.evaluate(self.body(long_text), "openai", 30)
        self.assertEqual(fourth.status, "success")
        fifth = runtime.evaluate(self.body(long_text), "openai", 30)
        self.assertEqual(fifth.status, "cache")
        self.assertEqual(len(calls), 2)

    def test_global_and_member_budget(self):
        cfg = self.config(daily_global_budget=1, daily_member_budget=1,
                           short_chars=0, cache_minutes=0)
        runtime, calls, _ = self.router(["1"], config=cfg)
        runtime.evaluate(self.body("第一个足够长的新消息 A"), "openai", 20,
                         member="alice")
        second = runtime.evaluate(self.body("第二个足够长的新消息 B"), "openai", 20,
                                  member="alice")
        self.assertEqual(second.status, "budget")
        bob = runtime.evaluate(self.body("第三个足够长的新消息 C"), "openai", 20,
                               member="bob")
        self.assertEqual(bob.status, "budget")  # 全局 1 已耗尽
        self.assertEqual(len(calls), 1)

    def test_member_budgets_are_independent(self):
        cfg = self.config(daily_global_budget=0, daily_member_budget=1,
                           short_chars=0, cache_minutes=0)
        runtime, calls, _ = self.router(["1"], config=cfg)
        runtime.evaluate(self.body("alice 的足够长消息 A", "a"), "openai", 20,
                         member="alice")
        bob = runtime.evaluate(self.body("bob 的足够长消息 B", "b"), "openai", 20,
                               member="bob")
        self.assertNotEqual(bob.status, "budget")
        self.assertEqual(len(calls), 2)

    def test_concurrent_budget_does_not_oversubscribe(self):
        cfg = self.config(daily_global_budget=5, short_chars=0, cache_minutes=0)
        runtime, calls, _ = self.router(["1"], config=cfg)
        results = []

        def worker(i):
            body = self.body(f"这是第 {i} 个足够长的并发测试消息，用于验证预算")
            results.append(runtime.evaluate(body, "openai", 20).status)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(calls), 5)
        self.assertEqual(results.count("budget"), 15)

    def test_body_user_is_not_a_session(self):
        runtime, calls, _ = self.router(["1", "1"], config=self.config())
        first = runtime.evaluate(self.body("第一个任务的长消息，用来建立会话决策", "same-user"),
                                 "openai", 20, member="alice")
        self.assertTrue(first.suggested)
        # 同一 body.user，但首条消息不同：不能继承另一个任务的短追问。
        other = {"user": "same-user",
                 "messages": [{"role": "user", "content": "继续"}]}
        second = runtime.evaluate(other, "openai", 20, member="alice")
        self.assertNotEqual(second.status, "short_followup")
        self.assertNotEqual(second.status, "session")

    def test_cache_key_includes_rule_route_and_token_range(self):
        cfg = IntentConfig(mode="shadow", classifier="m",
                           short_chars=0, cache_minutes=10,
                           rules=(IntentRule("任务", "cheap", 0, 100),
                                  IntentRule("任务", "default", 101, 0)))
        runtime, calls, _ = self.router(["1"], config=cfg)
        text = "同一条足够长的测试消息，在不同上下文长度下命中不同区间" * 4
        first = runtime.evaluate(self.body(text), "openai", 20)
        second = runtime.evaluate(self.body(text), "openai", 200)
        self.assertEqual((first.status, first.route), ("success", "cheap"))
        self.assertEqual((second.status, second.route), ("success", "default"))
        self.assertEqual(len(calls), 2)

    def test_prompt_contains_only_latest_clean_message(self):
        runtime, calls, _ = self.router(['{"intent":1,"confidence":1}'])
        body = {"messages": [
            {"role": "system", "content": "SYSTEM_SECRET"},
            {"role": "user", "content": "历史消息 HISTORY_SECRET"},
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "<system-reminder>REMINDER_SECRET</system-reminder>"
                                          "请写测试 CURRENT_SECRET"},
        ]}
        runtime.evaluate(body, "openai", 20)
        sent = calls[0]["user"] + calls[0]["system"]
        self.assertIn("CURRENT_SECRET", sent)
        self.assertNotIn("HISTORY_SECRET", sent)
        self.assertNotIn("SYSTEM_SECRET", sent)
        self.assertNotIn("REMINDER_SECRET", sent)

    def test_stats_shape(self):
        runtime, _, _ = self.router(["1"])
        runtime.evaluate(self.body(), "openai", 20)
        stats = runtime.stats()
        self.assertEqual(stats["total"], 1)
        self.assertIn("success", stats["statuses"])
        self.assertGreaterEqual(stats["p95_ms"], 0)
        self.assertIsInstance(stats["recent"], list)


class _Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        model = body.get("model")
        self.server.seen.append(body)  # type: ignore[attr-defined]
        if model == "class-wire":
            status = getattr(self.server, "class_status", 200)  # type: ignore[attr-defined]
            content = getattr(self.server, "class_answer",  # type: ignore[attr-defined]
                              '{"intent":1,"confidence":0.95}')
            if status != 200:
                data = b'{"error":"classifier failed"}'
                self.send_response(status)
            else:
                data = json.dumps({"choices": [{"message": {
                    "role": "assistant", "content": content}}]}).encode()
                self.send_response(200)
        else:
            data = json.dumps({"choices": [{"message": {
                "role": "assistant", "content": model}}],
                "usage": {"total_tokens": 7}}).encode()
            self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        pass


def start_upstream():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
    httpd.seen = []  # type: ignore[attr-defined]
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


class GatewayE2ETests(unittest.TestCase):
    def setUp(self):
        self.a = start_upstream()
        self.b = start_upstream()
        self.c = start_upstream()
        raw = base_config()
        raw["channels"][0]["base_url"] = self.url(self.a)
        raw["channels"][1]["base_url"] = self.url(self.b)
        raw["channels"][2]["base_url"] = self.url(self.c)
        raw["models"] = {"intent": intent_raw("shadow")}
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.config_path = root / "router.json"
        self.audit_path = root / "requests.jsonl"
        self.config_path.write_text(json.dumps(raw), encoding="utf-8")
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.httpd.app = App(  # type: ignore[attr-defined]
            parse_config(raw), config_path=self.config_path,
            audit_file=str(self.audit_path))
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    @staticmethod
    def url(server):
        return f"http://127.0.0.1:{server.server_address[1]}/v1"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        for server in (self.a, self.b, self.c):
            server.shutdown()
            server.server_close()
        self.tmp.cleanup()

    def test_invalid_messages_with_intent_off_still_reaches_client_error(self):
        req = Request(self.base + "/v1/chat/completions",
                      data=json.dumps({"model": "facet-auto", "messages": 123}).encode(),
                      headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urlopen(req, timeout=5) as response:
                self.assertLess(response.status, 500)
        except HTTPError as exc:
            self.assertLess(exc.code, 500)

    def test_classifier_probe_preserves_half_open_and_success_rate(self):
        from facet.gateway.core import ChannelState, StateStore, parse_config
        state = ChannelState("x")
        state.half_open = True
        state.note_attempt(1000, probe=True)
        self.assertTrue(state.half_open)
        state.note_tokens(100, 1000, internal=True)
        self.assertEqual(len(state.req_times), 0)
        self.assertEqual(len(state.tok_events), 0)
        self.assertEqual(len(state.internal_req_times), 1)
        self.assertEqual(len(state.internal_tok_events), 1)

        cfg = parse_config(base_config())
        store = StateStore(cfg)
        ranked = store._success_rate(state)
        self.assertAlmostEqual(ranked, store.RANK_SUCCESS_PRIOR)
        rate = type("R", (), {"rpm": 1, "rpd": None, "tpm": None, "tpd": None})()
        available, reason = state.available(1000, rate)
        self.assertFalse(available)
        self.assertEqual(reason, "rpm_cap")
        state.note_attempt(1001)
        self.assertFalse(state.half_open)

    def test_intent_hint_unavailable_for_protocol_is_not_applied(self):
        app = self.httpd.app  # type: ignore[attr-defined]
        # 删除 anthropic:cheap 后，Anthropic 请求即使分类建议 cheap 也不能
        # 静默回退到 default 却在审计中宣称使用了 cheap。
        original = app.config.routes.pop("anthropic:cheap", None)
        try:
            result = app._evaluate_intent(
                {"messages": [{"role": "user", "content": "请写测试"}]},
                "anthropic", "facet-auto", None, None, "", 20, "anthropic")
            self.assertEqual(result["hint"], "")
            self.assertIn("unavailable_for_protocol",
                          result["audit"]["route_source"])
        finally:
            if original is not None:
                app.config.routes["anthropic:cheap"] = original

    def test_classifier_failure_does_not_cool_shared_channel(self):
        app = self.httpd.app  # type: ignore[attr-defined]
        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        # 分类器与主请求共用 main-a，且显式模型名精确指向它。
        raw["channels"][0]["models"]["class-model"] = "class-on-main"
        raw["models"]["intent"]["classifier"] = "class-model"
        app.apply_config(raw, persist=True)
        before = app.store.states["main-a"].cooldown_until
        original = app._classifier_transport

        def broken(system, user, timeout, member=""):
            raise RuntimeError("simulated classifier outage")

        app._classifier_transport = broken  # type: ignore[method-assign]
        try:
            status, content, _ = self.chat("另一个用于验证共享渠道冷却的长消息", "cooldown-session")
            self.assertEqual((status, content), (200, "main-a-wire"))
            self.assertEqual(app.store.states["main-a"].cooldown_until, before)
        finally:
            app._classifier_transport = original  # type: ignore[method-assign]

    def chat(self, text, session=None, route=None):
        body = {"model": "facet-auto", "stream": False,
                "messages": [{"role": "user", "content": text}]}
        headers = {"Content-Type": "application/json"}
        if session:
            body["user"] = session
        if route:
            headers["X-Route"] = route
        before = len([r for r in self.audit_rows() if r.get("api") == "chat"])
        req = Request(self.base + "/v1/chat/completions",
                      data=json.dumps(body).encode(), headers=headers, method="POST")
        with urlopen(req, timeout=15) as response:
            data = json.loads(response.read())
            status, content = response.status, data["choices"][0]["message"]["content"]
        # 审计行由服务端线程在响应发出后落盘，慢机器上会晚于客户端返回。
        # 轮询直到本次新增的 chat 行出现且连续两次读数稳定，避免读到上一条
        # 请求（或半写入）的记录；返回本次新增的 chat 行，测试按内容断言。
        deadline = time.time() + 5
        last = -1
        while time.time() < deadline:
            chats = [r for r in self.audit_rows() if r.get("api") == "chat"]
            if len(chats) > before and len(chats) == last:
                return status, content, chats[before:]
            last = len(chats)
            time.sleep(0.02)
        chats = [r for r in self.audit_rows() if r.get("api") == "chat"]
        return status, content, chats[before:]

    def audit_rows(self):
        if not self.audit_path.exists():
            return []
        return [json.loads(line) for line in self.audit_path.read_text(
            encoding="utf-8").splitlines() if line.strip()]

    def test_shadow_then_on_and_failure_bypass(self):
        status, content, rows = self.chat("请为 parse 函数编写单元测试", "shadow-session")
        self.assertEqual((status, content), (200, "main-a-wire"))
        self.assertTrue(rows, "本次请求的审计行应已落盘")
        self.assertEqual(rows[-1]["intent_status"], "success")
        self.assertEqual(rows[-1]["intent_route"], "cheap")
        self.assertTrue(rows[-1]["route_source"].startswith("intent_shadow:"))
        self.assertEqual(rows[-1]["route"], "default")

        app = self.httpd.app  # type: ignore[attr-defined]
        raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        raw["models"]["intent"]["mode"] = "on"
        app.apply_config(raw, persist=True)
        status, content, rows = self.chat("请修复另一个模块里的失败测试", "on-session")
        self.assertEqual((status, content), (200, "main-b-wire"))
        self.assertTrue(rows, "本次请求的审计行应已落盘")
        self.assertEqual(rows[-1]["route"], "cheap")
        self.assertTrue(rows[-1]["route_source"].startswith("intent_on:"))

        self.c.class_status = 500  # type: ignore[attr-defined]
        # 清除熔断，确保本次真的走到失败上游；失败后主请求仍走 default。
        app.intent_router._circuit_until = 0.0
        status, content, rows = self.chat("第三个不同的长消息用于验证故障旁路", "fail-session")
        self.assertEqual((status, content), (200, "main-a-wire"))
        self.assertTrue(rows, "本次请求的审计行应已落盘")
        self.assertIn(rows[-1]["intent_status"], ("error", "upstream_error"))
        self.assertNotIn("请为 parse 函数编写单元测试",
                         self.audit_path.read_text(encoding="utf-8"))

        stats = app.intent_stats()
        self.assertGreaterEqual(stats["total"], 3)
        self.assertIn("success", stats["statuses"])

        req = Request(self.base + "/api/intent/stats", method="GET")
        with urlopen(req, timeout=5) as response:
            api_stats = json.loads(response.read())
        self.assertEqual(api_stats["total"], stats["total"])

        # 非法热更新必须被拒绝，且内存中的合法 on 配置不被覆盖。
        bad = json.loads(self.config_path.read_text(encoding="utf-8"))
        bad["models"]["intent"]["timeout"] = 0
        request = Request(
            self.base + "/api/config", data=json.dumps(bad).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with self.assertRaises(HTTPError) as caught:
            urlopen(request, timeout=5)
        self.assertEqual(caught.exception.code, 400)
        self.assertEqual(app.config.models.intent.mode, "on")
        self.assertGreaterEqual(app.config.models.intent.timeout, 1)


if __name__ == "__main__":
    unittest.main()
