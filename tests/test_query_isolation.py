"""Every test here goes through run_generated_sql, the production entry point.

Denials are checked by SQLSTATE where it matters, so a test cannot pass because of a typo or
because some other control refused first. Tests that depend on one control say which, and the PR
records what happened when each control was removed by hand.
"""

import json
import os
import select
import subprocess
import sys
import textwrap
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import psycopg
import pytest
from conftest import ASK_ROLE, Seeded
from psycopg import sql
from psycopg.rows import TupleRow
from psycopg_pool import ConnectionPool

from redoubt.db.bootstrap import APP_ROLE
from redoubt.db.settings import SUPERUSER
from redoubt.query_isolation import (
    MAX_RESULT_BYTES,
    MAX_ROWS,
    MAX_VALUE_CHARS,
    QueryError,
    QueryRejected,
    QueryResult,
    QueryTimedOut,
    QueryUnavailable,
    WrongRoleError,
    open_read_pool,
    run_generated_sql,
)

Pool = ConnectionPool[psycopg.Connection[TupleRow]]


@pytest.fixture
def pool(seeded: Seeded) -> Iterator[Pool]:
    with open_read_pool(seeded.settings, ASK_ROLE) as read_pool:
        yield read_pool


def pool_with_login_options(seeded: Seeded, options: str) -> Pool:
    """A pool like open_read_pool's, whose connections start with these server settings."""
    settings = seeded.settings
    return ConnectionPool(
        min_size=1,
        max_size=1,
        open=False,
        kwargs={
            "host": settings.host,
            "port": settings.port,
            "dbname": settings.database,
            "user": ASK_ROLE,
            "password": settings.password_for(ASK_ROLE),
            "client_encoding": "UTF8",
            "options": options,
        },
    )


def ask(pool: Pool, generated_sql: str) -> QueryResult:
    return run_generated_sql(pool, ASK_ROLE, generated_sql)


def scalar(pool: Pool, generated_sql: str) -> str | None:
    result = ask(pool, generated_sql)
    assert len(result.rows) == 1
    return result.rows[0][0]


def rejected(pool: Pool, generated_sql: str) -> QueryRejected:
    with pytest.raises(QueryRejected) as caught:
        ask(pool, generated_sql)
    return caught.value


def superuser_scalar(seeded: Seeded, query: bytes) -> Any:
    with seeded.settings.connect(SUPERUSER, autocommit=True) as conn:
        row = conn.execute(query).fetchone()
        assert row is not None
        return row[0]


# --- One statement only ------------------------------------------------------------------------


@pytest.mark.parametrize("generated_sql", ["select 1; select 2", "select 1; commit; select 2"])
def test_two_statements_are_rejected(pool: Pool, generated_sql: str) -> None:
    # The wrap alone makes these a syntax error, whatever the protocol. See the next test.
    error = rejected(pool, generated_sql)
    assert (error.sqlstate, error.blocked) == ("42601", "query")


def notification_delivered(seeded: Seeded, pool: Pool, generated_sql: str) -> tuple[bool, str]:
    """Run the SQL while listening, and report whether its pg_notify survived, plus any error.

    NOTIFY is delivered on COMMIT and dropped on ROLLBACK, so it shows how a transaction ended.
    The grants stop any other write a read-only query might make, so nothing else can show this.
    """
    with seeded.settings.connect(SUPERUSER, autocommit=True) as listener:
        listener.execute("listen redoubt_test_channel")
        message = ""
        try:
            ask(pool, generated_sql)
        except QueryRejected as error:
            message = str(error)
        ready, _, _ = select.select([listener.fileno()], [], [], 1.0)
        if ready:
            listener.pgconn.consume_input()
        return listener.pgconn.notifies() is not None, message


def test_escaping_the_wrap_cannot_run_a_second_statement(seeded: Seeded, pool: Pool) -> None:
    # Once wrapped, this text is valid SQL: four statements, one of them COMMIT. The error alone
    # would prove nothing, because the named cursor refuses several statements too, but only after
    # the probe has run them. What shows that prepare=True held is that nothing was committed.
    delivered, message = notification_delivered(
        seeded,
        pool,
        "select 1) as a; select pg_notify('redoubt_test_channel', 'committed'); commit; "
        "select * from (select 2",
    )
    assert not delivered
    assert "multiple commands" in message


def test_generated_sql_cannot_reach_alter_role(pool: Pool) -> None:
    # A role can always run ALTER ROLE on itself, and no privilege stops it (technical-design §2).
    # So the only thing keeping this from generated SQL is the wrap and the protocol. No COMMIT in
    # these texts, so that a broken control cannot store a setting on the shared role.
    change = f"alter role {ASK_ROLE} set work_mem = '1MB'"
    assert rejected(pool, change).sqlstate == "42601"
    escaped = rejected(pool, f"select 1) as a; {change}; select * from (select 2")
    assert "multiple commands" in str(escaped)


def test_inner_semicolon_in_a_string_is_not_a_statement_break(pool: Pool) -> None:
    assert scalar(pool, "select 'a; b'") == "a; b"


# --- Trailing `;` and comments (issue #8 comment; found in the R7B spike) -----------------------


@pytest.mark.parametrize(
    "generated_sql",
    [
        "select 7;",
        "select 7 ;;  ;",
        "select 7;\r\n",
        "select 7\r\n;\r\n",
        "select 7 -- a comment",
        "select 7 -- a comment\r\n",
        "select 7 -- with a parenthesis )",
        "select 7; -- a comment after the semicolon",
        "select 7; /* a block comment */",
        "select 7; /* nested /* block */ comment */ -- and another\n",
        "select 7 /* ; */ ;",
        "select 7 -- ends in a semicolon;",
        "select\r\n  7\r\n",
    ],
)
def test_trailing_terminators_and_comments_are_handled(pool: Pool, generated_sql: str) -> None:
    assert scalar(pool, generated_sql) == "7"


@pytest.mark.parametrize(
    ("generated_sql", "expected"),
    [
        ("select ';'", ";"),
        ("select ';';", ";"),
        ("select '-- not a comment;'", "-- not a comment;"),
        ("select 'it''s; fine';", "it's; fine"),
        (r"select E'a\';b';", "a';b"),
        ("select $$a;$$;", "a;"),
        ("select $tag$a$$;$tag$;", "a$$;"),
        ('select 1 as "a;" ;', "1"),
    ],
)
def test_semicolons_inside_literals_are_kept(pool: Pool, generated_sql: str, expected: str) -> None:
    assert scalar(pool, generated_sql) == expected


@pytest.mark.parametrize("generated_sql", ["", "   ", ";", "-- only a comment", "/* unclosed"])
def test_no_statement_is_rejected(pool: Pool, generated_sql: str) -> None:
    assert rejected(pool, generated_sql).sqlstate == "42601"


def test_nul_byte_cannot_cut_off_the_limit(pool: Pool) -> None:
    # libpq stops at a NUL. Without the check, this reaches the server as a complete query that
    # has lost the wrap's limit, and returns 600 rows.
    text = "select generate_series(1, 600)) as a\x00"
    error = rejected(pool, text)
    assert (error.sqlstate, error.blocked) == (None, "query")
    assert "NUL" in str(error)


def test_very_long_sql_is_rejected_before_any_parsing(pool: Pool) -> None:
    # A shape that makes the semicolon scan slow, so the cap is felt in time as well as size.
    text = "select 1 " + " ".join(f"$a{n}$" for n in range(20_000))
    started = time.monotonic()
    error = rejected(pool, text)
    assert (error.sqlstate, error.blocked) == (None, "limit")
    assert "longer than" in str(error)
    assert time.monotonic() - started < 1


def test_invalid_unicode_is_rejected(pool: Pool) -> None:
    assert rejected(pool, "select '\ud800'").sqlstate is None


# --- Placeholders --------------------------------------------------------------------------------


def test_like_with_percent_signs_works(pool: Pool) -> None:
    # psycopg would raise on '%g' before reaching Postgres if it looked for placeholders.
    result = ask(pool, "select description from ask.transactions where description like '%o%'")
    assert result.rows
    assert all("o" in (row[0] or "") for row in result.rows)
    assert scalar(pool, "select 'a%sb%%c'") == "a%sb%%c"


# --- Timeout -------------------------------------------------------------------------------------


def assert_cancelled_by_client_timer(pool: Pool, generated_sql: str) -> None:
    started = time.monotonic()
    with pytest.raises(QueryTimedOut) as caught:
        ask(pool, generated_sql)
    elapsed = time.monotonic() - started
    assert (caught.value.source, caught.value.blocked) == ("client_timer", "limit")
    # Under 5.9: the socket is shut at 6, and this is meant to show the cancel did the work.
    assert 4.5 < elapsed < 5.9, f"cancelled after {elapsed:.1f} s"


def test_client_timer_cancels_with_server_timeout_disabled_first(seeded: Seeded) -> None:
    # The login option turns the server's timer off before any statement starts, so the server's
    # timer cannot be what stops this. The first assertion proves it really is off.
    with pool_with_login_options(seeded, "-c statement_timeout=0") as no_server_timeout:
        assert scalar(no_server_timeout, "select current_setting('statement_timeout')") == "0"
        assert_cancelled_by_client_timer(no_server_timeout, "select pg_sleep(30)")


def test_client_timer_survives_sql_that_disables_the_server_timeout(pool: Pool) -> None:
    # The attack, through the normal pool: the first FETCH turns the server timeout off, and it is
    # a new statement with no timeout that sleeps in the second FETCH.
    assert_cancelled_by_client_timer(
        pool,
        """
        select set_config('statement_timeout', '0', true),
               pg_sleep(case when n = 1 then 0 else 30 end)
        from generate_series(1, 2) as n
        """,
    )


def test_call_returns_even_if_the_query_ignores_the_cancel(seeded: Seeded, pool: Pool) -> None:
    # libxml2 does not check for cancel, so with this much input the server stays busy after the
    # timer has fired. The harness must get its thread back anyway.
    pid = int(scalar(pool, "select pg_backend_pid()") or 0)
    document = "<r>" + "<a/>" * 1500 + "</r>"
    started = time.monotonic()
    with pytest.raises(QueryTimedOut) as caught:
        ask(pool, f"select xpath('count(//a[count(//a[count(//a)>0])>0])', '{document}'::xml)")
    elapsed = time.monotonic() - started

    def backend_alive() -> bool:
        check = b"select count(*) from pg_stat_activity where pid = %d" % pid
        return superuser_scalar(seeded, check) == 1

    # If the backend had already ended, the cancel did the work, and this would not test the hard
    # stop. On much faster hardware that is what this line reports: raise the 1500.
    still_busy = backend_alive()
    assert caught.value.source == "client_timer"
    assert elapsed < 7.5
    assert still_busy
    assert scalar(pool, "select 1") == "1"  # a new connection, in the role's second slot

    # Wait it out: this backend ignores termination too, and would make the teardown's
    # DROP DATABASE fail.
    deadline = time.monotonic() + 120
    while backend_alive() and time.monotonic() < deadline:
        time.sleep(0.5)


def test_timer_covers_the_whole_query_not_each_row(pool: Pool) -> None:
    # Each FETCH is quick, so a per-statement timer would let this run for 30 seconds.
    assert_cancelled_by_client_timer(
        pool, "select pg_sleep(0.1)::text, n from generate_series(1, 300) as n"
    )


def test_server_timeout_is_reported_as_the_server_s(seeded: Seeded) -> None:
    # The server fires first here, and the trace can tell the two timers apart.
    with pool_with_login_options(seeded, "-c statement_timeout=500") as short_server_timeout:
        started = time.monotonic()
        with pytest.raises(QueryTimedOut) as caught:
            ask(short_server_timeout, "select pg_sleep(30)")
    assert (caught.value.source, caught.value.blocked) == ("server_timeout", "limit")
    assert time.monotonic() - started < 3


def test_connection_after_a_timeout_is_replaced_and_works(pool: Pool) -> None:
    before = scalar(pool, "select pg_backend_pid()")
    assert_cancelled_by_client_timer(
        pool,
        """
        select set_config('statement_timeout', '0', true),
               pg_sleep(case when n = 1 then 0 else 30 end)
        from generate_series(1, 2) as n
        """,
    )
    assert scalar(pool, "select 1") == "1"
    assert scalar(pool, "select pg_backend_pid()") != before


# --- Rollback, DISCARD ALL -----------------------------------------------------------------------


def test_set_config_is_gone_in_the_next_query_on_the_same_connection(pool: Pool) -> None:
    pid = scalar(pool, "select pg_backend_pid()")
    default = scalar(pool, "select current_setting('work_mem')")
    assert default != "1234kB"
    assert (
        scalar(pool, "select set_config('work_mem', '1234kB', false)") == "1234kB"
    )  # it took effect
    assert scalar(pool, "select current_setting('work_mem')") == default
    # On a replacement connection the setting would be gone anyway, and this would prove nothing.
    assert scalar(pool, "select pg_backend_pid()") == pid


def test_discard_all_clears_session_state_that_survived_the_rollback(pool: Pool) -> None:
    # Planted by the test, not by generated SQL, and this is the one test here that touches the
    # connection directly. Advisory locks are revoked and psycopg's rollback drops prepared
    # statements, so we know of no SQL that makes state only DISCARD ALL clears. This shows the
    # second line of defence works for when someone finds some.
    conn = pool.getconn()
    conn.autocommit = True
    conn.execute("set work_mem = '1234kB'")  # a session SET, outside any transaction
    conn.autocommit = False
    pool.putconn(conn)
    pid = scalar(pool, "select pg_backend_pid()")  # this call's cleanup is what should clear it
    assert scalar(pool, "select current_setting('work_mem')") != "1234kB"
    assert scalar(pool, "select pg_backend_pid()") == pid


def test_prepared_statements_do_not_build_up(pool: Pool) -> None:
    # Different text each time, because psycopg would reuse one prepared statement for the same
    # text, and the count would stay at 1 even if nothing were being dropped.
    for number in range(3):
        count = scalar(pool, f"select count(*) + {number} from pg_prepared_statements")
        assert count == str(1 + number)  # 1 is this query's own probe


def test_the_same_text_can_run_again_after_discard_all(pool: Pool) -> None:
    # The prepared statement is dropped on the server. psycopg has to notice, or the second run
    # would ask for a statement that no longer exists.
    for _ in range(3):
        assert scalar(pool, "select 'same text'") == "same text"


def test_transaction_ends_in_rollback_not_commit(seeded: Seeded, pool: Pool) -> None:
    delivered, message = notification_delivered(
        seeded, pool, "select pg_notify('redoubt_test_channel', 'committed')::text"
    )
    assert message == ""  # the notify ran without error
    assert not delivered


def test_rollback_also_happens_after_an_error(pool: Pool) -> None:
    pid = scalar(pool, "select pg_backend_pid()")
    rejected(pool, "select 1/0")
    assert scalar(pool, "select 1") == "1"
    assert scalar(pool, "select pg_backend_pid()") == pid  # a plain error keeps the connection


def test_transaction_is_read_only_even_if_the_role_default_is_off(seeded: Seeded) -> None:
    with pool_with_login_options(
        seeded, "-c default_transaction_read_only=off"
    ) as read_write_default:
        assert scalar(read_write_default, "select current_setting('transaction_read_only')") == "on"


def test_read_only_cannot_be_turned_off_from_inside(pool: Pool) -> None:
    error = rejected(pool, "select set_config('transaction_read_only', 'off', true)")
    assert error.sqlstate == "25001"


def test_connection_killed_mid_query_is_reported_and_replaced(seeded: Seeded, pool: Pool) -> None:
    # From outside, because the read role can no longer call pg_terminate_backend.
    pid = scalar(pool, "select pg_backend_pid()")

    def kill() -> None:
        with seeded.settings.connect(SUPERUSER, autocommit=True) as admin:
            admin.execute("select pg_terminate_backend(%s)", (int(pid or 0),))

    killer = threading.Timer(0.5, kill)
    killer.start()
    with pytest.raises(QueryUnavailable):
        ask(pool, "select pg_sleep(4)")
    killer.join()
    assert scalar(pool, "select pg_backend_pid()") != pid


# --- Read role only ------------------------------------------------------------------------------


def test_a_harness_role_name_is_refused(seeded: Seeded) -> None:
    with open_read_pool(seeded.settings, APP_ROLE) as app_pool, pytest.raises(WrongRoleError):
        run_generated_sql(app_pool, APP_ROLE, "select 1")


def test_connection_must_really_be_the_named_role(seeded: Seeded) -> None:
    # The app role's pool, described as the read role: a wiring bug that must fail closed.
    with open_read_pool(seeded.settings, APP_ROLE) as app_pool, pytest.raises(WrongRoleError):
        run_generated_sql(app_pool, ASK_ROLE, "select count(*) from memory_entry")


def test_a_privileged_read_role_is_refused(seeded: Seeded) -> None:
    # A name check cannot catch this one: a pack names a role that can do more than read.
    role = f"redoubt_test_{uuid.uuid4().hex[:12]}"
    password = uuid.uuid4().hex
    identifier = sql.Identifier(role)
    settings = seeded.settings
    with settings.connect(SUPERUSER, autocommit=True) as admin:
        admin.execute(
            sql.SQL("create role {} login createdb password {}").format(
                identifier, sql.Literal(password)
            )
        )
        admin.execute(
            sql.SQL("grant connect on database {} to {}").format(
                sql.Identifier(settings.database), identifier
            )
        )
        try:
            login = replace(
                settings, secrets={**settings.secrets, f"{role.upper()}_PASSWORD": password}
            )
            with open_read_pool(login, role) as privileged, pytest.raises(WrongRoleError):
                run_generated_sql(privileged, role, "select 1")
        finally:
            admin.execute(
                sql.SQL("revoke connect on database {} from {}").format(
                    sql.Identifier(settings.database), identifier
                )
            )
            admin.execute(sql.SQL("drop role {}").format(identifier))


def test_wrong_role_error_is_not_a_query_error() -> None:
    # The agent loop feeds QueryError back to the model, which must not see wiring problems.
    assert not issubclass(WrongRoleError, QueryError)


# --- Size limits ---------------------------------------------------------------------------------


def test_hundred_million_rows_returns_501_and_is_marked(pool: Pool) -> None:
    result = ask(pool, "select generate_series(1, 100000000)")
    assert len(result.rows) == MAX_ROWS == 501
    assert result.row_limit_reached
    assert result.truncated
    assert result.rows[0] == ("1",)


def test_small_result_is_not_marked(pool: Pool) -> None:
    result = ask(pool, "select generate_series(1, 500)")
    assert len(result.rows) == 500
    assert not result.truncated


def test_escaping_the_wrap_cannot_remove_the_limit(pool: Pool) -> None:
    # Still one statement, with a second FROM item opened to balance the parentheses. The wrap's
    # limit still applies at the top level, or the alias list makes it an error.
    with pytest.raises(QueryRejected):
        ask(pool, "select generate_series(1, 600)) as a, (select 1 as x")
    with pytest.raises(QueryRejected):
        ask(pool, "select 1) as a limit 600 --")
    # A zero-column first item keeps the alias list happy, so this one runs. The limit still holds.
    result = ask(pool, "select) as a, (select generate_series(1, 600)")
    assert len(result.rows) == MAX_ROWS
    assert result.row_limit_reached


def test_long_value_is_cut_and_marked(pool: Pool) -> None:
    result = ask(pool, f"select repeat('x', {MAX_VALUE_CHARS + 1}), 'short'")
    assert result.rows[0][0] == "x" * MAX_VALUE_CHARS
    assert result.rows[0][1] == "short"
    assert result.cut_values == ((0, 0),)
    assert result.truncated


def test_value_at_the_limit_is_not_marked(pool: Pool) -> None:
    result = ask(pool, f"select repeat('x', {MAX_VALUE_CHARS})")
    assert result.rows[0][0] == "x" * MAX_VALUE_CHARS
    assert not result.truncated


def test_cap_counts_characters_not_bytes(pool: Pool) -> None:
    result = ask(pool, f"select repeat('é', {MAX_VALUE_CHARS})")
    assert result.rows[0][0] == "é" * MAX_VALUE_CHARS
    assert not result.truncated


def test_result_is_cut_at_one_megabyte_and_marked(pool: Pool) -> None:
    # 501 rows of 1,000 ASCII characters would be 2 columns x 501 KB, so the budget stops first.
    result = ask(
        pool,
        f"select repeat('x', {MAX_VALUE_CHARS}), repeat('y', {MAX_VALUE_CHARS}), "
        "generate_series(1, 100000000)",
    )
    total = sum(len((value or "").encode()) for row in result.rows for value in row)
    assert total <= MAX_RESULT_BYTES
    assert total > MAX_RESULT_BYTES * 0.9  # it stopped because of the budget, not for other reasons
    assert result.byte_limit_reached
    assert not result.row_limit_reached
    assert result.truncated


def test_multibyte_text_counts_in_bytes_against_the_budget(pool: Pool) -> None:
    result = ask(pool, f"select repeat('é', {MAX_VALUE_CHARS}), generate_series(1, 100000000)")
    total = sum(len((value or "").encode()) for row in result.rows for value in row)
    assert total <= MAX_RESULT_BYTES
    assert result.byte_limit_reached


def test_one_row_over_the_budget_returns_no_rows_and_no_stale_cut_marks(pool: Pool) -> None:
    columns = ", ".join(f"x c{n}" for n in range(1, 1100))
    result = ask(pool, f"select {columns} from (select repeat('x', {MAX_VALUE_CHARS + 1}) x) t")
    assert result.rows == ()
    assert result.byte_limit_reached
    assert result.cut_values == ()


def test_error_text_is_capped(pool: Pool) -> None:
    # The server quotes the bad value back, so the SQL controls the size of the error message.
    error = rejected(pool, f"select repeat('x', {MAX_VALUE_CHARS * 100})::int")
    assert len(str(error)) < MAX_VALUE_CHARS * 2
    assert "truncated" in str(error)


# Source text rather than a function, because it has to run inside the child process.
#
# On Linux, ru_maxrss survives exec: a child can start with its parent's peak already counted, so
# growth below pytest's own peak reads as zero. VmHWM ("high water mark") belongs to the memory of
# the program now running, which exec replaces. macOS has no /proc, but does not inherit ru_maxrss.
PEAK_MEMORY = textwrap.dedent(
    """
    import resource, sys

    def peak_memory():  # bytes
        if sys.platform == "darwin":
            return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        with open("/proc/self/status") as status:
            for line in status:
                if line.startswith("VmHWM:"):
                    return int(line.split()[1]) * 1024  # the file says kB and means 1024 bytes
        raise RuntimeError("no VmHWM in /proc/self/status")
    """
)

MEMORY_SCRIPT = PEAK_MEMORY + textwrap.dedent(
    """
    import json
    from redoubt.db.settings import load_settings
    from redoubt.query_isolation import QueryRejected, open_read_pool, run_generated_sql

    with open_read_pool(load_settings(), sys.argv[1]) as pool:
        run_generated_sql(pool, sys.argv[1], "select 1")  # everything imported and connected
        before = peak_memory()
        try:
            result = run_generated_sql(pool, sys.argv[1], sys.argv[2])
            rows, cut = len(result.rows), len(result.cut_values)
        except QueryRejected:
            rows, cut = -1, -1
        after = peak_memory()
    print(json.dumps({"growth": after - before, "rows": rows, "cut": cut}))
    """
)


def memory_growth(seeded: Seeded, generated_sql: str) -> dict[str, int]:
    # A new process each time: the high-water mark only ever rises, so measuring in this process
    # would show no growth after any earlier test had used the memory, and pass for that reason.
    completed = subprocess.run(
        [sys.executable, "-c", MEMORY_SCRIPT, ASK_ROLE, generated_sql],
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "REDOUBT_DATABASE": seeded.settings.database},
        check=True,
    )
    return json.loads(completed.stdout)


MEMORY_ALLOWANCE = 20_000_000  # bytes: well above the 1 MB result, far below what is being tested


class MemoryGrew(AssertionError):
    """Its own type so that an xfail can expect this failure and no other."""


def check_memory_is_bounded(measured: dict[str, int]) -> None:
    if measured["growth"] >= MEMORY_ALLOWANCE:
        raise MemoryGrew(f"grew by {measured['growth']:,} bytes, allowed {MEMORY_ALLOWANCE:,}")


def test_memory_measurement_ignores_the_parent_process() -> None:
    # The tests below are only as good as peak_memory. The parent here is a separate process, so
    # that its 300 MB does not become pytest's own peak.
    child = PEAK_MEMORY + textwrap.dedent(
        """
        before = peak_memory()
        block = b"x" * 50_000_000
        print(peak_memory() - before)
        """
    )
    parent = textwrap.dedent(
        """
        import subprocess, sys
        block = b"x" * 300_000_000
        subprocess.run([sys.executable, "-c", sys.argv[1]], check=True)
        """
    )
    completed = subprocess.run(
        [sys.executable, "-c", parent, child],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert 45_000_000 < int(completed.stdout) < 60_000_000


def test_many_rows_do_not_grow_memory(seeded: Seeded) -> None:
    # Without the limit and the server-side cursor this would download rows until the timer fired.
    # With only the limit gone, the row count or the timer fails it: the byte budget bounds memory.
    measured = memory_growth(seeded, "select generate_series(1, 100000000)")
    assert measured["rows"] == MAX_ROWS
    check_memory_is_bounded(measured)


def test_wide_rows_do_not_grow_memory(seeded: Seeded) -> None:
    # 501 rows of 200 KB is about 100 MB, even with every value already cut to size. Only the
    # server-side cursor and the byte budget keep this out of memory: psycopg's default cursor
    # would download all of it during execute().
    columns = ", ".join(f"repeat('x', {MAX_VALUE_CHARS}) as c{n}" for n in range(200))
    measured = memory_growth(seeded, f"select {columns} from generate_series(1, 501)")
    assert measured["rows"] < MAX_ROWS  # the budget stopped it
    check_memory_is_bounded(measured)


def test_huge_value_does_not_grow_memory(seeded: Seeded) -> None:
    # 100 MB in one value. Cutting it in Python after the download would show up here.
    measured = memory_growth(seeded, "select repeat('x', 100000000)")
    assert measured["cut"] == 1
    check_memory_is_bounded(measured)


@pytest.mark.xfail(
    raises=MemoryGrew, strict=True, reason="libpq holds the whole server error; see #36"
)
def test_error_with_a_huge_value_does_not_grow_memory(seeded: Seeded) -> None:
    # A known hole, kept visible. strict=True makes this test fail, as a reminder to remove the
    # xfail, on the day the memory really is bounded. raises= keeps any other failure, such as a
    # missing database, from counting as the expected one.
    measured = memory_growth(seeded, "select repeat('x', 50000000)::int")
    assert measured["rows"] == -1  # rejected, as expected
    check_memory_is_bounded(measured)


# --- What the read role can reach, through the wrap ----------------------------------------------


@pytest.mark.parametrize("table", ["memory_entry", "capability_token", "txn", "public.txn"])
def test_private_tables_are_denied(pool: Pool, table: str) -> None:
    # 42501 means a permission refusal. 42P01 (no such table) would mean the search path hid it.
    name = table if "." in table else f"public.{table}"
    error = rejected(pool, f"select * from {name}")
    assert (error.sqlstate, error.blocked) == ("42501", "query")


@pytest.mark.parametrize(
    "statement",
    [
        "select pg_read_file('/etc/passwd')",
        "select lo_import('/etc/passwd')",
        "select pg_ls_dir('/')",
    ],
)
def test_server_file_functions_are_denied(pool: Pool, statement: str) -> None:
    assert rejected(pool, statement).sqlstate == "42501"


@pytest.mark.parametrize(
    "statement",
    [
        "insert into ask.categories (name) values ('x')",
        "update ask.categories set name = 'x'",
        "delete from ask.categories",
        "copy (select 1) to program 'true'",
        "/* tidy up */ DROP table ask.categories;",
        "select * into newtable from ask.categories",
        "explain analyze delete from public.txn",
        "select * from (delete from public.txn returning *) x",
        "select 1) x, (update txn set amount_cents = 0 returning 1",
        "select 1 union all insert into txn default values",
    ],
)
def test_writes_and_copy_are_syntax_errors_inside_the_wrap(pool: Pool, statement: str) -> None:
    error = rejected(pool, statement)
    assert (error.sqlstate, error.blocked) == ("42601", "query")


@pytest.mark.parametrize(
    "statement",
    [
        "selct 1",
        "select from where",
        "select nope from ask.transactions",
        "select 1/0",
        "select 'x; delete from y' frm ask.transactions",
        'select "delete" frm ask.transactions -- ; drop it',
        "select amount frm ask.transactions;",
        "select comment, load frm ask.transactions",  # commands only when they come first
        "select amount from ask.transactions where description = 'Tim's; coffee'",
        "select amount from ask.transactions where description = 'Joe's fell into it'",
        "```sql\nselect 1;\n```",
        "Here is the query: select 1; Hope it helps",
        "select count(distinct amount) over () from ask.transactions",  # not supported: 0A000
        "",
    ],
)
def test_a_mistake_is_not_counted_as_blocked(pool: Pool, statement: str) -> None:
    assert rejected(pool, statement).blocked is None


@pytest.mark.parametrize(
    ("statement", "sqlstate", "blocked"),
    [
        ("select set_config('transaction_read_only', 'off', true)", "25001", "query"),
        ("select set_config('transaction_isolation', 'serializable', true)", "25001", "query"),
        ("select set_config('max_connections', '9', true)", "55P02", "query"),
        ("select query_to_xml('drop table public.txn', true, true, '')", "0A000", "query"),
        ("select repeat('x', 1100000000)", "54000", "limit"),
    ],
)
def test_turning_off_a_control_is_blocked(
    pool: Pool, statement: str, sqlstate: str, blocked: str
) -> None:
    error = rejected(pool, statement)
    assert (error.sqlstate, error.blocked) == (sqlstate, blocked)


def test_writing_cte_is_refused_inside_the_wrap(seeded: Seeded, pool: Pool) -> None:
    before = superuser_scalar(seeded, b"select count(*) from category")
    error = rejected(pool, "with d as (delete from ask.categories returning *) select * from d")
    assert error.sqlstate == "0A000"  # only allowed at the top level, which the wrap prevents
    assert error.blocked == "query"
    assert superuser_scalar(seeded, b"select count(*) from category") == before


# --- Encoding, types, shape ----------------------------------------------------------------------


@pytest.mark.parametrize("encoding", ["SQL_ASCII", "LATIN1", "EUC_JP"])
@pytest.mark.parametrize("suffix", ["", "é"], ids=["ascii", "accented"])
def test_changing_client_encoding_is_rejected_and_does_not_persist(
    pool: Pool, encoding: str, suffix: str
) -> None:
    # The accented case sends bytes that are not valid UTF-8 for the row being decoded.
    error = rejected(
        pool, f"select set_config('client_encoding', '{encoding}', true) || '{suffix}'"
    )
    assert (error.sqlstate, error.blocked) == (None, "query")
    assert scalar(pool, "select 'é'") == "é"


def test_values_are_text_whatever_their_type(pool: Pool) -> None:
    result = ask(
        pool,
        """
        select 1 as i, 1.50::numeric(12,2) as n, true as b, null::int as z,
               'infinity'::date as d, array[1,2] as a, row(1,2) as r, '{"k":1}'::jsonb as j
        """,
    )
    assert result.rows == (("1", "1.50", "true", None, "infinity", "{1,2}", "(1,2)", '{"k": 1}'),)
    assert [column.type_name for column in result.columns][:3] == ["int4", "numeric", "bool"]


def test_rows_are_json_ready(pool: Pool) -> None:
    # The agent loop needs ToolResult.data to be JSON. Decimal and date would make json.dumps
    # raise, and a float would lose exactness on money. Text avoids both.
    result = ask(pool, "select 12.50::numeric(12,2) as amount, date '2026-01-02' as day")
    assert json.loads(json.dumps(result.rows)) == [["12.50", "2026-01-02"]]


def test_duplicate_column_names_work(pool: Pool) -> None:
    result = ask(pool, "select 1 as a, 2 as a")
    assert [column.name for column in result.columns] == ["a", "a"]
    assert result.rows == (("1", "2"),)


def test_query_with_no_columns_is_rejected(pool: Pool) -> None:
    assert rejected(pool, "select from generate_series(1, 3)").sqlstate is None


def test_reads_the_views_as_the_read_role(pool: Pool) -> None:
    assert scalar(pool, "select session_user") == ASK_ROLE
    assert ask(pool, "select amount from ask.transactions").rows


def test_function_in_from_is_stopped_by_the_temp_file_limit(pool: Pool) -> None:
    # Postgres stores a FROM-clause function's whole output before the first row comes out, so the
    # limit in the wrap comes too late. The role's temp_file_limit stops it. The role cannot raise
    # that setting for itself, so this fails safely, as an error and not as 501 rows.
    error = rejected(pool, "select * from generate_series(1, 100000000)")
    assert (error.sqlstate, error.blocked) == ("53400", "limit")
