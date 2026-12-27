"""两个预测入口共用追加与重导口径。调用方持有事务；只更新明确重导的同键行。"""
from __future__ import annotations

from app.prediction_evidence import split_rationale


def _content(row: dict) -> tuple:
    reasons, proof = split_rationale(row["rationale_json"])
    proof.pop("reimport", None)
    if proof.get("source") != "csv":
        proof.pop("prediction_at", None)
    # 手动维护的 V3 份数不在 CSV 本次重导的写入范围内。
    amount = (row.get("stake"), row.get("stake_rule")) if proof.get("source") != "csv" else None
    return row["direction"], row["settle_book"], row.get("confidence"), amount, reasons, proof


def save_predictions(conn, key: str, rows: list[dict], *, reimport: bool, dry_run: bool) -> dict:
    existing = {r["match_id"]: dict(r) for r in conn.execute(
        "SELECT * FROM predictions WHERE strategy=?", (key,))}
    seen = {}
    conflicts = set()
    report = dict(inserted=0, skipped=0, reimported=0, duplicate_inputs=0, existing=0)
    for row in rows:
        mid = row["match_id"]
        if row["strategy"] != key:
            raise ValueError("方案编号不符")
        if mid in seen:
            report["duplicate_inputs"] += 1
            report["skipped"] += 1
            if _content(seen[mid]) != _content(row):
                conflicts.add(mid)
            continue
        seen[mid] = row
        old = existing.get(mid)
        report["existing"] += int(old is not None)
        if old and _content(old) != _content(row):
            conflicts.add(mid)
        if old and not reimport:
            report["skipped"] += 1
            continue
        report["reimported" if old else "inserted"] += 1
        if dry_run:
            continue
        # V3 沿用人工份数，影子沿用自己的份数与规则。重导不更换行号。
        cols = ["direction", "settle_book", "rationale_json"]
        cols += ["stake", "stake_rule"] if "stake" in row else ["confidence"]
        values = [row[c] for c in cols]
        if old:
            setters = ", ".join(c + "=?" for c in cols)
            conn.execute(f"UPDATE predictions SET {setters}, produced_at=datetime('now') WHERE id=?",
                         [*values, old["id"]])
        else:
            conn.execute(f"INSERT INTO predictions (match_id, strategy, {', '.join(cols)}) "
                         f"VALUES (?, ?, {','.join('?' for _ in cols)})", [mid, key, *values])
    return {**report, "conflicts": len(conflicts), "conflict_ids": sorted(conflicts)}
