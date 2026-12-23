-- A view that hides rows, or columns, from redoubt_ask must apply its own filter before any
-- condition the generated SQL adds. Without security_barrier, Postgres may run a cheap function
-- from that SQL on a hidden row first, and an error message could then quote it (#37).
-- CREATE OR REPLACE VIEW drops this option, so a migration that replaces a view must set it again.
alter view ask.transactions set (security_barrier = true);
alter view ask.categories set (security_barrier = true);
