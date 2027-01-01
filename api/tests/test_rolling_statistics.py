"""One-sided technical inputs must stay separate from full pairs and match outcomes."""
from copy import deepcopy
import json
import math
from pathlib import Path
import runpy
import sys

import pytest

from app.rolling_forecast.statistics import stats, stats_example

AT = "2024-03-07T09:00:00+08:00"


def test_independent_contrast_mass_and_adjustment_without_imputing_opponent():
    data = stats_example()
    data["observations"] = data["observations"][:1]
    before = deepcopy(data)
    report = stats(data, AT)
    assert data == before
    assert report["observations"] == dict(visible=1, single=2, missing=0, paired=0,
                                          invalid_cells=0, disabled=0)
    first, second = report["rows"][:2]
    assert first["models"]["paired"] == first["models"]["partial"] == first["models"]["base"]
    # A is now at home. Only H had an observation, now away.
    basis = second["statistics"]
    m = .5 * 2 ** (-1 / 30)
    for detail in basis["parts"].values():
        assert detail["home"] == [0, 0]
        assert detail["away"] == pytest.approx([0, m])
    effect = -(.2 * 4 / math.sqrt(30) + .1 / math.sqrt(14)) * m / (m + 3)
    assert basis["shifts"]["partial"] == pytest.approx(effect)
    assert basis["shifts"]["paired"] == 0
    h, d, a = second["models"]["partial"]
    assert math.log(h / a) == pytest.approx(math.log(.4 / .3) + 2 * effect)
    assert math.log(d / a) == pytest.approx(effect)
    assert report["overall"]["scored"] == 5
    assert not report["eligible"]


@pytest.mark.parametrize("red,factor", [(True, .4), (False, 1.), (None, .8)])
def test_prior_league_and_paired_weight(red, factor):
    data = stats_example()
    record = data["observations"][0]
    record.update(values={"shots": [16, 8]}, red=red, strength=.25)
    data["observations"] = [record]
    report = stats(data, AT)
    r = report["rows"][1]
    part = r["statistics"]["parts"]["shots"]
    mass = .25 * factor * 2 ** (-1 / 30)
    assert part["home"] == pytest.approx([mass, 0])
    assert part["paired"] == pytest.approx(-.2 * 2 * (4 + 2) / math.sqrt(28) * mass / (mass + 3))
    assert r["models"]["partial"] == r["models"]["paired"]
    assert report["observations"]["missing"] == 1


def test_disable_no_data_absent_teams_and_empty_calendar():
    data = stats_example()
    sparse = dict(data, rows=data["rows"][-1:])
    baseline = stats(sparse, AT)["rows"][0]
    full = stats(data, AT)["rows"][-1]
    # Removing old predictions removes their feedback from the mixture only.
    assert baseline["models"] == full["models"] and baseline["statistics"] == full["statistics"]
    assert baseline["prediction"]["support"] != full["prediction"]["support"]
    no_feedback = deepcopy(data)
    for row in no_feedback["rows"]:
        row.pop("result", None)
    assert baseline == stats(no_feedback, AT)["rows"][-1]
    missing = stats(dict(data, observations=[]), AT)
    for row in missing["rows"]:
        assert row["models"]["partial"] == row["models"]["base"] == row["models"]["paired"]
    for record in data["observations"]:
        record["strength"] = 0
    bypass = stats(data, AT)
    assert bypass["observations"]["disabled"] == 4
    assert bypass["rows"] == missing["rows"]
    data = stats_example()
    data["statistics"]["single_weight"] = 0
    data["rows"][0]["home"] = data["observations"][0]["home"] = None
    data["rows"][1]["away"] = data["observations"][1]["away"] = None
    rows = stats(data, AT)["rows"]
    assert rows[1]["statistics"]["parts"]["shots"]["away"] == [0, 0]
    assert all(r["models"]["paired"] == r["models"]["partial"] for r in rows)


def test_day_order_and_strict_delay_including_timezone_and_zero():
    data = stats_example()
    first = data["observations"][0]
    first["cleared"] = "2024-03-02T16:00:00Z"
    data["observations"] = [first]
    assert stats(data, "2024-03-02T23:59:59+08:00")["observations"]["visible"] == 0
    by_day = stats(data, AT)["rows"]
    assert all(r["models"]["base"] == r["models"]["partial"] for r in by_day[:3])
    assert by_day[3]["models"]["base"] != by_day[3]["models"]["partial"]
    first["cleared"] = "2024-03-02T15:59:59Z"
    assert stats(data, AT)["rows"][2]["models"]["partial"] != by_day[2]["models"]["partial"]
    data = stats_example()
    data["observations"] = data["observations"][:1]
    for part in (data["observations"], data["rows"]):
        part[0]["kickoff"] = "2024-03-01T20:00:00+08:00"
    rows = stats(data, AT)["rows"]
    assert rows[1]["models"]["base"] == rows[1]["models"]["partial"]
    assert rows[2]["models"]["base"] != rows[2]["models"]["partial"]


def test_same_release_uses_pre_batch_means_and_first_available_day():
    data = stats_example()
    a = data["observations"][0]
    a.update(values={"shots": [17, 11]})
    b = {**a, "home": "other", "away": "else", "key": "aa", "values": {"shots": [5, 8]}}
    data["observations"] = [a, b]
    start = stats(data, AT)
    b["key"] = "zz"
    assert stats(data, AT) == start
    assert stats(dict(data, observations=[a]), AT)["rows"][1] == start["rows"][1]
    b["received"] = "2024-03-02T01:30+08:00"
    b.update(home="A", away="B")
    series = stats(data, AT)["rows"][2]
    w = 2 ** (-2 / 30)
    h, v = (12 * 8 + 17 * w) / (8 + w), (10 * 8 + 11 * w) / (8 + w)
    old = 4 / math.sqrt(32)
    new = (5 - h - 8 + v) / math.sqrt(17)
    expected = .2 * (old * w / (w + 3) - (-old + new) * w / (2 * w + 3))
    assert series["statistics"]["shifts"]["paired"] == pytest.approx(expected)


def test_shuffle_and_perturb_future_and_labels():
    data = stats_example()
    orig = stats(data, AT)
    assert stats(dict(data, observations=data["observations"][::-1], rows=data["rows"][::-1]), AT) == orig
    future = data["observations"][2]
    future.update(values={"shots": [22, 2]})
    changed = stats(data, AT)
    assert orig["rows"][:3] == changed["rows"][:3]
    assert orig["rows"][3]["models"] != changed["rows"][3]["models"]
    for row in data["rows"]:
        row.pop("result", None)
    blind = stats(data, AT)
    assert blind["overall"]["scored"] == 0
    for a, b in zip(changed["rows"], blind["rows"]):
        assert a["models"] == b["models"] and a["statistics"] == b["statistics"]


def test_bad_cells_are_local_and_counts_do_not_erase_usable_fields():
    data = stats_example()
    data["statistics"]["metrics"]["corners"] = dict(scale=.3, prior=[5, 5])
    data["observations"][0]["values"] = dict(shots=[10, -8], on_target=[12, 6], corners=[True, 2.5])
    data["observations"] = data["observations"][:1]
    r = stats(data, AT)
    assert r["observations"] == dict(visible=1, single=2, missing=1, paired=0,
                                     invalid_cells=4, disabled=0)
    parts = r["rows"][1]["statistics"]["parts"]
    assert parts["shots"]["away"][1] > 0 and parts["shots"]["home"] == [0, 0]
    assert parts["on_target"]["home"][1] > 0 and parts["on_target"]["away"] == [0, 0]
    assert parts["corners"]["partial"] == 0


def test_extreme_columns_cannot_break_domain():
    data = stats_example()
    data["statistics"]["metrics"] = {"xg": dict(prior=[0, 0], scale=10)}
    data["statistics"].update(clip=.1, max_shift=.02)
    record = data["observations"][0]
    record["values"] = dict(xg=[11.5, 0.0])
    data["observations"] = [record]
    data["rows"][1]["models"]["base"] = [1e-15, .5, .5 - 1e-15]
    r = stats(data, AT)["rows"][1]
    assert r["statistics"]["shifts"]["partial"] == -.02
    assert min(r["models"]["partial"]) >= 1e-15


@pytest.mark.parametrize("change", [
    lambda d: d["observations"][0].update(key="different"),
    lambda d: d["observations"][0].update(league="elsewhere"),
    lambda d: d["observations"][0].update(home="away"),
    lambda d: d["observations"][0].update(kickoff="2024-03-01T17:00Z"),
    lambda d: d["observations"][0].update(received="2024-03-01T22:00"),
    lambda d: d["observations"][0].update(cleared="2024-03-01T20:59+08:00"),
    lambda d: d["observations"].append(d["observations"][1]),
    lambda d: d["observations"][0].update(red=1),
    lambda d: d["observations"][0].update(values={"shots": [1]}),
    lambda d: d["observations"][0].update(values={"mistake": [1, 1]}),
    lambda d: d["rows"][1]["models"].update(partial=[.4, .4, .2]),
    lambda d: d["rows"][0].update(home="A"),
    lambda d: d["statistics"].update(single_weight=1.1),
    lambda d: d["statistics"]["metrics"]["shots"].update(prior=[-1, 1]),
    lambda d: d["policy"].update(reference="paired"),
    lambda d: d["policy"]["priors"].pop("partial"),
])
def test_bad_configuration_or_identity(change):
    data = stats_example()
    change(data)
    with pytest.raises(ValueError):
        stats(data, AT)


def test_commands_keep_new_files_separate(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "scripts/forecast_rolling.py"
    raw, report = tmp_path / "stats.json", tmp_path / "report.json"
    def cli(*args):
        monkeypatch.setattr(sys, "argv", [str(script), *map(str, args)])
        runpy.run_path(str(script), run_name="__main__")
    cli("example", "--stats", "--out", raw)
    original = raw.read_bytes()
    cli("stats", "--input", raw, "--at", AT, "--out", report)
    assert json.loads(report.read_bytes()) == stats(stats_example(), AT)
    with pytest.raises(SystemExit):
        cli("stats", "--input", raw, "--at", AT, "--out", raw)
    assert raw.read_bytes() == original
    with pytest.raises(SystemExit):
        cli("example", "--teams", "--stats", "--out", raw)


@pytest.mark.parametrize("mode", ["stats", "teams", "blend"])
def test_explicit_policy_is_complete_and_excludes_other_sections(tmp_path, mode, monkeypatch):
    from app.rolling_forecast.panel import example, replay
    from app.rolling_forecast.teams import team_example, teams

    base = Path(__file__).resolve().parents[2]
    script = base / "api/scripts/forecast_rolling.py"
    default = json.loads((base / "config/strategy_params.example.json").read_bytes())["ForecastRolling"]
    create, apply = {"stats": (stats_example, stats), "teams": (team_example, teams),
                     "blend": (example, replay)}[mode]
    src, cfg, dst = (tmp_path / f"{k}.json" for k in ("data", "policy", "out"))
    data = create()
    chosen = {k: deepcopy(data[k]) for k in default if k in data}
    for k in chosen:
        assert set(chosen[k]) == set(default[k])
        assert all(v is None for v in default[k].values())
    chosen["policy"]["rate"] = 0.
    expected = apply({**data, **chosen}, AT)

    def call(settings):
        cfg.write_text(json.dumps(settings), encoding="utf-8-sig")
        monkeypatch.setattr(sys, "argv", [str(script), mode, "--input", str(src), "--at", AT,
                                         "--out", str(dst), "--policy", str(cfg)])
        runpy.run_path(str(script), run_name="__main__")

    src.write_text(json.dumps(data), encoding="utf-8")
    for wrong in [None, {}, default, {"ForecastRolling": None}, {"policy": {}}]:
        with pytest.raises(SystemExit):
            call(wrong)
        assert not dst.exists()
    call({"ForecastRolling": {**default, **chosen}, "other": "not-for-export"})
    assert json.loads(dst.read_bytes()) == expected and "not-for-export" not in dst.read_text("utf8")
    dst = tmp_path / "separate.json"
    src.write_text(json.dumps({k: v for k, v in data.items() if k not in chosen}), encoding="utf-8")
    call(chosen)
    assert json.loads(dst.read_bytes()) == expected
