"""Invented merchants the household shops at. These are the training merchants.

Every name is made up. No real brands, real people's names, or real account numbers belong here.
Merchants kept back for the categorization eval live apart and must never appear in this file.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Merchant:
    name: str
    category: str
    low_cents: int
    high_cents: int
    min_per_month: int
    max_per_month: int


PAYROLL = "NORTHGATE WIDGET WORKS PAYROLL"
RENT = "OAKHOLLOW PROPERTY MGMT"
POWER = "TIDEWATER POWER UTILITY"
INTERNET = "BLUEWIRE INTERNET"
STREAMING = "CINEVAULT STREAMING"
MUSIC = "TUNEWAVE AUDIO"
INSURANCE = "STEADFAST MUTUAL INSURANCE"
CASINO = "GOLDEN ANCHOR CASINO"

# Bought from on the Visa, between min_per_month and max_per_month times each month.
VISA_MERCHANTS = (
    Merchant("BRIGHT BASKET", "Groceries", 3000, 22000, 4, 6),
    Merchant("FARMHOUSE PANTRY", "Groceries", 1500, 9000, 2, 3),
    Merchant("PEBBLE, PINE & CO", "Groceries", 1000, 6000, 1, 2),
    Merchant("COPPER KETTLE CAFE", "Dining", 500, 1800, 3, 5),
    Merchant("LANTERN NOODLE HOUSE", "Dining", 1800, 7500, 1, 3),
    Merchant("RUSTY SPOON DINER", "Dining", 1500, 9500, 1, 2),
    Merchant("SEABIRD FUEL", "Gas", 4000, 8500, 2, 3),
    Merchant("WAREHOUSE OF WONDERS", "Shopping", 1500, 24000, 1, 3),
    Merchant("TINKERTON HARDWARE", "Shopping", 1000, 12000, 0, 2),
    Merchant("WILLOWBROOK APOTHECARY", "Health", 1000, 7000, 1, 2),
    Merchant(CASINO, "Entertainment", 2000, 15000, 0, 1),
)

# A couple of large one-off trips, placed by month index in the ledger.
TRAVEL_MERCHANTS = (
    Merchant("SKYLARK AIRWAYS", "Travel", 40000, 90000, 0, 0),
    Merchant("ANCHORAGE INN SUITES", "Travel", 15000, 45000, 0, 0),
)

# Places banks add after a merchant name. Invented, though a real town could share a name.
TOWNS = ("PORT ELLIS", "CEDAR GLEN", "TWIN HERON FALLS")
