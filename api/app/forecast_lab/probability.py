"""All methods share a home-oriented margin axis and one settlement function."""
from __future__ import annotations

import math
from functools import lru_cache

import numpy as np
from scipy.optimize import brentq, least_squares

from .schema import BOOKS, require, valid_odds

LIMIT = 10  # endpoints include the tails; lines are bounded by +/- 9 goals
DIFF = np.arange(-LIMIT, LIMIT + 1)
_GRID = np.arange(96)
_FACTORIAL = np.array([math.lgamma(i + 1) for i in _GRID])


def probabilities(values, size):
    a = np.asarray(values, dtype=float)
    require(a.shape == (size,) and np.isfinite(a).all() and min(a) >= 0
            and abs(a.sum() - 1) < 1e-9, "invalid probability vector")
    return (a / a.sum()).tolist()


@lru_cache(maxsize=16384)
def power(odds):
    require(valid_odds(list(odds)), "invalid 1X2")
    def deviation(k):
        return sum(x ** (-k) for x in odds) - 1

    upper = max(256., 2 * math.log(3.) / math.log(min(odds)))
    k = brentq(deviation, 0., upper, xtol=1e-13)
    p = probabilities([x ** (-k) for x in odds], 3)
    require(min(p) > 0, "1X2 conditioning failed")
    return tuple(p)


def consensus(odds, books=BOOKS):
    return np.mean([power(tuple(odds[b])) for b in books], axis=0).tolist()


def goals(lam):
    return np.exp(_GRID * math.log(lam) - lam - _FACTORIAL)


def margins(home, away):
    full = np.correlate(goals(home), goals(away), "full")
    center = len(_GRID) - 1
    return np.r_[full[:center - LIMIT + 1].sum(), full[center - LIMIT + 1:center + LIMIT],
                 full[center + LIMIT:].sum()]


def outcome(dist):
    return [math.fsum(dist[LIMIT + 1:]), float(dist[LIMIT]), math.fsum(dist[:LIMIT])]


@lru_cache(maxsize=4096)
def invert(q):
    """Find two rates for W/D/L and keep the exact 1X2 masses after inversion."""
    target = np.array(probabilities(q, 3))
    require(min(target) > 0, "zero market probability")
    def error(x):
        return np.array(outcome(margins(*np.exp(x)))) - target

    start = np.log(.25 + 2 * target[[0, 2]])
    fit = least_squares(error, start, bounds=(-14, math.log(30)), gtol=1e-13, xtol=1e-13, ftol=1e-13)
    require(fit.success and max(abs(fit.fun)) < 1e-9, "1X2 inversion failed")
    rates = np.exp(fit.x)
    p = margins(*rates)
    return tuple(reweight(p, q)), tuple(rates.tolist())


def reweight(dist, q):
    a = np.array(dist, dtype=float)
    for selection, prob in ((DIFF > 0, q[0]), (DIFF == 0, q[1]), (DIFF < 0, q[2])):
        a[selection] *= prob / a[selection].sum()
    return probabilities(a, len(DIFF))


def state(diff, h):
    return max(-2, min(2, diff * 4 - h))


def five(dist, h):
    bins = np.clip(DIFF * 4 - h, -2, 2) + 2
    return probabilities(np.bincount(bins, weights=dist, minlength=5), 5)


def missing(reason, **detail):
    return {"reason": reason, "detail": detail}


def forecast(dist, pin, pressure, *, direction=None, **detail):
    p = probabilities(dist, len(DIFF))
    row = dict(margin=p, outcome=outcome(p), detail=detail)
    if pin is None:
        return dict(row, reason="no_target", direction=direction)
    h, home, away = pin
    mass = five(p, h)
    u = mass[4] + mass[3] / 2
    v = mass[0] + mass[1] / 2
    values = [u * (home - pressure) - v, v * (away - pressure) - u]
    if direction is None:
        direction = 0 if max(values) <= 0 or abs(values[0] - values[1]) <= 1e-12 else (
            1 if values[0] > values[1] else -1)
    return dict(row, p=mass, values=values, direction=direction)


def score(pred, pin, goals_pair, pressure):
    h, home, away = pin
    y = state(goals_pair[0] - goals_pair[1], h)
    p = pred["p"]
    side = pred["direction"]
    units = y * side / 2
    net = (home if side == 1 else away) * units if units > 0 else units
    errors = [v - int(i == y + 2) for i, v in enumerate(p)]
    return {"state": y, "net": round(net, 12), "stress": round(net - max(0, units) * pressure, 12),
            "nll": -math.log(p[y + 2]) if p[y + 2] else None,
            "brier": math.fsum(x * x for x in errors),
            "rps": math.fsum(math.fsum(errors[:i]) ** 2 for i in range(1, 5)) / 4}
