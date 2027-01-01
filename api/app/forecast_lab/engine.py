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
    return [{} if r["reasons"] else {"market": market(r, pressure)} for r in rows]
