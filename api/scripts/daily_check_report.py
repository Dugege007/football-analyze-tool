#!/usr/bin/env python3
"""日核对清单（只读）。只核对原竞彩日场次，保留旧版即时字段。

用法：.venv/bin/python scripts/daily_check_report.py --db data/app.db --from 2026-06-01 --to 2026-10-08 [--json out.json]
只以 mode=ro 打开库，不写任何表。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import table_matches as tm  # noqa: E402


from app.formal_db import FORMAL_DB_PATH  # noqa: E402

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(FORMAL_DB_PATH))
    ap.add_argument("--from", dest="date_from", required=True)
    ap.add_argument("--to", dest="date_to", required=True)
    ap.add_argument("--scope", default="all")
    ap.add_argument("--as-of", default=None)
    ap.add_argument("--json", default=None)
    ap.add_argument("--quality", action="store_true", help="单竞彩日摘要与可追溯原因")
    ap.add_argument("--stage-marks-dir", type=Path, help="与副本库配套的阶段标记根目录")
    a = ap.parse_args()
    if a.quality and (a.date_from != a.date_to or a.scope not in ("jc", "jingcai")):
        ap.error("--quality 请指定同一竞彩日及 --scope jingcai")
    conn = sqlite3.connect(Path(a.db).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        if a.quality:
            from app.daily_quality import build

            conn.execute("BEGIN")
            return emit(build(conn, a.date_from, as_of=a.as_of, root=a.stage_marks_dir), a.json)
        out = tm.build_table(conn, date_from=a.date_from, date_to=a.date_to, scope=a.scope, strategy="none",
                             channel="rule", include_live="none", settlement_version=None, as_of=a.as_of,
                             baseline_window_days=None, baseline_min_n=5, limit=-1, offset=0)
    finally:
        conn.close()
    items = tm.ticket_rows(out["items"])
    summ = tm.daily_check_summary(items, details=True)
    summ["scope"] = "all_rows"
    summ["instant_src_diff_detail"] = [
        {"match_id": it["match_id"], "book": e["book"], "market": e["market"], "line": e["line"],
         "captured_at": e["captured_at"], "alt": e["alt"]}
        for it in items for e in it["live"] if e.get("instant_src_diff")]
    # 0.3.20：自采超出 [11:00, 11:20] 的格子（主值已退回时间线，自采值在 alt）
    summ["own_1110_out_of_window_detail"] = [
        {"match_id": it["match_id"], "book": e["book"], "market": e["market"],
         "main_origin": e.get("origin"), "main_source_reason": e.get("main_source_reason"),
         "own_captured_at": (e.get("alt") or {}).get("captured_at"),
         "own_fetch_lag_min": (e.get("alt") or {}).get("fetch_lag_min"), "alt": e.get("alt")}
        for it in items for e in it["live"] if e.get("own_capture_out_of_window")]
    return emit(summ, a.json)


def emit(summ, output):
    txt = json.dumps(summ, ensure_ascii=False, indent=1)
    if output:
        Path(output).write_text(txt, encoding="utf-8")
    print(txt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
