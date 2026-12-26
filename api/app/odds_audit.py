"""逐格核对当日快照与规则盘。只读，不借用会建列或补写的投影入口。"""
from __future__ import annotations

import math
import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone

from app import project_rule_odds as rules

TZ = timezone(timedelta(hours=8))
WINDOW_MINUTES = 10  # 与 rescue_gap_scan.WIN_AFTER_MIN 同步
TABLES = {"asian": "odds_asian", "euro_1x2": "odds_euro_home"}
SOURCE_FIELDS = {"source", "from_channel", "from_point", "snapshot_id",
                 "snapshot_recorded_at", "snapshot_target_at", "snapshot_source"}


def _time(raw):
    if not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=TZ)


def _target_index(targets):
    index = {}
    for target in targets:
        if target.get("catchup"):
            continue
        point = target.get("point")
        if point == "rule_1110":
            point = "open"
        ch = target.get("channel")
        if not ((ch == "rule" and point in rules.RULE_PHASES)
                or (ch == "actual" and point in ("t8", "t1", "mid", "close"))):
            continue
        index.setdefault((target["match_uid"], ch, point), []).append(target)
    return index


def _compare(rule, snap, market, item):
    meta = rules.parse_extras(rule.get("extras_json"))
    item["rule_id"] = rule["id"]
    source = meta.get("source") or rule.get("src")
    if source != rules.SRC_TAG:
        return "manual_kept" if str(source).lower().startswith("manual") else "source_unknown"
    required = SOURCE_FIELDS | ({"sign_convention"} if market == "asian" else set())
    sid = meta.get("snapshot_id")
    if type(sid) is int and 0 < sid < 2 ** 63:
        item["referenced_snapshot_id"] = sid
    if meta.keys() - required:
        return "manual_kept"
    if (not required.issubset(meta) or "referenced_snapshot_id" not in item
            or not _time(meta["snapshot_recorded_at"]) or not _time(meta["snapshot_target_at"])
            or not meta["snapshot_source"]):
        return "source_unknown"
    if snap is None:
        item["evidence_at"] = meta["snapshot_recorded_at"]
        links = {"from_channel": "rule", "from_point": item["point"]}
        if market == "asian":
            links["sign_convention"] = "positive_home_gives"
        mismatched = [key for key, value in links.items() if meta[key] != value]
        if mismatched:
            item["differences"] = mismatched
            return "source_mismatch"
        return "source_withdrawn"
    expected = rules.live_projection_extras(snap, market)
    mismatched = [key for key, value in expected.items() if meta[key] != value]
    if market == "euro_1x2" and rule.get("src") != rules.SRC_TAG:
        mismatched.append("src")
    if mismatched:
        item["differences"] = mismatched
        return "source_mismatch"
    if market == "asian":
        if snap["line"] is not None and not isinstance(snap["line"], (float, int)):
            return "source_unknown"
        values = {"handicap": rules.handicap_from_snapshot_line(snap["line"]),
                  "home_water": snap["water_home"], "away_water": snap["water_away"],
                  "water_src": snap["water_src"], "water_censored": snap["water_censored"]}
    else:
        values = {"home_win": snap["price_home"], "draw_win": snap["price_draw"],
                  "away_win": snap["price_away"]}
    if not values.keys() <= rule.keys():
        return "source_unknown"
    changed = [key for key, value in values.items() if rule[key] != value]
    if changed:
        item["differences"] = changed
        # 只提供可直接核实的数值，不透传来源文本或可能包含人工说明的字段。
        item["values"] = [
            {"field": key, "expected": values[key], "current": rule[key]}
            for key in changed if key != "water_src" and all(
                v is None or (isinstance(v, (int, float)) and math.isfinite(v))
                for v in (values[key], rule[key]))
        ]
        return "value_mismatch"
    return "ok"


def _classify(item, rule, snap, target, now, lag):
    market = item["market"]
    if snap is not None:
        excluded = rules.classify_snapshot_row(
            snap, exclude_unverified=True, exclude_placeholder=True, jingcai_only=True,
            market=market, skip_null_line=True)
        if excluded:
            item["excluded_reason"] = excluded
    if rule is not None:
        comparison = _compare(rule, snap, market, item)
        if comparison != "ok":
            return comparison
    if "excluded_reason" in item:
        return "excluded"
    if snap is not None:
        if item["channel"] == "rule" and (item["match_id"], item["book"], market, item["point"]) in lag:
            return "missing_projection"
        return "ok"
    if target.get("capture") == "no_odds":
        return "no_odds"
    at = _time(target.get("target_at"))
    if at is None:
        return "target_unknown"
    if now < at:
        return "not_due"
    if now <= at + timedelta(minutes=WINDOW_MINUTES):
        return "in_window"
    return "missing_snapshot"


def _check_missing_references(conn, rows):
    """有编号但本格无快照时，区分源消失与引用了另一格。只查编号，不引出其他场次内容。"""
    missing = [r for r in rows if r["reason"] == "source_withdrawn"]
    for start in range(0, len(missing), 400):
        part = missing[start:start + 400]
        ids = [r["referenced_snapshot_id"] for r in part]
        marks = ",".join("?" for _ in ids)
        present = {r[0] for r in conn.execute(f"SELECT id FROM odds_snapshot WHERE id IN ({marks})", ids)}
        for r in part:
            if r["referenced_snapshot_id"] in present:
                r.update(reason="source_mismatch", differences=["snapshot_id"])


def audit_day(conn: sqlite3.Connection, day: str, *, now: datetime, targets=()) -> dict:
    """沿用日报的缺投影清单，再检查已有规则盘。未提供计划时不推断缺快照。"""
    report = rules.rule_odds_day_report(conn, day)
    lag = {(r["match_id"], r["book"], "asian" if r["market"] == "asian" else "euro_1x2", r["phase"])
           for r in report["lag"]}
    matches = conn.execute(
        "SELECT id,match_uid FROM matches WHERE scope='jingcai' AND jingcai_date=? ORDER BY match_uid",
        (day,)).fetchall()
    target_index = _target_index(targets)
    snaps = {}
    actual = set()
    projections = {}
    # 只取本日原场。旧欧赔表可能缺少来源列，保留原始列集以便提示复核。
    join = " JOIN matches m ON m.id=o.match_id WHERE m.scope='jingcai' AND m.jingcai_date=?"
    for s in conn.execute("SELECT o.*,m.match_uid,m.scope FROM odds_snapshot o" + join
                          + " AND o.channel IN ('rule','actual')", (day,)):
        if s["market"] not in TABLES or s["book"] not in rules.RULE_BOOKS:
            continue
        snaps[s["match_id"], s["book"], s["market"], s["channel"], s["point"]] = s
        if s["channel"] == "actual":
            actual.add((s["match_id"], s["point"]))
    for market, table in TABLES.items():
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            continue
        for r in conn.execute(f"SELECT o.* FROM {table} o" + join, (day,)):
            projections[r["match_id"], r["book"], market, r["phase"]] = dict(r)

    rows = []
    for match in matches:
        mid, uid = match["id"], match["match_uid"]
        points = [("rule", p) for p in rules.RULE_PHASES]
        points += [("actual", p) for p in ("t8", "t1", "mid", "close")
                   if (uid, "actual", p) in target_index or (mid, p) in actual]
        for ch, point in points:
            candidates = target_index.get((uid, ch, point), [])
            for book in rules.RULE_BOOKS:
                for market in rules.RULE_MARKETS:
                    snap = snaps.get((mid, book, market, ch, point))
                    rule = projections.get((mid, book, market, point)) if ch == "rule" else None
                    # 改期后同一格可能对应多个计划版本。不能用其中一次无盘替其余版本结案。
                    target = candidates[0] if len(candidates) == 1 else {}
                    if len(candidates) > 1 and snap is not None:
                        target = next((t for t in candidates if t.get("target_at") == snap["target_at"]), {})
                    row = {"match_id": mid, "match_uid": uid, "book": book, "market": market, "channel": ch,
                           "point": point, "target_key": target.get("target_key"),
                           "target_at": target.get("target_at"), "evidence_at": target.get("evidence_at")}
                    if snap is not None:
                        row.update(snapshot_id=snap["id"], snapshot_target_at=snap["target_at"],
                                   evidence_at=snap["recorded_at"] or row["evidence_at"])
                    row["reason"] = _classify(row, rule, snap, target, now, lag)
                    rows.append(row)
    _check_missing_references(conn, rows)
    return {"jingcai_date": day, "as_of": now.isoformat(), "scope": "jingcai", "matches": len(matches),
            "cells": len(rows), "counts": dict(Counter(r["reason"] for r in rows)),
            "projection_enabled": report["projection_enabled"], "lag_n": report["lag_n"], "rows": rows}
