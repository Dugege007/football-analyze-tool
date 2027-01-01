"""Team states consume past prices, while separate mixtures can learn from scores."""
from copy import deepcopy
import json
import math
from pathlib import Path
import runpy
import sys

import pytest

from app.rolling_forecast.teams import team_example, teams

AT = "2024-03-07T09:00+08:00"


def test_empty_calendar_gap_decays_from_eligible_day_not_next_fixture():
    case = team_example()
    first, next_day, *_, last = case["rows"]
    filler = {**next_day, "home": "X", "away": "Y", "league": "empty"}
    filler.pop("price")
    filler.pop("result")
    sparse = teams(dict(case, rows=[first, last]), AT)
    dense = teams(dict(case, rows=[first, filler, last]), AT)
    x, y = sparse["rows"][-1], dense["rows"][-1]
    assert x["models"]["team"] == pytest.approx(y["models"]["team"])
    assert x["history"]["home_mass"] == pytest.approx(2 ** (-5 / 21))


def test_hand_computation_of_rating_gain_and_reversed_venue():
    data = team_example()
    first, second = data["rows"][:2]
    prices = first["price"]
    for strength in [1., .25, 0.]:
        prices["strength"] = strength
        a, b = teams(dict(data, rows=[first, second]), AT)["rows"]
        assert a["models"]["team"] == pytest.approx([.4, .3, .3])
        assert a["history"]["home_mass"] == a["history"]["away_mass"] == 0
        assert a["history"]["price"] == ("accepted" if strength else "disabled")
        tilt = math.log(.4/.3)
        observed = math.log(.52/.20)
        gain = strength / (2 * strength + 2)
        mass = strength * 2 ** (-1 / 21)
        context = (4 * tilt + mass * observed) / (4 + mass)
        h, _, a = b["models"]["team"]
        assert math.log(h/a) == pytest.approx(context - 2 * gain * (observed - tilt))
        assert b["history"]["away_mass"] == pytest.approx(mass)
        assert b["history"]["league_mass"] == 0


def test_rolling_admission_order_and_no_same_day_or_own_price_effect():
    data = team_example()
    original = teams(data, AT)
    assert original == teams(dict(data, rows=data["rows"][::-1]), AT)
    assert original["overall"]["n"] == 6
    assert original["overall"]["scored"] == 5
    assert original["history_policy"] == data["history"]
    change = deepcopy(data)
    change["rows"][0]["price"]["p"] = [.1, .3, .6]
    edited = teams(change, AT)
    assert original["rows"][0]["prediction"] == edited["rows"][0]["prediction"]
    assert original["rows"][1]["models"]["team"] != edited["rows"][1]["models"]["team"]
    other = dict(data["rows"][0], key="other", home="X", away="Y")
    change["rows"].append(other)
    same_day = teams(change, AT)
    assert same_day["rows"][0]["models"] == same_day["rows"][1]["models"]
    change = deepcopy(data)
    for r in change["rows"]:
        r.pop("result", None)
    without_feedback = teams(change, AT)
    assert [r["models"] for r in original["rows"]] == [r["models"] for r in without_feedback["rows"]]
    assert not without_feedback["overall"]["scored"]


def test_different_keys_must_not_double_the_same_known_fixture():
    data = team_example()
    other = dict(data["rows"][0], key="second-key", kickoff="2024-03-01T11:00:00Z")
    data["rows"].append(other)
    with pytest.raises(ValueError, match="duplicate fixture"):
        teams(data, AT)
    # Unknown IDs cannot identify a fixture. Keep their usable context.
    other.update(home=None, away=None)
    data["rows"].append(dict(other, key="third-key"))
    assert teams(data, AT)["overall"]["n"] == 8


def test_display_labels_are_never_merged_with_team_and_league_ids():
    data = team_example()
    expected = teams(data, AT)
    for r in data["rows"]:
        r["display"] = dict(home="主队", away="客队", league="展示名")
    report = teams(data, AT)
    for row in report["rows"]:
        assert row.pop("display") == data["rows"][0]["display"]
    assert report == expected
    data["rows"][0]["display"]["away"] = ""
    with pytest.raises(ValueError):
        teams(data, AT)


def test_overnight_fixture_and_late_or_unseen_prices_cannot_leak():
    data = team_example()
    r = data["rows"][0]
    r.pop("result")
    r["kickoff"] = "2024-03-02T01:00+08:00"
    r["price"]["received"] = "2024-03-01T21:59:59+08:00"
    early = teams(data, "2024-03-01T19:00+08:00")
    assert early["rows"][0]["history"]["price"] == "absent"
    received = teams(data, AT)
    assert received["rows"][1]["history"]["home_mass"] == 0
    r["price"]["received"] = "2024-03-01T22:00+08:00"
    late = teams(data, AT)
    assert late["rows"][0]["history"]["price"] == "late"
    assert late["rows"][2]["history"]["overall_mass"] < received["rows"][2]["history"]["overall_mass"]
    r.pop("price")
    assert [v["models"] for v in teams(data, AT)["rows"]] == [v["models"] for v in late["rows"]]


def test_unknown_id_does_not_create_a_shared_team():
    data = team_example()
    for r in data["rows"]:
        r.update(home=None, away=None)
    report = teams(data, AT)
    for row in report["rows"]:
        h = row["history"]
        assert h["home_mass"] == h["away_mass"] == 0
        assert row["models"]["team"] == row["models"]["context"]
    assert report["rows"][-1]["history"]["overall_mass"] > 0


@pytest.mark.parametrize("change", [
    {"home": "A"}, {"home": ""}, {"key": "example-2"},
    {"models": {"team": [.4, .3, .3]}}, {"models": {"context": [.4, .3, .3]}},
    {"price": dict(received="2024-03-01T09:00+08:00", strength=True, p=[.4, .3, .3])},
    {"price": dict(received="2024-03-01T09:00+08:00", strength=1, p=[.4, .3, .2])},
    {"price": dict(received="2024-03-01T09:00", strength=1, p=[.4, .3, .3])},
])
def test_invalid_history_inputs(change):
    data = team_example()
    data["rows"][0].update(change)
    with pytest.raises(ValueError):
        teams(data, AT)


def test_command_line_roundtrip(tmp_path, monkeypatch):
    cli = Path(__file__).parents[1] / "scripts" / "forecast_rolling.py"
    def run(*args):
        monkeypatch.setattr(sys, "argv", [str(cli), *map(str, args)])
        monkeypatch.setattr(sys, "path", list(sys.path))
        runpy.run_path(str(cli), run_name="__main__")

    sample, out = tmp_path / "in.json", tmp_path / "out.json"
    run("example", "--teams", "--out", sample)
    assert json.loads(sample.read_bytes()) == team_example()
    run("teams", "--at", AT, "--input", sample, "--out", out)
    assert json.loads(out.read_bytes()) == teams(team_example(), AT)
