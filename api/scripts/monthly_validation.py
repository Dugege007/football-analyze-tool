#!/usr/bin/env python3
"""只读核对两个冻结亚盘方案，按竞彩月分开前向与回放，主副表使用同一组方向。"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.monthly_validation import Plan, compare  # noqa: E402
from app.prediction_evidence import readonly  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    for name in ("train-from", "test-from", "test-to"):
        parser.add_argument("--" + name, metavar="YYYY-MM", required=True)
    for name in ("baseline", "candidate"):
        parser.add_argument("--" + name, metavar="KEY@VERSION", required=True)
    parser.add_argument("--books", required=True, help="以逗号分隔的真实机构，含 macau")
    parser.add_argument("--min-books", type=int, required=True, help="最低有效临盘家数，至少两家")
    parser.add_argument("--details", action="store_true", help="附场次、方向和逐场原因")
    a = parser.parse_args()
    plan = Plan(a.train_from, a.test_from, a.test_to, a.baseline, a.candidate,
                tuple(b.strip() for b in a.books.split(",")), a.min_books)
    try:
        with closing(readonly(a.db)) as conn:
            report = compare(conn, plan, details=a.details)
        print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    except (ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
