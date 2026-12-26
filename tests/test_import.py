"""`redoubt import` (#13). Parsing and matching need nothing; the rest needs Postgres.

Every bank line here is made up. Real exports never go in the repo (rule 8).
"""

import io
from datetime import date
from pathlib import Path

import psycopg
import pytest
from household_finance.demo import pair_transfers, superseded_pending
from household_finance.generator.household import DEFAULT_SEED, EVAL_TODAY, build_clean
from household_finance.generator.writer import build_files
from household_finance.importer import (
    PROFILES,
    ImportFileError,
    ImportSummary,
    ParsedRow,
    StoredRow,
    import_rows,
    match_pending,
    match_transfers,
    normalize,
    parse_cents,
    parse_file,
    print_summary,
    read_file,
)

from redoubt.cli import main
from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import DbSettings

CARD = PROFILES["card_debit_credit"]
KEY = b"k" * 32
# The shape of a real card export: tab-separated, no header, an empty column, a masked card.
CARD_FILE = (
    b"2026-12-18\tINTEREST CHARGE\t4.79\t\t4500********0000\n"
    b"2026-12-18\tCORNER BAKERY #12 TORONTO, ON\t12.52\t\t4500********0001\n"
    b"2026-12-19\tPAYMENT THANK YOU\t\t500.00\t4500********0000\n"
)


# --- parsing ---


def test_a_charge_is_money_out_and_a_payment_is_money_in() -> None:
    rows, notes = parse_file(CARD_FILE, CARD)
    assert [(r.posted_on, r.amount_cents, r.norm_description) for r in rows] == [
        (date(2026, 12, 18), -479, "INTEREST CHARGE"),
        (date(2026, 12, 18), -1252, "CORNER BAKERY #12 TORONTO, ON"),
        (date(2026, 12, 19), 50000, "PAYMENT THANK YOU"),
    ]
    assert all(r.status == "posted" for r in rows)
    assert notes == []


def test_a_comma_separated_file_with_a_quoted_comma_parses_the_same() -> None:
    data = b'2026-12-18,"CORNER BAKERY #12 TORONTO, ON",12.52,,4500********0001\n'
    rows, _ = parse_file(data, CARD)
    assert (rows[0].amount_cents, rows[0].norm_description) == (
        -1252,
        "CORNER BAKERY #12 TORONTO, ON",
    )


@pytest.mark.parametrize(
    ("text", "cents"),
    [("12.52", 1252), ("0.10", 10), ("1,234.5", 123450), ("7", 700), ("$3.05", 305), ("+4", 400)],
)
def test_amounts_become_exact_cents(text: str, cents: int) -> None:
    assert parse_cents(text, line=1, allow_negative=False) == cents


@pytest.mark.parametrize("text", ["-1.50", "-$1.50", "$-1.50", "(1.50)", "($1.50)", "1.50-"])
def test_each_way_a_bank_writes_a_minus_is_read(text: str) -> None:
    assert parse_cents(text, line=1, allow_negative=True) == -150
    with pytest.raises(ImportFileError, match="negative"):
        parse_cents(text, line=1, allow_negative=False)


@pytest.mark.parametrize(
    "text", ["12.345", "(-1.00)", "--1", "-1-", "()", "abc", "1.2.3", "", "12,34.00"]
)
def test_a_malformed_amount_is_refused(text: str) -> None:
    with pytest.raises(ImportFileError, match="line 3"):
        parse_cents(text, line=3, allow_negative=True)


@pytest.mark.parametrize(
    ("line", "message"),
    [
        (b"2026-12-18\tBOTH\t1.00\t2.00\tx\n", "exactly one of debit and credit"),
        (b"2026-12-18\tNEITHER\t\t\tx\n", "exactly one of debit and credit"),
        (b"2026-12-18\tNEGATIVE\t-1.00\t\tx\n", "negative"),
        (b"18/12/2026\tWRONG DATE\t1.00\t\tx\n", "not a date"),
        (b"2026-12-18\tSHORT\n", "columns"),
        ("2026-12-18\t\x1b\u200b\t1.00\t\tx\n".encode(), "empty"),
    ],
)
def test_one_bad_line_refuses_the_whole_file_naming_the_line(line: bytes, message: str) -> None:
    with pytest.raises(ImportFileError, match=f"line 2: .*{message}"):
        parse_file(CARD_FILE.splitlines(keepends=True)[0] + line, CARD)


def test_control_and_invisible_characters_never_reach_the_stored_text() -> None:
    # A bare carriage return ends a CSV record, so it can't sit inside a field; \x85 can.
    data = "2026-12-18\tEVIL\x1b[2J SHOP\u202e\u200b\x85\x07\t1.00\t\tx\n".encode()
    (row,), _ = parse_file(data, CARD)
    for text in (row.raw_description, row.norm_description):
        assert not any(ch in text for ch in "\x1b\u202e\u200b\x85\x07")
    assert row.norm_description == "EVIL [2J SHOP"


def test_normalize_collapses_whitespace_and_folds_compatibility_forms() -> None:
    fullwidth_coffee = "\uff23\uff2f\uff26\uff26\uff25\uff25"
    assert normalize(f"  {fullwidth_coffee}\t\tSHOP  ") == "COFFEE SHOP"


def test_two_identical_coffees_get_different_keys_and_a_reimport_the_same_ones() -> None:
    data = b"2026-12-18\tCOFFEE\t4.50\t\tx\n" * 2
    first, _ = parse_file(data, CARD)
    again, _ = parse_file(data, CARD)
    assert first[0].dedupe_key != first[1].dedupe_key
    assert [r.dedupe_key for r in first] == [r.dedupe_key for r in again]


def test_a_header_file_must_have_the_profiles_columns() -> None:
    with pytest.raises(ImportFileError, match="no 'Trans Date' column"):
        parse_file(b"Date,Description,Amount\n2026-01-01,X,1.00\n", PROFILES["synthetic_visa"])


def test_a_file_that_is_not_utf8_is_read_and_says_so() -> None:
    (row,), notes = parse_file("2026-12-18\tCAFÉ\t1.00\t\tx\n".encode("cp1252"), CARD)
    assert row.norm_description == "CAFÉ"
    assert notes and "Windows-1252" in notes[0]


# --- the synthetic marker decides data_origin ---


def _generated(account: str) -> bytes:
    return build_files(DEFAULT_SEED, EVAL_TODAY, KEY)[f"clean/{account}.csv"]


def test_a_signed_generated_file_is_synthetic() -> None:
    body, origin, _ = read_file(_generated("visa"), PROFILES["synthetic_visa"], KEY)
    assert origin == "synthetic"
    assert not body.startswith(b"#")


@pytest.mark.parametrize(
    ("change", "profile"),
    [
        ("edit", "synthetic_visa"),  # a row added or changed
        ("key", "synthetic_visa"),  # made on another machine
        ("profile", "synthetic_chequing"),  # offered as the wrong account format
        ("card", "card_debit_credit"),  # a real profile never reads the marker as proof
    ],
)
def test_anything_but_a_verified_marker_is_real(change: str, profile: str) -> None:
    data = _generated("visa")
    key = KEY
    if change == "edit":
        data += b"01/02/2026,EXTRA ROW,1.00,posted\n"
    if change == "key":
        key = b"x" * 32
    _, origin, notes = read_file(data, PROFILES[profile], key)
    assert origin == "real"
    assert notes and "did not verify" in notes[0]


# --- matching ---


def _stored(
    row_id: str, account: str, day: int, cents: int, text: str, status: str = "posted"
) -> StoredRow:
    return StoredRow(row_id, account, date(2026, 12, day), cents, status, text, is_new=True)


def test_a_transfer_pairs_only_when_each_side_has_one_candidate() -> None:
    rows = [
        _stored("out", "chq", 10, -20000, "TRANSFER TO SAVINGS"),
        _stored("in", "sav", 11, 20000, "TRANSFER FROM CHEQUING"),
    ]
    assert match_transfers(rows) == ([("out", "in")], [])

    rows.append(_stored("in2", "sav", 12, 20000, "TRANSFER FROM CHEQUING"))
    pairs, ambiguous = match_transfers(rows)
    assert pairs == []
    assert {row.id for row in ambiguous} == {"out", "in", "in2"}


def test_one_inflow_with_two_possible_outflows_is_not_paired_either() -> None:
    rows = [
        _stored("out1", "chq", 10, -20000, "TRANSFER TO SAVINGS"),
        _stored("out2", "visa", 10, -20000, "TFR TO GIC"),
        _stored("in", "sav", 11, 20000, "TRANSFER FROM CHEQUING"),
    ]
    pairs, ambiguous = match_transfers(rows)
    assert pairs == []
    assert {row.id for row in ambiguous} == {"out1", "out2", "in"}


def test_a_purchase_and_a_deposit_of_the_same_amount_are_not_a_transfer() -> None:
    rows = [
        _stored("buy", "visa", 10, -5000, "HARDWARE STORE"),
        _stored("pay", "chq", 10, 5000, "SALARY"),
    ]
    assert match_transfers(rows) == ([], [])


def test_rows_in_the_same_account_never_pair() -> None:
    rows = [
        _stored("a", "chq", 10, -5000, "TRANSFER"),
        _stored("b", "chq", 10, 5000, "TRANSFER"),
    ]
    assert match_transfers(rows) == ([], [])


def test_a_pending_row_is_replaced_by_its_posted_version_only() -> None:
    rows = [
        _stored("p", "visa", 10, -1999, "BOOKSHOP", "pending"),
        _stored("far", "visa", 20, -1999, "BOOKSHOP #44"),  # too late
        _stored("other", "visa", 11, -1999, "GAS STATION"),  # different merchant
        _stored("q", "visa", 12, -1999, "BOOKSHOP #44"),
    ]
    assert match_pending(rows) == {"p": "q"}
    assert match_pending(rows[:2]) == {}  # ten days later is not its posted version


# --- against Postgres ---


def _import(
    settings: DbSettings,
    data: bytes,
    profile: str,
    account: str,
    kind: str | None = "credit",
    key: bytes = KEY,
):
    body, origin, _ = read_file(data, PROFILES[profile], key)
    rows, _ = parse_file(body, PROFILES[profile])
    with settings.connect(APP_ROLE) as conn:
        return import_rows(
            conn,
            rows,
            origin=origin,
            account_name=account,
            account_kind=kind,
            profile_name=profile,
            file_sha256="0" * 64,
        )


def _count(settings: DbSettings, query: bytes) -> int:
    # The ask.* views are for the read role only; the app role reads the tables.
    role = "redoubt_ask" if b"ask." in query else APP_ROLE
    with settings.connect(role) as conn:
        row = conn.execute(query).fetchone()
        assert row is not None
        return int(row[0])


def test_importing_the_same_file_twice_adds_nothing(built_settings: DbSettings) -> None:
    first = _import(built_settings, CARD_FILE, "card_debit_credit", "Visa ...0000")
    again = _import(built_settings, CARD_FILE, "card_debit_credit", "Visa ...0000")
    assert (first.rows_added, again.rows_added, again.duplicates) == (3, 0, 3)
    assert _count(built_settings, b"select count(*) from txn") == 3


def test_an_overlapping_export_adds_only_the_new_rows(built_settings: DbSettings) -> None:
    _import(built_settings, CARD_FILE, "card_debit_credit", "Visa ...0000")
    later = CARD_FILE.splitlines(keepends=True)[1] + b"2026-12-20\tBOOKSHOP\t9.99\t\tx\n"
    assert _import(built_settings, later, "card_debit_credit", "Visa ...0000").rows_added == 1


def test_two_identical_same_day_coffees_both_survive(built_settings: DbSettings) -> None:
    data = b"2026-12-18\tCOFFEE\t4.50\t\tx\n" * 2
    assert _import(built_settings, data, "card_debit_credit", "Visa ...0000").rows_added == 2
    assert _import(built_settings, data, "card_debit_credit", "Visa ...0000").rows_added == 0
    assert (
        _count(built_settings, b"select count(*) from ask.transactions where description='COFFEE'")
        == 2
    )


def test_a_pending_row_is_hidden_once_its_posted_version_arrives(
    built_settings: DbSettings,
) -> None:
    profile = PROFILES["synthetic_visa"]
    header = ",".join(str(name) for name in profile.columns.values()).encode()
    pending = header + b"\n12/10/2026,BOOKSHOP,19.99,pending\n"
    posted = header + b"\n12/12/2026,BOOKSHOP #44,19.99,posted\n"
    # Unsigned files of a synthetic profile import as real; the matching is the same.
    _import(built_settings, pending, "synthetic_visa", "Visa ...0000")
    assert _count(built_settings, b"select count(*) from ask.transactions") == 1
    summary = _import(built_settings, posted, "synthetic_visa", "Visa ...0000")
    assert summary.rows_superseded == 1
    with built_settings.connect("redoubt_ask") as conn:
        shown = conn.execute(b"select description, status from ask.transactions").fetchall()
    with built_settings.connect(APP_ROLE) as conn:
        logged = conn.execute(
            b"select count(*) from write_log where target_table = 'txn'"
        ).fetchone()
    assert shown == [("BOOKSHOP #44", "posted")]
    assert logged == (1,)  # the earlier import's row changed, so the change is logged


def test_the_generated_household_imports_and_ambiguous_transfers_stay_unpaired(
    built_settings: DbSettings,
) -> None:
    files = build_files(DEFAULT_SEED, EVAL_TODAY, KEY)
    summaries = [
        _import(built_settings, files[f"clean/{acct}.csv"], f"synthetic_{acct}", name, kind)
        for acct, name, kind in (
            ("chequing", "Everyday Chequing", "checking"),
            ("savings", "High Interest Savings", "savings"),
            ("visa", "Travel Visa", "credit"),
        )
    ]
    rows = build_clean(DEFAULT_SEED, EVAL_TODAY)
    assert all(s.origin == "synthetic" for s in summaries)
    assert sum(s.rows_added for s in summaries) == len(rows)
    assert sum(s.rows_superseded for s in summaries) == len(superseded_pending(rows))
    # demo-load pairs the generator's deliberately ambiguous pair (two pairs); the importer can't.
    assert sum(s.transfers_paired for s in summaries) == len(set(pair_transfers(rows).values())) - 2
    ambiguous = [line for s in summaries for line in s.ambiguous_transfers]
    assert len(ambiguous) == 4
    assert all("200.00" in line for line in ambiguous)
    with built_settings.connect(APP_ROLE) as conn:
        assert conn.execute(b"select data_origin from household").fetchall() == [("synthetic",)]
        assert conn.execute(
            b"select count(*) from txn where transfer_pair_id is not null"
            b" and norm_description = 'TRANSFER TO EXT ACCOUNT'"
        ).fetchone() == (0,)

    out = io.StringIO()
    print_summary(summaries[1], [], out)
    assert "Left unpaired: more than one pairing fits" in out.getvalue()


def test_real_data_is_never_imported_into_a_synthetic_household(
    built_settings: DbSettings,
) -> None:
    files = build_files(DEFAULT_SEED, EVAL_TODAY, KEY)
    _import(built_settings, files["clean/visa.csv"], "synthetic_visa", "Travel Visa")
    before = _count(built_settings, b"select count(*) from txn")
    with pytest.raises(ImportFileError, match="never mixed"):
        _import(built_settings, CARD_FILE, "card_debit_credit", "Travel Visa")
    assert _count(built_settings, b"select count(*) from txn") == before
    with built_settings.connect(APP_ROLE) as conn:
        assert conn.execute(b"select data_origin from household").fetchall() == [("synthetic",)]


def test_the_first_real_import_makes_a_real_household(built_settings: DbSettings) -> None:
    _import(built_settings, CARD_FILE, "card_debit_credit", "Visa ...0000")
    with built_settings.connect(APP_ROLE) as conn:
        assert conn.execute(b"select data_origin from household").fetchall() == [("real",)]
        assert conn.execute(b"select count(*) from membership where role='owner'").fetchone() == (
            1,
        )


def test_an_import_that_fails_partway_writes_nothing(built_settings: DbSettings) -> None:
    good = parse_file(CARD_FILE, CARD)[0]
    # The same dedupe key twice in one batch is fine; a row the database refuses is not.
    bad = ParsedRow(9, date(2026, 12, 20), 100, "settled", "X", "X", "k")
    # autocommit: without import_rows' own transaction, the good rows would stay written.
    # The match: the error must be the bad row's, raised after the good rows went in. (Without
    # the transaction, LOCK TABLE fails first, and this test would pass for the wrong reason.)
    with (
        built_settings.connect(APP_ROLE, autocommit=True) as conn,
        pytest.raises(psycopg.errors.CheckViolation, match="txn_status_check"),
    ):
        import_rows(
            conn,
            [*good, bad],
            origin="real",
            account_name="Visa ...0000",
            account_kind="credit",
            profile_name="card_debit_credit",
            file_sha256="0" * 64,
        )
    for table in (b"household", b"txn", b"import_batch", b"write_log"):
        assert _count(built_settings, b"select count(*) from " + table) == 0


def test_a_new_account_needs_a_kind(built_settings: DbSettings) -> None:
    with pytest.raises(ImportFileError, match="choose its type"):
        _import(built_settings, CARD_FILE, "card_debit_credit", "Visa ...0000", kind=None)


def _then(settings: DbSettings, first: str, *later: str) -> tuple[ImportSummary, list[str]]:
    """Import files into one account; what the last one did, and the amounts shown after."""
    header = ",".join(str(name) for name in PROFILES["synthetic_visa"].columns.values())
    summaries = [
        _import(settings, f"{header}\n{rows}\n".encode(), "synthetic_visa", "Visa ...0000")
        for rows in (first, *later)
    ]
    with settings.connect("redoubt_ask") as conn:
        shown = conn.execute(b"select (-amount)::text from ask.transactions order by 1").fetchall()
    return summaries[-1], [row[0] for row in shown]


PENDING_50 = "12/10/2026,CORNER CAFE,50.00,pending"


def test_a_pending_row_that_posts_with_a_tip_is_not_counted_twice(
    built_settings: DbSettings,
) -> None:
    # The nearest amount is its posted version; 8.00 is another visit.
    after = (
        "12/09/2026,BOOKSHOP,5.00,posted\n12/11/2026,CORNER CAFE #4,60.00,posted\n"
        "12/12/2026,CORNER CAFE,8.00,posted"
    )
    summary, shown = _then(built_settings, PENDING_50, after)
    assert (summary.rows_superseded, summary.dropped_pending) == (1, [])
    assert shown == ["5.00", "60.00", "8.00"]
    assert summary.amounts_changed == [
        "2026-12-10 -50.00 CORNER CAFE -> 2026-12-11 -60.00 CORNER CAFE #4"
    ]
    with built_settings.connect(APP_ROLE) as conn:
        logged = conn.execute(
            b"select count(*) from write_log where target_table = 'txn'"
        ).fetchone()
    assert logged == (1,)


@pytest.mark.parametrize(
    ("after", "why"),
    [
        (f"{PENDING_50}\n12/11/2026,CORNER CAFE,60.00,posted", "still in the file"),
        ("12/11/2026,CORNER CAFE,60.00,posted", "the file does not cover its date"),
        (
            "12/09/2026,BOOKSHOP,5.00,posted\n12/18/2026,CORNER CAFE,60.00,posted",
            "eight days is too late",
        ),
        (
            "12/09/2026,BOOKSHOP,5.00,posted\n12/11/2026,CORNER CAFE,-60.00,posted",
            "a refund is not a purchase",
        ),
    ],
)
def test_a_pending_row_stays_shown_without_good_reason(
    built_settings: DbSettings, after: str, why: str
) -> None:
    summary, shown = _then(built_settings, PENDING_50, after)
    assert summary.rows_superseded == 0 and "50.00" in shown, why


def test_a_pending_row_that_vanished_is_named(built_settings: DbSettings) -> None:
    after = "12/09/2026,BOOKSHOP,5.00,posted\n12/11/2026,HARDWARE,60.00,posted"
    summary, shown = _then(built_settings, PENDING_50, after)
    assert "50.00" in shown and len(summary.dropped_pending) == 1
    assert "CORNER CAFE" in summary.dropped_pending[0]


BOOKS = "12/09/2026,BOOKSHOP,5.00,posted"
TIPPED = "12/11/2026,CORNER CAFE,60.00,posted"


def test_the_posted_row_may_have_come_in_an_earlier_file(built_settings: DbSettings) -> None:
    summary, shown = _then(built_settings, PENDING_50, TIPPED, f"{BOOKS}\n{TIPPED}")
    assert (summary.rows_superseded, shown) == (1, ["5.00", "60.00"])


def test_only_a_row_in_this_file_can_be_the_posted_version(built_settings: DbSettings) -> None:
    # The bank no longer lists the 12/14 row either, so nothing says that the two belong together.
    later = "12/14/2026,CORNER CAFE,8.00,posted"
    covers = f"{BOOKS}\n12/12/2026,BOOKSHOP,9.00,posted"
    summary, shown = _then(built_settings, PENDING_50, later, covers)
    assert (summary.rows_superseded, len(summary.dropped_pending)) == (0, 1)
    assert "50.00" in shown


def test_another_accounts_file_says_nothing_about_this_one(built_settings: DbSettings) -> None:
    _then(built_settings, PENDING_50)
    header = ",".join(str(name) for name in PROFILES["synthetic_visa"].columns.values())
    data = f"{header}\n{BOOKS}\n{TIPPED}\n".encode()
    summary = _import(built_settings, data, "synthetic_visa", "Another card")
    assert (summary.rows_superseded, summary.dropped_pending) == (0, [])


def test_two_pending_rows_never_become_one_posted_row(built_settings: DbSettings) -> None:
    pending = f"{PENDING_50}\n12/10/2026,CORNER CAFE,40.00,pending"
    summary, shown = _then(built_settings, pending, f"{BOOKS}\n{TIPPED}")
    assert (summary.rows_superseded, len(summary.dropped_pending), len(shown)) == (1, 1, 3)


@pytest.mark.parametrize(
    "after", [f"{BOOKS}\n12/28/2026,BOOKSHOP,7.00,posted", f"{BOOKS}\n{BOOKS}"]
)
def test_a_dropped_row_is_named_however_far_the_new_rows_are(
    built_settings: DbSettings, after: str
) -> None:
    last = "12/12/2026,BOOKSHOP,9.00,posted"  # so that the file covers the pending row's date
    first = f"{after}\n{last}"
    summary, shown = _then(built_settings, first, PENDING_50, first)
    assert summary.rows_added == 0 and "50.00" in shown
    assert len(summary.dropped_pending) == 1
    far, _ = _then(built_settings, f"{BOOKS}\n{last}\n12/29/2026,BOOKSHOP,3.00,posted")
    assert len(far.dropped_pending) == 1 and far.rows_added == 1


def test_a_posted_row_identical_to_its_pending_version_replaces_it(
    built_settings: DbSettings,
) -> None:
    profile = PROFILES["synthetic_visa"]
    header = ",".join(str(name) for name in profile.columns.values()).encode()
    _import(
        built_settings, header + b"\n12/10/2026,BOOKSHOP,19.99,pending\n", "synthetic_visa", "V"
    )
    summary = _import(
        built_settings, header + b"\n12/10/2026,BOOKSHOP,19.99,posted\n", "synthetic_visa", "V"
    )
    assert (summary.rows_added, summary.rows_superseded) == (1, 1)
    assert _count(built_settings, b"select count(*) from ask.transactions") == 1


# --- found by the review ---


def test_an_unquoted_comma_that_shifts_the_columns_is_refused() -> None:
    # Read as 6 columns, this row would otherwise import as -3.00 "SHOP" instead of +12.52.
    with pytest.raises(ImportFileError, match="line 1: 6 columns, expected 5"):
        parse_file(b"2026-12-18,SHOP, 3,,12.52,4500********0000\n", CARD)


def test_zero_in_the_unused_column_counts_as_empty() -> None:
    (row,), _ = parse_file(b"2026-12-18\tSHOP\t12.52\t0.00\tx\n", CARD)
    assert row.amount_cents == -1252


def test_an_amount_too_large_for_the_views_is_refused() -> None:
    with pytest.raises(ImportFileError, match="too large"):
        parse_cents("10000000000.00", line=1, allow_negative=False)
    assert parse_cents("9999999999.99", line=1, allow_negative=False) == 999999999999


def test_a_utf8_file_with_one_bad_byte_is_refused_not_misread() -> None:
    data = "2026-12-18\tCAFÉ\t1.00\t\tx\n".encode() + b"2026-12-19\tBAD \x92\t1.00\t\tx\n"
    with pytest.raises(ImportFileError, match="invalid byte"):
        parse_file(data, CARD)


def test_a_huge_field_is_a_clear_error_not_a_crash() -> None:
    data = b"2026-12-18\t" + b'"' + b"A" * 200_000 + b'"\t1.00\t\tx\n'
    with pytest.raises(ImportFileError, match="line"):
        parse_file(data, CARD)


def test_a_bill_payment_never_pairs_with_a_refund() -> None:
    rows = [
        _stored("bill", "chq", 10, -8500, "PHONE CO PAYMENT"),
        _stored("refund", "visa", 11, 8500, "ELECTRONICS STORE REFUND"),
    ]
    assert match_transfers(rows) == ([], [])


def test_a_payment_with_no_transfer_word_on_the_other_side_never_pairs() -> None:
    rows = [
        _stored("buy", "chq", 10, -5000, "HARDWARE STORE"),
        _stored("pay", "visa", 11, 5000, "PAYMENT THANK YOU"),
    ]
    assert match_transfers(rows) == ([], [])


def test_a_new_outflow_whose_match_was_paired_earlier_is_listed_not_paired() -> None:
    earlier = StoredRow(
        "in", "sav", date(2026, 12, 10), 20000, "posted", "TRANSFER IN", False, is_paired=True
    )
    new = _stored("out", "chq", 11, -20000, "TRANSFER OUT")
    pairs, ambiguous = match_transfers([earlier, new])
    assert pairs == []
    assert {row.id for row in ambiguous} == {"out", "in"}


def test_a_new_row_whose_match_was_paired_earlier_is_listed_not_paired() -> None:
    earlier = StoredRow(
        "out", "chq", date(2026, 12, 10), -20000, "posted", "TRANSFER", False, is_paired=True
    )
    new = _stored("visa", "visa", 11, 20000, "PAYMENT THANK YOU")
    pairs, ambiguous = match_transfers([earlier, new])
    assert pairs == []
    assert {row.id for row in ambiguous} == {"out", "visa"}


def test_one_account_takes_one_profile(built_settings: DbSettings) -> None:
    _import(built_settings, CARD_FILE, "card_debit_credit", "Visa ...0000")
    header = b"Trans Date,Merchant,Billed Amount,State\n"
    with pytest.raises(ImportFileError, match="was imported with profile card_debit_credit"):
        _import(
            built_settings,
            header + b"12/20/2026,SHOP,1.00,posted\n",
            "synthetic_visa",
            "Visa ...0000",
        )


def test_the_command_imports_a_file_and_prints_a_plain_summary(
    built_settings: DbSettings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("REDOUBT_DATABASE", built_settings.database)
    export = tmp_path / "card.csv"
    export.write_bytes(CARD_FILE)
    argv = ["import", str(export), "--account", "Visa ...0000", "--kind", "credit"]
    assert main([*argv, "--profile", "card_debit_credit"]) == 0
    out = capsys.readouterr().out
    assert "3 rows read; 3 added, 0 already imported" in out
    assert "Data origin: real" in out
    assert main([*argv, "--profile", "card_debit_credit"]) == 0
    assert "0 added, 3 already imported" in capsys.readouterr().out
