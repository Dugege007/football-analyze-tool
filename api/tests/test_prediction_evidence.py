"""FAT-009：重放只改变一个条件，既要有不变的反例，也要能检出截止前变化。"""
import csv
from datetime import datetime
import json

from fastapi.testclient import TestClient
import pytest

from app import db, prediction_evidence as evidence
from app.main import app
from prediction_samples import N4, S2, add_match, command, freeze_day, sample_db, shadow

DAY = "2026-11-07"
NOW = datetime.fromisoformat(DAY + "T18:59:00+08:00")
GEN = "generate_shadow_s2n4_v2.py"
CSV = "ingest_predictions_cffxdj5v3.py"
AUDIT = "audit_prediction_timing.py"


@pytest.fixture
def sample(tmp_path, monkeypatch):
    conn = sample_db(tmp_path, monkeypatch)
    try:
        add_match(conn, 1, DAY)
        yield conn
    finally:
        conn.close()


@pytest.mark.parametrize("time,cap,rule", [
    ("00:00", 21, "22:00"), ("11:30", 21, "22:00"), ("11:31", 7, "22:00"), ("12:00", 8, "22:00"),
])
def test_early_boundary_and_actual_result_clock(time, cap, rule):
    row = {"jingcai_date": DAY, "jc_id": "六001", "kickoff_at": f"2026-11-08T{time}:00+08:00"}
    clock = evidence.decision_clock(row)
    assert clock["natural_date"] == "2026-11-08" and clock["history_cutoff_hour"] == cap
    assert clock["decision_at"] == f"{DAY}T{rule}:00+08:00"
    assert not evidence.history_allowed(clock, DAY, "2026-11-08T00:10:00+08:00", "2026-11-08T02:00:00+08:00")
    assert not evidence.history_allowed(clock, DAY, DAY+"T05:00:00+08:00", DAY+"T22:00:01+08:00")
    assert evidence.history_allowed(clock, DAY, DAY+"T06:00:00+08:00", DAY+"T14:00:00Z")
    assert evidence.history_allowed(clock, DAY, DAY+"T09:00:00+08:00", DAY+"T12:00:00+08:00") == (cap >= 9)
    if time == "11:31":
        assert evidence.decision_clock(dict(row, jc_id=None))["decision_at"] == "2026-11-08T10:31:00+08:00"
    guess = evidence.decision_clock({"jingcai_date": DAY, "kickoff_hour": 11})
    assert guess["history_cutoff_hour"] == 21 and guess["time_inferred"]


def test_announcement_boundary():
    m = dict(jingcai_date=DAY, kickoff_original=DAY+"T20:00:00+08:00", kickoff_actual=DAY+"T21:00:00+08:00")
    for announcement, deadline in [(None, "19"), ("19:00:01", "19"), ("19:00:00", "20")]:
        if announcement:
            m["postponed_announced_at"] = DAY+"T"+announcement+"+08:00"
        clock = evidence.decision_clock(m)
        assert clock["decision_at"] == DAY+"T"+deadline+":00:00+08:00"


def test_cutoff_counterfactual_and_frozen_cache(sample):
    conn = sample
    original = freeze_day(conn, DAY)
    assert original[S2]["rows"][0]["direction"] == "客"
    with TestClient(app) as client:
        def validate():
            sid = conn.execute("SELECT id FROM strategy_defs WHERE strategy_key=?", (S2,)).fetchone()[0]
            run = client.post(f"/strategies/{sid}/validate", json={"settle_book": "macau_close"})
            assert run.status_code == 202, run.text
            return run.json()
        before = validate()
        endpoint = f"/strategies/runs/{before['id']}/cache"
        first = client.get(endpoint).json()["items"][0]
        proof = first["metrics"]["timing"]
        assert proof["classification"] == "forward" and not proof["issues"]
        assert proof["evidence"]["weights"] == {}
        assert proof == client.get("/matches/1/prediction", params={"strategy": S2}).json()["timing"]
        conn.executescript("""
            UPDATE results SET home_goals=0, away_goals=3;
            UPDATE matches SET kickoff_original=kickoff_at,kickoff_actual='2026-11-07T23:00:00+08:00',
                   postponed_announced_at='2026-11-07T20:30:00+08:00';
            UPDATE odds_asian SET handicap=3.5 WHERE book='crown';
            INSERT INTO odds_snapshot(match_id, book, channel, market, point, line, recorded_at)
                 VALUES(1,'macau','actual','asian','t1',3.5,'2026-11-07T19:01:00+08:00');
        """)
        # 未公布的改期、赛果和另一通道报价均不改变特征、方向和权重。
        assert shadow.build_asof(conn, NOW) == original
        conn.execute("UPDATE matches SET kickoff_actual=kickoff_at")
        conn.commit()
        assert before["summary"]["pnl_amount"] < 0 < validate()["summary"]["pnl_amount"]
        conn.execute("UPDATE odds_snapshot SET line=-1.0 WHERE book='crown' AND point='open'")
        conn.commit()
        new = shadow.build_asof(conn, NOW)
        for key in (S2, N4):
            assert new[key]["rows"][0]["direction"] == "主"
            assert new[key]["rows"][0]["rationale_json"] != original[key]["rows"][0]["rationale_json"]
        assert client.get(endpoint).json()["items"][0] == first


@pytest.mark.parametrize("field, value", [
    ("recorded_at", DAY+"T19:00:01+08:00"), ("recorded_at", None), ("recorded_at", "bad"),
    ("target_at", DAY+"T20:00:00+08:00"), ("fetched_at", DAY+"T19:01:00+08:00"),
    ("water_src", "tier_midpoint"), ("features_ok", False),
])
def test_invalid_close_does_not_leak_into_s2_or_disable_n4(sample, field, value):
    conn = sample
    if field in {"fetched_at", "features_ok"}:
        conn.execute("UPDATE odds_snapshot SET extras_json=json_set(extras_json,?,json(?)) "
                     "WHERE book='crown' AND point='close'", ("$."+field, json.dumps(value)))
    else:
        conn.execute(f"UPDATE odds_snapshot SET {field}=? WHERE book='crown' AND point='close'", (value,))
    out = shadow.build_asof(conn, datetime.fromisoformat(DAY + "T22:00:00+08:00"))
    assert not out[S2]["rows"] and 1 in out[S2]["excluded"]
    assert len(out[N4]["rows"]) == 1


def test_readonly_audit_only_accepts_complete_original_evidence(sample):
    conn = sample
    add_match(conn, 2, DAY, source="5df_hist_asof")
    add_match(conn, 3, DAY)
    add_match(conn, 4, DAY)
    freeze_day(conn, DAY)
    conn.executescript("""
        DELETE FROM result_ingest_log WHERE match_id=3;
        UPDATE predictions SET direction='主' WHERE match_id=4;
    """)
    before = db.DB_PATH.read_bytes()
    report = command(AUDIT, "--db", db.DB_PATH, "--from", DAY, "--to", DAY, "--strategy", S2)
    assert report["forward"] == 1 and report["replay"] == 3
    _, late, missing, conflict = report["items"]
    assert "not_original_capture" in late["issues"]
    assert "result_time_unproven" in missing["issues"]
    assert "input_mismatch" in conflict["issues"]
    assert db.DB_PATH.read_bytes() == before


def test_csv_append_conflict_duplicate_and_reimport(sample, tmp_path):
    path = tmp_path / "input.csv"

    def write(side):
        with path.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["日期", "竞彩编号", "建议方向", "month", "dir_sum(5)", "strategy_version"])
            w.writerow([DAY, "六001", side, "2611", 3, "v3-sample"])
            w.writerow([DAY, "六001", side, "2611", 3, "v3-sample"])
            w.writerow([DAY, "六002", side, "2611", 3, "v3-sample"])

    def run(*args):
        return command(CSV, "--csv", path, "--db", db.DB_PATH, "--months", "2611", *args)

    write("主")
    stats = run()
    assert stats["inserted"] == stats["unmatched"] == stats["duplicate_inputs"] == 1
    before = db.DB_PATH.read_bytes()
    write("客")
    for flags in ([], ["--skip-existing"], ["--reimport", "--dry-run"]):
        report = run(*flags)
        assert report["conflicts"] == 1 and report["conflict_ids"] == [1]
        assert report["reimported"] == int("--reimport" in flags)
        assert db.DB_PATH.read_bytes() == before
    with TestClient(app) as client:
        original = client.get("/matches/1/prediction").json()
        assert original["direction"] == "主" and original["rationale"] == ["dir_sum=3"]
        assert original["timing"]["classification"] == "replay"
        assert original["timing"]["evidence"]["prediction_at"] is None
        assert run("--reimport")["reimported"] == 1
        updated = client.get("/matches/1/predictions").json()["ah"]
        assert updated["direction"] == "客"
        assert "explicit_reimport" in updated["timing"]["issues"]
    assert sample.execute("SELECT COUNT(*) FROM predictions").fetchone()[0] == 1


def test_shadow_cli_frozen_and_reimport_boundaries(sample, tmp_path):
    # 旧版直接读仓库正号，S2 的 b 分支检查皇冠客水。固定一个会触发的旧版对照。
    sample.execute("UPDATE odds_asian SET away_water=1.04 WHERE book='crown'")
    sample.execute("INSERT INTO predictions(match_id,strategy,direction) VALUES (1,'SHADOW_S2','主')")
    sample.commit()
    base = ["--db", db.DB_PATH]
    before = db.DB_PATH.read_bytes()
    command(GEN, *base, "--as-of", "--dry-run")
    assert db.DB_PATH.read_bytes() == before
    report = command(GEN, *base, "--as-of")
    assert report["strategies"][S2]["inserted"] == 1
    assert command(GEN, *base, "--as-of")["strategies"][S2]["skipped"] == 1
    assert "冻结" in command(GEN, *base, "--as-of", "--reimport", ok=False)
    command(GEN, *base)
    old = [tuple(r) for r in sample.execute("SELECT * FROM predictions ORDER BY id")]
    unchanged = db.DB_PATH.read_bytes()
    command(GEN, *base, "--skip-existing")
    assert db.DB_PATH.read_bytes() == unchanged
    assert old == [tuple(r) for r in sample.execute("SELECT * FROM predictions ORDER BY id")]
    rerun = command(GEN, *base, "--reimport")
    assert rerun["strategies"]["SHADOW_S2_V2"]["reimported"] == 1
    assert sample.execute("SELECT direction FROM predictions WHERE strategy='SHADOW_S2'").fetchone()[0] == "主"
    p = tmp_path / "params.json"
    params = json.loads(p.read_text(encoding="utf-8"))
    params["N4"]["dev_abs"] = 0.5
    p.write_text(json.dumps(params), encoding="utf-8")
    before = db.DB_PATH.read_bytes()
    assert "版本" in command(GEN, *base, "--as-of", ok=False)
    assert db.DB_PATH.read_bytes() == before


def test_late_edits_do_not_enter_replay_or_replace_frozen_inputs(sample):
    conn = sample
    freeze_day(conn, DAY)
    frozen = conn.execute("SELECT rationale_json FROM predictions WHERE strategy=?", (S2,)).fetchone()[0]
    conn.execute("UPDATE odds_snapshot SET recorded_at=?, line=-2.0 WHERE point='close'",
                 (DAY+"T19:02:00+08:00",))
    conn.commit()
    later = datetime.fromisoformat(DAY + "T23:00:00+08:00")
    first = shadow.build_asof(conn, later)
    assert first[S2]["excluded"] == {1: "quote_after_cutoff"}
    conn.execute("UPDATE odds_snapshot SET line=4.25, water_home=1.5 WHERE point='close'")
    conn.commit()
    assert shadow.build_asof(conn, later) == first
    assert conn.execute("SELECT rationale_json FROM predictions WHERE strategy=?", (S2,)).fetchone()[0] == frozen


def test_backfill_receipt_and_untrusted_import_times(sample):
    sample.execute("""UPDATE odds_snapshot SET source='5df_hist_asof',
         extras_json=json_set(extras_json, '$.asof_backfill', 1, '$.fetched_at', ?)
         WHERE book='crown' AND point='open'""", (DAY+"T23:59:00+08:00",))
    out = shadow.build_asof(sample, datetime.fromisoformat(DAY+"T23:59:00+08:00"))
    assert out[N4]["excluded"] == {1: "capture_outside_window"}
    assert evidence.timestamp(DAY+"T10:00:00") is None
    assert evidence.inspect_prediction({"rationale_json": "[]", "direction": "主", "strategy": "old",
            "match_uid": "u", "jingcai_date": DAY}, None)["classification"] == "replay"


def test_upstream_fields_are_separate_from_import_and_are_not_forward_proof(sample):
    from scripts.ingest_predictions_cffxdj5v3 import prediction_row
    m = dict(sample.execute("SELECT * FROM matches").fetchone())
    declared = {"建议方向": "主", "strategy_version": "external", "config_fingerprint": "fixed",
                "decision_at": DAY+"T18:30:00+08:00", "prediction_at": DAY+"T18:15:00+08:00",
                "quotes_json": json.dumps([{"book": "crown", "point": "open", "line": 1, "other": "excluded"}]),
                "weights_json": '{"factor":1}'}
    row = prediction_row(declared, m, reimport=False)
    info = evidence.inspect_prediction({**m, **row, "produced_at": DAY+"T18:20:00+08:00"},
                                       DAY+"T23:00:00+08:00")
    proof = info["evidence"]
    assert proof["prediction_at"] == declared["prediction_at"]
    assert proof["clock"]["decision_at"] == declared["decision_at"]
    assert proof["clock"]["rule_close_at"] == DAY+"T19:00:00+08:00"
    assert proof["weights"] == {"factor": 1}
    assert proof["quotes"] == [{"book": "crown", "point": "open", "line": 1}]
    assert info["classification"] == "replay" and "historical_or_external" in info["issues"]


def test_conflicting_csv_rows_are_counted_once_and_formal_target_is_guarded(sample, tmp_path, monkeypatch):
    from app.prediction_append import save_predictions
    from scripts.ingest_predictions_cffxdj5v3 import prediction_row
    m = dict(sample.execute("SELECT * FROM matches").fetchone())
    rows = [prediction_row({"建议方向": side}, m, reimport=False) for side in ("主", "客", "客")]
    r = save_predictions(sample, rows[0]["strategy"], rows, reimport=False, dry_run=False)
    assert (r["inserted"], r["conflicts"], r["duplicate_inputs"]) == (1, 1, 2)
    assert sample.execute("SELECT direction FROM predictions").fetchone()[0] == "主"
    sample.commit()
    monkeypatch.setenv("APP_DB_PATH", str(db.DB_PATH))
    monkeypatch.delenv("FORMAL_DB_BACKUP_DONE", raising=False)
    path = tmp_path / "sample.csv"
    path.write_text("日期,竞彩编号,建议方向\n2026-11-07,六001,客\n", encoding="utf-8")
    args = ["--db", db.DB_PATH, "--csv", path, "--months", "", "--reimport"]
    assert "备份" in command(CSV, *args, ok=False)
    assert command(CSV, *args, "--dry-run")["reimported"] == 1
    assert sample.execute("SELECT direction FROM predictions").fetchone()[0] == "主"


def _official_open(conn, monkeypatch, *, fetched="11:10"):
    # 直接使用采集端的构造器，不模拟一个生产中不存在的开盘时刻。
    from pathlib import Path

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts" / "live"))
    from live_capture import open_fill_vals

    row = open_fill_vals({"_match_id": 1, "book": "crown", "market": "asian",
                          "fetched_at": DAY + "T" + fetched + ":00+08:00", "orientation": "same",
                          "open_line_api": -0.25, "open_home": 2.05, "open_away": 2.04})
    assert row["recorded_at"] is None
    conn.execute("DELETE FROM odds_snapshot WHERE book='crown' AND point='open'")
    conn.execute(f"INSERT INTO odds_snapshot ({','.join(row)}) VALUES ({','.join('?' for _ in row)})",
                 tuple(row.values()))


def test_official_opening_keeps_unknown_time_and_requires_same_book_witness(sample, monkeypatch):
    _official_open(sample, monkeypatch)
    # 另一家已采到的报价、自己稍后才会取得的临盘，都不能证明此刻该公司有报价。
    at = datetime.fromisoformat(DAY + "T18:57:00+08:00")
    previous = shadow.build_asof(sample, at)
    assert previous[N4]["excluded"] == {1: "open_time_unknown_after_decision_possible"}
    sample.execute("""
        INSERT INTO odds_snapshot(match_id,book,channel,market,point,line,recorded_at,source,extras_json)
        VALUES(1,'crown','rule','asian','mid',-2.5,?,'5df_live',?)
    """, (at.isoformat(), json.dumps({"capture": "own", "odds_source": "live",
                                      "fetched_at": at.isoformat(), "orientation": "same"})))
    projected = shadow.build_asof(sample, at)
    assert projected[N4]["rows"][0]["direction"] == "客"
    freeze_day(sample, DAY)
    for key in (S2, N4):
        pred = dict(sample.execute("SELECT * FROM predictions WHERE strategy=?", (key,)).fetchone())
        match = dict(sample.execute("SELECT * FROM matches WHERE id=1").fetchone())
        audit = evidence.inspect_prediction({**match, **pred}, DAY + "T22:10:00+08:00")
        assert audit["classification"] == "replay" and "open_time_unknown" in audit["issues"]
        q = next(q for q in audit["evidence"]["quotes"] if q["origin"] == "api_opening")
        assert q["recorded_at"] is None and q["line"] == -0.25
        assert q["fetched_at"] == DAY + "T11:10:00+08:00"
        assert q["witness"]["point"] == "mid" and q["witness"]["fetched_at"] == at.isoformat()
        assert "line" not in q["witness"]
    # 佐证只证明当时有报价，不能参与方向或取代初盘值。
    sample.execute("UPDATE odds_snapshot SET line=4.25 WHERE book='crown' AND point='mid'")
    assert shadow.build_asof(sample, at) == projected


def test_official_open_retrieved_after_deadline_is_unusable(sample, monkeypatch):
    _official_open(sample, monkeypatch, fetched="19:01")
    later = datetime.fromisoformat(DAY + "T23:45:00+08:00")
    out = shadow.build_asof(sample, later)
    for key in (S2, N4):
        assert out[key]["excluded"] == {1: "capture_outside_window"}
        assert out[key]["rows"] == []
