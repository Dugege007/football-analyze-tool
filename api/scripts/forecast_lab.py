"""Local forecast journal. No web server, credentials or application database required."""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "api"), str(ROOT)]

from app.forecast_lab.demo import DEMO, SEASON, examples, season
from app.forecast_lab.engine import predict
from app.forecast_lab.ledger import open_lab
from app.forecast_lab.report import report
from app.forecast_lab.schema import encode, parse, timestamp


def read(path):
    return parse(Path(path).read_text(encoding="utf-8-sig"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="cmd", required=True)
    for name in ("seal", "score", "report", "demo", "verify"):
        sub = subs.add_parser(name)
        sub.add_argument("--store", type=Path, required=True)
        if name == "seal":
            sub.add_argument("--slate", required=True)
            sub.add_argument("--params", required=True)
            sub.add_argument("--slot", default="daily")
        if name == "score":
            sub.add_argument("--results", required=True)
        if name in ("demo", "report"):
            sub.add_argument("--out", type=Path, required=True)
        if name == "demo":
            sub.add_argument("--season", action="store_true", help="use a longer fictional season")
        if name == "report":
            sub.add_argument("--as-of", type=timestamp)
    args = parser.parse_args()
    with open_lab(args.store, create=args.cmd in ("seal", "demo"),
                  readonly=args.cmd in ("report", "verify")) as lab:
        if args.cmd == "seal":
            params = read(args.params)
            if "ForecastLab" in params:
                params = params["ForecastLab"]
            seal = lab.seal(read(args.slate), params, predict, slot=args.slot)
            print(encode({"seal": seal}))
        elif args.cmd == "score":
            print(encode({"added": lab.update(read(args.results))}))
        elif args.cmd == "demo":
            for slate, results in (season() if args.season else examples()):
                lab.seal(slate, SEASON if args.season else DEMO, predict)
                lab.update(results)
        if args.cmd in ("demo", "report"):
            data = encode(report(lab, getattr(args, "as_of", None)))
            with args.out.open("x", encoding="utf-8") as f:
                f.write(data + "\n")
        print(encode({"mode": lab.mode, "journal": lab.tail, "events": lab.seq, "rows": len(lab.rows)}))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as exc:
        sys.exit(f"forecast-lab: {exc}")
