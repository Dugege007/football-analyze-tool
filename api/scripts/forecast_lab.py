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
from app.forecast_lab.schema import encode, midnight, parse, require, timestamp


def read(path):
    return parse(Path(path).read_text(encoding="utf-8-sig"))


def parameters(path):
    config = read(path)
    return config["ForecastLab"] if "ForecastLab" in config else config


def write(path, data):
    with path.open("x", encoding="utf-8") as f:
        f.write(encode(data) + "\n")


def example(folder, long):
    folder.mkdir(parents=True, exist_ok=False)
    for name in ("slates", "results"):
        (folder / name).mkdir()
    write(folder / "params.json", SEASON if long else DEMO)
    for slate, results in (season() if long else examples()):
        name = slate["day"] + ".json"
        write(folder / "slates" / name, slate)
        write(folder / "results" / name, results)


def replay(lab, folder, config):
    require(not lab.seq, "replay requires an empty store")
    slates = {p.name: p for p in (folder / "slates").glob("*.json")}
    results = {p.name: p for p in (folder / "results").glob("*.json")}
    require(slates and slates.keys() == results.keys(), "expected matching slates and results files")
    for file in sorted(slates):
        day = slates[file].stem
        midnight(day)
        slate = read(slates[file])
        require(slate["mode"] in ("history", "demo") and day == slate["day"],
                "replay accepts only historical or demo slates of the named day")
        lab.seal(slate, config, predict)
        feedback = read(results[file])
        keys = {row["key"] for row in slate["rows"]}
        require(isinstance(feedback, list) and all(item["key"] in keys for item in feedback),
                "feedback must belong to the corresponding slate")
        lab.update(feedback)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="cmd", required=True)
    template = subs.add_parser("example")
    template.add_argument("--folder", type=Path, required=True)
    template.add_argument("--season", action="store_true")
    for name in ("seal", "score", "report", "demo", "verify", "replay"):
        sub = subs.add_parser(name)
        sub.add_argument("--store", type=Path, required=True)
        if name == "seal":
            sub.add_argument("--slate", required=True)
            sub.add_argument("--params", required=True)
            sub.add_argument("--slot", default="daily")
        if name == "replay":
            sub.add_argument("--folder", type=Path, required=True)
            sub.add_argument("--params", required=True)
        if name == "score":
            sub.add_argument("--results", required=True)
        if name in ("demo", "report", "replay"):
            sub.add_argument("--out", type=Path, required=True)
        if name == "demo":
            sub.add_argument("--season", action="store_true", help="use a longer fictional season")
        if name in ("report", "replay"):
            sub.add_argument("--as-of", type=timestamp)
    args = parser.parse_args()
    if args.cmd == "example":
        example(args.folder, args.season)
        print(encode({"example": str(args.folder)}))
        return
    if hasattr(args, "out"):
        require(not args.out.exists(), "output already exists")
    with open_lab(args.store, create=args.cmd in ("seal", "demo", "replay"),
                  readonly=args.cmd in ("report", "verify")) as lab:
        if args.cmd == "seal":
            params = parameters(args.params)
            seal = lab.seal(read(args.slate), params, predict, slot=args.slot)
            print(encode({"seal": seal}))
        elif args.cmd == "replay":
            replay(lab, args.folder, parameters(args.params))
        elif args.cmd == "score":
            print(encode({"added": lab.update(read(args.results))}))
        elif args.cmd == "demo":
            for slate, results in (season() if args.season else examples()):
                lab.seal(slate, SEASON if args.season else DEMO, predict)
                lab.update(results)
        if args.cmd in ("demo", "report", "replay"):
            write(args.out, report(lab, getattr(args, "as_of", None)))
        print(encode({"mode": lab.mode, "journal": lab.tail, "events": lab.seq, "rows": len(lab.rows)}))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as exc:
        sys.exit(f"forecast-lab: {exc}")
