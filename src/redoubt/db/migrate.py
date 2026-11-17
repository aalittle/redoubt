"""`redoubt db migrate`: apply numbered .sql files, as redoubt_owner, each exactly once.

The harness set runs first, because pack tables reference harness tables. Each pack set follows.
This runs as redoubt_owner so that role owns every object. It needs no superuser password, so a
routine upgrade does not need one either.
"""

import hashlib
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg.rows import TupleRow

from redoubt.db.bootstrap import OWNER_ROLE
from redoubt.db.packs import PackDb
from redoubt.db.settings import DbSettings

logger = logging.getLogger(__name__)

HARNESS_SET = "harness"
HARNESS_MIGRATIONS = Path(__file__).parent / "migrations"
FILE_NAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")
LOCK_KEY = 7_230_001  # any constant; only other migration runners take this advisory lock


class MigrationError(Exception):
    """The migration files and the database disagree. Nothing further was applied."""


@dataclass(frozen=True)
class Migration:
    set_name: str
    version: int
    file_name: str
    text: str
    sha256: str


def migration_sets(packs: Sequence[PackDb]) -> list[tuple[str, Path]]:
    return [(HARNESS_SET, HARNESS_MIGRATIONS), *((p.name, p.migrations_dir) for p in packs)]


def load_migrations(set_name: str, directory: Path) -> list[Migration]:
    migrations: list[Migration] = []
    for path in sorted(directory.glob("*.sql")):
        match = FILE_NAME.match(path.name)
        if match is None:
            raise MigrationError(f"{path}: name must look like 0001_short_name.sql")
        text = path.read_text()
        migrations.append(
            Migration(
                set_name=set_name,
                version=int(match.group(1)),
                file_name=path.name,
                text=text,
                sha256=hashlib.sha256(text.encode()).hexdigest(),
            )
        )
    versions = [migration.version for migration in migrations]
    if versions != list(range(1, len(versions) + 1)):
        raise MigrationError(f"{directory}: versions must be 1, 2, 3... with no gaps: {versions}")
    return migrations


def run_migrations(settings: DbSettings, packs: Sequence[PackDb]) -> list[str]:
    """Apply what is new. Returns the names applied; [] is a no-op."""
    # Load every file first, so a badly named file stops the run before anything is applied.
    planned = [load_migrations(name, directory) for name, directory in migration_sets(packs)]
    applied: list[str] = []
    with settings.connect(OWNER_ROLE, autocommit=True) as conn:
        for migrations, (set_name, _) in zip(planned, migration_sets(packs), strict=True):
            _check_no_missing_files(conn, set_name, migrations)
            for migration in migrations:
                if _apply_one(conn, migration):
                    name = f"{migration.set_name}/{migration.file_name}"
                    logger.info("migrate: applied %s", name)
                    applied.append(name)
    return applied


def _ensure_history_table(conn: psycopg.Connection[TupleRow]) -> None:
    """Create the history table if needed. Checked first so a second run runs no DDL.

    It must exist before the harness migration sets default privileges, or redoubt_app would be
    granted write access to it. Tests check that redoubt_app has none.
    """
    conn.execute("select pg_advisory_xact_lock(%s)", (LOCK_KEY,))
    row = conn.execute("select to_regclass('public.schema_migrations')").fetchone()
    if row is None or row[0] is None:
        conn.execute(
            """
            create table public.schema_migrations (
              migration_set text not null,
              version       int not null,
              file_name     text not null,
              sha256        text not null,
              applied_at    timestamptz not null default now(),
              primary key (migration_set, version)
            )
            """
        )


def _check_no_missing_files(
    conn: psycopg.Connection[TupleRow], set_name: str, migrations: Sequence[Migration]
) -> None:
    with conn.transaction():
        _ensure_history_table(conn)
        rows = conn.execute(
            "select version from public.schema_migrations where migration_set = %s", (set_name,)
        ).fetchall()
    known = {migration.version for migration in migrations}
    missing = sorted(row[0] for row in rows if row[0] not in known)
    if missing:
        raise MigrationError(f"{set_name}: applied versions have no file: {missing}")


def _apply_one(conn: psycopg.Connection[TupleRow], migration: Migration) -> bool:
    # One transaction per file. Postgres can roll back DDL, so a failure halfway through a file
    # leaves nothing behind. The lock makes two runners take turns, not race.
    with conn.transaction():
        conn.execute("select pg_advisory_xact_lock(%s)", (LOCK_KEY,))
        row = conn.execute(
            """
            select sha256 from public.schema_migrations
            where migration_set = %s and version = %s
            """,
            (migration.set_name, migration.version),
        ).fetchone()
        if row is not None:
            if row[0] != migration.sha256:
                raise MigrationError(
                    f"{migration.set_name}/{migration.file_name} changed after it was applied. "
                    "Add a new migration instead."
                )
            return False
        # Passing bytes with no parameters uses Postgres's simple protocol, which runs several
        # statements from one string. That is what we want for a trusted file from the repo. It
        # is exactly what query isolation must avoid for generated SQL (technical-design §6.4).
        conn.execute(migration.text.encode())
        conn.execute(
            """
            insert into public.schema_migrations (migration_set, version, file_name, sha256)
            values (%s, %s, %s, %s)
            """,
            (migration.set_name, migration.version, migration.file_name, migration.sha256),
        )
    return True
