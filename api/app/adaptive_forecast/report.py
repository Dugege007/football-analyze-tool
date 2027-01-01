"""Reproducible local report. Model decisions precede the scoring join."""
from __future__ import annotations

import hashlib
import math
from collections import Counter, defaultdict
from itertools import groupby
from pathlib import Path

from app.forecast_lab.probability import state
from app.forecast_lab.schema import digest, fields, identity, require, timestamp

from .evidence import assemble
from .feedback import versions, visible
from .models import Daily, validate_policy


def program_id():
    root = Path(__file__).parent
    files = [*root.glob("*.py"), root.parents[1] / "scripts/forecast_adaptive.py"]
    files.extend(root.parent / "forecast_lab" / f for f in ("schema.py", "probability.py"))
    return digest({p.relative_to(root.parents[1]).as_posix():
                   hashlib.sha256(p.read_text("utf-8").encode()).hexdigest() for p in files})


def loss(p, y):
    return dict(nll=-math.log(p[y]) if p[y] else None,
                brier=math.fsum((v - int(i == y))**2 for i, v in enumerate(p)))


def scored(game, labels, forecast):
    label, kind = visible(labels)
    result = dict(kind=kind, goals=None, versions=[v.receipt() for v in labels])
    losses = {}
    if label and label.goals is not None:
        result["goals"] = list(label.goals)
        for space in ("three", "five"):
            if forecast[space]:
                y = label.target if space == "three" else state(
                    label.goals[0] - label.goals[1], forecast["evidence"]["line"]) + 2
                losses[space] = {name: loss(q, y) for name, q in forecast[space].items()}
    return dict(key=game.key, day=game.day, fixture=game.fixture, group=game.group, league=game.league,
                kickoff=game.kickoff.isoformat(), cutoff=game.cutoff.isoformat(),
                home=game.home, away=game.away, names=list(game.names),
                result=result, loss=losses, **forecast)


def metric(items):
    n = len(items)
    infinite = sum(x["nll"] is None for x in items)
    return dict(n=n, infinite=infinite,
                nll=math.fsum(x["nll"] for x in items)/n if n and not infinite else None,
                brier=math.fsum(x["brier"] for x in items)/n if n else None)


def paired(left, right):
    same = sorted(left.keys() & right.keys())
    a, b = metric([left[k] for k in same]), metric([right[k] for k in same])
    return dict(common=len(same), new=len(left)-len(same), lost=len(right)-len(same),
                nll=a["nll"]-b["nll"] if same and not a["infinite"] and not b["infinite"] else None,
                brier=a["brier"]-b["brier"] if same else None)


def evaluate(rows):
    # Coverage includes unresolved games, while errors pair only independently scoreable rows.
    out = dict(n=len(rows), routes=dict(Counter(r["route"] for r in rows)),
               labels=dict(Counter(r["result"]["kind"] for r in rows)),
               scored=sum(bool(r["loss"]) for r in rows),
               late=sum(any(q["late"] for q in r["evidence"]["sources"] + r["evidence"]["target"])
                        for r in rows))
    for space in ("three", "five"):
        covered = Counter(k for r in rows for k in r[space])
        scores = defaultdict(dict)
        for r in rows:
            for k, item in r["loss"].get(space, {}).items():
                scores[k][r["key"]] = item
        out[space] = {k: dict(metric(list(scores[k].values())), coverage=n,
                              vs_market=paired(scores[k], scores["market"]),
                              vs_global=paired(scores[k], scores["global"]))
                      for k, n in sorted(covered.items())}
    return out


def grid_evaluation(rows, weights):
    groups = defaultdict(lambda: defaultdict(dict))
    for r in rows:
        goals = r["result"]["goals"]
        if goals is None:
            continue
        y = 0 if goals[0] > goals[1] else 2 if goals[0] < goals[1] else 1
        for name, variants in r["variants"].items():
            for i, p in enumerate(variants):
                groups[name][i][r["key"]] = loss(p, y)
            groups[name]["learned"][r["key"]] = r["loss"]["three"][name]
    return {k: [dict(weight=w, vs_zero=paired(g[i], g[0]), **metric(list(g[i].values())))
                for i, w in [*enumerate(weights), ("learned", "learned")]]
            for k, g in groups.items()}


def evaluate_report(rows, policy):
    overall = evaluate(rows)
    groups = defaultdict(list)
    for r in rows:
        for axis, val in (("label", r["result"]["kind"]), ("route", r["route"]),
                          ("month", r["day"][:7]), ("confidence", r["confidence"])):
            groups[axis, val].append(r)
    breakdown = defaultdict(dict)
    for (axis, val), subset in sorted(groups.items()):
        breakdown[axis][val] = evaluate(subset)
    verified = groups["label", "verified"]
    return dict(overall=overall, breakdown=dict(breakdown),
                verified_grid=grid_evaluation(verified, policy["weights"]))


def attach_display(rows, display):
    """Optional retrospective names never enter matching, training or evaluation."""
    require(isinstance(display, list), "display list required")
    lookup = {r["key"]: r for r in rows}
    for item in display:
        fields(item, ("key", "fixture", "kickoff", "home", "away", "league"))
        r = lookup.get(item["key"])
        require(r and "display" not in r and r["fixture"] == item["fixture"]
                and timestamp(item["kickoff"]) == timestamp(r["kickoff"]), "display identity mismatch")
        r["display"] = {k: identity(item[k]) for k in ("home", "away", "league")}


def study(data, policy=None, supplements=(), grace=0, omissions=(), display=None):
    fields(data, ("mode", "rows"), ("schema", "params", "supplements"))
    mode = data["mode"]
    require(mode in ("demo", "history"), "offline mode required")
    if "schema" in data:
        require(data["schema"] == "adaptive-input/1", "unsupported input")
        if policy is None:
            policy = data.get("params")
    else:
        require(mode == "history" and "supplements" not in data, "expected legacy history")
    validate_policy(policy)
    extras = [*data.get("supplements", []), *supplements]
    games, rejected = assemble(data["rows"], extras, grace)
    records, days = [], []
    for day, fixtures in groupby(games, key=lambda g: g.day):
        daily = Daily(day, records, policy)
        days.append(daily.summary())
        for game in fixtures:
            prediction = daily.predict(game)
            records.append((game, versions(game), prediction))
    rows = [scored(*record) for record in records]
    evaluation = evaluate_report(rows, policy)
    if display is not None:
        attach_display(rows, display)
    manifest = dict(schedule=digest(data["rows"]), supplements=[digest(x) for x in extras],
                    policy=digest(policy), grace=grace, mode=mode, program=program_id(),
                    omissions=digest(omissions), display=digest(display))
    return dict(schema="forecast-adaptive/1", mode=mode, eligible=False,
                source=digest(manifest), manifest=manifest, policy=policy, grace=grace,
                rejected=rejected, omissions=list(omissions), days=days, rows=rows,
                evaluation=evaluation)
