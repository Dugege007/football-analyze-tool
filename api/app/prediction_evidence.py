"""FAT-009：只记录决策时已经使用的输入。赛果时间只在事后复核时读取。"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app import collection_schedule as cs
from app.project_rule_odds import parse_extras
from app.schedule_status import parse_cn

ASOF_VERSION = "2026.12.27-rule-asof-v1"
ASOF_INPUTS = {
    "SHADOW_S2_V2_ASOF": (("macau", "open"), ("macau", "close"), ("crown", "open"), ("crown", "close")),
    "SHADOW_N4_V2_ASOF": (("macau", "open"), ("crown", "open")),
}


def readonly(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    conn.execute("BEGIN")
    return conn


def fingerprint(data: Any) -> str:
    encoded = json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def timestamp(value: Any) -> datetime | None:
    """无时区的外部时钟不升级为证据。"""
    try:
        dt = datetime.fromisoformat(value) if isinstance(value, str) else None
        return dt.astimezone(cs.TZ_CN) if dt and dt.tzinfo else None
    except (ValueError, OverflowError):
        return None


def sqlite_time(value: str | None) -> datetime | None:
    """本库 datetime('now') 产生的无时区文本为 UTC。"""
    try:
        dt = datetime.fromisoformat(value or "")
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(cs.TZ_CN)
    except (ValueError, OverflowError):
        return None


def iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def decision_clock(match: dict) -> dict:
    day = match["jingcai_date"]
    raw = match.get("kickoff_original") or match.get("kickoff_at")
    original = parse_cn(raw)
    precise = timestamp(raw) is not None and match.get("kickoff_minute_known") != 0
    if not original:
        original = cs.synth_jingcai_kickoff(day, match.get("kickoff_hour"))
    clock = {"jingcai_date": day, "decision_at": None, "history_cutoff_hour": None,
             "kickoff_at": None, "natural_date": None, "announced_at": None,
             "schedule_basis": "unknown", "time_inferred": not precise}
    if not original:
        return clock
    actual = parse_cn(match.get("kickoff_actual") or match.get("kickoff_at"))
    announcement = timestamp(match.get("postponed_announced_at"))
    if match.get("postpone_ts_unknown"):
        announcement = None
    has_code = bool(match.get("jc_id"))
    targets = cs.channel_targets(
        jingcai_date=day, kickoff_hour=original.hour, kickoff=original, minute_known=precise,
        has_jc_code=has_code, postpone={"kickoff_original": original, "kickoff_actual": actual,
                                        "announced_at": announcement},
    )
    deadline = targets["rule"]["close"]
    # 只把截止前已知的变动放进证据，后来的新开赛时间不参与方向和历史窗。
    visible = original
    basis = "original"
    if actual and actual != original:
        if announcement and announcement <= min(original - timedelta(hours=1), deadline):
            visible, basis = actual, "announced_new"
            clock["announced_at"] = iso(announcement)
            precise = precise and timestamp(match.get("kickoff_actual") or match.get("kickoff_at")) is not None
        elif not announcement:
            basis = "original_ts_unknown"
    early = cs.is_early_kickoff_band(visible.hour, visible.minute if precise else None)
    clock.update(kickoff_at=iso(visible), natural_date=visible.date().isoformat(),
                 decision_at=iso(deadline), schedule_basis=basis, history_cutoff_hour=21 if early else visible.hour - 4,
                 time_inferred=not precise or bool(match.get("kickoff_placeholder_suspect")))
    return clock


def result_times(conn: sqlite3.Connection, match_id: int | None = None) -> dict[int, str]:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='result_ingest_log'").fetchone():
        return {}
    query = "SELECT match_id, ingested_at FROM result_ingest_log"
    if match_id is not None:
        return dict(conn.execute(query + " WHERE match_id=?", (match_id,)))
    return dict(conn.execute(query))


def history_allowed(clock: dict, prior_day: str, prior_kickoff: str | None,
                    available_at: str | None) -> bool:
    """按真实日期时间排除本场、未来场、先开赛但尚未取得结果的场。"""
    cutoff, kickoff, available = map(timestamp, (clock["decision_at"], prior_kickoff, available_at))
    if not cutoff or not kickoff or not available or not kickoff < available <= cutoff:
        return False
    if prior_day < clock["jingcai_date"]:
        return True
    return (prior_day == clock["jingcai_date"] and kickoff.date().isoformat() == prior_day
            and kickoff.hour <= clock["history_cutoff_hour"])


def rule_quotes(conn: sqlite3.Connection, start: str, end: str) -> dict[int, dict[tuple[str, str], dict]]:
    """保留 API 符号给影子方向函数。只取规则亚盘，绝不用真实列或赛果替代。"""
    rows = conn.execute("""
        SELECT s.* FROM odds_snapshot s JOIN matches m ON m.id=s.match_id
        WHERE m.jingcai_date BETWEEN ? AND ? AND s.market='asian' AND s.channel='rule'
          AND s.point IN ('open','mid','close')
    """, (start, end))
    by_match: dict[int, dict] = {}
    for r in rows:
        extra = parse_extras(r["extras_json"])
        late = any(extra.get(k) for k in ("asof_backfill", "phase_assign_late", "phase_pending",
                                          "derived_from_placeholder", "kickoff_placeholder_suspect"))
        live = extra.get("odds_source") == "live" and not late
        origin = "backfill" if late or "hist" in (r["source"] or "") else "unknown"
        if live and r["source"] == "5df_live" and extra.get("capture") == "own":
            origin = "live"
        elif (live and r["source"] == "5df_live_opening" and r["point"] == "open"
              and extra.get("capture") == "interface_opening_field" and extra.get("api_phase") == "opening"
              and r["recorded_at"] is None):
            origin = "api_opening"
        q = {
            "id": r["id"], "book": r["book"], "point": r["point"], "source": r["source"],
            "origin": origin,
            "recorded_at": r["recorded_at"], "fetched_at": extra.get("fetched_at"), "target_at": r["target_at"],
            "line": r["line"], "water_src": r["water_src"], "home_water": r["water_home"],
            "away_water": r["water_away"], "usable": not (extra.get("features_ok") is False
                or extra.get("phase_pending") or extra.get("orientation") == "unverified"
                or extra.get("derived_from_placeholder") or r["stale_gap"]),
        }
        by_match.setdefault(r["match_id"], {})[r["book"], r["point"]] = q
    return by_match


def opening_witness(quotes: dict, book: str, cutoff: datetime) -> dict | None:
    """仅记录当时已取得的同机构独立报价时间，不将该盘口的数值用作初盘。"""
    candidates = [quotes.get((book, point)) for point in ("mid", "close")]
    valid = [q for q in candidates if q and quote_problem(q, cutoff, live=True) is None]
    if not valid:
        return None
    witness = min(valid, key=lambda q: timestamp(q["fetched_at"]))
    return {k: witness[k] for k in ("id", "book", "point", "recorded_at", "fetched_at")}


def quote_problem(q: dict, deadline: datetime | None, *, live: bool = False) -> str | None:
    recorded, fetched = timestamp(q.get("recorded_at")), timestamp(q.get("fetched_at"))
    if not deadline:
        return "time_missing"
    if not q.get("usable") or not isinstance(q.get("line"), (int, float)) or not math.isfinite(q["line"]):
        return "quote_unusable"
    if q.get("origin") == "api_opening" and q.get("point") == "open":
        if not fetched or fetched > deadline:
            return "capture_outside_window"
        witness = q.get("witness")
        if not isinstance(witness, dict) or witness.get("book") != q.get("book"):
            return "open_time_unknown_after_decision_possible"
        at, seen = timestamp(witness.get("recorded_at")), timestamp(witness.get("fetched_at"))
        if not at or not seen or not at <= seen <= deadline or witness.get("point") not in ("mid", "close"):
            return "open_time_unknown_after_decision_possible"
        return "open_time_unknown" if live else None
    if not recorded:
        return "time_missing"
    if recorded > deadline:
        return "quote_after_cutoff"
    if fetched and (fetched < recorded or fetched > deadline):
        return "capture_outside_window"
    if q.get("origin") == "live" or live:
        if q.get("origin") != "live":
            return "not_original_capture"
        if not fetched:
            return "capture_outside_window"
    return None


def split_rationale(raw: str | None) -> tuple[list, dict]:
    try:
        items = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return [], {}
    if not isinstance(items, list):
        return [], {}
    proofs = [x["decision_evidence"] for x in items if isinstance(x, dict) and "decision_evidence" in x]
    rest = [x for x in items if not isinstance(x, dict) or "decision_evidence" not in x]
    return rest, proofs[0] if len(proofs) == 1 and isinstance(proofs[0], dict) else {}


def attach(row: dict, match: dict, *, source: str, version: str | None, config: str | None,
           clock: dict, quotes: list, prediction_at: str | None, weights: dict | None,
           reimport: bool = False) -> None:
    reasons, _ = split_rationale(row["rationale_json"])
    evidence = {
        "match_uid": match["match_uid"], "strategy": row["strategy"], "version": version,
        "source": source, "config_fingerprint": config, "clock": clock, "quotes": quotes,
        "weights": weights, "features_fingerprint": fingerprint(reasons),
        "direction": row["direction"], "prediction_at": prediction_at, "reimport": reimport,
    }
    row["rationale_json"] = json.dumps([*reasons, {"decision_evidence": evidence}], ensure_ascii=False,
                                       allow_nan=False)


def inspect_prediction(row: dict, result_at: str | None) -> dict:
    """复核冻结证据，不用将来补齐的快照更新旧特征。明确列出每一项降级原因。"""
    reasons, proof = split_rationale(row["rationale_json"])
    clock = proof.get("clock") if isinstance(proof.get("clock"), dict) else {}
    quotes = proof.get("quotes")
    if not isinstance(quotes, list) or not all(isinstance(q, dict) for q in quotes):
        quotes = []
    produced = timestamp(proof.get("prediction_at"))
    saved = sqlite_time(row.get("produced_at"))
    deadline = timestamp(clock.get("decision_at"))
    kickoff = timestamp(clock.get("kickoff_at"))
    result = timestamp(result_at)
    issues = []
    key = row["strategy"]
    if not proof:
        return {"match_uid": row["match_uid"], "strategy": key, "direction": row["direction"],
                "evidence": None, "stored_at": iso(saved), "result_available_at": iso(result),
                "classification": "replay", "issues": ["no_saved_evidence"]}
    if proof.get("source") != "shadow_asof" or key not in ASOF_INPUTS:
        issues.append("historical_or_external")
    if proof.get("reimport"):
        issues.append("explicit_reimport")
    if not proof.get("version") or not proof.get("config_fingerprint"):
        issues.append("unverified_version")
    if key in ASOF_INPUTS:
        from app.shadow_evaluable import snapshot_from_rationale
        snap = snapshot_from_rationale(reasons)
        if (proof.get("version") != ASOF_VERSION or snap.get("strategy_version") != ASOF_VERSION
                or snap.get("config_fingerprint") != proof.get("config_fingerprint")
                or proof.get("weights") != {} or snap.get("odds_source") != "live"):
            issues.append("rule_not_confirmed")
    if (proof.get("match_uid") != row["match_uid"] or proof.get("strategy") != key
            or proof.get("direction") != row["direction"] or proof.get("features_fingerprint") != fingerprint(reasons)
            or clock.get("jingcai_date") != row["jingcai_date"]):
        issues.append("input_mismatch")
    if (clock.get("time_inferred") or clock.get("schedule_basis") not in ("original", "announced_new")
            or not deadline or not kickoff or deadline >= kickoff):
        issues.append("schedule_unproven")
    if not produced or not deadline or not saved or not produced <= saved <= deadline:
        issues.append("prediction_time_unproven")
    if not result or not kickoff or not result > kickoff:
        issues.append("result_time_unproven")
    pairs = [(q.get("book"), q.get("point")) for q in quotes]
    if not quotes or tuple(pairs) != ASOF_INPUTS.get(key):
        issues.append("incomplete_quotes")
    for q in quotes:
        problem = quote_problem(q, produced, live=True)
        if problem and problem not in issues:
            issues.append(problem)
        if q.get("point") == "close" and timestamp(q.get("target_at")) != deadline:
            issues.append("wrong_close_target")
    return {"match_uid": row["match_uid"], "strategy": key, "direction": row["direction"],
            "evidence": proof or None, "stored_at": iso(saved), "result_available_at": iso(result),
            "classification": "replay" if issues else "forward", "issues": issues}
