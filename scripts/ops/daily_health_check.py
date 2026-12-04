#!/usr/bin/env python3
"""Server-side health snapshot for 10:30 / 20:30 Asia/Shanghai checks.

No secrets in output. Exit 0 = all good, 1 = warnings, 2 = critical.
Does not start/stop units, does not write formal DB, does not call paid APIs
beyond reading already-written status files.

Also reports capture/result/rescue/InferSports *gaps* from local files and a
read-only formal DB query. Still does not call paid APIs.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=8))
OPS_DIR = Path(__file__).resolve().parent
if str(OPS_DIR) not in sys.path:
    sys.path.insert(0, str(OPS_DIR))

SOURCE_OUTAGE_PATH = Path(os.environ.get("FAT_HEALTH_OUTAGE_PATH", "/opt/football-data/ops/status/source_outage.json"))
LIVE_ROOT = Path(os.environ.get("FAT_HEALTH_LIVE_ROOT", "/opt/football-data/odds-data/5dollar/live"))
LEDGER_INDEX = Path(os.environ.get("FAT_HEALTH_LEDGER_INDEX", "/opt/football-data/odds-data/5dollar/live/outage_ledger/index.json"))
SKIP_SYSTEMD = os.environ.get("FAT_HEALTH_SKIP_SYSTEMD", "").strip() in {"1", "true", "yes"}
WIN_AFTER_MIN = 10

UNITS_ACTIVE = [
    "football-analyze-api.service",
    "football-live-capture.service",
    "football-result-ingest.service",
]
TIMERS = [
    "football-quota-alert.timer",
    "football-formal-backup.timer",
    "football-data-co-uk.timer",
    "football-infersports-daily.timer",
    "football-health-check.timer",
]
STATUS_FILES = {
    "quota_alert": Path("/opt/football-data/alerts/status/last.json"),
    "formal_backup": Path("/opt/football-data/formal-backups/status/last.json"),
    "football_data_co_uk": Path("/opt/football-data/jobs/football-data-co-uk/status/last.json"),
    "infersports_daily": Path("/opt/football-data/jobs/infersports/status/last.json"),
}
ALERT_DIR = Path("/opt/football-data/alerts")
FORMAL = Path(os.environ.get("FAT_HEALTH_FORMAL_DB", "/opt/football-data/app_latest.db"))
ISOLATED = Path("/opt/football-data/research/v2d3/app.db")
LAST_BACKUP = Path("/opt/football-data/formal-backups/last_backup.json")
LAST_YPC = Path("/opt/football-data/formal-backups/last_ypc_copy.json")
LAST_MSI = Path("/opt/football-data/formal-backups/last_msi_copy.json")  # historical only; 36h warning uses YuePC
LOG = Path(os.environ.get("FAT_HEALTH_LOG", "/opt/football-data/ops/logs/health_check.log"))
OUT_DIR = Path(os.environ.get("FAT_HEALTH_OUT_DIR", "/opt/football-data/ops/status"))
# Formal DB inode after the 2026-11-26 promotion (previously 100663525).
EXPECTED_FORMAL_INODE = 101130701


def now() -> datetime:
    return datetime.now(TZ)


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def run(cmd: list[str]) -> tuple[int, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        return proc.returncode, (proc.stdout or "").strip()
    except Exception as exc:
        return 99, f"{type(exc).__name__}: {exc}"


def load_json(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"_error": f"{type(exc).__name__}: {exc}"}


def age_hours(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        return (now() - dt).total_seconds() / 3600.0
    except Exception:
        return None


def unit_active(name: str) -> str:
    code, out = run(["systemctl", "is-active", name])
    return out or f"unknown(exit={code})"


def timer_info(name: str) -> dict:
    code, out = run(["systemctl", "show", name, "--property=ActiveState,SubState,LastTriggerUSec,NextElapseUSecRealtime,Unit"])
    info = {"unit": name, "raw_exit": code}
    for line in (out or "").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            info[k] = v
    info["is_active"] = unit_active(name)
    # last result of the corresponding service
    svc = name.replace(".timer", ".service")
    _, result = run(["systemctl", "show", svc, "--property=ActiveState,Result,ExecMainStatus,ExecMainStartTimestamp,ExecMainExitTimestamp"])
    svc_info = {}
    for line in (result or "").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            svc_info[k] = v
    info["service"] = svc_info
    return info


def tail_log(path: Path, n: int = 8) -> list[str]:
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return lines[-n:]
    except Exception:
        return []



def parse_dt(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        return dt.astimezone(TZ)
    except Exception:
        return None



def format_expected_outage(outage: dict, gaps: dict, ledger: dict | None) -> str:
    started = outage.get("started_at") or "未知开始时间"
    mode = outage.get("mode")
    reason = outage.get("reason") or "未标明原因"
    probe = outage.get("last_probe") if isinstance(outage.get("last_probe"), dict) else {}
    http = outage.get("http") if outage.get("http") is not None else probe.get("http")
    code = outage.get("error_code") or probe.get("error_code")
    live = (gaps or {}).get("live") or {}
    cutoff = (gaps or {}).get("cutoff_no_result") or {}
    kinds = {}
    recov = {}
    missing_plan = list(live.get("missing_plan_days") or [])
    gap_n = int(live.get("gap_targets") or 0)
    if isinstance(ledger, dict) and not ledger.get("_error"):
        totals = ledger.get("totals") or {}
        if totals.get("gaps") is not None:
            gap_n = int(totals.get("gaps") or 0)
        kinds = totals.get("gap_kinds") or {}
        recov = totals.get("gap_recoverability") or {}
        if ledger.get("missing_plan_days"):
            missing_plan = list(ledger.get("missing_plan_days"))
    kind_txt = "、".join(f"{k} {v}" for k, v in kinds.items()) or "详见近3日状态扫描"
    recov_txt = "、".join(f"{k} {v}" for k, v in recov.items())
    missing_txt = ",".join(missing_plan) if missing_plan else "无"
    cutoff_n = cutoff.get("count")
    if isinstance(ledger, dict) and isinstance((ledger.get("cutoff_no_result") or {}).get("count"), int):
        cutoff_n = ledger["cutoff_no_result"]["count"]
    parts = [
        f"预期中断：5DF 自 {started} 起 mode={mode} reason={reason}",
        f"上次探测 http={http} code={code}",
        f"缺口 {gap_n} 条（{kind_txt}" + (f"；可补性 {recov_txt}" if recov_txt else "") + "）",
        f"缺清单日期 {missing_txt}",
        f"赛果过截止仍无比分 {cutoff_n if cutoff_n is not None else '未知'} 场",
        "这不是新的采集宕机事故",
    ]
    return "；".join(parts) + "。"


def apply_expected_outage(outage_doc, gaps, ledger, warnings: list[str], critical: list[str]):
    """中断模式下，把 5DF 采空从「新事故」改写成「预期中断」；其它告警不动。"""
    expected = {"active": False}
    if not isinstance(outage_doc, dict) or outage_doc.get("_error"):
        return expected, warnings, critical
    mode = outage_doc.get("mode")
    if mode not in ("outage", "quota_exhausted", "manual_hold"):
        expected = {"active": False, "mode": mode}
        return expected, warnings, critical
    msg = format_expected_outage(outage_doc, gaps, ledger if isinstance(ledger, dict) else None)
    expected = {
        "active": True,
        "mode": mode,
        "message": msg,
        "started_at": outage_doc.get("started_at"),
        "reason": outage_doc.get("reason"),
        "http": outage_doc.get("http"),
        "error_code": outage_doc.get("error_code"),
    }
    live_msg = ((gaps or {}).get("live") or {}).get("_gap_warning")
    new_warnings = []
    for w in warnings:
        if live_msg and w == live_msg:
            continue
        if w.startswith("live capture:"):
            continue
        new_warnings.append(w)
    new_warnings.append(msg)
    # 5DF 采空本身不升格为严重事故；守护停了等原有 critical 仍保留
    return expected, new_warnings, critical


def collect_gaps() -> tuple[dict, list[str], list[str]]:
    """Local-file gap audit. Returns (section, warnings, critical)."""
    warnings: list[str] = []
    critical: list[str] = []
    live_root = LIVE_ROOT
    qroot = live_root / "rescue_queue"
    today = now().date()
    days = [(today - timedelta(days=i)).isoformat() for i in range(0, 3)]
    live = {
        "days": {},
        "missed_targets": 0,
        "http_error_targets": 0,
        "skipped_outage_targets": 0,
        "pending_or_unmarked": 0,
        "missing_plan_days": [],
        "gap_targets": 0,
    }
    for D in days:
        cap_path = live_root / "state" / f"captured_{D}.json"
        plan_path = live_root / "plan" / f"{D}.json"
        doc = load_json(cap_path) or {}
        items = doc if isinstance(doc, dict) else {}
        if isinstance(doc, dict) and doc.get("targets") and not any("|" in str(k) for k in doc):
            items = doc.get("targets") or {}
        missed, pending, httpish, skipped = [], [], [], []
        if isinstance(items, dict):
            for k, v in items.items():
                if not isinstance(v, dict):
                    continue
                st = v.get("status")
                if st == "missed":
                    missed.append(k)
                elif st == "skipped_outage":
                    skipped.append(k)
                elif st and str(st).startswith("http_"):
                    httpish.append(k)
                elif st in (None, "pending"):
                    pending.append(k)
        plan = load_json(plan_path)
        missing_plan = not bool(plan) and D < today.isoformat()
        if missing_plan:
            live["missing_plan_days"].append(D)
        # 已过窗口但 state 里没有这条
        unmarked = []
        if isinstance(plan, dict):
            for tgt in plan.get("targets") or []:
                if not isinstance(tgt, dict):
                    continue
                tk = tgt.get("target_key")
                at = parse_dt(tgt.get("target_at"))
                if not tk or at is None:
                    continue
                if now() <= at + timedelta(minutes=WIN_AFTER_MIN):
                    continue
                ent = items.get(tk) if isinstance(items, dict) else None
                if not isinstance(ent, dict) or not ent.get("status"):
                    unmarked.append(tk)
                    if tk not in pending:
                        pending.append(tk)
        gap_n = len(missed) + len(httpish) + len(skipped) + len(unmarked)
        live["days"][D] = {
            "captured_file": cap_path.is_file(),
            "plan_file": plan_path.is_file(),
            "missing_plan": missing_plan,
            "missed": len(missed),
            "http_error": len(httpish),
            "skipped_outage": len(skipped),
            "pending_or_unmarked": len(pending),
            "gap_targets": gap_n,
            "missed_sample": missed[:8],
            "http_sample": httpish[:8],
        }
        live["missed_targets"] += len(missed)
        live["http_error_targets"] += len(httpish)
        live["skipped_outage_targets"] += len(skipped)
        live["pending_or_unmarked"] += len(pending)
        live["gap_targets"] += gap_n
    live_gap_msg = None
    if live["gap_targets"] or live["missing_plan_days"]:
        parts = []
        if live["missed_targets"]:
            parts.append(f"missed {live['missed_targets']}")
        if live["http_error_targets"]:
            parts.append(f"http_* {live['http_error_targets']}")
        if live["skipped_outage_targets"]:
            parts.append(f"skipped_outage {live['skipped_outage_targets']}")
        if live["pending_or_unmarked"]:
            parts.append(f"unmarked {live['pending_or_unmarked']}")
        if live["missing_plan_days"]:
            parts.append("缺清单 " + ",".join(live["missing_plan_days"]))
        live_gap_msg = (
            "live capture: " + ", ".join(parts) +
            f" in last 3 jingcai days (total_gap_targets={live['gap_targets']})"
        )
        warnings.append(live_gap_msg)
    live["_gap_warning"] = live_gap_msg

    pending_files = list((qroot / "pending").glob("*.json")) if (qroot / "pending").is_dir() else []
    done_n = len(list((qroot / "done").glob("*.json"))) if (qroot / "done").is_dir() else 0
    failed_n = len(list((qroot / "failed").glob("*.json"))) if (qroot / "failed").is_dir() else 0
    consume_log = qroot / "logs" / "consume.jsonl"
    last_consume = None
    if consume_log.is_file():
        lines = consume_log.read_text(encoding="utf-8", errors="replace").splitlines()
        for line in reversed(lines[-50:]):
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            last_consume = ev.get("at") or last_consume
            if last_consume:
                break
    oldest = None
    for f in pending_files:
        mt = datetime.fromtimestamp(f.stat().st_mtime, TZ)
        if oldest is None or mt < oldest:
            oldest = mt
    rescue = {
        "pending": len(pending_files),
        "done": done_n,
        "failed": failed_n,
        "last_consume_at": last_consume,
        "oldest_pending_at": iso(oldest) if oldest else None,
        "consume_log_exists": consume_log.is_file(),
    }
    if pending_files:
        age_h = (now() - oldest).total_seconds() / 3600.0 if oldest else None
        consume_age = age_hours(last_consume)
        if age_h is not None and age_h >= 6 and (consume_age is None or consume_age >= 6):
            warnings.append(
                f"rescue queue stuck: {len(pending_files)} pending, oldest {age_h:.1f}h, "
                f"last consume={last_consume or 'never'} "
                "(live-capture daemon only enqueues; rescue-consume has no timer)"
            )
        elif age_h is not None and age_h >= 6:
            warnings.append(
                f"rescue queue: {len(pending_files)} pending, oldest {age_h:.1f}h"
            )

    cutoff = {"count": 0, "sample": []}
    formal = Path("/opt/football-data/app_latest.db")
    if formal.is_file():
        try:
            import sqlite3
            con = sqlite3.connect(f"file:{formal}?mode=ro", uri=True, timeout=10)
            con.execute("pragma query_only=on")
            rows = con.execute(
                "select m.id, m.jingcai_date, m.jc_id, m.home_team, m.away_team, m.kickoff_at, "
                "f.first_seen_at from result_ingest_flags f "
                "join matches m on m.id=f.match_id "
                "left join results r on r.match_id=m.id "
                "where f.flag='no_result_after_cutoff' and f.resolved_at is null "
                "and r.match_id is null "
                "and not exists ("
                "  select 1 from result_ingest_flags v "
                "  where v.match_id=f.match_id "
                "    and v.flag in ('refund','postponed','cancelled','abandoned') "
                "    and v.resolved_at is null"
                ") "
                "order by m.kickoff_at limit 20"
            ).fetchall()
            n = con.execute(
                "select count(*) from result_ingest_flags f left join results r on r.match_id=f.match_id "
                "where f.flag='no_result_after_cutoff' and f.resolved_at is null and r.match_id is null "
                "and not exists ("
                "  select 1 from result_ingest_flags v "
                "  where v.match_id=f.match_id "
                "    and v.flag in ('refund','postponed','cancelled','abandoned') "
                "    and v.resolved_at is null"
                ")"
            ).fetchone()[0]
            con.close()
            cutoff["count"] = int(n or 0)
            cutoff["sample"] = [
                {"id": r[0], "jingcai_date": r[1], "jc_id": r[2], "home": r[3], "away": r[4],
                 "kickoff_at": r[5], "first_seen_at": r[6]}
                for r in rows
            ]
        except Exception as exc:
            cutoff["error"] = f"{type(exc).__name__}: {exc}"
            warnings.append(f"cutoff-flag query failed: {type(exc).__name__}")
    if cutoff["count"]:
        warnings.append(
            f"result ingest: {cutoff['count']} matches still have no_result_after_cutoff and no score"
        )

    is_state = Path("/opt/football-data/jobs/infersports/backfill/logs/infersports_daily_state.json")
    is_runs = Path("/opt/football-data/jobs/infersports/backfill/logs/infersports_daily_runs.jsonl")
    is_merged = Path("/opt/football-data/jobs/infersports/backfill/merged/infersports_daily")
    infer = {"last_done": None, "yesterday_in_done": None, "last_run_days": None, "skipped_reserve": False, "merged_yesterday": None}
    state = load_json(is_state) or {}
    done = (state.get("done") or {}) if isinstance(state, dict) else {}
    if done:
        infer["last_done"] = sorted(done)[-1]
        yday = (today - timedelta(days=1)).isoformat()
        infer["yesterday_in_done"] = yday in done
        infer["merged_yesterday"] = (is_merged / f"{yday}.json").is_file()
        if yday not in done:
            warnings.append(
                f"InferSports state.done last={infer['last_done']}, yesterday {yday} not paged"
            )
        elif not infer["merged_yesterday"]:
            warnings.append(
                f"InferSports {yday} is in state.done but merged json is missing"
            )
        else:
            yinfo = done.get(yday) or {}
            infer["yesterday_finished"] = yinfo.get("finished")
            if yinfo.get("finished") == 0 and not yinfo.get("skipped"):
                warnings.append(
                    f"InferSports {yday} is in state.done with finished=0 "
                    "(API returned no events; task success is not the same as data collected)"
                )
    last_run_days = None
    if is_runs.is_file():
        lines = is_runs.read_text(encoding="utf-8", errors="replace").splitlines()
        for line in reversed(lines[-8:]):
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            last_run_days = ev.get("days")
            infer["last_run_at"] = ev.get("at")
            infer["usage_before"] = ev.get("usage_before")
            break
    infer["last_run_days"] = last_run_days
    if isinstance(last_run_days, list) and last_run_days:
        if all(isinstance(x, dict) and x.get("skipped") == "reserve" for x in last_run_days):
            infer["skipped_reserve"] = True
            warnings.append(
                "InferSports last official run only skipped days as reserve "
                f"(usage_before={infer.get('usage_before')}); task success is not the same as data collected"
            )
        empty_days = [
            x.get("day") for x in last_run_days
            if isinstance(x, dict) and x.get("finished") == 0 and not x.get("skipped")
        ]
        if empty_days:
            infer["finished_zero_days"] = empty_days
            unmarked = [
                x.get("day") for x in last_run_days
                if isinstance(x, dict) and x.get("finished") == 0 and x.get("not_marked_done")
            ]
            if unmarked:
                infer["finished_zero_not_marked_done"] = unmarked
                warnings.append(
                    "InferSports last official run got finished=0 for "
                    + ", ".join(str(d) for d in empty_days)
                    + " and did not mark them done (will retry). "
                    "/v1/events often no longer returns yesterday at 09:05"
                )
            else:
                warnings.append(
                    "InferSports last official run marked "
                    + ", ".join(str(d) for d in empty_days)
                    + " done with finished=0 "
                    "(API returned no events; task success is not the same as data collected)"
                )

    section = {"live": live, "rescue_queue": rescue, "cutoff_no_result": cutoff, "infersports": infer}
    return section, warnings, critical


def main() -> int:
    started = now()
    warnings: list[str] = []
    critical: list[str] = []
    report: dict = {
        "job": "health_check",
        "checked_at": iso(started),
        "tz": "Asia/Shanghai",
        "units": {},
        "timers": {},
        "jobs": {},
        "alerts": {},
        "databases": {},
        "logs_tail": {},
        "warnings": warnings,
        "critical": critical,
    }

    for name in UNITS_ACTIVE:
        state = unit_active(name)
        report["units"][name] = state
        if state != "active":
            critical.append(f"{name} is {state}")

    for name in TIMERS:
        info = timer_info(name)
        report["timers"][name] = info
        if info.get("is_active") != "active":
            critical.append(f"{name} is {info.get('is_active')}")
        result = (info.get("service") or {}).get("Result")
        if result and result not in ("success", "exit-code", ""):
            # oneshot success is 'success'; 'exit-code' can appear; fail is 'failed'
            if result == "failed":
                critical.append(f"{name} last service Result=failed")

    for key, path in STATUS_FILES.items():
        data = load_json(path)
        report["jobs"][key] = {"path": str(path), "status": data}
        if data is None:
            warnings.append(f"{key}: no last status yet ({path})")
            continue
        if data.get("_error"):
            warnings.append(f"{key}: status unreadable: {data['_error']}")
            continue
        if data.get("ok") is False:
            # quota_alert ok=False is a wrapper/checker error, not a usage alert
            critical.append(f"{key}: last run failed: {data.get('error') or data.get('exit_code')}")
        if key == "quota_alert" and data.get("alert_condition"):
            warnings.append(f"quota_alert: checker reported alert_condition, files={data.get('alert_files')}")
        finished = data.get("finished_at") or data.get("created_at")
        hours = age_hours(finished)
        limits = {
            "quota_alert": 1.0,          # 15 min job, stale after 1h
            "formal_backup": 36.0,       # daily
            "football_data_co_uk": 96.0, # Wed/Sun, stale after 4d
            "infersports_daily": 36.0,   # daily; health-only first day is still a run
        }
        if hours is not None and hours > limits[key]:
            warnings.append(f"{key}: last success/finish is {hours:.1f}h ago (limit {limits[key]}h)")

    alert_files = sorted(p.name for p in ALERT_DIR.glob("ALERT*") if p.is_file())
    # also common patterns
    alert_files += [p.name for p in ALERT_DIR.glob("*.ALERT") if p.is_file() and p.name not in alert_files]
    latest = load_json(ALERT_DIR / "quota_latest.json")
    report["alerts"] = {
        "alert_files": alert_files,
        "quota_latest_present": latest is not None,
        "quota_latest_summary": None,
    }
    if latest and isinstance(latest, dict):
        # keep only high-level non-secret fields
        keep = {k: latest[k] for k in ("ok", "checked_at", "alerts", "providers", "skipped") if k in latest}
        # providers may contain remaining counts — useful, no keys
        prov = latest.get("results") or latest.get("providers") or latest.get("checks")
        if isinstance(prov, dict):
            slim = {}
            for name, val in prov.items():
                if isinstance(val, dict):
                    slim[name] = {k: val[k] for k in ("ok", "skipped", "reason", "remaining", "used", "status", "alert") if k in val}
                else:
                    slim[name] = val
            keep["provider_slim"] = slim
        report["alerts"]["quota_latest_summary"] = keep
    if alert_files:
        warnings.append(f"alert files present: {alert_files}")

    def db_info(path: Path) -> dict:
        if not path.is_file():
            return {"path": str(path), "exists": False}
        st = path.stat()
        return {
            "path": str(path),
            "exists": True,
            "inode": st.st_ino,
            "size": st.st_size,
            "mtime": datetime.fromtimestamp(st.st_mtime, TZ).isoformat(timespec="seconds"),
            "mode": oct(st.st_mode & 0o777),
            "uid": st.st_uid,
            "gid": st.st_gid,
        }

    formal = db_info(FORMAL)
    isolated = db_info(ISOLATED)
    report["databases"]["formal"] = formal
    report["databases"]["isolated_v2d3"] = isolated
    report["databases"]["last_backup"] = load_json(LAST_BACKUP)
    report["databases"]["last_ypc_copy"] = load_json(LAST_YPC)
    report["databases"]["last_msi_copy"] = load_json(LAST_MSI)  # historical; not used for 36h offsite warning
    if not formal.get("exists"):
        critical.append("formal DB missing")
    elif formal.get("inode") != EXPECTED_FORMAL_INODE:
        warnings.append(
            f"formal inode is {formal.get('inode')}, expected {EXPECTED_FORMAL_INODE} "
            "(inode change means the formal file was replaced)"
        )

    last_bu = report["databases"]["last_backup"]
    if last_bu and last_bu.get("formal_inode") and formal.get("inode") and last_bu["formal_inode"] != formal["inode"]:
        warnings.append("last_backup formal_inode differs from live formal inode")
    ypc = report["databases"]["last_ypc_copy"]
    if ypc is None:
        warnings.append("no last_ypc_copy.json yet (server snapshot may still be fine)")
    else:
        hours = age_hours(ypc.get("copied_at") or ypc.get("finished_at"))
        if hours is not None and hours > 36:
            warnings.append(f"YuePC copy is {hours:.1f}h old")

    report["logs_tail"] = {
        "quota": tail_log(Path("/opt/football-data/alerts/logs/quota_alert.log")),
        "formal_backup": tail_log(Path("/opt/football-data/formal-backups/logs/formal_backup.log")),
        "football_data": tail_log(Path("/opt/football-data/jobs/football-data-co-uk/logs/football-data-co-uk.log")),
        "infersports": tail_log(Path("/opt/football-data/jobs/infersports/logs/infersports.log")),
    }

    gaps, gap_warnings, gap_critical = collect_gaps()
    report["gaps"] = gaps
    outage_doc = load_json(SOURCE_OUTAGE_PATH)
    ledger_idx = load_json(LEDGER_INDEX)
    expected, gap_warnings, gap_critical = apply_expected_outage(
        outage_doc, gaps, ledger_idx, gap_warnings, gap_critical
    )
    report["source_outage"] = {
        "path": str(SOURCE_OUTAGE_PATH),
        "present": isinstance(outage_doc, dict) and not outage_doc.get("_error"),
        "mode": (outage_doc or {}).get("mode") if isinstance(outage_doc, dict) else None,
        "reason": (outage_doc or {}).get("reason") if isinstance(outage_doc, dict) else None,
        "started_at": (outage_doc or {}).get("started_at") if isinstance(outage_doc, dict) else None,
        "http": (outage_doc or {}).get("http") if isinstance(outage_doc, dict) else None,
        "error_code": (outage_doc or {}).get("error_code") if isinstance(outage_doc, dict) else None,
        "recovery_candidate_at": (outage_doc or {}).get("recovery_candidate_at") if isinstance(outage_doc, dict) else None,
        "last_probe": (outage_doc or {}).get("last_probe") if isinstance(outage_doc, dict) else None,
    }
    report["expected_outage"] = expected
    warnings.extend(gap_warnings)
    critical.extend(gap_critical)

    report["ok"] = not critical
    report["level"] = "critical" if critical else ("warning" if warnings else "ok")
    finished = now()
    report["finished_at"] = iso(finished)

    stamp = started.strftime("%Y%m%d_%H%M")
    out_path = OUT_DIR / f"health_{stamp}.json"
    latest_path = OUT_DIR / "latest.json"
    text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    summary = (
        f"{started.strftime('%Y-%m-%d %H:%M:%S %z')} level={report['level']} "
        f"critical={len(critical)} warnings={len(warnings)} "
        f"units={report['units']} alerts={alert_files}\n"
    )
    if critical:
        summary += "  critical: " + "; ".join(critical) + "\n"
    if warnings:
        summary += "  warnings: " + "; ".join(warnings) + "\n"

    try:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.chmod(tmp, 0o644)
        tmp.replace(out_path)
        tmp2 = latest_path.with_name("latest.json.tmp")
        tmp2.write_text(text, encoding="utf-8")
        os.chmod(tmp2, 0o644)
        tmp2.replace(latest_path)
    except OSError as exc:
        # Exit 2 so systemd SuccessExitStatus=0 1 cannot treat a write failure as success.
        print(f"failed to write health snapshot: {exc}", file=sys.stderr)
        try:
            LOG.parent.mkdir(parents=True, exist_ok=True)
            with LOG.open("a", encoding="utf-8") as fh:
                fh.write(summary + f"  write_failed: {exc}\n")
        except OSError:
            pass
        return 2

    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(summary)
    except OSError as exc:
        print(f"snapshot written but failed to append log: {exc}", file=sys.stderr)
        # Snapshot already written; keep the normal ok/warning/critical exit code.
    print(summary, end="")
    print(f"wrote {out_path}")
    if critical:
        return 2
    if warnings:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
