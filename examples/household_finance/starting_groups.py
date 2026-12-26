"""The first list of categories, made on the page right after the first import (#202, ADR 0051).

The local model says which category of a fixed list each store fits, as `redoubt category suggest`
does. The person sees each group with its stores, and can rename, join or drop one. Saving adds the
names and nothing else. When there is no model, or it finds nothing, the fixed list itself is
offered, without stores.
"""

from collections.abc import Mapping, Sequence
from pathlib import Path

from household_finance.batches import STOPPED, Watch
from household_finance.categorize import CategorizeError, Connection
from household_finance.kinds import (
    CARD_PAYMENTS,
    INCOME,
    SUGGESTED,
    category_ids,
    describe_suggested_categories,
    open_shops,
)
from household_finance.new_categories import STARTER, relabelled, suggest_categories, waiting
from household_finance.stores import normalize
from redoubt.agents import PackSpec
from redoubt.members import Member
from redoubt.providers.base import ModelProvider
from redoubt.surface import Draft, FormField, StartingGroup, StartingGroups, SurfaceError

EFFECT = "If you approve"  # the card's line on that; `intro` says it in this page's words
PLAIN = "plain"  # stands where a suggested list has its proposal's id
OWN = (INCOME, CARD_PAYMENTS)  # an answer about pay or a card payment adds these by itself


def _wanted(conn: Connection) -> bool:
    return not set(category_ids(conn)) - set(OWN) and bool(open_shops(conn))


def _plain(conn: Connection) -> list[str]:
    known = {name.lower() for name in category_ids(conn)}
    return [name for name in STARTER if name.lower() not in known]


class FirstCategories:
    title = "Your starting categories"
    form = "starting_groups"

    def view(self, conn: Connection) -> StartingGroups | None:
        found = waiting(conn)
        if found is not None:
            proposal, payload = found
            lines = describe_suggested_categories(conn, payload)
            count = len(payload.categories)
            return StartingGroups(
                list=str(proposal),
                intro="The model on this computer sorted your stores into these. It guesses, so"
                " some are in the wrong place. Saving adds the names only. You check where each"
                " store goes later.",
                groups=[StartingGroup(name, text) for name, text in lines[:count]],
                notes=[f"{name}: {text}." for name, text in lines[count:] if name != EFFECT],
                suggested=True,
            )
        if not _wanted(conn):
            return None
        return StartingGroups(
            list=PLAIN,
            intro="A plain list to start from. Nothing here was read from your stores. Drop what"
            " you don't need, and rename the rest as you like.",
            groups=[StartingGroup(name) for name in _plain(conn)],
        )

    def suggest(
        self,
        conn: Connection,
        member: Member,
        trace_root: Path,
        pack: PackSpec,
        provider: ModelProvider,
        master_key: bytes,
        watch: Watch,
    ) -> str:
        if not _wanted(conn):
            raise SurfaceError("you have categories already")
        try:
            found = suggest_categories(
                conn, member, trace_root, pack, provider, master_key, surface="web", watch=watch
            )
        except CategorizeError as error:
            raise SurfaceError(str(error)) from None
        job = found.job
        left = "1 store was" if job.left == 1 else f"{job.left} stores were"
        if job.stopped == STOPPED:
            return f"You stopped it. {left} not looked at."
        if job.stopped:
            return (
                f"The model could not read {job.left} of your stores. What it said: {job.stopped}."
            )
        return "" if found.proposal else "The model had no answer for any store."


class StartingForm:
    """What the person made of the list. Each group sends `name:` with the name to use, or nothing
    to drop it, and `into:` if it was joined with another. Its fields are the page's own, so it is
    not offered as a form to fill in."""

    name = FirstCategories.form
    title = "Save your starting categories"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        return []

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft:
        found = waiting(conn)
        shown = values.get("list")
        if shown != (PLAIN if found is None else str(found[0])):
            raise SurfaceError("this list has changed since it was shown; look at the page again")
        groups = _plain(conn) if found is None else [c.name for c in found[1].categories]
        if {key for key in values if key.startswith("name:")} != {f"name:{g}" for g in groups}:
            raise SurfaceError("this list has changed since it was shown; look at the page again")
        names = _final_names(groups, values)
        if found is None:
            kept = list(dict.fromkeys(name for name in names.values() if name))  # joined ones once
            return Draft("add_category", {"names": kept}, len(kept))
        try:
            payload = relabelled(conn, found[1], names)
        except CategorizeError as error:
            raise SurfaceError(str(error)) from None
        return Draft(SUGGESTED, payload, len(payload["categories"]), replaces=found[0])


def _final_names(groups: Sequence[str], values: Mapping[str, str]) -> dict[str, str]:
    """Each group's name to use; "" drops it. Two may share a name only if a person joined them:
    the same name typed twice is more likely a slip, and would put their stores together."""
    own = {g: normalize(values[f"name:{g}"]) for g in groups}
    into = {g: values[f"into:{g}"] for g in groups if values.get(f"into:{g}")}
    for group, target in into.items():
        if target not in own or target in into or target == group or not own[target]:
            raise SurfaceError(f"{group!r} can't be joined with {target!r}; look at both again")
    left = [name for group, name in own.items() if name and group not in into]
    if not left:
        raise SurfaceError("keep at least one")
    twice = [name for name in left if [n.lower() for n in left].count(name.lower()) > 1]
    if twice:
        raise SurfaceError(f"two of them are called {twice[0]!r}; rename one, or join them")
    return {group: own[into.get(group, group)] for group in groups}
