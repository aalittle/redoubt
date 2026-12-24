"""The section each category is listed under, so that a long list is quick to choose from. ADR 0038.

A section is only a heading in a picker. It changes no total and no suggestion, and the models never
see it. It comes from the category's name, unless a person has put the category in another one.
"""

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence

import psycopg
from psycopg.rows import TupleRow

from redoubt.surface import Section

Connection = psycopg.Connection[TupleRow]

OTHER = "Other"
SHORT = 12  # as many categories as fit on a screen need no headings

# In this order: the first section with one of the name's words has it. So "Car insurance" is under
# Car and "Kids clothing" under Children, and a plain "Gas" is for the car but "Gas & electricity"
# is a utility.
WORDS = {
    "Work": "business reimbursable reimbursement work",
    "Children": """
        allowance babies baby babysitting camp child childcare children daycare kid kids
        nanny preschool school toy toys
    """,
    "Pets": "cat cats dog dogs pet pets vet veterinary",
    "Utilities": """
        cable cell cellphone electric electricity heat heating hydro internet mobile
        phone phones power propane security sewer telephone utilities utility water wifi
    """,
    "Car": """
        auto automobile automotive car cars driving fuel gas gasoline license licence
        motorcycle parking registration tire tires toll tolls truck vehicle vehicles
    """,
    "Health": """
        dental dentist doctor doctors eye glasses health healthcare hospital medical
        medication medicine optical pharmacies pharmacy prescription prescriptions
        therapy vision
    """,
    "Home": """
        appliance appliances cleaning decor furnishings furniture garden gardening home
        house household housing lawn maintenance mortgage property renovation
        renovations rent repair repairs
    """,
    "Food & drink": """
        alcohol bakery bar bars beer coffee delivery dining drinks eating food groceries
        grocery liquor lunch meals restaurant restaurants snacks takeout wine
    """,
    "Travel": """
        airfare bus flight flights hotel hotels lodging rideshare taxi taxis train
        trains transit transport transportation travel trip trips uber vacation
        vacations
    """,
    "Income & tax": "bonus income paycheque paycheck pay salary tax taxes wage wages",
    "Banking": """
        account atm bank banking card cash credit debt etransfer fee fees financial
        insurance interest investing investment investments loan loans payment payments
        refund refunds saving savings transfer transfers withdrawal withdrawals
    """,
    "Family & giving": """
        charity donation donations event events family gift gifts giving party
    """,
    "Shopping": """
        accessories amazon clothes clothing electronics general merchandise office
        online postage shipping shoes shopping stationery supplies tech technology
    """,
    "Personal": """
        beauty book books cinema class classes course courses education entertainment
        fitness fun games gym gyms hair haircuts hobbies hobby laundry magazines movies
        music news personal recreation salon spa sport sports streaming subscription
        subscriptions tuition
    """,
}
SECTIONS = (*sorted(WORDS), OTHER)
_WORDS = [(name, frozenset(words.split())) for name, words in WORDS.items()]


def guessed(category: str) -> str:
    """The section a category's own name points to."""
    words = set(re.findall(r"[^\W\d_]+", category.casefold()))
    return next((name for name, known in _WORDS if known & words), OTHER)


def placed(conn: Connection) -> dict[str, str]:
    """The categories a person has put in a section, and which."""
    rows = conn.execute("select name, section from category where section is not null").fetchall()
    return {str(name): str(section) for name, section in rows}


def in_sections(categories: Sequence[str], by_hand: Mapping[str, str]) -> list[Section]:
    """Every category once, under its section, both by name and `Other` last. Empty for a short list
    that nobody has arranged."""
    if len(categories) <= SHORT and not by_hand:
        return []
    found: defaultdict[str, list[str]] = defaultdict(list)
    for category in sorted(categories, key=str.casefold):
        found[by_hand.get(category) or guessed(category)].append(category)
    order = sorted(found, key=lambda name: (name == OTHER, name.casefold()))
    return [Section(name, found[name]) for name in order]


def sections(conn: Connection, categories: Sequence[str]) -> list[Section]:
    return in_sections(categories, placed(conn))


def known(conn: Connection) -> tuple[str, ...]:
    """Every section there is to choose from: the usual ones, and any a person has named."""
    named = {*SECTIONS, *placed(conn).values()} - {OTHER}
    return (*sorted(named, key=str.casefold), OTHER)
