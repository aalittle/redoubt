"""A typed question, as the sentence of lists that says the same.

Code reads it, with the same reader as for a question in Ask. No model runs. The person sees the
sentence it came to, and can change any word. Three rules keep it from answering something else:

1. A word that is not understood is never dropped. The question is declined, and names the word.
2. What the sentence has no list for (an account, an amount, a person, a count) is declined.
3. Advice is declined. The nearest figure comes with it, said to be that and not an answer.

See ADR 0055.
"""

import re
from dataclasses import replace

from household_finance.explain import category_question
from household_finance.home import UNEVEN
from household_finance.letter import store_question
from household_finance.reading import (
    CATEGORY_WORDS,
    INCOME_WORDS,
    MERCHANT_WORDS,
    NOT_A_NAME,
    SHAPES,
    FinanceReading,
    plain,
    read_period,
    read_question,
    word_forms,
)
from household_finance.sentence import (
    ALL,
    BEFORE,
    BIGGEST,
    BUT_UNEVEN,
    CAME_IN,
    CATEGORIES,
    DIFFERED,
    NOTHING,
    REGULAR,
    SPENT,
    STORES,
    THIS_YEAR,
    USUAL,
    Asked,
    SentenceScreen,
)
from redoubt.reading import ReadingUnavailable
from redoubt.surface import Heard

NO_ADVICE = "I add up what happened and don't give advice, so I can't say."
NOT_YET = "I only know what has happened, so I can't say what comes next."
NO_WHO = "The sentence has no word for who paid, or who it was for."
NO_COUNT = (
    "I can add up, and list what took the most. The sentence has no word for a count or for the"
    " average of one purchase."
)
NO_TWO = "The sentence has no word for a difference, a percentage or what was left over."
NO_COMPARE = "I can only compare one month with the month before it, or with a usual month."

ADVICE = re.compile(
    r"\b(?:can(?:'t)? (?:i|we) (?:really )?(?:afford|spend|buy)|afford|should(?:n't)?|too much"
    r"|too many|enough|worth it|overspend(?:ing)?|cut back|good idea|recommend|advice|better off)\b"
)
AHEAD = re.compile(
    r"\b(?:next (?:month|year|week|quarter)|tomorrow|will (?:i|we|my|our|it)|going to|predict"
    r"|forecast|likely to)\b"
)
TRIP = re.compile(r"\b(?:trips?|vacations?)\b")
WHO = re.compile(r"\b(?:husband|wife|partner|spouse|kids?|son|daughter|who|whose)\b")
NOT_ASKED = re.compile(r"\b(?:when did|when do|when was|how long|how many|how often)\b")
NEGATED = re.compile(r"\b(?:not|never|nothing|\w+n't)\b")
WHY = re.compile(r"\b(?:why|what changed|what was different|what made)\b")
STORES_WORDS = re.compile(
    r"\b(?:which|what|top|biggest) (?:\w+ )?(?:stores?|shops?|merchants?|places?)\b"
    r"|\bwhere (?:did|do|does|have|has|is|was) [a-z' ]*\b(?:most|go|going|money)\b"
)
CATEGORIES_WORDS = re.compile(
    r"\b(?:which|what|top|biggest) (?:\w+ )?categor(?:y|ies)\b"
    r"|\b(?:spen[dt]|spending) (?:the )?most(?: money)? on\b"
    r"|\bby category\b"
)
BIGGEST_WORDS = re.compile(r"\bcost (?:us |me )?(?:the )?most\b|\bmost expensive\b")
PAYS = re.compile(
    r"\b(?:recurring|regular(?:ly)?|standing orders?|monthly (?:bills?|payments?|charges?))\b"
    r"|\bpay(?:ing)?(?: for)? (?:every|each) month\b"
)
SUBSCRIPTIONS = re.compile(r"\bsubscriptions?\b")
ADDS_UP = re.compile(r"\b(?:how much|spen[dt]|spending|cost|costs|total)\b")
CAME = re.compile(r"\b(?:came|comes|come|coming) in\b(?! (?:the|a|an)\b)")
EVERYTHING = re.compile(r"\b(?:everything|all of it|altogether)\b")
# Pay and spending share their words, so money in is looked for first.
EARNED = re.compile(
    r"\b(?:get|getting|got|was i|were we) paid\b|\b(?:my|our) (?:pay|wages?)\b|\bwages\b"
    r"|(?<=how much )(?:money )?(?:did|have|do) (?:i|we)"
    r" (?:make|made|get|got|receive|received|bring in|brought in|take in)\b(?! back)"
)
PAY = re.compile(r"\b(?:pay|paid|make|made)\b")
WE_PAY = re.compile(r"\b(?:i|we)(?: \w+)? (?:pay|paid|make|made)\b")
BESIDE = re.compile(
    r"\b(?:vs|versus|compared (?:to|with)|than|against|next to|beside)\b\.?(?!\s*\$?\d)"
)
MONTH_BEFORE = re.compile(
    r"(?:the )?(?:month before(?: (?:that|it|last))?|(?:previous|prior) month)"
)
A_USUAL = re.compile(
    r"(?:(?:in|on|for) )?(?:a |an |my |our )?(?:usual|normal|typical|average)(?: month)?"
)
DIRECTION = re.compile(
    r"\b(?:more|less)\b(?! than)|\b(?:higher|lower|rise|rose|drop(?:ped)?|fell|jump(?:ed)?"
    r"|increased?|decreased?)\b"
    r"|(?<!add )(?<!adds )(?<!added )\b(?:gone? |went )?(?:up|down)\b(?! to)"
)
# Common words that would change the answer. They count as read only inside the words for a time.
TELLS = frozenset(
    """
    after before between cash cleared count counted counting daily ever first half last latest
    net once over return returns share since split twice under until week weekly weeks yearly
    """.split()  # noqa: SIM905
)
# Words that carry nothing the lists would miss. With a word of any other kind, it is declined.
FILLER = (NOT_A_NAME - TELLS) | frozenset(
    """
    add adds am bills bought buys changed compare different difference except expensive far high
    higher list low lower made money monthly normal pay paying per places regular regularly
    recurring say see show sum take takes thing took typical us usual vs versus what's how's much's
    """.split()  # noqa: SIM905
)
GOES_WITH = {  # words that only a kind of question explains
    "income": frozenset({"income", "salary", "pay", "paid", "paycheque", "paycheck", "earnings"})
}


class AskingScreen(SentenceScreen):
    """The sentence, which typed words can fill in too."""

    def hear(self, text: str) -> Heard:
        if self.reader.unavailable is not None:
            raise ReadingUnavailable(self.reader.unavailable)
        found = _Typed(self, " ".join(plain(text).split())).read()
        if isinstance(found, str):
            return Heard(None, note=found, declined=True)
        asked, notes, declined = found
        asked = self.fit(asked)
        return Heard(asked.pick, self.said(asked), " ".join(notes), declined)


Found = tuple[Asked, list[str], bool]


class _Typed:
    def __init__(self, sheet: SentenceScreen, text: str) -> None:
        self.sheet, self.text = sheet, text
        self.today = sheet.home.today
        self.notes: list[str] = []

    def read(self) -> Found | str:
        """The sentence, what to say with it, and whether it is only the nearest one. Or why there
        is none."""
        text = self.text
        if m := ADVICE.search(text):
            return self._advice(text[: m.start()] + " " + text[m.end() :])
        if AHEAD.search(text):
            return NOT_YET
        if WHO.search(text):
            return NO_WHO
        if NOT_ASKED.search(text):
            return NO_COUNT
        return self._sentence(text)

    def _advice(self, rest: str) -> Found | str:
        """Never an answer. With a subject that is known, what it came to is shown beside that."""
        sheet = self.sheet
        nearest: Asked | None = None
        ahead = AHEAD.search(rest) is not None
        if TRIP.search(rest) and sheet.home.uneven:
            nearest = Asked(SPENT, category_question(UNEVEN), THIS_YEAR, NOTHING)
        elif not ahead:
            found = self._sentence(rest)
            if not isinstance(found, str):
                nearest = found[0]
                if nearest.when == sheet.now:
                    nearest = replace(nearest, beside=USUAL)
        if nearest is None:
            return NO_ADVICE
        return nearest, [NO_ADVICE, "This is what it came to."], True

    # --- the lists, one at a time ---

    def _sentence(self, text: str) -> Found | str:
        text = EARNED.sub("income", CAME.sub("income", text)).replace(" full months", " months")
        text = text.replace("most out of ", "most of ").replace("different from usual", "different")
        text = re.sub(r"\b(everything|all|anything) but\b", r"\1 except", text)
        split = self._beside(text)
        if isinstance(split, str):
            return split
        text, beside = split
        why = WHY.search(text) is not None
        turned = DIRECTION.search(text) is not None  # "is it up?" is up from something
        text = DIRECTION.sub(" ", text)
        reading = read_question(text, self.sheet.reader.vocab, self.today)
        if refused := self._no_word_for(reading, text):
            return refused
        what = self._what(text, reading)
        if what is None:
            return NO_COUNT
        when = self._when(reading, what)
        if when not in self.sheet.when:
            return when
        about = self._about(reading, what, text)
        if about is None:
            return f"'{self._names(reading)}' has no place in this kind of question."
        if what == REGULAR and reading.months:
            return "I can list what you pay every month now, and not for a time you name."
        if why:
            return self._why(what, about, when)
        if beside is None and turned:
            beside = USUAL
        if beside is not None:
            if beside not in self.sheet.besides(what, when):
                return NO_COMPARE
        elif reading.kind == "average_period":
            beside = USUAL
            if beside not in self.sheet.besides(what, when):
                return "I can say what a usual month is, and not the average of a time you name."
        return Asked(what, about, when, beside or NOTHING), self.notes, False

    def _beside(self, text: str) -> tuple[str, str | None] | str:
        """The question without what it is compared with, and which of the two that is."""
        m = BESIDE.search(text)
        if m is None:
            return text, None
        left = re.sub(r"\bcompare\b", " ", text[: m.start()]).strip(" ,")
        right = text[m.end() :].strip(" ?.!,")
        if A_USUAL.fullmatch(right):
            return left, USUAL
        if MONTH_BEFORE.fullmatch(right):
            return left, BEFORE
        there, words, _ = read_period(right, self.today)
        here = read_period(left, self.today)[0] or [self.sheet.now]
        months = self.sheet.home.months
        only_a_month = there is not None and right.removeprefix("in ") == words.removeprefix("in ")
        if (
            there is None
            or not only_a_month
            or len(here) != 1
            or len(there) != 1
            or here[0] not in months[1:]
            or months[months.index(here[0]) - 1] != there[0]
        ):
            return NO_COMPARE
        return left, BEFORE

    def _no_word_for(self, reading: FinanceReading, text: str) -> str | None:
        """Why the lists can't say this, or None."""
        if reading.accounts:
            return "The sentence has no word for one account."
        if reading.kind in SHAPES:
            return NO_TWO
        if reading.days is not None:
            return "The sentence has whole months, and no word for some days."
        if reading.min_amount is not None or reading.max_amount is not None:
            return "The sentence has no word for purchases over or under an amount."
        if reading.status is not None:
            return "The sentence has no word for pending or posted."
        if reading.measure == "refunds":
            return "The sentence has no word for refunds alone. Each total has them taken off."
        pays = PAY.search(text) and not WE_PAY.search(text) and not WHY.search(text)
        if reading.measure == "spend" and pays and not self._regular(text):
            return "I can't tell if that is money in or money out. Say 'income' or 'spend'."
        if len(reading.categories) + len(reading.merchants) > 1:
            return f"I can ask about one at a time, and not about {self._names(reading)} together."
        if reading.excluded_merchants or (
            reading.excluded_categories
            and (reading.excluded_categories != [UNEVEN] or self._names(reading))
        ):
            return "The sentence can't leave that out."
        if NEGATED.search(text) and not reading.excluded_categories:
            return "I can't read a question with 'not' in it."
        for name, problem in reading.problems:
            if name or not problem.startswith("found no category"):
                return f"I can't put that in the sentence: {problem}."
        if unknown := self._unknown(reading, text):
            return (
                f"I don't know what '{unknown}' means here. No category or store in your records"
                " goes by that."
            )
        return None

    def _unknown(self, reading: FinanceReading, text: str) -> str:
        """Words that nothing here explains, such as a store there is no record of."""
        known = set(FILLER)
        named = [*reading.categories, *reading.merchants, *reading.excluded_categories]
        for name in named:
            every = [name, *CATEGORY_WORDS.get(name, ()), *MERCHANT_WORDS.get(name, ())]
            for word in re.findall(r"[^\W_]+(?:'[^\W_]+)*", " ".join(every).lower()):
                known |= word_forms(word)
        if reading.measure == "income":
            known |= GOES_WITH["income"]
            known |= set(INCOME_WORDS.findall(text))
        if self._regular(text):
            known |= {"subscription", "subscriptions", "standing", "order", "orders"}
        known |= set(re.findall(r"[^\W_]+", reading.period_text))
        if reading.months is not None and "last year" in text:
            known.add("last")
        numbers = {str(reading.n), *(month[:4] for month in reading.months or ())}
        return " ".join(
            word
            for word in re.findall(r"[^\W_]+(?:['-][^\W_]+)*", text)
            if word not in known and word.removesuffix("'s") not in known and word not in numbers
        )

    @staticmethod
    def _regular(text: str) -> bool:
        if PAYS.search(text):
            return True
        return SUBSCRIPTIONS.search(text) is not None and not ADDS_UP.search(text)

    def _what(self, text: str, reading: FinanceReading) -> str | None:
        kind = reading.kind
        if reading.measure == "income":
            ranked = STORES_WORDS.search(text) or CATEGORIES_WORDS.search(text)
            adds = kind in ("total", "per_period", "largest_period", "average_period")
            return CAME_IN if adds and not ranked else None
        named = reading.categories == ["Subscriptions"]
        if self._regular(text) and not (named and reading.months):
            if named:
                reading.categories = []  # it is the question here, and not what it is about
            return REGULAR
        if STORES_WORDS.search(text) or (
            kind in ("top_n", "largest_group", "per_group") and reading.group_by == "merchant"
        ):
            return STORES
        if CATEGORIES_WORDS.search(text) or (
            kind in ("top_n", "largest_group", "per_group") and reading.group_by == "category"
        ):
            return CATEGORIES
        if kind in ("largest_item", "top_n") or BIGGEST_WORDS.search(text):
            return BIGGEST
        if kind in ("total", "per_period", "largest_period", "average_period"):
            return SPENT
        return None

    def _when(self, reading: FinanceReading, what: str) -> str:
        """The word for it, or why there is none."""
        sheet = self.sheet
        if reading.months is None:
            if what == REGULAR:
                return sheet.now
            if reading.kind in ("per_period", "largest_period"):
                if reading.group_by == "quarter":
                    return "The sentence has no word for quarters."
                self.notes.append("Each month is in the chart.")
                return "last_12"
            label = sheet.when[sheet.now][0]
            self.notes.append(f"You didn't say when, so I took {label}.")
            return sheet.now
        for key, (_, months) in sheet.when.items():
            if months == reading.months:
                if reading.kind in ("per_period", "largest_period"):
                    self.notes.append("Each month is in the chart.")
                return key
        return (
            "I can ask about one of the last 13 months, the last 3, 6 or 12 full months, this year"
            " or last year. That is none of them."
        )

    def _about(self, reading: FinanceReading, what: str, text: str) -> str | None:
        words = self.sheet.abouts(what)
        key = ALL
        if reading.categories:
            key = category_question(reading.categories[0])
        elif reading.merchants:
            key = store_question(reading.merchants[0])
        elif reading.excluded_categories or (
            what == SPENT and BUT_UNEVEN in words and not EVERYTHING.search(text)
        ):
            key = BUT_UNEVEN  # the figure that the letter shows
        if key == ALL and not words:
            return key
        return key if key in words else None

    def _why(self, what: str, about: str, when: str) -> Found | str:
        """What differed can be shown. Why can't."""
        sheet = self.sheet
        whole = what == SPENT and about in (ALL, BUT_UNEVEN)
        if whole and when in sheet.whens(DIFFERED):
            note = "I can say what was different, and not why."
            return Asked(DIFFERED, ALL, when, NOTHING), [*self.notes, note], False
        if USUAL not in sheet.besides(what, when):
            return "I can say what was different in one month, and not over a longer time."
        note = "I can say how it differs from a usual month, and not why."
        return Asked(what, about, when, USUAL), [*self.notes, note], False

    @staticmethod
    def _names(reading: FinanceReading) -> str:
        return " and ".join([*reading.categories, *(store.upper() for store in reading.merchants)])
