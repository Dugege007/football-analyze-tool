from copy import deepcopy
from datetime import datetime, timedelta
import math

import numpy as np
import pytest

from app.forecast_lab.demo import SEASON, season
from app.forecast_lab.engine import predict
from app.forecast_lab.ensemble import Ensemble, gate, optimize
from app.forecast_lab.evaluation import (compare, decomposition, metrics, model_report, risk, swaps,
                                         uncertainty)
from app.forecast_lab.ledger import open_lab
from app.forecast_lab.market import market_history
from app.forecast_lab.probability import DIFF, forecast, score
from app.forecast_lab.report import report
from app.forecast_lab.schema import BJ, BOOKS, midnight, project


def mock(i, a=1, b=1, goals=(2, 1), h=3):
    day = (midnight("2024-01-01") + timedelta(days=i)).date().isoformat()
    pin = [h, .9, 1.1]
    models, scores = {}, {}
    for name, side, dist in (("residual", a, [.2, .2, .4, .2]),
                             ("calibrated", b, [.2, .3, .3, .2])):
        mass = np.zeros(len(DIFF))
        mass[(DIFF >= -1) & (DIFF <= 2)] = dist
        models[name] = forecast(mass, pin, .02, direction=side)
        scores[name] = score(models[name], pin, goals, .02)
    return dict(day=day, key=str(i), goals=goals, quote={"lines": {"pinnacle": pin}},
                scores=scores, models=models)


def test_direction_status_and_paired_denominators():
    rows = [mock(0), mock(1, 1, 0), mock(2, 0, 1), mock(3, -1, 1), mock(4, 0, 0),
            mock(31, 1, 0), mock(32, 0, 1)]
    del rows[-1]["scores"]["residual"]
    del rows[-2]["scores"]["calibrated"]
    one = compare(rows, "residual", "calibrated")
    assert one["n"] == 5 and one["only_model"] == one["only_base"] == 1
    assert one["months"]["2024-02"]["n"] == 0
    assert one["months"]["2024-02"]["difference"]["nll"] is None
    assert all(g["n"] == 1 for g in one["decisions"].values())
    assert one["model"]["net"] == pytest.approx(.4)
    assert one["model"]["stress"] == pytest.approx(.38)
    assert one["base"]["net"] == pytest.approx(1.35)
    assert one["model"]["drawdown"] == pytest.approx(.5)
    assert one["model"]["nll"] == pytest.approx(-math.log(.4))
    difference = one["decomposition"]
    assert difference["n"] == 5
    assert difference["outright"] == pytest.approx(math.log(.5 / .6))
    assert difference["conditional"] == pytest.approx(math.log(.3 / .4) - math.log(.5 / .6))
    assert difference["total"] == pytest.approx(one["difference"]["nll"])
    assert decomposition([mock(2, h=6)], "residual", "calibrated")["n"] == 0
    assert decomposition([mock(0, h=-3)], "residual", "calibrated")["outright"] == pytest.approx(0.)


def test_day_end_drawdown_and_zero_observation():
    loss, win = mock(0, goals=(0, 1)), mock(0, goals=(2, 0))
    stats = metrics([loss, win], "residual")
    assert stats["drawdown"] == .1 and stats["stress_drawdown"] == .12
    assert metrics([loss, dict(win, day="2024-01-02")], "residual")["drawdown"] == 1.
    never = mock(1, goals=(8, 0), h=10)
    summary = model_report([loss, never], "residual")
    assert summary["metrics"]["nll"] is None and summary["metrics"]["infinite"] == 1
    assert summary["metrics"]["brier"] is not None
    assert uncertainty([dict(day=never["day"])], [never], midnight("2025-01-01"))["reason"] == "infinite_loss"


def test_replacements_count_once_and_require_all_five():
    rows = [mock(i) for i in range(4)]
    for r in rows:
        r["scores"]["market"] = {"nll": 1}
        for i, b in enumerate(BOOKS):
            r["scores"]["swap_" + b] = {"nll": .1 * i}
    del rows[0]["scores"]["swap_macau"]
    v = swaps(rows)
    assert v["n"] == 3 and v["nll"] == pytest.approx(-.8)
    rows[2]["scores"]["swap_bet365"]["nll"] = None
    assert swaps(rows)["nll"] is None and swaps(rows)["infinite"] == 1


def test_missing_days_empty_days_and_complete_blocks():
    rows = [mock(i) for i in range(173)]
    days = [{"day": r["day"]} for r in rows]
    now = midnight("2024-08-01")
    early = uncertainty(days[:167], rows[:167], now)
    assert early["reason"] == "few_blocks" and early["day_interval"] is None
    missing = uncertainty(days[:32] + days[39:], rows[:32] + rows[39:], now)
    assert missing["reason"] == "incomplete_calendar" and missing["gaps"] == 7
    assert "2024-02" not in missing["complete_months"]
    paired = rows[:32] + rows[39:]
    all_days = uncertainty(days, paired, now)
    assert all_days["blocks"] == 6 and all_days["block_n"] == 161 and all_days["tail_days"] == 5
    assert "2024-02" in all_days["complete_months"] and all_days["repeats"] == 4096
    assert all_days["day_interval"] == pytest.approx([math.log(.75)] * 2)
    assert all_days["block_interval"] == pytest.approx([math.log(.75)] * 2)
    assert all_days["leave_month_out"]["2024-02"] == pytest.approx(math.log(.75))
    assert not all_days["eligible"]
    # A calendar block without any resolved matches does not count as replication.
    assert uncertainty(days, rows[28:], now)["reason"] == "few_blocks"


def test_past_mixture_and_gates_cannot_change_probabilities(tmp_path):
    assert optimize(np.array([[0., 0.]]), 1.) is None
    assert optimize(np.array([[.25, .25]]), 1.) == pytest.approx([.5, .5])
    weights = optimize(np.array([[.1, .8], [.25, .6]]), .8)
    assert sum(weights) == pytest.approx(1.) and weights[1] > weights[0] >= 0.
    with pytest.raises(ValueError):
        Ensemble([], {"minimum": 3}, {"members": ["market"] * 2, "coverage": .5})
    cfg = {k: SEASON[k] for k in ("pressure", "learning", "ensemble")}
    days = iter(season())
    with open_lab(tmp_path, create=True) as lab:
        for _ in range(6):
            slate, labels = next(days)
            lab.seal(slate, cfg, predict)
            lab.update(labels)
        data = report(lab)
        cold = data["rows"][0]["models"]
        assert cold["blend"]["reason"] == "member_unavailable"
        row = data["rows"][-1]
        models = row["models"]
        assert 0 < models["blend"]["detail"]["n"] < data["days"][-1]["trained"]
        assert math.fsum(models["blend"]["detail"]["weights"].values()) == pytest.approx(1)
        for name in ("selective", "confidence"):
            assert models[name]["p"] == models["blend"]["p"]
            assert row["scores"][name]["nll"] == row["scores"]["blend"]["nll"]
        skipped = gate(dict(models["blend"], direction=1), {}, False)
        assert skipped["direction"] == 0 and skipped["detail"]["proposed"] == 1
        assert skipped["p"] == models["blend"]["p"]
        risk_stats = data["evaluation"]["risk"]
        assert risk_stats["matched"]["selective"]["n"] == risk_stats["matched"]["confidence"]["n"]
        assert risk_stats["n"] == data["evaluation"]["models"]["blend"]["metrics"]["n"]
        assert data["evaluation"]["summary"]["excluded"] == 1
        assert data["evaluation"]["summary"]["candidates"] == 37
        assert data["evaluation"]["replacements"]["n"] == 35
        assert data["evaluation"]["summary"]["paired"] == 35
        with pytest.raises(ValueError, match="timezone"):
            report(lab, datetime(2024, 2, 1))
        next_slate, _ = next(days)
        past = lab.history(next_slate["day"])
        count = len(list(market_history(past)))
        out = predict(next_slate["day"], project(next_slate, datetime.now(BJ)), past, cfg)
        # Removing an unavailable member removes only its own past match from the fit.
        changed = deepcopy(past)
        del changed[-1][0]["models"]["margin"]
        revised = predict(next_slate["day"], project(next_slate, datetime.now(BJ)), changed, cfg)
        assert out[0]["blend"]["detail"]["n"] < count
        assert revised[0]["blend"]["detail"]["n"] == out[0]["blend"]["detail"]["n"] - 1
        assert out[0]["residual"] == revised[0]["residual"]
        assert risk([])["n"] == 0


def test_replay_from_exported_templates_is_ordered_and_offline(tmp_path, monkeypatch):
    import runpy
    import sys
    from pathlib import Path
    from app.forecast_lab.schema import encode, parse

    monkeypatch.setattr(sys, "path", list(sys.path))
    cli = runpy.run_path(str(Path(__file__).parents[1] / "scripts" / "forecast_lab.py"))
    folder = tmp_path / "example"
    cli["example"](folder, False)
    cfg = cli["parameters"](folder / "params.json")
    with open_lab(tmp_path / "copy", create=True) as lab:
        cli["replay"](lab, folder, cfg)
        assert [e["trained"] for e in report(lab)["days"]] == [0, 1]
        with pytest.raises(ValueError, match="empty store"):
            cli["replay"](lab, folder, cfg)
    first = folder / "slates/2024-01-01.json"
    data = parse(first.read_text(encoding="utf8"))
    first.write_text(encode(dict(data, mode="live")), encoding="utf8")
    with open_lab(tmp_path / "blocked", create=True) as lab:
        with pytest.raises(ValueError, match="historical"):
            cli["replay"](lab, folder, cfg)
        assert lab.seq == 0
        first.write_text(encode(data), encoding="utf8")
        cli["write"](folder / "results/2024-01-04.json", [])
        with pytest.raises(ValueError, match="matching"):
            cli["replay"](lab, folder, cfg)
        assert lab.seq == 0
