"""Local-only rolling experiments. No service calls or business database access."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.forecast_lab.schema import encode, parse, require
from app.rolling_forecast.panel import example, replay
from app.rolling_forecast.snapshots import compare_receipts
from app.rolling_forecast.statistics import stats, stats_example
from app.rolling_forecast.teams import team_example, teams

LIMIT = 64 * 1024 * 1024


def read_json(path):
    with path.open("rb") as stream:
        raw = stream.read(LIMIT + 1)
    require(len(raw) <= LIMIT, "input exceeds 64 MiB")
    return parse(raw.decode("utf-8-sig"))


def with_policy(document, path, action):
    require(isinstance(document, dict), "input object required")
    source = read_json(path)
    require(isinstance(source, dict), "settings object required")
    cfg = source.get("ForecastRolling", source)
    sections = {"blend": ("policy",), "teams": ("policy", "history"),
                "stats": ("policy", "statistics")}[action]
    require(isinstance(cfg, dict) and all(isinstance(cfg.get(k), dict) for k in sections),
            "provide complete ForecastRolling sections: " + ", ".join(sections))
    return {**document, **{k: cfg[k] for k in sections}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    quotes = commands.add_parser("snapshots", help="compare one or more locally saved receipts")
    quotes.add_argument("--receipt", type=Path, action="append", required=True)
    quotes.add_argument("--at", required=True, help="as-of time with UTC offset")
    quotes.add_argument("--project", action="store_true", help="write only the adaptive forecast input")
    quotes.add_argument("--out", type=Path, required=True)
    for name, description in (("blend", "compare walk-forward probability mixtures"),
                              ("stats", "compare paired and partial match statistics"),
                              ("teams", "estimate team ratings from earlier quotes")):
        panel = commands.add_parser(name, help=description)
        panel.add_argument("--input", type=Path, required=True)
        panel.add_argument("--policy", type=Path, help="explicit settings or a ForecastRolling section")
        panel.add_argument("--at", required=True, help="evaluation as-of time with UTC offset")
        panel.add_argument("--out", type=Path, required=True)
        if name == "blend":
            panel.add_argument("--issued-day", action="store_true",
                               help="allow early forecasts and learn only before their issue date in Beijing")
    template = commands.add_parser("example", help="write a fictional forecast panel")
    example_mode = template.add_mutually_exclusive_group()
    example_mode.add_argument("--teams", action="store_true", help="write fictional team observations")
    example_mode.add_argument("--stats", action="store_true", help="write fictional match statistics")
    example_mode.add_argument("--issued-day", action="store_true", help="include early forecasts")
    template.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    out = args.out
    require(out.suffix.lower() == ".json" and not out.exists(), "choose a new local JSON path")
    require(not out.resolve().is_relative_to(Path(__file__).resolve().parents[2] / "web"),
            "keep reports outside web")
    if args.action == "snapshots":
        audit = compare_receipts(args.receipt, args.at)
        data = audit["projection"] if args.project else audit
        count = len(audit["projection"]["rows"])
        require(count or not args.project, "no projectable rows; inspect the audit report")
    elif args.action == "example":
        if args.teams or args.stats:
            data = team_example() if args.teams else stats_example()
        else:
            data = example(issued_day=args.issued_day)
        count = len(data["rows"])
    else:
        supplied = read_json(args.input)
        if args.policy:
            supplied = with_policy(supplied, args.policy, args.action)
        if args.action == "blend":
            data = replay(supplied, args.at, issued_day=args.issued_day)
        else:
            run = teams if args.action == "teams" else stats
            data = run(supplied, args.at)
        count = len(data["rows"])
    content = (encode(data) + "\n").encode("utf-8")
    require(len(content) <= LIMIT, "output exceeds 64 MiB; reduce the sample or candidate count")
    with out.open("xb") as stream:
        stream.write(content)
    print(encode(dict(schema=data["schema"], rows=count, eligible=False)))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, TypeError, KeyError, OverflowError, OSError, EOFError, RecursionError) as exc:
        sys.exit(f"forecast-rolling: {exc}")
