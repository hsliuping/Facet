"""Playwright E2E 用例：WP4-J 用量报表

[J1] 7/30 天范围切换：分别请求 /api/usage/7 与 /api/usage/30，图表汇总随范围变化
[J2] 按天筛选：选日期后请求 /api/usage/30?day=<某天>，页面切换到单日口径
"""
from __future__ import annotations

import re
from datetime import date, timedelta

import pytest

pytest.importorskip("playwright", reason="需要安装 playwright")
from playwright.sync_api import expect


@pytest.mark.smoke
def test_j1_usage_range_switch(app, console, api):
    """[J1] 点 7/30 天切换 → 请求 /api/usage/7 与 /api/usage/30，汇总随范围变化"""
    today = date.today()
    recent_day = today                     # 两个范围都会命中
    old_day = today - timedelta(days=20)   # 只有 30 天范围会命中

    # 用后端 recorder 直接写入用量（与线上按天累计同一份数据）
    for _ in range(5):
        app.usage.record("alpha", True, tokens=100, on=recent_day)
    for _ in range(7):
        app.usage.record("alpha", True, tokens=100, on=old_day)

    # 接口层先确认基线：7 天 = 5，30 天 = 5 + 7
    for days, expected in ((7, 5), (30, 12)):
        series = api.get(f"/api/usage/{days}")
        assert series["range"] == days
        assert sum(item["requests"] for item in series["days"]) == expected

    console.nav("usage")

    # 默认 30 天范围：近 30 天 + 合计 12
    expect(console.el("#chart-body")).to_contain_text("近 30 天")
    expect(console.el("#chart-body")).to_contain_text("每日请求数（合计 12）")

    # 切到 7 天：请求 /api/usage/7，汇总随之变小
    with console.expect_api("/api/usage/7") as info:
        console.el('#panel-usage .range-switch button[data-range="7"]').click()
    assert info.value.status == 200
    expect(console.el("#chart-body")).to_contain_text("近 7 天")
    expect(console.el("#chart-body")).to_contain_text("每日请求数（合计 5）")
    # 20 天前那一天的数据被排除，30 天特有的汇总文案不应残留
    expect(console.el("#chart-body")).not_to_contain_text("近 30 天")

    # 切回 30 天：请求 /api/usage/30，汇总恢复
    with console.expect_api("/api/usage/30") as info:
        console.el('#panel-usage .range-switch button[data-range="30"]').click()
    assert info.value.status == 200
    expect(console.el("#chart-body")).to_contain_text("近 30 天")
    expect(console.el("#chart-body")).to_contain_text("每日请求数（合计 12）")

    # 范围按钮高亮状态同步
    expect(console.el('#panel-usage .range-switch button[data-range="30"]')) \
        .to_have_class(re.compile(r"\bactive\b"))


@pytest.mark.smoke
def test_j2_usage_day_filter(app, console, api):
    """[J2] 按天筛选：选日期后请求 /api/usage/30?day=<某天>，页面切换到单日口径"""
    today = date.today()
    older = today - timedelta(days=2)

    # 两天各写用量（与线上按天累计同一份数据；带模型名才有模型表行）
    for _ in range(3):
        app.usage.record("alpha", True, tokens=100, on=today, model="m1")
    for _ in range(4):
        app.usage.record("alpha", True, tokens=100, on=older, model="m1")

    # 接口层：?day= 只统计该日（4 次），不回填其他天
    series = api.get(f"/api/usage/30?day={older.isoformat()}")
    assert series["day"] == older.isoformat()
    assert len(series["days"]) == 1
    assert sum(item["requests"] for item in series["days"]) == 4

    console.nav("usage")

    # 选日期 → 带 ?day= 重新请求，趋势与模型表切换到单日口径
    with console.expect_api(f"/api/usage/30?day={older.isoformat()}") as info:
        console.el("#usage-day").fill(older.isoformat())
        console.el("#usage-day").dispatch_event("change")
    assert info.value.status == 200
    expect(console.el("#chart-body")).to_contain_text(f"已按天筛选：{older.isoformat()}")
    expect(console.el("#chart-body")).to_contain_text(f"渠道用量分布（{older.isoformat()} 当日）")
    expect(console.el("#usage-models-note")).to_contain_text(f"{older.isoformat()} 当日共")
    expect(console.el("#chart-body")).to_contain_text("每日请求数（合计 4）")

    # 点「清除筛选」→ 回到近 30 天汇总（4+3）
    console.el("#btn-clear-usage-day").click()
    expect(console.el("#chart-body")).to_contain_text("每日请求数（合计 7）")

