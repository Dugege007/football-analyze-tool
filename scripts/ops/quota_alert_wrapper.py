#!/usr/bin/env python3
"""Run the existing quota checker and record status/logs.

Checker exits: 0 ok, 1 alerts present, 2 checker error.
This wrapper maps exit 1 -> 0 so the systemd timer does not flap on a
real (and already filed) alert. Exit 2 and crashes stay failed.

API-Football remains skipped=disabled_by_operator inside the checker.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

TZ = timezone(timedelta(hours=8))
CHECKER = Path("/opt/football-data/alerts/check_api_quota_alerts.py")
LOG = Path("/opt/football-data/alerts/logs/quota_alert.log")
STATUS = Path("/opt/football-data/alerts/status/last.json")
PYTHON = "/usr/bin/python3.12"


def now() -> datetime:
    return datetime.now(TZ)


def append_log(text: str) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(text)
        if not text.endswith("\n"):
            fh.write("\n")


def write_status(payload: dict) -> None:
    STATUS.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATUS.with_name("last.json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o644)
    tmp.replace(STATUS)



def hook_source_outage() -> str | None:
    """用刚写好的 quota_latest.json 更新中断旗标。失败只记日志，不影响预警退出码。"""
    ops = Path("/opt/football-data/ops/scripts")
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    latest = Path("/opt/football-data/alerts/quota_latest.json")
    if not latest.is_file():
        return "quota_latest missing"
    try:
        import source_outage as so
    except Exception as exc:
        return f"import_failed {type(exc).__name__}: {exc}"
    try:
        current = so.load_doc()
        data = so.extract_5df_from_quota_file(latest)
        doc = so.apply_from_quota_latest(data, current, set_by="quota_alert_auto")
        so.save_doc(doc, event="quota-alert-hook")
        return f"mode={doc.get('mode')} streak={doc.get('fail_streak')} recovery={doc.get('recovery_candidate_at')}"
    except Exception as exc:
        return f"hook_failed {type(exc).__name__}: {exc}"



def main() -> int:
    started = now()
    ts = started.strftime("%Y-%m-%d %H:%M:%S %z")
    if not CHECKER.is_file():
        append_log(f"{ts} ERROR checker missing {CHECKER}\n")
        write_status({"job": "quota_alert", "ok": False, "error": "checker missing",
                      "started_at": started.isoformat(timespec="seconds")})
        return 2
    append_log(f"{ts} start checker={CHECKER}\n")
    try:
        proc = subprocess.run(
            [PYTHON, str(CHECKER)],
            capture_output=True,
            text=True,
            env=os.environ.copy(),
        )
    except Exception as exc:
        append_log(f"{ts} ERROR spawn {type(exc).__name__}: {exc}\n")
        write_status({"job": "quota_alert", "ok": False, "error": str(exc),
                      "started_at": started.isoformat(timespec="seconds")})
        return 2
    out = (proc.stdout or "") + (proc.stderr or "")
    if out:
        append_log(out if out.endswith("\n") else out + "\n")
    finished = now()
    # Alert files, if any, are written by the checker itself under /opt/football-data/alerts/
    alert_files = sorted(
        p.name for p in CHECKER.parent.glob("*")
        if p.is_file() and p.name.upper().startswith("ALERT")
    )
    payload = {
        "job": "quota_alert",
        "ok": proc.returncode in (0, 1),
        "checker_exit": proc.returncode,
        "alert_condition": proc.returncode == 1,
        "alert_files": alert_files,
        "started_at": started.isoformat(timespec="seconds"),
        "finished_at": finished.isoformat(timespec="seconds"),
        "mapped_exit": 0 if proc.returncode in (0, 1) else 2,
    }
    write_status(payload)
    append_log(
        f"{finished.strftime('%Y-%m-%d %H:%M:%S %z')} done checker_exit={proc.returncode} "
        f"alert_condition={payload['alert_condition']} alert_files={alert_files}\n"
    )
    if proc.returncode in (0, 1):
        try:
            hook_msg = hook_source_outage()
            if hook_msg:
                append_log(f"{finished.strftime('%Y-%m-%d %H:%M:%S %z')} source_outage {hook_msg}\n")
        except Exception as exc:
            append_log(f"{finished.strftime('%Y-%m-%d %H:%M:%S %z')} source_outage hook error {type(exc).__name__}: {exc}\n")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
