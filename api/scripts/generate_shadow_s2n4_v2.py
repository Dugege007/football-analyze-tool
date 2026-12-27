#!/usr/bin/env python3
"""SHADOW_S2_V2 / SHADOW_N4_V2（决议「0.3.18 的五件事」3，0.3.19）：输入口径变了 → 新规则新 key。

- 规则与旧 S2 / N4 相同（prediction-landing-cards.md；gen_s2 / gen_n4 原样复用），只认真实水位：
  档位换算（water_src=tier_midpoint）水位置空 → 依赖水位的分支不触发（S2 b 分支、N4 全部）。
- odds_source=hist（5DF 历史回补；澳门 open/close 已在 0.3.18 D 与 exact_minute 快照同步）。
- 人工复核场（matches.manual_review=1）、探针场不进特征（match_ids 已排除）。
- 旧 SHADOW_S2 / SHADOW_N4 冻结。V2 只追加，--reimport 可显式重导同键行。
- --as-of 在单独的实验键上只消费决策前快照，详见 docs/schema/prediction-evidence.md。
用法：python api/scripts/generate_shadow_s2n4_v2.py --db sample.db --as-of --dry-run
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from app.db import connect  # noqa: E402
from app.collection_schedule import EXCEPTION_RULE, POSTPONE_VOID_HOURS  # noqa: E402
from app.ledger_registry import FROZEN_NO_APPEND, V2_WATER_RULE  # noqa: E402
from app.main import config_fingerprint, normalize_strategy_config  # noqa: E402
import generate_shadow_predictions as g  # noqa: E402

VERSION = "2026.10.08-shadow-v2-real-water-hist"
LIVE = (ROOT / "data" / "app.db").resolve()
SPECS = {
    "SHADOW_S2_V2": {"ledger": "S2-V2", "old": "SHADOW_S2", "gen": "gen_s2", "mutex_bucket": "B",
                     "branches": ["a_low_open_rise", "b_high_open_rise_water"],
                     "display": "影子 S2-V2（真实水位口径）"},
    "SHADOW_N4_V2": {"ledger": "N4-V2", "old": "SHADOW_N4", "gen": "gen_n4", "mutex_bucket": "A",
                     "branches": ["deep", "shallow"], "display": "影子 N4-V2（真实水位口径）"},
}
assert {v["old"]: k for k, v in SPECS.items()} == FROZEN_NO_APPEND


# 运行前必须先备份正式库（SQLite backup 接口），再设置 FORMAL_DB_BACKUP_DONE=1；详见 app/formal_db.py。
from app.formal_db import guard_write_target  # noqa: E402
from app.project_rule_odds import parse_extras  # noqa: E402
from app import prediction_evidence as timing, strategy_params as params  # noqa: E402
from app.prediction_append import save_predictions  # noqa: E402

def build(conn) -> dict[str, Any]:
    g.TIER_WATER_EXCLUDED["rows"] = 0
    asian = g.load_asian(conn, real_water_only=True)
    mids = g.match_ids(conn)
    out: dict[str, Any] = {"tier_water_rows_excluded": g.TIER_WATER_EXCLUDED["rows"], "n_matches": len(mids)}
    for key, sp in SPECS.items():
        rows, st = getattr(g, sp["gen"])(asian, mids)
        for r in rows:
            rat = json.loads(r["rationale_json"])
            snap = next(x["feature_snapshot"] for x in rat if isinstance(x, dict) and "feature_snapshot" in x)
            snap.update({"ledger_id": sp["ledger"], "strategy_version": VERSION,
                         "config_fingerprint": f"shadow-{sp['ledger'].lower()}-{VERSION}",
                         "odds_source": "hist", "tick_age_rule": "hist_in_effect",
                         "water_rule": V2_WATER_RULE, "derived_from": f"{sp['old']} (frozen)",
                         "exception_rule": EXCEPTION_RULE, "settle_odds_synced_to_snapshot": "resync_0318"})
            rat = [f"ledger_id={sp['ledger']}" if (isinstance(x, str) and x.startswith("ledger_id=")) else x
                   for x in rat]
            rat.insert(3, f"version={VERSION}")
            r.update({"strategy": key, "rationale_json": json.dumps(rat, ensure_ascii=False)})
            r.pop("snap", None)
        out[key] = {"rows": rows, "stats": st}
    return out


def upsert_def(conn, key: str, sp: dict, stats: dict) -> int:
    src = conn.execute("SELECT * FROM strategy_defs WHERE strategy_key=? ORDER BY id DESC LIMIT 1",
                       (sp["old"],)).fetchone()
    cfg = normalize_strategy_config(json.loads(src["config_json"] or "{}")) if src else normalize_strategy_config({})
    ex = dict(cfg.get("extras") or {})
    ex.update({"ledger_id": sp["ledger"], "test_only": True, "test_note": "仅影子对照，不进日用白名单",
               "predictions": "ready", "blocked_reason": None,
               "landing_doc": g.LANDING_DOC, "baseline_book": g.BASELINE_BOOK, "baseline_phase": "open",
               "feature_book": g.FEATURE_WATER_BOOK, "feature_water_book": g.FEATURE_WATER_BOOK,
               "water_rule": V2_WATER_RULE, "odds_source": "hist",
               "derived_from": f"{sp['old']} (frozen；旧 key 禁止追加；旧条目「触发依据是换算水位」不和本版比)",
               "mutex_bucket": sp["mutex_bucket"], "branches": sp["branches"], "no_trigger_no_row": True,
               "exception_rule": EXCEPTION_RULE,
               "settle_odds_synced_to_snapshot": "resync_0318",
               "postpone_void_hours": POSTPONE_VOID_HOURS,
               "eligible": stats.get("eligible")})
    cfg["extras"] = ex
    cfg = normalize_strategy_config(cfg)
    fp = config_fingerprint(cfg)
    notes = f"影子 {sp['ledger']} · 真实水位口径 · hist · {VERSION}（不走种子脚本）"
    row = conn.execute("SELECT id FROM strategy_defs WHERE strategy_key=? AND version=?", (key, VERSION)).fetchone()
    if row:
        conn.execute("UPDATE strategy_defs SET config_json=?, config_fingerprint=?, notes=?, status='shadow', "
                     "is_default=0, updated_at=datetime('now') WHERE id=?",
                     (json.dumps(cfg, ensure_ascii=False), fp, notes, row["id"]))
        return int(row["id"])
    cur = conn.execute(
        "INSERT INTO strategy_defs (strategy_key, version, display_name, markets_json, config_json, "
        "config_fingerprint, status, is_default, notes) VALUES (?,?,?,?,?,?, 'shadow', 0, ?)",
        (key, VERSION, sp["display"], src["markets_json"] if src else '["ah"]',
         json.dumps(cfg, ensure_ascii=False), fp, notes))
    return int(cur.lastrowid)


def _rule_config(key: str) -> str:
    section = "S2" if key.startswith("SHADOW_S2") else "N4"
    fields = ("dev_abs", "close_upper_water_min") if section == "S2" else ("dev_abs", "open_upper_water_min")
    return timing.fingerprint({"version": timing.ASOF_VERSION, "strategy": key, "inputs": timing.ASOF_INPUTS[key],
                               "params": {name: params.get(section, name) for name in fields}})


def _asof_inputs(match: dict, clock: dict, key: str, quotes: dict, now: datetime) -> tuple[dict, list, str | None]:
    deadline = timing.timestamp(clock["decision_at"])
    if not deadline:
        return {}, [], "decision_time_missing"
    cutoff = min(now, deadline)
    asian, used = {}, []
    for book, phase in timing.ASOF_INPUTS[key]:
        q = quotes.get((book, phase))
        if not q:
            return {}, [], "quote_missing"
        if q["origin"] == "api_opening":
            q = {**q, "witness": timing.opening_witness(quotes, book, cutoff)}
        problem = timing.quote_problem(q, cutoff)
        if problem:
            return {}, [], problem
        if phase == "close" and timing.timestamp(q["target_at"]) != deadline:
            return {}, [], "wrong_close_target"
        # gen_s2 / gen_n4 的 upper_side 接受接口符号（负 = 主让），不经规则盘再翻转。
        q = dict(q)
        if q["water_src"] != "actual":
            q.update(home_water=None, away_water=None)
        if book == "crown" and (phase == "close" or key.startswith("SHADOW_N4")):
            water = g.upper_water(q["line"], q["home_water"], q["away_water"])
            if q["line"] and (water is None or not 0 < water <= 2):
                return {}, [], "real_water_missing"
        asian[match["id"], book, phase] = {"handicap": q["line"], **q}
        used.append(q)
    return asian, used, None


def build_asof(conn, now: datetime) -> dict:
    """使用与 V2 不同的键。不能只留触发记录，否则月度覆盖分母会失真。"""
    mids = set(g.match_ids(conn))
    matches = [dict(r) for r in conn.execute("SELECT * FROM matches ORDER BY id") if r["id"] in mids]
    quotes = timing.rule_quotes(conn, "0001-01-01", "9999-12-31")
    out = {"n_matches": len(matches), "tier_water_rows_excluded": 0}
    for old, spec in SPECS.items():
        key = old + "_ASOF"
        config = _rule_config(key)
        rows, excluded, stats = [], {}, Counter()
        for m in matches:
            mid = m["id"]
            clock = timing.decision_clock(m)
            asian, used, problem = _asof_inputs(m, clock, key, quotes.get(mid, {}), now)
            if problem:
                excluded[mid] = problem
                continue
            generated, counts = getattr(g, spec["gen"])(asian, [mid])
            stats.update(counts)
            if generated:
                row = generated[0]
            else:
                row = g._pred_row(mid, key, "不下注", {"branch": "no_trigger", "side": "skip"},
                                  ledger=spec["ledger"], branch="no_trigger")
                row["stake"] = 0
            reasons = json.loads(row["rationale_json"])
            snap = next(x["feature_snapshot"] for x in reasons if isinstance(x, dict) and "feature_snapshot" in x)
            live = all(q["origin"] in ("live", "api_opening") for q in used)
            if any(q["origin"] == "api_opening" for q in used):
                snap.update(open_basis="api_opening", usable_at_close=True)
            snap.update(strategy_version=timing.ASOF_VERSION, config_fingerprint=config,
                        odds_source="live" if live else "hist", decided_channel="rule",
                        decided_point="close", water_rule=V2_WATER_RULE, sign_convention="negative_home_gives")
            row.update(strategy=key, rationale_json=json.dumps(reasons, ensure_ascii=False))
            row.pop("snap", None)
            timing.attach(row, m, source="shadow_asof", version=timing.ASOF_VERSION, config=config,
                          clock=clock, quotes=used, prediction_at=timing.iso(now), weights={})
            rows.append(row)
        out[key] = {"rows": rows, "stats": dict(stats), "excluded": excluded, "config": config}
    return out


def register_asof(conn, key: str, config: str, *, dry_run: bool) -> int | None:
    cfg = normalize_strategy_config({"extras": {"test_only": True, "decision_config": config,
                                                 "no_trigger_no_row": False, "water_rule": V2_WATER_RULE}})
    old = conn.execute("SELECT * FROM strategy_defs WHERE strategy_key=?", (key,)).fetchall()
    if old:
        if (len(old) != 1 or old[0]["version"] != timing.ASOF_VERSION
                or old[0]["config_fingerprint"] != config_fingerprint(cfg)
                or old[0]["status"] != "shadow" or old[0]["is_default"]):
            raise ValueError(f"{key} 定义或参数已变，请另用实验版本")
        return old[0]["id"]
    if dry_run:
        return None
    return conn.execute("""
        INSERT INTO strategy_defs(strategy_key,version,display_name,config_json,config_fingerprint,status)
        VALUES (?,?,?,?,?,'shadow')
    """, (key, timing.ASOF_VERSION, key + " 时点对照", json.dumps(cfg), config_fingerprint(cfg))).lastrowid


def add_v2_evidence(conn, res: dict, now: datetime, reimport: bool) -> None:
    """兼容原 V2 复现输入，未知时刻不从当前快照猜。"""
    matches = {r["id"]: dict(r) for r in conn.execute("SELECT * FROM matches")}
    asian = {}
    for r in conn.execute("SELECT * FROM odds_asian WHERE book IN ('macau','crown') AND phase IN ('open','close')"):
        extras = parse_extras(r["extras_json"])
        asian[r["match_id"], r["book"], r["phase"]] = {
            "book": r["book"], "point": r["phase"], "id": extras.get("snapshot_id"),
            "recorded_at": extras.get("snapshot_recorded_at"), "target_at": extras.get("snapshot_target_at"),
            "origin": "historical_projection", "source": extras.get("snapshot_source"),
            "handicap": r["handicap"], "water_src": r["water_src"],
            "home_water": r["home_water"], "away_water": r["away_water"],
        }
    for key in SPECS:
        for row in res[key]["rows"]:
            mid = row["match_id"]
            m = matches[mid]
            quotes = [asian[(mid, *pair)] for pair in timing.ASOF_INPUTS[key + "_ASOF"] if (mid, *pair) in asian]
            timing.attach(row, m, source="shadow_v2_history", version=VERSION, config=None,
                          clock=timing.decision_clock(m), quotes=quotes, prediction_at=timing.iso(now),
                          weights={}, reimport=reimport)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--as-of", action="store_true", help="新键按时点复算，只追加")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--skip-existing", action="store_true", help="保留已有行（默认）")
    mode.add_argument("--reimport", action="store_true", help="重导 V2 同键行，未涉及的行保留")
    a = ap.parse_args()
    if a.reimport and a.as_of:
        ap.error("时点实验冻结，禁止覆盖")
    if not a.db.is_file():
        ap.error("数据库不存在")
    if not a.dry_run:
        guard_write_target(a.db)
    conn = timing.readonly(a.db) if a.dry_run else connect(a.db)
    try:
        if not a.dry_run:
            conn.execute("BEGIN IMMEDIATE")

        def frozen():
            return {sp["old"]: tuple(conn.execute("SELECT COUNT(*), group_concat(id) FROM predictions WHERE strategy=?",
                                                  (sp["old"],)).fetchone()) for sp in SPECS.values()}
        before = frozen()
        now = datetime.now(timezone.utc).replace(microsecond=0)
        res = build_asof(conn, now) if a.as_of else build(conn)
        if not a.as_of:
            add_v2_evidence(conn, res, now, a.reimport)
        rep: dict[str, Any] = {"version": timing.ASOF_VERSION if a.as_of else VERSION, "dry_run": a.dry_run,
                               "tier_water_rows_excluded": res["tier_water_rows_excluded"],
                               "n_matches": res["n_matches"], "strategies": {}}
        for base, sp in SPECS.items():
            key = base + "_ASOF" if a.as_of else base
            rows = res[key]["rows"]
            report = {"stats": res[key]["stats"], "n_rows": len(rows),
                      "rows": [{"match_id": r["match_id"], "direction": r["direction"],
                                "branch": json.loads(r["rationale_json"])[1]} for r in rows]}
            if a.as_of:
                report["excluded"] = res[key]["excluded"]
                report["def_id"] = register_asof(conn, key, res[key]["config"], dry_run=a.dry_run)
            elif not a.dry_run:
                found = conn.execute("SELECT id FROM strategy_defs WHERE strategy_key=? AND version=?",
                                     (key, VERSION)).fetchone()
                report["def_id"] = (found["id"] if found and not a.reimport
                                    else upsert_def(conn, key, sp, res[key]["stats"]))
            report.update(save_predictions(conn, key, rows, reimport=a.reimport, dry_run=a.dry_run))
            rep["strategies"][key] = report
        if frozen() != before:
            raise RuntimeError("旧 S2/N4 行变化，回滚")
        if not a.dry_run:
            conn.commit()
        rep["frozen_old"] = {k: {"count": v[0], "ids": v[1]} for k, v in before.items()}
        print(json.dumps(rep, ensure_ascii=False, indent=1))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
