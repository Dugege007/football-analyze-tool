"""R-O: live|rule_1110 rescue uses only the interface opening field. No 5DF, no prod DB."""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import asof_backfill_opening_1110 as ob  # noqa: E402
import rescue_gap_scan as gs  # noqa: E402
import rescue_queue as rq  # noqa: E402
import rescue_worker as rw  # noqa: E402

TZ = timezone(timedelta(hours=8))
D = "2026-11-28"
UID = "2026-11-28|六001"
TK = "2026-11-28|六001|live|rule_1110"
FID = 335442685


def _tgt(**over) -> dict:
    t = {
        "target_key": TK,
        "match_uid": UID,
        "fixture_id": FID,
        "channel": "rule",
        "point": "rule_1110",
        "phase": "live",
        "phase_variant": "rule_1110",
        "target_at": "2026-11-28T11:10:00+08:00",
        "kickoff_at": "2026-11-28T13:00:00+08:00",
    }
    t.update(over)
    return t


def _item(**over) -> dict:
    it = rq.build_item(_tgt(), reason="missed_after_window")
    it.update(over)
    return it


def test_should_enqueue_and_build_plan_for_rule_1110():
    t = _tgt()
    assert rq.is_live_rule_1110(t)
    assert rq.should_enqueue(t)
    item = rq.build_item(t)
    assert item["rescue_plan"] == ["R-C", "R-O"]
    # mid/close still enqueue, and 1110 no longer blocked
    mid = dict(t, phase="mid", phase_variant="rule", point="mid", target_key="2026-11-28|六001|mid|rule")
    assert rq.should_enqueue(mid)
    assert not rq.is_live_rule_1110(mid)


def test_eligible_and_gap_uses_open_point_not_rule_1110(tmp_path, monkeypatch):
    db = tmp_path / "app.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE matches (id INTEGER PRIMARY KEY, match_uid TEXT UNIQUE, home_team TEXT, away_team TEXT, home_team_id INTEGER, away_team_id INTEGER)")
    c.execute("CREATE TABLE odds_snapshot (id INTEGER PRIMARY KEY, match_id INTEGER, book TEXT, market TEXT, channel TEXT, point TEXT, source TEXT)")
    c.execute("INSERT INTO matches (id, match_uid, home_team, away_team) VALUES (5240, ?, '京都不死鸟', '大阪樱花')", (UID,))
    # mid/close exist, but no open row
    c.execute("INSERT INTO odds_snapshot (match_id, book, market, channel, point, source) VALUES (5240,'crown','asian','rule','mid','5df_hist_asof')")
    c.execute("INSERT INTO odds_snapshot (match_id, book, market, channel, point, source) VALUES (5240,'crown','asian','rule','close','5df_hist_asof')")
    c.commit()
    c.close()

    t = _tgt()
    assert gs.eligible_target(t, include_real=False)
    cov = gs.snapshot_coverage(db)
    assert cov.get((UID, "rule", "mid"))
    assert not cov.get((UID, "rule", "open"))
    assert gs.snapshot_lookup_key(t) == (UID, "rule", "open")
    now = datetime(2026, 11, 28, 16, 0, tzinfo=TZ)
    st = {TK: {"status": "missed"}}
    gap = gs.classify_gap(t, st, cov, now=now)
    assert gap is not None
    assert "status_missed" in gap["gap_reasons"]
    assert gap["lane"] == "R-O"

    # after official opening is present, no longer a coverage gap if state is success
    c = sqlite3.connect(db)
    c.execute("INSERT INTO odds_snapshot (match_id, book, market, channel, point, source) VALUES (5240,'crown','asian','rule','open','5df_live_opening')")
    c.commit()
    c.close()
    cov2 = gs.snapshot_coverage(db)
    st2 = {TK: {"status": "asof_backfilled_late"}}
    assert gs.classify_gap(t, st2, cov2, now=now) is None


def _schema(db: Path) -> None:
    c = sqlite3.connect(db)
    c.executescript(
        """
        CREATE TABLE matches (
          id INTEGER PRIMARY KEY,
          match_uid TEXT UNIQUE,
          home_team TEXT,
          away_team TEXT,
          home_team_id INTEGER,
          away_team_id INTEGER
        );
        CREATE TABLE odds_snapshot (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          match_id INTEGER NOT NULL,
          book TEXT NOT NULL,
          market TEXT NOT NULL,
          channel TEXT NOT NULL,
          point TEXT NOT NULL,
          recorded_at TEXT,
          target_at TEXT,
          lag_hours REAL,
          stale_gap INTEGER NOT NULL DEFAULT 0,
          line REAL,
          price_home REAL,
          price_away REAL,
          price_draw REAL,
          price_over REAL,
          price_under REAL,
          water_home REAL,
          water_away REAL,
          water_over REAL,
          water_under REAL,
          water_src TEXT,
          water_censored INTEGER,
          source TEXT,
          extras_json TEXT,
          UNIQUE (match_id, book, market, channel, point)
        );
        """
    )
    c.execute(
        "INSERT INTO matches (id, match_uid, home_team, away_team, home_team_id, away_team_id) "
        "VALUES (5240, ?, '京都不死鸟', '大阪樱花', 1, 2)",
        (UID,),
    )
    c.commit()
    c.close()


def _odds_doc(*, opening=True, closing_line=-1.0, open_line=-0.5):
    opn = {"line": open_line, "home": 1.88, "away": 1.98} if opening else None
    cur = {"line": closing_line, "home": 1.80, "away": 2.06}
    return {
        "success": True,
        "data": {
            "bookmakers": [
                {"slug": "crown", "odds": {"asian_handicap": {"opening": opn, "closing": cur}}},
                {"slug": "macauslot", "odds": {"asian_handicap": {"opening": opn, "closing": cur}}},
                {"slug": "williamhill", "odds": {"asian_handicap": {"opening": opn, "closing": cur}}},
                {"slug": "pinnacle", "odds": {"asian_handicap": {"opening": opn, "closing": cur}}},
            ]
        },
    }


def test_opening_runner_writes_open_only_not_closing(tmp_path, monkeypatch):
    db = tmp_path / "v2d3" / "app.db"
    db.parent.mkdir(parents=True)
    _schema(db)
    plan = {
        "matches": [{"match_uid": UID, "fixture_id": FID, "home": "京都不死鸟", "away": "大阪樱花",
                     "kickoff_at": "2026-11-28T13:00:00+08:00", "jc_code": "六001", "league": None}],
        "targets": [_tgt()],
    }
    monkeypatch.setattr(ob.lc, "load_plan", lambda d: plan)
    doc = _odds_doc(opening=True, closing_line=-1.0, open_line=-0.5)
    # dry-run does not write
    dry = ob.run(D, [TK], db, dry_run=True, recommend_live_ok=False, prefetched={FID: doc})
    assert dry["targets"][0]["target_status"] == "asof_backfilled"
    assert dry["would_write"] == 4
    con = sqlite3.connect(db)
    assert con.execute("SELECT count(*) FROM odds_snapshot").fetchone()[0] == 0
    con.close()

    rep = ob.run(D, [TK], db, dry_run=False, recommend_live_ok=False, prefetched={FID: doc})
    assert rep["written"] == 4
    assert rep["targets"][0]["target_status"] == "asof_backfilled"
    con = sqlite3.connect(db)
    rows = list(con.execute("SELECT book, market, channel, point, source, line, price_home FROM odds_snapshot ORDER BY book"))
    assert len(rows) == 4
    assert {r[3] for r in rows} == {"open"}
    assert {r[4] for r in rows} == {"5df_live_opening"}
    assert {r[2] for r in rows} == {"rule"}
    # opening line -0.5, not the current/closing -1.0
    assert {r[5] for r in rows} == {-0.5}
    con.close()

    # idempotent: already present, no second write, no change
    rep2 = ob.run(D, [TK], db, dry_run=False, recommend_live_ok=False, prefetched={FID: doc})
    assert rep2["written"] == 0
    assert rep2["targets"][0]["already_present"] == 4
    assert rep2["targets"][0]["target_status"] == "asof_backfilled"


def test_missing_opening_field_is_no_odds_not_faked(tmp_path, monkeypatch):
    db = tmp_path / "v2d3" / "app.db"
    db.parent.mkdir(parents=True)
    _schema(db)
    plan = {
        "matches": [{"match_uid": UID, "fixture_id": FID, "home": "京都不死鸟", "away": "大阪樱花",
                     "kickoff_at": "2026-11-28T13:00:00+08:00", "jc_code": "六001", "league": None}],
        "targets": [_tgt()],
    }
    monkeypatch.setattr(ob.lc, "load_plan", lambda d: plan)
    doc = _odds_doc(opening=False, closing_line=-1.0)
    rep = ob.run(D, [TK], db, dry_run=False, recommend_live_ok=False, prefetched={FID: doc})
    assert rep["written"] == 0
    assert rep["targets"][0]["target_status"] == "no_odds"
    con = sqlite3.connect(db)
    assert con.execute("SELECT count(*) FROM odds_snapshot").fetchone()[0] == 0
    con.close()


def test_worker_routes_1110_to_opening_runner_not_hist(tmp_path, monkeypatch):
    called = {"opening": 0, "hist": 0}

    def fake_open(D, keys, db, dry_run, recommend_live_ok=None, rescue_rule=None):
        called["opening"] += 1
        assert keys == [TK]
        assert rescue_rule == "R-O"
        return {"targets": [{"target_key": TK, "target_status": "asof_backfilled"}], "report_path": None}

    def fake_hist(*a, **k):
        called["hist"] += 1
        raise AssertionError("hist as-of must not run for live|rule_1110")

    monkeypatch.setattr(ob, "run", fake_open)
    # worker imports opening runner inside process_one; patch the module attribute after import path
    import asof_backfill_opening_1110 as opening_mod
    monkeypatch.setattr(opening_mod, "run", fake_open)
    monkeypatch.setattr(rw, "run_asof", fake_hist)

    q = tmp_path / "q"
    for name in ("PENDING", "DONE", "FAILED", "SHADOW"):
        (q / name.lower() if False else q / name.lower()).mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(rq, name, q / name.lower())
    (q / "logs").mkdir()
    monkeypatch.setattr(rq, "QLOG", q / "logs" / "enqueue.jsonl")
    monkeypatch.setattr(rw, "QLOG", q / "logs" / "consume.jsonl")
    monkeypatch.setattr(rw, "REPORTS", q / "reports")

    path = rq.PENDING / "item.json"
    path.write_text(json.dumps(_item(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    now = datetime(2026, 11, 29, 12, 0, tzinfo=TZ)
    it = json.loads(path.read_text(encoding="utf-8"))
    result = rw.process_one(path, it, db=tmp_path / "app.db", dry_run=False, now=now)
    assert called["opening"] == 1
    assert called["hist"] == 0
    assert result["rescue_rule"] == "R-O"
    assert result["action"] in ("asof_backfilled_late", "asof_backfilled")
