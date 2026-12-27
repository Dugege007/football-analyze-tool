"""按已存缓存行重开历史。仅用临时库，绝不重跑历史结算。"""
import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import app


@pytest.fixture
def history(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "runs.db")
    monkeypatch.setattr(db, "READONLY", False)
    conn = db.connect()
    try:
        db.apply_schema(conn)
        conn.execute("INSERT INTO strategy_defs(id, strategy_key, version) VALUES (1, 'TEST', 'one')")
        conn.commit()
        with TestClient(app) as client:
            yield conn, client
    finally:
        conn.close()


def populate(conn, count):
    rows = [(i, f'2026-11-07|{i}') for i in range(1, count + 1)]
    conn.executemany("""
        INSERT INTO matches(id, match_uid, jingcai_date, jc_id, jc_no, home_team, away_team)
        VALUES (?, ?, '2026-11-07', 'test' || ?1, ?1, '甲', '乙')
    """, rows)
    conn.execute("""
        INSERT INTO strategy_validation_runs(id, strategy_def_id, status, summary_json)
        VALUES (1, 1, 'ok', ?)
    """, (json.dumps({"cache_rows": count, "n": count, "pnl_amount": round(count * -0.31, 2),
                      "pnl_units": round(count * -0.123456, 6)}),))
    conn.executemany("""
        INSERT INTO strategy_validation_cache(id, run_id, match_id, market, pnl_units, metrics_json)
        VALUES (?, 1, ?, 'ah', -0.123456, '{"pnl_amount":-0.31}')
    """, ((2 * i, count + 1 - i) for i, _ in rows))
    conn.commit()


@pytest.mark.parametrize("count,limit", [(501, 500), (5001, 5000)])
def test_full_ledger_and_readonly(history, count, limit, monkeypatch):
    conn, client = history
    populate(conn, count)
    before = db.DB_PATH.read_bytes()
    monkeypatch.setattr(db, "READONLY", True)
    assert client.post("/strategies/1/validate", json={}).status_code == 403
    assert client.post("/strategies/compare", json={"strategy_ids": [1]}).status_code == 403
    url = "/strategies/runs/1"
    run = client.get(url).json()
    first = client.get(url + "/cache", params={} if limit == 500 else {"limit": limit}).json()
    second = client.get(url + "/cache", params={"limit": limit, "offset": limit}).json()
    assert first["items"][-1]["id"] == limit * 2
    assert len(second["items"]) == 1 and second["items"][0]["id"] == count * 2
    assert first["next_offset"] == second["offset"] == first["count"] == limit
    assert first["total"] == second["total"] == count and second["next_offset"] is None
    rows = first["items"] + second["items"]
    assert [r["id"] for r in rows] == list(range(2, 2 * count + 1, 2))
    for key, values in [
        ("pnl_amount", (r["metrics"]["pnl_amount"] for r in rows)),
        ("pnl_units", (r["pnl_units"] for r in rows)),
    ]:
        assert sum(Decimal(str(x)) for x in values) == Decimal(str(run["summary"][key]))
    assert db.DB_PATH.read_bytes() == before


def test_old_run_missing_fields_and_bounds(history):
    conn, client = history
    populate(conn, 1)
    conn.execute("UPDATE strategy_validation_runs SET summary_json='{}'")
    conn.execute("UPDATE strategy_validation_cache SET metrics_json=NULL, pnl_units=NULL")
    conn.commit()
    url = "/strategies/runs/1"
    run = client.get(url).json()
    assert run["strategy_version"] == "one" and run["version_source"] == "definition"
    assert run["stored_summary_fields"] == []
    old = client.get(url + "/cache").json()["items"][0]
    assert old["pnl_units"] is None and "pnl_amount" not in old["metrics"]
    beyond = client.get(url + "/cache?offset=5").json()
    assert beyond["total"] == 1 and beyond["items"] == [] and beyond["next_offset"] is None
    for query in ["offset=-1", "limit=0", "limit=5001"]:
        assert client.get(url + "/cache?" + query).status_code == 422
    for suffix in ["", "/cache"]:
        assert client.get("/strategies/runs/999" + suffix).status_code == 404
        assert client.get("/strategies/runs/0" + suffix).status_code == 422


def test_pinned_history_survives_new_quote_and_definition_edit(history):
    conn, client = history
    conn.executescript("""
        INSERT INTO matches(id, match_uid, jingcai_date, jc_id, jc_no, home_team, away_team)
            VALUES (1, '2026-11-07|六001', '2026-11-07', '六001', 1, '甲', '乙');
        INSERT INTO results(match_id, home_goals, away_goals) VALUES (1, 2, 0);
        INSERT INTO predictions(match_id, strategy, direction, stake, settle_book, rationale_json)
            VALUES (1, 'TEST', '主', 1, 'macau_close', '[]');
        INSERT INTO odds_asian(match_id, book, phase, handicap, home_water, away_water, water_src)
            VALUES (1, 'macau', 'close', 0.5, 0.80, 1.05, 'actual');
    """)
    run = client.post("/strategies/1/validate", json={"params": {"data_rev": "pinned"}}).json()
    url = f"/strategies/runs/{run['id']}"
    original = client.get(url).json()
    cache = client.get(url + "/cache").json()
    conn.executescript("""
        INSERT INTO odds_asian(match_id, book, phase, handicap, home_water, away_water, water_src)
            VALUES (1, 'pinnacle', 'close', 2.5, 0.92, 0.98, 'actual');
        UPDATE strategy_defs SET version='two';
    """)
    assert client.get(url).json() == original
    assert original["strategy_version"] == "one" and original["version_source"] == "summary"
    assert original["summary"]["data_rev_source"] == "explicit"
    assert client.get(url + "/cache").json() == cache
    assert cache["items"][0]["metrics"]["pnl_amount"] == original["summary"]["pnl_amount"] == 47.5
    assert conn.execute("SELECT COUNT(*) FROM strategy_validation_runs").fetchone()[0] == 1
