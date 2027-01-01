"""Use fictitious matches, without credentials, tuning files or a league database."""
import sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.forecast_lab import n5
from app.forecast_lab.demo import sample
from app.forecast_lab.engine import predict
from app.forecast_lab.schema import BJ, candidate, encode, midnight
from scripts.model import dc_model as dc


# Test-only values. No parameter is inferred from production configuration.
CFG = dict(window_days=366, half_life_days=120, min_team_n=4, min_team_wn=1,
           min_league_n=24, min_league_wn=8, edge_delta=.01)
DAY = "2024-04-10"


def artificial():
    rng = np.random.default_rng(351)
    records = []
    for i in range(100):
        ko = midnight(DAY) - timedelta(days=102 - i)
        for league in ("A", "B"):
            home, away = rng.choice(8, size=2, replace=False)
            goals = rng.poisson([1.3, 1.1]).tolist()
            records.append((dict(league=league, home=str(home), away=str(away), scope="league",
                                 kickoff=ko.isoformat()), dict(goals=goals)))
    return records


def candidate_row(day=DAY, *, hours=0, mode="history"):
    raw, _ = sample(day, 1, "2", "5", 3)
    raw["league"] = "A"
    raw["batches"][0]["received"] = (midnight(day) + timedelta(hours=18 - hours, minutes=50)).isoformat()
    return candidate(day, raw, mode, datetime.now(BJ))


@pytest.fixture(scope="module")
def fitted():
    return n5.fit(DAY, artificial(), CFG)


@pytest.mark.parametrize("day", [DAY, "2024-04-12"])
def test_two_frozen_days(day):
    r = candidate_row(day)
    config = {"pressure": .02, "n5": CFG}
    a = predict(day, [r], artificial(), config)[0]
    b = predict(day, [r], artificial(), config)[0]
    assert encode(a) == encode(b)
    dc_model = n5.fit(day, artificial(), CFG)
    matrix = dc.score_matrix(dc_model, "A", "2", "5")
    p = dc.ah_cover_prob(matrix, .75)
    mass = a["N5"]["p"]
    assert sum(mass) == pytest.approx(1) and min(mass) >= 0
    assert (mass[4] + mass[3] / 2) / (1 - mass[3] / 2) == pytest.approx(p)
    for name, count in (("N5", 5), ("N5-PIN", 1)):
        item = a[name]
        snap = item["detail"]["snapshot"]
        assert snap["evaluable"] and snap["n_books"] == count and snap["ledger_id"] == name
        assert snap["q_model_pin"] == pytest.approx(p)
        assert snap["rho_df"] == 1 and snap["fingerprint"]["cutoff"] == midnight(day).isoformat()
        assert snap["fingerprint"]["settle_book"] == "lab_pinnacle"
        assert item["p"] == mass
    assert a["N5"]["detail"]["edge"] != a["N5-PIN"]["detail"]["edge"]


def test_no_substitute_and_insufficient_books(fitted):
    r = candidate_row()
    q = r["quote"]
    q["lines"].pop("pinnacle")
    r["pin_problem"] = "no_tick"
    result = n5.paired(fitted, r, .02, CFG)
    assert result["N5-PIN"]["reason"] == "no_tick"
    assert result["N5"]["reason"] == "no_target"
    assert result["N5"]["detail"]["snapshot"]["evaluable"]
    q["water"].update(macau="tier_midpoint", crown="unknown")
    assert n5.paired(fitted, r, .02, CFG)["N5"]["reason"] == "real_water_lt_3"


def test_missing_params_unknown_team_and_market_clock(fitted):
    with pytest.raises(ValueError):
        n5.fit(DAY, [], dict(CFG, edge_delta=None))
    with pytest.raises(ValueError):
        n5.fit(DAY, [], {})
    r = candidate_row()
    assert n5.paired(fitted, dict(r, home="new"), .02, CFG)["N5"]["reason"] == "team_n_lt_min"
    assert n5.paired(fitted, dict(r, scope="cup"), .02, CFG)["N5-PIN"]["reason"] == "cup"
    assert n5.paired(fitted, candidate_row(hours=2), .02, CFG)["N5-PIN"]["p"]
    old = n5.paired(fitted, candidate_row(hours=2, mode="live"), .02, CFG)
    assert old["N5-PIN"]["reason"] == "stale_tick"
    assert old["N5"]["reason"] == "books_lt_min"
    assert n5.paired(n5.fit(DAY, [], CFG), r, .02, CFG)["N5"]["reason"] == "league_n_lt_min"


def test_failed_fit_and_single_league_never_fabricate_evidence(fitted, monkeypatch):
    r = candidate_row()
    just_one = n5.fit(DAY, [t for t in artificial() if t[0]["league"] == "A"], CFG)
    rec = n5.paired(just_one, r, .02, CFG)["N5"]
    assert rec["reason"] == "rho_incomplete"
    assert rec["detail"]["snapshot"]["rho_Q_p"] is None
    monkeypatch.setattr(fitted.leagues["A"], "converged", False)
    rec = n5.paired(fitted, r, .02, CFG)["N5-PIN"]
    assert rec["reason"] == "fit_not_converged"
    assert rec["detail"]["snapshot"]["fit_message"]
    assert "p" not in rec
