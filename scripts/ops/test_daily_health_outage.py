#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

OPS = Path(__file__).resolve().parent


class HealthOutageTests(unittest.TestCase):
    def setUp(self):
        self.td = Path(tempfile.mkdtemp())
        live = self.td / "live"
        (live / "state").mkdir(parents=True)
        (live / "plan").mkdir(parents=True)
        os.environ["FAT_HEALTH_LIVE_ROOT"] = str(live)
        os.environ["FAT_HEALTH_OUTAGE_PATH"] = str(self.td / "source_outage.json")
        os.environ["FAT_HEALTH_LEDGER_INDEX"] = str(self.td / "index.json")
        os.environ["FAT_HEALTH_FORMAL_DB"] = str(self.td / "missing.db")
        os.environ["FAT_HEALTH_SKIP_SYSTEMD"] = "1"
        # 重新加载模块以吃到环境变量
        sys.path.insert(0, str(OPS))
        for name in ("daily_health_check",):
            sys.modules.pop(name, None)
        import daily_health_check as hc  # noqa: WPS433
        self.hc = hc
        self.live = live

    def _write(self, rel: str, obj):
        p = self.live / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")

    def test_http_status_counted_as_gap(self):
        from datetime import datetime, timedelta, timezone
        tz = timezone(timedelta(hours=8))
        # 用「昨天」保证已过窗口
        yday = (self.hc.now().date() - timedelta(days=1)).isoformat()
        tk = f"{yday}|二001|mid|rule"
        self._write(f"plan/{yday}.json", {
            "jingcai_date": yday, "n_matches": 1, "n_targets": 1,
            "targets": [{
                "target_key": tk, "target_at": f"{yday}T12:00:00+08:00",
                "phase": "mid", "phase_variant": "rule", "channel": "rule", "point": "mid",
            }],
        })
        self._write(f"state/captured_{yday}.json", {tk: {"status": "http_401"}})
        gaps, warnings, critical = self.hc.collect_gaps()
        self.assertGreaterEqual(gaps["live"]["http_error_targets"], 1)
        self.assertTrue(any("http_*" in w for w in warnings))
        self.assertEqual(critical, [])

    def test_expected_outage_rewrites_live_warning(self):
        live_msg = "live capture: http_* 4 in last 3 jingcai days (total_gap_targets=4)"
        gaps = {
            "live": {"gap_targets": 4, "http_error_targets": 4, "missing_plan_days": [], "_gap_warning": live_msg},
            "cutoff_no_result": {"count": 2},
        }
        outage = {
            "mode": "outage",
            "reason": "auth_failed",
            "started_at": "2026-12-06T09:16:00+08:00",
            "http": 401,
            "error_code": "invalid_api_key",
            "last_probe": {"http": 401, "error_code": "invalid_api_key"},
        }
        warnings = [live_msg, "InferSports yesterday not paged"]
        critical = ["football-infersports-daily.service last service Result=failed"]
        expected, warnings2, critical2 = self.hc.apply_expected_outage(outage, gaps, None, warnings, critical)
        self.assertTrue(expected["active"])
        self.assertTrue(any(w.startswith("预期中断") for w in warnings2))
        self.assertFalse(any(w.startswith("live capture:") for w in warnings2))
        self.assertIn("InferSports yesterday not paged", warnings2)
        self.assertEqual(critical2, critical)
        self.assertIn("赛果过截止仍无比分 2 场", expected["message"])

    def test_ok_mode_keeps_live_warning(self):
        warnings = ["live capture: http_* 1 in last 3 jingcai days (total_gap_targets=1)"]
        expected, warnings2, critical2 = self.hc.apply_expected_outage(
            {"mode": "ok"}, {"live": {"_gap_warning": warnings[0]}, "cutoff_no_result": {"count": 0}},
            None, list(warnings), [],
        )
        self.assertFalse(expected["active"])
        self.assertEqual(warnings2, warnings)


if __name__ == "__main__":
    unittest.main()
