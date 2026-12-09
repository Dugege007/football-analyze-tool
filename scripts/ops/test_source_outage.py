#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

OPS = Path(__file__).resolve().parent
if str(OPS) not in sys.path:
    sys.path.insert(0, str(OPS))
import source_outage as so  # noqa: E402


class ClassifyTests(unittest.TestCase):
    def test_ok(self):
        c = so.classify_probe({"provider": "5dollar", "ok": True, "http": 200, "plan": "ultra"})
        self.assertEqual(c["kind"], "ok")
        self.assertTrue(c["ok"])

    def test_401(self):
        c = so.classify_probe({"ok": False, "http": 401, "auth_failed": True})
        self.assertEqual(c["kind"], "auth_failed")
        self.assertEqual(c["reason"], "auth_failed")

    def test_expired_code(self):
        c = so.classify_probe({"ok": False, "http": 401, "error": {"code": "expired_api_key"}})
        self.assertEqual(c["kind"], "auth_failed")
        self.assertEqual(c["error_code"], "expired_api_key")

    def test_403_plan(self):
        c = so.classify_probe({"ok": False, "http": 403})
        self.assertEqual(c["kind"], "plan_insufficient")
        self.assertEqual(c["error_code"], "insufficient_plan")

    def test_429(self):
        c = so.classify_probe({"ok": False, "http": 429})
        self.assertEqual(c["kind"], "quota_exhausted")

    def test_network(self):
        c = so.classify_probe({"ok": False, "error": "urlopen timeout"})
        self.assertEqual(c["kind"], "network_error")

    def test_short_window_remaining_not_quota(self):
        c = so.classify_probe({"ok": True, "http": 200, "remaining": 0, "window_kind": "short_rate_window"})
        self.assertEqual(c["kind"], "ok")


class ProbeStateMachineTests(unittest.TestCase):
    def test_one_failure_does_not_trip(self):
        doc = so.empty_doc()
        doc = so.apply_probe(doc, {"ok": False, "http": 401, "auth_failed": True})
        self.assertEqual(doc["mode"], "ok")
        self.assertEqual(doc["fail_streak"], 1)

    def test_two_failures_trip_outage(self):
        doc = so.empty_doc()
        doc = so.apply_probe(doc, {"ok": False, "http": 401, "auth_failed": True})
        doc = so.apply_probe(doc, {"ok": False, "http": 401, "error_code": "invalid_api_key"})
        self.assertEqual(doc["mode"], "outage")
        self.assertEqual(doc["reason"], "auth_failed")
        self.assertEqual(doc["fail_streak"], 2)
        self.assertEqual(doc["set_by"], "quota_alert_auto")
        self.assertIsNotNone(doc["started_at"])
        self.assertIsNone(doc["ended_at"])

    def test_network_does_not_count_toward_streak(self):
        doc = so.empty_doc()
        doc = so.apply_probe(doc, {"ok": False, "http": 401, "auth_failed": True})
        doc = so.apply_probe(doc, {"ok": False, "error": "timeout"})
        self.assertEqual(doc["mode"], "ok")
        self.assertEqual(doc["fail_streak"], 1)

    def test_success_after_outage_writes_candidate_not_clear(self):
        doc = so.empty_doc()
        doc = so.apply_probe(doc, {"ok": False, "http": 403})
        doc = so.apply_probe(doc, {"ok": False, "http": 403})
        self.assertEqual(doc["mode"], "outage")
        started = doc["started_at"]
        doc = so.apply_probe(doc, {"ok": True, "http": 200, "plan": "ultra"})
        self.assertEqual(doc["mode"], "outage")
        self.assertEqual(doc["started_at"], started)
        self.assertIsNotNone(doc["recovery_candidate_at"])
        self.assertEqual(doc["recovery_ok_streak"], 1)
        self.assertIsNone(doc["ended_at"])
        doc = so.apply_probe(doc, {"ok": True, "http": 200, "plan": "ultra"})
        self.assertEqual(doc["mode"], "outage")
        self.assertEqual(doc["recovery_ok_streak"], 2)

    def test_manual_hold_not_overridden(self):
        doc = so.set_mode(None, "manual_hold", set_by="analyst", reason="user_notice")
        doc = so.apply_probe(doc, {"ok": True, "http": 200})
        self.assertEqual(doc["mode"], "manual_hold")
        self.assertIsNotNone(doc["recovery_candidate_at"])
        doc = so.apply_probe(doc, {"ok": False, "http": 401, "auth_failed": True})
        doc = so.apply_probe(doc, {"ok": False, "http": 401, "auth_failed": True})
        self.assertEqual(doc["mode"], "manual_hold")

    def test_quota_exhausted_mode(self):
        doc = so.empty_doc()
        rec = {"ok": False, "http": 429}
        doc = so.apply_probe(doc, rec)
        doc = so.apply_probe(doc, rec)
        self.assertEqual(doc["mode"], "quota_exhausted")
        self.assertEqual(doc["reason"], "quota_exhausted")

    def test_explicit_clear(self):
        doc = so.empty_doc()
        doc = so.apply_probe(doc, {"ok": False, "http": 401, "auth_failed": True})
        doc = so.apply_probe(doc, {"ok": False, "http": 401, "auth_failed": True})
        doc = so.set_mode(doc, "ok", set_by="analyst", cleared_by="analyst")
        self.assertEqual(doc["mode"], "ok")
        self.assertIsNotNone(doc["ended_at"])
        self.assertEqual(doc["cleared_by"], "analyst")


class FileIoTests(unittest.TestCase):
    def test_init_show_apply(self):
        import tempfile
        td = Path(tempfile.mkdtemp())
        status = td / "source_outage.json"
        log = td / "source_outage.jsonl"
        rc = so.main(["--status-path", str(status), "--log-path", str(log), "init", "--mode", "ok",
                      "--set-by", "test", "--notes", "unit"])
        self.assertEqual(rc, 0)
        doc = json.loads(status.read_text())
        self.assertEqual(doc["mode"], "ok")
        self.assertEqual(doc["schema"], so.SCHEMA)
        latest = {
            "providers": [
                {"provider": "5dollar", "ok": False, "http": 401, "auth_failed": True, "error_code": "invalid_api_key"}
            ]
        }
        q = td / "quota_latest.json"
        q.write_text(json.dumps(latest), encoding="utf-8")
        so.main(["--status-path", str(status), "--log-path", str(log), "apply-from-file", str(q)])
        doc = json.loads(status.read_text())
        self.assertEqual(doc["mode"], "ok")
        so.main(["--status-path", str(status), "--log-path", str(log), "apply-from-file", str(q)])
        doc = json.loads(status.read_text())
        self.assertEqual(doc["mode"], "outage")
        lines = log.read_text().splitlines()
        self.assertGreaterEqual(len(lines), 3)


if __name__ == "__main__":
    unittest.main()
