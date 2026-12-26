"""两日隔离样例。走真实投影生成证据，再在样例里模拟缺行、撤回与人工保留。"""
import hashlib
import json
import socket
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timedelta

import pytest

import audit_rule_odds as cli
from app import db, odds_audit, project_rule_odds


DAY = "2026-11-07"
NEXT = "2026-11-08"
NOW = datetime.fromisoformat("2026-11-07T16:00:00+08:00")


def sample_tree(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_RULE_ODDS_FROM_SNAPSHOT", "1")
    path = tmp_path / "sample #1.db"
    live = tmp_path / "live"
    for folder in ("plan", "state", "rescue_queue/pending"):
        (live / folder).mkdir(parents=True)
    (live / "rescue_queue/pending/keep.json").write_text("{}", encoding="utf-8")
    with closing(sqlite3.connect(path)) as c:
        db.apply_schema(c)
        for day, n in [(DAY, 12), (NEXT, 1)]:
            ids, targets, state = [], [], {}
            for i in range(1, n + 1):
                uid = f"{day}|样{i:03}"
                mid = c.execute("INSERT INTO matches(match_uid,jingcai_date,home_team,away_team) VALUES(?,?,?,?)",
                                (uid, day, "甲", "乙")).lastrowid
                ids.append(mid)
                for ph, var, ch, point, hour, status in (
                    ("mid", "rule", "rule", "mid", 14, "captured"),
                    ("live", "rule_1110", "rule", "rule_1110", 11, "no_odds"),
                    ("close", "rule", "rule", "close", 19, None),
                    ("mid", "real", "actual", "t8", 12, "missed"),
                ):
                    key = f"{uid}|{ph}|{var}"
                    at = f"{day}T{hour}:00:00+08:00"
                    targets.append(dict(match_uid=uid, target_key=key, phase=ph, phase_variant=var,
                                        channel=ch, point=point, target_at=at, kickoff_at=f"{day}T20:00:00+08:00"))
                    if status:
                        state[key] = {"status": status, "fetched_at": at, "raw_path": "never-output"}
                for market in ("asian", "euro_1x2"):
                    c.execute("""
                        INSERT INTO odds_snapshot(match_id,book,market,channel,point,line,water_home,water_away,
                            water_src,water_censored,price_home,price_draw,price_away,source,recorded_at,target_at,extras_json)
                        VALUES(?,'pinnacle',?,'rule','mid',-0.25,0.9,0.96,'actual',0,1.91,3.41,4.2,'5df_live',?,?,?)
                    """, (mid, market, day + "T14:00:01+08:00", day + "T14:00:00+08:00",
                          '{"orientation":"unverified"}' if i == 6 else '{}'))
            assert project_rule_odds.apply_live_rule_projection(c, ids)["ok"]
            (live / f"plan/{day}.json").write_text(json.dumps(dict(jingcai_date=day, targets=targets)), encoding="utf-8")
            (live / f"state/captured_{day}.json").write_text(json.dumps(state), encoding="utf-8")
        c.execute("DELETE FROM odds_asian WHERE match_id=2")
        c.execute("DELETE FROM odds_snapshot WHERE match_id=3 AND market='asian'")
        c.execute("UPDATE odds_asian SET home_water=1.1 WHERE match_id=4")
        c.execute("UPDATE odds_euro_home SET draw_win=2.5 WHERE match_id=4")
        c.execute("UPDATE odds_asian SET extras_json=? WHERE match_id=7", ('{"source":"manual"}',))
        c.execute("UPDATE odds_asian SET extras_json=NULL WHERE match_id=8")
        for i, key, value in ((5, "note", "never-output"), (9, "snapshot_id", 1010),
                              (10, "snapshot_target_at", "2026-11-07T13:00:00+08:00"),
                              (11, "sign_convention", "different"), (12, "snapshot_recorded_at", None)):
            meta = json.loads(c.execute("SELECT extras_json FROM odds_asian WHERE match_id=?", (i,)).fetchone()[0])
            meta[key] = value
            c.execute("UPDATE odds_asian SET extras_json=? WHERE match_id=?", (json.dumps(meta), i))
        c.commit()
    return path, live


def test_audit_two_days_is_readonly_and_reproducible(tmp_path, monkeypatch, capsys):
    path, live = sample_tree(tmp_path, monkeypatch)
    def digest():
        return {p.relative_to(tmp_path): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in tmp_path.rglob("*") if p.is_file()}

    before = digest()
    connect = sqlite3.connect

    def readonly(name, *args, **kwargs):
        assert name == path.resolve().as_uri() + "?mode=ro" and kwargs.get("uri")
        return connect(name, *args, **kwargs)

    def refuse(*args, **kwargs):
        pytest.fail("只读审计不得请求或入队")

    monkeypatch.setattr(sqlite3, "connect", readonly)
    monkeypatch.setattr(socket, "socket", refuse)
    monkeypatch.setattr(cli.gaps, "apply_enqueue", refuse)
    monkeypatch.setattr(cli.gaps.rq, "enqueue_gap_targets", refuse)
    monkeypatch.setenv("PROJECT_RULE_ODDS_FROM_SNAPSHOT", "0")
    monkeypatch.setattr(sys, "argv", ["audit_rule_odds", "--date", DAY, "--as-of", NOW.isoformat(),
                                      "--db", str(path), "--live-dir", str(live)])
    assert cli.main() == 0
    output = capsys.readouterr().out
    assert "never-output" not in output
    result = json.loads(output)
    assert result == cli.audit(path, live, DAY, NOW)
    assert result["lag_n"] == result["counts"]["missing_projection"] == 1
    assert result["matches"] == 12 and result["cells"] == 12 * 16
    assert result["scan"]["eligible"] == 48 and len(result["scan"]["gaps"]) == 13
    # 真实通道 12 次错过，另有第 3 场的采集状态仍为成功，而对应亚盘快照已撤。
    assert [g["target_key"] for g in result["scan"]["gaps"]
            if "odds_snapshot_empty_despite_success" in g["gap_reasons"]] == [DAY + "|样003|mid|rule"]
    assert not result["projection_enabled"]
    cases = {r["match_id"]: r for r in result["rows"]
             if r["book"] == "pinnacle" and r["market"] == "asian" and r["point"] == "mid"}
    assert [r["reason"] for r in cases.values()] == [
        "ok", "missing_projection", "source_withdrawn", "value_mismatch", "manual_kept", "excluded",
        "manual_kept", "source_unknown", "source_mismatch", "source_mismatch", "source_mismatch", "source_unknown"]
    assert cases[1]["snapshot_id"] == cases[1]["referenced_snapshot_id"]
    assert cases[3]["rule_id"] and cases[3]["referenced_snapshot_id"]
    assert cases[4]["differences"] == ["home_water"]
    assert cases[6]["excluded_reason"] == "orientation_unverified"
    assert cases[11]["differences"] == ["sign_convention"]
    assert any(r.get("differences") == ["draw_win"] for r in result["rows"])
    assert result["counts"]["not_due"] == result["counts"]["no_odds"] == 48
    assert result["counts"]["missing_snapshot"] == 72
    other = cli.audit(path, live, NEXT, NOW + timedelta(days=1))
    assert other == cli.audit(path, live, NEXT, NOW + timedelta(days=1))
    assert other["matches"] == 1 and other["counts"]["ok"] == 2
    assert all(r["match_uid"].startswith(NEXT) for r in other["rows"])
    assert before == digest()


def test_window_and_older_rows_are_not_inferred_as_gaps(tmp_path, monkeypatch):
    path, live = sample_tree(tmp_path, monkeypatch)
    assert odds_audit.WINDOW_MINUTES == cli.gaps.WIN_AFTER_MIN
    cutoff = NOW.replace(hour=14, minute=10)
    assert cli.audit(path, live, DAY, cutoff)["counts"]["in_window"] == 24
    assert not cli.audit(path, live, DAY, cutoff + timedelta(seconds=1))["counts"].get("in_window")
    empty = tmp_path / "empty-live"
    empty.mkdir()
    result = cli.audit(path, empty, DAY, NOW)
    assert not result["scan"]["plan_found"]
    assert result["counts"]["target_unknown"] == 120 and "missing_snapshot" not in result["counts"]
    assert result["counts"]["source_withdrawn"] == 1
    with pytest.raises(ValueError):
        cli.audit(path, live, "../2026-11-07", NOW)
    with pytest.raises(ValueError):
        cli.audit(path.parent / "missing.db", live, DAY, NOW)


def test_existing_reference_to_other_snapshot_and_actual_without_plan(tmp_path, monkeypatch):
    path, live = sample_tree(tmp_path, monkeypatch)
    with closing(sqlite3.connect(path)) as c:
        meta = json.loads(c.execute("SELECT extras_json FROM odds_asian WHERE match_id=3").fetchone()[0])
        meta["snapshot_id"] = c.execute("SELECT min(id) FROM odds_snapshot WHERE match_id=1").fetchone()[0]
        c.execute("UPDATE odds_asian SET extras_json=? WHERE match_id=3", (json.dumps(meta),))
        c.execute("INSERT INTO odds_snapshot(match_id,book,market,channel,point,line)"
                  " VALUES(1,'macau','asian','actual','t1',0.5)")
        c.commit()
    result = cli.audit(path, live, DAY, NOW)
    assert not result["counts"].get("source_withdrawn")
    assert any(r["match_id"] == 3 and r.get("differences") == ["snapshot_id"] for r in result["rows"])
    actual = [r for r in result["rows"] if r["point"] == "t1"]
    assert sorted(r["reason"] for r in actual) == ["ok"] + ["target_unknown"] * 3
    assert all("rule_id" not in r for r in actual)


def test_malformed_legacy_line_requires_review(tmp_path, monkeypatch):
    path, live = sample_tree(tmp_path, monkeypatch)
    with closing(sqlite3.connect(path)) as c:
        c.execute("UPDATE odds_snapshot SET line='unknown' WHERE match_id=1 AND market='asian'")
        c.commit()
    report = cli.audit(path, live, DAY, NOW)
    assert any(r["match_id"] == 1 and r["reason"] == "source_unknown" for r in report["rows"])
