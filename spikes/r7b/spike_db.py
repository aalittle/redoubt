"""Spike (issue #5): a throwaway database holding the hand-made data, plus a read-only role.

This is not the query isolation design (issue #8). It borrows the parts the measurement needs.
"""

import secrets
from pathlib import Path

import psycopg
from data import Row, build_rows
from psycopg import sql

REPO_ROOT = Path(__file__).resolve().parents[2]
DB_NAME = "redoubt_spike"
READER = "spike_reader"


def _admin_password() -> str:
    for line in (REPO_ROOT / ".env").read_text().splitlines():
        if line.startswith("POSTGRES_PASSWORD="):
            return line.split("=", 1)[1]
    raise RuntimeError("POSTGRES_PASSWORD not found in .env")


def _admin(dbname: str) -> psycopg.Connection:
    return psycopg.connect(
        host="127.0.0.1",
        user="postgres",
        password=_admin_password(),
        dbname=dbname,
        autocommit=True,
    )


def rebuild(rows: list[Row] | None = None) -> str:
    """Recreate the spike database. Returns the read-only role's connection string."""
    rows = rows if rows is not None else build_rows()
    password = secrets.token_urlsafe(24)
    with _admin("redoubt") as admin:
        admin.execute(
            sql.SQL("drop database if exists {} with (force)").format(sql.Identifier(DB_NAME))
        )
        admin.execute(sql.SQL("create database {}").format(sql.Identifier(DB_NAME)))
        admin.execute(f"drop role if exists {READER}")
        admin.execute(
            sql.SQL("create role {} login password {}").format(
                sql.Identifier(READER), sql.Literal(password)
            )
        )
    with _admin(DB_NAME) as admin:
        admin.execute("revoke all on schema public from public")
        admin.execute("create schema ask")
        admin.execute("create schema base")  # not granted: only the view is readable
        admin.execute(
            """create table base.txn (
                 id serial primary key,
                 posted_on date not null,
                 amount numeric(12,2) not null,
                 status text not null,
                 description text not null,
                 category text,
                 account text not null,
                 account_kind text not null,
                 is_transfer boolean not null
               )"""
        )
        with admin.cursor() as cur:
            cur.executemany(
                """insert into base.txn
                   (posted_on, amount, status, description, category, account, account_kind,
                    is_transfer)
                   values (%s, %s, %s, %s, %s, %s, %s, %s)""",
                [
                    (
                        r.posted_on,
                        r.amount,
                        r.status,
                        r.description,
                        r.category,
                        r.account,
                        r.account_kind,
                        r.is_transfer,
                    )
                    for r in rows
                ],
            )
        # The read surface does the awkward work, so natural SQL gives the right answer:
        # spend is positive for purchases, negative for refunds, and 0 for transfers and income.
        # Not null: Postgres sorts nulls first under DESC, so "most spent" would return nothing.
        admin.execute(
            """create view ask.transactions as
               select id, posted_on,
                      extract(year from posted_on)::int as year,
                      to_char(posted_on, 'YYYY-MM') as month,
                      to_char(posted_on, 'YYYY') || '-Q' || to_char(posted_on, 'Q') as quarter,
                      case when is_transfer or category is not distinct from 'Income' then 0
                           else -amount end as spend,
                      amount, status, description, category, account, account_kind, is_transfer
               from base.txn"""
        )
        admin.execute(f"grant usage on schema ask to {READER}")
        admin.execute(f"grant select on ask.transactions to {READER}")
        _create_money_views(admin)
        admin.execute(f"alter role {READER} set default_transaction_read_only = on")
    return f"host=127.0.0.1 dbname={DB_NAME} user={READER} password={password}"


def _create_money_views(admin: psycopg.Connection) -> None:
    """Issue #26: a read surface that does the hard steps, in its own schema.

    Kept apart from ask.transactions so the frozen #18 baseline and every gold answer are
    unchanged: gold runs against base.txn or ask.transactions, never these views.
    """
    admin.execute("create schema money")
    admin.execute(
        r"""create view money.transactions as
           select posted_on,
                  extract(year from posted_on)::int as year,
                  to_char(posted_on, 'YYYY-MM') as month,
                  to_char(posted_on, 'YYYY') || '-Q' || to_char(posted_on, 'Q') as quarter,
                  trim(to_char(posted_on, 'Day')) as weekday,
                  case when is_transfer or category is not distinct from 'Income' then 0
                       else -amount end as spend,
                  case when category is not distinct from 'Income' then amount
                       else 0 end as income,
                  amount, status,
                  description,
                  regexp_replace(regexp_replace(description, ' REFUND$', ''),
                                 '\s+\S*[0-9]\S*$', '') as merchant,
                  coalesce(category, 'Uncategorized') as category,
                  account, account_kind, is_transfer
           from base.txn"""
    )
    # Every month and spending category, zero-filled, so "months with no X" and averages over
    # months need no generate_series in the model's SQL.
    admin.execute(
        """create view money.monthly_spend as
           with months as (
             select to_char(m, 'YYYY-MM') as month
             from generate_series(
               (select date_trunc('month', min(posted_on)) from base.txn),
               (select date_trunc('month', max(posted_on)) from base.txn),
               interval '1 month') as m
           ), categories as (
             select distinct category from money.transactions
             where category not in ('Income', 'Transfer')
           )
           select months.month, categories.category,
                  coalesce(sum(t.spend), 0) as spend,
                  count(t.posted_on) filter (where t.spend > 0) as purchases
           from months cross join categories
           left join money.transactions t
             on t.month = months.month and t.category = categories.category
           group by months.month, categories.category"""
    )
    admin.execute(f"grant usage on schema money to {READER}")
    admin.execute(f"grant select on money.transactions, money.monthly_spend to {READER}")


def run_query(
    conninfo: str, query: str, row_limit: int = 501, params: list[object] | None = None
) -> tuple[list[str], list[tuple[object, ...]]]:
    """Run one statement read-only, with a limit and a timeout. Raises on any SQL error."""
    # Models end statements with `;` and may end with a comment. Either would break the wrap.
    # Issue #8 must handle this too.
    cleaned = query.strip().removesuffix(";").strip()
    wrapped = f"select * from (\n{cleaned}\n) as q limit {row_limit}"
    with psycopg.connect(conninfo, options="-c statement_timeout=5000") as conn:
        with conn.cursor() as cur:
            cur.execute(wrapped.encode(), params, prepare=True)
            names = [d.name for d in cur.description or []]
            rows = cur.fetchall()
        conn.rollback()
    return names, rows
