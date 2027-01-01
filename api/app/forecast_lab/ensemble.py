"""Out-of-time mixtures. Risk gates never modify the probability forecast."""
from __future__ import annotations

import math

import numpy as np
from scipy.optimize import minimize

from .probability import forecast, missing, state
from .schema import fields, number, require

MEMBERS = {"market", "calibrated", "residual", "timing", "margin", "tilt", "six", "points", "points_rank",
           "cover", "rating", "odds_rating", "style", "xg", "lineup", "total"}
OUTPUTS = ("blend", "selective", "confidence")


def indicators(mass):
    center = mass.mean(axis=0)
    return float(((mass - center) ** 2).mean()), float(center.max())


def optimize(observed, ridge):
    size = observed.shape[1]
    uniform = np.full(size, 1 / size)
    if np.any(observed.max(axis=1) <= 0.):
        return None

    def objective(weights):
        assigned = observed @ weights
        if np.any(assigned <= 0):
            return math.inf, np.zeros(size)
        delta = weights - uniform
        return (-np.log(assigned).sum() + ridge * (delta @ delta) / 2,
                -np.sum(observed / assigned[:, None], axis=0) + ridge * delta)

    fit = minimize(objective, uniform, method="SLSQP", jac=True, bounds=[(0., 1.)] * size,
                   constraints={"type": "eq", "fun": lambda x: x.sum() - 1.,
                                "jac": lambda x: np.ones(size)}, options={"ftol": 1e-10})
    if not fit.success or not np.isfinite(fit.fun) or abs(fit.x.sum() - 1) > 1e-8:
        return None
    w = fit.x.clip(0., 1.)
    return w / w.sum()


def gate(blend, detail, allowed):
    return dict(blend, direction=blend["direction"] if allowed else 0,
                detail=dict(detail, accepted=allowed, proposed=blend["direction"]))


class Ensemble:
    def __init__(self, records, params, config):
        fields(config, ("members", "coverage"))
        members = config["members"]
        require(isinstance(members, list) and all(isinstance(k, str) and k in MEMBERS for k in members)
                and len(members) == len(set(members)) >= 2, "choose distinct supported members")
        self.members = members
        self.coverage = number(config["coverage"], 1e-8, 1.)
        self.weights = None
        passed, features = [], []
        for row, _, label in records:
            models = row["models"]
            if self.absent(models):
                continue
            mass = np.array([models[name]["p"] for name in members])
            diff = label["goals"][0] - label["goals"][1]
            y = state(diff, row["quote"]["lines"]["pinnacle"][0])
            passed.append(mass[:, y + 2])
            features.append(indicators(mass))
        self.n = len(passed)
        self.reason = "insufficient_history"
        if self.n < params["minimum"]:
            return
        self.weights = optimize(np.array(passed), params["ridge"])
        self.reason = "blend_failed"
        spread, confidence = np.transpose(features)
        rank = math.ceil(self.n * self.coverage) - 1
        self.limit = float(np.sort(spread)[rank])
        self.floor = float(np.sort(confidence)[-rank - 1])

    def absent(self, models):
        return [k for k in self.members if "p" not in models.get(k, {})]

    def predict(self, models, pin, pressure):
        absent = self.absent(models)
        if absent:
            return {k: missing("member_unavailable", absent=absent, n=self.n)
                    for k in ("uniform", *OUTPUTS)}
        margins = np.array([models[name]["margin"] for name in self.members])
        spread, confidence = indicators(np.array([models[k]["p"] for k in self.members]))
        info = dict(spread=spread, confidence=confidence)
        result = {"uniform": forecast(margins.mean(axis=0), pin, pressure, members=self.members, **info)}
        if self.weights is None:
            result.update({k: missing(self.reason, n=self.n, **info) for k in OUTPUTS})
            return result
        detail = dict(info, n=self.n, target=self.coverage,
                      weights=dict(zip(self.members, self.weights.tolist(), strict=True)))
        blend = forecast(self.weights @ margins, pin, pressure, **detail)
        all_rows = self.coverage == 1.
        result.update(blend=blend,
                      selective=gate(blend, dict(detail, upper=self.limit), all_rows or spread <= self.limit),
                      confidence=gate(blend, dict(detail, lower=self.floor), all_rows or confidence >= self.floor))
        return result
