"""Read one saved, public competition schedule. Never requests a URL."""
from __future__ import annotations

import base64
import gzip
import hashlib
import re
from datetime import date
from email.utils import parsedate_to_datetime

from app.forecast_lab.schema import BJ, parse, require, timestamp

LIMIT = 16 * 1024 * 1024
WEEK = "一二三四五六日"


def receipt(path, received=None):
    """Accept raw JSON plus an explicit receipt, or a saved HTTP body with clocks."""
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rb") as f:
        data = f.read(LIMIT + 1)
    require(len(data) <= LIMIT, "schedule too large")
    doc = parse(data.decode("utf-8-sig"))
    require(isinstance(doc, dict), "invalid schedule")
    if "body" in doc:
        require(received is None, "cannot override a recorded time")
        received = timestamp(doc["done"])
        require(timestamp(doc["time"]) <= received, "invalid receipt order")
        if doc.get("server"):
            server = parsedate_to_datetime(doc["server"])
            require(server.tzinfo and abs((server - received).total_seconds()) < 180, "clock mismatch")
            received = max(received, server.astimezone(BJ))
        data = base64.b64decode(doc["body"], validate=True)
        require(hashlib.sha256(data).hexdigest() == doc["sha256"], "body checksum mismatch")
        doc = parse(data.decode("utf-8-sig"))
    else:
        received = timestamp(received)
    require(str(doc["errorCode"]) == "0" and doc.get("success", True) is True, "schedule error")
    return doc["value"]["matchInfoList"], received, hashlib.sha256(data).hexdigest()


def _team(item, side):
    value = item.get(side + "TeamId")
    return f"jc:{value}" if value and str(value) != "0" else None


def _event(x):
    day = date.fromisoformat(x["businessDate"])
    code = x["matchNumStr"]
    require(re.fullmatch("周[一二三四五六日][0-9]{3}", code) and int(code[2:]) > 0
            and code[1] == WEEK[day.weekday()] and str(x["matchNum"]) == str(day.weekday()+1) + code[2:]
            and x["matchNumDate"] == day.strftime("%y%m%d"), "schedule day mismatch")
    require(x["matchId"], "missing competition ID")
    ko = timestamp(x["matchDate"] + "T" + x["matchTime"] + "+08:00")
    require(0 <= (ko.date() - day).days <= 1, "kickoff date mismatch")
    return dict(key=f"{day.isoformat()}|{code[1:]}", fixture=f"jc:{x['matchId']}",
                home=_team(x, "home"), away=_team(x, "away"), kickoff=ko.isoformat())


def import_schedule(path, received=None):
    sections, seen, checksum = receipt(path, received)
    rows, prices, omissions = [], [], []
    for section in sections:
        for x in section["subMatchList"]:
            ids = _event(x)
            if x["matchStatus"] != "Selling" or x["isHide"] != 0:
                omissions.append(dict(key=ids["key"], reason="not_selling"))
                continue
            rows.append(dict(ids, day=x["businessDate"], group="schedule", quote=None, result=None,
                             home_name=x.get("homeTeamAllName") or None,
                             away_name=x.get("awayTeamAllName") or None,
                             league=x.get("leagueAbbName") or None))
            for name, market in (("had", "three"), ("hhad", "integer")):
                raw = x.get(name)
                if not raw:
                    continue
                try:
                    updated = timestamp(raw["updateDate"] + "T" + raw["updateTime"] + "+08:00")
                    odds = [float(raw[k]) if raw.get(k) not in (None, "") else None for k in ("h", "d", "a")]
                    line = {}
                    if market == "integer":
                        handicap = float(raw["goalLine"])
                        require(handicap.is_integer(), "non-integer handicap")
                        line["line"] = int(handicap)
                    require(odds.count(None) <= int(market == "three") and all(
                        v is None or 1 < v <= 10000 for v in odds), "invalid quote")
                except (KeyError, ValueError, TypeError, OverflowError):
                    omissions.append(dict(key=ids["key"], reason="invalid_" + name))
                    continue
                prices.append(dict(ids, **line, family="jc", market=market, source="sporttery",
                                   received=seen.isoformat(), published=updated.isoformat(),
                                   digest=checksum, odds=odds))
    return rows, dict(schema="adaptive-sources/1", quotes=prices, results=[]), omissions
