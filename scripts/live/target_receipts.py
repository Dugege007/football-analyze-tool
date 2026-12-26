"""按目标核对采集与入库。只读本轮计划和小型状态文件，不触碰数据库或队列。"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime

from stage_marks.mark import marks_root, read_stage_mark, write_stage_mark

PHASES = {"live": "open", "mid": "mid", "close": "close"}
STORED = {"ingested", "live_1110_opening_filled", "live_1110_opening_already_present"}
RECOVERED = {"asof_backfilled", "asof_backfilled_late", "rescued", "live_1110_opening_filled"}
FIELDS = ("target_key", "match_uid", "phase", "phase_variant", "channel", "point", "target_at", "catchup")


def _receipt(t, day, entry, ingest, error, refused, previous, now):
    status = str(entry.get("status") or "")
    when = entry.get("noted_at") or entry.get("fetched_at")
    record = {k: t.get(k) for k in FIELDS}
    record.update(jingcai_date=day, evidence_at=when, ingest="not_applicable")
    reason = None
    if error:
        capture, reason = "error", error
        record["evidence_at"] = now
    elif status in RECOVERED:
        capture = "recovered"
        record["ingest"] = "recovered"
    elif status == "no_odds":
        capture = "no_odds"
    elif status in ("captured", "captured_late"):
        capture = "captured"
        # 同一目标的旧报价不能证明新报价已入库。旧格式没有 capture_ids 时按目标与采集时间回查。
        keys = entry.get("capture_ids")
        if keys is None:
            keys = [k for k in ingest if k.startswith(t["target_key"] + "|")]
        statuses = [ingest.get(k, {}).get("status") for k in keys
                    if ingest.get(k, {}).get("fetched_at") == entry.get("fetched_at")]
        if refused:
            record["ingest"], reason = "failed", "ingest_failed"
        elif not keys or len(statuses) < len(keys):
            if previous.get("ingest") == "failed" and previous.get("evidence_at") == when:
                return previous
            record["ingest"], reason = "pending", "ingest_unconfirmed"
        elif any(s not in STORED for s in statuses):
            record["ingest"] = "failed"
            reason = next(s for s in statuses if s not in STORED) or "ingest_unconfirmed"
        else:
            record["ingest"] = "ingested"
    elif status.startswith("http_") or status == "partial_or_error":
        capture, reason = "error", status
    elif not status and previous.get("capture") == "error":
        # 异常不写 captured 状态，留给窗口内下一轮重试。
        return previous
    elif not status and datetime.fromisoformat(t["target_at"]) > datetime.fromisoformat(now):
        capture = "not_due"
    else:
        capture, reason = "unresolved", status or "state_missing"
    record.update(capture=capture, reason=reason)
    failure = previous.get("last_failure")
    if reason and (not failure or error or (reason != previous.get("reason") and reason != "missed")):
        failure = {"reason": reason, "at": now}
    if failure:
        record["last_failure"] = failure
    return record


def counts(records):
    cap = Counter(r["capture"] for r in records)
    ing = Counter(r["ingest"] for r in records)
    return {"due_targets": len(records) - cap["not_due"], "captured_targets": cap["captured"],
            "error_targets": cap["error"], "no_odds_targets": cap["no_odds"],
            "unresolved_targets": cap["unresolved"], "recovered_targets": cap["recovered"],
            "ingested_targets": ing["ingested"], "ingest_failed_targets": ing["failed"],
            "ingest_pending_targets": ing["pending"]}


def _open_issues():
    pending = {}
    for ph, phase in PHASES.items():
        latest = read_stage_mark(f"live.{phase}_batch") or {}
        body = latest.get("summary")
        issues = body.get("open_issues") if isinstance(body, dict) else None
        pending[ph] = {r["target_key"]: r for r in issues or []
                       if isinstance(r, dict) and r.get("target_key") and r.get("jingcai_date")}
    return pending


def reconcile(plans, due, missed, errors, ingest_errors, read_state, now):
    """本轮批次按到点、错过、补救变更出回执。未解决问题不会被下一次无关成功覆盖。"""
    attempted = {t["target_key"] for t in due + missed}
    changed = {phase: [] for phase in PHASES}
    by_key = {}
    pending = _open_issues()
    days = {plan["jingcai_date"]: plan["targets"] for plan in plans}
    outstanding = {}
    for issues in pending.values():
        for issue in issues.values():
            day = issue["jingcai_date"]
            days.setdefault(day, None)
            outstanding.setdefault(day, {})[issue["target_key"]] = issue
    for day, plan in days.items():
        root = marks_root() / "by-day" / date.fromisoformat(day).isoformat()
        saved = read_stage_mark("live.targets", root=root) or {}
        old = {r["target_key"]: r for r in (saved.get("summary") or {}).get("targets", [])}
        if plan is None:
            plan = list(old.values())
        if not plan and not old and not outstanding.get(day):
            continue
        state, ingest = read_state(day)
        rows = []
        # 重排计划后仍能识别旧目标的补救，当前日分母只取当前计划。
        planned = {t["target_key"]: t for t in plan}
        for key, t in (outstanding.get(day, {}) | planned).items():
            ph = t["phase"]
            prev = pending.get(ph, {}).get(key) or old.get(key, {})
            r = _receipt(t, day, state.get(key, {}), ingest, errors.get(key),
                         day in ingest_errors and key in attempted, prev, now)
            if key in planned:
                rows.append(r)
            by_key[key] = r
            if ph not in PHASES:
                continue
            if key in attempted or (prev != r and (prev or r["reason"]) and r["capture"] != "not_due"):
                changed[ph].append(r)
                if r["reason"]:
                    pending[ph][key] = r
                else:
                    pending[ph].pop(key, None)
        summary = {"jingcai_date": day, **counts(rows), "targets": rows}
        if summary != saved.get("summary"):
            write_stage_mark("live.targets", root=root, finished_at=now, also_log=False,
                             status="fail" if any(r["reason"] for r in rows) else "ok",
                             summary=summary, source="scripts/live/live_capture.py")
    return by_key, _batches(changed, pending)


def unconfirmed(due, missed, now):
    rows = {ph: [] for ph in PHASES}
    pending = _open_issues()
    due_rows = []
    for t in due + missed:
        r = {k: t.get(k) for k in FIELDS}
        r.update(capture="unresolved", ingest="pending", reason="receipt_unavailable",
                 jingcai_date=t["match_uid"].split("|")[0], evidence_at=now)
        if t["phase"] in pending:
            previous = pending[t["phase"]].get(t["target_key"], {})
            r["last_failure"] = previous.get("last_failure") or {"reason": r["reason"], "at": now}
        if t.get("_D"):
            due_rows.append(r)
        if t["phase"] in rows:
            rows[t["phase"]].append(r)
            pending[t["phase"]][t["target_key"]] = r
    return due_rows, _batches(rows, pending)


def _batches(changed, pending):
    phases = {}
    for ph, rows in changed.items():
        if rows:
            days_affected = sorted({r["jingcai_date"] for r in rows})
            phases[ph] = {**counts(rows), "targets": rows, "open_issues": list(pending[ph].values()),
                          "by_day": {d: counts([r for r in rows if r["jingcai_date"] == d]) for d in days_affected}}
    return phases
