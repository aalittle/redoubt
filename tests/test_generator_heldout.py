"""The held-out merchants must stay unseen, or the categorization metric becomes circular.

ADR 0006 and prd-questions #11. The rules and classifier do not exist yet, so the source scan below
is what will catch a held-out name being added to them later.
"""

import ast
import csv
import io
import re
from datetime import date
from pathlib import Path

import pytest
from generator_helpers import KEY, SEED, TODAY
from household_finance.generator.heldout import HELDOUT_MERCHANTS
from household_finance.generator.merchants import TRAVEL_MERCHANTS, VISA_MERCHANTS
from household_finance.generator.writer import build_files

REPO_ROOT = Path(__file__).resolve().parent.parent
HELDOUT_SOURCE = REPO_ROOT / "examples" / "household_finance" / "generator" / "heldout.py"
EVAL_FILE = "eval/heldout_merchants.csv"
SCAN_SUFFIXES = {".py", ".md", ".sql", ".json", ".csv", ".txt", ".toml", ".yaml", ".yml"}


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.casefold()))


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.casefold())


def _heldout_words() -> set[str]:
    return {word for merchant in HELDOUT_MERCHANTS for word in _words(merchant.name)}


def leaks(text: str) -> list[str]:
    """Return every held-out name or word found in `text`, however it was written.

    Banks squash names together (MOSSGROVEGREEN*123), so a word of 5 or more letters also counts
    when it sits inside a longer run of letters. Shorter words must match exactly, or GAS would
    match inside a word like VEGAS.
    """
    found: list[str] = []
    words = _words(text)
    squashed = _squash(text)
    for merchant in HELDOUT_MERCHANTS:
        if _squash(merchant.name)[:12] in squashed:
            found.append(merchant.name)
    for word in sorted(_heldout_words()):
        if word in words or (len(word) >= 5 and word in squashed):
            found.append(word)
    return found


@pytest.mark.parametrize("seed", [SEED, 1, 2, 3])
@pytest.mark.parametrize("today", [TODAY, date(2028, 2, 29)])
def test_no_heldout_merchant_appears_in_training_or_household_data(seed: int, today: date) -> None:
    for path, content in build_files(seed, today, KEY).items():
        if path in (EVAL_FILE, "manifest.json"):
            continue
        assert not leaks(content.decode()), path


def test_the_check_catches_a_leak_written_any_way_a_bank_would() -> None:
    # Guards against the test above passing for the wrong reason, such as a broken matcher.
    assert leaks("MOSSGROVE GREENGROCER,Groceries")
    assert leaks("mossgrove greengrocer #412")
    assert leaks("POS PURCHASE Mossgrove Greengrocer PORT ELLIS NS")
    assert leaks("MOSSGROVEGREEN*482913")
    assert leaks("KESTREL STATION")  # one distinctive word is enough
    assert not leaks("BRIGHT BASKET #412")


def test_heldout_and_training_merchants_share_no_word() -> None:
    training = {
        word for merchant in (*VISA_MERCHANTS, *TRAVEL_MERCHANTS) for word in _words(merchant.name)
    }
    assert not training & _heldout_words()


def test_no_source_file_names_a_heldout_merchant() -> None:
    # This covers rules, prompts, taxonomies and seed data as they get added. Each merchant's first
    # word is distinctive, and a rule would usually use it alone (`contains "MOSSGROVE"`).
    offenders: list[str] = []
    for root in ("src", "examples", "spikes"):
        for path in (REPO_ROOT / root).rglob("*"):
            if not path.is_file() or path.suffix not in SCAN_SUFFIXES or path == HELDOUT_SOURCE:
                continue
            squashed = _squash(path.read_text(errors="replace"))
            for merchant in HELDOUT_MERCHANTS:
                if _squash(merchant.name.split()[0]) in squashed:
                    offenders.append(f"{path.relative_to(REPO_ROOT)}: {merchant.name}")
    assert not offenders


def test_only_the_writer_refers_to_the_heldout_list() -> None:
    # Text search, not imports: it also catches importlib, a re-export through the writer, and
    # code reading the written CSV. The eval is the only other one that may.
    allowed = {
        HELDOUT_SOURCE,
        HELDOUT_SOURCE.with_name("writer.py"),
        HELDOUT_SOURCE.parents[1] / "evals" / "suites.py",
    }
    found = [
        str(path.relative_to(REPO_ROOT))
        for root in ("src", "examples")
        for path in (REPO_ROOT / root).rglob("*.py")
        if path not in allowed and re.search(r"heldout", path.read_text(), re.IGNORECASE)
    ]
    assert not found


def test_only_the_writer_imports_the_heldout_module() -> None:
    importers: list[str] = []
    for root in ("src", "examples"):
        for path in (REPO_ROOT / root).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text())):
                modules: list[str] = []
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    modules = [node.module or "", *(alias.name for alias in node.names)]
                if any(module.split(".")[-1] == "heldout" for module in modules):
                    importers.append(path.name)
    assert importers == ["writer.py"]


def test_heldout_file_lists_every_merchant_and_only_known_categories() -> None:
    rows = list(csv.DictReader(io.StringIO(build_files(SEED, TODAY, KEY)[EVAL_FILE].decode())))
    assert [(row["name"], row["category"]) for row in rows] == [
        (merchant.name, merchant.category) for merchant in HELDOUT_MERCHANTS
    ]

    labels = csv.DictReader(
        io.StringIO(build_files(SEED, TODAY, KEY)["training/labels.csv"].decode())
    )
    trained = {row["category"] for row in labels}
    assert {merchant.category for merchant in HELDOUT_MERCHANTS} <= trained
    assert len(HELDOUT_MERCHANTS) >= 20
