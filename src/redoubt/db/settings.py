"""Where the database is and how each role logs in."""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import psycopg
from dotenv import dotenv_values
from psycopg.rows import TupleRow

SUPERUSER = "postgres"
CONNECT_SECONDS = 5  # a server that accepts and never answers would otherwise hang us for minutes
PLACEHOLDER_PASSWORD = "change-me"  # the value in .env.example


class SettingsError(Exception):
    """The configuration is missing or unusable. The message never contains a secret."""


@dataclass(frozen=True)
class DbSettings:
    host: str
    port: int
    database: str
    # repr=False keeps passwords out of the automatic repr, so logging or printing a
    # DbSettings, or a traceback that shows one, cannot leak them.
    secrets: Mapping[str, str] = field(repr=False)

    def password_for(self, role: str) -> str:
        name = f"{role.upper()}_PASSWORD"
        password = self.secrets.get(name)
        if not password or password == PLACEHOLDER_PASSWORD:
            raise SettingsError(f"set {name} in .env (see .env.example)")
        if not password.isascii():
            # Bootstrap compares passwords against stored SCRAM hashes without the Unicode
            # normalisation libpq applies. ASCII is unaffected by it, so the two always agree.
            raise SettingsError(f"{name} must be ASCII")
        return password

    def connect(
        self, role: str, *, database: str | None = None, autocommit: bool = False
    ) -> psycopg.Connection[TupleRow]:
        # Keyword arguments rather than a "postgresql://user:pass@host" string, which tends to
        # end up in logs and error messages.
        return psycopg.connect(
            host=self.host,
            port=self.port,
            dbname=database or self.database,
            user=role,
            password=self.password_for(role),
            autocommit=autocommit,
            connect_timeout=CONNECT_SECONDS,
        )


def load_settings() -> DbSettings:
    """Read `.env`; real environment variables win, as they do in Docker Compose."""
    env_file = Path(os.environ.get("REDOUBT_ENV_FILE", ".env"))
    from_file = {key: value for key, value in dotenv_values(env_file).items() if value is not None}
    merged = {**from_file, **os.environ}
    return DbSettings(
        host=merged.get("REDOUBT_DB_HOST", "127.0.0.1"),
        port=int(merged.get("REDOUBT_DB_PORT", "5432")),
        database=merged.get("REDOUBT_DATABASE", "redoubt"),
        secrets=merged,
    )
