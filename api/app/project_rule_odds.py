"""把 odds_snapshot 的规则通道投影到规则盘表。

正常投影只 INSERT 平博与澳门的缺失键，永不 UPDATE 已有行。
撤回被拦的中盘快照时，仅同步撤销未经改动的对应自动投影。
亚盘 handicap = −snapshot.line（库内正数表示主让），
欧盘主胜／平／负原样。默认排除占位场与 orientation=unverified。

这不是 DUAL_WRITE_ODDS_ASIAN。那个开关必须保持关闭；本模块由
PROJECT_RULE_ODDS_FROM_SNAPSHOT 控制，未设置时视为开启。
"""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping, Sequence

TZ_CN = timezone(timedelta(hours=8))
ENV_SWITCH = "PROJECT_RULE_ODDS_FROM_SNAPSHOT"
RULE_BOOKS: tuple[str, ...] = ("pinnacle", "macau")
RULE_PHASES: tuple[str, ...] = ("open", "mid", "close")
RULE_MARKETS: tuple[str, ...] = ("asian", "euro_1x2")
PLACEHOLDER_UID = "2026-10-08|四001"
SRC_TAG = "snapshot_rule_project"
# 手工同步脚本沿用的来源标记，与日常投影区分，避免把旧演练行当成新投影。
DUAL_SOURCE = "v2_dual_write"

EURO_EXTRA_COLUMNS: tuple[tuple[str, str], ...] = (
    ("draw_win", "REAL"),
    ("away_win", "REAL"),
    ("src", "TEXT"),
    ("extras_json", "TEXT"),
)


def now_bj_iso() -> str:
    """当前北京时间，精确到秒，带 +08:00。"""
    return datetime.now(TZ_CN).replace(microsecond=0).isoformat()


def projection_enabled() -> bool:
    """正式采集路径默认开启。只有显式 0／false／no／off 才关闭。"""
    raw = os.environ.get(ENV_SWITCH)
    if raw is None or not str(raw).strip():
        return True
    return str(raw).strip().lower() not in ("0", "false", "no", "off")


def parse_extras(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def handicap_from_snapshot_line(line: Any) -> float | None:
    """快照 API 记法（负＝主让）换成规则盘记法（正＝主让）。0 仍是 0。"""
    if line is None:
        return None
    value = float(line)
    if value == 0:
        return 0.0
    return -value


def _row_get(row: Mapping[str, Any] | sqlite3.Row, key: str, default: Any = None) -> Any:
    try:
        if isinstance(row, sqlite3.Row):
            return row[key] if key in row.keys() else default
        return row[key] if key in row else default
    except (KeyError, IndexError):
        return default


def classify_snapshot_row(
    row: Mapping[str, Any] | sqlite3.Row,
    *,
    exclude_unverified: bool,
    exclude_placeholder: bool,
    jingcai_only: bool,
    market: str,
    skip_null_line: bool,
) -> str | None:
    """返回跳过原因；None 表示这一行应投影，且齐套检查要求规则盘表有对应行。"""
    extras = parse_extras(_row_get(row, "extras_json"))
    if jingcai_only and _row_get(row, "scope") != "jingcai":
        return "not_jingcai"
    if exclude_placeholder:
        if _row_get(row, "match_uid") == PLACEHOLDER_UID:
            return "placeholder_uid"
        raw_path = str(extras.get("raw_path") or "")
        fixture_id = extras.get("fixture_id")
        if raw_path.endswith("all/x.json") or fixture_id in (1, "1"):
            return "placeholder_raw_path_or_fixture"
    if exclude_unverified and extras.get("orientation") == "unverified":
        return "orientation_unverified"
    if market == "asian":
        if _row_get(row, "line") is None and skip_null_line:
            return "line_null"
    elif market == "euro_1x2":
        if any(_row_get(row, name) is None for name in ("price_home", "price_draw", "price_away")):
            return "price_null"
    else:
        return "market_unsupported"
    return None


def ensure_euro_projection_columns(conn: sqlite3.Connection) -> bool:
    """给 odds_euro_home 补上平／负、来源与 extras。已有列跳过，不改旧行数值。"""
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='odds_euro_home'"
    ).fetchone()
    if not exists:
        return False
    cols = {r[1] for r in conn.execute("PRAGMA table_info(odds_euro_home)")}
    for name, typ in EURO_EXTRA_COLUMNS:
        if name in cols:
            continue
        try:
            conn.execute(f"ALTER TABLE odds_euro_home ADD COLUMN {name} {typ}")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise
        cols.add(name)
    return True


def _placeholders(n: int) -> str:
    return ",".join("?" for _ in range(n))


def _fetch_snapshots(
    conn: sqlite3.Connection,
    market: str,
    *,
    match_ids: Sequence[int] | None,
    books: Sequence[str] | None,
    phases: Sequence[str],
) -> list[sqlite3.Row]:
    if match_ids is not None and not list(match_ids):
        return []
    sql = [
        """
        SELECT s.id, s.match_id, s.book, s.point, s.line,
               s.water_home, s.water_away, s.water_src, s.water_censored,
               s.price_home, s.price_draw, s.price_away,
               s.recorded_at, s.target_at, s.source, s.extras_json,
               m.match_uid AS match_uid, m.scope AS scope, m.jingcai_date AS jingcai_date
        FROM odds_snapshot s
        LEFT JOIN matches m ON m.id = s.match_id
        WHERE s.market = ? AND s.channel = 'rule'
          AND s.point IN ({phases})
        """.format(phases=_placeholders(len(phases)))
    ]
    params: list[Any] = [market, *phases]
    if books:
        sql.append(f" AND s.book IN ({_placeholders(len(books))})")
        params.extend(books)
    if match_ids is not None:
        ids = [int(x) for x in match_ids]
        sql.append(f" AND s.match_id IN ({_placeholders(len(ids))})")
        params.extend(ids)
    sql.append(" ORDER BY s.match_id, s.book, s.point, s.id")
    conn.row_factory = sqlite3.Row
    return list(conn.execute("".join(sql), params).fetchall())


def _phase_gaps(snaps: Iterable[sqlite3.Row]) -> list[dict[str, Any]]:
    present: dict[tuple[int, str], set[str]] = {}
    for row in snaps:
        present.setdefault((int(row["match_id"]), row["book"]), set()).add(row["point"])
    gaps = []
    for (match_id, book), points in sorted(present.items()):
        missing = [phase for phase in RULE_PHASES if phase not in points]
        if missing:
            gaps.append({"match_id": match_id, "book": book, "missing_phases": missing})
    return gaps


def _exists(conn: sqlite3.Connection, table: str, match_id: int, book: str, phase: str) -> bool:
    row = conn.execute(
        f"SELECT 1 FROM {table} WHERE match_id=? AND book=? AND phase=?",
        (match_id, book, phase),
    ).fetchone()
    return row is not None


def _extras_payload(row: sqlite3.Row, *, source_tag: str, extras_style: str, market: str) -> dict[str, Any]:
    phase = row["point"]
    if extras_style == "dual":
        payload = {
            "source": source_tag,
            "from_channel": "rule",
            "from_point": phase,
            "snapshot_recorded_at": row["recorded_at"],
            "snapshot_target_at": row["target_at"],
            "snapshot_source": row["source"],
        }
        if market == "asian":
            payload["sign_convention"] = "positive_home_gives"
        return payload
    payload = {
        "source": source_tag,
        "from_channel": "rule",
        "from_point": phase,
        "snapshot_id": row["id"],
        "snapshot_recorded_at": row["recorded_at"],
        "snapshot_target_at": row["target_at"],
        "snapshot_source": row["source"],
    }
    if market == "asian":
        payload["sign_convention"] = "positive_home_gives"
    return payload


def live_projection_extras(snapshot: sqlite3.Row, market: str) -> dict[str, Any]:
    """日常投影的来源证据。撤回和只读核对均以投影写入时的格式为准。"""
    return _extras_payload(snapshot, source_tag=SRC_TAG, extras_style="live", market=market)


def retract_live_asian_mid(conn: sqlite3.Connection, snapshot: sqlite3.Row) -> sqlite3.Row | None:
    """在撤回快照的同一事务里，撤销该快照生成且未被改动的中盘，返回原行供撤销日志使用。"""
    if (not projection_enabled() or snapshot["source"] != "5df_live"
            or snapshot["market"] != "asian" or snapshot["channel"] != "rule"
            or snapshot["point"] != "mid" or snapshot["book"] not in RULE_BOOKS
            or snapshot["line"] is None):
        return None
    # 按投影时的原样比对来源、快照 ID、时刻和符号约定。额外的人工附注也要保留。
    extras = json.dumps(
        live_projection_extras(snapshot, "asian"),
        ensure_ascii=False,
    )
    old = conn.execute(
        """
        SELECT * FROM odds_asian
        WHERE match_id=? AND book=? AND phase='mid' AND extras_json=?
          AND handicap=? AND home_water IS ? AND away_water IS ?
          AND water_src IS ? AND water_censored IS ?
        """,
        (snapshot["match_id"], snapshot["book"], extras, handicap_from_snapshot_line(snapshot["line"]),
         snapshot["water_home"], snapshot["water_away"], snapshot["water_src"], snapshot["water_censored"]),
    ).fetchone()
    if old is not None:
        conn.execute("DELETE FROM odds_asian WHERE id=?", (old["id"],))
    return old


def _project_market(
    conn: sqlite3.Connection,
    market: str,
    *,
    match_ids: Sequence[int] | None,
    books: Sequence[str] | None,
    phases: Sequence[str],
    exclude_unverified: bool,
    exclude_placeholder: bool,
    skip_null_line: bool,
    jingcai_only: bool,
    source_tag: str,
    extras_style: str,
    dry_run: bool,
) -> dict[str, Any]:
    snaps = _fetch_snapshots(conn, market, match_ids=match_ids, books=books, phases=phases)
    table = "odds_asian" if market == "asian" else "odds_euro_home"
    if market == "euro_1x2" and not dry_run:
        if not ensure_euro_projection_columns(conn):
            return {
                "snapshot_rows": len(snaps),
                "inserted": 0,
                "skipped_existing": 0,
                "skipped": {"table_missing": len(snaps)},
                "gaps_missing_phase": _phase_gaps(snaps),
                "gap_count": len(_phase_gaps(snaps)),
                "close_match_ids": [],
                "schema_ok": False,
            }
    inserted = 0
    skipped_existing = 0
    skipped: dict[str, int] = {}
    close_match_ids: list[int] = []
    for row in snaps:
        reason = classify_snapshot_row(
            row,
            exclude_unverified=exclude_unverified,
            exclude_placeholder=exclude_placeholder,
            jingcai_only=jingcai_only,
            market=market,
            skip_null_line=skip_null_line,
        )
        if reason:
            skipped[reason] = skipped.get(reason, 0) + 1
            continue
        phase = row["point"]
        if _exists(conn, table, int(row["match_id"]), row["book"], phase):
            skipped_existing += 1
            continue
        if dry_run:
            inserted += 1
            continue
        extras = json.dumps(
            _extras_payload(row, source_tag=source_tag, extras_style=extras_style, market=market),
            ensure_ascii=False,
        )
        if market == "asian":
            conn.execute(
                """
                INSERT INTO odds_asian (
                  match_id, book, phase, handicap, home_water, away_water,
                  water_src, water_censored, extras_json
                ) VALUES (?,?,?,?,?,?,?,?,?)
                """,
                (
                    int(row["match_id"]),
                    row["book"],
                    phase,
                    handicap_from_snapshot_line(row["line"]),
                    row["water_home"],
                    row["water_away"],
                    row["water_src"],
                    row["water_censored"],
                    extras,
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO odds_euro_home (
                  match_id, book, phase, home_win, draw_win, away_win, src, extras_json
                ) VALUES (?,?,?,?,?,?,?,?)
                """,
                (
                    int(row["match_id"]),
                    row["book"],
                    phase,
                    row["price_home"],
                    row["price_draw"],
                    row["price_away"],
                    source_tag,
                    extras,
                ),
            )
        if phase == "close":
            close_match_ids.append(int(row["match_id"]))
        inserted += 1
    phase_gaps = _phase_gaps(snaps)
    return {
        "snapshot_rows": len(snaps),
        "inserted": inserted,
        "skipped_existing": skipped_existing,
        "skipped": skipped,
        "gaps_missing_phase": phase_gaps,
        "gap_count": len(phase_gaps),
        "close_match_ids": close_match_ids,
        "schema_ok": True,
    }


def project_rule_odds(
    conn: sqlite3.Connection,
    *,
    match_ids: Sequence[int] | None = None,
    books: Sequence[str] | None = RULE_BOOKS,
    phases: Sequence[str] = RULE_PHASES,
    markets: Sequence[str] = RULE_MARKETS,
    exclude_unverified: bool = True,
    exclude_placeholder: bool = True,
    skip_null_line: bool = True,
    jingcai_only: bool = True,
    source_tag: str = SRC_TAG,
    extras_style: str = "live",
    dry_run: bool = False,
) -> dict[str, Any]:
    """只 INSERT 缺失键。不提交事务，不 UPDATE 已有行。"""
    if extras_style not in ("live", "dual"):
        raise ValueError(f"unknown extras_style {extras_style}")
    out: dict[str, Any] = {"dry_run": dry_run}
    for market in markets:
        key = "asian" if market == "asian" else "euro"
        out[key] = _project_market(
            conn,
            market,
            match_ids=match_ids,
            books=books,
            phases=phases,
            exclude_unverified=exclude_unverified,
            exclude_placeholder=exclude_placeholder,
            skip_null_line=skip_null_line,
            jingcai_only=jingcai_only,
            source_tag=source_tag,
            extras_style=extras_style,
            dry_run=dry_run,
        )
    out["inserted_asian"] = int((out.get("asian") or {}).get("inserted") or 0)
    out["inserted_euro"] = int((out.get("euro") or {}).get("inserted") or 0)
    return out


def audit_batch_rule_rows(
    conn: sqlite3.Connection,
    match_ids: Sequence[int],
    *,
    books: Sequence[str] = RULE_BOOKS,
    phases: Sequence[str] = RULE_PHASES,
    exclude_unverified: bool = True,
    exclude_placeholder: bool = True,
    jingcai_only: bool = True,
) -> dict[str, Any]:
    """本批竞彩场次里，应投影的 rule×phase 在规则盘表也要有行。"""
    ids = [int(x) for x in match_ids]
    gaps: list[dict[str, Any]] = []
    checked = 0
    excluded = 0
    if not ids:
        return {"ok": True, "checked": 0, "excluded": 0, "gaps": [], "lag_n": 0}
    for market, table in (("asian", "odds_asian"), ("euro_1x2", "odds_euro_home")):
        snaps = _fetch_snapshots(conn, market, match_ids=ids, books=books, phases=phases)
        for row in snaps:
            reason = classify_snapshot_row(
                row,
                exclude_unverified=exclude_unverified,
                exclude_placeholder=exclude_placeholder,
                jingcai_only=jingcai_only,
                market=market,
                skip_null_line=True,
            )
            if reason:
                excluded += 1
                continue
            checked += 1
            if _exists(conn, table, int(row["match_id"]), row["book"], row["point"]):
                continue
            gaps.append({
                "match_id": int(row["match_id"]),
                "match_uid": row["match_uid"],
                "jingcai_date": row["jingcai_date"],
                "book": row["book"],
                "market": "asian" if market == "asian" else "euro",
                "phase": row["point"],
                "reason": "missing_rule_row",
            })
    return {"ok": not gaps, "checked": checked, "excluded": excluded, "gaps": gaps, "lag_n": len(gaps)}


def apply_live_rule_projection(conn: sqlite3.Connection, match_ids: Sequence[int] | None) -> dict[str, Any]:
    """采集入库使用的入口。开关关闭时不写规则盘，也不把本批判失败。"""
    ids = sorted({int(x) for x in (match_ids or [])})
    if not projection_enabled():
        return {
            "enabled": False,
            "ok": True,
            "skipped": "switch_off",
            "inserted_asian": 0,
            "inserted_euro": 0,
            "gaps": [],
            "lag_n": 0,
            "match_ids": ids,
        }
    if not ids:
        return {
            "enabled": True,
            "ok": True,
            "skipped": "no_batch_matches",
            "inserted_asian": 0,
            "inserted_euro": 0,
            "gaps": [],
            "lag_n": 0,
            "match_ids": [],
        }
    projected = project_rule_odds(
        conn,
        match_ids=ids,
        books=RULE_BOOKS,
        phases=RULE_PHASES,
        markets=RULE_MARKETS,
        exclude_unverified=True,
        exclude_placeholder=True,
        skip_null_line=True,
        jingcai_only=True,
        source_tag=SRC_TAG,
        extras_style="live",
        dry_run=False,
    )
    audit = audit_batch_rule_rows(conn, ids)
    return {
        "enabled": True,
        "ok": bool(audit["ok"]),
        "skipped": None,
        "inserted_asian": projected["inserted_asian"],
        "inserted_euro": projected["inserted_euro"],
        "skipped_reasons": {
            "asian": (projected.get("asian") or {}).get("skipped") or {},
            "euro": (projected.get("euro") or {}).get("skipped") or {},
        },
        "skipped_existing": {
            "asian": (projected.get("asian") or {}).get("skipped_existing") or 0,
            "euro": (projected.get("euro") or {}).get("skipped_existing") or 0,
        },
        "gaps": audit["gaps"],
        "lag_n": audit["lag_n"],
        "checked": audit["checked"],
        "excluded": audit["excluded"],
        "match_ids": ids,
    }


def rule_odds_day_report(conn: sqlite3.Connection, jingcai_date: str) -> dict[str, Any]:
    """按竞彩日列出平博／澳门在规则盘表缺机构、缺阶段的场次。

    lag 表示 snapshot 里已有应投影的 rule 行，但规则盘表没有。
    开关关闭时仍列出清单，ok 保持真，避免把回退路径判成失败。
    """
    conn.row_factory = sqlite3.Row
    enabled = projection_enabled()
    matches = conn.execute(
        """
        SELECT id, match_uid FROM matches
        WHERE scope = 'jingcai' AND jingcai_date = ?
        ORDER BY match_uid
        """,
        (jingcai_date,),
    ).fetchall()
    match_ids = [int(row["id"]) for row in matches]
    uid_of = {int(row["id"]): row["match_uid"] for row in matches}
    snap_index: dict[tuple[int, str, str, str], sqlite3.Row] = {}
    if match_ids:
        for market in RULE_MARKETS:
            for row in _fetch_snapshots(
                conn, market, match_ids=match_ids, books=RULE_BOOKS, phases=RULE_PHASES,
            ):
                snap_index[(int(row["match_id"]), row["book"], market, row["point"])] = row
    asian_keys: set[tuple[int, str, str]] = set()
    euro_keys: set[tuple[int, str, str]] = set()
    if match_ids:
        for table, bucket in (("odds_asian", asian_keys), ("odds_euro_home", euro_keys)):
            if not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone():
                continue
            for chunk_start in range(0, len(match_ids), 400):
                chunk = match_ids[chunk_start:chunk_start + 400]
                query = (
                    f"SELECT match_id, book, phase FROM {table} "
                    f"WHERE match_id IN ({_placeholders(len(chunk))}) "
                    f"AND book IN ({_placeholders(len(RULE_BOOKS))}) "
                    f"AND phase IN ({_placeholders(len(RULE_PHASES))})"
                )
                for row in conn.execute(query, [*chunk, *RULE_BOOKS, *RULE_PHASES]):
                    bucket.add((int(row["match_id"]), row["book"], row["phase"]))

    lag: list[dict[str, Any]] = []
    missing_by_match: list[dict[str, Any]] = []
    excluded_n = 0
    source_absent_n = 0
    for match_id, match_uid in uid_of.items():
        entry = {
            "match_id": match_id,
            "match_uid": match_uid,
            "lag_asian": [],
            "lag_euro": [],
            "absent_asian": [],
            "absent_euro": [],
            "excluded_asian": [],
            "excluded_euro": [],
        }
        for book in RULE_BOOKS:
            for phase in RULE_PHASES:
                for market, label, keys, lag_key, absent_key, excluded_key in (
                    ("asian", "asian", asian_keys, "lag_asian", "absent_asian", "excluded_asian"),
                    ("euro_1x2", "euro", euro_keys, "lag_euro", "absent_euro", "excluded_euro"),
                ):
                    token = f"{book}|{phase}"
                    if (match_id, book, phase) in keys:
                        continue
                    snap = snap_index.get((match_id, book, market, phase))
                    if snap is None:
                        source_absent_n += 1
                        entry[absent_key].append(token)
                        continue
                    reason = classify_snapshot_row(
                        snap,
                        exclude_unverified=True,
                        exclude_placeholder=True,
                        jingcai_only=True,
                        market=market,
                        skip_null_line=True,
                    )
                    if reason:
                        excluded_n += 1
                        entry[excluded_key].append(token)
                        continue
                    item = {
                        "match_id": match_id,
                        "match_uid": match_uid,
                        "jingcai_date": jingcai_date,
                        "book": book,
                        "market": label,
                        "phase": phase,
                        "reason": "missing_rule_row",
                    }
                    lag.append(item)
                    entry[lag_key].append(token)
        if any(entry[key] for key in (
            "lag_asian", "lag_euro", "absent_asian", "absent_euro", "excluded_asian", "excluded_euro",
        )):
            missing_by_match.append(entry)
    lag_n = len(lag)
    return {
        "jingcai_date": jingcai_date,
        "generated_at": now_bj_iso(),
        "tz": "Asia/Shanghai",
        "books": list(RULE_BOOKS),
        "phases": list(RULE_PHASES),
        "projection_enabled": enabled,
        "n_matches": len(matches),
        "lag_n": lag_n,
        "excluded_n": excluded_n,
        "source_absent_n": source_absent_n,
        "ok": (not enabled) or lag_n == 0,
        "lag": lag,
        "missing_by_match": missing_by_match,
    }
