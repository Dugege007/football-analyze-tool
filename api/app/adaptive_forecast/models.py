"""Low-dimensional experts, trained with visibility at local midnight only."""
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np

from app.forecast_lab.probability import five, invert, margins, outcome, probabilities
from app.forecast_lab.schema import fields, midnight, number, require

from .feedback import Feedback, past
from .pricing import Ratings, distance, mixture, quality

EXPERTS = ("global", "teams", "poisson", "bias")


def validate_policy(p):
    fields(p, ("weights", "half_life", "fresh_hours", "shrink", "team_prior",
               "global_prior", "learning_rate"))
    for name in ("half_life", "fresh_hours", "shrink", "team_prior", "global_prior"):
        number(p[name], .001, 1e6)
    number(p["learning_rate"], 0., 100.)
    grid = p["weights"]
    require(isinstance(grid, list) and 2 <= len(grid) <= 11, "need 2..11 weight choices")
    for w in grid:
        number(w, 0., 1.)
    require(sorted(set(grid)) == grid and grid[0] == 0 and grid[-1] == 1, "ordered weights from 0 to 1")
    return p


class History:
    """A fixed single-source strength. All counts refer to a single time slice."""

    def __init__(self, policy, weak):
        self.policy = policy
        self.weak = weak
        self.count = 0
        self.mass = self.squares = 0.
        self.all = np.zeros(5)  # W, D, L; home goals; away goals
        self.by_side = defaultdict(lambda: np.zeros(5))
        self.observed = np.zeros(3)
        self.expected = np.zeros(3)

    def observe(self, game, score, forecast, decay):
        w = decay if score.kind == "verified" else decay * self.weak
        if w <= 0:
            return
        self.count += 1
        self.mass += w
        self.squares += w*w
        y = score.target
        entry = np.array([0., 0., 0., *score.goals]) * w
        entry[y] = w
        self.all += entry
        for role, team in enumerate((game.home, game.away)):
            if team is not None:
                self.by_side[role, team] += entry
        evidence = forecast["evidence"]
        if evidence["market"] is not None:
            weight = w * evidence["quality"]
            self.observed[y] += weight
            self.expected += weight * np.asarray(evidence["weighted"])

    def summary(self):
        return dict(single=self.weak, used=self.count, mass=self.mass,
                    effective=self.mass**2 / self.squares if self.squares else 0.,
                    bias_mass=float(self.observed.sum()))

    def predict(self, game, evidence):
        prior = self.policy["global_prior"]
        global_q = (self.all[:3] + prior / 3) / (self.mass + prior)
        # One goal per side is a neutral pseudo-observation, never a recorded score.
        base_rates = (self.all[3:] + prior) / (self.mass + prior)
        strength = self.policy["team_prior"]
        views, rates, support = [], [], []
        for role, team in enumerate((game.home, game.away)):
            stats = self.by_side.get((role, team), np.zeros(5))
            mass = float(stats[:3].sum())
            support.append(mass)
            views.append((stats[:3] + strength * global_q) / (mass + strength))
            rates.append((stats[3:] + strength * base_rates) / (mass + strength))
        teams = (views[0] + views[1]) / 2
        # Both estimates are home oriented. Average each attack with the opposing defence.
        home, away = np.clip((rates[0] + rates[1]) / 2, 1e-4, 30.)
        poisson = probabilities(outcome(margins(home, away)), 3)
        result = {"global": global_q.tolist(), "teams": teams.tolist(), "poisson": poisson}
        if evidence["market"] is not None:
            pseudo = self.policy["shrink"] / 3
            adjustment = (self.observed + pseudo) / (self.expected + pseudo)
            v = adjustment * evidence["weighted"]
            result["bias"] = (v / v.sum()).tolist()
        return result, support


def route_for(evidence, team_support, total):
    if evidence["market"] is not None:
        return "multi" if len(evidence["sources"]) > 1 else "single"
    if evidence["estimated"]:
        return "estimate"
    if team_support > 0:
        return "teams"
    return "global" if total > 0 else "cold"


def priors(route, evidence, support, total, policy):
    """Split a single price budget: correlated corrections do not each get a full vote."""
    price = {}
    if route in ("multi", "single"):
        price = {"weighted": .5, "bias": .5}
    elif route == "estimate":
        price = {"estimate": 1.}
    if not total:
        return price or {"global": 1.}
    strength = support / (support + policy["team_prior"])
    history = {"global": 1 - strength}
    if support > 0:
        history.update(teams=strength / 2, poisson=strength / 2)
    if not price:
        return history
    # Quality boosts direct evidence. With very little history avoid giving it undue weight.
    quality_share = 1 - (1 - evidence["quality"]) ** 2
    history_share = (1 - quality_share) * total / (total + policy["global_prior"])
    return {**{k: w * (1 - history_share) for k, w in price.items()},
            **{k: w * history_share for k, w in history.items()}}


def confidence(route, evidence, spread):
    if route == "cold":
        return "none"
    if route in ("global", "estimate") or spread > .2 or evidence["quality"] < .25:
        return "low"
    if route == "multi" and spread <= .1 and evidence["quality"] >= .5:
        return "high"
    return "medium"


class Daily:
    def __init__(self, day, records, policy):
        self.policy = policy
        self.day = day
        self.feedback = Feedback(policy)
        self.ratings = Ratings()
        self.histories = [History(policy, w) for w in policy["weights"]]
        self.verified = self.single = 0
        cutoff = midnight(day)
        for game, _, _ in records:
            if game.day < day:
                self.ratings.observe_prices(game, cutoff, policy["half_life"])
        for game, score, forecast, decay in past(records, cutoff, policy["half_life"]):
            if score.kind == "verified":
                self.verified += 1
                self.ratings.update(forecast["evidence"], score.target, decay)
                self.feedback.update(forecast, score.target, decay)
            else:
                self.single += 1
            for h in self.histories:
                h.observe(game, score, forecast, decay)
        self.mix = {name: self.feedback.label_mix(name) for name in EXPERTS}

    def summary(self):
        return dict(day=self.day, verified=self.verified, single=self.single, label_mix=self.mix,
                    grid=[h.summary() for h in self.histories])

    def predict(self, game):
        require(game.day == self.day, "wrong forecast day")
        evidence = quality(game, self.ratings, self.policy)
        grid = [h.predict(game, evidence) for h in self.histories]
        variants = {k: [v[k] for v, _ in grid] for k in grid[0][0]}
        models = {k: mixture(v, self.mix[k]["shares"]) for k, v in variants.items()}
        support = np.average([x for _, x in grid], weights=self.mix["teams"]["shares"], axis=0).tolist()
        total = math.fsum(h.mass * w for h, w in zip(self.histories, self.mix["global"]["shares"]))
        route = route_for(evidence, sum(support), total)
        if evidence["market"] is not None:
            models.update(market=evidence["market"], weighted=evidence["weighted"])
            anchor = "weighted"
        elif evidence["estimated"]:
            models["estimate"] = evidence["weighted"]
            anchor = "estimate"
        else:
            anchor = "global"
        if not sum(support):
            del models["teams"], models["poisson"]
            del variants["teams"], variants["poisson"]
        prior = priors(route, evidence, sum(support), total, self.policy)
        shares, history = self.feedback.blend(route, prior)
        models["adaptive"] = mixture([models[k] for k in shares], list(shares.values()))
        spread = max(distance(models[k], models["adaptive"]) for k in shares)
        asian, skipped = {}, []
        if evidence["line"] is not None and route != "cold":
            for k, p in models.items():
                try:
                    asian[k] = five(invert(tuple(p))[0], evidence["line"])
                except (ArithmeticError, ValueError):
                    skipped.append(k)
        return dict(evidence=evidence, route=route, anchor=anchor, support=support, total=total,
                    prior=prior, shares=shares, history=history, spread=spread,
                    confidence=confidence(route, evidence, spread), three=models, five=asian,
                    skipped=skipped, variants=variants)
