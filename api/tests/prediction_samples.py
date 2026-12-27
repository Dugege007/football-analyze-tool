"""纯合成的规则快照与比分，供第三阶段的接口和命令行测试复用。"""
from datetime import datetime
import json
from pathlib import Path
import subprocess
import sys

from app import db
from app import prediction_evidence as timing
from app.prediction_append import save_predictions
import scripts.generate_shadow_s2n4_v2 as shadow

API = Path(__file__).resolve().parents[1]
S2, N4 = timing.ASOF_INPUTS


def command(script, *args, ok=True):
    result = subprocess.run([sys.executable, "-X", "utf8", str(API / "scripts" / script), *map(str, args)],
                            text=True, encoding="utf-8", capture_output=True, cwd=API)
    assert (result.returncode == 0) == ok, (result.stdout, result.stderr)
    return json.loads(result.stdout) if ok else result.stderr


def sample_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "sample.db")
    monkeypatch.setattr(db, "READONLY", False)
    param_file = tmp_path / "params.json"
    param_file.write_text(json.dumps({
        "S2": {"dev_abs": 0.25, "close_upper_water_min": 0.9},
        "N4": {"dev_abs": 0.25, "open_upper_water_min": 0.9},
    }), encoding="utf-8")
    monkeypatch.setenv("STRATEGY_PARAMS_PATH", str(param_file))
    conn = db.connect()
    db.apply_schema(conn)
    conn.executescript("""
        ALTER TABLE matches ADD COLUMN kickoff_original TEXT;
        ALTER TABLE matches ADD COLUMN kickoff_actual TEXT;
        ALTER TABLE matches ADD COLUMN postponed_announced_at TEXT;
        ALTER TABLE matches ADD COLUMN manual_review INT DEFAULT 0;
        CREATE TABLE result_ingest_log (match_id INTEGER PRIMARY KEY, ingested_at TEXT);
        INSERT INTO import_batches(source_file) VALUES ('sample');
    """)
    return conn


def add_match(conn, mid, day, *, water=0.83, score=(2, 0), crown=-0.25, source="5df_live"):
    def at(hm):
        return f"{day}T{hm}:00+08:00"
    code = f"六{mid:03}"
    conn.execute("""
        INSERT INTO matches(id, match_uid, jingcai_date, jc_id, jc_no, home_team, away_team, kickoff_hour,
                            kickoff_at, kickoff_minute_known)
        VALUES (?,?,?,?,?,'甲','乙',20,?,1)
    """, (mid, day + "|" + code, day, code, mid, at("20:00")))
    if score:
        conn.execute("INSERT INTO results(match_id, home_goals, away_goals) VALUES (?,?,?)", (mid, *score))
        conn.execute("INSERT INTO result_ingest_log VALUES (?,?)", (mid, at("22:10")))
    for book, point, line in [("macau", "open", -0.5), ("macau", "close", -0.75),
                              ("crown", "open", crown), ("crown", "close", -0.5)]:
        stamp = at("10:15" if point == "open" else "18:58")
        extra = {"capture": "own", "odds_source": "live", "fetched_at": stamp,
                 "orientation": "same", "features_ok": True}
        conn.execute("""
            INSERT INTO odds_snapshot(match_id,book,channel,market,point,line,water_home,water_away,water_src,
                                      recorded_at,target_at,source,extras_json)
            VALUES (?,?,'rule','asian',?,?,1.05,1.04,'actual',?,?,?,?)
        """, (mid, book, point, line, stamp, at("19:00") if point == "close" else stamp, source, json.dumps(extra)))
        conn.execute("""
            INSERT INTO odds_asian(match_id,book,phase,handicap,home_water,away_water,water_src)
            VALUES (?,?,?,?,?,?,'actual')
        """, (mid, book, point, -line, water, water))
    conn.commit()


def freeze_day(conn, day):
    """在合成时钟生成两套快照，回写合成 SQLite 保存时刻。"""
    now = datetime.fromisoformat(day + "T18:59:00+08:00")
    built = shadow.build_asof(conn, now)
    for key in (S2, N4):
        spec = built[key]
        shadow.register_asof(conn, key, spec["config"], dry_run=False)
        rows = [r for r in spec["rows"] if timing.split_rationale(r["rationale_json"])[1]["clock"]["jingcai_date"] == day]
        save_predictions(conn, key, rows, reimport=False, dry_run=False)
        for r in rows:
            conn.execute("UPDATE predictions SET produced_at=? WHERE match_id=? AND strategy=?",
                         (now.isoformat(), r["match_id"], key))
    conn.commit()
    return built
