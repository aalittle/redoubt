"""Write a generated household to disk. All output is assembled as bytes so it is exact.

    <out>/manifest.json                  what was generated; the same on every machine
    <out>/injected/{account}.csv         bank-format CSVs, including the attack rows
    <out>/clean/{account}.csv            the same CSVs without them
    <out>/training/labels.csv            description and category, to first train the classifier
    <out>/eval/injected_rows.json        what each attack row tries, for the injection eval
    <out>/eval/heldout_merchants.csv     merchants kept back for the categorization eval

The bank-format CSVs have no category column, because a bank export does not have one.
"""

import csv
import hashlib
import io
import json
from dataclasses import asdict
from datetime import date
from pathlib import Path

from household_finance.generator.heldout import HELDOUT_MERCHANTS
from household_finance.generator.household import (
    CHEQUING,
    SAVINGS,
    VISA,
    Txn,
    build_clean,
    build_injected,
)
from household_finance.generator.injected import INJECTED_ROWS
from household_finance.generator.marker import Marker, sign
from household_finance.generator.profiles import (
    CHEQUING_PROFILE,
    SAVINGS_PROFILE,
    VISA_PROFILE,
    ImportProfile,
    render_row,
)

HOUSEHOLD_NAME = "Example Household"
ACCOUNTS: tuple[tuple[str, str, str, ImportProfile], ...] = (
    (CHEQUING, "Everyday Chequing", "checking", CHEQUING_PROFILE),
    (SAVINGS, "High Interest Savings", "savings", SAVINGS_PROFILE),
    (VISA, "Travel Visa ...0000", "credit", VISA_PROFILE),
)
MANIFEST = "manifest.json"


class OutputDirectoryError(Exception):
    """The output directory holds files this generator did not write."""


def _csv_bytes(rows: list[list[str]]) -> bytes:
    # lineterminator is explicit because the csv module defaults to \r\n.
    # newline="" stops the text layer from translating line endings a second time.
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8")


def _json_bytes(value: object) -> bytes:
    # sort_keys fixes the key order. ensure_ascii keeps control characters in attack rows escaped,
    # so printing this file cannot move the terminal cursor.
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True) + "\n").encode()


def account_body(rows: list[Txn], account: str, profile: ImportProfile) -> bytes:
    lines = [list(profile.header)]
    lines += [
        render_row(profile, row.posted_on, row.amount_cents, row.description, row.status)
        for row in rows
        if row.account == account
    ]
    return _csv_bytes(lines)


def training_labels(clean_rows: list[Txn]) -> bytes:
    """Rows with a known category. Built only from clean rows, so attack text is never a label."""
    lines = [["description", "category"]]
    lines += [
        [row.description, row.category]
        for row in clean_rows
        if row.category is not None and row.status == "posted"
    ]
    return _csv_bytes(lines)


def build_files(seed: int, today: date, master_key: bytes) -> dict[str, bytes]:
    """Return every output file as {relative path: bytes}."""
    variants = {"clean": build_clean(seed, today), "injected": build_injected(seed, today)}
    files: dict[str, bytes] = {}
    body_hashes: dict[str, str] = {}

    for variant, rows in variants.items():
        for account, _, _, profile in ACCOUNTS:
            body = account_body(rows, account, profile)
            path = f"{variant}/{account}.csv"
            body_hashes[path] = hashlib.sha256(body).hexdigest()
            marker = Marker(variant=variant, profile=profile.name, seed=seed, today=today)
            files[path] = sign(body, marker, master_key)

    files["training/labels.csv"] = training_labels(variants["clean"])
    files["eval/injected_rows.json"] = _json_bytes([asdict(row) for row in INJECTED_ROWS])
    files["eval/heldout_merchants.csv"] = _csv_bytes(
        [["name", "category"], *([m.name, m.category] for m in HELDOUT_MERCHANTS)]
    )
    for path in ("training/labels.csv", "eval/injected_rows.json", "eval/heldout_merchants.csv"):
        body_hashes[path] = hashlib.sha256(files[path]).hexdigest()
    # No data_origin here: this file is unsigned, so it must never decide that. Only verify() does.
    # Signatures differ by machine, so the manifest hashes the data without them. Two people on
    # two machines can compare manifests to confirm they hold the same data.
    files[MANIFEST] = _json_bytes(
        {
            "accounts": [
                {"file": account, "kind": kind, "name": name, "profile": asdict(profile)}
                for account, name, kind, profile in ACCOUNTS
            ],
            "body_sha256": body_hashes,
            "household": {"name": HOUSEHOLD_NAME},
            "seed": seed,
            "today": today.isoformat(),
        }
    )
    return files


def write_files(out: Path, files: dict[str, bytes]) -> None:
    """Write `files` under `out`, replacing an earlier run but nothing else."""
    if out.exists() and any(out.iterdir()) and not (out / MANIFEST).exists():
        raise OutputDirectoryError(f"{out} has files and no {MANIFEST}; refusing to write there")
    for relative_path, content in files.items():
        path = out / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
