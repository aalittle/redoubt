"""Categories for transactions: rules suggest, a person approves (design section 4).

`redoubt categorize` is a plain job, not an agent run. It writes suggestions and nothing else.
Approving is what writes a transaction, through the harness's approvals, one proposal per batch.
"""

import argparse
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, get_args
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import TupleRow

import redoubt
from household_finance.kinds import (
    FILE_WITH_RULE,
    KINDS,
    AddRule,
    MatchKind,
    category_ids,
    fold,
    matches,
    reaches,
    settled_shops,
    shop_names,
    shop_of,
)
from household_finance.store_matches import matched_names
from household_finance.stores import name_start
from household_finance.take_back import SIGN, TAKE_BACK
from redoubt.agents import PackSpec
from redoubt.approvals import How, Outcome, ProposalError, approve, create_proposal
from redoubt.ask import WEEK1_SESSION, one_line, trace_dir
from redoubt.db.command import command_connection
from redoubt.db.errors import LOST_WHILE_SAVING, database_errors_traced, describe, is_lost
from redoubt.db.settings import SettingsError
from redoubt.members import Member, MemberError, find_member
from redoubt.providers.base import ModelProvider
from redoubt.providers.local_server import add_server_options, chosen_model
from redoubt.trace import (
    Blocked,
    ErrorEvent,
    Notice,
    RouteEvent,
    RunEnd,
    RunStart,
    TraceError,
    TraceWriter,
    already_saved,
    trace_path,
)

Connection = psycopg.Connection[TupleRow]


class CategorizeError(Exception):
    """The command can't do what was asked. The message is safe to show."""


@dataclass(frozen=True)
class Rule:
    id: int
    pattern: str
    match: str
    category_id: int


@dataclass(frozen=True)
class Suggestion:
    txn: UUID
    posted_on: str
    cents: int
    description: str
    category: str
    source: str
    confidence: float | None  # none from the model: it has no honest number to give


@dataclass(frozen=True)
class JobResult:
    job_id: UUID
    suggested: int  # by rules
    unmatched: int
    rejected: int = 0  # everything that would be suggested for it was rejected earlier
    by_store: int = 0  # suggested because the store's other purchases all have that category

    @property
    def summary(self) -> str:
        found = f"{self.suggested} suggested by rules"
        if self.by_store:
            found += f", {self.by_store} by the store's other purchases"
        return found


def refused(member: Member, trace_root: Path, why: str) -> CategorizeError:
    """Trace a refusal, and return the error for the caller to raise."""
    trace_id = uuid4()
    with TraceWriter(trace_path(trace_root, trace_id, datetime.now(UTC).date()), trace_id) as trace:
        trace.emit(Blocked, what="role", detail=why, by=member.id)
    return CategorizeError(why)


def first_match(
    description: str, rules: Sequence[Rule], matched: Mapping[str, str] | None = None
) -> Rule | None:
    """`rules` are already in order, so the first hit wins. One for the description's own words goes
    before one for the store that a person matched it with (`matched_names`)."""
    own = next((r for r in rules if matches(description, r.pattern, r.match)), None)
    if own is not None or not matched:
        return own
    return next((r for r in rules if reaches(description, r.pattern, r.match, matched)), None)


def _suggest(conn: Connection, job_id: UUID, trace: TraceWriter) -> JobResult:
    """The job's one transaction. What it decided is traced before the commit, so a job that can't
    be traced is undone."""
    with conn.transaction():
        # One job at a time, or two could each leave a suggestion for the same transaction.
        conn.execute("lock table category_suggestion in share row exclusive mode")
        # The model's guesses stay, because this job can't make them again. What this job finds for
        # the same row takes a guess's place below.
        conn.execute(
            "delete from category_suggestion"
            " where status = 'pending' and source in ('rule', 'store')"
        )
        rules = _rules(conn)
        # A paired transfer is not spending, so it needs no category.
        rows = conn.execute(
            "select id, norm_description from txn where category_id is null"
            " and superseded_by is null and transfer_pair_id is null"
        ).fetchall()
        # What a person already decided about the store's other purchases.
        shops, matched = shop_names(conn), matched_names(conn)
        filed = conn.execute(
            "select distinct norm_description, category_id from txn where category_id is not null"
            " and superseded_by is null and transfer_pair_id is null"
        ).fetchall()
        settled = settled_shops(shops, [(str(row[0]), int(row[1])) for row in filed])
        # A rejected suggestion must not come back every time the job runs. A rule is refused by
        # itself, so the next rule can still try. For a store, the category is what was refused.
        refused: set[tuple[UUID, int]] = set()
        refused_categories: set[tuple[UUID, int]] = set()
        for txn_id, rule_id, category_id in conn.execute(
            "select txn_id, rule_id, category_id from category_suggestion where status = 'rejected'"
        ).fetchall():
            refused.add((txn_id, rule_id))
            refused_categories.add((txn_id, category_id))
        used: Counter[int] = Counter()
        by_store = 0
        rejected = 0
        for txn_id, description in rows:
            open_rules = [r for r in rules if (txn_id, r.id) not in refused]
            rule = first_match(description, open_rules, matched)
            if rule is not None:
                used[rule.id] += 1
                # The rule was approved, so it is certain of itself.
                found = (rule.category_id, "rule", rule.id, 1.0)
            else:
                category = settled.get(shop_of(shops, description))
                if category is None or (txn_id, category) in refused_categories:
                    rule = first_match(description, rules, matched)
                    known = category is not None or rule is not None
                    rejected += known
                    continue
                by_store += 1
                # No score: which purchases are one store is a guess from their names. So the
                # approval by confidence never takes these.
                found = (category, "store", None, None)
            conn.execute(
                "delete from category_suggestion where txn_id = %s and status = 'pending'",
                (txn_id,),
            )
            conn.execute(
                "insert into category_suggestion"
                " (txn_id, job_id, category_id, source, rule_id, confidence)"
                " values (%s, %s, %s, %s, %s, %s)",
                (txn_id, job_id, *found),
            )
        suggested = sum(used.values())
        unmatched = len(rows) - suggested - by_store - rejected
        for rule_id, count in sorted(used.items()):
            reason = f"rule_match:rule_{rule_id} ({count} transactions)"
            trace.emit(RouteEvent, route="rules", provider="rules", reason=reason)
        if by_store:
            reason = f"store_has_one_category ({by_store} transactions)"
            trace.emit(RouteEvent, route="rules", provider="rules", reason=reason)
        if unmatched:
            reason = f"no_rule_match ({unmatched} transactions)"
            trace.emit(RouteEvent, route="rules", provider="rules", reason=reason)
        if rejected:
            reason = f"rejected_before ({rejected} transactions)"
            trace.emit(RouteEvent, route="rules", provider="rules", reason=reason)
    return JobResult(job_id, suggested, unmatched, rejected, by_store)


def run_job(conn: Connection, member: Member, trace_root: Path, surface: str = "cli") -> JobResult:
    """Suggest a category for every shown transaction that has none. Safe to repeat: what rules
    suggested earlier is replaced. Decided suggestions and the model's guesses are kept."""
    if member.role != "owner":
        raise refused(member, trace_root, "only an owner may categorize household data")
    job_id = uuid4()
    started = datetime.now(UTC)
    with TraceWriter(trace_path(trace_root, job_id, started.date()), job_id) as trace:
        trace.emit(
            RunStart,
            session_id=WEEK1_SESSION,
            membership_id=member.id,
            role=member.role,
            surface=surface,
            agent="categorizer",
            pack="household_finance",
            user_input="look for category suggestions",
            harness_version=redoubt.__version__,
            eval_mode=False,
            kind="job",
        )

        def ended(stop_reason: str, error: str | None = None) -> None:
            trace.emit(
                RunEnd,
                stop_reason=stop_reason,
                error=error,
                answer=None,
                steps=0,
                tool_calls=0,
                tokens_in=0,
                tokens_out=0,
                latency_ms=int((datetime.now(UTC) - started).total_seconds() * 1000),
            )

        try:
            with database_errors_traced(trace, "look for category suggestions"):
                result = _suggest(conn, job_id, trace)
        except psycopg.Error as error:
            with suppress(TraceError):  # the database error is the one to report
                ended("error", LOST_WHILE_SAVING if is_lost(error) else describe(error))
            raise
        # Only now: the commit itself can fail, and a trace has one end.
        with already_saved():
            ended("suggested")
        return result


def pending_suggestions(conn: Connection) -> list[Suggestion]:
    rows = conn.execute(
        "select t.id, t.posted_on::text, t.amount_cents, t.norm_description, c.name, s.source,"
        " s.confidence from category_suggestion s join txn t on t.id = s.txn_id"
        " join category c on c.id = s.category_id"
        " where s.status = 'pending' and t.category_id is null and t.superseded_by is null"
        " order by c.name, t.norm_description, t.posted_on, t.id"
    ).fetchall()
    return [Suggestion(*row) for row in rows]


def unmatched_stores(conn: Connection) -> list[tuple[str, int]]:
    """Descriptions with no category and no suggestion, most frequent first."""
    rows = conn.execute(
        "select t.norm_description, count(*) from txn t where t.category_id is null"
        " and t.superseded_by is null and t.transfer_pair_id is null and not exists"
        " (select 1 from category_suggestion s where s.txn_id = t.id and s.status = 'pending')"
        " group by 1 order by 2 desc, 1"
    ).fetchall()
    return [(str(row[0]), int(row[1])) for row in rows]


def propose(
    conn: Connection,
    member: Member,
    trace_root: Path,
    kind: str,
    payload: Mapping[str, Any],
    reason: str,
    source: str,
    rows: int | None = None,
    proposal_id: UUID | None = None,
) -> UUID:
    """A proposal from a person's command, with a small trace of its own."""
    trace_id = uuid4()
    path = trace_path(trace_root, trace_id, datetime.now(UTC).date())
    with (
        TraceWriter(path, trace_id) as trace,
        database_errors_traced(trace, "propose a change"),
    ):
        return create_proposal(
            conn,
            KINDS,
            trace,
            kind=kind,
            payload=payload,
            reason=reason,
            proposed_by=member.id,
            source=source,
            affected_rows=rows,
            proposal_id=proposal_id,
        )


def set_categories(
    conn: Connection,
    member: Member,
    trace_root: Path,
    items: Sequence[Mapping[str, Any]],
    reason: str,
    source: str,
) -> Outcome:
    """Propose and approve in one step, for when the person has just chosen exactly these items.
    It goes through the same checks and leaves the same record as any other proposal."""
    proposal = propose(
        conn, member, trace_root, "set_category", {"items": items}, reason, source, len(items)
    )
    return approve(conn, KINDS, proposal, member.id, trace_root)


def approve_above(
    conn: Connection, member: Member, trace_root: Path, confidence: float
) -> Outcome | None:
    """Approve every waiting suggestion at or above `confidence`. None if there are none.
    A model's guess has no confidence, so it is never among them, not even above 0."""
    scored = [(s, s.confidence) for s in pending_suggestions(conn) if s.confidence is not None]
    chosen = [s for s, score in scored if score >= confidence]
    if not chosen:
        return None
    items = [{"txn": str(s.txn), "was": None, "category": s.category} for s in chosen]
    reason = f"suggestions with confidence {confidence:g} or more, approved together"
    return set_categories(conn, member, trace_root, items, reason, "suggestions")


def current_category(conn: Connection, txn: UUID) -> str | None:
    row = conn.execute(
        "select c.name from txn t join category c on c.id = t.category_id where t.id = %s", (txn,)
    ).fetchone()
    return None if row is None else str(row[0])


NO_RULE = "no rule was proposed"


# A rule from one description comes first, then one for a whole store, then those added by hand,
# at 100. So correcting one odd row still works after its store has a rule.
ONE_DESCRIPTION, WHOLE_STORE = 50, 75
# A short word turns up inside others: ESSO is in ESPRESSO. Nor is a short start a store's name:
# THE #9 BAY starts with THE.
ENOUGH_LETTERS = 8


def _letters(text: str) -> int:
    return sum(char.isalnum() for char in text)


def _rules(conn: Connection) -> list[Rule]:
    """In the order they are tried."""
    rows = conn.execute(
        "select id, pattern, match_kind, category_id from rule where removed_at is null"
        " order by priority, id"
    ).fetchall()
    return [Rule(*row) for row in rows]


def rule_for(
    conn: Connection, txns: Sequence[UUID], category: str, others_left_out: bool = False
) -> tuple[AddRule, int] | None:
    """The one rule to propose after these were given `category`, and how many of them it matches.

    A store's descriptions often differ, so an exact rule may match just one of them. A wider rule
    is better only if it matches more of these, and nothing else: today it may reach no other store,
    and no row of this one that has another category or was left out. With `others_left_out` the
    person saw the store's other rows and left them, so an exact rule may not reach those either.
    None if there is nothing to add.
    """
    rows = conn.execute(
        "select t.id, t.norm_description, c.name from txn t"
        " left join category c on c.id = t.category_id"
        " where t.superseded_by is null and t.transfer_pair_id is null"
    ).fetchall()
    chosen = set(txns)
    written = Counter(str(row[1]) for row in rows if row[0] in chosen)
    rules, category_id = _rules(conn), category_ids(conn)[category]
    matched = matched_names(conn)
    now = {text: first_match(text, rules, matched) for text in written}
    # What a rule gives this category already needs no other.
    needed = {
        text: count
        for text, count in written.items()
        if (rule := now[text]) is None or rule.category_id != category_id
    }
    shops = shop_names(conn)
    stores = {shop_of(shops, description) for description in written}
    barred = {
        str(row[1])
        for row in rows
        if row[0] not in chosen
        and not (row[2] == category and shop_of(shops, str(row[1])) in stores)
    }
    # Most frequent first, then by name, so that the same rows always give the same rule.
    exact = sorted(needed, key=lambda text: (-needed[text], text))
    if others_left_out:
        exact = [text for text in exact if text not in barred]
    best: tuple[str, MatchKind, int] | None = None
    best_count = 0
    if exact:
        best = (exact[0], "exact", ONE_DESCRIPTION)
        best_count = needed[exact[0]]
    # Of two wide rules the older may win, so where one gives another category, a second might do
    # nothing. An exact one comes first.
    disputed = any(now[text] is not None for text in needed)
    if len(stores) == 1 and not disputed:
        (store,) = stores
        starts = {name_start(text) for text in written}
        long_enough = min(ENOUGH_LETTERS, _letters(store))
        names = {fold(name) for name in starts if _letters(name) >= long_enough} | {fold(store)}
        kinds: tuple[tuple[MatchKind, int], ...] = (("prefix", 3), ("contains", ENOUGH_LETTERS))
        # Longest first, and a later one must match more to win: the narrowest that does the job.
        for name in sorted(names, key=lambda name: (-len(name), name)):
            for match, at_least in kinds:
                if _letters(name) < at_least:
                    continue
                count = sum(n for text, n in needed.items() if reaches(text, name, match, matched))
                if count > best_count and not any(
                    reaches(text, name, match, matched) for text in barred
                ):
                    best = (name, match, WHOLE_STORE)
                    best_count = count
    if best is None or len(fold(best[0])) < 3:
        return None
    pattern, match, priority = best
    rule = AddRule(pattern=pattern, match=match, category=category, priority=priority)
    if any((r.pattern, r.match) == (rule.pattern, rule.match) for r in rules):
        return None
    waiting = conn.execute(
        "select 1 from proposal where kind = 'add_rule' and status = 'pending'"
        " and expires_at > now() and payload->>'pattern' = %s and payload->>'match' = %s"
        " and payload->>'category' = %s",
        (rule.pattern, rule.match, category),
    ).fetchone()
    if waiting:
        return None
    return rule, sum(
        n for text, n in written.items() if reaches(text, rule.pattern, rule.match, matched)
    )


def _rule_or_trace(
    conn: Connection, trace_root: Path, txns: Sequence[UUID], category: str, others_left_out: bool
) -> tuple[AddRule, int] | None:
    try:
        return rule_for(conn, txns, category, others_left_out)
    except psycopg.Error as error:
        # Nothing has a trace open at this point, and `correct` doesn't let the error go further.
        trace_id = uuid4()
        path = trace_path(trace_root, trace_id, datetime.now(UTC).date())
        with TraceWriter(path, trace_id) as trace:
            where = "look for a rule like this one"
            trace.emit(ErrorEvent, where=where, message=describe(error), recoverable=True)
        raise


def correct(
    conn: Connection,
    member: Member,
    trace_root: Path,
    txns: Sequence[UUID],
    category: str,
    seen: str | None = None,
    others_left_out: bool = False,
) -> tuple[Outcome, UUID | None]:
    """Give these transactions the category the person chose, all or none, and propose one rule for
    next time. Returns the outcome, and the rule's proposal if one was made. The caller says which
    category the person saw (`seen`), so a change made since is not overwritten. For
    `others_left_out` see rule_for."""
    known = conn.execute("select id from txn where id = any(%s)", (list(txns),)).fetchall()
    missing = set(txns) - {row[0] for row in known}
    if missing:
        raise CategorizeError(f"there is no transaction {min(missing)}")
    items = [{"txn": str(txn), "was": seen, "category": category} for txn in txns]
    outcome = set_categories(conn, member, trace_root, items, "chosen by hand", "correct")
    if outcome.status != "done":
        return outcome, None
    # The category is stored now. Whatever goes wrong with the rule must not read as "nothing
    # was done", so it is added to a message that says the first part worked.
    try:
        found = _rule_or_trace(conn, trace_root, txns, category, others_left_out)
        if found is None:
            return outcome, None
        rule, count = found
        why = f"a category was chosen by hand; this matches {count} of the {len(txns)} rows it set"
        proposal = propose(
            conn, member, trace_root, "add_rule", rule.model_dump(), why, "correct", 1
        )
    except psycopg.Error as error:
        # The database's own words stay out. And if it went during the commit, there is a rule.
        unsure = "it is not known whether a rule was proposed" if is_lost(error) else NO_RULE
        why_not = f"{unsure}: {describe(error)}"
        return replace(outcome, message=f"{outcome.message}, but {why_not}"), None
    except (ProposalError, TraceError) as error:
        what = "its trace can't be written" if isinstance(error, TraceError) else str(error)
        return replace(outcome, message=f"{outcome.message}, but {NO_RULE}: {what}"), None
    return outcome, proposal


def file_with_rule(
    conn: Connection,
    member: Member,
    trace_root: Path,
    txns: Sequence[UUID],
    category: str,
    seen: str | None,
    rule: Mapping[str, str],
) -> Outcome:
    """Give these transactions the category, and add the rule the person was shown with it. One
    approval, so it is both or neither. `rule` is what they saw: if the rule for these rows is
    another one by now, nothing is done."""
    if member.role != "owner":
        raise refused(member, trace_root, "only an owner may set categories and add rules")
    if category not in category_ids(conn):
        raise CategorizeError(f"there is no category named {category!r}")
    found = rule_for(conn, txns, category, others_left_out=True)
    if found is None or shown_rule(found[0]) != rule:
        raise CategorizeError("the rule for these has changed since; look at it again")
    items = [{"txn": str(txn), "was": seen, "category": category} for txn in txns]
    parts = [
        {"kind": "set_category", "payload": {"items": items}},
        {"kind": "add_rule", "payload": found[0].model_dump(mode="json")},
    ]
    why = f"chosen by hand, with the rule beside it; it matches {found[1]} of the {len(txns)} rows"
    proposal = propose(
        conn, member, trace_root, FILE_WITH_RULE, {"parts": parts}, why, "correct", len(items) + 1
    )
    return approve(conn, KINDS, proposal, member.id, trace_root)


@dataclass(frozen=True)
class SignedStore:
    """One store in a signature. `rule` is the one shown beside the choice, if it was ticked."""

    how: How
    category: str
    seen: str | None
    txns: Sequence[UUID]
    rule: Mapping[str, str] | None = None


def sign(
    conn: Connection,
    member: Member,
    trace_root: Path,
    signature: UUID,
    stores: Sequence[SignedStore],
    changes: int,
) -> Outcome:
    """Everything the person settled in the letter, as one approval: all of it or nothing. The
    proposal is stored now and not before, and `signature` is its id. `filed_before` in kinds.py
    refuses a guess that nobody checked."""
    if member.role != "owner":
        raise refused(member, trace_root, "only an owner may sign")
    known = category_ids(conn)
    parts: list[dict[str, Any]] = []
    for store in stores:
        if store.category not in known:
            raise CategorizeError(f"there is no category named {store.category!r}")
        items = [{"txn": str(t), "was": store.seen, "category": store.category} for t in store.txns]
        parts.append({"kind": "set_category", "how": store.how, "payload": {"items": items}})
        if store.rule is None:
            continue
        found = rule_for(conn, store.txns, store.category, others_left_out=True)
        if found is None or shown_rule(found[0]) != store.rule:
            name = store.rule.get("pattern", "one of these")
            raise CategorizeError(f"the rule for {name} has changed since; look at it again")
        rule = found[0].model_dump(mode="json")
        parts.append({"kind": "add_rule", "how": store.how, "payload": rule})
    try:
        propose(
            conn,
            member,
            trace_root,
            SIGN,
            {"parts": parts},
            "signed in the letter",
            "letter",
            changes,
            proposal_id=signature,
        )
    except ProposalError as error:
        raise CategorizeError(str(error)) from None
    return approve(conn, KINDS, signature, member.id, trace_root)


def take_back(
    conn: Connection, member: Member, trace_root: Path, signature: UUID, changes: int
) -> Outcome:
    """Undo one signature, as an approval of its own: every change of it, or none."""
    if member.role != "owner":
        raise refused(member, trace_root, "only an owner may take a signature back")
    why, payload = "taken back in the letter", {"signature": str(signature)}
    proposal = propose(conn, member, trace_root, TAKE_BACK, payload, why, "letter", changes)
    return approve(conn, KINDS, proposal, member.id, trace_root)


def shown_rule(rule: AddRule) -> dict[str, str]:
    """A rule as a page holds it and sends it back."""
    return {name: str(value) for name, value in rule.model_dump(mode="json").items()}


def reject_suggestions(
    conn: Connection, member: Member, trace_root: Path, txns: Sequence[UUID]
) -> int:
    """Drop these transactions' waiting suggestions. Changes no transaction."""
    if member.role != "owner":
        raise refused(member, trace_root, "only an owner may reject suggestions")
    trace_id = uuid4()
    path = trace_path(trace_root, trace_id, datetime.now(UTC).date())
    with (
        TraceWriter(path, trace_id) as trace,
        database_errors_traced(trace, "reject suggestions"),
        conn.transaction(),
    ):
        rows = conn.execute(
            "update category_suggestion set status = 'rejected', decided_by = %s,"
            " decided_at = now() where status = 'pending' and txn_id = any(%s) returning id",
            (member.id, list(txns)),
        ).fetchall()
        ids = ", ".join(str(row[0]) for row in rows)
        trace.emit(Notice, text=f"{member.id} rejected category suggestions: {ids or 'none'}")
    return len(rows)


# --- the commands ---


def add_member(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--as", dest="member", metavar="MEMBER", help="who you are")


def pack_command(action: Callable[[Connection, Member, argparse.Namespace], int]) -> Any:
    """Wrap a command's body: connect, find the member, and turn known errors into one line."""

    def run(args: argparse.Namespace) -> int:
        try:
            # The list of suggestions only reads, unless it is told to approve some.
            saves = args.command != "suggestions" or args.approve_above is not None
            with command_connection(args.command, trace_dir(), saves=saves) as conn:
                return action(conn, find_member(conn, args.member), args)
        except TraceError as error:
            text = f"cannot write the trace under {trace_dir()}: {error.strerror}"
        except (
            CategorizeError,
            MemberError,
            ProposalError,
            SettingsError,
            psycopg.Error,
        ) as error:
            text = str(error)
        print(f"error: {' '.join(one_line(text).split())}", file=sys.stderr)
        return 1

    return run


def proposed(proposal: UUID) -> int:
    print(f"Proposed. See it with `redoubt proposals`, then: redoubt approve {proposal}")
    return 0


def configure_category(parser: argparse.ArgumentParser) -> None:
    parser.description = (
        "Suggest or add categories, or leave one out of totals. Nothing changes until you approve."
    )
    actions = parser.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add", help="propose one or more categories")
    add.add_argument("names", nargs="+", metavar="NAME")
    add_member(add)

    def run(conn: Connection, member: Member, args: argparse.Namespace) -> int:
        names: list[str] = args.names
        reason = "added by hand"
        return proposed(
            propose(
                conn,
                member,
                trace_dir(),
                "add_category",
                {"names": names},
                reason,
                "category add",
                len(names),
            )
        )

    add.set_defaults(handler=pack_command(run))

    # Imported here: they build on this module.
    from household_finance.new_categories import run_revise, run_suggest

    suggest = actions.add_parser(
        "suggest", help="ask the local model which categories your transactions need"
    )
    add_member(suggest)
    suggest.set_defaults(handler=pack_command(run_suggest))
    revise = actions.add_parser("revise", help="change a suggested list before approving it")
    revise.add_argument("proposal", type=UUID, metavar="ID")
    revise.add_argument("--rename", action="append", default=[], metavar="OLD=NEW")
    revise.add_argument("--drop", action="append", default=[], metavar="NAME")
    add_member(revise)
    revise.set_defaults(handler=pack_command(run_revise))

    for action, in_totals, help_text in (
        ("leave-out", False, "propose leaving a category out of spending totals"),
        ("count", True, "propose counting a category in spending totals again"),
    ):
        _configure_totals(actions.add_parser(action, help=help_text), action, in_totals)


def _configure_totals(parser: argparse.ArgumentParser, action: str, in_totals: bool) -> None:
    """In its own function so each command keeps its own `in_totals`. A function defined inside
    the loop would see the loop variable's last value (Python closures bind late)."""
    parser.add_argument("name", metavar="NAME")
    add_member(parser)

    def run(conn: Connection, member: Member, args: argparse.Namespace) -> int:
        payload = {"category": args.name, "in_totals": in_totals}
        source = f"category {action}"
        return proposed(
            propose(
                conn, member, trace_dir(), "set_category_totals", payload, "set by hand", source, 1
            )
        )

    parser.set_defaults(handler=pack_command(run))


def configure_rule(parser: argparse.ArgumentParser) -> None:
    parser.description = "Propose a rule. Nothing is added until you approve."
    actions = parser.add_subparsers(dest="action", required=True)
    add = actions.add_parser("add", help="propose a rule: descriptions like PATTERN get CATEGORY")
    add.add_argument("pattern", metavar="PATTERN", help="at least 3 characters; case is ignored")
    add.add_argument("category", metavar="CATEGORY")
    add.add_argument("--match", choices=get_args(MatchKind), default="contains")
    add.add_argument("--priority", type=int, default=100, help="lower runs first (default 100)")
    add_member(add)

    def run(conn: Connection, member: Member, args: argparse.Namespace) -> int:
        payload = {
            "pattern": args.pattern,
            "match": args.match,
            "category": args.category,
            "priority": args.priority,
        }
        return proposed(
            propose(conn, member, trace_dir(), "add_rule", payload, "added by hand", "rule add", 1)
        )

    add.set_defaults(handler=pack_command(run))


def configure_categorize(parser: argparse.ArgumentParser) -> None:
    parser.description = "Suggest categories from your rules. Changes no transaction."
    parser.add_argument(
        "--model",
        action="store_true",
        help="then ask the local model about what is left (a few seconds for each 20)",
    )
    parser.add_argument(
        "--compare",
        action="store_true",
        help="save nothing: ask the local model about stores you filed, with and without your own"
        " examples, and count how often it agrees with you",
    )
    add_server_options(parser)
    add_member(parser)

    def run(conn: Connection, member: Member, args: argparse.Namespace) -> int:
        if args.compare:
            return _compare(conn, member, chosen_model(args))
        if args.server_model is not None:
            raise CategorizeError("--server-model is for measuring, so use it with --compare")
        result = run_job(conn, member, trace_dir())
        print(f"{result.summary}, {result.unmatched} matched no rule")
        if result.rejected:
            print(f"{result.rejected} matched only what you rejected for them")
        if args.model:
            _ask_model(conn, member)
        print("Nothing is changed yet. Review with `redoubt suggestions`.")
        print(f"Trace: {result.job_id}")
        return 0

    parser.set_defaults(handler=pack_command(run))


def model_tools() -> tuple[PackSpec, ModelProvider, bytes]:
    """What a model job needs: the pack, the local model, and the key that signs tokens."""
    # Imported here: the pack imports this module, and the model provider is slow to load.
    from household_finance.spend import build_pack
    from redoubt.db.settings import load_settings
    from redoubt.providers.mlx_local import MlxProvider
    from redoubt.signing import load_or_create_key

    try:
        key = load_or_create_key()
    except (OSError, ValueError) as error:
        raise CategorizeError(f"cannot use the signing key: {error}") from error
    return build_pack(load_settings()), MlxProvider(), key


def _ask_model(conn: Connection, member: Member) -> None:
    from household_finance.model_categories import run_model_job  # it imports this module

    job = run_model_job(conn, member, trace_dir(), *model_tools())
    for notice in job.notices:
        print(f"Notice: {one_line(notice)}")
    print(f"{job.suggested} suggested by the local model. Check these: it guesses.")
    if job.unsure:
        print(f"{job.unsure} stores it could not place")
    if job.stopped:
        print(f"It stopped early: {one_line(job.stopped)}. {job.left} stores are left.")
    print(f"Trace of the model's job: {job.job_id}")


def _compare(conn: Connection, member: Member, provider: ModelProvider) -> int:
    from household_finance.model_categories import compare  # it imports this module

    print("Asking about stores you filed, twice each. This can take a few minutes.", flush=True)
    pack, _, key = model_tools()
    found = compare(conn, member, trace_dir(), pack, provider, key)
    print(f"Model: {provider.name}")
    for name, right, silent in (
        ("Without your examples", found.alone, found.alone_silent),
        ("With your examples", found.shown, found.shown_silent),
    ):
        share = f"{100 * right / found.asked:.0f}%"
        print(f"{name}: {right} of {found.asked} right ({share}), {silent} with no answer")
    print("Nothing was saved. These are only counts, with no store or amount in them.")
    return 0


def _confidence(text: str) -> float:
    value = float(text)
    if not 0 <= value <= 1:  # also refuses nan, which compares false with everything
        raise argparse.ArgumentTypeError("must be between 0 and 1")
    return value


def configure_suggestions(parser: argparse.ArgumentParser) -> None:
    parser.description = "Review suggested categories, and approve them together."
    parser.add_argument("--each", action="store_true", help="one line per transaction, with ids")
    parser.add_argument(
        "--approve-above",
        type=_confidence,
        metavar="CONF",
        help="apply every suggestion with this confidence or more (0 to 1; rules are 1)",
    )
    add_member(parser)

    def run(conn: Connection, member: Member, args: argparse.Namespace) -> int:
        if args.approve_above is not None:
            outcome = approve_above(conn, member, trace_dir(), args.approve_above)
            if outcome is None:
                print("No suggestions at or above that confidence.")
                return 0
            return _report(outcome)
        _print_suggestions(pending_suggestions(conn), unmatched_stores(conn), args.each)
        return 0

    parser.set_defaults(handler=pack_command(run))


def _report(outcome: Outcome) -> int:
    if outcome.status != "done":
        raise CategorizeError(outcome.message)
    print(f"{outcome.changes} transactions categorized")
    return 0


def _print_suggestions(
    suggestions: Sequence[Suggestion], unmatched: Sequence[tuple[str, int]], each: bool
) -> None:
    """Descriptions are bank text, so they come last on a line and go through one_line."""
    groups = Counter((s.category, s.confidence, s.source, s.description) for s in suggestions)
    print(f"{len(suggestions)} suggestions waiting:")
    if each:
        for s in suggestions:
            amount = f"{s.cents / 100:.2f}"
            print(f"  {s.txn}  {s.posted_on}  {amount:>10}  {one_line(s.category)}", end="")
            print(f"  {_tidy(s.description)}")
    else:
        for (category, confidence, source, description), count in groups.items():
            print(f"  {one_line(category)} ({source}, {_score(confidence)})  {count} x", end="")
            print(f"  {_tidy(description)}")
    if unmatched:
        total = sum(count for _, count in unmatched)
        print(f"\n{total} transactions match no rule. Most frequent first:")
        for description, count in unmatched[:20]:
            print(f"  {count} x  {_tidy(description)}")
        if len(unmatched) > 20:
            print(f"  ... and {len(unmatched) - 20} more descriptions")


def _score(confidence: float | None) -> str:
    return "no score" if confidence is None else f"{confidence:.2f}"


def _tidy(text: str) -> str:
    return " ".join(one_line(text).split())


def configure_correct(parser: argparse.ArgumentParser) -> None:
    parser.description = "Set one transaction's category, and propose a rule for next time."
    parser.add_argument("txn", type=UUID, help="the id from `redoubt suggestions --each`")
    parser.add_argument("category")
    add_member(parser)

    def run(conn: Connection, member: Member, args: argparse.Namespace) -> int:
        outcome, rule = correct(
            conn, member, trace_dir(), [args.txn], args.category, current_category(conn, args.txn)
        )
        code = _report(outcome)
        return code if rule is None else proposed(rule)

    parser.set_defaults(handler=pack_command(run))
