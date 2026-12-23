"""Database fixtures. Tests log in as the real runtime roles, never through SET ROLE.

SET ROLE from a superuser would skip the role's login settings and its connection limit, so a
test could pass against a setup that does not hold for a real login.

Roles belong to the whole Postgres server, so these tests create and use the real redoubt_* roles
there, with the passwords in `.env`. Databases are throwaway, always named redoubt_test_*.
"""

import os
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import TupleRow

from redoubt.db.bootstrap import APP_ROLE, MAINT_ROLE, OWNER_ROLE, bootstrap
from redoubt.db.migrate import run_migrations
from redoubt.db.packs import PackDb, discover_packs
from redoubt.db.settings import SUPERUSER, DbSettings, SettingsError, load_settings

TEST_DATABASE_PREFIX = "redoubt_test_"
ASK_ROLE = "redoubt_ask"
TEST_RUN_LOCK = 0x7E57  # any number, the same for every run


@pytest.fixture(scope="session")
def base_settings() -> Iterator[DbSettings]:
    """Settings for a reachable server, or a skip that says why.

    Set REDOUBT_REQUIRE_DB=1 to turn the skip into a failure, so that an environment which is
    meant to run these security tests cannot pass by quietly not running them.
    """
    settings = load_settings()
    try:
        for role in (SUPERUSER, OWNER_ROLE, APP_ROLE, MAINT_ROLE, ASK_ROLE):
            settings.password_for(role)
        lock = settings.connect(SUPERUSER, database="postgres", autocommit=True)
    except (SettingsError, psycopg.OperationalError) as error:
        message = f"database tests need Postgres and .env: {error}"
        if os.environ.get("REDOUBT_REQUIRE_DB"):
            pytest.fail(message)
        pytest.skip(message)
    # Roles belong to the whole server, so two test runs on one server would reset each other's
    # passwords and use up the read role's two connections. The second one stops, and says so (#40).
    with lock:
        row = lock.execute("select pg_try_advisory_lock(%s)", (TEST_RUN_LOCK,)).fetchone()
        if row != (True,):
            pytest.exit("another test run is using this Postgres; wait, or use another", 1)
        yield settings


def drop_database(settings: DbSettings, name: str) -> None:
    assert name.startswith(TEST_DATABASE_PREFIX), f"refusing to drop {name}"
    with settings.connect(SUPERUSER, database="postgres", autocommit=True) as conn:
        conn.execute(
            sql.SQL("drop database if exists {} with (force)").format(sql.Identifier(name))
        )


@pytest.fixture
def fresh_settings(base_settings: DbSettings) -> Iterator[DbSettings]:
    """Settings naming a database that does not exist yet, removed after the test."""
    name = f"{TEST_DATABASE_PREFIX}{uuid.uuid4().hex[:12]}"
    yield replace(base_settings, database=name)
    drop_database(base_settings, name)


@pytest.fixture
def packs() -> list[PackDb]:
    return discover_packs()


@pytest.fixture
def built_settings(fresh_settings: DbSettings, packs: list[PackDb]) -> DbSettings:
    """A database with roles and migrations applied, and no rows."""
    bootstrap(fresh_settings, packs)
    run_migrations(fresh_settings, packs)
    return fresh_settings


@dataclass(frozen=True)
class Seeded:
    settings: DbSettings
    member_a: str
    member_b: str
    memory_rows: int


@pytest.fixture(scope="module")
def seeded(base_settings: DbSettings) -> Iterator[Seeded]:
    """A built database with synthetic rows, written through redoubt_app like the real app."""
    name = f"{TEST_DATABASE_PREFIX}{uuid.uuid4().hex[:12]}"
    settings = replace(base_settings, database=name)
    packs = discover_packs()
    try:  # setup can fail too, and the database must not outlive the run either way
        bootstrap(settings, packs)
        run_migrations(settings, packs)
        with settings.connect(APP_ROLE, autocommit=True) as conn:
            member_a, member_b = _seed_people(conn)
            _seed_finance(conn, member_a)
            memory_rows = _seed_memory(conn, member_a, member_b)
        yield Seeded(settings, member_a, member_b, memory_rows)
    finally:
        drop_database(base_settings, name)


def _one(conn: psycopg.Connection[TupleRow], query: bytes, *params: object) -> str:
    row = conn.execute(query, params).fetchone()
    assert row is not None
    return str(row[0])


def _seed_people(conn: psycopg.Connection[TupleRow]) -> tuple[str, str]:
    household = _one(
        conn,
        b"insert into household (name, data_origin) values ('Test', 'synthetic') returning id",
    )
    members: list[str] = []
    for person in ("A", "B"):
        user = _one(conn, b"insert into app_user (display_name) values (%s) returning id", person)
        members.append(
            _one(
                conn,
                b"insert into membership (household_id, user_id, role)"
                b" values (%s, %s, 'owner') returning id",
                household,
                user,
            )
        )
    return members[0], members[1]


def _seed_finance(conn: psycopg.Connection[TupleRow], member: str) -> None:
    household = _one(conn, b"select id from household")
    account = _one(
        conn,
        b"insert into account (household_id, name, kind)"
        b" values (%s, 'Visa ...0000', 'credit') returning id",
        household,
    )
    category = _one(conn, b"insert into category (name) values ('Groceries') returning id")
    batch = _one(
        conn,
        b"insert into import_batch"
        b" (imported_by, file_sha256, profile, rows_seen, rows_added, rows_superseded)"
        b" values (%s, 'x', 'test', 3, 3, 1) returning id",
        member,
    )
    add_txn = (
        b"insert into txn (account_id, posted_on, amount_cents, status, raw_description,"
        b" norm_description, category_id, import_batch, dedupe_key, superseded_by)"
        b" values (%s, '2026-01-02', %s, %s, %s, %s, %s, %s, %s, %s) returning id"
    )
    posted = _one(
        conn, add_txn, account, -1234, "posted", "RAW SECRET", "grocer", category, batch, "1", None
    )
    _one(conn, add_txn, account, 500, "posted", "RAW REFUND", "refund", category, batch, "2", None)
    _one(
        conn,
        add_txn,
        account,
        -1234,
        "pending",
        "RAW PEND",
        "pending",
        category,
        batch,
        "3",
        posted,
    )


def _seed_memory(conn: psycopg.Connection[TupleRow], member_a: str, member_b: str) -> int:
    past = "2020-01-01"
    rows = [
        (member_a, "spend_analyst", "a private", None),
        (member_a, "categorizer", "a other agent", None),
        (member_a, None, "a shared", None),
        (member_b, "spend_analyst", "b private", None),
        (member_b, "categorizer", "b expired", past),  # for the retention job
    ]
    for member, agent, content, expires_at in rows:
        with conn.transaction():
            set_identity(conn, member, agent or "spend_analyst")
            row = conn.execute(
                "insert into memory_entry (membership_id, agent, type, status, content, expires_at)"
                " values (%s, %s, 'preference', 'live', %s, %s) returning id",
                (member, agent, content, expires_at),
            ).fetchone()
            assert row is not None
            conn.execute(
                "insert into memory_change (memory_id, membership_id, action, content_sha256)"
                " values (%s, %s, 'proposed', 'hash')",
                (row[0], member),
            )
    return len(rows)


def set_identity(conn: psycopg.Connection[TupleRow], member: str, agent: str) -> None:
    """Transaction-local, the way section 8 of the design says the harness must do it."""
    conn.execute("select set_config('app.membership_id', %s, true)", (member,))
    conn.execute("select set_config('app.agent', %s, true)", (agent,))


@pytest.fixture
def as_role(seeded: Seeded) -> Iterator[Callable[[str], psycopg.Connection[TupleRow]]]:
    """Log in to the seeded database as a role. Connections close at the end of the test."""
    opened: list[psycopg.Connection[TupleRow]] = []

    def login(role: str) -> psycopg.Connection[TupleRow]:
        conn = seeded.settings.connect(role, autocommit=True)
        opened.append(conn)
        return conn

    yield login
    for conn in opened:
        conn.close()
    _wait_for_read_role_sessions_to_end(seeded.settings)


def _wait_for_read_role_sessions_to_end(settings: DbSettings) -> None:
    """A server process outlives its closed connection by a moment, and still counts against the
    read role's connection limit. Without this wait the next test can fail on the limit.
    """
    with settings.connect(SUPERUSER, autocommit=True) as conn:
        for _ in range(500):
            row = conn.execute(
                "select count(*) from pg_stat_activity where usename = %s", (ASK_ROLE,)
            ).fetchone()
            if row == (0,):
                return
            time.sleep(0.01)
    pytest.fail(f"{ASK_ROLE} still has open sessions; another process may be using the role")
