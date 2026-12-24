-- When each member last looked at the page, so that it can start with what changed since (ADR 0035).
-- One row each, and no history: this is a bookmark, not a record of who was here when.
create table visit (
  membership_id uuid primary key references membership(id),
  since         timestamptz,                         -- when they last looked before this visit
  started_at    timestamptz not null default now(),  -- of this visit
  seen_at       timestamptz not null default now()
);
