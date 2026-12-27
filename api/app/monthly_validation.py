"""冻结亚盘方案的逐月走前核对。只读训练证据，不在测试月拟合、筛参或改默认。"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
import json
import sqlite3

from app import backtest as bt
from app import collection_schedule as schedule
from app import prediction_evidence as evidence
from app import shadow_evaluable
from app.leak_suspect import leak_suspect_for
from app.market_settle import REAL_BOOKS, is_quarter_step, load_blocking_flags
from app.project_rule_odds import handicap_from_snapshot_line
from app.schedule_status import parse_cn

ROLES = ("baseline", "candidate")
SOURCES = ("forward", "replay")


def month_start(text: str) -> date:
    try:
        first = date.fromisoformat(text + "-01")
        if first.isoformat()[:7] == text and text < "9999-12":
            return first
    except ValueError:
        pass
    raise ValueError("月份须为 YYYY-MM")


def _next(month: date) -> date:
    return (month.replace(day=28) + timedelta(days=4)).replace(day=1)


@dataclass(frozen=True)
class Plan:
    train_from: str
    test_from: str
    test_to: str
    baseline: str
    candidate: str
    books: tuple[str, ...]
    min_books: int

    def validate(self):
        if not month_start(self.train_from) < month_start(self.test_from) <= month_start(self.test_to):
            raise ValueError("训练起月须早于测试起月，测试月份不得倒置")
        if (len(set(self.books)) != len(self.books) or "macau" not in self.books
                or not set(self.books) <= set(REAL_BOOKS) or not 2 <= self.min_books <= len(self.books)):
            raise ValueError("请指定不同的真实机构（包括澳门），有效家数下限在 2 与所选家数之间")
        if self.baseline.rpartition("@")[0] == self.candidate.rpartition("@")[0]:
            raise ValueError("预测按方案键存储，基线与候选须使用不同键")


def _definition(conn, token: str) -> dict:
    key, _, version = token.rpartition("@")
    if not key or not version:
        raise ValueError("方案须指定为 方案键@版本")
    row = conn.execute("SELECT * FROM strategy_defs WHERE strategy_key=? AND version=?", (key, version)).fetchone()
    if not row:
        raise ValueError(f"找不到已登记的方案 {token}")
    d = dict(row)
    cfg = json.loads(d["config_json"])
    if not isinstance(cfg, dict) or "ah" not in json.loads(d["markets_json"]):
        raise ValueError(f"只支持已登记的亚盘方案 {token}")
    # 时点版落库的是规范化配置，同一版本不能换参数复用。
    if key in evidence.ASOF_INPUTS and evidence.fingerprint(cfg) != d["config_fingerprint"]:
        raise ValueError(f"登记配置指纹不符 {token}")
    frozen = [evidence.sqlite_time(d[k]) for k in ("created_at", "updated_at")]
    return {"key": key, "version": version, "config_fingerprint": d["config_fingerprint"],
            "decision_config": (cfg.get("extras") or {}).get("decision_config"),
            "registered_at": evidence.iso(max(frozen)) if all(frozen) else None,
            "leak_suspect": leak_suspect_for(key, d.get("leak_suspect"))}


def _special(match: dict) -> str | None:
    if match.get("manual_review"):
        return "manual_review"
    if match.get("flag"):
        return "result_flag"
    ko = parse_cn(match.get("kickoff_original"))
    ka = parse_cn(match.get("kickoff_actual") or match.get("kickoff_at"))
    if ko and (not ka or match.get("postpone_void_check") == "pending"
               or schedule.postpone_void_check(ko, ka) == "pending"):
        return "postpone_pending"
    if match.get("home_goals") is None or match.get("away_goals") is None:
        return "no_result"
    return None


def _training(matches: list[dict], start: date, test: date) -> dict:
    """只计月初前已知且可用于定参的标签。不会使用本月比赛的结果更新冻结规则。"""
    cutoff = datetime.combine(test, time.min, schedule.TZ_CN)
    allowed, excluded = [], Counter()
    for m in matches:
        if m["jingcai_date"] >= test.isoformat():
            break
        ko = evidence.timestamp(m.get("kickoff_actual") or m.get("kickoff_at"))
        at = evidence.timestamp(m["result_at"])
        reason = _special(m)
        if not reason and (not ko or not at or not ko < at or not m.get("kickoff_minute_known")):
            reason = "time_unproven"
        if not reason and at >= cutoff:
            reason = "unavailable_at_month_start"
        if reason:
            excluded[reason] += 1
        else:
            allowed.append((m["match_uid"], at.isoformat(), m["home_goals"], m["away_goals"]))
    return {"from": start.isoformat(), "before": cutoff.isoformat(), "n_available": len(allowed),
            "last_available_at": max((x[1] for x in allowed), default=None),
            "labels_fingerprint": evidence.fingerprint(allowed), "excluded": dict(excluded),
            "parameter_updates": 0}


def _market(m: dict, quotes: dict, plan: Plan) -> tuple[str | None, bool]:
    clock = evidence.decision_clock(m)
    deadline = evidence.timestamp(clock["decision_at"])
    if not deadline:
        return "missing_cutoff", False
    eligible, live = set(), set()
    for book in plan.books:
        q = quotes.get((book, "close"))
        if (not q or evidence.timestamp(q["target_at"]) != deadline
                or evidence.quote_problem(q, deadline) or not is_quarter_step(q["line"])):
            continue
        eligible.add(book)
        if evidence.quote_problem(q, deadline, live=True) is None:
            live.add(book)
    if "macau" not in eligible or m["handicap"] is None:
        return "missing_macau_close", False
    if len(eligible) < plan.min_books:
        return "insufficient_books", False
    close = quotes["macau", "close"]
    if handicap_from_snapshot_line(close["line"]) != m["handicap"]:
        return "settlement_line_mismatch", False
    return None, "macau" in live and len(live) >= plan.min_books


def _entry(m: dict, pred: dict | None, rule: dict, cutoff: datetime, market_live: bool):
    if not pred:
        return None, "prediction_missing"
    ne = shadow_evaluable.not_evaluable_of(pred["rationale_json"])
    if ne:
        return None, ne[0]
    snap = shadow_evaluable.snapshot_from_rationale(pred["rationale_json"])
    audit = evidence.inspect_prediction({**m, **pred}, m["result_at"])
    proof = audit["evidence"] or {}
    version = proof.get("version") or snap.get("strategy_version")
    if not version:
        return None, "version_missing"
    if version != rule["version"]:
        return None, "version_mismatch"
    if rule["decision_config"] and proof.get("config_fingerprint") != rule["decision_config"]:
        return None, "config_mismatch"
    if "input_mismatch" in audit["issues"]:
        return None, "input_mismatch"
    if rule["key"] in evidence.ASOF_INPUTS and isinstance(proof.get("quotes"), list):
        for q in proof["quotes"]:
            if not isinstance(q, dict) or (q.get("book"), q.get("point")) != ("macau", "close"):
                continue
            if handicap_from_snapshot_line(q.get("line")) != m["handicap"]:
                return None, "frozen_close_mismatch"
            if not m.get("water_issue") and (q.get("water_src") != m["water_src"]
                    or (m["water_src"] == "actual" and any(q.get(k) != m[k] for k in ("home_water", "away_water")))):
                m = {**m, "water_issue": "frozen_water_mismatch"}
    side = bt.normalize_side(pred["direction"])
    if not side and pred["direction"] not in bt.NO_BET_DIRECTIONS:
        return None, "invalid_direction"
    limits = list(audit["issues"])
    registered = evidence.timestamp(rule["registered_at"])
    if not registered or registered >= cutoff or not rule["decision_config"]:
        limits.append("no_pretest_config")
    clock = proof.get("clock")
    if isinstance(clock, dict) and clock.get("decision_at") != evidence.decision_clock(m)["decision_at"]:
        limits.append("cutoff_changed")
    if not market_live:
        limits.append("market_replay")
    if rule["leak_suspect"]:
        limits.append("leak_suspect")
    return {"match": m, "side": side, "branch": snap.get("branch") or "default",
            "source": "replay" if limits else "forward", "limits": limits}, None


def _rate(n: int, total: int) -> float | None:
    return round(n / total, 6) if total else None


def _settle(hits: list[dict], version: str) -> dict:
    """同一组已冻结的方向各结算一份。每组每月从零开始，仅列风险和水位覆盖。"""
    equity = [0.0]
    pushes = 0
    sources, reasons = Counter(), Counter()
    for hit in hits:
        m, side = hit["match"], hit["side"]
        water = m["home_water" if side == "主" else "away_water"]
        juice, origin, problem = bt.resolve_juice(
            water, 0.95, book="macau", water_src=None if m.get("water_issue") else m["water_src"],
            settlement_version=version)
        sources[origin] += 1
        if problem:
            reasons[m.get("water_issue") or problem] += 1
        code, pnl = bt.settle_pnl(m["home_goals"], m["away_goals"], m["handicap"], side, 1.0, juice)
        equity.append(equity[-1] + pnl)
        pushes += code == "push"
    dd = bt.max_drawdown(equity)
    out = {"settlement_version": version, "hits": len(hits), "n_push": pushes,
           "push_rate": _rate(pushes, len(hits)),
           "drawdown_units": round(equity[dd["peak_index"]] - equity[dd["trough_index"]], 6) if hits else None}
    if version == bt.SETTLEMENT_MACAU_ACTUAL:
        out.update(n_actual_water=sources["actual"], n_fallback_095=sources["fallback"],
                   fallback_rate=_rate(sources["fallback"], len(hits)), fallback_reasons=dict(reasons))
    return out


def _sample_checks(entries: list[dict]) -> dict:
    """同一版本和来源中，各支路相对于同一组可评估场次单独计数。"""
    weeks = defaultdict(Counter)
    counts = Counter()
    for e in entries:
        day = date.fromisoformat(e["match"]["jingcai_date"])
        week = day - timedelta(days=day.weekday())
        weeks[week]["eligible"] += 1
        if e["side"]:
            counts[e["branch"]] += 1
            weeks[week][e["branch"]] += 1
    longest = streak = 0
    previous = None
    for monday in sorted(weeks):
        streak = streak + 1 if previous and monday == previous + timedelta(days=7) else 1
        longest = max(longest, streak)
        previous = monday
    branches = {}
    for branch, n in sorted(counts.items()):
        branches[branch] = {
            "hits": n, "coverage": _rate(n, len(entries)),
            "weekly": [{"week_of": w.isoformat(), "n_eligible": row["eligible"], "hits": row[branch],
                        "coverage": _rate(row[branch], row["eligible"])} for w, row in sorted(weeks.items())],
            "l0_sample": len(entries) >= 50 and n >= 20, "l1_hits": n >= 80, "l2_hits": n >= 150,
        }
    return {"weeks_observed": len(weeks), "longest_consecutive_weeks": longest,
            "two_consecutive_weeks": longest >= 2, "coverage_stable": None, "branches": branches}


def _metrics(entries: list[dict]) -> dict:
    hits = [e for e in entries if e["side"]]
    return {"n_eligible": len(entries), "hits": len(hits), "coverage": _rate(len(hits), len(entries)),
            "limits": dict(Counter(k for e in entries for k in e["limits"])),
            "primary": _settle(hits, bt.SETTLEMENT_VERSION),
            "sensitivity": _settle(hits, bt.SETTLEMENT_MACAU_ACTUAL),
            "sample": _sample_checks(entries)}


def _summary(population: int, exclusions: Counter) -> dict:
    n = sum(exclusions.values())
    return {"n_eligible": population - n, "n_excluded": n, "exclusions": dict(exclusions)}


def _month(test: date, matches: list[dict], rules: dict, plan: Plan, quotes: dict,
           predictions: dict, details: bool) -> dict:
    cutoff = datetime.combine(test, time.min, schedule.TZ_CN)
    individual = {role: {source: [] for source in SOURCES} for role in ROLES}
    paired = {source: {role: [] for role in ROLES} for source in SOURCES}
    excluded = {role: Counter() for role in (*ROLES, "paired")}
    market = Counter()
    items = []
    for m in matches:
        mid = m["id"]
        market_issue, live = _market(m, quotes.get(mid, {}), plan)
        if market_issue:
            market[market_issue] += 1
        common = _special(m) or market_issue
        if not common:
            close = quotes[mid]["macau", "close"]
            if any(close[k] != m[k] for k in ("home_water", "away_water", "water_src")):
                m = {**m, "water_issue": "projection_mismatch"}
        detail = {"match_uid": m["match_uid"], "market_issue": market_issue}
        accepted, rejected = {}, {}
        for role, rule in rules.items():
            pred = predictions.get((mid, rule["key"]))
            entry, reason = (None, common) if common else _entry(m, pred, rule, cutoff, live)
            if reason:
                rejected[role] = reason
                excluded[role][reason] += 1
                detail[role] = {"excluded": reason}
            else:
                accepted[role] = entry
                individual[role][entry["source"]].append(entry)
                detail[role] = {k: entry[k] for k in ("source", "branch", "side", "limits")}
        if rejected:
            tag = common or ",".join(f"{r}={v}" for r, v in rejected.items())
            excluded["paired"][tag] += 1
            detail["paired"] = {"excluded": tag}
        else:
            source = "forward" if all(e["source"] == "forward" for e in accepted.values()) else "replay"
            # 任一侧留存的水位与结算依据不符时，成对副表两侧共同回落，主表不变。
            common_match = next((e["match"] for e in accepted.values() if e["match"].get("water_issue")), m)
            for role, entry in accepted.items():
                entry = {**entry, "match": common_match}
                if entry["source"] != source:
                    entry = {**entry, "limits": [*entry["limits"], "other_side_replay"]}
                paired[source][role].append(entry)
            detail["paired"] = {"source": source}
        if details:
            items.append(detail)
    n = len(matches)
    missing = market["missing_macau_close"] + market["insufficient_books"]
    result = {"test_from": test.isoformat(), "test_before": _next(test).isoformat(), "population": n,
              "market_issues": dict(market), "n_missing_market": missing, "missing_market_rate": _rate(missing, n),
              "all": {r: {**_summary(n, excluded[r]), **{s: _metrics(group) for s, group in sources.items()}}
                      for r, sources in individual.items()},
              "paired": {**_summary(n, excluded["paired"]),
                         **{s: {r: _metrics(group) for r, group in pair.items()} for s, pair in paired.items()}}}
    if details:
        result["items"] = items
    return result


def compare(conn: sqlite3.Connection, plan: Plan, *, details: bool = False) -> dict:
    plan.validate()
    rules = {r: _definition(conn, getattr(plan, r)) for r in ROLES}
    start, first, last = map(month_start, (plan.train_from, plan.test_from, plan.test_to))
    end = _next(last)
    design = {"rules": rules, "train_from": start.isoformat(), "books": list(plan.books),
              "min_books": plan.min_books, "settle_book": "macau_close", "stake_units": 1,
              "primary": bt.SETTLEMENT_VERSION, "sensitivity": bt.SETTLEMENT_MACAU_ACTUAL,
              "policy": "jingcai_rule_close_v1", "fit": "frozen", "selection": "coverage_and_risk_only"}
    times, flags = evidence.result_times(conn), load_blocking_flags(conn)
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='result_ingest_flags'").fetchone():
        flags.update(dict(conn.execute("""SELECT match_id, flag FROM result_ingest_flags
                                         WHERE resolved_at IS NULL AND flag='score_conflict'""")))
    matches, by_month = [], defaultdict(list)
    for row in conn.execute("""
        SELECT m.*, r.home_goals, r.away_goals, a.handicap, a.home_water, a.away_water, a.water_src
        FROM matches m LEFT JOIN results r ON r.match_id=m.id
        LEFT JOIN odds_asian a ON a.match_id=m.id AND a.book='macau' AND a.phase='close'
        WHERE m.scope='jingcai' AND m.match_uid NOT LIKE 'probe:%' AND m.jingcai_date>=? AND m.jingcai_date<?
        ORDER BY m.jingcai_date, m.jc_no, m.id
    """, (start.isoformat(), end.isoformat())):
        match = dict(row, result_at=times.get(row["id"]), flag=flags.get(row["id"]))
        matches.append(match)
        by_month[row["jingcai_date"][:7]].append(match)
    quotes = evidence.rule_quotes(conn, first.isoformat(), (end - timedelta(days=1)).isoformat())
    predictions = {(r["match_id"], r["strategy"]): dict(r) for r in conn.execute("""
        SELECT p.* FROM predictions p JOIN matches m ON m.id=p.match_id
        WHERE m.jingcai_date>=? AND m.jingcai_date<? AND p.strategy IN (?,?)
    """, (first.isoformat(), end.isoformat(), *(rules[k]["key"] for k in ROLES)))}
    months, test = {}, first
    while test <= last:
        key = test.isoformat()[:7]
        month = _month(test, by_month[key], rules, plan, quotes, predictions, details)
        months[key] = {"training": _training(matches, start, test), **month}
        test = _next(test)
    return {"design": design, "design_fingerprint": evidence.fingerprint(design),
            "test_from": plan.test_from, "test_to": plan.test_to, "months": months}
