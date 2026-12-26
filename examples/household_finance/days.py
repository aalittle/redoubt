"""Words for days that are not whole months: "last week", "since October 15", "the past 10 days".

Weeks run from Monday to Sunday. A day named without its year is the most recent one. What can't be
read for certain is not guessed: see `read_period`, which then says so.
"""

import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta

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
NUMBERS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "ten": 10,
    "twelve": 12,
}


@dataclass(frozen=True)
class Days:
    """From one day to another, both counted."""

    first: date
    last: date

    def __str__(self) -> str:
        return f"{self.first.isoformat()}..{self.last.isoformat()}"


WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_DAY = r"(\d{1,2})(?:st|nd|rd|th)?(?![\d,.]*\d)(?!\s*(?:%|dollars|bucks|months?|weeks?|days?)\b)"
_YEAR = r"(?:,?\s+(20\d\d))?"
_TO = r"\s*(?:to|through|thru|until|till|and|-|\u2013)\s*(?:the\s+)?"
ISO = re.compile(
    r"\b(20\d\d-\d\d-\d\d)(?:\s*(?:to|through|until|and|\.\.)\s*(20\d\d-\d\d-\d\d))?\b"
)
# "October 3 to October 17", "Oct 3 - 17", "October 5"
MONTH_DAY = re.compile(rf"\b({MONTH_WORD})\.?\s+(?:the\s+)?{_DAY}{_YEAR}")
MONTH_DAYS = re.compile(
    rf"\b({MONTH_WORD})\.?\s+(?:the\s+)?{_DAY}{_YEAR}{_TO}(?:({MONTH_WORD})\.?\s+)?{_DAY}{_YEAR}"
)
# "the 3rd to the 17th of October", "the 5th of October"
DAYS_OF = re.compile(rf"\b(?:the\s+)?{_DAY}{_TO}{_DAY}\s+(?:of\s+)?({MONTH_WORD}){_YEAR}\b")
DAY_OF = re.compile(
    rf"\b(?:the\s+)?(\d{{1,2}})(?:(?:st|nd|rd|th)\s+(?:of\s+)?|\s+of\s+)({MONTH_WORD}){_YEAR}\b"
)
PAST = re.compile(
    r"\b(?:last|past|previous) (\d{1,3}|two|three|four|five|six|ten|twelve) (days|weeks)\b"
)
WEEK_OF = re.compile(
    rf"\b(first|last) (?:(\d{{1,2}}|two|three|four|five|six|ten) )?(weeks?|days) (?:of|in)"
    rf" ({MONTH_WORD}){_YEAR}\b"
)
SINCE = re.compile(r"\bsince\s+(?:the\s+(?:start|beginning)\s+of\s+)?")
OPEN = re.compile(r"\b(?:before|after|until|till|up to|by|as of|starting)\s+(?:the\s+)?$")
# A second period, or more about the first: only one is read, so the question is declined.
ANOTHER = re.compile(
    rf"\b(?:{MONTH_WORD.replace('|may|', '|')}|in may|yesterday|today|tonight|weeks?|weekends?"
    rf"|days?|months?|quarters?|years?|20\d\d|until|till|{'|'.join(WEEKDAYS)})\b"
    r"|(?:,|\band|\bor)\s+(?:the\s+)?\d{1,2}(?:st|nd|rd|th)?\b(?!\s*\w)"
)
FROM = re.compile(r"\bfrom\s+(?:the\s+)?$")
HALF_OF = re.compile(rf"\b(first|second) half of ({MONTH_WORD}){_YEAR}\b")
NO_MONTH = re.compile(  # "the 5th", "the first of the weeks", "on Fridays", "at Easter"
    rf"\bthe \d{{1,2}}(?:st|nd|rd|th)\b|\b(?:weeks?|weekends?|days)\b"
    rf"|\b(?:{'|'.join(WEEKDAYS)})s?\b"
    r"|\b(?:halloween|thanksgiving|easter|boxing day|valentine's|new year's)\b"
)


class NoSuchDay(ValueError):
    pass


def _day(year: str | None, month: int, day: str, today: date) -> date:
    try:
        found = date(int(year) if year else today.year, month, int(day))
        return found if year or found <= today else found.replace(year=found.year - 1)
    except ValueError:  # February 30
        raise NoSuchDay from None


def _span(first: date, last: date) -> Days:
    if first > last:
        raise NoSuchDay
    return Days(first, last)


def read_days(q: str, today: date) -> tuple[Days, str] | None:
    """The days a question names, and the words for them. None if it names none. NoSuchDay, which
    says the words, if it names some that can't be."""
    start = SINCE.search(q)
    if start is not None:
        return _since(q, start, today)
    found = _named(q, today)
    if found is None:
        if m := NO_MONTH.search(q):  # "the 5th", or "the first two weeks of October"
            raise NoSuchDay(m.group(0))
        return None
    days, words = found
    # "October 3 and October 17" is two days. "Between" them is all of them.
    if re.search(r"\d.*\band\b", words) and not re.search(
        r"\bbetween\s+(?:the\s+)?$", q[: q.index(words)]
    ):
        raise NoSuchDay(words)
    if m := ANOTHER.search(q.replace(words, " ", 1)):
        raise NoSuchDay(f"{words} ... {m.group(0).strip(' ,')}")
    # "After October 5" is not October 5, and nothing here knows where it ends.
    before = q[: q.index(words)]
    open_ended = FROM.search(before) and days.first == days.last and re.search(r"\d", words)
    if OPEN.search(before) or open_ended:
        raise NoSuchDay(words)
    return days, words


def _since(q: str, start: re.Match[str], today: date) -> tuple[Days, str]:
    days, words = _start(q, start, today)
    if m := ANOTHER.search(q.replace(words, " ", 1)):
        raise NoSuchDay(f"{words} ... {m.group(0).strip(' ,')}")
    return days, words


def _start(q: str, start: re.Match[str], today: date) -> tuple[Days, str]:
    after = q[start.end() :]
    if m := re.match(rf"(?:last\s+)?({'|'.join(WEEKDAYS)})\b", after):
        back = (today.weekday() - WEEKDAYS.index(m.group(1))) % 7 or 7
        return Days(today - timedelta(days=back), today), start.group(0) + m.group(0)
    if (named := _named(after, today)) and after.startswith(named[1]):
        last = today if named[0].first == named[0].last else named[0].last  # "until" is in it
        return _span(named[0].first, last), start.group(0) + named[1]
    if m := re.match(rf"({MONTH_WORD}){_YEAR}\b", after):
        month = MONTHS[m.group(1)]
        return _span(_day(m.group(2), month, "1", today), today), start.group(0) + m.group(0)
    if m := re.match(r"(20\d\d)\b", after):
        return _span(date(int(m.group(1)), 1, 1), today), start.group(0) + m.group(0)
    raise NoSuchDay(q[start.start() :].strip(" ?.!"))


def _named(q: str, today: date) -> tuple[Days, str] | None:
    try:
        return _read(q, today)
    except NoSuchDay:
        raise NoSuchDay(q.strip(" ?.!")) from None


def _read(q: str, today: date) -> tuple[Days, str] | None:
    monday = today - timedelta(days=today.weekday())
    if m := ISO.search(q):
        try:
            first = date.fromisoformat(m.group(1))
            last = date.fromisoformat(m.group(2)) if m.group(2) else first
        except ValueError:
            raise NoSuchDay from None
        return _span(first, last), m.group(0)
    if m := MONTH_DAYS.search(q):
        name, day, year, other, day_2, year_2 = m.groups()
        last = _day(year_2 or year, MONTHS[other or name], day_2, today)
        first = _day(year or str(last.year), MONTHS[name], day, today)
        if first > last and not year:  # "December 20 to January 5"
            first = first.replace(year=first.year - 1)
        return _span(first, last), m.group(0)
    if m := DAYS_OF.search(q):
        day, day_2, name, year = m.groups()
        last = _day(year, MONTHS[name], day_2, today)
        return _span(_day(str(last.year), MONTHS[name], day, today), last), m.group(0)
    if m := HALF_OF.search(q):
        half, name, year = m.groups()
        first = _day(year, MONTHS[name], "1", today)
        length = monthrange(first.year, first.month)[1]
        middle = first.replace(day=15)
        if half == "first":
            return Days(first, middle), m.group(0)
        return Days(middle + timedelta(days=1), first.replace(day=length)), m.group(0)
    if m := WEEK_OF.search(q):
        which, some, unit, name, year = m.groups()
        count = int(some) if (some or "").isdigit() else NUMBERS.get(some or "one", 1)
        count *= 7 if unit.startswith("week") else 1
        first = _day(year, MONTHS[name], "1", today)
        length = monthrange(first.year, first.month)[1]
        if not 0 < count <= length:
            raise NoSuchDay
        start = 0 if which == "first" else length - count
        return Days(
            first + timedelta(days=start), first + timedelta(days=start + count - 1)
        ), m.group(0)
    if m := (MONTH_DAY.search(q) or DAY_OF.search(q)):
        name, day, year = m.groups() if m.re is MONTH_DAY else (m[2], m[1], m[3])
        found = _day(year, MONTHS[name], day, today)
        if week := re.search(r"\bweek of (?:the )?$", q[: m.start()]):
            found -= timedelta(days=found.weekday())
            return Days(found, found + timedelta(days=6)), week.group(0) + m.group(0)
        return Days(found, found), m.group(0)
    if m := PAST.search(q):
        count = int(m.group(1)) if m.group(1).isdigit() else NUMBERS[m.group(1)]
        count *= 7 if m.group(2) == "weeks" else 1
        if not count:
            raise NoSuchDay
        return Days(today - timedelta(days=count - 1), today), m.group(0)
    if m := re.search(r"\b(?:last|previous|this past) week\b", q):
        return Days(monday - timedelta(days=7), monday - timedelta(days=1)), m.group(0)
    if m := re.search(r"\bthis week\b", q):
        return Days(monday, today), m.group(0)
    if m := re.search(r"\b(?:last|this past) weekend\b", q):
        return Days(monday - timedelta(days=2), monday - timedelta(days=1)), m.group(0)
    if m := re.search(r"\byesterday\b", q):
        return Days(today - timedelta(days=1), today - timedelta(days=1)), m.group(0)
    if m := re.search(r"\b(?:today|tonight)\b", q):
        return Days(today, today), m.group(0)
    return None


def parse_days(value: str) -> Days | None:
    """A correction: `2026-10-03..2026-10-17`, one day, or `none`. ValueError if it is neither."""
    text = value.strip().lower()
    if text in ("", "none"):
        return None
    first, _, last = text.partition("..")
    start = date.fromisoformat(first.strip())
    days = Days(start, date.fromisoformat(last.strip()) if last else start)
    if days.first > days.last:
        raise ValueError("it ends before it starts")
    return days
