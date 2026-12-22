"""Spike (issue #57): read a question in code before any model writes SQL.

The reading names what the question is about (merchants, categories, accounts), which months,
which qualifiers (posted only, a category left out), and anything it could not read. Nothing here
guesses: a period or name it cannot read goes into `unresolved`, and the question is then not
answered from a template.

Built to the harness/pack split (rule 1 in CLAUDE.md): the reader knows dates and English, and
the pack supplies its vocabulary (names from the database, plus synonyms). In this spike both live
in spikes/; only the split is being tried out.
"""

import re
from dataclasses import dataclass, field
from datetime import date

MONTHS = {
    name: number
    for number, names in enumerate(
        [
            ("january", "jan"),
            ("february", "feb"),
            ("march", "mar"),
            ("april", "apr"),
            ("may",),
            ("june", "jun"),
            ("july", "jul"),
            ("august", "aug"),
            ("september", "sept", "sep"),
            ("october", "oct"),
            ("november", "nov"),
            ("december", "dec"),
        ],
        start=1,
    )
    for name in names
}
MONTH_WORD = r"(?:" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")"
NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "twelve": 12}
ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4}
# Words that name a time period this reader does not handle. Seeing one means "not sure".
UNREAD_PERIODS = re.compile(
    r"\b(since|recently|lately|week|weekend|holidays?|christmas|spring|fall|autumn|winter|"
    r"yesterday|today|tonight|past few|couple of months)\b"
)


@dataclass(frozen=True)
class Vocabulary:
    """What a pack tells the reader: exact names from its data, and synonyms."""

    descriptions: tuple[str, ...]  # raw merchant text, e.g. 'STARBUCKS #7781'
    categories: tuple[str, ...]
    accounts: tuple[str, ...]
    category_words: dict[str, tuple[str, ...]]  # category -> words people use for it
    merchant_words: dict[str, tuple[str, ...]]  # merchant key -> extra names ('timmies')
    stopwords: frozenset[str]  # words never used alone to find a merchant


@dataclass
class Reading:
    merchants: dict[str, list[str]] = field(default_factory=dict)  # key -> raw descriptions
    categories: list[str] = field(default_factory=list)
    accounts: list[str] = field(default_factory=list)
    months: list[str] | None = None  # 'YYYY-MM'; None means no period was asked for
    period_text: str = ""
    status: str | None = None  # 'posted', 'pending', or None for both
    excluded_categories: list[str] = field(default_factory=list)
    excluded_merchants: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    kind: str | None = None  # set by the kind-of-answer step

    def describe(self) -> str:
        """One line a person can check: what the system thinks was asked."""
        parts = [self.kind or "?"]
        parts += self.categories
        parts += [", ".join(sorted({d for d in names})) for names in self.merchants.values()]
        parts += self.accounts
        if self.months:
            months = self.months
            parts.append(months[0] if len(months) == 1 else f"{months[0]} to {months[-1]}")
        else:
            parts.append("all dates")
        if self.status:
            parts.append(f"{self.status} only")
        if self.excluded_categories or self.excluded_merchants:
            parts.append("not " + ", ".join(self.excluded_categories + self.excluded_merchants))
        if self.unresolved:
            parts.append("not sure: " + "; ".join(self.unresolved))
        return " · ".join(parts)


def merchant_key(description: str) -> str:
    """'STARBUCKS #7781' -> 'starbucks', 'SOBEYS #412 REFUND' -> 'sobeys'."""
    text = re.sub(r"\s+REFUND$", "", description)
    text = re.sub(r"\s+\S*\d\S*$", "", text)
    return text.lower()


def _months_between(start: tuple[int, int], end: tuple[int, int]) -> list[str]:
    (y, m), out = start, []
    while (y, m) <= end:
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _back(today: date, months: int) -> tuple[int, int]:
    """The month `months` before today's month."""
    index = today.year * 12 + (today.month - 1) - months
    return index // 12, index % 12 + 1


def _year_of(month: int, text: str, today: date) -> int:
    """A month named without a year is the most recent one, today's month included."""
    found = re.search(r"\b(20\d\d)\b", text)
    if found:
        return int(found.group(1))
    if "last year" in text:
        return today.year - 1
    return today.year if month <= today.month else today.year - 1


def read_period(question: str, today: date) -> tuple[list[str] | None, str, str | None]:
    """(months, the words that named them, a reason it could not read a period)."""
    q = question.lower()
    last_full = _back(today, 1)
    year_match = re.search(r"\b(20\d\d)\b", q)

    def year_months(year: int) -> list[str]:
        end = last_full if year == today.year else (year, 12)
        return _months_between((year, 1), end)

    if m := re.search(r"\b(?:q([1-4])|(first|second|third|fourth) quarter)\b", q):
        quarter = int(m.group(1)) if m.group(1) else ORDINALS[m.group(2)]
        year = int(year_match.group(1)) if year_match else today.year
        start = (quarter - 1) * 3 + 1
        return _months_between((year, start), (year, start + 2)), m.group(0), None
    if m := re.search(r"\b(first|second) half\b", q):
        year = int(year_match.group(1)) if year_match else today.year
        start = 1 if m.group(1) == "first" else 7
        return _months_between((year, start), (year, start + 5)), m.group(0), None
    if listed := re.search(rf"({MONTH_WORD}),\s*({MONTH_WORD}),?\s*and\s*({MONTH_WORD})", q):
        names = [MONTHS[listed.group(i)] for i in (1, 2, 3)]
        year = _year_of(names[-1], q, today)
        return [f"{year:04d}-{n:02d}" for n in names], listed.group(0), None
    if m := re.search(
        rf"\b(from |between )?({MONTH_WORD})\s*(to|through|thru|until|and|-)\s*({MONTH_WORD})\b", q
    ):
        first, last = MONTHS[m.group(2)], MONTHS[m.group(4)]
        year = _year_of(max(first, last), q, today)
        if m.group(3) == "and" and not m.group(1):  # 'August and September': just those two
            return [f"{year:04d}-{first:02d}", f"{year:04d}-{last:02d}"], m.group(0), None
        return _months_between((year, first), (year, last)), m.group(0), None
    if m := re.search(rf"\b(?:up )?(?:through|thru|until) ({MONTH_WORD})\b", q):
        last = MONTHS[m.group(1)]
        year = _year_of(last, q, today)
        return _months_between((year, 1), (year, last)), m.group(0), None
    if m := re.search(
        r"\b(?:last|past|previous) (\d+|one|two|three|four|five|six|twelve) months\b", q
    ):
        n = int(m.group(1)) if m.group(1).isdigit() else NUMBERS[m.group(1)]
        return _months_between(_back(today, n), last_full), m.group(0), None
    if m := re.search(r"\b(?:the )?(?:past|last) (?:12 months|twelve months|year)\b", q):
        if "last year" in m.group(0) and "the last year" not in q and "past year" not in q:
            pass  # 'last year' is the previous calendar year, handled below
        else:
            return _months_between(_back(today, 12), last_full), m.group(0), None
    if m := re.search(r"\b(?:last|previous|this past) month\b", q):
        return _months_between(last_full, last_full), m.group(0), None
    if m := re.search(r"\bthis month\b", q):
        return [f"{today.year:04d}-{today.month:02d}"], m.group(0), None
    if m := re.search(r"\b(?:the |this )?summer\b", q):
        return _months_between((today.year, 6), (today.year, 8)), m.group(0), None
    mentions = [
        (MONTHS[w], y)
        for w, y in re.findall(rf"\b({MONTH_WORD})(?:\s+(20\d\d))?\b", q)
        if w != "may" or y or re.search(r"\bin may\b", q)
    ]
    if len({month for month, _ in mentions}) > 1:  # 'September ... and August': just those
        found = sorted(
            {
                f"{int(y) if y else _year_of(month, q, today):04d}-{month:02d}"
                for month, y in mentions
            }
        )
        return found, "", None
    if m := re.search(rf"\b(?:this past |last |in )?({MONTH_WORD})(?:\s+(20\d\d))?\b", q):
        # 'may' is also a verb: only read it as a month next to 'in' or a year.
        word = m.group(1)
        if word != "may" or m.group(2) or re.search(r"\bin may\b", q):
            month = MONTHS[word]
            year = int(m.group(2)) if m.group(2) else _year_of(month, q, today)
            return [f"{year:04d}-{month:02d}"], m.group(0), None
    if m := re.search(r"\blast year\b", q):
        return year_months(today.year - 1), m.group(0), None
    if m := re.search(r"\b(?:so far )?this year\b|\byear to date\b|\bso far\b", q):
        return year_months(today.year), m.group(0), None
    if year_match:
        return year_months(int(year_match.group(1))), year_match.group(0), None
    if m := UNREAD_PERIODS.search(q):
        return None, "", f"period '{m.group(0)}'"
    return None, "", None


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def _has(phrase: str, q: str) -> bool:
    return re.search(rf"(?<![a-z]){re.escape(phrase)}(?![a-z])", q) is not None


EXCLUDE = re.compile(
    r"(?:not counting|leaving out|leave out|leaving aside|excluding|except(?: for)?|"
    r"other than|apart from|aside from|outside of|without|ignoring|minus)\s+([a-z' ]+?)"
    r"(?=[,.?;]|$| and | or | in | for | this| last| during)"
)
EXCLUDE_AFTER = re.compile(r"\b([a-z]+) (?:aside|excluded|not included)\b")


def read_names(question: str, vocab: Vocabulary) -> Reading:
    q = question.lower()
    reading = Reading()

    # Text after "not counting", "leaving out" etc. names things to leave out.
    excluded_text = " ".join(m.group(1) for m in EXCLUDE.finditer(q))
    excluded_text += " " + " ".join(m.group(1) for m in EXCLUDE_AFTER.finditer(q))

    for account in vocab.accounts:
        if _has(account.lower(), q):
            reading.accounts.append(account)
            q = q.replace(account.lower(), " ")

    for category in vocab.categories:
        words = (category.lower(), *vocab.category_words.get(category, ()))
        for word in words:
            if _has(word, excluded_text):
                reading.excluded_categories.append(category)
                break
            if _has(word, q):
                reading.categories.append(category)
                break

    keys: dict[str, list[str]] = {}
    for description in vocab.descriptions:
        keys.setdefault(merchant_key(description), []).append(description)
    for key, descriptions in sorted(keys.items()):
        names = [key, *vocab.merchant_words.get(key, ())]
        main = next(
            (w for w in _words(key) if w not in vocab.stopwords and len(w) >= 4 and w.isalpha()),
            None,
        )
        if main:
            names.append(main)
        for name in names:
            if _has(name, excluded_text):
                reading.excluded_merchants.append(key.upper())
                break
            if _has(name, q):
                reading.merchants[key] = sorted(descriptions)
                break
    return reading


def read_status(question: str) -> str | None:
    q = question.lower()
    if re.search(r"\bstill pending\b|\bonly pending\b|\bpending only\b|\bare pending\b", q):
        return "pending"
    if re.search(
        r"\b(posted only|only posted|only (?:the )?(?:posted|cleared)|cleared only|not pending|"
        r"excluding pending|leave out pending|leaving out (?:anything )?pending|"
        r"ignore pending|ignoring pending|without (?:the )?pending|already posted|have posted|"
        r"has posted|that posted)\b",
        q,
    ):
        return "posted"
    return None


def read_question(question: str, vocab: Vocabulary, today: date) -> Reading:
    reading = read_names(question, vocab)
    months, period_text, unread = read_period(question, today)
    reading.months, reading.period_text = months, period_text
    if unread:
        reading.unresolved.append(unread)
    reading.status = read_status(question)
    return reading
