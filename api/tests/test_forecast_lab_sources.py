"""No scores, no strategy or application database needed for checking receipt continuity."""
import json
from pathlib import Path
import runpy
import sys
from datetime import timedelta

import pytest

from app.forecast_lab.demo import sample
from app.forecast_lab.schema import encode, midnight, timestamp


@pytest.fixture()
def check(monkeypatch):
    monkeypatch.setattr(sys, "path", list(sys.path))
    return runpy.run_path(str(Path(__file__).parents[1] / "scripts" / "forecast_sources.py"))["audit"]


BEGIN = "2024-01-29"  # a Monday, crossing a month boundary
AS_OF = midnight("2024-02-13")


def put(folder, sub, day, data):
    p = folder / sub / (day + ".json")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(encode(data), encoding="utf-8")
    return p


def inputs(folder, n=14):
    for i in range(n):
        day = (midnight(BEGIN) + timedelta(days=i)).date().isoformat()
        r, label = sample(day)
        label.pop("goals")
        put(folder, "slates", day, {"mode": "live", "day": day, "rows": [r]})
        put(folder, "receipts", day, [label])


def test_two_weeks_never_consults_results_or_emits_details(check, tmp_path):
    inputs(tmp_path)
    first = check(tmp_path, BEGIN, 2, AS_OF)
    assert first["continuous"] and not first["eligible"]
    assert first["counts"]["confirmed_pair"] == first["counts"]["candidates"] == 14
    assert first["coverage"] == {"five": 1., "paired": 1., "confirmed": 1., "retention": 1.}
    assert [w["counts"]["days"] for w in first["weeks"]] == [7, 7]
    for forbidden in ("goals", "scores", "蓝港", "林城", "prediction", "net", "odds", "lineup"):
        assert forbidden not in encode(first)
    p = put(tmp_path, "results", BEGIN, {"goals": [9, 0]})
    assert first == check(tmp_path, BEGIN, 2, AS_OF)
    p.write_text("unreadable-json", encoding="utf8")
    assert first == check(tmp_path, BEGIN, 2, AS_OF)


def test_missing_or_empty_calendar_and_no_listing(check, tmp_path):
    r, _ = sample(BEGIN)
    r["listing"] = None
    put(tmp_path, "slates", BEGIN, {"mode": "history", "day": BEGIN, "rows": [r],
                                   "excluded": [{"key": "missing", "reason": "no_identity"}]})
    put(tmp_path, "slates", "2024-01-30", {"mode": "history", "day": "2024-01-30", "rows": []})
    data = check(tmp_path, BEGIN, 2, AS_OF)
    assert not data["continuous"] and data["counts"]["empty_days"] == 1
    assert data["counts"]["candidates"] == 2 and data["counts"]["paired"] == 1
    assert data["counts"]["listed_pair"] == 0 and data["counts"]["missing_listing"] == 1
    assert data["coverage"]["retention"] is None
    assert len(data["weeks"][1]["missing_days"]) == 7
    assert data["weeks"][1]["coverage"]["five"] is None
    with pytest.raises(ValueError):
        check(tmp_path, "2024-01-30", 1, AS_OF)
    with pytest.raises(ValueError):
        check(tmp_path, BEGIN, 2, midnight("2024-02-11"))


def test_no_backfill_or_leakage_and_receipt_boundaries(check, tmp_path):
    inputs(tmp_path, 1)
    r, label = sample(BEGIN)
    with pytest.raises(ValueError, match="unexpected"):
        put(tmp_path, "receipts", BEGIN, [label])
        check(tmp_path, BEGIN, 1, AS_OF)
    label.pop("goals")
    for item in (dict(label, home="other"), dict(label, revision=True), dict(label, xg=[1, 2])):
        put(tmp_path, "receipts", BEGIN, [item])
        with pytest.raises(ValueError):
            check(tmp_path, BEGIN, 1, AS_OF)
    put(tmp_path, "receipts", BEGIN, [dict(label, cleared=AS_OF.isoformat())])
    data = check(tmp_path, BEGIN, 1, AS_OF)
    assert data["counts"]["confirmed_pair"] == 0 and data["counts"]["unavailable"] == 1
    put(tmp_path, "receipts", BEGIN, [dict(label, status="pending")])
    q = r["batches"][0]
    newer = dict(q, received=BEGIN + "T18:56:00+08:00", odds={})
    r["batches"].extend([newer, dict(q, received=BEGIN + "T19:00:00+08:00")])
    r["listing"]["received"] = BEGIN + "T19:00:00+08:00"
    put(tmp_path, "slates", BEGIN, dict(mode="demo", day=BEGIN, rows=[r]))
    data = check(tmp_path, BEGIN, 1, AS_OF)
    assert not data["counts"]["five"] and data["weeks"][0]["issues"]["late_quote"] == 1
    assert data["weeks"][0]["issues"]["late_listing"] == 1
    assert data["weeks"][0]["receipts"] == {"pending": 1}


def test_conflicting_identity_and_mixed_mode_are_rejected(check, tmp_path):
    inputs(tmp_path, 8)
    path = tmp_path / "slates/2024-02-05.json"
    doc = json.loads(path.read_text(encoding="utf8"))
    doc["mode"] = "history"
    put(tmp_path, "slates", doc["day"], doc)
    with pytest.raises(ValueError, match="mixed"):
        check(tmp_path, BEGIN, 2, AS_OF)
    doc["mode"] = "live"
    doc["excluded"] = [{"key": BEGIN + "|演示000", "reason": "duplicate"}]
    put(tmp_path, "slates", doc["day"], doc)
    with pytest.raises(ValueError, match="repeated"):
        check(tmp_path, BEGIN, 2, AS_OF)
    with pytest.raises(ValueError):
        check(tmp_path, BEGIN, 2, timestamp("2024-02-11T23:59:59+08:00"))
