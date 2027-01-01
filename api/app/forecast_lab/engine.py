"""Day-frozen offline model execution."""
from .probability import consensus, forecast, invert, missing, power
from .market import Calibration, ConditionalMargin, Margins, market_history, replacements
from .schema import BOOKS, EXTRA, fields, number, require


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
    fields(config, ("pressure",), ("learning", "n5", "context", "ensemble"))
    require("ensemble" not in config or "learning" in config, "ensemble requires learning")
    require("context" not in config or "learning" in config, "context requires learning")
    pressure = number(config["pressure"], 0, .5)
    results = [{} if r["reasons"] else {"market": market(r, pressure)} for r in rows]
    if "learning" in config:
        params = config["learning"]
        fields(params, ("minimum", "ridge", "tail_prior"))
        require(type(params["minimum"]) is int and params["minimum"] > 0, "invalid minimum")
        for key in ("ridge", "tail_prior"):
            number(params[key], 1e-8, 1e8)
        records = list(market_history(history))
        calibration = Calibration(records, params)
        margins = Margins(records, params)
        conditional = ConditionalMargin(records, params)
        if "context" in config:
            from .context import Context
            context = Context(records, params, config["context"])
        if "ensemble" in config:
            from .ensemble import Ensemble
            ensemble = Ensemble(records, params, config["ensemble"])
        for row, models in zip(rows, results, strict=True):
            base = models.get("market", {})
            if "p" not in base or not row["paired"]:
                continue
            pin = target(row)
            try:
                power(tuple(row["quote"]["odds"][EXTRA]))
            except ValueError:
                models["residual"] = missing("invalid_extra")
                continue
            models.update(replacements(row["quote"]["odds"], pin, pressure))
            models.update(calibration.predict(row, base["outcome"], pin, pressure))
            models["margin"] = margins.predict(base, pin, pressure)
            models["tilt"] = conditional.predict(base, pin, pressure)
            if "context" in config:
                models.update(context.predict(row, base, pin, pressure))
            if "ensemble" in config:
                models.update(ensemble.predict(models, pin, pressure))
    if "n5" in config:
        from . import n5
        model = n5.fit(day, history, config["n5"])
        for row, forecasts in zip(rows, results, strict=True):
            if not row["reasons"]:
                forecasts.update(n5.paired(model, row, pressure, config["n5"]))
    return results
