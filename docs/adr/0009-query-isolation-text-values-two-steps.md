# ADR 0009: Generated SQL runs in two steps and returns every value as text

Status: accepted, Nov 1, 2026

## Context

The design said to run `select * from (<sql>) as q limit 501` with `prepare=True`, through a named cursor, and then cut values to 1,000 characters. Building it showed two parts of that cannot work as written:

- **`prepare=True` and a named cursor cannot be combined.** psycopg's `ServerCursor.execute` raises `TypeError` on `prepare`. It uses the extended protocol internally, but that is not a setting we control or can test by removing.
- **Cutting a value in Python is too late.** With `select *`, the server sends the whole value. A 100 MB string is already in the harness's memory by the time Python can shorten it, which fails the design's own test ("cut, without the harness's memory growing"). The cut has to happen on the server, which needs a function around each column, which needs the column list.

## Decision

`run_generated_sql` does two steps, both over the same wrap:

1. **Probe.** `select * from (<sql>) as q limit 0` with `prepare=True`. This rejects more than one statement and returns the column names and types. `limit 0` builds the plan and produces no row.
2. **Projection.** `select left(c1::text, 1001), ... from (<sql>) as q(c1, ...) limit 501` through a named cursor, fetched one row at a time. The aliases are our own, so the model's column names never enter this text, and duplicate names work.

Every value comes back as `str | None`, with its original SQL type name alongside. A cast to `text` is the one operation every Postgres type supports, so the cap has no list of types to get wrong.

Rows come one at a time because the byte budget has to stop the download, not just the return value. One row is at most about 6.6 MB (1,664 columns of 1,001 four-byte characters).

## Rejected

- **Named cursor only, relying on psycopg's internal extended protocol.** It would work today. But the single-statement control would be a detail of a library, with nothing in this repo that a test can remove to show it matters.
- **`DECLARE` by hand with `prepare=True`, and `FETCH` by hand.** One step fewer, but no column list without reaching into libpq, so no server-side cap.
- **Keeping SQL types for small types (integers, dates, booleans), capping only the rest.** Needs a list of which types are small. `numeric` runs to about 147,000 characters and is the type this project uses for money. And psycopg raises on some valid values, such as `'infinity'::date`, which then have to be handled too.
- **A client-side cap with `PQsetSingleRowMode` or chunked rows.** Single-row mode still buffers a whole row, and a row can hold a 1 GB value.

## Cost

- Callers get `"12.50"`, not `Decimal("12.50")`, and parse if they need a number. For the agent's use this changes nothing: the model reads text, and text has no float rounding trap.
- Booleans read `true` and `false`, in Postgres's text form.
- Two planning passes per query, and one round trip per row. On localhost, 501 rows costs milliseconds.
- A query can be run in the projection step only after it passed the probe, but the two are different statement texts around the same SQL. Tests cover escaping the wrap in both.
