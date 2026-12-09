#!/usr/bin/env python3
"""只读本地的 5DF 采数缺口台账。不打 5DF 业务接口。

对照 plan、captured_*.json、只读库里的赔率快照、救援队列，按竞彩日写出台账。
11:10 当时即时盘与公司初盘（point=open）分开记录。
没有 plan 的日子在 index 里保留「缺清单」。

默认窗口 14 天（含明天），也可用 --from/--to 或中断开始日覆盖，不要写死只能 7 天。
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# 与 source_outage 同目录
OPS_DIR = Path(__file__).resolve().parent
if str(OPS_DIR) not in sys.path:
    sys.path.insert(0, str(OPS_DIR))
import source_outage as so  # noqa: E402

TZ = timezone(timedelta(hours=8))
SCHEMA_DAY = "outage_ledger_day/v1"
SCHEMA_INDEX = "outage_ledger_index/v1"
WIN_AFTER_MIN = 10
DEFAULT_DAYS = 14
CORE_BOOKS = ("macau", "crown", "william", "pinnacle")
SUCCESS_STATUSES = frozenset({
    "captured", "captured_late", "asof_backfilled", "asof_backfilled_late",
    "no_odds", "rescued", "live_1110_opening_filled",
})
# 目标尚未到点或仍在窗口内，不算缺口
SKIP_PHASE = frozenset({"pending"})

DEFAULT_ODDS = Path("/opt/football-data/odds-data")
DEFAULT_DB = Path("/opt/football-data/app_latest.db")
DEFAULT_LEDGER = Path("/opt/football-data/odds-data/5dollar/live/outage_ledger")


def now_cn() -> datetime:
    return datetime.now(TZ)


def iso(dt: datetime | None = None) -> str:
    return (dt or now_cn()).astimezone(TZ).isoformat(timespec="seconds")


def parse_dt(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt.astimezone(TZ)


def jload(path: Path, default=None):
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def odds_dir() -> Path:
    raw = os.environ.get("ODDS_DATA_DIR", "").strip()
    return Path(raw) if raw else DEFAULT_ODDS


def live_root(base: Path | None = None) -> Path:
    return (base or odds_dir()) / "5dollar" / "live"


def default_db() -> Path:
    for key in ("V2D3_DB_PATH", "APP_DB_PATH"):
        raw = os.environ.get(key, "").strip()
        if raw:
            return Path(raw)
    return DEFAULT_DB


def default_ledger_dir() -> Path:
    raw = os.environ.get("OUTAGE_LEDGER_DIR", "").strip()
    if raw:
        return Path(raw)
    return live_root() / "outage_ledger"


def is_live_rule_1110(tgt: dict) -> bool:
    if tgt.get("phase_variant") == "rule_1110" or tgt.get("point") == "rule_1110":
        return True
    tk = str(tgt.get("target_key") or "")
    return tk.endswith("|live|rule_1110") or "|live|rule_1110|" in tk


def date_range(*, days: int | None, d_from: str | None, d_to: str | None,
               outage_started: str | None, today: date | None = None) -> list[str]:
    today = today or now_cn().date()
    if d_from or d_to:
        a = date.fromisoformat(d_from) if d_from else today - timedelta(days=DEFAULT_DAYS - 1)
        b = date.fromisoformat(d_to) if d_to else today
        if b < a:
            a, b = b, a
        out = []
        cur = a
        while cur <= b:
            out.append(cur.isoformat())
            cur += timedelta(days=1)
        return out
    # 默认：往前 N 天（含今天）并含明天，便于发现尚未建 plan 的新竞彩日
    n = days if days is not None else DEFAULT_DAYS
    start = today - timedelta(days=n - 1)
    if outage_started:
        started = parse_dt(outage_started)
        if started is not None and started.date() < start:
            start = started.date()
    end = today + timedelta(days=1)
    out = []
    cur = start
    while cur <= end:
        out.append(cur.isoformat())
        cur += timedelta(days=1)
    return out


def load_queue_index(qroot: Path) -> dict[str, str]:
    """target_key -> pending|done|failed|shadow"""
    found: dict[str, str] = {}
    order = ("pending", "failed", "shadow", "done")
    for folder in order:
        d = qroot / folder
        if not d.is_dir():
            continue
        for p in d.glob("*.json"):
            doc = jload(p, {}) or {}
            if folder == "shadow" and isinstance(doc, dict) and "item" in doc:
                tk = (doc.get("item") or {}).get("target_key") or doc.get("target_key")
            else:
                tk = doc.get("target_key") if isinstance(doc, dict) else None
            if tk and tk not in found:
                found[tk] = folder
    return found


def snapshot_coverage(db: Path) -> dict[tuple[str, str, str], set[str]]:
    out: dict[tuple[str, str, str], set[str]] = {}
    if not db.is_file():
        return out
    conn = sqlite3.connect(f"file:{db.resolve()}?mode=ro", uri=True, timeout=10)
    try:
        conn.execute("pragma query_only=on")
        rows = conn.execute(
            "SELECT m.match_uid, o.channel, o.point, o.book "
            "FROM odds_snapshot o JOIN matches m ON m.id=o.match_id "
            "WHERE o.market='asian' AND o.book IN (?,?,?,?)",
            CORE_BOOKS,
        ).fetchall()
        for uid, ch, pt, book in rows:
            out.setdefault((str(uid), str(ch), str(pt)), set()).add(book)
    except sqlite3.Error:
        return out
    finally:
        conn.close()
    return out


def cutoff_unresolved(db: Path) -> dict[str, Any]:
    info: dict[str, Any] = {"count": 0, "sample": [], "error": None}
    if not db.is_file():
        info["error"] = "db_missing"
        return info
    try:
        conn = sqlite3.connect(f"file:{db.resolve()}?mode=ro", uri=True, timeout=10)
        try:
            conn.execute("pragma query_only=on")
            rows = conn.execute(
                "select m.jingcai_date, m.jc_id, m.home_team, m.away_team "
                "from result_ingest_flags f "
                "join matches m on m.id=f.match_id "
                "left join results r on r.match_id=m.id "
                "where f.flag='no_result_after_cutoff' and f.resolved_at is null "
                "and r.match_id is null "
                "order by m.jingcai_date, m.jc_id"
            ).fetchall()
            info["count"] = len(rows)
            info["sample"] = [
                {"jingcai_date": a, "jc_id": b, "home": c, "away": d}
                for a, b, c, d in rows[:12]
            ]
        finally:
            conn.close()
    except sqlite3.Error as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
    return info


def _state_map(raw: Any) -> dict:
    if not isinstance(raw, dict):
        return {}
    if raw.get("targets") and not any(isinstance(k, str) and "|" in k for k in raw):
        items = raw.get("targets") or {}
        return items if isinstance(items, dict) else {}
    return raw


def _books_for(cov: dict, uid: str | None, channel: str | None, point: str | None) -> set[str]:
    if not uid or not channel or not point:
        return set()
    return set(cov.get((uid, channel, point), set()))


def classify_target(t: dict, st: dict, cov: dict, queued: dict[str, str], *,
                    now: datetime, db_available: bool) -> list[dict[str, Any]]:
    """返回 0..n 条台账行。窗口未过的目标返回空列表。1110 拆成即时盘与初盘两行。"""
    at = parse_dt(t.get("target_at"))
    if at is None:
        return []
    if now <= at + timedelta(minutes=WIN_AFTER_MIN):
        return []
    if t.get("catchup") or t.get("phase") in SKIP_PHASE:
        return []
    tk = t.get("target_key") or ""
    entry = (st.get(tk) or {}) if isinstance(st.get(tk), dict) else {}
    status = entry.get("status")
    uid = t.get("match_uid")
    opening = is_live_rule_1110(t)
    rows: list[dict[str, Any]] = []

    def base(**extra: Any) -> dict[str, Any]:
        rec = {
            "target_key": tk,
            "jingcai_date": t.get("jingcai_date") or (str(uid).split("|")[0] if uid else None),
            "match_uid": uid,
            "fixture_id": t.get("fixture_id"),
            "phase": t.get("phase"),
            "phase_variant": t.get("phase_variant"),
            "channel": t.get("channel"),
            "point": t.get("point"),
            "target_at": t.get("target_at"),
            "kickoff_at": t.get("kickoff_at"),
            "state_status": status,
            "queued": queued.get(tk),
        }
        rec.update(extra)
        return rec

    if opening:
        instant_filled = status in SUCCESS_STATUSES and status != "no_odds"
        instant_reasons = []
        if not entry:
            instant_reasons.append("state_missing")
        elif status == "missed":
            instant_reasons.append("status_missed")
        elif status and str(status).startswith("http_"):
            instant_reasons.append(f"status_{status}")
        elif status == "skipped_outage":
            instant_reasons.append("skipped_outage")
        elif status not in SUCCESS_STATUSES:
            instant_reasons.append(f"status_{status or 'unknown'}")
        rows.append(base(
            kind="rule_1110_instant",
            recoverability="unrecoverable_by_current_policy",
            filled=bool(instant_filled),
            is_gap=not instant_filled,
            gap_reasons=instant_reasons or ([] if instant_filled else ["not_captured"]),
            note="现行救援只补公司初盘 opening，不补 11:10 当时即时盘",
        ))
        open_books = _books_for(cov, uid, "rule", "open")
        opening_filled = bool(open_books) or status == "live_1110_opening_filled"
        open_reasons = []
        if opening_filled:
            open_reasons = []
        else:
            if not entry:
                open_reasons.append("state_missing")
            if status and str(status).startswith("http_"):
                open_reasons.append(f"status_{status}")
            if status == "skipped_outage":
                open_reasons.append("skipped_outage")
            if db_available and not open_books:
                open_reasons.append("opening_field_empty")
            if not db_available and not opening_filled:
                open_reasons.append("opening_field_unknown_or_empty")
        rows.append(base(
            kind="opening_field",
            recoverability="opening_field",
            filled=opening_filled,
            is_gap=not opening_filled,
            gap_reasons=open_reasons,
            snapshot_books=sorted(open_books),
            point="open",
            note="公司初盘，写入 point=open；赛后通常仍可从 /odds 的 opening 字段补",
        ))
        return rows

    ch, pt = t.get("channel"), t.get("point")
    books = _books_for(cov, uid, ch, pt)
    has_snap = bool(books)
    reasons = []
    if not entry:
        reasons.append("state_missing")
    elif status == "missed":
        reasons.append("status_missed")
    elif status and str(status).startswith("http_"):
        reasons.append(f"status_{status}")
    elif status == "skipped_outage":
        reasons.append("skipped_outage")
    elif status not in SUCCESS_STATUSES:
        reasons.append(f"status_{status or 'unknown'}")
    if db_available and status in SUCCESS_STATUSES and status != "no_odds" and not has_snap:
        reasons.append("odds_snapshot_empty_despite_success")
    elif db_available and status not in SUCCESS_STATUSES and not has_snap:
        reasons.append("odds_snapshot_empty")
    filled = (status in SUCCESS_STATUSES and status != "no_odds" and (has_snap or not db_available)
              and "odds_snapshot_empty_despite_success" not in reasons)
    if status == "no_odds" and "state_missing" not in reasons:
        filled = True  # 结案：当时无盘，不算待补缺口
        reasons = []
    rec = base(
        kind="hist_asof_target",
        recoverability="hist_asof",
        filled=filled,
        is_gap=not filled,
        gap_reasons=reasons,
        snapshot_books=sorted(books),
        note="规则中盘/临盘或真实 t8/t1：续费后若仍是 Ultra，可用 /odds/history as-of 补",
    )
    rows.append(rec)
    return rows


def scan_days(days: list[str], *, live: Path, db: Path, now: datetime | None = None) -> dict[str, Any]:
    n = now or now_cn()
    cov = snapshot_coverage(db)
    db_available = db.is_file()
    queued = load_queue_index(live / "rescue_queue")
    day_docs: list[dict[str, Any]] = []
    for D in days:
        plan = jload(live / "plan" / f"{D}.json")
        state = _state_map(jload(live / "state" / f"captured_{D}.json", {}))
        day: dict[str, Any] = {
            "schema": SCHEMA_DAY,
            "jingcai_date": D,
            "plan_present": bool(plan),
            "missing_plan": not bool(plan),
            "label": None if plan else "缺清单",
            "n_matches": (plan or {}).get("n_matches"),
            "n_targets": (plan or {}).get("n_targets") or (len((plan or {}).get("targets") or []) if plan else 0),
            "rows": [],
        }
        if not plan:
            day_docs.append(day)
            continue
        targets = plan.get("targets") or []
        rows: list[dict[str, Any]] = []
        for t in targets:
            if not isinstance(t, dict):
                continue
            if "jingcai_date" not in t:
                t = {**t, "jingcai_date": D}
            rows.extend(classify_target(t, state, cov, queued, now=n, db_available=db_available))
        day["rows"] = rows
        day["n_due_rows"] = len(rows)
        day["n_gaps"] = sum(1 for r in rows if r.get("is_gap"))
        kind_c = Counter(r.get("kind") for r in rows if r.get("is_gap"))
        recov_c = Counter(r.get("recoverability") for r in rows if r.get("is_gap"))
        status_c = Counter((r.get("state_status") or "missing") for r in rows if r.get("is_gap"))
        day["gap_kinds"] = dict(kind_c)
        day["gap_recoverability"] = dict(recov_c)
        day["gap_state_status"] = dict(status_c)
        day_docs.append(day)
    return {"days": day_docs, "db_available": db_available, "generated_at": iso(n)}


def build_index(scan: dict[str, Any], *, days: list[str], outage: dict | None,
                cutoff: dict | None) -> dict[str, Any]:
    totals = Counter()
    recov = Counter()
    kinds = Counter()
    missing_plan_days = []
    gap_days = []
    for day in scan["days"]:
        if day.get("missing_plan"):
            missing_plan_days.append(day["jingcai_date"])
        n_gaps = int(day.get("n_gaps") or 0)
        totals["gaps"] += n_gaps
        totals["due_rows"] += int(day.get("n_due_rows") or 0)
        if n_gaps or day.get("missing_plan"):
            gap_days.append(day["jingcai_date"])
        for k, v in (day.get("gap_kinds") or {}).items():
            kinds[k] += v
        for k, v in (day.get("gap_recoverability") or {}).items():
            recov[k] += v
    return {
        "schema": SCHEMA_INDEX,
        "generated_at": scan.get("generated_at") or iso(),
        "from": days[0] if days else None,
        "to": days[-1] if days else None,
        "day_count": len(days),
        "db_available": scan.get("db_available"),
        "outage": outage,
        "cutoff_no_result": cutoff,
        "missing_plan_days": missing_plan_days,
        "days_with_gaps": gap_days,
        "totals": {
            "gaps": int(totals["gaps"]),
            "due_rows": int(totals["due_rows"]),
            "missing_plan_days": len(missing_plan_days),
            "gap_kinds": dict(kinds),
            "gap_recoverability": dict(recov),
        },
        "days": [
            {
                "jingcai_date": d["jingcai_date"],
                "plan_present": d.get("plan_present"),
                "missing_plan": d.get("missing_plan"),
                "label": d.get("label"),
                "n_matches": d.get("n_matches"),
                "n_targets": d.get("n_targets"),
                "n_due_rows": d.get("n_due_rows") or 0,
                "n_gaps": d.get("n_gaps") or 0,
                "gap_kinds": d.get("gap_kinds") or {},
                "gap_recoverability": d.get("gap_recoverability") or {},
                "file": f"{d['jingcai_date']}.json",
            }
            for d in scan["days"]
        ],
    }


def write_ledger(scan: dict[str, Any], index: dict[str, Any], dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    so.ensure_owner(dest)
    for day in scan["days"]:
        p = dest / f"{day['jingcai_date']}.json"
        so.atomic_write(p, json.dumps(day, ensure_ascii=False, indent=2))
    idx = dest / "index.json"
    so.atomic_write(idx, json.dumps(index, ensure_ascii=False, indent=2))
    return idx


def load_outage_summary(status_file: Path | None = None) -> dict[str, Any] | None:
    doc = so.load_doc(status_file or so.status_path())
    if not doc:
        return None
    return {
        "mode": doc.get("mode"),
        "reason": doc.get("reason"),
        "http": doc.get("http"),
        "error_code": doc.get("error_code"),
        "started_at": doc.get("started_at"),
        "updated_at": doc.get("updated_at"),
        "recovery_candidate_at": doc.get("recovery_candidate_at"),
        "last_probe": doc.get("last_probe"),
    }


def summarize_for_health(index: dict[str, Any] | None, live_fallback: dict | None = None) -> dict[str, Any]:
    """给巡检用的短摘要。"""
    if not index:
        return {"available": False, "fallback": live_fallback}
    totals = index.get("totals") or {}
    return {
        "available": True,
        "from": index.get("from"),
        "to": index.get("to"),
        "generated_at": index.get("generated_at"),
        "gaps": totals.get("gaps"),
        "missing_plan_days": index.get("missing_plan_days") or [],
        "days_with_gaps": index.get("days_with_gaps") or [],
        "gap_kinds": totals.get("gap_kinds") or {},
        "gap_recoverability": totals.get("gap_recoverability") or {},
        "cutoff_no_result": (index.get("cutoff_no_result") or {}).get("count"),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="只读扫描 5DF 采数缺口并写台账（不拉数）")
    ap.add_argument("--days", type=int, default=None, help=f"回溯天数，默认 {DEFAULT_DAYS}，并含明天")
    ap.add_argument("--from", dest="d_from", default=None)
    ap.add_argument("--to", dest="d_to", default=None)
    ap.add_argument("--odds-dir", default=None)
    ap.add_argument("--live-dir", default=None)
    ap.add_argument("--db", default=None)
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--status-path", default=None, help="source_outage.json，用于按中断起止扩窗")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    if args.odds_dir:
        os.environ["ODDS_DATA_DIR"] = args.odds_dir
    live = Path(args.live_dir) if args.live_dir else live_root()
    db = Path(args.db) if args.db else default_db()
    dest = Path(args.out_dir) if args.out_dir else default_ledger_dir()
    outage = load_outage_summary(Path(args.status_path) if args.status_path else so.status_path())
    started = None
    if outage and so.is_outage_mode(outage.get("mode")):
        started = outage.get("started_at")
    days = date_range(days=args.days, d_from=args.d_from, d_to=args.d_to, outage_started=started)
    scan = scan_days(days, live=live, db=db)
    cutoff = cutoff_unresolved(db)
    index = build_index(scan, days=days, outage=outage, cutoff=cutoff)
    if not args.dry_run:
        write_ledger(scan, index, dest)
    print(json.dumps({
        "ok": True,
        "dry_run": args.dry_run,
        "out_dir": str(dest),
        "from": index.get("from"),
        "to": index.get("to"),
        "gaps": (index.get("totals") or {}).get("gaps"),
        "missing_plan_days": index.get("missing_plan_days"),
        "days_with_gaps": index.get("days_with_gaps"),
        "gap_kinds": (index.get("totals") or {}).get("gap_kinds"),
        "gap_recoverability": (index.get("totals") or {}).get("gap_recoverability"),
        "cutoff_no_result": (cutoff or {}).get("count"),
        "outage_mode": (outage or {}).get("mode"),
        "db_available": scan.get("db_available"),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
