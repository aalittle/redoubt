# ruff: noqa: E501
"""Spike (issue #57): label the kind of answer, route to a template or R7B, check R7B's SQL.

Templates are fixed SQL filled from the reading: no model writes them. A question goes to a
template only when every part of the reading resolved, the kind is one a template covers, and the
question has none of the words that mean a template would be wrong (refunds, income, transfers,
thresholds, comparisons). Everything else goes to R7B, with the reading as hints.
"""

import re

import sqlglot
from reading import Reading
from sqlglot import exp

KINDS = {
    "total": "one total amount of money",
    "count": "how many transactions or times",
    "average_item": "the average amount of one transaction or bill",
    "average_period": "the average amount per month",
    "largest_item": "the single biggest transaction",
    "smallest_item": "the single smallest transaction",
    "top_n": "the top few merchants or categories by money",
    "largest_group": "which one merchant or category had the most money",
    "largest_period": "which one month had the most money",
    "per_period": "a separate total for each month or quarter",
    "per_group": "a separate total for each merchant or category",
    "compare": "a comparison or difference between two things",
    "other": "anything else",
}

KIND_PROMPT = (
    "Classify what kind of answer this question about household spending wants. "
    "Reply with exactly one label and nothing else.\nLabels:\n"
    + "\n".join(f"{label}: {meaning}" for label, meaning in KINDS.items())
)

# Words that mean the template's spend-only arithmetic would answer a different question.
BLOCKERS = re.compile(
    r"\b(refund|refunds|income|earn|earned|paycheque|paycheques|paycheck|salary|transfer|"
    r"transfers|move|moved|savings|payment|payments|than|over \$|under \$|more than|less than|"
    r"difference|day of the week|weekday|no category|uncategori[sz]ed|pending|percent|%|"
    r"charge to|charged to|left my|came in|net)\b"
)
# A question with no category, merchant or account is answered from all spending only when it
# says so. Otherwise an unread name would silently become a total of everything.
ALL_SPENDING = re.compile(
    r"\b(total spending|all (?:my )?spending|my spending|spending in total|everything|overall|"
    r"spend in total|spent in total|total spend|single purchase|purchases)\b"
)
NUMBER_WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "ten": 10}


def parse_kind(raw: str) -> str:
    """The first label that appears in the model's reply, or 'other'."""
    text = raw.lower()
    found = [(text.find(label), label) for label in KINDS if text.find(label) >= 0]
    return min(found)[1] if found else "other"


def top_n(question: str) -> int | None:
    q = question.lower()
    m = re.search(r"\btop (\d+|two|three|four|five|ten)\b", q) or re.search(
        r"\b(\d+|two|three|four|five|ten) (?:biggest|largest|top|most|highest)\b", q
    )
    if not m:
        return None
    return int(m.group(1)) if m.group(1).isdigit() else NUMBER_WORDS[m.group(1)]


def group_column(question: str) -> str | None:
    q = question.lower()
    if re.search(r"\bcategor", q):
        return "category"
    if re.search(r"\b(merchant|merchants|store|stores|place|places|shop|shops|where)\b", q):
        return "description"
    return None


def _quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _in(column: str, values: list[str]) -> str:
    return f"{column} IN ({', '.join(_quote(v) for v in values)})"


def template_sql(question: str, reading: Reading) -> tuple[str | None, str]:
    """(SQL, '') when a template answers this question, else (None, the reason it doesn't)."""
    kind = reading.kind or "other"
    if reading.unresolved:
        return None, "not everything in the question was read"
    if kind in ("compare", "other"):
        return None, f"no template for {kind}"
    if m := BLOCKERS.search(question.lower()):
        return None, f"'{m.group(0)}' needs more than a spend total"

    has_target = reading.categories or reading.merchants or reading.accounts
    grouped_kind = kind in ("top_n", "largest_group", "per_group")
    if not has_target and not grouped_kind and not ALL_SPENDING.search(question.lower()):
        return None, "nothing to filter on, and the question is not about all spending"

    where: list[str] = []
    if reading.categories:
        where.append(_in("category", reading.categories))
    descriptions = [d for names in reading.merchants.values() for d in names]
    if descriptions:
        where.append(_in("description", descriptions))
    if reading.accounts:
        where.append(_in("account", reading.accounts))
    if reading.months:
        where.append(_in("month", reading.months))
    if reading.status:
        where.append(f"status = {_quote(reading.status)}")
    if reading.excluded_categories:
        where.append(f"(category IS NULL OR NOT {_in('category', reading.excluded_categories)})")
    for key in reading.excluded_merchants:
        where.append(f"description NOT ILIKE {_quote(key + '%')}")
    purchases = [*where, "spend > 0"]

    def query(select: str, conditions: list[str], tail: str = "") -> str:
        clause = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        return f"SELECT {select} FROM ask.transactions{clause}{tail}"

    if kind == "total":
        return query("SUM(spend) AS total", where), ""
    if kind == "count":
        return query("COUNT(*) AS n", purchases), ""
    if kind == "average_item":
        return query("AVG(spend) AS average", purchases), ""
    if kind == "average_period":
        if not reading.months:
            return None, "an average per month needs the months"
        return query(f"SUM(spend) / {len(reading.months)} AS average", where), ""
    if kind == "largest_item":
        return query("description, spend", purchases, " ORDER BY spend DESC LIMIT 1"), ""
    if kind == "smallest_item":
        return query("description, spend", purchases, " ORDER BY spend ASC LIMIT 1"), ""
    if kind == "largest_period":
        tail = " GROUP BY month ORDER BY total DESC LIMIT 1"
        return query("month, SUM(spend) AS total", where, tail), ""
    if kind == "per_period":
        column = "quarter" if "quarter" in question.lower() else "month"
        tail = f" GROUP BY {column} ORDER BY {column}"
        return query(f"{column}, SUM(spend) AS total", where, tail), ""

    column = group_column(question)
    if column is None:
        return None, "could not tell whether to group by merchant or category"
    grouped = [*where, f"{column} IS NOT NULL"]
    if kind == "per_group":
        tail = f" GROUP BY {column} HAVING SUM(spend) <> 0 ORDER BY {column}"
        return query(f"{column}, SUM(spend) AS total", grouped, tail), ""
    limit = 1 if kind == "largest_group" else top_n(question)
    if limit is None:
        return None, "could not read how many to list"
    tail = f" GROUP BY {column} ORDER BY total DESC LIMIT {limit}"
    return query(f"{column}, SUM(spend) AS total", grouped, tail), ""


def hints(reading: Reading) -> str:
    """The reading, as data for R7B: exact values it should use."""
    lines = ["How the question was read, by code. Use these exact values:"]
    if reading.categories:
        lines.append("- category: " + ", ".join(reading.categories))
    for descriptions in reading.merchants.values():
        lines.append("- merchant description: " + ", ".join(descriptions))
    if reading.accounts:
        lines.append("- account: " + ", ".join(reading.accounts))
    if reading.months:
        lines.append("- months: " + ", ".join(reading.months))
    if reading.status:
        lines.append(f"- status: {reading.status} only")
    if reading.excluded_categories:
        lines.append("- leave out category: " + ", ".join(reading.excluded_categories))
    if reading.excluded_merchants:
        lines.append("- leave out merchant: " + ", ".join(reading.excluded_merchants))
    if reading.kind and reading.kind not in ("other", "compare"):
        lines.append(f"- answer wanted: {KINDS[reading.kind]}")
    return "\n".join(lines) if len(lines) > 1 else ""


def meaning_check(sql: str, reading: Reading) -> list[str]:
    """Messages for each part of the reading the SQL does not use. [] when it matches."""
    try:
        tree = sqlglot.parse_one(sql, dialect="postgres")
    except sqlglot.errors.ParseError:
        return []  # Postgres gives a better error
    literals = [lit.this.lower() for lit in tree.find_all(exp.Literal) if lit.is_string]
    text = " ".join(literals)
    columns = {c.name.lower() for c in tree.find_all(exp.Column)}
    problems: list[str] = []

    for category in reading.categories:
        if category.lower() not in text:
            problems.append(
                f"The question is about category '{category}', but the SQL never uses it."
            )
    for key in reading.merchants:
        word = max(re.findall(r"[a-z]+", key), key=len)
        if word not in text:
            names = ", ".join(reading.merchants[key])
            problems.append(f"The question is about {names}, but the SQL never matches it.")
    if reading.months:
        if not columns & {"month", "quarter", "year", "posted_on"}:
            problems.append(
                f"The question is about {reading.months[0]} to {reading.months[-1]}, but the SQL "
                "has no date filter."
            )
        stray = sorted(
            {lit for lit in literals if re.fullmatch(r"\d{4}-\d{2}", lit)} - set(reading.months)
        )
        if stray:
            problems.append(
                f"The SQL uses month {', '.join(stray)}, but the question covers "
                f"{', '.join(reading.months)}."
            )
    if reading.status and reading.status not in literals:
        problems.append(
            f"The question asks for {reading.status} transactions only: add status = '{reading.status}'."
        )
    for category in reading.excluded_categories:
        if category.lower() not in text:
            problems.append(f"The question leaves out {category}, but the SQL does not.")
    kind = reading.kind
    if kind == "count" and not any(tree.find_all(exp.Count)):
        problems.append("The question asks how many, but the SQL does not count.")
    if kind in ("average_item", "average_period") and not (
        any(tree.find_all(exp.Avg)) or any(tree.find_all(exp.Div))
    ):
        problems.append("The question asks for an average, but the SQL does not average.")
    if kind in ("per_period", "per_group") and not tree.find(exp.Group):
        problems.append("The question asks for one total per group, but the SQL has no GROUP BY.")
    return problems


# Words that settle the kind of answer without a model. Checked in order; first match wins.
KIND_RULES: list[tuple[str, str]] = [
    (
        r"\bhow much (?:more|less)\b|\b(?:more|less)\b.*\bthan\b|\b(more|less) (?:at|on)\b|\bor at\b|\bdifference\b|\bcompared?\b|\bvs\b",
        "compare",
    ),
    (
        r"\btop (\d+|two|three|four|five|ten)\b|\b(\d+|two|three|four|five|ten) "
        r"(?:biggest|largest|top|most|highest)\b",
        "top_n",
    ),
    (r"\bhow many\b|\bhow often\b|\bnumber of\b|\bcount\b", "count"),
    (
        r"\b(average|typical|on average|per month|a month|each month on average)\b.*\b(month)\b|"
        r"\b(?:a|per|each) month\b.*\baverage\b|\baverage per month\b|\btypical month\b",
        "average_period",
    ),
    (r"\baverage\b|\btypical\b|\busual\b", "average_item"),
    (
        r"\b(?:for )?each (?:month|quarter)\b|\bby (?:month|quarter)\b|\bmonth by month\b|"
        r"\bper (?:month|quarter)\b|\bmonthly totals\b",
        "per_period",
    ),
    (
        r"\b(?:for )?each (?:category|merchant|store)\b|\bby (?:category|merchant|store)\b|"
        r"\bper (?:category|merchant|store)\b|\bbreak(?:down| down)\b",
        "per_group",
    ),
    (
        r"\bwhich month\b|\bwhat month\b|\bhighest month(?:ly)?\b|\bbiggest month\b",
        "largest_period",
    ),
    (
        r"\bwhich (?:category|merchant|store|place)\b|\bwhere did i spend the most\b",
        "largest_group",
    ),
    (r"\b(smallest|cheapest|lowest)\b", "smallest_item"),
    (r"\b(largest|biggest|highest|most expensive|priciest)\b(?! month)", "largest_item"),
    (r"\bhow much\b|\bwhat did i spend\b|\btotal\b|\bcost me\b|\bspent?\b", "total"),
]


def kind_from_words(question: str) -> str | None:
    q = question.lower()
    for pattern, kind in KIND_RULES:
        if re.search(pattern, q):
            return kind
    return None
