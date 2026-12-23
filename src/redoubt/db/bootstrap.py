"""`redoubt db bootstrap`: the roles and the database. Runs as the Postgres superuser.

This is Python rather than a migration because roles belong to the whole server, not to one
database, and because only a superuser may change them.

Every step reads the current state first and changes only what differs. So a second run writes
nothing at all, and a role that has drifted (say, someone made it a superuser) is put right.
"""

import base64
import hashlib
import hmac
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

import psycopg
from psycopg import sql
from psycopg.rows import TupleRow

from redoubt.db.packs import PackDb
from redoubt.db.settings import SUPERUSER, DbSettings

logger = logging.getLogger(__name__)

OWNER_ROLE = "redoubt_owner"
APP_ROLE = "redoubt_app"
MAINT_ROLE = "redoubt_maint"

# Login settings for every pack's read role. The first four the role can change for itself, so
# they are defence in depth; see technical-design §2 for what actually holds. The last three only
# a superuser can change. Without track_activities = off, one generated query could read another's
# text in pg_stat_activity. Without log_min_error_statement, a failing query lands in the server
# log along with whatever data it held.
READ_ROLE_SETTINGS = {
    "default_transaction_read_only": "on",
    "statement_timeout": "5s",
    "idle_in_transaction_session_timeout": "10s",
    "work_mem": "16MB",
    "temp_file_limit": "100MB",
    "track_activities": "off",
    "log_min_error_statement": "panic",
}
READ_ROLE_CONNECTION_LIMIT = 2

# Every role can run these through PUBLIC, and no Redoubt role needs them.
# - Kill or cancel other sessions of the same role. (The harness's timer cancels through the
#   protocol, which does not go through these functions.)
# - Write to the WAL even in a read-only transaction.
# - Hold a lock past ROLLBACK, which could block the migration runner. The transaction-scoped
#   advisory locks stay, because they end with the transaction.
# - Create large objects, which outlive the session and have no row-level security.
# - Run a query given as text (query_to_xml and its family, ts_stat, ts_rewrite), which nothing that
#   reads the outer SQL would see.
# - Ignore a cancel for as long as they like (the XPath functions), holding one of the read role's
#   two connections after the harness has given up.
# - Use up a transaction id on every call, even in a read-only transaction.
# - Set the seed that later random() calls use.
REVOKED_FUNCTIONS = (
    "pg_cancel_backend",
    "pg_terminate_backend",
    "pg_logical_emit_message",
    "pg_advisory_lock",
    "pg_advisory_lock_shared",
    "pg_try_advisory_lock",
    "pg_try_advisory_lock_shared",
    "lo_creat",
    "lo_create",
    "lo_from_bytea",
    "query_to_xml",
    "query_to_xmlschema",
    "query_to_xml_and_xmlschema",
    "cursor_to_xml",
    "cursor_to_xmlschema",
    "table_to_xml",
    "table_to_xmlschema",
    "table_to_xml_and_xmlschema",
    "schema_to_xml",
    "schema_to_xmlschema",
    "schema_to_xml_and_xmlschema",
    "database_to_xml",
    "database_to_xmlschema",
    "database_to_xml_and_xmlschema",
    "xpath",
    "xpath_exists",
    "xmlexists",
    "pg_current_xact_id",
    "txid_current",
    "setseed",
    "ts_stat",
    "ts_rewrite",
)


class BootstrapError(Exception):
    """The server is in a state bootstrap will not fix by itself."""


@dataclass(frozen=True)
class RoleSpec:
    name: str
    bypass_rls: bool = False
    connection_limit: int = -1  # -1 means no limit
    # A plain `= {}` here is the mutable-default trap: every instance would share one dict.
    # default_factory builds a new one each time. Python's dataclass refuses the plain form.
    settings: Mapping[str, str] = field(default_factory=dict[str, str])


def role_specs(packs: Sequence[PackDb]) -> list[RoleSpec]:
    # A pack names its own read role, and that role gets read-only settings. Naming a harness role
    # or another pack's role would break the rule that each read role sees one schema.
    read_roles = [pack.read_role for pack in packs]
    if len(set(read_roles)) != len(read_roles) or {OWNER_ROLE, APP_ROLE, MAINT_ROLE} & set(
        read_roles
    ):
        raise BootstrapError(f"each pack needs its own read role, got {read_roles}")
    return [
        RoleSpec(OWNER_ROLE),
        RoleSpec(APP_ROLE),
        RoleSpec(MAINT_ROLE, bypass_rls=True),
        *(
            RoleSpec(
                pack.read_role,
                connection_limit=READ_ROLE_CONNECTION_LIMIT,
                settings=READ_ROLE_SETTINGS,
            )
            for pack in packs
        ),
    ]


def bootstrap(settings: DbSettings, packs: Sequence[PackDb]) -> list[str]:
    """Bring roles and the database to the wanted state. Returns what changed; [] is a no-op."""
    specs = role_specs(packs)
    # Fail on a missing password before touching anything.
    passwords = {spec.name: settings.password_for(spec.name) for spec in specs}

    changes: list[str] = []
    # autocommit because CREATE DATABASE cannot run inside a transaction.
    with settings.connect(SUPERUSER, database="postgres", autocommit=True) as conn:
        for spec in specs:
            changes += _ensure_role(conn, spec, passwords[spec.name])
        changes += _ensure_database(conn, settings.database)
        changes += _ensure_database_privileges(
            conn, settings.database, [s.name for s in specs if s.name != OWNER_ROLE]
        )
    # Function privileges live inside each database, so this one needs its own connection.
    with settings.connect(SUPERUSER, autocommit=True) as conn:
        changes += _ensure_function_privileges(conn)
    for change in changes:
        logger.info("bootstrap: %s", change)
    return changes


def _ensure_role(conn: psycopg.Connection[TupleRow], spec: RoleSpec, password: str) -> list[str]:
    changes: list[str] = []
    role = sql.Identifier(spec.name)
    row = conn.execute(
        """
        select rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolcanlogin, rolbypassrls,
               rolconnlimit, rolpassword,
               coalesce((select setconfig from pg_db_role_setting s
                         where s.setrole = a.oid and s.setdatabase = 0), '{}')
        from pg_authid a where rolname = %s
        """,
        (spec.name,),
    ).fetchone()

    wanted = (False, False, False, False, True, spec.bypass_rls, spec.connection_limit)
    attributes = sql.SQL(
        "nosuperuser nocreatedb nocreaterole noreplication login {bypass} connection limit {limit}"
    ).format(
        bypass=sql.SQL("bypassrls" if spec.bypass_rls else "nobypassrls"),
        limit=sql.Literal(spec.connection_limit),
    )

    if row is None:
        _set_password_statement(
            conn,
            sql.SQL("create role {role} {attributes} password {verifier}"),
            role,
            attributes,
            spec.name,
            password,
        )
        changes.append(f"created role {spec.name}")
        current_config: list[str] = []
    else:
        if tuple(row[:7]) != wanted:
            conn.execute(
                sql.SQL("alter role {role} {attributes}").format(role=role, attributes=attributes)
            )
            changes.append(f"corrected attributes of role {spec.name}")
        if not _verifier_matches(row[7], password):
            _set_password_statement(
                conn,
                sql.SQL("alter role {role} {attributes} password {verifier}"),
                role,
                attributes,
                spec.name,
                password,
            )
            changes.append(f"changed password of role {spec.name}")
        current_config = row[8]

    memberships = conn.execute(
        """
        select count(*) from pg_auth_members m
        join pg_roles r on r.oid = m.member
        where r.rolname = %s
        """,
        (spec.name,),
    ).fetchone()
    if memberships is not None and memberships[0] != 0:
        # Membership can hand a role any privilege (pg_read_all_data, redoubt_owner), and nothing
        # here creates one, so someone did it by hand. A person should look.
        raise BootstrapError(f"role {spec.name} is a member of another role; revoke that first")

    changes += _ensure_role_settings(conn, spec, current_config)
    return changes


def _ensure_role_settings(
    conn: psycopg.Connection[TupleRow], spec: RoleSpec, current_config: list[str]
) -> list[str]:
    changes: list[str] = []
    current = dict(item.split("=", 1) for item in current_config)
    role = sql.Identifier(spec.name)
    for name, value in spec.settings.items():
        if current.get(name) != value:
            conn.execute(
                sql.SQL("alter role {role} set {name} = {value}").format(
                    role=role, name=sql.Identifier(name), value=sql.Literal(value)
                )
            )
            changes.append(f"set {name} on role {spec.name}")
    for name in current.keys() - spec.settings.keys():
        conn.execute(
            sql.SQL("alter role {role} reset {name}").format(role=role, name=sql.Identifier(name))
        )
        changes.append(f"reset {name} on role {spec.name}")
    return changes


def _set_password_statement(
    conn: psycopg.Connection[TupleRow],
    statement: sql.SQL,
    role: sql.Identifier,
    attributes: sql.Composed,
    role_name: str,
    password: str,
) -> None:
    """Run a CREATE or ALTER ROLE that sets a password, without the password leaving this process.

    CREATE ROLE cannot take a bound parameter: Postgres has no parameters for utility statements.
    So the design's "pass it as a value" cannot be done literally. What psql's \\password does is
    the real fix, and it is what we do: libpq hashes the password here into a SCRAM verifier and
    the server only ever sees that. A verifier can still be attacked offline, so this transaction
    also turns statement logging off.
    """
    verifier = conn.pgconn.encrypt_password(
        password.encode(), role_name.encode(), b"scram-sha-256"
    ).decode()
    with conn.transaction():
        conn.execute("set local log_statement = 'none'")
        conn.execute("set local log_min_duration_statement = -1")
        conn.execute("set local log_min_error_statement = 'panic'")
        conn.execute(
            statement.format(role=role, attributes=attributes, verifier=sql.Literal(verifier))
        )


def _verifier_matches(stored: object, password: str) -> bool:
    """Does this SCRAM-SHA-256 verifier (RFC 5802) belong to this password?

    A check rather than a login attempt, so it adds no failed logins to the server log and still
    works when a read role is at its connection limit. This is what makes `.env` the source of
    truth: change a password there, run bootstrap, and the role follows.
    """
    if not isinstance(stored, str) or not stored.startswith("SCRAM-SHA-256$"):
        return False
    iterations_salt, keys = stored.removeprefix("SCRAM-SHA-256$").split("$")
    iterations, salt = iterations_salt.split(":")
    stored_key = keys.split(":")[0]
    salted = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), base64.b64decode(salt), int(iterations)
    )
    client_key = hmac.digest(salted, b"Client Key", "sha256")
    return hmac.compare_digest(hashlib.sha256(client_key).digest(), base64.b64decode(stored_key))


def _ensure_database(conn: psycopg.Connection[TupleRow], database: str) -> list[str]:
    row = conn.execute(
        "select pg_get_userbyid(datdba) from pg_database where datname = %s", (database,)
    ).fetchone()
    db = sql.Identifier(database)
    owner = sql.Identifier(OWNER_ROLE)
    if row is None:
        # template0 is the pristine template: nothing anyone added to template1 comes along.
        conn.execute(
            sql.SQL("create database {db} owner {owner} template template0").format(
                db=db, owner=owner
            )
        )
        return [f"created database {database}"]
    if row[0] != OWNER_ROLE:
        # Docker Compose creates the database owned by postgres. The owner must be redoubt_owner:
        # since Postgres 15 the public schema belongs to whoever owns the database, and the harness
        # migration has to change that schema's privileges.
        conn.execute(sql.SQL("alter database {db} owner to {owner}").format(db=db, owner=owner))
        return [f"made {OWNER_ROLE} the owner of database {database}"]
    return []


def _ensure_database_privileges(
    conn: psycopg.Connection[TupleRow], database: str, runtime_roles: Sequence[str]
) -> list[str]:
    """Only our roles may connect, and none of the runtime roles may create anything.

    Postgres gives every role CONNECT and TEMPORARY on a new database through PUBLIC. A temp
    table is a writable place even for a role that can write nowhere else.
    """
    changes: list[str] = []
    db = sql.Identifier(database)

    for privilege, statement in (
        ("connect", sql.SQL("revoke connect on database {db} from public")),
        ("temporary", sql.SQL("revoke temporary on database {db} from public")),
        ("create", sql.SQL("revoke create on database {db} from public")),
    ):
        if _has_privilege(conn, "public", database, privilege):
            conn.execute(statement.format(db=db))
            changes.append(f"revoked {privilege} on {database} from public")

    for role_name in runtime_roles:
        role = sql.Identifier(role_name)
        if not _has_privilege(conn, role_name, database, "connect"):
            conn.execute(
                sql.SQL("grant connect on database {db} to {role}").format(db=db, role=role)
            )
            changes.append(f"granted connect on {database} to {role_name}")
        for privilege, statement in (
            ("temporary", sql.SQL("revoke temporary on database {db} from {role}")),
            ("create", sql.SQL("revoke create on database {db} from {role}")),
        ):
            if _has_privilege(conn, role_name, database, privilege):
                conn.execute(statement.format(db=db, role=role))
                changes.append(f"revoked {privilege} on {database} from {role_name}")
    return changes


def _ensure_function_privileges(conn: psycopg.Connection[TupleRow]) -> list[str]:
    rows = conn.execute(
        """
        select p.oid::regprocedure::text from pg_proc p
        where p.pronamespace = 'pg_catalog'::regnamespace and p.proname = any(%s)
          and has_function_privilege('public', p.oid, 'EXECUTE')
        """,
        (list(REVOKED_FUNCTIONS),),
    ).fetchall()
    changes: list[str] = []
    for (signature,) in rows:
        # The signature comes from pg_catalog itself, so it is safe to place in the statement.
        conn.execute(f"revoke execute on function {signature} from public".encode())
        changes.append(f"revoked execute on {signature} from public")
    return changes


def _has_privilege(
    conn: psycopg.Connection[TupleRow], role: str, database: str, privilege: str
) -> bool:
    row = conn.execute(
        "select has_database_privilege(%s, %s, %s)", (role, database, privilege)
    ).fetchone()
    return row is not None and row[0] is True
