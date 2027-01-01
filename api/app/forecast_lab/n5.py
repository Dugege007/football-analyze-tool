"""Offline adapters for the existing Dixon-Coles model and snapshot contract."""
from __future__ import annotations

import math

from app import shadow_evaluable as shadow
from scripts.model import dc_model as dc

from .probability import DIFF, forecast, missing
from .schema import BOOKS, digest, fields, line_problem, number, require, timestamp


def fit(day, history, params):
    keys = ("window_days", "half_life_days", "min_team_n", "min_league_n",
            "min_team_wn", "min_league_wn", "edge_delta")
    fields(params, keys)
    for name in keys:
        require(number(params[name], 0, 1 if name == "edge_delta" else 1000000) > 0,
                f"non-positive N5.{name}")
    for name in ("min_team_n", "min_league_n", "window_days"):
        require(type(params[name]) is int, "integer sample counts and window required")
    results = (dict(league_id=r["league"], home_team=r["home"], away_team=r["away"],
                    kickoff_at=r["kickoff"], home_goals=s["goals"][0], away_goals=s["goals"][1],
                    status="finished") for r, s in history if r["scope"] == "league")
    return dc.fit(results, dc.jc_day_training_cutoff(day), {k: params[k] for k in keys[:-1]})


def _matrix(model, row):
    if row["scope"] != "league":
        return dc.Prediction(False, reason=shadow.MODEL_SCOPE, subreason=row["scope"])
    p = dc.predict(model, row["league"], row["home"], row["away"])
    if p.evaluable and (model.rho_Q_p is None or p.rho_league_se is None
                        or not math.isfinite(p.rho_league_se) or p.rho_league_se <= 0):
        # One league cannot supply the heterogeneity test required by the snapshot.
        p.evaluable = False
        p.reason, p.subreason = shadow.MODEL_INSUFFICIENT, "fit_not_converged"
        p.fit_message = f"{p.fit_message or ''} | incomplete rho evidence"
    return p


def paired(model, row, pressure, params):
    pred = _matrix(model, row)
    q = row["quote"]
    age = (timestamp(row["cut"]) - timestamp(q["received"])).total_seconds() / 60
    source = "live" if row["mode"] == "live" else "hist"
    stale = source == "live" and age > 60
    available = {b: v for b, v in q["lines"].items()
                 if b in BOOKS and not line_problem(v) and q["water"].get(b) == "actual" and not stale}
    cover, edges = {}, {}
    if pred.evaluable:
        for b, (h, left, right) in available.items():
            cover[b] = dc.ah_cover_prob(pred.matrix, h / 4)
            edges[b] = cover[b] - dc.devig_2way(1 + left, 1 + right)[0]
    median, _ = dc.n5_consensus(edges)
    day_stats = {k: getattr(model, k) for k in shadow.N5_RHO_DAY_FIELDS}
    rho = {k: getattr(pred, k) for k in shadow.N5_RHO_FIELDS}
    if rho["rho_league_se"] is not None and not (0 < rho["rho_league_se"] < math.inf):
        rho["rho_league_se"] = None
    fp = {k: model.fingerprint[k] for k in ("rho", "rho_se_method", "rho_pool", "p_model_method",
                                           "quarter_line", "devig_method", "training_cutoff")}
    fp.update(n5_water="real_only", converge_check=True, settle_book="lab_pinnacle",
              parameters=digest(params), cutoff=model.cutoff.isoformat())
    predictions = {}
    for name in ("N5", "N5-PIN"):
        single = name == "N5-PIN"
        books = [b for b in available if not single or b == "pinnacle"]
        reason, sub = pred.reason, pred.subreason
        if single and not books:
            reason = shadow.PINNACLE_MISSING
            sub = "stale_tick" if stale else row["pin_problem"]
            if sub == "line_invalid":
                sub = "no_tick"
        elif not single and len(books) < 3:
            reason = shadow.MARKET_INSUFFICIENT
            sub = "real_water_lt_3" if len(q["lines"]) >= 3 and not stale else "books_lt_min"
        snap = shadow.build_snapshot(
            ledger_id=name, evaluable=not reason, odds_source=source, close_basis="rule_tick",
            not_evaluable_reason=reason, not_evaluable_subreason=sub,
            n_books=len(books), tick_age={b: age for b in books},
            water_source={b: "actual" for b in books}, q_model_pin=cover.get("pinnacle"),
            q_model_macau=None if single else cover.get("macau"), edge_pin=edges.get("pinnacle"),
            edge_macau=None if single else edges.get("macau"), edge_median=None if single else median,
            home_w_n=pred.home_w_n, away_w_n=pred.away_w_n, league_w_n=pred.league_w_n,
            fit_message=pred.fit_message, fingerprint=dict(fp, line_source="pin" if single else "per_book"),
            **rho, **day_stats)
        if reason:
            issue = ("rho_incomplete" if sub == "fit_not_converged" and
                     "incomplete rho evidence" in (pred.fit_message or "") else sub)
            predictions[name] = missing(issue, snapshot=snap)
            continue
        edge = edges["pinnacle"] if single else median
        action = dc.decide_direction(edge, params["edge_delta"])
        shadow.assert_prediction_consistent(action, snap)
        diff = dc.goal_diff_probs(pred.matrix)
        predictions[name] = forecast([diff.get(int(g), 0.) for g in DIFF], available.get("pinnacle"),
                                     pressure, direction={"主": 1, "客": -1, "不下注": 0}[action],
                                     snapshot=snap, rates=[pred.lambda_home, pred.lambda_away],
                                     rho_used=pred.rho_used, edge=edge)
    return predictions
