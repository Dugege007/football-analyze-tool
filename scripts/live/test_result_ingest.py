"""赛果定时入库的单元测试（只用临时库，不碰任何真实库）。"""
import argparse
import datetime as dt
# 与 result_ingest 相同的跨平台文件锁，避免测试文件在 Windows 上因缺少 fcntl 而无法收集。
import importlib.util as _pl_util
import json
import os
import pathlib as _pl_pathlib
_pl_spec = _pl_util.spec_from_file_location(
    "_portable_lock", _pl_pathlib.Path(__file__).resolve().parents[2] / "api/app/portable_lock.py")
fcntl = _pl_util.module_from_spec(_pl_spec)
_pl_spec.loader.exec_module(fcntl)
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import result_ingest as R  # noqa: E402

TZ = R.TZ


def mkdb(tmp: Path) -> str:
    d = tmp / "v2d3"
    d.mkdir()
    db = str(d / "app.db")
    c = sqlite3.connect(db)
    c.executescript("""
    create table import_batches(id integer primary key autoincrement, source_file text not null, month text,
      imported_at text not null default (datetime('now')), row_count integer, status text not null default 'ok');
    create table matches(id integer primary key, match_uid text, scope text, jingcai_date text, jc_id text,
      home_team text, away_team text, kickoff_at text);
    create table results(match_id integer primary key, home_goals integer, away_goals integer, total_goals integer, wdl text);
    insert into matches values (1,'a','jingcai','2026-10-10','六001','大阪樱花','横滨水手','2026-10-10T13:00:00+08:00');
    insert into matches values (2,'b','jingcai','2026-10-10','六002','首尔FC','济州SK','2026-10-10T14:00:00+08:00');
    insert into results values (2, 9, 9, 18, '平');
    """)
    c.commit()
    c.close()
    return db


def sp(code, date, h, a, score="1:0", pool="Payout"):
    return {"matchNumStr": code, "matchDate": date, "homeTeam": h, "awayTeam": a, "allHomeTeam": h, "allAwayTeam": a,
            "sectionsNo999": score, "poolStatus": pool}


def lv(h, a, status="finished"):
    return {"status": status, "status_code": "full", "goals": {"home": h, "away": a}}


def test_short_code():
    assert R.short_code("周六001") == "六001"
    assert R.short_code("六001") == "六001"
    assert R.short_code(None) is None


def test_sporttery_lookup_next_day_and_name_guard():
    m = sp("周四002", "2026-10-09", "库奥皮奥", "AC奥卢")
    table = {("2026-10-09", "四002"): m}
    assert R.sporttery_lookup(table, "2026-10-08", "四002", "古比斯", "AC奥卢") is m
    assert R.sporttery_lookup(table, "2026-10-08", "四002", "中国", "韩国") is None
    assert R.sporttery_lookup(table, "2026-10-06", "四002") is None


def test_decide_agree_single_conflict():
    d = R.decide(sp("周六001", "2026-10-10", "a", "b", "2:1"), lv(2, 1))
    assert d["action"] == "write" and d["score"] == (2, 1) and d["source"] == "sporttery+5df_csl"
    assert R.decide(None, lv(0, 0))["source"] == "5df_csl"
    assert R.decide(sp("周六001", "x", "a", "b", "1:1"), None)["source"] == "sporttery"
    c = R.decide(sp("周六001", "x", "a", "b", "1:1"), lv(2, 1))
    assert c["action"] == "flag" and c["flags"][0][0] == "score_conflict"


def test_decide_refund_postponed_and_wait():
    assert R.decide(sp("周六006", "x", "a", "b", "无效场次", "Refund"), None)["flags"][0][0] == "refund"
    assert R.decide(None, lv(None, None, "postponed"))["flags"][0][0] == "postponed"
    assert R.decide(None, lv(None, None, "in_play"))["action"] == "wait"
    assert R.decide(sp("周六001", "x", "a", "b", ""), None)["action"] == "wait"


def test_due_schedule():
    ko = dt.datetime(2026, 10, 10, 13, 0, tzinfo=TZ)
    m = {"kickoff_at": ko.isoformat()}
    assert not R.due(m, None, ko + dt.timedelta(hours=2, minutes=59))
    assert R.due(m, None, ko + dt.timedelta(hours=3))
    last = (ko + dt.timedelta(hours=3)).isoformat()
    assert not R.due(m, last, ko + dt.timedelta(hours=3, minutes=29))
    assert R.due(m, last, ko + dt.timedelta(hours=3, minutes=30))
    assert not R.due(m, None, ko + dt.timedelta(hours=6, minutes=1))


def test_check_db_path_refuses_production(tmp_path, monkeypatch):
    # 正式库用临时替身。未合并时拒绝该路径，研究副本路径仍允许。不打开导入时的 PROD_DB。
    prod = tmp_path / "formal" / "app.db"
    prod.parent.mkdir()
    prod.write_bytes(b"formal")
    monkeypatch.setattr(R, "PROD_DB", str(prod))
    monkeypatch.setattr(R, "FORMAL_MERGED", False)
    before = prod.read_bytes()
    with pytest.raises(SystemExit):
        R.check_db_path(str(prod))
    with pytest.raises(SystemExit):
        R.check_db_path(str(tmp_path / "elsewhere" / "app.db"))
    replica = tmp_path / "v2d3" / "app.db"
    replica.parent.mkdir()
    replica.write_bytes(b"replica")
    assert R.check_db_path(str(replica)) == os.path.realpath(replica)
    assert prod.read_bytes() == before


def test_apply_inserts_only_missing_and_backs_up(tmp_path):
    db = mkdb(tmp_path)
    now = dt.datetime(2026, 10, 14, 16, 0, tzinfo=TZ)
    m1 = {"id": 1}
    m2 = {"id": 2}
    w = {"action": "write", "score": (0, 0), "source": "5df_csl", "fivedf_score": (0, 0), "flags": []}
    r = R.apply(db, [(m1, w), (m2, dict(w, score=(1, 0)))], tmp_path / "bk", "test", now)
    assert r["inserted"] == 1 and Path(r["backup"], "app.db").exists()
    c = sqlite3.connect(db)
    assert c.execute("select home_goals, away_goals, wdl from results where match_id = 1").fetchone() == (0, 0, "平")
    assert c.execute("select home_goals from results where match_id = 2").fetchone() == (9,)  # 已有行不覆盖
    assert c.execute("select source from result_ingest_log where match_id = 1").fetchone() == ("5df_csl",)


def test_apply_flags_and_no_write_when_nothing(tmp_path):
    db = mkdb(tmp_path)
    now = dt.datetime(2026, 10, 14, 16, 0, tzinfo=TZ)
    assert R.apply(db, [({"id": 1}, {"action": "wait", "flags": []})], tmp_path / "bk", "t", now)["backup"] is None
    R.apply(db, [({"id": 1}, {"action": "flag", "flags": [("score_conflict", {"a": 1})]})], tmp_path / "bk", "t", now)
    R.apply(db, [({"id": 1}, {"action": "flag", "flags": [("score_conflict", {"a": 2})]})], tmp_path / "bk", "t",
            now + dt.timedelta(minutes=30))
    c = sqlite3.connect(db)
    assert c.execute("select count(*) from results where match_id = 1").fetchone() == (0,)
    rows = c.execute("select flag, detail_json, first_seen_at, last_seen_at from result_ingest_flags").fetchall()
    assert len(rows) == 1 and '"a": 2' in rows[0][1] and rows[0][2] != rows[0][3]




def test_apply_void_flag_resolves_cutoff_without_writing_score(tmp_path):
    """已定性取消/推迟时，只打特殊旗并解除 no_result_after_cutoff，不写比分。"""
    db = mkdb(tmp_path)
    now = dt.datetime(2026, 10, 14, 16, 0, tzinfo=TZ)
    c = sqlite3.connect(db)
    R.ensure_schema(c)
    c.execute(
        "insert into result_ingest_flags(match_id, flag, detail_json, first_seen_at, last_seen_at) "
        "values (1, 'no_result_after_cutoff', '{}', ?, ?)",
        (R.iso(now - dt.timedelta(days=1)), R.iso(now - dt.timedelta(days=1))),
    )
    c.commit()
    c.close()
    R.apply(db, [({"id": 1}, {"action": "flag", "flags": [("cancelled", {"sporttery": "取消"})]})],
            tmp_path / "bk", "t", now)
    c = sqlite3.connect(db)
    assert c.execute("select count(*) from results where match_id = 1").fetchone() == (0,)
    flags = {row[0]: row[1] for row in c.execute(
        "select flag, resolved_at from result_ingest_flags where match_id = 1")}
    assert flags["cancelled"] is None
    assert flags["no_result_after_cutoff"] == R.iso(now)
    c.close()

@pytest.mark.parametrize("special", ["cancelled", "postponed", "refund", "abandoned"])
@pytest.mark.parametrize("cutoff_first", [False, True])
def test_cutoff_and_special_in_both_orders(tmp_path, special, cutoff_first):
    db = mkdb(tmp_path)
    now = dt.datetime(2026, 10, 10, 19, 1, tzinfo=TZ)

    def put(flag, at):
        return R.apply(db, [({"id": 1}, {"action": "flag", "flags": [(flag, {})]})],
                       tmp_path / "bk", "test", at)

    if cutoff_first:
        put("no_result_after_cutoff", now)
    special_at = now + dt.timedelta(minutes=1)
    put(special, special_at)
    put(special, now + dt.timedelta(minutes=2))
    con = sqlite3.connect(db)
    assert R.cutoff_expired(con, now, None) == []
    assert not R.late_backfill_candidates(con, now, {})
    assert not R.pending_matches(con, now, None, True)
    con.close()
    # 另一个进程早前筛出的过期名单不能重新激活缺分。
    assert put("no_result_after_cutoff", now + dt.timedelta(minutes=3))["flagged"] == 0
    con = sqlite3.connect(db)
    assert con.execute("select count(*) from results where match_id=1").fetchone()[0] == 0
    flags = dict(con.execute("select flag, resolved_at from result_ingest_flags where match_id=1"))
    assert flags == ({special: None, "no_result_after_cutoff": R.iso(special_at)} if cutoff_first else {special: None})
    con.close()
    out = tmp_path / "summary.md"
    R.write_daily_summary(db, out, now, days=1)
    line = next(s for s in out.read_text(encoding="utf-8").splitlines() if s.startswith("| 2026-10-10"))
    assert [v.strip() for v in line.split("|")[3:6]] == ["0", "0", "1"]


def test_cutoff_boundary_restart_and_final_score(tmp_path, monkeypatch):
    db = mkdb(tmp_path)
    cutoff = dt.datetime(2026, 10, 10, 19, tzinfo=TZ)
    con = sqlite3.connect(db)
    con.execute("alter table matches add column schedule_status text")
    con.execute("update matches set schedule_status='other' where id=1")
    con.commit()
    assert not R.cutoff_expired(con, cutoff, None)
    after = cutoff + dt.timedelta(seconds=1)
    assert [m["id"] for m in R.cutoff_expired(con, after, None)] == [1]
    con.close()
    monkeypatch.setattr(R, "fill_due_red_cards", lambda *a, **k: {})
    monkeypatch.setattr(R, "pull_xg_after_tick", lambda *a, **k: {})
    args = argparse.Namespace(db=db, since=None, backup_root=tmp_path / "bk")
    for n in range(3):
        # 重读同一状态文件和丢失进程状态两种重启。
        state = R.State(tmp_path / f"poll-{n // 2}.json")
        r = R.tick(args, state, None, after + dt.timedelta(minutes=n), lambda _: None)
        assert r["flagged"] == (1 if n == 0 else 0)
    at = after + dt.timedelta(minutes=4)
    write = {"action": "write", "score": (2, 1), "source": "5df_csl", "flags": []}
    R.apply(db, [({"id": 1}, write)], tmp_path / "bk", "score", at)
    con = sqlite3.connect(db)
    assert not R.cutoff_expired(con, at, None)
    assert con.execute("select first_seen_at, last_seen_at, resolved_at from result_ingest_flags "
                       "where match_id=1 and flag='no_result_after_cutoff'").fetchall() == [
        (R.iso(after), R.iso(after), R.iso(at))]
    assert con.execute("select home_goals,away_goals from results where match_id=1").fetchall() == [(2, 1)]
    con.close()


def test_pending_matches_window(tmp_path):
    db = mkdb(tmp_path)
    c = sqlite3.connect(db)
    ko = dt.datetime(2026, 10, 10, 13, 0, tzinfo=TZ)
    assert [m["id"] for m in R.pending_matches(c, ko + dt.timedelta(hours=4), None, False)] == [1]
    assert R.pending_matches(c, ko + dt.timedelta(hours=7), None, False) == []
    assert [m["id"] for m in R.pending_matches(c, ko + dt.timedelta(hours=70), None, True)] == [1]


def test_daily_summary(tmp_path):
    db = mkdb(tmp_path)
    now = dt.datetime(2026, 10, 10, 20, 0, tzinfo=TZ)
    R.apply(db, [({"id": 1}, {"action": "flag", "flags": [("score_conflict", {})]})], tmp_path / "bk", "t", now)
    out = tmp_path / "daily_summary.md"
    R.write_daily_summary(db, out, now, days=1)
    row = [l for l in out.read_text(encoding="utf-8").splitlines() if l.startswith("| 2026-10-10")][0]
    assert row.split("|")[2].strip() == "0" and row.split("|")[3].strip() == "1" and row.split("|")[4].strip() == "1"


def test_prune_backups_keeps_recent_and_daily_first(tmp_path):
    for ts in ["20261012T010000", "20261013T010000", "20261013T020000", "20261013T030000", "20261013T040000"]:
        (tmp_path / f"v2d3-before-result-ingest-{ts}").mkdir()
    (tmp_path / "v2d3-before-other-20261013T050000").mkdir()
    R.prune_backups(tmp_path, keep=2)
    left = sorted(p.name for p in tmp_path.iterdir())
    assert left == ["v2d3-before-other-20261013T050000", "v2d3-before-result-ingest-20261012T010000",
                    "v2d3-before-result-ingest-20261013T010000", "v2d3-before-result-ingest-20261013T030000",
                    "v2d3-before-result-ingest-20261013T040000"]


def test_daemon_single_instance_lock(tmp_path):
    db = mkdb(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    with (out / "daemon.lock").open("w") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # 子进程使用独立环境，显式约定中文诊断的编码，不依赖父进程的 UTF-8 模式。
        p = subprocess.run(
            [sys.executable, R.__file__, "daemon", "--db", db, "--out-dir", str(out)],
            capture_output=True, encoding="utf-8", timeout=30,
            env={"FIVEDOLLAR_FOOTBALL_API_KEY": "test", "PATH": "/usr/bin:/bin", "PYTHONIOENCODING": "utf-8"},
        )
    assert p.returncode != 0 and "已有一份" in p.stderr


def test_daemon_heartbeat_fresh_during_long_tick(tmp_path, monkeypatch):
    """长 tick／核对尚未结束时，本轮开头已经写过心跳，修改时间保持新鲜。"""
    monkeypatch.setenv("FIVEDOLLAR_FOOTBALL_API_KEY", "test-key")
    db = mkdb(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    hb = out / "heartbeat.json"
    hb.write_text(json.dumps({"pid": 1, "at": "2000-01-01T00:00:00+08:00", "api_calls_5df": 99}), encoding="utf-8")
    stale = time.time() - 900
    os.utime(hb, (stale, stale))

    order = []
    real_write = R.write_heartbeat
    real_sleep = time.sleep

    def wrapped(out_dir, api_calls_5df):
        order.append(("heartbeat", api_calls_5df))
        real_write(out_dir, api_calls_5df)

    def slow_tick(args, st, cl, now, log):
        age = time.time() - hb.stat().st_mtime
        doc = json.loads(hb.read_text(encoding="utf-8"))
        assert age < 5
        assert doc["pid"] == os.getpid()
        assert doc["at"] and "2000-01-01" not in doc["at"]
        assert doc["api_calls_5df"] == 0
        order.append("tick")
        cl.calls = 4
        return {"due": 0, "inserted": 0, "flagged": 0}

    def slow_crosscheck(*_a, **_k):
        # 重活进行中仍读到本轮开头的心跳，不依赖循环末尾才落盘。
        assert time.time() - hb.stat().st_mtime < 5
        order.append("crosscheck")
        real_sleep(0.2)
        assert time.time() - hb.stat().st_mtime < 5

    def summary(*_a, **_k):
        order.append("summary")

    def halt(_sec):
        doc = json.loads(hb.read_text(encoding="utf-8"))
        assert doc["pid"] == os.getpid() and doc["api_calls_5df"] == 4 and doc["at"]
        order.append("sleep")
        raise SystemExit(0)

    monkeypatch.setattr(R, "write_heartbeat", wrapped)
    monkeypatch.setattr(R, "tick", slow_tick)
    monkeypatch.setattr(R, "periodic_crosscheck", slow_crosscheck)
    monkeypatch.setattr(R, "write_daily_summary", summary)
    monkeypatch.setattr(R.time, "sleep", halt)

    args = argparse.Namespace(db=db, out_dir=str(out), call_log=str(out / "call_log.tsv"), interval=60)
    with pytest.raises(SystemExit) as exc:
        R.daemon(args)
    assert exc.value.code == 0
    assert order == [("heartbeat", 0), "tick", "crosscheck", "summary", ("heartbeat", 4), "sleep"]


_HOLD_DAEMON_LOCK = r"""
import fcntl, os, sys, time
path = sys.argv[1]
f = open(path, "a+")
fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
f.seek(0)
f.truncate()
f.write(str(os.getpid()))
f.flush()
print("held", flush=True)
time.sleep(120)
"""


def _run_ensure(tmp_path, *, age_sec=None, missing=False):
    """占住 daemon.lock 后跑看门狗。返回 (进程结果, 日志文本)。调用方负责断言退出码。"""
    out = tmp_path / "out"
    out.mkdir(parents=True)
    venv_bin = tmp_path / "venv" / "bin"
    venv_bin.mkdir(parents=True)
    (venv_bin / "python").symlink_to(sys.executable)
    if not missing:
        hb = out / "heartbeat.json"
        hb.write_text("{}", encoding="utf-8")
        if age_sec is not None:
            ts = time.time() - age_sec
            os.utime(hb, (ts, ts))
    holder = subprocess.Popen(
        [sys.executable, "-c", _HOLD_DAEMON_LOCK, str(out / "daemon.lock")],
        stdout=subprocess.PIPE, text=True)
    try:
        line = holder.stdout.readline()
        assert line.strip() == "held"
        env_file = tmp_path / "empty.env"
        env_file.write_text("")
        env = os.environ.copy()
        env.update({
            "RESULT_INGEST_OUT": str(out),
            "FORMAL_MERGED_FLAG": str(tmp_path / "FORMAL_MERGED.flag"),
            "APP_DB_PATH": str(tmp_path / "app.db"),
            "RESULT_INGEST_ENV": str(env_file),
            "RESULT_INGEST_VENV": str(tmp_path / "venv"),
        })
        env.pop("FIVEDOLLAR_FOOTBALL_API_KEY", None)
        script = Path(__file__).resolve().parents[2] / "ops" / "ensure_result_ingest.sh"
        proc = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env, timeout=30)
        log_path = out / "ensure_watch.log"
        log = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
        assert holder.poll() is None
        assert "started pid=" not in log
        return proc, log
    finally:
        holder.kill()
        holder.wait(timeout=5)


@pytest.mark.skipif(sys.platform != "linux", reason="看门狗脚本依赖 bash、flock 与 GNU stat")
def test_ensure_stale_heartbeat_alerts_without_restart(tmp_path):
    """修改时间超过 600 秒：只打印 HEARTBEAT_STALE，不杀占锁进程，不二次拉起。"""
    proc, log = _run_ensure(tmp_path, age_sec=650)
    assert proc.returncode == 2
    assert proc.stdout.strip() == "HEARTBEAT_STALE"
    assert "NOT restarting" in log


@pytest.mark.skipif(sys.platform != "linux", reason="看门狗脚本依赖 bash、flock 与 GNU stat")
def test_ensure_missing_heartbeat_alerts_without_restart(tmp_path):
    proc, log = _run_ensure(tmp_path, missing=True)
    assert proc.returncode == 2
    assert proc.stdout.strip() == "HEARTBEAT_STALE"
    assert "heartbeat.json missing" in log


@pytest.mark.skipif(sys.platform != "linux", reason="看门狗脚本依赖 bash、flock 与 GNU stat")
def test_ensure_heartbeat_within_600s_stays_quiet(tmp_path):
    """阈值仍是 600 秒：明显未过期的心跳保持安静成功，不告警、不拉起。"""
    proc, log = _run_ensure(tmp_path, age_sec=500)
    assert proc.returncode == 0
    assert proc.stdout.strip() == ""
    assert "HEARTBEAT_STALE" not in log
    assert "running (daemon.lock held)" in log


# ---------------------------------------------------------------- 竞彩网缓存刷新（大陆本机文件导入。优先使用 YPC，即 YuePC；失败再用 MSI）

def _bundle(tmp, now, *, ok=True, age_h=0.5, pages=None):
    import json
    raw = json.dumps({"errorCode": "0", "value": {"pages": 1, "matchResult": [sp("周六001", "2026-10-10", "大阪樱花", "横滨水手")]}},
                     ensure_ascii=False)
    doc = {"fetched_at": R.iso(now - dt.timedelta(hours=age_h)), "begin": "2026-10-06", "end": "2026-10-10",
           "ok": ok, "error": None if ok else "HTTP 567", "pages": [raw] if pages is None else pages}
    p = tmp / "latest_bundle.json"
    p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return p


def test_sporttery_import_ok_stale_failed_missing(tmp_path):
    now = dt.datetime(2026, 10, 15, 10, 0, tzinfo=TZ)
    cache, out = tmp_path / "cache", tmp_path / "out"
    out.mkdir()
    r = R.import_sporttery_bundle(_bundle(tmp_path, now), cache, out, now)
    assert r["ok"] and r["matches"] == 1 and (cache / "msi_2026-10-06_2026-10-10_p1.json").exists()
    assert ("2026-10-10", "六001") in R.load_sporttery([str(cache)])
    assert not R.import_sporttery_bundle(_bundle(tmp_path, now, age_h=5), cache, out, now)["ok"]
    assert not R.import_sporttery_bundle(_bundle(tmp_path, now, ok=False), cache, out, now)["ok"]
    r = R.import_sporttery_bundle(None, cache, out, now, "大陆本机均不可用")
    assert not r["ok"] and "大陆本机均不可用" in r["error"]
    recs = R.refresh_records(out)
    assert [x["ok"] for x in recs] == [True, False, False, False]


def test_daily_summary_shows_refresh_and_single_source(tmp_path):
    db = mkdb(tmp_path)
    now = dt.datetime(2026, 10, 10, 23, 0, tzinfo=TZ)
    out = tmp_path / "out"
    out.mkdir()
    c = sqlite3.connect(db)
    R.ensure_schema(c)
    c.execute("insert into result_ingest_flags values (1, 'single_source', '{}', 'x', 'x', null)")
    c.commit()
    c.close()
    R.import_sporttery_bundle(_bundle(tmp_path, now), tmp_path / "cache", out, now)
    R.write_daily_summary(db, out / "daily_summary.md", now, days=1)
    line = [ln for ln in (out / "daily_summary.md").read_text(encoding="utf-8").splitlines() if ln.startswith("| 2026-10-10")][0]
    cells = [x.strip() for x in line.strip("|").split("|")]
    assert cells[5] == "1" and cells[6].startswith("成功（23:00，1 场）")


# ---------------------------------------------------------------- Football-Data.co.uk 核对、单一来源标记

def _fd_setup(tmp_path):
    db = mkdb(tmp_path)
    c = sqlite3.connect(db)
    R.ensure_schema(c)
    c.execute("insert into matches values (3,'c','jingcai','2026-10-10','六003','英特杜古','古比斯','2026-10-10T23:00:00+08:00')")
    c.execute("insert into matches values (4,'d','jingcai','2026-10-10','六004','某甲','某乙','2026-10-10T23:00:00+08:00')")
    for mid in (3, 4):
        c.execute("insert into results values (?, 1, 0, 1, '胜')", (mid,))
        c.execute("insert into result_ingest_log values (?, '5df_csl', null, '1:0', null, '{}', null, 'x')", (mid,))
    c.commit()
    c.close()
    out = tmp_path / "out"
    (out / "fd_raw").mkdir(parents=True)
    (out / "fd_raw" / "new_FIN.csv").write_text(
        "Country,League,Season,Date,Time,Home,Away,HG,AG,Res\nFinland,Veikkausliiga,2026,10/10/2026,18:00,Inter Turku,KuPS,1,0,H\n",
        encoding="utf-8")
    (out / "fd_team_map.csv").write_text("中文,英文\n英特杜古,Inter Turku\n古比斯,KuPS\n", encoding="utf-8")
    return db, out


def test_crosscheck_confirms_and_flags_single_source(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "TEAMS_CSV", str(tmp_path / "none.csv"))
    db, out = _fd_setup(tmp_path)
    now = dt.datetime(2026, 10, 11, 9, 0, tzinfo=TZ)
    r = R.crosscheck_single_source(db, out, tmp_path / "bk", now)
    assert (r["confirmed"], r["single_source"], r["fd_score_mismatch"]) == (1, 1, 0) and r["backup"]
    c = sqlite3.connect(db)
    assert c.execute("select source, fd_score from result_ingest_log where match_id = 3").fetchone() == \
        ("5df_csl+football_data_co_uk", "1:0")
    assert c.execute("select flag from result_ingest_flags where match_id = 4 and resolved_at is null").fetchall() == [("single_source",)]
    c.close()
    # 第二次：没有变化就不再备份
    assert R.crosscheck_single_source(db, out, tmp_path / "bk", now)["backup"] is None


def test_crosscheck_mismatch(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "TEAMS_CSV", str(tmp_path / "none.csv"))
    db, out = _fd_setup(tmp_path)
    (out / "fd_raw" / "new_FIN.csv").write_text(
        "Country,League,Season,Date,Time,Home,Away,HG,AG,Res\nFinland,Veikkausliiga,2026,10/10/2026,18:00,Inter Turku,KuPS,2,0,H\n",
        encoding="utf-8")
    r = R.crosscheck_single_source(db, out, tmp_path / "bk", dt.datetime(2026, 10, 11, 9, 0, tzinfo=TZ))
    assert r["fd_score_mismatch"] == 1


def test_crosscheck_sporttery_only_is_single_source(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "TEAMS_CSV", str(tmp_path / "none.csv"))
    db, out = _fd_setup(tmp_path)
    c = sqlite3.connect(db)
    c.execute("insert into matches values (5,'e','jingcai','2026-10-10','六005','圣保罗','维多利亚','2026-10-10T08:00:00+08:00')")
    c.execute("insert into results values (5, 2, 1, 3, '胜')")
    c.execute("insert into result_ingest_log values (5, 'sporttery', '2:1', null, null, '{}', null, 'x')")
    c.commit()
    c.close()
    now = dt.datetime(2026, 10, 11, 9, 0, tzinfo=TZ)
    r = R.crosscheck_single_source(db, out, tmp_path / "bk", now)
    assert r["single_source"] == 2
    R.write_daily_summary(db, out / "daily_summary.md", now, days=1)
    txt = (out / "daily_summary.md").read_text(encoding="utf-8")
    assert "| 单一来源 | 六005 | 2026-10-10 | 圣保罗 对 维多利亚 | 2-1 | 只有竞彩网 |" in txt
    assert "| 单一来源 | 六004 | 2026-10-10 | 某甲 对 某乙 | 1-0 | 只有 5DF |" in txt


def test_summary_lists_fd_mismatch(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "TEAMS_CSV", str(tmp_path / "none.csv"))
    db, out = _fd_setup(tmp_path)
    (out / "fd_raw" / "new_FIN.csv").write_text(
        "Country,League,Season,Date,Time,Home,Away,HG,AG,Res\nFinland,Veikkausliiga,2026,10/10/2026,18:00,Inter Turku,KuPS,2,0,H\n",
        encoding="utf-8")
    now = dt.datetime(2026, 10, 11, 9, 0, tzinfo=TZ)
    R.crosscheck_single_source(db, out, tmp_path / "bk", now)
    R.write_daily_summary(db, out / "daily_summary.md", now, days=1)
    assert "| 与 Football-Data.co.uk 不一致 | 六003 |" in (out / "daily_summary.md").read_text(encoding="utf-8")


def test_sporttery_import_dry_run_records_nothing(tmp_path):
    now = dt.datetime(2026, 10, 15, 10, 0, tzinfo=TZ)
    out = tmp_path / "out"
    out.mkdir()
    r = R.import_sporttery_bundle(None, tmp_path / "cache", out, now, "干跑", dry_run=True)
    assert r["dry_run"] and not r["ok"] and R.refresh_records(out) == []
    r = R.import_sporttery_bundle(_bundle(tmp_path, now), tmp_path / "cache", out, now, dry_run=True)
    assert r["ok"] and not (tmp_path / "cache").exists() and R.refresh_records(out) == []


def test_check_db_path_allows_production_after_merge(tmp_path, monkeypatch):
    # 合并后模式：解析后的正式库路径是授权生产写。只用临时替身，不打开导入时的 PROD_DB。
    prod = tmp_path / "formal" / "app.db"
    prod.parent.mkdir()
    prod.write_bytes(b"formal")
    monkeypatch.setattr(R, "PROD_DB", str(prod))
    monkeypatch.setattr(R, "FORMAL_MERGED", True)
    assert R.check_db_path(str(prod)) == os.path.realpath(prod)
    assert prod.read_bytes() == b"formal"
    link = tmp_path / "v2d3" / "app.db"
    link.parent.mkdir()
    try:
        os.link(prod, link)
    except OSError as exc:
        pytest.skip(f"当前文件系统不能建硬链接：{exc}")
    with pytest.raises(SystemExit):
        R.check_db_path(str(link))
    other = tmp_path / "copy" / "v2d3" / "app.db"
    other.parent.mkdir(parents=True)
    other.write_bytes(b"replica")
    assert R.check_db_path(str(other)) == os.path.realpath(other)
    assert prod.read_bytes() == b"formal"


# ---------------------------------------------------------------- 竞彩网二次核对（只用临时库）

CROSSCHECK_NOW = dt.datetime(2026, 10, 17, 9, 30, tzinfo=TZ)


def _seed_single_source(db, match_id, jc_id, home, away, score=(1, 0), *, flag=True, jingcai="2026-10-10"):
    """在临时库里放一场已经入库、来源为 5df_csl 的比赛。默认带未解决的单一来源标记。"""
    home_goals, away_goals = score
    outcome = "胜" if home_goals > away_goals else ("平" if home_goals == away_goals else "负")
    connection = sqlite3.connect(db)
    R.ensure_schema(connection)
    connection.execute(
        "insert into matches values (?, ?, 'jingcai', ?, ?, ?, ?, ?)",
        (match_id, f"uid{match_id}", jingcai, jc_id, home, away, f"{jingcai}T13:00:00+08:00"))
    connection.execute(
        "insert into results values (?, ?, ?, ?, ?)",
        (match_id, home_goals, away_goals, home_goals + away_goals, outcome))
    connection.execute(
        "insert into result_ingest_log values (?, '5df_csl', null, ?, null, '{}', null, 'x')",
        (match_id, f"{home_goals}:{away_goals}"))
    if flag:
        connection.execute(
            "insert into result_ingest_flags values (?, 'single_source', '{}', 'x', 'x', null)",
            (match_id,))
    connection.commit()
    connection.close()


def _write_msi_cache(directory: Path, rows: list[dict]) -> None:
    """按竞彩网导入程序的分页格式写一份临时缓存。"""
    directory.mkdir(parents=True, exist_ok=True)
    payload = {"errorCode": "0", "value": {"matchResult": rows}}
    (directory / "msi_2026-10-06_2026-10-11_p1.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _crosscheck(db: str, cache: Path, root: Path, apply: bool):
    """对临时库执行一次竞彩网二次核对。"""
    return R.run_sporttery_crosscheck(db, [str(cache)], root / "bk", root / "out", CROSSCHECK_NOW, apply=apply)


def _stored_state(db: str, match_id: int):
    """读出一场的来源、赛果表比分和单一来源标记，用来对比命令有没有改库。"""
    connection = sqlite3.connect(db)
    log = connection.execute(
        "select source, sporttery_score, fivedf_score, fd_score, detail_json "
        "from result_ingest_log where match_id = ?", (match_id,)).fetchone()
    score = connection.execute(
        "select home_goals, away_goals, total_goals, wdl from results where match_id = ?",
        (match_id,)).fetchone()
    flag = connection.execute(
        "select resolved_at from result_ingest_flags where match_id = ? and flag = 'single_source'",
        (match_id,)).fetchone()
    connection.close()
    return log, score, flag


def test_sporttery_crosscheck_upgrades_when_score_agrees(tmp_path):
    db = mkdb(tmp_path)
    _seed_single_source(db, 11, "六011", "上海海港", "山东泰山", (2, 1))
    cache = tmp_path / "cache"
    _write_msi_cache(cache, [sp("周六011", "2026-10-11", "上海海港", "山东泰山", "2:1")])
    result = _crosscheck(db, cache, tmp_path, True)
    assert result["wrote"] is True
    assert (result["upgrade_count"], result["mismatch_count"], result["no_data_count"]) == (1, 0, 0)
    assert Path(result["backup"], "app.db").exists()
    audit = json.loads(Path(result["audit"]).read_text(encoding="utf-8"))
    assert audit["kind"] == "sporttery_crosscheck_audit"
    assert audit["upgrades"][0]["before"]["source"] == "5df_csl"
    assert audit["upgrades"][0]["before"]["sporttery_score"] is None
    assert audit["upgrades"][0]["after"]["source"] == "sporttery+5df_csl"
    assert audit["upgrades"][0]["after"]["sporttery_score"] == "2:1"
    assert audit["upgrades"][0]["after"]["single_source_resolved_at"] == R.iso(CROSSCHECK_NOW)
    assert (Path(result["backup"]) / "sporttery_crosscheck_audit.json").read_text(encoding="utf-8")
    log, score, flag = _stored_state(db, 11)
    assert log == ("sporttery+5df_csl", "2:1", "2:1", None, "{}")
    assert score == (2, 1, 3, "胜")
    assert flag == (R.iso(CROSSCHECK_NOW),)
    backup_db = sqlite3.connect(str(Path(result["backup"]) / "app.db"))
    assert backup_db.execute("select source, sporttery_score from result_ingest_log where match_id = 11").fetchone() == (
        "5df_csl", None)
    backup_db.close()


def test_sporttery_crosscheck_leaves_mismatch_untouched(tmp_path):
    db = mkdb(tmp_path)
    _seed_single_source(db, 12, "六012", "北京国安", "广州队", (1, 0))
    cache = tmp_path / "cache"
    _write_msi_cache(cache, [sp("周六012", "2026-10-10", "北京国安", "广州队", "0:1")])
    before = _stored_state(db, 12)
    result = _crosscheck(db, cache, tmp_path, True)
    assert result["mismatch_count"] == 1 and result["upgrade_count"] == 0 and result["wrote"] is False
    assert result["backup"] is None and result["audit"] is None
    assert _stored_state(db, 12) == before
    assert "两边不一致，本场不修改" in result["mismatch_matches"][0]["reason"]


def test_sporttery_crosscheck_leaves_missing_cache_untouched(tmp_path):
    db = mkdb(tmp_path)
    _seed_single_source(db, 13, "六013", "成都蓉城", "武汉三镇", (3, 2))
    cache = tmp_path / "cache"
    cache.mkdir()
    before = _stored_state(db, 13)
    result = _crosscheck(db, cache, tmp_path, True)
    assert result["no_data_count"] == 1 and result["upgrade_count"] == 0 and result["wrote"] is False
    assert result["backup"] is None
    assert _stored_state(db, 13) == before


def test_sporttery_crosscheck_rejects_team_name_mismatch(tmp_path):
    db = mkdb(tmp_path)
    _seed_single_source(db, 14, "六014", "天津津门虎", "梅州客家", (1, 0))
    _seed_single_source(db, 15, "六015", "上海海港", "甲乙丙丁", (1, 0))
    cache = tmp_path / "cache"
    _write_msi_cache(cache, [
        sp("周六014", "2026-10-10", "上海 海港", "山东 泰山", "1:0"),
        sp("周六015", "2026-10-10", "上海海港", "山东泰山", "1:0"),
    ])
    before_14 = _stored_state(db, 14)
    before_15 = _stored_state(db, 15)
    result = _crosscheck(db, cache, tmp_path, True)
    assert result["upgrade_count"] == 0 and result["no_data_count"] == 2 and result["wrote"] is False
    assert _stored_state(db, 14) == before_14
    assert _stored_state(db, 15) == before_15
    assert all("误匹配" in item["reason"] for item in result["no_data_matches"])


def test_sporttery_crosscheck_dry_run_does_not_write(tmp_path):
    db = mkdb(tmp_path)
    _seed_single_source(db, 11, "六011", "上海海港", "山东泰山", (2, 1))
    cache = tmp_path / "cache"
    _write_msi_cache(cache, [sp("周六011", "2026-10-11", "上海海港", "山东泰山", "2:1")])
    before = _stored_state(db, 11)
    result = _crosscheck(db, cache, tmp_path, False)
    assert result["applied"] is False and result["wrote"] is False and result["upgrade_count"] == 1
    assert result["backup"] is None and result["audit"] is None
    assert _stored_state(db, 11) == before
    assert not (tmp_path / "bk").exists()
    report = Path(result["report"]).read_text(encoding="utf-8")
    assert "将升级" in report and "本次没有修改数据库" in report


def test_sporttery_crosscheck_apply_is_idempotent(tmp_path):
    db = mkdb(tmp_path)
    _seed_single_source(db, 11, "六011", "上海海港", "山东泰山", (2, 1))
    cache = tmp_path / "cache"
    _write_msi_cache(cache, [sp("周六011", "2026-10-11", "上海海港", "山东泰山", "2:1")])
    first = _crosscheck(db, cache, tmp_path, True)
    assert first["wrote"] is True
    snapshot = _stored_state(db, 11)
    second = _crosscheck(db, cache, tmp_path, True)
    assert second["checked"] == 0 and second["upgrade_count"] == 0 and second["wrote"] is False
    assert second["backup"] is None
    assert _stored_state(db, 11) == snapshot
    backups = [path for path in (tmp_path / "bk").iterdir() if path.name.startswith("v2d3-before-sporttery-crosscheck-")]
    assert backups == [Path(first["backup"])]


def test_sporttery_crosscheck_ignores_rows_without_open_single_source_flag(tmp_path):
    db = mkdb(tmp_path)
    _seed_single_source(db, 16, "六016", "上海海港", "山东泰山", (2, 1), flag=False)
    cache = tmp_path / "cache"
    _write_msi_cache(cache, [sp("周六016", "2026-10-10", "上海海港", "山东泰山", "2:1")])
    before = _stored_state(db, 16)
    result = _crosscheck(db, cache, tmp_path, True)
    assert result["checked"] == 0 and result["wrote"] is False
    assert _stored_state(db, 16) == before
    assert before[2] is None


def test_sporttery_crosscheck_does_not_upgrade_refund(tmp_path):
    db = mkdb(tmp_path)
    _seed_single_source(db, 17, "六017", "上海海港", "山东泰山", (1, 0))
    cache = tmp_path / "cache"
    _write_msi_cache(cache, [sp("周六017", "2026-10-10", "上海海港", "山东泰山", "1:0", "Refund")])
    before = _stored_state(db, 17)
    result = _crosscheck(db, cache, tmp_path, True)
    assert result["mismatch_count"] == 1 and result["wrote"] is False
    assert _stored_state(db, 17) == before
    assert "退款" in result["mismatch_matches"][0]["reason"]


def test_sporttery_crosscheck_rollback_restores_and_second_run_changes_nothing(tmp_path):
    db = mkdb(tmp_path)
    _seed_single_source(db, 11, "六011", "上海海港", "山东泰山", (2, 1))
    cache = tmp_path / "cache"
    _write_msi_cache(cache, [sp("周六011", "2026-10-11", "上海海港", "山东泰山", "2:1")])
    upgraded = _crosscheck(db, cache, tmp_path, True)
    audit = Path(upgraded["audit"])
    preview = R.rollback_sporttery_crosscheck(db, audit, tmp_path / "bk", tmp_path / "out", CROSSCHECK_NOW, apply=False)
    assert preview["restore_count"] == 1 and preview["wrote"] is False and preview["backup"] is None
    assert _stored_state(db, 11)[0][0] == "sporttery+5df_csl"
    restored = R.rollback_sporttery_crosscheck(db, audit, tmp_path / "bk", tmp_path / "out", CROSSCHECK_NOW, apply=True)
    assert restored["wrote"] is True and restored["backup"]
    log, score, flag = _stored_state(db, 11)
    assert log == ("5df_csl", None, "2:1", None, "{}")
    assert score == (2, 1, 3, "胜")
    assert flag == (None,)
    again = R.rollback_sporttery_crosscheck(db, audit, tmp_path / "bk", tmp_path / "out", CROSSCHECK_NOW, apply=True)
    assert again["restore_count"] == 0 and again["wrote"] is False and again["backup"] is None
    assert _stored_state(db, 11) == (log, score, flag)


def test_sporttery_crosscheck_rollback_skips_when_stored_score_changed(tmp_path):
    db = mkdb(tmp_path)
    _seed_single_source(db, 11, "六011", "上海海港", "山东泰山", (2, 1))
    cache = tmp_path / "cache"
    _write_msi_cache(cache, [sp("周六011", "2026-10-11", "上海海港", "山东泰山", "2:1")])
    upgraded = _crosscheck(db, cache, tmp_path, True)
    connection = sqlite3.connect(db)
    connection.execute("update results set home_goals = 9, total_goals = 10 where match_id = 11")
    connection.commit()
    connection.close()
    result = R.rollback_sporttery_crosscheck(
        db, Path(upgraded["audit"]), tmp_path / "bk", tmp_path / "out", CROSSCHECK_NOW, apply=True)
    assert result["skip_count"] == 1 and result["restore_count"] == 0 and result["wrote"] is False
    assert _stored_state(db, 11)[0][0] == "sporttery+5df_csl"
    assert "赛果表里的比分已经与审计时不同" in result["skip_matches"][0]["reason"]


def test_sporttery_crosscheck_cli_preview_does_not_write_database(tmp_path, capsys):
    db = mkdb(tmp_path)
    _seed_single_source(db, 11, "六011", "上海海港", "山东泰山", (2, 1))
    cache = tmp_path / "cache"
    _write_msi_cache(cache, [sp("周六011", "2026-10-11", "上海海港", "山东泰山", "2:1")])
    before = _stored_state(db, 11)
    R.main([
        "sporttery_crosscheck", "--db", db, "--out-dir", str(tmp_path / "out"),
        "--sporttery-dir", str(cache), "--sporttery-cache", str(cache),
        "--backup-root", str(tmp_path / "bk"),
    ])
    printed = capsys.readouterr().out
    assert "将升级" in printed and "本次没有修改数据库" in printed
    assert _stored_state(db, 11) == before
    assert not (tmp_path / "bk").exists()


def test_sporttery_crosscheck_help_describes_preview_and_rollback(capsys):
    with pytest.raises(SystemExit) as caught:
        R.main(["--help"])
    assert caught.value.code == 0
    text = capsys.readouterr().out
    assert "竞彩网二次核对" in text
    assert "--apply" in text and "--rollback" in text
    assert "不修改数据库" in text


def _late_match(mid, ko, created=None, home="主队", away="客队", jc="六001"):
    return {
        "id": mid,
        "jingcai_date": ko.date().isoformat() if hasattr(ko, "date") else "2026-11-24",
        "jc_id": jc,
        "kickoff_at": ko.isoformat(),
        "scope": "jingcai",
        "home": home,
        "away": away,
        "created_at": created.isoformat(sep=" ") if created is not None and created.tzinfo is None else (
            created.isoformat() if created is not None else None
        ),
    }


def test_window_missed_reason_late_row_and_service_gap():
    ko = dt.datetime(2026, 11, 24, 15, 45, tzinfo=TZ)
    m = _late_match(1, ko, created=dt.datetime(2026, 11, 26, 2, 37, tzinfo=TZ))
    # 行在截止后才入库，窗口内没有拉取。
    assert R.window_missed_reason(m, None) == "row_created_after_cutoff"
    # 窗口内已经拉过，即使建行偏晚也不再补。
    in_window = (ko + dt.timedelta(hours=4)).isoformat()
    assert R.window_missed_reason(m, in_window) is None
    # 行早已存在，但窗口内没有拉取记录：视为服务未在窗口内跑起来。
    early = _late_match(2, ko, created=dt.datetime(2026, 11, 21, 18, 0, tzinfo=TZ))
    assert R.window_missed_reason(early, None) == "no_pull_in_window"
    after = (ko + dt.timedelta(hours=7)).isoformat()
    assert R.window_missed_reason(early, after) == "first_pull_after_cutoff"


def test_due_still_stops_after_cutoff():
    ko = dt.datetime(2026, 11, 26, 4, 0, tzinfo=TZ)
    m = {"kickoff_at": ko.isoformat()}
    assert not R.due(m, None, ko + dt.timedelta(hours=6, minutes=1))
    assert R.due(m, None, ko + dt.timedelta(hours=5, minutes=59))


def test_late_backfill_candidates_honors_lookback_void_and_attempts(tmp_path):
    db = mkdb(tmp_path)
    c = sqlite3.connect(db)
    c.execute("alter table matches add column created_at text")
    c.execute(
        "insert into matches(id, match_uid, scope, jingcai_date, jc_id, home_team, away_team, kickoff_at, created_at) "
        "values (10,'c','jingcai','2026-11-24','二001','纽卡斯尔喷气机','柏太阳神',"
        "'2026-11-24T15:45:00+08:00','2026-11-26 02:37:58')"
    )
    # 更早的历史缺口：不应进入 7 天回看。
    c.execute(
        "insert into matches(id, match_uid, scope, jingcai_date, jc_id, home_team, away_team, kickoff_at, created_at) "
        "values (11,'d','jingcai','2026-10-15','四007','吉达国民','利雅得胜利',"
        "'2026-10-16T02:00:00+08:00','2026-10-13 18:03:18')"
    )
    # 已退票：不应再写分。
    c.execute(
        "insert into matches(id, match_uid, scope, jingcai_date, jc_id, home_team, away_team, kickoff_at, created_at) "
        "values (12,'e','jingcai','2026-11-27','五004','芬洛','瓦尔韦克',"
        "'2026-11-28T03:00:00+08:00','2026-11-26 02:37:58')"
    )
    R.ensure_schema(c)
    now_flag = dt.datetime(2026, 11, 29, 18, 0, tzinfo=TZ)
    c.execute(
        "insert into result_ingest_flags(match_id, flag, detail_json, first_seen_at, last_seen_at) "
        "values (12, 'refund', '{}', ?, ?)",
        (R.iso(now_flag), R.iso(now_flag)),
    )
    c.commit()
    now = dt.datetime(2026, 11, 27, 12, 0, tzinfo=TZ)
    found = R.late_backfill_candidates(c, now, {"last_pull": {}, "late_backfill_attempted": {}})
    ids = [m["id"] for m in found]
    assert 10 in ids
    assert 11 not in ids
    assert 12 not in ids
    # 窗口内已经拉过的场次不会进入。
    pulled = R.late_backfill_candidates(
        c, now, {"last_pull": {"10": "2026-11-24T20:00:00+08:00"}, "late_backfill_attempted": {}},
    )
    assert [m["id"] for m in pulled] == []
    # 已经尝试过一次的场次不会再进。
    attempted = R.late_backfill_candidates(
        c, now, {"last_pull": {}, "late_backfill_attempted": {"10": {"at": "2026-11-27T10:00:00+08:00", "attempts": 1}}},
    )
    assert [m["id"] for m in attempted] == []
    c.close()


def test_late_backfill_dry_run_does_not_mark_or_write(tmp_path, monkeypatch):
    db = mkdb(tmp_path)
    c = sqlite3.connect(db)
    c.execute("alter table matches add column created_at text")
    c.execute(
        "insert into matches(id, match_uid, scope, jingcai_date, jc_id, home_team, away_team, kickoff_at, created_at) "
        "values (20,'f','jingcai','2026-11-24','二002','大田市民','北京国安',"
        "'2026-11-24T18:00:00+08:00','2026-11-26 02:37:58')"
    )
    c.commit()
    c.close()
    out = tmp_path / "out"
    out.mkdir()
    args = argparse.Namespace(
        db=db,
        since=None,
        csl_dir=str(out / "csl"),
        sporttery_dir=str(out / "sp"),
        extra_sporttery_dir=[],
        backup_root=str(tmp_path / "bk"),
        out_dir=str(out),
        call_log=str(out / "call_log.tsv"),
        no_sporttery_fetch=True,
        late_lookback_hours=24 * 7,
    )
    monkeypatch.setattr(R, "try_fetch_sporttery", lambda *a, **k: False)
    st = R.State(out / "state.json")
    now = dt.datetime(2026, 11, 27, 12, 0, tzinfo=TZ)
    result = R.run_late_backfill(args, st, None, now, lambda *a: None, dry_run=True)
    assert result["dry_run"] is True
    assert result["due"] == 1
    assert result["inserted"] == 0
    assert "20" not in (st.d.get("late_backfill_attempted") or {})
    con = sqlite3.connect(db)
    assert con.execute("select count(*) from results where match_id=20").fetchone()[0] == 0
    con.close()


def test_late_backfill_apply_writes_once_and_marks_attempt(tmp_path, monkeypatch):
    db = mkdb(tmp_path)
    c = sqlite3.connect(db)
    c.execute("alter table matches add column created_at text")
    c.execute(
        "insert into matches(id, match_uid, scope, jingcai_date, jc_id, home_team, away_team, kickoff_at, created_at) "
        "values (21,'g','jingcai','2026-11-24','二003','上海海港','武里南联',"
        "'2026-11-24T20:15:00+08:00','2026-11-26 02:37:58')"
    )
    c.commit()
    c.close()
    out = tmp_path / "out"
    out.mkdir()
    spo = {("2026-11-24", "二003"): {
        "matchNumStr": "周二003", "matchDate": "2026-11-24",
        "homeTeam": "上海海港", "awayTeam": "武里南联",
        "allHomeTeam": "上海海港", "allAwayTeam": "武里南联",
        "sectionsNo999": "3:1", "poolStatus": "Payout",
    }}
    csl = {("2026-11-24", "二003"): {"status": "finished", "status_code": "full", "goals": {"home": 3, "away": 1}}}
    monkeypatch.setattr(R, "load_sporttery", lambda dirs: spo)
    monkeypatch.setattr(R, "load_csl", lambda dirs: csl)
    monkeypatch.setattr(R, "try_fetch_sporttery", lambda *a, **k: False)
    monkeypatch.setattr(R, "_refresh_market_settle", lambda *a, **k: {"applied": False, "skipped": "test"})
    monkeypatch.setattr(R, "_enqueue_xg_after_results", lambda *a, **k: {"enqueued": 0})
    monkeypatch.setattr(R, "_observe_result_names", lambda *a, **k: {"observed": [], "errors": [], "match_text_rewritten": False})
    args = argparse.Namespace(
        db=db,
        since=None,
        csl_dir=str(out / "csl"),
        sporttery_dir=str(out / "sp"),
        extra_sporttery_dir=[],
        backup_root=str(tmp_path / "bk"),
        out_dir=str(out),
        call_log=str(out / "call_log.tsv"),
        no_sporttery_fetch=True,
        late_lookback_hours=24 * 7,
    )
    st = R.State(out / "state.json")
    now = dt.datetime(2026, 11, 27, 12, 0, tzinfo=TZ)
    result = R.run_late_backfill(args, st, None, now, lambda *a: None, dry_run=False)
    assert result["inserted"] == 1
    assert "21" in st.d["late_backfill_attempted"]
    con = sqlite3.connect(db)
    assert con.execute("select home_goals, away_goals from results where match_id=21").fetchone() == (3, 1)
    con.close()
    # 第二次不再写入、也不再入选。
    result2 = R.run_late_backfill(args, st, None, now, lambda *a: None, dry_run=False)
    assert result2["due"] == 0
    assert result2["inserted"] == 0
