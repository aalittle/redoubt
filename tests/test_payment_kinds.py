"""What regular payments are for: suggested by a (fake) model, approved by a person, and counted
together on the screen."""

from datetime import date
from typing import Any

import pytest
from fakes import FakeProvider, answer
from household_finance.categorize import CategorizeError, propose
from household_finance.kinds import KINDS
from household_finance.payment_kinds import PAYMENT_KINDS, SetPaymentKind, kind_of, stored_kinds
from household_finance.record import FinanceRecord
from household_finance.screens import PaymentKindForm
from household_finance.spend import build_pack
from household_finance.suggest_payments import Suggested, suggest_payments
from test_model_categories import World
from test_model_categories import world as world
from test_regular import TODAY, buy, listed, months, opened, screen

from redoubt.approvals import approve, list_pending, reject
from redoubt.cli import main
from redoubt.members import find_member
from redoubt.surface import SurfaceError


@pytest.fixture
def filled(world: World) -> World:
    buy(world, "STREAMLY", *months("18.99", 8, 12))
    buy(world, "CINEVAULT #1", *months("16.00", 8, 12))
    buy(world, "GYM", *months("40.00", 8, 12))
    buy(world, "OLD GYM", *months("30.00", 2, 6))
    buy(world, "CORNER BAKERY", (date(2026, 12, 20), "8.00"))
    return world


def suggest(world: World, *script: Any) -> Suggested:
    world.pack = build_pack(world.settings, today=lambda: TODAY)
    world.provider = FakeProvider(*script)
    return suggest_payments(
        world.conn, world.owner, world.root, world.pack, world.provider, b"m" * 32
    )


def put(world: World, store: str, kind: str) -> str:
    """Through the form and an approval, as on the page."""
    draft = PaymentKindForm().draft(world.conn, {"store": store, "kind": kind})
    made = propose(
        world.conn,
        world.owner,
        world.root,
        draft.kind,
        draft.payload,
        "r",
        "t",
        draft.affected_rows,
    )
    outcome = approve(world.conn, KINDS, made, world.owner.id, world.root)
    assert outcome.status == "done", outcome.message
    return outcome.message


def in_use(world: World) -> dict[str, str]:
    return {one.store: one.kind for one in stored_kinds(world.conn)}


def test_each_answer_waits_for_a_yes(filled: World) -> None:
    # Only what is paid now is asked about, by name.
    found = suggest(filled, answer("1: video\n2: Gym and fitness\n3: Video"))
    assert found.looked_at == 3
    assert [(store, kind) for store, kind, _ in found.proposals] == [
        ("cinevault", "Video"),
        ("gym", "Gym and fitness"),
        ("streamly", "Video"),
    ]
    (request,) = filled.provider.requests
    sent = "".join(m.model_dump_json() for m in request.messages)
    assert not request.tools and "OLD GYM" not in sent and "18.99" not in sent
    assert in_use(filled) == {}
    for _, _, proposal in found.proposals:
        assert approve(filled.conn, KINDS, proposal, filled.owner.id, filled.root).status == "done"
    assert in_use(filled) == {"cinevault": "Video", "gym": "Gym and fitness", "streamly": "Video"}


def test_an_answer_that_is_not_in_the_list_is_dropped(filled: World) -> None:
    found = suggest(filled, answer("1: Cancel this one\n2: none\n3: Video\n3: Music\n9: Loan"))
    assert found.proposals == [] and found.job.unsure == 3


def test_what_was_decided_or_waits_is_not_asked_again(filled: World) -> None:
    put(filled, "gym", "Gym and fitness")
    first = suggest(filled, answer("1: Music\n2: none"))  # cinevault, streamly
    ((store, kind, proposal),) = first.proposals
    assert (store, kind) == ("cinevault", "Music")
    assert suggest(filled, answer("1: none")).looked_at == 1  # it waits
    assert reject(filled.conn, KINDS, proposal, filled.owner.id, filled.root).status == "done"
    # Asked again after a no, but the same answer isn't suggested twice.
    assert suggest(filled, answer("1: Music\n2: none")).proposals == []
    assert [kind for _, kind, _ in suggest(filled, answer("1: Video")).proposals] == ["Video"]


def test_only_an_owner_may_ask(filled: World) -> None:
    filled.owner = find_member(filled.conn, "vic")
    with pytest.raises(CategorizeError, match="owner"):
        suggest(filled)


def test_the_screen_names_what_is_paid_for_twice(filled: World) -> None:
    before = opened(filled)
    assert "More than one for the same thing" not in listed(before)
    assert any(limit.startswith("3 of these payments have no kind") for limit in before["limits"])
    for store, kind in (("streamly", "Video"), ("CINEVAULT #1", "Video"), ("old gym", "Video")):
        put(filled, store, kind)
    put(filled, "gym", "Gym and fitness")
    view = opened(filled)
    assert view["headline"] == before["headline"]  # no total changes
    # The one that stopped is not counted.
    (row,) = listed(view)["More than one for the same thing"].values()
    assert (row["label"], row["value"]) == ("Video: 2 payments", "$419.88 a year")
    assert row["details"] == ["STREAMLY, $227.88; CINEVAULT, $192.00."]
    assert listed(view)["Every month"]["GYM"]["details"][0].startswith("Gym and fitness.")
    assert not any("no kind" in limit for limit in view["limits"])


def test_a_kind_follows_its_store_when_two_names_are_matched(filled: World) -> None:
    put(filled, "streamly", "Video")
    put(filled, "cinevault", "Music")
    payload = {"name": "streamly", "store": "cinevault"}
    made = propose(filled.conn, filled.owner, filled.root, "match_stores", payload, "r", "t", 1)
    assert approve(filled.conn, KINDS, made, filled.owner.id, filled.root).status == "done"
    assert kind_of(stored_kinds(filled.conn), "cinevault") == "Music"  # the newest
    put(filled, "cinevault", "Video")  # takes the place of both
    assert in_use(filled) == {"cinevault": "Video"}
    put(filled, "cinevault", "Nothing")
    assert stored_kinds(filled.conn) == []


def test_it_can_be_changed_and_taken_back(filled: World) -> None:
    put(filled, "gym", "Loan")
    put(filled, "gym", "Gym and fitness")
    assert in_use(filled) == {"gym": "Gym and fitness"}
    (taught,) = FinanceRecord().read(filled.conn).taught
    assert taught.label == "GYM is Gym and fitness" and taught.form == PaymentKindForm.name
    put(filled, taught.values["store"], taught.values["kind"])
    assert FinanceRecord().read(filled.conn).taught == []
    for store, kind, why in (
        ("gym", "Nothing", "has no kind"),
        ("gym", "Yoga", "there is no kind"),
        ("nowhere", "Loan", "no store called"),
    ):
        with pytest.raises(SurfaceError, match=why):
            PaymentKindForm().draft(filled.conn, {"store": store, "kind": kind})


def test_a_card_that_is_out_of_date_changes_nothing(filled: World) -> None:
    payload = SetPaymentKind(store="gym", was=None, kind="Loan").model_dump()
    late = propose(filled.conn, filled.owner, filled.root, "set_payment_kind", payload, "r", "t", 1)
    put(filled, "gym", "Gym and fitness")
    outcome = approve(filled.conn, KINDS, late, filled.owner.id, filled.root)
    assert outcome.status != "done" and in_use(filled) == {"gym": "Gym and fitness"}


def test_the_list_is_shown_when_the_kinds_can_not_be_read(filled: World) -> None:
    one = screen(filled)
    answers = {q.id: one.run(q.reading.sql or "") for q in one.questions()}
    view = one.draw({**answers, "kinds": None})
    assert view.headline.startswith("3 regular payments")
    assert "could not be read" in view.limits[0]


def test_the_commands(
    filled: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def run(*args: str, code: int = 0) -> str:
        capsys.readouterr()
        assert main([*args, "--as", "ann"]) == code
        said = capsys.readouterr()
        return said.out + said.err

    assert "No payment has a kind yet." in run("payments", "list")
    run("approve", run("payments", "set", "GYM", "gym and fitness").split()[-1])
    assert run("payments", "list") == "Gym and fitness: GYM\n"
    assert "is Gym and fitness already" in run("payments", "set", "GYM", PAYMENT_KINDS[8], code=1)
    run("approve", run("payments", "clear", "GYM").split()[-1])
    assert in_use(filled) == {}

    monkeypatch.setattr(
        "household_finance.suggest_payments.model_tools",
        lambda: (
            build_pack(filled.settings, today=lambda: TODAY),
            FakeProvider(answer("1: Video\n2: none\n3: Video")),
            b"m" * 32,
        ),
    )
    out = run("payments", "suggest")
    assert "STREAMLY: Video" in out and "1 it could not place" in out
    assert len(list_pending(filled.conn, KINDS, filled.owner.id)) == 2
