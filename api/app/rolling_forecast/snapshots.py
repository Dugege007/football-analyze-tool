"""Compare local receipts without changing the single-snapshot replay format."""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
from itertools import groupby

from app.adaptive_forecast.sporttery import _event, parse_schedule, receipt
from app.forecast_lab.schema import digest, midnight, require, timestamp


def _parse(path, at):
    before = path.stat()
    sections, seen, checksum = receipt(path)
    if seen > at:
        return None
    rows, source, omitted = parse_schedule(sections, seen, checksum)
    after = path.stat()
    require((before.st_ino, before.st_size, before.st_mtime_ns) ==
            (after.st_ino, after.st_size, after.st_mtime_ns), "receipt changed while reading")
    selling = {r["key"]: r for r in rows}
    quotes = defaultdict(list)
    for q in source["quotes"]:
        require(q["digest"] == checksum and timestamp(q["received"]) == seen, "receipt mismatch")
        quotes[q["key"]].append(q)
    problems = defaultdict(list)
    for note in omitted:
        problems[note["key"]].append(note["reason"])
    events = {}
    for group in sections:
        for item in group["subMatchList"]:
            ids = _event(item)
            key = ids["key"]
            require(key not in events, "duplicate schedule key in receipt")
            cutoff = min(midnight(item["businessDate"]) + timedelta(hours=22),
                         timestamp(ids["kickoff"]) - timedelta(hours=1))
            prices = []
            for q in quotes[key]:
                if timestamp(q["published"]) > seen:
                    problems[key].append("clock_order")
                elif abs(q.get("line", 0)) > 5:
                    problems[key].append("invalid_line")
                else:
                    prices.append(q)
            events[key] = dict(ids=ids, row=selling.get(key), quotes=prices,
                               notes=sorted(problems[key]), cut=cutoff.isoformat(),
                               received=seen.isoformat(), digest=checksum)
    return (seen, checksum), events


def _choose(quotes, market, notes):
    # A reprint cannot advance the first receipt, and conflicting latest prices get no vote.
    items = [q for q in quotes if q["market"] == market]
    if not items:
        return None
    last = max(timestamp(q["published"]) for q in items)
    options = [q for q in items if timestamp(q["published"]) == last]
    if len({(tuple(q["odds"]), q.get("line")) for q in options}) > 1:
        notes.append("conflict_" + market)
        return None
    return min(options, key=lambda q: (timestamp(q["received"]), q["digest"]))


def _project(versions, collision):
    latest = versions[-1]
    ids = versions[0]["ids"]
    notes = []
    if collision or any(v["ids"] != ids for v in versions):
        notes.append("identity_conflict")
    if not ids["home"] or not ids["away"] or ids["home"] == ids["away"]:
        notes.append("unknown_teams")
    current = [v for v in versions if v["received"] == latest["received"]]
    if any(v["row"] is None for v in current):
        notes.append("not_selling")
    if notes:
        return None, [], notes

    # Only observations after the last explicit suspension can be used on reopening.
    suspended = max((timestamp(v["received"]) for v in versions if v["row"] is None), default=None)
    quotes = [q for v in versions if suspended is None or timestamp(v["received"]) > suspended
              for q in v["quotes"]]
    selected = [q for m in ("three", "integer") if (q := _choose(quotes, m, notes))]
    if not selected:
        notes.append("no_price")
    return latest["row"], selected, notes


def compare_receipts(paths, at):
    """Historical projection at an explicit instant. No fetching, implicit clocks or file writes."""
    limit = timestamp(at)
    require(1 <= len(paths) <= 64, "expected 1..64 receipts")
    batches = {}
    for path in paths:
        batch = _parse(path, limit)
        if batch:
            proof, events = batch
            batches[proof] = events
    require(batches, "no receipts at this instant")

    by_key, fixtures = defaultdict(list), defaultdict(set)
    locked_keys, locked_ids = {}, {}
    receipts, omitted = [], []
    ordered = sorted(batches.items())
    for seen, group in groupby(ordered, key=lambda batch: batch[0][0]):
        simultaneous = list(group)
        # Lock even a first observation already past its cutoff. Multiple receipts with
        # the same timestamp must agree on visibility regardless of digest ordering.
        for _, events in simultaneous:
            for key, v in events.items():
                fixture, cut = v["ids"]["fixture"], timestamp(v["cut"])
                locked_keys[key] = min(cut, locked_keys.get(key, cut))
                locked_ids[fixture] = min(cut, locked_ids.get(fixture, cut))
        for (_, checksum), events in simultaneous:
            receipts.append(dict(received=seen.isoformat(), digest=checksum, count=len(events)))
            for key, v in sorted(events.items()):
                fixture = v["ids"]["fixture"]
                if seen >= min(locked_keys[key], locked_ids[fixture]):
                    omitted.append(dict(key=key, received=seen.isoformat(), digest=checksum,
                                        reason="after_cutoff"))
                    continue
                by_key[key].append(v)
                fixtures[fixture].add(key)

    summary, rows, quotes = [], [], []
    for key, versions in sorted(by_key.items()):
        collision = any(len(fixtures[v["ids"]["fixture"]]) > 1 for v in versions)
        row, selected, notes = _project(versions, collision)
        if row:
            rows.append(row)
            quotes.extend(selected)
        summary.append(dict(key=key, versions=versions, selected=selected, notes=notes, included=bool(row)))
    package = dict(schema="adaptive-input/1", mode="history", rows=rows,
                   supplements=[dict(schema="adaptive-sources/1", quotes=quotes, results=[])])
    return dict(schema="forecast-receipts/1", eligible=False, at=limit.isoformat(),
                receipts=receipts, source=digest(receipts), observations=summary,
                omissions=omitted, projection=package)
