"""Read-only evaluation. Every difference retains its own common denominator."""
from __future__ import annotations

from calendar import monthrange
from collections import Counter, defaultdict
from datetime import date
from math import fsum, log

import numpy as np

from .schema import BOOKS

ANCHORS = {"residual": "calibrated", "timing": "calibrated",
           "selective": "blend", "confidence": "blend"}
KINDS = ("same", "added", "removed", "opposite", "neither")


def average(xs):
    items = list(xs)
    if not items or any(x is None for x in items):
        return None
    return fsum(items) / len(items)


def delta(a, b):
    return None if a is None or b is None else a - b


def line(row):
    return row["quote"]["lines"]["pinnacle"][0]


def bucket(row):
    h = abs(line(row))
    return "shallow" if h <= 2 else "medium" if h <= 5 else "deep"


def groups(rows, key):
    bins = defaultdict(list)
    for r in rows:
        bins[key(r)].append(r)
    return dict(sorted(bins.items()))


def month(row):
    return row["day"][:7]


def metrics(rows, name):
    # rows has already been intersected with the actual comparison population
    scores = [r["scores"][name] for r in rows]
    choices = sum(r["models"][name]["direction"] != 0 for r in rows)
    values = {k: average(s[k] for s in scores) for k in ("nll", "brier", "rps")}
    values.update(n=len(rows), infinite=sum(s["nll"] is None for s in scores),
                  selected=choices, abstained=len(rows) - choices)
    dates = groups(rows, lambda r: r["day"])
    for field, key in (("net", "drawdown"), ("stress", "stress_drawdown")):
        balance = peak = loss = 0.
        for daily in dates.values():
            balance += fsum(r["scores"][name][field] for r in daily)
            peak = max(peak, balance)
            loss = max(loss, peak - balance)
        values[field] = round(balance, 10)
        values[key] = round(loss, 10)
    values["per_choice"] = values["net"] / choices if choices else None
    return values


def calibration(rows, name):
    # The same giving side and outcome for both forecasts, not the side each one chose.
    bins = defaultdict(list)
    for r in rows:
        h = line(r)
        if not h:
            continue
        q = r["models"][name]["outcome"][0 if h > 0 else 2]
        win = int((r["goals"][0] - r["goals"][1]) * h > 0)
        bins[min(int(q * 10), 9)].append((q, win))
    return [{"from": k / 10, "n": len(g), "predicted": average(x for x, _ in g),
             "observed": average(y for _, y in g)} for k, g in sorted(bins.items())]


def model_report(rows, name):
    present = [r for r in rows if name in r["models"]]
    predicted = [r for r in present if "p" in r["models"][name]]
    scored = [r for r in predicted if name in r["scores"]]
    reasons = Counter(r["models"][name]["reason"] for r in present if "p" not in r["models"][name])
    return dict(computed=len(predicted), reasons=dict(reasons), outside=len(rows) - len(present),
                accepted=sum(r["models"][name]["detail"].get("accepted", True) for r in scored),
                gated=sum(r["models"][name]["detail"].get("accepted") is False for r in scored),
                metrics=metrics(scored, name), calibration=calibration(scored, name),
                months={m: metrics(g, name) for m, g in groups(scored, month).items()})


def direction(row, name, anchor):
    a, b = (row["models"][k]["direction"] for k in (name, anchor))
    if not a and not b:
        return "neither"
    if not b:
        return "added"
    if not a:
        return "removed"
    return "same" if a == b else "opposite"


def pair(common, name, anchor):
    a, b = metrics(common, name), metrics(common, anchor)
    d = {k: delta(a[k], b[k]) for k in ("nll", "brier", "rps", "net", "stress")}
    moves = groups(common, lambda r: direction(r, name, anchor))
    decisions = {}
    for kind in KINDS:
        selected = moves.get(kind, [])
        result = {"n": len(selected)}
        for key in ("net", "stress"):
            for side, model in (("model", name), ("base", anchor)):
                result[side + "_" + key] = round(fsum(r["scores"][model][key] for r in selected), 10)
        decisions[kind] = result
    return dict(n=len(common), model=a, base=b, difference=d, decisions=decisions)


def partition(rows, name, anchor):
    available = [r for r in rows if name in r["scores"]]
    common = [r for r in available if anchor in r["scores"]]
    base_n = sum(anchor in r["scores"] for r in rows)
    return dict(pair(common, name, anchor), only_model=len(available) - len(common), only_base=base_n - len(common))


def decomposition(rows, name, anchor):
    # At 0.75, 1 and 1.25 the five-state observation determines outright favourite victory.
    # At >=1.5 a one-goal win can share a settlement state with a draw. Do not decompose.
    rows = [r for r in rows if bucket(r) == "medium"]
    values = []
    for key in (name, anchor):
        losses = []
        for r in rows:
            h = line(r)
            q = r["models"][key]["outcome"][0 if h > 0 else 2]
            p = q if (r["goals"][0] - r["goals"][1]) * h > 0 else 1 - q
            losses.append(-log(p) if p > 0 else None)
        values.append(average(losses))
    win = delta(*values)
    total = delta(*(average(r["scores"][k]["nll"] for r in rows) for k in (name, anchor)))
    return dict(n=len(rows), outright=win, conditional=delta(total, win), total=total)


def compare(rows, name, anchor):
    common = [r for r in rows if name in r["scores"] and anchor in r["scores"]]
    months = groups(rows, month)
    return dict(partition(rows, name, anchor), anchor=anchor,
                months={m: partition(g, name, anchor) for m, g in months.items()},
                buckets={b: pair(g, name, anchor) for b, g in groups(common, bucket).items()},
                lines={str(h): pair(g, name, anchor)
                       for h, g in groups(common, lambda r: abs(line(r))).items()},
                decomposition=decomposition(common, name, anchor))


def swaps(rows):
    names = ["swap_" + b for b in BOOKS]
    rows = [r for r in rows if all(k in r["scores"] for k in ["market", *names])]
    def describe(part):
        diff = [delta(average(r["scores"][k]["nll"] for k in names), r["scores"]["market"]["nll"])
                for r in part]
        return dict(n=len(part), nll=average(diff), infinite=diff.count(None))
    return dict(describe(rows), months={k: describe(g) for k, g in groups(rows, month).items()})


def risk(rows):
    scored = [r for r in rows if "blend" in r["scores"]]
    chosen = {"selective": [], "confidence": []}
    matched = {k: [] for k in chosen}
    for day in groups(scored, lambda r: r["day"]).values():
        count = 0
        for key in chosen:
            accepted = [r for r in day if r["models"][key]["detail"]["accepted"]]
            chosen[key].extend(accepted)
            if key == "selective":
                count = len(accepted)
        # Equal numbers every day; tie breaking never inspects outcomes. Descriptive only.
        for key, field, sign in (("selective", "spread", 1), ("confidence", "confidence", -1)):
            ordered = sorted(day, key=lambda r: (sign * r["models"]["blend"]["detail"][field], r["key"]))
            matched[key].extend(ordered[:count])
    return dict(n=len(scored), accepted={k: metrics(v, "blend") for k, v in chosen.items()},
                matched={k: metrics(v, "blend") for k, v in matched.items()})


def bootstrap(groups_of_differences):
    """Resample clusters jointly for both forecasts, weighting matches equally."""
    stats = np.array([(len(xs), fsum(xs)) for xs in groups_of_differences if xs], dtype=float)
    rng = np.random.default_rng(73129)
    values = []
    for _ in range(64):
        ids = rng.integers(0, len(stats), size=(64, len(stats)))
        total = stats[ids].sum(axis=1)
        values.extend(total[:, 1] / total[:, 0])
    return np.quantile(values, [.025, .975]).tolist()


def uncertainty(days, rows, as_of):
    calendar = sorted({event["day"] for event in days})
    out = dict(eligible=False, calendar=len(calendar), complete_months=[], leave_month_out={},
               day_interval=None, block_interval=None, repeats=0, gaps=0, blocks=0,
               missing_blocks=0, days_with_pairs=0, n=0, block_n=0, tail_days=0)
    if not calendar:
        return dict(out, reason="empty")
    start, end = (date.fromisoformat(calendar[i]) for i in (0, -1))
    length = (end - start).days + 1
    out["gaps"] = length - len(calendar)
    released = [d for d in calendar if d < as_of.date().isoformat()]
    completed = Counter(d[:7] for d in released)
    for m, count in sorted(completed.items()):
        if count == monthrange(int(m[:4]), int(m[5:]))[1]:
            out["complete_months"].append(m)
    daily = defaultdict(list)
    for row in rows:
        scores = row["scores"]
        if "residual" in scores and "calibrated" in scores:
            daily[row["day"]].append(delta(scores["residual"]["nll"], scores["calibrated"]["nll"]))
    out["n"] = sum(map(len, daily.values()))
    out["days_with_pairs"] = len(daily)
    for m in out["complete_months"]:
        out["leave_month_out"][m] = average(v for d, values in daily.items() if d[:7] != m for v in values)
    windows = groups(released, lambda d: (date.fromisoformat(d) - start).days // 28)
    blocks = [[v for d in dates for v in daily.get(d, [])] for dates in windows.values() if len(dates) == 28]
    out["blocks"] = sum(bool(g) for g in blocks)
    out["block_n"] = sum(map(len, blocks))
    out["missing_blocks"] = length // 28 - len(blocks)
    out["tail_days"] = length % 28
    if any(None in g for g in daily.values()):
        return dict(out, reason="infinite_loss")
    if out["gaps"] or len(calendar) != len(released):
        return dict(out, reason="incomplete_calendar")
    if out["blocks"] < 6:
        return dict(out, reason="few_blocks")
    return dict(out, day_interval=bootstrap(daily.values()), block_interval=bootstrap(blocks),
                repeats=4096, reason="review_required")


def evaluate(days, rows, as_of):
    excluded = [x for d in days for x in d["excluded"]]
    names = sorted({k for r in rows for k in r["models"]})
    summary = dict(candidates=len(rows) + len(excluded), excluded=len(excluded),
                   exclusions=dict(Counter(x["reason"] for x in excluded)),
                   paired=sum(r["paired"] for r in rows), statuses=dict(Counter(r["status"] for r in rows)),
                   paired_statuses=dict(Counter(r["status"] for r in rows if r["paired"])),
                   missing=dict(Counter(k for r in rows for k in r["missing"])),
                   problems=dict(Counter(k for r in rows for k in r["reasons"])))
    return dict(summary=summary, models={k: model_report(rows, k) for k in names},
                comparisons={k: compare(rows, k, ANCHORS.get(k, "market")) for k in names if k != "market"},
                replacements=swaps(rows), risk=risk(rows), uncertainty=uncertainty(days, rows, as_of))
