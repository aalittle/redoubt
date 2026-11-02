"""`redoubt generate`. The harness finds this through the `redoubt.commands` entry point."""

import argparse
import sys
from datetime import date
from pathlib import Path

from household_finance.generator.household import DEFAULT_SEED, EVAL_TODAY
from household_finance.generator.writer import OutputDirectoryError, build_files, write_files
from redoubt.signing import load_or_create_key


def configure(parser: argparse.ArgumentParser) -> None:
    parser.description = "Write a fictional household as bank-format CSVs. No real data."
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="random seed")
    parser.add_argument(
        "--today",
        type=date.fromisoformat,
        default=EVAL_TODAY,
        help="the date the data ends on, YYYY-MM-DD (default: the frozen eval date)",
    )
    parser.add_argument("--out", type=Path, default=Path("data/synthetic"), help="output folder")
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    out: Path = args.out
    files = build_files(args.seed, args.today, load_or_create_key())
    try:
        write_files(out, files)
    except OutputDirectoryError as error:
        print(f"redoubt generate: {error}", file=sys.stderr)
        return 1
    print(f"wrote {len(files)} files to {out} (seed {args.seed}, today {args.today})")
    return 0
