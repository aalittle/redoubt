"""Adding a person: who may, what is written, and what is refused."""

from dataclasses import replace
from typing import Any

import pytest
from household_finance.kinds import KINDS
from household_finance.spend import build_pack
from test_web import Browser, World
from test_web import owner as owner
from test_web import world as world

from redoubt.agents import Registry, RegistryError
from redoubt.approvals import ProposalKind
from redoubt.people import ADD_MEMBER


def ask(browser: Browser, name: str, role: str = "viewer") -> Any:
    return browser.post("/api/people", {"name": name, "role": role})


def members(browser: Browser) -> dict[str, str]:
    found = browser.http.get("/api/session").json()["members"]
    return {member["name"]: member["role"] for member in found}


def test_a_person_is_added_only_when_it_is_approved(world: World, owner: Browser) -> None:
    before = members(owner)
    proposal = ask(owner, "  Sam ").json()["proposal"]
    assert members(owner) == before
    (card,) = owner.http.get("/api/proposals").json()["proposals"]
    assert card["payload"] == {"name": "Sam", "role": "viewer"}
    assert owner.post(f"/api/proposals/{proposal}/approve").status_code == 200
    assert members(owner) == {**before, "Sam": "viewer"}
    logged = world.conn.execute(
        "select target_table, after from write_log where proposal_id = %s order by id", (proposal,)
    ).fetchall()
    assert logged == [("app_user", {"display_name": "Sam"}), ("membership", {"role": "viewer"})]
    assert world.value("select count(distinct household_id) from membership") == 1


def test_a_viewer_can_neither_ask_nor_approve(world: World, owner: Browser) -> None:
    waiting = ask(owner, "Eve", "owner").json()["proposal"]
    owner.become(world.add_viewer())
    assert ask(owner, "Mallory", "owner").status_code == 403
    assert owner.post(f"/api/proposals/{waiting}/approve").status_code == 403
    assert not {"Eve", "Mallory"} & set(members(owner))
    assert "only an owner may add a person" in world.blocks()


@pytest.mark.parametrize("name", ["", "   ", "x" * 61, "a\nb", "Sam\u200b", "Sam\x1b[31m"])
def test_a_name_that_can_not_be_read_is_refused(owner: Browser, name: str) -> None:
    reply = ask(owner, name)
    assert reply.status_code == 400 and "visible characters" in reply.json()["error"]


def test_a_name_that_differs_only_in_case_is_refused_also_at_approval(owner: Browser) -> None:
    first, second = (ask(owner, name).json()["proposal"] for name in ("Zoë", "ZOË"))
    assert owner.post(f"/api/proposals/{first}/approve").status_code == 200
    refused = owner.post(f"/api/proposals/{second}/approve")
    assert refused.status_code == 409 and "already a person" in refused.json()["error"]
    assert "already a person" in ask(owner, "zoë").json()["error"]
    assert "ZOË" not in members(owner)


def test_an_unknown_role_or_household_is_refused(owner: Browser) -> None:
    assert ask(owner, "Sam", "admin").status_code == 422
    more = {"name": "Sam", "role": "viewer", "household_id": "x"}
    assert owner.post("/api/people", more).status_code == 422


def test_no_pack_has_it_and_none_can_take_its_name(world: World) -> None:
    """A run gets only its pack's kinds, so a model can't propose a person."""
    assert ADD_MEMBER.name not in KINDS
    pack = build_pack(world.settings)
    assert ADD_MEMBER.name not in {kind.name for kind in pack.proposal_kinds}
    registry = Registry()
    assert registry.proposal_kinds == {ADD_MEMBER.name: ADD_MEMBER}
    fake: ProposalKind[Any] = replace(ADD_MEMBER, scope="household")
    with pytest.raises(RegistryError, match="redefines proposal kinds"):
        registry.add_pack(replace(pack, proposal_kinds=(fake,)))
