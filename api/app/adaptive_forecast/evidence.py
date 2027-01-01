"""Schedule-first matching. No score values are available to the quote matcher."""
from __future__ import annotations

import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from difflib import SequenceMatcher

from app.forecast_lab.probability import power
from app.forecast_lab.schema import (
    BOOKS, fields, identity, midnight, proof, require, timestamp, valid_odds,
)

IDS = ("key", "fixture", "kickoff", "home", "away")
PROOF = ("received", "source", "digest")


@dataclass(frozen=True)
class Quote:
    market: str
    family: str
    source: str
    digest: str
    received: datetime
    published: datetime
    publication_known: bool
    match: float
    late: bool
    line: int | None = None
    p: tuple[float, ...] | None = None
    odds: tuple[float | None, ...] | None = None

    def reference(self):
        return dict(source=self.source, digest=self.digest, family=self.family,
                    received=self.received.isoformat(),
                    published=self.published.isoformat() if self.publication_known else None,
                    market=self.market, match=self.match, late=self.late, line=self.line,
                    odds=list(self.odds) if self.odds else None)


@dataclass
class Fixture:
    key: str
    fixture: str
    day: str
    home: str | None
    away: str | None
    kickoff: datetime
    group: str
    league: str | None
    names: tuple[str | None, str | None]
    cutoff: datetime
    quotes: list[Quote] = field(default_factory=list)
    results: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def same(self, item):
        return (item["key"] == self.key and item["fixture"] == self.fixture
                and timestamp(item["kickoff"]) == self.kickoff
                and item["home"] == self.home and item["away"] == self.away)


def schedule(row):
    fields(row, (*IDS, "day", "group"), ("quote", "result", "league", "home_name", "away_name"))
    start = midnight(row["day"])
    ko = timestamp(row["kickoff"])
    require(start < ko < start + timedelta(days=2), "kickoff outside business day")
    for key in ("home", "away", "home_name", "away_name", "league"):
        if row.get(key) is not None:
            identity(row[key])
    require(row["home"] is None or row["home"] != row["away"], "same team")
    names = tuple(row.get(side + "_name") or row[side] for side in ("home", "away"))
    return Fixture(identity(row["key"]), identity(row["fixture"]), row["day"],
                   row["home"], row["away"], ko, identity(row["group"]), row.get("league"),
                   names, min(start + timedelta(hours=22), ko - timedelta(hours=1)))


def normal(name):
    return "".join(c for c in unicodedata.normalize("NFKC", name).casefold() if c.isalnum())


def similarity(a, b):
    if not a or not b:
        return 0.
    x, y = normal(a), normal(b)
    if not x or not y:
        return 0.
    if x == y:
        return 1.
    # Digits distinguish reserve and age sides. Avoid short-name guesses.
    if (min(len(x), len(y)) < 5 or [c for c in x if c.isdigit()] != [c for c in y if c.isdigit()]):
        return 0.
    return SequenceMatcher(None, x, y, autojunk=False).ratio()


def locate(item, fixtures, index):
    if "key" in item or "fixture" in item:
        game = fixtures.get(item.get("key"))
        if game is None or not game.same(item):
            return None, "identity", 0.
        return game, None, 1.
    if item["market"] == "asian":
        return None, "identity", 0.
    teams = (identity(item["home"]), identity(item["away"]))
    if normal(teams[0]) == normal(teams[1]):
        return None, "identity", 0.
    matches = []
    for game in index[identity(item["league"]), timestamp(item["kickoff"])]:
        forward, reverse = [min(similarity(a, b) for a, b in zip(order, game.names))
                            for order in (teams, teams[::-1])]
        if forward >= .9 and forward > reverse:
            matches.append(game)
    if len(matches) != 1:
        return None, "ambiguous" if matches else "unmatched", 0.
    return matches[0], None, .5  # name-only evidence never certifies identity


def add_quote(game, item, confidence, grace):
    try:
        seen = proof(item)
        published = timestamp(item["published"]) if item.get("published") is not None else seen
    except (ValueError, KeyError, OverflowError):
        game.notes.append("proof_unavailable")
        return
    family = identity(item["family"])
    market = item["market"]
    require(market in ("three", "integer", "asian"), "unknown market")
    late = seen >= game.cutoff
    if published > seen:
        game.notes.append("clock_order")
        return
    if late and (not grace or seen > game.cutoff + timedelta(minutes=grace)
                 or seen > game.kickoff - timedelta(minutes=50)):
        game.notes.append("after_cutoff")
        return
    line = item.get("line")
    if market == "three":
        require(line is None, "unexpected ordinary line")
    elif type(line) is not int or abs(line) > (36 if market == "asian" else 5):
        game.notes.append("invalid_line")
        return
    if market == "asian":
        require("odds" not in item, "unexpected Asian odds")
        p, odds = None, None
    else:
        odds = item.get("odds")
        if (market == "three" and isinstance(odds, list) and odds.count(None) == 1
                and valid_odds([2. if v is None else v for v in odds])):
            market, p = "partial", None
            game.notes.append("partial_odds")
        elif valid_odds(odds):
            try:
                p = power(tuple(odds))
            except (ArithmeticError, ValueError):
                game.notes.append("invalid_odds")
                return
        else:
            game.notes.append("invalid_odds")
            return
    game.quotes.append(Quote(market, family, item["source"], item["digest"], seen,
                             published, item.get("published") is not None, confidence, late, line, p,
                             tuple(odds) if odds else None))


def base_quote(game, item, grace):
    if item is None:
        return
    fields(item, ("fixture",), ("odds", "line", *PROOF))
    if item["fixture"] != game.fixture:
        game.notes.append("identity")
        return
    odds = item.get("odds") if item.get("odds") is not None else {}
    require(isinstance(odds, dict) and odds.keys() <= set(BOOKS), "unknown base source")
    evidence = {key: item.get(key) for key in PROOF}
    for name, values in odds.items():
        add_quote(game, dict(evidence, market="three", family=name, odds=values), 1., grace)
    if item.get("line") is not None:
        add_quote(game, dict(evidence, market="asian", family="target", line=item["line"]), 1., grace)


def consolidate(game):
    groups = defaultdict(list)
    for quote in game.quotes:
        groups[quote.market, quote.family].append(quote)
    game.quotes.clear()
    for pair, versions in sorted(groups.items()):
        # Reprints of a quote with its original publication time do not refresh it.
        newest = max(q.published for q in versions)
        options = [q for q in versions if q.published == newest]
        if len({(q.line, q.odds) for q in options}) != 1:
            game.notes.append("quote_conflict")
            continue
        winner = min(options, key=lambda q: (-q.match, q.received, q.source, q.digest))
        game.quotes.append(winner)
        if len(versions) > 1:
            game.notes.append("collapsed")
    if len({q.line for q in game.quotes if q.market == "asian"}) > 1:
        game.notes.append("line_conflict")
        game.quotes = [q for q in game.quotes if q.market != "asian"]
    game.notes.sort()


def lab_prices(data, lab):
    """Project archived ordinary prices only. Do not inspect the ledger's results or models."""
    require(lab["schema"] == "forecast-lab/1" and lab["mode"] == data["mode"]
            and lab["mode"] in ("history", "demo"), "incompatible lab report")
    fixtures = {item["key"]: schedule(item) for item in data["rows"]}
    quotes, skipped = [], []
    for item in lab["rows"]:
        key = identity(item["key"])
        game, q = fixtures.get(key), item.get("quote")
        if game is None:
            skipped.append(dict(key=key, reason="outside_schedule"))
            continue
        if not q:
            skipped.append(dict(key=key, reason="missing_batch"))
            continue
        try:
            seen = proof(q)
        except (KeyError, ValueError, OverflowError):
            skipped.append(dict(key=key, reason="proof_unavailable"))
            continue
        if (item["mode"] != data["mode"] or item["day"] != game.day or not game.same(item)
                or type(item["revision"]) is not int or item["revision"] != 0
                or timestamp(item["cut"]) != game.cutoff or seen >= game.cutoff
                or any(q[k] != item[k] or type(q[k]) is not type(item[k])
                       for k in ("fixture", "home", "away", "revision"))):
            skipped.append(dict(key=key, reason="lab_mismatch"))
            continue
        require(isinstance(q["odds"], dict) and q["odds"].keys() <= {*BOOKS, "jc"},
                "unsupported lab market")
        match = {k: item[k] for k in IDS}
        evidence = {k: q[k] for k in PROOF}
        for family, odds in sorted(q["odds"].items()):
            quotes.append(dict(match, **evidence, family=family, market="three", odds=odds))
    return dict(schema="adaptive-sources/1", quotes=quotes, results=[]), skipped


def assemble(rows, supplements=(), grace=0):
    """Return a deterministic fixture list and the unmatched supplemental receipts."""
    require(type(grace) is int and 0 <= grace <= 10, "grace must be 0..10 minutes")
    require(isinstance(rows, list) and rows, "empty schedule")
    fixtures, fixture_ids = {}, set()
    index = defaultdict(list)
    for row in rows:
        game = schedule(row)
        require(game.key not in fixtures and game.fixture not in fixture_ids, "duplicate fixture or key")
        fixtures[game.key] = game
        fixture_ids.add(game.fixture)
        index[game.league, game.kickoff].append(game)
        base_quote(game, row.get("quote"), grace)
        result = row.get("result")
        if result is not None:
            require(game.same(result), "base result identity mismatch")
            game.results.append(result)
    rejected = []
    for source in supplements:
        fields(source, ("schema", "quotes", "results"))
        require(source["schema"] == "adaptive-sources/1", "unsupported supplement")
        for group in ("quotes", "results"):
            require(isinstance(source[group], list), "list required")
            for item in source[group]:
                if group == "quotes":
                    keys = IDS if "key" in item or "fixture" in item else ("home", "away", "league", "kickoff")
                    fields(item, (*keys, "family", "market"), (*PROOF, "published", "odds", "line"))
                    game, reason, confidence = locate(item, fixtures, index)
                else:
                    game = fixtures.get(item["key"])
                    reason = None if game and game.same(item) else "result_identity"
                if reason:
                    try:
                        proof(item)
                    except (ValueError, KeyError, OverflowError):
                        rejected.append(dict(group=group, source=None, reason=reason, digest=None))
                    else:
                        rejected.append(dict(group=group, source=item["source"],
                                             reason=reason, digest=item["digest"]))
                elif group == "quotes":
                    add_quote(game, item, confidence, grace)
                else:
                    game.results.append(item)
    games = sorted(fixtures.values(), key=lambda g: (g.day, g.key))
    for game in games:
        consolidate(game)
    return games, sorted(rejected, key=lambda r: (r["group"], r["source"] or "", r["reason"], r["digest"] or ""))
