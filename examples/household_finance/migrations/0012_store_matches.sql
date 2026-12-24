-- A person can say that two names are one store (ADR 0042). `names` holds every way the two were
-- written then, so that a later import can't move one of them to another store. A match is taken
-- back by marking it, as a rule is: the row stays, so that it is not suggested again.
create table store_match (
  id          serial primary key,
  name        text not null,                     -- the one that is not used any more
  store       text not null check (store <> name),
  names       text[] not null,
  proposal_id uuid,                              -- the approved proposal that created it
  created_at  timestamptz not null default now(),
  removed_at  timestamptz
);

-- The read role works out which rows belong to a store, so it has to know the matches in use.
create view ask.store_matches with (security_barrier = true) as
  select id, store, names from store_match where removed_at is null;
