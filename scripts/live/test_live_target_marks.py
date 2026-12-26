"""固定应答走 tick、采集状态、临时库入库、批次标记和巡检。"""
import json
import sqlite3
from contextlib import closing
from datetime import datetime

import pytest

import live_capture as lc
import test_live_capture as fixtures
from test_live_capture import env  # noqa: F401


DAY = "2026-10-08"
NOW = datetime(2026, 10, 8, 15, tzinfo=lc.TZ)


class Client:
    remaining = 500

    def __init__(self, replies):
        self.calls = 0
        self.replies = iter(replies)

    def get(self, *_args):
        self.calls += 1
        reply = next(self.replies)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def poll(env, monkeypatch):
    folder, db = env
    monkeypatch.setenv("STAGE_MARKS_DIR", str(folder / "marks"))
    monkeypatch.setenv("DUAL_WRITE_ODDS_ASIAN", "0")
    monkeypatch.setattr(lc, "REPLICA_DB", db)
    monkeypatch.setattr(lc, "now_cn", lambda: NOW)
    plan = fixtures._plan()
    monkeypatch.setattr(lc, "ensure_plan", lambda client, day, *a, **kw: plan if day == DAY else None)
    monkeypatch.setattr(lc, "load_plan", lambda day: plan if day == DAY else None)
    monkeypatch.setattr(lc, "_run_prematch_standings", lambda *a: {"status": "ok"})
    ingest = lc.ingest
    monkeypatch.setattr(lc, "ingest", lambda d: ingest(d, db=db, create_missing_matches=True))
    selected = [t for t in plan["targets"] if t["phase"] == "mid" and t["phase_variant"] == "rule"]
    plan["targets"] = [t for t in selected if t["fixture_id"] in (1, 3)]
    for t in plan["targets"]:
        t["target_at"] = lc.iso(NOW)
    plan["n_targets"] = len(plan["targets"])
    assert len(plan["targets"]) == 2

    def run(replies):
        cl = Client(replies)
        lc.tick(cl)
        from stage_marks import check
        monkeypatch.setattr(check, "HEARTBEAT_DEFAULT", lc.D_LOG / "heartbeat.json")
        monkeypatch.setattr(check, "now_cn", lambda: NOW)
        result = check.evaluate("live", use_legacy=False)
        stages = {s["stage"]: s for s in result["stages"]}
        assert stages["live.tick"]["status"] == "ok"
        assert stages["live.tick"]["summary"]["groups"] == cl.calls == len(replies)
        return result, stages

    return plan, run


def test_error_retry_and_empty_poll(poll):
    plan, run = poll
    result, stages = run([(200, fixtures._sample_odds()), TimeoutError("test")])
    tick = stages["live.tick"]["summary"]
    assert tick["captured_targets_by_phase"]["mid"] == 1
    batch = stages["live.mid_batch"]["summary"]
    assert batch["due_targets"] == 2 and batch["captured_targets"] == 1
    assert batch["error_targets"] == 1 and batch["ingested_targets"] == 1
    assert batch["by_day"][DAY]["error_targets"] == 1
    assert result["stale_or_fail"] == ["live.mid_batch"]
    assert stages["live.day_summary"]["summary"]["targets_by_phase"]["mid|rule"]["error"] == 1
    assert not stages["live.close_batch"]["present"]
    result, stages = run([(200, fixtures._sample_odds())])
    batch = stages["live.mid_batch"]["summary"]
    assert batch["due_targets"] == batch["captured_targets"] == 1
    assert batch["targets"][0]["last_failure"]["reason"] == "TimeoutError"
    assert not result["stale_or_fail"]
    _, stages = run([])
    assert stages["live.tick"]["summary"]["due"] == 0
    assert stages["live.mid_batch"]["summary"] == batch


def test_daily_quality_reads_writer_receipts_after_timeout_and_retry(poll, env):
    from app.daily_quality import build

    plan, run = poll
    folder, db = env
    with closing(sqlite3.connect(db)) as c:
        for t in plan["targets"]:
            c.execute("INSERT INTO matches(match_uid,jingcai_date,home_team,away_team,kickoff_at)"
                      " VALUES(?,?,?,?,?)", (t["match_uid"], DAY, "主队", "客队", t["kickoff_at"]))
        c.commit()

    def report():
        with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as c:
            return build(c, DAY, now=NOW, root=folder / "marks")

    run([(200, fixtures._sample_odds()), TimeoutError()])
    first = report()
    assert first["sources"]["targets"]["status"] == "reported"
    assert first["metrics"]["due_targets"] == 2
    assert first["metrics"]["unavailable_targets"] == 1
    group, = [r for r in first["reasons"] if r["code"] == "capture_error"]
    assert group["items"][0]["target_key"] == plan["targets"][1]["target_key"]
    run([(200, fixtures._sample_odds())])
    second = report()
    assert second["metrics"]["unavailable_targets"] == 0
    assert second["metrics"]["due_targets"] == 2
    assert not any(r["code"] == "capture_error" for r in second["reasons"])


@pytest.mark.parametrize("rescued", ["asof_backfilled", "asof_backfilled_late", "rescued", "live_1110_opening_filled"])
def test_one_call_two_targets_and_rescue(poll, rescued):
    plan, run = poll
    first, second = plan["targets"]
    second.update(first, phase_variant="real", channel="actual", point="t8",
                  target_key=first["target_key"].replace("|rule", "|real"))
    _, stages = run([(503, {})])
    batch = stages["live.mid_batch"]["summary"]
    assert batch["error_targets"] == 2 and batch["captured_targets"] == 0
    state = json.loads(lc.state_path(DAY).read_text(encoding="utf-8"))
    state[first["target_key"]].update(status=rescued, asof_backfill=True, noted_at=lc.iso(NOW))
    state[second["target_key"]].update(status="no_odds", noted_at=lc.iso(NOW))
    lc.jdump(lc.state_path(DAY), state)
    result, stages = run([])
    batch = stages["live.mid_batch"]["summary"]
    assert batch["no_odds_targets"] == batch["recovered_targets"] == 1
    assert batch["captured_targets"] == 0 and not result["stale_or_fail"]
    assert all(t["last_failure"]["reason"] == "http_503" for t in batch["targets"])


def test_explicit_empty_and_unknown_are_distinct(poll):
    _, run = poll
    _, stages = run([(200, {"data": {"bookmakers": []}}), (200, {})])
    batch = stages["live.mid_batch"]
    assert batch["status"] == "fail"
    assert batch["summary"]["no_odds_targets"] == batch["summary"]["unresolved_targets"] == 1
    assert batch["summary"]["captured_targets"] == batch["summary"]["error_targets"] == 0


def test_ingest_failure_keeps_capture_count(poll, monkeypatch):
    _, run = poll
    def refuse(_day):
        raise SystemExit("test refusal")
    monkeypatch.setattr(lc, "ingest", refuse)
    _, stages = run([(200, fixtures._sample_odds()), (200, {"data": {"bookmakers": []}})])
    batch = stages["live.mid_batch"]
    assert batch["status"] == "fail"
    assert batch["summary"]["captured_targets"] == batch["summary"]["ingest_failed_targets"] == 1
    assert batch["summary"]["no_odds_targets"] == 1
    _, stages = run([])
    assert stages["live.mid_batch"]["summary"] == batch["summary"]


def test_exception_only_affects_current_phase(poll):
    plan, run = poll
    close = plan["targets"][0]
    close.update(phase="close", point="close", target_key=close["target_key"].replace("|mid", "|close"))
    result, stages = run([(200, fixtures._sample_odds()), TimeoutError()])
    assert stages["live.close_batch"]["status"] == "ok"
    assert result["stale_or_fail"] == ["live.mid_batch"]


def test_missing_opening_and_repeated_target(poll):
    plan, run = poll
    first = plan["targets"][0]
    first.update(phase="live", point="rule_1110", phase_variant="rule_1110",
                 target_key=first["match_uid"] + "|live|rule_1110")
    plan["targets"] = [first, dict(first)]
    raw = fixtures._sample_odds()
    for book in raw["data"]["bookmakers"]:
        for market in book["odds"].values():
            market.pop("opening")
    result, stages = run([(200, raw)])
    batch = stages["live.open_batch"]["summary"]
    assert batch["due_targets"] == batch["unresolved_targets"] == 1
    assert batch["captured_targets"] == 0
    assert result["stale_or_fail"] == ["live.open_batch"]


def test_receipt_failure_does_not_report_success(poll, monkeypatch):
    _, run = poll
    def refuse(*a, **kw):
        raise OSError("read-only sample")
    with monkeypatch.context() as patch:
        patch.setattr(lc.target_receipts, "write_stage_mark", refuse)
        result, stages = run([(200, fixtures._sample_odds()), (200, fixtures._sample_odds())])
    assert stages["live.mid_batch"]["summary"]["unresolved_targets"] == 2
    assert result["stale_or_fail"] == ["live.mid_batch"]
    after, stages = run([])
    assert not after["stale_or_fail"]
    assert stages["live.mid_batch"]["summary"]["ingested_targets"] == 2


def test_another_success_does_not_clear_failed_target(poll):
    plan, run = poll
    one, two = plan["targets"]
    plan["targets"] = [one]
    run([(503, {})])
    plan["targets"].append(two)
    result, stages = run([(200, fixtures._sample_odds())])
    batch = stages["live.mid_batch"]["summary"]
    assert batch["captured_targets"] == 1 and batch["error_targets"] == 0
    assert [r["target_key"] for r in batch["open_issues"]] == [one["target_key"]]
    assert result["stale_or_fail"] == ["live.mid_batch"]


def test_unavailable_receipt_keeps_prior_issue_and_rescue_outside_plan(poll, monkeypatch):
    plan, run = poll
    one, two = plan["targets"]
    plan["targets"] = [one]
    run([(503, {})])
    plan["targets"] = [two]
    with monkeypatch.context() as patch:
        def refuse(*args, **kwargs):
            raise OSError("unwritable")

        patch.setattr(lc.target_receipts, "write_stage_mark", refuse)
        _, stages = run([(200, fixtures._sample_odds())])
    pending = stages["live.mid_batch"]["summary"]["open_issues"]
    assert {r["target_key"] for r in pending} == {one["target_key"], two["target_key"]}
    state = json.loads(lc.state_path(DAY).read_text(encoding="utf-8"))
    state[one["target_key"]].update(status="asof_backfilled", noted_at=lc.iso(NOW))
    lc.jdump(lc.state_path(DAY), state)
    result, stages = run([])
    assert not result["stale_or_fail"]
    batch = stages["live.mid_batch"]["summary"]
    assert batch["recovered_targets"] == batch["ingested_targets"] == 1
    assert not batch["open_issues"]


def test_two_days_are_attributed_by_target_key(tmp_path, monkeypatch):
    from target_receipts import reconcile
    monkeypatch.setenv("STAGE_MARKS_DIR", str(tmp_path))
    plans, due = [], []
    for day in ("2026-10-07", "2026-10-08"):
        key = day + "|同号|close|rule"
        t = dict(target_key=key, match_uid=day + "|同号", phase="close", target_at=lc.iso(NOW))
        plans.append({"jingcai_date": day, "targets": [t]})
        due.append(t)
    def state(day):
        return ({day + "|同号|close|rule": {"status": "no_odds"}}, {})
    _, groups = reconcile(plans, due, [], {due[0]["target_key"]: "TimeoutError"}, {}, state, lc.iso(NOW))
    by_day = groups["close"]["by_day"]
    assert by_day["2026-10-07"]["error_targets"] == by_day["2026-10-08"]["no_odds_targets"] == 1
    assert by_day["2026-10-08"]["error_targets"] == by_day["2026-10-07"]["no_odds_targets"] == 0
