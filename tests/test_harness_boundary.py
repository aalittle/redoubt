"""Import rules between the harness and domain packs.

1. The harness never imports a pack.
2. A pack never imports another pack.

See docs/architecture.md ("The import rule") and docs/adr/0005-agents-over-domain-packs.md.
"""

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
HARNESS_ROOT = REPO_ROOT / "src" / "redoubt"
PACKS_ROOT = REPO_ROOT / "examples"


def pack_names() -> set[str]:
    """Every directory under examples/ with an __init__.py is a pack."""
    return {p.parent.name for p in PACKS_ROOT.glob("*/__init__.py")}


def imported_top_level_names(source: str) -> set[str]:
    """Return the first part of every absolute module name imported in `source`."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


def offenders(root: Path, forbidden: set[str]) -> list[str]:
    return [
        f"{path.relative_to(REPO_ROOT)} imports {sorted(hits)}"
        for path in sorted(root.rglob("*.py"))
        if (hits := imported_top_level_names(path.read_text()) & forbidden)
    ]


def test_there_is_at_least_one_pack() -> None:
    assert pack_names(), f"no packs found under {PACKS_ROOT}"


def test_harness_does_not_import_any_pack() -> None:
    assert list(HARNESS_ROOT.rglob("*.py")), f"no Python files under {HARNESS_ROOT}"
    found = offenders(HARNESS_ROOT, pack_names() | {"examples"})
    assert not found, "harness imports a pack:\n" + "\n".join(found)


def test_packs_do_not_import_each_other() -> None:
    packs = pack_names()
    found = [
        line for pack in sorted(packs) for line in offenders(PACKS_ROOT / pack, packs - {pack})
    ]
    assert not found, "a pack imports another pack:\n" + "\n".join(found)


def test_checker_catches_forbidden_imports() -> None:
    # Guards against the tests above passing for the wrong reason (e.g. a parsing bug).
    assert "household_finance" in imported_top_level_names("from household_finance import x")
    assert "examples" in imported_top_level_names("import examples.household_finance")
    assert imported_top_level_names("from . import loop") == set()
