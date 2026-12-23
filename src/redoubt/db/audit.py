"""Check the database against the privileges we mean to have. Reads catalogs, writes nothing.

Bootstrap and migrations only add what they know about, so on their own they would report success
next to a stray grant someone made earlier. This compares the whole result against an allowlist
and refuses on any difference, leaving a person to look. Anything not listed here is a problem,
so a later migration that grants too much fails too.

It runs as redoubt_owner, because the catalogs and has_*_privilege answer for any role. So it finds
mistakes and stray state. It is not a tamper check: whoever holds the owner or superuser login can
change what this reads, replace a trigger's function, or change a view, and it would not notice.
"""

from collections.abc import Sequence

import psycopg
from psycopg.rows import TupleRow

from redoubt.db.bootstrap import (
    APP_ROLE,
    MAINT_ROLE,
    OWNER_ROLE,
    REVOKED_FUNCTIONS,
    role_specs,
)
from redoubt.db.packs import PackDb
from redoubt.db.settings import DbSettings

PUBLIC = "public"  # the pseudo-role meaning "every role"
APP_WRITES = {"SELECT", "INSERT", "UPDATE", "DELETE"}
APP_MAY_NOT_UPDATE = {"write_log", "memory_change", "approval", "budget_ledger"}
APP_MAY_NOT_DELETE = {
    "write_log",
    "memory_change",
    "household",
    "proposal",
    "approval",
    "capability_token",
    "budget_ledger",
    "budget_cap",
}
APP_PROPOSAL_UPDATE_COLUMNS = {"status"}  # what was shown is what gets applied (ADR 0014)
APP_TOKEN_UPDATE_COLUMNS = {"revoked_at"}  # a token may be revoked, never widened or extended

# Exactly as Postgres prints them back. A Postgres upgrade could change the printing. That would
# fail here loudly, which is the safe direction.
MEMBER_MATCH = (
    "membership_id = (NULLIF(current_setting('app.membership_id'::text, true), ''::text))::uuid"
)
AGENT_MATCH = (
    "(agent IS NULL) OR (agent = NULLIF(current_setting('app.agent'::text, true), ''::text))"
    " OR (current_setting('app.agent'::text, true) = '*'::text)"
)
EXPECTED_POLICIES = {
    ("memory_entry", "own_memory", f"(({MEMBER_MATCH}) AND ({AGENT_MATCH}))"),
    ("memory_change", "own_memory_changes", f"({MEMBER_MATCH})"),
}
EXPECTED_TRIGGERS = {
    ("household", "household_data_origin", "forbid_real_to_synthetic"),
    ("memory_entry", "memory_entry_maint_guard", "maint_may_only_erase"),
    ("memory_change", "memory_change_maint_guard", "maint_may_only_log_expiry"),
}
MAINT_RELATIONS = {
    ("memory_entry", "SELECT"),
    ("memory_entry", "UPDATE"),
    ("memory_change", "INSERT"),
}
MAINT_UPDATE_COLUMNS = {"status", "content", "deleted_at"}
MAINT_INSERT_COLUMNS = {"memory_id", "membership_id", "action", "content_sha256"}

# A schema-level check is skipped for these: every role can read them, and they hold no user data.
USER_SCHEMAS = "n.nspname not like 'pg\\_%%' and n.nspname <> 'information_schema'"


class AuditError(Exception):
    """The database holds privileges or state that we did not put there."""

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = list(problems)
        lines = "\n".join(f"  {problem}" for problem in self.problems)
        super().__init__(f"the database is not as Redoubt set it up:\n{lines}")


def audit_database(settings: DbSettings, packs: Sequence[PackDb]) -> None:
    """Raise AuditError listing every difference. Returning means none were found."""
    with settings.connect(OWNER_ROLE, autocommit=True) as conn:
        # A stored search_path could put a look-alike of a catalog or function ahead of the real
        # one, and make this whole check read lies. pg_catalog alone leaves nothing to shadow it.
        conn.execute("set search_path = pg_catalog")
        problems = [
            *_role_problems(conn, packs),
            *_setting_problems(conn, packs),
            *_database_problems(conn, packs),
            *_schema_problems(conn, packs),
            *_ownership_problems(conn, packs),
            *_default_acl_problems(conn, packs),
            *_relation_problems(conn, packs),
            *_column_problems(conn),
            *_sequence_problems(conn, packs),
            *_function_problems(conn, packs),
            *_view_problems(conn, packs),
            *_row_security_problems(conn),
            *_trigger_problems(conn),
            *_grant_detail_problems(conn, packs),
            *_unexpected_object_problems(conn),
        ]
    if problems:
        raise AuditError(problems)


def _roles(packs: Sequence[PackDb]) -> list[str]:
    return [spec.name for spec in role_specs(packs)]


def _runtime_roles(packs: Sequence[PackDb]) -> list[str]:
    return [role for role in _roles(packs) if role != OWNER_ROLE]


def _role_problems(conn: psycopg.Connection[TupleRow], packs: Sequence[PackDb]) -> list[str]:
    problems: list[str] = []
    for spec in role_specs(packs):
        row = conn.execute(
            """
            select rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls, rolconnlimit
            from pg_roles where rolname = %s
            """,
            (spec.name,),
        ).fetchone()
        wanted = (False, False, False, False, spec.bypass_rls, spec.connection_limit)
        if row != wanted:
            problems.append(f"role {spec.name} has the wrong attributes; run bootstrap")

    members = conn.execute(
        """
        select pg_get_userbyid(roleid), pg_get_userbyid(member) from pg_auth_members
        where pg_get_userbyid(roleid) = any(%(roles)s) or pg_get_userbyid(member) = any(%(roles)s)
        """,
        {"roles": _roles(packs)},
    ).fetchall()
    problems += [f"{member} is a member of role {role}" for role, member in members]
    return problems


def _setting_problems(conn: psycopg.Connection[TupleRow], packs: Sequence[PackDb]) -> list[str]:
    """Settings stored for a role or the database are applied at login, before any of our code.

    Any role can ALTER ROLE ... SET on itself, and Postgres has no way to revoke that. This is how
    a role would persist `default_transaction_read_only = off` for its next login.
    """
    problems: list[str] = []
    for spec in role_specs(packs):
        row = conn.execute(
            """
            select setconfig from pg_db_role_setting s
            join pg_roles r on r.oid = s.setrole
            where r.rolname = %s and s.setdatabase = 0
            """,
            (spec.name,),
        ).fetchone()
        current = dict(item.split("=", 1) for item in row[0]) if row else {}
        if current != dict(spec.settings):
            problems.append(f"role {spec.name} has unexpected login settings; run bootstrap")

    rows = conn.execute(
        """
        select coalesce(r.rolname, 'every role'), coalesce(d.datname, 'every database')
        from pg_db_role_setting s
        left join pg_roles r on r.oid = s.setrole
        left join pg_database d on d.oid = s.setdatabase
        where (s.setdatabase = 0 and s.setrole = 0)  -- ALTER ROLE ALL SET
           or (s.setdatabase <> 0 and (r.rolname = any(%s) or d.datname = current_database()))
        """,
        (_roles(packs),),
    ).fetchall()
    problems += [f"stored settings for {role} in database {db}" for role, db in rows]
    return problems


def _database_problems(conn: psycopg.Connection[TupleRow], packs: Sequence[PackDb]) -> list[str]:
    problems: list[str] = []
    row = conn.execute(
        "select pg_get_userbyid(datdba) from pg_database where datname = current_database()"
    ).fetchone()
    if row != (OWNER_ROLE,):
        problems.append(f"database is not owned by {OWNER_ROLE}")
    for privilege in ("CONNECT", "TEMPORARY", "CREATE"):
        row = conn.execute(
            "select has_database_privilege(%s, current_database(), %s)", (PUBLIC, privilege)
        ).fetchone()
        if row != (False,):
            problems.append(f"every role has {privilege} on the database")
    for role in _runtime_roles(packs):
        for privilege in ("TEMPORARY", "CREATE"):
            row = conn.execute(
                "select has_database_privilege(%s, current_database(), %s)", (role, privilege)
            ).fetchone()
            if row != (False,):
                problems.append(f"{role} has {privilege} on the database")
    return problems


def _schema_problems(conn: psycopg.Connection[TupleRow], packs: Sequence[PackDb]) -> list[str]:
    usage = {PUBLIC: {APP_ROLE, MAINT_ROLE}}
    for pack in packs:
        usage[pack.read_schema] = {pack.read_role}

    problems: list[str] = []
    schemas = conn.execute(
        f"select n.nspname, n.oid from pg_namespace n where {USER_SCHEMAS}".encode()
    ).fetchall()
    for schema, oid in schemas:
        if schema not in usage:
            problems.append(f"unexpected schema {schema}")
        for role in (PUBLIC, *_runtime_roles(packs)):
            row = conn.execute(
                """
                select has_schema_privilege(%(role)s, %(oid)s, 'USAGE'),
                       has_schema_privilege(%(role)s, %(oid)s, 'CREATE')
                """,
                {"role": role, "oid": oid},
            ).fetchone()
            assert row is not None
            if row[0] and role not in usage.get(schema, set[str]()):
                problems.append(f"{role} has USAGE on schema {schema}")
            if row[1]:
                problems.append(f"{role} has CREATE on schema {schema}")
    return problems


def _ownership_problems(conn: psycopg.Connection[TupleRow], packs: Sequence[PackDb]) -> list[str]:
    # An owner skips grant checks and can change its object's privileges.
    rows = conn.execute(
        """
        select 'schema', nspname, pg_get_userbyid(nspowner) from pg_namespace
        union all select 'relation', relname, pg_get_userbyid(relowner) from pg_class
        union all select 'function', proname, pg_get_userbyid(proowner) from pg_proc
        union all select 'type', typname, pg_get_userbyid(typowner) from pg_type
        """
    ).fetchall()
    runtime = set(_runtime_roles(packs))
    return [f"{role} owns {kind} {name}" for kind, name, role in rows if role in runtime]


def _default_acl_problems(conn: psycopg.Connection[TupleRow], packs: Sequence[PackDb]) -> list[str]:
    """Default privileges silently grant on objects created later, so a stray one is a time bomb."""
    allowed = {(OWNER_ROLE, PUBLIC, "r", APP_ROLE, privilege) for privilege in APP_WRITES} | {
        (OWNER_ROLE, PUBLIC, "S", APP_ROLE, "USAGE")
    }
    for pack in packs:
        allowed.add((OWNER_ROLE, pack.read_schema, "r", pack.read_role, "SELECT"))

    rows = conn.execute(
        """
        select pg_get_userbyid(d.defaclrole), coalesce(n.nspname, 'every schema'), d.defaclobjtype,
               case a.grantee when 0 then 'public' else pg_get_userbyid(a.grantee) end,
               a.privilege_type
        from pg_default_acl d
        left join pg_namespace n on n.oid = d.defaclnamespace
        cross join lateral aclexplode(d.defaclacl) a
        where a.grantee <> d.defaclrole
        """
    ).fetchall()
    return [
        f"default privilege: {row[4]} to {row[3]} on new {row[2]} objects in {row[1]}"
        f" created by {row[0]}"
        for row in rows
        if tuple(row) not in allowed
    ]


def _relation_problems(conn: psycopg.Connection[TupleRow], packs: Sequence[PackDb]) -> list[str]:
    read_schemas = {pack.read_role: pack.read_schema for pack in packs}
    pack_schemas = set(read_schemas.values())

    def allowed(role: str, schema: str, relation: str, privilege: str) -> bool:
        if role == PUBLIC:
            return False
        if role == MAINT_ROLE:
            return (relation, privilege) in MAINT_RELATIONS and schema == PUBLIC
        if role == APP_ROLE:
            if schema in pack_schemas or relation == "schema_migrations":
                return False
            if relation in APP_MAY_NOT_UPDATE and privilege == "UPDATE":
                return False
            if relation in APP_MAY_NOT_DELETE and privilege == "DELETE":
                return False
            return privilege in APP_WRITES
        return privilege == "SELECT" and schema == read_schemas.get(role)

    problems: list[str] = []
    for role in (PUBLIC, *_runtime_roles(packs)):
        # has_any_column_privilege also sees column-level grants. has_table_privilege would not.
        rows = conn.execute(
            f"""
            select n.nspname, c.relname, p.privilege
            from pg_class c
            join pg_namespace n on n.oid = c.relnamespace
            cross join unnest(array['SELECT','INSERT','UPDATE','REFERENCES','DELETE','TRUNCATE',
                                    'TRIGGER']) as p(privilege)
            where c.relkind in ('r', 'v', 'm', 'f', 'p') and {USER_SCHEMAS}
              and case when p.privilege in ('DELETE', 'TRUNCATE', 'TRIGGER')
                       then has_table_privilege(%(role)s, c.oid, p.privilege)
                       else has_any_column_privilege(%(role)s, c.oid, p.privilege) end
            """.encode(),
            {"role": role},
        ).fetchall()
        problems += [
            f"{role} has {privilege} on {schema}.{relation}"
            for schema, relation, privilege in rows
            if not allowed(role, schema, relation, privilege)
        ]
    return problems


def _column_problems(conn: psycopg.Connection[TupleRow]) -> list[str]:
    """The table-level check above says a role may update a table. Which columns?"""
    problems: list[str] = []
    for role, table, privilege, wanted in (
        (MAINT_ROLE, "memory_entry", "UPDATE", MAINT_UPDATE_COLUMNS),
        (MAINT_ROLE, "memory_change", "INSERT", MAINT_INSERT_COLUMNS),
        (APP_ROLE, "proposal", "UPDATE", APP_PROPOSAL_UPDATE_COLUMNS),
        (APP_ROLE, "capability_token", "UPDATE", APP_TOKEN_UPDATE_COLUMNS),
    ):
        rows = conn.execute(
            """
            select a.attname from pg_attribute a
            where a.attrelid = to_regclass(%s) and a.attnum > 0 and not a.attisdropped
              and has_column_privilege(%s, a.attrelid, a.attnum, %s)
            """,
            (f"public.{table}", role, privilege),
        ).fetchall()
        found = {row[0] for row in rows}
        if found != wanted:
            problems.append(f"{role} has {privilege} on {table} columns {sorted(found)}")
    return problems


def _sequence_problems(conn: psycopg.Connection[TupleRow], packs: Sequence[PackDb]) -> list[str]:
    problems: list[str] = []
    for role in (PUBLIC, *_runtime_roles(packs)):
        rows = conn.execute(
            f"""
            select c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace
            where {USER_SCHEMAS}
              -- A case, because SQL may test this before relkind, and it errors on non-sequences.
              and case when c.relkind = 'S'
                       then has_sequence_privilege(%(role)s, c.oid, %(privilege)s)
                       else false end
            """.encode(),
            # The app needs USAGE for serial columns. Nothing needs to set or read a sequence.
            {
                "role": role,
                "privilege": "SELECT, UPDATE" if role == APP_ROLE else "USAGE, SELECT, UPDATE",
            },
        ).fetchall()
        problems += [f"{role} has privileges on sequence {row[0]}" for row in rows]
    return problems


def _function_problems(conn: psycopg.Connection[TupleRow], packs: Sequence[PackDb]) -> list[str]:
    problems: list[str] = []
    for role in (PUBLIC, *_runtime_roles(packs)):
        rows = conn.execute(
            """
            select p.proname from pg_proc p
            where p.pronamespace = 'pg_catalog'::regnamespace and p.proname = any(%s)
              and has_function_privilege(%s, p.oid, 'EXECUTE')
            """,
            (list(REVOKED_FUNCTIONS), role),
        ).fetchall()
        problems += [f"{role} can run {name}; run bootstrap" for name in {row[0] for row in rows}]
    # A grant on one of Postgres's own functions, by name to one of our roles. Setup makes none, and
    # those that read files or signal other sessions are safe only because nobody was given them.
    rows = conn.execute(
        """
        select pg_get_userbyid(a.grantee), p.oid::regprocedure::text
        from pg_proc p cross join lateral aclexplode(p.proacl) a
        where p.pronamespace = 'pg_catalog'::regnamespace and a.grantee <> 0
          and pg_get_userbyid(a.grantee) = any(%s)
        """,
        (_roles(packs),),
    ).fetchall()
    return problems + [f"{role} was given {function}" for role, function in rows]


def _view_problems(conn: psycopg.Connection[TupleRow], packs: Sequence[PackDb]) -> list[str]:
    """CREATE OR REPLACE VIEW drops security_barrier without a word (#37)."""
    rows = conn.execute(
        """
        select n.nspname || '.' || c.relname from pg_class c
        join pg_namespace n on n.oid = c.relnamespace
        where n.nspname = any(%s) and c.relkind = 'v'
          and not coalesce('security_barrier=true' = any(c.reloptions), false)
        """,
        ([pack.read_schema for pack in packs],),
    ).fetchall()
    return [f"the view {row[0]} has no security_barrier" for row in rows]


def _row_security_problems(conn: psycopg.Connection[TupleRow]) -> list[str]:
    # redoubt_owner can switch these off or widen them, so they are worth checking on every run.
    problems: list[str] = []
    for table in sorted({table for table, _, _ in EXPECTED_POLICIES}):
        row = conn.execute(
            "select relrowsecurity, relforcerowsecurity from pg_class where oid = to_regclass(%s)",
            (f"public.{table}",),
        ).fetchone()
        if row != (True, True):
            problems.append(f"row-level security on {table} is not on and forced")
    rows = conn.execute(
        """
        select c.relname, p.polname, pg_get_expr(p.polqual, p.polrelid)
        from pg_policy p join pg_class c on c.oid = p.polrelid
        -- A restrictive policy, one limited to some roles or commands, or a separate write check
        -- all change what the expression means, so only the plain form counts as expected.
        where p.polpermissive and p.polcmd = '*' and p.polroles = '{0}' and p.polwithcheck is null
        """
    ).fetchall()
    total = conn.execute("select count(*) from pg_policy").fetchone()
    found = {tuple(row) for row in rows}
    if found != EXPECTED_POLICIES or total != (len(EXPECTED_POLICIES),):
        problems.append("row-level security policies are not the ones the migrations created")
    return problems


def _trigger_problems(conn: psycopg.Connection[TupleRow]) -> list[str]:
    rows = conn.execute(
        """
        select c.relname, t.tgname, p.proname, t.tgenabled::text
        from pg_trigger t
        join pg_class c on c.oid = t.tgrelid
        join pg_proc p on p.oid = t.tgfoid
        where not t.tgisinternal
        """
    ).fetchall()
    # 'O' is the normal state. 'D' is disabled, and 'R' fires only during replication.
    problems = [f"trigger {name} is not enabled" for _, name, _, state in rows if state != "O"]
    found = {(table, name, function) for table, name, function, _ in rows}
    problems += [
        f"trigger {name} is missing or changed" for _, name, _ in EXPECTED_TRIGGERS - found
    ]
    return problems


def _grant_detail_problems(
    conn: psycopg.Connection[TupleRow], packs: Sequence[PackDb]
) -> list[str]:
    """Grants the has_*_privilege checks cannot see: grant options, and roles we never heard of."""
    rows = conn.execute(
        f"""
        with acls as (
          select n.nspname as name, n.nspacl as acl from pg_namespace n where {USER_SCHEMAS}
          union all
          select n.nspname || '.' || c.relname, c.relacl
          from pg_class c join pg_namespace n on n.oid = c.relnamespace where {USER_SCHEMAS}
          union all
          select n.nspname || '.' || p.proname, p.proacl
          from pg_proc p join pg_namespace n on n.oid = p.pronamespace where {USER_SCHEMAS}
          union all
          select 'default privileges', defaclacl from pg_default_acl
        )
        select acls.name, case a.grantee when 0 then 'public' else pg_get_userbyid(a.grantee) end,
               a.is_grantable
        from acls cross join lateral aclexplode(acls.acl) a
        where a.grantee <> a.grantor
        """.encode()
    ).fetchall()
    known = {PUBLIC, *_roles(packs)}
    problems: list[str] = []
    for name, grantee, grantable in rows:
        if grantee not in known:
            problems.append(f"unknown role {grantee} has a grant on {name}")
        if grantable:
            problems.append(f"{grantee} may pass on its grant on {name}")
    return problems


def _unexpected_object_problems(conn: psycopg.Connection[TupleRow]) -> list[str]:
    """Kinds of object Redoubt does not use today. Each one can route around the grants."""
    checks = (
        ("extension", "select extname from pg_extension where extname <> 'plpgsql'"),
        ("event trigger", "select evtname from pg_event_trigger"),
        ("publication", "select pubname from pg_publication"),
        ("large object", "select oid::text from pg_largeobject_metadata"),
        ("foreign server", "select srvname from pg_foreign_server"),
        (
            "parameter grant",  # e.g. session_replication_role, which stops triggers firing
            "select parname from pg_parameter_acl",
        ),
        (
            "inheritance link",  # reading a parent table skips the RLS of its children
            "select inhrelid::regclass::text || ' from ' || inhparent::regclass::text"
            " from pg_inherits",
        ),
        (
            "rule",  # a rule can copy rows from an RLS table to one without it
            f"select r.rulename from pg_rewrite r join pg_class c on c.oid = r.ev_class"
            f" join pg_namespace n on n.oid = c.relnamespace"
            f" where r.rulename <> '_RETURN' and {USER_SCHEMAS}",
        ),
        (
            "SECURITY DEFINER function",  # runs with its owner's rights, whoever calls it
            f"select p.proname from pg_proc p join pg_namespace n on n.oid = p.pronamespace"
            f" where p.prosecdef and {USER_SCHEMAS}",
        ),
    )
    problems: list[str] = []
    for kind, query in checks:
        rows = conn.execute(query.encode()).fetchall()
        problems += [f"unexpected {kind}: {row[0]}" for row in rows]
    return problems
