#!/usr/bin/env python3
"""5DF（及其它同类源）中断旗标的读写工具。

只根据已经拿到的 /v1/status 探测结果（或手工命令）更新状态，不另打赔率、清单、
history 等业务接口。真正开跑补采不在本工具范围内。

默认路径（可用环境变量或命令行覆盖）：
  /opt/football-data/ops/status/source_outage.json
  /opt/football-data/ops/logs/source_outage.jsonl

属主约定：文件必须是 football:football。以 root 写入后会尝试 chown；
没有 football 用户（例如单测）则跳过。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

TZ = timezone(timedelta(hours=8))
SCHEMA = "source_outage/v1"
SOURCE_DEFAULT = "5df"
MODES = ("ok", "outage", "quota_exhausted", "manual_hold")
AUTH_REASONS = frozenset({"auth_failed", "plan_insufficient"})
QUOTA_REASONS = frozenset({"quota_exhausted"})
AUTH_ERROR_CODES = frozenset({
    "invalid_api_key", "expired_api_key", "missing_api_key", "authentication_error",
})
PLAN_ERROR_CODES = frozenset({"insufficient_plan"})
FAIL_STREAK_TO_OUTAGE = 2
DEFAULT_STATUS = Path("/opt/football-data/ops/status/source_outage.json")
DEFAULT_LOG = Path("/opt/football-data/ops/logs/source_outage.jsonl")
OWNER_NAME = "football"
FILE_MODE = 0o644

# 非自动清掉中断。本轮默认即使连续探测成功也只写 recovery_candidate。
AUTO_CLEAR = False


def now_cn() -> datetime:
    return datetime.now(TZ)


def iso(dt: datetime | None = None) -> str:
    return (dt or now_cn()).astimezone(TZ).isoformat(timespec="seconds")


def status_path() -> Path:
    raw = os.environ.get("SOURCE_OUTAGE_PATH", "").strip()
    return Path(raw) if raw else DEFAULT_STATUS


def log_path() -> Path:
    raw = os.environ.get("SOURCE_OUTAGE_LOG", "").strip()
    return Path(raw) if raw else DEFAULT_LOG


def empty_doc(*, source: str = SOURCE_DEFAULT, mode: str = "ok") -> dict[str, Any]:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    ts = iso()
    return {
        "schema": SCHEMA,
        "source": source,
        "mode": mode,
        "reason": None,
        "http": None,
        "error_code": None,
        "started_at": None if mode == "ok" else ts,
        "updated_at": ts,
        "ended_at": None,
        "set_by": None,
        "cleared_by": None,
        "notes": "",
        "fail_streak": 0,
        "fail_kind": None,
        "recovery_ok_streak": 0,
        "recovery_candidate_at": None,
        "last_probe": None,
    }


def load_doc(path: Path | None = None) -> dict[str, Any] | None:
    p = path or status_path()
    try:
        if not p.is_file():
            return None
    except PermissionError as exc:
        raise PermissionError(
            f"无法读取 {p}：目录权限不允许当前用户进入（目录组应为 football 且组可进入）"
        ) from exc
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("source_outage.json is not an object")
    return data


def _football_ids() -> tuple[int, int] | None:
    """返回 football 用户的 uid/gid；没有该用户则返回 None。"""
    try:
        import grp
        import pwd
        u = pwd.getpwnam(OWNER_NAME)
        try:
            gid = grp.getgrnam(OWNER_NAME).gr_gid
        except KeyError:
            gid = u.pw_gid
        return u.pw_uid, gid
    except KeyError:
        return None


def ensure_dir_accessible(path: Path) -> None:
    """目录必须让 football 组成员能进入并写文件。

    现网 /ops/status、/ops/logs 原先是 750 root:root，只 chown 文件不够。
    以 root 建目录或写文件时，把目录组改为 football 并补上组 rwx；
    不把目录属主从 root 改走，以免影响同目录里 root 写的巡检快照。
    """
    path.mkdir(parents=True, exist_ok=True)
    if os.geteuid() != 0:
        return
    ids = _football_ids()
    if not ids:
        return
    _uid, gid = ids
    try:
        st = path.stat()
        os.chown(path, st.st_uid, gid)
        os.chmod(path, st.st_mode | 0o070)
    except OSError:
        return


def _ensure_parent(path: Path) -> None:
    ensure_dir_accessible(path.parent)


def ensure_owner(path: Path) -> None:
    """若当前是 root 且系统有 football 用户，则把属主改回 football:football。"""
    ids = _football_ids()
    if not ids or os.geteuid() != 0:
        return
    try:
        os.chown(path, ids[0], ids[1])
    except OSError:
        return


def atomic_write(path: Path, text: str, *, mode: int = FILE_MODE) -> None:
    _ensure_parent(path)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            if not text.endswith("\n"):
                fh.write("\n")
        os.chmod(tmp, mode)
        tmp.replace(path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    ensure_owner(path)


def append_log(event: dict[str, Any], path: Path | None = None) -> None:
    p = path or log_path()
    _ensure_parent(p)
    line = json.dumps(event, ensure_ascii=False)
    existed = p.exists()
    with p.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    if not existed:
        os.chmod(p, mode=0o644)
    ensure_owner(p)


def save_doc(doc: dict[str, Any], path: Path | None = None, *, event: str = "write",
             log: Path | None = None) -> dict[str, Any]:
    p = path or status_path()
    doc = dict(doc)
    doc["schema"] = SCHEMA
    doc["updated_at"] = iso()
    atomic_write(p, json.dumps(doc, ensure_ascii=False, indent=2))
    append_log({
        "at": doc["updated_at"],
        "event": event,
        "mode": doc.get("mode"),
        "reason": doc.get("reason"),
        "http": doc.get("http"),
        "error_code": doc.get("error_code"),
        "set_by": doc.get("set_by"),
        "cleared_by": doc.get("cleared_by"),
        "path": str(p),
    }, path=log)
    return doc


def is_outage_mode(mode: str | None) -> bool:
    return mode in ("outage", "quota_exhausted", "manual_hold")


def _error_code_from(rec: dict[str, Any]) -> str | None:
    for key in ("error_code", "code", "error"):
        val = rec.get(key)
        if isinstance(val, dict):
            code = val.get("code") or val.get("type")
            if code:
                return str(code)
            continue
        if isinstance(val, str) and val and val not in ("check_failed",):
            # 不要把整段异常当错误码
            if len(val) <= 80 and " " not in val.strip():
                return val.strip()
    return None


def classify_probe(rec: dict[str, Any] | None) -> dict[str, Any]:
    """把额度探测里的 5DF 记录分类成一种原因，不调接口。"""
    rec = rec or {}
    http = rec.get("http")
    try:
        http_i = int(http) if http is not None else None
    except (TypeError, ValueError):
        http_i = None
    code = _error_code_from(rec)
    ok = rec.get("ok") is True and http_i == 200
    out = {
        "ok": bool(ok),
        "http": http_i,
        "error_code": code,
        "reason": None,
        "kind": "ok" if ok else "other",
    }
    if rec.get("auth_failed") or http_i == 401 or (code in AUTH_ERROR_CODES):
        out.update(kind="auth_failed", reason="auth_failed", ok=False)
        return out
    if http_i == 403 or (code in PLAN_ERROR_CODES) or rec.get("plan_insufficient"):
        # 403 在官方文档里主要是 insufficient_plan；没有更细码时也按掉档处理
        out.update(kind="plan_insufficient", reason="plan_insufficient", ok=False)
        if not out.get("error_code"):
            out["error_code"] = "insufficient_plan" if http_i == 403 else code
        return out
    if http_i == 429 or rec.get("quota_exhausted"):
        out.update(kind="quota_exhausted", reason="quota_exhausted", ok=False)
        return out
    # 日额度触底（不是每分钟 40 次那种短窗口 remaining）
    window = rec.get("window_kind")
    rem = rec.get("daily_remaining", rec.get("remaining") if window == "daily" else None)
    if isinstance(rem, int) and rem <= 0 and window == "daily":
        out.update(kind="quota_exhausted", reason="quota_exhausted", ok=False)
        return out
    if ok:
        return out
    if http_i is None and rec.get("error"):
        out.update(kind="network_error", reason=None)
        return out
    out.update(kind="other", reason=None)
    return out


def apply_probe(doc: dict[str, Any] | None, rec: dict[str, Any], *, set_by: str = "quota_alert_auto") -> dict[str, Any]:
    """按一次探测结果更新文档。本轮默认不会自动把中断清回 ok。"""
    base = dict(doc or empty_doc())
    classified = classify_probe(rec)
    ts = iso()
    probe = {
        "at": ts,
        "http": classified.get("http"),
        "error_code": classified.get("error_code"),
        "ok": classified.get("ok"),
        "kind": classified.get("kind"),
        "plan": rec.get("plan"),
    }
    base["last_probe"] = probe
    base["http"] = classified.get("http")
    if classified.get("error_code"):
        base["error_code"] = classified.get("error_code")
    kind = classified["kind"]
    mode = base.get("mode") or "ok"

    if kind in ("auth_failed", "plan_insufficient", "quota_exhausted"):
        prev_kind = base.get("fail_kind")
        streak = int(base.get("fail_streak") or 0)
        streak = streak + 1 if prev_kind == kind else 1
        base["fail_streak"] = streak
        base["fail_kind"] = kind
        base["recovery_ok_streak"] = 0
        # 仍在中断中时刷新原因，但不改 started_at；manual_hold 保持人工模式
        if mode == "manual_hold":
            if classified.get("reason"):
                base["reason"] = classified["reason"]
            return base
        if mode in ("outage", "quota_exhausted"):
            if classified.get("reason"):
                base["reason"] = classified["reason"]
            if kind in AUTH_REASONS:
                base["mode"] = "outage"
            return base
        # mode == ok：连续两次才进入中断
        if streak >= FAIL_STREAK_TO_OUTAGE:
            new_mode = "quota_exhausted" if kind == "quota_exhausted" else "outage"
            base["mode"] = new_mode
            base["reason"] = classified.get("reason")
            base["started_at"] = ts
            base["ended_at"] = None
            base["set_by"] = set_by
            base["cleared_by"] = None
            base["recovery_candidate_at"] = None
        return base

    # 成功或其它瞬时错误：不算鉴权失败连击
    if kind == "ok":
        base["fail_streak"] = 0
        base["fail_kind"] = None
        if is_outage_mode(mode):
            streak = int(base.get("recovery_ok_streak") or 0) + 1
            base["recovery_ok_streak"] = streak
            if not base.get("recovery_candidate_at"):
                base["recovery_candidate_at"] = ts
            if AUTO_CLEAR and streak >= 2 and mode != "manual_hold":
                base["mode"] = "ok"
                base["ended_at"] = ts
                base["cleared_by"] = set_by
                base["reason"] = None
        else:
            base["recovery_ok_streak"] = 0
            base["recovery_candidate_at"] = None
        return base

    # 网络抖动：不增加失败连击，也不当恢复
    return base


def apply_from_quota_latest(latest: dict[str, Any], doc: dict[str, Any] | None, *, set_by: str = "quota_alert_auto") -> dict[str, Any]:
    rec = {}
    providers = latest.get("providers") or []
    if isinstance(providers, list):
        for item in providers:
            if isinstance(item, dict) and item.get("provider") in ("5dollar", "5df", "fivedollar"):
                rec = item
                break
    elif isinstance(providers, dict):
        rec = providers.get("5dollar") or providers.get("5df") or {}
    if not rec:
        # 没有 5DF 记录时不改模式，只记一笔
        base = dict(doc or empty_doc())
        base["last_probe"] = {"at": iso(), "ok": None, "kind": "missing_provider"}
        return base
    return apply_probe(doc, rec, set_by=set_by)


def set_mode(doc: dict[str, Any] | None, mode: str, *, set_by: str, reason: str | None = None,
             notes: str | None = None, cleared_by: str | None = None,
             http: int | None = None, error_code: str | None = None) -> dict[str, Any]:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    base = dict(doc or empty_doc())
    ts = iso()
    prev = base.get("mode")
    base["mode"] = mode
    if reason is not None:
        base["reason"] = reason
    if notes is not None:
        base["notes"] = notes
    if http is not None:
        base["http"] = http
    if error_code is not None:
        base["error_code"] = error_code
    if mode == "ok":
        if prev and prev != "ok":
            base["ended_at"] = ts
            base["cleared_by"] = cleared_by or set_by
        base["fail_streak"] = 0
        base["fail_kind"] = None
        base["recovery_ok_streak"] = 0
        base["recovery_candidate_at"] = None
        if not base.get("ended_at") and prev == "ok":
            pass
    else:
        if prev == "ok" or not base.get("started_at"):
            base["started_at"] = ts
        base["ended_at"] = None
        base["set_by"] = set_by
        base["cleared_by"] = None
        base["recovery_candidate_at"] = None
        base["recovery_ok_streak"] = 0
    return base


def extract_5df_from_quota_file(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("quota_latest.json is not an object")
    return data


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="读写 5DF 中断旗标（不打业务接口）")
    ap.add_argument("--status-path", default=None)
    ap.add_argument("--log-path", default=None)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show", help="打印当前状态文件")
    p_init = sub.add_parser("init", help="若文件不存在则写入初始状态")
    p_init.add_argument("--mode", default="ok", choices=MODES)
    p_init.add_argument("--set-by", default="p0_install")
    p_init.add_argument("--notes", default="")
    p_init.add_argument("--force", action="store_true", help="已有文件也覆盖")
    p_set = sub.add_parser("set-mode", help="人工设置模式")
    p_set.add_argument("mode", choices=MODES)
    p_set.add_argument("--set-by", required=True)
    p_set.add_argument("--reason", default=None)
    p_set.add_argument("--notes", default=None)
    p_set.add_argument("--http", type=int, default=None)
    p_set.add_argument("--error-code", default=None)
    p_clear = sub.add_parser("clear", help="人工清回 ok（本工具不会自动清）")
    p_clear.add_argument("--cleared-by", required=True)
    p_clear.add_argument("--notes", default=None)
    p_app = sub.add_parser("apply-from-file", help="读取已有 quota_latest.json，不另打接口")
    p_app.add_argument("quota_latest")
    p_app.add_argument("--set-by", default="quota_alert_auto")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    path = Path(args.status_path) if args.status_path else status_path()
    log = Path(args.log_path) if args.log_path else log_path()
    if args.cmd == "show":
        doc = load_doc(path)
        if doc is None:
            print(json.dumps({"exists": False, "path": str(path)}, ensure_ascii=False))
            return 1
        print(json.dumps(doc, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "init":
        existing = load_doc(path)
        if existing is not None and not args.force:
            print(json.dumps({"ok": True, "action": "unchanged", "path": str(path), "mode": existing.get("mode")}, ensure_ascii=False))
            return 0
        doc = empty_doc(mode=args.mode)
        doc["set_by"] = args.set_by
        doc["notes"] = args.notes or ""
        if args.mode == "ok":
            doc["started_at"] = None
        save_doc(doc, path, event="init", log=log)
        print(json.dumps({"ok": True, "action": "init", "path": str(path), "mode": doc["mode"]}, ensure_ascii=False))
        return 0
    current = load_doc(path)
    if args.cmd == "set-mode":
        doc = set_mode(current, args.mode, set_by=args.set_by, reason=args.reason,
                       notes=args.notes, http=args.http, error_code=args.error_code)
        save_doc(doc, path, event="set-mode", log=log)
        print(json.dumps({"ok": True, "action": "set-mode", "mode": doc["mode"], "path": str(path)}, ensure_ascii=False))
        return 0
    if args.cmd == "clear":
        doc = set_mode(current, "ok", set_by=args.cleared_by, cleared_by=args.cleared_by, notes=args.notes)
        save_doc(doc, path, event="clear", log=log)
        print(json.dumps({"ok": True, "action": "clear", "mode": "ok", "path": str(path)}, ensure_ascii=False))
        return 0
    if args.cmd == "apply-from-file":
        latest = extract_5df_from_quota_file(Path(args.quota_latest))
        doc = apply_from_quota_latest(latest, current, set_by=args.set_by)
        save_doc(doc, path, event="apply-from-file", log=log)
        print(json.dumps({
            "ok": True,
            "action": "apply-from-file",
            "mode": doc.get("mode"),
            "reason": doc.get("reason"),
            "fail_streak": doc.get("fail_streak"),
            "recovery_candidate_at": doc.get("recovery_candidate_at"),
            "path": str(path),
        }, ensure_ascii=False))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
