"""同一合成副本分别走数据表、旧日报、质量摘要与命令行。"""
import hashlib
import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from test_table_matches import ROOT, TestClient, _listing_db, adb, app
from app import project_rule_odds

DAY = "2026-11-07"
AS_OF = "2026-11-10T00:00:00+08:00"
AT = DAY + "T20:00:00+08:00"
QUERY = {"date": DAY, "scope": "jingcai", "as_of": AS_OF}


def quality_sample(folder: Path, kind: str):
    """复用跨日小样。输入仅有合成库、目标标记和固定的落库赛果。"""
    path = folder / "sample.db"
    root = folder / "marks"
    mark = root / "by-day" / DAY / "latest" / "live.targets.json"
    count = 3 if kind == "inside" else 1
    _listing_db(path, count, "inside" if kind == "inside" else None)
    targets = []
    with closing(sqlite3.connect(path)) as c:
        for i, (home, away) in enumerate([("青桥", "星湾"), ("林城", "云港"), ("海原", "山麓")][:count], 1):
            c.execute("UPDATE matches SET home_team=?,away_team=?,competition_name='样例联赛' WHERE id=?",
                      (home, away, i))
        c.execute("INSERT INTO results(match_id,home_goals,away_goals,total_goals,wdl) VALUES(1,2,1,3,'胜')")
        c.execute("INSERT INTO market_settle(match_id,book,market,side,cell_status,display_text,computed_at)"
                  " VALUES(1,'pinnacle','ah','home','ok','主让0.25',?)", (AT,))
        for market in ("ah", "ou", "x1x2"):
            c.execute("INSERT INTO market_settle(match_id,book,market,cell_status,null_reason,"
                      "null_reason_zh,computed_at) VALUES(1,'avg',?,'unavailable','insufficient_books','机构不足',?)",
                      (market, AT))
        for i in range(1, count + 1):
            uid = f"{DAY}|六{i:03}"
            for point, hour in (("open", 11), ("mid", 14), ("close", 17)):
                time = f"{DAY}T{hour}:10:00+08:00"
                phase = "live" if point == "open" else point
                variant = "rule_1110" if point == "open" else "rule"
                capture, ingest = "captured", "ingested"
                if kind == "inside":
                    if i == 2:
                        capture, ingest = "no_odds", "not_applicable"
                    elif i == 3 and point != "close":
                        capture, ingest = ("error" if point == "open" else "unresolved"), "not_applicable"
                    elif i == 3:
                        ingest = "failed"
                targets.append(dict(jingcai_date=DAY, match_uid=uid, target_key=f"{uid}|{phase}|{variant}",
                                    capture=capture, ingest=ingest, channel="rule", point=variant if phase == "live" else point,
                                    phase=phase, phase_variant=variant, target_at=time, evidence_at=time))
                if i != 1:
                    continue
                for book in ("macau", "pinnacle"):
                    for market in ("asian", "euro_1x2"):
                        c.execute("""
                            INSERT INTO odds_snapshot(match_id,book,market,channel,point,line,price_home,price_draw,
                                price_away,water_home,water_away,source,recorded_at,target_at)
                            VALUES(1,?,?,'rule',?,-0.25,1.9,3.5,4.1,0.90,0.98,'5df_live',?,?)
                        """, (book, market, point, time, time))
        assert project_rule_odds.apply_live_rule_projection(c, [1])["inserted_asian"] == 6
        if kind == "inside":
            c.execute("UPDATE odds_asian SET away_water=0.88 WHERE book='pinnacle' AND phase='mid'")
        c.commit()
    if kind != "missing":
        mark.parent.mkdir(parents=True)
        mark.write_text(json.dumps({"stage": "live.targets", "schema": "stage_mark/v1",
                                    "status": "fail" if kind == "inside" else "ok",
                                    "finished_at": AT, "refs": {"private": "do-not-forward"},
                                    "summary": {"jingcai_date": DAY, "targets": targets}}), encoding="utf-8")
    return path, root, mark


def configure(tmp_path, kind, monkeypatch):
    monkeypatch.setenv("PROJECT_RULE_ODDS_FROM_SNAPSHOT", "1")
    path, root, mark = quality_sample(tmp_path, kind)
    monkeypatch.setenv("STAGE_MARKS_DIR", str(root))
    monkeypatch.setattr(adb, "DB_PATH", path)
    return path, root, mark


def get(client, query=QUERY):
    response = client.get("/table/daily-quality", params=query)
    assert response.status_code == 200, response.text
    assert "do-not-forward" not in response.text
    return response.json()


def digest(folder):
    return {p.relative_to(folder): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in folder.rglob("*") if p.is_file()}


@pytest.mark.parametrize("kind", ["normal", "inside", "missing"])
def test_quality_cli_table_and_api(tmp_path, kind, monkeypatch):
    path, root, _ = configure(tmp_path, kind, monkeypatch)
    before = digest(tmp_path)
    client = TestClient(app)
    report = get(client)
    cmd = [sys.executable, str(ROOT / "scripts/daily_check_report.py"), "--db", str(path),
           "--from", DAY, "--to", DAY, "--scope", "jingcai", "--as-of", AS_OF]
    quality = json.loads(subprocess.check_output(cmd + ["--quality", "--stage-marks-dir", str(root)]))
    legacy = json.loads(subprocess.check_output(cmd))
    for key in ("scope", "jingcai_date", "match_uids", "as_of", "metrics", "reasons"):
        assert quality[key] == report[key]
    assert quality["sources"]["targets"] == report["sources"]["targets"]
    m = report["metrics"]
    assert report["as_of"] == AS_OF and report["checked_at"]
    assert m["matches"] == legacy["n_rows"] == (3 if kind == "inside" else 1)
    assert m["review_matches"] == legacy["n_matches"] == int(kind == "inside")
    assert m["checked_cells"] == 12 * m["matches"]
    assert m["pending_results"] == int(kind == "inside")
    assert m["due_targets"] == {"normal": 3, "inside": 9, "missing": None}[kind]
    assert m["unavailable_targets"] == {"normal": 0, "inside": 2, "missing": None}[kind]
    assert m["no_odds_targets"] == {"normal": 0, "inside": 3, "missing": None}[kind]
    assert report["sources"]["targets"]["status"] == ("missing" if kind == "missing" else "reported")
    entries = {r["code"]: r["items"] for r in report["reasons"]}
    if kind == "inside":
        assert entries["postpone_ts_unknown"] == entries["postpone_void_pending"]
        assert entries["pending_result"][0]["match_uid"] == DAY + "|六003"
        assert entries["capture_error"][0]["target_key"].endswith("|live|rule_1110")
        assert len(entries["ingest_failed"]) == 1
        mismatch, = entries["value_mismatch"]
        assert (mismatch["match_uid"], mismatch["point"], mismatch["book"]) == (DAY + "|六001", "mid", "pinnacle")
        assert mismatch["differences"] == ["away_water"] and mismatch["evidence_at"]
        assert mismatch["values"] == [{"field": "away_water", "expected": 0.98, "current": 0.88}]
        assert get(client, {**QUERY, "date": "2026-11-09"})["metrics"]["matches"] == 0
    else:
        assert not entries
    table = client.get("/table/matches", params=dict(date_from=DAY, date_to="2026-11-09",
                                                    scope="jingcai", as_of=AS_OF)).json()
    assert len(table["items"]) == m["matches"] + int(kind == "inside")
    result = table["items"][0]["result"]["by_book"]
    assert result["pinnacle"]["ah"]["display_text"] == "主让0.25"
    assert result["avg"]["ah"]["cell_status"] == "unavailable"
    assert digest(tmp_path) == before


@pytest.mark.parametrize("case", ["corrupt", "wrong_day", "duplicate", "newer", "stale", "partial",
                                  "wrong_count", "wrong_errors", "wrong_ingest"])
def test_missing_and_bad_reports_are_not_zero(tmp_path, monkeypatch, case):
    _, _, mark = configure(tmp_path, "normal", monkeypatch)
    data = json.loads(mark.read_text(encoding="utf-8"))
    body = data["summary"]
    if case == "wrong_day":
        body["jingcai_date"] = "2026-11-06"
    if case == "duplicate":
        body["targets"].append(body["targets"][0])
    if case == "newer":
        data["finished_at"] = "2026-11-11T00:00:00+08:00"
    if case == "stale":
        body["targets"][0].update(capture="not_due", ingest="not_applicable")
    if case == "partial":
        body["targets"] = []
    if case == "wrong_count":
        body["due_targets"] = 999
    if case == "wrong_errors":
        body["error_targets"] = 1
    if case == "wrong_ingest":
        body["targets"][0]["ingest"] = "not_applicable"
    mark.write_text("{" if case == "corrupt" else json.dumps(data), encoding="utf-8")
    report = get(TestClient(app))
    assert report["sources"]["targets"]["status"] == (case if case in ("newer", "stale", "partial") else "invalid")
    assert report["metrics"]["unavailable_targets"] is report["metrics"]["no_odds_targets"] is None
    assert report["metrics"]["matches"] == 1 and report["metrics"]["review_matches"] == 0


def test_result_boundary_specials_and_bad_input(tmp_path, monkeypatch):
    path, _, _ = configure(tmp_path, "inside", monkeypatch)
    client = TestClient(app)
    for at, n in (("20:59:59", 0), ("21:00:00", 1)):
        assert get(client, {**QUERY, "as_of": f"{DAY}T{at}+08:00"})["metrics"]["pending_results"] == n
    with closing(sqlite3.connect(path)) as c:
        c.execute("CREATE TABLE result_ingest_flags(match_id INTEGER, flag TEXT, resolved_at TEXT)")
        for flag in ("cancelled", "refund", "abandoned", "postponed"):
            c.execute("INSERT INTO result_ingest_flags VALUES(3,?,NULL)", (flag,))
            c.commit()
            assert get(client)["metrics"]["pending_results"] == 0
            c.execute("UPDATE result_ingest_flags SET resolved_at=?", (AT,))
            c.commit()
            assert get(client)["metrics"]["pending_results"] == 1
    for changes in ({"scope": "all"}, {"date": "../x"}, {"date": "2026-02-30"}, {"as_of": "bad"}):
        assert client.get("/table/daily-quality", params={**QUERY, **changes}).status_code in (400, 422)
