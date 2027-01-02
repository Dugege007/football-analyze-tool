"""Paired feedback and temporal invariants of the rolling probability panel."""
import json
import math
from copy import deepcopy
from pathlib import Path
import runpy
import sys

import pytest

from app.rolling_forecast.panel import example, replay
from app.rolling_forecast.pool import RollingPool

AT = "2024-03-07T00:00:00+08:00"


def probabilities():
    return dict(base=[.4, .3, .3], alternate=[.6, .2, .2])


def test_hand_computation_of_discount_local_shrink_and_cross_league_fallback():
    cfg = dict(example()["policy"], half_life=1, rate=9, shrink=2)
    pool = RollingPool(cfg)
    p = probabilities()
    pool.observe(4, 3, "north", p, 0, 1)
    pool.observe(4, 2, "south", p, 1, .5)
    a = pool.predict(4, "north", p)
    up = math.log(.6 / .4) / 2
    down = math.log(.2 / .3) / 8
    overall = (up + down) / (2 + .5 + .125)
    north = (up + 2 * down / (2 + .125)) / (2 + .5)
    for mode, logit in (("overall", overall), ("league", north), ("fixed", 0)):
        w = 1 / (1 + math.exp(-9 * logit))
        assert a[mode]["shares"]["alternate"] == pytest.approx(w)
        assert a[mode]["p"][0] == pytest.approx(w * .6 + (1 - w) * .4)
    assert a["support"]["alternate"] == dict(overall=.625, league=.5)
    assert pool.predict(4, "unseen", p)["league"]["p"] == pytest.approx(a["overall"]["p"])
    assert pool.predict(5, "north", p)["support"]["alternate"]["league"] == .25


def test_no_votes_for_absent_models_or_review_only_results():
    cfg = example()["policy"]
    more = dict(cfg, priors=dict(cfg["priors"], dormant=7))
    pool = RollingPool(more)
    p = probabilities()
    pool.observe(4, 2, "one", p, 1, 0.)
    pool.observe(4, 2, "one", {"base": p["base"]}, 0, 1)
    a = pool.predict(5, "one", p)
    assert a["fixed"] == a["overall"] == a["league"]
    assert a["support"] == {"alternate": dict(overall=0, league=0)}
    assert a["fixed"]["shares"] == dict(base=.5, alternate=.5)


def test_temporal_and_outcome_perturbations():
    data = example()
    a = replay(data, AT)
    assert len(a["rows"]) == 6 and a["overall"]["scored"] == 5
    assert "feedback" not in a["rows"][-1]
    assert a["rows"][1]["prediction"]["support"]["alternate"]["overall"] == 0
    # Clearance at exactly midnight of day 3 isn't visible for that day's training.
    other = deepcopy(data)
    other["rows"][0]["result"]["actual"] = 2
    b = replay(other, AT)
    for i in range(3):
        assert a["rows"][i]["prediction"] == b["rows"][i]["prediction"]
    assert a["rows"][3]["prediction"] != b["rows"][3]["prediction"]
    other = deepcopy(data)
    other["rows"][2]["result"]["actual"] = 0
    other["rows"].append(dict(other["rows"][2], key="same-day"))
    same = replay(other, AT)
    before = {r["key"]: r["prediction"] for r in a["rows"]}
    for r in same["rows"][:4]:
        assert r["prediction"] == before.get(r["key"], before["example-3"])


def test_scoring_and_exact_visibility():
    data = example()
    a = replay(data, "2024-03-02T12:00+08:00")
    assert len(a["rows"]) == 2 and not a["eligible"]
    assert not a["overall"]["scored"] and not a["overall"]["metrics"]
    assert all("feedback" not in r and "scores" not in r for r in a["rows"])
    result = replay(data, "2024-03-02T23:00+08:00")
    assert result["overall"]["scored"] == 1
    assert result["overall"]["metrics"]["reference"]["nll"] == pytest.approx(-math.log(.3))
    assert result["overall"]["metrics"]["reference"]["brier"] == pytest.approx(.16 + .49 + .09)
    assert result["leagues"]["A"]["scored"] == 0
    assert result["months"]["2024-03"] == result["overall"]
    data["rows"].reverse()
    assert replay(data, "2024-03-02T23:00+08:00") == result


def test_sparse_candidate_scores_use_only_matched_games_and_do_not_discount_grades():
    data = example()
    data["rows"][1]["result"]["strength"] = 0
    data["rows"][3]["models"].pop("alternate")
    report = replay(data, AT)
    candidate = report["overall"]["candidates"]["alternate"]
    assert candidate["n"] == 4 and candidate["scored"] == 3
    rows = report["rows"][:3]
    for key in ("nll", "brier"):
        actual = sum(row["model_scores"]["alternate"][key] for row in rows) / 3
        baseline = sum(row["scores"]["reference"][key] for row in rows) / 3
        assert candidate[key] == pytest.approx(actual)
        assert candidate["reference_" + key] == pytest.approx(baseline)
        assert candidate["delta_" + key] == pytest.approx(actual - baseline)
    assert candidate["reference_nll"] != pytest.approx(report["overall"]["metrics"]["reference"]["nll"])
    assert "model_scores" not in report["rows"][-1]
    assert report["leagues"]["B"]["candidates"]["alternate"]["scored"] == 1


def test_future_grade_is_absent_until_ready_and_zero_feedback_has_no_effect():
    data = example()
    data["rows"][0]["result"]["strength"] = 0
    other = deepcopy(data)
    other["rows"][0].pop("result")
    at = "2024-03-02T23:59:59+08:00"
    assert replay(data, at) == replay(other, at)
    late = replay(data, AT)
    blank = replay(other, AT)
    assert late["overall"]["scored"] == 1 + blank["overall"]["scored"]
    assert all(a["prediction"] == b["prediction"] for a, b in zip(late["rows"], blank["rows"]))


def test_zero_learning_and_truncation_of_absent_models():
    data = example()
    data["policy"]["rate"] = 0
    r = replay(data, AT)
    for t in r["rows"]:
        p = t["prediction"]
        assert p["league"] == p["overall"] == p["fixed"]
    assert r["rows"][4]["prediction"]["league"]["shares"] == {"base": 1}


@pytest.mark.parametrize("change", [
    dict(produced="2024-03-01T18:00:00+08:00"),
    dict(produced="2024-02-29T20:00:00+08:00"),
    dict(kickoff="2024-03-01T19:00:00"),
    dict(models={"base": [.2, .4, .1]}), dict(models={"base": [1., 0., 0.]}),
    dict(models={"unknown": [.2, .4, .4]}),
    dict(models={"base": [True, .2, .1]}),
    dict(result=dict(actual=3, strength=.1, received="2024-03-01T21:00+08:00")),
    dict(result=dict(actual=1, strength=2, received="2024-03-01T21:00+08:00")),
    dict(result=dict(actual=1, strength=.5, received="2024-03-01T16:00+08:00")),
    dict(result=dict(actual=1, strength=.5, received="2024-03-01T19:00+08:00")),
    dict(result=dict(actual=1, strength=.5, received="2024-03-01T21:00+08:00",
                     cleared="2024-03-01T20:00+08:00")),
    dict(key="example-2"), dict(unexpected=0), dict(league="__proto__")
])
def test_invalid_receipts_and_guesses_fail_closed(change):
    data = example()
    data["rows"][0].update(change)
    with pytest.raises(ValueError):
        replay(data, AT)


def test_reserved_names_do_not_produce_unreadable_reports():
    data = example()
    data["policy"]["priors"]["constructor"] = 1
    with pytest.raises(ValueError, match="reserved model"):
        replay(data, AT)


def test_numeric_stability_and_day_guard():
    config = dict(example()["policy"], rate=10000, shrink=.01)
    pool = RollingPool(config)
    with pytest.raises(ValueError):
        pool.observe(1, 1, "X", probabilities(), 1, 1)
    pool.observe(2, 1, "X", probabilities(), 0, 1)
    prediction = pool.predict(3, "X", probabilities())
    assert math.isclose(sum(prediction["league"]["p"]), 1)
    assert min(prediction["league"]["shares"].values()) > 0
    with pytest.raises(ValueError):
        pool.predict(2, "X", probabilities())


def test_example_and_blend_commands(monkeypatch, tmp_path):
    cli = Path(__file__).parents[1] / "scripts" / "forecast_rolling.py"

    def run(*args):
        monkeypatch.setattr(sys, "path", list(sys.path))
        monkeypatch.setattr(sys, "argv", [str(cli), *map(str, args)])
        runpy.run_path(str(cli), run_name="__main__")

    raw = tmp_path / "panel.json"
    out = tmp_path / "report.json"
    run("example", "--out", raw)
    assert json.loads(raw.read_bytes()) == example()
    run("blend", "--out", out, "--input", raw, "--at", AT)
    assert json.loads(out.read_bytes()) == replay(example(), AT)


def test_issue_day_orders_by_information_then_reports_by_business_day():
    data = example()
    data["policy"]["half_life"] = 1
    prior, later, early, same, *_ = data["rows"]
    prior["result"].pop("cleared")
    # Later fixture issued earlier. It must not see the result before its own issue date.
    early["produced"] = "2024-02-29T15:59:59.999999Z"
    same["produced"] = "2024-03-01T23:59:59.999999+08:00"
    data["rows"] = [early, same, later, prior]
    with pytest.raises(ValueError, match="business day"):
        replay(data, AT)
    report = replay(data, AT, issued_day=True)
    assert report["learning_clock"] == "issued-day"
    assert list(report["months"]) == ["2024-03"]
    assert report["months"]["2024-03"]["n"] == 4
    assert [r["key"] for r in report["rows"]] == [f"example-{i}" for i in range(1, 5)]
    assert report["rows"][2]["produced"] == "2024-02-29T23:59:59.999999+08:00"
    assert [r["prediction"]["support"]["alternate"]["overall"] for r in report["rows"]] == [0, .5, 0, 0]
    assert report == replay(dict(data, rows=list(reversed(data["rows"]))), AT, issued_day=True)
    prior["result"]["actual"] = 2
    changed = replay(data, AT, issued_day=True)
    assert changed["rows"][1]["prediction"] != report["rows"][1]["prediction"]
    for index in (0, 2, 3):
        assert changed["rows"][index]["prediction"] == report["rows"][index]["prediction"]


def test_issue_day_strict_midnight_and_delayed_clearance():
    data = example()
    data["policy"]["half_life"] = 1
    first, _, _, third, _, fourth = data["rows"]
    third["produced"] = "2024-03-02T16:00:00Z"
    fourth["produced"] = "2024-03-03T16:00:00Z"
    data["rows"] = [first, third, fourth]
    report = replay(data, AT, issued_day=True)
    assert report["rows"][1]["prediction"]["support"]["alternate"]["overall"] == 0
    assert report["rows"][2]["prediction"]["support"]["alternate"]["overall"] == .125
    first["result"]["cleared"] = "2024-03-02T15:59:59.999999Z"
    changed = replay(data, AT, issued_day=True)
    assert changed["rows"][1]["prediction"]["support"]["alternate"]["overall"] == .25
    assert changed["rows"][2]["prediction"] == report["rows"][2]["prediction"]


def test_issue_day_visibility_before_business_day_and_legacy_equivalence():
    legacy = replay(example(), AT)
    issued = replay(example(), AT, issued_day=True)
    assert issued.pop("learning_clock") == "issued-day"
    assert issued == legacy
    data = example(issued_day=True)
    instant = data["rows"][0]["produced"]
    visible = replay(data, instant, issued_day=True)
    assert len(visible["rows"]) == 2
    assert all("feedback" not in r and "scores" not in r for r in visible["rows"])
    assert visible["overall"]["scored"] == 0
    assert visible["overall"]["candidates"]["base"] == {"n": 2, "scored": 0}


@pytest.mark.parametrize("made,ko", [
    ("2024-03-01T18:00:00+08:00", "2024-03-01T19:00:00+08:00"),
    ("2024-03-01T22:00:00+08:00", "2024-03-02T04:00:00+08:00"),
    ("2024-02-29T10:00:00+08:00", "2024-03-01T00:00:00+08:00"),
    ("2024-02-29T10:00:00+08:00", "2024-03-03T00:00:00+08:00"),
    ("2024-02-29T10:00:00", "2024-03-01T19:00:00+08:00"),
])
def test_issue_day_keeps_cutoff_kickoff_and_timezone_checks(made, ko):
    data = example()
    data["rows"][0].update(produced=made, kickoff=ko, result=None)
    with pytest.raises(ValueError):
        replay(data, AT, issued_day=True)


def test_issue_day_eve_and_next_day_kickoff():
    data = example()
    item = data["rows"][0]
    item.update(produced="2024-02-29T20:00:00+08:00", kickoff="2024-03-02T04:00:00+08:00",
                result=dict(actual=2, strength=1, received="2024-03-02T06:00:00+08:00"))
    assert "feedback" not in replay(data, "2024-03-02T07:59:59.999999+08:00", issued_day=True)["rows"][0]
    assert replay(data, "2024-03-02T08:00:00+08:00", issued_day=True)["rows"][0]["feedback"]["actual"] == 2
    with pytest.raises(ValueError):
        replay(data, AT, issued_day="false")


def test_issue_day_command_is_opt_in(monkeypatch, tmp_path):
    cli = Path(__file__).parents[1] / "scripts" / "forecast_rolling.py"

    def run(*args):
        monkeypatch.setattr(sys, "path", list(sys.path))
        monkeypatch.setattr(sys, "argv", [str(cli), *map(str, args)])
        runpy.run_path(str(cli), run_name="__main__")

    raw = tmp_path / "early.json"
    out = tmp_path / "checked.json"
    run("example", "--issued-day", "--out", raw)
    with pytest.raises(SystemExit, match="business day"):
        run("blend", "--input", raw, "--at", AT, "--out", out)
    for action in ("teams", "stats"):
        with pytest.raises(SystemExit):
            run(action, "--issued-day", "--input", raw, "--at", AT, "--out", out)
    assert not out.exists()
    run("blend", "--issued-day", "--input", raw, "--at", AT, "--out", out)
    assert json.loads(out.read_bytes()) == replay(example(issued_day=True), AT, issued_day=True)
