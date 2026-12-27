#!/usr/bin/env python3
"""Ingest CFFXDJ_5_V3 predictions.csv into match-analysis SQLite.

Source: 作者的私有分析仓 01_分析集/.../predictions.csv
Only writes rows whose match_uid exists in DB (typically 2606/2607 imports).
Never invents directions for unmatched CSV rows or DB rows without CSV.
Empty 建议方向 → 不下注.
默认只追加。要重导已有行，先用 --reimport --dry-run 核对影响与冲突。
"""
from __future__ import annotations
# --- public repo: paths are env-overridable (see config.example.env) ---
import os as _rp_os
from pathlib import Path as _RpPath
_REPO_ROOT = _RpPath(__file__).resolve().parents[2]
def _rp_load_dotenv(path=_REPO_ROOT / '.env'):
    # 读仓库根 .env（KEY=VALUE；已存在的环境变量优先，不覆盖）；不打印任何值
    if _rp_os.environ.get('FAT_DISABLE_DOTENV') == '1':  # 测试时由 conftest 设置，避免本机 .env 干扰
        return
    try:
        for _ln in path.read_text(encoding='utf-8').splitlines():
            _ln = _ln.strip()
            if not _ln or _ln.startswith('#') or '=' not in _ln:
                continue
            _k, _v = _ln.split('=', 1)
            _k = _k.strip().removeprefix('export ').strip()
            _v = _v.strip().strip('"').strip("'")
            if _v.startswith('YOUR_'):  # config.example.env 占位值视为未填写
                continue
            if _k and _k not in _rp_os.environ:
                _rp_os.environ[_k] = _v
    except FileNotFoundError:
        pass
_rp_load_dotenv()
def _rp_env(name, default, base=None):
    v = _rp_os.environ.get(name, '').strip()
    p = _RpPath(v).expanduser() if v else default
    return p if p.is_absolute() else (base or _REPO_ROOT) / p
_MA_API_ROOT = _rp_env('MA_API_ROOT', _REPO_ROOT / 'api')
_ODDS_DATA_DIR = _rp_env('ODDS_DATA_DIR', _REPO_ROOT / 'data' / 'odds-data')
_APP_DB = _rp_env('APP_DB_PATH', _MA_API_ROOT / 'data' / 'app.db', _MA_API_ROOT)
_V2D3_DB = _rp_env('V2D3_DB_PATH', _MA_API_ROOT / 'data' / 'v2d3' / 'app.db', _MA_API_ROOT)
_BACKUP_DIR = _rp_env('BACKUP_DIR', _REPO_ROOT / 'backups' / 'football')
# --- end path config ---


import argparse
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(_REPO_ROOT / "api"))
from app.formal_db import guard_write_target  # noqa: E402
from app.db import connect  # noqa: E402
from app.prediction_append import save_predictions  # noqa: E402
from app.prediction_evidence import attach, decision_clock, readonly  # noqa: E402

STRATEGY = "CFFXDJ_5_V3"
SETTLE_BOOK = "macau_close"
DEFAULT_CSV = Path(str(_ODDS_DATA_DIR / "imports/predictions/CFFXDJ_5_V3_predictions.csv"))
DEFAULT_DB = Path(str(_APP_DB))

DIR_MAP = {
    "主": "主",
    "客": "客",
    "不下注": "不下注",
    "home": "主",
    "away": "客",
    "skip": "不下注",
    "none": "不下注",
    "no_bet": "不下注",
}


def normalize_direction(raw: str | None) -> str:
    s = (raw or "").strip()
    if not s:
        return "不下注"
    if s in DIR_MAP:
        return DIR_MAP[s]
    raise ValueError(f"unknown direction: {raw!r}")


def parse_confidence(raw: str | None) -> float | None:
    s = (raw or "").strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def build_rationale(row: dict) -> list[str]:
    parts: list[str] = []
    bucket = (row.get("bucket_key") or "").strip()
    if bucket:
        parts.append(f"bucket={bucket}")
    dsum = (row.get("dir_sum(5)") or "").strip()
    if dsum:
        parts.append(f"dir_sum={dsum}")
    for col in (
        "FMAAH_V2_dir",
        "FSLREG_V2_2_dir",
        "FAWLE_V1_dir",
        "FWAHB_V2_dir",
        "FCAHB_V2_dir",
    ):
        v = (row.get(col) or "").strip()
        if v and v not in ("0", "0.0"):
            short = col.replace("_dir", "")
            parts.append(f"{short}={v}")
    return parts


def match_uid_from_row(row: dict) -> str:
    date = (row.get("日期") or "").strip()
    jc = (row.get("竞彩编号") or "").strip()
    if not date or not jc:
        raise ValueError(f"missing date/jc: {row.get('uid')}")
    return f"{date}|{jc}"


def prediction_row(row: dict, match: dict, *, reimport: bool) -> dict:
    """导入时间不等于预测时间。没有上游证明时只保留原有信息。"""
    out = {
        "match_id": match["id"], "strategy": STRATEGY,
        "direction": normalize_direction(row.get("建议方向")),
        "confidence": parse_confidence(row.get("置信度(|均值|)")),
        "settle_book": (row.get("settle_line") or "").strip() or SETTLE_BOOK,
        "rationale_json": json.dumps(build_rationale(row), ensure_ascii=False),
    }
    clock = decision_clock(match)
    # V3 是外部方向，不能把推导的规则临盘冒充它的实际决策时刻。
    clock["rule_close_at"] = clock["decision_at"]
    clock["decision_at"] = (row.get("decision_at") or "").strip() or None
    quotes = json.loads(row.get("quotes_json") or "[]")
    weights = json.loads(row.get("weights_json") or "null")
    if not isinstance(quotes, list) or not all(isinstance(q, dict) for q in quotes):
        raise ValueError("quotes_json 必须是报价对象数组")
    if weights is not None and not isinstance(weights, dict):
        raise ValueError("weights_json 必须是对象")
    fields = {"id", "book", "point", "source", "recorded_at", "target_at", "fetched_at",
              "line", "handicap", "home_water", "away_water", "water_src"}
    quotes = [{k: v for k, v in q.items() if k in fields and not isinstance(v, (dict, list))} for q in quotes]
    attach(out, match, source="csv", version=row.get("strategy_version") or None,
           config=row.get("config_fingerprint") or None, clock=clock, quotes=quotes,
           prediction_at=row.get("prediction_at") or None, weights=weights, reimport=reimport)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", type=Path, default=DEFAULT_CSV)
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--months", default="2606,2607", help="逗号分隔的 YYMM，空串表示所有月份")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--skip-existing", action="store_true", help="保留已有行（默认）")
    mode.add_argument("--reimport", action="store_true", help="明确重导 CSV 中已存在的行，保留未涉及的预测")
    ap.add_argument("--dry-run", action="store_true", help="只读统计计划写入与冲突")
    args = ap.parse_args()
    if not args.csv.is_file() or not args.db.is_file():
        print("缺少 CSV 或目标数据库", file=sys.stderr)
        return 1
    if not args.dry_run:
        guard_write_target(args.db)
    months = {m.strip() for m in args.months.split(",") if m.strip()}
    with args.csv.open(encoding="utf-8-sig", newline="") as f:
        scoped = [r for r in csv.DictReader(f) if not months or (r.get("month") or "").strip() in months]

    conn = readonly(args.db) if args.dry_run else connect(args.db)
    try:
        if not args.dry_run:
            conn.execute("BEGIN IMMEDIATE")
        matches = {m["match_uid"]: dict(m) for m in conn.execute("SELECT * FROM matches")}
        rows = []
        for row in scoped:
            try:
                uid = match_uid_from_row(row)
            except ValueError:
                continue
            if uid in matches:
                rows.append(prediction_row(row, matches[uid], reimport=args.reimport))
        report = save_predictions(conn, STRATEGY, rows, reimport=args.reimport, dry_run=args.dry_run)
        if not args.dry_run:
            conn.commit()
    finally:
        conn.close()
    print(json.dumps({"strategy": STRATEGY, "dry_run": args.dry_run, "scoped": len(scoped),
                      "unmatched": len(scoped) - len(rows), **report}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
