#!/usr/bin/env python3
"""隔离副本单日盘口审计。只读扫描，标准输出 JSON，无入队、拉取或清理入口。"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "api"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import rescue_gap_scan as gaps  # noqa: E402
from app.odds_audit import audit_day  # noqa: E402


def audit(db: Path, live_dir: Path, day: str, now: datetime) -> dict:
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError("竞彩日应为 YYYY-MM-DD")
    if not db.is_file() or not live_dir.is_dir():
        raise ValueError("请指定已有的副本库和采集目录")
    scan = gaps.scan([day], db=db, now=now, include_real=True, live_dir=live_dir, include_evidence=True)
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        report = audit_day(conn, day, now=now, targets=scan["evidence"])
    report["scan"] = {"plan_found": not scan["skipped_no_plan"], "eligible": len(scan["evidence"]),
                      "gaps": [{k: r[k] for k in ("match_uid", "target_key", "target_at", "gap_reasons")}
                               for r in scan["gaps"]]}
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--live-dir", required=True, type=Path)
    parser.add_argument("--as-of", help="ISO 时间，默认当前北京时间")
    args = parser.parse_args()
    try:
        report = audit(args.db, args.live_dir, args.date, gaps.parse_dt(args.as_of) or gaps.now_cn())
    except (ValueError, OSError, sqlite3.Error, KeyError, TypeError) as exc:
        parser.error(f"无法核对副本 ({type(exc).__name__})，请检查日期、数据库、计划与状态格式")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
