#!/usr/bin/env python3
"""同一目标竞彩日累计 3 个有效空采日后停试。不请求真实 InferSports。"""
import contextlib
import datetime as dt
import io
import json
import os
import sys

os.environ.setdefault("FAT_DISABLE_DOTENV", "1")
os.environ.setdefault("INFERSPORTS_API_KEY", "test-key-not-used")

import infersports_daily as daily

TARGET = "2026-12-01"
REASON = "abandoned_empty_3_effective_days"


class Clock:
    def __init__(self, day):
        self.day = day

    def now(self):
        return dt.datetime.combine(self.day, dt.time(9, 5), daily.TZ)


def _fake_req(path, body=None):
    if path == "/health":
        return {"status": "ok", "feed_live": True, "as_of": "2026-12-05T01:00:00Z", "as_of_stale": False}
    if path == "/v1/usage":
        return {"usage": {"requests": 10}}
    raise AssertionError("测试不应请求 InferSports：" + path)


def _install(monkeypatch, tmp_path, clock, do_day):
    monkeypatch.setattr(daily, "STATE", str(tmp_path / "logs" / "state.json"))
    monkeypatch.setattr(daily, "RUNS", str(tmp_path / "logs" / "runs.jsonl"))
    monkeypatch.setattr(daily, "beijing_now", clock.now)
    monkeypatch.setattr(daily, "do_day", do_day)
    monkeypatch.setattr(daily, "req", _fake_req)
    monkeypatch.delenv("INFERSPORTS_EMPTY_ABANDON_AFTER", raising=False)


def _write_state(payload):
    os.makedirs(os.path.dirname(daily.STATE), exist_ok=True)
    with open(daily.STATE, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)


def _read_state():
    with open(daily.STATE, encoding="utf-8") as fh:
        return json.load(fh)


def _last_run():
    with open(daily.RUNS, encoding="utf-8") as fh:
        lines = [ln for ln in fh.read().splitlines() if ln.strip()]
    return json.loads(lines[-1])


def _run():
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        daily.main()
    return buf.getvalue()


def _empty(day):
    return {"day": day, "finished": 0, "with_ah_price": 0, "with_open_quote": 0, "batches": 0}


def _ok(day, finished=4):
    return {"day": day, "finished": finished, "with_ah_price": finished, "with_open_quote": 1, "batches": 1}


def _abandon_record(attempt_days, at="2026-12-04T09:05:00+08:00"):
    return {"reason": REASON, "attempt_days": attempt_days, "at": at}


def test_threshold_falls_back_to_three(monkeypatch):
    monkeypatch.delenv("INFERSPORTS_EMPTY_ABANDON_AFTER", raising=False)
    assert daily.abandon_threshold() == 3
    assert daily.EMPTY_ABANDON_AFTER == 3
    monkeypatch.setenv("INFERSPORTS_EMPTY_ABANDON_AFTER", "0")
    assert daily.abandon_threshold() == 3
    monkeypatch.setenv("INFERSPORTS_EMPTY_ABANDON_AFTER", "nope")
    assert daily.abandon_threshold() == 3
    monkeypatch.setenv("INFERSPORTS_EMPTY_ABANDON_AFTER", "4")
    assert daily.abandon_threshold() == 4
    assert daily.abandon_reason_for(3) == REASON


def test_third_distinct_empty_day_abandons_without_done(monkeypatch, tmp_path):
    pulled = []
    clock = Clock(dt.date(2026, 12, 2))

    def do_day(local_day, health, stale_feed):
        pulled.append((clock.day.isoformat(), local_day.isoformat()))
        return _empty(local_day.isoformat())

    _install(monkeypatch, tmp_path, clock, do_day)
    monkeypatch.setattr(sys, "argv", ["infersports_daily.py", "--days", TARGET])

    _run()
    state = _read_state()
    assert state["empty_attempts"][TARGET] == ["2026-12-02"]
    assert TARGET not in state.get("abandoned", {})
    assert TARGET not in state["done"]
    assert _last_run()["days"][0]["not_marked_done"] == "empty_events"
    assert _last_run()["days"][0]["empty_attempt_count"] == 1

    clock.day = dt.date(2026, 12, 3)
    _run()
    state = _read_state()
    assert state["empty_attempts"][TARGET] == ["2026-12-02", "2026-12-03"]
    assert TARGET not in state.get("abandoned", {})
    assert TARGET not in state["done"]
    assert _last_run()["days"][0]["not_marked_done"] == "empty_events"

    clock.day = dt.date(2026, 12, 4)
    _run()
    state = _read_state()
    assert state["empty_attempts"][TARGET] == ["2026-12-02", "2026-12-03", "2026-12-04"]
    assert state["abandoned"][TARGET]["reason"] == REASON
    assert state["abandoned"][TARGET]["attempt_days"] == ["2026-12-02", "2026-12-03", "2026-12-04"]
    assert TARGET not in state["done"]
    row = _last_run()["days"][0]
    assert row["finished"] == 0
    assert row["not_marked_done"] == REASON
    assert row["abandon_reason"] == REASON
    assert row.get("skipped") is None

    clock.day = dt.date(2026, 12, 5)
    _run()
    assert pulled == [
        ("2026-12-02", TARGET),
        ("2026-12-03", TARGET),
        ("2026-12-04", TARGET),
    ]
    skipped = _last_run()["days"][0]
    assert skipped["skipped"] == "abandoned"
    assert skipped["not_marked_done"] == REASON
    assert skipped["abandon_reason"] == REASON
    assert TARGET not in _read_state()["done"]


def test_same_beijing_day_counts_once(monkeypatch, tmp_path):
    clock = Clock(dt.date(2026, 12, 2))

    def do_day(local_day, health, stale_feed):
        return _empty(local_day.isoformat())

    _install(monkeypatch, tmp_path, clock, do_day)
    monkeypatch.setattr(sys, "argv", ["infersports_daily.py", "--days", TARGET])
    _run()
    _run()
    state = _read_state()
    assert state["empty_attempts"][TARGET] == ["2026-12-02"]
    assert TARGET not in state.get("abandoned", {})
    assert TARGET not in state["done"]
    assert _last_run()["days"][0]["not_marked_done"] == "empty_events"
    assert _last_run()["days"][0]["empty_attempt_count"] == 1


def test_reserve_skip_does_not_accumulate_or_clear(monkeypatch, tmp_path):
    clock = Clock(dt.date(2026, 12, 4))
    called = []

    def do_day(local_day, health, stale_feed):
        called.append(local_day.isoformat())
        return _empty(local_day.isoformat())

    _install(monkeypatch, tmp_path, clock, do_day)
    _write_state({"done": {}, "empty_attempts": {TARGET: ["2026-12-02"]}})
    monkeypatch.setattr(daily, "reserve_reached", lambda *args, **kwargs: True)
    monkeypatch.setattr(sys, "argv", ["infersports_daily.py", "--days", TARGET, "2026-12-03"])
    _run()
    assert called == []
    state = _read_state()
    assert state["empty_attempts"][TARGET] == ["2026-12-02"]
    assert TARGET not in state.get("abandoned", {})
    assert _last_run()["days"] == [{"day": TARGET, "skipped": "reserve"}]

    monkeypatch.setattr(daily, "reserve_reached", lambda *args, **kwargs: False)
    clock.day = dt.date(2026, 12, 6)
    monkeypatch.setattr(sys, "argv", ["infersports_daily.py", "--days", TARGET])
    _run()
    state = _read_state()
    assert called == [TARGET]
    assert state["empty_attempts"][TARGET] == ["2026-12-02", "2026-12-06"]
    assert TARGET not in state.get("abandoned", {})
    assert _last_run()["days"][0]["not_marked_done"] == "empty_events"


def test_success_writes_done_and_clears_empty_attempts(monkeypatch, tmp_path):
    clock = Clock(dt.date(2026, 12, 4))

    def do_day(local_day, health, stale_feed):
        return _ok(local_day.isoformat(), 6)

    _install(monkeypatch, tmp_path, clock, do_day)
    _write_state({"done": {}, "empty_attempts": {TARGET: ["2026-12-02", "2026-12-03"]}})
    monkeypatch.setattr(sys, "argv", ["infersports_daily.py", "--days", TARGET])
    _run()
    state = _read_state()
    assert TARGET not in state.get("empty_attempts", {})
    assert state["done"][TARGET]["finished"] == 6
    assert TARGET not in state.get("abandoned", {})
    assert "not_marked_done" not in _last_run()["days"][0]

    clock.day = dt.date(2026, 12, 5)
    monkeypatch.setattr(daily, "do_day", lambda local_day, health, stale_feed: _empty(local_day.isoformat()))
    _run()
    state = _read_state()
    assert state["empty_attempts"][TARGET] == ["2026-12-05"]
    assert TARGET not in state.get("abandoned", {})
    assert state["done"][TARGET]["finished"] == 6


def test_empty_retry_keeps_daily_files_until_next_success(monkeypatch, tmp_path):
    clock = Clock(dt.date(2026, 12, 2))
    _install(monkeypatch, tmp_path, clock, daily.do_day)
    raw, merged = tmp_path / "raw", tmp_path / "merged"
    monkeypatch.setattr(daily, "RAW", str(raw))
    monkeypatch.setattr(daily, "MERGED", str(merged))
    monkeypatch.setattr(sys, "argv", ["infersports_daily.py", "--days", TARGET])
    events = []

    def req(path, body=None):
        if path.startswith("/v1/events?"):
            return {"data": events}
        if path == "/v1/odds/batch":
            return {"data": [{"event_id": i, "odds": {}} for i in body["event_ids"]]}
        return _fake_req(path, body)

    monkeypatch.setattr(daily, "req", req)
    files = (raw / TARGET / "events_finished.json", raw / TARGET / "odds_batch.json", merged / f"{TARGET}.json")
    _run()
    assert [json.loads(p.read_text()) for p in files] == [
        {"health": _fake_req("/health"), "events": []}, [], [],
    ]
    assert TARGET not in _read_state()["done"]

    event = {"id": 1, "scheduled_at": f"{TARGET}T08:00:00Z", "status": "finished"}
    events.append(event)
    _run()
    done = _read_state()["done"][TARGET]
    assert done["finished"] == 1
    saved = [p.read_bytes() for p in files]

    events.clear()
    clock.day += dt.timedelta(days=1)
    _run()
    assert [p.read_bytes() for p in files] == saved
    assert _read_state()["done"][TARGET] == done
    assert _read_state()["empty_attempts"][TARGET] == ["2026-12-03"]
    assert _last_run()["days"][0]["finished"] == 0

    events.append({**event, "id": 2})
    _run()
    raw_events, batches, records = [json.loads(p.read_text()) for p in files]
    assert raw_events["events"] == events
    assert batches[0]["data"][0]["event_id"] == 2
    assert records[0]["meta"]["event_id"] == 2
    assert TARGET not in _read_state()["empty_attempts"]


def test_default_days_keep_legacy_yesterday_and_drop_abandoned():
    state = {"done": {"2026-11-02": {"finished": 1}, "2026-12-04": {"finished": 3}}}
    yday = dt.date(2026, 12, 4)
    legacy = [
        daily.GAP_START + dt.timedelta(days=i)
        for i in range((yday - daily.GAP_START).days + 1)
    ]
    legacy = [day for day in legacy if day == yday or day.isoformat() not in state["done"]]
    assert daily.select_default_days(state, yday) == legacy

    state["abandoned"] = {
        "2026-11-20": _abandon_record(["2026-11-21", "2026-11-22", "2026-11-23"]),
        "2026-12-04": _abandon_record(["2026-12-05", "2026-12-06", "2026-12-07"]),
    }
    selected = daily.select_default_days(state, yday)
    assert dt.date(2026, 11, 20) in legacy
    assert dt.date(2026, 11, 20) not in selected
    assert yday in legacy
    assert yday not in selected
    assert dt.date(2026, 11, 2) not in selected
    assert dt.date(2026, 9, 15) in selected


def test_default_run_skips_abandoned_but_still_pulls_done_yesterday(monkeypatch, tmp_path):
    today = dt.date(2026, 12, 5)
    yday = today - dt.timedelta(days=1)
    clock = Clock(today)
    pulled = []

    def do_day(local_day, health, stale_feed):
        pulled.append(local_day.isoformat())
        return _ok(local_day.isoformat())

    _install(monkeypatch, tmp_path, clock, do_day)
    done = {}
    day = daily.GAP_START
    while day <= yday:
        done[day.isoformat()] = {"day": day.isoformat(), "finished": 1}
        day += dt.timedelta(days=1)
    done.pop(TARGET)
    _write_state({
        "done": done,
        "abandoned": {TARGET: _abandon_record(["2026-12-02", "2026-12-03", "2026-12-04"])},
        "empty_attempts": {TARGET: ["2026-12-02", "2026-12-03", "2026-12-04"]},
    })
    monkeypatch.setattr(sys, "argv", ["infersports_daily.py"])
    _run()
    assert pulled == [yday.isoformat()]
    assert TARGET not in _read_state()["done"]
    assert _read_state()["abandoned"][TARGET]["reason"] == REASON


def test_abandoned_yesterday_is_not_pulled(monkeypatch, tmp_path):
    today = dt.date(2026, 12, 5)
    yday = today - dt.timedelta(days=1)
    clock = Clock(today)
    pulled = []

    def do_day(local_day, health, stale_feed):
        pulled.append(local_day.isoformat())
        return _empty(local_day.isoformat())

    _install(monkeypatch, tmp_path, clock, do_day)
    done = {}
    day = daily.GAP_START
    while day <= yday:
        done[day.isoformat()] = {"day": day.isoformat(), "finished": 1}
        day += dt.timedelta(days=1)
    yday_key = yday.isoformat()
    _write_state({
        "done": done,
        "abandoned": {yday_key: _abandon_record(["2026-12-02", "2026-12-03", "2026-12-04"])},
    })
    monkeypatch.setattr(sys, "argv", ["infersports_daily.py"])
    _run()
    assert pulled == []
    assert yday_key in _read_state()["done"]
    assert yday_key in _read_state()["abandoned"]


def test_explicit_days_skip_abandoned_and_still_count_other_empty(monkeypatch, tmp_path):
    clock = Clock(dt.date(2026, 12, 6))
    pulled = []

    def do_day(local_day, health, stale_feed):
        pulled.append(local_day.isoformat())
        return _empty(local_day.isoformat())

    _install(monkeypatch, tmp_path, clock, do_day)
    _write_state({
        "done": {},
        "abandoned": {TARGET: _abandon_record(["2026-12-02", "2026-12-03", "2026-12-04"])},
        "empty_attempts": {TARGET: ["2026-12-02", "2026-12-03", "2026-12-04"]},
    })
    monkeypatch.setattr(sys, "argv", ["infersports_daily.py", "--days", TARGET, "2026-12-02"])
    _run()
    assert pulled == ["2026-12-02"]
    days = _last_run()["days"]
    assert days[0]["day"] == TARGET
    assert days[0]["skipped"] == "abandoned"
    assert days[0]["not_marked_done"] == REASON
    assert days[1]["day"] == "2026-12-02"
    assert days[1]["not_marked_done"] == "empty_events"
    assert days[1]["empty_attempt_days"] == ["2026-12-06"]
    state = _read_state()
    assert state["empty_attempts"][TARGET] == ["2026-12-02", "2026-12-03", "2026-12-04"]
    assert state["empty_attempts"]["2026-12-02"] == ["2026-12-06"]
    assert TARGET not in state["done"]
    assert "2026-12-02" not in state["done"]


def test_env_threshold_two_abandons_on_second_day(monkeypatch, tmp_path):
    clock = Clock(dt.date(2026, 12, 2))

    def do_day(local_day, health, stale_feed):
        return _empty(local_day.isoformat())

    _install(monkeypatch, tmp_path, clock, do_day)
    monkeypatch.setenv("INFERSPORTS_EMPTY_ABANDON_AFTER", "2")
    monkeypatch.setattr(sys, "argv", ["infersports_daily.py", "--days", TARGET])
    _run()
    assert TARGET not in _read_state().get("abandoned", {})
    clock.day = dt.date(2026, 12, 3)
    _run()
    state = _read_state()
    assert state["abandoned"][TARGET]["reason"] == "abandoned_empty_2_effective_days"
    assert state["abandoned"][TARGET]["attempt_days"] == ["2026-12-02", "2026-12-03"]
    assert TARGET not in state["done"]
    assert _last_run()["days"][0]["not_marked_done"] == "abandoned_empty_2_effective_days"
