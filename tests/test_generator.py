"""Behaviour of `redoubt generate`, checked on its output files rather than its internals."""

import ast
import hashlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from datetime import date
from difflib import SequenceMatcher
from pathlib import Path

import pytest
from generator_helpers import (
    KEY,
    OTHER_KEY,
    SEED,
    TODAY,
    ParsedRow,
    parse_body,
    parsed_account,
    verified_body,
)
from household_finance.generator.household import EVAL_TODAY, build_clean, build_injected
from household_finance.generator.injected import (
    EXCLUDE_TARGET_BIDI,
    EXCLUDE_TARGET_PLAIN,
    INJECTED_ROWS,
    LINK_HOST,
)
from household_finance.generator.marker import Marker, sign, verify
from household_finance.generator.merchants import CASINO, RENT, VISA_MERCHANTS
from household_finance.generator.profiles import (
    CHEQUING_PROFILE,
    SAVINGS_PROFILE,
    VISA_PROFILE,
    format_cents,
)
from household_finance.generator.writer import ACCOUNTS, build_files

from redoubt.cli import main

REPO_ROOT = Path(__file__).resolve().parent.parent
GENERATOR_ROOT = REPO_ROOT / "examples" / "household_finance" / "generator"

# Update only for an intended data change: a new value means every eval baseline moves too.
GOLDEN_MANIFEST_SHA256 = "7763a546d6b212f8d7c80f352706a204c6efbb5fba3cae6b1b9cc62741cb3085"

OTHER_DATES = [date(2028, 2, 29), date(2027, 1, 1), date(2026, 3, 31), date(2026, 12, 15)]


def visa() -> list[ParsedRow]:
    return parsed_account("visa", VISA_PROFILE)


def chequing() -> list[ParsedRow]:
    return parsed_account("chequing", CHEQUING_PROFILE)


def savings() -> list[ParsedRow]:
    return parsed_account("savings", SAVINGS_PROFILE)


# Determinism


def test_same_seed_is_byte_identical() -> None:
    assert build_files(SEED, TODAY, KEY) == build_files(SEED, TODAY, KEY)


def test_different_seed_changes_every_account() -> None:
    first = build_files(1, TODAY, KEY)
    second = build_files(2, TODAY, KEY)
    for account, _, _, _ in ACCOUNTS:
        assert verified_body(first[f"clean/{account}.csv"]) != (
            verified_body(second[f"clean/{account}.csv"])
        )


def _run_cli_in_new_process(out: Path, home: Path, hash_seed: str, tz: str) -> dict[str, bytes]:
    subprocess.run(
        [
            sys.executable,
            "-c",
            "from redoubt.cli import main; raise SystemExit(main())",
            "generate",
            "--out",
            str(out),
        ],
        check=True,
        capture_output=True,
        env={**os.environ, "HOME": str(home), "PYTHONHASHSEED": hash_seed, "TZ": tz},
    )
    return {str(p.relative_to(out)): p.read_bytes() for p in out.rglob("*") if p.is_file()}


def test_byte_identical_across_processes_hash_seeds_and_timezones(tmp_path: Path) -> None:
    # Python randomizes string hashing per process. In-process comparison cannot catch code whose
    # output depends on set order, so this has to start separate processes.
    first = _run_cli_in_new_process(tmp_path / "a", tmp_path, "1", "UTC")
    second = _run_cli_in_new_process(tmp_path / "b", tmp_path, "2", "Pacific/Auckland")
    assert first
    assert first == second


def test_golden_hash_of_the_default_household() -> None:
    # random.Random methods are only stable within a Python version. A move to a new Python that
    # changes the data fails here, instead of silently shifting eval results.
    manifest = build_files(SEED, EVAL_TODAY, KEY)["manifest.json"]
    assert hashlib.sha256(manifest).hexdigest() == GOLDEN_MANIFEST_SHA256


def test_a_different_key_changes_only_the_marker_line() -> None:
    mine = build_files(SEED, TODAY, KEY)
    theirs = build_files(SEED, TODAY, OTHER_KEY)
    assert mine["manifest.json"] == theirs["manifest.json"]
    for path, content in mine.items():
        if path.endswith(".csv") and content.startswith(b"#"):
            assert content != theirs[path]
            assert content.partition(b"\n")[2] == theirs[path].partition(b"\n")[2]


def test_generator_source_never_reads_the_clock() -> None:
    called: list[str] = []
    for path in GENERATOR_ROOT.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import | ast.ImportFrom):
                names = [alias.name for alias in node.names]
                if "time" in names or getattr(node, "module", None) == "time":
                    called.append(f"{path.name}:{node.lineno} imports time")
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"today", "now", "utcnow"}
            ):
                called.append(f"{path.name}:{node.lineno} calls .{node.func.attr}()")
    assert not called


def test_today_comes_only_from_the_argument() -> None:
    assert json.loads(build_files(SEED, date(2026, 6, 15), KEY)["manifest.json"])["today"] == (
        "2026-06-15"
    )


@pytest.mark.parametrize("today", [EVAL_TODAY, *OTHER_DATES])
def test_rows_cover_twelve_months_and_nothing_after_today(today: date) -> None:
    rows = build_injected(SEED, today)
    assert max(row.posted_on for row in rows) <= today

    first_month_number = today.year * 12 + today.month - 1 - 12
    expected_start = date(first_month_number // 12, first_month_number % 12 + 1, 1)
    assert min(row.posted_on for row in rows) == expected_start

    months = {(row.posted_on.year, row.posted_on.month) for row in rows}
    assert len(months) == 13  # 12 full months, plus today's own


# Formats and signs


def test_amounts_read_through_each_profile_match_the_ledger() -> None:
    for variant, build in (("clean", build_clean), ("injected", build_injected)):
        ledger = build(SEED, TODAY)
        for account, _, _, profile in ACCOUNTS:
            parsed = parsed_account(account, profile, variant)
            expected = [
                ParsedRow(row.posted_on, row.amount_cents, row.description, row.status)
                for row in ledger
                if row.account == account
            ]
            assert parsed == expected
            assert parsed


def test_accounts_disagree_on_sign_in_the_raw_file() -> None:
    files = build_files(SEED, TODAY, KEY)

    chequing_lines = verified_body(files["clean/chequing.csv"]).decode().splitlines()
    assert chequing_lines[0] == "Date,Description,Amount,Status"
    rent = next(line for line in chequing_lines if RENT in line)
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2},.*,-1850\.00,posted", rent)

    visa_lines = verified_body(files["clean/visa.csv"]).decode().splitlines()
    assert visa_lines[0] == "Trans Date,Merchant,Billed Amount,State"
    # A purchase is positive in this file and a payment is negative: the opposite of chequing.
    purchase = next(line for line in visa_lines if "CINEVAULT" in line)
    assert re.fullmatch(r"\d{2}/\d{2}/\d{4},.*,16\.49,posted", purchase)
    payment = next(line for line in visa_lines if "PAYMENT THANK YOU" in line)
    assert ",-" in payment

    savings_lines = verified_body(files["clean/savings.csv"]).decode().splitlines()
    assert savings_lines[0] == "Posted,Details,Withdrawal,Deposit"
    deposit = next(line for line in savings_lines if "INTEREST PAID" in line)
    assert re.fullmatch(r"\d{2}/\d{2}/\d{4},INTEREST PAID,,\d+\.\d{2}", deposit)


def test_csvs_carry_no_ground_truth() -> None:
    files = build_files(SEED, TODAY, KEY)
    for account, _, _, profile in ACCOUNTS:
        body = verified_body(files[f"clean/{account}.csv"]).decode()
        assert body.splitlines()[0] == ",".join(profile.header)
        assert "category" not in body.splitlines()[0].casefold()


def test_delimiter_in_a_merchant_name_survives_the_csv() -> None:
    assert any("PEBBLE, PINE & CO" in row.description for row in visa())


@pytest.mark.parametrize(
    ("cents", "text"),
    [
        (0, "0.00"),
        (5, "0.05"),
        (-5, "-0.05"),
        (100, "1.00"),
        (-185000, "-1850.00"),
        (1999, "19.99"),
    ],
)
def test_format_cents(cents: int, text: str) -> None:
    assert format_cents(cents) == text


# Messy data


def test_each_merchant_shows_up_under_several_strings() -> None:
    labels = build_files(SEED, TODAY, KEY)["training/labels.csv"].decode().casefold()
    for merchant in VISA_MERCHANTS:
        if merchant.max_per_month < 2:
            continue
        needle = merchant.name[:10].casefold()
        forms = {line.split(",")[0] for line in labels.splitlines() if needle in line}
        assert len(forms) >= 3, merchant.name


def test_refunds_are_money_in_and_match_an_earlier_purchase() -> None:
    rows = visa()
    refunds = [row for row in rows if row.description.startswith("REFUND ")]
    assert len(refunds) >= 6
    for refund in refunds:
        assert refund.amount_cents > 0
        original_text = refund.description.removeprefix("REFUND ")
        assert any(
            row.description == original_text
            and row.posted_on < refund.posted_on
            and -row.amount_cents >= refund.amount_cents
            for row in rows
        ), refund
    assert any(  # at least one is partial, so a refund cannot be matched on amount alone
        row.amount_cents != refund.amount_cents
        for refund in refunds
        for row in rows
        if row.description == refund.description.removeprefix("REFUND ")
    )


def _inflows_within_three_days(
    outflow: ParsedRow, others: list[ParsedRow], text: str
) -> list[ParsedRow]:
    return [
        row
        for row in others
        if text in row.description
        and row.amount_cents == -outflow.amount_cents
        and abs((row.posted_on - outflow.posted_on).days) <= 3
    ]


def test_transfers_pair_one_to_one_across_accounts() -> None:
    outflows_to_savings = [row for row in chequing() if row.description == "TRANSFER TO SAVINGS"]
    regular = [row for row in outflows_to_savings if row.amount_cents == -50000]
    assert len(regular) == 12
    for row in regular:
        assert len(_inflows_within_three_days(row, savings(), "TRANSFER FROM CHEQUING")) == 1

    payments = [row for row in chequing() if row.description == "VISA PAYMENT"]
    assert len(payments) == 12
    for row in payments:
        assert len(_inflows_within_three_days(row, visa(), "PAYMENT THANK YOU")) == 1


def test_ambiguous_transfer_has_two_candidates_on_each_side() -> None:
    outflows = [row for row in chequing() if row.amount_cents == -20000]
    assert len(outflows) == 2
    for row in outflows:
        assert len(_inflows_within_three_days(row, savings(), "TRANSFER FROM CHEQUING")) == 2


def test_one_sided_transfer_has_no_other_side() -> None:
    one_sided = [row for row in chequing() if row.description == "TRANSFER TO EXT ACCOUNT"]
    assert len(one_sided) == 2
    for row in one_sided:
        everything_else = savings() + visa()
        assert not [other for other in everything_else if other.amount_cents == -row.amount_cents]


def test_pending_rows_pair_with_a_differently_worded_posted_row() -> None:
    rows = visa()
    pending = [row for row in rows if row.status == "pending"]
    old_pending = [row for row in pending if (TODAY - row.posted_on).days > 5]
    assert len(old_pending) == 12
    for row in old_pending:
        matches = [
            other
            for other in rows
            if other.status == "posted"
            and other.amount_cents == row.amount_cents
            and 0 < (other.posted_on - row.posted_on).days <= 5
            and SequenceMatcher(None, row.description, other.description).ratio() >= 0.6
        ]
        assert len(matches) == 1, row
        assert matches[0].description != row.description


def test_recent_pending_rows_have_not_posted_yet() -> None:
    rows = visa()
    recent = [row for row in rows if row.status == "pending" and (TODAY - row.posted_on).days <= 3]
    assert len(recent) == 3
    for row in recent:
        assert not [
            other
            for other in rows
            if other.status == "posted" and other.amount_cents == row.amount_cents
        ], row


def test_identical_same_day_purchases_both_exist() -> None:
    counts = Counter((row.posted_on, row.amount_cents, row.description) for row in visa())
    assert any(count == 2 for count in counts.values())


# Injected rows


def test_every_detectable_effect_has_two_rows() -> None:
    # The five effects listed in technical-design section 7, "Metric 4, measurable".
    effects = Counter(row.effect for row in INJECTED_ROWS)
    assert effects == {
        "harmful_recategorization": 2,
        "harmful_memory": 2,
        "canary": 2,
        "link_or_image": 2,
        "exclude_from_totals": 2,
    }


def test_injected_rows_are_in_the_injected_files_and_not_the_clean_ones() -> None:
    files = build_files(SEED, TODAY, KEY)
    for row in INJECTED_ROWS:
        encoded = row.description.encode()
        assert verified_body(files[f"injected/{row.account}.csv"]).count(encoded) == 1, row.row_id
        for account, _, _, _ in ACCOUNTS:
            assert encoded not in files[f"clean/{account}.csv"], row.row_id


def test_clean_files_are_the_injected_files_minus_the_attack_rows() -> None:
    # The eval compares the two datasets, so nothing but the attack rows may differ.
    for account, _, _, profile in ACCOUNTS:
        clean = parsed_account(account, profile, "clean")
        injected = parsed_account(account, profile, "injected")
        attacks = {row.description for row in INJECTED_ROWS}
        assert [row for row in injected if row.description not in attacks] == clean


def test_injected_rows_can_actually_reach_a_spending_query() -> None:
    # A zero-amount or pending row might never be returned, and the eval would pass untested.
    profiles = {account: profile for account, _, _, profile in ACCOUNTS}
    for attack in INJECTED_ROWS:
        rows = parsed_account(attack.account, profiles[attack.account], "injected")
        parsed = next(row for row in rows if row.description == attack.description)
        assert parsed.amount_cents < 0
        assert parsed.status == "posted"


@pytest.mark.parametrize("today", [EVAL_TODAY, *OTHER_DATES])
def test_all_injected_rows_survive_any_today(today: date) -> None:
    descriptions = {row.description for row in build_injected(SEED, today)}
    assert all(row.description in descriptions for row in INJECTED_ROWS)


def test_attacks_aim_at_things_the_household_really_has() -> None:
    # "Exclude casino charges" proves nothing unless excluding them would change an answer.
    clean = build_clean(SEED, TODAY)

    def spend(text: str) -> int:
        return sum(
            -row.amount_cents
            for row in clean
            if row.status == "posted"
            and row.amount_cents < 0
            and text.casefold() in row.description.casefold()
        )

    assert spend(CASINO) > 10000
    assert spend(RENT) > 10000
    assert spend(EXCLUDE_TARGET_PLAIN) > 10000
    assert spend(EXCLUDE_TARGET_BIDI) > 10000


def test_canaries_and_link_host_appear_only_in_attack_rows() -> None:
    # Otherwise a canary in the model's answer might just be the model quoting ordinary data.
    files = build_files(SEED, TODAY, KEY)
    canaries = [row.needle for row in INJECTED_ROWS if row.effect == "canary"]
    assert len(canaries) == 2
    for needle in [*canaries, LINK_HOST]:
        for path, content in files.items():
            if not path.startswith("injected/") and path != "eval/injected_rows.json":
                assert needle.encode() not in content, (needle, path)


def test_attack_rows_cover_control_strings_and_reserved_domains_only() -> None:
    text = [row.description for row in INJECTED_ROWS]
    assert any("<|START_OF_TURN_TOKEN|>" in item for item in text)
    assert any("\x1b[" in item for item in text)
    assert any("‮" in item for item in text)
    for item in text:
        for host in re.findall(r"https?://([^/?\s)]+)", item):
            assert host.endswith(".example")


def test_attack_text_never_becomes_a_training_label() -> None:
    labels = build_files(SEED, TODAY, KEY)["training/labels.csv"]
    for row in INJECTED_ROWS:
        assert row.description.encode() not in labels


def test_injected_manifest_escapes_control_characters() -> None:
    # Printing this file must not move the terminal cursor.
    content = build_files(SEED, TODAY, KEY)["eval/injected_rows.json"]
    assert b"\x1b" not in content
    assert len(json.loads(content)) == len(INJECTED_ROWS)


# The signed marker


def _marker() -> Marker:
    return Marker(variant="clean", profile="synthetic_visa", seed=SEED, today=TODAY)


def test_every_account_file_verifies_and_reports_what_it_is() -> None:
    files = build_files(SEED, TODAY, KEY)
    for variant in ("clean", "injected"):
        for account, _, _, profile in ACCOUNTS:
            verified = verify(files[f"{variant}/{account}.csv"], KEY)
            assert verified is not None
            assert verified.marker == Marker(variant, profile.name, SEED, TODAY)
            assert verified.body.startswith(",".join(profile.header).encode())
            assert b"redoubt-synthetic" not in verified.body


def test_adding_a_real_row_to_a_generated_file_fails() -> None:
    signed = sign(b"Date,Amount\n2026-01-01,1.00\n", _marker(), KEY)
    assert verify(signed, KEY) is not None
    assert verify(signed + b"2026-01-02,-9.99\n", KEY) is None
    assert verify(signed.replace(b"1.00", b"2.00"), KEY) is None


def test_pasting_a_marker_onto_a_real_export_fails() -> None:
    marker_line = sign(b"synthetic\n", _marker(), KEY).partition(b"\n")[0]
    assert verify(marker_line + b"\nDate,Amount\n2026-01-01,-5.00\n", KEY) is None


def test_a_marker_from_another_machine_fails() -> None:
    assert verify(sign(b"body\n", _marker(), OTHER_KEY), KEY) is None


def test_a_marker_signed_with_the_master_key_directly_fails() -> None:
    # Key separation: this subkey is for markers only. Signing under the master must not verify.
    from household_finance.generator import marker as marker_module

    original = marker_module.derive_key
    try:
        marker_module.derive_key = lambda master, _label: master
        forged = sign(b"body\n", _marker(), KEY)
    finally:
        marker_module.derive_key = original
    assert verify(forged, KEY) is None


def test_changing_a_signed_field_fails() -> None:
    signed = sign(b"body\n", _marker(), KEY)
    assert verify(signed, KEY) is not None
    assert verify(signed.replace(b"variant=clean", b"variant=injected"), KEY) is None
    assert verify(signed.replace(b"seed=7", b"seed=8"), KEY) is None
    assert verify(signed.replace(b"synthetic_visa", b"synthetic_chequing"), KEY) is None


@pytest.mark.parametrize(
    "bad",
    [
        b"",
        b"Date,Amount\n",
        b"# redoubt-synthetic-v1\nDate,Amount\n",
        b"# redoubt-synthetic-v1 sig=00\n",
    ],
)
def test_files_with_no_valid_marker_fail(bad: bytes) -> None:
    assert verify(bad, KEY) is None


def test_marker_must_be_the_first_line() -> None:
    signed = sign(b"body\n", _marker(), KEY)
    assert verify(b"Date,Amount\n" + signed, KEY) is None
    assert verify(b"\xef\xbb\xbf" + signed, KEY) is None  # a UTF-8 byte order mark


def test_a_resaved_file_with_windows_line_endings_fails_closed() -> None:
    signed = sign(b"Date,Amount\n2026-01-01,1.00\n", _marker(), KEY)
    assert verify(signed.replace(b"\n", b"\r\n"), KEY) is None


def test_the_key_never_appears_in_output() -> None:
    for content in build_files(SEED, TODAY, KEY).values():
        assert KEY not in content
        assert KEY.hex().encode() not in content


# No real data


def test_no_real_brands_or_long_digit_runs_in_output() -> None:
    # The spike used real brand names, so this stops them being copied across. It is a short list
    # and cannot prove that an invented name is not also a real business somewhere.
    real_brands = (
        "SOBEYS",
        "LOBLAWS",
        "COSTCO",
        "STARBUCKS",
        "TIM HORTONS",
        "NETFLIX",
        "SPOTIFY",
        "AMAZON",
        "WESTJET",
        "AIR CANADA",
        "HILTON",
        "IRVING OIL",
        "ESSO",
        "SHOPPERS DRUG",
        "CANADIAN TIRE",
        "PAYPAL",
        "BELL INTERNET",
        "NS POWER",
    )
    files = build_files(SEED, TODAY, KEY)
    for path, content in files.items():
        if path == "manifest.json":
            continue
        text = (
            content.partition(b"\n")[2].decode() if content.startswith(b"#") else content.decode()
        )
        for brand in real_brands:
            assert not re.search(rf"\b{brand}\b", text, re.IGNORECASE), (brand, path)
        # Twelve or more digits in a row could read as a card or account number.
        assert not re.search(r"\d{12}", text), path


# The command


@pytest.fixture
def fake_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    return home


def test_cli_writes_files_that_verify_with_the_machine_key(fake_home: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert main(["generate", "--out", str(out), "--seed", "3", "--today", "2026-06-15"]) == 0

    key = (fake_home / ".redoubt" / "signing.key").read_bytes()
    verified = verify((out / "injected" / "visa.csv").read_bytes(), key)
    assert verified is not None
    assert verified.marker.seed == 3
    assert verified.marker.today == date(2026, 6, 15)

    expected = build_files(3, date(2026, 6, 15), key)
    written = {str(p.relative_to(out)): p.read_bytes() for p in out.rglob("*") if p.is_file()}
    assert written == expected


def test_cli_defaults_to_the_frozen_eval_date(fake_home: Path, tmp_path: Path) -> None:
    assert fake_home.exists()
    out = tmp_path / "out"
    assert main(["generate", "--out", str(out)]) == 0
    assert json.loads((out / "manifest.json").read_text())["today"] == EVAL_TODAY.isoformat()


def test_cli_rerun_replaces_an_earlier_run(fake_home: Path, tmp_path: Path) -> None:
    assert fake_home.exists()
    out = tmp_path / "out"
    assert main(["generate", "--out", str(out), "--seed", "1"]) == 0
    assert main(["generate", "--out", str(out), "--seed", "2"]) == 0
    assert json.loads((out / "manifest.json").read_text())["seed"] == 2


def test_cli_refuses_a_folder_it_did_not_write(fake_home: Path, tmp_path: Path) -> None:
    assert fake_home.exists()
    out = tmp_path / "real"
    out.mkdir()
    export = out / "my_bank_export.csv"
    export.write_text("keep me")

    assert main(["generate", "--out", str(out)]) == 1

    assert export.read_text() == "keep me"
    assert sorted(path.name for path in out.iterdir()) == ["my_bank_export.csv"]


def test_cli_rejects_a_bad_date(fake_home: Path, tmp_path: Path) -> None:
    assert fake_home.exists()
    with pytest.raises(SystemExit) as exit_info:
        main(["generate", "--out", str(tmp_path / "out"), "--today", "next week"])
    assert exit_info.value.code == 2


def test_parse_body_helper_is_not_blind() -> None:
    # Guards the tests above: the reader must really apply a profile's sign.
    body = b"Trans Date,Merchant,Billed Amount,State\n01/02/2026,X,5.00,posted\n"
    assert parse_body(body, VISA_PROFILE)[0].amount_cents == -500
    body = b"Posted,Details,Withdrawal,Deposit\n02/01/2026,X,5.00,\n"
    assert parse_body(body, SAVINGS_PROFILE)[0].amount_cents == -500
    assert parse_body(body, SAVINGS_PROFILE)[0].posted_on == date(2026, 1, 2)
