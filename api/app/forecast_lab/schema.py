"""Strict pre-match projection. Scores are accepted only by the separate results path."""
from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date, datetime, time, timedelta, timezone

BJ = timezone(timedelta(hours=8))
BOOKS = ("pinnacle", "macau", "crown", "bet365", "william")
EXTRA = "jc"
MARKETS = set(BOOKS) | {EXTRA}
SCOPES = {"league", "cup", "international", "friendly", "non_league"}
MODES = {"history", "demo", "live"}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def encode(data):
    return json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def digest(data):
    return hashlib.sha256(encode(data).encode()).hexdigest()


def parse(text):
    def unique(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), "duplicate JSON key")
        return obj

    item = json.loads(text, object_pairs_hook=unique)
    encode(item)  # also reject non-finite numbers and overflow
    return item


def fields(obj, required, optional=()):
    require(isinstance(obj, dict), "object required")
    missing = set(required) - obj.keys()
    unknown = obj.keys() - set(required) - set(optional)
    require(not missing and not unknown, f"missing={sorted(missing)} unexpected={sorted(unknown)}")


def identity(value):
    require(type(value) is str and 0 < len(value) <= 180 and value.strip() == value
            and value.isprintable(), "invalid identifier")
    return value


def number(value, lo, hi):
    require(type(value) in (float, int) and lo <= value <= hi and math.isfinite(value),
            f"expected number in [{lo}, {hi}]")
    return value


def timestamp(value):
    require(type(value) is str and re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)", value),
        "timestamp with explicit offset required")
    return datetime.fromisoformat(value).astimezone(BJ)


def midnight(day):
    require(type(day) is str and re.fullmatch(r"\d{4}-\d{2}-\d{2}", day), "expected YYYY-MM-DD")
    return datetime.combine(date.fromisoformat(day), time(), BJ)


def proof(obj):
    identity(obj["source"])
    require(isinstance(obj["digest"], str) and re.fullmatch("[a-f0-9]{64}", obj["digest"]),
            "expected original SHA-256")
    return timestamp(obj["received"])


def valid_odds(values):
    return (isinstance(values, list) and len(values) == 3
            and all(type(x) in (int, float) and 1 < x <= 10000 for x in values))


def line_problem(values, *, total=False):
    if not isinstance(values, list) or len(values) != 3:
        return "water_missing"
    h, left, right = values
    if type(h) is not int or not (-36 <= h <= 36) or (total and h <= 0):
        return "line_invalid"
    if left is None or right is None:
        return "water_missing"
    if not all(type(w) in (int, float) and .5 <= w <= 1.5 for w in (left, right)):
        return "water_invalid"
    return None


def _same_match(x, row):
    return all(x[k] == row[k] and type(x[k]) is type(row[k])
               for k in ("fixture", "home", "away", "revision"))


def _choose(row, cut, now):
    """Only compare eligible batches. A late correction cannot displace an earlier quote."""
    valid = {}
    problems = set()
    require(isinstance(row["batches"], list), "batches must be an array")
    for q in row["batches"]:
        fields(q, ("fixture", "revision", "home", "away", "digest", "source", "received", "odds",
                   "lines", "water"), ("total", "total_water", "blocked", "quoted", "backfill"))
        when = proof(q)
        for name in ("blocked", "backfill"):
            require(type(q.get(name, False)) is bool, "invalid quote flag")
        for name in ("odds", "lines"):
            require(isinstance(q[name], dict) and q[name].keys() <= MARKETS, "unknown market source")
            for quote in q[name].values():
                require(isinstance(quote, list) and len(quote) == 3
                        and all(x is None or type(x) in (float, int) for x in quote),
                        "quote must be a numeric triple")
        water = q["water"]
        require(isinstance(water, dict) and water.keys() <= MARKETS
                and all(v in {"actual", "tier_midpoint", "unknown"} for v in water.values()),
                "invalid water metadata")
        if "total" in q:
            require(isinstance(q["total"], list) and len(q["total"]) == 3
                    and all(x is None or type(x) in (float, int) for x in q["total"]),
                    "total must be a numeric triple")
        if "total_water" in q:
            require("total" in q and q["total_water"] in {"actual", "tier_midpoint", "unknown"},
                    "invalid total water metadata")
        if not _same_match(q, row):
            problems.add("quote_identity")
        elif when >= cut or when > now:
            problems.add("late_quote")
        elif cut - when > timedelta(hours=24):
            problems.add("stale_quote")
        elif q.get("quoted") is not None and timestamp(q["quoted"]) > when:
            problems.add("quote_clock")
        elif q.get("blocked") or q.get("backfill"):
            problems.add("blocked_quote")
        else:
            valid.setdefault(when, {})[digest(q)] = q
    if not valid:
        return None, sorted(problems or {"no_batch"})
    latest = valid[max(valid)]
    if len(latest) != 1:
        return None, sorted(problems | {"batch_conflict"})
    return next(iter(latest.values())), sorted(problems)


def candidate(day, row, mode, now):
    fields(row, ("key", "fixture", "league", "scope", "home", "away", "kickoff", "revision",
                 "listing", "batches"), ("original_cut", "lineup"))
    for k in ("key", "fixture", "league", "home", "away"):
        identity(row[k])
    require(row["home"] != row["away"] and row["scope"] in SCOPES, "invalid teams or scope")
    require(type(row["revision"]) is int and row["revision"] >= 0, "invalid revision")
    start = midnight(day)
    ko = timestamp(row["kickoff"])
    cut = min(ko - timedelta(hours=1), start + timedelta(hours=22))
    if row.get("original_cut") is not None:
        cut = min(cut, timestamp(row["original_cut"]))
    info = {k: row[k] for k in ("key", "fixture", "league", "scope", "home", "away", "revision")}
    info.update(day=day, mode=mode, kickoff=ko.isoformat(), cut=cut.isoformat())
    issues = []
    if row["revision"] or cut <= start or ko >= start + timedelta(days=2):
        issues.append("schedule_review")
    listing = row["listing"]
    if listing is not None:
        fields(listing, ("key", "fixture", "home", "away", "revision", "kickoff", "digest",
                         "received", "source"))
        seen = proof(listing)
        if (not _same_match(listing, row) or listing["key"] != row["key"]
                or timestamp(listing["kickoff"]) != ko):
            issues.append("listing_identity")
        if seen >= cut or seen > now:
            issues.append("late_listing")
    elif mode != "history":
        issues.append("missing_listing")
    if mode == "live" and now >= cut:
        issues.append("late_seal")
    if mode == "live" and now < start:
        issues.append("before_freeze")
    quote, skipped = _choose(row, cut, now)
    if quote is None:
        issues.append("no_eligible_batch")
    info.update(listing=listing, skipped=skipped, reasons=issues, quote=quote)
    if row.get("lineup") is not None:
        info["lineup"] = lineup(row, cut, now, skipped)
    pin = (quote or {}).get("lines", {}).get("pinnacle")
    odds = (quote or {}).get("odds", {})
    info["missing"] = [b for b in (*BOOKS, EXTRA) if not valid_odds(odds.get(b))]
    info["pin_problem"] = line_problem(pin) if pin is not None else "no_tick"
    if pin and quote["water"].get("pinnacle") != "actual":
        info["pin_problem"] = "water_missing"
    info["paired"] = not (issues or info["missing"] or info["pin_problem"])
    return info


def lineup(row, cut, now, skipped):
    item = row["lineup"]
    fields(item, ("expected", "confirmed"))
    sides = []
    for kind in ("expected", "confirmed"):
        src = item[kind]
        fields(src, ("fixture", "revision", "home", "away", "digest", "source", "received",
                     "home_strength", "away_strength"))
        when = proof(src)
        if (not _same_match(src, row) or when >= cut or when > now
                or (sides and (when <= sides[0][0] or src["digest"] == item["expected"]["digest"]))):
            skipped.append("lineup_unavailable")
            return None
        sides.append((when, number(src["home_strength"], 0, 1) - number(src["away_strength"], 0, 1)))
    return {"delta": sides[1][1] - sides[0][1], "evidence": item}


def project(slate, now):
    fields(slate, ("mode", "day", "rows"), ("excluded",))
    require(isinstance(slate.get("excluded", []), list), "excluded array required")
    for item in slate.get("excluded", []):
        fields(item, ("key", "reason"))
        identity(item["key"])
        identity(item["reason"])
    require(slate["mode"] in MODES and isinstance(slate["rows"], list), "invalid slate")
    midnight(slate["day"])
    rows = [candidate(slate["day"], r, slate["mode"], now) for r in slate["rows"]]
    all_keys = [r["key"] for r in rows + slate.get("excluded", [])]
    require(len(set(all_keys)) == len(all_keys), "duplicate key")
    require(len({r["fixture"] for r in rows}) == len(rows), "duplicate fixture")
    return sorted(rows, key=lambda r: r["key"])
