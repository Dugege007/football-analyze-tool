"""Audit complete calendar weeks using only pre-match files and score-free receipts."""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.forecast_lab.schema import (BJ, BOOKS, digest, encode, fields, midnight, parse,
                                     project, proof, require, timestamp)


def read(path):
    require(path.is_file() and not path.is_symlink(), "expected a regular input file")
    return parse(path.read_text(encoding="utf-8-sig"))


def received(items, rows, as_of):
    """These are receipt attestations. Do not import scores or consult other directories."""
    require(isinstance(items, list), "receipts array required")
    by_key = {row["key"]: row for row in rows}
    states = {}
    for item in items:
        fields(item, ("key", "fixture", "home", "away", "revision", "kickoff", "status", "source",
                      "digest", "received", "cleared"))
        key = item["key"]
        require(key in by_key and key not in states, "unknown or repeated receipt")
        row = by_key[key]
        ko = timestamp(row["kickoff"])
        require(timestamp(item["kickoff"]) == ko and all(
            type(item[k]) is type(row[k]) and item[k] == row[k]
            for k in ("fixture", "home", "away", "revision")), "receipt mismatch")
        seen, cleared = proof(item), timestamp(item["cleared"])
        require(seen <= cleared, "reversed receipt clock")
        state = item["status"]
        require(state in {"confirmed", "refund", "pending", "cancelled", "disputed"}, "unknown status")
        if state == "confirmed":
            require(seen > ko, "confirmed before kickoff")
            cleared = max(cleared, ko + timedelta(hours=4))
        states[key] = state if cleared < as_of else "unavailable"
    return states


def coverage(stats):
    def ratio(a, b):
        return stats[a] / stats[b] if stats[b] else None
    return dict(five=ratio("listed_five", "candidates"), paired=ratio("listed_pair", "candidates"),
                confirmed=ratio("confirmed_pair", "candidates"),
                retention=ratio("confirmed_pair", "listed_pair"))


def empty_counts():
    return Counter({k: 0 for k in ("days", "empty_days", "candidates", "excluded", "five", "paired",
                                   "missing_listing", "listed_five", "listed_pair", "confirmed_pair",
                                   "unavailable", "unreported")})


def audit(folder, monday, weeks, as_of):
    start = midnight(monday)
    require(start.weekday() == 0 and type(weeks) is int and weeks > 0, "positive weeks from Monday required")
    require(as_of.utcoffset() is not None and start + timedelta(weeks=weeks) <= as_of <= datetime.now(BJ),
            "expected completed weeks and a past review time")
    require((folder / "slates").is_dir(), "missing slates directory")
    for name in ("slates", "receipts"):
        require(not (folder / name).is_symlink(), "input directory cannot be a link")
    seen, fixtures, modes = set(), set(), set()
    summaries, fingerprints = [], []
    total = empty_counts()
    for i in range(weeks):
        first = start + timedelta(weeks=i)
        counts, issues, states = empty_counts(), Counter(), Counter()
        skipped, empty = [], []
        for j in range(7):
            day = (first + timedelta(days=j)).date().isoformat()
            source = folder / "slates" / (day + ".json")
            receipts = folder / "receipts" / source.name
            if not source.exists():
                require(not receipts.exists(), "receipts without a slate")
                skipped.append(day)
                continue
            slate = read(source)
            require(slate["day"] == day, "file date mismatch")
            modes.add(slate["mode"])
            require(len(modes) == 1, "mixed sources")
            rows = project(slate, as_of)
            items = read(receipts) if receipts.exists() else []
            status = received(items, rows, as_of)
            fingerprints.append([day, digest(slate), digest(items) if receipts.exists() else None])
            excluded = slate.get("excluded", [])
            counts.update(days=1, candidates=len(rows) + len(excluded), excluded=len(excluded))
            if not rows and not excluded:
                empty.append(day)
                counts["empty_days"] += 1
            for item in rows + excluded:
                require(item["key"] not in seen, "repeated key")
                seen.add(item["key"])
            for row in rows:
                require(row["fixture"] not in fixtures, "repeated fixture")
                fixtures.add(row["fixture"])
                # Source availability only. This command never asserts an on-time prediction.
                problems = set(row["reasons"]) - {"late_seal"}
                listing = row["listing"] is not None
                if not listing:
                    counts["missing_listing"] += 1
                    problems.add("missing_listing")
                issues.update(sorted(problems))
                issues.update(row["skipped"])
                issues.update("missing_" + book for book in row["missing"])
                if row["pin_problem"]:
                    issues[row["pin_problem"]] += 1
                state = status.get(row["key"], "unreported")
                states[state] += 1
                if state in ("unreported", "unavailable"):
                    counts[state] += 1
                prices = (row["quote"] is not None and not row["pin_problem"]
                          and not set(BOOKS).intersection(row["missing"]))
                paired = prices and not row["missing"]
                counts["five"] += int(prices)
                counts["paired"] += int(paired)
                if not problems and listing and prices:
                    counts["listed_five"] += 1
                    if paired:
                        counts["listed_pair"] += 1
                        counts["confirmed_pair"] += int(state == "confirmed")
        total.update(counts)
        summaries.append(dict(monday=first.date().isoformat(), missing_days=skipped, empty=empty,
                              counts=dict(counts), issues=dict(issues), receipts=dict(states),
                              coverage=coverage(counts)))
    require(total["candidates"] == len(seen), "inconsistent denominators")
    return dict(schema="forecast-sources/1", mode=next(iter(modes), None), weeks=summaries,
                as_of=as_of.astimezone(BJ).isoformat(), input=digest(fingerprints), counts=dict(total),
                coverage=coverage(total), continuous=total["days"] == 7 * weeks, eligible=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--monday", required=True)
    parser.add_argument("--weeks", type=int, required=True)
    parser.add_argument("--as-of", type=timestamp, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    summary = audit(args.folder, args.monday, args.weeks, args.as_of)
    with args.out.open("x", encoding="utf-8") as f:
        f.write(encode(summary) + "\n")
    print(encode(summary["counts"]))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, TypeError, KeyError, OSError, OverflowError) as exc:
        sys.exit(f"forecast-sources: {exc}")
