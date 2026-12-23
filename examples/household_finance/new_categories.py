"""Suggest a household's categories from what it imported (design section 4).

A new household has no categories, so there is nothing to sort its transactions into. Here the
local model says which category of a short, fixed list each store fits. What comes out is one
proposal. The person can rename, merge and drop categories before approving it, and approving adds
the categories without setting any transaction's.
"""

import argparse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import TupleRow

from household_finance.categorize import CategorizeError, model_tools, propose
from household_finance.kinds import (
    CARD_PAYMENTS,
    INCOME,
    KINDS,
    SUGGESTED,
    AddSuggestedCategories,
    OpenStore,
    category_ids,
    category_name,
    describe_suggested_categories,
    open_shops,
)
from household_finance.model_categories import ModelResult, Note, ask_in_batches
from redoubt.agents import PackSpec
from redoubt.approvals import Outcome, reject
from redoubt.ask import one_line, trace_dir
from redoubt.members import Member
from redoubt.providers.base import ModelProvider

Connection = psycopg.Connection[TupleRow]
# The model picks from these and can't add to them. A name it made up would be bank text's way
# onto the card, and two runs would not agree on a name.
STARTER = (
    "Groceries",
    "Dining",
    "Shopping",
    "Gas",
    "Transport",
    "Travel",
    "Health",
    "Personal care",
    "Entertainment",
    "Subscriptions",
    "Housing",
    "Utilities",
    "Phone and internet",
    "Insurance",
    "Children",
    "Pets",
    "Education",
    "Gifts and donations",
    "Fees and taxes",
    INCOME,
    CARD_PAYMENTS,
)


@dataclass(frozen=True)
class Suggested:
    job: ModelResult
    proposal: UUID | None  # None: no new category is needed
    fit_existing: int  # stores that belong in a category the household has


def waiting(conn: Connection) -> tuple[UUID, AddSuggestedCategories] | None:
    """The newest suggested list that nobody has decided yet."""
    row = conn.execute(
        "select id, payload from proposal where kind = %s and status = 'pending'"
        " and expires_at > now() order by created_at desc, id limit 1",
        (SUGGESTED,),
    ).fetchone()
    return None if row is None else (row[0], AddSuggestedCategories.model_validate(row[1]))


def suggest_categories(
    conn: Connection,
    member: Member,
    root: Path,
    pack: PackSpec,
    provider: ModelProvider,
    master_key: bytes,
) -> Suggested:
    already = waiting(conn)
    if already is not None:
        raise CategorizeError(
            f"a suggested list is waiting already: approve, revise or reject {already[0]} first"
        )
    existing = sorted(category_ids(conn))
    known = {name.lower() for name in existing}
    new = [name for name in STARTER if name.lower() not in known]
    stores: dict[str, list[str]] = {}
    fit_existing = 0

    def save(
        job: ModelResult,
        batch: Sequence[OpenStore],
        answers: dict[int, str],
        note: Note,
    ) -> None:
        nonlocal fit_existing  # `=` here would otherwise make a new variable in this function
        for number, name in answers.items():
            store = batch[number - 1]
            if name in new:
                stores.setdefault(name, []).append(store.store)
            else:
                fit_existing += 1
        note("kept for a proposal")

    what = "ask the local model which categories are needed"
    job = ask_in_batches(
        conn,
        member,
        root,
        pack,
        provider,
        master_key,
        existing + new,
        find=open_shops,
        what=what,
        save=save,
    )
    if not stores:
        return Suggested(job, None, fit_existing)
    payload = {
        "job": str(job.job_id),
        "categories": [{"name": name, "stores": stores[name]} for name in new if name in stores],
    }
    why = "the local model matched the stores you imported to a list of common categories"
    proposal = propose(conn, member, root, SUGGESTED, payload, why, "category suggest", len(stores))
    return Suggested(job, proposal, fit_existing)


def renamed(
    conn: Connection, payload: AddSuggestedCategories, names: Mapping[str, str]
) -> dict[str, Any]:
    """The payload with new names: `names` maps each category's name to the one to use. Two with
    the same new name become one, and an empty name drops the category."""
    merged: dict[str, dict[str, Any]] = {}
    for category in payload.categories:
        wanted = names.get(category.name, category.name).strip()
        if not wanted:
            continue
        try:
            name = category_name(wanted)
        except ValueError as error:
            raise CategorizeError(f"{wanted!r}: {error}") from None
        merged.setdefault(name.lower(), {"name": name, "stores": []})["stores"] += category.stores
    if not merged:
        raise CategorizeError("that drops every category; reject the list instead")
    for name in category_ids(conn):
        if name.lower() in merged:
            raise CategorizeError(
                f"you already have a category named {name!r}: drop this one, and"
                " `redoubt categorize --model` can suggest yours for its stores"
            )
    result = {"job": str(payload.job), "categories": list(merged.values())}
    if result == payload.model_dump(mode="json"):
        raise CategorizeError("nothing was changed")
    return result


def revise(
    conn: Connection, member: Member, root: Path, proposal: UUID, names: Mapping[str, str]
) -> UUID:
    """Propose the changed list, then close the old one. A stored proposal is never edited (ADR
    0014), so what a person approves is always what they were shown."""
    found = waiting(conn)
    if found is None or found[0] != proposal:
        raise CategorizeError(f"{proposal} is not a suggested list that is waiting")
    unknown = sorted(set(names) - {category.name for category in found[1].categories})
    if unknown:
        raise CategorizeError(f"the list has no category named {unknown[0]!r}")
    payload = renamed(conn, found[1], names)
    size = len(payload["categories"])
    made = propose(
        conn, member, root, SUGGESTED, payload, "you changed the list", "category revise", size
    )
    outcome: Outcome = reject(conn, KINDS, proposal, member.id, root, note=f"replaced by {made}")
    if outcome.status not in ("done", "already"):
        raise CategorizeError(
            f"the changed list {made} is waiting, but the old one was not closed: {outcome.message}"
        )
    return made


# --- the commands ---


def show(conn: Connection, proposal: UUID) -> None:
    found = waiting(conn)
    if found is None or found[0] != proposal:
        return  # someone else decided it in the last moment
    for label, text in describe_suggested_categories(conn, found[1]):
        print(f"  {one_line(label)}: {one_line(text)}")
    print("Nothing is added yet. To change the list first:")
    print(f'  redoubt category revise {proposal} --rename "Dining=Eating out" --drop Pets')
    print("  Giving two the same name merges them.")
    print(f"To add these: redoubt approve {proposal}")


def run_suggest(conn: Connection, member: Member, args: argparse.Namespace) -> int:
    result = suggest_categories(conn, member, trace_dir(), *model_tools())
    job = result.job
    for notice in job.notices:
        print(f"Notice: {one_line(notice)}")
    if job.stopped:
        print(f"It stopped early: {one_line(job.stopped)}. {job.left} stores were not looked at.")
    if result.fit_existing:
        print(f"{result.fit_existing} stores fit categories you have: redoubt categorize --model")
    if result.proposal is None:
        print("No new category is suggested.")
    else:
        print("Suggested by the local model, which guesses. Check the stores in each:")
        show(conn, result.proposal)
    print(f"Trace of the model's job: {job.job_id}")
    return 1 if job.stopped and result.proposal is None else 0


def run_revise(conn: Connection, member: Member, args: argparse.Namespace) -> int:
    names: dict[str, str] = {}
    for old, new in [*args.rename, *((name, "") for name in args.drop)]:
        if old in names:
            raise CategorizeError(f"{old!r} is changed twice")
        names[old] = new
    show(conn, revise(conn, member, trace_dir(), args.proposal, names))
    return 0


def rename_pair(text: str) -> tuple[str, str]:
    old, equals, new = text.partition("=")
    if not (equals and old.strip() and new.strip()):
        raise argparse.ArgumentTypeError("write it as OLD=NEW")
    return old.strip(), new.strip()
