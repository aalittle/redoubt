"""Adding a person to the household. The harness's own change: the same for every pack, and no tool
of any agent can ask for it. Like every other change, it is a proposal that an owner approves.

A person is not a login (ADR 0004). Whoever is at this computer can pick any name on the page."""

import unicodedata
from collections.abc import Sequence
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, ValidationError

from redoubt.approvals import ApplyContext, ApplyError, Change, Connection, ProposalKind
from redoubt.injection import strip_controls
from redoubt.members import list_members
from redoubt.surface import SurfaceError
from redoubt.tools import Role

MAX_NAME = 60
MAY: dict[Role, str] = {
    "viewer": "look and ask, and keep notes of their own",
    "owner": "do everything you can, also approve changes and add people",
}


def _plain(name: str) -> str:
    """One visible line. A hidden character would make a second name that looks like the first."""
    name = unicodedata.normalize("NFC", name).strip()
    if name != strip_controls(name) or "\n" in name or not 1 <= len(name) <= MAX_NAME:
        raise ValueError(f"a name is 1 to {MAX_NAME} visible characters on one line")
    return name


class AddMember(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, AfterValidator(_plain)]
    role: Role


def asked_for(conn: Connection, name: str, role: Role) -> AddMember:
    """What the page's form says, or a sentence about what is wrong with it."""
    try:
        wanted = AddMember(name=name, role=role)
        check_new(conn, wanted.name)
    except ValidationError:
        raise SurfaceError(f"a name is 1 to {MAX_NAME} visible characters on one line") from None
    except ApplyError as error:
        raise SurfaceError(str(error)) from None
    return wanted


def check_new(conn: Connection, name: str) -> None:
    """Names are how people tell each other apart in the list, so two can't differ only in case."""
    if _plain(name).casefold() in {member.name.casefold() for member in list_members(conn)}:
        raise ApplyError(f"there is already a person named {_plain(name)!r}")


def _apply(conn: Connection, context: ApplyContext, payload: AddMember) -> Sequence[Change]:
    # Lock first, so two approvals at once can't both add the same name.
    conn.execute("lock table membership in share row exclusive mode")
    check_new(conn, payload.name)
    # The household of whoever approves, and never one that the payload names.
    row = conn.execute(
        "with person as (insert into app_user (display_name) values (%s) returning id)"
        " insert into membership (household_id, user_id, role)"
        " select m.household_id, person.id, %s from person, membership m where m.id = %s"
        " returning id, user_id",
        (payload.name, payload.role, context.decided_by),
    ).fetchone()
    if row is None:
        raise ApplyError("whoever approved this is no longer in the household")
    return [
        Change("app_user", str(row[1]), None, {"display_name": payload.name}),
        Change("membership", str(row[0]), None, {"role": payload.role}),
    ]


def _describe(_: Connection, payload: AddMember) -> list[tuple[str, str]]:
    return [("They can", MAY[payload.role]), ("Not a login", "anyone at this computer can pick it")]


ADD_MEMBER = ProposalKind("add_member", AddMember, "household", _apply, _describe)
