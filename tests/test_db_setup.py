"""`redoubt db`: builds from zero, repeats as a no-op, and keeps passwords out of everything."""

import contextlib
import logging
import socket
import subprocess
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import psycopg
import pytest
from conftest import ASK_ROLE
from psycopg import errors, sql

from redoubt.cli import main
from redoubt.db.audit import audit_database
from redoubt.db.bootstrap import APP_ROLE, MAINT_ROLE, OWNER_ROLE, BootstrapError, bootstrap
from redoubt.db.migrate import (
    MigrationError,
    load_migrations,
    migration_sets,
    run_migrations,
)
from redoubt.db.packs import PackDb, discover_packs
from redoubt.db.settings import SUPERUSER, DbSettings, SettingsError

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMP_ROLE = "redoubt_test_temp_role"
TEMP_ROLE_PASSWORD_VAR = "REDOUBT_TEST_TEMP_ROLE_PASSWORD"
TEMP_ROLE_PASSWORD = "plaintext-marker-for-the-temp-role"


def catalog_state(settings: DbSettings) -> dict[str, list[tuple[object, ...]]]:
    """Everything bootstrap and migrate could write, with xmin (the id of the last transaction to
    write each row). An ALTER that sets the same value still changes xmin, so comparing these
    catches work that changes nothing visible but is still not a no-op.
    """
    roles = (OWNER_ROLE, APP_ROLE, MAINT_ROLE, ASK_ROLE)
    with settings.connect(SUPERUSER) as conn:
        return {
            "roles": conn.execute(
                "select rolname, xmin::text, rolpassword from pg_authid"
                " where rolname = any(%s) order by 1",
                (list(roles),),
            ).fetchall(),
            "role_settings": conn.execute(
                "select setrole, xmin::text, setconfig from pg_db_role_setting order by 1, 2"
            ).fetchall(),
            "database": conn.execute(
                "select xmin::text, datdba, datacl::text from pg_database"
                " where datname = current_database()"
            ).fetchall(),
            "relations": conn.execute(
                "select oid, xmin::text, relacl::text from pg_class order by 1"
            ).fetchall(),
            "migrations": conn.execute(
                "select migration_set, version, sha256, applied_at from schema_migrations"
                " order by 1, 2"
            ).fetchall(),
        }


# --- One command, twice -------------------------------------------------------------------------


def test_fresh_database_builds_with_one_command_and_repeats_as_a_noop(
    fresh_settings: DbSettings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("REDOUBT_DATABASE", fresh_settings.database)

    assert main(["db", "setup"]) == 0
    first = capsys.readouterr().out
    assert "applied harness/0001_init.sql" in first
    assert "applied household_finance/0001_init.sql" in first

    with fresh_settings.connect(ASK_ROLE) as conn:
        assert conn.execute("select count(*) from ask.transactions").fetchone() == (0,)

    before = catalog_state(fresh_settings)
    assert main(["db", "setup"]) == 0
    assert f"{fresh_settings.database}: 0 change(s)" in capsys.readouterr().out
    assert catalog_state(fresh_settings) == before


def test_setup_takes_over_a_database_compose_created(
    fresh_settings: DbSettings, packs: list[PackDb]
) -> None:
    # Docker Compose creates the database owned by postgres, with default privileges for PUBLIC.
    with fresh_settings.connect(SUPERUSER, database="postgres", autocommit=True) as conn:
        conn.execute(sql.SQL("create database {}").format(sql.Identifier(fresh_settings.database)))
    changes = bootstrap(fresh_settings, packs)
    assert f"made {OWNER_ROLE} the owner of database {fresh_settings.database}" in changes
    run_migrations(fresh_settings, packs)
    audit_database(fresh_settings, packs)
    with fresh_settings.connect(ASK_ROLE) as conn:
        assert conn.execute("select count(*) from ask.transactions").fetchone() == (0,)


def test_harness_runs_before_packs(built_settings: DbSettings) -> None:
    with built_settings.connect(OWNER_ROLE) as conn:
        rows = conn.execute(
            "select migration_set from schema_migrations order by applied_at, migration_set"
        ).fetchall()
    sets = [row[0] for row in rows]
    # Every harness migration is applied before any pack migration.
    assert sets == sorted(sets, key=lambda name: name != "harness")
    assert sets[0] == "harness" and "household_finance" in sets


def test_two_runners_at_once_apply_each_file_once(
    fresh_settings: DbSettings, packs: list[PackDb]
) -> None:
    bootstrap(fresh_settings, packs)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: run_migrations(fresh_settings, packs), range(2)))
    # The lock is for one file at a time, so the two may share the files between them. What must
    # hold is that no file is applied twice, and none is left out.
    files = [
        f"{name}/{path.name}"
        for name, folder in migration_sets(packs)
        for path in folder.glob("*.sql")
    ]
    assert sorted(name for result in results for name in result) == sorted(files)


def test_migrate_alone_needs_no_superuser_password(
    built_settings: DbSettings, packs: list[PackDb]
) -> None:
    secrets = {k: v for k, v in built_settings.secrets.items() if k != "POSTGRES_PASSWORD"}
    assert run_migrations(replace(built_settings, secrets=secrets), packs) == []


def test_finance_pack_is_found_through_its_entry_point() -> None:
    assert [(p.name, p.read_role, p.read_schema) for p in discover_packs()] == [
        ("household_finance", "redoubt_ask", "ask")
    ]


def test_harness_sql_knows_nothing_about_a_pack() -> None:
    harness = (REPO_ROOT / "src/redoubt/db/migrations/0001_init.sql").read_text()
    for pack_word in ("redoubt_ask", "txn", "ask."):
        assert pack_word not in harness


# --- Migration runner ---------------------------------------------------------------------------


@pytest.fixture
def temp_pack(tmp_path: Path) -> PackDb:
    return PackDb(name="temp", migrations_dir=tmp_path, read_role=ASK_ROLE, read_schema="ask")


def test_failed_migration_leaves_nothing_behind(
    built_settings: DbSettings, temp_pack: PackDb
) -> None:
    (temp_pack.migrations_dir / "0001_bad.sql").write_text(
        "create table half_done (id int); select * from no_such_table;"
    )
    with pytest.raises(errors.UndefinedTable):
        run_migrations(built_settings, [temp_pack])
    with built_settings.connect(OWNER_ROLE) as conn:
        assert conn.execute("select to_regclass('half_done')").fetchone() == (None,)
        row = conn.execute("select count(*) from schema_migrations where migration_set = 'temp'")
        assert row.fetchone() == (0,)


def test_edited_migration_is_refused(built_settings: DbSettings, temp_pack: PackDb) -> None:
    path = temp_pack.migrations_dir / "0001_one.sql"
    path.write_text("create table one (id int);")
    assert run_migrations(built_settings, [temp_pack]) == ["temp/0001_one.sql"]
    path.write_text("create table one (id bigint);")
    with pytest.raises(MigrationError, match="changed after it was applied"):
        run_migrations(built_settings, [temp_pack])


def test_deleted_migration_is_refused(built_settings: DbSettings, temp_pack: PackDb) -> None:
    path = temp_pack.migrations_dir / "0001_one.sql"
    path.write_text("create table one (id int);")
    run_migrations(built_settings, [temp_pack])
    path.unlink()
    with pytest.raises(MigrationError, match="have no file"):
        run_migrations(built_settings, [temp_pack])


@pytest.mark.parametrize(
    "names", [["0002_late.sql"], ["0001_a.sql", "0001_b.sql"], ["init.sql"], ["1_short.sql"]]
)
def test_bad_migration_file_names_are_refused(tmp_path: Path, names: list[str]) -> None:
    for name in names:
        (tmp_path / name).write_text("select 1;")
    with pytest.raises(MigrationError):
        load_migrations("temp", tmp_path)


# --- Bootstrap corrects drift -------------------------------------------------------------------


@pytest.fixture
def temp_role(fresh_settings: DbSettings) -> Iterator[tuple[DbSettings, PackDb]]:
    """A throwaway read role, so create and drift can be tested without harming the real roles."""
    secrets = {**fresh_settings.secrets, TEMP_ROLE_PASSWORD_VAR: TEMP_ROLE_PASSWORD}
    settings = replace(fresh_settings, secrets=secrets)
    pack = PackDb(
        name="temp", migrations_dir=Path("/nonexistent"), read_role=TEMP_ROLE, read_schema="temp"
    )
    yield settings, pack
    with settings.connect(SUPERUSER, database="postgres", autocommit=True) as conn:
        conn.execute(
            sql.SQL("drop database if exists {} with (force)").format(
                sql.Identifier(settings.database)
            )
        )
        conn.execute(sql.SQL("drop role if exists {}").format(sql.Identifier(TEMP_ROLE)))


def superuser_run(settings: DbSettings, statement: bytes) -> None:
    with settings.connect(SUPERUSER, database="postgres", autocommit=True) as conn:
        conn.execute(statement)


@pytest.mark.parametrize(
    ("damage", "expected"),
    [
        (b"alter role redoubt_test_temp_role superuser", "corrected attributes"),
        (b"alter role redoubt_test_temp_role bypassrls", "corrected attributes"),
        (b"alter role redoubt_test_temp_role connection limit 50", "corrected attributes"),
        (b"alter role redoubt_test_temp_role set statement_timeout = 0", "set statement_timeout"),
        (b"alter role redoubt_test_temp_role set search_path = public", "reset search_path"),
    ],
)
def test_bootstrap_corrects_a_role_that_drifted(
    temp_role: tuple[DbSettings, PackDb], damage: bytes, expected: str
) -> None:
    settings, pack = temp_role
    bootstrap(settings, [pack])
    superuser_run(settings, damage)
    assert any(expected in change for change in bootstrap(settings, [pack]))
    assert bootstrap(settings, [pack]) == []


def test_bootstrap_refuses_a_role_with_a_membership(temp_role: tuple[DbSettings, PackDb]) -> None:
    settings, pack = temp_role
    bootstrap(settings, [pack])
    superuser_run(settings, b"grant pg_read_all_data to redoubt_test_temp_role")
    with pytest.raises(BootstrapError, match="member of another role"):
        bootstrap(settings, [pack])


def test_bootstrap_restores_database_privileges(built_settings: DbSettings) -> None:
    packs = discover_packs()
    with built_settings.connect(SUPERUSER, autocommit=True) as conn:
        db = sql.Identifier(built_settings.database)
        conn.execute(sql.SQL("grant all on database {} to public").format(db))
    changes = bootstrap(built_settings, packs)
    for privilege in ("connect", "temporary", "create"):
        assert f"revoked {privilege} on {built_settings.database} from public" in changes
    assert bootstrap(built_settings, packs) == []


def test_bootstrap_restores_function_privileges(built_settings: DbSettings) -> None:
    packs = discover_packs()
    with built_settings.connect(SUPERUSER, autocommit=True) as conn:
        conn.execute("grant execute on function pg_terminate_backend(integer, bigint) to public")
    assert any("pg_terminate_backend" in change for change in bootstrap(built_settings, packs))
    assert bootstrap(built_settings, packs) == []


@pytest.mark.parametrize("read_role", [OWNER_ROLE, APP_ROLE, MAINT_ROLE, ASK_ROLE])
def test_a_pack_cannot_claim_a_harness_or_taken_read_role(
    base_settings: DbSettings, packs: list[PackDb], read_role: str
) -> None:
    claim = PackDb("claim", Path("/nonexistent"), read_role, "claim")
    with pytest.raises(BootstrapError, match="its own read role"):
        bootstrap(base_settings, [*packs, claim])


def test_changing_a_password_in_env_changes_the_role(temp_role: tuple[DbSettings, PackDb]) -> None:
    settings, pack = temp_role
    bootstrap(settings, [pack])
    settings.connect(TEMP_ROLE).close()

    changed = replace(settings, secrets={**settings.secrets, TEMP_ROLE_PASSWORD_VAR: "new-value"})
    assert f"changed password of role {TEMP_ROLE}" in bootstrap(changed, [pack])
    assert bootstrap(changed, [pack]) == []
    changed.connect(TEMP_ROLE).close()
    with pytest.raises(psycopg.OperationalError):
        settings.connect(TEMP_ROLE)


# --- Passwords ----------------------------------------------------------------------------------


class WireRecorder:
    """A small TCP proxy between the test and Postgres that keeps every byte sent to the server.

    This checks what really crossed the wire, login included, rather than the SQL our code thinks
    it sent. If a password is not on the wire, the server cannot put it in a log or in
    pg_stat_activity. Threads are fine here: each just copies bytes between two sockets.
    """

    def __init__(self, target_host: str, target_port: int) -> None:
        self.target = (target_host, target_port)
        self.sent_to_server = bytearray()
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port: int = self.listener.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                client, _ = self.listener.accept()
            except OSError:  # the listener was closed: the test is over
                return
            server = socket.create_connection(self.target)
            threading.Thread(target=self._pump, args=(client, server, True), daemon=True).start()
            threading.Thread(target=self._pump, args=(server, client, False), daemon=True).start()

    def _pump(self, source: socket.socket, sink: socket.socket, record: bool) -> None:
        with contextlib.suppress(OSError):
            while data := source.recv(65536):
                if record:
                    self.sent_to_server += data
                sink.sendall(data)
        with contextlib.suppress(OSError):
            sink.shutdown(socket.SHUT_WR)


@pytest.fixture
def wire(temp_role: tuple[DbSettings, PackDb]) -> Iterator[WireRecorder]:
    recorder = WireRecorder(temp_role[0].host, temp_role[0].port)
    yield recorder
    recorder.listener.close()


def test_creating_a_role_keeps_the_password_off_the_wire_and_out_of_logs(
    temp_role: tuple[DbSettings, PackDb],
    wire: WireRecorder,
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings, pack = temp_role
    with caplog.at_level(logging.DEBUG):
        changes = bootstrap(replace(settings, port=wire.port), [pack])
    assert f"created role {TEMP_ROLE}" in changes

    sent = bytes(wire.sent_to_server)
    # Proves the recorder saw the real statement in clear text, so the next asserts cannot pass
    # on an empty capture or an encrypted connection.
    assert f'create role "{TEMP_ROLE}"'.encode() in sent
    assert b"SCRAM-SHA-256$" in sent
    assert TEMP_ROLE_PASSWORD.encode() not in sent
    assert settings.password_for(SUPERUSER).encode() not in sent  # nor the login's own password
    assert TEMP_ROLE_PASSWORD not in caplog.text
    assert TEMP_ROLE_PASSWORD not in " ".join(changes)


def test_changing_a_password_keeps_it_off_the_wire(
    temp_role: tuple[DbSettings, PackDb], wire: WireRecorder
) -> None:
    settings, pack = temp_role
    bootstrap(settings, [pack])
    changed = replace(
        settings,
        port=wire.port,
        secrets={**settings.secrets, TEMP_ROLE_PASSWORD_VAR: "second-plaintext-marker"},
    )
    bootstrap(changed, [pack])
    sent = bytes(wire.sent_to_server)
    assert f'alter role "{TEMP_ROLE}"'.encode() in sent
    assert b"second-plaintext-marker" not in sent


def test_the_stored_password_is_a_scram_hash(temp_role: tuple[DbSettings, PackDb]) -> None:
    settings, pack = temp_role
    bootstrap(settings, [pack])
    with settings.connect(SUPERUSER) as conn:
        row = conn.execute("select rolpassword from pg_authid where rolname = %s", (TEMP_ROLE,))
        stored = row.fetchone()
    assert stored is not None
    assert stored[0].startswith("SCRAM-SHA-256$")


def test_cli_output_holds_no_password(
    fresh_settings: DbSettings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("REDOUBT_DATABASE", fresh_settings.database)
    with caplog.at_level(logging.DEBUG):
        assert main(["db", "setup"]) == 0
    captured = capsys.readouterr()
    assert "created database" in captured.out  # the run did something worth logging
    for role in (SUPERUSER, OWNER_ROLE, APP_ROLE, MAINT_ROLE, ASK_ROLE):
        password = fresh_settings.password_for(role)
        assert password not in captured.out + captured.err + caplog.text


def test_failed_login_error_holds_no_password(
    fresh_settings: DbSettings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wrong = "wrong-password-marker"
    monkeypatch.setenv("POSTGRES_PASSWORD", wrong)
    monkeypatch.setenv("REDOUBT_DATABASE", fresh_settings.database)
    assert main(["db", "bootstrap"]) == 1
    captured = capsys.readouterr()
    assert "error:" in captured.err
    assert wrong not in captured.out + captured.err


def test_repr_of_settings_holds_no_password() -> None:
    settings = DbSettings("h", 1, "d", {"REDOUBT_APP_PASSWORD": "repr-marker"})
    assert "repr-marker" not in repr(settings)


@pytest.mark.parametrize(
    "secrets",
    [{}, {"REDOUBT_APP_PASSWORD": ""}, {"REDOUBT_APP_PASSWORD": "change-me"}],
)
def test_missing_or_placeholder_password_is_refused(secrets: dict[str, str]) -> None:
    with pytest.raises(SettingsError, match="REDOUBT_APP_PASSWORD"):
        DbSettings("h", 1, "d", secrets).password_for(APP_ROLE)


def test_non_ascii_password_is_refused_without_quoting_it() -> None:
    settings = DbSettings("h", 1, "d", {"REDOUBT_APP_PASSWORD": "pässword"})
    with pytest.raises(SettingsError) as caught:
        settings.password_for(APP_ROLE)
    assert "pässword" not in str(caught.value)


def repo_files() -> list[Path]:
    """Tracked files, plus new ones git would add. `.env` is ignored, so it stays out."""
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    return [path for name in listed if (path := REPO_ROOT / name).is_file()]


def files_holding(secret: str, files: list[Path]) -> list[Path]:
    return [path for path in files if secret.encode() in path.read_bytes()]


def test_no_real_password_is_in_the_repo(base_settings: DbSettings) -> None:
    files = repo_files()
    assert REPO_ROOT / "src/redoubt/db/bootstrap.py" in files  # the listing found the source
    assert REPO_ROOT / ".env" not in files
    for role in (SUPERUSER, OWNER_ROLE, APP_ROLE, MAINT_ROLE, ASK_ROLE):
        assert files_holding(base_settings.password_for(role), files) == [], role


def test_the_repo_scan_finds_a_planted_secret(tmp_path: Path) -> None:
    planted = tmp_path / "leak.txt"
    planted.write_text("password=planted-secret")
    assert files_holding("planted-secret", [planted]) == [planted]
