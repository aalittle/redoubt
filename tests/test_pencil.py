"""What the letter shows in pencil. Runs the page's own code, web/src/penciled.ts, as
test_review_groups.py does for the queue."""

import json
import subprocess
from pathlib import Path
from typing import Any

from test_review_groups import MODEL, NODE, RULE, item

SOURCE = Path(__file__).resolve().parents[1] / "web" / "src" / "penciled.ts"
RUN = """
const page = await import(process.argv[1]);
const { queue, settled } = JSON.parse(process.argv[2]);
console.log(JSON.stringify(page.penciled(queue).map((one) => {
  const choice = settled[one.group.name];
  const said = choice === undefined ? undefined : { choice };
  return {
    name: one.group.name,
    kind: one.kind,
    standing: page.standing(one, said),
    pencil: page.inPencil(one, said),
    save: page.toSave(one, said),
  };
})));
"""
GUESS = {**MODEL, "guess": True}


def page(items: list[dict[str, Any]], **settled: str) -> dict[str, dict[str, Any]]:
    names = list(dict.fromkeys(one["group"] for one in items))
    queue = {"items": items, "choices": [], "first": [{"group": n, "note": ""} for n in names]}
    sent = json.dumps({"queue": queue, "settled": settled})
    command = [str(NODE), "--input-type=module", "-e", RUN, SOURCE.as_uri(), sent]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    return {one["name"]: one for one in json.loads(done.stdout)}


def test_a_guess_nobody_touched_is_never_saved_and_says_that_it_is_one() -> None:
    shop = page([item("1", "SHOP", **GUESS)])["SHOP"]
    assert shop["kind"] == "guess" and shop["pencil"]
    assert shop["standing"] == "A guess: Food" and shop["save"] is None


def test_one_seen_before_is_set_apart_and_can_be_saved_as_it_is() -> None:
    shop = page([item("1", "SHOP", **RULE)])["SHOP"]
    assert (shop["kind"], shop["save"], shop["pencil"]) == ("before", "Food", False)
    assert "guess" not in shop["standing"].lower()


def test_one_guess_among_the_rows_makes_the_group_a_guess() -> None:
    shop = page([item("1", "SHOP", **RULE), item("2", "SHOP", **GUESS)])["SHOP"]
    assert shop["kind"] == "guess" and shop["save"] is None


def test_confirming_or_changing_takes_it_out_of_pencil_and_is_said_in_words() -> None:
    items = [item("1", "SHOP", **GUESS)]
    same, other = page(items, SHOP="Food")["SHOP"], page(items, SHOP="Pets")["SHOP"]
    assert not same["pencil"] and same["save"] == "Food"
    assert same["standing"].startswith("Guess confirmed: Food") and "Not saved" in same["standing"]
    assert not other["pencil"] and other["save"] == "Pets"
    assert other["standing"].startswith("You chose Pets") and "Not saved" in other["standing"]
    assert page(items)["SHOP"]["pencil"]  # taken back, it is a guess again


def test_with_no_idea_or_two_ideas_nothing_is_suggested() -> None:
    pets = {**GUESS, "suggested": "Pets"}
    found = page([item("1", "A"), item("2", "B", **GUESS), item("3", "B", **pets)])
    assert [(one["kind"], one["save"]) for one in found.values()] == [("none", None)] * 2


def test_the_page_uses_this_code_and_hears_each_state() -> None:
    source = (SOURCE.parent / "Pencil.tsx").read_text()
    assert "{standing(one, settled)}" in source and "toSave(one, settled)" in source
    assert "save(one.group.items, choice, pack.wording.item, also)" in source
    assert "<NextRule" in source and "disabled={busy || looking}" in source
    assert "/api/queue/decide" not in source and "/api/queue/correct" not in source
