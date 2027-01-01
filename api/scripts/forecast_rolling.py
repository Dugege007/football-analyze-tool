"""Local-only rolling experiments. No service calls or business database access."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.forecast_lab.schema import encode, require
from app.rolling_forecast.snapshots import compare_receipts

LIMIT = 64 * 1024 * 1024


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    quotes = commands.add_parser("snapshots", help="compare one or more locally saved receipts")
    quotes.add_argument("--receipt", type=Path, action="append", required=True)
    quotes.add_argument("--at", required=True, help="as-of time with UTC offset")
    quotes.add_argument("--project", action="store_true", help="write only the adaptive forecast input")
    quotes.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    out = args.out
    require(out.suffix.lower() == ".json" and not out.exists(), "choose a new local JSON path")
    require(not out.resolve().is_relative_to(Path(__file__).resolve().parents[2] / "web"),
            "keep reports outside web")
    audit = compare_receipts(args.receipt, args.at)
    data = audit["projection"] if args.project else audit
    count = len(audit["projection"]["rows"])
    require(count or not args.project, "no projectable rows; inspect the audit report")
    content = (encode(data) + "\n").encode("utf-8")
    require(len(content) <= LIMIT, "exceeds 64 MiB; split by business date")
    with out.open("xb") as stream:
        stream.write(content)
    print(encode(dict(schema=data["schema"], rows=count, eligible=False)))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, TypeError, KeyError, OverflowError, OSError, EOFError, RecursionError) as exc:
        sys.exit(f"forecast-rolling: {exc}")
