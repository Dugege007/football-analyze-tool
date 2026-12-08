"""规则盘投影：只补缺失键、旧行不变、开关关闭不投影、缺行时断言失败。"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from app.db import apply_schema  # noqa: E402
from app.project_rule_odds import (  # noqa: E402
    SRC_TAG,
    apply_live_rule_projection,
    audit_batch_rule_rows,
    projection_enabled,
    rule_odds_day_report,
)


def _db(tmp_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(tmp_path / "app.db")
    conn.row_factory = sqlite3.Row
    apply_schema(conn)
    return conn


def _match(conn: sqlite3.Connection, uid: str = "2026-12-08|一001") -> int:
    conn.execute(
        """
        INSERT INTO matches (match_uid, scope, jingcai_date, home_team, away_team)
        VALUES (?, 'jingcai', '2026-12-08', '主队', '客队')
        """,
        (uid,),
    )
    return int(conn.execute("SELECT id FROM matches WHERE match_uid=?", (uid,)).fetchone()[0])


def _snap(conn, match_id: int, *, book: str, market: str, point: str, line=None,
          prices=None, waters=None, extras=None, source: str = "5df_live") -> None:
    prices = prices or (None, None, None)
    waters = waters or (None, None)
    conn.execute(
        """
        INSERT INTO odds_snapshot (
          match_id, book, market, channel, point, line,
          price_home, price_draw, price_away, water_home, water_away,
          water_src, source, extras_json
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            match_id, book, market, "rule", point, line,
            prices[0], prices[1], prices[2], waters[0], waters[1],
            "actual", source, json.dumps(extras or {}, ensure_ascii=False),
        ),
    )


def _asian_row(conn, match_id: int, book: str, phase: str):
    return conn.execute(
        """
        SELECT handicap, home_water, away_water, extras_json
        FROM odds_asian WHERE match_id=? AND book=? AND phase=?
        """,
        (match_id, book, phase),
    ).fetchone()


def test_projection_enabled_defaults_on(monkeypatch):
    monkeypatch.delenv("PROJECT_RULE_ODDS_FROM_SNAPSHOT", raising=False)
    assert projection_enabled() is True
    monkeypatch.setenv("PROJECT_RULE_ODDS_FROM_SNAPSHOT", "0")
    assert projection_enabled() is False
    monkeypatch.setenv("PROJECT_RULE_ODDS_FROM_SNAPSHOT", "off")
    assert projection_enabled() is False


def test_projects_missing_rows_and_leaves_old_rows(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_RULE_ODDS_FROM_SNAPSHOT", "1")
    conn = _db(tmp_path)
    match_id = _match(conn)
    # 旧行：同键不改；另一家不在投影范围，也不改。
    conn.execute(
        """
        INSERT INTO odds_asian (match_id, book, phase, handicap, home_water, away_water, extras_json)
        VALUES (?,?,?,?,?,?,?)
        """,
        (match_id, "pinnacle", "close", 9.9, 0.11, 0.22, '{"source":"legacy"}'),
    )
    conn.execute(
        """
        INSERT INTO odds_asian (match_id, book, phase, handicap, home_water, away_water)
        VALUES (?,?,?,?,?,?)
        """,
        (match_id, "crown", "close", 1.5, 0.8, 0.9),
    )
    _snap(conn, match_id, book="pinnacle", market="asian", point="close", line=-0.25,
          waters=(0.91, 0.95), extras={"orientation": "same", "raw_path": "all/2026-12-08/9.json"})
    _snap(conn, match_id, book="macau", market="asian", point="close", line=0.0,
          waters=(0.88, 0.98), extras={"orientation": "same"})
    _snap(conn, match_id, book="macau", market="asian", point="open", line=0.5,
          waters=(0.86, 1.00), extras={"orientation": "same"})
    _snap(conn, match_id, book="pinnacle", market="euro_1x2", point="close",
          prices=(1.8, 3.4, 4.2), extras={"orientation": "same"})
    _snap(conn, match_id, book="macau", market="euro_1x2", point="mid",
          prices=(2.1, 3.2, 3.3), extras={"orientation": "unverified"})
    _snap(conn, match_id, book="pinnacle", market="euro_1x2", point="open",
          prices=(1.7, 3.5, 4.5), extras={"orientation": "same", "raw_path": "all/x.json", "fixture_id": 1})
    before_pin = tuple(_asian_row(conn, match_id, "pinnacle", "close"))
    before_crown = tuple(_asian_row(conn, match_id, "crown", "close"))

    report = apply_live_rule_projection(conn, [match_id])
    conn.commit()

    assert report["enabled"] is True and report["ok"] is True
    assert report["inserted_asian"] == 2  # 澳门 close（平手）+ open
    assert report["inserted_euro"] == 1  # 平博 close；澳门 unverified 与占位初盘排除
    assert tuple(_asian_row(conn, match_id, "pinnacle", "close")) == before_pin
    assert tuple(_asian_row(conn, match_id, "crown", "close")) == before_crown
    macau_close = _asian_row(conn, match_id, "macau", "close")
    macau_open = _asian_row(conn, match_id, "macau", "open")
    assert macau_close["handicap"] == 0.0
    assert macau_close["home_water"] == pytest.approx(0.88)
    assert macau_open["handicap"] == pytest.approx(-0.5)
    euro = conn.execute(
        """
        SELECT home_win, draw_win, away_win, src FROM odds_euro_home
        WHERE match_id=? AND book='pinnacle' AND phase='close'
        """,
        (match_id,),
    ).fetchone()
    assert (euro["home_win"], euro["draw_win"], euro["away_win"]) == (1.8, 3.4, 4.2)
    assert euro["src"] == SRC_TAG
    assert conn.execute(
        "SELECT count(*) FROM odds_euro_home WHERE match_id=? AND book='macau'",
        (match_id,),
    ).fetchone()[0] == 0
    again = apply_live_rule_projection(conn, [match_id])
    assert again["inserted_asian"] == 0 and again["inserted_euro"] == 0 and again["ok"] is True
    conn.close()


def test_switch_off_does_not_project(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_RULE_ODDS_FROM_SNAPSHOT", "0")
    conn = _db(tmp_path)
    match_id = _match(conn)
    _snap(conn, match_id, book="pinnacle", market="asian", point="close", line=-1.0,
          waters=(0.9, 0.9), extras={"orientation": "same"})
    _snap(conn, match_id, book="macau", market="euro_1x2", point="close",
          prices=(1.9, 3.3, 4.0), extras={"orientation": "same"})
    report = apply_live_rule_projection(conn, [match_id])
    conn.commit()
    assert report["enabled"] is False and report["ok"] is True and report["skipped"] == "switch_off"
    assert conn.execute("SELECT count(*) FROM odds_asian").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM odds_euro_home").fetchone()[0] == 0
    conn.close()


def test_missing_rule_row_fails_audit(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_RULE_ODDS_FROM_SNAPSHOT", "1")
    conn = _db(tmp_path)
    match_id = _match(conn)
    _snap(conn, match_id, book="pinnacle", market="asian", point="close", line=-0.25,
          waters=(0.9, 0.95), extras={"orientation": "same", "raw_path": "all/2026-12-08/9.json"})
    _snap(conn, match_id, book="macau", market="euro_1x2", point="mid",
          prices=(2.0, 3.1, 3.6), extras={"orientation": "same"})
    audit = audit_batch_rule_rows(conn, [match_id])
    assert audit["ok"] is False
    assert audit["lag_n"] == 2
    phases = {(gap["book"], gap["market"], gap["phase"]) for gap in audit["gaps"]}
    assert phases == {("pinnacle", "asian", "close"), ("macau", "euro", "mid")}
    # 占位与 unverified 不算缺行失败。
    _snap(conn, match_id, book="pinnacle", market="asian", point="open", line=-0.25,
          waters=(0.9, 0.9), extras={"orientation": "unverified"})
    _snap(conn, match_id, book="macau", market="asian", point="open", line=-0.25,
          waters=(0.9, 0.9), extras={"raw_path": "all/x.json", "fixture_id": 1})
    audit_excluded = audit_batch_rule_rows(conn, [match_id])
    assert {(gap["phase"], gap["book"], gap["market"]) for gap in audit_excluded["gaps"]} == {
        ("close", "pinnacle", "asian"),
        ("mid", "macau", "euro"),
    }
    day = rule_odds_day_report(conn, "2026-12-08")
    assert day["projection_enabled"] is True and day["ok"] is False and day["lag_n"] == 2
    monkeypatch.setenv("PROJECT_RULE_ODDS_FROM_SNAPSHOT", "0")
    listed = rule_odds_day_report(conn, "2026-12-08")
    assert listed["lag_n"] == 2 and listed["ok"] is True
    conn.close()


def test_sync_rule_inserts_euro_without_updating_asian(tmp_path):
    import sync_odds_asian_from_snapshot as sync

    conn = _db(tmp_path)
    match_id = _match(conn, "2026-08-01|一009")
    conn.execute(
        """
        INSERT INTO odds_asian (match_id, book, phase, handicap, home_water, away_water)
        VALUES (?,?,?,?,?,?)
        """,
        (match_id, "william", "close", 8.0, 0.7, 0.7),
    )
    _snap(conn, match_id, book="william", market="asian", point="close", line=-1.25,
          waters=(0.91, 0.93))
    _snap(conn, match_id, book="william", market="euro_1x2", point="close",
          prices=(2.4, 3.2, 2.8))
    out = sync.sync_rule_to_asian(conn, dry_run=False)
    assert out["inserted"] == 0  # 亚盘旧行已在，不更新
    assert out["skipped_existing"] == 1
    assert out["euro_inserted"] == 1
    assert conn.execute(
        "SELECT handicap FROM odds_asian WHERE match_id=? AND book='william' AND phase='close'",
        (match_id,),
    ).fetchone()[0] == 8.0
    euro = conn.execute(
        "SELECT home_win, draw_win, away_win, src FROM odds_euro_home WHERE match_id=?",
        (match_id,),
    ).fetchone()
    assert (euro["home_win"], euro["draw_win"], euro["away_win"]) == (2.4, 3.2, 2.8)
    assert euro["src"] == "v2_dual_write"
    conn.close()
