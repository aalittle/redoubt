# ADR 0008: Role passwords reach Postgres only as SCRAM verifiers

Status: accepted, Nov 1, 2026

## Context

The design said passwords are "passed as values, never pasted into SQL text". That cannot be done literally. `CREATE ROLE` and `ALTER ROLE` are utility statements, and Postgres has no bound parameters for those. Client-side quoting, such as `psycopg.sql.Literal`, puts the plain password in the statement text, where `log_statement` or `pg_stat_activity` can show it.

## Decision

Bootstrap hashes the password in the client with libpq (`PQencryptPasswordConn`, exposed by psycopg as `pgconn.encrypt_password`) and sends only the resulting SCRAM-SHA-256 verifier. This is what psql's `\password` does. The plain password never leaves the Python process. Logging in does not send it either, because SCRAM proves knowledge of the password without transmitting it.

A verifier can still be attacked offline if someone captures it. So the transaction that sends one also sets `log_statement = 'none'`, `log_min_duration_statement = -1` and `log_min_error_statement = 'panic'`, all with `SET LOCAL`.

`.env` is the source of truth. Bootstrap recomputes the verifier from the `.env` password using the stored salt and iteration count, and changes the role only if the two differ. Comparing this way needs no login attempt, adds no failed logins to the server log, and works when a read role is at its connection limit.

Passwords must be ASCII. libpq normalises non-ASCII passwords (SASLprep) and the Python comparison does not, so a non-ASCII password could look changed on every run.

## Rejected

- **`psycopg.sql.Literal` with the plain password.** The plain password would appear in server logs whenever statement logging is on.
- **A `DO` block or function that takes the password as a parameter.** The parameter is bound, but the password still goes to the server, and an error's context can log the inner statement.
- **Never updating an existing role's password.** Simple, but changing `.env` would then make logins fail while bootstrap reports success.
- **A login attempt to detect a changed password.** Fills the server log with failed logins, can hit the connection limit, and needs matching on a locale-dependent error message.

## Cost

About ten lines of SCRAM arithmetic in `bootstrap.py`, tested by a real round trip (change the password, log in with the new one, fail with the old one). `pg_stat_activity` could still show the verifier to another superuser for the moment the statement runs.
