"""Build team estimates from earlier quoted probabilities. No score enters this state."""
from __future__ import annotations

from dataclasses import dataclass
from itertools import groupby
import math

from app.forecast_lab.schema import fields, identity, midnight, number, require, timestamp
from .panel import example, replay, window
from .pool import validate_policy, validate_vectors


def _logs(p):
    validate_vectors({"p": p}, {"reference": "p", "priors": {"p": 1}})
    h, d, a = map(math.log, p)
    return h - a, d - (h + a) / 2


def _bounded(x, bound):
    return min(bound, max(-bound, x))


def _probability(tilt, draw):
    # Keep the extreme corners strictly inside the numeric panel domain.
    t = _bounded(tilt, 20) / 2
    v = (math.exp(t), math.exp(_bounded(draw, 10)), math.exp(-t))
    total = math.fsum(v)
    return [x / total for x in v]


@dataclass(frozen=True)
class _Group:
    day: int = 0
    mass: float = 0.
    tilt: float = 0.
    draw: float = 0.

    def at(self, day, half):
        w = 2. ** ((self.day - day) / half)
        return _Group(day, w * self.mass, w * self.tilt, w * self.draw)

    def estimate(self, prior, shrink):
        return [(s + shrink * x) / (self.mass + shrink) for s, x in zip((self.tilt, self.draw), prior)]


@dataclass(frozen=True)
class _Rating:
    day: int
    value: float
    variance: float
    mass: float


class _History:
    def __init__(self, cfg):
        fields(cfg, ("prior", "memory_days", "rating_days", "variance_days", "noise",
                     "variance", "clip", "global_shrink", "league_shrink"))
        self.prior = _logs(cfg["prior"])
        for key in ("memory_days", "rating_days", "variance_days"):
            number(cfg[key], .1, 36500)
        for key in ("variance", "noise", "global_shrink", "league_shrink"):
            number(cfg[key], 1e-6, 1e6)
        number(cfg["clip"], .01, 20)
        self.cfg = cfg
        self.teams = {}
        self.groups = {}

    def _group(self, league, day):
        return self.groups.get(league, _Group()).at(day, self.cfg["memory_days"])

    def _context(self, league, day):
        overall = self._group(None, day)
        local = self._group(league, day)
        prior = overall.estimate(self.prior, self.cfg["global_shrink"])
        return local.estimate(prior, self.cfg["league_shrink"]), overall.mass, local.mass

    def _rating(self, team, day):
        cfg = self.cfg
        initial = cfg["variance"]
        if team not in self.teams:
            return _Rating(day, 0., initial, 0.)
        r = self.teams[team]
        gap = r.day - day
        v = initial - (initial - r.variance) * 2. ** (gap / cfg["variance_days"])
        return _Rating(day, r.value * 2. ** (gap / cfg["rating_days"]), v,
                       r.mass * 2. ** (gap / cfg["memory_days"]))

    def predict(self, day, league, home, away):
        (tilt, draw), overall, local = self._context(league, day)
        h, a = self._rating(home, day), self._rating(away, day)
        support = dict(home=home, away=away, home_mass=h.mass, away_mass=a.mass,
                       overall_mass=overall, league_mass=local)
        return dict(context=_probability(tilt, draw),
                    team=_probability(tilt + h.value - a.value, draw)), support

    def observe(self, day, item):
        cfg = self.cfg
        league, home, away = item["league"], item["home"], item["away"]
        weight, (tilt, draw) = item["strength"], item["logs"]
        mass = weight * 2. ** ((item["played"] - day) / cfg["memory_days"])
        (baseline, _), _, _ = self._context(league, day)
        h, a = self._rating(home, day), self._rating(away, day)
        error = _bounded(tilt - baseline - h.value + a.value, cfg["clip"])
        # Equivalent to observation noise / strength, including very small strengths.
        denominator = weight * (h.variance + a.variance) + cfg["noise"]
        for team, before, sign in ((home, h, 1), (away, a, -1)):
            if team is not None:
                k = weight * before.variance / denominator
                self.teams[team] = _Rating(day, before.value + sign * k * error,
                                           before.variance * (1 - k), before.mass + mass)
        for key in (None, league):
            old = self._group(key, day)
            self.groups[key] = _Group(day, old.mass + mass, old.tilt + mass * _bounded(tilt, cfg["clip"]),
                                      old.draw + mass * _bounded(draw, cfg["clip"]))


def _input(item, at):
    fields(item, ("key", "day", "league", "home", "away", "kickoff", "produced"),
           ("models", "price", "result", "display"))
    day, kickoff, made, cutoff = window(item)
    if made > at:
        return None
    row = {k: item[k] for k in ("key", "day", "league", "kickoff", "produced")}
    key, league = identity(row["key"]), identity(row["league"])
    home, away = item["home"], item["away"]
    for team in (home, away):
        if team is not None:
            identity(team)
    require(home is None or home != away, "same team on both sides")
    extra = item.get("models", {})
    require(isinstance(extra, dict) and not ({"team", "context"} & extra.keys()),
            "team and context are reserved")
    row["models"] = dict(extra)
    for key_name in ("result", "display"):
        if key_name in item:
            row[key_name] = item[key_name]
    ids = dict(home=home, away=away)
    price = item.get("price")
    if price is None:
        return row, ids, "absent", None
    fields(price, ("p", "received", "strength"))
    seen = timestamp(price["received"])
    if seen > at:
        return row, ids, "absent", None
    if seen >= cutoff:
        return row, ids, "late", None
    strength = number(price["strength"], 0, 1)
    if not strength:
        return row, ids, "disabled", None
    record = dict(key=key, league=league, played=day.toordinal(), release=kickoff.toordinal(),
                  logs=_logs(price["p"]), strength=strength, **ids)
    return row, ids, "accepted", record


def teams(data, at):
    """Convert local team inputs to a timed panel, preserving optional external estimates."""
    fields(data, ("schema", "history", "policy", "rows"))
    require(data["schema"] == "forecast-teams/1", "expected forecast-teams/1")
    cfg = data["policy"]
    validate_policy(cfg)
    require({"context", "team"} <= cfg["priors"].keys(), "provide team and context priors")
    require(isinstance(data["rows"], list) and 0 < len(data["rows"]) <= 100000,
            "expected 1..100000 games")
    model = _History(data["history"])
    limit = timestamp(at)
    inputs = [entry for r in data["rows"] if (entry := _input(r, limit))]
    inputs.sort(key=lambda x: (x[0]["day"], x[0]["key"]))
    require(inputs and len({x[0]["key"] for x in inputs}) == len(inputs), "empty or duplicate visible key")
    fixtures = [(timestamp(r["kickoff"]), r["league"], ids["home"], ids["away"])
                for r, ids, _, _ in inputs if ids["home"] and ids["away"]]
    require(len(set(fixtures)) == len(fixtures), "duplicate fixture under different keys")
    # Only pre-cutoff quotes survive _input. After the kickoff date ends, all
    # accepted quotes from that date are learned in stable fixture-key order.
    pending = sorted((v["release"], v["key"], v) for _, _, _, v in inputs if v)
    used, rows, support = 0, [], {}
    for label, group in groupby(inputs, key=lambda x: x[0]["day"]):
        day = midnight(label).toordinal()
        while used < len(pending) and pending[used][0] < day:
            released, _, record = pending[used]
            # Empty dates still age the observation. A calendar gap must not
            # make an old match look as if it finished just yesterday.
            model.observe(released + 1, record)
            used += 1
        for row, ids, status, price in group:
            values, basis = model.predict(day, row["league"], **ids)
            row["models"].update(values)
            support[row["key"]] = dict(basis, price=status,
                                       strength=price["strength"] if price else 0.)
            rows.append(row)
    report = replay(dict(schema="forecast-panel/1", rows=rows, policy=cfg), at)
    report["history_policy"] = data["history"]
    for row in report["rows"]:
        row["history"] = support[row["key"]]
    return report


def team_example():
    """Fictional teams and teaching values. Prices and scores have distinct roles."""
    data = example()
    data["schema"] = "forecast-teams/1"
    data["history"] = dict(prior=[.4, .3, .3], memory_days=21, rating_days=42, variance_days=14,
                           variance=1, noise=2, clip=3, global_shrink=4, league_shrink=2)
    data["policy"].update(reference="context", priors=dict(context=1, team=1, alternate=1))
    for i, r in enumerate(data["rows"]):
        r["home"], r["away"] = ("H", "A") if i % 2 == 0 else ("A", "H")
        del r["models"]["base"]
        if i < 4:
            r["price"] = dict(p=[.52, .28, .20], received=r["produced"],
                              strength=.5 if i == 1 else 1)
    data["rows"][3]["away"] = None
    return data
