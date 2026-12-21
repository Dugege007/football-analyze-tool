"""采集入库挂上规则盘投影：新增行、旧行不变、开关关闭不投影、缺行则批次失败。"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

import live_capture as lc
import test_live_capture as tlc


@pytest.fixture
def env(tmp_path, monkeypatch):
    for name in ("D_ALL", "D_PIN", "D_CSL", "D_PLAN", "D_STAGE", "D_STATE", "D_LOG", "D_SUM", "D_BAK"):
        monkeypatch.setattr(lc, name, tmp_path / name.lower())
    monkeypatch.setattr(lc, "LIVE", tmp_path)
    db = tmp_path / "v2d3" / "app.db"
    tlc._init_isolated_db(db)
    root = tmp_path.resolve()
    original = lc.ingest

    def guarded(day, db=lc.REPLICA_DB, dry_run=False, create_missing_matches=None):
        resolved = db.resolve()
        if resolved != root and root not in resolved.parents:
            raise AssertionError(f"测试拒绝打开临时目录以外的库：{resolved}")
        return original(day, db, dry_run=dry_run, create_missing_matches=create_missing_matches)

    monkeypatch.setattr(lc, "ingest", guarded)
    monkeypatch.setenv("STAGE_MARKS_DIR", str(tmp_path / "stage-marks"))
    monkeypatch.delenv("DUAL_WRITE_ODDS_ASIAN", raising=False)
    return tmp_path, db


def _odds():
    raw = tlc._sample_odds()
    asian = {"line": -0.25, "home": 1.90, "away": 1.95}
    ou = {"line": 2.5, "over": 1.85, "under": 1.95}
    euro = {"home": 1.80, "draw": 3.40, "away": 4.20}
    raw["data"]["bookmakers"].append({
        "slug": "pinnacle",
        "odds": {
            "asian_handicap": {"closing": dict(asian), "opening": dict(asian)},
            "goal_line": {"closing": dict(ou), "opening": dict(ou)},
            "1x2": {"closing": dict(euro), "opening": dict(euro)},
        },
    })
    return raw


def _stage_close(raw_path: str):
    plan = tlc._plan()
    tlc._stage(
        plan,
        "2026-10-08|四002|close|rule",
        _odds(),
        mutate=lambda row: row.__setitem__("raw_path", raw_path),
    )
    return plan


def test_ingest_projects_new_rows_and_keeps_old(env, monkeypatch):
    tmp, db = env
    monkeypatch.setenv("PROJECT_RULE_ODDS_FROM_SNAPSHOT", "1")
    _stage_close("all/2026-10-08/2_real.json")
    report = lc.ingest("2026-10-08", db, create_missing_matches=True)
    assert report["rule_odds"]["enabled"] is True
    assert report["rule_odds"]["ok"] is True
    assert report["rule_odds"]["inserted_asian"] == 2
    assert report["rule_odds"]["inserted_euro"] == 2
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    match_id = conn.execute(
        "SELECT id FROM matches WHERE match_uid='2026-10-08|四002'"
    ).fetchone()["id"]
    macau = conn.execute(
        """
        SELECT handicap, home_water FROM odds_asian
        WHERE match_id=? AND book='macau' AND phase='close'
        """,
        (match_id,),
    ).fetchone()
    pinnacle = conn.execute(
        """
        SELECT handicap FROM odds_asian
        WHERE match_id=? AND book='pinnacle' AND phase='close'
        """,
        (match_id,),
    ).fetchone()
    # 快照 line=-0.25（API 负＝主让）→ 规则盘 +0.25。
    assert macau["handicap"] == pytest.approx(0.25)
    assert macau["home_water"] == pytest.approx(0.9)
    assert pinnacle["handicap"] == pytest.approx(0.25)
    euro = conn.execute(
        """
        SELECT home_win, draw_win, away_win, src FROM odds_euro_home
        WHERE match_id=? AND book='pinnacle' AND phase='close'
        """,
        (match_id,),
    ).fetchone()
    assert (euro["home_win"], euro["draw_win"], euro["away_win"]) == (1.8, 3.4, 4.2)
    assert euro["src"] == "snapshot_rule_project"
    assert conn.execute(
        "SELECT count(*) FROM odds_asian WHERE book='crown'"
    ).fetchone()[0] == 0
    conn.execute(
        "UPDATE odds_asian SET handicap=9.9 WHERE match_id=? AND book='macau' AND phase='close'",
        (match_id,),
    )
    conn.execute(
        """
        INSERT INTO odds_asian (match_id, book, phase, handicap, home_water, away_water)
        VALUES (?,?,?,?,?,?)
        """,
        (match_id, "crown", "close", 1.5, 0.8, 0.9),
    )
    conn.commit()
    conn.close()
    _stage_close("all/2026-10-08/2_real.json")
    again = lc.ingest("2026-10-08", db)
    assert again["rule_odds"]["ok"] is True
    assert again["rule_odds"]["inserted_asian"] == 0
    assert again["rule_odds"]["inserted_euro"] == 0
    conn = sqlite3.connect(db)
    assert conn.execute(
        "SELECT handicap FROM odds_asian WHERE match_id=? AND book='macau' AND phase='close'",
        (match_id,),
    ).fetchone()[0] == 9.9
    assert conn.execute(
        "SELECT handicap, home_water, away_water FROM odds_asian WHERE match_id=? AND book='crown'",
        (match_id,),
    ).fetchone() == (1.5, 0.8, 0.9)
    assert conn.execute(
        "SELECT count(*) FROM odds_asian WHERE match_id=? AND book IN ('pinnacle','macau')",
        (match_id,),
    ).fetchone()[0] == 2
    conn.close()


def _stage_sign_reversal(db):
    # 初盘、临盘均为 -0.25，中盘为 +0.25。先让中盘投影，临盘到齐后才触发拦截。
    raw = _odds()
    for book in raw["data"]["bookmakers"]:
        book["odds"]["asian_handicap"]["closing"]["line"] = 0.25
    tlc._stage(tlc._plan(), "2026-10-08|四002|mid|rule", raw,
               mutate=lambda row: row.__setitem__("raw_path", "all/2026-10-08/2_mid.json"))
    first = lc.ingest("2026-10-08", db, create_missing_matches=True)
    assert first["sign_check"]["status"] == "pass"
    assert first["rule_odds"]["inserted_asian"] == 2
    _stage_close("all/2026-10-08/2_close.json")


def test_retract_mid_removes_only_matching_auto_rows(env, monkeypatch):
    tmp, db = env
    monkeypatch.setenv("PROJECT_RULE_ODDS_FROM_SNAPSHOT", "1")
    _stage_sign_reversal(db)
    report = lc.ingest("2026-10-08", db)
    assert report["sign_check"]["status"] == "block"
    assert report["rule_odds"]["retracted_asian_mid"] == 2
    conn = sqlite3.connect(db)
    assert conn.execute(
        "SELECT count(*) FROM odds_snapshot WHERE market='asian' AND point='mid'"
    ).fetchone()[0] == 0
    assert conn.execute("SELECT book, phase FROM odds_asian ORDER BY book").fetchall() == [
        ("macau", "close"), ("pinnacle", "close"),
    ]
    assert conn.execute("SELECT count(*) FROM odds_euro_home WHERE phase='mid'").fetchone()[0] == 2
    conn.close()
    log = (tmp / "d_log" / "ingest_undo.jsonl").read_text(encoding="utf-8").splitlines()
    ops = json.loads(log[-1])["ops"]
    assert sorted(op["old"]["book"] for op in ops if op["op"] == "delete_odds_asian") == ["macau", "pinnacle"]
    assert lc.ingest("2026-10-08", db)["rule_odds"]["retracted_asian_mid"] == 0


@pytest.mark.parametrize("change", [
    "extras_json=NULL",
    "extras_json=json_set(extras_json, '$.source', 'v2_dual_write')",
    "extras_json=json_set(extras_json, '$.snapshot_id', -1)",
    "extras_json=json_set(extras_json, '$.note', '人工确认')",
    "handicap=0.5",
    "home_water=0.99",
    "water_censored=1",
])
def test_retract_mid_preserves_manual_or_changed_rows(env, monkeypatch, change):
    _, db = env
    monkeypatch.setenv("PROJECT_RULE_ODDS_FROM_SNAPSHOT", "1")
    _stage_sign_reversal(db)
    conn = sqlite3.connect(db)
    where = "WHERE book='macau' AND phase='mid'"
    conn.execute(f"UPDATE odds_asian SET {change} {where}")
    before = conn.execute(f"SELECT * FROM odds_asian {where}").fetchone()
    assert before is not None
    conn.commit()
    conn.close()
    report = lc.ingest("2026-10-08", db)
    assert report["rule_odds"]["retracted_asian_mid"] == 1
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT * FROM odds_asian WHERE phase='mid'").fetchall() == [before]
    conn.close()


def test_retract_mid_switch_off_keeps_rule_rows(env, monkeypatch):
    _, db = env
    monkeypatch.setenv("PROJECT_RULE_ODDS_FROM_SNAPSHOT", "1")
    _stage_sign_reversal(db)
    monkeypatch.setenv("PROJECT_RULE_ODDS_FROM_SNAPSHOT", "0")
    report = lc.ingest("2026-10-08", db)
    assert report["sign_check"]["status"] == "block"
    assert report["rule_odds"]["retracted_asian_mid"] == 0
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT count(*) FROM odds_asian WHERE phase='mid'").fetchone()[0] == 2
    conn.close()


def test_switch_off_ingest_does_not_project(env, monkeypatch):
    tmp, db = env
    monkeypatch.setenv("PROJECT_RULE_ODDS_FROM_SNAPSHOT", "0")
    _stage_close("all/2026-10-08/2_real.json")
    report = lc.ingest("2026-10-08", db, create_missing_matches=True)
    assert report["written"] > 0
    assert report["rule_odds"]["enabled"] is False
    assert report["rule_odds"]["ok"] is True
    assert report["rule_odds"]["skipped"] == "switch_off"
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT count(*) FROM odds_snapshot WHERE channel='rule'").fetchone()[0] > 0
    assert conn.execute(
        "SELECT count(*) FROM odds_asian WHERE book IN ('pinnacle','macau')"
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT count(*) FROM odds_euro_home WHERE book IN ('pinnacle','macau')"
    ).fetchone()[0] == 0
    conn.close()


def test_placeholder_raw_path_is_not_projected(env, monkeypatch):
    tmp, db = env
    monkeypatch.setenv("PROJECT_RULE_ODDS_FROM_SNAPSHOT", "1")
    _stage_close("all/x.json")
    report = lc.ingest("2026-10-08", db, create_missing_matches=True)
    assert report["rule_odds"]["ok"] is True
    assert report["rule_odds"]["inserted_asian"] == 0
    assert report["rule_odds"]["inserted_euro"] == 0


def test_missing_rule_row_fails_batch_mark(env, monkeypatch):
    tmp, db = env
    monkeypatch.setenv("PROJECT_RULE_ODDS_FROM_SNAPSHOT", "1")

    def skip_projection(conn, match_ids):
        return {
            "enabled": True,
            "ok": False,
            "gaps": [{
                "jingcai_date": "2026-10-08",
                "match_id": 1,
                "book": "pinnacle",
                "market": "euro",
                "phase": "close",
                "reason": "missing_rule_row",
            }],
            "lag_n": 1,
            "inserted_asian": 0,
            "inserted_euro": 0,
        }

    monkeypatch.setattr("app.project_rule_odds.apply_live_rule_projection", skip_projection)
    _stage_close("all/2026-10-08/2_real.json")
    report = lc.ingest("2026-10-08", db, create_missing_matches=True)
    assert report["rule_odds"]["ok"] is False
    gap_list = report["rule_odds"]["gap_list"]
    payload = json.loads(Path(gap_list).read_text(encoding="utf-8"))
    assert payload["tz"] == "Asia/Shanghai"
    assert payload["gaps"][0]["phase"] == "close"
    mark = lc._rule_batch_mark(
        "close",
        {"2026-10-08"},
        {"2026-10-08": report},
        {},
    )
    assert mark["status"] == "fail" and mark["gap_n"] == 1
    mid = lc._rule_batch_mark("mid", {"2026-10-08"}, {"2026-10-08": report}, {})
    assert mid["status"] == "ok"
    errored = lc._rule_batch_mark("close", {"2026-10-08"}, {}, {"2026-10-08": "入库失败"})
    assert errored["status"] == "fail"


def test_day_summary_lists_missing_phases_and_fails_when_lagging(env, monkeypatch):
    tmp, db = env
    monkeypatch.setenv("PROJECT_RULE_ODDS_FROM_SNAPSHOT", "1")
    monkeypatch.setattr(lc, "REPLICA_DB", db)
    _stage_close("all/2026-10-08/2_real.json")
    lc.ingest("2026-10-08", db, create_missing_matches=True)
    out = lc.summary("2026-10-08")
    comp = out["rule_odds_completeness"]
    assert comp["lag_n"] == 0
    assert comp["ok"] is True
    listed = comp["missing_by_match"]
    assert listed and any("pinnacle|open" in item["absent_asian"] for item in listed)
    text = (tmp / "d_sum" / "2026-10-08.md").read_text(encoding="utf-8")
    assert "规则盘齐套" in text
    conn = sqlite3.connect(db)
    conn.execute(
        """
        DELETE FROM odds_euro_home
        WHERE book='pinnacle' AND phase='close'
        """
    )
    conn.commit()
    conn.close()
    lagged = lc.summary("2026-10-08")
    assert lagged["rule_odds_completeness"]["lag_n"] >= 1
    assert lagged["rule_odds_completeness"]["ok"] is False
    mark = json.loads((tmp / "stage-marks" / "latest" / "live.rule_odds.json").read_text(encoding="utf-8"))
    assert mark["status"] == "fail"
    assert mark["tz"] == "Asia/Shanghai"
