"""Past match statistics with separate paired and one-sided evidence."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta
import math

from app.forecast_lab.schema import fields, identity, midnight, number, require, timestamp
from .panel import example, replay, window
from .pool import validate_policy, validate_vectors

CAPS = {"shots": 100, "on_target": 50, "corners": 60, "xg": 15, "goals": 30}
CANDIDATES = {"paired", "partial"}


def _clamp(value, bound):
    return min(bound, max(-bound, value))


def _adjust(p, shift):
    if shift == 0:
        return list(p)
    v = (p[0] * math.exp(shift), p[1], p[2] * math.exp(-shift))
    total = math.fsum(v)
    # Keep extreme inputs inside the probability domain used by the panel.
    return [max(1e-15, x / total) for x in v]


def _check_config(cfg):
    fields(cfg, ("metrics", "half_life", "league_shrink", "team_shrink", "clip", "max_shift",
                 "single_weight", "red_weight", "unknown_weight"))
    number(cfg["half_life"], .1, 36500)
    for key in ("league_shrink", "team_shrink"):
        number(cfg[key], .01, 1e6)
    for key in ("single_weight", "red_weight", "unknown_weight"):
        number(cfg[key], 0, 1)
    number(cfg["clip"], .01, 20)
    number(cfg["max_shift"], .01, 10)
    metrics = cfg["metrics"]
    fields(metrics, (), CAPS)
    require(metrics, "choose at least one metric")
    for name, spec in metrics.items():
        fields(spec, ("prior", "scale"))
        number(spec["scale"], -10, 10)
        pair = spec["prior"]
        require(isinstance(pair, list) and len(pair) == 2, "provide home and away prior means")
        for value in pair:
            number(value, 0, CAPS[name])


@dataclass
class _Sum:
    day: int = 0
    mass: float = 0.
    total: float = 0.

    def read(self, day, half):
        factor = 2. ** ((self.day - day) / half)
        return self.mass * factor, self.total * factor

    def add(self, day, half, weight, value):
        m, s = self.read(day, half)
        self.day = day
        self.mass = m + weight
        self.total = s + weight * value


class StatHistory:
    """Ordered observations. A partial value never updates league or opponent means."""

    def __init__(self, cfg):
        _check_config(cfg)
        self.cfg = cfg
        self.half = cfg["half_life"]
        self.teams = defaultdict(_Sum)
        self.groups = defaultdict(_Sum)
        self.day = 0

    def _means(self, league, name, day):
        k = self.cfg["league_shrink"]
        output = []
        for side, base in enumerate(self.cfg["metrics"][name]["prior"]):
            mass, total = self.groups[league, name, side].read(day, self.half)
            output.append((base * k + total) / (mass + k))
        return output

    def observe_batch(self, day, records):
        require(day > self.day, "supply all observations of a day together")
        self.day = day
        means = {}
        for played, league, home, away, strength, values in records:
            require(played < day, "post-match observation required")
            age = strength * 2. ** ((played - day) / self.half)
            for name, pair in values.items():
                h, a = pair
                if h is None and a is None:
                    continue
                single = h is None or a is None
                weight = age * (self.cfg["single_weight"] if single else 1.)
                if not weight:
                    continue
                # Read once per league and column, before any update in this batch.
                if (league, name) not in means:
                    means[league, name] = self._means(league, name, day)
                mh, ma = means[league, name]
                x = mh if h is None else h
                y = ma if a is None else a
                contrast = _clamp(((x - mh) - (y - ma)) / math.sqrt(x + y + 4), self.cfg["clip"])
                for side, team in enumerate((home, away)):
                    if not single:
                        self.groups[league, name, side].add(day, self.half, weight, pair[side])
                    if team is not None and pair[side] is not None:
                        diff = -contrast if side else contrast
                        self.teams[team, name, single].add(day, self.half, weight, diff)

    def _side(self, team, name, day):
        def totals(single):
            acc = self.teams.get((team, name, single))
            return acc.read(day, self.half) if acc else (0., 0.)
        m, s = totals(False)
        n, t = totals(True)
        k = self.cfg["team_shrink"]
        return [m, n], s / (m + k), (s + t) / (m + n + k)

    def estimate(self, day, home, away):
        require(day >= self.day, "history moved backwards")
        parts = {}
        for name, spec in self.cfg["metrics"].items():
            h, hp, hu = self._side(home, name, day)
            a, ap, au = self._side(away, name, day)
            parts[name] = dict(home=h, away=a, paired=spec["scale"] * (hp - ap),
                               partial=spec["scale"] * (hu - au))
        shifts = {k: _clamp(math.fsum(v[k] for v in parts.values()), self.cfg["max_shift"])
                  for k in ("paired", "partial")}
        return dict(home=home, away=away, parts=parts, shifts=shifts)


def _cells(raw, cfg, counts):
    names = cfg["metrics"]
    fields(raw, (), names)
    values = {}
    for name in names:
        pair = raw.get(name, [None, None])
        require(isinstance(pair, list) and len(pair) == 2, "provide [home,away] or omit metric")
        values[name] = [None, None]
        for i, x in enumerate(pair):
            if x is None:
                continue
            if (type(x) in (float, int) and 0 <= x <= CAPS[name]
                    and (name == "xg" or float(x).is_integer())):
                values[name][i] = x
            else:
                counts["invalid_cells"] += 1
    if "shots" in names and "on_target" in names:
        for i, (s, t) in enumerate(zip(values["shots"], values["on_target"])):
            if s is not None and t is not None and t > s:
                values["on_target"][i] = None
                counts["invalid_cells"] += 1
    for pair in values.values():
        counts[("paired", "single", "missing")[pair.count(None)]] += 1
    return values


def _fixture(r):
    home, away = r["home"], r["away"]
    for team in (home, away):
        if team is not None:
            identity(team)
    require(home is None or home != away, "same team on both sides")
    return timestamp(r["kickoff"]), identity(r["league"]), home, away


def _pending(records, limit, cfg, fixtures):
    counts = dict(visible=0, disabled=0, paired=0, single=0, missing=0, invalid_cells=0)
    batch, keys = [], set()
    for r in records:
        fields(r, ("key", "league", "home", "away", "kickoff", "received", "strength", "values"),
               ("cleared", "red"))
        received = timestamp(r["received"])
        cleared = timestamp(r["cleared"]) if "cleared" in r else received
        kickoff = timestamp(r["kickoff"])
        require(kickoff < received <= cleared, "statistics clocks out of order")
        ready = max(cleared, kickoff + timedelta(hours=4))
        if ready > limit:
            continue
        key = identity(r["key"])
        require(key not in keys, "duplicate observation key")
        keys.add(key)
        fixture = _fixture(r)
        require(fixtures.get(key, fixture) == fixture, "statistics fixture mismatch")
        fixtures[key] = fixture
        weight = number(r["strength"], 0, 1)
        red = r.get("red")
        require(red is None or type(red) is bool, "red must be a boolean or null")
        weight *= cfg["unknown_weight"] if red is None else (cfg["red_weight"] if red else 1)
        counts["visible"] += 1
        if not weight:
            counts["disabled"] += 1
            continue
        values = _cells(r["values"], cfg, counts)
        record = (kickoff.toordinal(), *fixture[1:], weight, values)
        batch.append((ready.toordinal() + 1, key, record))
    # A second key for the same fixture must not double the observations.
    complete = [f for f in fixtures.values() if None not in f]
    require(len(set(complete)) == len(complete), "duplicate fixture under different keys")
    return sorted(batch), counts


def stats(data, at):
    fields(data, ("schema", "statistics", "policy", "rows", "observations"))
    require(data["schema"] == "forecast-stats/1", "expected forecast-stats/1")
    cfg, policy = data["statistics"], data["policy"]
    validate_policy(policy)
    ref = policy["reference"]
    require(CANDIDATES <= policy["priors"].keys() and ref not in CANDIDATES,
            "include paired, partial and a separate reference")
    model = StatHistory(cfg)
    limit = timestamp(at)
    rows, fixtures, evidence = [], {}, {}
    require(isinstance(data["rows"], list) and 0 < len(data["rows"]) <= 100000,
            "expected 1..100000 games")
    require(isinstance(data["observations"], list) and len(data["observations"]) <= 500000,
            "expected an array of up to 500000 observations")
    for r in data["rows"]:
        fields(r, ("key", "day", "league", "home", "away", "kickoff", "produced", "models"),
               ("result", "display"))
        if window(r)[2] > limit:
            continue
        key = identity(r["key"])
        require(key not in fixtures, "duplicate visible key")
        fixtures[key] = _fixture(r)
        validate_vectors(r["models"], policy)
        require(not CANDIDATES.intersection(r["models"]), "paired and partial are reserved")
        rows.append({k: v for k, v in r.items() if k not in ("home", "away")})
    batch, counts = _pending(data["observations"], limit, cfg, fixtures)
    start = 0
    for row in sorted(rows, key=lambda x: (x["day"], x["key"])):
        day = midnight(row["day"]).toordinal()
        while start < len(batch) and batch[start][0] <= day:
            when = batch[start][0]
            group = []
            while start < len(batch) and batch[start][0] == when:
                group.append(batch[start][2])
                start += 1
            model.observe_batch(when, group)
        key = row["key"]
        detail = model.estimate(day, *fixtures[key][2:])
        evidence[key] = detail
        original = row["models"]
        new = {name: _adjust(original[ref], value) for name, value in detail["shifts"].items()}
        row["models"] = {**original, **new}
    report = replay(dict(schema="forecast-panel/1", policy=policy, rows=rows), at)
    report.update(stat_policy=cfg, observations=counts)
    for r in report["rows"]:
        r["statistics"] = evidence[r["key"]]
    return report


def stats_example():
    data = example()
    data["schema"] = "forecast-stats/1"
    data["policy"]["priors"].update(paired=1, partial=1)
    data["statistics"] = dict(metrics=dict(shots=dict(prior=[12, 10], scale=.2),
                                           on_target=dict(prior=[5, 4], scale=.1)),
                              half_life=30, team_shrink=3, league_shrink=8, clip=2, max_shift=.5,
                              single_weight=.5, red_weight=.4, unknown_weight=.8)
    data["observations"] = []
    for i, row in enumerate(data["rows"]):
        row["home"], row["away"] = ("H", "A") if i % 2 == 0 else ("A", "H")
        if i < 4:
            keys = ("key", "league", "home", "away", "kickoff")
            item = {k: row[k] for k in keys}
            values = dict(shots=[16, None if i == 0 else 12], on_target=[6, None if i < 2 else 3])
            data["observations"].append(dict(item, received=row["result"]["received"], values=values,
                                             strength=1, red=i == 2))
    return data
