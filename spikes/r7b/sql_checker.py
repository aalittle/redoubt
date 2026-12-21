"""Spike (issue #26): catch SQL that runs but cannot mean what the question asked.

This is a quality check, not a security control: query isolation (#8) is the boundary. Each rule
takes the parsed query and returns flags, each with a message specific enough to hand back to
the model for its one repair.
"""

from collections.abc import Callable
from dataclasses import dataclass

import sqlglot
from sqlglot import exp


@dataclass(frozen=True)
class Flag:
    rule: str
    message: str  # shown to the model, so it says what is wrong and how to fix it


Rule = Callable[[exp.Expression], list[Flag]]

# Text columns that hold raw bank text. Exact matches on these almost never work.
MERCHANT_COLUMNS = frozenset({"description"})


def ilike_without_wildcard(tree: exp.Expression) -> list[Flag]:
    """Flag `description ILIKE 'starbucks'`: with no %, ILIKE is an exact match, and raw bank
    text like 'STARBUCKS #7781' never matches. Leave other columns alone: `category ILIKE 'Gas'`
    is correct.

    Exercise for Andrew. Hints:
    - `tree.find_all(exp.ILike)` yields every ILIKE node in the query.
    - `node.this` is the left side and `node.expression` the right side.
    - The left side is an `exp.Column` when it is a plain column; its `.name` is the column name.
    - The right side is an `exp.Literal` when it is a quoted string; `.this` is the text.
    """
    flags: list[Flag] = []
    for node in tree.find_all(exp.ILike):
        column, pattern = node.this, node.expression
        if not (isinstance(column, exp.Column) and column.name in MERCHANT_COLUMNS):
            continue
        if isinstance(pattern, exp.Literal) and pattern.is_string and "%" not in pattern.this:
            flags.append(
                Flag(
                    "ilike_without_wildcard",
                    f"{column.name} ILIKE '{pattern.this}' only matches that exact text, but "
                    f"merchants are raw bank text like 'STARBUCKS #7781'. "
                    f"Use {column.name} ILIKE '%{pattern.this}%'.",
                )
            )
    return flags


RULES: list[Rule] = [ilike_without_wildcard]


def check(sql: str) -> list[Flag]:
    """Every flag the rules raise. SQL that does not parse is left to Postgres, which gives the
    model a better error than the parser would."""
    try:
        tree = sqlglot.parse_one(sql, dialect="postgres")
    except sqlglot.errors.ParseError:
        return []
    return [flag for rule in RULES for flag in rule(tree)]
