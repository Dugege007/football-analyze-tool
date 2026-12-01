#!/usr/bin/env python3
"""Rescue R-O: fill missed live|rule_1110 opening quotes from the interface opening field.

Never treat closing/current values or hist first ticks as opening.
Writes odds_snapshot point=open, source=5df_live_opening, only when that
match/book/market has no open row yet. Prematch hist timeline segments
(from mid/close as-of) do not count as official opening and do not block
this fill.

Usage (normally called by rescue_worker):
  python scripts/live/asof_backfill_opening_1110.py --date 2026-11-28 --dry-run
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import live_capture as lc  # noqa: E402

TZ = timezone(timedelta(hours=8))
SOURCE = lc.LIVE_1110_OPEN_SOURCE  # 5df_live_opening


def now_cn() -> datetime:
    return datetime.now(TZ)


def iso(ts: datetime | None = None) -> str:
    return (ts or now_cn()).isoformat(timespec="seconds")


def _backup_if_needed(db: Path) -> str | None:
    """Prefer shared writer-safety backups; never copy into live/backups."""
    try:
        root = Path(__file__).resolve().parents[2] / "scripts"
        if str(root) not in sys.path:
            sys.path.insert(0, str(root))
        from writer_safety_backup import backup_writer_safety  # noqa: WPS433
        return str(backup_writer_safety(db, tag="opening1110"))
    except Exception:
        pass
    safety = Path(os.environ.get("WRITER_SAFETY_BACKUP_DIR", "/opt/football-data/writer-safety-backups"))
    if not safety.is_dir():
        return None
    # Fallback used when the shared helper is not on this checkout; still avoid live/backups.
    import sqlite3 as _sqlite3
    stamp = now_cn().strftime("%Y%m%dT%H%M%S")
    out = safety / f"app_{stamp}_opening1110.db"
    src = _sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=60)
    dst = _sqlite3.connect(str(out))
    try:
        src.backup(dst)
        dst.commit()
    finally:
        dst.close()
        src.close()
    return str(out)


def _payload(doc: dict) -> dict:
    payload = doc
    if isinstance(payload, dict):
        for k in ("raw", "response", "payload", "body"):
            inner = payload.get(k)
            if isinstance(inner, dict) and ("data" in inner or "bookmakers" in inner):
                return inner
    return payload


def fetch_fixture_odds(cl, fid: int) -> tuple[int, dict]:
    params = {"bookmakers": ",".join(lc.BOOKS)}
    return cl.get(f"odds_{fid}", f"/fixtures/{fid}/odds", params)


def _annotate(ov: dict, *, fetched_at: str, raw_path: str | None, sha: str | None,
              orientation: str, fixture_id, book_slug, match_uid: str,
              recommend_live_ok: bool, rescue_rule: str) -> dict:
    ex = json.loads(ov["extras_json"])
    ex.update({
        "asof_backfill": True,
        "phase_assign_late": True,
        "recommend_live_ok": bool(recommend_live_ok),
        "rescue_rule": rescue_rule,
        "late_backfill_slot": "live|rule_1110",
        "orientation": orientation,
        "fixture_id": fixture_id,
        "book_slug": book_slug,
        "raw_path": raw_path,
        "raw_sha256": sha,
        "match_uid": match_uid,
        "fetched_at": fetched_at,
        "note": (
            "opening field read during a live|rule_1110 rescue (R-O); "
            "closing/current values and hist first ticks were not written; "
            "the opening time itself is unknown"
        ),
    })
    ov["extras_json"] = json.dumps(ex, ensure_ascii=False, sort_keys=True)
    return ov


def run(D: str, target_keys: list[str], db: Path, dry_run: bool,
        recommend_live_ok: bool | None = None, rescue_rule: str | None = "R-O",
        *, client=None, prefetched: dict[int, dict] | None = None) -> dict:
    """Backfill opening quotes for the given live|rule_1110 target keys.

    `prefetched` maps fixture_id → already-fetched API document (tests / ops reuse).
    `client` if provided must expose get(name, path, params).
    """
    report = {
        "schema": "asof_backfill_opening_1110_v1",
        "jingcai_date": D,
        "dry_run": dry_run,
        "db": str(db),
        "started_at": iso(),
        "targets": [],
        "written": 0,
        "backup": None,
    }
    plan = lc.load_plan(D) or {}
    plan_by_uid = {m["match_uid"]: m for m in plan.get("matches") or []}
    plan_tgts = {t["target_key"]: t for t in plan.get("targets") or []}

    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True) if dry_run else sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    wrote_any = False
    cl = client
    try:
        pending_inserts: list[dict] = []
        for tk in target_keys:
            trep = {"target_key": tk, "target_status": None, "written": 0, "already_present": 0,
                    "no_opening_field": 0, "error": None}
            report["targets"].append(trep)
            tgt = plan_tgts.get(tk) or {}
            uid = tgt.get("match_uid") or ("|".join(tk.split("|")[:2]) if "|" in tk else None)
            if not uid:
                trep["error"] = "bad_target_key"
                trep["target_status"] = "error"
                continue
            pm = plan_by_uid.get(uid)
            mrow = conn.execute("SELECT * FROM matches WHERE match_uid=?", (uid,)).fetchone()
            if not mrow:
                trep["error"] = "no_replica_match"
                trep["target_status"] = "error"
                continue
            if not pm or not pm.get("fixture_id"):
                trep["error"] = "plan_missing_fixture"
                trep["target_status"] = "error"
                continue
            fid = pm["fixture_id"]
            doc = (prefetched or {}).get(fid)
            if doc is None:
                if cl is None:
                    cl = lc.Client()
                code, doc = fetch_fixture_odds(cl, fid)
                if code != 200:
                    trep["error"] = f"http_{code}"
                    trep["target_status"] = "error"
                    continue
            payload = _payload(doc)
            if isinstance(payload, dict) and payload.get("success") is False:
                trep["error"] = "api_success_false"
                trep["target_status"] = "error"
                continue
            fetched = now_cn()
            fake_tgt = {
                "target_key": tk,
                "match_uid": uid,
                "fixture_id": fid,
                "kickoff_at": tgt.get("kickoff_at") or pm.get("kickoff_at"),
                "phase": "live",
                "phase_variant": "rule_1110",
                "channel": "rule",
                "point": "rule_1110",
                "target_at": tgt.get("target_at") or f"{D}T11:10:00+08:00",
                "phase_pending": False,
                "features_ok": True,
                "kickoff_dependent": False,
                "derived_from_placeholder": False,
                "kickoff_rev": None,
                "target_basis": "rule_1110_rescue",
                "catchup": False,
                "phase_assign_late": True,
                "planned_target_at": f"{D}T11:10:00+08:00",
            }
            rows = lc.normalize(payload, fake_tgt, {
                "jc_code": (uid.split("|")[1] if "|" in uid else uid),
                "match_uid": uid,
                "fixture_id": fid,
                "kickoff_at": fake_tgt["kickoff_at"],
                "league": pm.get("league"),
                "home": pm.get("home"),
                "away": pm.get("away"),
                "jingcai_date": D,
                "exception": pm.get("exception"),
            }, fetched, None, None, late=True)
            o = lc.orientation(conn, mrow, pm.get("home"), pm.get("away"))
            reco = recommend_live_ok
            if reco is None:
                reco = lc.recommend_live_ok_default(lc.parse(fake_tgt["kickoff_at"])) if hasattr(lc, "recommend_live_ok_default") else False
                # late opening fills default to recommend off when kickoff is already past +3h
                try:
                    import rescue_queue as rq
                    reco = rq.recommend_live_ok(fake_tgt["kickoff_at"], now=now_cn())
                except Exception:
                    reco = False
            seen = set()
            had_complete = False
            for r in rows:
                rr = lc.flip(r) if o == "swapped" else dict(r)
                rr["orientation"] = o
                rr["_match_id"] = mrow["id"]
                ov = lc.open_fill_vals(rr)
                if ov is None:
                    trep["no_opening_field"] += 1
                    continue
                had_complete = True
                key = (ov["book"], ov["market"])
                if key in seen:
                    continue
                seen.add(key)
                exists = conn.execute(
                    "SELECT 1 FROM odds_snapshot WHERE match_id=? AND book=? AND market=? AND point='open'",
                    (ov["match_id"], ov["book"], ov["market"]),
                ).fetchone()
                if exists:
                    trep["already_present"] += 1
                    continue
                ov = _annotate(
                    ov, fetched_at=rr["fetched_at"], raw_path=rr.get("raw_path"),
                    sha=rr.get("raw_sha256"), orientation=o, fixture_id=fid,
                    book_slug=rr.get("book_slug"), match_uid=uid,
                    recommend_live_ok=bool(reco), rescue_rule=rescue_rule or "R-O",
                )
                pending_inserts.append(ov)
                trep["written"] += 1
            if trep["written"] == 0 and trep["already_present"] == 0 and not had_complete:
                trep["target_status"] = "no_odds"
            elif trep["written"] or trep["already_present"]:
                trep["target_status"] = "asof_backfilled"
            else:
                trep["target_status"] = "no_odds"

        if dry_run:
            report["would_write"] = len(pending_inserts)
            return report
        if pending_inserts:
            report["backup"] = _backup_if_needed(db)
            if conn.in_transaction:
                pass
            # reopen writable if we were already writable
            conn.execute("BEGIN")
            for ov in pending_inserts:
                exists = conn.execute(
                    "SELECT 1 FROM odds_snapshot WHERE match_id=? AND book=? AND market=? AND point='open'",
                    (ov["match_id"], ov["book"], ov["market"]),
                ).fetchone()
                if exists:
                    continue
                cols = list(ov)
                conn.execute(
                    f"INSERT INTO odds_snapshot ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                    [ov[c] for c in cols],
                )
                report["written"] += 1
                wrote_any = True
            conn.commit()
    except Exception:
        if not dry_run:
            try:
                conn.rollback()
            except Exception:
                pass
        raise
    finally:
        conn.close()
    report["finished_at"] = iso()
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--date", required=True)
    ap.add_argument("--target-key", action="append", dest="keys")
    ap.add_argument("--db", default=str(lc.REPLICA_DB) if hasattr(lc, "REPLICA_DB") else None)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    keys = a.keys
    if not keys:
        plan = lc.load_plan(a.date) or {}
        keys = [t["target_key"] for t in plan.get("targets") or []
                if str(t.get("target_key") or "").endswith("|live|rule_1110")]
    rep = run(a.date, keys, Path(a.db), a.dry_run)
    print(json.dumps({
        "ok": True,
        "written": rep.get("written"),
        "would_write": rep.get("would_write"),
        "targets": [{"target_key": t["target_key"], "status": t["target_status"],
                     "written": t["written"], "already_present": t["already_present"],
                     "no_opening_field": t["no_opening_field"], "error": t["error"]}
                    for t in rep.get("targets") or []],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
