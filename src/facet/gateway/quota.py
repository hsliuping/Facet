"""Read upstream quota headers so the router switches *before* a 429 arrives."""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone

REQUEST_REMAINING = (
    "x-ratelimit-remaining-requests",
    "anthropic-ratelimit-unified-requests-remaining",
    "x-ratelimit-remaining",
)
TOKEN_REMAINING = (
    "x-ratelimit-remaining-tokens",
    "anthropic-ratelimit-unified-tokens-remaining",
)
REQUEST_LIMIT = (
    "x-ratelimit-limit-requests",
    "anthropic-ratelimit-unified-requests-limit",
    "x-ratelimit-limit",
)
TOKEN_LIMIT = (
    "x-ratelimit-limit-tokens",
    "anthropic-ratelimit-unified-tokens-limit",
)
RESET_HEADERS = (
    "x-ratelimit-reset-requests",
    "anthropic-ratelimit-unified-requests-reset",
    "x-ratelimit-reset-tokens",
    "anthropic-ratelimit-unified-tokens-reset",
    "x-ratelimit-reset",
)
DURATION = re.compile(r"(?:(\d+(?:\.\d+)?)h)?(?:(\d+(?:\.\d+)?)m)?(?:(\d+(?:\.\d+)?)s)?")


def _first(headers, names):
    for name in names:
        try:
            value = headers.get(name)
        except (AttributeError, TypeError):
            return None
        if value not in (None, ""):
            return value
    return None


def _number(value):
    if value is None:
        return None
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


# reset 头派生值的合理边界。相对秒数/时长封顶在套餐窗口量级（月）：reset
# 描述的是当前配额窗口的重置点，比这更长的值只会把渠道冷却成事实下线
# （每次响应都重新武装），宁可丢掉也不能信。绝对时间戳额外要求落在
# [1970, 真实时钟+1年]：上游把毫秒误当秒时 reset 会落到约 5 万年后。
MAX_RESET_WINDOW_SECONDS = 45 * 24 * 3600
RESET_EPOCH_CEILING = 366 * 86400
# 裸数字 epoch 秒的下界（2001-09 之后）：更小的数按相对秒数解释。
EPOCH_SECONDS_FLOOR = 1e9


def _reset_at(value, now: float):
    if value is None:
        return None
    text = str(value).strip()
    # 绝对时间戳的合理性以真实时钟为界：调用方传入的 now 可能是测试用
    # 的小值（1970 附近），真实的 2026 年 ISO 重置点不能因此被拒。
    ceiling = time.time() + RESET_EPOCH_CEILING
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        stamp = moment.timestamp()
        return stamp if 0 <= stamp <= ceiling else None
    except ValueError:
        pass
    seconds = _number(text)
    if seconds is not None and seconds >= 0:
        if seconds >= EPOCH_SECONDS_FLOOR:
            if seconds <= ceiling:
                return seconds
            if seconds / 1000.0 <= ceiling:
                return seconds / 1000.0  # epoch 毫秒误标成秒
            return None
        return now + min(seconds, MAX_RESET_WINDOW_SECONDS)
    match = DURATION.fullmatch(text.lower())
    if match and any(match.groups()):
        hours, minutes, secs = (float(part or 0) for part in match.groups())
        return now + min(hours * 3600 + minutes * 60 + secs,
                         MAX_RESET_WINDOW_SECONDS)
    return None


def sane_reset_ts(value, now: float | None = None) -> int | None:
    """Vendor reset epoch (documented ms, sometimes seconds) -> sane epoch seconds.

    Window resets arrive in mixed units; one misread lands ~50,000 years out
    and every sweep re-arms a near-permanent cooldown from it. Values inside
    [1970, now+1y] pass through as epoch seconds, everything else is dropped
    (the caller then falls back to its default cooldown).
    """
    now = time.time() if now is None else now
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    seconds = value / 1000.0 if value >= 1e11 else value
    if 0 <= seconds <= now + RESET_EPOCH_CEILING:
        return int(seconds)
    return None


def parse_quota(headers, now: float | None = None) -> dict | None:
    """Return the last observed quota window, or None when the upstream says nothing."""
    now = time.time() if now is None else now
    requests_remaining = _number(_first(headers, REQUEST_REMAINING))
    tokens_remaining = _number(_first(headers, TOKEN_REMAINING))
    if requests_remaining is None and tokens_remaining is None:
        return None
    return {
        "requests_remaining": requests_remaining,
        "tokens_remaining": tokens_remaining,
        "requests_limit": _number(_first(headers, REQUEST_LIMIT)),
        "tokens_limit": _number(_first(headers, TOKEN_LIMIT)),
        "reset_at": _reset_at(_first(headers, RESET_HEADERS), now),
        "observed_at": now,
    }


def quota_ratio(quota: dict | None) -> float | None:
    if not quota:
        return None
    ratios = []
    for remaining_key, limit_key in (("requests_remaining", "requests_limit"),
                                     ("tokens_remaining", "tokens_limit")):
        remaining, limit = quota.get(remaining_key), quota.get(limit_key)
        if remaining is not None and limit and limit > 0:
            ratios.append(max(0.0, min(1.0, remaining / limit)))
    return min(ratios) if ratios else None


def quota_view(quota: dict | None, now: float | None = None) -> dict:
    """Shape the observation for /health, /stats and the console."""
    if not quota:
        return {"known": False, "ratio": None, "exhausted": False}
    now = time.time() if now is None else now
    reset_at = quota.get("reset_at")
    if reset_at and reset_at <= now:
        return {"known": False, "ratio": None, "exhausted": False, "stale": True}
    remaining = [quota.get(key) for key in ("requests_remaining", "tokens_remaining")]
    return {
        "known": True,
        "requests_remaining": quota.get("requests_remaining"),
        "requests_limit": quota.get("requests_limit"),
        "tokens_remaining": quota.get("tokens_remaining"),
        "tokens_limit": quota.get("tokens_limit"),
        "ratio": quota_ratio(quota),
        "exhausted": any(value is not None and value <= 0 for value in remaining),
        "reset_in_seconds": (round(max(0.0, reset_at - now), 1)
                             if reset_at else None),
        "observed_at": quota.get("observed_at"),
    }


def quota_exhaustion_wait(quota: dict | None, now: float, default_seconds: float,
                          max_seconds: float) -> float | None:
    """How long to cool a channel whose upstream headers report an empty window.

    Without a reset header we only back off briefly: some proxies report the
    count *before* the request, so a missing reset must not lock a good plan
    for hours.
    """
    if not quota:
        return None
    remaining = [quota.get(key) for key in ("requests_remaining", "tokens_remaining")]
    observed = [value for value in remaining if value is not None]
    if not observed or min(observed) > 0:
        return None
    reset_at = quota.get("reset_at")
    seconds = (reset_at - now) if reset_at else min(default_seconds, 300.0)
    if seconds <= 0:
        return None
    return min(seconds, max_seconds)
