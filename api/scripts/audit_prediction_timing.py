#!/usr/bin/env python3
"""按竞彩日和方案核对冻结预测。只读连接，不取现时盘口补旧记录。"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from datetime import date
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.prediction_evidence import inspect_prediction, readonly, result_times  # noqa: E402


def audit(conn, start: str, end: str, strategy: str, match_uid: str | None = None) -> dict:
    times = result_times(conn)
    rows = conn.execute("""
        SELECT p.*, m.match_uid, m.jingcai_date
        FROM predictions p JOIN matches m ON m.id=p.match_id
        WHERE p.strategy=? AND m.jingcai_date BETWEEN ? AND ?
          AND (? IS NULL OR m.match_uid=?)
        ORDER BY m.jingcai_date, m.jc_no, m.id
    """, (strategy, start, end, match_uid, match_uid))
    items = [inspect_prediction(dict(row), times.get(row["match_id"])) for row in rows]
    counts = Counter(item["classification"] for item in items)
    return {"strategy": strategy, "from": start, "to": end, "total": len(items),
            "forward": counts["forward"], "replay": counts["replay"], "items": items}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--from", dest="start", type=date.fromisoformat, required=True)
    parser.add_argument("--to", dest="end", type=date.fromisoformat, required=True)
    parser.add_argument("--strategy", required=True)
    parser.add_argument("--match-uid")
    a = parser.parse_args()
    if a.start > a.end:
        parser.error("起日不得晚于止日")
    with closing(readonly(a.db)) as conn:
        report = audit(conn, a.start.isoformat(), a.end.isoformat(), a.strategy, a.match_uid)
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
