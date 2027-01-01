from copy import deepcopy
from datetime import datetime
import math

import numpy as np
import pytest

from app.forecast_lab.context import FACTORS, Context, Game, Teams, rank, total_model
from app.forecast_lab.demo import SEASON, season
from app.forecast_lab.engine import predict, target
from app.forecast_lab.ledger import open_lab
from app.forecast_lab.market import market_history
from app.forecast_lab.schema import BJ, project

CFG = {k: SEASON[k] for k in ("pressure", "learning", "context")}


def test_tied_points_and_exact_convolution():
    home = Game((.6, .3, .1), 3, 0, None)
    other = Game((.6, .3, .1), 0, 0, None)
    assert rank([home]) == pytest.approx(.7)
    assert rank([other]) == pytest.approx(.05)
    # Three points: both draw or worse has probability .4². A win + loss is a tie.
    assert rank([other, home]) == pytest.approx(.4 ** 2 + .6 * .1)


def test_factor_training_is_causal_and_frozen(tmp_path):
    days = iter(season())
    with open_lab(tmp_path, create=True) as lab:
        first, results = next(days)
        lab.seal(first, CFG, predict)
        models = next(iter(lab.rows.values()))["models"]
        assert models["points_rank"]["reason"] == "insufficient_team_history"
        assert models["lineup"]["reason"] == "insufficient_history"
        assert "factor" in models["lineup"]["detail"]
        lab.update(results)
        for _ in range(7):
            slate, labels = next(days)
            lab.seal(slate, CFG, predict)
            lab.update(labels)
        s, _ = next(days)
        history = lab.history(s["day"])
        records = list(market_history(history))
        rows = project(s, datetime.now(BJ))
        answers = predict(s["day"], rows, history, CFG)
        assert all("p" in answers[0][name] for name in FACTORS)
        before = Context(records, CFG["learning"], CFG["context"])
        for r, _, label in records:
            label.pop("xg", None)
            r.pop("lineup", None)
        after = Context(records, CFG["learning"], CFG["context"])
        assert before.fits == after.fits  # do not recompute prior features from newer inputs
        rv = after.predict(rows[0], answers[0]["market"], target(rows[0]), CFG["pressure"])
        assert rv["xg"]["reason"] == "missing_xg"
        assert rv["lineup"] == answers[0]["lineup"]
        assert before.fits["points"][0] < len(records)


def test_team_perspective_and_missing_opponents():
    slate, labels = next(season())
    rows = project(slate, datetime.now(BJ))
    pairs = [(r, [.6, .3, .1], label) for r, label in zip(rows, labels, strict=True)]
    teams = Teams(pairs, 1, .2)
    x, y = rows[:2]
    home = x["home"]
    v, _, _ = teams.features(dict(home=home, away=x["away"]))
    w, _, _ = teams.features(dict(home=x["away"], away=home))
    assert set(v) == set(FACTORS) - {"lineup"}
    assert all(v[k] == pytest.approx(-w[k]) for k in v)
    assert teams.features(dict(home=home, away=y["home"]))[1]["style"] == "no_opponents"
    third = dict(home=home, away=y["away"], quote=x["quote"])
    other = Teams(pairs + [(third, [.6, .3, .1], labels[0])], 1, .2)
    assert "style" in other.features(dict(home=home, away=y["home"]))[0]


@pytest.mark.parametrize("late", ("at_cut", "reversed", "wrong_team", "reused", "missing"))
def test_lineup_is_optional_and_cannot_change_anchor(late):
    slate, _ = next(season())
    s = dict(slate, rows=[deepcopy(slate["rows"][0])])
    before = predict(s["day"], project(s, datetime.now(BJ)), [], CFG)[0]
    src = s["rows"][0]["lineup"]
    if late == "at_cut":
        src["confirmed"]["received"] = s["day"] + "T19:00:00+08:00"
    elif late == "reversed":
        src["expected"], src["confirmed"] = src["confirmed"], src["expected"]
    elif late == "wrong_team":
        src["expected"]["home"] = "unrelated"
    elif late == "reused":
        src["confirmed"]["digest"] = src["expected"]["digest"]
    else:
        del s["rows"][0]["lineup"]
    after = predict(s["day"], project(s, datetime.now(BJ)), [], CFG)[0]
    assert before["market"] == after["market"]
    assert after["lineup"]["reason"] == ("no_lineup" if late == "missing" else "lineup_unavailable")
    assert "factor" not in after["lineup"]["detail"]


@pytest.mark.parametrize("line", (8, 9, 10, 11))
def test_total_market_fits_split_stakes_and_preserves_outcomes(line):
    slate, _ = next(season())
    row = project(slate, datetime.now(BJ))[0]
    base = predict(slate["day"], [row], [], {"pressure": 0.})[0]["market"]
    row["quote"]["total"] = [line, .85, 1.08]
    hit = total_model(row, base, target(row), .03)
    assert hit["outcome"] == pytest.approx(base["outcome"])
    rates = np.array(base["detail"]["rates"])
    rates *= hit["detail"]["total_rate"] / rates.sum()
    raw = [[math.exp(-u) * u ** k / math.factorial(k) for k in range(32)] for u in rates]
    joint = np.outer(*raw)
    a, b = np.indices(joint.shape)
    for mask, q in zip((a > b, a == b, a < b), base["outcome"], strict=True):
        joint[mask] *= q / joint[mask].sum()
    win = loss = 0.
    for split in (line + line % 2, line - line % 2):
        win += joint[4 * (a + b) > split].sum()
        loss += joint[4 * (a + b) < split].sum()
    assert win / (win + loss) == pytest.approx(2.08 / (2.08 + 1.85), abs=1e-9)
    row["quote"]["total_water"] = "unknown"
    assert total_model(row, base, target(row), 0)["reason"] == "invalid_total"
    row["quote"].pop("total")
    assert total_model(row, base, target(row), 0)["reason"] == "no_total"


def test_total_cannot_imply_fewer_decisive_matches_than_market():
    slate, _ = next(season())
    row = project(slate, datetime.now(BJ))[0]
    base = predict(slate["day"], [row], [], {"pressure": 0.})[0]["market"]
    row["quote"]["total"] = [2, 1.2, .8]
    assert total_model(row, base, target(row), 0.)["reason"] == "incompatible_total"
    with pytest.raises(ValueError, match="requires"):
        predict(slate["day"], [row], [], {"pressure": 0., "context": {}})
