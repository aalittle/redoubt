"""The `redoubt` command line entry point."""

import argparse
from collections.abc import Callable
from importlib.metadata import entry_points


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="redoubt", description="Local agent harness.")
    parser.add_argument("--version", action="version", version="redoubt 0.1.0")
    # The harness may not import a pack, so packs add commands through installed entry points.
    subcommands = parser.add_subparsers(title="commands")
    for command in entry_points(group="redoubt.commands"):
        command.load()(subcommands.add_parser(command.name))
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handler: Callable[[argparse.Namespace], int] | None = getattr(args, "handler", None)
    if handler is not None:
        return handler(args)
    parser.print_help()
    return 0
