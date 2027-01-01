"""Day-frozen offline model execution."""
from .probability import consensus, forecast, invert, missing
from .schema import BOOKS, number


def target(row):
    return None if row["pin_problem"] else row["quote"]["lines"]["pinnacle"]


def market(row, pressure):
    if set(BOOKS).intersection(row["missing"]):
        return missing("missing_odds")
    try:
        p, rates = invert(tuple(consensus(row["quote"]["odds"])))
    except ValueError:
        return missing("inversion_failed")
    return forecast(p, target(row), pressure, rates=rates)


def predict(day, rows, history, config):
    pressure = number(config["pressure"], 0, .5)
    results = [{} if r["reasons"] else {"market": market(r, pressure)} for r in rows]
    if "n5" in config:
        from . import n5
        model = n5.fit(day, history, config["n5"])
        for row, forecasts in zip(rows, results, strict=True):
            if not row["reasons"]:
                forecasts.update(n5.paired(model, row, pressure, config["n5"]))
    return results
