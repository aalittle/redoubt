"""What this pack can write once an owner approves: categories, rules, a transaction's category.

Each kind is a payload model, one apply function, and one function that describes it for the
approval card. The harness runs them; nothing else in the pack may write these tables.
"""

import json
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from psycopg.rows import TupleRow
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from household_finance.generator.profiles import format_cents
from household_finance.importer import normalize
from household_finance.locks import hold_rows
from household_finance.money_in import CARD_PAYMENT, SAY_MONEY_IN, SayMoneyIn
from household_finance.payment_kinds import (
    SET_KIND,
    SetPaymentKind,
    apply_set_payment_kind,
    describe_set_payment_kind,
)
from household_finance.sections import guessed, placed
from household_finance.splits import (
    IS_SPLIT,
    SPLIT,
    UNSPLIT,
    SplitPurchase,
    UnsplitPurchase,
    apply_split,
    apply_unsplit,
    describe_split,
    describe_unsplit,
)
from household_finance.store_matches import (
    MATCH,
    UNMATCH,
    MatchStores,
    UnmatchStores,
    apply_match_stores,
    apply_unmatch_stores,
    describe_match_stores,
    describe_unmatch_stores,
    matched_names,
    stores_now,
)
from household_finance.stores import store_name
from household_finance.take_back import (
    SIGN,
    TAKE_BACK,
    TakeBack,
    apply_take_back,
    describe_take_back,
)
from household_finance.trips import (
    ADD,
    PUT,
    REMOVE,
    TAKE_OUT,
    AddTrip,
    TripPurchases,
    apply_add,
    apply_put,
    apply_remove,
    apply_take_out,
    describe_add,
    describe_put,
    describe_remove,
    describe_take_out,
)
from household_finance.unusual import DOUBLE, Flagged
from redoubt.agents import MemoryType
from redoubt.approvals import (
    ApplyContext,
    ApplyError,
    Change,
    NotNow,
    ProposalKind,
    Signable,
    signature,
    together,
)
from redoubt.memory import memory_kind

Connection = psycopg.Connection[TupleRow]
MatchKind = Literal["exact", "prefix", "contains"]
SUGGESTED = "add_suggested_categories"
INCOME = "Income"  # ask.transactions leaves exactly this category out of spending
CARD_PAYMENTS = "Card payments"
SHOWN_ON_CARD = 8


def category_name(text: str) -> str:
    """Validators here must give the same result twice: a payload is read back when applied."""
    name = normalize(text)
    if not 1 <= len(name) <= 40:
        raise ValueError("a category name has 1 to 40 characters")
    if "," in name or name.lower() in ("any", "none"):  # `redoubt ask --set categories=A,B`
        raise ValueError("a category name can't have a comma, or be 'any' or 'none'")
    if name.lower() == INCOME.lower() and name != INCOME:
        raise ValueError(f"spell it {INCOME!r}: that exact name is what keeps it out of spending")
    return name


def fold(text: str) -> str:
    """One form for comparing. Upper-casing can undo the normalizing (Greek accents do), so repeat
    until nothing changes: a stored pattern must come back the same when it is checked again."""
    if text.isascii():
        return normalize(text).upper()
    for _ in range(5):
        folded = normalize(normalize(text).upper())
        if folded == text:
            break
        text = folded
    return text


def rule_pattern(text: str) -> str:
    pattern = fold(text)
    if len(pattern) < 3:  # the table checks this too; short patterns match nearly everything
        raise ValueError("a pattern needs at least 3 characters")
    return pattern


CategoryName = Annotated[str, AfterValidator(category_name)]


def section_name(text: str) -> str:
    name = normalize(text)
    if not 1 <= len(name) <= 40:
        raise ValueError("a section's name has 1 to 40 characters")
    return name


SectionName = Annotated[str, AfterValidator(section_name)]


class AddCategory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    names: list[CategoryName] = Field(min_length=1)

    @model_validator(mode="after")
    def no_repeats(self) -> "AddCategory":
        if len({name.lower() for name in self.names}) != len(self.names):
            raise ValueError("a category is listed twice")
        return self


class SuggestedCategory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: CategoryName
    stores: list[Annotated[str, Field(min_length=1)]] = Field(min_length=1)


class AddSuggestedCategories(BaseModel):
    """New categories, and which stores a model would put in each. `job` is the model's job."""

    model_config = ConfigDict(extra="forbid")
    job: UUID
    categories: list[SuggestedCategory] = Field(min_length=1)

    @model_validator(mode="after")
    def no_repeats(self) -> "AddSuggestedCategories":
        if len({category.name.lower() for category in self.categories}) != len(self.categories):
            raise ValueError("a category is listed twice")
        stores = [store for category in self.categories for store in category.stores]
        if len(set(stores)) != len(stores):
            raise ValueError("a store is in two categories")
        return self


class SetCategoryTotals(BaseModel):
    """Leave a category out of spending totals, or count it again."""

    model_config = ConfigDict(extra="forbid")
    category: CategoryName
    in_totals: bool

    @model_validator(mode="after")
    def not_income(self) -> "SetCategoryTotals":
        if self.category == INCOME:
            raise ValueError(f"{INCOME} is never part of spending, so there is nothing to set")
        return self


class SetCategorySection(BaseModel):
    """Which heading a category is listed under. ADR 0038."""

    model_config = ConfigDict(extra="forbid")
    category: CategoryName
    section: SectionName


class SetPurchaseTotals(BaseModel):
    """Leave one row out of spending totals, or count it again. ADR 0034."""

    model_config = ConfigDict(extra="forbid")
    txn: UUID
    in_totals: bool


class AddRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pattern: Annotated[str, AfterValidator(rule_pattern)]
    match: MatchKind
    category: CategoryName
    priority: int = Field(ge=1, le=1000)


class ExpectCharge(BaseModel):
    """Stop flagging one amount at one store for one reason, or start again. ADR 0033."""

    model_config = ConfigDict(extra="forbid")
    store: str = Field(min_length=1, max_length=200)
    flag: Flagged
    cents: int = Field(gt=0, lt=10**12)
    expected: bool


class RemoveRule(BaseModel):
    """Take back a rule. It holds the rule's own text, so that the person sees which one it is and
    a rule that is not this one any more is never removed."""

    model_config = ConfigDict(extra="forbid")
    rule: int = Field(ge=1)
    pattern: str
    match: MatchKind
    category: str


class Assignment(BaseModel):
    """`was` is the category when this was proposed. If it has changed since, nothing is applied."""

    model_config = ConfigDict(extra="forbid")
    txn: UUID
    was: str | None
    category: CategoryName


class SetCategory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[Assignment] = Field(min_length=1)

    @model_validator(mode="after")
    def no_repeats(self) -> "SetCategory":
        if len({item.txn for item in self.items}) != len(self.items):
            raise ValueError("a transaction is listed twice")
        return self


def matches(description: str, pattern: str, match: str) -> bool:
    text = fold(description)
    if match == "exact":
        return text == pattern
    return text.startswith(pattern) if match == "prefix" else pattern in text


def reaches(description: str, pattern: str, match: str, matched: Mapping[str, str]) -> bool:
    """Whether a rule is for this description: by its own words, or by the name of the store that a
    person matched it with (`matched_names`). An exact rule is for one description and no other."""
    if matches(description, pattern, match):
        return True
    store = matched.get(store_name(description))
    return store is not None and match != "exact" and matches(store, pattern, match)


def category_ids(conn: Connection) -> dict[str, int]:
    return {row[0]: row[1] for row in conn.execute("select name, id from category").fetchall()}


def _category_id(conn: Connection, name: str) -> int:
    found = category_ids(conn).get(name)
    if found is None:
        raise ApplyError(f"there is no category named {name!r}")
    return found


# --- applying ---


def apply_add_category(
    conn: Connection, context: ApplyContext, payload: AddCategory
) -> Sequence[Change]:
    existing = {name.lower() for name in category_ids(conn)}
    changes: list[Change] = []
    for name in payload.names:
        if name.lower() in existing:
            raise ApplyError(f"there is already a category named {name!r}")
        row = conn.execute(
            "insert into category (name) values (%s) returning id", (name,)
        ).fetchone()
        assert row is not None
        changes.append(Change("category", str(row[0]), None, {"name": name}))
    return changes


@dataclass(frozen=True)
class OpenStore:
    """One store's transactions that still need a category."""

    store: str
    ways: tuple[str, ...]  # "out", "in", or both
    descriptions: tuple[str, ...]  # as in the table; the branches of one store differ
    transactions: int
    cents_out: int
    cents_in: int

    @property
    def money(self) -> str:
        """What to tell the model: a store you pay is still a store when it gives a refund."""
        return "out" if "out" in self.ways else "in"


OpenRow = tuple[str, str, int, int]  # description, "in" or "out", transactions, cents


def _open_rows(conn: Connection) -> list[OpenRow]:
    """What still has no category and no suggestion, most frequent first."""
    rows = conn.execute(
        "select t.norm_description, case when t.amount_cents > 0 then 'in' else 'out' end,"
        " count(*), sum(t.amount_cents)"
        " from txn t where t.category_id is null and t.superseded_by is null"
        " and t.transfer_pair_id is null and not exists (select 1 from category_suggestion s"
        "   where s.txn_id = t.id and s.status = 'pending')"
        " group by 1, 2 order by count(*) desc, 1, 2"
    ).fetchall()
    return [(str(row[0]), str(row[1]), int(row[2]), int(row[3])) for row in rows]


def _as_stores(rows: Sequence[OpenRow], store_of: Callable[[OpenRow], Any]) -> list[OpenStore]:
    groups: dict[Any, list[OpenRow]] = {}  # a dict keeps the order things went in
    for row in rows:
        groups.setdefault(store_of(row), []).append(row)
    return [
        OpenStore(
            key if isinstance(key, str) else key[0],
            tuple(sorted({way for _, way, _, _ in group})),
            tuple(sorted({description for description, _, _, _ in group})),
            sum(count for _, _, count, _ in group),
            sum(cents for _, way, _, cents in group if way == "out"),
            sum(cents for _, way, _, cents in group if way == "in"),
        )
        for key, group in groups.items()
    ]


def open_stores(conn: Connection) -> list[OpenStore]:
    """For `categorize --model`: each way a store's name is written, with money in and out apart.
    The published accuracy was measured on this."""
    return _as_stores(_open_rows(conn), lambda row: (store_name(row[0]).upper(), row[1]))


def shop_names(conn: Connection) -> dict[str, str]:
    """Each way a store's name is written -> the store."""
    spellings = stores_now(conn).spellings
    return {
        store_name(written): store.upper()
        for store, group in spellings.items()
        for written in group
    }


def shop_of(shops: Mapping[str, str], description: str) -> str:
    """The store a description belongs to, by the names from shop_names."""
    return shops.get(store_name(description), description.upper())


def settled_shops(shops: Mapping[str, str], filed: Iterable[tuple[str, int]]) -> dict[str, int]:
    """Each store whose filed purchases all have one category -> that category. `filed` is every
    description with the category it was given. A store with two is left out."""
    found: dict[str, set[int]] = {}
    for description, category in filed:
        found.setdefault(shop_of(shops, description), set()).add(category)
    return {shop: min(given) for shop, given in found.items() if len(given) == 1}


def open_shops(conn: Connection, shops: dict[str, str] | None = None) -> list[OpenStore]:
    """For suggesting categories: every spelling of a store is one, and its refunds with it."""
    names = shop_names(conn) if shops is None else shops
    found = _as_stores(_open_rows(conn), lambda row: shop_of(names, row[0]))
    return sorted(found, key=lambda store: (-store.transactions, store.store))


def _still_open(
    conn: Connection, payload: AddSuggestedCategories
) -> tuple[list[list[OpenStore]], list[OpenStore]]:
    """For each category in the list, its stores that still need one. And the stores in none.

    An import since may have shown that two names are one store. The name in the list then finds
    that store, once. A name that is still a store's own is never taken for another's.
    """
    shops = shop_names(conn)
    own = set(shops.values())
    waiting = {store.store: store for store in open_shops(conn, shops)}
    found: list[list[OpenStore]] = []
    for category in payload.categories:
        names = [n if n in own else shops.get(n.lower(), n) for n in category.stores]
        # dict.fromkeys drops repeats and keeps the order; pop makes a store count only once
        found.append([waiting.pop(name) for name in dict.fromkeys(names) if name in waiting])
    return found, list(waiting.values())


def suggest_for(conn: Connection, job: UUID, store: OpenStore, category: str) -> int:
    """Put one store's transactions in the review queue. Returns how many. Checked again here:
    since the model was asked, a rule or a person may have been first."""
    return conn.execute(
        "insert into category_suggestion (txn_id, job_id, category_id, source)"
        " select t.id, %(job)s, c.id, 'model' from txn t join category c on c.name = %(name)s"
        " where t.norm_description = any(%(descriptions)s)"
        " and case when t.amount_cents > 0 then 'in' else 'out' end = any(%(ways)s)"
        " and t.category_id is null and t.superseded_by is null"
        " and t.transfer_pair_id is null and not exists (select 1 from category_suggestion s"
        "   where s.txn_id = t.id and (s.status = 'pending' or (s.status = 'rejected'"
        "     and s.source = 'model' and s.category_id = c.id)))",
        {
            "job": job,
            "name": category,
            "descriptions": list(store.descriptions),
            "ways": list(store.ways),
        },
    ).rowcount


def _taken(conn: Connection, payload: AddSuggestedCategories) -> list[str]:
    """Names in the list that the household has a category for by now."""
    existing = {name.lower() for name in category_ids(conn)}
    return [category.name for category in payload.categories if category.name.lower() in existing]


def apply_suggested_categories(
    conn: Connection, context: ApplyContext, payload: AddSuggestedCategories
) -> Sequence[Change]:
    """Add the categories, and put each store's guess in the review queue.

    No transaction gets a category here: the model is often wrong, so each guess waits for a
    person like any other. Suggestions are a review queue, not household data, so only the new
    categories are reported as changes.
    """
    taken = _taken(conn, payload)
    if taken:  # not a failure: that would close the list, and the model's work with it
        raise NotNow(f"you already have {', '.join(taken)}; rename or drop it in the list first")
    names = AddCategory(names=[category.name for category in payload.categories])
    changes = apply_add_category(conn, context, names)
    # As the jobs do, so that two can't suggest for one transaction.
    conn.execute("lock table category_suggestion in share row exclusive mode")
    found, _ = _still_open(conn, payload)
    for category, stores in zip(payload.categories, found, strict=True):
        for store in stores:
            suggest_for(conn, payload.job, store, category.name)
    return changes


def apply_set_category_totals(
    conn: Connection, context: ApplyContext, payload: SetCategoryTotals
) -> Sequence[Change]:
    row = conn.execute(
        "update category set in_totals = %s where name = %s and in_totals <> %s returning id",
        (payload.in_totals, payload.category, payload.in_totals),
    ).fetchone()
    if row is None:
        _category_id(conn, payload.category)  # says so if there is no such category
        state = "counted in" if payload.in_totals else "left out of"
        raise ApplyError(f"{payload.category!r} is already {state} totals")
    before, after = {"in_totals": not payload.in_totals}, {"in_totals": payload.in_totals}
    return [Change("category", str(row[0]), before, after)]


def apply_set_category_section(
    conn: Connection, context: ApplyContext, payload: SetCategorySection
) -> Sequence[Change]:
    number = _category_id(conn, payload.category)
    before = placed(conn).get(payload.category)
    if payload.section == (before or guessed(payload.category)):
        raise ApplyError(f"{payload.category!r} is already under {payload.section}")
    conn.execute("update category set section = %s where id = %s", (payload.section, number))
    return [Change("category", str(number), {"section": before}, {"section": payload.section})]


def why_not_left_out(conn: Connection, txn: UUID) -> str | None:
    """Why this row can't be left out of totals, or None if it can."""
    row = conn.execute(
        "select t.superseded_by is not null, t.transfer_pair_id is not null, t.status, c.name,"
        " t.in_totals, exists (select 1 from txn_part p where p.txn_id = t.id)"
        " from txn t left join category c on c.id = t.category_id"
        " where t.id = %s for no key update of t",
        (txn,),
    ).fetchone()
    if row is None or row[0]:
        return "there is no such purchase any more"
    if row[1]:
        return "that is a move between your own accounts, so no total counts it"
    if row[3] == INCOME:
        return "income is in no spending total"
    if row[2] == "pending":
        # Its posted version is another row, and would be counted without a word.
        return "it is still pending; leave it out once it has posted"
    if row[5]:
        return IS_SPLIT
    return None if row[4] else "it is already left out"


def apply_set_purchase_totals(
    conn: Connection, context: ApplyContext, payload: SetPurchaseTotals
) -> Sequence[Change]:
    if not payload.in_totals and (why := why_not_left_out(conn, payload.txn)) is not None:
        raise ApplyError(why)
    row = conn.execute(
        "update txn set in_totals = %s where id = %s and in_totals <> %s returning id",
        (payload.in_totals, payload.txn, payload.in_totals),
    ).fetchone()
    if row is None:
        raise ApplyError("it is already counted")
    before, after = {"in_totals": not payload.in_totals}, {"in_totals": payload.in_totals}
    return [Change("txn", str(payload.txn), before, after)]


def apply_add_rule(conn: Connection, context: ApplyContext, payload: AddRule) -> Sequence[Change]:
    row = conn.execute(
        "insert into rule (pattern, match_kind, category_id, priority, proposal_id)"
        " values (%s, %s, %s, %s, %s) on conflict (pattern, match_kind)"
        " where removed_at is null do nothing returning id",
        (
            payload.pattern,
            payload.match,
            _category_id(conn, payload.category),
            payload.priority,
            context.proposal_id,
        ),
    ).fetchone()
    if row is None:
        raise ApplyError(f"there is already a rule for {payload.match} {payload.pattern!r}")
    return [Change("rule", str(row[0]), None, payload.model_dump(mode="json"))]


def apply_remove_rule(
    conn: Connection, context: ApplyContext, payload: RemoveRule
) -> Sequence[Change]:
    """Stop using the rule, and drop what it suggests and nobody has decided. What it filed stays:
    a person approved that."""
    # As the jobs do, or one that is running could add a suggestion from this rule afterwards.
    conn.execute("lock table category_suggestion in share row exclusive mode")
    row = conn.execute(
        "update rule r set removed_at = now() from category c where r.id = %s"
        " and r.removed_at is null and c.id = r.category_id"
        " and (r.pattern, r.match_kind, c.name) = (%s, %s, %s) returning r.id",
        (payload.rule, payload.pattern, payload.match, payload.category),
    ).fetchone()
    if row is None:
        raise ApplyError("that rule is not in use any more")
    conn.execute(
        "delete from category_suggestion where rule_id = %s and status = 'pending'", (payload.rule,)
    )
    before = {"pattern": payload.pattern, "match": payload.match, "category": payload.category}
    return [Change("rule", str(payload.rule), before, {"removed": True})]


def apply_expect_charge(
    conn: Connection, context: ApplyContext, payload: ExpectCharge
) -> Sequence[Change]:
    band = (payload.flag, payload.store, payload.cents, payload.cents)
    if payload.expected:
        row = conn.execute(
            "insert into flag_dismissal (flag, norm_description, amount_band_cents, proposal_id)"
            " values (%s, %s, int8range(%s, %s, '[]'), %s) on conflict do nothing returning id",
            (*band, context.proposal_id),
        ).fetchone()
    else:
        row = conn.execute(
            "delete from flag_dismissal where flag = %s and norm_description = %s"
            " and amount_band_cents = int8range(%s, %s, '[]') returning id",
            band,
        ).fetchone()
    if row is None:
        raise ApplyError("it is already set that way")
    said = {"store": payload.store, "flag": payload.flag, "cents": payload.cents}
    before, after = (None, said) if payload.expected else (said, None)
    return [Change("flag_dismissal", str(row[0]), before, after)]


def apply_set_category(
    conn: Connection, context: ApplyContext, payload: SetCategory
) -> Sequence[Change]:
    """Write each category, and close the transaction's pending suggestion.

    The suggestion decides the source: approved as suggested keeps the suggestion's source, and
    anything else is the person's own choice. Suggestions are a review queue, not household data,
    so only the transactions are reported as changes.
    """
    ids = category_ids(conn)
    changes: list[Change] = []
    # In one order, so two batches approved at once can't each hold a row the other needs.
    for item in sorted(payload.items, key=lambda item: item.txn):
        row = conn.execute(
            "select c.name, t.superseded_by is not null, t.transfer_pair_id is not null,"
            " t.category_source from txn t"
            " left join category c on c.id = t.category_id where t.id = %s for no key update of t",
            (item.txn,),
        ).fetchone()
        if row is None:
            raise ApplyError(f"there is no transaction {item.txn}")
        if row[1]:
            raise ApplyError(f"transaction {item.txn} was replaced by its posted version")
        if row[2]:
            raise ApplyError(f"transaction {item.txn} is a transfer between your own accounts")
        if row[0] != item.was:
            raise ApplyError(f"transaction {item.txn} has been given another category since")
        if item.category not in ids:
            raise ApplyError(f"there is no category named {item.category!r}")
        category_id = ids[item.category]
        suggestion = conn.execute(
            "update category_suggestion set decided_by = %s, decided_at = now(),"
            " status = case when category_id = %s then 'approved' else 'corrected' end"
            " where txn_id = %s and status = 'pending' returning status, source, confidence",
            (context.decided_by, category_id, item.txn),
        ).fetchone()
        source, confidence = "human", None
        if suggestion is not None and suggestion[0] == "approved":
            source = suggestion[1] if suggestion[1] in ("rule", "store") else "model"
            confidence = suggestion[2]
        conn.execute(
            "update txn set category_id = %s, category_source = %s, category_confidence = %s"
            " where id = %s",
            (category_id, source, confidence, item.txn),
        )
        changes.append(
            Change(
                "txn",
                str(item.txn),
                {"category": row[0], "source": row[3]},
                {"category": item.category, "source": source},
            )
        )
    return changes


def hold_signed(conn: Connection, parts: Sequence[SetCategory | AddRule]) -> None:
    txns = [item.txn for part in parts if isinstance(part, SetCategory) for item in part.items]
    if len(set(txns)) != len(txns):
        raise ApplyError("a transaction is in it twice")
    hold_rows(conn, txns)


def filed_before(conn: Connection, payload: SetCategory) -> None:
    """Refuse unless each suggestion here comes from what a person decided: a rule they approved, or
    this store's own purchases. The model's guess is refused, and so is a row with no suggestion."""
    chosen = {item.txn: item.category for item in payload.items}
    rows = conn.execute(
        "select s.txn_id, s.source, c.name from category_suggestion s"
        " join category c on c.id = s.category_id"
        " where s.txn_id = any(%s) and s.status = 'pending'",
        (list(chosen),),
    ).fetchall()
    known = {row[0] for row in rows if row[1] in ("rule", "store") and row[2] == chosen[row[0]]}
    guessed = {row[0] for row in rows if row[1] not in ("rule", "store")}
    if guessed & set(chosen):
        raise ApplyError("that is a guess nobody has checked, so it can't be signed")
    if known != set(chosen):
        raise ApplyError("that is not what it was filed as before; look at it again")


def store_called(conn: Connection, payload: SetCategory) -> str:
    row = conn.execute(
        "select norm_description from txn where id = %s", (payload.items[0].txn,)
    ).fetchone()
    return "A transaction that is gone" if row is None else shop_of(shop_names(conn), row[0])


def rule_called(conn: Connection, payload: AddRule) -> str:
    return f"The rule for {payload.pattern}"


def filed_under(kind: str) -> str:
    """The category for a yes. Both are in no spending total."""
    return CARD_PAYMENTS if kind == CARD_PAYMENT else INCOME


def changes_of(conn: Connection, payload: SayMoneyIn) -> int:
    """How many rows an approval changes: the money, and the category if a yes has to ready it."""
    name = filed_under(payload.kind)
    row = conn.execute("select in_totals from category where name = %s", (name,)).fetchone()
    readied = payload.answer == "yes" and (row is None or (name != INCOME and bool(row[0])))
    return len(payload.transactions) + readied


def _ready_for(conn: Connection, name: str) -> list[Change]:
    """The category, made if there is none. Card payments must be left out of totals, or a yes would
    lower spending by all of them."""
    row = conn.execute(
        "select id, in_totals from category where name = %s for update", (name,)
    ).fetchone()
    if row is None:
        made = conn.execute(
            "insert into category (name, in_totals) values (%s, %s) returning id",
            (name, name == INCOME),
        ).fetchone()
        assert made is not None
        return [Change("category", str(made[0]), None, {"name": name})]
    if name == INCOME or not row[1]:
        return []
    conn.execute("update category set in_totals = false where id = %s", (row[0],))
    return [Change("category", str(row[0]), {"in_totals": True}, {"in_totals": False})]


def apply_say_money_in(
    conn: Connection, context: ApplyContext, payload: SayMoneyIn
) -> Sequence[Change]:
    changes: list[Change] = []
    for txn in sorted(payload.transactions):
        row = conn.execute(
            "select money_in, money_in_answer, category_id is null and superseded_by is null"
            " and transfer_pair_id is null from txn where id = %s for no key update",
            (txn,),
        ).fetchone()
        if row is None or not row[2] or row[0] != payload.kind or row[1] in ("yes", "refund"):
            raise ApplyError("some of this money has been settled since; look at the page again")
        conn.execute("update txn set money_in_answer = %s where id = %s", (payload.answer, txn))
        if payload.answer != "yes":  # a yes is told by the category below
            before, after = {"money_in_answer": row[1]}, {"money_in_answer": payload.answer}
            changes.append(Change("txn", str(txn), before, after))
    if payload.answer != "yes":
        return changes
    name = filed_under(payload.kind)
    items = [Assignment(txn=txn, category=name, was=None) for txn in payload.transactions]
    return [
        *_ready_for(conn, name),
        *apply_set_category(conn, context, SetCategory(items=items)),
    ]


# --- describing, for the approval card ---


def describe_add_rule(conn: Connection, payload: AddRule) -> list[tuple[str, str]]:
    rows = conn.execute(
        "select norm_description, category_id is null from txn"
        " where superseded_by is null and transfer_pair_id is null"
    ).fetchall()
    matched = matched_names(conn)
    hits = [row for row in rows if reaches(row[0], payload.pattern, payload.match, matched)]
    stores = Counter(str(row[0]) for row in hits)
    waiting = sum(1 for row in hits if row[1])
    return [
        ("Matches today", f"{len(hits)} transactions, {waiting} without a category"),
        *((f"{count} x", store) for store, count in stores.most_common(SHOWN_ON_CARD)),
        *([("And", f"{len(stores) - SHOWN_ON_CARD} more")] if len(stores) > SHOWN_ON_CARD else []),
    ]


def describe_remove_rule(conn: Connection, payload: RemoveRule) -> list[tuple[str, str]]:
    row = conn.execute(
        "select count(*) filter (where s.status = 'pending'),"
        " count(*) filter (where s.status = 'approved')"
        " from rule r left join category_suggestion s on s.rule_id = r.id"
        " where r.id = %s and r.removed_at is null group by r.id",
        (payload.rule,),
    ).fetchone()
    if row is None:
        return [("Effect", "none: that rule is not in use any more")]
    return [
        ("Effect", "it suggests nothing from now on"),
        ("Waiting suggestions dropped", str(row[0])),
        ("Already filed by it", f"{_count(int(row[1]), 'transaction')}, which keep their category"),
    ]


def describe_expect_charge(conn: Connection, payload: ExpectCharge) -> list[tuple[str, str]]:
    amount = format_cents(payload.cents)
    what = f"two charges of {amount} within 3 days"
    if payload.flag != DOUBLE:
        what = f"a rise to {amount} a month"
    return [
        ("Store", payload.store.upper()),
        ("Effect", f"{what} {'is not' if payload.expected else 'is'} flagged there from now on"),
        ("Any other amount", "is still flagged"),
        ("Your purchases and totals", "stay as they are"),
    ]


def describe_suggested_categories(
    conn: Connection, payload: AddSuggestedCategories
) -> list[tuple[str, str]]:
    """Counted from the data as it is now, never by the model. Every store is named: a cut list is
    where a bad guess would hide."""
    lines: list[tuple[str, str]] = []
    found, left = _still_open(conn, payload)
    for category, stores in zip(payload.categories, found, strict=True):
        count = sum(store.transactions for store in stores)
        money = [
            f"{format_cents(abs(cents))} {way}"
            for way, cents in (
                ("out", sum(store.cents_out for store in stores)),
                ("in", sum(store.cents_in for store in stores)),
            )
            if cents
        ]
        size = f"{_count(len(stores), 'store')}, {_count(count, 'transaction')}"
        text = f"{size}, {' and '.join(money)}: {_named(stores)}"
        lines.append((category.name, text if stores else "nothing is waiting for it any more"))
    if left:
        text = f"{_count(len(left), 'store')}, left for you to set: {_named(left)}"
        lines.append(("Not placed", text))
    taken = _taken(conn, payload)
    if taken:
        text = f"you already have {', '.join(taken)}. Rename or drop it in the list first"
        lines.append(("Can't be approved yet", text))
    lines.append(
        ("If you approve", "the categories are added, and each store waits in review as a guess")
    )
    if any(category.name == CARD_PAYMENTS for category in payload.categories):
        lines.append(("Then", f"leave {CARD_PAYMENTS} out of totals: paying a card isn't spending"))
    return lines


def _named(stores: Sequence[OpenStore]) -> str:
    """Bank text, so a name that holds the separator is quoted, or it would look like several."""
    names = [store.store for store in stores]
    return "; ".join(json.dumps(n, ensure_ascii=False) if ";" in n else n for n in names)


def _count(number: int, word: str) -> str:
    return f"{number} {word}{'' if number == 1 else 's'}"


def describe_set_category_section(
    conn: Connection, payload: SetCategorySection
) -> list[tuple[str, str]]:
    if payload.category not in category_ids(conn):
        return [("Effect", "none: there is no category with this exact name")]
    now = placed(conn).get(payload.category) or guessed(payload.category)
    if now == payload.section:
        return [("Effect", f"none: it is already under {now}")]
    return [
        ("Now under", now),
        ("Effect", "only where it is listed when you choose a category; no total changes"),
    ]


def describe_set_category_totals(
    conn: Connection, payload: SetCategoryTotals
) -> list[tuple[str, str]]:
    now = conn.execute(
        "select in_totals from category where name = %s", (payload.category,)
    ).fetchone()
    if now is None:
        return [("Effect", "none: there is no category with this exact name")]
    if now[0] == payload.in_totals:
        state = "counted in" if payload.in_totals else "left out of"
        return [("Effect", f"none: it is already {state} totals")]
    row = conn.execute(
        "select count(*), coalesce(sum(p.cents) filter (where p.cents < 0), 0),"
        " coalesce(sum(p.cents) filter (where p.cents > 0), 0)"
        # The parts of split purchases that are in it, and what is left of those filed under it.
        " from (select w.id, w.category_id, w.amount_cents - coalesce((select sum(s.amount_cents)"
        "         from txn_part s where s.txn_id = w.id), 0) as cents from txn w"
        "       union all select txn_id, category_id, amount_cents from txn_part) p"
        " join txn t on t.id = p.id join category c on c.id = p.category_id where c.name = %s"
        " and t.superseded_by is null and t.transfer_pair_id is null and t.in_totals",
        (payload.category,),
    ).fetchone()
    assert row is not None
    count, money_out, money_in = int(row[0]), int(row[1]), int(row[2])
    # Money out counts as spending and money in takes away from it, so leaving out a category of
    # payments received makes the total go up.
    counted = -(money_out + money_in)
    change = counted if payload.in_totals else -counted
    moves = f"goes {'up' if change > 0 else 'down'} by {format_cents(abs(change))}"
    if change == 0:
        moves = "stays the same"
    return [
        ("Effect", "counted in totals" if payload.in_totals else "left out of totals"),
        (
            "Transactions today",
            f"{count}, {format_cents(money_out)} out, {format_cents(money_in)} in",
        ),
        ("Spending, all dates", moves),
        ("Later", "transactions given this category are treated the same way"),
    ]


def describe_set_purchase_totals(
    conn: Connection, payload: SetPurchaseTotals
) -> list[tuple[str, str]]:
    row = conn.execute(
        "select t.norm_description, t.posted_on, t.amount_cents, a.name from txn t"
        " join account a on a.id = t.account_id where t.id = %s",
        (payload.txn,),
    ).fetchone()
    if row is None:
        return [("Effect", "none: there is no such purchase")]
    description, day, cents, account = row
    # Money out counts as spending, so leaving it out makes the total smaller.
    up = (cents < 0) == payload.in_totals
    lines = [
        ("Purchase" if cents < 0 else "Money back", description),
        ("When and where", f"{day.isoformat()}, {account}"),
        ("Effect", "counted again" if payload.in_totals else "left out of every total"),
        (
            f"Spending in {day:%B %Y}",
            f"goes {'up' if up else 'down'} by {format_cents(abs(cents))}",
        ),
    ]
    if cents < 0 and not payload.in_totals:
        lines.append(("A refund of it", "still counts, unless you leave that out too"))
    return lines


def describe_set_category(conn: Connection, payload: SetCategory) -> list[tuple[str, str]]:
    found = {
        row[0]: (str(row[1]), int(row[2]))
        for row in conn.execute(
            "select id, norm_description, amount_cents from txn where id = any(%s)",
            ([item.txn for item in payload.items],),
        ).fetchall()
    }
    groups: dict[tuple[str, str], list[int]] = {}
    for item in payload.items:
        description, cents = found.get(item.txn, ("(no such transaction)", 0))
        change = item.category if item.was is None else f"{item.was} -> {item.category}"
        groups.setdefault((change, description), []).append(cents)
    # Every group, not only the biggest: a cut list is where a bad line would hide.
    return [
        (f"{len(cents)} x, {format_cents(sum(cents))}", f"{description} => {change}")
        for (change, description), cents in sorted(groups.items())
    ]


def describe_say_money_in(conn: Connection, payload: SayMoneyIn) -> list[tuple[str, str]]:
    rows = conn.execute(
        "select norm_description, count(*), sum(amount_cents) from txn where id = any(%s)"
        " group by 1 order by 1",
        (payload.transactions,),
    ).fetchall()
    total = sum(int(row[2]) for row in rows)
    name = filed_under(payload.kind)
    effect = {
        "yes": f"filed under {name}, which is in no spending total",
        "refund": f"counts as money back, so spending goes down by {format_cents(total)}",
        "unsure": "stays open, and in no total",
    }[payload.answer]
    lines = [(f"{row[1]} x, {format_cents(int(row[2]))}", str(row[0])) for row in rows]
    lines.append(("Effect", effect))
    if payload.answer == "yes" and name == CARD_PAYMENTS:
        found = conn.execute("select in_totals from category where name = %s", (name,)).fetchone()
        if found is None:
            lines.append(("New category", f"{name}, left out of every total"))
        elif found[0]:
            lines.append(("Also", f"everything under {name} leaves every total"))
    elif payload.answer == "yes" and name not in category_ids(conn):
        lines.append(("New category", name))
    return lines


MEMORY_TYPES = (
    MemoryType("preference", shareable=True, retention_days=365),  # "Show amounts without cents."
    MemoryType("alias", shareable=True),  # "'Trader J' means Trader Joe's."
    MemoryType("decision", retention_days=180),  # "Treat the Costco annual fee as expected."
)

_ADD_RULE = ProposalKind("add_rule", AddRule, "household", apply_add_rule, describe_add_rule)
_SET_CATEGORY = ProposalKind(
    "set_category", SetCategory, "household", apply_set_category, describe_set_category
)
FILE_WITH_RULE = "set_category_and_add_rule"

KINDS: dict[str, ProposalKind[Any]] = {
    kind.name: kind
    for kind in (
        ProposalKind("add_category", AddCategory, "household", apply_add_category),
        ProposalKind(
            SUGGESTED,
            AddSuggestedCategories,
            "household",
            apply_suggested_categories,
            describe_suggested_categories,
        ),
        ProposalKind(
            "set_category_totals",
            SetCategoryTotals,
            "household",
            apply_set_category_totals,
            describe_set_category_totals,
        ),
        ProposalKind(
            "set_category_section",
            SetCategorySection,
            "household",
            apply_set_category_section,
            describe_set_category_section,
        ),
        ProposalKind(
            "set_purchase_totals",
            SetPurchaseTotals,
            "household",
            apply_set_purchase_totals,
            describe_set_purchase_totals,
        ),
        _ADD_RULE,
        ProposalKind(
            "remove_rule", RemoveRule, "household", apply_remove_rule, describe_remove_rule
        ),
        ProposalKind(
            "expect_charge", ExpectCharge, "household", apply_expect_charge, describe_expect_charge
        ),
        ProposalKind(MATCH, MatchStores, "household", apply_match_stores, describe_match_stores),
        ProposalKind(
            UNMATCH, UnmatchStores, "household", apply_unmatch_stores, describe_unmatch_stores
        ),
        ProposalKind(
            SET_KIND,
            SetPaymentKind,
            "household",
            apply_set_payment_kind,
            describe_set_payment_kind,
        ),
        ProposalKind(
            SAY_MONEY_IN, SayMoneyIn, "household", apply_say_money_in, describe_say_money_in
        ),
        ProposalKind(SPLIT, SplitPurchase, "household", apply_split, describe_split),
        ProposalKind(UNSPLIT, UnsplitPurchase, "household", apply_unsplit, describe_unsplit),
        ProposalKind(ADD, AddTrip, "household", apply_add, describe_add),
        ProposalKind(PUT, TripPurchases, "household", apply_put, describe_put),
        ProposalKind(TAKE_OUT, TripPurchases, "household", apply_take_out, describe_take_out),
        ProposalKind(REMOVE, TripPurchases, "household", apply_remove, describe_remove),
        _SET_CATEGORY,
        together(FILE_WITH_RULE, (_SET_CATEGORY, _ADD_RULE)),
        signature(
            SIGN,
            (
                Signable(_SET_CATEGORY, store_called, decided_before=filed_before),
                Signable(_ADD_RULE, rule_called),  # shown beside a choice, so never without one
            ),
            first=hold_signed,
        ),
        ProposalKind(TAKE_BACK, TakeBack, "household", apply_take_back, describe_take_back),
        memory_kind(MEMORY_TYPES),
    )
}
