-- Caps a household owner set. No row, or a null, means the default in routing.py.
create table budget_cap (
  membership_id  uuid not null references membership(id),
  route          text not null check (route in ('local','api')),
  session_tokens bigint check (session_tokens >= 0),
  month_tokens   bigint check (month_tokens >= 0),
  primary key (membership_id, route)
);
revoke delete on budget_cap from redoubt_app;

-- What was used is a record. If the app could edit it, a cap would mean nothing.
revoke update, delete on budget_ledger from redoubt_app;
create index on budget_ledger (session_id);
