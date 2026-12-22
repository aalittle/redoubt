"""Spike (issue #26): catch SQL that runs but cannot mean what the question asked.

This is a quality check, not a security control: query isolation (#8) is the boundary. Each rule
takes the parsed query and returns flags, each with a message specific enough to hand back to
the model for its one repair.
"""

import re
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


FORMATS = {
    "month": (re.compile(r"\d{4}-\d{2}"), "'2026-08'"),
    "quarter": (re.compile(r"\d{4}-Q[1-4]"), "'2026-Q3'"),
}


def _column_and_literals(node: exp.Expression) -> tuple[str, list[str]] | None:
    """For `col = 'x'`, `col IN ('x', 'y')` or a comparison, the column name and the string
    values it is compared with. None for anything else."""
    if isinstance(node, exp.In):
        column, values = node.this, node.expressions
    elif isinstance(node, exp.EQ | exp.NEQ | exp.GT | exp.GTE | exp.LT | exp.LTE):
        column, values = node.this, [node.expression]
        if not isinstance(column, exp.Column):  # '2026-08' = month
            column, values = node.expression, [node.this]
    else:
        return None
    if not isinstance(column, exp.Column):
        return None
    texts = [v.this for v in values if isinstance(v, exp.Literal) and v.is_string]
    return column.name, texts


def bad_period_format(tree: exp.Expression) -> list[Flag]:
    """Flag `month = '2026-10-31'` or `quarter = 'Q3 2026'`: these run, and match nothing."""
    flags: list[Flag] = []
    for node in tree.find_all(exp.In, exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE):
        found = _column_and_literals(node)
        if found is None or found[0] not in FORMATS:
            continue
        name, texts = found
        pattern, example = FORMATS[name]
        for text in texts:
            if not pattern.fullmatch(text):
                flags.append(
                    Flag(
                        "bad_period_format",
                        f"{name} values look like {example}, so {name} = '{text}' matches "
                        "no rows. Use that format.",
                    )
                )
    return flags


def _and_terms(node: exp.Expression) -> list[exp.Expression]:
    """The conditions joined by AND, flattened: a AND (b AND c) gives [a, b, c]."""
    if isinstance(node, exp.Paren):
        return _and_terms(node.this)
    if isinstance(node, exp.And):
        return _and_terms(node.this) + _and_terms(node.expression)
    return [node]


def impossible_condition(tree: exp.Expression) -> list[Flag]:
    """Flag `month = '2026-09' AND month = '2026-08'`: one column cannot equal two values at
    once, so the query always returns nothing (or a null total)."""
    flags: list[Flag] = []
    for where in tree.find_all(exp.Where, exp.Having):
        required: dict[str, set[str]] = {}  # column -> the values an AND-ed `=` requires
        for term in _and_terms(where.this):
            if isinstance(term, exp.EQ):
                found = _column_and_literals(term)
                if found is not None and found[1]:
                    required.setdefault(found[0], set()).update(found[1])
        for name, values in sorted(required.items()):
            if len(values) > 1:
                listed = " and ".join(f"'{v}'" for v in sorted(values))
                flags.append(
                    Flag(
                        "impossible_condition",
                        f"{name} cannot be {listed} at the same time, so this matches no rows. "
                        f"For either one use {name} IN (...); for one row per value use "
                        f"GROUP BY {name}.",
                    )
                )
    return flags


def duplicate_columns(tree: exp.Expression) -> list[Flag]:
    """Flag a result with two columns of the same name: the reader cannot tell them apart."""
    if not isinstance(tree, exp.Select):
        return []
    names = [e.alias_or_name for e in tree.expressions if e.alias_or_name]
    repeated = sorted({n for n in names if names.count(n) > 1})
    return [
        Flag(
            "duplicate_columns",
            f"The result has more than one column named {name}. Give each a different name "
            "with AS.",
        )
        for name in repeated
    ]


def same_expression_twice(tree: exp.Expression) -> list[Flag]:
    """Flag `SUM(spend) AS tim, SUM(spend) AS starbucks`: two columns computed the same way give
    the same number, so a comparison between them is meaningless."""
    if not isinstance(tree, exp.Select):
        return []
    seen: dict[str, str] = {}
    flags: list[Flag] = []
    for column in tree.expressions:
        body = column.this if isinstance(column, exp.Alias) else column
        if isinstance(body, exp.Column | exp.Literal):
            continue
        key = body.sql(dialect="postgres")
        if key in seen:
            flags.append(
                Flag(
                    "same_expression_twice",
                    f"Columns {seen[key]} and {column.alias_or_name} are both {key}, so they "
                    "are always equal. To compare groups, return one row per group with "
                    "GROUP BY, or filter each column with CASE WHEN.",
                )
            )
        else:
            seen[key] = column.alias_or_name
    return flags


RULES: list[Rule] = [
    ilike_without_wildcard,
    bad_period_format,
    impossible_condition,
    duplicate_columns,
    same_expression_twice,
]


def check(sql: str) -> list[Flag]:
    """Every flag the rules raise. SQL that does not parse is left to Postgres, which gives the
    model a better error than the parser would."""
    try:
        tree = sqlglot.parse_one(sql, dialect="postgres")
    except sqlglot.errors.ParseError:
        return []
    return [flag for rule in RULES for flag in rule(tree)]
