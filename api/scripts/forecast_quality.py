"""Offline sensitivity study. Never appends to a journal or updates a production model."""
from __future__ import annotations

import argparse
import math
import sys
from collections import defaultdict
from datetime import timedelta
from pathlib import Path

import numpy as np
from scipy.optimize import brentq, minimize
from scipy.special import expit, logsumexp, softmax

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.forecast_lab.market import features
from app.forecast_lab.probability import DIFF, consensus, five, invert, state
from app.forecast_lab.schema import (BOOKS, digest, encode, fields, identity, midnight, number,
                                     parse, proof, require, timestamp)

IDENTITY = ("key", "fixture", "home", "away", "kickoff")
CATEGORIES = ("verified", "single", "review")


def result(row, item):
    """review = usable for retrospective scoring only, even if a receipt exists."""
    if item is None:
        return None
    fields(item, (*IDENTITY, "kind", "goals", "source", "digest", "received"), ("cleared",))
    require(all(row[k] == item[k] for k in IDENTITY), "result identity mismatch")
    kind = item["kind"]
    require(kind in CATEGORIES, "unusable result kind")
    goals = item["goals"]
    require(isinstance(goals, list) and len(goals) == 2
            and all(type(x) is int and 0 <= x <= 99 for x in goals), "invalid score")
    seen = proof(item)
    start = timestamp(row["kickoff"])
    require(seen > start, "results require post-match reception")
    ready = max(seen, start + timedelta(hours=4))
    cleared = None
    if kind == "verified":
        cleared = timestamp(item["cleared"])
        require(cleared >= seen, "reversed result clocks")
        cleared = max(ready, cleared)
    else:
        require("cleared" not in item, "invalid clearance")
    # A final corrected score cannot stand in for a missing first version.
    return dict(ready=ready if kind == "single" else None, cleared=cleared, kind=kind, goals=goals)


def observation(row):
    fields(row, (*IDENTITY, "day", "group", "quote", "result"))
    for k in ("key", "fixture", "group"):
        identity(row[k])
    for k in ("home", "away"):
        if row[k] is not None:
            identity(row[k])
    require(row["home"] is None or row["home"] != row["away"], "same team")
    start = midnight(row["day"])
    ko = timestamp(row["kickoff"])
    require(start < ko < start + timedelta(days=2), "kickoff outside match day")
    record = dict(key=row["key"], day=row["day"], home=row["home"], away=row["away"],
                  group=row["group"], result=result(row, row["result"]), q=None, line=None)
    quote = row["quote"]
    if quote is not None:
        fields(quote, ("fixture", "received", "source", "digest", "odds", "line"))
        seen = proof(quote)
        require(quote["fixture"] == row["fixture"] and seen < ko, "invalid quote identity or time")
        record["minutes_before"] = (ko - seen).total_seconds() / 60
        odds = quote["odds"]
        require(isinstance(odds, dict) and odds and odds.keys() <= set(BOOKS), "invalid market sources")
        record["books"] = len(odds)
        q = consensus(odds, [k for k in BOOKS if k in odds])
        record["q"] = q
        if quote["line"] is not None:
            h = quote["line"]
            require(type(h) is int and abs(h) <= 36, "invalid quarter line")
            record["line"] = h
    return record


def strength(item, at, weak):
    if item is None:
        return 0
    if item["cleared"] is not None and item["cleared"] < at:
        return 1
    return weak if item["ready"] is not None and item["ready"] < at else 0


def target(goals):
    a, b = goals
    return 0 if a > b else 1 if a == b else 2


def priors(history, params):
    total = np.full(3, params["global_prior"] / 3.)
    teams = defaultdict(lambda: np.zeros(3))
    for r, w in history:
        i = target(r["result"]["goals"])
        total[i] += w
        for role in ("home", "away"):
            if r[role] is not None:
                teams[role, r[role]][i] += w
    base = total / total.sum()

    def predict(row):
        views = []
        for role in ("home", "away"):
            hist = teams.get((role, row[role]))
            if hist is None:
                views.append(base)
            else:
                k = params["team_prior"]
                views.append((hist + k * base) / (hist.sum() + k))
        return {"global": base.tolist(), "teams": np.mean(views, axis=0).tolist()}
    return predict


def conditional(dist, sign):
    idx = np.flatnonzero(DIFF * sign > 0)[::sign]
    mass = np.asarray(dist)[idx]
    return idx, mass, math.log(math.fsum(mass[1:])) - math.log(mass[0])


def fit(history, params):
    records = [(r, w) for r, w in history if r["q"] is not None]
    mass = math.fsum(w for _, w in records)
    if mass < params["minimum"]:
        return mass, None, None
    penalty = params["ridge"]
    weights = np.array([w for _, w in records])
    offsets = np.log([r["q"] for r, _ in records])
    x = np.stack([features(r["q"]) for r, _ in records])
    y = np.array([target(r["result"]["goals"]) for r, _ in records])
    obs = np.eye(3)[y]

    def objective(beta):
        logits = offsets + x @ beta
        errors = logsumexp(logits, axis=1) - logits[np.arange(len(y)), y]
        residual = weights[:, None] * (softmax(logits, axis=1) - obs)
        grad = np.einsum("ij,ijk->k", residual, x)
        return float(weights @ errors + penalty * (beta @ beta) / 2), grad + penalty * beta

    model = minimize(objective, np.zeros(3), jac=True, method="L-BFGS-B")
    require(model.success and np.isfinite(model.x).all(), "calibration fit failed")
    factors = []
    for r, w in records:
        a, b = r["result"]["goals"]
        if a != b:
            try:
                dist, _ = invert(tuple(r["q"]))
            except ValueError:
                continue  # Still useful for the three-way model above.
            factors.append((conditional(dist, 1 if a > b else -1)[2], int(abs(a - b) >= 2), w))
    shift = None
    if factors:
        z, multi, scale = np.array(factors).T
        limit = mass / penalty + 1
        shift = brentq(lambda b: scale @ (expit(z + b) - multi) + penalty * b, -limit, limit)
    return mass, model.x, shift


def forecasts(row, prior, beta, shift):
    tri = prior(row)
    asian, skipped = {}, {}
    q, h = row["q"], row["line"]
    if q is not None:
        tri["market"] = q
        if beta is not None:
            tri["calibrated"] = softmax(np.log(q) + features(q) @ beta).tolist()
        if h is not None:
            for name in ("market", "calibrated"):
                if name in tri:
                    try:
                        asian[name] = five(invert(tuple(tri[name]))[0], h)
                    except ValueError:
                        skipped[name] = "inversion_failed"
            if shift is not None and "market" in asian:
                dist = np.array(invert(tuple(q))[0])
                for sign in (-1, 1):
                    idx, tail, z = conditional(dist, sign)
                    total = tail.sum()
                    dist[idx[0]] = total * expit(-z - shift)
                    dist[idx[1:]] *= total * expit(z + shift) / tail[1:].sum()
                asian["tilt"] = five(dist, h)
    return dict(three=tri, five=asian), skipped


def assess(row, forecasts_and_skips):
    predicted, skipped = forecasts_and_skips
    label = row["result"]
    item = dict(key=row["key"], day=row["day"], group=row["group"], probabilities=predicted,
                kind=label["kind"] if label else None, loss={}, skipped=skipped,
                books=row.get("books", 0), minutes_before=row.get("minutes_before"))
    if label:
        a, b = label["goals"]
        for space, models in predicted.items():
            if not models:
                continue
            index = target([a, b]) if space == "three" else state(a - b, row["line"]) + 2
            item["loss"][space] = {k: -math.log(v[index]) if v[index] > 0 else None
                                   for k, v in models.items()}
    return item


def summary(rows):
    data = defaultdict(list)
    for r in rows:
        for space, models in r["loss"].items():
            for name, loss in models.items():
                data[space + "/" + name].append(loss)
    return {k: dict(n=len(v), infinite=v.count(None), nll=None if None in v else math.fsum(v) / len(v))
            for k, v in data.items()}


def experiment(days, params, weight):
    history, rows, training = [], [], []
    for day in sorted(days):
        at = midnight(day)
        prior = [(r, strength(r["result"], at, weight)) for r in history]
        prior = [(r, w) for r, w in prior if w > 0]
        global_model = priors(prior, params)
        mass, beta, shift = fit(prior, params)
        training.append(dict(day=day, used=len(prior), mass=math.fsum(w for _, w in prior), market_mass=mass))
        for row in days[day]:
            rows.append(assess(row, forecasts(row, global_model, beta, shift)))
        history.extend(days[day])
    return dict(weight=weight, training=training, rows=rows, summary=summary(rows),
                by_kind={k: summary(r for r in rows if r["kind"] == k) for k in CATEGORIES})


def compare(rows, baseline):
    """Always compare identical fixtures. An earlier warm-up is counted separately."""
    groups = defaultdict(list)
    for r, b in zip(rows, baseline, strict=True):
        require(r["key"] == b["key"], "unmatched sensitivity rows")
        for space in r["loss"].keys() | b["loss"].keys():
            left, right = r["loss"].get(space, {}), b["loss"].get(space, {})
            for name in left.keys() | right.keys():
                for cohort in ("all", r["kind"]):
                    groups[cohort, space + "/" + name].append((name in left, name in right,
                                                               left.get(name), right.get(name)))
    result = defaultdict(dict)
    for (kind, model), values in groups.items():
        common = [(a, b) for l, r, a, b in values if l and r]
        diff = None
        if common and all(a is not None and b is not None for a, b in common):
            diff = math.fsum(a - b for a, b in common) / len(common)
        result[kind][model] = dict(common=len(common), delta=diff,
                                   new=sum(l and not r for l, r, _, _ in values),
                                   lost=sum(r and not l for l, r, _, _ in values))
    return dict(result)


def study(data):
    fields(data, ("mode", "params", "rows"))
    require(data["mode"] == "history", "historical research only")
    params = data["params"]
    fields(params, ("weights", "minimum", "ridge", "global_prior", "team_prior"))
    for key in ("minimum", "ridge", "global_prior", "team_prior"):
        number(params[key], 1e-8, 1e8)
    weights = params["weights"]
    require(isinstance(weights, list) and weights, "weights needed")
    for w in weights:
        number(w, 0., 1.)
    require(len(set(weights)) == len(weights) and 0 in weights, "include a single zero reference")
    records = data["rows"]
    require(isinstance(records, list) and records, "historical rows needed")
    days = defaultdict(list)
    for row in records:
        days[row["day"]].append(observation(row))
    for k in ("key", "fixture"):
        require(len({row[k] for row in records}) == len(records), "duplicate fixture or key")
    for items in days.values():
        items.sort(key=lambda x: x["key"])
    runs = [experiment(days, params, w) for w in sorted(weights)]
    for run in runs:
        run["vs_zero"] = compare(run["rows"], runs[0]["rows"])
    return dict(schema="forecast-quality/1", mode="history", eligible=False, source=digest(data), runs=runs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    require(not args.out.exists(), "output already exists")
    report = study(parse(args.input.read_text(encoding="utf-8-sig")))
    content = encode(report)
    with args.out.open("x", encoding="utf-8") as output:
        output.write(content + "\n")
    print(encode(dict(inputs=len(report["runs"][0]["rows"]), runs=len(report["runs"]), eligible=False)))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, OverflowError) as exc:
        sys.exit(f"forecast-quality: {exc}")
