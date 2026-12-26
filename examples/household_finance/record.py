"""How this pack's suggestions turned out, and the rules a person gave it, for the Agent screen."""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

import psycopg
from psycopg.rows import TupleRow

from household_finance.generator.profiles import format_cents
from household_finance.kinds import MatchKind
from household_finance.payment_kinds import NO_KIND, stored_kinds
from household_finance.store_matches import stored_matches
from household_finance.unusual import DOUBLE
from redoubt.surface import Record, Source, Tally, Taught

Connection = psycopg.Connection[TupleRow]

# In the order they are tried. Each is counted apart.
SOURCES = {
    "rule": "Your rules",
    "store": "A store's other purchases",
    "classifier": "The classifier's guesses",
    "model": "The local model's guesses",
}
COUNT = "Count it"  # one of the two choices of the form that leaves a category out
HOW = {"exact": "is exactly", "prefix": "starts with", "contains": "contains"}


@dataclass(frozen=True)
class StoredRule:
    id: int
    pattern: str
    match: MatchKind
    category: str
    created: datetime
    kept: int  # suggestions of its own that were approved

    @property
    def label(self) -> str:
        """Names one rule in a list. The number keeps two apart that read the same."""
        return f"#{self.id}: {HOW[self.match]} {self.pattern}"


def stored_rules(conn: Connection) -> list[StoredRule]:
    """The rules in use, in the order they are tried."""
    rows = conn.execute(
        "select r.id, r.pattern, r.match_kind, c.name, r.created_at,"
        " (select count(*) from category_suggestion s join txn t on t.id = s.txn_id"
        " where s.rule_id = r.id and s.status = 'approved' and t.category_id = s.category_id)"
        " from rule r join category c on c.id = r.category_id"
        " where r.removed_at is null order by r.priority, r.id"
    ).fetchall()
    return [StoredRule(*row) for row in rows]


def tallies(decided: Sequence[tuple[str, str, bool, datetime]]) -> list[Source]:
    """(source, status, whether the category is still the one suggested, when) for each decision.

    One that was approved and given another category later was wrong, whenever that was noticed. It
    counts in the month it was approved, because that is when the suggestion was made and taken."""
    counts: Counter[tuple[str, tuple[int, int], str]] = Counter()
    for source, status, still, at in decided:
        here = at.astimezone()
        kept = "kept" if still else "changed"
        how = {"approved": kept, "corrected": "changed", "rejected": "dropped"}[status]
        counts[source, (here.year, here.month), how] += 1
    found: list[Source] = []
    for source, label in SOURCES.items():
        months = sorted({month for name, month, _ in counts if name == source})
        if months:
            found.append(
                Source(
                    label,
                    [
                        Tally(
                            f"{datetime(year, month, 1):%B %Y}",
                            kept=counts[source, (year, month), "kept"],
                            changed=counts[source, (year, month), "changed"],
                            dropped=counts[source, (year, month), "dropped"],
                        )
                        for year, month in months
                    ],
                )
            )
    return found


def _expected(conn: Connection) -> list[Taught]:
    """What a person said not to flag, so that it can be flagged again."""
    rows = conn.execute(
        "select flag, norm_description, lower(amount_band_cents) from flag_dismissal"
        " order by norm_description, 1, 3"
    ).fetchall()
    return [
        Taught(
            f"{format_cents(cents)} at {store.upper()} is expected",
            "Two of these within 3 days are not flagged."
            if flag == DOUBLE
            else "A rise to this price is not flagged.",
            form="expect_charge",
            values={"store": store, "flag": flag, "cents": str(cents), "expected": "no"},
            under="Charges you expect",
        )
        for flag, store, cents in rows
    ]


def _matched(conn: Connection) -> list[Taught]:
    """Names a person said are one store."""
    return [
        Taught(
            f"{one.name.upper()} is {one.store.upper()}",
            f"Counted as one store since {one.created.astimezone():%B %-d, %Y}.",
            form="unmatch_stores",
            values={"match": str(one.id)},
            under="Names that are one store",
        )
        for one in stored_matches(conn)
    ]


def _payments(conn: Connection) -> list[Taught]:
    """What a person approved that a regular payment is for."""
    return [
        Taught(
            f"{one.store.upper()} is {one.kind}",
            f"What this regular payment is for, since {one.created.astimezone():%B %-d, %Y}.",
            form="payment_kind",
            values={"store": one.store, "kind": NO_KIND},
            under="What regular payments are for",
        )
        for one in stored_kinds(conn)
    ]


def _left_out(conn: Connection) -> list[Taught]:
    """Categories that are in no total, so that they can be counted again."""
    rows = conn.execute("select name from category where not in_totals order by name").fetchall()
    return [
        Taught(
            str(name),
            "In no total. Removing this counts it again.",
            form="totals",
            values={"category": str(name), "totals": COUNT},
            under="Categories left out of totals",
        )
        for (name,) in rows
    ]


class FinanceRecord:
    def read(self, conn: Connection) -> Record:
        decided = conn.execute(
            "select s.source, s.status, t.category_id is not distinct from s.category_id,"
            " s.decided_at from category_suggestion s join txn t on t.id = s.txn_id"
            " where s.status <> 'pending' and s.decided_at is not null"
        ).fetchall()
        return Record(
            sources=tallies([(str(r[0]), str(r[1]), bool(r[2]), r[3]) for r in decided]),
            taught=[
                Taught(
                    f"{HOW[rule.match].capitalize()} {rule.pattern}",
                    f"Suggests {rule.category}. Since {rule.created.astimezone():%B %-d, %Y}, you"
                    f" kept {rule.kept} of its suggestions.",
                    form="remove_rule",
                    values={"rule": rule.label},
                    under="Rules",
                )
                for rule in stored_rules(conn)
            ]
            + _matched(conn)
            + _payments(conn)
            + _expected(conn)
            + _left_out(conn),
            limits=[("Move money", "Never. It has no connection to a bank")],
        )
