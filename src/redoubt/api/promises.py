"""The facts behind the page's three promises, for one member, since midnight.

The promises are: no change without approval, no question answered by a cloud model, and you can
see what was blocked. A count that quietly leaves something out would make a promise look kept
when nobody knows, so everything that could not be checked is counted in `not_checked`. The page
must not show a tick unless that is 0. See ADR 0017 for who sees what.
"""

import os
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

from redoubt.api.runs import may_see
from redoubt.approvals import Connection, Kinds, list_decided, list_pending
from redoubt.injection import strip_controls_value
from redoubt.members import Member, list_members
from redoubt.trace import Blocked, ModelCall, RouteEvent, RunEnd, RunStart, TraceEvent, read_trace

LISTED = 50  # of each list; the totals count everything
MAX_FILES = 2_000  # trace files read for one report; the rest are counted as not checked
NO_MORE = " (no more of these are recorded)"  # ends the last refusal the server log keeps

# Blocks that may name nobody: the server's own refusals, and an import from the terminal, which
# does not say who ran it.
UNOWNED = ("web", "import")

# Said for every refusal about private data or an unknown id. The real reason tells the two apart,
# and the person refused was not told which it was.
PRIVATE_DETAIL = "a change was refused: there is no such change, or it is one member's own"


def start_of_today() -> datetime:
    """Midnight where this computer is, which is where the person looking at the page is."""
    return datetime.combine(date.today(), time()).astimezone()


def report(
    conn: Connection, kinds: Kinds, root: Path, member: Member, since: datetime
) -> dict[str, Any]:
    # One snapshot: a change approved between two of these queries would be in neither list.
    with conn.transaction():
        conn.execute("set transaction isolation level repeatable read, read only")
        decided = list_decided(conn, kinds, member.id, since)
        waiting = list_pending(conn, kinds, member.id)
        names = {m.id: m.name for m in list_members(conn)}
        imports = conn.execute(
            "select count(*) from import_batch where imported_at >= %s", (since,)
        ).fetchone()
        assert imports is not None

    routes: Counter[str] = Counter()
    blocks: list[tuple[datetime, dict[str, Any]]] = []
    more = False
    paths, not_checked = _files_since(root, since)
    for path in paths:
        events = _read(path)
        if events is None:
            not_checked += 1
            continue
        start = events[0] if isinstance(events[0], RunStart) else None
        if start is not None:
            if not may_see(start, member):
                continue
            if not isinstance(events[-1], RunEnd):  # still going, or its end was lost
                not_checked += 1
            route = _route(events)
            # The promise is about questions that people ask. A job, or a screen that was opened,
            # counts only if it used a model, or can't say.
            beside_the_point = start.kind != "question" and route in ("rules", "none")
            if events[-1].ts >= since and not beside_the_point:  # it may have begun before midnight
                routes[route] += 1
        for event in events:
            if not isinstance(event, Blocked) or event.ts < since:
                continue
            if start is None and event.by is None and event.what not in UNOWNED:
                not_checked += 1  # written before `by` existed, so we can't tell whose it is
                continue
            if start is None and event.private and event.by != member.id:
                continue
            more = more or event.detail.endswith(NO_MORE)
            shown = {
                "at": event.ts.isoformat(),
                "what": event.what,
                "detail": PRIVATE_DETAIL if event.private else event.detail,
                "by": None if event.by is None else names.get(event.by),
                "run_id": None if start is None else str(start.run_id),
            }
            blocks.append((event.ts, shown))
    blocks.sort(key=lambda pair: pair[0], reverse=True)
    result = {
        # Another tab can switch the profile, so the page checks that this is about who it shows.
        "member": str(member.id),
        "since": since.isoformat(),
        "changes": {
            "waiting": len(waiting),
            "decided": [
                {**asdict(d), "id": str(d.id), "decided_at": d.decided_at.isoformat()}
                for d in decided[:LISTED]
            ],
            "decided_total": len(decided),
            "imports": imports[0],  # a person's own import needs no approval, but does write
        },
        "runs": {"total": routes.total(), "by_route": dict(routes)},
        # `more` means some refusals were not recorded, so the total is only "at least".
        "blocks": {
            "items": [shown for _, shown in blocks[:LISTED]],
            "total": len(blocks),
            "more": more,
        },
        "not_checked": not_checked,
    }
    return strip_controls_value(result)


def _route(events: Sequence[TraceEvent]) -> str:
    """How a run was answered: its route, or "none" if it ended without needing one, or "unknown".

    One use of the cloud makes it a cloud run, whatever else it used. Without its end, or with a
    model call that no route explains, it could have used the cloud and we would not know.
    """
    routes = {event.route for event in events if isinstance(event, RouteEvent)}
    if "api" in routes:
        return "api"
    if not isinstance(events[-1], RunEnd):
        return "unknown"
    for route in ("local", "classifier"):
        if route in routes:
            return route
    if any(isinstance(event, ModelCall) for event in events):
        return "unknown"
    return "rules" if "rules" in routes else "none"


def _files_since(root: Path, since: datetime) -> tuple[list[Path], int]:
    """Trace files written to since then, newest first, and how many places could not be looked at.

    By the time of the last write, not the folder's date: the server keeps one log open for as
    long as it runs. And os.scandir, not glob, which skips a folder it can't open and says nothing.
    """
    try:
        with os.scandir(root) as entries:
            days = [Path(entry.path) for entry in entries if entry.is_dir()]
    except OSError:  # missing counts too: a deleted folder looks the same as a new one
        return [], 1
    found: list[tuple[float, Path]] = []
    missed = 0
    for day in days:
        try:
            with os.scandir(day) as entries:
                for entry in entries:
                    if entry.name.endswith(".jsonl"):
                        written = entry.stat().st_mtime
                        if written >= since.timestamp():
                            found.append((written, Path(entry.path)))
        except OSError:
            missed += 1
    found.sort(reverse=True)
    missed += max(0, len(found) - MAX_FILES)
    return [path for _, path in found[:MAX_FILES]], missed


def _read(path: Path) -> list[TraceEvent] | None:
    """The events, or None if the file can't be trusted: damaged, empty, or missing a line."""
    try:
        events = read_trace(path)
    except (OSError, ValueError):
        return None
    whole = bool(events) and all(event.seq == n for n, event in enumerate(events))
    return events if whole else None
