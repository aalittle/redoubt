"""What the Agent screen shows: how suggestions turned out, what the agent may do, and its tests.

The counts and what was taught come from the pack, because only it knows its tables. The limits and
the saved test results are the harness's own. See ADR 0030.
"""

import json
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ValidationError

from redoubt.surface import Connection, Record, Source

MAX_BYTES = 5_000_000  # a saved result is well under this, so a bigger file is something else


class _Score(BaseModel):
    suite: str
    measures: str
    result: str
    goal: str
    passed: bool | None


class _Saved(BaseModel):
    started: AwareDatetime
    machine: str
    model: str | None
    scores: list[_Score]


def latest_tests(folder: Path | None) -> dict[str, Any]:
    """The newest result that `redoubt evals` saved here, by the time inside it. A file that can't
    be read is counted, so that an older result is not taken for the newest without a word."""
    newest: _Saved | None = None
    unread = 0
    files: Sequence[Path] = ()
    try:
        files = sorted(folder.glob("*.json")) if folder is not None else ()
    except OSError:
        unread += 1
    for path in files:
        try:
            if path.stat().st_size > MAX_BYTES:
                raise ValueError("too big")
            saved = _Saved.model_validate(json.loads(path.read_text()))
        except (OSError, ValueError, RecursionError, ValidationError):
            unread += 1
            continue
        if newest is None or saved.started > newest.started:
            newest = saved
    return {
        "latest": None if newest is None else newest.model_dump(mode="json"),
        "unread": unread,
    }


def limits(conn: Connection, member: UUID) -> list[tuple[str, str]]:
    """What the harness lets every agent do. The cloud line is read from what is stored now."""
    row = conn.execute(
        "select m.api_opt_in, h.data_origin from membership m"
        " join household h on h.id = m.household_id where m.id = %s",
        (member,),
    ).fetchone()
    if row is None or row[1] != "synthetic":
        cloud = "No. This data is real, and real data never goes to one"
    elif row[0]:
        cloud = "Only when you ask for it. You turned it on, and this data is made up"
    else:
        cloud = "No. You have not turned it on"
    return [
        ("Read what is stored here", "Yes, through the views its pack offers"),
        ("Change what is stored here", "Only after a person approves the change"),
        ("Use a cloud model", cloud),
    ]


def _source(source: Source) -> dict[str, Any]:
    months = [{**asdict(m), "decided": m.kept + m.changed + m.dropped} for m in source.months]
    return {
        "label": source.label,
        "months": months,
        "kept": sum(m.kept for m in source.months),
        "changed": sum(m.changed for m in source.months),
        "dropped": sum(m.dropped for m in source.months),
        "decided": sum(int(m["decided"]) for m in months),
    }


def agent_json(
    conn: Connection, record: Record, member: UUID, tests: Path | None
) -> dict[str, Any]:
    return {
        "sources": [_source(source) for source in record.sources],
        "taught": [asdict(taught) for taught in record.taught],
        "limits": [
            {"what": what, "allowed": allowed}
            for what, allowed in [*limits(conn, member), *record.limits]
        ],
        "tests": latest_tests(tests),
    }
