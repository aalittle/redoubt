"""Taking a signature back (ADR 0058), through the real server."""

import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from uuid import uuid4

import pytest
from household_finance.news import FinanceNews
from test_signature import FILED, LOGGED, part, rows, sign, suggest
from test_signature import ready as ready
from test_web import Browser, World
from test_web import owner as owner
from test_web import world as world

from redoubt.db.bootstrap import APP_ROLE
from redoubt.trace import ApprovalEvent, read_trace


def until(world: World, waiting: int) -> None:
    """Until this many wait for a lock. It gives up after a while, and the test then fails."""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if world.value("select count(*) from pg_locks where not granted") >= waiting:
            return
        time.sleep(0.02)


TXNS = (
    "select t.id, t.category_id, t.category_source, t.category_confidence, s.status, s.source"
    " from txn t left join category_suggestion s on s.txn_id = t.id order by t.id"
)
RULES = "select count(*) from rule where removed_at is null"


def last(browser: Browser) -> dict[str, Any] | None:
    return browser.http.get("/api/queue/signed").json()["last"]


def take_back(browser: Browser, one: dict[str, Any] | None) -> Any:
    assert one is not None
    body = {"signature": one["id"], "changes": one["changes"]}
    return browser.post("/api/queue/take-back", body)


@pytest.fixture
def signed(world: World, ready: Browser) -> tuple[Browser, list[Any]]:
    """Two known rows changed by hand with a rule, and one guess confirmed: 4 changes. Also how
    the rows were before."""
    fresh, img = rows(ready, "FRESH"), rows(ready, "<")
    suggest(world, fresh, "store", "Groceries")
    suggest(world, img, "model", "Odd")
    before = world.conn.execute(TXNS).fetchall()
    send = [{"id": i["id"], "current": None, "choice": "Odd"} for i in fresh]
    rule = ready.post("/api/queue/next", {"items": send}).json()["next"]["values"]
    reply = sign(ready, 4, part("chosen", fresh, "Odd", rule), part("chosen", img, "Odd"))
    assert reply.json()["changes"] == 4, reply.text
    return ready, before


def test_every_row_returns_to_what_it_was_and_each_guess_waits_again(
    world: World, signed: tuple[Browser, list[Any]]
) -> None:
    browser, before = signed
    one = last(browser)
    assert one is not None and one["changes"] == 4
    log = world.value("select count(*) from write_log")
    reply = take_back(browser, one).json()
    assert (reply["status"], reply["changes"]) == ("done", 4)
    assert world.conn.execute(TXNS).fetchall() == before
    assert world.value(RULES) == 0
    assert [i["guess"] for i in rows(browser, "<")] == [True]
    assert world.value("select count(*) from write_log") == log + 4  # added to, never edited
    assert world.value(LOGGED.format(one["id"])) == 4
    assert last(browser) is None
    events = [e for path in world.traces.glob("*/*.jsonl") for e in read_trace(path)]
    assert len([e for e in events if isinstance(e, ApprovalEvent) and e.applied]) == 3
    # Twice does nothing, and what was taken back can be signed again.
    again = take_back(browser, one)
    assert again.status_code == 409 and "no such signature" in again.json()["error"]
    assert sign(browser, 1, part("chosen", rows(browser, "<"), "Odd")).status_code == 200


def test_one_row_that_changed_since_stops_all_of_it_and_is_named(
    world: World, signed: tuple[Browser, list[Any]]
) -> None:
    browser, _ = signed
    (row,) = world.conn.execute(
        "select id::text from txn where norm_description like 'FRESH MART #1%'"
    ).fetchall()
    moved = {"id": row[0], "current": "Odd", "choice": "Groceries"}
    assert browser.post("/api/queue/decide", {"items": [moved]}).status_code == 200
    reply = take_back(browser, last(browser))
    assert reply.status_code == 409
    assert "FRESH MART #1 TORONTO of 2026-12-01 has changed since" in reply.json()["error"]
    assert world.value(FILED) == 3 and world.value(RULES) == 1


@pytest.mark.parametrize(
    "change", ["superseded_by = (select id from txn order by id limit 1)", "transfer_pair_id = id"]
)
def test_a_row_that_was_replaced_or_paired_since_stops_it(
    world: World, signed: tuple[Browser, list[Any]], change: str
) -> None:
    browser, _ = signed
    world.conn.execute(f"update txn set {change} where norm_description like '<%'".encode())
    assert "changed since" in take_back(browser, last(browser)).json()["error"]
    assert world.value(FILED) == 3


def test_a_rule_that_was_removed_since_stops_it(
    world: World, signed: tuple[Browser, list[Any]]
) -> None:
    browser, _ = signed
    world.conn.execute("update rule set removed_at = now()")
    reply = take_back(browser, last(browser))
    assert "is not in use any more" in reply.json()["error"] and world.value(FILED) == 3


def test_a_row_that_was_moved_and_moved_back_was_decided_again(
    world: World, signed: tuple[Browser, list[Any]]
) -> None:
    browser, _ = signed
    (row,) = world.conn.execute(
        "select id::text from txn where norm_description like '<%'"
    ).fetchall()
    for now, then in (("Odd", "Groceries"), ("Groceries", "Odd")):
        moved = {"id": row[0], "current": now, "choice": then}
        assert browser.post("/api/queue/decide", {"items": [moved]}).status_code == 200
    world.conn.execute("update txn set category_source = 'model' where id = %s", (row[0],))
    assert "changed since" in take_back(browser, last(browser)).json()["error"]
    assert world.value(FILED) == 3


def test_what_rested_on_it_is_no_longer_seen_before(world: World, ready: Browser) -> None:
    """One purchase of a store is confirmed, and the job then knows the store. Once that is taken
    back, nobody has decided about the other purchase."""
    one, two = rows(ready, "FRESH")
    suggest(world, [one], "model", "Odd")
    assert sign(ready, 1, part("chosen", [one], "Odd")).status_code == 200
    ready.post("/api/queue/refresh")
    assert [i["suggested"] for i in rows(ready, "FRESH")] == ["Odd"]
    assert take_back(ready, last(ready)).status_code == 200
    now = {i["id"]: (i["suggested"], i["guess"]) for i in rows(ready, "FRESH")}
    assert now == {one["id"]: ("Odd", True), two["id"]: (None, False)}
    assert "not what it was filed" in sign(ready, 1, part("before", [two], "Odd")).json()["error"]


def test_only_what_the_signature_closed_waits_again(world: World, ready: Browser) -> None:
    img = rows(ready, "<")
    suggest(world, img, "model", "Groceries")
    ready.post("/api/queue/reject", {"ids": [img[0]["id"]]})
    # Closed at another time, by something else.
    world.conn.execute("update category_suggestion set status = 'corrected'")
    assert sign(ready, 1, part("chosen", img, "Odd")).status_code == 200
    assert take_back(ready, last(ready)).status_code == 200
    assert [i["suggested"] for i in rows(ready, "<")] == [None]


def test_a_suggestion_by_a_rule_that_is_gone_does_not_wait_again(
    world: World, ready: Browser
) -> None:
    img = rows(ready, "<")
    world.conn.execute(
        "insert into rule (pattern, match_kind, category_id)"
        " select 'IMG', 'contains', id from category where name = 'Odd'"
    )
    ready.post("/api/queue/refresh")
    assert [i["suggested"] for i in rows(ready, "<")] == ["Odd"]
    assert sign(ready, 1, part("before", img, "Odd")).status_code == 200
    world.conn.execute("update rule set removed_at = now()")
    assert take_back(ready, last(ready)).status_code == 200
    assert [i["suggested"] for i in rows(ready, "<")] == [None]


def test_what_the_rule_suggested_goes_with_it(
    world: World, signed: tuple[Browser, list[Any]]
) -> None:
    browser, _ = signed
    spare = world.value(
        "insert into txn (account_id, posted_on, amount_cents, status, raw_description,"
        " norm_description, import_batch, dedupe_key) select account_id, posted_on, -100, status,"
        " 'x', 'FRESH MART #9 TORONTO', import_batch, 'spare' from txn limit 1 returning id::text"
    )
    browser.post("/api/queue/refresh")
    assert [i["source"] for i in rows(browser, "FRESH") if i["id"] == spare] == ["rule"]
    assert take_back(browser, last(browser)).status_code == 200
    assert [i["suggested"] for i in rows(browser, "FRESH") if i["id"] == spare] == [None]


def test_a_row_that_had_a_category_before_is_not_guessed_at(world: World, ready: Browser) -> None:
    """No page sends this. The log does not hold all that was stored with the first category."""
    img = rows(ready, "<")
    ready.post("/api/queue/decide", {"items": part("", img, "Groceries")["items"]})
    again = [{**one, "current": "Groceries"} for one in img]
    assert sign(ready, 1, part("chosen", again, "Odd")).status_code == 200
    assert "had a category before" in take_back(ready, last(ready)).json()["error"]


def test_two_at_once_take_it_back_once(world: World, signed: tuple[Browser, list[Any]]) -> None:
    browser, _ = signed
    one = last(browser)
    assert one is not None
    with world.settings.connect(APP_ROLE) as other, ThreadPoolExecutor(2) as pool:
        other.execute("select 1 from proposal where id = %s for update", (one["id"],))
        pressed = [pool.submit(take_back, browser, one) for _ in range(2)]
        until(world, 2)
        other.commit()
        replies = [reply.result(timeout=20) for reply in pressed]
    assert sorted(reply.status_code for reply in replies) == [200, 409]
    assert "no such signature" in "".join(reply.text for reply in replies)


def test_taking_back_waits_for_a_decision_about_the_same_row(
    world: World, signed: tuple[Browser, list[Any]]
) -> None:
    """The other one holds a transaction and then needs its suggestion. The other way round, one
    of the two would fail."""
    browser, _ = signed
    with world.settings.connect(APP_ROLE) as other, ThreadPoolExecutor(1) as pool:
        other.execute("select 1 from txn where norm_description like '<%' for no key update")
        pressed = pool.submit(take_back, browser, last(browser))
        until(world, 1)
        other.execute("update category_suggestion set confidence = confidence")
        other.commit()
        assert pressed.result(timeout=20).status_code == 200


def test_taking_back_waits_for_a_job_that_is_adding_suggestions(
    world: World, signed: tuple[Browser, list[Any]]
) -> None:
    """The job has read that the store is known, and has not saved that yet."""
    browser, _ = signed
    with world.settings.connect(APP_ROLE) as job, ThreadPoolExecutor(1) as pool:
        job.execute("lock table category_suggestion in share row exclusive mode")
        pressed = pool.submit(take_back, browser, last(browser))
        until(world, 1)
        assert not pressed.done()
        job.commit()
        assert pressed.result(timeout=20).status_code == 200


def test_a_viewer_can_not_take_it_back(world: World, signed: tuple[Browser, list[Any]]) -> None:
    browser, _ = signed
    one = last(browser)
    browser.become(world.add_viewer())
    reply = take_back(browser, one)
    assert reply.status_code == 403 and "only an owner may take" in reply.json()["error"]
    assert world.value(FILED) == 3 and last(browser) == one


def test_only_a_signature_can_be_taken_back(world: World, ready: Browser) -> None:
    items = part("", rows(ready, "FRESH"), "Odd")["items"]
    assert ready.post("/api/queue/decide", {"items": items}).status_code == 200
    assert last(ready) is None
    other = world.value("select id::text from proposal where kind = 'set_category'")
    for wrong in (other, str(uuid4())):
        reply = take_back(ready, {"id": wrong, "changes": 2})
        assert reply.status_code == 409 and "no such signature" in reply.json()["error"]
    assert world.value(FILED) == 2


def test_another_number_than_was_shown_is_refused(
    world: World, signed: tuple[Browser, list[Any]]
) -> None:
    browser, _ = signed
    one = last(browser)
    assert one is not None
    reply = take_back(browser, {**one, "changes": 3})
    assert reply.status_code == 409 and "not the 3 shown" in reply.json()["error"]
    assert world.value(FILED) == 3


def test_the_other_owner_hears_that_it_was_taken_back(
    world: World, signed: tuple[Browser, list[Any]]
) -> None:
    browser, _ = signed
    started = world.value("select now()")
    take_back(browser, last(browser))
    news = FinanceNews().since(world.conn, uuid4(), started, started)
    assert [one.label for one in news] == ["3 transactions were returned to no category"]
