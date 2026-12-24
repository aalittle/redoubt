-- What a regular payment is for, once a person has approved it (ADR 0046). One kind counts for a store at
-- a time, the newest. An old one is marked and not deleted, as a rule is.
create table payment_kind (
  id          serial primary key,
  store       text not null,                     -- as stores.py called it then
  kind        text not null,                     -- one of payment_kinds.py's list
  proposal_id uuid,                              -- the approved proposal that created it
  created_at  timestamptz not null default now(),
  removed_at  timestamptz
);

create view ask.payment_kinds with (security_barrier = true) as
  select id, store, kind from payment_kind where removed_at is null;
