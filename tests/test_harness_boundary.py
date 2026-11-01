"""The harness must never import the example. See docs/architecture.md, "The import rule"."""

import ast
from pathlib import Path

HARNESS_ROOT = Path(__file__).resolve().parent.parent / "src" / "redoubt"
FORBIDDEN = {"examples", "household_finance"}


def imported_top_level_names(source: str) -> set[str]:
    """Return the first part of every module name imported in `source`."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


def test_harness_does_not_import_the_example() -> None:
    files = sorted(HARNESS_ROOT.rglob("*.py"))
    assert files, f"no Python files found under {HARNESS_ROOT}"
    offenders = [
        f"{path.relative_to(HARNESS_ROOT)} imports {sorted(hits)}"
        for path in files
        if (hits := imported_top_level_names(path.read_text()) & FORBIDDEN)
    ]
    assert not offenders, "harness imports the example:\n" + "\n".join(offenders)


def test_checker_catches_a_forbidden_import() -> None:
    # Guards against the test above passing for the wrong reason (e.g. a parsing bug).
    assert "household_finance" in imported_top_level_names("from household_finance import x")
    assert "examples" in imported_top_level_names("import examples.household_finance")
    assert imported_top_level_names("from . import loop") == set()
