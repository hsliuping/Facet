"""Billing-aware ordering for explicit model requests.

A request that names a model (deepseek-flash, glm-4.6, ...) must drain quota
that would otherwise expire before spending cash: monthly plans first (soonest
subscription expiry first; among plans lapsing the same day, the one with more
remaining quota per remaining day goes first), then free-tier channels, then
pay-as-you-go. Internal aliases (auto/free) keep the console chain order.
"""
from __future__ import annotations

import json
import unittest
from datetime import date, datetime, timedelta

import time
from unittest import mock

from facet.gateway.core import parse_config
from facet.gateway.server import (
    App,
    _plan_effective_remaining,
    _plan_exhausted_cooldown,
    _plan_window_remaining,
    _plan_window_remaining_detail,
    _remaining_days,
)

# Expiry fixtures are relative to today: hardcoded calendar dates rot as the
# clock passes them (2026-11-20 expired one day after the suite last ran
# green and took the whole billing class red under every runner).
SOON_ISO = (date.today() + timedelta(days=3)).isoformat()
LATE_ISO = (date.today() + timedelta(days=130)).isoformat()
OLD_ISO = (date.today() - timedelta(days=90)).isoformat()
PAYG_ISO = (date.today() + timedelta(days=40)).isoformat()


def billing_config() -> dict:
    key = "sk-fixture"
    models = {"deepseek-flash": "ds-flash", "auto": "auto"}
    return {
        "listen": {"host": "127.0.0.1", "port": 0},
        "channels": [
            {"name": "payg-a", "base_url": "https://a.example/v1",
             "api_key": key, "models": dict(models)},
            {"name": "plan-late", "base_url": "https://b.example/v1",
             "api_key": key, "business_line": "coding",
             "models": dict(models)},
            {"name": "plan-soon", "base_url": "https://c.example/v1",
             "api_key": key, "business_line": "agent",
             "models": dict(models)},
            {"name": "plan-undated", "base_url": "https://d.example/v1",
             "api_key": key, "business_line": "agent",
             "models": dict(models)},
            {"name": "free-c", "base_url": "https://e.example/v1",
             "api_key": key, "tier": "free", "models": dict(models)},
            {"name": "anthro-a", "protocol": "anthropic",
             "base_url": "https://f.example/v1", "api_key": key,
             "models": {"claude-x": "claude-x"}},
        ],
        "routes": [
            {"name": "default", "protocol": "openai",
             "channels": ["payg-a", "plan-late", "plan-soon",
                          "plan-undated", "free-c"]},
            {"name": "default", "protocol": "anthropic",
             "channels": ["anthro-a"]},
        ],
    }


def subscription(plan: str, expires: str, channels: list[str]) -> dict:
    # Field set mirrors what the subscriptions page stores; price/currency
    # stay None because summarize() reads them for its dashboard alerts.
    return {"id": plan, "plan": plan, "tier": "paid", "price": None,
            "currency": None, "account": "", "expires_at": expires,
            "channels": channels}


def app_with(records: list[dict], sticky_minutes: int | None = None) -> App:
    raw = billing_config()
    if sticky_minutes is not None:
        raw["defaults"] = {**(raw.get("defaults") or {}),
                           "sticky_minutes": sticky_minutes}
    app = App(parse_config(raw))
    app.subscriptions = records
    app._refresh_billing_ranks()
    return app


def picked(app: App, model: str) -> list[str]:
    pairs, _route = app.store.pick("openai", "", model, None,
                                   now=1_800_000_000.0)
    return [channel.name for channel, _wire in pairs]


class BillingOrderTests(unittest.TestCase):
    def test_exact_request_drains_soonest_plan_first(self):
        app = app_with([
            subscription("soon", SOON_ISO, ["plan-soon"]),
            subscription("late", LATE_ISO, ["plan-late"]),
        ])
        self.assertEqual(picked(app, "deepseek-flash"),
                         ["plan-soon", "plan-late", "plan-undated",
                          "free-c", "payg-a"])

    def test_expired_subscription_leaves_plan_undated(self):
        app = app_with([
            subscription("soon", SOON_ISO, ["plan-soon"]),
            subscription("old", OLD_ISO, ["plan-late"]),
        ])
        self.assertEqual(app.store.billing_ranks["plan-late"], (1, 0.0, 0.0))
        self.assertEqual(picked(app, "deepseek-flash"),
                         ["plan-soon", "plan-late", "plan-undated",
                          "free-c", "payg-a"])

    def test_linked_subscription_marks_channel_monthly(self):
        app = app_with([subscription("p", PAYG_ISO, ["payg-a"])])
        self.assertEqual(app.store.billing_ranks["payg-a"][0], 0)
        self.assertEqual(picked(app, "deepseek-flash")[0], "payg-a")

    def test_auto_alias_keeps_chain_order(self):
        app = app_with([
            subscription("soon", SOON_ISO, ["plan-soon"]),
            subscription("late", LATE_ISO, ["plan-late"]),
        ])
        self.assertEqual(picked(app, "auto"),
                         ["payg-a", "plan-late", "plan-soon",
                          "plan-undated", "free-c"])

    def test_free_tier_beats_payg_but_not_plans(self):
        ranks = app_with([]).store.billing_ranks
        self.assertEqual(ranks["free-c"], (2, 0.0, 0.0))
        self.assertEqual(ranks["payg-a"], (3, 0.0, 0.0))
        self.assertEqual(picked(app_with([]), "deepseek-flash"),
                         ["plan-late", "plan-soon", "plan-undated",
                          "free-c", "payg-a"])

    def test_same_expiry_fuller_plan_drains_first(self):
        soon = subscription("soon", SOON_ISO, ["plan-soon"])
        tied = subscription("tied", SOON_ISO, ["plan-late"])
        # Both plans lapse on the same day, but plan-late still holds 90% of
        # its quota while plan-soon holds 10%: the fuller plan is the one at
        # risk of going unused, so it drains first within the shared day.
        soon["quota_limit"], soon["quota_used"] = 100, 90
        tied["quota_limit"], tied["quota_used"] = 100, 10
        app = app_with([soon, tied])
        self.assertLess(app.store.billing_ranks["plan-late"],
                        app.store.billing_ranks["plan-soon"])
        self.assertEqual(picked(app, "deepseek-flash")[:2],
                         ["plan-late", "plan-soon"])

    def test_openrouter_wire_splits_free_and_payg(self):
        # 聚合渠道（OpenRouter）整渠 tier=free，但只有 ":free" 后缀的 wire
        # 属于免费组；收费款 wire 落到按量组——渠道级排序下它会抢在
        # 真正的免费渠道前面。渠道级键保留（控制台徽标语义不变）。
        raw = billing_config()
        raw["channels"] = [
            {"name": "agg", "base_url": "https://or.example/v1",
             "api_key": "sk", "tier": "free", "provider": "openrouter",
             "models": {"auto": "a",
                        "deepseek/deepseek-chat-v3:free": "deepseek/deepseek-chat-v3:free",
                        "aion-labs/aion-2.0": "aion-labs/aion-2.0"}},
            {"name": "freehost", "base_url": "https://fh.example/v1",
             "api_key": "sk", "tier": "free",
             "models": {"auto": "a",
                        "deepseek/deepseek-chat-v3:free": "deepseek/deepseek-chat-v3:free",
                        "aion-labs/aion-2.0": "aion-labs/aion-2.0"}},
            {"name": "anthro-a", "protocol": "anthropic",
             "base_url": "https://f.example/v1", "api_key": "sk",
             "models": {"claude-x": "claude-x"}},
        ]
        raw["routes"][0]["channels"] = ["agg", "freehost"]
        app = App(parse_config(raw))
        app._refresh_billing_ranks()
        ranks = app.store.billing_ranks
        self.assertEqual(ranks["agg"], (2, 0.0, 0.0))
        self.assertEqual(ranks["agg|deepseek/deepseek-chat-v3:free"], (2, 0.0, 0.0))
        self.assertEqual(ranks["agg|aion-labs/aion-2.0"], (3, 0.0, 0.0))
        self.assertEqual(picked(app, "aion-labs/aion-2.0"), ["freehost", "agg"])
        self.assertEqual(picked(app, "deepseek/deepseek-chat-v3:free"),
                         ["agg", "freehost"])

    def test_manual_tier_flips_payg_wire_into_free_group(self):
        # 手工 tiers 同样驱动 per-wire 键：按量渠道的某个模型被标成 free，
        # 排序就按该模型进免费组，渠道级键仍是按量组。（端到端顺序效果由
        # 上一条聚合渠道用例验证；这里 payg-a 字母序恒在 free-c 之后，
        # 顺序断言没有区分度。）
        raw = billing_config()
        raw["channels"][0]["tiers"] = {"ds-flash": "free"}
        app = App(parse_config(raw))
        app._refresh_billing_ranks()
        self.assertEqual(app.store.billing_ranks["payg-a"], (3, 0.0, 0.0))
        self.assertEqual(app.store.billing_ranks["payg-a|ds-flash"], (2, 0.0, 0.0))

    def test_ui_state_exposes_billing(self):
        app = app_with([subscription("soon", SOON_ISO, ["plan-soon"])])
        items = {c["name"]: c for c in app.ui_state()["channels"]}
        self.assertEqual(items["plan-soon"]["billing"]["group"], 0)
        self.assertEqual(items["plan-soon"]["billing"]["expiry"], SOON_ISO)
        self.assertEqual(items["payg-a"]["billing"]["group"], 3)
        self.assertEqual(items["payg-a"]["billing"]["expiry"], "")
        # No usable vendor/manual quota: do not invent a 0% display.
        self.assertNotIn("remaining", items["plan-soon"]["billing"])

    def test_ui_state_exposes_real_zero_remaining(self):
        exhausted = subscription("soon", SOON_ISO, ["plan-soon"])
        exhausted["quota_limit"] = 100
        exhausted["quota_used"] = 100
        app = app_with([exhausted])
        billing = {c["name"]: c["billing"] for c in app.ui_state()["channels"]}
        self.assertEqual(billing["plan-soon"]["remaining"], 0.0)
        self.assertEqual(billing["plan-soon"]["source"], "manual")


class StartupBillingTests(unittest.TestCase):
    """App 构造期就要能算计费排序，不能依赖构造后再注入订阅。"""

    def test_constructor_refreshes_billing_with_loaded_subscriptions(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "subscriptions.json"
            record = subscription("soon", SOON_ISO, ["plan-soon"])
            path.write_text(json.dumps({"subscriptions": [record]}),
                            encoding="utf-8")
            app = App(parse_config(billing_config()),
                      subscriptions_file=str(path))
            try:
                self.assertIn("plan-soon", app.store.billing_ranks)
                self.assertEqual(app.store.billing_ranks["plan-soon"][0], 0)
            finally:
                app._plan_pool.shutdown(wait=False)


class PlanWindowRemainingTests(unittest.TestCase):
    """_plan_window_remaining：vendor 余量窗口 → 真实剩余率。"""

    def test_percent_only_window_inverts_to_remaining(self):
        # percent 是已用百分比（火山 CodingPlan / OpenCode Go 实测确认）。
        self.assertAlmostEqual(
            _plan_window_remaining({"windows": [{"level": "monthly",
                                                 "percent": 79.0}]}), 0.21)
        self.assertAlmostEqual(
            _plan_window_remaining({"windows": [{"level": "monthly",
                                                 "percent": 50.42}]}), 0.4958)

    def test_absolute_window_remaining(self):
        plan = {"windows": [{"level": "monthly", "quota": 100000,
                             "used": 49213.58}]}
        self.assertAlmostEqual(_plan_window_remaining(plan), 0.5078642)

    def test_monthly_window_preferred(self):
        # five_hour 烧满、monthly 还有量：拿 monthly 代表整月。
        plan = {"windows": [
            {"level": "five_hour", "quota": 100, "used": 100},
            {"level": "monthly", "quota": 100, "used": 50},
        ]}
        self.assertAlmostEqual(_plan_window_remaining(plan), 0.5)

    def test_fallback_to_latest_reset_window(self):
        # 无 monthly：reset_ts 最晚的窗口周期最长，最代表剩余趋势。
        plan = {"windows": [
            {"level": "five_hour", "percent": 100, "reset_ts": 100},
            {"level": "weekly", "percent": 20, "reset_ts": 900},
        ]}
        self.assertAlmostEqual(_plan_window_remaining(plan), 0.8)

    def test_absolute_preferred_over_percent_in_same_window(self):
        plan = {"windows": [{"level": "monthly", "quota": 100, "used": 10,
                             "percent": 99}]}
        self.assertAlmostEqual(_plan_window_remaining(plan), 0.9)

    def test_detail_distinguishes_unknown_from_exhausted(self):
        self.assertEqual(
            _plan_window_remaining_detail({"windows": [
                {"level": "monthly", "percent": 100},
            ]}),
            (0.0, "monthly"),
        )
        self.assertIsNone(_plan_window_remaining_detail(
            {"windows": [{"level": "monthly"}]}))
        # Missing absolute values must not turn into numeric zero and
        # override a valid vendor percent.
        self.assertEqual(
            _plan_window_remaining_detail({"windows": [
                {"level": "monthly", "quota": 10000, "used": None,
                 "percent": 40},
            ]}),
            (0.6, "monthly"),
        )

    def test_clamp_bounds(self):
        # percent>100（超卖/限流异常）、used>quota、quota=0、空 windows → 0。
        self.assertEqual(_plan_window_remaining(
            {"windows": [{"level": "monthly", "percent": 130}]}), 0.0)
        self.assertEqual(_plan_window_remaining(
            {"windows": [{"level": "monthly", "quota": 10, "used": 30}]}), 0.0)
        self.assertEqual(_plan_window_remaining(
            {"windows": [{"level": "monthly", "quota": 0, "used": 0}]}), 0.0)
        self.assertEqual(_plan_window_remaining({"windows": []}), 0.0)
        self.assertEqual(_plan_window_remaining({}), 0.0)
        self.assertEqual(_plan_window_remaining(
            {"windows": [{"level": "monthly"}]}), 0.0)


class DrainOrderTests(unittest.TestCase):
    """auto/fallback 链的 drain 模式：有真实余量数据才借用 _billing_order。"""

    def seed_plan(self, app: App, record: dict, plan: dict) -> None:
        """往 TTL 缓存塞一份快照，并让 _refresh_billing_ranks 读得到。

        夹具渠道没有真实凭据链（provider 为空），把 _plan_creds_for 整体
        换成固定三元组（patch.object(app, ...) 作用于实例，贯穿后续每次
        _refresh_billing_ranks 调用）：这里测的是 ranks 喂数与排序行为，
        不是凭据解析（后者有独立的端到端覆盖）。
        """
        mock.patch.object(app, "_plan_creds_for",
                          return_value=("agent", "ak-test", "sk-test")).start()
        self.addCleanup(mock.patch.stopall)
        key = app._plan_cache_key("agent", "ak-test", "sk-test")
        app.plan_entries[key] = {"snapshot": plan, "error": "", "ts": time.time()}
        app._refresh_billing_ranks()

    def test_channel_billing_matches_subscription_monthly_window(self):
        soon = subscription("soon", SOON_ISO, ["plan-soon"])
        app = app_with([soon])
        plan = {"windows": [
            {"level": "session", "percent": 0.17, "reset_ts": 100},
            {"level": "weekly", "percent": 16.02, "reset_ts": 200},
            {"level": "monthly", "percent": 50.68, "reset_ts": 300},
        ]}
        self.seed_plan(app, soon, plan)
        expected = _plan_window_remaining_detail(plan)
        self.assertEqual(expected, (0.4932, "monthly"))
        billing = {c["name"]: c["billing"] for c in app.ui_state()["channels"]}
        self.assertEqual(billing["plan-soon"]["remaining"], expected[0])
        self.assertEqual(billing["plan-soon"]["window"], "monthly")

        payload = app.subscriptions_payload()
        row = next(r for r in payload["subscriptions"] if r["id"] == "soon")
        self.assertEqual(
            _plan_window_remaining_detail(row["vendor_plan"]), expected)

    def test_auto_drains_urgent_plan_first(self):
        # 与 test_auto_alias_keeps_chain_order 同一拓扑，但 plan-soon（3 天后
        # 到期，在 14 天窗口内）的 vendor 窗口显示它还有大量余量：auto 链把它
        # 提到链首先烧。plan-late（130 天后到期）在窗口外，即使余量更满也不
        # 连带提权——其余渠道严格保持控制台链序（payg-a 仍在 plan-late 前）。
        soon = subscription("soon", SOON_ISO, ["plan-soon"])
        late = subscription("late", LATE_ISO, ["plan-late"])
        app = app_with([soon, late])
        # plan-soon: monthly 剩 90%（percent-only 反向）；plan-late 剩 10%。
        self.seed_plan(app, soon, {"windows": [{"level": "monthly",
                                                "percent": 10}]})
        self.seed_plan(app, late, {"windows": [{"level": "monthly",
                                                "percent": 90}]})
        self.assertEqual(set(app.store.drain_ranks), {"plan-soon"})
        self.assertEqual(
            picked(app, "auto"),
            ["plan-soon", "payg-a", "plan-late", "plan-undated", "free-c"])

    def test_auto_without_plan_data_keeps_chain_order(self):
        # 无快照（drain_ranks 空）→ 链序，与未上该功能完全一致。
        app = app_with([
            subscription("soon", SOON_ISO, ["plan-soon"]),
            subscription("late", LATE_ISO, ["plan-late"]),
        ])
        self.assertEqual(app.store.drain_ranks, {})
        self.assertEqual(picked(app, "auto"),
                         ["payg-a", "plan-late", "plan-soon",
                          "plan-undated", "free-c"])

    def test_drain_zero_remaining_does_not_activate(self):
        # 窗口烧尽（percent=100）→ 剩余 0 不收录 → drain 不激活 → 链序。
        soon = subscription("soon", SOON_ISO, ["plan-soon"])
        app = app_with([soon])
        self.seed_plan(app, soon, {"windows": [{"level": "monthly",
                                                "percent": 100}]})
        self.assertEqual(app.store.drain_ranks, {})
        self.assertEqual(picked(app, "auto")[0], "payg-a")

    def test_fetch_error_falls_back_to_chain(self):
        # 快照带 error（上次拉取失败）→ 不算 vendor 余量；手工记账也没填
        # → drain 空 → 链序。
        soon = subscription("soon", SOON_ISO, ["plan-soon"])
        app = app_with([soon])
        kind, ak, sk = app._plan_creds_for(soon)
        key = app._plan_cache_key(kind, ak, sk)
        app.plan_entries[key] = {"snapshot": {"windows": [
            {"level": "monthly", "percent": 10}]},
            "error": "boom", "ts": time.time()}
        app._refresh_billing_ranks()
        self.assertEqual(app.store.drain_ranks, {})
        self.assertEqual(picked(app, "auto")[0], "payg-a")

    def test_exact_burn_tiebreak_uses_vendor_windows(self):
        # 同到期日 + 手工记账 null + vendor 窗口有真实余量：更满的先烧
        # （test_same_expiry_fuller_plan_drains_first 的真实数据版）。
        soon = subscription("soon", SOON_ISO, ["plan-soon"])
        tied = subscription("tied", SOON_ISO, ["plan-late"])
        app = app_with([soon, tied])
        self.seed_plan(app, soon, {"windows": [{"level": "monthly",
                                                "percent": 90}]})
        self.seed_plan(app, tied, {"windows": [{"level": "monthly",
                                                "percent": 10}]})
        self.assertEqual(picked(app, "deepseek-flash")[:2],
                         ["plan-late", "plan-soon"])

    def test_expired_subscription_not_drained(self):
        # 过期订阅：_refresh_billing_ranks 跳过 → 不进 drain_ranks，
        # block_expired_channels 封锁渠道后 auto 恢复常态链序。
        soon = subscription("soon", SOON_ISO, ["plan-soon"])
        old = subscription("old", OLD_ISO, ["plan-late"])
        app = app_with([soon, old])
        self.seed_plan(app, old, {"windows": [{"level": "monthly",
                                               "percent": 0}]})
        self.assertNotIn("plan-late", app.store.drain_ranks)

    def test_free_alias_unaffected_under_drain(self):
        # 临期的 plan-soon 提到链首；其余渠道（含无日期月付 plan-undated、
        # free-c、payg-a）一律拿中性键，稳定排序保持控制台链序，所以
        # free-c 与 payg-a 的相对位置也不变（链序里 payg-a 本就在 free-c 前）。
        soon = subscription("soon", SOON_ISO, ["plan-soon"])
        app = app_with([soon])
        self.seed_plan(app, soon, {"windows": [{"level": "monthly",
                                                "percent": 10}]})
        self.assertEqual(picked(app, "auto"),
                         ["plan-soon", "payg-a", "plan-late",
                          "plan-undated", "free-c"])
        # exact 路径同样 plan 组在前（exact 不受窗口限制，billing 全量排序）。
        self.assertEqual(picked(app, "deepseek-flash")[0], "plan-soon")

    def test_sticky_channel_still_pinned_under_drain(self):
        # sticky 会话钉住的渠道保持第一（head 钉住逻辑照搬 _billing_order）。
        # 显式 sticky_minutes>0 才有会话粘滞；默认 0 时 bind_session 是空操作。
        soon = subscription("soon", SOON_ISO, ["plan-soon"])
        app = app_with([soon], sticky_minutes=30)
        self.seed_plan(app, soon, {"windows": [{"level": "monthly",
                                                "percent": 10}]})
        store = app.store
        now = 1_800_000_000.0
        store.bind_session("sess", "payg-a", now)
        pairs, _ = store.pick("openai", "", "auto", "sess", now=now)
        self.assertEqual([c.name for c, _ in pairs][0], "payg-a")

    def test_sticky_disabled_by_default(self):
        # 默认 sticky_minutes=0：bind_session 是空操作，每个请求独立参与
        # 轮换/排序（本例即 drain 排序 plan-soon 在前），会话标识不再钉渠道。
        soon = subscription("soon", SOON_ISO, ["plan-soon"])
        app = app_with([soon])
        self.seed_plan(app, soon, {"windows": [{"level": "monthly",
                                                "percent": 10}]})
        store = app.store
        now = 1_800_000_000.0
        store.bind_session("sess", "payg-a", now)
        self.assertIsNone(store.session_channel("sess", now))
        pairs, _ = store.pick("openai", "", "auto", "sess", now=now)
        self.assertEqual([c.name for c, _ in pairs][0], "plan-soon")

    def test_drain_auto_alias_switch_off(self):
        # defaults.drain_auto_alias=false → auto 回到纯链序，exact 不受影响。
        soon = subscription("soon", SOON_ISO, ["plan-soon"])

        def build(switch_off: bool) -> App:
            raw = billing_config()
            raw["defaults"] = {"drain_auto_alias": not switch_off}
            app = App(parse_config(raw))
            app.subscriptions = [soon]
            self.seed_plan(app, soon, {"windows": [{"level": "monthly",
                                                    "percent": 10}]})
            return app

        app_on = build(False)
        self.assertTrue(app_on.store.drain_ranks)
        self.assertEqual(picked(app_on, "auto")[0], "plan-soon")
        app_off = build(True)
        self.assertTrue(app_off.store.drain_ranks)  # 数据在，但 auto 不再借用
        self.assertEqual(picked(app_off, "auto")[0], "payg-a")
        # exact 路径不受开关影响：billing_order 照常生效。
        self.assertEqual(picked(app_off, "deepseek-flash")[0], "plan-soon")

    def test_far_from_expiry_plan_keeps_rotation_order(self):
        # 到期日远在 14 天窗口外（如生产里还有 25 天以上的月套餐）：即便
        # vendor 窗口显示大量余量也不进 drain_ranks，auto 链完全保持控制台
        # 链序与同级轮换，不被账单排序永久钉在链首。
        late = subscription("late", LATE_ISO, ["plan-late"])
        app = app_with([late])
        self.seed_plan(app, late, {"windows": [{"level": "monthly",
                                                "percent": 90}]})
        self.assertEqual(app.store.drain_ranks, {})
        self.assertEqual(picked(app, "auto"),
                         ["payg-a", "plan-late", "plan-soon",
                          "plan-undated", "free-c"])

    def test_drain_window_zero_restores_full_billing_order(self):
        # drain_window_days=0 是兼容旧配置的逃生口：不设窗口，且 auto 恢复
        # 全量 _billing_order（所有月套餐按到期/无日期分组压过 free/payg）。
        raw = billing_config()
        raw["defaults"] = {"drain_window_days": 0}
        late = subscription("late", LATE_ISO, ["plan-late"])
        app = App(parse_config(raw))
        app.subscriptions = [late]
        self.seed_plan(app, late, {"windows": [{"level": "monthly",
                                                "percent": 90}]})
        self.assertIn("plan-late", app.store.drain_ranks)
        self.assertEqual(picked(app, "auto"),
                         ["plan-late", "plan-soon", "plan-undated",
                          "free-c", "payg-a"])

    def test_in_drain_window_boundaries(self):
        app = app_with([])
        now = 2_000_000_000.0
        day = 86400.0
        # 窗口内（含第 14 天边界）放行。
        self.assertTrue(app._in_drain_window(now + 3 * day, now=now))
        self.assertTrue(app._in_drain_window(now + 14 * day - 1, now=now))
        # 超出 14 天、或已经过期的不放行。
        self.assertFalse(app._in_drain_window(now + 14 * day + 1, now=now))
        self.assertFalse(app._in_drain_window(now - day, now=now))
        # 0 = 不设窗口：远期与过期时间戳都放行（是否过期另有 enrich 把关）。
        raw = billing_config()
        raw["defaults"] = {"drain_window_days": 0}
        app0 = App(parse_config(raw))
        self.assertTrue(app0._in_drain_window(now + 400 * day, now=now))
        self.assertTrue(app0._in_drain_window(now - day, now=now))


    def test_effective_remaining_and_exhausted_cooldown_helpers(self):
        plan = {"windows": [
            {"level": "monthly", "percent": 20, "reset_ts": 900},
            {"level": "weekly", "percent": 100, "reset_ts": 800},
        ]}
        # 瓶颈窗口决定真实可用量：月度还剩 20% 但周窗口烧尽 → 0。
        self.assertEqual(_plan_effective_remaining(plan), (0.0, "weekly"))
        self.assertIsNone(_plan_effective_remaining({"windows": []}))
        self.assertEqual(_plan_exhausted_cooldown(plan, 500.0), (300.0, "weekly"))
        # reset 已过或超出可信上限 → 不冷却。
        self.assertEqual(_plan_exhausted_cooldown(plan, 800.0), (0.0, ""))
        far = {"windows": [{"level": "weekly", "percent": 100,
                            "reset_ts": 10_000_000}]}
        self.assertEqual(_plan_exhausted_cooldown(far, 0.0), (0.0, ""))

    def test_bottleneck_window_blocks_drain_and_cools_channel(self):
        # 月窗口还剩 20%（临期、在窗口内），但周窗口已烧满且 reset 在未来：
        # 瓶颈剩余为 0 → 不进 drain_ranks；同时主动冷却到周 reset，auto 链
        # 直接跳过它，不用先撞 429 才被动冷却。
        soon = subscription("soon", SOON_ISO, ["plan-soon"])
        app = app_with([soon])
        reset = time.time() + 3600
        self.seed_plan(app, soon, {"windows": [
            {"level": "monthly", "quota": 100, "used": 80,
             "reset_ts": reset + 864000},
            {"level": "weekly", "quota": 100, "used": 100, "reset_ts": reset},
            {"level": "five_hour", "quota": 100, "used": 10,
             "reset_ts": reset + 600},
        ]})
        self.assertEqual(app.store.drain_ranks, {})
        state = app.store.states["plan-soon"]
        self.assertAlmostEqual(state.cooldown_until, reset, delta=5.0)
        self.assertEqual(state.reason, "plan_weekly_exhausted")
        pairs, _ = app.store.pick("openai", "", "auto", None,
                                  now=time.time() + 30)
        self.assertNotIn("plan-soon", [c.name for c, _ in pairs])

    def test_bottleneck_burn_uses_tightest_window(self):
        # 烧量按瓶颈窗口算：月 80% 但周只剩 10% 的套餐，burn 应为 0.1/剩余
        # 天数，而不是只看月窗口得到的 0.8/剩余天数。
        soon = subscription("soon", SOON_ISO, ["plan-soon"])
        app = app_with([soon])
        reset = time.time() + 3600
        self.seed_plan(app, soon, {"windows": [
            {"level": "monthly", "quota": 100, "used": 20,
             "reset_ts": reset + 864000},
            {"level": "weekly", "quota": 100, "used": 90, "reset_ts": reset},
        ]})
        stamp = datetime.strptime(SOON_ISO, "%Y-%m-%d")
        rank = app.store.billing_ranks["plan-soon"]
        self.assertEqual(rank[0], 0)
        self.assertAlmostEqual(rank[1], stamp.timestamp(), places=3)
        self.assertAlmostEqual(rank[2], -0.1 / _remaining_days(stamp), places=9)
        self.assertIn("plan-soon", app.store.drain_ranks)


class PlanDrainRunnerTests(unittest.TestCase):
    """refresh_plan_drain 执行体与 parse_config 校验。"""

    def test_refresh_plan_drain_summary(self):
        # 无绑定渠道的订阅 → 提示文案；有绑定 → 拉取（写缓存）并刷新。
        app = app_with([subscription("soon", SOON_ISO, ["plan-soon"])])
        with mock.patch.object(app, "_plan_creds_for",
                               return_value=("agent", "ak", "sk")), \
             mock.patch.object(app, "_plan_fetcher",
                               return_value=lambda: {"windows": [
                                   {"level": "monthly", "percent": 10}]}):
            summary = app.refresh_plan_drain()
        self.assertEqual(summary, "刷新 1 个套餐余量")
        self.assertTrue(app.store.drain_ranks)

        empty = app_with([subscription("lonely", SOON_ISO, [])])
        self.assertEqual(empty.refresh_plan_drain(), "没有绑定渠道的订阅")

    def test_refresh_plan_drain_counts_failures(self):
        app = app_with([subscription("soon", SOON_ISO, ["plan-soon"])])
        with mock.patch.object(app, "_plan_creds_for",
                               return_value=("agent", "ak", "sk")), \
             mock.patch.object(app, "_plan_fetcher",
                               return_value=mock.Mock(
                                   side_effect=Exception("boom"))):
            summary = app.refresh_plan_drain()
        self.assertIn("1 个拉取失败", summary)
        self.assertEqual(app.store.drain_ranks, {})  # 拉取失败 → drain 不激活

    def test_parse_config_validates_new_defaults(self):
        raw = billing_config()
        raw["defaults"] = {"plan_drain_hours": -1}
        with self.assertRaisesRegex(ValueError, "plan_drain_hours"):
            parse_config(raw)
        raw["defaults"] = {"plan_drain_hours": "1"}
        self.assertEqual(parse_config(raw).defaults.plan_drain_hours, 1.0)
        raw["defaults"] = {"drain_auto_alias": "on"}
        with self.assertRaisesRegex(ValueError, "drain_auto_alias"):
            parse_config(raw)
        raw["defaults"] = {"drain_auto_alias": False}
        self.assertIs(parse_config(raw).defaults.drain_auto_alias, False)
        raw["defaults"] = {"drain_window_days": -1}
        with self.assertRaisesRegex(ValueError, "drain_window_days"):
            parse_config(raw)
        raw["defaults"] = {"drain_window_days": "7"}
        self.assertEqual(parse_config(raw).defaults.drain_window_days, 7.0)
        # 缺省值：1.0 小时 / 烧量开关开 / 到期前 14 天窗口。
        self.assertEqual(parse_config(billing_config()).defaults.plan_drain_hours, 1.0)
        self.assertIs(parse_config(billing_config()).defaults.drain_auto_alias, True)
        self.assertEqual(parse_config(billing_config()).defaults.drain_window_days, 14.0)


if __name__ == "__main__":
    unittest.main()
