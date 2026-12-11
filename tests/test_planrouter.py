"""Unit tests for channel cooldown detection, config validation and routing."""
from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError

from facet.gateway.core import (OPENAI, ANTHROPIC, FREE_CHANNEL_MACRO, StateStore,
                             body_has_vision, channel_takes_images,
                             load_config, open_with_proxy, parse_cooldown,
                             parse_config, vision_wire, wire_model)
from facet.gateway.keys import KeyStore, normalize_limits
from facet.gateway.server import (App, HealthProber, _SSEEventInspector,
                                  merge_secrets, unsupported_upstream_params,
                                  drop_unsupported_params)

BASE = {
    "listen": {"host": "127.0.0.1", "port": 8787},
    # sticky_minutes 显式开启：本文件覆盖粘滞/轮换语义，默认 0 的行为在
    # test_planrouter_billing 的 test_sticky_disabled_by_default 里锚定。
    "defaults": {"sticky_minutes": 30},
    "channels": [
        {
            "name": "plan-a", "protocol": "openai", "base_url": "http://127.0.0.1:9001",
            "models": {"auto": "model-a", "task-model": "wire-a"}, "priority": 10,
            "rate": {"rpm": 30},
        },
        {
            "name": "plan-b", "protocol": "openai", "base_url": "http://127.0.0.1:9002",
            "models": {"*": "*", "auto": "model-b"}, "priority": 20,
        },
        {
            "name": "free", "protocol": "openai", "base_url": "http://127.0.0.1:9003",
            "models": {"auto": "model-free"}, "priority": 30, "rate": {"rpm": 1},
        },
        {
            "name": "claude", "protocol": "anthropic", "base_url": "http://127.0.0.1:9004",
            "models": {"auto": "claude-sonnet-4-5"}, "priority": 5,
        },
    ],
    "routes": [
        {"name": "default", "protocol": "openai", "channels": ["plan-a", "plan-b", "free"]},
        {"name": "cheap", "protocol": "openai", "channels": ["free", "plan-b"]},
        {"name": "default", "protocol": "anthropic", "channels": ["claude"]},
    ],
}


def write_config(data: dict) -> Path:
    tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
    json.dump(data, tmp)
    tmp.close()
    return Path(tmp.name)


class CooldownTests(unittest.TestCase):
    def test_retry_after_seconds(self):
        quota, seconds, reason = parse_cooldown(
            429, {"Retry-After": "7200"}, b'{"error":"rate limit"}', 300, 168, now=1000,
        )
        self.assertTrue(quota)
        self.assertEqual(seconds, 7200.0)
        self.assertEqual(reason, "rate limit")

    def test_iso_reset_header(self):
        reset = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat().replace("+00:00", "Z")
        quota, seconds, _ = parse_cooldown(
            429, {"anthropic-ratelimit-unified-5h-reset": reset},
            b'{"error":{"type":"rate_limit_error"}}', 300, 168,
        )
        self.assertTrue(quota)
        self.assertAlmostEqual(seconds, 7200, delta=5)

    def test_quota_marker_uses_configured_default(self):
        quota, seconds, reason = parse_cooldown(
            400, {}, b'{"error":"usage limit reached"}', 300, 168,
        )
        self.assertTrue(quota)
        self.assertEqual(seconds, 18000.0)
        self.assertEqual(reason, "usage limit")

    def test_transient_5xx_is_short_and_half_open(self):
        quota, seconds, reason = parse_cooldown(500, {}, b"upstream exploded", 300, 168)
        self.assertFalse(quota)
        self.assertEqual(seconds, 30.0)
        self.assertTrue(reason.startswith("transient"))

    def test_success_is_not_cooled(self):
        self.assertEqual(parse_cooldown(200, {}, b"{}", 300, 168), (False, 0.0, ""))

    def test_cooldown_is_capped(self):
        _, seconds, _ = parse_cooldown(429, {"Retry-After": "999999"}, b"{}", 300, 6, now=1000)
        self.assertEqual(seconds, 6 * 3600)

    def test_not_found_cooldown(self):
        quota, seconds, reason = parse_cooldown(
            404, {}, b'{"error":"model not found"}', 300, 168, now=1000,
            not_found_hours=24,
        )
        self.assertTrue(quota)
        self.assertEqual(seconds, 86400.0)
        self.assertEqual(reason, "http_404_not_found")

    def test_not_found_cooldown_disabled_keeps_transient(self):
        quota, seconds, reason = parse_cooldown(
            404, {}, b'{"error":"model not found"}', 300, 168, now=1000,
        )
        self.assertFalse(quota)
        self.assertEqual(seconds, 30.0)
        self.assertEqual(reason, "transient_http_404")

    def test_model_api_unsupported_400_gets_long_model_cooldown(self):
        body = (b'{"error":{"code":"InvalidParameter","message":"The parameter '
                b'`model` specified in the request are not valid: the requested '
                b'model doubao-seed-translation-250915 does not support this api."}}')
        quota, seconds, reason = parse_cooldown(
            400, {}, body, 300, 168, now=1000, not_found_hours=24,
        )
        self.assertTrue(quota)
        self.assertEqual(seconds, 86400.0)
        self.assertEqual(reason, "model_api_unsupported")

    def test_context_length_exceeded_400_stays_transient(self):
        # "exceeded" also appears in plain request errors; it must not freeze
        # a healthy channel for hours (weak marker, verdict unchanged).
        body = (b'{"error":{"message":"This model\'s maximum context length '
                b'is 8192 tokens, context length exceeded"}}')
        quota, seconds, reason = parse_cooldown(400, {}, body, 300, 168)
        self.assertFalse(quota)
        self.assertEqual(seconds, 30.0)
        self.assertEqual(reason, "transient_http_400")

    def test_403_billing_address_is_not_quota(self):
        quota, seconds, reason = parse_cooldown(
            403, {}, b'{"error":"billing address is invalid"}', 300, 168)
        self.assertFalse(quota)
        self.assertEqual(seconds, 30.0)
        self.assertEqual(reason, "transient_http_403")

    def test_403_quota_word_is_quota(self):
        quota, seconds, reason = parse_cooldown(
            403, {}, b'{"error":"insufficient_quota: out of credits"}', 300, 168)
        self.assertTrue(quota)
        self.assertEqual(seconds, 18000.0)
        self.assertEqual(reason, "quota")

    def test_weak_marker_only_labels_429_reason(self):
        quota, seconds, reason = parse_cooldown(
            429, {"Retry-After": "60"}, b'{"error":"upstream overloaded"}',
            300, 168, now=1000,
        )
        self.assertTrue(quota)
        self.assertEqual(seconds, 60.0)
        self.assertEqual(reason, "overloaded")

    def test_unrelated_invalid_parameter_400_stays_transient(self):
        quota, seconds, reason = parse_cooldown(
            400, {}, b'{"error":{"message":"invalid parameter `messages`"}}',
            300, 168, now=1000, not_found_hours=24,
        )
        self.assertFalse(quota)
        self.assertEqual(seconds, 30.0)
        self.assertEqual(reason, "transient_http_400")

    def test_daily_429_cools_until_utc_midnight(self):
        # 2026-06-01 12:00 UTC -> 12h until the next UTC midnight.
        now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc).timestamp()
        quota, seconds, reason = parse_cooldown(
            429, {}, b'{"error":"free-models-per-day limit reached"}', 300, 168,
            now=now,
        )
        self.assertTrue(quota)
        self.assertAlmostEqual(seconds, 12 * 3600, delta=5)
        self.assertEqual(reason, "daily_quota_reset")

    def test_daily_429_chinese_marker(self):
        now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc).timestamp()
        quota, _, reason = parse_cooldown(
            429, {}, '{"error":"每日免费额度已用完"}'.encode("utf-8"), 300, 168,
            now=now, daily_hours=6,
        )
        self.assertTrue(quota)
        self.assertEqual(reason, "daily_quota_reset")

    def test_daily_429_fixed_hours(self):
        now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc).timestamp()
        quota, seconds, _ = parse_cooldown(
            429, {}, b'{"error":"daily quota exhausted"}', 300, 168,
            now=now, daily_hours=6,
        )
        self.assertTrue(quota)
        self.assertEqual(seconds, 6 * 3600)

    def test_daily_429_disabled_falls_back_to_default(self):
        now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc).timestamp()
        quota, seconds, reason = parse_cooldown(
            429, {}, b'{"error":"per-day limit reached"}', 300, 168,
            now=now, daily_hours=-1,
        )
        self.assertTrue(quota)
        self.assertEqual(seconds, 18000.0)
        self.assertEqual(reason, "http_429")

    def test_daily_429_retry_after_header_wins(self):
        now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc).timestamp()
        quota, seconds, _ = parse_cooldown(
            429, {"Retry-After": "600"}, b'{"error":"daily quota exhausted"}', 300, 168,
            now=now,
        )
        self.assertTrue(quota)
        self.assertEqual(seconds, 600.0)


class ConfigTests(unittest.TestCase):
    def test_load_and_env_secret(self):
        os.environ["PLANROUTER_TEST_KEY"] = "secret-value"
        try:
            data = json.loads(json.dumps(BASE))
            data["channels"][0]["api_key"] = "env:PLANROUTER_TEST_KEY"
            cfg = load_config(write_config(data))
            self.assertEqual(cfg.channel("plan-a").api_key, "secret-value")
            self.assertEqual(cfg.route(OPENAI, "cheap").channels, ("free", "plan-b"))
        finally:
            os.environ.pop("PLANROUTER_TEST_KEY", None)

    def test_new_default_fields(self):
        data = json.loads(json.dumps(BASE))
        cfg = load_config(write_config(data))
        self.assertEqual(cfg.defaults.not_found_cooldown_hours, 24)
        self.assertEqual(cfg.defaults.daily_429_cooldown_hours, 0)
        self.assertEqual(cfg.defaults.network_retries, 1)
        self.assertEqual(cfg.defaults.first_byte_timeout, 20)
        self.assertEqual(cfg.defaults.timeout, 120)
        data["defaults"] = {
            "not_found_cooldown_hours": 0,
            "daily_429_cooldown_hours": 12,
            "network_retries": 0,
            "first_byte_timeout": 15,
        }
        cfg = load_config(write_config(data))
        self.assertEqual(cfg.defaults.not_found_cooldown_hours, 0)
        self.assertEqual(cfg.defaults.daily_429_cooldown_hours, 12)
        self.assertEqual(cfg.defaults.network_retries, 0)
        self.assertEqual(cfg.defaults.first_byte_timeout, 15)

    def test_mixed_protocols_in_one_route_allowed(self):
        # P1-3: payloads are converted at the channel boundary, so a route may
        # chain channels speaking different wire protocols.
        data = json.loads(json.dumps(BASE))
        data["routes"][0]["channels"] = ["plan-a", "claude"]
        cfg = load_config(write_config(data))
        self.assertEqual(cfg.route("openai", "default").channels, ("plan-a", "claude"))

    def test_route_system_prompt_parsed(self):
        data = json.loads(json.dumps(BASE))
        data["routes"][0]["system_prompt"] = "Answer in Chinese."
        cfg = load_config(write_config(data))
        self.assertEqual(cfg.route("openai", "default").system_prompt, "Answer in Chinese.")
        self.assertEqual(cfg.route("openai", "cheap").system_prompt, "")

    def test_non_loopback_requires_gateway_key(self):
        data = json.loads(json.dumps(BASE))
        data["listen"] = {"host": "0.0.0.0", "port": 8787}
        with self.assertRaisesRegex(ValueError, "listen.api_key"):
            load_config(write_config(data))

    def test_missing_default_route_rejected(self):
        data = json.loads(json.dumps(BASE))
        data["routes"] = [r for r in data["routes"] if r["protocol"] != "anthropic"]
        with self.assertRaisesRegex(ValueError, "anthropic:default"):
            load_config(write_config(data))

    def test_channel_proxy(self):
        data = json.loads(json.dumps(BASE))
        cfg = load_config(write_config(data))
        self.assertEqual(cfg.channel("plan-a").proxy, "")
        data["channels"][0]["proxy"] = "env:PLANROUTER_TEST_PROXY"
        os.environ["PLANROUTER_TEST_PROXY"] = "http://127.0.0.1:7890"
        try:
            cfg = load_config(write_config(data))
            self.assertEqual(cfg.channel("plan-a").proxy,
                             "http://127.0.0.1:7890")
        finally:
            os.environ.pop("PLANROUTER_TEST_PROXY", None)
        data["channels"][0]["proxy"] = "socks5://127.0.0.1:7890"
        with self.assertRaisesRegex(ValueError, "proxy"):
            load_config(write_config(data))


class OpenWithProxyTests(unittest.TestCase):
    def test_empty_proxy_keeps_plain_urlopen(self):
        with mock.patch("facet.gateway.core.urlopen") as fake:
            fake.return_value = "resp"
            self.assertEqual(open_with_proxy("req", 5), "resp")
        fake.assert_called_once_with("req", timeout=5)

    def test_proxy_builds_opener(self):
        captured = {}

        class FakeOpener:
            def open(self, req, timeout):
                captured["timeout"] = timeout
                return "resp"

        def fake_build_opener(handler):
            captured["proxies"] = handler.proxies
            return FakeOpener()

        with mock.patch("facet.gateway.core.build_opener", fake_build_opener):
            self.assertEqual(
                open_with_proxy("req", 7, "http://127.0.0.1:7890"), "resp")
        self.assertEqual(captured["timeout"], 7)
        self.assertEqual(
            captured["proxies"],
            {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"})


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.cfg = load_config(write_config(BASE))
        self.store = StateStore(self.cfg)
        self.now = time.time()

    def test_order_follows_priority(self):
        candidates, route = self.store.pick(OPENAI, "default", "auto", None, self.now)
        self.assertEqual([c.name for c, _ in candidates], ["plan-a", "plan-b", "free"])
        self.assertEqual(route.name, "default")

    def test_wire_name_mapping(self):
        self.assertEqual(wire_model(self.cfg.channel("plan-a"), "task-model"), "wire-a")
        self.assertEqual(wire_model(self.cfg.channel("plan-b"), "anything"), "anything")
        self.assertIsNone(wire_model(self.cfg.channel("plan-a"), "unknown-model"))

    def test_cooling_channel_is_skipped(self):
        self.store.states["plan-a"].mark_cooldown(5 * 3600, "quota", self.now)
        candidates, _ = self.store.pick(OPENAI, "default", "auto", None, self.now)
        self.assertEqual([c.name for c, _ in candidates], ["plan-b", "free"])
        snap = self.store.snapshot(self.now)["channels"]["plan-a"]
        self.assertTrue(snap["cooling"])
        self.assertAlmostEqual(snap["cooling_seconds"], 5 * 3600, delta=1)

    def test_half_open_probe_allowed_after_transient_error(self):
        self.store.states["plan-a"].mark_cooldown(30, "transient", self.now, half_open=True)
        ok, why = self.store.states["plan-a"].available(self.now, self.cfg.channel("plan-a").rate)
        self.assertTrue(ok)
        self.assertEqual(why, "half_open_probe")

    def test_rpm_cap_excludes_channel(self):
        state = self.store.states["free"]
        state.note_attempt(self.now)
        ok, why = state.available(self.now, self.cfg.channel("free").rate)
        self.assertFalse(ok)
        self.assertEqual(why, "rpm_cap")

    def test_sticky_session_moves_channel_to_front(self):
        self.store.bind_session("session-1", "plan-b", self.now)
        candidates, _ = self.store.pick(OPENAI, "default", "auto", "session-1", self.now)
        self.assertEqual(candidates[0][0].name, "plan-b")

    def test_sticky_session_expires(self):
        self.store.bind_session("old", "plan-b", self.now - 3600)
        self.assertIsNone(self.store.session_channel("old", self.now))

    def test_sticky_session_does_not_renew(self):
        # 绝对过期：同一渠道反复成功也不延长绑定，30 分钟后让会话重新参与
        # 轮换（活跃长会话不得永久钉死一个渠道）。
        self.store.bind_session("s", "plan-b", self.now)
        self.store.bind_session("s", "plan-b", self.now + 1200)  # 窗口内再命中
        self.assertEqual(self.store.session_channel("s", self.now + 1799), "plan-b")
        self.assertIsNone(self.store.session_channel("s", self.now + 1801))

    def test_sticky_session_rebind_resets_window(self):
        # 换渠道（failover/烧量切换）重新起算窗口，新渠道保住完整缓存亲和期。
        self.store.bind_session("s", "plan-b", self.now)
        self.store.bind_session("s", "plan-a", self.now + 1200)
        self.assertEqual(self.store.session_channel("s", self.now + 2999), "plan-a")
        self.assertIsNone(self.store.session_channel("s", self.now + 3001))

    def test_sticky_binding_survives_concurrent_writers(self):
        # bind_session 在 server 侧于 store.lock 之外被调用：并发同会话的
        # 晚到回调必须整体替换绑定（持锁），不得撕裂 dict 或抛异常。
        errors = []

        def worker(name):
            try:
                for i in range(100):
                    self.store.bind_session("race", name, self.now + i)
                    self.store.session_channel("race", self.now + i)
            except Exception as exc:  # pragma: no cover - 竞态冒烟
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(n,))
                   for n in ("plan-a", "plan-b", "free")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertIn(self.store.session_channel("race", self.now),
                      {"plan-a", "plan-b", "free"})

    def test_internal_auto_skips_non_chat_default_and_cools_siblings(self):
        data = json.loads(json.dumps(BASE))
        data["channels"][0]["models"] = {
            "auto": "hitem3d-2-0-251223",
            "hitem3d-2-0-251223": "hitem3d-2-0-251223",
            "doubao-seed-translation-250915": "doubao-seed-translation-250915",
            "glm-5.4": "glm-5.4",
        }
        store = StateStore(load_config(write_config(data)))
        now = time.time()
        candidates, _ = store.pick(OPENAI, "default", "auto", None, now)
        plan_a = next(wire for channel, wire in candidates if channel.name == "plan-a")
        self.assertEqual(plan_a, "glm-5.4")
        state = store.states["plan-a"]
        state.mark_cooldown(3600, "model_api_unsupported", now,
                            per_model=True, wire="glm-5.4")
        candidates, _ = store.pick(OPENAI, "default", "facet-free", None, now)
        self.assertNotIn("plan-a", [c.name for c, _ in candidates])

    def test_cheap_route_and_model_filter(self):
        candidates, _ = self.store.pick(OPENAI, "cheap", "auto", None, self.now)
        self.assertEqual([c.name for c, _ in candidates], ["free", "plan-b"])
        candidates, _ = self.store.pick(OPENAI, "default", "task-model", None, self.now)
        self.assertEqual([c.name for c, _ in candidates], ["plan-a"])
        self.assertEqual(candidates[0][1], "wire-a")
        # 未知模型名默认拒绝（fallback_unknown=False）：指定了模型名的
        # 请求匹配不上渠道就空手而归，绝不换模型——保底只属于内部名。
        candidates, _ = self.store.pick(OPENAI, "default", "gpt-5.1-codex", None, self.now)
        self.assertEqual([c.name for c, _ in candidates], [])
        # 冷却的显式渠道没有同名渠道可转移时，不再降级到链内
        # auto/通配符渠道：指定了模型名的请求宁可如实失败也不换模型。
        self.store.states["plan-a"].mark_cooldown(3600, "quota", self.now)
        candidates, _ = self.store.pick(OPENAI, "default", "task-model", None, self.now)
        self.assertEqual([c.name for c, _ in candidates], [])


class CrossProtocolSkipTests(unittest.TestCase):
    """Routes only dispatch channels speaking the route's own protocol.

    Locks in actual scheduling behavior: parse_config accepts an explicit
    cross-protocol channel name inside a route, but Router.pick skips it at
    scheduling time instead of converting the payload at the channel
    boundary — so one wire dialect flows through a route end to end.
    """

    def setUp(self):
        data = json.loads(json.dumps(BASE))
        # claude (anthropic, priority 5) sits inside the openai route;
        # plan-a (openai) sits inside the anthropic route.
        data["routes"][0]["channels"] = ["plan-a", "claude", "plan-b", "free"]
        data["routes"][2]["channels"] = ["claude", "plan-a"]
        self.cfg = load_config(write_config(data))
        self.store = StateStore(self.cfg)

    def test_openai_route_skips_anthropic_channel(self):
        candidates, _ = self.store.pick(OPENAI, "default", "auto", None, time.time())
        self.assertEqual([c.name for c, _ in candidates], ["plan-a", "plan-b", "free"])

    def test_anthropic_route_skips_openai_channel(self):
        candidates, _ = self.store.pick("anthropic", "default", "auto", None, time.time())
        self.assertEqual([c.name for c, _ in candidates], ["claude"])


class ModelLevelCooldownTests(unittest.TestCase):
    """A model's allowance is not the channel's: its siblings stay usable."""

    def setUp(self):
        self.cfg = load_config(write_config(BASE))
        self.store = StateStore(self.cfg)
        self.now = time.time()

    def test_model_cooldown_keeps_the_channel_open(self):
        state = self.store.states["plan-a"]
        state.mark_cooldown(3600, "http_429", self.now,
                            per_model=True, wire="wire-a")
        ok, _ = state.available(self.now, self.cfg.channel("plan-a").rate)
        self.assertTrue(ok)
        self.assertFalse(state.model_available(self.now, "wire-a"))
        self.assertTrue(state.model_available(self.now, "model-a"))
        snap = self.store.snapshot(self.now)["channels"]["plan-a"]
        self.assertFalse(snap["cooling"])
        self.assertEqual(snap["model_cooldowns"], {"wire-a": 3600.0})

    def test_route_falls_through_to_the_next_channel(self):
        # facet-cheap's chain starts at 'free'; only free's model is out of
        # allowance, so the next channel in the chain must take over.
        self.store.states["free"].mark_cooldown(
            3600, "http_429", self.now, per_model=True, wire="model-free")
        candidates, _ = self.store.pick(OPENAI, "cheap", "auto", None, self.now)
        self.assertEqual([c.name for c, _ in candidates], ["plan-b"])

    def test_exact_model_cooling_fails_without_substitute(self):
        # 模型级冷却同理：没有其他渠道映射该名字时如实返回空候选，
        # 不再借链内其他渠道的 auto 模型顶班。
        self.store.states["plan-a"].mark_cooldown(
            3600, "http_404_not_found", self.now, per_model=True, wire="wire-a")
        candidates, _ = self.store.pick(OPENAI, "default", "task-model", None, self.now)
        self.assertEqual([c.name for c, _ in candidates], [])

    def test_success_clears_only_the_served_model(self):
        state = self.store.states["plan-a"]
        state.mark_cooldown(3600, "http_429", self.now,
                            per_model=True, wire="wire-a")
        state.mark_cooldown(3600, "http_429", self.now,
                            per_model=True, wire="model-a")
        state.mark_success(10, self.now, "wire-a")
        self.assertTrue(state.model_available(self.now, "wire-a"))
        self.assertFalse(state.model_available(self.now, "model-a"))


class WeightedOrderTests(unittest.TestCase):
    """lb_strategy="weighted": score-ranked candidates, chain order for ties."""

    def setUp(self):
        data = {**BASE, "defaults": {**BASE["defaults"], "lb_strategy": "weighted"}}
        self.cfg = load_config(write_config(data))
        self.store = StateStore(self.cfg)
        self.now = time.time()

    def candidates(self, route="default", model="auto", session=None):
        pairs, _ = self.store.pick(OPENAI, route, model, session, self.now)
        return [c.name for c, _ in pairs]

    def test_idle_channels_keep_chain_order(self):
        # Zero history everywhere: identical ranks, stable sort keeps the
        # configured order — the prior never demotes an unknown channel.
        self.assertEqual(self.candidates(), ["plan-a", "plan-b", "free"])

    def test_consecutive_errors_sink_a_channel(self):
        self.store.states["plan-a"].consecutive_errors = 3
        self.assertEqual(self.candidates(), ["plan-b", "free", "plan-a"])

    def test_high_latency_sinks_a_channel(self):
        self.store.states["plan-b"].record_latency(9.0)
        self.assertEqual(self.candidates(), ["plan-a", "free", "plan-b"])

    def test_expired_transient_failure_still_sinks_a_channel(self):
        # Cooldown long gone, but failed_requests + consecutive_errors keep
        # the pair ranked below its healthy siblings.
        self.store.states["plan-a"].mark_cooldown(30, "transient_http_502",
                                                  self.now - 60)
        self.assertEqual(self.candidates(), ["plan-b", "free", "plan-a"])

    def test_route_level_lb_overrides_the_default(self):
        routes = [dict(r) for r in BASE["routes"]]
        routes[1]["lb"] = "order"  # the cheap route
        data = {**BASE, "defaults": {"lb_strategy": "weighted"}, "routes": routes}
        store = StateStore(load_config(write_config(data)))
        store.states["plan-b"].record_latency(9.0)
        pairs, _ = store.pick(OPENAI, "cheap", "auto", None, self.now)
        self.assertEqual([c.name for c, _ in pairs], ["free", "plan-b"])

    def test_sticky_session_still_pinned_to_front(self):
        self.store.bind_session("s1", "plan-b", self.now)
        self.assertEqual(self.candidates(session="s1")[0], "plan-b")

    def test_invalid_strategy_is_rejected(self):
        with self.assertRaises(ValueError):
            load_config(write_config({**BASE, "defaults": {"lb_strategy": "random"}}))


class HealthProberTests(unittest.TestCase):
    """Background probes lift transient cooldowns; window-bound ones stay put."""

    def setUp(self):
        data = {**BASE, "defaults": {"lb_strategy": "weighted",
                                     "probe_interval_seconds": 30}}
        self.cfg = load_config(write_config(data))
        self.app = App(self.cfg)
        self.now = time.time()
        self.seen: list[str] = []
        self.results: dict[str, bool] = {}

    def prober(self, interval: float = 5.0) -> HealthProber:
        def probe(channel):
            self.seen.append(channel.name)
            return self.results.get(channel.name, True)
        return HealthProber(self.app, interval, probe_fn=probe)

    def test_transient_cooldown_is_cleared_by_probe(self):
        self.app.store.states["plan-a"].mark_cooldown(120, "transient_http_503", self.now)
        self.prober()._cycle()
        self.assertEqual(self.seen, ["plan-a"])
        state = self.app.store.states["plan-a"]
        self.assertEqual(state.cooldown_until, 0.0)
        self.assertEqual(state.reason, "")
        self.assertFalse(state.half_open)

    def test_quota_and_window_cooldowns_are_never_probed(self):
        self.app.store.states["plan-a"].mark_cooldown(3600, "quota", self.now)
        self.app.store.states["plan-b"].mark_cooldown(7200, "plan_default_exhausted", self.now)
        self.app.store.states["free"].mark_cooldown(3600, "daily_quota_reset", self.now)
        self.prober()._cycle()
        self.assertEqual(self.seen, [])

    def test_long_freeze_and_half_open_are_left_to_the_timer(self):
        self.app.store.states["plan-a"].mark_cooldown(900, "transient_http_503", self.now)
        self.app.store.states["plan-b"].mark_cooldown(120, "transient_http_503",
                                                      self.now, half_open=True)
        self.prober()._cycle()
        self.assertEqual(self.seen, [])

    def test_failed_probes_back_off_exponentially(self):
        self.results["plan-a"] = False
        self.app.store.states["plan-a"].mark_cooldown(120, "transient_http_503", self.now)
        prober = self.prober()
        prober._cycle()
        self.assertEqual(self.seen, ["plan-a"])
        self.assertGreater(prober._deferred["plan-a"], time.time() + 20)
        prober._deferred["plan-a"] = time.time() - 1  # expire the backoff
        prober._cycle()
        self.assertEqual(self.seen.count("plan-a"), 2)
        self.assertGreater(prober._deferred["plan-a"], time.time() + 50)

    def test_success_resets_backoff_state(self):
        self.results["plan-a"] = False
        self.app.store.states["plan-a"].mark_cooldown(120, "transient_http_503", self.now)
        prober = self.prober()
        prober._cycle()
        prober._deferred["plan-a"] = time.time() - 1
        self.results["plan-a"] = True
        prober._cycle()
        self.assertEqual(self.app.store.states["plan-a"].cooldown_until, 0.0)
        self.assertNotIn("plan-a", prober._deferred)
        self.assertNotIn("plan-a", prober._attempts)


class UnsupportedParamTests(unittest.TestCase):
    """上游 400 拒收未知参数：学习、剥离并在同渠道重试一次。"""

    def test_parse_nvidia_style_error(self):
        excerpt = ('{"message":"Validation: Unsupported parameter(s): `reasoning`",'
                   '"type":"Bad Request","code":400}')
        self.assertEqual(unsupported_upstream_params(400, excerpt), {"reasoning"})
        self.assertEqual(
            unsupported_upstream_params(400, "Unsupported parameter(s): `temperature`, `top_p`"),
            {"temperature", "top_p"})
        # 无关 400 / 非 400 不得误判
        self.assertEqual(unsupported_upstream_params(400, "invalid api key"), set())
        self.assertEqual(unsupported_upstream_params(429, "Unsupported parameter(s): `x`"), set())

    def test_reasoning_effort_is_preserved_when_possible(self):
        payload = {"reasoning": {"effort": "xhigh"}, "messages": []}
        drop_unsupported_params(payload, {"reasoning"})
        self.assertNotIn("reasoning", payload)
        self.assertEqual(payload["reasoning_effort"], "high")  # xhigh 降档
        # 上游连 reasoning_effort 也拒收时不再转换
        payload = {"reasoning": {"effort": "high"}}
        drop_unsupported_params(payload, {"reasoning", "reasoning_effort"})
        self.assertNotIn("reasoning", payload)
        self.assertNotIn("reasoning_effort", payload)

    def test_400_triggers_one_same_channel_retry_and_learns(self):
        app = App(load_config(write_config(BASE)))
        channel = app.config.channel("plan-a")
        err_body = ('{"message":"Validation: Unsupported parameter(s): `reasoning`"}')

        calls = []

        def opener(req, *args, **kwargs):
            calls.append(json.loads(req.data.decode("utf-8")))
            if len(calls) == 1:
                raise HTTPError(channel.base_url + "/v1/chat/completions", 400,
                                "bad", {}, io.BytesIO(err_body.encode()))
            return _StreamResp([b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n',
                                 b"data: [DONE]\n\n"])

        body = {"messages": [{"role": "user", "content": "hi"}],
                "reasoning": {"effort": "high"}, "stream": True}
        h = _DropHandler(fail_after=99)
        with mock.patch("facet.gateway.server.open_with_proxy", side_effect=opener):
            with mock.patch.object(app, "record_usage"):
                result = app._forward(h, OPENAI, channel, "wire-a", body, 0, False)
        self.assertIsNone(result)
        self.assertEqual(len(calls), 2)
        self.assertIn("reasoning", calls[0])
        self.assertNotIn("reasoning", calls[1])
        self.assertEqual(calls[1]["reasoning_effort"], "high")
        # 学习结果按渠道+模型记录
        self.assertIn("reasoning", app._unsupported_params[("plan-a", "wire-a")])

        # 下一个请求直接不带 reasoning（只发一次请求）
        calls.clear()
        with mock.patch("facet.gateway.server.open_with_proxy", side_effect=opener):
            with mock.patch.object(app, "record_usage"):
                app._forward(h, OPENAI, channel, "wire-a", body, 0, False)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("reasoning", calls[0])

    def test_unrelated_400_does_not_retry(self):
        app = App(load_config(write_config(BASE)))
        channel = app.config.channel("plan-a")
        err = HTTPError(channel.base_url, 400, "bad", {},
                        io.BytesIO(b'{"error":{"message":"bad model"}}'))
        calls = []

        def opener(*a, **k):
            calls.append(1)
            raise err

        with mock.patch("facet.gateway.server.open_with_proxy", side_effect=opener):
            status, reason, _ = app._forward(
                None, OPENAI, channel, "wire-a", {"messages": []}, 0, False)
        self.assertEqual(status, 400)
        self.assertEqual(len(calls), 1)

    def test_channel_first_byte_timeout_override(self):
        raw = json.loads(json.dumps(BASE))
        raw["channels"][0]["first_byte_timeout"] = 45
        config = parse_config(raw)
        self.assertEqual(config.channel("plan-a").first_byte_timeout, 45)
        raw["channels"][0]["first_byte_timeout"] = 0
        self.assertEqual(parse_config(raw).channel("plan-a").first_byte_timeout, 0)


class ModelScopedFailureTests(unittest.TestCase):
    """HTTP failures: a model allowance cools that model, billing the channel."""

    def setUp(self):
        self.app = App(load_config(write_config(BASE)))
        self.channel = self.app.config.channel("plan-a")

    def forward(self, status, body, headers=None):
        err = HTTPError(self.channel.base_url + "/v1/chat/completions", status,
                        "boom", headers or {}, io.BytesIO(body.encode()))
        with mock.patch("facet.gateway.server.open_with_proxy", side_effect=err):
            return self.app._forward(None, OPENAI, self.channel, "wire-a",
                                     {"messages": []}, 0, False)

    def test_quota_429_cools_only_that_model(self):
        status, _, _ = self.forward(429, '{"error":"rate limit exceeded"}')
        self.assertEqual(status, 429)
        state = self.app.store.states["plan-a"]
        now = time.time()
        self.assertTrue(state.available(now, self.channel.rate)[0])
        self.assertFalse(state.model_available(now, "wire-a"))
        self.assertTrue(state.model_available(now, "model-a"))

    def test_model_api_unsupported_400_cools_only_that_model(self):
        status, reason, seconds = self.forward(
            400,
            '{"error":{"code":"InvalidParameter","message":"The parameter `model` '
            'specified in the request are not valid: the requested model wire-a '
            'does not support this api."}}')
        self.assertEqual(status, 400)
        self.assertEqual(reason, "model_api_unsupported")
        self.assertEqual(seconds, 86400.0)
        state = self.app.store.states["plan-a"]
        now = time.time()
        self.assertTrue(state.available(now, self.channel.rate)[0])
        self.assertFalse(state.model_available(now, "wire-a"))
        self.assertTrue(state.model_available(now, "model-a"))

    def test_account_out_of_credit_cools_the_channel(self):
        self.forward(
            429,
            '{"error":{"type":"insufficient_quota","message":"You exceeded your current quota"}}')
        state = self.app.store.states["plan-a"]
        now = time.time()
        self.assertFalse(state.available(now, self.channel.rate)[0])
        self.assertTrue(state.cooldown_until > now)

    def test_free_quota_403_cools_only_that_model(self):
        # A vendor withdrawing one model's free grant says "Free quota
        # exhausted ... use free tier only" — the body also matches
        # insufficient_quota, but only the model is out, not the account.
        self.forward(
            403,
            '{"error":{"type":"insufficient_quota","message":'
            '"Free quota exhausted, please use free tier only"}}')
        state = self.app.store.states["plan-a"]
        now = time.time()
        self.assertTrue(state.available(now, self.channel.rate)[0])
        self.assertFalse(state.model_available(now, "wire-a"))
        self.assertTrue(state.model_available(now, "model-a"))

    def test_free_substitute_skips_non_chat_and_cooling_models(self):
        data = json.loads(json.dumps(BASE))
        data["channels"][0]["tier"] = "free"
        data["channels"][0]["per_model_quota"] = True
        data["channels"][0]["free_quota"] = {"tokens": 1_000_000}
        data["channels"][0]["models"] = {
            "auto": "hitem3d-2-0-251223",
            "hitem3d-2-0-251223": "hitem3d-2-0-251223",
            "doubao-seed-translation-250915": "doubao-seed-translation-250915",
            "glm-5.4": "glm-5.4",
            "deepseek-v4-flash": "deepseek-v4-flash",
        }
        app = App(load_config(write_config(data)))
        channel = app.config.channel("plan-a")
        self.assertEqual(app._free_channel_substitute(
            channel, "hitem3d-2-0-251223"), "glm-5.4")
        app.store.states[channel.name].mark_cooldown(
            3600, "model_api_unsupported", time.time(),
            per_model=True, wire="glm-5.4")
        self.assertEqual(app._free_channel_substitute(
            channel, "hitem3d-2-0-251223"), "deepseek-v4-flash")

    def test_per_model_quota_channel_cools_only_the_model(self):
        # 百炼 / 火山引擎 hand every model its own allowance: a plain
        # insufficient_quota then belongs to that model, not the account.
        data = json.loads(json.dumps(BASE))
        data["channels"][0]["per_model_quota"] = True
        self.app = App(load_config(write_config(data)))
        self.channel = self.app.config.channel("plan-a")
        self.forward(
            403,
            '{"error":{"type":"insufficient_quota","message":"quota exceeded"}}')
        state = self.app.store.states["plan-a"]
        now = time.time()
        self.assertTrue(state.available(now, self.channel.rate)[0])
        self.assertFalse(state.model_available(now, "wire-a"))
        self.assertTrue(state.model_available(now, "model-a"))


class PlanWindowCooldownTests(unittest.TestCase):
    """A 429 on a plan whose vendor window already reads exhausted cools the
    channel until that window resets, not for the fixed five minutes."""

    def setUp(self):
        self.app = App(load_config(write_config(BASE)))
        self.channel = self.app.config.channel("plan-a")
        self.now = time.time()

    def bind(self, plan):
        self.app.subscriptions = [{"plan": "agentplan", "channels": ["plan-a"]}]
        with mock.patch.object(App, "plan_for", return_value=plan):
            err = HTTPError(self.channel.base_url + "/v1/chat/completions", 429,
                            "boom", {}, io.BytesIO(b'{"error":"quota exceeded"}'))
            with mock.patch("facet.gateway.server.open_with_proxy", side_effect=err):
                return self.app._forward(None, OPENAI, self.channel, "wire-a",
                                         {"messages": []}, 0, False)

    def test_exhausted_window_extends_to_reset(self):
        status, reason, seconds = self.bind({
            "kind": "agent",
            "windows": [{"level": "monthly", "quota": 100, "used": 100,
                         "reset_ts": self.now + 40 * 3600}],
        })
        self.assertEqual(status, 429)
        self.assertEqual(reason, "plan_monthly_exhausted")
        self.assertAlmostEqual(seconds, 40 * 3600, delta=5)
        state = self.app.store.states["plan-a"]
        now = time.time()
        self.assertFalse(state.available(now, self.channel.rate)[0])
        self.assertEqual(state.reason, "plan_monthly_exhausted")

    def test_longest_exhausted_window_wins(self):
        status, reason, seconds = self.bind({
            "kind": "agent",
            "windows": [{"level": "five_hour", "quota": 10, "used": 10,
                         "reset_ts": self.now + 3600},
                        {"level": "monthly", "quota": 100, "used": 100,
                         "reset_ts": self.now + 40 * 3600}],
        })
        self.assertEqual(reason, "plan_monthly_exhausted")
        self.assertAlmostEqual(seconds, 40 * 3600, delta=5)

    def test_window_with_room_keeps_model_level_cooldown(self):
        status, reason, seconds = self.bind({
            "kind": "agent",
            "windows": [{"level": "monthly", "quota": 100, "used": 10,
                         "reset_ts": self.now + 40 * 3600}],
        })
        self.assertEqual(reason, "quota")
        self.assertAlmostEqual(seconds, 18000.0, delta=5)
        state = self.app.store.states["plan-a"]
        now = time.time()
        self.assertTrue(state.available(now, self.channel.rate)[0])
        self.assertFalse(state.model_available(now, "wire-a"))

    def test_percent_window_and_stale_reset_ignored(self):
        status, reason, seconds = self.bind({
            "kind": "coding",
            "windows": [{"level": "monthly", "percent": 100.0,
                         "reset_ts": self.now - 5},
                        {"level": "five_hour", "percent": 30.0}],
        })
        self.assertEqual(reason, "quota")
        self.assertAlmostEqual(seconds, 18000.0, delta=5)

    def test_garbage_reset_timestamp_ignored(self):
        # 超出窗口上限（45 天）的重置点是上游单位错乱（毫秒当秒），不据此冷却。
        status, reason, seconds = self.bind({
            "kind": "agent",
            "windows": [{"level": "monthly", "quota": 100, "used": 100,
                         "reset_ts": self.now + 100 * 24 * 3600}],
        })
        self.assertEqual(reason, "quota")
        self.assertAlmostEqual(seconds, 18000.0, delta=5)


class VisionRoutingTests(unittest.TestCase):
    """Image-bearing requests only reach channels that can take them."""

    def setUp(self):
        data = json.loads(json.dumps(BASE))
        data["channels"][0]["vision"] = False                 # plan-a: text-only
        data["channels"][1]["vision"] = True                  # plan-b: declared capable
        data["channels"][2]["models"]["vision"] = "model-vl"  # free: extra mapping
        data["channels"][2]["vision_model"] = "model-vl"      # free: re-points images
        self.app = App(load_config(write_config(data)))
        self.image_body = {"messages": [{"role": "user", "content": [
            {"type": "text", "text": "what is this"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
        ]}]}

    def route_image(self):
        candidates, _ = self.app.store.pick(OPENAI, "default", "auto", None, time.time())
        candidates = [(channel, vision_wire(channel, wire))
                      for channel, wire in candidates]
        return self.app._apply_vision_filter(candidates)

    def test_image_request_skips_text_only_channel(self):
        candidates, skipped = self.route_image()
        self.assertEqual([c.name for c, _ in candidates], ["plan-b", "free"])
        self.assertEqual(skipped, [{"channel": "plan-a", "wire_model": "model-a",
                                    "reason": "channel_text_only"}])

    def test_vision_model_replaces_auto_mapping(self):
        candidates, _ = self.route_image()
        self.assertEqual([wire for _, wire in candidates], ["model-b", "model-vl"])

    def test_text_request_keeps_full_chain_and_auto_mapping(self):
        # The handler consults the filter only for image-bearing requests;
        # a text request flows through pick untouched, text-only channels
        # included (vision only gates multimodal traffic).
        candidates, _ = self.app.store.pick(OPENAI, "default", "auto", None, time.time())
        self.assertEqual([c.name for c, _ in candidates],
                         ["plan-a", "plan-b", "free"])
        self.assertEqual([wire for _, wire in candidates],
                         ["model-a", "model-b", "model-free"])
        self.assertFalse(channel_takes_images(
            self.app.config.channel("plan-a"), "model-a"))
        self.assertTrue(channel_takes_images(
            self.app.config.channel("free"), "model-free"))

    def test_vision_list_restricts_by_wire_model(self):
        data = json.loads(json.dumps(BASE))
        data["channels"][0]["vision"] = ["wire-a"]
        cfg = load_config(write_config(data))
        channel = cfg.channel("plan-a")
        self.assertTrue(channel_takes_images(channel, "wire-a"))
        self.assertFalse(channel_takes_images(channel, "other"))

    def test_anthropic_blocks_detected_as_vision(self):
        self.assertTrue(body_has_vision({"messages": [
            {"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "data": "AAAA"}}]}]}))
        self.assertTrue(body_has_vision({"messages": [
            {"role": "user", "content": [
                {"type": "text", "text": "read this"},
                {"type": "document", "source": {}}]}]}))
        self.assertFalse(body_has_vision({"messages": [
            {"role": "user", "content": [{"type": "text", "text": "hi"}]}]}))
        self.assertFalse(body_has_vision({"messages": [
            {"role": "user", "content": "plain string"}]}))

    def test_vision_config_validation(self):
        data = json.loads(json.dumps(BASE))
        data["channels"][0]["vision"] = "yes"
        with self.assertRaisesRegex(ValueError, "vision"):
            load_config(write_config(data))
        data["channels"][0]["vision"] = []
        with self.assertRaisesRegex(ValueError, "vision 列表"):
            load_config(write_config(data))
        data["channels"][0]["vision"] = False
        data["channels"][0]["vision_model"] = "vl"
        with self.assertRaisesRegex(ValueError, "冲突"):
            load_config(write_config(data))


class ReasoningEffortConfigTests(unittest.TestCase):
    """forward_reasoning_effort / channel.reasoning_effort 的解析与校验。"""

    def test_defaults_flag_parses_and_defaults_off(self):
        self.assertFalse(parse_config(BASE).defaults.forward_reasoning_effort)
        data = json.loads(json.dumps(BASE))
        data["defaults"] = {"forward_reasoning_effort": True}
        self.assertTrue(parse_config(data).defaults.forward_reasoning_effort)

    def test_defaults_flag_must_be_bool(self):
        data = json.loads(json.dumps(BASE))
        data["defaults"] = {"forward_reasoning_effort": "on"}
        with self.assertRaisesRegex(ValueError, "forward_reasoning_effort"):
            parse_config(data)

    def test_channel_three_state_parses(self):
        data = json.loads(json.dumps(BASE))
        data["channels"][0]["reasoning_effort"] = True
        data["channels"][1]["reasoning_effort"] = False
        cfg = parse_config(data)
        self.assertIs(cfg.channel("plan-a").reasoning_effort, True)
        self.assertIs(cfg.channel("plan-b").reasoning_effort, False)
        self.assertIsNone(cfg.channel("free").reasoning_effort)  # 缺省 = 自动

    def test_channel_value_must_be_bool(self):
        data = json.loads(json.dumps(BASE))
        data["channels"][0]["reasoning_effort"] = "auto"
        with self.assertRaisesRegex(ValueError, "reasoning_effort"):
            parse_config(data)


class MergeSecretsTests(unittest.TestCase):
    """UI 编辑器按白名单组装渠道对象提交；手写的未知字段必须继承。"""

    def test_reasoning_effort_false_survives_editor_save(self):
        old = {"channels": [{"name": "plan-a", "base_url": "http://x",
                             "reasoning_effort": False,
                             "api_key": "sk-old"}]}
        # 编辑器提交对象不带 reasoning_effort（白名单组装），也不带 key
        new = {"channels": [{"name": "plan-a", "base_url": "http://y"}]}
        merged = merge_secrets(new, old)["channels"][0]
        self.assertIs(merged["reasoning_effort"], False)  # false 不会被误当缺席
        self.assertEqual(merged["base_url"], "http://y")
        self.assertEqual(merged["api_key"], "sk-old")

    def test_absent_reasoning_effort_stays_absent(self):
        old = {"channels": [{"name": "plan-a", "base_url": "http://x"}]}
        new = {"channels": [{"name": "plan-a", "base_url": "http://y"}]}
        merged = merge_secrets(new, old)["channels"][0]
        self.assertNotIn("reasoning_effort", merged)

    def test_first_byte_timeout_survives_editor_save(self):
        old = {"channels": [{"name": "plan-a", "base_url": "http://x",
                             "first_byte_timeout": 60, "api_key": "sk-old"}]}
        new = {"channels": [{"name": "plan-a", "base_url": "http://x"}]}
        merged = merge_secrets(new, old)["channels"][0]
        self.assertEqual(merged["first_byte_timeout"], 60)
        # 显式提交 0（恢复跟随全局）必须生效，不被旧值覆盖
        new["channels"][0]["first_byte_timeout"] = 0
        merged = merge_secrets(new, old)["channels"][0]
        self.assertEqual(merged["first_byte_timeout"], 0)


class EmbeddingRoutingTests(unittest.TestCase):
    """Embeddings use the same routing pipeline but a different endpoint."""

    def setUp(self):
        data = json.loads(json.dumps(BASE))
        # Add an embedding-specific channel and route
        data["channels"].append({
            "name": "emb-ch1",
            "protocol": "openai",
            "base_url": "http://127.0.0.1:9005",
            "models": {
                "auto": "text-embedding-3-small",
                "text-embedding-3-small": "text-embedding-3-small",
                "text-embedding-3-large": "text-embedding-3-large",
            },
            "priority": 5,
            "tier": "free",
            "free_quota": {"requests": 10, "period": "total"},
        })
        data["channels"].append({
            "name": "emb-ch2",
            "protocol": "openai",
            "base_url": "http://127.0.0.1:9006",
            "models": {"auto": "text-embedding-ada-002", "*": "*", "text-embedding-3-large": "text-embedding-3-large", "text-embedding-ada-002": "text-embedding-ada-002"},
            "priority": 10,
        })
        data["routes"].append({
            "name": "embedding",
            "protocol": "openai",
            "channels": ["emb-ch1", "emb-ch2"],
        })
        # Need usage_file for UsageRecorder
        import tempfile
        self.usage_file = tempfile.NamedTemporaryFile(suffix='.json', delete=False).name
        self.app = App(load_config(write_config(data)), usage_file=self.usage_file)
        self.embedding_body = {"model": "facet-embedding", "input": "test"}

    def tearDown(self):
        try:
            os.unlink(self.usage_file)
        except OSError:
            pass

    def test_branded_embedding_routes_to_embedding_chain(self):
        """facet-embedding should pick the embedding route."""
        candidates, route = self.app.store.pick(OPENAI, "embedding", "auto", None, time.time())
        self.assertEqual(route.name, "embedding")
        self.assertEqual([c.name for c, _ in candidates], ["emb-ch1", "emb-ch2"])
        self.assertEqual([wire for _, wire in candidates],
                         ["text-embedding-3-small", "text-embedding-ada-002"])

    def test_exact_embedding_model_on_embedding_route(self):
        """Exact model name routes correctly on embedding route."""
        candidates, _ = self.app.store.pick(OPENAI, "embedding", "text-embedding-3-large", None, time.time())
        self.assertEqual([c.name for c, _ in candidates], ["emb-ch1", "emb-ch2"])
        self.assertEqual(candidates[0][1], "text-embedding-3-large")

    def test_embedding_failover_on_model_cooldown(self):
        """Model-level cooldown on emb-ch1 should fall through to emb-ch2."""
        self.app.store.states["emb-ch1"].mark_cooldown(
            3600, "http_429", time.time(), per_model=True, wire="text-embedding-3-small"
        )
        candidates, _ = self.app.store.pick(OPENAI, "embedding", "auto", None, time.time())
        self.assertEqual([c.name for c, _ in candidates], ["emb-ch2"])
        self.assertEqual(candidates[0][1], "text-embedding-ada-002")

    def test_embedding_free_quota_exhaustion_blocks_model(self):
        """Free quota exhaustion on an embedding model blocks it from routing."""
        # Record 10 successful requests to exhaust the free quota (configured in setUp)
        for _ in range(10):
            self.app.record_usage("emb-ch1", True, tokens=0, model="text-embedding-3-small")
        # Check via App's free_quota_exhausted method
        channel = self.app.config.channel("emb-ch1")
        self.assertTrue(self.app.free_quota_exhausted(channel, "text-embedding-3-small"))
        # Verify the filter skips it
        candidates, _ = self.app.store.pick(OPENAI, "embedding", "auto", None, time.time())
        decision = type("Decision", (), {"exposed": "facet-embedding", "hint": "embedding"})()
        kept, skipped = self.app._apply_free_quota_filter(candidates, decision)
        self.assertEqual([c.name for c, _ in kept], ["emb-ch2"])
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0]["reason"], "free_quota_exhausted")

    def test_embedding_channel_not_used_for_chat(self):
        """Embedding channels don't appear in default chat route."""
        candidates, route = self.app.store.pick(OPENAI, "default", "auto", None, time.time())
        self.assertEqual(route.name, "default")
        self.assertNotIn("emb-ch1", [c.name for c, _ in candidates])
        self.assertNotIn("emb-ch2", [c.name for c, _ in candidates])

    def test_embedding_model_list_includes_branded(self):
        """Model list includes embedding models from channels and branded alias."""
        model_list = self.app.model_list()
        ids = [m["id"] for m in model_list["data"]]
        # Models explicitly declared in channels
        self.assertIn("text-embedding-3-small", ids)
        self.assertIn("text-embedding-3-large", ids)
        self.assertIn("text-embedding-ada-002", ids)
        # Branded alias
        self.assertIn("facet-embedding", ids)


class AutoFreeTailTests(unittest.TestCase):
    """主链尾部的隐式 "$free"：三条 openai 主链自动垫免费兜底，
    显式排进链里的宏保留原位置且不再重复垫。"""

    def setUp(self):
        data = json.loads(json.dumps(BASE))
        # 未被任何主链列出的免费渠道：只能经隐式宏进入调度。
        data["channels"].append({
            "name": "free2", "protocol": "openai",
            "base_url": "http://127.0.0.1:9007",
            "models": {"auto": "model-free2"}, "priority": 40,
            "tier": "free",
        })
        # 纯 embedding 渠道：免费但不得经宏混进 chat 候选。
        data["channels"].append({
            "name": "emb-free", "protocol": "openai",
            "base_url": "http://127.0.0.1:9008",
            "models": {"auto": "text-embedding-3-small",
                       "text-embedding-3-small": "text-embedding-3-small"},
            "priority": 45, "tier": "free",
        })
        self.data = data

    def _pick_default(self, app):
        candidates, route = app.store.pick(OPENAI, "default", "auto", None, time.time())
        return [c.name for c, _ in candidates], route

    def test_main_chain_appends_free_tail(self):
        app = App(load_config(write_config(self.data)))
        names, route = self._pick_default(app)
        self.assertEqual(route.name, "default")
        # free2 未显式列出 → 隐式宏垫尾；emb-free 是纯 embedding 渠道，不入列。
        self.assertEqual(names, ["plan-a", "plan-b", "free", "free2"])

    def test_explicit_macro_keeps_position_no_double_tail(self):
        # 显式把宏放在链首：宏展开的免费渠道占头部，显式渠道保持原位，
        # 且不再隐式垫尾（否则 free2 会重复出现）。BASE 的 free 渠道没标
        # tier，不参与宏展开——宏只认显式 tier=free 的渠道。
        self.data["routes"][0]["channels"] = [FREE_CHANNEL_MACRO, "plan-a"]
        app = App(load_config(write_config(self.data)))
        names, _ = self._pick_default(app)
        self.assertEqual(names, ["free2", "plan-a"])

    def test_anthropic_chain_never_gets_tail(self):
        # 隐式垫底只针对三条 openai 主链；anthropic 链保持显式配置原样。
        self.data["channels"].append({
            "name": "claude-free", "protocol": "anthropic",
            "base_url": "http://127.0.0.1:9009",
            "models": {"auto": "claude-haiku"}, "priority": 40,
        })
        app = App(load_config(write_config(self.data)))
        candidates, _ = app.store.pick("anthropic", "default", "auto", None, time.time())
        self.assertEqual([c.name for c, _ in candidates], ["claude"])

    def test_embedding_only_never_enters_macro(self):
        # 纯 embedding 免费渠道即使显式放进带宏的链，宏展开也不补进别的链。
        self.data["routes"][0]["channels"] = ["plan-a", FREE_CHANNEL_MACRO]
        app = App(load_config(write_config(self.data)))
        names, _ = self._pick_default(app)
        self.assertNotIn("emb-free", names)


class _FakeHandler:
    """Minimal stand-in for BaseHTTPRequestHandler in auth checks."""

    def __init__(self, headers=None):
        self.headers = headers or {}


class KeyTests(unittest.TestCase):
    """Member keys: storage, the gateway auth matrix and per-member usage."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.keys_file = self.tmp / "keys.json"
        self.usage_file = self.tmp / "usage.json"

    def app(self, api_key="master-key"):
        data = json.loads(json.dumps(BASE))
        if api_key:
            data["listen"]["api_key"] = api_key
        return App(load_config(write_config(data)),
                   usage_file=self.usage_file, keys_file=self.keys_file)

    def check(self, app, key):
        h = _FakeHandler({"Authorization": "Bearer " + key} if key else {})
        return app._authorized(h), getattr(h, "user_key", None)

    def test_key_store_format_and_persistence(self):
        app = self.app()
        record = app.keys.create("alice")
        self.assertTrue(record["key"].startswith("sk-pr-"))
        self.assertEqual(len(record["key"]), len("sk-pr-") + 32)
        # Same name twice is fine: the key is the identity, the name a label.
        second = app.keys.create("alice")
        self.assertNotEqual(record["key"], second["key"])
        reloaded = KeyStore(self.keys_file)
        self.assertEqual(reloaded.match(record["key"]), "alice")
        self.assertEqual(len(reloaded.list()), 2)

    def test_corrupt_keys_file_alerts_and_keeps_evidence(self):
        # 损坏的 keys.json 绝不能当成"没有成员"：旧实现下一次写操作会把
        # 文件整体覆盖、全员 Key 无声消失。现在：启动告警 + 损坏原文先
        # 落 .bak 存证，再写新文件。
        self.keys_file.write_text("{damaged", encoding="utf-8")
        errors = []
        store = KeyStore(self.keys_file,
                         on_error=lambda kind, exc: errors.append((kind, str(exc))))
        self.assertEqual(store.records, [])
        self.assertTrue(errors and errors[0][0] == "keys_corrupt")
        store.create("alice")
        bak = self.tmp / "keys.json.bak"
        self.assertEqual(bak.read_text(encoding="utf-8"), "{damaged")
        revived = KeyStore(self.keys_file)
        self.assertEqual([r["name"] for r in revived.list()], ["alice"])

    def test_master_only_when_no_members(self):
        app = self.app()
        self.assertEqual(app.keys.records, [])
        self.assertEqual(self.check(app, "master-key"), (True, ""))
        self.assertEqual(self.check(app, "wrong"), (False, ""))
        self.assertEqual(self.check(app, ""), (False, ""))

    def test_auth_compares_non_ascii_keys_without_crashing(self):
        # hmac.compare_digest raises TypeError on non-ASCII str inputs;
        # the gateway must encode both sides before comparing.
        app = self.app(api_key="主密钥-甲")
        self.assertEqual(self.check(app, "主密钥-甲"), (True, ""))
        self.assertEqual(self.check(app, "主密钥-乙"), (False, ""))
        self.assertEqual(self.check(app, "master-key"), (False, ""))

    def test_member_key_is_a_valid_credential_and_attributes(self):
        app = self.app()
        record = app.keys.create("alice")
        self.assertEqual(self.check(app, record["key"]), (True, "alice"))
        self.assertEqual(self.check(app, "master-key"), (True, ""))

    def test_revoked_key_fails_and_master_survives(self):
        app = self.app()
        record = app.keys.create("bob")
        self.assertTrue(app.keys.revoke(record["key"]))
        self.assertFalse(app.keys.revoke(record["key"]))  # already revoked
        self.assertEqual(self.check(app, record["key"])[0], False)
        self.assertEqual(self.check(app, "master-key")[0], True)

    def test_open_gateway_allows_keyless_but_attributes_members(self):
        app = self.app(api_key=None)
        record = app.keys.create("carol")
        self.assertEqual(self.check(app, record["key"]), (True, "carol"))
        self.assertEqual(self.check(app, ""), (True, ""))

    def test_usage_is_attributed_per_member(self):
        app = self.app()
        record = app.keys.create("alice")
        ok, user = self.check(app, record["key"])
        self.assertTrue(ok)
        h = _FakeHandler({"Authorization": "Bearer " + record["key"]})
        h.user_key = user
        app.record_usage("plan-a", True, 100, model="wire-a", h=h)
        app.record_usage("plan-a", False, 0, model="wire-a", h=None)  # anonymous
        stats = app.usage.user_stats(30)
        self.assertEqual([(u["name"], u["requests"], u["success"], u["failed"], u["tokens"])
                          for u in stats["users"]],
                         [("alice", 1, 1, 0, 100)])

    def test_keyless_record_lands_nowhere_in_users(self):
        app = self.app()
        app.record_usage("plan-a", True, 10, model="wire-a", h=None)
        stats = app.usage.user_stats(30)
        self.assertEqual(stats["users"], [])

    # ---------------------------------------------------------- member caps
    def test_normalize_limits_accepts_zero_and_rejects_bad_values(self):
        self.assertEqual(normalize_limits(None), {})
        self.assertEqual(normalize_limits(""), {})
        self.assertEqual(normalize_limits({"rpm": 60, "daily_tokens": 0}), {"rpm": 60})
        self.assertEqual(normalize_limits({"daily_tokens": 1000.0}), {"daily_tokens": 1000})
        for bad in (42, {"rpm": -1}, {"rpm": "many"}, {"daily_tokens": 0.5},
                    {"monthly_requests": True}):
            with self.assertRaises(ValueError):
                normalize_limits(bad)

    def test_create_and_set_limits_persist(self):
        store = KeyStore(self.keys_file)
        record = store.create("alice", limits={"rpm": 30, "daily_tokens": 1000})
        self.assertEqual(record["limits"], {"rpm": 30, "daily_tokens": 1000})
        self.assertIsNone(store.set_limits("sk-pr-" + "0" * 32, {"rpm": 5}))
        updated = store.set_limits(record["key"], {"rpm": 5, "monthly_tokens": 9})
        self.assertEqual(updated["limits"], {"rpm": 5, "monthly_tokens": 9})
        self.assertNotIn("limits", store.set_limits(record["key"], {}))
        reloaded = KeyStore(self.keys_file)
        self.assertEqual(reloaded.lookup(record["key"])["name"], "alice")
        self.assertEqual(reloaded.match(record["key"]), "alice")

    def test_rotate_member_key_preserves_name_and_limits(self):
        """轮换只换 key 值：名字、配额、启用状态全部保留，旧 key 立即失效。"""
        store = KeyStore(self.keys_file)
        record = store.create("alice", limits={"rpm": 30})
        old = record["key"]
        rotated = store.rotate(old)
        self.assertIsNotNone(rotated)
        self.assertNotEqual(rotated["key"], old)
        self.assertTrue(rotated["key"].startswith("sk-pr-"))
        self.assertEqual(len(rotated["key"]), len("sk-pr-") + 32)
        self.assertEqual(rotated["name"], "alice")
        self.assertEqual(rotated["limits"], {"rpm": 30})
        self.assertTrue(rotated["enabled"])
        # 旧 key 立即失效，新 key 可用；记录数不变（不是删旧建新）
        self.assertIsNone(store.lookup(old))
        self.assertEqual(store.lookup(rotated["key"])["name"], "alice")
        self.assertEqual(len(store.list()), 1)
        # 未知 key 轮换返回 None
        self.assertIsNone(store.rotate("sk-pr-" + "0" * 32))
        # 落盘持久：重载后同样只有新 key 可用
        reloaded = KeyStore(self.keys_file)
        self.assertIsNone(reloaded.lookup(old))
        self.assertEqual(reloaded.lookup(rotated["key"])["name"], "alice")

    def test_lookup_respects_enabled_and_prefix(self):
        store = KeyStore(self.keys_file)
        record = store.create("bob")
        self.assertEqual(store.lookup(record["key"])["name"], "bob")
        self.assertIsNone(store.lookup("master-key"))
        store.revoke(record["key"])
        self.assertIsNone(store.lookup(record["key"]))
        store.enable(record["key"])
        self.assertIsNotNone(store.lookup(record["key"]))

    def test_member_without_limits_is_never_limited(self):
        app = self.app()
        record = app.keys.create("alice")
        h = _FakeHandler({"Authorization": "Bearer " + record["key"]})
        self.assertTrue(app._authorized(h))
        for _ in range(5):
            app.record_usage("plan-a", True, 1000, h=h)
        self.assertIsNone(app._member_limited(h.user_key, h.member_record))
        # Keyless callers (and a missing record) are untouched as well.
        self.assertIsNone(app._member_limited("", h.member_record))
        self.assertIsNone(app._member_limited("ghost", None))

    def test_daily_token_quota_rejects_member(self):
        app = self.app()
        record = app.keys.create("alice", limits={"daily_tokens": 100})
        h = _FakeHandler({"Authorization": "Bearer " + record["key"]})
        self.assertTrue(app._authorized(h))
        app.record_usage("plan-a", True, 60, h=h)
        self.assertIsNone(app._member_limited(h.user_key, h.member_record))
        app.record_usage("plan-a", True, 40, h=h)
        status, message = app._member_limited(h.user_key, h.member_record)
        self.assertEqual(status, 429)
        self.assertIn("今日 token 配额已用完", message)
        self.assertIn("100 / 上限 100", message)

    def test_daily_request_quota_rejects_member(self):
        app = self.app()
        record = app.keys.create("alice", limits={"daily_requests": 1})
        h = _FakeHandler({"Authorization": "Bearer " + record["key"]})
        self.assertTrue(app._authorized(h))
        app.record_usage("plan-a", True, 0, h=h)
        status, message = app._member_limited(h.user_key, h.member_record)
        self.assertEqual(status, 429)
        self.assertIn("今日请求数配额已用完", message)

    def test_monthly_request_quota_rejects_member(self):
        app = self.app()
        record = app.keys.create("bob", limits={"monthly_requests": 2})
        h = _FakeHandler({"Authorization": "Bearer " + record["key"]})
        self.assertTrue(app._authorized(h))
        for _ in range(2):
            app.record_usage("plan-a", True, 0, h=h)
        status, message = app._member_limited(h.user_key, h.member_record)
        self.assertEqual(status, 429)
        self.assertIn("本月请求数配额已用完", message)

    def test_rpm_cap_uses_sliding_window(self):
        app = self.app()
        record = app.keys.create("carol", limits={"rpm": 2})
        h = _FakeHandler({"Authorization": "Bearer " + record["key"]})
        self.assertTrue(app._authorized(h))
        self.assertIsNone(app._member_limited(h.user_key, h.member_record))
        self.assertIsNone(app._member_limited(h.user_key, h.member_record))
        status, message = app._member_limited(h.user_key, h.member_record)
        self.assertEqual(status, 429)
        self.assertIn("每分钟 2 次请求上限", message)
        # A rejected call eats no slot, so expiring the window unblocks.
        self.assertEqual(len(app.member_rpm["carol"]), 2)
        app.member_rpm["carol"] = [time.time() - 120]
        self.assertIsNone(app._member_limited(h.user_key, h.member_record))

    def test_rpm_reservation_is_atomic_under_concurrency(self):
        # A thundering herd must not squeeze extra calls past the cap: the
        # check and the window append happen in one critical section.
        app = self.app()
        record = app.keys.create("dana", limits={"rpm": 5})
        h = _FakeHandler({"Authorization": "Bearer " + record["key"]})
        self.assertTrue(app._authorized(h))
        ready = threading.Barrier(40)
        results: list = []
        lock = threading.Lock()

        def probe():
            ready.wait()
            verdict = app._member_limited(h.user_key, h.member_record)
            with lock:
                results.append(verdict)

        workers = [threading.Thread(target=probe) for _ in range(40)]
        for t in workers:
            t.start()
        for t in workers:
            t.join()
        passed = [r for r in results if r is None]
        self.assertEqual(len(passed), 5)
        self.assertEqual(len(app.member_rpm["dana"]), 5)

    def test_quota_rejection_releases_the_rpm_reservation(self):
        # A call blocked by a usage quota never reaches inference; keeping its
        # rpm slot would let repeated rejects lock the member out entirely.
        app = self.app()
        record = app.keys.create("erin", limits={"rpm": 3, "daily_requests": 1})
        h = _FakeHandler({"Authorization": "Bearer " + record["key"]})
        self.assertTrue(app._authorized(h))
        app.record_usage("plan-a", True, 0, h=h)  # daily quota spent up front
        for _ in range(4):
            status, message = app._member_limited(h.user_key, h.member_record)
            self.assertEqual(status, 429)
            self.assertIn("今日请求数配额已用完", message)
        self.assertEqual(len(app.member_rpm["erin"]), 0)

    def test_member_usage_tracks_channels_and_totals(self):
        app = self.app()
        h = _FakeHandler({})
        h.user_key = "alice"
        app.record_usage("plan-a", True, 100, h=h)
        app.record_usage("plan-b", True, 30, h=h)
        totals = app.usage.member_totals("alice", date.today())
        self.assertEqual(totals["requests"], 2)
        self.assertEqual(totals["tokens"], 130)
        self.assertEqual(totals["channels"]["plan-a"], {"requests": 1, "tokens": 100})
        row = app.usage.user_stats(7)["users"][0]
        self.assertEqual(row["channels"]["plan-b"]["requests"], 1)
        self.assertEqual(row["today"]["requests"], 2)
        self.assertFalse(row["spike"])

    def test_user_stats_flags_spike(self):
        app = self.app()
        yesterday = date.today() - timedelta(days=1)
        app.usage.record("plan-a", True, 0, user="alice")
        for _ in range(3):
            app.usage.record("plan-a", True, 0, on=yesterday, user="alice")
        for _ in range(10):
            app.usage.record("plan-a", True, 0, user="bob")
        for _ in range(3):
            app.usage.record("plan-a", True, 0, on=yesterday, user="bob")
        rows = {row["name"]: row for row in app.usage.user_stats(7)["users"]}
        self.assertFalse(rows["alice"]["spike"])
        self.assertTrue(rows["bob"]["spike"])

    def test_member_usage_merges_limits_and_state(self):
        app = self.app()
        record = app.keys.create("alice", limits={"daily_requests": 5})
        h = _FakeHandler({})
        h.user_key = "alice"
        app.record_usage("plan-a", True, 0, h=h)
        payload = app.member_usage(7)
        row = payload["users"][0]
        self.assertEqual(row["limits"], {"daily_requests": 5})
        self.assertTrue(row["enabled"])
        app.keys.pause(record["key"])
        self.assertFalse(app.member_usage(7)["users"][0]["enabled"])


class SSEInspectorTests(unittest.TestCase):
    def test_error_across_chunks_and_openai_empty_answer(self):
        inspector = _SSEEventInspector(OPENAI)
        payload = b'data: {"error":{"message":"context too long"}}\n\n'
        inspector.feed(payload[:19])
        self.assertEqual(inspector.error, "")
        inspector.feed(payload[19:])
        self.assertIn("context too long", inspector.error)

        empty = _SSEEventInspector(OPENAI)
        empty.feed(b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n')
        empty.feed(b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n')
        empty.finish()
        self.assertTrue(empty.empty_answer)
        self.assertFalse(empty.has_content)

        usage_only = _SSEEventInspector(OPENAI)
        usage_only.feed(SSE_USAGE_7)
        usage_only.finish()
        self.assertFalse(usage_only.empty_answer)
        self.assertTrue(usage_only.saw_usage)

    def test_text_thinking_and_tool_deltas_are_content(self):
        for protocol, event in (
            (OPENAI, {"choices": [{"delta": {"content": "hi"}}]}),
            (ANTHROPIC, {"type": "content_block_delta",
                         "delta": {"type": "thinking_delta", "thinking": "..."}}),
            (ANTHROPIC, {"type": "content_block_delta",
                         "delta": {"type": "input_json_delta",
                                   "partial_json": "{"}}),
        ):
            inspector = _SSEEventInspector(protocol)
            inspector.feed(("data: " + json.dumps(event) + "\n\n").encode())
            self.assertTrue(inspector.has_content)


class _StreamResp:
    """Fake upstream response yielding prepared chunks and tracking close()."""

    def __init__(self, chunks, log=None):
        self._chunks = list(chunks)
        self.headers = {"Content-Type": "text/event-stream"}
        self.closed = 0
        self.log = [] if log is None else log

    def read(self, n=-1):
        return self._chunks.pop(0) if self._chunks else b""

    def close(self):
        self.closed += 1
        self.log.append("resp.close")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False


class _DropHandler(_FakeHandler):
    """Handler whose client connection dies after `fail_after` wfile writes."""

    def __init__(self, log=None, fail_after=1):
        super().__init__()
        self.log = [] if log is None else log
        self.fail_after = fail_after
        self.writes = 0
        self.sent = []
        self.wfile = self

    def send_response(self, code):
        self.status = code

    def send_header(self, key, value):
        pass

    def end_headers(self):
        pass

    def write(self, data):
        self.writes += 1
        if self.writes > self.fail_after:
            self.log.append("disconnect")
            raise BrokenPipeError("client hung up")
        self.sent.append(data)

    def flush(self):
        pass


class _TailAdapter:
    """Streaming adapter whose finish() emits a small tail event."""

    def feed(self, chunk):
        return chunk

    def finish(self, data=None):
        return b"tail"


SSE_DELTA = b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n'
SSE_USAGE_7 = (b'data: {"choices":[],"usage":{"prompt_tokens":5,'
               b'"completion_tokens":2,"total_tokens":7}}\n\n')
SSE_USAGE_99 = (b'data: {"choices":[],"usage":{"prompt_tokens":50,'
                b'"completion_tokens":49,"total_tokens":99}}\n\n')


class StreamCancelTests(unittest.TestCase):
    """P0-1: a client that hangs up mid-stream must drop the upstream
    connection immediately (stop paying for a stream nobody reads) and still
    record exactly the tokens that were relayed before the disconnect."""

    def setUp(self):
        self.app = App(load_config(write_config(BASE)))
        self.channel = self.app.config.channel("plan-a")

    def test_disconnect_closes_upstream_before_recording_usage(self):
        log = []
        resp = _StreamResp([SSE_USAGE_7, SSE_USAGE_99], log)  # 2nd never relays
        h = _DropHandler(log, fail_after=1)
        with mock.patch.object(self.app, "record_usage") as rec:
            rec.side_effect = lambda *a, **k: log.append("usage")
            result = self.app._relay(h, resp, OPENAI, self.channel, "wire-a",
                                     0, False, True)
        self.assertIsNone(result)        # no exception escaped _relay
        self.assertEqual(resp.closed, 1)  # upstream released at the disconnect
        # close happens inside the except branch, before usage is recorded
        self.assertEqual(log, ["disconnect", "resp.close", "usage"])
        rec.assert_called_once()
        args, kwargs = rec.call_args
        self.assertEqual(args, ("plan-a", True, 7))  # only the relayed chunk
        self.assertEqual(kwargs["input_tokens"], 5)

    def test_sse_error_before_content_returns_failover(self):
        resp = _StreamResp([
            b'data: {"choices":[{"delta":{"role":"assistant"}}]}\n\n',
            b'data: {"error":{"message":"upstream exploded"}}\n\n',
        ])
        h = _DropHandler(fail_after=99)
        with mock.patch("facet.gateway.server.open_upstream", return_value=resp), \
                mock.patch.object(self.app, "record_usage"):
            result = self.app._forward(
                h, OPENAI, self.channel, "wire-a",
                {"model": "auto", "stream": True, "messages": []},
                0, False, {}, {})
        self.assertEqual(result[:2], (502, "upstream_sse_error"))
        self.assertFalse(hasattr(h, "status"))
        self.assertTrue(resp.closed)

    def test_empty_finished_stream_returns_failover(self):
        resp = _StreamResp([
            b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n',
            b'data: [DONE]\n\n',
        ])
        h = _DropHandler(fail_after=99)
        with mock.patch("facet.gateway.server.open_upstream", return_value=resp), \
                mock.patch.object(self.app, "record_usage"):
            result = self.app._forward(
                h, OPENAI, self.channel, "wire-a",
                {"model": "auto", "stream": True, "messages": []},
                0, False, {}, {})
        self.assertEqual(result[:2], (502, "empty_stream"))
        self.assertFalse(hasattr(h, "status"))

    def test_sse_error_after_content_is_explicit_and_not_done(self):
        resp = _StreamResp([
            SSE_DELTA,
            b'data: {"error":{"message":"later failure"}}\n\n',
        ])
        h = _DropHandler(fail_after=99)
        delivery = {}
        with mock.patch("facet.gateway.server.open_upstream", return_value=resp):
            result = self.app._forward(
                h, OPENAI, self.channel, "wire-a",
                {"model": "auto", "stream": True, "messages": []},
                0, False, {}, delivery)
        self.assertIsNone(result)
        self.assertTrue(delivery["headers_sent"])
        self.assertIn("upstream_sse_error", delivery["relay_error"])
        raw = b"".join(h.sent)
        self.assertIn(b'"code": "upstream_sse_error"', raw)
        self.assertIn(b"later failure", raw)
        self.assertNotIn(b"data: [DONE]", raw)

    def test_tail_write_disconnect_still_records_usage(self):
        # The adapter tail write used to sit outside the try block: a second
        # disconnect there escaped into _forward's bare except, which marked
        # success(0) and skipped record_usage entirely.
        resp = _StreamResp([SSE_DELTA, SSE_USAGE_7])
        h = _DropHandler(fail_after=2)   # chunks relay, the tail write dies
        with mock.patch("facet.gateway.server.open_with_proxy", return_value=resp):
            with mock.patch.object(self.app, "record_usage") as rec:
                result = self.app._forward(
                    h, OPENAI, self.channel, "wire-a",
                    {"messages": [], "stream": True}, 0, False,
                    delivery={"adapter": _TailAdapter()})
        self.assertIsNone(result)
        rec.assert_called_once()
        self.assertEqual(rec.call_args[0], ("plan-a", True, 7))
        self.assertEqual(resp.closed, 1)  # released via _forward's with-block

    def test_full_stream_records_all_relayed_usage(self):
        resp = _StreamResp([SSE_DELTA, SSE_USAGE_7])
        h = _DropHandler(fail_after=99)   # nobody hangs up
        with mock.patch("facet.gateway.server.open_with_proxy", return_value=resp):
            with mock.patch.object(self.app, "record_usage") as rec:
                result = self.app._forward(
                    h, OPENAI, self.channel, "wire-a",
                    {"messages": [], "stream": True}, 0, False)
        self.assertIsNone(result)
        # peek 预读的字节与紧随其后的一块会在首个 read(4096) 里合并回填：
        # 首个写出的块包含两段 SSE（生产上这保证首字节判死窗口覆盖到
        # 第一个 4K 块，挂死上游仍可在 headers 发出前 failover）。
        self.assertEqual(h.writes, 1)
        self.assertEqual(h.sent, [SSE_DELTA + SSE_USAGE_7])
        self.assertEqual(resp.closed, 1)
        rec.assert_called_once()
        self.assertEqual(rec.call_args[0], ("plan-a", True, 7))

    def test_tail_conversion_failure_sends_error_event_not_crash(self):
        # SSE 头已发出后 converter.finish() 抛异常：无法 failover，但必须
        # 以明确的截断事件收尾并写入 relay_error 审计，而不是让异常穿透
        # 到已发头的连接上、产出半截协议错乱的流。
        class _EvilConverter:
            def feed(self, chunk):
                return b""

            def finish(self):
                raise RuntimeError("tail boom")

        resp = _StreamResp([SSE_DELTA, SSE_USAGE_7])
        h = _DropHandler(fail_after=99)
        delivery = {}
        with mock.patch("facet.gateway.server.stream_converter",
                         return_value=_EvilConverter()):
            with mock.patch.object(self.app, "record_usage") as rec:
                result = self.app._relay(h, resp, ANTHROPIC, self.channel,
                                         "wire-a", 0, False, True,
                                         delivery=delivery)
        self.assertIsNone(result)
        self.assertIn("tail boom", delivery.get("relay_error", ""))
        self.assertTrue(h.close_connection)          # 客户端看到 EOF
        self.assertTrue(h.sent)                      # 截断提示真的写出去了
        self.assertIn(b"truncated", h.sent[-1])
        rec.assert_called_once()                     # 已转发的 tokens 照常记账


class RuntimeAlertConditionTests(unittest.TestCase):
    """P1-2: the three runtime alarm families evaluated off live state."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.usage_file = Path(self.dir.name) / "usage.json"

    def tearDown(self):
        self.dir.cleanup()

    def app(self, data=None, notifications=False):
        kwargs = {"usage_file": self.usage_file}
        if notifications:
            kwargs["notifications_file"] = Path(self.dir.name) / "notifications.json"
        return App(load_config(write_config(data or BASE)), **kwargs)

    def test_route_chain_all_cooling_alerts(self):
        data = json.loads(json.dumps(BASE))
        for channel in data["channels"]:
            channel["api_key"] = "sk-test"
        app = self.app(data, notifications=True)
        now = time.time()
        for name in ("free", "plan-b"):  # the whole "cheap" chain
            app.store.states[name].mark_cooldown(3600, "rate limit", now)
        alerts = app.runtime_alerts()
        keys = {a["key"] for a in alerts}
        self.assertIn("route:openai:cheap", keys)
        # plan-a is still healthy, so the default chains stay silent
        self.assertNotIn("route:openai:default", keys)
        self.assertNotIn("route:anthropic:default", keys)
        # the notifier is wired to the same conditions
        self.assertEqual(app.notifier.get_health(), alerts)

    def test_route_alert_ignores_config_gaps(self):
        # Channels without api_key are config gaps: cooling one of them plus
        # the keyless rest must not raise a "chain down" alarm.
        app = self.app()
        now = time.time()
        for name in ("free", "plan-b"):
            app.store.states[name].mark_cooldown(3600, "rate limit", now)
        self.assertNotIn("route:openai:cheap", {a["key"] for a in app.runtime_alerts()})

    def test_probe_failing_alerts_after_repeated_errors(self):
        app = self.app()
        state = app.store.states["plan-a"]
        for _ in range(3):
            state.mark_cooldown(30, "transient", time.time())
        self.assertIn("probe:plan-a", {a["key"] for a in app.runtime_alerts()})
        state.mark_success(0, time.time())
        self.assertNotIn("probe:plan-a", {a["key"] for a in app.runtime_alerts()})

    def test_free_quota_exhausted_alerts(self):
        data = json.loads(json.dumps(BASE))
        data["channels"][2]["api_key"] = "sk-test"
        data["channels"][2]["tier"] = "free"
        data["channels"][2]["free_quota"] = {"tokens": 10, "period": "total"}
        app = self.app(data)
        app.record_usage("free", True, 100, model="model-free")
        self.assertIn("freequota:free:model-free",
                      {a["key"] for a in app.runtime_alerts()})


if __name__ == "__main__":
    unittest.main()
