-- Household finance pack: tables, the ask.* views, and the read role's grants.
-- See docs/technical-design.md §2. Runs as redoubt_owner, after the harness migrations.
-- Tables here get redoubt_app's privileges from the default privileges the harness set.

create table account (
  id           uuid primary key default gen_random_uuid(),
  household_id uuid not null references household(id),
  name         text not null,                  -- "Visa ...1234" style, never a full number
  kind         text not null check (kind in ('checking','savings','credit','other'))
);

create table category (
  id         serial primary key,
  name       text not null unique,
  parent_id  int references category(id)
);

create table txn (
  id              uuid primary key default gen_random_uuid(),
  account_id      uuid not null references account(id),
  posted_on       date not null,
  amount_cents    bigint not null,             -- negative = money out
  status          text not null check (status in ('posted','pending')),
  raw_description text not null,
  norm_description text not null,
  category_id     int references category(id),
  category_source text check (category_source in ('rule','model','human')),
  category_confidence real,
  transfer_pair_id uuid,
  import_batch    uuid not null references import_batch(id),
  dedupe_key      text not null,               -- includes an occurrence index
  superseded_by   uuid references txn(id),     -- a pending row replaced by its posted version
  unique (account_id, dedupe_key)
);

create table import_profile (                  -- banks disagree on columns and signs
  name         text primary key,
  column_map   jsonb not null,                 -- which CSV column is date, amount, debit, credit, description
  sign         smallint not null check (sign in (1,-1)),  -- multiply to get "money out is negative"
  date_format  text not null
);

create table rule (
  id           serial primary key,
  pattern      text not null check (length(pattern) >= 3),   -- no empty or near-empty catch-alls
  match_kind   text not null check (match_kind in ('exact','prefix','contains')),
  category_id  int not null references category(id),
  priority     int not null default 100,       -- lower runs first; ties broken by id
  proposal_id  uuid,                           -- the approved proposal that created it
  created_at   timestamptz not null default now(),
  unique (pattern, match_kind)
);

create table category_suggestion (             -- the review queue; nothing here touches txn until approved
  id           bigint generated always as identity primary key,
  txn_id       uuid not null references txn(id),
  job_id       uuid not null,                  -- one `redoubt categorize` run
  category_id  int references category(id),    -- null = model abstained
  source       text not null check (source in ('rule','classifier','model')),
  rule_id      int references rule(id),
  confidence   real,
  status       text not null default 'pending' check (status in ('pending','approved','rejected','corrected')),
  decided_by   uuid,
  decided_at   timestamptz
);

create table flag_dismissal (                  -- "mark expected, stop flagging"
  id           serial primary key,
  norm_description text not null,
  amount_band_cents int8range,
  proposal_id  uuid
);

-- Read-only surface for generated SQL. Only these are visible to redoubt_ask.
-- The views run with redoubt_owner's rights, so redoubt_ask needs no grant on the tables under them.
-- raw_description is deliberately left out: only the normalized text reaches the model.
create schema ask;

create view ask.transactions as
  select t.id, t.posted_on, (t.amount_cents / 100.0)::numeric(12,2) as amount,
         t.status, t.norm_description as description, c.name as category,
         a.name as account, a.kind as account_kind,
         (t.transfer_pair_id is not null) as is_transfer
  from txn t
  join account a on a.id = t.account_id
  left join category c on c.id = t.category_id
  where t.superseded_by is null;               -- a pending row replaced by its posted version is hidden

create view ask.categories as select id, name, parent_id from category;

-- After the views exist: GRANT ... ON ALL TABLES covers only what already exists.
grant usage on schema ask to redoubt_ask;
grant select on all tables in schema ask to redoubt_ask;      -- views count as tables here
alter default privileges for role redoubt_owner in schema ask grant select on tables to redoubt_ask;
