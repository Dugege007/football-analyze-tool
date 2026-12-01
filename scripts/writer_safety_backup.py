#!/usr/bin/python3.12
"""Shared pre-write safety snapshots for live capture, result ingest, and jc-match-rows.

All three writers share /opt/football-data/writer-safety-backups/ and keep only the
newest WRITER_SAFETY_BACKUP_KEEP copies (default 3). Official daily snapshots stay
in /opt/football-data/formal-backups/ and are not touched here.

Copies are taken with sqlite3 mode=ro + Connection.backup(). Never shutil.copy or
cp the live formal database.
"""
from __future__ import annotations

import argparse
import os
import re
import sqlite3
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

TZ = timezone(timedelta(hours=8))
SAFETY_DIR = Path(os.environ.get("WRITER_SAFETY_BACKUP_DIR", "/opt/football-data/writer-safety-backups"))
KEEP_DEFAULT = 3
LOCK_NAME = ".lock"
TAG_RE = re.compile(r"[^A-Za-z0-9._-]+")


def now_cn() -> datetime:
    return datetime.now(TZ).replace(microsecond=0)


def _keep() -> int:
    raw = os.environ.get("WRITER_SAFETY_BACKUP_KEEP", str(KEEP_DEFAULT)).strip()
    try:
        n = int(raw)
    except ValueError:
        n = KEEP_DEFAULT
    return max(1, n)


def _safe_tag(tag: str) -> str:
    t = TAG_RE.sub("-", (tag or "writer").strip())[:40].strip("-")
    return t or "writer"


def _lock_path() -> Path:
    SAFETY_DIR.mkdir(parents=True, exist_ok=True)
    return SAFETY_DIR / LOCK_NAME


def _acquire(lock_file):
    import fcntl
    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)


def _release(lock_file):
    import fcntl
    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def complete_backups(root: Path | None = None) -> list[Path]:
    root = root or SAFETY_DIR
    if not root.exists():
        return []
    files = [p for p in root.glob("app_*.db") if p.is_file() and not p.is_symlink()]
    files.sort(key=lambda p: (p.stat().st_mtime, p.name))
    return files


def prune_writer_safety_backups(keep: int | None = None, root: Path | None = None) -> list[str]:
    """Keep the newest `keep` complete app_*.db files; delete older ones and leftover journals."""
    root = root or SAFETY_DIR
    keep_n = _keep() if keep is None else max(1, int(keep))
    files = complete_backups(root)
    removed: list[str] = []
    # newest last in files; keep the last keep_n
    for p in files[:-keep_n] if keep_n < len(files) else []:
        journal = Path(str(p) + "-journal")
        wal = Path(str(p) + "-wal")
        shm = Path(str(p) + "-shm")
        p.unlink()
        removed.append(str(p))
        for side in (journal, wal, shm):
            if side.exists() and side.is_file() and not side.is_symlink():
                side.unlink()
                removed.append(str(side))
    return removed


def backup_writer_safety(db: str | Path, tag: str = "writer") -> Path:
    db = Path(db)
    if not db.exists() or not db.is_file():
        raise FileNotFoundError(f"source db not found: {db}")
    # Hard refuse to write into formal-backups or replace the live formal file.
    dest_dir = SAFETY_DIR.resolve()
    formal_dir = Path("/opt/football-data/formal-backups").resolve()
    live = Path("/opt/football-data/app_latest.db").resolve()
    if dest_dir == formal_dir or dest_dir == live.parent and dest_dir.name == "formal-backups":
        raise RuntimeError("refusing to use formal-backups as writer safety dir")
    SAFETY_DIR.mkdir(parents=True, exist_ok=True)
    lock_p = _lock_path()
    with open(lock_p, "a+", encoding="utf-8") as lock_file:
        _acquire(lock_file)
        try:
            stamp = now_cn().strftime("%Y%m%dT%H%M%S")
            tag_s = _safe_tag(tag)
            out = SAFETY_DIR / f"app_{stamp}_{tag_s}.db"
            n = 1
            while out.exists():
                out = SAFETY_DIR / f"app_{stamp}_{tag_s}_{n:02d}.db"
                n += 1
            tmp = out.with_suffix(out.suffix + ".tmp")
            if tmp.exists():
                tmp.unlink()
            src = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=60)
            dst = sqlite3.connect(str(tmp))
            try:
                src.backup(dst)
                dst.commit()
            finally:
                dst.close()
                src.close()
            os.chmod(tmp, 0o640)
            tmp.replace(out)
            try:
                os.chmod(out, 0o640)
            except OSError:
                pass
            prune_writer_safety_backups()
            return out
        finally:
            _release(lock_file)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Shared writer safety backup / prune")
    p.add_argument("--db", help="source sqlite database")
    p.add_argument("--tag", default="writer")
    p.add_argument("--prune-only", action="store_true")
    p.add_argument("--keep", type=int, default=None)
    p.add_argument("--dir", default=None, help="override safety dir (default env or /opt/football-data/writer-safety-backups)")
    args = p.parse_args(argv)
    global SAFETY_DIR
    if args.dir:
        SAFETY_DIR = Path(args.dir)
    if args.keep is not None:
        os.environ["WRITER_SAFETY_BACKUP_KEEP"] = str(args.keep)
    if args.prune_only:
        removed = prune_writer_safety_backups()
        print("pruned", len(removed))
        for r in removed:
            print(r)
        return 0
    if not args.db:
        print("--db is required unless --prune-only", file=sys.stderr)
        return 2
    out = backup_writer_safety(args.db, tag=args.tag)
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
