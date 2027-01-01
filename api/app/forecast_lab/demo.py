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


# These choices exercise short cold starts in fictional data only.
SEASON = {"pressure": .01, "learning": {"minimum": 8, "ridge": 3., "tail_prior": 12.},
          "context": {"window": 3, "rating_step": .25},
          "ensemble": {"members": ["market", "calibrated", "margin", "six"], "coverage": .8},
          "n5": {"window_days": 120, "half_life_days": 90, "min_team_n": 4, "min_league_n": 48,
                 "min_team_wn": 1, "min_league_wn": 6, "edge_delta": .04}}


def season():
    """Two fictional round robins. Exercise missing inputs separately from pending outcomes."""
    import numpy as np

    rng = np.random.default_rng(1187)
    divisions = [("滨海联赛", ["蓝港", "南湖", "春山", "林城", "星沙", "玉泉"]),
                 ("山地联赛", ["云台", "绿谷", "阳关", "翠屏", "青松", "鹤峰"])]
    last = 27
    for i in range(last + 1):
        at = midnight("2024-01-12") + timedelta(days=3 * i)
        day = at.date().isoformat()
        slate = dict(mode="demo", day=day, rows=[], excluded=[])
        results = []
        for j, (league, names) in enumerate(divisions):
            for k in range(3):
                h, a = names[k], names[5 - k]
                if (i + k) % 2:
                    h, a = a, h
                n = 3 * j + k + 1
                line = (3 * i + n * 4) % 13 - 6
                row, label = sample(day, n, h, a, line)
                row["league"] = league
                batch = row["batches"][0]
                batch.update(total=[8 + n % 5, .93, .95], total_water="actual")
                batch["odds"] = {b: [round(2.65 - line * .16 + rng.uniform(-.15, .15), 2),
                                     round(3.2 + rng.uniform(-.1, .2), 2),
                                     round(2.65 + line * .16 + rng.uniform(-.15, .15), 2)]
                                 for b in (*BOOKS, EXTRA)}
                if i in (0, last) and n == 6:
                    del batch["odds"][EXTRA]
                batch["digest"] = digest(batch)
                lineup = {}
                for kind, hour in (("expected", 12), ("confirmed", 18)):
                    item = {key: row[key] for key in ("home", "away", "fixture", "revision")}
                    item.update(source="example", received=(at + timedelta(hours=hour)).isoformat(),
                                home_strength=float(rng.uniform(.5, .8)),
                                away_strength=float(rng.uniform(.5, .8)))
                    item["digest"] = digest(item)
                    lineup[kind] = item
                row["lineup"] = lineup
                slate["rows"].append(row)
                if i != last or n > 2:
                    label["goals"] = rng.poisson([1.4 + line * .08, 1.2 - line * .08]).tolist()
                    label["xg"] = rng.uniform(.5, 2., size=2).tolist()
                    label["digest"] = digest(label)
                    results.append(label)
            names[1:] = names[-1:] + names[1:-1]
        if i in (1, last):
            slate["excluded"].append(dict(key=day + "|演示007", reason="no_identity"))
        yield slate, results
