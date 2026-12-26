"""What this pack adds to the web UI: the category queue, three forms, and CSV import.

These only translate between the harness's shapes and the functions the commands already use, so
the browser and the terminal follow the same rules.
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import get_args
from uuid import UUID

import psycopg
from psycopg.rows import TupleRow

from household_finance.categorize import (
    CategorizeError,
    SignedStore,
    correct,
    file_with_rule,
    reject_suggestions,
    rule_for,
    run_job,
    set_categories,
    shown_rule,
    sign,
    take_back,
)
from household_finance.generator.profiles import format_cents
from household_finance.importer import (
    ACCOUNT_KINDS,
    MAX_FILE_BYTES,
    NO_CATEGORIES,
    PROFILES,
    SYNTHETIC_MARKER_PREFIX,
    CsvProfile,
    ImportFileError,
    account_layout,
    find_account,
    import_data,
)
from household_finance.kinds import (
    INCOME,
    SUGGESTED,
    MatchKind,
    category_ids,
    changes_of,
    describe_add_rule,
    shop_names,
    shop_of,
    why_not_left_out,
)
from household_finance.layouts import ask_layout, fits
from household_finance.model_categories import ask_a_few
from household_finance.money_in import QUESTIONS, SAY_MONEY_IN, SayMoneyIn, open_money
from household_finance.new_categories import renamed, waiting
from household_finance.news import FinanceNews
from household_finance.payment_kinds import NO_KIND, PAYMENT_KINDS, SET_KIND, draft_kind
from household_finance.record import COUNT, HOW, FinanceRecord, stored_rules
from household_finance.sections import known, sections
from household_finance.splits import (
    SPLIT,
    UNSPLIT,
    SplitPurchase,
    can_be_split,
    draft_split,
    draft_unsplit,
    labels,
    split_now,
    to_cents,
    why_not_split,
)
from household_finance.starting_groups import FirstCategories, StartingForm
from household_finance.store_matches import (
    MATCH,
    UNMATCH,
    find_store,
    stored_matches,
    stores_now,
)
from household_finance.take_back import last_signed
from household_finance.trip_forms import TRIP_FORMS
from redoubt.agents import PackSpec
from redoubt.approvals import Outcome
from redoubt.members import Member
from redoubt.providers.base import ModelProvider
from redoubt.surface import (
    Draft,
    FileQuestion,
    FormField,
    Guesses,
    LastSigned,
    Leading,
    NextTime,
    PackSurface,
    QueueChoice,
    QueueItem,
    QueueView,
    SignedChoices,
    SurfaceError,
    Wording,
)

Connection = psycopg.Connection[TupleRow]
NEW_ACCOUNT = "(already exists)"
# Follows "suggested by" on the page.
SAID_BY = {"store": "this store's other purchases"}


def _txn_id(text: str) -> UUID:
    try:
        return UUID(text)
    except ValueError:
        raise SurfaceError("that is not a transaction id") from None


def _one_choice(choices: Sequence[QueueChoice]) -> tuple[str, str | None]:
    """(the category chosen, the one the person saw)"""
    made = {(choice.choice, choice.current) for choice in choices}
    if len(made) != 1:
        raise SurfaceError("choose one category for rows that have the same one now")
    ((category, seen),) = made
    return category, seen


class CategoryQueue:
    title = "Categories"

    def view(self, conn: Connection) -> QueueView:
        """Every shown transaction without a category, suggested ones first."""
        rows = conn.execute(
            "select t.id, t.norm_description, t.posted_on, t.amount_cents, a.name, c.name,"
            " s.source, s.confidence, t.norm_description not in (select f.norm_description"
            " from txn f where f.category_id is not null and f.superseded_by is null)"
            " from txn t join account a on a.id = t.account_id"
            " left join category_suggestion s on s.txn_id = t.id and s.status = 'pending'"
            " left join category c on c.id = s.category_id"
            " where t.category_id is null and t.superseded_by is null"
            " and t.transfer_pair_id is null"
            " order by c.name nulls last, t.norm_description, t.posted_on, t.id"
        ).fetchall()
        shops = shop_names(conn)
        items = [
            QueueItem(
                id=str(row[0]),
                group=shop_of(shops, row[1]),
                label=row[1],
                detail=f"{row[2].isoformat()}  {format_cents(row[3])}  {row[4]}",
                current=None,
                suggested=row[5],
                source=SAID_BY.get(row[6], row[6] or ""),
                confidence=row[7],
                guess=row[6] in ("model", "classifier"),
                unseen=row[8],
            )
            for row in rows
        ]
        at_stake: Counter[str] = Counter()  # in cents, money in and out alike: both move a total
        for item, row in zip(items, rows, strict=True):
            at_stake[item.group] += abs(row[3])
        first = [
            Leading(group, f"{format_cents(cents)} in all")
            for group, cents in sorted(at_stake.items(), key=lambda pair: (-pair[1], pair[0]))
        ]
        names = sorted(category_ids(conn))
        return QueueView(items, names, first, sections(conn, names))

    def refresh(self, conn: Connection, member: Member, trace_root: Path) -> str:
        try:
            result = run_job(conn, member, trace_root, surface="web")
        except CategorizeError as error:
            raise SurfaceError(str(error)) from None
        left = result.unmatched + result.rejected
        return f"{result.summary}, {left} still need a choice"

    def guess(
        self,
        conn: Connection,
        member: Member,
        trace_root: Path,
        pack: PackSpec,
        provider: ModelProvider,
        master_key: bytes,
        asked: Sequence[str],
    ) -> Guesses:
        if not category_ids(conn):
            raise SurfaceError("there are no categories to choose from yet; add some first")
        try:
            return ask_a_few(conn, member, trace_root, pack, provider, master_key, asked)
        except CategorizeError as error:
            raise SurfaceError(str(error)) from None

    def decide(
        self, conn: Connection, member: Member, trace_root: Path, choices: Sequence[QueueChoice]
    ) -> Outcome:
        items = [
            {"txn": str(_txn_id(c.id)), "was": c.current, "category": c.choice} for c in choices
        ]
        reason = "chosen in the review screen"
        return set_categories(conn, member, trace_root, items, reason, "web review")

    def correct(
        self, conn: Connection, member: Member, trace_root: Path, choices: Sequence[QueueChoice]
    ) -> tuple[Outcome, UUID | None]:
        category, seen = _one_choice(choices)
        txns = [_txn_id(choice.id) for choice in choices]
        try:
            return correct(conn, member, trace_root, txns, category, seen, others_left_out=True)
        except CategorizeError as error:
            raise SurfaceError(str(error)) from None

    def next_time(self, conn: Connection, choices: Sequence[QueueChoice]) -> NextTime | None:
        category, _ = _one_choice(choices)
        if category not in category_ids(conn):
            return None  # saving it says so
        found = rule_for(conn, [_txn_id(c.id) for c in choices], category, others_left_out=True)
        if found is None:
            return None
        rule, count = found
        return NextTime(
            "Also add a rule, so that the next one is suggested",
            [
                ("Rule", f"A description that {HOW[rule.match]} {rule.pattern}: {category}"),
                ("Of these rows", f"it matches {count} of {len(choices)}"),
                *describe_add_rule(conn, rule),
            ],
            shown_rule(rule),
        )

    def decide_for_next_time(
        self,
        conn: Connection,
        member: Member,
        trace_root: Path,
        choices: Sequence[QueueChoice],
        values: Mapping[str, str],
    ) -> Outcome:
        category, seen = _one_choice(choices)
        txns = [_txn_id(choice.id) for choice in choices]
        try:
            return file_with_rule(conn, member, trace_root, txns, category, seen, values)
        except CategorizeError as error:
            raise SurfaceError(str(error)) from None

    def sign(
        self,
        conn: Connection,
        member: Member,
        trace_root: Path,
        signature: UUID,
        signed: Sequence[SignedChoices],
        changes: int,
    ) -> Outcome:
        stores: list[SignedStore] = []
        for one in signed:
            category, seen = _one_choice(one.choices)
            txns = [_txn_id(choice.id) for choice in one.choices]
            stores.append(SignedStore(one.how, category, seen, txns, one.values))
        try:
            return sign(conn, member, trace_root, signature, stores, changes)
        except CategorizeError as error:
            raise SurfaceError(str(error)) from None

    def last_signed(self, conn: Connection) -> LastSigned | None:
        return last_signed(conn)

    def take_back(
        self, conn: Connection, member: Member, trace_root: Path, signature: UUID, changes: int
    ) -> Outcome:
        try:
            return take_back(conn, member, trace_root, signature, changes)
        except CategorizeError as error:
            raise SurfaceError(str(error)) from None

    def reject(self, conn: Connection, member: Member, trace_root: Path, ids: Sequence[str]) -> int:
        try:
            return reject_suggestions(conn, member, trace_root, [_txn_id(i) for i in ids])
        except CategorizeError as error:
            raise SurfaceError(str(error)) from None


class CategoryForm:
    name = "category"
    title = "Add categories"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        help_text = "Separate several with commas. Money coming in belongs in one named Income."
        return [FormField("names", "Names", help_text)]

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft:
        names = [name.strip() for name in values.get("names", "").split(",") if name.strip()]
        return Draft("add_category", {"names": names}, len(names))


class SuggestedForm:
    """Rename, merge or drop suggested categories. Each field's name holds the proposal it is
    about, so a form left open can't change a list that came later."""

    name = "suggested"
    title = "Change the suggested categories"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        found = waiting(conn)
        if found is None:
            return []
        proposal, payload = found
        help_text = "Rename it, give it another's name to merge the two, or clear it to drop it."
        return [
            FormField(
                f"{proposal}/{category.name}",
                category.name,
                help_text if number == 0 else "",
                default=category.name,
                required=False,
            )
            for number, category in enumerate(payload.categories)
        ]

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft:
        found = waiting(conn)
        if found is None or {name.partition("/")[0] for name in values} != {str(found[0])}:
            raise SurfaceError("that list is no longer waiting; look at the page again")
        names = {name.partition("/")[2]: value for name, value in values.items()}
        try:
            payload = renamed(conn, found[1], names)
        except CategorizeError as error:
            raise SurfaceError(str(error)) from None
        return Draft(SUGGESTED, payload, len(payload["categories"]), replaces=found[0])


LEAVE_OUT = "Leave it out"


class TotalsForm:
    name = "totals"
    title = "Leave a category out of totals"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        out = conn.execute("select name from category where not in_totals order by name").fetchall()
        now = f"Left out now: {', '.join(str(row[0]) for row in out)}." if out else ""
        names = _spending_categories(conn)
        help_text = f"For card payments and moves to savings, not real spending. {now}".strip()
        return [
            FormField(
                "category", "Category", help_text, options=names, sections=sections(conn, names)
            ),
            FormField("totals", "In totals", options=(LEAVE_OUT, COUNT), default=LEAVE_OUT),
        ]

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft:
        choice = values.get("totals", "")
        if choice not in (LEAVE_OUT, COUNT):
            raise SurfaceError(f"choose {LEAVE_OUT!r} or {COUNT!r}")
        payload = {"category": values.get("category", ""), "in_totals": choice == COUNT}
        return Draft("set_category_totals", payload, 1)


class SectionForm:
    name = "section"
    title = "Move a category to another section"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        names = tuple(sorted(category_ids(conn)))
        if not names:
            return []
        help_text = "Only where it is listed when you choose one. No total changes."
        return [
            FormField(
                "category", "Category", help_text, options=names, sections=sections(conn, names)
            ),
            FormField("section", "Section", options=known(conn)),
            FormField("new", "Or a new section", "Used in place of the one above.", required=False),
        ]

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft:
        section = values.get("new", "").strip() or values.get("section", "")
        # Written as it is already, so that "car" doesn't make a second Car.
        same = {name.casefold(): name for name in known(conn)}
        payload = {
            "category": values.get("category", ""),
            "section": same.get(section.casefold(), section),
        }
        return Draft("set_category_section", payload, 1)


class RuleForm:
    name = "rule"
    title = "Add a rule"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        names = tuple(sorted(category_ids(conn)))
        return [
            FormField("pattern", "Description", "At least 3 characters. Case is ignored."),
            FormField("match", "Match", options=get_args(MatchKind), default="contains"),
            FormField("category", "Category", options=names, sections=sections(conn, names)),
            FormField("priority", "Priority", "Lower runs first.", default="100"),
        ]

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft:
        names = ("pattern", "match", "category", "priority")
        return Draft("add_rule", {name: values.get(name, "") for name in names}, 1)


class RemoveRuleForm:
    name = "remove_rule"
    title = "Remove a rule"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        rules = tuple(rule.label for rule in stored_rules(conn))
        help_text = "What it filed keeps its category. It suggests nothing from then on."
        return [FormField("rule", "Rule", help_text, options=rules)] if rules else []

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft:
        chosen = next((r for r in stored_rules(conn) if r.label == values.get("rule")), None)
        if chosen is None:
            raise SurfaceError("that rule is not in use any more; look at the page again")
        payload = {
            "rule": chosen.id,
            "pattern": chosen.pattern,
            "match": chosen.match,
            "category": chosen.category,
        }
        return Draft("remove_rule", payload, 1)


class MatchForm:
    name = "match_stores"
    title = "Mark two names as one store"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        help_text = "As Review shows it, or any way the bank writes it."
        return [
            FormField("name", "This name", help_text),
            FormField("store", "Is this store", "What both are called from then on."),
        ]

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft:
        stores = stores_now(conn)
        try:
            name = find_store(stores, values.get("name", ""))
            store = find_store(stores, values.get("store", ""))
        except ValueError as error:
            raise SurfaceError(str(error)) from None
        if name == store:
            raise SurfaceError(f"those are one store already: {store.upper()}")
        return Draft(MATCH, {"name": name, "store": store}, 1)


class UnmatchForm:
    """Filled in by what the Agent screen lists, so there is nothing to type."""

    name = "unmatch_stores"
    title = "Take back a store match"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        return []

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft:
        chosen = next((m for m in stored_matches(conn) if str(m.id) == values.get("match")), None)
        if chosen is None:
            raise SurfaceError("that match is not in use any more; look at the page again")
        payload = {"match": chosen.id, "name": chosen.name, "store": chosen.store}
        return Draft(UNMATCH, payload, 1)


class PaymentKindForm:
    name = "payment_kind"
    title = "Say what a regular payment is for"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        help_text = "As Regular payments shows it, or any way the bank writes it."
        kinds = (*PAYMENT_KINDS, NO_KIND)
        return [
            FormField("store", "Payment to", help_text),
            FormField("kind", "What it is for", options=kinds, default=PAYMENT_KINDS[0]),
        ]

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft:
        kind = values.get("kind", "")
        try:
            payload, rows = draft_kind(
                conn, values.get("store", ""), None if kind == NO_KIND else kind
            )
        except ValueError as error:
            raise SurfaceError(str(error)) from None
        return Draft(SET_KIND, payload, rows)


class ExpectedForm:
    """Only ever filled in by an odd charge in the letter, or by What you taught me: a person has
    nothing to type here."""

    name = "expect_charge"
    title = "Mark a charge as expected"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        return []

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft:
        try:
            cents = int(values["cents"])
            payload = {"store": values["store"], "flag": values["flag"], "cents": cents}
        except (KeyError, ValueError):
            raise SurfaceError("that is not a charge; look at the page again") from None
        return Draft("expect_charge", {**payload, "expected": values.get("expected") == "yes"}, 1)


class PurchaseTotalsForm:
    """Filled in by a button on a row, so there is nothing to type."""

    name = "purchase_totals"
    title = "Leave one purchase out of totals"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        return []

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft:
        txn, count = _txn_id(values.get("id", "")), values.get("count") == "yes"
        if not count and (why := why_not_left_out(conn, txn)) is not None:
            raise SurfaceError(why)
        return Draft("set_purchase_totals", {"txn": str(txn), "in_totals": count}, 1)


class SplitForm:
    name = "split"
    title = "Split a purchase"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        purchases, names = tuple(labels(can_be_split(conn))), _spending_categories(conn)
        if not purchases or not names:
            return []
        help_text = "The newest 100. For an older one: redoubt split find, in the terminal."
        return [
            FormField("purchase", "Purchase", help_text, options=purchases),
            FormField("category", "Part of it was", options=names, sections=sections(conn, names)),
            FormField("amount", "Which came to", "Such as 24.50. The rest stays where it is."),
        ]

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft:
        chosen = labels(can_be_split(conn)).get(values.get("purchase", ""))
        if chosen is None:
            raise SurfaceError("that purchase is not in the list any more; look at the page again")
        try:
            cents = to_cents(values.get("amount", ""))
        except ValueError as error:
            raise SurfaceError(str(error)) from None
        category = values.get("category", "")
        if category not in category_ids(conn):
            raise SurfaceError("choose a category")
        payload = draft_split(chosen.id, {category: cents})
        if (why := why_not_split(conn, SplitPurchase.model_validate(payload))) is not None:
            raise SurfaceError(why)
        return Draft(SPLIT, payload, 1)


class UnsplitForm:
    name = "unsplit"
    title = "Take back a split"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        purchases = tuple(labels(split_now(conn)))
        help_text = "All of it goes back under one category."
        return (
            [FormField("purchase", "Purchase", help_text, options=purchases)] if purchases else []
        )

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft:
        chosen = labels(split_now(conn)).get(values.get("purchase", ""))
        if chosen is None:
            raise SurfaceError("that purchase is not split any more; look at the page again")
        return Draft(UNSPLIT, draft_unsplit(chosen), len(chosen.parts))


def _spending_categories(conn: Connection) -> tuple[str, ...]:
    return tuple(name for name in sorted(category_ids(conn)) if name != INCOME)


def _generated_layout(data: bytes) -> CsvProfile | None:
    """The layout a file from `redoubt generate` names on its first line. Whether the file really
    is generated is decided later, by its signature."""
    first = data.partition(b"\n")[0]
    if not first.startswith(SYNTHETIC_MARKER_PREFIX):
        return None
    words = first.split()
    return next((p for p in PROFILES.values() if f"profile={p.name}".encode() in words), None)


class MoneyInForm:
    """Filled in by one of the answers under a question in the letter, so there is nothing to type.
    The page sends what the question showed, and an answer to figures that have changed is
    refused."""

    name = "money_in"
    title = "Say what some money in is"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        return []

    def draft(self, conn: Connection, values: Mapping[str, str]) -> Draft:
        kind, answer = values.get("kind", ""), values.get("answer", "")
        if kind not in QUESTIONS or answer not in ("yes", "refund", "unsure"):
            raise SurfaceError("that is not one of the answers; look at the page again")
        found = open_money(conn, values.get("store", ""), kind)
        shown = (values.get("count"), values.get("cents"))
        if not found.transactions or shown != (str(len(found.transactions)), str(found.cents)):
            raise SurfaceError("this has changed since the page was shown; look at it again")
        payload = SayMoneyIn.model_validate(
            {"kind": kind, "answer": answer, "transactions": found.transactions}
        )
        return Draft(SAY_MONEY_IN, payload.model_dump(mode="json"), changes_of(conn, payload))


class CsvImporter:
    title = "Import a bank file"

    def fields(self, conn: Connection) -> Sequence[FormField]:
        rows = conn.execute("select name from account order by name").fetchall()
        known = ", ".join(str(row[0]) for row in rows)
        return [
            FormField(
                "account",
                "Account",
                f"Existing: {known}." if known else "A name such as 'Visa ...1234'.",
            ),
            FormField("kind", "New account's type", options=(NEW_ACCOUNT, *ACCOUNT_KINDS)),
        ]

    def run(
        self,
        conn: Connection,
        member: Member | None,
        trace_root: Path,
        data: bytes,
        values: Mapping[str, str],
        sure: bool = False,
    ) -> Sequence[str] | FileQuestion:
        account = values.get("account", "").strip()
        kind = values.get("kind", NEW_ACCOUNT)
        named = values.get("profile")  # a script may name a built-in layout; the page never does
        if not account or kind not in (NEW_ACCOUNT, *ACCOUNT_KINDS):
            raise SurfaceError("choose an account and its type")
        if named is not None and named not in PROFILES:
            raise SurfaceError("no file layout has that name")
        kind = None if kind == NEW_ACCOUNT else kind
        try:
            found = find_account(conn, account, kind)  # before asking, not after they answered
            layout: CsvProfile | ImportFileError | None = (
                PROFILES[named] if named is not None else _generated_layout(data)
            )
            changed = False
            if layout is None and found is not None:
                layout = account_layout(conn, found[0])
                if layout is not None and not fits(data, layout):
                    layout, changed = None, True
            if layout is None and len(data) <= MAX_FILE_BYTES:
                try:
                    asked = ask_layout(data, values, changed=changed)
                except ImportFileError as error:
                    layout = error
                else:
                    if asked.layout is None or not sure:
                        return asked.question
                    layout = asked.layout
            summary, notes = import_data(
                conn,
                data,
                trace_root,
                profile=layout or ImportFileError("the file is too large"),
                account=account,
                kind=kind,
                imported_by=None if member is None else str(member.id),
                must_be_first=member is None,
                surface="web",
            )
        except ImportFileError as error:
            raise SurfaceError(str(error)) from None
        return [
            f"{summary.rows_seen} rows read; {summary.rows_added} added,"
            f" {summary.duplicates} already imported",
            f"{summary.rows_superseded} pending rows replaced by their posted version",
            f"{summary.transfers_paired} transfers paired",
            *(
                [f"{summary.to_ask} deposits need an answer from you. The letter asks about them"]
                if summary.to_ask
                else []
            ),
            *(f"Left unpaired: {line}" for line in summary.ambiguous_transfers),
            *(f"Replaced at another amount: {line}" for line in summary.amounts_changed),
            *(f"Still pending, but not in this file: {line}" for line in summary.dropped_pending),
            f"Data origin: {summary.origin}",
            # The page offers a list right below, so it doesn't send anyone to the terminal.
            *(f"Note: {note}" for note in notes + summary.notes if note != NO_CATEGORIES),
        ]


SURFACE = PackSurface(
    queue=CategoryQueue(),
    forms=(
        SuggestedForm(),
        CategoryForm(),
        TotalsForm(),
        SectionForm(),
        RuleForm(),
        RemoveRuleForm(),
        MatchForm(),
        UnmatchForm(),
        PaymentKindForm(),
        ExpectedForm(),
        PurchaseTotalsForm(),
        SplitForm(),
        UnsplitForm(),
        *TRIP_FORMS,
        MoneyInForm(),
        StartingForm(),
    ),
    starting=FirstCategories(),
    importer=CsvImporter(),
    record=FinanceRecord(),
    news=FinanceNews(),
    wording=Wording(
        example="How much did I spend on groceries last month?",
        item="transaction",
        group="store",
        guarded="category or rule",
    ),
)
