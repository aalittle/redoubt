"""The question a screen asks about money in: is this your pay, a payment to your card, or a refund?
What to ask about is marked at import (`money_in.py`). See ADR 0049."""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from hashlib import sha256

from household_finance.money_in import CARD_PAYMENT, QUESTIONS
from household_finance.reading import STORE_SQL, FinanceReader, with_stores
from redoubt.reading import Reading, ReadingField
from redoubt.surface import Answer, Asking, Question
from redoubt.tools import ToolResult

MONEY_IN = "money_in"
WAITS = "money_in IS NOT NULL AND COALESCE(money_in_answer, 'unsure') = 'unsure'"


@dataclass(frozen=True)
class Waiting:
    """The deposits of one name that wait for an answer."""

    store: str
    kind: str
    unsure: bool  # the person has seen the question, and said that they aren't sure
    count: int
    total: Decimal
    first: str
    last: str

    @property
    def id(self) -> str:
        return _id(self.store, self.kind)


def _id(store: str, kind: str) -> str:
    return f"{MONEY_IN}_{sha256(f'{kind} {store}'.encode()).hexdigest()[:16]}"


class MoneyQuestions:
    def __init__(self, reader: FinanceReader) -> None:
        self.reader = reader

    def question(self) -> Question:
        fields = (
            ReadingField("measure", "money in that waits for your answer", "fixed"),
            ReadingField("months", "all dates", "fixed"),
        )
        # Open until every deposit of the name has been seen: a new one opens it again.
        sql = (
            f"SELECT COALESCE(s.store, {STORE_SQL}) AS store, money_in,"
            " BOOL_AND(money_in_answer IS NOT NULL) AS unsure, COUNT(*) AS n,"
            " SUM(amount) AS total, MIN(posted_on) AS first, MAX(posted_on) AS last"
            f" FROM {with_stores(self.reader.vocab)} WHERE {WAITS}"
            " GROUP BY 1, 2 ORDER BY money_in DESC, total DESC, store"
        )
        return Question(MONEY_IN, "Money in that waits for your answer", Reading(fields, sql))

    def waiting(self, answer: ToolResult | None) -> list[Waiting] | None:
        """None if it can't be told. Pay comes first, and then the largest."""
        if answer is None or answer.table is None:
            return None
        return [
            Waiting(
                str(store),
                str(kind),
                unsure in ("true", "t"),
                int(count or 0),
                Decimal(total or 0),
                str(first),
                str(last),
            )
            for store, kind, unsure, count, total, first, last in answer.table.rows
        ]

    def block(self, one: Waiting) -> Asking:
        when = f"on {one.first}" if one.first == one.last else f"from {one.first} to {one.last}"
        many = "1 deposit" if one.count == 1 else f"{one.count} deposits"
        shown = {
            "store": one.store,
            "kind": one.kind,
            "count": str(one.count),
            "cents": str(int(one.total * 100)),
        }
        card = one.kind == CARD_PAYMENT
        yes = "Yes, a payment to my card" if card else "Yes, my pay"
        filed = "Card payments" if card else "Income"
        return Asking(
            QUESTIONS[one.kind],
            [f"{one.store.upper()}: {many}, ${one.total:,.2f} in all, {when}."],
            one.id,
            MONEY_IN,
            [
                Answer(yes, {**shown, "answer": "yes"}),
                Answer("No, money back from a store", {**shown, "answer": "refund"}),
                *([] if one.unsure else [Answer("I'm not sure", {**shown, "answer": "unsure"})]),
            ],
            f"Yes files it under {filed}, which no spending total counts. Money back lowers what"
            " you spent. Until you know, it stays out of every total, and this asks again.",
        )

    def behind(self, one: Waiting) -> Question:
        return self._rows(one.store, one.kind)

    def find(self, question_id: str) -> Question | None:
        stores: Sequence[str] = tuple(self.reader.vocab.merchants)
        for kind in QUESTIONS:
            for store in stores:
                if _id(store, kind) == question_id:
                    return self._rows(store, kind)
        return None

    def _rows(self, store: str, kind: str) -> Question:
        name = store.replace("'", "''")
        rows = (
            "SELECT posted_on, description, account, amount"
            f" FROM {with_stores(self.reader.vocab)} WHERE {WAITS} AND money_in = '{kind}'"
            f" AND COALESCE(s.store, {STORE_SQL}) = '{name}'"
            " ORDER BY posted_on DESC, description, amount"
        )
        fields = (
            ReadingField("measure", "money in that waits for your answer", "fixed"),
            ReadingField("merchants", store, "fixed"),
        )
        label = f"Money in from {store.upper()}"
        return Question(_id(store, kind), label, Reading(fields, rows), rows)
