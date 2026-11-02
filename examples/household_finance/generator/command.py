"""`redoubt generate`. The harness finds this through the `redoubt.commands` entry point."""

import argparse
import sys
from datetime import date
from pathlib import Path

from household_finance.generator.household import DEFAULT_SEED, EVAL_TODAY
from household_finance.generator.writer import OutputDirectoryError, build_files, write_files
from redoubt.signing import load_or_create_key

MIN_YEAR = 2000


def _today_argument(text: str) -> date:
    today = date.fromisoformat(text)
    if today.year < MIN_YEAR:
        raise argparse.ArgumentTypeError(f"{text} is before {MIN_YEAR}")
    return today


def configure(parser: argparse.ArgumentParser) -> None:
    parser.description = "Write a fictional household as bank-format CSVs. No real data."
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="random seed")
    parser.add_argument(
        "--today",
        type=_today_argument,
        default=EVAL_TODAY,
        help="the date the data ends on, YYYY-MM-DD (default: the frozen eval date)",
    )
    parser.add_argument("--out", type=Path, default=Path("data/synthetic"), help="output folder")
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    out: Path = args.out
    try:
        files = build_files(args.seed, args.today, load_or_create_key())
        write_files(out, files)
    except (OutputDirectoryError, OSError, ValueError) as error:
        print(f"redoubt generate: {error}", file=sys.stderr)
        return 1
    print(f"wrote {len(files)} files to {out} (seed {args.seed}, today {args.today})")
    return 0
