"""How the finance pack puts what changed into words. test_web.py has the visits and the queries."""

from household_finance.news import SAID, _named  # pyright: ignore[reportPrivateUsage]


def test_a_few_categories_are_named_and_the_rest_are_counted() -> None:
    assert _named({"Dining": 6, "Groceries": 9}) == "Groceries 9, Dining 6"
    many = {"Gas": 1, "Dining": 6, "Groceries": 9, "Travel": 1}
    assert _named(many) == "Groceries 9, Dining 6, Gas 1, and 1 more category"
    assert _named({**many, "Rent": 1}).endswith("Gas 1, and 2 more categories")
    assert _named({"": 2}) == ""  # a change that is not about a category


def test_every_kind_of_change_has_words_for_one_and_for_several() -> None:
    for one, several in SAID.values():
        assert one.startswith("1 ") and several.format(2).startswith("2 ")
