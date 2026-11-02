"""The import profiles the generated CSVs follow, shaped like the `import_profile` table.

Each account uses a different format on purpose, because banks disagree (design section 2):

- Chequing: one amount column. Money out is already negative, so `sign` is 1.
- Visa: one amount column. Purchases are positive, so `sign` is -1.
- Savings: separate withdrawal and deposit columns, both positive, so amount = deposit - withdrawal.
"""

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class ImportProfile:
    name: str
    column_map: dict[str, str]
    sign: int
    date_format: str
    header: tuple[str, ...]


CHEQUING_PROFILE = ImportProfile(
    name="synthetic_chequing",
    column_map={
        "date": "Date",
        "description": "Description",
        "amount": "Amount",
        "status": "Status",
    },
    sign=1,
    date_format="%Y-%m-%d",
    header=("Date", "Description", "Amount", "Status"),
)
VISA_PROFILE = ImportProfile(
    name="synthetic_visa",
    column_map={
        "date": "Trans Date",
        "description": "Merchant",
        "amount": "Billed Amount",
        "status": "State",
    },
    sign=-1,
    date_format="%m/%d/%Y",
    header=("Trans Date", "Merchant", "Billed Amount", "State"),
)
SAVINGS_PROFILE = ImportProfile(
    name="synthetic_savings",
    column_map={
        "date": "Posted",
        "description": "Details",
        "debit": "Withdrawal",
        "credit": "Deposit",
    },
    sign=1,
    date_format="%d/%m/%Y",
    header=("Posted", "Details", "Withdrawal", "Deposit"),
)


def format_cents(cents: int) -> str:
    """Format integer cents as a decimal string, using only integers.

    Never go through a float: 0.1 + 0.2 is 0.30000000000000004 in binary floating point.
    """
    sign = "-" if cents < 0 else ""
    dollars, remainder = divmod(abs(cents), 100)
    return f"{sign}{dollars}.{remainder:02d}"


def render_row(
    profile: ImportProfile, posted_on: date, amount_cents: int, description: str, status: str
) -> list[str]:
    """Render one row in `profile`'s format. `amount_cents` uses "money out is negative"."""
    columns = profile.column_map
    values: dict[str, str] = {
        columns["date"]: posted_on.strftime(profile.date_format),
        columns["description"]: description,
    }
    if "amount" in columns:
        values[columns["amount"]] = format_cents(amount_cents * profile.sign)
    else:
        is_money_out = amount_cents * profile.sign < 0
        money = format_cents(abs(amount_cents))
        values[columns["debit"]] = money if is_money_out else ""
        values[columns["credit"]] = "" if is_money_out else money
    if "status" in columns:
        values[columns["status"]] = status
    return [values[column] for column in profile.header]
