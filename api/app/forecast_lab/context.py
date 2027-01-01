"""Pre-match team state and optional evidence, isolated from the market controls."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import math

import numpy as np
from scipy.optimize import brentq
from scipy.special import expit

from .market import from_logits, index, ridge_logits
from .probability import forecast, goals, margins, missing, reweight
from .schema import fields, line_problem, number, require

FACTORS = ("points_rank", "points", "cover", "rating", "odds_rating", "style", "xg", "lineup")


@dataclass(frozen=True)
class Game:
    # Each entry is oriented towards the team whose history it belongs to.
    q: tuple
    points: int
    cover: float
    xg_error: float | None


def rank(games):
    """Mid-percentile of realised league points under independent market forecasts."""
    mass = np.array([1.])
    for game in games:
        win, draw, loss = game.q
        mass = np.convolve(mass, [loss, draw, 0., win])
    actual = sum(g.points for g in games)
    return float(mass[:actual].sum() + mass[actual] / 2)


def gap(home, away, field):
    return math.fsum(getattr(h, field) - getattr(a, field)
                     for h, a in zip(home, away, strict=True)) / len(home)


class Teams:
    def __init__(self, records, window, step):
        self.window = window
        self.recent = defaultdict(list)
        self.ratings = defaultdict(float)
        self.odds = defaultdict(float)
        self.pairs = defaultdict(lambda: defaultdict(list))
        for row, q, label in records:
            home, away = row["home"], row["away"]
            diff = label["goals"][0] - label["goals"][1]
            line = row["quote"]["lines"]["pinnacle"][0] / 4
            actual = 1 - index(label) / 2
            delta = actual - q[0] - q[1] / 2
            rating_delta = actual - float(expit(self.ratings[home] - self.ratings[away]))
            error = None
            if "xg" in label:
                error = label["xg"][0] - label["xg"][1] - diff
            for a, b, sign in ((home, away, 1), (away, home, -1)):
                self.ratings[a] += sign * step * rating_delta
                self.odds[a] += sign * step * delta
                self.pairs[a][b].append(sign * delta)
                pts = 1 if not diff else 3 * int(diff * sign > 0)
                self.recent[a].append(Game(tuple(q[::sign]), pts, sign * (diff - line),
                                           None if error is None else sign * error))

    def features(self, row):
        home, away = row["home"], row["away"]
        values, reasons = {}, {}
        info = row.get("lineup")
        if info:
            values["lineup"] = info["delta"]
        else:
            reasons["lineup"] = "lineup_unavailable" if "lineup" in row else "no_lineup"
        h = self.recent.get(home, [])[-self.window:]
        a = self.recent.get(away, [])[-self.window:]
        if h and a:
            values["rating"] = self.ratings[home] - self.ratings[away]
            values["odds_rating"] = self.odds[home] - self.odds[away]
            hx, ax = self.pairs[home], self.pairs[away]
            peers = sorted(hx.keys() & ax.keys())
            signals = list(hx.get(away, []))
            for team in peers:
                signals.append(math.fsum(hx[team]) / len(hx[team]) - math.fsum(ax[team]) / len(ax[team]))
            if signals:
                values["style"] = math.fsum(signals) / (len(signals) + self.window)
            else:
                reasons["style"] = "no_opponents"
        if len(h) == len(a) == self.window:
            values["points_rank"] = rank(h) - rank(a)
            values["points"] = gap(h, a, "points")
            values["cover"] = gap(h, a, "cover")
            if all(g.xg_error is not None for g in h + a):
                values["xg"] = gap(h, a, "xg_error")
            else:
                reasons["xg"] = "missing_xg"
        return values, reasons, [len(h), len(a)]


def total_model(row, base, pin, pressure):
    quote = row["quote"]
    if "total" not in quote:
        return missing("no_total")
    if quote.get("total_water") != "actual" or line_problem(quote["total"], total=True):
        return missing("invalid_total")
    line, over, under = quote["total"]
    # Fair share among winning and losing half stakes, conditional on not pushing.
    target = (1 + under) / (2 + over + under)
    home, away = base["detail"]["rates"]
    share = home / (home + away)
    q = base["outcome"]
    grid = np.arange(len(goals(1.)))
    diff = grid[:, None] - grid
    states = np.clip(4 * (grid[:, None] + grid) - line, -2, 2)
    groups = []
    # Root of E[win] - target * E[settled stake] is unchanged by push probability.
    excess = np.maximum(states, 0) - target * np.abs(states)
    for mass, mask in zip(q, (diff > 0, diff == 0, diff < 0), strict=True):
        groups.append((mass, mask, excess[mask]))

    def deviation(rate):
        joint = np.outer(goals(rate * share), goals(rate * (1. - share)))
        residual = 0.
        for mass, mask, weights in groups:
            group = joint[mask]
            residual += mass * (group @ weights) / group.sum()
        return residual

    try:
        rate = brentq(deviation, .001, 30., xtol=1e-11)
    except ValueError:
        return missing("incompatible_total")
    dist = reweight(margins(rate * share, rate * (1. - share)), q)
    return forecast(dist, pin, pressure, total_rate=rate, share=target)


class Context:
    """Regress only on factors actually frozen on the old match day, even after corrections."""

    def __init__(self, records, params, config):
        fields(config, ("window", "rating_step"))
        window = config["window"]
        require(type(window) is int and 1 <= window <= 100, "invalid team window")
        self.teams = Teams(records, window, number(config["rating_step"], 1e-8, 10))
        self.fits = {}
        for name in FACTORS:
            training = []
            for row, q, label in records:
                detail = row["models"].get(name, {}).get("detail", {})
                if "factor" in detail:
                    training.append((detail["factor"], q, index(label)))
            n = len(training)
            if n < params["minimum"]:
                self.fits[name] = n, None, "insufficient_history"
                continue
            x, q, y = zip(*training)
            design = np.array(x)[:, None, None] * np.array([1., 0., -1.])[None, :, None]
            gain = ridge_logits(np.log(q), design, list(y), params["ridge"])
            self.fits[name] = n, None if gain is None else float(gain[0]), "fit_failed"

    def predict(self, row, base, pin, pressure):
        values, reasons, counts = self.teams.features(row)
        output = {"total": total_model(row, base, pin, pressure)}
        for name, (n, gain, reason) in self.fits.items():
            detail = {"n": n, "recent": counts}
            if name not in values:
                output[name] = missing(reasons.get(name, "insufficient_team_history"), **detail)
                continue
            value = values[name]
            detail["factor"] = value
            if gain is None:
                output[name] = missing(reason, **detail)
                continue
            logits = np.log(base["outcome"]) + gain * np.array([value, 0., -value])
            output[name] = from_logits(logits, pin, pressure, gain=gain, **detail)
        return output
