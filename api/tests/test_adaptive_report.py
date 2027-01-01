"""The history report is replayable, paired and off by default."""
import json
import math
import runpy
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from app.adaptive_forecast.demo import example
from app.adaptive_forecast.report import loss, metric, paired, study
from app.forecast_lab.schema import encode

CLI = Path(__file__).parents[1] / "scripts/forecast_adaptive.py"


def run_cli(monkeypatch, *args):
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "argv", [str(CLI), *map(str, args)])
    runpy.run_path(str(CLI), run_name="__main__")


def test_demo_replays_after_save_and_reload_and_keeps_old_file(monkeypatch, tmp_path):
    target, a, b = [tmp_path / (k + ".json") for k in ("demo", "a", "b")]
    run_cli(monkeypatch, "--example", "--out", target)
    run_cli(monkeypatch, "--input", target, "--out", a)
    run_cli(monkeypatch, "--demo", "--out", b)
    assert a.read_bytes() == b.read_bytes()
    doc = json.loads(b.read_text("utf-8"))
    assert doc["schema"] == "forecast-adaptive/1" and doc["mode"] == "demo"
    assert not doc["eligible"] and doc["grace"] == 0
    assert doc["evaluation"]["overall"]["scored"] == 11
    assert set(doc["evaluation"]["breakdown"]["month"]) == {"2024-01", "2024-02"}
    assert len(doc["rows"][2]["result"]["versions"]) == 2
    saved = target.read_bytes()
    with pytest.raises(SystemExit, match="choose a new"):
        run_cli(monkeypatch, "--demo", "--out", target)
    assert target.read_bytes() == saved


@pytest.mark.parametrize("payload", ['{"mode":"history","mode":"live"}', '{"rows":[NaN]}', '[]', 'null'])
def test_malformed_or_wrong_mode_does_not_create_output(payload, tmp_path, monkeypatch):
    src = tmp_path/"bad.json"
    src.write_text(payload)
    result = tmp_path/"out.json"
    with pytest.raises(SystemExit):
        run_cli(monkeypatch, "--input", src, "--out", result)
    assert not result.exists()


def test_old_file_policy_and_separate_supplements(monkeypatch, tmp_path):
    src, policy, extra, report = [tmp_path / (k+".json") for k in ("src", "policy", "extra", "report")]
    data = example()
    policy.write_text(encode(data.pop("params")), encoding="utf-8")
    extra.write_text(encode(data.pop("supplements")[0]), encoding="utf-8")
    data.pop("schema")
    data.update(mode="history", params={"weights": [0, 1]})
    src.write_text(encode(data), encoding="utf-8")
    with pytest.raises(SystemExit, match="policy required"):
        run_cli(monkeypatch, "--input", src, "--out", report)
    run_cli(monkeypatch, "--input", src, "--policy", policy, "--supplement", extra,
            "--grace-minutes", 5, "--out", report)
    actual = json.loads(report.read_bytes())
    assert actual["mode"] == "history"
    assert actual["policy"]["weights"] == [0, .5, 1]
    assert actual["evaluation"]["overall"]["late"] == 1
    assert actual["evaluation"]["overall"]["routes"]["estimate"] == 2
    assert actual["rows"][8]["evidence"]["sources"][0]["late"]
    assert not actual["eligible"]


def test_explicit_policy_section_is_isolated_and_never_falls_back(monkeypatch, tmp_path):
    src, a, b = [tmp_path / (k + ".json") for k in ("config", "a", "b")]
    config = CLI.parents[2] / "config" / "strategy_params.example.json"
    template = json.loads(config.read_bytes())["ForecastAdaptive"]
    params = example()["params"]
    assert set(template) == set(params) and all(v is None for v in template.values())
    for invalid in (template, None):
        src.write_text(encode({"ForecastAdaptive": invalid}), encoding="utf-8")
        with pytest.raises(SystemExit):
            run_cli(monkeypatch, "--demo", "--policy", src, "--out", a)
        assert not a.exists()
    src.write_text(encode({"ForecastAdaptive": params, "unrelated": "omit-me"}), encoding="utf-8")
    run_cli(monkeypatch, "--demo", "--policy", src, "--out", a)
    run_cli(monkeypatch, "--demo", "--out", b)
    assert a.read_bytes() == b.read_bytes() and b"omit-me" not in a.read_bytes()


def test_future_extension_preserves_all_earlier_decisions_and_as_of_versions():
    data = example()
    before = deepcopy(data)
    before["rows"] = before["rows"][:5]
    before["supplements"] = []
    left, right = study(before), study(data)
    assert left["days"] == right["days"][:5]
    assert left["rows"][2]["result"]["kind"] == "single"
    assert right["rows"][2]["result"]["kind"] == "verified"
    for a, b in zip(left["rows"], right["rows"]):
        for k in set(a) - {"result", "loss"}:
            assert a[k] == b[k]
    assert left["source"] != right["source"]


def test_error_means_exclude_pending_and_pair_the_same_rows():
    report = study(example())
    overall = report["evaluation"]["overall"]["three"]
    d = overall["adaptive"]["vs_market"]
    scores = [r["loss"]["three"] for r in report["rows"] if "market" in r["loss"].get("three", {})]
    assert d["common"] == len(scores)
    assert d["new"] == overall["adaptive"]["n"] - len(scores)
    assert d["lost"] == 0 and overall["adaptive"]["coverage"] == overall["adaptive"]["n"] + 1
    for name in ("nll", "brier"):
        assert d[name] == pytest.approx(sum(s["adaptive"][name]-s["market"][name] for s in scores)/len(scores))
    grid = report["evaluation"]["verified_grid"]["global"]
    assert grid[0]["vs_zero"]["nll"] == 0 and grid[-1]["weight"] == "learned"
    assert grid[0]["n"] == report["evaluation"]["overall"]["labels"]["verified"]


def test_infinite_losses_and_no_overlap_do_not_fake_improvement():
    a, b = loss([0, 1, 0], 0), loss([.5, .5, 0], 0)
    assert metric([a, b]) == dict(infinite=1, n=2, nll=None, brier=1.25)
    assert b["nll"] == math.log(2)
    assert paired({"a": a}, {"a": b})["nll"] is None
    assert paired({"a": b}, {"b": b}) == dict(nll=None, brier=None, common=0, new=1, lost=1)


def test_history_without_results_and_posthoc_only_evaluation():
    data = example()
    for row in data["rows"]:
        row["result"] = None
    data["supplements"][0]["results"] = []
    a = study(data)
    assert not a["evaluation"]["overall"]["scored"] and not a["evaluation"]["verified_grid"]
    r = deepcopy(example()["rows"][0]["result"])
    del r["cleared"]
    data["rows"][0]["result"] = dict(r, kind="review")
    b = study(data)
    assert a["days"] == b["days"]
    assert b["evaluation"]["overall"]["scored"] == 1
    assert a["rows"][1:] == b["rows"][1:]


def test_mismatched_results_go_to_quarantine():
    data = example()
    data["supplements"][0]["results"][0]["fixture"] = "other"
    doc = study(data)
    assert doc["rejected"][0]["reason"] == "result_identity"
    assert doc["rows"][2]["result"]["kind"] == "single"
    with pytest.raises(ValueError, match="offline"):
        study(dict(data, mode="live"))


def test_retrospective_names_are_display_only():
    data = example()
    game = data["rows"][0]
    labels = dict(key=game["key"], fixture=game["fixture"], kickoff=game["kickoff"],
                  home="North", away="South", league="Cup")
    a, b = study(data), study(data, display=[labels])
    assert a["manifest"]["schedule"] == b["manifest"]["schedule"]
    assert a["evaluation"] == b["evaluation"] and a["days"] == b["days"]
    assert b["rows"][0].pop("display")["home"] == "North" and a["rows"] == b["rows"]
    with pytest.raises(ValueError, match="display identity"):
        study(data, display=[dict(labels, fixture="another")])
    with pytest.raises(ValueError, match="display identity"):
        study(data, display=[labels, labels])


def test_partial_prices_learn_from_unsettled_prior_days_only():
    data = example()
    r = data["rows"]
    a, b = r[1:3]
    a["result"] = None
    a["quote"]["odds"] = {"bet365": [2., 3.1, 4.]}
    b["quote"]["odds"] = {"bet365": [2., 3.1, None]}
    doc = study(data)
    x, y = doc["rows"][1:3]
    assert y["route"] == "estimate" and y["three"]["estimate"] == pytest.approx(x["three"]["market"])
    assert y["evidence"]["sources"][0]["price_history"] < 1
    for row in r[3:]:
        row["quote"] = None
    assert study(data)["rows"][2] == y


def test_lab_quote_projection_preserves_identity_and_cannot_read_scores(monkeypatch, tmp_path):
    from app.adaptive_forecast.evidence import lab_prices
    data = example()
    row = data["rows"][1]
    batch = dict(row["quote"], home=row["home"], away=row["away"], revision=0,
                 odds={"jc": [2.5, 3., 3.]})
    record = dict(row, revision=0, quote=batch, mode="demo", cut=row["day"]+"T17:30+08:00")
    lab = dict(schema="forecast-lab/1", mode="demo", rows=[record, dict(record, key="other")])
    ok, notes = lab_prices(data, lab)
    assert len(ok["quotes"]) == 1 and not ok["results"] and notes[0]["reason"] == "outside_schedule"
    record.update(models={"bogus": 1}, goals=[15, 0], status="confirmed")
    assert lab_prices(data, lab) == (ok, notes)
    path = tmp_path / "workbench.json"
    path.write_text(encode(lab), encoding="utf8")
    out = tmp_path / "new.json"
    run_cli(monkeypatch, "--demo", "--lab-prices", path, "--out", out)
    doc = json.loads(out.read_bytes())
    assert len(doc["rows"][1]["evidence"]["sources"]) == 3
    assert doc["rows"][1]["result"]["goals"] == row["result"]["goals"]
    assert doc["omissions"] == notes
    with pytest.raises(ValueError, match="incompatible"):
        lab_prices(data, dict(lab, mode="history"))
    for field, value in (("revision", 1), ("home","other"), ("received", record["cut"])):
        original = batch[field]
        batch[field] = value
        assert not lab_prices(data, lab)[0]["quotes"]
        batch[field] = original


def test_unclocked_batch_is_quarantined_not_a_rejection_of_its_game():
    data = example()
    row = data["rows"][1]
    del row["quote"]["received"]
    data["rows"][0].pop("quote")
    data["rows"][-1].pop("result")
    q = deepcopy(data["supplements"][0]["quotes"][0])
    del q["received"]
    data["supplements"][0]["quotes"].extend([q, dict(q, fixture="absent")])
    doc = study(data)
    assert doc["rejected"][0]["digest"] is None
    assert doc["rows"][1]["evidence"]["notes"] == ["proof_unavailable"]
    assert not doc["rows"][1]["evidence"]["sources"] and doc["rows"][1]["loss"]
    assert doc["rows"][5]["route"] == "estimate" and "proof_unavailable" in doc["rows"][5]["evidence"]["notes"]
    assert len(doc["rows"]) == len(data["rows"])


def test_unclocked_review_can_grade_but_cannot_train():
    data = example()
    r = data["rows"][1]
    item = r.pop("result")
    expected = study(data)
    r["result"] = dict(item, received=None, kind="review")
    doc = study(data)
    assert doc["days"] == expected["days"] and doc["rows"][2:] == expected["rows"][2:]
    assert doc["rows"][1]["loss"] and doc["rows"][1]["result"]["versions"][0]["received"] is None
    data["supplements"][0]["results"].append(dict(r["result"], goals=[9, 1]))
    assert study(data)["rows"][1]["result"]["kind"] == "conflict"
    del r["result"]["received"]
    r["result"]["kind"] = "single"
    with pytest.raises(ValueError, match="clock"):
        study(data)
