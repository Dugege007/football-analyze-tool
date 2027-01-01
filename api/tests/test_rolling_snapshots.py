"""Local receipt comparison, including the legacy reader at the consumer boundary."""
import base64
import gzip
import hashlib
import json
from pathlib import Path
import runpy
import sys

import pytest

from app.adaptive_forecast.demo import example
from app.adaptive_forecast.report import study
from app.forecast_lab.schema import encode
from app.rolling_forecast.snapshots import compare_receipts

DAY = "2024-03-01T"
END = DAY + "23:30:00+08:00"
CLI = Path(__file__).parents[1] / "scripts" / "forecast_rolling.py"


def quote(hour, value=2):
    return dict(h=value, d="3.5", a="3", updateDate="2024-03-01", updateTime=f"{hour:02}:00:00")


def capture(tmp_path, name, hour, server=None, **kwargs):
    match = dict(matchDate="2024-03-01", matchTime="21:00:00", businessDate="2024-03-01",
                 matchNumDate="240301", matchNumStr="周五901", matchNum=5901,
                 matchId=11, homeTeamId=21, awayTeamId=22, matchStatus="Selling", isHide=0,
                 had=quote(11), hhad=dict(quote(11), goalLine="-1"))
    match.update(kwargs)
    body = encode(dict(errorCode=0, value=dict(matchInfoList=[dict(subMatchList=[match])]))).encode()
    stamp = f"{DAY}{hour:02}:00:00+08:00"
    box = dict(time=stamp, done=stamp, server=server, sha256=hashlib.sha256(body).hexdigest(),
               body=base64.b64encode(body).decode())
    path = tmp_path / (name + ".json.gz")
    path.write_bytes(gzip.compress(encode(box).encode()))
    return path


def ordinary(result):
    return next(x for x in result["observations"][0]["selected"] if x["market"] == "three")


def test_order_dedup_first_receipt_and_later_publication(tmp_path):
    a = capture(tmp_path, "a", 12)
    b = capture(tmp_path, "b", 14)
    c = capture(tmp_path, "c", 16, had=quote(15, 2.1))
    r = compare_receipts([a, b, c], END)
    assert r == compare_receipts([c, a, b, b], END)
    before = compare_receipts([c, b, a], DAY + "14:00+08:00")
    assert before == compare_receipts([a, b], DAY + "06:00Z")
    assert ordinary(before)["received"].startswith(DAY + "12:00")
    assert ordinary(r)["odds"][0] == 2.1
    assert len(r["receipts"]) == 3 and not r["eligible"]
    forecast = study(r["projection"], example()["params"])
    assert len(forecast["rows"]) == 1 and forecast["rows"][0]["route"] == "single"
    assert len(forecast["rows"][0]["evidence"]["sources"]) == 1


def test_past_cutoff_changes_cannot_erase_old_price(tmp_path):
    first = capture(tmp_path, "first", 12)
    late = capture(tmp_path, "late", 20, isHide=1, homeTeamId=23, matchTime="23:15:00")
    r = compare_receipts([late, first], END)
    assert r["projection"] == compare_receipts([first], END)["projection"]
    assert r["omissions"][0]["reason"] == "after_cutoff"


def test_first_receipt_already_late_does_not_reopen_on_reschedule(tmp_path):
    past = capture(tmp_path, "old", 20)
    edit = capture(tmp_path, "edit", 21, matchTime="23:40:00")
    assert not compare_receipts([edit, past], END)["projection"]["rows"]


def test_server_date_can_put_observation_exactly_on_deadline(tmp_path):
    a = capture(tmp_path, "a", 20, matchTime="21:01:00", server="Fri, 01 Mar 2024 12:01:00 GMT")
    assert not compare_receipts([a], END)["projection"]["rows"]


@pytest.mark.parametrize("change", [dict(matchTime="20:30:00"), dict(homeTeamId=22, awayTeamId=21),
                                    dict(matchId=19), dict(homeTeamId=None)])
def test_quarantine_identity_changes(tmp_path, change):
    a = capture(tmp_path, "first", 13)
    b = capture(tmp_path, "edit", 15, **change)
    r = compare_receipts([a, b], END)
    assert not r["projection"]["rows"]
    assert "identity_conflict" in r["observations"][0]["notes"]


def test_same_fixture_two_codes_is_not_two_games(tmp_path):
    a = capture(tmp_path, "a", 12)
    b = capture(tmp_path, "b", 14, matchNumStr="周五902", matchNum=5902)
    r = compare_receipts([a, b], END)
    assert not r["projection"]["rows"] and len(r["observations"]) == 2


def test_handicap_survives_other_market_conflict(tmp_path):
    a = capture(tmp_path, "a", 12)
    b = capture(tmp_path, "b", 14, had=quote(11, 2.2))
    result = compare_receipts([b, a], END)
    row = result["observations"][0]
    assert row["notes"] == ["conflict_three"] and len(row["selected"]) == 1
    assert study(result["projection"], example()["params"])["rows"][0]["route"] == "estimate"


def test_closed_price_and_reopening(tmp_path):
    a = capture(tmp_path, "a", 12)
    b = capture(tmp_path, "b", 14, matchStatus="Closed")
    c = capture(tmp_path, "c", 17, had={}, hhad={})
    assert not compare_receipts([a, b], END)["projection"]["rows"]
    r = compare_receipts([a, b, c], END)
    assert r["observations"][0]["notes"] == ["no_price"]
    assert not r["projection"]["supplements"][0]["quotes"]


def test_clock_bad_quote_and_corrupt_receipt(tmp_path):
    a = capture(tmp_path, "a", 12, had=quote(13))
    row = compare_receipts([a], END)["observations"][0]
    assert row["versions"][0]["notes"] == ["clock_order"]
    assert len(row["selected"]) == 1
    with pytest.raises(ValueError):
        compare_receipts([a], DAY + "18:00")
    with pytest.raises(ValueError, match="no receipts"):
        compare_receipts([a], DAY + "11:59:59+08:00")
    bad = json.loads(gzip.decompress(a.read_bytes()))
    bad["sha256"] = "1" * 64
    a.write_bytes(gzip.compress(encode(bad).encode()))
    with pytest.raises(ValueError, match="checksum"):
        compare_receipts([a], END)


def test_cli_projection_and_safety(monkeypatch, tmp_path):
    inputs = [capture(tmp_path, k, h) for k, h in (("a", 12), ("b", 15))]

    def run(out, *extra):
        monkeypatch.setattr(sys, "path", list(sys.path))
        monkeypatch.setattr(sys, "argv", list(map(str, [
            CLI, "snapshots", "--at", END, "--receipt", inputs[0], "--receipt", inputs[1],
            "--out", out, *extra])))
        runpy.run_path(str(CLI), run_name="__main__")

    a = tmp_path / "ledger.json"
    b = tmp_path / "history.json"
    run(a)
    run(b, "--project")
    assert json.loads(a.read_bytes())["projection"] == json.loads(b.read_bytes())
    original = a.read_bytes()
    with pytest.raises(SystemExit, match="new local"):
        run(a)
    with pytest.raises(SystemExit, match="outside web"):
        run(CLI.parents[2] / "web" / "unsafe-forecast-receipts.json")
    assert a.read_bytes() == original

def test_uses_one_verified_body_per_path(monkeypatch, tmp_path):
    from app.adaptive_forecast import sporttery
    path = capture(tmp_path, "a", 12)
    calls = []
    original = sporttery.gzip.open

    def count_reads(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(sporttery.gzip, "open", count_reads)
    assert ordinary(compare_receipts([path], END))["odds"][0] == 2.
    assert calls == [path]


@pytest.mark.parametrize("changes", [
    {"matchId": [1]}, {"matchId": True}, {"homeTeamId": {"bad": 1}},
    {"awayTeamId": ["22"]}, {"matchId": "0"}
])
def test_structured_or_false_ids_cannot_create_teams_or_matches(tmp_path, changes):
    path = capture(tmp_path, "identity", 12, **changes)
    with pytest.raises(ValueError):
        compare_receipts([path], END)


def test_isolate_bad_odds_shape_from_good_handicap(tmp_path):
    path = capture(tmp_path, "malformed", 12, had=["bad"])
    result = compare_receipts([path], END)
    event = result["observations"][0]
    assert [q["market"] for q in event["selected"]] == ["integer"]
    assert "invalid_had" in event["versions"][0]["notes"]


def test_reject_invalid_server_date_type(tmp_path):
    path = capture(tmp_path, "bad_clock", 12, server={"time": "invalid"})
    with pytest.raises(ValueError):
        compare_receipts([path], END)
