"""合成库回归：补盘、修分及同注单对照，不连接正式库。"""
import json

import pytest
from fastapi.testclient import TestClient

from app import backtest as bt
from app import db
from app.main import app


@pytest.fixture
def sample(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "compare.db")
    monkeypatch.setattr(db, "READONLY", False)
    conn = db.connect()
    try:
        db.apply_schema(conn)
        conn.executescript("""
            INSERT INTO import_batches(source_file) VALUES ('sample');
            INSERT INTO matches(id, match_uid, jingcai_date, jc_id, jc_no, home_team, away_team)
                VALUES (1, '2026-11-07|六001', '2026-11-07', '六001', 1, '甲', '乙');
            INSERT INTO results(match_id, home_goals, away_goals) VALUES (1, 2, 0);
            INSERT INTO strategy_defs(id, strategy_key, version) VALUES (1, 'SAMPLE', '1');
            INSERT INTO predictions(match_id, strategy, direction, stake, settle_book, rationale_json)
                VALUES (1, 'SAMPLE', '主', 1, 'macau_close', '[]');
            INSERT INTO odds_asian(match_id, book, phase, handicap, home_water, away_water, water_src)
                VALUES (1, 'macau', 'close', 0.5, 0.80, 1.05, 'actual');
        """)
        with TestClient(app) as client:
            yield conn, client
    finally:
        conn.close()


def compare(client, **options):
    response = client.post("/strategies/compare", json={
        "strategy_ids": [1], "include_stack": True, **options,
    })
    assert response.status_code == 200, response.text
    return response.json()


def test_late_pinnacle_reprices_default_but_preserves_macau_and_old_run(sample):
    conn, client = sample
    original = compare(client)["items"][0]
    macau = compare(client, settle_book="macau_close")["items"][0]
    assert original["series"]["pnl"][0] > 0
    assert compare(client)["items"][0]["reused"] is True
    conn.execute("""
        INSERT INTO odds_asian(match_id, book, phase, handicap, home_water, away_water, water_src)
        VALUES (1, 'pinnacle', 'close', 2.5, 0.92, 0.98, 'actual')
    """)
    conn.commit()

    assert compare(client, auto_validate=False)["items"][0]["status"] == "missing_run"
    updated = compare(client)
    item = updated["items"][0]
    assert item["run_id"] != original["run_id"] and item["reused"] is False
    assert item["series"]["pnl"] == updated["stack"]["series"]["pnl"]
    assert item["series"]["pnl"][0] < 0
    assert item["summary"]["data_rev"] == updated["stack"]["data_rev_by_strategy"]["SAMPLE"]
    assert compare(client, settle_book="macau_close")["items"][0]["run_id"] == macau["run_id"]
    assert conn.execute("SELECT settle_book FROM predictions").fetchone()[0] == "macau_close"
    conn.execute("DELETE FROM odds_asian WHERE book='pinnacle'")
    conn.commit()
    assert compare(client)["items"][0]["run_id"] == original["run_id"]


@pytest.mark.parametrize("change", [
    "UPDATE results SET home_goals=0",
    "UPDATE odds_asian SET handicap=2.5",
    "UPDATE odds_asian SET home_water=1.10",
])
def test_in_place_correction_invalidates_validation(sample, change):
    conn, client = sample

    def validate():
        response = client.post("/strategies/1/validate", json={"settlement_version": bt.SETTLEMENT_MACAU_ACTUAL})
        assert response.status_code == 202, response.text
        return response.json()

    before = validate()
    conn.execute(change)
    conn.commit()
    after = validate()
    assert after["data_rev"] != before["data_rev"]
    assert after["reused"] is False
    assert validate()["reused"] is True


def test_evaluability_change_and_manual_revision(sample):
    conn, client = sample
    before = compare(client)["items"][0]
    pinned = compare(client, params={"data_rev": "control"})["items"][0]
    reason = [{"feature_snapshot": {"evaluable": False, "not_evaluable_reason": "model_insufficient"}}]
    conn.execute("UPDATE predictions SET rationale_json=?", (json.dumps(reason),))
    conn.commit()
    current = compare(client)["items"][0]
    assert current["run_id"] != before["run_id"]
    assert current["summary"]["n_not_evaluable"] == 1
    assert compare(client, params={"data_rev": "control"})["items"][0]["run_id"] == pinned["run_id"]


def test_settlement_override_and_separate_sensitivity(sample):
    _, client = sample
    default = compare(client, settle_book="macau_close", include_settlement_sensitivity=True)
    actual = compare(client, settle_book="macau_close", settlement_version=bt.SETTLEMENT_MACAU_ACTUAL)
    assert default["stack"]["settlement_version"] == bt.SETTLEMENT_VERSION
    assert actual["stack"]["settlement_version"] == bt.SETTLEMENT_MACAU_ACTUAL
    for result in (default, actual, default["sensitivity"]):
        assert result["items"][0]["series"]["pnl"] == result["stack"]["series"]["pnl"]
    assert default["stack"]["series"]["pnl"] != actual["stack"]["series"]["pnl"]
    assert default["sensitivity"]["stack"]["series"]["pnl"] == actual["stack"]["series"]["pnl"]
    assert compare(client, settle_book="macau_close", params={
        "settlement_version": bt.SETTLEMENT_MACAU_ACTUAL,
    })["items"][0]["run_id"] == actual["items"][0]["run_id"]
