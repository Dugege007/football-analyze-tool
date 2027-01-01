"""Versioned observations with separate decision and retrospective clocks."""
from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.forecast_lab.schema import fields, identity, proof, require, timestamp

from .evidence import IDS, Fixture


@dataclass(frozen=True)
class Result:
    kind: str
    seen: datetime | None
    released: datetime | None
    ready: datetime | None
    source: str
    digest: str
    goals: tuple[int, int] | None

    @property
    def target(self):
        home, away = self.goals
        return 0 if home > away else 2 if home < away else 1

    def receipt(self):
        return dict(kind=self.kind, source=self.source, digest=self.digest,
                    received=self.seen.isoformat() if self.seen else None,
                    released=self.released.isoformat() if self.released else None,
                    ready=None if self.kind == "review" else self.ready.isoformat(),
                    goals=list(self.goals) if self.goals else None)


def version(game: Fixture, record):
    fields(record, (*IDS, "source", "digest", "kind"), ("goals", "cleared", "received"))
    require(game.same(record), "result identity mismatch")
    kind = record["kind"]
    if kind == "review" and record.get("received") is None:
        identity(record["source"])
        require(isinstance(record["digest"], str) and re.fullmatch("[a-f0-9]{64}", record["digest"]),
                "expected original SHA-256")
        seen = None
    else:
        require("received" in record, "missing result clock")
        seen = proof(record)
    require(kind in ("single", "verified", "review", "withdrawn"), "unknown result type")
    goals = record.get("goals")
    if kind == "withdrawn":
        require(goals is None, "withdrawal has no score")
    else:
        require(seen is None or seen > game.kickoff, "premature result")
        require(isinstance(goals, list) and len(goals) == 2
                and all(type(x) is int and 0 <= x <= 99 for x in goals), "invalid goals")
    released = seen
    if kind == "verified":
        require("cleared" in record, "verified result requires clearance")
        released = timestamp(record["cleared"])
        require(released >= seen, "clearance before receipt")
    else:
        require("cleared" not in record, "unexpected clearance")
    ready = max(game.kickoff + timedelta(hours=4), released) if released else None
    return Result(kind, seen, released, ready, record["source"], record["digest"],
                  tuple(goals) if goals else None)


def versions(game):
    unique = {version(game, item) for item in game.results}
    return sorted(unique, key=lambda v: (v.released is not None, v.released, v.seen, v.kind,
                                         v.source, v.digest, v.goals or ()))


def visible(items, at=None):
    """Select one version. A later unverified source cannot overrule a clearance or void."""
    available = [v for v in items if v.kind != "review" and (at is None or v.ready < at)]
    official = [v for v in available if v.kind in ("verified", "withdrawn")]
    pool = official or available or ([v for v in items if v.kind == "review"] if at is None else [])
    if not pool:
        return None, "pending"
    latest = max((v.released for v in pool if v.released is not None), default=None)
    chosen = [v for v in pool if v.released == latest]
    if len({(v.kind, v.goals) for v in chosen}) != 1:
        return None, "conflict"
    return chosen[0], chosen[0].kind


def past(records, day, half_life):
    """Already predicted fixtures only. Decay measures age of play, not age of a correction."""
    cutoff = day.date().isoformat()
    for game, labels, forecast in records:
        if game.day >= cutoff:
            continue
        score, status = visible(labels, day)
        if status not in ("verified", "single"):
            continue
        age = (day - game.kickoff).total_seconds() / 86400
        decay = 2. ** (-age / half_life)
        if decay >= 1e-100:  # smaller squared weights can underflow effective sample counts
            yield game, score, forecast, decay


def learned(regrets, mass, rate, shrink, prior):
    """Exponential weighting using prequential regrets, shrunk towards the prior."""
    values = [math.log(p) - rate * r * n / (n + shrink)
              for p, r, n in zip(prior, regrets, mass, strict=True)]
    top = max(values)
    odds = [math.exp(max(-700., x-top)) for x in values]
    total = math.fsum(odds)
    return [x / total for x in odds]


class Feedback:
    """Rebuilt at each cutoff so corrections remove the old contribution exactly once."""

    def __init__(self, policy):
        self.policy = policy
        self.grid = defaultdict(lambda: [0.] * len(policy["weights"]))
        self.grid_mass = defaultdict(float)
        self.regret = defaultdict(float)
        self.mass = defaultdict(float)

    def update(self, forecast, y, decay):
        # Every grid variant must have predicted this same game before seeing the score.
        for name, variants in forecast["variants"].items():
            if all(v == variants[0] for v in variants[1:]):
                continue  # no evidence about the single-source weight
            reference = math.log(variants[0][y])
            for i, q in enumerate(variants):
                self.grid[name][i] += decay * (reference - math.log(q[y]))
            self.grid_mass[name] += decay
        route = forecast["route"]
        models = forecast["three"]
        anchor = forecast["anchor"]
        for name in forecast["shares"]:
            relative = math.log(models[anchor][y]) - math.log(models[name][y])
            self.regret[route, name] += decay * relative
            self.mass[route, name] += decay

    def label_mix(self, name):
        grid = self.policy["weights"]
        mass = self.grid_mass[name]
        shares = learned(self.grid[name], [mass] * len(grid), self.policy["learning_rate"],
                         self.policy["shrink"], [1.] * len(grid))
        return dict(shares=shares, history=mass,
                    mean=math.fsum(w * s for w, s in zip(grid, shares, strict=True)))

    def blend(self, route, prior):
        keys = [(route, name) for name in prior]
        masses = [self.mass[k] for k in keys]
        shares = learned([self.regret[k] for k in keys], masses, self.policy["learning_rate"],
                         self.policy["shrink"], prior.values())
        return dict(zip(prior, shares)), dict(zip(prior, masses))
