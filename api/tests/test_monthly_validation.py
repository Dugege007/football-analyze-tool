"""FAT-010。无真实库、无私参。合成时钟下复核整批和单月、筛选与两种结算口径。"""
from dataclasses import replace
import json

import pytest

from app import db
from app import monthly_validation as monthly
from app.prediction_evidence import ASOF_VERSION, readonly
from prediction_samples import N4, S2, add_match, command, freeze_day, sample_db

OCT, NOV = "2026-10", "2026-11"
PLAN = monthly.Plan("2026-09", OCT, NOV, S2 + "@" + ASOF_VERSION, N4 + "@" + ASOF_VERSION,
                    ("macau", "crown"), 2)


@pytest.fixture
def conn(tmp_path, monkeypatch):
    c = sample_db(tmp_path, monkeypatch)
    yield c
    c.close()


def freeze(c, *days):
    for day in days:
        freeze_day(c, day)
    c.execute("UPDATE strategy_defs SET created_at='2026-08-01', updated_at='2026-08-01'")
    c.execute("UPDATE odds_asian SET home_water=1.05, away_water=1.04 WHERE book='macau' AND phase='close'")
    c.commit()


def run(start=OCT, end=NOV, *, path=None, ok=True):
    return command("monthly_validation.py", "--db", path or db.DB_PATH, "--train-from", PLAN.train_from,
                   "--test-from", start, "--test-to", end, "--baseline", PLAN.baseline, "--candidate",
                   PLAN.candidate, "--books", "macau,crown", "--min-books", 2, "--details", ok=ok)


def test_cli_batched_equals_single_months_without_future_labels_or_writes(conn, tmp_path):
    for mid, day in enumerate(("2026-08-31", "2026-09-09", "2026-09-30", "2026-09-21",
                               "2026-10-02", "2026-10-31", "2026-11-01"), 1):
        add_match(conn, mid, day)
    conn.execute("UPDATE result_ingest_log SET ingested_at='2026-09-30T16:00:00Z' WHERE match_id=3")
    conn.execute("UPDATE result_ingest_log SET ingested_at='2026-11-01T00:00:00+08:00' WHERE match_id=6")
    conn.execute("DELETE FROM result_ingest_log WHERE match_id=4")
    freeze(conn, "2026-10-02", "2026-10-31", "2026-11-01")
    before = db.DB_PATH.read_bytes()
    both = run()
    assert list(both["months"]) == [OCT, NOV]
    for key, item in both["months"].items():
        single = run(key, key)
        assert item == single["months"][key]
        assert both["design_fingerprint"] == single["design_fingerprint"]
        assert item["training"]["before"] == key + "-01T00:00:00+08:00"
        assert item["training"]["parameter_updates"] == 0
    assert db.DB_PATH.read_bytes() == before
    oct_data, nov_data = both["months"].values()
    assert oct_data["training"]["n_available"] == 1
    assert oct_data["training"]["last_available_at"] == "2026-09-09T22:10:00+08:00"
    assert oct_data["training"]["excluded"] == {"unavailable_at_month_start": 1, "time_unproven": 1}
    assert nov_data["training"]["n_available"] == 3
    assert nov_data["training"]["last_available_at"] == "2026-10-02T22:10:00+08:00"
    assert nov_data["training"]["excluded"] == oct_data["training"]["excluded"]
    assert both["design"]["rules"]["baseline"]["version"] == ASOF_VERSION
    assert both["design"]["rules"]["candidate"]["key"] == N4
    assert not conn.execute("SELECT count(*) FROM strategy_defs WHERE is_default=1").fetchone()[0]
    conn.execute("UPDATE results SET home_goals=0 WHERE match_id=7")
    conn.commit()
    after = run()["months"]
    assert after[OCT] == oct_data
    assert after[NOV]["training"] == nov_data["training"]
    assert after[NOV]["paired"]["forward"]["baseline"]["primary"]["drawdown_units"] == 0
    assert nov_data["paired"]["forward"]["baseline"]["primary"]["drawdown_units"] == 1
    # 改十月标签只改变十月结算和之后可用的标签，不改十月训练。
    conn.execute("UPDATE results SET home_goals=0 WHERE match_id=5")
    later = monthly.compare(conn, PLAN)["months"]
    assert later[OCT]["training"] == oct_data["training"]
    assert later[NOV]["training"]["labels_fingerprint"] != nov_data["training"]["labels_fingerprint"]
    missing = tmp_path / "missing.db"
    assert "unable to open" in run(path=missing, ok=False)
    assert not missing.exists()


def test_population_intersection_markets_and_replay(conn):
    day = "2026-10-10"
    for mid in range(1, 15):
        add_match(conn, mid, day, score=None if mid == 7 else (2, 0), crown=-0.5 if mid == 2 else -0.25,
                  source="5df_hist_asof" if mid == 3 else "5df_live")
    conn.execute("UPDATE matches SET scope='extra' WHERE id=13")
    conn.execute("UPDATE matches SET match_uid='probe:x' WHERE id=14")
    conn.execute("UPDATE matches SET manual_review=1 WHERE id=8")
    conn.execute("UPDATE odds_snapshot SET water_src='tier_midpoint' WHERE match_id=4 AND book='crown' AND point='close'")
    conn.execute("UPDATE odds_snapshot SET channel='real' WHERE match_id=5 AND book='crown' AND point='close'")
    conn.execute("UPDATE odds_snapshot SET target_at='2026-10-10T19:01:00+08:00' WHERE match_id=6 AND book='macau' AND point='close'")
    conn.executescript("""
        CREATE TABLE result_ingest_flags(match_id INT, flag TEXT, resolved_at TEXT);
        INSERT INTO result_ingest_flags VALUES (9,'refund',NULL),(10,'score_conflict',NULL),(1,'cancelled','resolved');
    """)
    freeze(conn, day)
    conn.execute("UPDATE odds_asian SET handicap=0 WHERE match_id=11 AND book='macau' AND phase='close'")
    conn.execute("UPDATE predictions SET produced_at='2026-10-10T19:00:01+08:00' WHERE match_id=12 AND strategy=?", (S2,))
    out = monthly.compare(conn, PLAN, details=True)["months"]
    m = out[OCT]
    assert m["population"] == 12
    assert m["n_missing_market"] == 2 and m["missing_market_rate"] == 0.166667
    assert m["market_issues"] == {"insufficient_books": 1, "missing_macau_close": 1, "settlement_line_mismatch": 1}
    assert m["all"]["baseline"]["n_eligible"] == 4
    assert m["all"]["candidate"]["n_eligible"] == 5
    assert m["all"]["candidate"]["forward"]["n_eligible"] == 4
    pair = m["paired"]
    assert pair["n_eligible"] == 4 and pair["n_excluded"] == 8
    assert pair["exclusions"] == {"baseline=prediction_missing": 1, "insufficient_books": 1,
                                  "missing_macau_close": 1, "no_result": 1, "manual_review": 1,
                                  "result_flag": 2, "settlement_line_mismatch": 1}
    for r in monthly.ROLES:
        forward = pair["forward"][r]
        assert forward["n_eligible"] == pair["replay"][r]["n_eligible"] == 2
        assert forward["hits"] == 1 and forward["coverage"] == 0.5
        assert forward["sample"]["two_consecutive_weeks"] is False
        assert pair["replay"][r]["hits"] == 2
    assert pair["replay"]["candidate"]["limits"]["other_side_replay"] == 1
    assert m["items"][1]["candidate"]["side"] is None
    assert m["items"][2]["paired"] == {"source": "replay"}
    assert m["items"][11]["candidate"]["source"] == "forward"
    assert m["items"][11]["paired"]["source"] == "replay"
    assert out[NOV]["population"] == 0 and out[NOV]["missing_market_rate"] is None
    empty = out[NOV]["paired"]["forward"]["candidate"]
    assert empty["coverage"] is None and empty["sensitivity"]["fallback_rate"] is None
    assert empty["primary"]["drawdown_units"] is None


def test_identical_bets_with_sensitivity_and_different_drawdown(conn):
    days = ("2026-10-04", "2026-10-13", "2026-10-20")
    for mid in (3, 1, 2):
        add_match(conn, mid, days[mid - 1], score=(0, 0) if mid == 2 else (2, 0))
    conn.execute("UPDATE odds_snapshot SET water_away=0.83 WHERE match_id=2 AND book='macau' AND point='close'")
    conn.execute("UPDATE odds_snapshot SET water_src='tier_midpoint' WHERE match_id=1 AND book='macau' AND point='close'")
    freeze(conn, *days)
    conn.execute("UPDATE odds_asian SET away_water=0.83 WHERE match_id=2 AND book='macau' AND phase='close'")
    conn.execute("UPDATE odds_asian SET water_src='tier_midpoint' WHERE match_id=1 AND book='macau' AND phase='close'")
    pair = monthly.compare(conn, PLAN)["months"][OCT]["paired"]["forward"]
    for stats in pair.values():
        a, b = stats["primary"], stats["sensitivity"]
        assert a["hits"] == b["hits"] == 3
        assert a["drawdown_units"] == 1.05 and b["drawdown_units"] == 1.17
        assert b["n_actual_water"] == 2 and b["n_fallback_095"] == 1 and b["fallback_rate"] == 0.333333
        assert b["fallback_reasons"] == {"water_src_not_actual": 1}
        assert stats["sample"]["longest_consecutive_weeks"] == 2
        assert stats["sample"]["coverage_stable"] is None
        assert not any(x in stats for x in ("ranking", "roi", "recommended"))
    conn.execute("UPDATE odds_asian SET away_water=0.8 WHERE match_id=2 AND book='macau' AND phase='close'")
    changed = monthly.compare(conn, PLAN)["months"][OCT]["paired"]["forward"]["baseline"]
    assert changed["primary"] == pair["baseline"]["primary"]
    assert changed["sensitivity"]["fallback_reasons"]["projection_mismatch"] == 1
    assert changed["sensitivity"]["drawdown_units"] == 1.05


def test_version_evidence_and_registration_boundary(conn):
    add_match(conn, 1, "2026-10-02")
    add_match(conn, 2, "2026-11-02")
    freeze(conn, "2026-10-02", "2026-11-02")
    conn.execute("UPDATE strategy_defs SET updated_at='2026-09-30 16:00:00' WHERE strategy_key=?", (S2,))
    metrics = monthly.compare(conn, PLAN)["months"]
    assert metrics[OCT]["paired"]["replay"]["baseline"]["limits"] == {"no_pretest_config": 1}
    assert metrics[NOV]["paired"]["forward"]["baseline"]["n_eligible"] == 1
    original = conn.execute("SELECT rationale_json FROM predictions WHERE match_id=1 AND strategy=?", (N4,)).fetchone()[0]
    for field, reason in (("version", "version_mismatch"), ("config_fingerprint", "config_mismatch"),
                          ("direction", "input_mismatch")):
        rationale = json.loads(original)
        rationale[-1]["decision_evidence"][field] = "different"
        conn.execute("UPDATE predictions SET rationale_json=? WHERE match_id=1 AND strategy=?", (json.dumps(rationale), N4))
        assert monthly.compare(conn, PLAN)["months"][OCT]["all"]["candidate"]["exclusions"] == {reason: 1}
    conn.execute("UPDATE predictions SET rationale_json='[]' WHERE match_id=1 AND strategy=?", (N4,))
    assert monthly.compare(conn, PLAN)["months"][OCT]["all"]["candidate"]["exclusions"] == {"version_missing": 1}
    conn.execute("UPDATE strategy_defs SET config_json='{}' WHERE strategy_key=?", (S2,))
    with pytest.raises(ValueError, match="指纹不符"):
        monthly.compare(conn, PLAN)


def test_sample_checks_do_not_pool_branches_or_skip_weeks():
    entries = [{"match": {"jingcai_date": "2026-10-06" if i < 30 else "2026-10-20"},
                "side": "主" if i < 35 else None, "branch": "a" if i < 20 else "b"} for i in range(50)]
    checks = monthly._sample_checks(entries)
    assert checks["weeks_observed"] == 2 and checks["longest_consecutive_weeks"] == 1
    assert not checks["two_consecutive_weeks"]
    a, b = checks["branches"].values()
    assert a["l0_sample"] and not b["l0_sample"]
    assert a["coverage"] == 0.4 and b["coverage"] == 0.3
    assert a["weekly"][1]["hits"] == 0
    more = monthly._sample_checks(entries * 5)["branches"]
    assert more["a"]["l1_hits"] and not more["b"]["l1_hits"]
    assert not more["a"]["l2_hits"]


@pytest.mark.parametrize("overrides", [
    {"test_from": "2026-9"}, {"test_to": "2026-13"}, {"train_from": OCT}, {"test_to": "2026-09"},
    {"books": ("macau", "macau")}, {"books": ("macau", "avg")}, {"books": ("crown", "pinnacle")},
    {"min_books": 1}, {"min_books": 3}, {"candidate": S2 + "@v0"},
])
def test_invalid_plan(overrides):
    with pytest.raises(ValueError):
        replace(PLAN, **overrides).validate()


def test_unsupported_definition_and_calendar_rollover(conn):
    add_match(conn, 1, "2026-10-05")
    freeze(conn, "2026-10-05")
    with pytest.raises(ValueError, match="找不到"):
        monthly.compare(conn, replace(PLAN, candidate=N4 + "@unregistered"))
    with pytest.raises(ValueError, match="方案须指定"):
        monthly.compare(conn, replace(PLAN, candidate=N4))
    plan = replace(PLAN, test_from="2026-12", test_to="2027-01")
    ro = readonly(db.DB_PATH)
    try:
        report = monthly.compare(ro, plan)
        assert list(report["months"]) == ["2026-12", "2027-01"]
        assert report["months"]["2026-12"]["test_before"] == "2027-01-01"
        assert "items" not in report["months"]["2026-12"]
        assert ro.total_changes == 0
    finally:
        ro.close()


def test_frozen_close_protects_against_joint_edits(conn):
    add_match(conn, 1, "2026-10-02")
    freeze(conn, "2026-10-02")

    def month():
        return monthly.compare(conn, PLAN, details=True)["months"][OCT]

    old = month()["paired"]["forward"]
    conn.execute("UPDATE odds_snapshot SET water_away=0.75 WHERE book='macau' AND point='close'")
    conn.execute("UPDATE odds_asian SET away_water=0.75 WHERE book='macau' AND phase='close'")
    now = month()["paired"]["forward"]
    for role in monthly.ROLES:
        assert old[role]["primary"] == now[role]["primary"]
        assert now[role]["sensitivity"]["fallback_reasons"] == {"frozen_water_mismatch": 1}
    conn.execute("UPDATE odds_snapshot SET line=-1.0 WHERE book='macau' AND point='close'")
    conn.execute("UPDATE odds_asian SET handicap=1.0 WHERE book='macau' AND phase='close'")
    changed = month()
    # S2 使用了临盘，N4 只用初盘。仍可评估后者，不能把当前临盘冒充冻结临盘。
    assert changed["all"]["baseline"]["exclusions"] == {"frozen_close_mismatch": 1}
    assert changed["all"]["candidate"]["n_eligible"] == 1
    assert changed["paired"]["n_eligible"] == 0
