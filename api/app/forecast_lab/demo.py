"""Fictional deterministic data for the optional offline demonstration."""
from datetime import timedelta

from .schema import BOOKS, EXTRA, digest, midnight

DEMO = {"pressure": .02}


def sample(day="2024-01-01", i=0, home="蓝港", away="林城", h=1):
    at = midnight(day)
    key = f"{day}|演示{i:03d}"
    fixture = "example-" + key
    teams = dict(fixture=fixture, home=home, away=away, revision=0)
    ko = (at + timedelta(hours=20)).isoformat()
    odds = {b: [2.08 + k * .02, 3.36, 3.45 - k * .01] for k, b in enumerate((*BOOKS, EXTRA))}
    lines = {b: [h, .89 + k * .02, 1.01 - k * .02] for k, b in enumerate(BOOKS)}
    stamp = dict(key=key, **teams, kickoff=ko)
    listing = dict(**stamp, source="example", digest=digest(key),
                   received=(at + timedelta(hours=8)).isoformat())
    q = dict(**teams, source="example", digest=digest([key, odds, lines]), odds=odds, lines=lines,
             water={b: "actual" for b in BOOKS},
             received=(at + timedelta(hours=18, minutes=50)).isoformat())
    row = dict(**stamp, league="示例联赛", scope="league", listing=listing, batches=[q])
    received = (at + timedelta(hours=23)).isoformat()
    label = dict(**stamp, received=received, cleared=received, status="confirmed",
                 source="example", digest=digest([key, "result"]), goals=[2, 1])
    return row, label


def examples():
    for day in ("2024-01-01", "2024-01-03"):
        row, label = sample(day)
        other, _ = sample(day, 1, "南湖", "西山", -1)
        other["batches"][0]["lines"].pop("pinnacle")
        yield {"mode": "demo", "day": day, "rows": [row, other]}, [label]
