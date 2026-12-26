"""数据表与命令行共用的单竞彩日核对。只读原场、目标回执和盘口证据。"""
from __future__ import annotations

import json
import os
import sqlite3
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

from app import odds_audit, table_matches as tm
from app.collection_schedule import TZ_CN

INGESTS = {
    "captured": {"ingested", "pending", "failed"}, "recovered": {"recovered"},
    "error": {"not_applicable"}, "unresolved": {"not_applicable", "pending"},
    "not_due": {"not_applicable"}, "no_odds": {"not_applicable"},
}
QUIET = {"ok", "not_due", "in_window", "no_odds", "target_unknown"}


def _targets(root: Path, day: str, at: datetime, uids: set[str]) -> tuple[dict, list[dict]]:
    path = root / "by-day" / day / "latest" / "live.targets.json"
    try:
        mark = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"status": "missing"}, []
    except (OSError, ValueError):
        return {"status": "invalid"}, []
    invalid = {"status": "invalid"}
    if (not isinstance(mark, dict) or mark.get("schema") != "stage_mark/v1"
            or mark.get("stage") != "live.targets" or mark.get("status") not in ("ok", "fail")):
        return invalid, []
    summary = mark.get("summary")
    timestamp = tm._to_cn(mark.get("finished_at"))
    if not timestamp or not isinstance(summary, dict) or summary.get("jingcai_date") != day:
        return invalid, []
    source = {"status": "reported", "updated_at": timestamp.isoformat()}
    if timestamp > at:
        return {**source, "status": "newer"}, []
    targets = summary.get("targets")
    if not isinstance(targets, list):
        return invalid, []
    seen = set()
    rows = []
    for t in targets:
        if not isinstance(t, dict) or t.get("jingcai_date") != day:
            return invalid, []
        key = t.get("target_key")
        target_at = tm._to_cn(t.get("target_at"))
        if (not isinstance(key, str) or not key or key in seen or not target_at
                or not all(isinstance(t.get(k), str) and t[k] for k in ("match_uid", "capture", "ingest", "channel", "point"))
                or not key.startswith(t["match_uid"] + "|")
                or (t.get("evidence_at") is not None and tm._to_cn(t["evidence_at"]) is None)
                or t["ingest"] not in INGESTS.get(t["capture"], ())):
            return invalid, []
        seen.add(key)
        if t["match_uid"] not in uids:
            continue
        if t["capture"] == "not_due" and target_at <= at:
            return {**source, "status": "stale"}, []
        rows.append(t)
    counts = Counter(t["capture"] for t in targets)
    expected = {f"{k}_targets": counts[k] for k in INGESTS if k != "not_due"}
    expected["due_targets"] = len(targets) - counts["not_due"]
    if any(key in summary and summary[key] != n for key, n in expected.items()):
        return invalid, []
    if uids - {t["match_uid"] for t in rows}:
        return {**source, "status": "partial"}, []
    return source, rows


def _tickets(conn, day, at, reasons):
    """复用数据表的开赛占位校验和日核对原因，不构造整库盘口、策略或回显行。"""
    main = tm._M()
    special = tm.load_result_special_status(conn)
    rows = conn.execute("""
        SELECT m.*, x.extras_json AS meta, r.home_goals, r.away_goals
        FROM matches m LEFT JOIN match_meta x ON x.match_id=m.id
        LEFT JOIN results r ON r.match_id=m.id
        WHERE m.jingcai_date=? AND m.scope='jingcai' ORDER BY m.match_uid
    """, (day,))
    items = []
    for row in rows:
        uid = row["match_uid"]
        extras = tm._loads(row["meta"])
        kick = main.resolve_kickoff_dt(row, extras)
        known = bool(extras.get("kickoff_at") or tm._rowv(row, "kickoff_at"))
        if known:
            kick = tm._kickoff_check(row, kick, True, extras)["kickoff"]
        flags = tm.match_flags(row, kick)
        items.append({"match_id": uid, "match": flags})
        for code in flags["daily_check"]:
            reasons[code].append({"match_uid": uid, "evidence_at": flags.get("kickoff_actual") or tm._iso(kick),
                                  "kickoff_original": flags.get("kickoff_original")})
        if (row["id"] not in special and flags["schedule_status"] not in ("cancelled", "postponed")
                and known and kick and kick + tm.RESULT_VISIBLE_AFTER_KICKOFF <= at
                and (row["home_goals"] is None or row["away_goals"] is None)):
            reasons["pending_result"].append({"match_uid": uid, "evidence_at": kick.isoformat()})
    return items


def _stage_metrics(source, targets, reasons):
    if source["status"] != "reported":
        return {"due_targets": None, "unavailable_targets": None, "no_odds_targets": None}
    due = unavailable = closed = 0
    for t in targets:
        capture = t["capture"]
        if capture == "not_due":
            continue
        due += 1
        row = {k: t[k] for k in ("match_uid", "channel", "point", "target_key", "target_at")}
        row["evidence_at"] = t.get("evidence_at") or source["updated_at"]
        if capture in ("error", "unresolved"):
            unavailable += 1
            reasons["capture_" + capture].append(row)
        elif capture == "no_odds":
            closed += 1
            reasons["no_odds"].append(row)
        elif t["ingest"] in ("failed", "pending"):
            reasons["ingest_" + t["ingest"]].append(row)
    return {"due_targets": due, "unavailable_targets": unavailable, "no_odds_targets": closed}


def build(conn: sqlite3.Connection, day: str, *, as_of: str | None = None, root: Path | None = None,
          now: datetime | None = None) -> dict:
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("竞彩日应为 YYYY-MM-DD")
    checked = now or datetime.now(TZ_CN)
    at = tm._to_cn(as_of) if as_of else checked
    if not at:
        raise ValueError("截止时间格式错误")
    at = min(at, checked)
    if root is None:
        root = Path(os.environ.get("STAGE_MARKS_DIR", "").strip() or "/workspace/odds-data/stage-marks").expanduser()
    conn.row_factory = sqlite3.Row
    reasons = defaultdict(list)
    items = _tickets(conn, day, at, reasons)
    daily = tm.daily_check_summary(items, details=True)
    uids = {it["match_id"] for it in items}
    stage, targets = _targets(root, day, at, uids)
    metrics = _stage_metrics(stage, targets, reasons)
    metrics.update(matches=daily["n_rows"], review_matches=daily["n_matches"],
                   pending_results=len(reasons.get("pending_result", ())))
    sources = {"targets": stage, "daily_check": {"status": "calculated", "updated_at": checked.isoformat()}}
    units = {code: "match" for code in daily["by_reason"]}
    units["pending_result"] = "match"
    try:
        audit = odds_audit.audit_day(conn, day, now=at, targets=targets)
    except sqlite3.OperationalError:
        sources["odds"] = {"status": "unavailable"}
        metrics.update(checked_cells=None, unknown_cells=None)
    else:
        sources["odds"] = {"status": "calculated", "updated_at": checked.isoformat()}
        metrics.update(checked_cells=audit["cells"], unknown_cells=audit["counts"].get("target_unknown", 0))
        for row in audit["rows"]:
            code = row["reason"]
            if code not in QUIET:
                units[code] = "cell"
                reasons[code].append(row)
    return {"jingcai_date": day, "scope": "jingcai", "checked_at": checked.isoformat(), "as_of": at.isoformat(),
            "sources": sources, "metrics": metrics, "match_uids": sorted(uids),
            "reasons": [{"code": k, "unit": units.get(k, "target"), "items": v}
                        for k, v in sorted(reasons.items()) if v]}
