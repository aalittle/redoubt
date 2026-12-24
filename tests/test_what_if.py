"""What if: the sliders the Year screen offers, and the page's own arithmetic on them. Runs
web/src/sliders.ts as it is, as test_review_groups.py does for the queue."""

import json
import subprocess
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any

import nodejs_wheel
from household_finance.home import BY_MONTH
from household_finance.year import UNFILED
from test_year import FLAT, MONTHS, RISEN, table, year

from redoubt.surface import ScreenView, Sliders, screen_json
from redoubt.tools import ToolResult

SOURCE = Path(__file__).resolve().parents[1] / "web" / "src" / "sliders.ts"
NODE = Path(nodejs_wheel.__file__).parent / "bin" / "node"
RUN = """
const page = await import(process.argv[1]);
const [block, moved] = JSON.parse(process.argv[2]);
console.log(JSON.stringify({
  said: page.said(block, moved),
  before: page.before(block, moved),
  difference: page.difference(block, moved),
  places: block.sliders.map((slider) => page.place(slider, moved)),
}));
"""


def drawn(by_category: dict[str, list[int]], months: int = 14) -> tuple[ScreenView, Any]:
    screen = year(*by_category)
    answers: dict[str, ToolResult | None] = {
        BY_MONTH: table(*((month, "1000") for month in MONTHS[-months:])),
        UNFILED: table(),
    }
    ids = [q.id for q in screen.questions() if q.id not in answers]
    for name, values in zip(ids, by_category.values(), strict=True):
        rows = zip(MONTHS[1:-1], values, strict=True)
        answers[name] = table(*((month, str(value)) for month, value in rows))
    view = screen.draw(answers)
    return view, screen_json(view, screen.questions())["blocks"]


def what_if(by_category: dict[str, list[int]], moved: Mapping[str, float]) -> dict[str, Any]:
    _, blocks = drawn(by_category)
    (block,) = [b for b in blocks if b["type"] == "sliders"]
    given = json.dumps([block, moved])
    command = [str(NODE), "--input-type=module", "-e", RUN, SOURCE.as_uri(), given]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_a_change_is_the_average_month_twelve_times_over() -> None:
    # Dining is 100 a month in the first half and 300 in the second, so 200 on average.
    assert sum(RISEN) / 12 == 200
    found = what_if({"Dining": RISEN, "Gas": FLAT}, {"Dining": 150})
    assert found["difference"] == (150 - 200) * 12
    assert found["said"] == "Dining at $150 a month: $600 less over a year."
    assert found["before"] == ["Dining was $150 or less in 6 of the last 12 full months."]


def test_several_add_up_and_one_can_go_up() -> None:
    average = sum(FLAT) / 12
    found = what_if({"Dining": RISEN, "Gas": FLAT}, {"Dining": 50, "Gas": 200})
    assert round(found["difference"], 6) == round((50 - 200) * 12 + (200 - average) * 12, 6)
    assert found["said"] == "These 2 changes: $600 less over a year."
    assert found["before"] == [
        "Dining was $50 or less in none of the last 12 full months.",
        "Gas was $200 or more in none of the last 12 full months.",
    ]


def test_nothing_moved_changes_nothing_and_a_start_between_two_steps_counts_exactly() -> None:
    odd = [101, *FLAT[1:]]
    found = what_if({"Gas": odd}, {})
    assert found["difference"] == 0 and found["before"] == []
    assert found["said"] == "Move a slider to see what it comes to over a year."
    # The slider stands on a whole step, and the sum still starts from the real average.
    average = sum(odd) / 12
    assert found["places"] == [round(average)]
    moved = what_if({"Gas": odd}, {"Gas": 90})
    assert round(moved["difference"], 6) == round((90 - average) * 12, 6)


def test_it_never_says_what_to_do() -> None:
    view, _ = drawn({"Dining": RISEN, "Gas": FLAT})
    (block,) = [b for b in view.blocks if isinstance(b, Sliders)]
    said = " ".join(
        what_if({"Dining": RISEN, "Gas": FLAT}, moved)["said"]
        for moved in ({}, {"Dining": 0}, {"Dining": 300}, {"Dining": 0, "Gas": 0})
    )
    text = f"{SOURCE.read_text()} {said} {block.note}".lower()
    for word in ("should", "goal", "target", "budget", "try to", "you can", "save money"):
        assert word not in text, word
    assert "not advice" in block.note


def test_only_a_category_with_a_usual_month_gets_a_slider() -> None:
    seldom = [0] * 7 + [500] * 5
    view, _ = drawn({"Dining": RISEN, "Gifts": seldom, "Travel": FLAT})
    (block,) = [b for b in view.blocks if isinstance(b, Sliders)]
    assert [slider.label for slider in block.sliders] == ["Dining"]
    (slider,) = block.sliders
    assert slider.top >= max(RISEN) and slider.top / slider.step <= 200
    assert slider.start.size == Decimal(200) and len(slider.past) == 12


def test_too_few_months_give_no_sliders() -> None:
    view, _ = drawn({"Dining": RISEN}, months=4)
    assert not any(isinstance(b, Sliders) for b in view.blocks)
