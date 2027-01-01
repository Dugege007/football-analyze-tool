from datetime import datetime
from copy import deepcopy

import math
import pytest

from app.forecast_lab.demo import sample
from app.forecast_lab.engine import predict, market, target
from app.forecast_lab.market import Margins, market_history, replacements
from app.forecast_lab.schema import BJ, BOOKS, candidate, digest

CFG = {"pressure": .01, "learning": {"minimum": 10, "tail_prior": 5, "ridge": 1.5}}


def example(i=0, h=3, same=False):
    day = f"2024-02-{i + 1:02d}"
    raw, label = sample(day, i, h=h)
    q = raw["batches"][0]["odds"]
    for b in BOOKS:
        q[b] = [1.55 + i / 45, 3.35, 4.5 - i / 20]
    q["jc"] = q["william"] if same else [1.80 + i / 100, 3.2, 4.9]
    label["goals"] = [i % 4, i % 3]
    row = candidate(day, raw, "history", datetime.now(BJ))
    row["models"] = {"market": market(row, .01)}
    return row, label


def test_constant_extra_collapses_to_calibrated_market():
    records = [example(i, same=True) for i in range(14)]
    row, _ = example(16, same=True)
    models = predict(row["day"], [row], records, CFG)[0]
    assert models["residual"]["p"] == pytest.approx(models["calibrated"]["p"], abs=1e-10)
    assert models["residual"]["detail"]["gain"] == pytest.approx(0)
    for k in BOOKS:
        assert models["swap_" + k]["p"] == pytest.approx(models["market"]["p"], abs=1e-10)
    assert models["timing"]["p"] == pytest.approx(models["calibrated"]["p"], abs=1e-10)


def test_no_partial_training_configuration_or_silent_fallback():
    row, _ = example(8)
    with pytest.raises(ValueError, match="missing"):
        predict(row["day"], [row], [], dict(CFG, learning={}))
    views = predict(row["day"], [row], [example(i) for i in range(8)], CFG)[0]
    assert views["residual"]["reason"] == "insufficient_history"
    assert views["residual"]["detail"]["n"] == 8
    assert "p" in views["market"] and "p" in views["six"]
    with pytest.raises(ValueError):
        predict(row["day"], [row], [], dict(CFG, pressure=True))


def test_tail_adjustment_preserves_shallow_lines_and_outcome():
    history = list(market_history([example(i) for i in range(14)]))
    tails = Margins(history, CFG["learning"])
    for h in range(-8, 9):
        row, _ = example(15, h)
        base = row["models"]["market"]
        result = tails.predict(base, target(row), .01)
        assert result["outcome"] == pytest.approx(base["outcome"], abs=1e-12)
        assert sum(result["p"]) == pytest.approx(1)
        if abs(h) <= 2:
            assert result["p"] == pytest.approx(base["p"], abs=1e-12)
        else:
            assert result["p"] != pytest.approx(base["p"], abs=1e-6)


def test_substitute_independent_of_left_out_price():
    row, _ = example(15)
    odds = row["quote"]["odds"]
    first = replacements(odds, target(row), .01)
    changed = replacements(dict(odds, pinnacle=[1.2, 6., 9.]), target(row), .01)
    assert first["swap_pinnacle"]["p"] == pytest.approx(changed["swap_pinnacle"]["p"])
    assert first["swap_macau"]["p"] != pytest.approx(changed["swap_macau"]["p"])
    assert len(first) == 6


def test_anchor_not_moved_by_extension():
    history = [example(i) for i in range(14)]
    row, _ = example(18)
    new = deepcopy(row)
    new["quote"]["odds"]["jc"] = [4., 3., 1.75]
    before = digest(history)
    base, changed = predict(row["day"], [row, new], history, CFG)
    assert base["calibrated"] == changed["calibrated"]
    assert base["residual"]["detail"]["shift"] != changed["residual"]["detail"]["shift"]
    assert base["residual"]["p"] != changed["residual"]["p"]
    assert math.isfinite(base["residual"]["detail"]["gain"])
    assert digest(history) == before


def test_extreme_extra_cannot_interrupt_market_or_break_next_fit():
    row, label = example()
    row["quote"]["odds"]["jc"] = [1.000001, 1.000001, 9999]
    row["models"] = predict(row["day"], [row], [], CFG)[0]
    assert "p" in row["models"]["market"] and row["models"]["residual"]["reason"] == "invalid_extra"
    assert not list(market_history([(row, label)]))


def test_conditional_margin_frozen_strength_and_shape():
    from app.forecast_lab.market import ConditionalMargin, winning_tail
    records = list(market_history([example(i) for i in range(14)]))
    for _, _, label in records:
        label["goals"] = [3, 0]
    fit = ConditionalMargin(records, CFG["learning"])
    assert fit.shift > 0 and fit.decisive == 14
    order = []
    for i in (2, 12):
        for h in range(-9, 10):
            r, _ = example(i, h)
            old = r["models"]["market"]
            new = fit.predict(old, target(r), .01)
            assert new["outcome"] == pytest.approx(old["outcome"], abs=1e-12)
            if abs(h) <= 2:
                assert new["p"] == pytest.approx(old["p"], abs=1e-12)
            else:
                assert new["p"] != pytest.approx(old["p"], abs=1e-6)
            for sign in (-1, 1):
                a, b = (winning_tail(model["margin"], sign) for model in (old, new))
                initial, changed = (sum(v[1:]) / v[0] for v in (a, b))
                assert math.log(changed / initial) == pytest.approx(fit.shift)
                assert b[1] / b[2] == pytest.approx(a[1] / a[2])
                if h == 0 and sign == 1:
                    order.append((initial, changed))
    assert order[0][0] > order[1][0] and order[0][1] > order[1][1]


def test_conditional_margin_handles_draws_and_neutral_offset():
    from app.forecast_lab.market import ConditionalMargin
    from app.forecast_lab.probability import DIFF, forecast
    mass = sum((DIFF == k).astype(float) / 5 for k in (-2, -1, 0, 1, 2))
    pin = [4, 1., .9]
    base = forecast(mass, pin, 0.)
    records = [({"models": {"market": base}}, base["outcome"], {"goals": [1, 1]}) for _ in range(10)]
    cfg = CFG["learning"]
    assert ConditionalMargin(records, cfg).predict(base, pin, 0.)["reason"] == "no_decisive_results"
    for j, (_, _, label) in enumerate(records):
        label["goals"] = [1, 0] if j % 2 else [0, 2]
    fit = ConditionalMargin(records, cfg)
    assert fit.shift == pytest.approx(0.)
    assert fit.predict(base, pin, 0.)["p"] == pytest.approx(base["p"])
