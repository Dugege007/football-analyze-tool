# -*- coding: utf-8 -*-
"""InferSports 额度判断：累计值不得当成日限额已用量。"""
from __future__ import annotations

from datetime import date

import infersports_quota as q

TODAY = date(2026, 12, 1)
REALISTIC_USAGE = {
    "started_at": "2026-10-26T16:33:42Z",
    "uptime_s": 463177.86,
    "tier": "free",
    "usage": {"requests": 2341, "errors": 0, "error_rate": 0.0},
    "total_requests": 10453784,
    "total_errors": 2055266,
}


def test_cumulative_requests_reads_nested_usage():
    assert q.cumulative_requests(REALISTIC_USAGE) == 2341
    assert q.cumulative_requests({"requests": 9}) == 9
    assert q.cumulative_requests({}) == 0
    assert q.cumulative_requests(None) == 0


def test_explicit_period_used_ignores_lifetime_requests():
    used, source = q.explicit_period_used(REALISTIC_USAGE)
    assert used is None
    assert source is None


def test_explicit_period_used_prefers_daily_fields():
    payload = {
        "usage": {"requests": 2341, "daily_used": 12},
        "total_requests": 99999,
    }
    used, source = q.explicit_period_used(payload)
    assert used == 12
    assert source == "usage.daily_used"


def test_explicit_period_used_from_remaining_and_limit():
    payload = {"quota": {"daily_limit": 5000, "daily_remaining": 4800}, "usage": {"requests": 2341}}
    used, source = q.explicit_period_used(payload)
    assert used == 200
    assert "daily_limit" in source and "daily_remaining" in source


def test_first_run_of_day_uses_delta_not_lifetime():
    state: dict = {"done": {}}
    used, source = q.period_used(REALISTIC_USAGE, state, TODAY, calls_at_fetch=2)
    assert used == 2
    assert source == "cumulative_delta"
    assert state["usage_snapshot"] == {"local_date": "2026-12-01", "requests_at_start": 2339}


def test_same_day_second_run_reuses_snapshot():
    state = {"usage_snapshot": {"local_date": "2026-12-01", "requests_at_start": 2339}}
    usage = {"usage": {"requests": 2360}}
    used, source = q.period_used(usage, state, TODAY, calls_at_fetch=2)
    assert used == 21
    assert source == "cumulative_delta"
    assert state["usage_snapshot"]["requests_at_start"] == 2339


def test_new_local_day_resets_snapshot():
    state = {"usage_snapshot": {"local_date": "2026-11-30", "requests_at_start": 2000}}
    used, source = q.period_used(REALISTIC_USAGE, state, TODAY, calls_at_fetch=2)
    assert used == 2
    assert source == "cumulative_delta"
    assert state["usage_snapshot"] == {"local_date": "2026-12-01", "requests_at_start": 2339}


def test_counter_reset_starts_new_baseline():
    state = {"usage_snapshot": {"local_date": "2026-12-01", "requests_at_start": 5000}}
    usage = {"usage": {"requests": 4}}
    used, source = q.period_used(usage, state, TODAY, calls_at_fetch=2)
    assert used == 2
    assert source == "cumulative_delta"
    assert state["usage_snapshot"]["requests_at_start"] == 2


def test_old_logic_would_skip_but_new_logic_does_not():
    """复现 2026-11-27 至 12-01 现网误判：累计 2341 对比默认日限额 1000。"""
    daily_limit, reserve = 1000, 100
    used0 = 2341
    calls = 2
    assert used0 + calls > daily_limit - reserve  # old, incorrect
    state: dict = {}
    period, source = q.period_used(REALISTIC_USAGE, state, TODAY, calls_at_fetch=calls)
    extra = 0
    assert source == "cumulative_delta"
    assert period == 2
    assert not q.reserve_reached(period, extra, daily_limit, reserve)


def test_reserve_reached_when_today_usage_hits_threshold():
    assert q.reserve_reached(901, 0, 1000, 100) is True
    assert q.reserve_reached(800, 50, 1000, 100) is False
    assert q.reserve_reached(800, 101, 1000, 100) is True


def test_explicit_daily_used_overrides_cumulative_delta():
    state: dict = {}
    payload = {"usage": {"requests": 2341, "used_today": 40}}
    used, source = q.period_used(payload, state, TODAY, calls_at_fetch=2)
    assert used == 40
    assert source.startswith("explicit:")
    assert q.reserve_reached(used, 0, 1000, 100) is False
