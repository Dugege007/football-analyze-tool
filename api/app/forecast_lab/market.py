"""Frozen daily market calibration and an independent conditional-margin challenger."""
from __future__ import annotations

from collections import defaultdict
import math

import numpy as np
from scipy.optimize import brentq, minimize
from scipy.special import expit, logsumexp, softmax

from .probability import DIFF, forecast, invert, missing, power, reweight
from .schema import BOOKS, EXTRA, timestamp


def lead(row):
    hours = (timestamp(row["kickoff"]) - timestamp(row["cut"])).total_seconds() / 3600
    return math.log(max(1., hours))


def ratios(q):
    return np.log(np.array([q[0], q[2]]) / q[1])


def vector(t):
    return np.array([t[0], 0., t[1]])


def index(label):
    a, b = label["goals"]
    return 0 if a > b else 2 if b > a else 1


def signal(row, q):
    odds = row["quote"]["odds"]
    # Nuisance regression is fitted only on earlier, released observations.
    design = np.array([1., *ratios(q), lead(row)])
    delta = ratios(power(tuple(odds[EXTRA]))) - ratios(q)
    return design, delta


def features(q):
    # One slope adjustment and shared home and draw offsets. Unpenalized center = original q.
    return np.array([[math.log(q[0]), 1., 0.],
                     [math.log(q[1]), 0., 1.],
                     [math.log(q[2]), -1., 0.]])


def ridge_logits(offset, x, y, penalty):
    """Multinomial log score with a fixed market offset and L2 shrinkage toward zero."""
    n = len(y)
    observed = np.eye(3)[y]

    def value_grad(beta):
        logits = offset + x @ beta
        loss = (logsumexp(logits, axis=1) - logits[np.arange(n), y]).sum()
        residual = softmax(logits, axis=1) - observed
        grad = np.einsum("ij,ijk->k", residual, x)
        return loss + penalty * (beta @ beta) / 2, grad + penalty * beta

    fit = minimize(value_grad, np.zeros(x.shape[-1]), jac=True, method="L-BFGS-B")
    if not fit.success or not np.isfinite(fit.x).all():
        return None
    return fit.x


def calibrated(q, beta):
    return np.log(q) + features(q) @ beta


def from_logits(logits, pin, pressure, **detail):
    q = tuple(softmax(logits))
    try:
        dist, _ = invert(q)
    except ValueError:
        return missing("inversion_failed", **detail)
    return forecast(dist, pin, pressure, **detail)


def market_history(history):
    for row, label in history:
        model = row["models"].get("market", {})
        if (row["paired"] and "p" in model
                and row["models"].get("residual", {}).get("reason") != "invalid_extra"):
            yield row, model["outcome"], label


class Calibration:
    """The anchor and its residual correction have identical fit and scoring populations."""

    def __init__(self, records, params):
        self.count = len(records)
        self.reason = "insufficient_history"
        self.anchor = self.increment = self.clock = None
        if self.count < params["minimum"]:
            return
        penalty = params["ridge"]
        self.reason = "fit_failed"
        q = np.array([p for _, p, _ in records])
        y = [index(s) for _, _, s in records]
        x = np.stack([features(p) for p in q])
        self.anchor = ridge_logits(np.log(q), x, y, penalty)
        if self.anchor is None:
            return
        offset = np.log(q) + x @ self.anchor
        design, shift = map(np.array, zip(*(signal(r, p) for r, p, _ in records)))
        # Leave the intercept unpenalized so a constant provider bias cancels exactly.
        reg = penalty * np.diag([0., 1., 1., 1.])
        self.bias = np.linalg.solve(design.T @ design + reg, design.T @ shift)
        innovation = np.stack([vector(s) for s in shift - design @ self.bias])
        self.increment = ridge_logits(offset, innovation[:, :, None], y, penalty)
        hours = design[:, -1, None]
        self.clock = ridge_logits(offset, (np.log(q) * hours)[:, :, None], y, penalty)

    def predict(self, row, q, pin, pressure):
        failed = missing(self.reason, n=self.count)
        output = {"calibrated": failed, "residual": failed, "timing": failed}
        if self.anchor is None:
            return output
        anchor = calibrated(q, self.anchor)
        output["calibrated"] = from_logits(anchor, pin, pressure, n=self.count)
        if self.clock is not None:
            logits = anchor + self.clock[0] * lead(row) * np.log(q)
            output["timing"] = from_logits(logits, pin, pressure, n=self.count)
        if self.increment is not None:
            x, delta = signal(row, q)
            expected = x @ self.bias
            gain = float(self.increment[0])
            logits = anchor + gain * vector(delta - expected)
            output["residual"] = from_logits(logits, pin, pressure, n=self.count, gain=gain,
                                             shift=delta.tolist(), expected=expected.tolist())
        return output


class Margins:
    """Pool absolute winning margins conditional on prior favourite/underdog status."""

    def __init__(self, records, params):
        self.count = len(records)
        self.params = params
        self.hist = defaultdict(lambda: np.zeros(len(DIFF) // 2))
        for _, q, label in records:
            diff = label["goals"][0] - label["goals"][1]
            if diff:
                fav = (q[0] - q[2]) * diff > 0
                self.hist[fav][min(abs(diff), len(DIFF) // 2) - 1] += 1

    def predict(self, base, pin, pressure):
        if self.count < self.params["minimum"]:
            return missing("insufficient_history", n=self.count)
        p = np.array(base["margin"])
        q = base["outcome"]
        # Negative and positive tails run in opposite directions on the shared axis.
        for sign in (-1, 1):
            idx = np.flatnonzero(DIFF * sign > 0)[::sign]
            observed = self.hist[(q[0] - q[2]) * sign > 0]
            p[idx] = self.params["tail_prior"] * p[idx] / p[idx].sum() + observed
        return forecast(reweight(p, q), pin, pressure, n=self.count)


def winning_tail(dist, side):
    # Both sides use the same ordering: one goal, two goals, ..., overflow.
    center = len(DIFF) // 2
    return dist[center + side::side]


class ConditionalMargin:
    """Common log-odds shift, retaining each match's strength and conditional tail shape."""

    def __init__(self, records, params):
        self.n = len(records)
        self.shift = None
        self.decisive = 0
        self.reason = "insufficient_history"
        if self.n < params["minimum"]:
            return
        offsets = []
        multi = 0
        for row, _, label in records:
            diff = label["goals"][0] - label["goals"][1]
            if diff == 0:
                continue
            tail = winning_tail(row["models"]["market"]["margin"], 1 if diff > 0 else -1)
            offsets.append(math.log(math.fsum(tail[1:])) - math.log(tail[0]))
            multi += int(abs(diff) >= 2)
        self.decisive = len(offsets)
        if not offsets:
            self.reason = "no_decisive_results"
            return
        x = np.array(offsets)
        ridge = params["ridge"]

        def gradient(z):
            return expit(x + z).sum() - multi + ridge * z

        # The derivative is strictly increasing and bracketed by |z| > n / ridge.
        limit = self.decisive / ridge + 1.
        self.shift = brentq(gradient, -limit, limit)

    def predict(self, base, pin, pressure):
        if self.shift is None:
            return missing(self.reason, n=self.n)
        p = np.array(base["margin"])
        for sign in (-1, 1):
            tail = winning_tail(p, sign)
            multi = math.fsum(tail[1:])
            total = tail[0] + multi
            z = math.log(multi) - math.log(tail[0]) + self.shift
            tail[0] = total * expit(-z)
            tail[1:] *= total * expit(z) / multi
        return forecast(p, pin, pressure, n=self.n, decisive=self.decisive, log_shift=self.shift)


def replacements(odds, pin, pressure):
    five = np.array([power(tuple(odds[b])) for b in BOOKS])
    extra = np.array(power(tuple(odds[EXTRA])))
    output = {}
    for book, prior in zip(BOOKS, five, strict=True):
        q = (five.sum(axis=0) - prior + extra) / len(BOOKS)
        output["swap_" + book] = from_logits(np.log(q), pin, pressure)
    output["six"] = from_logits(np.log((five.sum(axis=0) + extra) / (len(BOOKS) + 1)), pin, pressure)
    return output
