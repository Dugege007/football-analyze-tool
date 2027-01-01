"""Replay partial evidence on this computer. Never connects to a service or writes the forecast ledger."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adaptive_forecast.demo import example
from app.adaptive_forecast.evidence import lab_prices
from app.adaptive_forecast.report import study
from app.adaptive_forecast.sporttery import import_schedule
from app.forecast_lab.schema import encode, parse, require

LIMIT = 64 * 1024 * 1024


def read(path):
    with path.open("rb") as f:
        raw = f.read(LIMIT + 1)
    require(len(raw) <= LIMIT, "input exceeds 64 MiB")
    return parse(raw.decode("utf-8-sig"))


def read_policy(path):
    config = read(path)
    require(isinstance(config, dict), "policy object required")
    params = config.get("ForecastAdaptive", config)
    require(isinstance(params, dict), "ForecastAdaptive object required")
    return params


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    base = parser.add_mutually_exclusive_group(required=True)
    base.add_argument("--input", type=Path, help="history or adaptive-input/1 file")
    base.add_argument("--sporttery", type=Path, help="saved schedule JSON or a body with receipt")
    base.add_argument("--demo", action="store_true", help="run the fictional example")
    base.add_argument("--example", action="store_true", help="write a fictional input template")
    base.add_argument("--example-policy", action="store_true", help="write a policy template")
    parser.add_argument("--received", help="actual receipt time for raw schedule JSON")
    parser.add_argument("--supplement", type=Path, action="append", default=[], help="adaptive-sources/1 file")
    parser.add_argument("--lab-prices", type=Path, action="append", default=[], help="archived lab quotes only")
    parser.add_argument("--policy", type=Path, help="explicit settings or a file with a ForecastAdaptive section")
    parser.add_argument("--display", type=Path, help="retrospective names for display only")
    parser.add_argument("--grace-minutes", type=int, default=0, help="late sensitivity only (0..10)")
    parser.add_argument("--out", type=Path, required=True, help="new local JSON file")
    args = parser.parse_args()
    out = args.out
    require(out.suffix.lower() == ".json" and not out.exists(), "choose a new JSON output path")
    require(not out.resolve().is_relative_to(Path(__file__).resolve().parents[2] / "web"),
            "keep reports outside web")
    require(not args.received or args.sporttery, "received is only for a raw schedule")
    if args.example or args.example_policy:
        require(not (args.policy or args.supplement or args.grace_minutes or args.display or args.lab_prices),
                "template options conflict")
        report = example()["params"] if args.example_policy else example()
        summary = dict(template=True)
    else:
        omissions, supplements = [], []
        if args.sporttery:
            rows, supplement, omissions = import_schedule(args.sporttery, args.received)
            supplements.append(supplement)
            data = dict(mode="history", rows=rows)
        else:
            data = example() if args.demo else read(args.input)
        require(isinstance(data, dict), "expected input object")
        require(args.policy or (data.get("schema") == "adaptive-input/1" and "params" in data),
                "explicit --policy required for legacy history and saved schedules")
        supplements.extend(read(p) for p in args.supplement)
        for path in args.lab_prices:
            receipts, skipped = lab_prices(data, read(path))
            supplements.append(receipts)
            omissions.extend(skipped)
        report = study(data, read_policy(args.policy) if args.policy else None, supplements,
                       args.grace_minutes, omissions, read(args.display) if args.display else None)
        overall = report["evaluation"]["overall"]
        summary = dict(rows=overall["n"], routes=overall["routes"], scored=overall["scored"],
                       late=overall["late"], rejected=len(report["rejected"]),
                       omitted=len(omissions), eligible=False)
    content = (encode(report) + "\n").encode("utf-8")
    require(len(content) <= LIMIT, "report exceeds 64 MiB")
    with out.open("xb") as destination:
        destination.write(content)
    print(encode(summary))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, TypeError, KeyError, OverflowError, OSError, EOFError, RecursionError) as exc:
        sys.exit(f"forecast-adaptive: {exc}")
