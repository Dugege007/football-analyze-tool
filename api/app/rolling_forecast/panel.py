"""Replay timestamped forecasts. Candidates must supply their original probabilities."""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from itertools import groupby
import math

from app.forecast_lab.schema import fields, identity, midnight, number, require, timestamp
from .pool import RollingPool, validate_vectors


MIXES = ("fixed", "overall", "league")
RESERVED = {"__proto__", "constructor", "prototype"}


def window(r, *, issued_day=False):
    day = midnight(r["day"])
    kickoff = timestamp(r["kickoff"])
    made = timestamp(r["produced"])
    require(day < kickoff < day + timedelta(days=2), "kickoff outside day")
    cutoff = min(day + timedelta(hours=22), kickoff - timedelta(hours=1))
    if issued_day:
        require(made < cutoff, "forecast must be before cutoff")
    else:
        require(day <= made < cutoff, "forecast must be on its business day before cutoff")
    return day, kickoff, made, cutoff


def _row(r, cfg, *, issued_day=False):
    fields(r, ("key", "day", "league", "kickoff", "produced", "models"), ("result", "display"))
    _, kickoff, made, _ = window(r, issued_day=issued_day)
    validate_vectors(r["models"], cfg)
    require(identity(r["league"]) not in RESERVED, "reserved group name")
    record = dict(key=identity(r["key"]), day=r["day"], league=r["league"],
                  produced=made.isoformat(), kickoff=kickoff.isoformat(), models=r["models"])
    if "display" in r:
        fields(r["display"], ("home", "away", "league"))
        record["display"] = {k: identity(v) for k, v in r["display"].items()}
    result = r.get("result")
    if result is not None:
        fields(result, ("actual", "received", "strength"), ("cleared",))
        outcome = result["actual"]
        require(type(outcome) is int and outcome in (0, 1, 2), "invalid outcome")
        received = timestamp(result["received"])
        cleared = timestamp(result["cleared"]) if "cleared" in result else received
        require(kickoff < received <= cleared, "result clocks out of order")
        ready = max(cleared, kickoff + timedelta(hours=4))
        record["feedback"] = dict(actual=outcome, strength=number(result["strength"], 0, 1),
                                  ready=ready.isoformat(), received=received.isoformat(),
                                  cleared=cleared.isoformat())
    return record


def _summary(records):
    # Every mix and the reference exist for every prediction. Score all graded rows equally.
    scored = [r for r in records if "scores" in r]
    n = len(scored)
    values = {}
    if n:
        for variant in ("reference", *MIXES):
            values[variant] = {
                key: math.fsum(r["scores"][variant][key] for r in scored) / n
                for key in ("nll", "brier")
            }
        for v in values.values():
            v["delta_nll"] = v["nll"] - values["reference"]["nll"]
    # Sparse experts need their own paired denominator. An expert absent on
    # difficult days cannot inherit the full-sample reference as its comparison.
    coverage = defaultdict(int)
    pairs = defaultdict(list)
    for row in records:
        for name in row["models"]:
            coverage[name] += 1
            if "scores" in row:
                pairs[name].append((row["model_scores"][name], row["scores"]["reference"]))
    candidates = {}
    for name, appearances in coverage.items():
        matched = pairs[name]
        stats = dict(n=appearances, scored=len(matched))
        if matched:
            for key in ("nll", "brier"):
                stats[key] = math.fsum(a[key] for a, _ in matched) / len(matched)
                base = math.fsum(b[key] for _, b in matched) / len(matched)
                stats["reference_" + key] = base
                stats["delta_" + key] = stats[key] - base
        candidates[name] = stats
    return dict(n=len(records), scored=n, metrics=values, candidates=candidates)


def _loss(p, actual):
    return dict(nll=-math.log(p[actual]),
                brier=math.fsum((x - int(i == actual)) ** 2 for i, x in enumerate(p)))


def replay(data, at, *, issued_day=False):
    """Learn at Beijing midnight on the business day, or on the actual issue day."""
    require(type(issued_day) is bool, "issued_day must be a boolean")
    fields(data, ("schema", "policy", "rows"))
    require(data["schema"] == "forecast-panel/1", "expected forecast-panel/1")
    limit = timestamp(at)
    cfg = data["policy"]
    pool = RollingPool(cfg)
    require(not (RESERVED & cfg["priors"].keys()), "reserved model name")
    require(isinstance(data["rows"], list) and 0 < len(data["rows"]) <= 100000,
            "expected 1..100000 games")
    rows = []
    for item in data["rows"]:
        r = _row(item, cfg, issued_day=issued_day)
        if timestamp(r["produced"]) > limit:
            continue
        if "feedback" in r and timestamp(r["feedback"]["ready"]) > limit:
            del r["feedback"]
        rows.append(r)
    rows.sort(key=lambda r: (r["day"], r["key"]))
    require(rows and len({r["key"] for r in rows}) == len(rows), "empty or duplicate visible key")
    pending = sorted((timestamp(r["feedback"]["ready"]), r["key"], r)
                     for r in rows if "feedback" in r)

    # produced was normalized to Beijing time in _row. Forecasts may be made
    # out of fixture order, but the report and its denominators stay in fixture order.
    def training_day(row):
        return row["produced"][:10] if issued_day else row["day"]

    processing = sorted(rows, key=training_day) if issued_day else rows
    used = 0
    for label, group in groupby(processing, key=training_day):
        start = midnight(label)
        day = start.toordinal()
        while used < len(pending) and pending[used][0] < start:
            _, _, prior = pending[used]
            f = prior["feedback"]
            pool.observe(day, midnight(prior["day"]).toordinal(), prior["league"],
                         prior["models"], f["actual"], f["strength"])
            used += 1
        for row in group:
            row["prediction"] = pool.predict(day, row["league"], row["models"])
            if "feedback" in row:
                y = row["feedback"]["actual"]
                scores = {k: _loss(row["prediction"][k]["p"], y) for k in MIXES}
                row["model_scores"] = {name: _loss(p, y) for name, p in row["models"].items()}
                scores["reference"] = row["model_scores"][cfg["reference"]]
                row["scores"] = scores
    by_month, by_league = defaultdict(list), defaultdict(list)
    for row in rows:
        by_month[row["day"][:7]].append(row)
        by_league[row["league"]].append(row)
    report = dict(schema="forecast-rolling/1", at=limit.isoformat(), eligible=False, policy=cfg,
                  overall=_summary(rows), months={k: _summary(v) for k, v in by_month.items()},
                  leagues={k: _summary(v) for k, v in by_league.items()}, rows=rows)
    if issued_day:
        report["learning_clock"] = "issued-day"
    return report


def example(*, issued_day=False):
    """Fictional numbers to demonstrate delayed feedback, missing models and pending matches."""
    rows = []
    for i in range(1, 7):
        d = f"2024-03-0{i}"
        models = dict(base=[.4, .3, .3], alternate=[.48, .28, .24])
        if i == 5:
            del models["alternate"]
        row = dict(key=f"example-{i}", league="A" if i % 2 else "B", day=d,
                   kickoff=d + "T19:00:00+08:00", produced=d + "T12:00:00+08:00", models=models)
        if i < 6:
            row["result"] = dict(actual=(i + 2) % 3, strength=.5 if i == 3 else 1,
                                 received=d + "T21:00:00+08:00")
        rows.append(row)
    if issued_day:
        for row in rows[:2]:
            row["produced"] = "2024-02-29T21:00:00+08:00"
    rows[0]["result"]["cleared"] = "2024-03-03T00:00:00+08:00"
    policy = dict(reference="base", priors=dict(base=1, alternate=1),
                  half_life=21, shrink=5, rate=6)
    return dict(schema="forecast-panel/1", policy=policy, rows=rows)
