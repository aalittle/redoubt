"""Single purchases a person left out of every total: the button that does it, and the way back."""

from redoubt.reading import Reading, ReadingField
from redoubt.surface import Question, RowAction

LEFT_OUT = "left_out"
LEAVE_OUT = RowAction("Leave out", "purchase_totals", "id", {"count": "no"})
COUNT_AGAIN = RowAction("Count it again", "purchase_totals", "id", {"count": "yes"})


def question() -> Question:
    """Every one there is, from any date, or an old one could never be counted again."""
    where = "FROM ask.transactions WHERE left_out"
    fields = (
        ReadingField("measure", "purchases you left out of totals", "fixed"),
        ReadingField("months", "all dates", "fixed"),
    )
    return Question(
        LEFT_OUT,
        "Purchases you left out of totals",
        Reading(fields, f"SELECT COUNT(*) AS n, COALESCE(SUM(-amount), 0) AS total {where}"),
        f"SELECT posted_on, description, category, account, id, -amount AS amount {where}"
        " ORDER BY posted_on DESC, description, amount",
        COUNT_AGAIN,
    )
