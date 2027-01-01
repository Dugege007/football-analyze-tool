"""Expert blending from paired, past-only log scores. Does not load prices or outcomes."""
from __future__ import annotations

import math
from dataclasses import dataclass

from app.forecast_lab.schema import fields, identity, number, require


def validate_policy(config):
    fields(config, ("reference", "priors", "half_life", "shrink", "rate"))
    priors = config["priors"]
    require(isinstance(priors, dict) and 2 <= len(priors) <= 64, "expected 2..64 models")
    require(identity(config["reference"]) in priors, "missing reference prior")
    for name, mass in priors.items():
        identity(name)
        number(mass, 1e-9, 1e9)
    number(config["half_life"], .1, 36500)
    number(config["shrink"], .01, 1e7)
    number(config["rate"], 0, 1e4)


def validate_vectors(values, config):
    require(isinstance(values, dict) and config["reference"] in values and
            values.keys() <= config["priors"].keys(), "expected reference and known models")
    for p in values.values():
        require(isinstance(p, (list, tuple)) and len(p) == 3, "expected three probabilities")
        for x in p:
            number(x, 1e-15, 1.)
        require(abs(math.fsum(p) - 1) < 1e-10, "probabilities must sum to one")


@dataclass
class _Totals:
    day: int = 0
    total: float = 0.
    mass: float = 0.

    def decayed(self, today, half_life):
        if not self.mass:
            return 0., 0.
        require(today >= self.day, "days must advance")
        factor = 2. ** ((self.day - today) / half_life)
        return self.total * factor, self.mass * factor

    def add(self, day, advantage, weight, half_life):
        total, mass = self.decayed(day, half_life)
        self.day = day
        self.total = total + advantage * weight
        self.mass = mass + weight


def _mixture(values, scores):
    offset = max(scores.values())
    raw = {k: math.exp(max(-60., v - offset)) for k, v in scores.items()}
    normalizer = math.fsum(raw.values())
    shares = {k: v / normalizer for k, v in raw.items()}
    return dict(p=[math.fsum(w * values[k][i] for k, w in shares.items()) for i in range(3)],
                shares=shares)


class RollingPool:
    """A caller releases each result once, on its first eligible day."""

    def __init__(self, config):
        validate_policy(config)
        self.policy = dict(config, priors=dict(config["priors"]))
        self._all = {}
        self._local = {}
        self._day = 0

    def _advance(self, day):
        require(type(day) is int and day >= self._day and day > 0, "days must advance")
        self._day = day

    def observe(self, day, played, league, values, actual, strength):
        validate_vectors(values, self.policy)
        identity(league)
        number(strength, 0, 1)
        require(type(actual) is int and actual in (0, 1, 2), "expected home, draw or away")
        require(type(played) is int and 0 < played < day, "earlier match required")
        self._advance(day)
        half = self.policy["half_life"]
        weight = strength * 2. ** ((played - day) / half)
        if not weight:
            return
        ref = self.policy["reference"]
        baseline = math.log(values[ref][actual])
        for name, p in values.items():
            if name != ref:
                gain = math.log(p[actual]) - baseline
                self._all.setdefault(name, _Totals()).add(day, gain, weight, half)
                self._local.setdefault((league, name), _Totals()).add(day, gain, weight, half)

    def predict(self, day, league, values):
        validate_vectors(values, self.policy)
        identity(league)
        self._advance(day)
        cfg = self.policy
        half, k, rate = cfg["half_life"], cfg["shrink"], cfg["rate"]
        fixed, pooled, local, support = {}, {}, {}, {}
        for name in sorted(values):
            total, n = self._all.get(name, _Totals()).decayed(day, half)
            own, m = self._local.get((league, name), _Totals()).decayed(day, half)
            # Estimate the outside mean without the group's observations, then borrow
            # exactly k units of evidence. No local history is counted twice.
            outside = (total - own) / (max(0., n - m) + k)
            prior = math.log(cfg["priors"][name])
            fixed[name] = prior
            pooled[name] = prior + rate * total / (n + k)
            local[name] = prior + rate * (own + k * outside) / (m + k)
            if name != cfg["reference"]:
                support[name] = dict(overall=n, league=m)
        return dict(fixed=_mixture(values, fixed), overall=_mixture(values, pooled),
                    league=_mixture(values, local), support=support)
