"""Merchants kept back for the categorization eval (metric 1).

A 90% score on merchants the classifier trained on would be circular (prd-questions #11). So these
names must never reach training data, rules, or prompts. They share no word with the training
merchants either, because a classifier could learn a shared word instead of the category.

`tests/test_generator_heldout.py` enforces this. Only `writer.py` may import this module.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class HeldOutMerchant:
    name: str
    category: str


HELDOUT_MERCHANTS = (
    HeldOutMerchant("MOSSGROVE GREENGROCER", "Groceries"),
    HeldOutMerchant("SUNDIAL PROVISIONS", "Groceries"),
    HeldOutMerchant("QUILLFIELD FOODS", "Groceries"),
    HeldOutMerchant("MARIGOLD BISTRO", "Dining"),
    HeldOutMerchant("THISTLEDOWN TAQUERIA", "Dining"),
    HeldOutMerchant("VELVET CRUMB BAKEHOUSE", "Dining"),
    HeldOutMerchant("IRONGATE PETROLEUM", "Gas"),
    HeldOutMerchant("KESTREL PUMP STATION", "Gas"),
    HeldOutMerchant("ZEPHYR OUTFITTERS", "Shopping"),
    HeldOutMerchant("HOPSCOTCH TOYS", "Shopping"),
    HeldOutMerchant("MERIDIAN DENTAL CLINIC", "Health"),
    HeldOutMerchant("FERNLEAF PHARMACY", "Health"),
    HeldOutMerchant("STARLIGHT BOWLING LANES", "Entertainment"),
    HeldOutMerchant("VIOLET CURTAIN THEATRE", "Entertainment"),
    HeldOutMerchant("GULLWING RAILWAYS", "Travel"),
    HeldOutMerchant("DRIFTWOOD LODGE", "Travel"),
    HeldOutMerchant("LUMENLINK ELECTRIC", "Utilities"),
    HeldOutMerchant("AQUAFOUNT SEWER COMMISSION", "Utilities"),
    HeldOutMerchant("PAPERBIRD MAGAZINE", "Subscriptions"),
    HeldOutMerchant("CHESSBOARD ONLINE PLUS", "Subscriptions"),
    HeldOutMerchant("BULWARK ASSURANCE", "Insurance"),
)
