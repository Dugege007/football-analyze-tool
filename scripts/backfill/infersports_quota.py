# -*- coding: utf-8 -*-
"""InferSports 日翻页的额度判断：区分累计用量与当日/本期用量。

/v1/usage 返回的 usage.requests 是该密钥的累计请求数，不会按日清零。
不能拿它直接去和 INFERSPORTS_DAILY_LIMIT（默认 1000）比较，否则累计一旦超过
限额减预留，每天任务都会以 exit=0 结束，但实际整日 skipped=reserve。

优先使用接口明确给出的本期/当日字段；没有时，用本地日快照把累计值换成当日增量。
"""
from __future__ import annotations

from datetime import date
from typing import Any

# 这些键表示累计或过程统计，不能当成当日/本期已用次数。
CUMULATIVE_OR_NON_QUOTA_KEYS = {
    "requests",
    "total_requests",
    "errors",
    "total_errors",
    "error_rate",
    "stale_requests",
    "avg_latency_ms",
    "max_latency_ms",
    "last_ip",
    "last_ua",
    "uptime_s",
    "started_at",
    "key",
    "tier",
}

PERIOD_USED_KEYS = (
    "daily_used",
    "day_used",
    "used_today",
    "today_used",
    "period_used",
    "quota_used",
)
PERIOD_REMAINING_KEYS = (
    "daily_remaining",
    "day_remaining",
    "remaining_today",
    "period_remaining",
    "quota_remaining",
)
PERIOD_LIMIT_KEYS = (
    "daily_limit",
    "day_limit",
    "period_limit",
    "quota_limit",
    "quota",
)


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def _walk_dicts(payload: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Yield (prefix, mapping) for the payload and a few conventional nests."""
    out: list[tuple[str, dict[str, Any]]] = [("", payload)]
    for nest in ("usage", "data", "result", "quota", "period", "daily", "today"):
        child = payload.get(nest)
        if isinstance(child, dict):
            out.append((nest, child))
            for inner in ("usage", "quota", "period", "daily", "today"):
                grandchild = child.get(inner)
                if isinstance(grandchild, dict):
                    out.append((f"{nest}.{inner}", grandchild))
    return out


def cumulative_requests(usage: dict[str, Any] | None) -> int:
    """Read the lifetime counter. Missing or malformed values become 0."""
    if not isinstance(usage, dict):
        return 0
    nested = usage.get("usage")
    if isinstance(nested, dict):
        value = _as_int(nested.get("requests"))
        if value is not None:
            return value
    value = _as_int(usage.get("requests"))
    return value if value is not None else 0


def explicit_period_used(usage: dict[str, Any] | None) -> tuple[int | None, str | None]:
    """Return (used, source) if the API itself reports period/daily usage.

    Ignores usage.requests / total_requests, which are cumulative.
    """
    if not isinstance(usage, dict):
        return None, None
    for prefix, mapping in _walk_dicts(usage):
        for key in PERIOD_USED_KEYS:
            value = _as_int(mapping.get(key))
            if value is not None:
                source = f"{prefix}.{key}" if prefix else key
                return max(0, value), source
        remaining = None
        remaining_key = None
        for key in PERIOD_REMAINING_KEYS + ("remaining",):
            if key in CUMULATIVE_OR_NON_QUOTA_KEYS:
                continue
            # Bare "remaining" is only trusted next to a daily/period limit.
            value = _as_int(mapping.get(key))
            if value is not None:
                remaining = value
                remaining_key = key
                break
        limit = None
        limit_key = None
        for key in PERIOD_LIMIT_KEYS + ("limit",):
            if key in CUMULATIVE_OR_NON_QUOTA_KEYS:
                continue
            value = _as_int(mapping.get(key))
            if value is not None:
                limit = value
                limit_key = key
                break
        if remaining is not None and limit is not None:
            source_prefix = f"{prefix}." if prefix else ""
            return max(0, limit - remaining), f"{source_prefix}{limit_key}-{remaining_key}"
        # A bare used/today integer, but not usage.requests.
        for key in ("used", "today"):
            if key in mapping and key not in CUMULATIVE_OR_NON_QUOTA_KEYS:
                value = _as_int(mapping.get(key))
                if value is not None:
                    source = f"{prefix}.{key}" if prefix else key
                    return max(0, value), source
    return None, None


def upsert_usage_snapshot(
    state: dict[str, Any],
    today: date,
    used_cumulative: int,
    calls_at_fetch: int,
) -> int:
    """Persist and return the cumulative counter at the start of the local day."""
    snap = state.get("usage_snapshot") if isinstance(state.get("usage_snapshot"), dict) else {}
    today_s = today.isoformat()
    baseline = snap.get("requests_at_start")
    if snap.get("local_date") == today_s and isinstance(baseline, int):
        if used_cumulative < baseline:
            # The lifetime counter reset (new key or server-side reset).
            baseline = max(0, used_cumulative - max(0, calls_at_fetch))
            state["usage_snapshot"] = {"local_date": today_s, "requests_at_start": baseline}
        return baseline
    baseline = max(0, used_cumulative - max(0, calls_at_fetch))
    state["usage_snapshot"] = {"local_date": today_s, "requests_at_start": baseline}
    return baseline


def period_used(
    usage: dict[str, Any] | None,
    state: dict[str, Any],
    today: date,
    calls_at_fetch: int,
) -> tuple[int, str]:
    """Today-or-period used count, never the raw lifetime total."""
    used_cum = cumulative_requests(usage)
    explicit, source = explicit_period_used(usage)
    if explicit is not None and source is not None:
        # Still keep a snapshot so a later fallback has a baseline.
        upsert_usage_snapshot(state, today, used_cum, calls_at_fetch)
        return explicit, f"explicit:{source}"
    baseline = upsert_usage_snapshot(state, today, used_cum, calls_at_fetch)
    return max(0, used_cum - baseline), "cumulative_delta"


def reserve_reached(period_used_now: int, extra_calls: int, daily_limit: int, reserve: int) -> bool:
    """True when today's used plus later calls in this run would enter the reserve."""
    return period_used_now + extra_calls > daily_limit - reserve
