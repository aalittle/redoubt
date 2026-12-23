"""What this pack can write once an owner approves: categories, rules, a transaction's category.

Each kind is a payload model, one apply function, and one function that describes it for the
approval card. The harness runs them; nothing else in the pack may write these tables.
"""

from collections import Counter
from collections.abc import Sequence
from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from psycopg.rows import TupleRow
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from household_finance.generator.profiles import format_cents
from household_finance.importer import normalize
from redoubt.agents import MemoryType
from redoubt.approvals import ApplyContext, ApplyError, Change, ProposalKind
from redoubt.memory import memory_kind

Connection = psycopg.Connection[TupleRow]
MatchKind = Literal["exact", "prefix", "contains"]
INCOME = "Income"  # ask.transactions leaves exactly this category out of spending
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


class AddCategory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    names: list[CategoryName] = Field(min_length=1)

    @model_validator(mode="after")
    def no_repeats(self) -> "AddCategory":
        if len({name.lower() for name in self.names}) != len(self.names):
            raise ValueError("a category is listed twice")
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


class AddRule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pattern: Annotated[str, AfterValidator(rule_pattern)]
    match: MatchKind
    category: CategoryName
    priority: int = Field(ge=1, le=1000)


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


def apply_add_rule(conn: Connection, context: ApplyContext, payload: AddRule) -> Sequence[Change]:
    row = conn.execute(
        "insert into rule (pattern, match_kind, category_id, priority, proposal_id)"
        " values (%s, %s, %s, %s, %s) on conflict (pattern, match_kind) do nothing returning id",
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
            source = "rule" if suggestion[1] == "rule" else "model"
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


# --- describing, for the approval card ---


def describe_add_rule(conn: Connection, payload: AddRule) -> list[tuple[str, str]]:
    rows = conn.execute(
        "select norm_description, category_id is null from txn"
        " where superseded_by is null and transfer_pair_id is null"
    ).fetchall()
    hits = [row for row in rows if matches(row[0], payload.pattern, payload.match)]
    stores = Counter(str(row[0]) for row in hits)
    waiting = sum(1 for row in hits if row[1])
    return [
        ("Matches today", f"{len(hits)} transactions, {waiting} without a category"),
        *((f"{count} x", store) for store, count in stores.most_common(SHOWN_ON_CARD)),
        *([("And", f"{len(stores) - SHOWN_ON_CARD} more")] if len(stores) > SHOWN_ON_CARD else []),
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
        "select count(*), coalesce(sum(t.amount_cents) filter (where t.amount_cents < 0), 0),"
        " coalesce(sum(t.amount_cents) filter (where t.amount_cents > 0), 0)"
        " from txn t join category c on c.id = t.category_id where c.name = %s"
        " and t.superseded_by is null and t.transfer_pair_id is null",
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


MEMORY_TYPES = (
    MemoryType("preference", shareable=True, retention_days=365),  # "Show amounts without cents."
    MemoryType("alias", shareable=True),  # "'Trader J' means Trader Joe's."
    MemoryType("decision", retention_days=180),  # "Treat the Costco annual fee as expected."
)

KINDS: dict[str, ProposalKind[Any]] = {
    kind.name: kind
    for kind in (
        ProposalKind("add_category", AddCategory, "household", apply_add_category),
        ProposalKind(
            "set_category_totals",
            SetCategoryTotals,
            "household",
            apply_set_category_totals,
            describe_set_category_totals,
        ),
        ProposalKind("add_rule", AddRule, "household", apply_add_rule, describe_add_rule),
        ProposalKind(
            "set_category", SetCategory, "household", apply_set_category, describe_set_category
        ),
        memory_kind(MEMORY_TYPES),
    )
}
