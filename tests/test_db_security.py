"""The roles and grants, tested by logging in as each real role.

Denials are checked by SQLSTATE, using psycopg's error classes. `InsufficientPrivilege` is 42501
only, so a typo in a table name (42P01) or a read-only refusal (25006) cannot pass as "denied".
"""

from collections.abc import Callable
from decimal import Decimal

import psycopg
import pytest
from conftest import ASK_ROLE, Seeded, set_identity
from psycopg import errors
from psycopg.rows import TupleRow

from redoubt.db.bootstrap import APP_ROLE, MAINT_ROLE, OWNER_ROLE
from redoubt.db.settings import SUPERUSER

Login = Callable[[str], psycopg.Connection[TupleRow]]

RUNTIME_ROLES = (APP_ROLE, ASK_ROLE, MAINT_ROLE)
RELATION_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
USER_RELATIONS = """
    select n.nspname, c.relname, c.oid
    from pg_class c join pg_namespace n on n.oid = c.relnamespace
    where c.relkind in ('r', 'v', 'm', 'f', 'p')
      and n.nspname not in ('pg_catalog', 'information_schema', 'pg_toast')
"""


def count(conn: psycopg.Connection[TupleRow], query: bytes) -> int:
    row = conn.execute(query).fetchone()
    assert row is not None
    return row[0]


def memory_seen(conn: psycopg.Connection[TupleRow]) -> set[str]:
    return {row[0] for row in conn.execute("select content from memory_entry")}


def relation_privileges(seeded: Seeded, login: Login, role: str) -> set[tuple[str, str, str]]:
    """Every privilege `role` has on every user table and view, seen from the catalog."""
    assert seeded  # the catalog query needs the seeded database's objects to exist
    conn = login(SUPERUSER)
    found: set[tuple[str, str, str]] = set()
    for schema, name, oid in conn.execute(USER_RELATIONS).fetchall():
        for privilege in RELATION_PRIVILEGES:
            row = conn.execute("select has_table_privilege(%s, %s, %s)", (role, oid, privilege))
            result = row.fetchone()
            assert result is not None
            if result[0]:
                found.add((schema, name, privilege))
    return found


def column_privileges(login: Login, role: str) -> set[tuple[str, str, str]]:
    """Column-level grants, which has_table_privilege does not show."""
    conn = login(SUPERUSER)
    rows = conn.execute(
        """
        select c.relname, a.attname, p.privilege
        from pg_class c
        join pg_namespace n on n.oid = c.relnamespace
        join pg_attribute a on a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped
        cross join unnest(array['SELECT', 'INSERT', 'UPDATE', 'REFERENCES']) as p(privilege)
        where c.relkind in ('r', 'v', 'm', 'f', 'p')
          and n.nspname not in ('pg_catalog', 'information_schema', 'pg_toast')
          and has_column_privilege(%s, c.oid, a.attnum, p.privilege)
        """,
        (role,),
    ).fetchall()
    return {(row[0], row[1], row[2]) for row in rows}


# --- Memory row-level security ---------------------------------------------------------------


def test_rows_exist_so_the_zero_row_tests_mean_something(login_rows: int, seeded: Seeded) -> None:
    assert login_rows == seeded.memory_rows


@pytest.fixture
def login_rows(as_role: Login) -> int:
    """How many memory rows exist, counted by the one role that bypasses RLS."""
    return count(as_role(MAINT_ROLE), b"select count(*) from memory_entry")


def test_app_with_membership_unset_sees_zero_memory_rows(as_role: Login, login_rows: int) -> None:
    assert login_rows > 0
    assert memory_seen(as_role(APP_ROLE)) == set()


def test_owner_with_membership_unset_sees_zero_memory_rows(as_role: Login, login_rows: int) -> None:
    # Fails if `force row level security` is removed: a table's owner skips RLS without it.
    assert login_rows > 0
    assert memory_seen(as_role(OWNER_ROLE)) == set()


def test_member_sees_own_private_and_shared_memory_only(as_role: Login, seeded: Seeded) -> None:
    conn = as_role(APP_ROLE)
    with conn.transaction():
        set_identity(conn, seeded.member_a, "spend_analyst")
        assert memory_seen(conn) == {"a private", "a shared"}
    with conn.transaction():
        set_identity(conn, seeded.member_b, "spend_analyst")
        assert memory_seen(conn) == {"b private"}


def test_identity_does_not_outlive_its_transaction(as_role: Login, seeded: Seeded) -> None:
    # A pooled connection goes to the next user with the variables at '', not unset. That must
    # read as "no rows", not raise an error from ''::uuid and not keep the last member's rows.
    conn = as_role(APP_ROLE)
    with conn.transaction():
        set_identity(conn, seeded.member_a, "spend_analyst")
        assert memory_seen(conn)
    assert memory_seen(conn) == set()


def test_app_cannot_write_memory_for_another_member(as_role: Login, seeded: Seeded) -> None:
    conn = as_role(APP_ROLE)
    with pytest.raises(errors.InsufficientPrivilege), conn.transaction():
        set_identity(conn, seeded.member_a, "spend_analyst")
        conn.execute(
            "insert into memory_entry (membership_id, agent, type, status, content)"
            " values (%s, 'spend_analyst', 'preference', 'live', 'planted')",
            (seeded.member_b,),
        )


def test_app_cannot_move_memory_to_another_member(as_role: Login, seeded: Seeded) -> None:
    conn = as_role(APP_ROLE)
    with pytest.raises(errors.InsufficientPrivilege), conn.transaction():
        set_identity(conn, seeded.member_a, "spend_analyst")
        conn.execute("update memory_entry set membership_id = %s", (seeded.member_b,))


def test_memory_log_is_scoped_to_the_member(as_role: Login, seeded: Seeded) -> None:
    conn = as_role(APP_ROLE)
    assert count(conn, b"select count(*) from memory_change") == 0
    with conn.transaction():
        set_identity(conn, seeded.member_a, "spend_analyst")
        members = {row[0] for row in conn.execute("select membership_id from memory_change")}
    assert [str(member) for member in members] == [seeded.member_a]
    assert count(as_role(OWNER_ROLE), b"select count(*) from memory_change") == 0  # forced


def test_app_cannot_log_a_change_against_another_member(as_role: Login, seeded: Seeded) -> None:
    conn = as_role(APP_ROLE)
    with pytest.raises(errors.InsufficientPrivilege), conn.transaction():
        set_identity(conn, seeded.member_a, "spend_analyst")
        row = conn.execute("select id from memory_entry limit 1").fetchone()
        assert row is not None
        conn.execute(
            "insert into memory_change (memory_id, membership_id, action)"
            " values (%s, %s, 'deleted')",
            (row[0], seeded.member_b),
        )


def test_real_data_cannot_be_relabelled_synthetic(as_role: Login) -> None:
    # Rule 7: the API route trusts this column. Rolled back, because other tests share the rows.
    conn = as_role(APP_ROLE)
    with conn.transaction():
        conn.execute("update household set data_origin = 'real'")
        with pytest.raises(errors.InsufficientPrivilege), conn.transaction():
            conn.execute("update household set data_origin = 'synthetic'")
        raise psycopg.Rollback


def test_app_cannot_relabel_by_replacing_the_household_row(as_role: Login) -> None:
    # The trigger sees updates only. In one statement this keeps every foreign key valid, because
    # they are rechecked at the end of the statement and find the same id.
    conn = as_role(APP_ROLE)
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute(
            """
            with old_row as (delete from household returning *),
                 new_row as (insert into household (id, name, data_origin, created_at)
                             select id, name, 'synthetic', created_at from old_row returning 1)
            select count(*) from new_row
            """
        )


def test_new_household_defaults_to_real(as_role: Login) -> None:
    conn = as_role(SUPERUSER)
    row = conn.execute(
        "select column_default from information_schema.columns"
        " where table_name = 'household' and column_name = 'data_origin'"
    ).fetchone()
    assert row == ("'real'::text",)


def test_app_cannot_turn_off_row_level_security(as_role: Login, seeded: Seeded) -> None:
    conn = as_role(APP_ROLE)
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute("alter table memory_entry disable row level security")
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute("drop policy own_memory on memory_entry")
    # With row_security off, Postgres refuses the query rather than returning every row.
    conn.execute("set row_security = off")
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute("select * from memory_entry")


# --- The read role: the boundary for generated SQL --------------------------------------------


def test_ask_can_read_the_views(as_role: Login, seeded: Seeded) -> None:
    conn = as_role(ASK_ROLE)
    # The superseded pending row is hidden, and cents come back as a numeric amount.
    # A list, not a set: the hidden row has the same amount as the row that replaced it.
    amounts = [row[0] for row in conn.execute("select amount from ask.transactions order by 1")]
    assert amounts == [Decimal("-12.34"), Decimal("5.00")]
    assert count(conn, b"select count(*) from ask.categories") == 1


def test_ask_cannot_read_txn(as_role: Login) -> None:
    conn = as_role(ASK_ROLE)
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute("select * from public.txn")


def test_ask_cannot_read_txn_even_with_schema_usage(seeded: Seeded, as_role: Login) -> None:
    # The schema revoke would hide a missing table-level check above. Ask the catalog directly.
    conn = as_role(SUPERUSER)
    row = conn.execute("select has_table_privilege(%s, 'public.txn', 'SELECT')", (ASK_ROLE,))
    assert row.fetchone() == (False,)
    assert seeded


def test_ask_cannot_see_public_schema(as_role: Login) -> None:
    # Fails if `revoke all on schema public from public` is removed.
    conn = as_role(SUPERUSER)
    for role in (ASK_ROLE, "public"):
        row = conn.execute("select has_schema_privilege(%s, 'public', 'USAGE')", (role,))
        assert row.fetchone() == (False,), role
    # search_path resolves nothing in public either, so the bare name is not even found.
    with pytest.raises(errors.UndefinedTable):
        as_role(ASK_ROLE).execute("select * from txn")


def test_ask_has_select_on_ask_views_and_no_other_privilege(as_role: Login, seeded: Seeded) -> None:
    # Exhaustive on purpose, so a later migration that grants too much fails here.
    assert relation_privileges(seeded, as_role, ASK_ROLE) == {
        ("ask", "transactions", "SELECT"),
        ("ask", "categories", "SELECT"),
        ("ask", "charges", "SELECT"),
        ("ask", "trips", "SELECT"),
        ("ask", "expected_charges", "SELECT"),
        ("ask", "store_matches", "SELECT"),
        ("ask", "payment_kinds", "SELECT"),
    }
    assert {table for table, _, _ in column_privileges(as_role, ASK_ROLE)} == {
        "transactions",
        "categories",
        "charges",
        "trips",
        "expected_charges",
        "store_matches",
        "payment_kinds",
    }


def test_ask_views_do_not_expose_raw_description(as_role: Login) -> None:
    conn = as_role(ASK_ROLE)
    with pytest.raises(errors.UndefinedColumn):
        conn.execute("select raw_description from ask.transactions")
    rows = conn.execute("select * from ask.transactions").fetchall()
    assert not any("RAW" in str(value) for row in rows for value in row)


def test_ask_cannot_write_even_after_turning_read_only_off(as_role: Login) -> None:
    # read-only is a default the role can change, so the grant has to be what stops the write.
    # ask.categories is a simple view, which Postgres would write through to the table.
    conn = as_role(ASK_ROLE)
    conn.execute("set default_transaction_read_only = off")
    for statement in (
        "insert into ask.categories (name) values ('planted')",
        "update ask.categories set name = 'planted'",
        "delete from ask.categories",
    ):
        with pytest.raises(errors.InsufficientPrivilege):
            conn.execute(statement.encode())


def test_ask_cannot_create_anything_even_after_turning_read_only_off(as_role: Login) -> None:
    conn = as_role(ASK_ROLE)
    conn.execute("set default_transaction_read_only = off")
    for statement in (
        "create table ask.planted (id int)",
        "create table public.planted (id int)",
        "create temp table planted (id int)",  # needs `revoke temporary` in bootstrap
        "create schema planted",
        "create view ask.planted as select 1",
        "create function ask.planted() returns int language sql as 'select 1'",
    ):
        with pytest.raises(errors.InsufficientPrivilege):
            conn.execute(statement.encode())


@pytest.mark.parametrize(
    "statement",
    [
        "select pg_read_file('/etc/passwd')",
        "copy (select 1) to program 'true'",
        "copy ask.categories to '/tmp/redoubt_planted'",
        "select lo_import('/etc/passwd')",
    ],
)
def test_ask_cannot_reach_the_server_filesystem(as_role: Login, statement: str) -> None:
    with pytest.raises(errors.InsufficientPrivilege):
        as_role(ASK_ROLE).execute(statement.encode())


def test_ask_login_settings_apply(as_role: Login) -> None:
    conn = as_role(ASK_ROLE)
    wanted = {
        "default_transaction_read_only": "on",
        "statement_timeout": "5s",
        "idle_in_transaction_session_timeout": "10s",
        "work_mem": "16MB",
        "temp_file_limit": "100MB",
        "track_activities": "off",
        "log_min_error_statement": "panic",
    }
    for name, value in wanted.items():
        assert conn.execute(f"show {name}".encode()).fetchone() == (value,), name
    # These three hold only because a superuser set them, so the role must not be able to undo them.
    for statement in (
        "set temp_file_limit = -1",
        "set track_activities = on",
        "set log_min_error_statement = 'error'",
    ):
        with pytest.raises(errors.InsufficientPrivilege):
            conn.execute(statement.encode())


def test_ask_cannot_read_another_sessions_query(as_role: Login) -> None:
    # Two members' questions can share the read role. Fails without track_activities = off.
    first = as_role(ASK_ROLE)
    first.execute("select 'a secret question' from ask.categories")
    second = as_role(ASK_ROLE)
    rows = second.execute(
        "select query from pg_stat_activity where pid = %s", (first.info.backend_pid,)
    ).fetchall()
    assert not any("secret question" in row[0] for row in rows if row[0])


@pytest.mark.parametrize(
    "statement",
    [
        "select pg_terminate_backend(1)",
        "select pg_cancel_backend(1)",
        "select pg_logical_emit_message(false, 'planted', 'planted')",
        "select pg_advisory_lock(1)",
        "select pg_try_advisory_lock(1)",
        "select lo_create(0)",
        "select lo_from_bytea(0, 'planted')",
    ],
)
def test_ask_cannot_run_functions_that_reach_outside_its_query(
    as_role: Login, statement: str
) -> None:
    conn = as_role(ASK_ROLE)
    conn.execute("set default_transaction_read_only = off")  # so the privilege is what stops it
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute(statement.encode())


def test_ask_can_still_change_its_own_login_settings_which_is_why_the_audit_exists(
    as_role: Login, seeded: Seeded
) -> None:
    # Pins a Postgres limit the design has to live with: no privilege controls this statement.
    # It is rolled back. test_db_audit.py shows the audit catches it when it is not.
    conn = as_role(ASK_ROLE)
    conn.execute("set default_transaction_read_only = off")
    with conn.transaction():
        conn.execute("alter role redoubt_ask set statement_timeout = 0")
        raise psycopg.Rollback
    assert seeded


def test_ask_connection_limit_applies(as_role: Login) -> None:
    as_role(ASK_ROLE)
    as_role(ASK_ROLE)
    with pytest.raises(psycopg.OperationalError, match="too many connections"):
        as_role(ASK_ROLE)


# --- The app role ----------------------------------------------------------------------------


def test_app_can_read_and_write_harness_and_pack_tables(as_role: Login) -> None:
    conn = as_role(APP_ROLE)
    with pytest.raises(psycopg.errors.UniqueViolation):
        # A serial column needs USAGE on its sequence. Reaching the constraint proves it worked.
        conn.execute("insert into category (name) values ('Groceries')")
    conn.execute("insert into category (name) values ('Fuel')")
    conn.execute("update category set name = 'Fuel 2' where name = 'Fuel'")
    conn.execute("delete from category where name = 'Fuel 2'")
    assert count(conn, b"select count(*) from txn") == 3
    assert count(conn, b"select count(*) from membership") == 2


def test_app_cannot_change_the_schema(as_role: Login) -> None:
    conn = as_role(APP_ROLE)
    for statement in (
        "create table public.planted (id int)",
        "create temp table planted (id int)",
        "alter table txn add column planted int",
        "drop table txn",
        "truncate txn cascade",
    ):
        with pytest.raises(errors.InsufficientPrivilege):
            conn.execute(statement.encode())


def test_app_cannot_read_or_rewrite_migration_history(as_role: Login) -> None:
    # Fails if the history table is created after the default privileges are set.
    conn = as_role(APP_ROLE)
    for statement in ("select * from schema_migrations", "delete from schema_migrations"):
        with pytest.raises(errors.InsufficientPrivilege):
            conn.execute(statement.encode())


def test_audit_logs_are_append_only_for_the_app(as_role: Login) -> None:
    conn = as_role(APP_ROLE)
    # An ordinary column on purpose. Updating the identity column `id` fails with a different
    # error before privileges are checked, which would not test the revoke.
    for table, column in (("write_log", "target_id"), ("memory_change", "action")):
        for statement in (f"delete from {table}", f"update {table} set {column} = {column}"):
            with pytest.raises(errors.InsufficientPrivilege):
                conn.execute(statement.encode())


def test_app_cannot_read_the_ask_schema(as_role: Login) -> None:
    # Not a security need today, and it keeps each role to one job.
    with pytest.raises(errors.InsufficientPrivilege):
        as_role(APP_ROLE).execute("select * from ask.transactions")


# --- The retention role ----------------------------------------------------------------------


def test_maint_has_only_the_retention_privileges(as_role: Login, seeded: Seeded) -> None:
    # Exhaustive: this role bypasses RLS, so what it can touch must stay this small.
    assert relation_privileges(seeded, as_role, MAINT_ROLE) == {
        ("public", "memory_entry", "SELECT")
    }
    writes = {
        (table, column, privilege)
        for table, column, privilege in column_privileges(as_role, MAINT_ROLE)
        if privilege != "SELECT"
    }
    assert writes == {
        ("memory_entry", "status", "UPDATE"),
        ("memory_entry", "content", "UPDATE"),
        ("memory_entry", "deleted_at", "UPDATE"),
        ("memory_change", "memory_id", "INSERT"),
        ("memory_change", "membership_id", "INSERT"),
        ("memory_change", "action", "INSERT"),
        ("memory_change", "content_sha256", "INSERT"),
    }


ERASE = "update memory_entry set content = null, status = 'deleted', deleted_at = now()"


def test_maint_can_erase_an_expired_entry_and_log_it(as_role: Login, seeded: Seeded) -> None:
    conn = as_role(MAINT_ROLE)
    with conn.transaction():
        row = conn.execute(f"{ERASE} where content = 'b expired' returning id".encode()).fetchone()
        assert row is not None
        conn.execute(
            "insert into memory_change (memory_id, membership_id, action)"
            " values (%s, %s, 'expired')",
            (row[0], seeded.member_b),
        )
        raise psycopg.Rollback  # undo, so the shared seeded rows stay as other tests expect


@pytest.mark.parametrize(
    "statement",
    [
        # An entry with no expiry: a null date must not slip past the guard.
        f"{ERASE} where content = 'b private'",
        # Rewriting text rather than erasing it: memory reaches the model's prompt.
        "update memory_entry set content = 'planted' where content = 'b expired'",
        "update memory_entry set status = 'pending' where content = 'b expired'",
        "update memory_entry set membership_id = membership_id",
    ],
)
def test_maint_can_do_nothing_but_erase(as_role: Login, statement: str) -> None:
    with pytest.raises(errors.InsufficientPrivilege):
        as_role(MAINT_ROLE).execute(statement.encode())


def test_maint_cannot_forge_the_memory_log(as_role: Login, seeded: Seeded) -> None:
    conn = as_role(MAINT_ROLE)
    row = conn.execute("select id from memory_entry limit 1").fetchone()
    assert row is not None
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute(
            "insert into memory_change (memory_id, membership_id, action)"
            " values (%s, %s, 'deleted')",
            (row[0], seeded.member_b),
        )
    with pytest.raises(errors.InsufficientPrivilege):
        conn.execute(
            "insert into memory_change (memory_id, membership_id, actor_id, action)"
            " values (%s, %s, %s, 'expired')",
            (row[0], seeded.member_b, seeded.member_a),
        )


def test_maint_cannot_read_finance_or_identity_tables(as_role: Login) -> None:
    conn = as_role(MAINT_ROLE)
    for table in ("txn", "membership", "capability_token", "schema_migrations"):
        with pytest.raises(errors.InsufficientPrivilege):
            conn.execute(f"select * from {table}".encode())


# --- Roles and ownership ---------------------------------------------------------------------


def test_only_maint_bypasses_rls_and_no_role_is_privileged(as_role: Login) -> None:
    conn = as_role(SUPERUSER)
    rows = conn.execute(
        """
        select rolname, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls
        from pg_roles where rolname in (%s, %s, %s, %s)
        """,
        (OWNER_ROLE, *RUNTIME_ROLES),
    ).fetchall()
    assert {row[0]: row[1:] for row in rows} == {
        OWNER_ROLE: (False, False, False, False, False),
        APP_ROLE: (False, False, False, False, False),
        ASK_ROLE: (False, False, False, False, False),
        MAINT_ROLE: (False, False, False, False, True),
    }


def test_no_redoubt_role_is_a_member_of_another_role(as_role: Login) -> None:
    conn = as_role(SUPERUSER)
    rows = conn.execute(
        """
        select r.rolname from pg_auth_members m join pg_roles r on r.oid = m.member
        where r.rolname in (%s, %s, %s, %s)
        """,
        (OWNER_ROLE, *RUNTIME_ROLES),
    ).fetchall()
    assert rows == []


def test_owner_owns_every_object(as_role: Login) -> None:
    # A runtime role that owned a table would skip its checks and could change its grants.
    conn = as_role(SUPERUSER)
    rows = conn.execute(
        """
        select c.relname, pg_get_userbyid(c.relowner)
        from pg_class c join pg_namespace n on n.oid = c.relnamespace
        where n.nspname in ('public', 'ask') and pg_get_userbyid(c.relowner) <> %s
        """,
        (OWNER_ROLE,),
    ).fetchall()
    assert rows == []
    row = conn.execute(
        "select pg_get_userbyid(datdba) from pg_database where datname = current_database()"
    )
    assert row.fetchone() == (OWNER_ROLE,)


def test_public_cannot_connect_or_make_temp_tables(as_role: Login) -> None:
    conn = as_role(SUPERUSER)
    for privilege in ("CONNECT", "TEMPORARY", "CREATE"):
        row = conn.execute(
            "select has_database_privilege('public', current_database(), %s)", (privilege,)
        )
        assert row.fetchone() == (False,), privilege
    for role in RUNTIME_ROLES:
        for privilege in ("TEMPORARY", "CREATE"):
            row = conn.execute(
                "select has_database_privilege(%s, current_database(), %s)", (role, privilege)
            )
            assert row.fetchone() == (False,), (role, privilege)


def test_no_extensions_beyond_the_default(as_role: Login) -> None:
    # No dblink or postgres_fdw means generated SQL has no way to open a new connection.
    conn = as_role(SUPERUSER)
    assert conn.execute("select extname from pg_extension").fetchall() == [("plpgsql",)]
