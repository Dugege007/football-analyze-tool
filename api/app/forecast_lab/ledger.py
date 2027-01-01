"""Append-only local journal. Forecasts and labels have separate inputs and clocks."""
from __future__ import annotations

import sqlite3
from functools import lru_cache
from importlib.metadata import version
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from . import VERSION
from .schema import BJ, digest, encode, fields, identity, midnight, number, parse, project, proof, require, timestamp

ZERO = "0" * 64
NAME = "forecast-lab.sqlite3"
LABEL_ID = ("key", "fixture", "home", "away", "revision", "kickoff")


@lru_cache(maxsize=2)
def program(with_n5):
    """Fit provenance, portable across checkouts with different line endings."""
    root = Path(__file__).resolve().parent
    files = [file for file in root.glob("*.py") if file.name not in {"demo.py", "report.py", "evaluation.py"}]
    if with_n5:
        files.extend((root.parent / "shadow_evaluable.py", root.parents[2] / "scripts/model/dc_model.py"))
    return digest({"files": {f.name: digest(f.read_text(encoding="utf-8")) for f in files},
                   "numpy": version("numpy"), "scipy": version("scipy")})


def result(event, row, saved, live):
    fields(event, (*LABEL_ID, "received", "cleared", "source", "digest", "status"), ("goals", "xg"))
    require(all(type(row[k]) is type(event[k]) and event[k] == row[k] for k in LABEL_ID[:-1])
            and timestamp(event["kickoff"]) == timestamp(row["kickoff"]), "result identity mismatch")
    seen = proof(event)
    cleared = timestamp(event["cleared"])
    ko = timestamp(row["kickoff"])
    require(seen <= cleared <= saved, "invalid result clock")
    state = event["status"]
    require(state in {"confirmed", "pending", "disputed", "refund", "cancelled"}, "bad result state")
    if state == "confirmed":
        require(seen > ko, "result before kickoff")
        goals = event.get("goals")
        require(isinstance(goals, list) and len(goals) == 2 and
                all(type(v) is int and 0 <= v <= 99 for v in goals), "invalid goals")
        if "xg" in event:
            xs = event["xg"]
            require(isinstance(xs, list) and len(xs) == 2, "invalid xG")
            for x in xs:
                number(x, 0, 99)
        cleared = max(cleared, ko + timedelta(hours=4))
    else:
        require("goals" not in event and "xg" not in event, "unconfirmed scores forbidden")
    return max(cleared, saved) if live else cleared


class Ledger:
    def __init__(self, db):
        self.db = db
        self.seals = {}
        self.rows = {}
        self.fixtures = set()
        self.excluded = set()
        self.labels = {}
        self.mode = self.config = self.program = None
        self.tail = ZERO
        self.seq = 0
        self.saved = None
        for n, raw, checksum in db.execute("SELECT n, raw, checksum FROM journal ORDER BY n"):
            event = parse(raw)
            require(event.get("version") == VERSION and event.get("kind") in {"seal", "results"},
                    "unsupported journal version")
            require(n == self.seq + 1 and digest(event) == checksum
                    and event["parent"] == self.tail, "broken journal chain")
            self._remember(event, checksum)
        head = db.execute("SELECT n, checksum FROM head").fetchall()
        require(head == [(self.seq, self.tail)], "incomplete journal")

    def _remember(self, event, checksum):
        self.saved = timestamp(event["saved"])
        if event["kind"] == "seal":
            self.mode, self.config = event["mode"], event["config"]
            self.program = event.get("program")
            self.seals[(event["day"], event["slot"])] = (event, checksum)
            self.excluded.update(item["key"] for item in event.get("excluded", []))
            for row in event["rows"]:
                self.rows[row["key"]] = row
                self.fixtures.add(row["fixture"])
        else:
            for item in event["items"]:
                key = item["result"]["key"]
                require(key in self.rows and digest(self.rows[key]) == item["forecast"],
                        "result does not refer to its sealed forecast")
                self.labels.setdefault(key, []).append(item)
        self.seq += 1
        self.tail = checksum

    def _append(self, kind, payload, now):
        require(self.saved is None or now >= self.saved, "clock moved backwards")
        event = dict(payload, kind=kind, saved=now.isoformat(), parent=self.tail, version=VERSION)
        raw = encode(event)
        checksum = digest(event)
        with self.db:
            updated = self.db.execute("UPDATE head SET n=?,checksum=? WHERE checksum=?",
                                      (self.seq + 1, checksum, self.tail))
            require(updated.rowcount == 1, "journal changed; reopen")
            self.db.execute("INSERT INTO journal VALUES (?,?,?)", (self.seq + 1, raw, checksum))
            if kind == "seal" and payload["mode"] == "live":
                # The writer may have waited for another connection even after fitting completed.
                check = datetime.now(BJ)
                require(check >= now and all(check < timestamp(r["cut"]) for r in payload["rows"]),
                        "seal missed deadline during write")
        # Do not retain references to the caller's inputs.
        self._remember(parse(raw), checksum)
        return checksum

    def visible(self, key, as_of):
        for event in reversed(self.labels.get(key, [])):
            if timestamp(event["available"]) < as_of:
                return event
        return None

    def history(self, day):
        at = midnight(day)
        history = []
        for key, row in self.rows.items():
            if row["day"] >= day or {"schedule_review", "listing_identity"}.intersection(row["reasons"]):
                continue
            item = self.visible(key, at)
            if item and item["result"]["status"] == "confirmed":
                history.append((row, item["result"]))
        return sorted(history, key=lambda pair: (pair[0]["kickoff"], pair[0]["key"]))

    def seal(self, slate, config, forecast, *, slot="daily"):
        """Fit once at the start of the match day. No access to this slate's results."""
        identity(slot)
        day = slate["day"]
        midnight(day)
        prior = self.seals.get((day, slot))
        request = digest(slate)
        signature = digest(config)
        if prior is not None:
            require(prior[0]["input"] == request and prior[0]["config"] == signature,
                    "seal conflict; use a separate experiment")
            return prior[1]
        software = program("n5" in config)
        if self.seals:
            require(self.program == software, "prediction program changed; start a new experiment")
            require(self.mode == slate["mode"] and self.config == signature, "mode or configuration changed")
            require(day >= max(day_key[0] for day_key in self.seals), "out of order slate")
        now = datetime.now(BJ)
        rows = project(slate, now)
        if slate["mode"] == "live":
            require(now >= midnight(day), "seal before training cutoff")
        excluded = slate.get("excluded", [])
        require(not any(r["key"] in self.excluded or r["key"] in self.rows for r in rows + excluded)
                and not any(r["fixture"] in self.fixtures for r in rows),
                "fixture already sealed")
        train = self.history(day)
        training = digest([[r["key"], digest(s)] for r, s in train])
        require(all(event["training"] == training for (d, _), (event, _) in self.seals.items() if d == day),
                "same-day training changed; start a new experiment")
        predictions = forecast(day, rows, train, config)
        require(len(predictions) == len(rows), "prediction count mismatch")
        for row, models in zip(rows, predictions, strict=True):
            row["models"] = models
        payload = dict(day=day, slot=slot, mode=slate["mode"], input=request, config=signature, program=software,
                       pressure=config["pressure"], excluded=excluded,
                       trained=len(train), training=training,
                       freeze=midnight(day).isoformat(), rows=rows)
        saved = datetime.now(BJ)
        if slate["mode"] == "live":
            require(all(saved < timestamp(r["cut"]) for r in rows), "seal missed deadline")
        return self._append("seal", payload, saved)

    def update(self, events):
        """Corrections append a new version. Same evidence on a retry is a no-op."""
        now = datetime.now(BJ)
        require(isinstance(events, list), "results array required")
        seen = set()
        changes = []
        for event in events:
            key = event["key"]
            require(key not in seen and key in self.rows, "duplicate or unsealed result")
            seen.add(key)
            row = self.rows[key]
            available = result(event, row, now, self.mode == "live")
            previous = self.labels.get(key, [])
            if any(digest(x["result"]) == digest(event) for x in previous):
                continue
            if previous:
                prev = previous[-1]
                require(timestamp(event["cleared"]) > timestamp(prev["result"]["cleared"])
                        and available >= timestamp(prev["available"]), "ambiguous correction")
            changes.append(dict(result=event, available=available.isoformat(), forecast=digest(row)))
        if changes:
            self._append("results", {"items": changes}, now)
        return len(changes)


@contextmanager
def open_lab(folder, *, create=False, readonly=False):
    directory = Path(folder)
    if create:
        directory.mkdir(parents=True, exist_ok=True)
    path = directory / NAME
    require(not path.is_symlink(), "invalid journal path")
    mode = "ro" if readonly else "rwc" if create else "rw"
    db = sqlite3.connect(path.absolute().as_uri() + "?mode=" + mode, uri=True)
    try:
        if create:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                db.execute("CREATE TABLE journal(n INTEGER PRIMARY KEY, raw TEXT, checksum TEXT)")
                db.execute("CREATE TABLE head(n INTEGER, checksum TEXT)")
                db.execute("INSERT INTO head VALUES (0,?)", (ZERO,))
            db.commit()
        db.execute("BEGIN")
        journal = Ledger(db)
        db.commit()
        yield journal
    finally:
        db.close()
