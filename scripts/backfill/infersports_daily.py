#!/usr/bin/env python3
"""InferSports daily finished-event paging + odds/batch(macau,crown).
Local day = UTC+8. Marks stale whenever /health is degraded or feed_live false.
Usage: infersports_daily.py [--days YYYY-MM-DD ...] (default: local yesterday + any undone gap days since 2026-09-15)
同一目标竞彩日累计满 3 个不同的有效空采日后写入 state.abandoned，不再进入默认缺口；不写入 state.done。
"""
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

import json, os, sys, time, datetime as dt, urllib.request, urllib.error
from infersports_quota import period_used, reserve_reached
BASE = "https://api.infersports.dev"
KEY = os.environ.get("INFERSPORTS_API_KEY", "").strip()
if not KEY:
    raise SystemExit("缺少 INFERSPORTS_API_KEY：请在仓库根 .env 中填写（见 config.example.env / docs/SENSITIVE.md）")
ROOT = str(_ODDS_DATA_DIR / "backfill")
RAW = f"{ROOT}/raw/infersports/daily"
MERGED = f"{ROOT}/merged/infersports_daily"
STATE = f"{ROOT}/logs/infersports_daily_state.json"
RUNS = f"{ROOT}/logs/infersports_daily_runs.jsonl"
TZ = dt.timezone(dt.timedelta(hours=8))
# 每日调用上限与预留量取决于你自己的 InferSports 账户（见 config.example.env）。
# /v1/usage 的 usage.requests 是累计值，判断预留时必须换成当日/本期用量。
DAILY_LIMIT = int(os.environ.get("INFERSPORTS_DAILY_LIMIT", "1000"))
RESERVE = int(os.environ.get("INFERSPORTS_DAILY_RESERVE", "100"))
GAP_START = dt.date(2026, 9, 15)
# 用户口径：同一目标竞彩日，实际执行 do_day 且 finished==0，记为一个有效失败；
# 尝试日取本次任务的北京时间日历日，同一目标日下去重。额度预留跳过（skipped: reserve）
# 不是有效失败，不计入，也不清掉已有计数。
# 不同有效失败日累计满该阈值后写入 state.abandoned，默认缺口不再拉取，昨天也不再强行尝试。
# 不要求这些尝试日在日历上相邻：中间若有预留跳过或任务未跑，已累计的有效失败日仍然保留。
# 这就是「连续 3 个有效日拉数为空就停试」。停试不写入 state.done。
# 成功采到仍写 done，并清掉该目标日的 empty_attempts。
# 环境变量 INFERSPORTS_EMPTY_ABANDON_AFTER 为正整数时覆盖默认阈值。
EMPTY_ABANDON_AFTER = 3
calls = 0

def beijing_now():
    return dt.datetime.now(TZ)

def abandon_threshold():
    """有效空采停试阈值。未设置或不是正整数时用 EMPTY_ABANDON_AFTER。"""
    raw = os.environ.get("INFERSPORTS_EMPTY_ABANDON_AFTER", "").strip()
    if not raw:
        return EMPTY_ABANDON_AFTER
    try:
        value = int(raw)
    except ValueError:
        return EMPTY_ABANDON_AFTER
    return value if value >= 1 else EMPTY_ABANDON_AFTER

def abandon_reason_for(threshold):
    return f"abandoned_empty_{int(threshold)}_effective_days"

def req(path, body=None):
    global calls
    for attempt in range(4):
        r = urllib.request.Request(BASE + path, data=json.dumps(body).encode() if body else None,
            headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"},
            method="POST" if body else "GET")
        try:
            calls += 1
            with urllib.request.urlopen(r, timeout=30) as resp:
                rem = resp.headers.get("x-ratelimit-remaining")
                data = json.load(resp)
            if rem and rem.isdigit() and int(rem) < 5: time.sleep(5)
            else: time.sleep(1.1)
            return data
        except urllib.error.HTTPError as e:
            if e.code == 429:
                if (e.headers.get("X-RateLimit-Scope") or "").lower() == "daily":
                    raise SystemExit("daily quota hit")
                time.sleep(int(e.headers.get("Retry-After") or 10)); continue
            if e.code >= 500: time.sleep(5 * (attempt + 1)); continue
            raise
    raise RuntimeError(f"failed {path}")

def page_events(utc_date):
    out, cur = [], None
    while True:
        p = f"/v1/events?sport=football&date={utc_date}&limit=100" + (f"&cursor={cur}" if cur else "")
        d = req(p); out += d.get("data", [])
        cur = (d.get("page") or {}).get("next_cursor")
        if not cur: return out

def hk(dec):
    return round(dec - 1, 3) if dec and dec > 1 else None

def pick(quotes, book, market):
    qs = [q for q in quotes if q["bookmaker"] == book and q["market_type"] == market and q.get("period") == "full_time"]
    live = [q for q in qs if q.get("status") == "open" and all((v or 0) > 1 for v in q["prices"].values())]
    if not live:
        live = [q for q in qs if all((v or 0) > 1 for v in q["prices"].values())]  # suspended but kept last prices
    if not live: return None
    # main line: most balanced prices
    q = min(live, key=lambda q: abs(max(q["prices"].values()) - min(q["prices"].values())))
    return q

def to_record(ev, od, stale_feed, health):
    st = dt.datetime.fromisoformat(ev["scheduled_at"].replace("Z", "+00:00")).astimezone(TZ)
    quotes = (od or {}).get("odds", []) or []
    asian, totals, euro = {}, {}, {}
    for b in ("macau", "crown"):
        a = pick(quotes, b, "asian_handicap"); t = pick(quotes, b, "totals"); x = pick(quotes, b, "1x2")
        asian[b] = {"close": {"home_water": hk(a["prices"]["home"]), "handicap": a["line"], "away_water": hk(a["prices"]["away"]),
                              "status": a["status"], "as_of": a.get("as_of")} if a else None}
        totals[b] = {"close": {"over_water": hk(t["prices"]["over"]), "line": t["line"], "under_water": hk(t["prices"]["under"]),
                               "status": t["status"], "as_of": t.get("as_of")} if t else None}
        euro[b] = {"close": {"home": x["prices"]["home"], "draw": x["prices"]["draw"], "away": x["prices"]["away"],
                             "status": x["status"], "as_of": x.get("as_of")} if x else None}
    wd = "一二三四五六日"[st.weekday()]
    return {
        "match": {"date": st.date().isoformat(), "weekday": wd, "jc": None,
                  "competition": {"name": (ev.get("league") or {}).get("name") if isinstance(ev.get("league"), dict) else ev.get("league"), "type": None, "stage": None},
                  "kickoff_hour": st.hour, "kickoff_local": st.strftime("%Y-%m-%d %H:%M"),
                  "teams": {"home": (ev.get("home_team") or {}).get("name") if isinstance(ev.get("home_team"), dict) else ev.get("home_team"),
                            "away": (ev.get("away_team") or {}).get("name") if isinstance(ev.get("away_team"), dict) else ev.get("away_team")}},
        "result": {"home_goals": None, "away_goals": None, "total_goals": None, "wdl": None},
        "odds": {"asian": asian, "totals": totals, "euro_1x2": euro},
        "meta": {"source": "infersports", "scope": "extra", "event_id": ev["id"], "scheduled_at": ev["scheduled_at"],
                 "event_status": ev.get("status"), "as_of": (od or {}).get("as_of"),
                 "stale": bool(stale_feed or (od or {}).get("stale", True)),
                 "feed_status": health.get("status"), "feed_live": health.get("feed_live"), "feed_as_of": health.get("as_of"),
                 "not_for_closing_production": True, "result_missing": True, "jingcai_fields": "null_not_invented",
                 "water_scale": "hk_water_from_decimal", "collected_at": dt.datetime.now(TZ).isoformat(), "uid": f"is_{ev['id']}"}}

def should_mark_done(day_result):
    """空采或因额度预留跳过的日子不能记入 state.done。"""
    if not isinstance(day_result, dict):
        return False
    if day_result.get("skipped"):
        return False
    if not day_result.get("finished"):
        return False
    return True


def _date_list(values):
    """保留 ISO 日期字符串，去重后按日期排序。"""
    found = []
    if not isinstance(values, list):
        return found
    for item in values:
        if isinstance(item, str) and item not in found:
            found.append(item)
    return sorted(found)


def note_empty_attempt(state, target_iso, attempt_iso, at_iso):
    """记下一次 finished==0 的有效失败。满阈值则写入 abandoned，不写 done。

    attempt_iso 是北京时间日历日。同一尝试日只保留一次。预留跳过不得调用本函数。
    返回要合并进运行结果的字段。
    """
    attempts = state.get("empty_attempts")
    if not isinstance(attempts, dict):
        attempts = {}
        state["empty_attempts"] = attempts
    days = _date_list(attempts.get(target_iso))
    if attempt_iso not in days:
        days.append(attempt_iso)
        days = sorted(days)
    attempts[target_iso] = days
    threshold = abandon_threshold()
    if len(days) >= threshold:
        reason = abandon_reason_for(threshold)
        abandoned = state.get("abandoned")
        if not isinstance(abandoned, dict):
            abandoned = {}
            state["abandoned"] = abandoned
        abandoned[target_iso] = {
            "reason": reason,
            "attempt_days": list(days),
            "at": at_iso,
        }
        return {
            "not_marked_done": reason,
            "abandoned": True,
            "abandon_reason": reason,
            "empty_attempt_days": list(days),
        }
    return {
        "not_marked_done": "empty_events",
        "empty_attempt_days": list(days),
        "empty_attempt_count": len(days),
    }


def clear_empty_attempts(state, target_iso):
    """成功采到后清掉该目标日的空采计数。不改写 abandoned；停试日在拉取前就被跳过。"""
    attempts = state.get("empty_attempts")
    if isinstance(attempts, dict):
        attempts.pop(target_iso, None)


def abandoned_record(state, target_iso):
    abandoned = state.get("abandoned")
    if not isinstance(abandoned, dict):
        return None
    record = abandoned.get(target_iso)
    return record if isinstance(record, dict) else None


def select_default_days(state, yday):
    """默认拉取日：自 GAP_START 至昨天的未完成缺口，外加昨天。

    昨天沿用改前规则，即使已经写入 done 也仍进入列表，次日早上会再拉一次。
    已写入 abandoned 的目标日与 done 一样不再进入列表；昨天若已停试，也不再强行尝试。
    """
    done = state.get("done") if isinstance(state.get("done"), dict) else {}
    abandoned = state.get("abandoned") if isinstance(state.get("abandoned"), dict) else {}
    if yday < GAP_START:
        return []
    span = [GAP_START + dt.timedelta(days=i) for i in range((yday - GAP_START).days + 1)]
    selected = []
    for day in span:
        key = day.isoformat()
        if key in abandoned:
            continue
        if day == yday or key not in done:
            selected.append(day)
    return selected


def load_state():
    if not os.path.exists(STATE):
        return {"done": {}}
    with open(STATE, encoding="utf-8") as fh:
        state = json.load(fh)
    if not isinstance(state, dict):
        return {"done": {}}
    if not isinstance(state.get("done"), dict):
        state["done"] = {}
    return state


def save_state(state):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=1)


def append_run(run):
    os.makedirs(os.path.dirname(RUNS), exist_ok=True)
    with open(RUNS, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(run, ensure_ascii=False) + "\n")


def _write_day_json(path, payload, *, empty, indent=None):
    # 昨天即使已成功也会重拉。空采时只允许新建文件，不能把上次的有效数据清空。
    try:
        fh = open(path, "x" if empty else "w")
    except FileExistsError:
        if empty:
            return
        raise
    with fh:
        json.dump(payload, fh, ensure_ascii=False, indent=indent)


def do_day(local_day, health, stale_feed):
    lo = dt.datetime.combine(local_day, dt.time(0), TZ); hi = lo + dt.timedelta(days=1)
    evs = {}
    for ud in {lo.astimezone(dt.timezone.utc).date(), (hi - dt.timedelta(seconds=1)).astimezone(dt.timezone.utc).date()}:
        for e in page_events(ud.isoformat()):
            t = dt.datetime.fromisoformat(e["scheduled_at"].replace("Z", "+00:00"))
            if lo <= t < hi and e.get("status") == "finished": evs[e["id"]] = e
    ids = sorted(evs); batches = []
    for i in range(0, len(ids), 20):
        batches.append(req("/v1/odds/batch", {"event_ids": ids[i:i+20], "bookmakers": "macau,crown", "markets": "1x2,asian_handicap,totals"}))
    os.makedirs(f"{RAW}/{local_day}", exist_ok=True); os.makedirs(MERGED, exist_ok=True)
    _write_day_json(f"{RAW}/{local_day}/events_finished.json", {"health": health, "events": list(evs.values())}, empty=not ids)
    _write_day_json(f"{RAW}/{local_day}/odds_batch.json", batches, empty=not ids)
    odds = {}
    for b in batches:
        for item in b.get("data", []): odds[item["event_id"]] = item.get("odds")
    recs = [to_record(evs[i], odds.get(i), stale_feed, health) for i in ids]
    recs.sort(key=lambda r: (r["meta"]["scheduled_at"], r["meta"]["event_id"]))
    _write_day_json(f"{MERGED}/{local_day}.json", recs, empty=not ids, indent=1)
    usable = sum(1 for r in recs if any((r["odds"]["asian"][b]["close"] or {}).get("handicap") is not None for b in ("macau", "crown")))
    open_q = sum(1 for r in recs if any((r["odds"][m][b]["close"] or {}).get("status") == "open" for m in ("asian", "totals", "euro_1x2") for b in ("macau", "crown")))
    return {"day": local_day.isoformat(), "finished": len(recs), "with_ah_price": usable, "with_open_quote": open_q, "batches": len(batches)}

def main():
    health = req("/health"); usage = req("/v1/usage")
    stale_feed = health.get("status") != "ok" or not health.get("feed_live") or health.get("as_of_stale")
    state = load_state()
    now = beijing_now()
    today = now.date(); yday = today - dt.timedelta(days=1)
    attempt_iso = today.isoformat()
    if len(sys.argv) > 2 and sys.argv[1] == "--days":
        days = [dt.date.fromisoformat(x) for x in sys.argv[2:]]
    else:
        days = select_default_days(state, yday)
    res = []
    used0 = (usage.get("usage") or {}).get("requests", 0)
    calls_at_fetch = calls
    period0, quota_source = period_used(usage, state, today, calls_at_fetch)
    save_state(state)  # keep the local-day usage snapshot even if we later skip
    for d in days:
        key = d.isoformat()
        # 已停试的日子不再请求。默认列表已经排除；这里再挡一次，避免 --days 或列表回归把额度打空。
        record = abandoned_record(state, key)
        if record is not None:
            reason = record.get("reason") or abandon_reason_for(abandon_threshold())
            res.append({
                "day": key,
                "skipped": "abandoned",
                "not_marked_done": reason,
                "abandon_reason": reason,
            })
            continue
        extra = calls - calls_at_fetch
        if reserve_reached(period0, extra, DAILY_LIMIT, RESERVE):
            res.append({"day": key, "skipped": "reserve"}); break
        r = do_day(d, health, stale_feed)
        # /v1/events 目前几乎只保留当天，次日 09:05 拉昨天常得到 finished=0。
        # 空采不得写入 state.done。finished==0 按北京时间日历日去重累计，满阈值写入 abandoned。
        # 预留跳过在上面就已经结束，不会记成有效失败。
        if not should_mark_done(r):
            if r.get("finished") == 0 and not r.get("skipped"):
                r = {**r, **note_empty_attempt(state, key, attempt_iso, now.isoformat())}
            else:
                r = {**r, "not_marked_done": "empty_events" if r.get("finished") == 0 else r.get("skipped")}
            res.append(r)
            save_state(state)  # 空采计数也按日落盘，超时后不丢已累计的有效失败日
            continue
        clear_empty_attempts(state, key)
        res.append(r)
        state["done"][key] = {**r, "stale": bool(stale_feed), "feed_as_of": health.get("as_of"), "at": beijing_now().isoformat()}
        save_state(state)  # save per day so a timeout keeps progress
    prev = state.get("last_health")
    state["last_health"] = {"status": health.get("status"), "feed_live": health.get("feed_live"), "as_of": health.get("as_of"), "as_of_stale": health.get("as_of_stale")}
    save_state(state)
    run = {"at": beijing_now().isoformat(), "health": state["last_health"], "prev_health": prev, "stale": bool(stale_feed),
           "calls": calls, "usage_before": used0, "period_used_before": period0, "quota_source": quota_source,
           "daily_limit": DAILY_LIMIT, "reserve": RESERVE, "days": res}
    append_run(run)
    print(json.dumps(run, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
