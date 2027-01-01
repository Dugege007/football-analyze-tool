"""Regression tests for as-of revisions, soft label weights and expert routing."""
from copy import deepcopy
from itertools import groupby
import math

import pytest

from app.adaptive_forecast.evidence import assemble
from app.adaptive_forecast.feedback import versions, visible
from app.adaptive_forecast.models import Daily, validate_policy
from app.forecast_lab.schema import midnight

POLICY = dict(weights=[0., .5, 1.], team_prior=2., global_prior=3., shrink=2.,
              half_life=10., fresh_hours=8., learning_rate=2.)


def match(day, kind="verified", goals=(2, 1), priced=True, **changes):
    d = f"2024-02-{day:02}"
    ids = dict(key="k" + str(day), fixture="f" + str(day), home="A", away="B", kickoff=d+"T14:00+08:00")
    quote = dict(fixture=ids["fixture"], odds={"macau": [2., 3., 4.], "bet365": [1.9, 3.1, 4.]},
                 source="demo", digest="c"*64, received=d+"T12:20+08:00", line=-1)
    result = dict(ids, kind=kind, received=d+"T16:00+08:00", source="results", digest="a"*64,
                  goals=list(goals))
    if kind == "verified":
        result["cleared"] = d+"T18:30+08:00"
    return dict(dict(ids, day=d, group="demo", result=result if kind else None,
                     quote=quote if priced else None), **changes)


def run(rows, revisions=(), quotes=(), policy=None):
    supplement = dict(schema="adaptive-sources/1", quotes=list(quotes), results=list(revisions))
    games, rejected = assemble(rows, [supplement])
    assert not rejected
    records, days, forecasts = [], {}, {}
    for day, group in groupby(games, key=lambda g: g.day):
        daily = Daily(day, records, validate_policy(policy or POLICY))
        days[day] = daily.summary()
        for game in group:
            preds = daily.predict(game)
            forecasts[game.key] = preds
            records.append((game, versions(game), preds))
    return list(days.values()), forecasts


def test_revision_timeline_never_backdates_or_double_counts():
    first = match(1, kind="single")
    revised = dict(first["result"], kind="verified", goals=[0, 1], received="2024-02-02T16:00+08:00",
                   cleared="2024-02-03T00:00+08:00")
    withdrawn = dict(first["result"], kind="withdrawn", goals=None, received="2024-02-04T10:00+08:00")
    rows = [first] + [match(i, None, priced=False) for i in range(2, 6)]
    days, pred = run(rows, [withdrawn, revised, revised])
    assert [(d["verified"], d["single"]) for d in days] == [(0, 0), (0, 1), (0, 1), (1, 0), (0, 0)]
    assert pred["k3"]["three"]["teams"][0] > pred["k3"]["three"]["teams"][2]
    assert pred["k4"]["three"]["teams"][2] > pred["k4"]["three"]["teams"][0]
    assert pred["k5"]["route"] == "cold"
    without = run(rows)[1]
    assert all(pred[k] == without[k] for k in ("k1", "k2", "k3"))


def test_only_final_version_and_review_never_serve_as_first_receipt():
    first = match(1)
    first["result"]["cleared"] = "2024-02-03T02:00+08:00"
    days, _ = run([first, match(2, "review"), match(3, None), match(4, None)])
    assert [(d["verified"], d["single"]) for d in days] == [(0, 0), (0, 0), (0, 0), (1, 0)]
    late = match(1)
    late["kickoff"] = late["result"]["kickoff"] = "2024-02-01T20:00+08:00"
    late["result"].update(received="2024-02-01T22:00+08:00", cleared="2024-02-01T23:59+08:00")
    assert run([late, match(2, None)])[0][1]["verified"] == 0  # exactly four hours


def test_equal_release_conflict_and_identity():
    r = match(1)
    dup = dict(r["result"], goals=[1, 2])
    days, _ = run([r, match(2)], [dup])
    assert days[1]["verified"] == 0
    g = assemble([r])[0][0]
    g.results.append(dup)
    assert visible(versions(g)) == (None, "conflict")
    assert visible(versions(g), midnight(r["day"])) == (None, "pending")
    r["result"]["home"] = "wrong"
    with pytest.raises(ValueError, match="identity"):
        run([r])


@pytest.mark.parametrize("field,value", [
    ("goals", [True, 1]), ("kind", "unknown"), ("cleared", "2024-02-01T14:20+08:00"),
    ("digest", "x"), ("received", "2024-02-01T13:00+08:00")])
def test_reject_invalid_clocks_or_malformed_feedback(field, value):
    r = match(1)
    r["result"][field] = value
    with pytest.raises(ValueError):
        run([r])


def test_weights_decay_and_zero_weak_label_recovers_no_history():
    days, preds = run([match(1, "single"), match(2, None), match(12, None)])
    a, b, c = days[1]["grid"]
    assert a["mass"] == a["used"] == 0
    assert b["effective"] == pytest.approx(1.)
    assert c["mass"] == pytest.approx(2*b["mass"])
    assert c["mass"] == pytest.approx(2*days[2]["grid"][-1]["mass"])
    assert preds["k2"]["variants"]["global"][0] == pytest.approx([1/3]*3)
    assert preds["k2"]["variants"]["bias"][0] == pytest.approx(preds["k2"]["three"]["weighted"])
    assert preds["k2"]["variants"]["bias"][-1][0] > preds["k2"]["variants"]["bias"][0][0]


def test_grid_learns_from_settled_earlier_games_only():
    games = [match(1, "single"), match(2), match(3), match(4), match(5)]
    days, predictions = run(games)
    learned = days[-1]["label_mix"]["teams"]
    assert days[1]["label_mix"]["teams"]["mean"] == .5
    assert learned["mean"] > .5 and learned["history"] > 0
    assert sum(learned["shares"]) == pytest.approx(1)
    down = run([games[0]] + [match(i, goals=(0, 1)) for i in range(2, 6)])[0]
    assert down[-1]["label_mix"]["teams"]["mean"] < .5
    changed = deepcopy(games)
    changed[-1]["result"]["goals"] = [20, 0]
    assert run(changed) == (days, predictions)
    assert run(games[::-1]) == (days, predictions)
    # Weak labels train experts, but never reward an expert for agreeing with an unverified label.
    weak, _ = run([match(i, "single") for i in range(1, 5)])
    assert weak[-1]["label_mix"]["teams"]["history"] == 0
    assert weak[-1]["label_mix"]["teams"]["mean"] == .5


def test_reliability_and_expert_weights_require_visible_feedback():
    games = [match(1), match(2), match(3), match(4)]
    days, predictions = run(games)
    p = predictions["k4"]
    assert days[-1]["verified"] == 3
    assert p["history"]["weighted"] > 0
    assert p["shares"] != p["prior"]
    assert p["evidence"]["sources"][0]["trust"] > 1
    assert p["evidence"]["sources"][1]["trust"] < 1
    assert run(games, policy=dict(POLICY, learning_rate=0))[1]["k4"]["shares"] == pytest.approx(p["prior"])
    assert sum(p["shares"].values()) == pytest.approx(1.)
    for i, val in enumerate(p["three"]["adaptive"]):
        assert val == pytest.approx(sum(w * p["three"][k][i] for k, w in p["shares"].items()))
    for space in ("three", "five"):
        for q in p[space].values():
            assert all(math.isfinite(v) and v >= 0 for v in q) and sum(q) == pytest.approx(1.)


def test_partial_evidence_route_and_single_valid_team():
    one = match(3, None)
    del one["quote"]["odds"]["macau"]
    one["quote"]["line"] = None
    games = [match(1, None, priced=False), match(2), one,
             match(4, None, priced=False, home=None), match(5, None, priced=False, away=None, home=None)]
    _, p = run(games)
    assert [x["route"] for x in p.values()] == ["cold", "multi", "single", "teams", "global"]
    assert p["k1"]["confidence"] == "none" and p["k1"]["three"]["adaptive"] == pytest.approx([1/3]*3)
    assert not p["k3"]["five"]
    assert p["k4"]["support"][0] == 0 and p["k4"]["support"][1] > 0
    assert "poisson" in p["k4"]["shares"]
    assert p["k5"]["shares"] == {"global": 1.}


def test_estimated_route_does_not_train_price_correction():
    row = match(1, priced=False)
    q = dict(row["result"], received="2024-02-01T11:00+08:00", market="integer",
             family="only", odds=[2., 4., 4.], line=2)
    for key in ("goals", "kind", "cleared"):
        del q[key]
    days, p = run([row, match(2)], quotes=[q])
    assert p["k1"]["route"] == "estimate" and p["k1"]["confidence"] == "low"
    assert "market" not in p["k1"]["three"] and not p["k1"]["five"]
    assert all(v["bias_mass"] == 0 for v in days[-1]["grid"])


@pytest.mark.parametrize("field,value", [("weights", [0, 0]), ("weights", [1, 0]),
                                          ("weights", [.2, 1]), ("half_life", 0), ("fresh_hours", True),
                                          ("shrink", float("nan")), ("learning_rate", -1)])
def test_policy_limits(field, value):
    with pytest.raises(ValueError):
        validate_policy({**POLICY, field: value})
