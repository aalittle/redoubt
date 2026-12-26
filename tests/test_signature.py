"""One signature for what a person settled in the letter (ADR 0057), through the real server.

`suggest` puts a suggestion in the table as the jobs do, because no test runs a model.
"""

import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from test_pencil import GUESS, signed_by_page
from test_review_groups import RULE, item
from test_web import Browser, World, add_category
from test_web import owner as owner
from test_web import world as world

from redoubt.approvals import ProposalKind, Signable, signature
from redoubt.db.bootstrap import APP_ROLE
from redoubt.trace import ApprovalEvent, Blocked, ProposalEvent, read_trace

FILED = "select count(*) from txn where category_id is not null"
LOGGED = "select count(*) from write_log where proposal_id = '{}'"


@pytest.fixture
def ready(world: World, owner: Browser) -> Iterator[Browser]:
    """Three rows from two stores, and two categories to choose from."""
    owner.post(f"/api/proposals/{add_category(world, owner, 'Groceries, Odd')}/approve")
    yield owner


def rows(browser: Browser, start: str) -> list[dict[str, Any]]:
    items = browser.http.get("/api/queue").json()["items"]
    return [i for i in items if i["label"].startswith(start)]


def suggest(world: World, found: list[dict[str, Any]], source: str, category: str) -> None:
    for one in found:
        world.conn.execute(
            "insert into category_suggestion (txn_id, job_id, category_id, source)"
            " select %s, %s, id, %s from category where name = %s",
            (one["id"], uuid4(), source, category),
        )


def part(
    how: str, found: list[dict[str, Any]], choice: str, values: dict[str, str] | None = None
) -> dict[str, Any]:
    items = [{"id": i["id"], "current": i["current"], "choice": choice} for i in found]
    return {"how": how, "items": items, "values": values}


def sign(browser: Browser, changes: int, *signed: dict[str, Any], as_id: str = "") -> Any:
    body = {"signature": as_id or str(uuid4()), "signed": signed, "changes": changes}
    return browser.post("/api/queue/sign", body)


def test_one_signature_is_one_approval_and_the_button_counts_what_is_logged(
    world: World, ready: Browser
) -> None:
    fresh, img = rows(ready, "FRESH"), rows(ready, "<")
    suggest(world, img, "store", "Odd")
    suggest(world, fresh, "model", "Groceries")
    send = [{"id": i["id"], "current": None, "choice": "Odd"} for i in fresh]
    rule = ready.post("/api/queue/next", {"items": send}).json()["next"]["values"]
    signed = [part("before", img, "Odd"), part("chosen", fresh, "Odd", rule)]
    name = str(uuid4())
    before = world.value("select count(*) from proposal")

    reply = sign(ready, 4, *signed, as_id=name).json()  # three rows and a rule
    assert (reply["status"], reply["changes"]) == ("done", 4)
    assert world.value(LOGGED.format(name)) == 4
    assert world.value(FILED) == 3 and world.value("select count(*) from rule") == 1
    assert world.value("select count(*) from proposal") == before + 1

    events = [e for path in world.traces.glob("*/*.jsonl") for e in read_trace(path)]
    (stored,) = [e for e in events if isinstance(e, ProposalEvent) and str(e.proposal_id) == name]
    (approved,) = [e for e in events if isinstance(e, ApprovalEvent) and str(e.proposal_id) == name]
    assert approved.applied
    assert [(p["kind"], p["how"]) for p in stored.payload["parts"]] == [
        ("set_category", "before"),
        ("set_category", "chosen"),
        ("add_rule", "chosen"),
    ]
    told = {i["txn"] for p in stored.payload["parts"][:2] for i in p["payload"]["items"]}
    assert told == {i["id"] for i in [*fresh, *img]}


@pytest.mark.parametrize("source", ["model", "classifier"])
def test_a_guess_nobody_checked_is_refused_and_so_is_everything_with_it(
    world: World, ready: Browser, source: str
) -> None:
    fresh, img = rows(ready, "FRESH"), rows(ready, "<")
    suggest(world, img, "store", "Odd")
    suggest(world, fresh, source, "Groceries")
    reply = sign(ready, 3, part("before", img, "Odd"), part("before", fresh, "Groceries"))
    assert reply.status_code == 409
    assert reply.json()["error"].startswith(
        "FRESH MART TORONTO: that is a guess nobody has checked"
    )
    assert world.value(FILED) == 0
    assert all(i["suggested"] == "Groceries" for i in rows(ready, "FRESH"))  # still in pencil
    events = [e for path in world.traces.glob("*/*.jsonl") for e in read_trace(path)]
    assert any(isinstance(e, Blocked) and "nobody has checked" in e.detail for e in events)


def test_one_guess_among_known_rows_is_refused_too(world: World, ready: Browser) -> None:
    one, two = rows(ready, "FRESH")
    suggest(world, [one], "store", "Odd")
    suggest(world, [two], "model", "Odd")
    assert "nobody has checked" in sign(ready, 2, part("before", [one, two], "Odd")).json()["error"]
    assert world.value(FILED) == 0


def test_what_nobody_suggested_or_suggested_otherwise_was_not_filed_before(
    world: World, ready: Browser
) -> None:
    fresh, img = rows(ready, "FRESH"), rows(ready, "<")
    suggest(world, img, "rule", "Odd")
    for wrong in (part("before", fresh, "Odd"), part("before", img, "Groceries")):
        reply = sign(ready, len(wrong["items"]), wrong)
        assert reply.status_code == 409 and "not what it was filed as" in reply.json()["error"]
    assert world.value(FILED) == 0


def test_a_rule_is_only_signed_beside_a_choice(world: World, ready: Browser) -> None:
    fresh = rows(ready, "FRESH")
    suggest(world, fresh, "store", "Odd")
    send = [{"id": i["id"], "current": None, "choice": "Odd"} for i in fresh]
    rule = ready.post("/api/queue/next", {"items": send}).json()["next"]["values"]
    reply = sign(ready, 3, part("before", fresh, "Odd", rule))
    assert reply.status_code == 409 and "nobody has decided this" in reply.json()["error"]
    other = {**rule, "pattern": "FRESH"}
    reply = sign(ready, 3, part("chosen", fresh, "Odd", other))
    assert reply.status_code == 400 and "rule for FRESH has changed" in reply.json()["error"]
    assert world.value(FILED) == 0 and world.value("select count(*) from rule") == 0


def test_if_one_change_can_not_be_made_none_is_and_it_is_named(
    world: World, ready: Browser
) -> None:
    fresh, img = rows(ready, "FRESH"), rows(ready, "<")
    ready.post("/api/queue/decide", {"items": part("", fresh[:1], "Odd")["items"]})
    reply = sign(ready, 3, part("chosen", img, "Odd"), part("chosen", fresh, "Groceries"))
    assert reply.status_code == 409
    assert reply.json()["error"].startswith("FRESH MART TORONTO: transaction")
    assert world.value(FILED) == 1


def test_another_number_than_the_button_said_is_refused(world: World, ready: Browser) -> None:
    fresh = rows(ready, "FRESH")
    for said in (1, 3):
        reply = sign(ready, said, part("chosen", fresh, "Odd"))
        assert reply.status_code == 409 and f"not the {said} shown" in reply.json()["error"]
    assert world.value(FILED) == 0


def test_a_viewer_can_not_sign(world: World, ready: Browser) -> None:
    fresh = rows(ready, "FRESH")
    before = world.value("select count(*) from proposal")
    ready.become(world.add_viewer())
    reply = sign(ready, 2, part("chosen", fresh, "Odd"))
    assert reply.status_code == 403 and "only an owner may sign" in reply.json()["error"]
    assert world.value(FILED) == 0 and world.value("select count(*) from proposal") == before
    assert "only an owner may sign" in world.blocks()


def test_a_lost_reply_can_be_looked_up_and_the_same_signature_works_once(
    world: World, ready: Browser
) -> None:
    fresh, name = rows(ready, "FRESH"), str(uuid4())
    record = f"/api/queue/signed/{name}"
    assert ready.http.get(record).json() == {"changes": None}
    assert sign(ready, 2, part("chosen", fresh, "Odd"), as_id=name).status_code == 200
    assert ready.http.get(record).json() == {"changes": 2}
    again = sign(ready, 1, part("chosen", rows(ready, "<"), "Odd"), as_id=name)
    assert again.status_code == 400 and "id can't be used" in again.json()["error"]
    assert world.value(FILED) == 2
    # One that failed saved nothing, and the record says so.
    refused = str(uuid4())
    sign(ready, 2, part("chosen", fresh, "Odd"), as_id=refused)
    assert ready.http.get(f"/api/queue/signed/{refused}").json() == {"changes": None}


def test_a_transaction_is_in_a_signature_once(world: World, ready: Browser) -> None:
    fresh = rows(ready, "FRESH")
    again = part("chosen", [{**i, "current": "Odd"} for i in fresh], "Groceries")
    reply = sign(ready, 4, part("chosen", fresh, "Odd"), again)
    assert reply.status_code == 409 and "in it twice" in reply.json()["error"]
    assert world.value(FILED) == 0


def test_a_job_that_replaces_a_suggestion_waits_for_the_signature_or_is_seen_by_it(
    world: World, ready: Browser
) -> None:
    """A job holds the suggestions and turns a known one into a guess. The signature must wait for
    it, and then refuse. Without the lock it reads the old one and writes a guess."""
    fresh = rows(ready, "FRESH")
    suggest(world, fresh, "store", "Odd")
    with world.settings.connect(APP_ROLE) as job, ThreadPoolExecutor(1) as pool:
        job.execute("lock table category_suggestion in share row exclusive mode")
        job.execute("update category_suggestion set source = 'model'")
        pressed = pool.submit(sign, ready, 2, part("before", fresh, "Odd"))
        waits = "select count(*) from pg_locks where not granted"
        deadline = time.monotonic() + 10
        while world.value(waits) == 0 and not pressed.done() and time.monotonic() < deadline:
            time.sleep(0.02)
        job.commit()
        reply = pressed.result(timeout=20)
    assert reply.status_code == 409 and "nobody has checked" in reply.json()["error"]
    assert world.value(FILED) == 0


def test_signing_takes_its_locks_in_the_order_a_decision_does(world: World, ready: Browser) -> None:
    """Someone else decides about one of the rows at that moment. They hold the transaction and
    then need its suggestion. If a signature took these the other way round, one would fail."""
    fresh = rows(ready, "FRESH")
    suggest(world, fresh, "store", "Odd")
    with world.settings.connect(APP_ROLE) as other, ThreadPoolExecutor(1) as pool:
        other.execute("select 1 from txn where id = %s for no key update", (fresh[0]["id"],))
        pressed = pool.submit(sign, ready, 2, part("before", fresh, "Odd"))
        waits = "select count(*) from pg_locks where not granted"
        deadline = time.monotonic() + 10
        while world.value(waits) == 0 and time.monotonic() < deadline:
            time.sleep(0.02)
        other.execute(
            "update category_suggestion set status = 'rejected' where txn_id = %s",
            (fresh[0]["id"],),
        )
        other.commit()
        reply = pressed.result(timeout=20)
    assert "not what it was filed as" in reply.json()["error"]


def test_the_record_tells_nobody_about_anothers_own_change(world: World, ready: Browser) -> None:
    """A household signature is anyone's to look up. A change to a member's own data is not."""
    own = str(uuid4())
    world.conn.execute(
        "insert into proposal (id, proposed_by, agent, kind, payload, reason, status, expires_at)"
        " values (%s, %s, 'x', 'own_note', '{}', 'r', 'applied', now())",
        (own, world.owner()),
    )
    world.conn.execute(
        "with a as (insert into approval (proposal_id, decided_by, decision)"
        " values (%(id)s, %(who)s, 'approved') returning id)"
        " insert into write_log (proposal_id, approval_id, applied_by, target_table, target_id)"
        " select %(id)s, a.id, %(who)s, 'x', '1' from a",
        {"id": own, "who": world.owner()},
    )
    assert ready.http.get(f"/api/queue/signed/{own}").json() == {"changes": 1}
    ready.become(world.add_viewer())
    assert ready.http.get(f"/api/queue/signed/{own}").json() == {"changes": None}


def test_the_queue_says_which_way_of_writing_a_name_is_new(world: World, ready: Browser) -> None:
    one, two = rows(ready, "FRESH")
    assert one["unseen"] and two["unseen"]
    ready.post("/api/queue/decide", {"items": part("", [one], "Odd")["items"]})
    world.conn.execute(
        "update txn set norm_description = %s where norm_description like '<%%'", (one["label"],)
    )
    assert {i["label"]: i["unseen"] for i in rows(ready, "FRESH")} == {
        one["label"]: False,
        two["label"]: True,
    }


def test_what_the_page_sends_is_what_the_server_takes(world: World, ready: Browser) -> None:
    fresh, img = rows(ready, "FRESH"), rows(ready, "<")
    suggest(world, img, "store", "Odd")
    suggest(world, fresh, "model", "Groceries")
    queue = ready.http.get("/api/queue").json()
    untouched = signed_by_page(queue)
    assert untouched["changes"] == 1
    assert [i["id"] for one in untouched["signed"] for i in one["items"]] == [img[0]["id"]]
    both = signed_by_page(queue, **{"FRESH MART TORONTO": "Groceries"})
    reply = sign(ready, both["changes"], *both["signed"]).json()
    assert reply["changes"] == both["changes"] == 3


def test_the_page_signs_nothing_when_all_is_a_guess() -> None:
    items = [item("1", "SHOP", **GUESS), item("2", "OTHER")]
    queue = {
        "items": items,
        "choices": [],
        "first": [{"group": g, "note": ""} for g in ("SHOP", "OTHER")],
    }
    assert signed_by_page(queue) == {"signed": [], "changes": 0}
    queue["items"] = [item("1", "SHOP", **RULE), item("2", "OTHER", **GUESS)]
    assert [one["how"] for one in signed_by_page(queue)["signed"]] == ["before"]


def test_the_page_counts_a_rule_only_while_it_is_ticked() -> None:
    queue = {"items": [item("1", "SHOP")], "choices": [], "first": [{"group": "SHOP", "note": ""}]}
    rule = {"next": {"label": "", "lines": [], "values": {"pattern": "SHOP"}}}
    ticked = signed_by_page(queue, SHOP={"choice": "Food", "add": True, **rule})
    assert ticked["changes"] == 2 and ticked["signed"][0]["values"] == {"pattern": "SHOP"}
    unticked = signed_by_page(queue, SHOP={"choice": "Food", "add": False, **rule})
    assert unticked["changes"] == 1 and unticked["signed"][0]["values"] is None


def test_the_button_is_there_only_with_something_to_sign_and_a_known_record() -> None:
    source = (Path(__file__).resolve().parents[1] / "web/src/Pencil.tsx").read_text()
    assert "changes > 0 && (" in source and "disabled={busy || looking}" in source
    assert "Sign and save {plural(changes" in source and "doubt !== null ?" in source
    assert "{ signature, signed, changes }" in source


def test_a_signature_holds_only_household_changes(world: World) -> None:
    note = world.services.kinds["own_note"]
    assert isinstance(note, ProposalKind)
    with pytest.raises(ValueError, match="only household changes"):
        signature("wrong", (Signable(note, lambda *_: ""),))
