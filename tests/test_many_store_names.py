"""A household whose bank writes its stores in 600 joined ways. The list of them doesn't fit in the
20,000 characters that a model's query may have (ADR 0062, #215)."""

import time
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from household_finance.demo import load_demo
from household_finance.generator.household import DEFAULT_SEED, build_clean
from household_finance.letter import NO_CATEGORY_PICK, LetterScreen
from household_finance.money_in import PAY
from household_finance.money_question import MoneyQuestions
from household_finance.reading import FinanceReader, FinanceReading, Vocabulary, with_stores
from household_finance.spend import AskSpendingArgs, build_pack
from household_finance.stores import Same

from redoubt.agents import PackSpec
from redoubt.ask import Caller
from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import DbSettings
from redoubt.query_isolation import (
    MAX_READING_CHARS,
    MAX_SQL_CHARS,
    ReadLogin,
    run_generated_sql,
)
from redoubt.screens import open_rows, open_screen
from redoubt.tools import ToolError

TODAY = date(2026, 12, 23)
CALLER = Caller(uuid4(), "owner", "web", uuid4())
LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
SHOPS = [f"{letter}{letter}LAMPS {word}" for letter in LETTERS[:15] for word in ("ONE", "TWO")]
TOWNS = ["", *(f" {letter}TOWN HARBOUR" for letter in LETTERS[:20])]
FIRST = SHOPS[0]


def add(settings: DbSettings, *rows: tuple[str, int, str | None]) -> None:
    """(shop, cents, what the money in may be), once for every town."""
    with settings.connect(APP_ROLE) as conn:
        account = conn.execute("select account_id, import_batch from txn limit 1").fetchone()
        assert account is not None
        conn.cursor().executemany(
            "insert into txn (account_id, import_batch, posted_on, amount_cents, status, money_in,"
            " raw_description, norm_description, dedupe_key)"
            " values (%s, %s, '2026-12-05', %s, 'posted', %s, %s, %s, %s)",
            [
                (*account, cents, kind, shop + town, shop + town, f"{shop}{town}{cents}")
                for shop, cents, kind in rows
                for town in TOWNS
            ],
        )


@pytest.fixture
def pack(built_settings: DbSettings) -> PackSpec:
    with built_settings.connect(APP_ROLE) as conn:
        load_demo(conn, build_clean(DEFAULT_SEED, TODAY))
    add(built_settings, *((shop, -100_00 if shop == FIRST else -100, None) for shop in SHOPS))
    built = build_pack(built_settings, today=lambda: TODAY)
    reader = reader_of(built)
    assert len(reader.vocab.written(FIRST.lower())) == len(TOWNS)
    assert len(with_stores(reader.vocab)) > MAX_SQL_CHARS
    return built


def reader_of(pack: PackSpec) -> FinanceReader:
    reader = pack.agents[0].reader
    assert isinstance(reader, FinanceReader)
    return reader


def letter_of(pack: PackSpec) -> LetterScreen:
    assert pack.surface is not None and isinstance(pack.surface.letter, LetterScreen)
    return pack.surface.letter


@pytest.mark.parametrize("kind", ["top_n", "largest_group", "per_group"])
def test_ask_ranks_and_lists_stores(pack: PackSpec, kind: str) -> None:
    reader = reader_of(pack)
    n = 3 if kind == "top_n" else None
    asked = FinanceReading(kind, group_by="merchant", months=["2026-12"], n=n)
    sql = reader.stated(asked).sql
    assert sql is not None
    table = reader.run(sql).table
    assert table is not None
    assert (FIRST.lower(), str(Decimal(100 * len(TOWNS)).quantize(Decimal("0.01")))) in table.rows


def test_the_letters_stores_with_no_category(pack: PackSpec, tmp_path: Path) -> None:
    look = letter_of(pack).picked(NO_CATEGORY_PICK)
    assert look is not None
    shown = open_screen(look, "household_finance", tmp_path, caller=CALLER)
    assert [question["error"] for question in shown["questions"]] == [None] * len(
        shown["questions"]
    )
    rows: list[Any] = next(b for b in shown["view"]["blocks"] if b["type"] == "listing")["rows"]
    assert (rows[0]["label"], rows[0]["value"]) == (FIRST, "$2,100.00")


def test_the_letters_question_about_money_in(
    pack: PackSpec, built_settings: DbSettings, tmp_path: Path
) -> None:
    add(built_settings, (FIRST, 5_00, PAY))
    letter = letter_of(pack)
    asked = MoneyQuestions(letter.reader)
    waiting = asked.waiting(letter.run(asked.question().reading.sql or ""))
    assert waiting is not None
    one = next(each for each in waiting if each.store == FIRST.lower())
    assert (one.count, one.total) == (len(TOWNS), Decimal("105.00"))
    behind = open_rows(letter, "household_finance", one.id, tmp_path, caller=CALLER)
    assert (
        behind is not None
        and behind["error"] is None
        and len(behind["table"]["rows"]) == len(TOWNS)
    )


def test_a_models_query_is_no_longer_than_before(pack: PackSpec) -> None:
    """The tool's own limit is lower. Without it, query isolation still refuses."""
    tool = next(tool for tool in pack.tools if tool.name == "ask_spending")
    long = AskSpendingArgs.model_construct(sql=f"SELECT 1 -- {'x' * MAX_SQL_CHARS}")
    with pytest.raises(ToolError, match=f"longer than {MAX_SQL_CHARS}"):
        tool.handler(None, long)  # pyright: ignore[reportArgumentType]


def test_five_thousand_names_are_quick(built_settings: DbSettings) -> None:
    """The scan before the query has no timer of its own, so a long list must not slow it."""
    names = [f"SHOP O'{chr(65 + n % 26)}{'X' * 20} {_word(n)}" for n in range(5_000)]
    lowered = [name.lower() for name in names]
    vocab = Vocabulary.from_names(names, [], [], same=[Same(lowered[0], lowered)])
    sql = f"SELECT COUNT(*) FROM {with_stores(vocab)}"
    assert 10 * MAX_SQL_CHARS < len(sql) < MAX_READING_CHARS
    login = ReadLogin(built_settings, "redoubt_ask")
    started = time.monotonic()
    result = run_generated_sql(login, "redoubt_ask", sql, max_chars=MAX_READING_CHARS)
    assert result.rows == (("0",),)
    assert time.monotonic() - started < 3


def _word(number: int) -> str:
    return "".join(chr(65 + number // 26**place % 26) for place in range(3))
