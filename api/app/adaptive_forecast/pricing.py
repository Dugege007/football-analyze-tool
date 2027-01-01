"""Quote quality is an influence factor, not a forecast of the chance of winning."""
from __future__ import annotations

import math
from collections import defaultdict
from functools import lru_cache

import numpy as np
from scipy.optimize import least_squares

from app.forecast_lab.probability import DIFF, margins, outcome, probabilities
from app.forecast_lab.schema import require


@lru_cache(maxsize=4096)
def ordinary(line, target):
    """Fit integer-handicap W/D/L. The integer is *added* to home goal difference."""
    require(type(line) is int and abs(line) <= 5, "invalid integer handicap")
    signs = np.sign(DIFF + line)
    target = np.array(probabilities(target, 3))
    require(min(target) > 0, "impossible quote")

    def residual(log_rates):
        dist = margins(*np.exp(log_rates))
        return np.array([math.fsum(dist[signs == s]) for s in (1, 0, -1)]) - target

    start = np.log([1 + max(-line, 0), 1 + max(line, 0)])
    fit = least_squares(residual, start, bounds=(-10, math.log(24)),
                        gtol=1e-13, xtol=1e-13, ftol=1e-13)
    require(fit.success and max(abs(fit.fun)) < 1e-8, "handicap inversion failed")
    return tuple(probabilities(outcome(margins(*np.exp(fit.x))), 3))


def mixture(vectors, weights):
    require(len(vectors) and len(vectors) == len(weights) and all(w >= 0 for w in weights)
            and math.fsum(weights) > 0, "invalid mixture")
    return probabilities(np.average(vectors, weights=weights, axis=0), 3)


def distance(x, y):
    return math.fsum(abs(a-b) for a, b in zip(x, y, strict=True)) / 2


class Ratings:
    """Only previous, jointly observed ordinary prices are compared."""

    def __init__(self):
        self.loss = defaultdict(float)
        self.mass = defaultdict(float)
        self.exponents = defaultdict(float)
        self.prices = defaultdict(float)

    def observe_prices(self, game, at, half_life):
        # No labels required. Only complete, earlier, actually received observations.
        for q in game.quotes:
            if q.market == "three" and q.received < at:
                age = (at - q.received).total_seconds() / 86400
                weight = 2. ** (-age / half_life) * q.match * (.5 if q.late else 1.)
                # The largest decimal price is best conditioned for log-division.
                j = q.odds.index(max(q.odds))
                k = -math.log(q.p[j]) / math.log(q.odds[j])
                self.prices[q.family] += weight
                self.exponents[q.family] += weight * k

    def complete(self, q):
        history = self.prices[q.family]
        k = self.exponents[q.family] / history if history > 1e-100 else 1.
        values = [odd ** (-k) if odd is not None else 0. for odd in q.odds]
        j = q.odds.index(None)
        values[j] = 1. - math.fsum(values)
        require(min(values) > 0, "no remaining mass")
        return probabilities(values, 3), dict(missing=j, exponent=k, price_history=history)

    def update(self, evidence, target, weight):
        sources = evidence["sources"]
        if evidence["market"] is None or len(sources) < 2:
            return
        for q in sources:
            others = [x["p"][target] for x in sources if x["family"] != q["family"]]
            regret = math.log(math.fsum(others) / len(others)) - math.log(q["p"][target])
            self.loss[q["family"]] += weight * regret
            self.mass[q["family"]] += weight

    def reliability(self, family, shrink):
        mass = self.mass[family]
        adjustment = -self.loss[family] / (mass + shrink)
        return mass, math.exp(max(-1., min(1., adjustment)))


def quality(game, ratings, policy):
    actual = [q for q in game.quotes if q.market == "three"]
    asian = [q for q in game.quotes if q.market == "asian"]
    integer = [q for q in game.quotes if q.market == "integer"]
    notes = set(game.notes)
    candidates = [(q, q.p) for q in actual]
    if not actual:
        for q in integer:
            try:
                candidates.append((q, ordinary(q.line, q.p)))
            except (ValueError, ArithmeticError):
                notes.add("inversion_failed")
    imputed = {}
    if not candidates:
        for q in game.quotes:
            if q.market != "partial":
                continue
            try:
                p, imputed[q.family] = ratings.complete(q)
                candidates.append((q, p))
            except (ValueError, ArithmeticError):
                notes.add("no_remaining_mass")
    result = dict(market=None, weighted=None, line=asian[0].line if asian else None,
                  target=[q.reference() for q in asian], quality=0., effective=0., sources=[],
                  notes=sorted(notes), estimated=bool(candidates and not actual))
    if not candidates:
        return result
    center = mixture([p for _, p in candidates], [1.] * len(candidates))
    if actual:
        result["market"] = center
    factors = []
    for q, p in candidates:
        hours = max(0., (game.cutoff - q.published).total_seconds() / 3600.)
        freshness = max(1e-6, 2. ** (-hours / policy["fresh_hours"]))
        agreement = max(1e-6, 1 - distance(p, center))
        depth = 1 / (1 + abs(q.line)) if q.market == "integer" else 1.
        if q.market == "partial":
            depth = .25 if imputed[q.family]["price_history"] else .125
        timeliness = .5 if q.late else 1.
        mass, trust = ratings.reliability(q.family, policy["shrink"]) if actual else (0., 1.)
        factor = freshness * agreement * depth * timeliness * trust * q.match
        factors.append(factor)
        result["sources"].append(dict(q.reference(), p=list(p), freshness=freshness,
                                      agreement=agreement, depth=depth, trust=trust,
                                      history=mass, timeliness=timeliness, **imputed.get(q.family, {})))
    total = math.fsum(factors)
    for info, f in zip(result["sources"], factors, strict=True):
        info["weight"] = f / total
    result["weighted"] = mixture([p for _, p in candidates], factors)
    effective = total**2 / math.fsum(x*x for x in factors)
    result["effective"] = effective
    result["quality"] = effective / (effective + 1) * min(1., total / len(factors))
    return result
