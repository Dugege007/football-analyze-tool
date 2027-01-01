"""Deliberately small, fictional input for learning the file format."""
from datetime import date, timedelta


def example():
    policy = dict(weights=[0, .5, 1], half_life=14, fresh_hours=8, shrink=5,
                  team_prior=3, global_prior=9, learning_rate=1)
    rows, quotes, results = [], [], []
    for i in range(12):
        d = (date(2024, 1, 25) + timedelta(days=i)).isoformat()
        key = f"sample-{i+1:02d}"
        teams = ("云港", "青原") if i % 2 == 0 else ("北桥", "青原")
        fields = dict(key=key, fixture=f"F{i}", home=teams[0], away=teams[1], kickoff=d+"T18:30+08:00")
        late = i == 8
        price = dict(source="fictional-feed", digest="c"*64,
                     received=d+("T17:34+08:00" if late else "T16:30+08:00"))
        odds = {"macau": [2.+i/20, 3.2, 3.7]}
        if i not in (3, 10):
            odds["bet365"] = [2.1, 3.2, 3.65]
        batch = dict(price, fixture=fields["fixture"], odds=odds, line=1 if i % 2 else -2)
        if i in (0, 4, 5, 9):
            batch = None
        if i == 5:
            quotes.append(dict(fields, **price, family="local", market="integer",
                               line=-1, odds=[3.25, 4.8, 2.]))
        if i == 9:
            quotes.append(dict(fields, **price, family="bet365", market="three",
                               odds=[2.1, None, 3.65]))
        kind = "single" if i in (1, 2, 6) else "review" if i == 4 else "verified"
        result = dict(fields, source="fictional-result", digest="f"*64, kind=kind,
                      goals=[i % 3, (i+1) % 2], received=d+"T21:00+08:00")
        if kind == "review":
            result["received"] = None
        if kind == "verified":
            result["cleared"] = d+"T23:30+08:00"
        if i == 2:
            results.append(dict(result, kind="verified", goals=[2, 0], digest="a"*64,
                                received="2024-01-30T10:30+08:00", cleared="2024-01-30T11:00+08:00"))
        rows.append(dict(fields, league="演示联赛", day=d, group="synthetic",
                         quote=batch, result=None if i == 11 else result))
    return dict(schema="adaptive-input/1", mode="demo", params=policy, rows=rows,
                supplements=[dict(schema="adaptive-sources/1", quotes=quotes, results=results)])
