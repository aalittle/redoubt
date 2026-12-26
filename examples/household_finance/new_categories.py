"""Suggest a household's categories from what it imported (design section 4).

A new household has no categories, so there is nothing to sort its transactions into. Here the
local model says which category of a short, fixed list each store fits. What comes out is one
proposal. The person can rename, merge and drop categories before approving it, and approving adds
the categories without setting any transaction's.
"""

import argparse
from collections.abc import Collection, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import TupleRow
from pydantic import ValidationError

from household_finance.batches import ModelResult, Watch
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
from household_finance.model_categories import Said, ask_in_batches
from redoubt.agents import PackSpec
from redoubt.approvals import reject, take_place_of
from redoubt.ask import one_line, trace_dir
from redoubt.members import Member
from redoubt.providers.base import ModelProvider
from redoubt.review import labelled
from redoubt.sessions import Surface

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


def _all_waiting(conn: Connection) -> list[tuple[UUID, AddSuggestedCategories]]:
    """Every suggested list that nobody has decided yet, oldest first."""
    rows = conn.execute(
        "select id, payload from proposal where kind = %s and status = 'pending'"
        " and expires_at > now() order by created_at, id",
        (SUGGESTED,),
    ).fetchall()
    found: list[tuple[UUID, AddSuggestedCategories]] = []
    for proposal, payload in rows:
        # One stored by another version of this pack can't be applied, so it isn't waiting.
        with suppress(ValidationError):
            found.append((proposal, AddSuggestedCategories.model_validate(payload)))
    return found


def waiting(conn: Connection) -> tuple[UUID, AddSuggestedCategories] | None:
    """The suggested list to decide on. There is at most one, but for the moment of a change."""
    lists = _all_waiting(conn)
    return lists[-1] if lists else None


def suggest_categories(
    conn: Connection,
    member: Member,
    root: Path,
    pack: PackSpec,
    provider: ModelProvider,
    master_key: bytes,
    *,
    surface: Surface = "cli",
    watch: Watch = lambda _asked, _all: True,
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
        note: Said,
    ) -> None:
        nonlocal fit_existing  # `=` here would otherwise make a new variable in this function
        for number, name in answers.items():
            store = batch[number - 1]
            if name in new:
                stores.setdefault(name, []).append(store.store)
            else:
                fit_existing += 1
        note("kept for a proposal")

    proposal: UUID | None = None

    def finish(job: ModelResult) -> None:
        nonlocal proposal, fit_existing
        # Someone may have added one of these while the model worked.
        now = {name.lower() for name in category_ids(conn)}
        needed = [name for name in new if name in stores and name.lower() not in now]
        fit_existing += sum(len(stores[name]) for name in stores if name not in needed)
        if not needed:
            return
        payload = {
            "job": str(job.job_id),
            "categories": [{"name": name, "stores": stores[name]} for name in needed],
        }
        why = "the local model matched the stores you imported to a list of common categories"
        source = "category suggest" if surface == "cli" else "starting categories"
        proposal = propose(conn, member, root, SUGGESTED, payload, why, source, len(needed))
        first = _all_waiting(conn)[0][0]
        if first != proposal:  # two of these ran at once. Each looks after saving, so one sees it.
            reject(conn, KINDS, proposal, member.id, root, note=f"{first} was first")
            raise CategorizeError(f"another suggested list came first: {first}")

    job = ask_in_batches(
        conn,
        member,
        root,
        pack,
        provider,
        master_key,
        existing + new,
        find=open_shops,
        what="ask the local model which categories are needed",
        save=save,
        finish=finish,
        surface=surface,
        watch=watch,
    )
    return Suggested(job, proposal, fit_existing)


def renamed(
    conn: Connection, payload: AddSuggestedCategories, names: Mapping[str, str]
) -> dict[str, Any]:
    """`relabelled`, for someone who asked for a change and must hear that there was none."""
    result = relabelled(conn, payload, names)
    if result == payload.model_dump(mode="json"):
        raise CategorizeError("nothing was changed")
    return result


def relabelled(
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
    return {"job": str(payload.job), "categories": list(merged.values())}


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
    outcome = take_place_of(conn, KINDS, proposal, made, member.id, root)
    if outcome.status != "done":
        raise CategorizeError(outcome.message)
    return made


# --- the commands ---


def show(conn: Connection, proposal: UUID) -> None:
    found = waiting(conn)
    if found is None or found[0] != proposal:
        return  # someone else decided it in the last moment
    for label, text in describe_suggested_categories(conn, found[1]):
        print("\n".join(labelled(one_line(label), text)))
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
    found = waiting(conn)
    known = {category.name for category in found[1].categories} if found else set[str]()
    names: dict[str, str] = {}
    pairs = [rename_pair(text, known) for text in args.rename]
    for old, new in [*pairs, *((name, "") for name in args.drop)]:
        if old in names:
            raise CategorizeError(f"{old!r} is changed twice")
        names[old] = new
    show(conn, revise(conn, member, trace_dir(), args.proposal, names))
    return 0


def rename_pair(text: str, known: Collection[str]) -> tuple[str, str]:
    """OLD=NEW. A name may hold an `=` itself, so split where OLD is a category in the list."""
    cuts = [i for i, char in enumerate(text) if char == "="]
    pairs = [(text[:i].strip(), text[i + 1 :].strip()) for i in cuts]
    pairs = [(old, new) for old, new in pairs if old and new]
    if not pairs:
        raise CategorizeError(f"write {text!r} as OLD=NEW")
    fits = [pair for pair in pairs if pair[0] in known]
    if len(fits) > 1:
        raise CategorizeError(f"{text!r} can be read in two ways; change it on the page instead")
    return fits[0] if fits else pairs[0]
