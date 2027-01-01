"""Read a journal without re-running any forecast."""
from datetime import datetime

from . import VERSION
from .engine import target
from .evaluation import evaluate
from .probability import score
from .schema import BJ, require, timestamp


def report(lab, as_of=None):
    as_of = as_of or datetime.now(BJ)
    require(as_of.utcoffset() is not None, "timezone required")
    as_of = as_of.astimezone(BJ)
    rows = []
    days = []
    for event, checksum in lab.seals.values():
        if lab.mode == "live":
            if timestamp(event["saved"]) >= as_of:
                continue
        elif (timestamp(event["freeze"]) >= as_of or
              (event["rows"] and all(timestamp(r["cut"]) >= as_of for r in event["rows"]))):
            continue
        days.append({k: event[k] for k in ("day", "slot", "saved", "freeze", "trained", "input",
                                           "config", "training", "pressure")} |
                    {"seal": checksum, "program": event.get("program"), "excluded": event.get("excluded", [])})
        for original in event["rows"]:
            if timestamp(original["cut"]) >= as_of and lab.mode != "live":
                continue
            row = dict(original, seal=checksum)
            item = lab.visible(row["key"], as_of)
            label = item["result"] if item else {"status": "pending"}
            row["status"] = label["status"]
            row["available"] = item["available"] if item else None
            if item:
                row["feedback"] = {k: label[k] for k in ("source", "digest", "received", "cleared")}
            row["scores"] = {}
            if row["status"] == "confirmed":
                row["goals"] = label["goals"]
                for name, model in row["models"].items():
                    if "p" in model:
                        row["scores"][name] = score(model, target(row), label["goals"], event["pressure"])
            rows.append(row)
    return dict(schema=VERSION, mode=lab.mode, as_of=as_of.isoformat(), days=days, rows=rows,
                evaluation=evaluate(days, rows, as_of))
