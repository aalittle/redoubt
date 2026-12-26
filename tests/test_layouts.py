"""Reading a bank file nobody has seen before (#201, ADR 0050).

These go through `CsvImporter.run`, as the Import page does, so the question, the read-back and the
rows that are stored all come from the code a person uses. Every row here is made up.
"""

from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from household_finance.layouts import CHOOSE, IN, ONE, OUT, TWO
from household_finance.screens import CsvImporter
from psycopg.rows import TupleRow

from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import DbSettings
from redoubt.members import list_members
from redoubt.surface import FileQuestion, SurfaceError

Conn = psycopg.Connection[TupleRow]

ONE_COLUMN = b"""\
Date,Merchant,Amount
12/22/2026,Warehouse of Wonders,145.66
12/23/2026,Corner Bakery,4.50
12/24/2026,Warehouse of Wonders,-20.00
"""
TWO_COLUMNS = b"""\
Date,Details,Withdrawn,Paid in,Balance
2026-12-21,Corner Bakery,4.50,,995.50
2026-12-22,Acme Payroll,,"2,000.00","2,995.50"
"""
NO_HEADER = b"""\
22 Dec 2026,Warehouse of Wonders,-145.66
23 Dec 2026,Corner Bakery,-4.50
"""
EITHER_WAY = b"""\
Date,Merchant,Amount
03/04/2026,Warehouse of Wonders,-145.66
05/04/2026,Corner Bakery,-4.50
"""


@pytest.fixture
def conn(
    built_settings: DbSettings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Conn]:
    monkeypatch.setenv("HOME", str(tmp_path))
    with built_settings.connect(APP_ROLE, autocommit=True) as conn:
        yield conn


class Page:
    """The Import page: it sends the file with the answers so far, and `sure` from its button."""

    def __init__(self, conn: Conn, traces: Path, data: bytes, account: str = "Card"):
        self.conn, self.traces, self.data = conn, traces, data
        known = conn.execute("select 1 from account where name = %s", (account,)).fetchone()
        kind = "(already exists)" if known else "credit"
        self.values = {"account": account, "kind": kind}

    def send(self, sure: bool = False, **answers: str) -> list[str] | FileQuestion:
        people = list_members(self.conn)
        result = CsvImporter().run(
            self.conn,
            people[0] if people else None,
            self.traces,
            self.data,
            {**self.values, **answers},
            sure,
        )
        return result if isinstance(result, FileQuestion) else list(result)

    def ask(self, **answers: str) -> FileQuestion:
        result = self.send(False, **answers)
        assert isinstance(result, FileQuestion)
        return result


def default(question: FileQuestion, name: str) -> str:
    (field,) = [field for field in question.fields if field.name == name]
    return field.default


def option(question: FileQuestion, name: str, starts: str) -> str:
    (field,) = [field for field in question.fields if field.name == name]
    (found,) = [choice for choice in field.options if choice.startswith(starts)]
    return found


def stored(conn: Conn) -> list[tuple[str, int, str]]:
    return [
        (str(day), cents, text)
        for day, cents, text in conn.execute(
            "select posted_on, amount_cents, norm_description from txn order by posted_on, id"
        )
    ]


def test_one_column_is_read_back_in_words_before_anything_is_saved(
    conn: Conn, tmp_path: Path
) -> None:
    page = Page(conn, tmp_path, ONE_COLUMN)
    question = page.ask()
    assert question.row == (
        ("Date", "12/22/2026"),
        ("Merchant", "Warehouse of Wonders"),
        ("Amount", "145.66"),
    )
    assert default(question, "date") == "1. Date: 12/22/2026"
    assert default(question, "description") == "2. Merchant: Warehouse of Wonders"
    # The one thing that must come from the person, so nothing is read back yet.
    assert default(question, "direction") == CHOOSE
    assert not question.reads

    question = page.ask(direction=OUT)
    assert question.reads == [
        "On December 22, 2026 you spent $145.66 at Warehouse of Wonders.",
        "On December 24, 2026 you received $20.00 from Warehouse of Wonders.",
    ]
    assert stored(conn) == []
    assert conn.execute("select count(*) from import_profile").fetchone() == (0,)

    assert isinstance(page.send(sure=True, direction=OUT), list)
    assert stored(conn) == [
        ("2026-12-22", -14566, "Warehouse of Wonders"),
        ("2026-12-23", -450, "Corner Bakery"),
        ("2026-12-24", 2000, "Warehouse of Wonders"),
    ]


def test_saying_the_first_row_is_money_in_turns_every_row(conn: Conn, tmp_path: Path) -> None:
    page = Page(conn, tmp_path, ONE_COLUMN)
    assert page.ask(direction=IN).reads[0].startswith("On December 24, 2026 you spent $20.00")
    page.send(sure=True, direction=IN)
    assert [cents for _, cents, _ in stored(conn)] == [14566, 450, -2000]


def test_two_columns_ask_which_is_which(conn: Conn, tmp_path: Path) -> None:
    page = Page(conn, tmp_path, TWO_COLUMNS, "Chequing")
    question = page.ask()
    assert default(question, "shape") == TWO
    assert (default(question, "debit"), default(question, "credit")) == (CHOOSE, CHOOSE)
    debit, credit = option(question, "debit", "3."), option(question, "credit", "4.")
    assert page.ask(debit=debit, credit=credit).reads == [
        "On December 21, 2026 you spent $4.50 at Corner Bakery.",
        "On December 22, 2026 you received $2,000.00 from Acme Payroll.",
    ]
    page.send(sure=True, debit=debit, credit=credit)
    assert [cents for _, cents, _ in stored(conn)] == [-450, 200000]


def test_a_file_with_no_headings_imports(conn: Conn, tmp_path: Path) -> None:
    page = Page(conn, tmp_path, NO_HEADER)
    question = page.ask()
    assert question.row[1] == ("Part 2", "Warehouse of Wonders")
    page.send(sure=True, direction=OUT)
    assert stored(conn) == [
        ("2026-12-22", -14566, "Warehouse of Wonders"),
        ("2026-12-23", -450, "Corner Bakery"),
    ]


def test_a_date_that_reads_two_ways_is_asked_about(conn: Conn, tmp_path: Path) -> None:
    page = Page(conn, tmp_path, EITHER_WAY)
    question = page.ask(direction=OUT)
    (order,) = [field for field in question.fields if field.name == "order"]
    assert order.label == "Which day is 03/04/2026?"
    assert set(order.options) == {
        CHOOSE,
        "Month first: March 4, 2026",
        "Day first: April 3, 2026",
    }
    assert order.default == CHOOSE
    assert not question.reads
    # Being sure is not an answer: with the day still unsaid, nothing is imported.
    assert isinstance(page.send(sure=True, direction=OUT), FileQuestion)
    assert stored(conn) == []

    page.send(sure=True, direction=OUT, order="Day first: April 3, 2026")
    assert [day for day, _, _ in stored(conn)] == ["2026-04-03", "2026-04-05"]


def test_one_date_that_reads_one_way_settles_it_for_the_file(conn: Conn, tmp_path: Path) -> None:
    page = Page(conn, tmp_path, EITHER_WAY + b"25/04/2026,Corner Bakery,-1.00\n")
    question = page.ask(direction=OUT)
    assert "order" not in [field.name for field in question.fields]
    assert question.reads[0].startswith("On April 3, 2026")


def test_the_same_accounts_next_file_asks_nothing(conn: Conn, tmp_path: Path) -> None:
    Page(conn, tmp_path, EITHER_WAY).send(
        sure=True, direction=OUT, order="Day first: April 3, 2026"
    )
    lines = Page(conn, tmp_path, EITHER_WAY + b"06/04/2026,Tea House,-3.00\n").send()
    assert isinstance(lines, list)
    assert lines[0] == "3 rows read; 1 added, 2 already imported"
    assert stored(conn)[-1] == ("2026-04-06", -300, "Tea House")
    # Another account is another bank, so what this one was taught says nothing about it.
    assert isinstance(Page(conn, tmp_path, EITHER_WAY, "Other card").send(), FileQuestion)


def test_a_file_laid_out_another_way_is_asked_about_again(conn: Conn, tmp_path: Path) -> None:
    Page(conn, tmp_path, ONE_COLUMN).send(sure=True, direction=OUT)
    # Read by the old answer, the swapped columns would have been a wrong import, not an error.
    question = Page(conn, tmp_path, NO_HEADER).ask()
    assert question.title == "This file isn't laid out like this account's last one"
    Page(conn, tmp_path, NO_HEADER).send(sure=True, direction=OUT)
    logged = conn.execute(
        "select before ->> 'date_format', after ->> 'date_format' from write_log"
        " where target_table = 'import_profile' order by id"
    ).fetchall()
    assert logged == [(None, "%m/%d/%Y"), ("%m/%d/%Y", "%d %b %Y")]


@pytest.mark.parametrize(
    ("line", "why"),
    [
        (b"soon,Corner Bakery,4.50\n", "Line 5: 'soon' is not a date"),
        (b"12/25/2026,Corner Bakery,four\n", "Line 5: 'four' is not an amount"),
        (b"12/25/2026,Bakery, Corner,4.50\n", "Line 5: 4 columns under 3 headings"),
        (b"12/25/2026,Corner Bakery\n", "Line 5: 2 columns"),
    ],
)
def test_a_row_that_cant_be_read_is_named_and_nothing_is_saved(
    conn: Conn, tmp_path: Path, line: bytes, why: str
) -> None:
    page = Page(conn, tmp_path, ONE_COLUMN + line)
    question = page.send(
        sure=True, date="1.", description="2.", shape=ONE, amount="3.", direction=OUT
    )
    assert isinstance(question, FileQuestion)
    assert why in question.problem
    assert not question.reads
    assert stored(conn) == []
    # The same row in a later file, where nothing is asked, refuses the file by line too.
    Page(conn, tmp_path, ONE_COLUMN).send(sure=True, direction=OUT)
    before = stored(conn)
    with pytest.raises(SurfaceError, match="line 5"):
        Page(conn, tmp_path, ONE_COLUMN + line).send()
    assert stored(conn) == before


def test_a_first_row_with_a_broken_date_is_not_taken_for_a_heading(
    conn: Conn, tmp_path: Path
) -> None:
    broken = NO_HEADER.replace(b"22 Dec 2026", b"22 Dcm 2026")
    with pytest.raises(SurfaceError, match="line 1: it holds an amount"):
        Page(conn, tmp_path, broken).send()


def test_a_file_with_no_purchases_is_refused_and_traced(conn: Conn, tmp_path: Path) -> None:
    with pytest.raises(SurfaceError, match="no line of this file holds a date and an amount"):
        Page(conn, tmp_path, b"hello\nSECRET words\n").send()
    trace = "".join(path.read_text() for path in tmp_path.glob("*/*.jsonl"))
    assert "import refused" in trace
    assert "SECRET" not in trace


def test_lines_above_the_headings_are_left_out_and_said(conn: Conn, tmp_path: Path) -> None:
    page = Page(conn, tmp_path, b"Statement for December\n\n" + ONE_COLUMN)
    question = page.ask(direction=OUT)
    assert question.note.endswith("1 line above the first one.")
    page.send(sure=True, direction=OUT)
    assert len(stored(conn)) == 3


def test_pending_rows_are_known_by_a_column_that_says_so(conn: Conn, tmp_path: Path) -> None:
    data = b"Date,Shop,Amount,State\n12/22/2026,Tea,-3.00,Posted\n12/23/2026,Bun,-2.00,Pending\n"
    Page(conn, tmp_path, data).send(sure=True, direction=OUT)
    statuses = conn.execute("select status from txn order by posted_on").fetchall()
    assert statuses == [("posted",), ("pending",)]


def test_one_part_cant_be_two_things(conn: Conn, tmp_path: Path) -> None:
    question = Page(conn, tmp_path, ONE_COLUMN).ask(description="1.", direction=OUT)
    assert question.problem.startswith("One part can't be two things")
    assert not question.reads


def test_an_account_that_doesnt_exist_is_said_before_any_question(
    conn: Conn, tmp_path: Path
) -> None:
    page = Page(conn, tmp_path, ONE_COLUMN)
    page.values["kind"] = "(already exists)"
    with pytest.raises(SurfaceError, match="no account named 'Card'"):
        page.send()
