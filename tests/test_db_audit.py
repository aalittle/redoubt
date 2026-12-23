"""The audit refuses state that bootstrap and migrations do not fix by themselves.

Each case plants one piece of stray state the way an attacker or a careless hand would, then
checks the audit names it. The clean database must pass first, or these would prove nothing.
"""

import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from conftest import ASK_ROLE
from psycopg import sql

from redoubt.cli import main
from redoubt.db import command as command_module
from redoubt.db.audit import AuditError, audit_database
from redoubt.db.bootstrap import APP_ROLE, OWNER_ROLE, bootstrap
from redoubt.db.migrate import run_migrations
from redoubt.db.packs import PackDb
from redoubt.db.settings import SUPERUSER, DbSettings


def run_as(settings: DbSettings, role: str, statement: str) -> None:
    with settings.connect(role, autocommit=True) as conn:
        if role == ASK_ROLE:
            conn.execute("set default_transaction_read_only = off")  # it may do this to itself
        conn.execute(statement.format(db=settings.database).encode())


def test_a_clean_database_passes(built_settings: DbSettings, packs: list[PackDb]) -> None:
    audit_database(built_settings, packs)


@pytest.mark.parametrize(
    ("role", "statement", "expected"),
    [
        # Table, schema and sequence grants.
        (OWNER_ROLE, "grant select on txn to redoubt_ask", "redoubt_ask has SELECT on public.txn"),
        (
            OWNER_ROLE,
            "grant select (jti) on capability_token to redoubt_ask",
            "redoubt_ask has SELECT on public.capability_token",
        ),
        (
            OWNER_ROLE,
            "grant insert on ask.categories to redoubt_ask",
            "redoubt_ask has INSERT on ask.categories",
        ),
        (OWNER_ROLE, "grant select on txn to public", "public has SELECT on public.txn"),
        (OWNER_ROLE, "grant usage on schema public to redoubt_ask", "redoubt_ask has USAGE"),
        (OWNER_ROLE, "grant usage on schema ask to public", "public has USAGE on schema ask"),
        (OWNER_ROLE, "grant create on schema ask to redoubt_ask", "redoubt_ask has CREATE"),
        (OWNER_ROLE, "grant create on schema public to redoubt_app", "redoubt_app has CREATE"),
        (
            OWNER_ROLE,
            "grant select on schema_migrations to redoubt_app",
            "redoubt_app has SELECT on public.schema_migrations",
        ),
        (
            OWNER_ROLE,
            "grant delete on write_log to redoubt_app",
            "redoubt_app has DELETE on public.write_log",
        ),
        (
            OWNER_ROLE,
            "grant delete on household to redoubt_app",
            "redoubt_app has DELETE on public.household",
        ),
        (OWNER_ROLE, "grant truncate on txn to redoubt_app", "redoubt_app has TRUNCATE"),
        # What was shown is what gets applied (ADR 0014).
        (
            OWNER_ROLE,
            "grant update (payload) on proposal to redoubt_app",
            "redoubt_app has UPDATE on proposal columns ['payload', 'status']",
        ),
        (
            OWNER_ROLE,
            "grant delete on proposal to redoubt_app",
            "redoubt_app has DELETE on public.proposal",
        ),
        (
            OWNER_ROLE,
            "grant update (decision) on approval to redoubt_app",
            "redoubt_app has UPDATE on public.approval",
        ),
        (OWNER_ROLE, "grant select on ask.transactions to redoubt_app", "redoubt_app has SELECT"),
        (OWNER_ROLE, "grant select on txn to redoubt_maint", "redoubt_maint has SELECT"),
        (
            OWNER_ROLE,
            "grant update (type) on memory_entry to redoubt_maint",
            "redoubt_maint has UPDATE on memory_entry columns",
        ),
        (
            OWNER_ROLE,
            "grant insert (actor_id) on memory_change to redoubt_maint",
            "redoubt_maint has INSERT on memory_change columns",
        ),
        (OWNER_ROLE, "grant update on category_id_seq to redoubt_app", "on sequence category_id"),
        (OWNER_ROLE, "grant usage on category_id_seq to redoubt_ask", "on sequence category_id"),
        # Default privileges, which grant on objects that do not exist yet.
        (
            OWNER_ROLE,
            "alter default privileges for role redoubt_owner grant select on tables to redoubt_ask",
            "default privilege: SELECT to redoubt_ask",
        ),
        (
            OWNER_ROLE,
            "alter default privileges for role redoubt_owner in schema ask"
            " grant insert on tables to redoubt_ask",
            "default privilege: INSERT to redoubt_ask",
        ),
        # Schemas and ownership.
        (OWNER_ROLE, "create schema redoubt_owner", "unexpected schema redoubt_owner"),
        (
            SUPERUSER,
            "create schema planted authorization redoubt_ask",
            "redoubt_ask owns schema planted",
        ),
        # Stored settings, applied at login before any of our code runs.
        (
            SUPERUSER,
            "alter role redoubt_app in database {db} set app.membership_id = 'x'",
            "stored settings for redoubt_app",
        ),
        (
            ASK_ROLE,
            "alter role redoubt_ask in database {db} set default_transaction_read_only = off",
            "stored settings for redoubt_ask",
        ),
        (
            OWNER_ROLE,
            "alter database {db} set work_mem = '1GB'",
            "stored settings for every role",
        ),
        (
            SUPERUSER,
            "alter database {db} set app.membership_id = 'x'",
            "stored settings for every role",
        ),
        # Row-level security, which redoubt_owner could switch off.
        (OWNER_ROLE, "alter table memory_entry no force row level security", "memory_entry"),
        (OWNER_ROLE, "alter table memory_entry disable row level security", "memory_entry"),
        (OWNER_ROLE, "alter table memory_change no force row level security", "memory_change"),
        (OWNER_ROLE, "create policy planted on memory_entry using (true)", "policies"),
        (OWNER_ROLE, "drop policy own_memory on memory_entry", "policies"),
        (OWNER_ROLE, "alter policy own_memory on memory_entry using (true)", "policies"),
        (OWNER_ROLE, "alter policy own_memory on memory_entry to redoubt_owner", "policies"),
        (
            OWNER_ROLE,
            "drop policy own_memory on memory_entry;"
            " create policy own_memory on memory_entry using (true)",
            "policies",
        ),
        # Triggers.
        (OWNER_ROLE, "alter table household disable trigger household_data_origin", "not enabled"),
        (
            OWNER_ROLE,
            "alter table memory_entry enable replica trigger memory_entry_maint_guard",
            "not enabled",
        ),
        (OWNER_ROLE, "drop trigger household_data_origin on household", "missing or changed"),
        # Ways around RLS and the grants that hold no privilege of their own.
        (
            OWNER_ROLE,
            "create table evil (like memory_entry); alter table memory_entry inherit evil",
            "unexpected inheritance link",
        ),
        (
            OWNER_ROLE,
            "create table copied (content text);"
            " create rule planted as on insert to memory_entry"
            " do also insert into copied values (new.content)",
            "unexpected rule",
        ),
        (
            OWNER_ROLE,
            "create function ask.planted() returns bigint language sql security definer"
            " as 'select count(*) from public.txn'",
            "unexpected SECURITY DEFINER function",
        ),
        (SUPERUSER, "create extension dblink", "unexpected extension"),
        (SUPERUSER, "select lo_create(0)", "unexpected large object"),
        (OWNER_ROLE, "create publication planted", "unexpected publication"),
        # Grant options, and a role the audit has never heard of.
        (
            OWNER_ROLE,
            "grant select on ask.categories to redoubt_ask with grant option",
            "may pass on its grant",
        ),
        # Database and functions.
        (SUPERUSER, "grant temporary on database {db} to public", "TEMPORARY on the database"),
        (
            SUPERUSER,
            "grant temporary on database {db} to redoubt_ask",
            "redoubt_ask has TEMPORARY on the database",
        ),
        (
            SUPERUSER,
            "grant create on database {db} to redoubt_ask",
            "redoubt_ask has CREATE on the database",
        ),
        (SUPERUSER, "grant create on database {db} to public", "CREATE on the database"),
        (
            SUPERUSER,
            "grant execute on function pg_terminate_backend(integer, bigint) to public",
            "can run pg_terminate_backend",
        ),
        (
            SUPERUSER,
            "grant execute on function pg_read_file(text) to redoubt_ask",
            "redoubt_ask was given pg_read_file(text)",
        ),
        (
            OWNER_ROLE,
            "alter view ask.transactions reset (security_barrier)",
            "ask.transactions has no security_barrier",
        ),
    ],
)
def test_audit_refuses_stray_state(
    built_settings: DbSettings, packs: list[PackDb], role: str, statement: str, expected: str
) -> None:
    run_as(built_settings, role, statement)
    with pytest.raises(AuditError) as caught:
        audit_database(built_settings, packs)
    assert any(expected in problem for problem in caught.value.problems), caught.value.problems


def test_stray_state_from_before_the_first_migration_is_caught(
    fresh_settings: DbSettings, packs: list[PackDb]
) -> None:
    # The reviewer's attack: plant before setup, then let setup report success.
    bootstrap(fresh_settings, packs)
    run_as(fresh_settings, SUPERUSER, "grant usage on schema public to redoubt_ask")
    run_as(
        fresh_settings,
        OWNER_ROLE,
        "alter default privileges for role redoubt_owner grant select on tables to redoubt_ask",
    )
    run_migrations(fresh_settings, packs)
    with pytest.raises(AuditError) as caught:
        audit_database(fresh_settings, packs)
    assert any("public.txn" in problem for problem in caught.value.problems)


def test_cli_migrate_stops_with_an_error_on_stray_state(
    built_settings: DbSettings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("REDOUBT_DATABASE", built_settings.database)
    assert main(["db", "migrate"]) == 0
    run_as(built_settings, OWNER_ROLE, "grant select on txn to redoubt_ask")
    assert main(["db", "migrate"]) == 1
    assert "redoubt_ask has SELECT on public.txn" in capsys.readouterr().err


@pytest.fixture
def restore_real_roles(built_settings: DbSettings, packs: list[PackDb]) -> Iterator[None]:
    """These roles are server-wide, so put them back even when a test fails."""
    yield
    bootstrap(built_settings, packs)


def test_read_role_changing_its_own_settings_is_caught_and_repaired(
    built_settings: DbSettings, packs: list[PackDb], restore_real_roles: None
) -> None:
    # A role can always do this to itself. See test_ask_can_still_change_its_own_login_settings.
    run_as(
        built_settings, ASK_ROLE, "alter role redoubt_ask set default_transaction_read_only = off"
    )
    with pytest.raises(AuditError, match="unexpected login settings"):
        audit_database(built_settings, packs)
    assert "set default_transaction_read_only on role redoubt_ask" in bootstrap(
        built_settings, packs
    )
    audit_database(built_settings, packs)


def test_role_changing_its_own_password_is_repaired(
    built_settings: DbSettings, packs: list[PackDb], restore_real_roles: None
) -> None:
    with built_settings.connect(APP_ROLE, autocommit=True) as conn:
        conn.execute(
            sql.SQL("alter role {} password {}").format(
                sql.Identifier(APP_ROLE), sql.Literal("planted-by-the-role")
            )
        )
    assert f"changed password of role {APP_ROLE}" in bootstrap(built_settings, packs)
    built_settings.connect(APP_ROLE).close()


def test_stray_member_of_a_role_is_caught(built_settings: DbSettings, packs: list[PackDb]) -> None:
    stray = "redoubt_test_stray_member"
    with built_settings.connect(SUPERUSER, autocommit=True) as conn:
        conn.execute(sql.SQL("create role {}").format(sql.Identifier(stray)))
        try:
            conn.execute(sql.SQL("grant redoubt_owner to {}").format(sql.Identifier(stray)))
            with pytest.raises(AuditError, match=f"{stray} is a member of role redoubt_owner"):
                audit_database(built_settings, packs)
        finally:
            conn.execute(sql.SQL("drop role {}").format(sql.Identifier(stray)))


def test_a_stored_search_path_cannot_blind_the_audit(
    built_settings: DbSettings, packs: list[PackDb]
) -> None:
    # Shadows the catalog table and function the audit reads, ahead of pg_catalog at login.
    with built_settings.connect(SUPERUSER, autocommit=True) as conn:
        conn.execute(
            sql.SQL(
                "alter role redoubt_owner in database {} set search_path = public, pg_catalog"
            ).format(sql.Identifier(built_settings.database))
        )
    run_as(
        built_settings,
        OWNER_ROLE,
        "create view public.pg_db_role_setting as select * from pg_catalog.pg_db_role_setting"
        " where false;"
        " create function public.has_any_column_privilege(text, oid, text) returns boolean"
        " language sql as 'select false';"
        " grant select on txn to redoubt_ask",
    )
    with pytest.raises(AuditError) as caught:
        audit_database(built_settings, packs)
    problems = caught.value.problems
    assert any("redoubt_ask has SELECT on public.txn" in problem for problem in problems)
    assert any("stored settings for redoubt_owner" in problem for problem in problems)


def test_a_role_unknown_to_the_audit_is_caught(
    built_settings: DbSettings, packs: list[PackDb]
) -> None:
    stray = "redoubt_test_stray_grantee"
    with built_settings.connect(SUPERUSER, autocommit=True) as conn:
        conn.execute(sql.SQL("create role {}").format(sql.Identifier(stray)))
        try:
            conn.execute(sql.SQL("grant select on txn to {}").format(sql.Identifier(stray)))
            with pytest.raises(AuditError, match=f"unknown role {stray}"):
                audit_database(built_settings, packs)
        finally:
            conn.execute(sql.SQL("drop owned by {}").format(sql.Identifier(stray)))
            conn.execute(sql.SQL("drop role {}").format(sql.Identifier(stray)))


def test_owner_cannot_hand_a_table_to_a_runtime_role(built_settings: DbSettings) -> None:
    # A role can only give away an object to a role it is a member of.
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        run_as(built_settings, OWNER_ROLE, "alter table txn owner to redoubt_app")


def test_a_parameter_grant_is_caught(built_settings: DbSettings, packs: list[PackDb]) -> None:
    # Apart from the list above, because this grant is server-wide and must be undone. A role that
    # can set session_replication_role can stop triggers firing, including the guards.
    parameter = "session_replication_role"
    run_as(built_settings, SUPERUSER, f"grant set on parameter {parameter} to redoubt_app")
    try:
        with pytest.raises(AuditError, match="unexpected parameter grant"):
            audit_database(built_settings, packs)
    finally:
        run_as(built_settings, SUPERUSER, f"revoke set on parameter {parameter} from redoubt_app")


def test_a_changed_database_stops_ask_and_web_before_they_start(
    built_settings: DbSettings,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("REDOUBT_DATABASE", built_settings.database)
    monkeypatch.setenv("REDOUBT_TRACE_DIR", str(tmp_path))
    stray = "redoubt_ask has SELECT on public.txn"
    with built_settings.connect(OWNER_ROLE, autocommit=True) as conn:
        conn.execute("grant select on txn to redoubt_ask")
    for command in (["ask", "groceries in October"], ["web", "--port", "9000"]):
        assert main(command) == 1
        printed = capsys.readouterr().err
        assert stray in printed and "redoubt db setup" in printed
    traces = [path.read_text() for path in tmp_path.glob("*/*.jsonl")]
    assert len(traces) == 2 and all(stray in trace for trace in traces)


def test_a_check_that_cannot_run_stops_them_too(
    built_settings: DbSettings,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("REDOUBT_DATABASE", built_settings.database)
    monkeypatch.setenv("REDOUBT_TRACE_DIR", str(tmp_path))

    def no_login(*_: object) -> None:
        raise psycopg.OperationalError("password authentication failed\nfor redoubt_owner")

    monkeypatch.setattr(command_module, "audit_database", no_login)
    for command in (["ask", "groceries in October"], ["web", "--port", "9000"]):
        assert main(command) == 1
        assert "password authentication failed for redoubt_owner" in capsys.readouterr().err
    traces = [path.read_text() for path in tmp_path.glob("*/*.jsonl")]
    assert len(traces) == 2 and all("could not check the database" in trace for trace in traces)


def test_a_second_test_run_on_the_same_server_stops(base_settings: DbSettings) -> None:
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-k", "test_a_clean_database", __file__],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=Path(__file__).parents[1],
    )
    assert run.returncode == 1 and "another test run is using this Postgres" in run.stdout
