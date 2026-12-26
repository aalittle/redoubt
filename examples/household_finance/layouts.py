"""Which part of a bank's file is the date, the store and the amount: found, asked and read back.

A bank Redoubt has never seen writes its columns in its own order. Code works out what the file
can show: where the headings are, which dates fit, which columns hold amounts. A person says the
rest, and then sees one or two of their own rows read back as sentences before anything is saved
(ADR 0050). No model is involved.

Two things are never filled in for them, because a wrong answer still reads as a good file: which
way the money goes, and the order of a date such as 03/04/2026.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

from household_finance.importer import (
    CsvProfile,
    ImportFileError,
    ParsedRow,
    Table,
    is_amount,
    normalize,
    parse_file,
    read_date,
    read_table,
)
from redoubt.surface import FileQuestion, FormField

CHOOSE = "Choose one"
ONE, TWO = "One column holds both", "Two columns, one for each"
OUT, IN = "Money I spent or sent", "Money I received"
LOOKED_AT = 200  # rows looked at to fill in a likely answer; every row is still checked

_NUMERIC = [
    form.replace("/", mark)
    for mark in "/-. "
    for form in ("%Y/%m/%d", "%m/%d/%Y", "%d/%m/%Y", "%m/%d/%y", "%d/%m/%y", "%y/%m/%d")
]
_NAMED = [
    *("%d %b %Y", "%d-%b-%Y", "%d/%b/%Y", "%d %b %y", "%d-%b-%y"),
    *("%b %d, %Y", "%b %d %Y", "%b-%d-%Y", "%b %d, %y"),
]
_OTHER = ["%Y%m%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"]
DATE_FORMATS = (*_NUMERIC, *_NAMED, *_OTHER)
_FIRST = {"d": "Day first", "m": "Month first", "b": "Month first", "y": "Year first"}


@dataclass(frozen=True)
class Asked:
    """The question to show, and the layout once it is answered and reads every row."""

    question: FileQuestion
    layout: CsvProfile | None


def date_formats(texts: set[str]) -> list[str]:
    """Every way of writing a date that fits all of `texts`."""
    fitting = list(DATE_FORMATS)
    for text in texts:
        fitting = [form for form in fitting if read_date(text, form) is not None]
        if not fitting:
            break
    return fitting


def _is_date(text: str) -> bool:
    return bool(date_formats({text}))


def ask_layout(data: bytes, answers: Mapping[str, str], *, changed: bool = False) -> Asked:
    """What is still to be said about this file, given the answers so far.

    Raises ImportFileError when no question would help: nothing in it looks like a purchase."""
    table = read_table(data, _is_date)
    width = max(len(record) for _, record in table.rows)
    if table.header is not None:
        width = max(width, len(table.header))
    columns = [[_cell(record, i) for _, record in table.rows] for i in range(width)]
    likely = _likely(columns)

    def chosen(name: str) -> int | None:
        """The column picked for `name`: the number its label starts with, or the likely one."""
        if name not in answers:
            return likely.get(name)
        number = answers[name].partition(".")[0]
        return int(number) - 1 if number in {str(i + 1) for i in range(width)} else None

    shape = answers.get("shape", likely_shape(columns))
    amounts = ("amount",) if shape == ONE else ("debit", "credit") if shape == TWO else ()
    picked = {name: chosen(name) for name in ("date", "description", *amounts)}
    sample = _sample(table, picked.get("amount"))
    labels = [_label(table, i, _cell(sample, i)) for i in range(width)]

    def part(name: str, label: str, help: str = "") -> FormField:
        at = picked[name]
        default = CHOOSE if at is None else labels[at]
        return FormField(name, label, help, (CHOOSE, *labels), default)

    fields = [
        part("date", "Which part is the date?"),
        part("description", "Which part is the store?"),
        _choice("shape", "How does this file show money in and money out?", (ONE, TWO), shape),
    ]
    if shape == ONE:
        fields.append(part("amount", "Which part is the amount?", "Not the balance."))
        if picked["amount"] is not None:
            fields.append(
                _choice(
                    "direction",
                    f"What is {_cell(sample, picked['amount'])} on this row?",
                    (OUT, IN),
                    answers.get("direction", CHOOSE),
                    "Banks disagree on what a minus means, so Redoubt doesn't guess.",
                )
            )
    elif shape == TWO:
        fields.append(part("debit", "Which part is money you spent or sent?"))
        fields.append(part("credit", "Which part is money you received?"))

    form, problem = None, None
    if picked["date"] is not None:
        form, order, problem = _date_form(table, picked["date"], answers.get("order", CHOOSE))
        if order is not None:
            fields.insert(1, order)

    used = [at for at in picked.values() if at is not None]
    if len(set(used)) < len(used):
        problem = "One part can't be two things. Choose a different part for each."
    direction = answers.get("direction") if shape == ONE else OUT
    layout, reads = None, list[str]()
    if (
        problem is None
        and amounts
        and form is not None
        and len(used) == len(picked)
        and direction in (OUT, IN)
    ):
        named = {name: at for name, at in picked.items() if at is not None}
        layout = _layout(table, columns, named, width, form, sample, direction)
        try:
            rows, _ = parse_file(data, layout)
            reads = _read_back(rows)
        except ImportFileError as error:
            layout, problem = None, f"This doesn't fit every row. {_capital(str(error))}."
    skipped = table.skipped
    question = FileQuestion(
        title="This file isn't laid out like this account's last one"
        if changed
        else "Redoubt hasn't seen a file like this one",
        intro="Here is one row of it. Say what each part is, once. The next file from this"
        " account asks nothing.",
        row=tuple(
            (_heading(table, i) or f"Part {i + 1}", _short(_cell(sample, i)) or "(empty)")
            for i in range(width)
        ),
        fields=fields,
        reads=reads,
        note=f"Left out, because no purchase is on it: {skipped} line above the first one."
        if skipped == 1
        else f"Left out, because no purchase is on them: {skipped} lines above the first one."
        if skipped
        else "",
        problem=problem or "",
    )
    return Asked(question, layout)


def fits(data: bytes, layout: CsvProfile) -> bool:
    """Is this file laid out as the account's last one was? If not, the person is asked again.

    A file that can't be read at all counts as fitting, so that importing it says why."""
    if layout.synthetic:
        return True
    try:
        table = read_table(data, lambda text: read_date(text, layout.date_format) is not None)
    except ImportFileError:
        try:  # its dates may only be written another way
            read_table(data, _is_date)
        except ImportFileError:
            return True
        return False
    if not layout.has_header:
        return table.header is None and table.width == layout.column_count
    if table.header is None:
        return False
    names = [name.strip().lower() for name in table.header]
    if any(isinstance(at, int) for at in layout.columns.values()):
        return len(names) == layout.column_count
    return all(names.count(str(at).lower()) == 1 for at in layout.columns.values())


def likely_shape(columns: Sequence[Sequence[str]]) -> str:
    """Two columns, if some pair has exactly one of them filled in on every row."""
    money = _money(columns)
    for i in money:
        for j in money:
            pairs = zip(columns[i][:LOOKED_AT], columns[j][:LOOKED_AT], strict=True)
            if i < j and all(_filled(a) != _filled(b) for a, b in pairs):
                return TWO
    return ONE if money else CHOOSE


def _likely(columns: Sequence[Sequence[str]]) -> dict[str, int]:
    """Parts there is only one candidate for. The first of two dates is when it happened."""
    money = _money(columns)
    dates = [
        i
        for i, cells in enumerate(columns)
        if all(cells[:LOOKED_AT]) and date_formats(set(cells[:LOOKED_AT]))
    ]
    words = [
        i
        for i, cells in enumerate(columns)
        if i not in dates
        and i not in money
        and not _says_status(cells)
        and all(any(ch.isalpha() for ch in cell) for cell in cells[:LOOKED_AT])
        and len({cell for cell in cells[:LOOKED_AT]}) > 1  # not a card's name on every row
    ]
    likely: dict[str, int] = {}
    if dates:
        likely["date"] = dates[0]
    if len(words) == 1:
        likely["description"] = words[0]
    if len(money) == 1:
        likely["amount"] = money[0]
    return likely


def _money(columns: Sequence[Sequence[str]]) -> list[int]:
    """Columns that hold only amounts, at least one of them written with cents."""
    found: list[int] = []
    for i, cells in enumerate(columns):
        some = [cell for cell in cells[:LOOKED_AT] if cell]
        if some and all(is_amount(cell) for cell in some) and any("." in cell for cell in some):
            found.append(i)
    return found


def _says_status(cells: Sequence[str]) -> bool:
    """A bank that marks what hasn't settled yet does it in a column of only these words."""
    return {cell.lower() for cell in cells} <= {"posted", "pending"}


def _filled(cell: str) -> bool:
    return any(ch in "123456789" for ch in cell)  # 0.00 is how some banks leave one empty


def _date_form(
    table: Table, at: int, answer: str
) -> tuple[str | None, FormField | None, str | None]:
    """(the way dates are written, the question if more than one fits, what is wrong)."""
    cells = {_cell(record, at): number for number, record in reversed(table.rows)}
    fitting = date_formats(set(cells))
    if not fitting:
        best = max(
            DATE_FORMATS, key=lambda form: sum(read_date(c, form) is not None for c in cells)
        )
        number, bad = min((n, c) for c, n in cells.items() if read_date(c, best) is None)
        return None, None, f"Line {number}: {_short(bad)!r} is not a date Redoubt can read."
    if len(fitting) == 1:
        return fitting[0], None, None

    def read(text: str) -> set[date | None]:
        return {read_date(text, form) for form in fitting}

    example = max(cells, key=lambda text: (len(read(text)), -cells[text]))
    options = {
        f"{_FIRST[form[1].lower()]}: {_day(day)}": form
        for form in fitting
        if (day := read_date(example, form)) is not None
    }
    field = _choice(
        "order",
        f"Which day is {example}?",
        tuple(options),
        answer,
        "Every date in this file could be read more than one way.",
    )
    return options.get(answer), field, None


def _layout(
    table: Table,
    columns: Sequence[Sequence[str]],
    picked: Mapping[str, int],
    width: int,
    form: str,
    sample: Sequence[str],
    direction: str,
) -> CsvProfile:
    named = dict(picked)
    for i, cells in enumerate(columns):
        if i not in picked.values() and _says_status(cells):
            named["status"] = i
            break
    sign = 1
    if "amount" in picked:
        negative = _cell(sample, picked["amount"]).lstrip("$ ").startswith(("-", "(", "\u2212"))
        negative = negative or _cell(sample, picked["amount"]).endswith("-")
        sign = 1 if negative == (direction == OUT) else -1
    where: dict[str, str | int] = dict(named)
    if table.header is not None:
        names = [name.strip().lower() for name in table.header]
        at = {key: names[i] if i < len(names) else "" for key, i in named.items()}
        if all(name and names.count(name) == 1 and name.isprintable() for name in at.values()):
            where = dict(at)  # by name, so a bank that adds a column breaks nothing
    return CsvProfile(
        name="",  # the import names it after the account
        columns=where,
        sign=sign,
        date_format=form,
        has_header=table.header is not None,
        column_count=table.width if table.header is None else len(table.header),
        taught=True,
    )


def _read_back(rows: Sequence[ParsedRow]) -> list[str]:
    """The first purchase, and the first money in, in words. One of each shows a wrong sign."""
    out = next((row for row in rows if row.amount_cents < 0), None)
    came = next((row for row in rows if row.amount_cents > 0), None)
    return [
        f"On {_day(row.posted_on)} you spent {_dollars(row)} at {row.norm_description}."
        if row.amount_cents < 0
        else f"On {_day(row.posted_on)} you received {_dollars(row)} from {row.norm_description}."
        for row in (out, came)
        if row is not None
    ]


def _dollars(row: ParsedRow) -> str:
    cents = abs(row.amount_cents)
    return f"${cents // 100:,}.{cents % 100:02}"


def _day(day: date) -> str:
    return f"{day:%B} {day.day}, {day.year}"


def _sample(table: Table, amount: int | None) -> list[str]:
    """The first row, or the first one whose amount isn't zero, since zero has no direction."""
    rows = [record for _, record in table.rows]
    if amount is None:
        return rows[0]
    return next((row for row in rows if _filled(_cell(row, amount))), rows[0])


def _choice(
    name: str, label: str, options: tuple[str, ...], answer: str, help: str = ""
) -> FormField:
    default = answer if answer in options else CHOOSE
    return FormField(name, label, help, (CHOOSE, *options), default)


def _cell(record: Sequence[str], at: int) -> str:
    return record[at].strip() if at < len(record) else ""


def _short(text: str) -> str:
    text = normalize(text)
    return text if len(text) <= 60 else text[:59] + "…"


def _heading(table: Table, at: int) -> str:
    return "" if table.header is None else _short(_cell(table.header, at))


def _label(table: Table, at: int, value: str) -> str:
    """'2. Merchant: CORNER BAKERY'. The number makes each one different and is what is read."""
    heading = _heading(table, at)
    return f"{at + 1}. {heading + ': ' if heading else ''}{_short(value) or '(empty)'}"


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]
