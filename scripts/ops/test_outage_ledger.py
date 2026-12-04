#!/usr/bin/env python3
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

OPS = Path(__file__).resolve().parent
if str(OPS) not in sys.path:
    sys.path.insert(0, str(OPS))
import outage_ledger as ol  # noqa: E402

TZ = timezone(timedelta(hours=8))


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


class DateRangeTests(unittest.TestCase):
    def test_default_covers_14_days_and_tomorrow(self):
        today = datetime(2026, 12, 4, tzinfo=TZ).date()
        days = ol.date_range(days=None, d_from=None, d_to=None, outage_started=None, today=today)
        self.assertEqual(days[0], "2026-11-21")
        self.assertEqual(days[-1], "2026-12-05")
        self.assertEqual(len(days), 15)

    def test_outage_start_extends_back(self):
        today = datetime(2026, 12, 4, tzinfo=TZ).date()
        days = ol.date_range(days=14, d_from=None, d_to=None,
                             outage_started="2026-11-01T09:00:00+08:00", today=today)
        self.assertEqual(days[0], "2026-11-01")
        self.assertEqual(days[-1], "2026-12-05")

    def test_explicit_from_to_can_exceed_seven(self):
        days = ol.date_range(days=None, d_from="2026-11-01", d_to="2026-12-04",
                             outage_started=None)
        self.assertEqual(days[0], "2026-11-01")
        self.assertEqual(len(days), 34)


class LedgerScanTests(unittest.TestCase):
    def setUp(self):
        self.td = Path(tempfile.mkdtemp())
        self.live = self.td / "live"
        self.now = datetime(2026, 12, 4, 14, 0, tzinfo=TZ)
        self.db = self.td / "app.db"

    def _plan(self, day: str, targets: list[dict], n_matches=1):
        write_json(self.live / "plan" / f"{day}.json", {
            "jingcai_date": day,
            "n_matches": n_matches,
            "n_targets": len(targets),
            "targets": targets,
        })

    def _state(self, day: str, mapping: dict):
        write_json(self.live / "state" / f"captured_{day}.json", mapping)

    def _mk_db(self, rows: list[tuple]):
        conn = sqlite3.connect(self.db)
        conn.executescript(
            "create table matches (id integer primary key, match_uid text);"
            "create table odds_snapshot ("
            "  match_id integer, book text, market text, channel text, point text);"
        )
        seen = {}
        mid = 1
        for uid, book, ch, pt in rows:
            if uid not in seen:
                seen[uid] = mid
                conn.execute("insert into matches(id, match_uid) values (?,?)", (mid, uid))
                mid += 1
            conn.execute(
                "insert into odds_snapshot values (?,?,?,?,?)",
                (seen[uid], book, "asian", ch, pt),
            )
        conn.commit()
        conn.close()

    def test_missing_plan_kept_in_index(self):
        self._plan("2026-12-03", [])
        scan = ol.scan_days(["2026-12-03", "2026-12-04"], live=self.live, db=self.db, now=self.now)
        idx = ol.build_index(scan, days=["2026-12-03", "2026-12-04"], outage=None, cutoff={"count": 0})
        self.assertEqual(idx["missing_plan_days"], ["2026-12-04"])
        labels = {d["jingcai_date"]: d.get("label") for d in idx["days"]}
        self.assertEqual(labels["2026-12-04"], "缺清单")

    def test_http_401_is_gap_and_1110_split(self):
        uid = "2026-12-01|二001|home|away"
        self._plan("2026-12-01", [
            {"target_key": "2026-12-01|二001|live|rule_1110", "match_uid": uid,
             "phase": "live", "phase_variant": "rule_1110", "channel": "rule", "point": "rule_1110",
             "target_at": "2026-12-01T11:10:00+08:00", "kickoff_at": "2026-12-01T20:00:00+08:00",
             "fixture_id": 1, "jingcai_date": "2026-12-01"},
            {"target_key": "2026-12-01|二001|mid|rule", "match_uid": uid,
             "phase": "mid", "phase_variant": "rule", "channel": "rule", "point": "mid",
             "target_at": "2026-12-01T12:00:00+08:00", "kickoff_at": "2026-12-01T20:00:00+08:00",
             "fixture_id": 1, "jingcai_date": "2026-12-01"},
        ])
        self._state("2026-12-01", {
            "2026-12-01|二001|live|rule_1110": {"status": "http_401"},
            "2026-12-01|二001|mid|rule": {"status": "http_401"},
        })
        self._mk_db([])
        scan = ol.scan_days(["2026-12-01"], live=self.live, db=self.db, now=self.now)
        rows = scan["days"][0]["rows"]
        kinds = {r["kind"]: r for r in rows}
        self.assertIn("rule_1110_instant", kinds)
        self.assertIn("opening_field", kinds)
        self.assertIn("hist_asof_target", kinds)
        self.assertTrue(kinds["rule_1110_instant"]["is_gap"])
        self.assertEqual(kinds["rule_1110_instant"]["recoverability"], "unrecoverable_by_current_policy")
        self.assertTrue(kinds["opening_field"]["is_gap"])
        self.assertEqual(kinds["opening_field"]["recoverability"], "opening_field")
        self.assertTrue(kinds["hist_asof_target"]["is_gap"])
        self.assertEqual(kinds["hist_asof_target"]["recoverability"], "hist_asof")
        self.assertIn("status_http_401", kinds["hist_asof_target"]["gap_reasons"])

    def test_captured_mid_with_snapshot_not_gap(self):
        uid = "2026-12-01|二002|h|a"
        self._plan("2026-12-01", [
            {"target_key": "2026-12-01|二002|mid|rule", "match_uid": uid,
             "phase": "mid", "phase_variant": "rule", "channel": "rule", "point": "mid",
             "target_at": "2026-12-01T12:00:00+08:00", "kickoff_at": "2026-12-01T20:00:00+08:00",
             "fixture_id": 2, "jingcai_date": "2026-12-01"},
        ])
        self._state("2026-12-01", {"2026-12-01|二002|mid|rule": {"status": "captured"}})
        self._mk_db([(uid, "pinnacle", "rule", "mid"), (uid, "macau", "rule", "mid")])
        scan = ol.scan_days(["2026-12-01"], live=self.live, db=self.db, now=self.now)
        self.assertEqual(scan["days"][0]["n_gaps"], 0)
        self.assertTrue(scan["days"][0]["rows"][0]["filled"])

    def test_future_window_not_gap(self):
        uid = "2026-12-04|五001|h|a"
        self._plan("2026-12-04", [
            {"target_key": "2026-12-04|五001|close|rule", "match_uid": uid,
             "phase": "close", "phase_variant": "rule", "channel": "rule", "point": "close",
             "target_at": "2026-12-04T20:00:00+08:00", "kickoff_at": "2026-12-04T21:00:00+08:00",
             "fixture_id": 3, "jingcai_date": "2026-12-04"},
        ])
        scan = ol.scan_days(["2026-12-04"], live=self.live, db=self.db, now=self.now)
        self.assertEqual(scan["days"][0]["rows"], [])

    def test_write_ledger_and_cli(self):
        self._plan("2026-12-02", [])
        out = self.td / "ledger"
        rc = ol.main(["--from", "2026-12-02", "--to", "2026-12-03",
                      "--live-dir", str(self.live), "--db", str(self.db),
                      "--out-dir", str(out)])
        self.assertEqual(rc, 0)
        idx = json.loads((out / "index.json").read_text())
        self.assertEqual(idx["schema"], ol.SCHEMA_INDEX)
        self.assertIn("2026-12-03", idx["missing_plan_days"])
        self.assertTrue((out / "2026-12-02.json").is_file())
        self.assertTrue((out / "2026-12-03.json").is_file())


if __name__ == "__main__":
    unittest.main()
