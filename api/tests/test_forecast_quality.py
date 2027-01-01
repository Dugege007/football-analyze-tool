"""Sensitivity runs are offline. Retrospective corroboration cannot change earlier fits."""
import copy
import json
import runpy
import sys
from pathlib import Path

import pytest

from app.forecast_lab.schema import encode


@pytest.fixture()
def api(monkeypatch):
    monkeypatch.setattr(sys, "path", list(sys.path))
    return runpy.run_path(str(Path(__file__).parents[1] / "scripts" / "forecast_quality.py"))


def sample(i, kind="verified", *, day=None, goals=(2, 1)):
    d = f"2023-01-{day or i:02}"
    ids = dict(key=str(i), fixture="event-" + str(i), home="A", away="B", kickoff=d + "T15:00+08:00")
    quote = dict(fixture=ids["fixture"], odds={"macau": [2.1, 3.1, 3.5]}, line=-3,
                 received=d + "T12:15+08:00", source="batch", digest="a" * 64)
    result = dict(**ids, goals=list(goals), kind=kind, source="source", digest="b" * 64,
                  received=d + "T17:00+08:00")
    if kind == "verified":
        result["cleared"] = d + "T20:30+08:00"
    return dict(**ids, day=d, group="fixture", quote=quote, result=result)


def data(*rows):
    return dict(mode="history", rows=list(rows),
                params=dict(weights=[.5, 1, 0], minimum=1, ridge=10, global_prior=10, team_prior=2))


def test_clock_identity_and_fractional_weight(api):
    first = sample(1, "single")
    second = sample(2)
    second["result"]["cleared"] = "2023-01-03T00:00+08:00"
    batch = data(sample(4), first, second, sample(3, "review"))
    report = api["study"](batch)
    assert not report["eligible"]
    zero, half, full = report["runs"]
    assert [r["mass"] for r in zero["training"]] == [0, 0, 0, 1]
    assert [r["mass"] for r in half["training"]] == [0, .5, .5, 1.5]
    assert [r["mass"] for r in full["training"]] == [0, 1, 1, 2]
    match = full["vs_zero"]["all"]["five/calibrated"]
    assert match["common"] == 1 and match["new"] == 2 and match["lost"] == 0
    assert full["vs_zero"]["verified"]["five/calibrated"]["new"] == 1
    assert half["rows"][1]["probabilities"]["three"]["teams"][0] > 1 / 3
    assert zero["rows"][1]["probabilities"]["three"]["teams"] == pytest.approx([1/3] * 3)
    assert report["runs"] == api["study"](dict(batch, rows=batch["rows"][::-1]))["runs"]


def test_review_scores_never_train_and_same_day_isolation(api):
    batch = data(sample(1, "review"), sample(2), sample(3, day=2), sample(4))
    a = api["study"](batch)["runs"][1]
    batch["rows"][0]["result"]["goals"] = [6, 1]
    b = api["study"](batch)["runs"][1]
    assert a["rows"][1:] == b["rows"][1:]
    batch["rows"][1]["result"]["goals"] = [0, 3]
    c = api["study"](batch)["runs"][1]
    assert c["rows"][2] == a["rows"][2]
    assert c["rows"][3]["probabilities"] != a["rows"][3]["probabilities"]


def test_protection_and_fallbacks(api):
    r = sample(1, "single")
    r["kickoff"] = r["result"]["kickoff"] = "2023-01-01T20:00+08:00"
    r["result"]["received"] = "2023-01-01T21:00+08:00"
    r["quote"]["odds"]["macau"] = [2.02, 30, 2.02]
    s = sample(2)
    s["quote"] = None
    t = sample(3)
    t["quote"]["line"] = None
    run = api["study"](data(r, s, t, sample(4)))["runs"][-1]
    assert run["training"][1]["used"] == 0
    assert run["rows"][0]["skipped"] == {"market": "inversion_failed"}
    assert "market" in run["rows"][0]["loss"]["three"]
    assert set(run["rows"][1]["loss"]["three"]) == {"global", "teams"}
    assert "five" not in run["rows"][2]["loss"]
    assert "five" in run["rows"][3]["loss"]


def test_no_outcome_does_not_drop_prediction(api):
    r = sample(2)
    r["result"] = None
    r["home"] = None
    run = api["study"](data(sample(1), r))["runs"][0]
    assert not run["rows"][1]["loss"]
    assert "market" in run["rows"][1]["probabilities"]["five"]
    assert run["summary"]["five/market"]["n"] == 1


@pytest.mark.parametrize("change", [
    lambda r: r["result"].update(home=r["away"]),
    lambda r: r.update(away=r["home"]),
    lambda r: r["result"].update(provisional=True),
    lambda r: r["result"].update(kind="single"),
    lambda r: r["result"].update(received=r["kickoff"]),
    lambda r: r["quote"].update(received=r["kickoff"]),
    lambda r: r["quote"].update(fixture="other"),
    lambda r: r["quote"].update(goals=[2, 1]),
    lambda r: r["result"].update(kind="refund"),
    lambda r: r["result"].update(goals=[False, 1]),
])
def test_reject_ambiguous_rows(api, change):
    r = sample(1)
    change(r)
    with pytest.raises(ValueError):
        api["study"](data(r))


def test_explicit_comparison_and_duplicate_protection(api):
    r = sample(1)
    alt = copy.deepcopy(r)
    alt["key"] = alt["result"]["key"] = "2"
    with pytest.raises(ValueError, match="duplicate"):
        api["study"](data(r, alt))
    for weights in ([.5], [0, 1, 0], [0, True], [0, -1]):
        batch = data(r)
        batch["params"]["weights"] = weights
        with pytest.raises(ValueError):
            api["study"](batch)
    with pytest.raises(ValueError, match="historical"):
        api["study"](dict(data(r), mode="live"))


def test_zero_matches_original_market_calibration(api):
    from app.forecast_lab.market import Calibration, ConditionalMargin
    from app.forecast_lab.probability import forecast, invert

    rows = [sample(1), sample(2, goals=(0, 1)), sample(3, goals=(3, 0)), sample(4)]
    batch = data(*rows)
    ref = api["study"](batch)["runs"][0]["rows"][-1]["probabilities"]
    inputs = [api["observation"](row) for row in rows]
    q = inputs[-1]["q"]
    pin = [-3, 1., 1.]
    base = forecast(invert(tuple(q))[0], pin, 0.)
    train = [(dict(models={"market": base}, quote={"odds": {"jc": [2., 3., 4.]}},
                   kickoff=row["kickoff"], cut=row["quote"]["received"]), q, row["result"])
             for row in rows[:-1]]
    cfg = batch["params"]
    cal = Calibration(train, cfg).predict(train[0][0], q, pin, 0.)
    tilt = ConditionalMargin(train, cfg).predict(base, pin, 0.)
    assert ref["five"]["calibrated"] == pytest.approx(cal["calibrated"]["p"], abs=1e-10)
    assert ref["five"]["tilt"] == pytest.approx(tilt["p"], abs=1e-10)


def test_two_half_observations_equal_one_full(api):
    a, b = sample(1, "single"), sample(2, "single")
    last = sample(3)
    one = api["study"](data(sample(1), last))["runs"][0]["rows"][-1]
    two = api["study"](data(a, b, last))["runs"][1]["rows"][-1]
    for space, models in one["probabilities"].items():
        for name, p in models.items():
            assert two["probabilities"][space][name] == pytest.approx(p, abs=1e-10)


def test_cli_no_overwrite(api, tmp_path, monkeypatch):
    src = tmp_path / "input.json"
    dest = tmp_path / "output.json"
    src.write_text(encode(data(sample(1), sample(2))), encoding="utf8")
    monkeypatch.setattr(sys, "argv", ["study", "--input", str(src), "--out", str(dest)])
    api["main"]()
    saved = dest.read_bytes()
    assert json.loads(saved)["schema"] == "forecast-quality/1"
    with pytest.raises(ValueError, match="already exists"):
        api["main"]()
    assert dest.read_bytes() == saved
