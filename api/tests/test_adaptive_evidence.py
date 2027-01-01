"""All prices, teams, clocks and match results below are fictional."""
import base64
import gzip
import hashlib
import json
import math
from copy import deepcopy

import numpy as np
import pytest

from app.adaptive_forecast.evidence import assemble
from app.adaptive_forecast.pricing import Ratings, ordinary, quality
from app.adaptive_forecast.sporttery import import_schedule
from app.forecast_lab.probability import power
from app.forecast_lab.schema import midnight

POLICY = dict(fresh_hours=6, shrink=5)


def event(n=1, **changes):
    d = f"2024-03-{n:02}"
    row = dict(key=f"match-{n}", fixture=f"F{n}", home="Rovers", away="Fictional FC",
               day=d, kickoff=d+"T20:00+08:00", league="League", group="fiction",
               quote=None, result=None)
    return dict(row, **changes)


def price(**changes):
    r = event()
    return dict(dict(key=r["key"], fixture=r["fixture"], home=r["home"], away=r["away"],
                     kickoff=r["kickoff"], family="one", source="provider",
                     digest="e"*64, received="2024-03-01T18:59+08:00",
                     market="three", odds=[2., 3.5, 4.]), **changes)


def named(**changes):
    q = price(**{"league": "League", **changes})
    del q["key"], q["fixture"]
    return q


def load(*quotes, rows=None, grace=0):
    return assemble(rows or [event()], [dict(schema="adaptive-sources/1", quotes=list(quotes),
                                            results=[])], grace)


def read(*quotes, ratings=None, grace=0):
    games, bad = load(*quotes, grace=grace)
    assert not bad
    return quality(games[0], ratings or Ratings(), POLICY)


def test_partial_batch_line_is_independent():
    quote = dict(fixture="F1", source="provider", digest="b"*64,
                 received=price()["received"], odds={"bet365": [2, 3, 4], "macau": [None, 3, 4]}, line=0)
    g, _ = assemble([event(quote=quote)])
    p = quality(g[0], Ratings(), POLICY)
    assert p["market"] == pytest.approx(power((2, 3, 4)))
    assert p["line"] == 0 and p["notes"] == ["partial_odds"]
    assert p["sources"][0]["published"] is None


def test_duplicates_cannot_multiply_influence_and_conflict_is_not_a_vote():
    a, b = price(), price(family="two", odds=[3., 4., 2.])
    assert read(a, b)["weighted"] == read(a, a, b, a)["weighted"]
    assert read(a, b)["effective"] == read(b, a, b)["effective"]
    item = read(a, b, price(odds=[2., 3., 3.]))
    assert item["notes"] == ["quote_conflict"]
    assert item["market"] == pytest.approx(power(tuple(b["odds"])))
    assert read(price(odds=None), a)["market"] is not None
    with pytest.raises(ValueError, match="duplicate fixture"):
        load(rows=[event(), event(2, fixture="F1")])


@pytest.mark.parametrize("clock,grace,used", [
    ("18:59:59", 0, True), ("19:00:00", 0, False), ("19:00:00", 1, True),
    ("19:10:00", 10, True), ("19:10:01", 10, False), ("20:00:00", 10, False),
])
def test_clock_boundaries(clock, grace, used):
    r = read(price(received="2024-03-01T"+clock+"+08:00"), grace=grace)
    assert bool(r["sources"]) == used
    if used:
        assert r["sources"][0]["late"] == bool(grace)


def test_newest_visible_not_latest_on_file():
    a = price(published="2024-03-01T17:12+08:00")
    b = price(published="2024-03-01T17:30+08:00", odds=[4., 3., 2.])
    c = price(received="2024-03-01T19:00+08:00", odds=[5., 2., 3.])
    d = price(published="2024-03-01T19:00+08:00")
    p = read(c, b, d, a)
    assert p["market"] == pytest.approx(power(tuple(b["odds"])))
    assert {"clock_order", "after_cutoff"} <= set(p["notes"])
    assert p == read(a, b, c, d)
    assert read(a, dict(a, received="2024-03-01T18:30+08:00"))["sources"][0]["received"].endswith("18:30:00+08:00")


def test_names_are_restricted_to_unique_clock_league_and_both_sides():
    m = named(home="Ｒovers", away="Fictionl FC")
    assert read(m)["sources"][0]["match"] < 1
    g, bad = load(m, rows=[event(), event(2, day=event()["day"], kickoff=event()["kickoff"])])
    assert not any(x.quotes for x in g)
    assert bad[0]["reason"] == "ambiguous"
    for q in (named(home="Fictional FC", away="Rovers"), named(away="Fictional FC 2"),
              price(key="wrong"), price(fixture="bad"), named(league="wrong"),
              named(kickoff="2024-03-01T20:01+08:00"), price(away="wrong"),
              named(market="asian", line=1)):
        games, bad = load(q)
        assert not games[0].quotes and bad


def test_new_quote_does_not_make_other_quotes_more_recent():
    a = price()
    b = price(family="second", received="2024-03-01T06:59+08:00")
    p = read(a, b)
    assert p["sources"][0]["weight"] == pytest.approx(.8)
    assert p["effective"] < 2
    assert read(named())["quality"] < read(a)["quality"]
    assert read(price(received="2024-03-01T19:01+08:00"), grace=5)["quality"] < read(a)["quality"]
    assert read(a, price(family="second", odds=[9, 6, 1.2]))["quality"] < read(a, price(family="second"))["quality"]


def test_only_joint_prices_change_reliability():
    ratings = Ratings()
    a, b = price(), price(family="two", odds=[3., 4., 2.])
    ratings.update(read(a), 0, 1)
    assert read(a, b, ratings=ratings) == read(a, b)
    ratings.update(read(a, b), 0, 1)
    left, right = read(a, b, ratings=ratings)["sources"]
    assert left["trust"] > 1 > right["trust"]
    assert left["weight"] > right["weight"] and left["history"] == 1
    assert all(v["history"] == 0 for v in read(a, b)["sources"])


def test_integer_quotes_cannot_overwrite_observed_prices_or_create_asian_line():
    a = price(market="integer", line=-2, odds=[3.25, 4.8, 2.])
    approx = read(a)
    assert approx["estimated"] and approx["line"] is None and approx["market"] is None
    assert approx["weighted"][0] > power(tuple(a["odds"]))[0]
    assert approx["sources"][0]["depth"] < read(price(market="integer", line=1))["sources"][0]["depth"]
    assert read(price(), a) == read(price())
    assert read(price(market="integer", line=-2))["notes"] == ["inversion_failed"]
    assert read(price(market="integer", line=-6))["notes"] == ["invalid_line"]
    assert read(price(market="integer", line=0, odds=[2, 9999, 2]))["notes"] == ["inversion_failed"]


@pytest.mark.parametrize("line", [-2, -1, 0, 1, 2])
def test_recover_ordinary_probabilities_from_independent_score_grid(line):
    values = np.arange(45)
    def pmf(rate):
        return [rate**int(k)*math.exp(-rate)/math.factorial(int(k)) for k in values]
    grid = np.outer(pmf(1.78), pmf(.94))
    def tri(shift):
        delta = values[:, None] - values[None, :] + shift
        return tuple(grid[np.sign(delta) == sign].sum() for sign in (1, 0, -1))
    assert ordinary(line, tri(line)) == pytest.approx(tri(0), abs=1e-8)


def test_target_conflict_removes_only_the_line():
    a = price(market="asian", line=1)
    del a["odds"]
    p = read(price(), a, dict(a, family="second", line=-1))
    assert p["market"] and p["line"] is None and "line_conflict" in p["notes"]


def schedule():
    raw = dict(updateDate="2024-03-01", updateTime="12:00:00", h="1.8", d="3.5", a="3.0")
    item = dict(matchDate="2024-03-02", matchTime="01:30:00", businessDate="2024-03-01",
                matchNumDate="240301", matchNumStr="周五901", matchNum=5901,
                matchId=11, homeTeamId=21, awayTeamId=22, matchStatus="Selling", isHide=0,
                had={}, hhad=dict(raw, goalLine="-1"))
    return dict(success=True, errorCode=0, value=dict(matchInfoList=[dict(subMatchList=[item])]))


def test_saved_schedule_without_plain_quote_and_receipt_integrity(tmp_path):
    raw = tmp_path / "saved.json"
    data = json.dumps(schedule()).encode()
    raw.write_bytes(data)
    t = "2024-03-01T21:59+08:00"
    rows, extra, omitted = import_schedule(raw, t)
    assert not omitted and rows[0]["day"] == "2024-03-01"
    assert assemble(rows, [extra])[0][0].quotes[0].market == "integer"
    path = tmp_path / "saved.json.gz"
    doc = dict(time=t, done=t, server="Fri, 01 Mar 2024 14:00:00 GMT", sha256=hashlib.sha256(data).hexdigest(),
               body=base64.b64encode(data).decode())
    path.write_bytes(gzip.compress(json.dumps(doc).encode()))
    r, s, _ = import_schedule(path)
    assert [q for q in assemble(r, [s])[0][0].quotes] == []  # later HTTP clock controls
    with pytest.raises(ValueError, match="override"):
        import_schedule(path, t)
    doc["sha256"] = "b"*64
    path.write_bytes(gzip.compress(json.dumps(doc).encode()))
    with pytest.raises(ValueError, match="checksum"):
        import_schedule(path)


def test_malformed_or_hidden_market_does_not_drop_a_sibling(tmp_path):
    doc = schedule()
    rows = doc["value"]["matchInfoList"][0]["subMatchList"]
    rows[0]["had"] = {"h": "2"}
    rows.append(dict(deepcopy(rows[0]), isHide=1, matchId=12, matchNum=5902, matchNumStr="周五902"))
    path = tmp_path / "one.json"
    path.write_text(json.dumps(doc))
    r, s, omitted = import_schedule(path, "2024-03-01T17:00+08:00")
    assert len(r) == len(s["quotes"]) == 1
    assert [o["reason"] for o in omitted] == ["invalid_had", "not_selling"]
    rows[0]["matchNumStr"] = "周六901"
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match="day mismatch"):
        import_schedule(path, "2024-03-01T17:00+08:00")


@pytest.mark.parametrize("j", [0, 1, 2])
def test_reconstruct_missing_price_from_prior_complete_same_family(j):
    full = price()
    partial = deepcopy(full)
    partial["odds"][j] = None
    ratings = Ratings()
    game = load(full)[0][0]
    ratings.observe_prices(game, midnight("2024-03-01"), 10)
    assert not ratings.prices["one"]
    ratings.observe_prices(game, midnight("2024-03-02"), 10)
    r = read(partial, ratings=ratings)
    assert r["estimated"] and not r["market"] and r["weighted"] == pytest.approx(power(tuple(full["odds"])))
    src = r["sources"][0]
    assert src["missing"] == j and src["odds"][j] is None and src["price_history"] > 0
    assert read(full, partial)["market"] == pytest.approx(power(tuple(full["odds"])))
    assert read(partial, price(market="integer", line=-1, odds=[3.25, 4.8, 2.]))["sources"][0]["market"] == "integer"


def test_one_absent_column_is_distinct_from_invalid_data():
    assert read(price(odds=[1.1, 1.1, None]))["weighted"] is None
    assert "no_remaining_mass" in read(price(odds=[1.1, 1.1, None]))["notes"]
    for a in ([1., 3., 4.], [None, None, 4.], [2., 3., False], [2., "3", None]):
        assert read(price(odds=a))["notes"] == ["invalid_odds"]
    p = read(price(odds=[2., 4., None]))
    assert p["weighted"] == [.5, .25, .25]
    assert p["sources"][0]["price_history"] == 0
