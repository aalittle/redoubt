"""`redoubt trace <run_id>`: one run's trace as plain text, one line per event.

Traces hold model text and data, so every field passes through strip_controls before it is
printed (rule 10 in CLAUDE.md). Strings are JSON-quoted, which keeps each event on one line.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any, TextIO
from uuid import UUID

from pydantic import ValidationError

from redoubt.ask import trace_root
from redoubt.injection import strip_controls
from redoubt.trace import read_trace

_HIDDEN = frozenset({"v", "run_id", "seq", "ts", "type"})


def find_trace(root: Path, run_id: UUID) -> Path | None:
    matches = sorted(root.glob(f"*/{run_id}.jsonl"))
    return matches[0] if matches else None


def _value(value: Any) -> str:
    if isinstance(value, str):
        return json.dumps(strip_controls(value), ensure_ascii=False)
    return json.dumps(value, ensure_ascii=False, default=str)


def format_event(event: dict[str, Any]) -> str:
    fields = " ".join(
        f"{key}={_value(value)}"
        for key, value in event.items()
        if key not in _HIDDEN and value is not None
    )
    time = str(event.get("ts", ""))[11:19]
    return strip_controls(f"{event['type']} {fields}  [{time}]")


def show_trace(run_id_text: str, root: Path, out: TextIO, err: TextIO) -> int:
    try:
        run_id = UUID(run_id_text)
    except ValueError:
        print("error: run id must be a UUID", file=err)
        return 1
    path = find_trace(root, run_id)
    if path is None:
        print(f"error: no trace for run {run_id} under {strip_controls(str(root))}", file=err)
        return 1
    try:
        events = read_trace(path)
    except (ValidationError, ValueError) as error:
        print(f"error: {path} is not a valid trace: {type(error).__name__}", file=err)
        return 1
    for event in events:
        print(format_event(event.model_dump(mode="json")), file=out)
    return 0


def configure(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("run_id", help="the run id that `redoubt ask` printed")
    parser.set_defaults(handler=handle)


def handle(args: argparse.Namespace) -> int:
    return show_trace(args.run_id, trace_root(), sys.stdout, sys.stderr)
