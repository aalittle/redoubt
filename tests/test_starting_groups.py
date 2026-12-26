"""The first list of categories, made on the page (#202, ADR 0051)."""

import base64
import threading
import time
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest
from household_finance.new_categories import STARTER
from household_finance.spend import build_pack
from test_model_categories import FakeProvider, answer
from test_web import (  # noqa: F401 -- a fixture is used by name
    FILE,
    IMPORT,
    Browser,
    World,
    world,
)

from redoubt.api.app import create_app
from redoubt.providers.base import ChatRequest, ChatResponse, ModelProvider, ProviderError

THREE = {**IMPORT, "data": base64.b64encode(FILE).decode()}


def page(world: World, provider: ModelProvider | None) -> Browser:  # noqa: F811
    """A new person's browser, right after their first import."""
    pack = None if provider is None else lambda: build_pack(world.settings)
    browser = Browser(create_app(replace(world.services, local=provider, pack=pack)))
    reply = browser.post("/api/import", THREE)
    assert reply.status_code == 200
    # Everything is on the page, so nothing sends them to a terminal.
    assert "redoubt category" not in str(reply.json())
    browser.reload()
    return browser


def shown(browser: Browser) -> dict[str, Any]:
    return browser.http.get("/api/starting").json()


def finished(browser: Browser) -> dict[str, Any]:
    until = time.monotonic() + 20
    while time.monotonic() < until:
        now = shown(browser)
        if now["work"]["state"] == "done":
            return now
        time.sleep(0.05)
    raise AssertionError("the model's work never ended")


def suggested(world: World, words: str = "1: Groceries\n2: Dining") -> Browser:  # noqa: F811
    browser = page(world, FakeProvider(answer(words)))
    assert browser.post("/api/starting/suggest").status_code == 200
    finished(browser)
    return browser


def save(browser: Browser, changes: dict[str, str] | None = None) -> Any:
    """What the page's Save button sends: every group in the list, as the person left it."""
    view = shown(browser)["view"]
    values = {"list": view["list"], **{f"name:{g['name']}": g["name"] for g in view["groups"]}}
    reply = browser.post("/api/forms/starting_groups", {"values": {**values, **(changes or {})}})
    if reply.status_code == 200:
        reply = browser.post(f"/api/proposals/{reply.json()['proposal']}/approve")
    return reply


def names(world: World) -> list[str]:  # noqa: F811
    rows = world.conn.execute("select name from category order by name").fetchall()
    return [row[0] for row in rows]


def test_a_new_person_gets_a_list_from_the_model_and_saves_it(world: World) -> None:  # noqa: F811
    browser = suggested(world)
    now = shown(browser)
    assert [group["name"] for group in now["view"]["groups"]] == ["Groceries", "Dining"]
    assert "FRESH MART" in now["view"]["groups"][0]["holds"]
    assert now["view"]["suggested"] is True
    assert names(world) == []  # shown, and nothing saved

    assert save(browser).status_code == 200
    assert names(world) == ["Dining", "Groceries"]
    # The names only. Where each store goes stays a guess.
    assert world.value("select count(category_id) from txn") == 0
    assert world.value("select count(*) from category_suggestion where status = 'pending'") == 3
    assert shown(browser)["view"] is None


def test_rename_join_and_drop_without_asking_the_model_again(world: World) -> None:  # noqa: F811
    provider = FakeProvider(answer("1: Groceries\n2: Dining"))
    browser = page(world, provider)
    browser.post("/api/starting/suggest")
    finished(browser)
    joined = {"name:Groceries": "Food", "into:Dining": "Groceries"}
    assert save(browser, joined).status_code == 200
    assert names(world) == ["Food"]
    assert world.value("select count(*) from category_suggestion") == 3
    assert len(provider.requests) == 1


def test_a_dropped_group_is_not_saved(world: World) -> None:  # noqa: F811
    browser = suggested(world)
    assert save(browser, {"name:Dining": ""}).status_code == 200
    assert names(world) == ["Groceries"]


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"name:Dining": " groceries "}, "two of them are called"),
        ({"name:Dining": "", "name:Groceries": ""}, "keep at least one"),
        ({"into:Dining": "Groceries", "name:Groceries": ""}, "can't be joined"),
        ({"into:Dining": "Groceries", "into:Groceries": "Dining"}, "can't be joined"),
        ({"list": "plain"}, "has changed since it was shown"),
    ],
)
def test_a_list_that_makes_no_sense_is_refused_and_saves_nothing(
    world: World,  # noqa: F811
    changes: dict[str, str],
    why: str,
) -> None:
    browser = suggested(world)
    reply = save(browser, changes)
    assert reply.status_code == 400 and why in reply.json()["error"]
    assert names(world) == []


def test_a_group_the_person_was_not_shown_is_never_saved(world: World) -> None:  # noqa: F811
    browser = suggested(world)
    values = {"list": shown(browser)["view"]["list"], "name:Groceries": "Groceries"}
    reply = browser.post("/api/forms/starting_groups", {"values": values})
    assert reply.status_code == 400 and "has changed" in reply.json()["error"]


def test_with_no_model_there_is_a_plain_list(world: World) -> None:  # noqa: F811
    browser = page(world, None)
    now = shown(browser)
    assert now["model"] is False
    assert [group["name"] for group in now["view"]["groups"]] == list(STARTER)
    assert browser.post("/api/starting/suggest").status_code == 409
    assert names(world) == []
    drop = {f"name:{name}": "" for name in STARTER if name not in ("Groceries", "Income")}
    assert save(browser, drop).status_code == 200
    assert names(world) == ["Groceries", "Income"]


def test_plain_groups_can_be_joined_too(world: World) -> None:  # noqa: F811
    browser = page(world, None)
    drop = {f"name:{name}": "" for name in STARTER if name not in ("Gas", "Transport")}
    assert save(browser, {**drop, "into:Gas": "Transport"}).status_code == 200
    assert names(world) == ["Transport"]


def test_a_model_that_cant_start_leaves_the_plain_list(world: World) -> None:  # noqa: F811
    browser = page(world, FakeProvider(ProviderError("no weights here"), ProviderError("again")))
    browser.post("/api/starting/suggest")
    now = finished(browser)
    assert now["work"]["message"].startswith("The model could not read 2 of your stores")
    assert now["view"]["list"] == "plain"
    assert save(browser).status_code == 200


class Slow(FakeProvider):
    """Waits in the middle of an answer until the test lets it go."""

    def __init__(self, *script: Any) -> None:
        super().__init__(*script)
        self.asked, self.go = threading.Event(), threading.Event()

    def chat(self, request: ChatRequest) -> ChatResponse:
        self.asked.set()
        assert self.go.wait(20)
        return super().chat(request)


@pytest.fixture
def many(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr("household_finance.batches.BATCH", 1)
    yield


def test_progress_shows_and_stopping_keeps_what_it_has(world: World, many: None) -> None:  # noqa: F811
    provider = Slow(answer("1: Groceries"), answer("1: Dining"))
    browser = page(world, provider)
    browser.post("/api/starting/suggest")
    assert provider.asked.wait(20)
    now = shown(browser)["work"]
    assert (now["state"], now["asked"], now["of"]) == ("working", 0, 2)
    assert browser.post("/api/starting/suggest").status_code == 409  # one at a time
    assert browser.post("/api/starting/stop").status_code == 200
    provider.go.set()
    now = finished(browser)
    assert now["work"]["message"] == "You stopped it. 1 store was not looked at."
    assert len(provider.requests) == 1
    assert [group["name"] for group in now["view"]["groups"]] == ["Groceries"]


def test_only_an_owner_can_start_or_stop_the_model(world: World) -> None:  # noqa: F811
    provider = FakeProvider(answer("1: Groceries\n2: Dining"))
    browser = page(world, provider)
    browser.become(world.add_viewer())
    for path in ("suggest", "stop"):
        assert browser.post(f"/api/starting/{path}").status_code == 403
    assert provider.requests == []
    assert shown(browser)["work"]["state"] == "idle"


def test_a_household_with_categories_is_not_asked(world: World) -> None:  # noqa: F811
    browser = page(world, None)
    save(browser, {f"name:{name}": "" for name in STARTER if name != "Pets"})
    assert shown(browser)["view"] is None


def test_an_answer_about_pay_does_not_count_as_a_list(world: World) -> None:  # noqa: F811
    browser = page(world, None)
    made = browser.post("/api/forms/category", {"values": {"names": "Income"}}).json()
    browser.post(f"/api/proposals/{made['proposal']}/approve")
    groups = [group["name"] for group in shown(browser)["view"]["groups"]]
    assert "Groceries" in groups and "Income" not in groups
