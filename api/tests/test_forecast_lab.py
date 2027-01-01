from copy import deepcopy
from datetime import datetime
import sqlite3

import numpy as np
import pytest

from app.forecast_lab.demo import DEMO, examples, sample
from app.forecast_lab.engine import predict
from app.forecast_lab.ledger import NAME, open_lab
from app.forecast_lab.probability import DIFF, five, forecast, invert, outcome, score, state
from app.forecast_lab.report import report
from app.forecast_lab.schema import BJ, digest, midnight, parse, project, timestamp


def one(mode="demo"):
    row, label = sample()
    return dict(mode=mode, day=label["key"][:10], rows=[row]), label


def checked(slate):
    return project(slate, datetime.now(BJ))[0]


def test_flow_and_revision(tmp_path):
    slate, label = one()
    with open_lab(tmp_path, create=True) as lab:
        ref = lab.seal(slate, DEMO, predict)
        assert lab.seal(slate, DEMO, predict) == ref
        assert not report(lab)["rows"][0]["scores"]
        assert lab.update([label]) == 1
        assert lab.update([label]) == 0
        earlier = report(lab, midnight("2024-01-02"))["rows"][0]
        assert earlier["status"] == "pending" and not lab.history("2024-01-02")
        assert "feedback" not in earlier
        assert len(lab.history("2024-01-03")) == 1
        old = report(lab)["rows"][0]
        assert old["feedback"]["digest"] == label["digest"]
        change = dict(label, cleared="2024-01-04T02:00+08:00", goals=[0, 1], digest=digest("correct"))
        lab.update([change])
        assert report(lab)["rows"][0]["scores"]["market"]["state"] == -2
        assert report(lab, midnight("2024-01-04"))["rows"][0] == old
        assert old["scores"]["market"]["state"] == 2
        assert old["models"] == report(lab)["rows"][0]["models"]
        assert lab.seq == 3
        later = dict(change, cleared="2024-01-05T02:00+08:00", status="refund")
        del later["goals"]
        lab.update([later])
        assert not lab.history("2024-01-06")
        with pytest.raises(ValueError, match="configuration"):
            lab.seal(dict(slate, day="2024-01-06", rows=[]), {"pressure": .1}, predict)
    with open_lab(tmp_path, readonly=True) as lab:
        restored = report(lab)["rows"][0]
        assert restored["seal"] == ref and restored["status"] == "refund" and not restored["scores"]
        assert lab.seq == 4


def test_same_id_changed_input_and_mixed_results_are_rejected(tmp_path):
    slate, event = one()
    with open_lab(tmp_path, create=True) as lab:
        lab.seal(slate, DEMO, predict)
        with pytest.raises(ValueError, match="conflict"):
            lab.seal(dict(slate, rows=[]), DEMO, predict)
        with pytest.raises(ValueError, match="already sealed"):
            lab.seal(slate, DEMO, predict, slot="another")
        for override in (dict(home="other"), dict(revision=True), dict(goals=[False, 0]),
                         dict(received="2023-01-01T12:00Z"), dict(goals=[-1, 0])):
            with pytest.raises(ValueError):
                lab.update([dict(event, **override)])
        with pytest.raises(ValueError, match="unsealed"):
            lab.update([event, dict(event, key="unseen")])
        assert lab.seq == 1 and not lab.labels
        lab.update([event])
        with pytest.raises(ValueError, match="ambiguous"):
            lab.update([dict(event, goals=[5, 0])])


def test_demo_is_idempotent_and_cross_day_isolation(tmp_path):
    for _ in range(2):
        with open_lab(tmp_path, create=True) as lab:
            for slate, labels in examples():
                lab.seal(slate, DEMO, predict)
                lab.update(labels)
            assert len(lab.rows) == 4 and lab.seq == 4
            early = report(lab, midnight("2024-01-02"))
            assert len(early["days"]) == 1 and len(early["rows"]) == 2
            assert not report(lab, midnight("2024-01-01"))["days"]
            sample_report = report(lab)
            assert [s["trained"] for s in sample_report["days"]] == [0, 1]
            assert [r["paired"] for r in sample_report["rows"]] == [True, False] * 2
            assert sample_report["rows"][1]["models"]["market"]["reason"] == "no_target"
    with open_lab(tmp_path) as lab:
        for _ in range(2):
            lab.seal({"day": "2024-01-04", "rows": [], "mode": "demo"}, DEMO, predict)
            assert report(lab)["days"][-1]["day"] == "2024-01-04"
            assert lab.seq == 5


@pytest.mark.parametrize("stmt", ["DELETE FROM journal WHERE n=1",
                                  "UPDATE journal SET raw=replace(raw,'蓝港','别处')"])
def test_tamper(tmp_path, stmt):
    slate, _ = one()
    with open_lab(tmp_path, create=True) as lab:
        lab.seal(slate, DEMO, predict)
    db = sqlite3.connect(tmp_path / NAME)
    db.execute(stmt)
    db.commit()
    db.close()
    with pytest.raises(ValueError, match="journal"):
        with open_lab(tmp_path):
            pass


def test_mixed_batch_future_data_and_conflicts():
    slate, _ = one()
    row = slate["rows"][0]
    base = row["batches"][0]
    before = predict(slate["day"], [checked(slate)], [], DEMO)
    late = dict(base, received="2024-01-01T19:00+08:00", odds={})
    row["batches"].extend([late, dict(late, received="2024-01-01T19:00:01+08:00")])
    info = checked(slate)
    assert info["paired"] and info["skipped"] == ["late_quote"]
    assert predict(slate["day"], [info], [], DEMO) == before
    row["batches"].append(dict(base, odds={}))
    assert "batch_conflict" in checked(slate)["skipped"] and not checked(slate)["paired"]
    row["batches"] = [dict(base, lines={}), dict(base, received="2024-01-01T18:51+08:00", odds={})]
    assert len(checked(slate)["missing"]) == 6 and not checked(slate)["paired"]
    row["batches"] = [dict(base, home="elsewhere")]
    assert "quote_identity" in checked(slate)["skipped"]


def test_quote_boundaries_and_source():
    slate, _ = one()
    row = slate["rows"][0]
    q = row["batches"][0]
    q["received"] = "2023-12-31T19:00+08:00"
    assert checked(slate)["paired"]
    q["received"] = "2023-12-31T18:59:59+08:00"
    assert checked(slate)["skipped"] == ["stale_quote"]
    q["received"] = "2024-01-01T10:59:59Z"
    assert checked(slate)["paired"]
    q["backfill"] = True
    assert not checked(slate)["paired"]
    del q["backfill"]
    q["quoted"] = "2024-01-01T11:01Z"
    assert not checked(slate)["paired"]
    del q["quoted"]
    row["original_cut"] = "2024-01-01T18:59+08:00"
    assert not checked(slate)["paired"]
    row["revision"] = 1
    assert "schedule_review" in checked(slate)["reasons"]


def test_missing_listing_is_only_available_for_replay(tmp_path):
    slate, _ = one("history")
    row = slate["rows"][0]
    row["listing"] = None
    assert checked(slate)["paired"]
    slate["mode"] = "live"
    assert "missing_listing" in checked(slate)["reasons"]
    with open_lab(tmp_path, create=True) as lab:
        with pytest.raises(ValueError, match="deadline"):
            lab.seal(slate, DEMO, predict)
        assert lab.seq == 0


def test_input_vocabulary():
    slate, _ = one()
    row = slate["rows"][0]
    for level in (slate, row, row["batches"][0], row["listing"]):
        level["goals"] = [2, 0]
        with pytest.raises(ValueError, match="unexpected"):
            checked(slate)
        del level["goals"]
    with pytest.raises(ValueError, match="duplicate JSON"):
        parse('{"key":1,"key":2}')
    with pytest.raises(ValueError):
        parse('{"p":NaN}')
    with pytest.raises(ValueError):
        timestamp("2024-01-01T00:00")
    with pytest.raises(ValueError, match="duplicate key"):
        checked(dict(slate, rows=[row, deepcopy(row)]))
    row["listing"]["received"] = "2024-01-01T19:00+08:00"
    assert "late_listing" in checked(slate)["reasons"]


def test_split_line_independent_settlement():
    for h in range(-36, 37):
        for g in range(-10, 11):
            quarters = (h - h % 2, h + h % 2)
            y = sum(int(g * 4 > l) - int(g * 4 < l) for l in quarters)
            assert y == state(g, h) == -state(-g, -h)
            dist = (DIFF == g).astype(float)
            assert five(dist, h)[y + 2] == 1
    for h, y, net in [(1, -1, -.5), (0, 0, 0), (-1, 1, .45)]:
        pin = [h, .9, 1.1]
        pred = forecast((DIFF == 0).astype(float), pin, .02, direction=1)
        hit = score(pred, pin, [0, 0], .02)
        assert hit["state"] == y and hit["net"] == net and hit["brier"] == hit["nll"] == 0
        assert hit["stress"] == (.44 if h == -1 else net)
        assert score(pred, pin, [2, 0], .02)["nll"] is None


@pytest.mark.parametrize("q", [(.4, .3, .3), (.85, .1, .05), (.08, .22, .7)])
def test_invert_and_exchange(q):
    p, _ = invert(q)
    other, _ = invert(q[::-1])
    assert outcome(p) == pytest.approx(q, abs=1e-11)
    assert other[::-1] == pytest.approx(p, abs=1e-9)
    assert min(p) >= 0 and sum(p) == pytest.approx(1)


def test_exclusions_and_program_are_preserved(tmp_path, monkeypatch):
    slate, _ = one()
    slate["excluded"] = [{"key": "anonymous-1", "reason": "no_market"}]
    with open_lab(tmp_path, create=True) as lab:
        ref = lab.seal(slate, DEMO, predict)
        data = report(lab)
        assert data["days"][0]["excluded"] == slate["excluded"]
        assert len(data["days"][0]["program"]) == 64
        with pytest.raises(ValueError, match="already sealed"):
            lab.seal(dict(slate, day="2024-01-02", rows=[]), DEMO, predict)
        with pytest.raises(ValueError, match="duplicate key"):
            checked(dict(slate, excluded=[dict(slate["excluded"][0], key=slate["rows"][0]["key"])]))
        monkeypatch.setattr("app.forecast_lab.ledger.program", lambda _: "new release")
        assert lab.seal(slate, DEMO, predict) == ref
        with pytest.raises(ValueError, match="program changed"):
            lab.seal(dict(slate, day="2024-01-02", rows=[], excluded=[]), DEMO, predict)


def test_cli_accepts_explicit_configuration_section(tmp_path, monkeypatch):
    import runpy
    from pathlib import Path
    from app.forecast_lab.schema import encode

    entry = Path(__file__).parents[1] / "scripts" / "forecast_lab.py"
    slate, _ = one()
    (tmp_path / "s").write_text(encode(slate), encoding="utf8")
    (tmp_path / "p").write_text(encode({"ForecastLab": DEMO, "other": None}), encoding="utf8")
    monkeypatch.setattr("sys.argv", [str(entry), "seal", "--store", str(tmp_path), "--slate",
                                     str(tmp_path / "s"), "--params", str(tmp_path / "p")])
    monkeypatch.setattr("sys.path", list(__import__("sys").path))
    runpy.run_path(str(entry), run_name="__main__")
    with open_lab(tmp_path, readonly=True) as lab:
        assert lab.config == digest(DEMO)


def test_late_old_feedback_must_not_change_the_same_day_training_set(tmp_path):
    slate, label = one()
    tomorrow = dict(slate, day="2024-01-03", rows=[])
    with open_lab(tmp_path, create=True) as lab:
        lab.seal(slate, DEMO, predict)
        a = lab.seal(tomorrow, DEMO, predict, slot="a")
        lab.seal(tomorrow, DEMO, predict, slot="b")
        lab.update([label])
        with pytest.raises(ValueError, match="same-day"):
            lab.seal(tomorrow, DEMO, predict, slot="c")
        assert lab.seal(tomorrow, DEMO, predict, slot="a") == a
        assert lab.seq == 4 and len(lab.seals) == 3


def test_live_write_wait_crosses_cut_and_rolls_back(tmp_path, monkeypatch):
    slate, _ = one("live")
    early = timestamp("2024-01-01T18:55:00+08:00")
    late = timestamp("2024-01-01T19:00:00+08:00")
    moments = iter([early, early, late, early, early, early])

    class Clock:
        @staticmethod
        def now(_):
            return next(moments)

    monkeypatch.setattr("app.forecast_lab.ledger.datetime", Clock)
    with open_lab(tmp_path, create=True) as lab:
        with pytest.raises(ValueError, match="during write"):
            lab.seal(slate, DEMO, predict)
        assert lab.seq == 0
    with open_lab(tmp_path) as lab:
        assert lab.seq == 0
        lab.seal(slate, DEMO, predict)
        assert lab.seq == 1


def test_two_writers_cannot_fork_the_journal(tmp_path):
    slate, _ = one()
    with open_lab(tmp_path, create=True) as first, open_lab(tmp_path) as second:
        first.seal(slate, DEMO, predict)
        with pytest.raises(ValueError, match="reopen"):
            second.seal(dict(slate, rows=[]), DEMO, predict)
        assert second.seq == 0
    with open_lab(tmp_path, readonly=True) as final:
        assert final.seq == 1 and len(final.rows) == 1
    with pytest.raises(ValueError):
        timestamp("2024-01-01T19:00:00+08:60")
