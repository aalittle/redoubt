"""An independent reader for generated files, using only what an import profile says.

It stands in for the importer: if it recovers the right amounts from the profile alone, the CSVs
match the profile. It uses Decimal so a float rounding error cannot hide a wrong amount.
"""

import csv
import io
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from household_finance.generator.marker import verify
from household_finance.generator.profiles import ImportProfile
from household_finance.generator.writer import build_files

KEY = bytes(range(32))
OTHER_KEY = bytes(range(32, 64))
SEED = 7
TODAY = date(2026, 11, 1)


@dataclass(frozen=True)
class ParsedRow:
    posted_on: date
    amount_cents: int
    description: str
    status: str


def _cents(text: str) -> int:
    return int(Decimal(text) * 100) if text else 0


def parse_body(body: bytes, profile: ImportProfile) -> list[ParsedRow]:
    columns = profile.column_map
    rows: list[ParsedRow] = []
    for line in csv.DictReader(io.StringIO(body.decode("utf-8"), newline="")):
        if "amount" in columns:
            amount = _cents(line[columns["amount"]])
        else:
            amount = _cents(line[columns["credit"]]) - _cents(line[columns["debit"]])
        rows.append(
            ParsedRow(
                posted_on=datetime.strptime(line[columns["date"]], profile.date_format).date(),
                amount_cents=amount * profile.sign,
                description=line[columns["description"]],
                status=line[columns["status"]] if "status" in columns else "posted",
            )
        )
    return rows


def verified_body(data: bytes, profile: ImportProfile) -> bytes:
    verified = verify(data, KEY, expected_profile=profile.name)
    assert verified is not None
    return verified.body


def parsed_account(
    account: str,
    profile: ImportProfile,
    variant: str = "clean",
    seed: int = SEED,
    today: date = TODAY,
) -> list[ParsedRow]:
    files = build_files(seed, today, KEY)
    return parse_body(verified_body(files[f"{variant}/{account}.csv"], profile), profile)
