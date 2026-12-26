"""Which rows a group of the review queue holds, and which ones its buttons change. Runs the page's
own code, web/src/groups.ts, as test_promises_page.py does for the strip."""

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import nodejs_wheel

SOURCE = Path(__file__).resolve().parents[1] / "web" / "src" / "groups.ts"
NODE = Path(nodejs_wheel.__file__).parent / "bin" / "node"
RUN = """
const page = await import(process.argv[1]);
let text = "";
for await (const part of process.stdin) text += part;
const { items, off, choice } = JSON.parse(text);
console.log(JSON.stringify(page.grouped(items).map((group) => {
  const ticked = page.ticked(group, new Set(off));
  return {
    name: group.name,
    ids: group.items.map((item) => item.id),
    about: page.about(group),
    preset: page.agreed(group.items),
    version: page.version(group),
    send: page.toSend(ticked, choice),
    reject: page.toReject(ticked),
    sure: page.sureOf(group.items, new Set(off), 0.9).map((item) => item.id),
  };
})));
"""


def page(items: list[dict[str, Any]], off: list[str], choice: str) -> list[dict[str, Any]]:
    """Each group as the page shows it, and what it sends with these rows unticked."""
    command = [str(NODE), "--input-type=module", "-e", RUN, SOURCE.as_uri()]
    sent = json.dumps({"items": items, "off": off, "choice": choice})
    done = subprocess.run(command, input=sent, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def item(id: str, group: str = "SHOP", label: str = "", **changed: Any) -> dict[str, Any]:
    empty = {"detail": "d", "current": None, "suggested": None, "source": "", "confidence": None}
    return {"id": id, "group": group, "label": label or group, **empty, **changed}


RULE = {"suggested": "Food", "source": "rule", "confidence": 1.0}
MODEL = {"suggested": "Food", "source": "model"}


def test_one_store_is_one_group_whatever_was_suggested() -> None:
    items = [
        item("1", "SHOP", "SHOP #1", **RULE),
        item("2", "SHOP", "SQ *SHOP", suggested="Pets", source="model"),
        item("3", "OTHER"),
        item("4", "SHOP", "SHOP*9"),
    ]
    shop, other = page(items, [], "Food")
    assert (shop["name"], shop["ids"]) == ("SHOP", ["1", "2", "4"])
    assert (other["name"], other["ids"]) == ("OTHER", ["3"])


def test_groups_with_a_suggestion_come_first_and_then_the_biggest() -> None:
    items = [item("1", "A"), item("2", "B"), item("3", "B"), item("4", "C", **RULE)]
    assert [group["name"] for group in page(items, [], "x")] == ["C", "B", "A"]


def test_a_group_whose_rows_differ_has_no_choice_made_for_it() -> None:
    (same,) = page([item("1", **RULE), item("2", **RULE)], [], "Food")
    assert same["preset"] == "Food" and same["send"]["path"] == "/api/queue/decide"
    # One suggested and one not: approving the suggestion must not quietly cover the other.
    (part,) = page([item("1", **RULE), item("2")], [], "Food")
    assert part["preset"] is None and part["send"]["path"] == "/api/queue/correct"
    assert "differ" in part["about"] and "confidence" not in part["about"]


def test_the_line_under_a_name_holds_for_every_row() -> None:
    items = [item("1", label="SHOP #1", **RULE), item("2", label="SHOP #2", **RULE)]
    text = "2 rows · written 2 ways · Food, suggested by rule, confidence 1.00"
    assert page(items, [], "x")[0]["about"] == text
    assert page([item("1")], [], "x")[0]["about"] == "1 row"
    # The same category, but a rule's score must not stand for the model's guess.
    (mixed,) = page([item("1", **RULE), item("2", **MODEL)], [], "x")
    assert "differ" in mixed["about"] and "1.00" not in mixed["about"]


def test_what_was_shown_for_next_time_goes_with_the_choice() -> None:
    script = (
        "const page = await import(process.argv[1]);"
        "const [items, choice, also] = JSON.parse(process.argv[2]);"
        "console.log(JSON.stringify(page.toSend(items, choice, also)));"
    )

    def sent(choice: str, also: object) -> tuple[str, object]:
        given = json.dumps([[item("1", **RULE)], choice, also])
        command = [str(NODE), "--input-type=module", "-e", script, SOURCE.as_uri(), given]
        done = subprocess.run(command, capture_output=True, text=True, check=True)
        send = json.loads(done.stdout)
        return send["path"], send.get("values")

    assert sent("Pets", {"rule": "x"}) == ("/api/queue/decide-next", {"rule": "x"})
    assert sent("Pets", "no") == ("/api/queue/decide", None)  # unticked: the rows and nothing else
    assert sent("Pets", None) == ("/api/queue/correct", None)  # nothing could be shown
    assert sent("Food", {"rule": "x"}) == ("/api/queue/decide", None)  # it was suggested already


def test_only_ticked_rows_are_sent() -> None:
    items = [item("1", **RULE), item("2", **RULE), item("3"), item("4", "OTHER", **RULE)]
    shop = page(items, ["2"], "Pets")[0]
    assert [i["id"] for i in shop["send"]["items"]] == ["1", "3"]
    assert {i["choice"] for i in shop["send"]["items"]} == {"Pets"}
    assert shop["reject"] == ["1"]  # and only a row that has a suggestion can lose it


def test_approving_by_confidence_leaves_out_unticked_and_unscored_rows() -> None:
    items = [item("1", **RULE), item("2", **RULE), item("3", **MODEL), item("4"),
             item("5", **{**RULE, "confidence": 0.5})]  # fmt: skip
    assert page(items, ["2"], "x")[0]["sure"] == ["1"]


def test_a_choice_is_forgotten_when_the_group_changes() -> None:
    def version(*items: dict[str, Any]) -> str:
        return page(list(items), [], "x")[0]["version"]

    before = version(item("1"), item("2"))
    assert before == version(item("1"), item("2"))
    for after in (
        version(item("1")),
        version(item("1"), item("2"), item("3")),
        version(item("1"), item("2", **RULE)),
        version(item("1"), item("2", current="Food")),
    ):
        assert after != before


def test_the_page_uses_this_code_and_shows_every_rows_text() -> None:
    """This only sees that the code is there. What it does was tried by hand, in a browser."""
    review = (SOURCE.parent / "Review.tsx").read_text()
    row = (SOURCE.parent / "GroupRow.tsx").read_text().split("function GroupRow(")[1]
    assert "key={version(group)}" in review and "grouped(queue.items)" in review
    assert "sureOf(queue.items, off, limit)" in review and "decide(sure," in review
    assert "const items = ticked(group, off);" in row
    assert 'useState(agreed(group.items) ?? "")' in row
    assert "checked={!off.has(item.id)}" in row and "tick(item.id, e.target.checked)" in row
    assert "onSave(items, choice, also)" in row and "onReject(suggested)" in row
    assert re.search(r"group\.items\.map\(\(item\) => \(.*\{item\.label\}", row, re.DOTALL)


def test_the_groups_to_settle_first_keep_the_packs_order() -> None:
    items = [item("1", "BIG"), item("2", "SMALL", **RULE), item("3", "BIG"), item("4", "MIDDLE")]
    names = ("BIG", "GONE", "MIDDLE", "SMALL")  # one was settled between the two answers
    queue = {"items": items, "choices": [], "first": [{"group": n, "note": n} for n in names]}
    script = (
        "const page = await import(process.argv[1]);"
        "console.log(JSON.stringify(page.leading(JSON.parse(process.argv[2]), 2)));"
    )
    command = [str(NODE), "--input-type=module", "-e", script, SOURCE.as_uri(), json.dumps(queue)]
    found = json.loads(subprocess.run(command, capture_output=True, text=True, check=True).stdout)
    # Not the ones with a suggestion first, as in Review: the pack said what matters most.
    assert [g["group"]["name"] for g in found] == ["BIG", "MIDDLE"]
    assert [g["note"] for g in found] == ["BIG", "MIDDLE"]
    assert [i["id"] for i in found[0]["group"]["items"]] == ["1", "3"]


def test_a_decision_is_saved_from_one_place() -> None:
    """Review saves through `GroupRow.tsx`, and `groups.ts` says which address. The letter's pencil
    borrows that choice too, but it only ever sends a signature."""
    web = SOURCE.parent
    review = (web / "Review.tsx").read_text()
    assert "<GroupRow" in review and "save(items, choice, pack.wording.item, also)" in review
    posts = re.compile(r"post<[^(]*>\(\s*[\"`]/api/queue/(?:decide|correct|reject)")
    saving = {file.name for file in web.rglob("*.tsx") if posts.search(file.read_text())}
    assert saving == {"GroupRow.tsx"}
    assert "post<Outcome>(send.path" not in (web / "Pencil.tsx").read_text()
