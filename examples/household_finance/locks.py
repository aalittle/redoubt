"""The one order in which several transactions and the suggestions for them are locked."""

from collections.abc import Iterable
from typing import Any
from uuid import UUID

import psycopg


def hold_rows(conn: psycopg.Connection[Any], txns: Iterable[UUID]) -> None:
    """Lock these transactions, and then every suggestion, before several of them change.

    In this order, because `apply_set_category` takes a transaction and then its suggestion. The
    jobs lock the suggestions the same way, so none is replaced while this one goes on.
    """
    conn.execute(
        "select 1 from txn where id = any(%s) order by id for no key update", (list(txns),)
    )
    conn.execute("lock table category_suggestion in share row exclusive mode")
