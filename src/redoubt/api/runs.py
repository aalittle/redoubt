"""Which traces a member may see in the browser, and in what form.

The CLI shows any trace to whoever runs it, because everyone at that shell can read the files
anyway. The browser has a profile, so it filters: a member sees their own runs, and an owner also
sees runs that name nobody: terminal imports, and terminal questions from before #76.
"""

from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from redoubt.approvals import Connection, Kinds, proposed_at, visible_proposal
from redoubt.ask import WEEK1_MEMBERSHIP, find_decision_traces, find_trace
from redoubt.injection import strip_controls_value
from redoubt.members import Member
from redoubt.trace import ProposalEvent, ReadingEvent, RunStart, TraceEvent, read_trace

LISTED = 50  # questions, and as many jobs: a day of imports must not push the questions out
SCANNED = 20_000  # newest files looked at, so an old, full trace folder can't slow every request


def may_see(start: RunStart, member: Member) -> bool:
    if start.membership_id == member.id:
        return True
    return start.membership_id == WEEK1_MEMBERSHIP and member.role == "owner"


def _read(path: Path) -> list[TraceEvent]:
    try:
        return read_trace(path)
    except (OSError, ValueError):  # damaged, or written by another version: not worth a failure
        return []


def _starts_a_run(path: Path, member: Member) -> bool:
    """A cheap look at the first line. Most trace files are not runs, or not this member's."""
    try:
        with path.open(encoding="utf-8", errors="replace") as file:
            first = file.readline()
    except OSError:
        return False
    return '"run_start"' in first and (str(member.id) in first or str(WEEK1_MEMBERSHIP) in first)


def _corrections(events: Sequence[TraceEvent]) -> dict[str, str]:
    for event in events:
        if isinstance(event, ReadingEvent):
            return event.corrections
    return {}


def list_runs(root: Path, member: Member) -> list[dict[str, Any]]:
    paths = [p for p in root.glob("*/*.jsonl") if not p.name.startswith("approval-")]
    paths.sort(key=lambda p: (p.parent.name, p.stat().st_mtime_ns), reverse=True)
    found: list[tuple[datetime, dict[str, Any]]] = []
    counts: Counter[str] = Counter()
    for path in paths[:SCANNED]:
        if not _starts_a_run(path, member):
            continue
        events = _read(path)
        if not events or not isinstance(events[0], RunStart) or not may_see(events[0], member):
            continue
        start, last = events[0], events[-1]
        if start.kind == "screen":  # opened many times a day, and shown by the screen itself
            continue
        if counts[start.kind] == LISTED:
            continue
        counts[start.kind] += 1
        summary = {
            "id": str(start.run_id),
            "at": start.ts.isoformat(),
            "agent": start.agent,
            "surface": start.surface,
            "input": start.user_input,
            "stop_reason": last.stop_reason if last.type == "run_end" else None,
            # Asking the same words again without these would give another answer.
            "corrections": _corrections(events),
            "kind": start.kind,
            "corrects": None if start.corrects is None else str(start.corrects),
        }
        found.append((start.ts, summary))
        if len(found) == 2 * LISTED:
            break
    found.sort(key=lambda pair: pair[0], reverse=True)
    return cast(list[dict[str, Any]], strip_controls_value([summary for _, summary in found]))


def may_correct(root: Path, member: Member, run_id: UUID) -> bool:
    """Is it a question, and one that this member may open?"""
    path = find_trace(root, str(run_id))
    events = [] if path is None else _read(path)
    if not events or not isinstance(events[0], RunStart):
        return False
    return events[0].kind == "question" and may_see(events[0], member)


def _find_proposing(root: Path, proposal_id: UUID, at: datetime) -> list[TraceEvent]:
    """The trace in which a person's proposal was made. Its file is named after itself, not after
    the proposal, so look inside each file of that day. Folders are named by the UTC date when the
    file was opened, which can be just before midnight for a proposal stored just after."""
    wanted = str(proposal_id).encode()
    day = at.astimezone(UTC).date()
    for folder in (root / day.isoformat(), root / (day - timedelta(days=1)).isoformat()):
        for path in folder.glob("*.jsonl"):
            if path.name.startswith("approval-"):  # those are the decisions
                continue
            try:
                if wanted not in path.read_bytes():
                    continue
            except OSError:
                continue
            events = _read(path)
            # A run is someone's own. It is opened as a run, by whoever may see it.
            if events and isinstance(events[0], RunStart):
                continue
            if any(isinstance(e, ProposalEvent) and e.proposal_id == proposal_id for e in events):
                return events
    return []


def show_run(
    conn: Connection, kinds: Kinds, root: Path, member: Member, run_id: UUID
) -> list[dict[str, Any]] | None:
    """A run and the later decisions on its proposals, as sections of events. None if there is no
    such run, or it is not this member's to see: the two look the same from outside."""
    sections: list[dict[str, Any]] = []
    proposals: list[UUID] = []
    path = find_trace(root, str(run_id))
    if path is not None:
        events = _read(path)
        if not events or not isinstance(events[0], RunStart) or not may_see(events[0], member):
            return None
        sections.append(_section("Run", events))
        proposals = [event.proposal_id for event in events if isinstance(event, ProposalEvent)]
    elif visible_proposal(conn, kinds, run_id, member.id):
        proposals = [run_id]
        at = proposed_at(conn, run_id)
        proposing = [] if at is None else _find_proposing(root, run_id, at)
        # Said even when it can't be found, so that a missing step does not look like none.
        sections.append(_section("Change proposed", proposing))
    else:
        return None
    for proposal in proposals:
        if visible_proposal(conn, kinds, proposal, member.id):
            for decision in find_decision_traces(root, str(proposal)):
                sections.append(_section("Decision on a proposal", _read(decision)))
    return sections


def _section(title: str, events: Sequence[TraceEvent]) -> dict[str, Any]:
    rows = [event.model_dump(mode="json", exclude={"v", "run_id"}) for event in events]
    return {"title": title, "events": strip_controls_value(rows)}
