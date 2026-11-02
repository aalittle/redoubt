-- Harness tables and grants. See docs/technical-design.md §2. Runs as redoubt_owner.
-- gen_random_uuid() has been built into Postgres since 13, so pgcrypto is not needed.

-- Lock down the schema before creating anything in it. Every role otherwise gets USAGE through
-- PUBLIC, including each pack's read role, which has no business seeing these tables.
revoke all on schema public from public;
grant usage on schema public to redoubt_app, redoubt_maint;

-- Every table and sequence redoubt_owner creates from here on, in this and in pack migrations.
-- Default privileges apply only to objects created after this statement. schema_migrations was
-- created earlier by the runner, so redoubt_app gets nothing on it.
alter default privileges for role redoubt_owner in schema public
  grant select, insert, update, delete on tables to redoubt_app;
alter default privileges for role redoubt_owner in schema public
  grant usage on sequences to redoubt_app;          -- serial columns need this; identity columns do not

create table household (
  id           uuid primary key default gen_random_uuid(),
  name         text not null,
  data_origin  text not null default 'real' check (data_origin in ('synthetic','real')),
  created_at   timestamptz not null default now()
);
create unique index one_household on household ((true));   -- at most one row

-- The API route needs data_origin = 'synthetic' (rule 7 in CLAUDE.md). This fails closed: a new
-- household is 'real' unless it says otherwise, and real data can never be relabelled as synthetic.
create function forbid_real_to_synthetic() returns trigger language plpgsql as $$
begin
  if old.data_origin = 'real' and new.data_origin = 'synthetic' then
    raise exception 'data_origin cannot change from real to synthetic' using errcode = '42501';
  end if;
  return new;
end $$;
create trigger household_data_origin before update on household
  for each row execute function forbid_real_to_synthetic();
-- The trigger sees updates only. Deleting the row and inserting a 'synthetic' one in a single
-- statement would keep every foreign key valid and relabel real data, so the app cannot delete it.
-- The revoke comes after the default privileges take effect, further down.

create table app_user (
  id           uuid primary key default gen_random_uuid(),
  display_name text not null unique
);

create table membership (
  id           uuid primary key default gen_random_uuid(),
  household_id uuid not null references household(id),
  user_id      uuid not null references app_user(id),
  role         text not null check (role in ('owner','viewer')),
  api_opt_in   boolean not null default false,
  unique (household_id, user_id)
);

create table session (
  id            uuid primary key default gen_random_uuid(),
  membership_id uuid not null references membership(id),
  surface       text not null check (surface in ('cli','web')),
  started_at    timestamptz not null default now(),
  ended_at      timestamptz
);

create table capability_token (
  jti           uuid primary key,              -- token id, also inside the signed token
  membership_id uuid not null references membership(id),
  session_id    uuid not null references session(id),
  agent         text not null,                -- tokens are per (membership, agent, tool, effect)
  tool          text not null,
  effect        text not null check (effect in ('read','propose_write','write','exec','delegate')),
  issued_at     timestamptz not null,
  expires_at    timestamptz not null,
  revoked_at    timestamptz
);

create table run (
  id            uuid primary key,              -- generated in Python, so a trace can start with Postgres down
  session_id    uuid not null references session(id),
  agent         text not null,                -- exactly one agent per run
  parent_run    uuid references run(id),      -- reserved for delegation; null in v1
  started_at    timestamptz not null default now(),
  ended_at      timestamptz,
  stop_reason   text,
  trace_path    text not null,                 -- the JSONL file is the full trace
  tokens_in     int not null default 0,
  tokens_out    int not null default 0
);

create table proposal (
  id             uuid primary key default gen_random_uuid(),
  run_id         uuid references run(id),      -- null for proposals raised by import or the categorize job
  proposed_by    uuid not null references membership(id),
  agent          text not null,
  tool           text,
  kind           text not null,                -- e.g. 'set_category', 'add_rule', 'memory_write'
  payload        jsonb not null,               -- exactly what will be applied; never memory text
  reason         text not null,                -- why; shown on the card labelled "written by the model"
  affected_rows  int,                          -- preview: how many rows this would change
  capability_jti uuid references capability_token(jti),  -- required when run_id is set
  check ((run_id is null) = (capability_jti is null)),
  status         text not null default 'pending'
                 check (status in ('pending','approved','rejected','expired','applied','failed')),
  created_at     timestamptz not null default now(),
  expires_at     timestamptz not null
);

create table approval (
  id            uuid primary key default gen_random_uuid(),
  proposal_id   uuid not null unique references proposal(id),
  decided_by    uuid not null references membership(id),
  decision      text not null check (decision in ('approved','rejected')),
  note          text,
  decided_at    timestamptz not null default now()
);

create table import_batch (                    -- a person-run import counts as its own approval
  id            uuid primary key default gen_random_uuid(),
  imported_by   uuid not null references membership(id),
  file_sha256   text not null,
  profile       text not null,                 -- which import profile (column map, sign) was used
  rows_seen     int not null,
  rows_added    int not null,
  rows_superseded int not null,                -- pending rows replaced by their posted version
  imported_at   timestamptz not null default now()
);

create table write_log (                       -- append-only audit: who, what, why, approval
  id            bigint generated always as identity primary key,
  proposal_id   uuid references proposal(id),
  approval_id   uuid references approval(id),
  import_batch  uuid references import_batch(id),
  check ((proposal_id is not null and approval_id is not null and import_batch is null)
      or (proposal_id is null and approval_id is null and import_batch is not null)),
  applied_by    uuid not null references membership(id),
  target_table  text not null,
  target_id     text not null,
  before        jsonb,
  after         jsonb,
  applied_at    timestamptz not null default now()
);

create table memory_entry (
  id            uuid primary key default gen_random_uuid(),
  membership_id uuid not null references membership(id),
  agent         text,                          -- null = shared across this member's agents
  type          text not null,                 -- declared by the pack; registry checks it
  status        text not null default 'pending' check (status in ('pending','live','rejected','deleted')),
  content       text,                          -- the ONLY copy of the text; null once deleted or rejected
  source_run    uuid references run(id),
  created_at    timestamptz not null default now(),
  expires_at    timestamptz,                   -- null = keep until deleted
  deleted_at    timestamptz,
  check ((status in ('pending','live')) = (content is not null)),
  check ((status = 'deleted') = (deleted_at is not null))
);
alter table memory_entry enable row level security;
alter table memory_entry force row level security;   -- owners are NOT exempt
create policy own_memory on memory_entry
  using (membership_id = nullif(current_setting('app.membership_id', true), '')::uuid
         and (agent is null or agent = nullif(current_setting('app.agent', true), '')));
  -- unset variables -> null -> no rows: fails closed.
  -- nullif matters: once a transaction that set the variable ends, it reads as '' rather than
  -- unset, and ''::uuid would raise an error instead of matching nothing.

create table memory_change (                   -- log of every memory change; never holds content
  id            bigint generated always as identity primary key,
  memory_id     uuid not null references memory_entry(id),
  membership_id uuid not null references membership(id),   -- whose memory
  actor_id      uuid references membership(id),            -- who did it; null for the retention job
  action        text not null check (action in ('proposed','approved','rejected','deleted','expired')),
  content_sha256 text,                         -- lets an audit prove which text, without keeping it
  at            timestamptz not null default now()
);

-- Personal, like memory_entry. Without this the app could read another member's hashes, and a hash
-- of a short text can be guessed. Identity comes from the same variable as above.
alter table memory_change enable row level security;
alter table memory_change force row level security;
create policy own_memory_changes on memory_change
  using (membership_id = nullif(current_setting('app.membership_id', true), '')::uuid);

create table budget_ledger (
  id            bigint generated always as identity primary key,
  membership_id uuid not null references membership(id),
  session_id    uuid not null references session(id),
  run_id        uuid references run(id),
  agent         text not null,
  route         text not null check (route in ('rules','classifier','local','api')),
  tokens_in     int not null,
  tokens_out    int not null,
  at            timestamptz not null default now()
);
create index on budget_ledger (membership_id, at);

-- The two audit logs are append-only at run time. The default privileges above granted more.
revoke update, delete on write_log, memory_change from redoubt_app;
revoke delete on household from redoubt_app;

-- The retention job: find expired entries for every member (hence BYPASSRLS on the role), erase
-- their text, and log it. Column-level grants stop it reassigning an entry or naming an actor,
-- and the triggers stop it using those columns for anything but erasing an expired entry.
grant select on memory_entry to redoubt_maint;
grant update (status, content, deleted_at) on memory_entry to redoubt_maint;
grant insert (memory_id, membership_id, action, content_sha256) on memory_change to redoubt_maint;

-- `is not true`, not `not (...)`: expires_at can be null, a null condition is not true, and
-- plain `if not (null)` would let the update through.
create function maint_may_only_erase() returns trigger language plpgsql as $$
begin
  if current_user = 'redoubt_maint'
     and (old.expires_at <= now()
          and new.content is null and new.status = 'deleted' and new.deleted_at is not null)
         is not true then
    raise exception 'redoubt_maint may only erase expired memory' using errcode = '42501';
  end if;
  return new;
end $$;
create trigger memory_entry_maint_guard before update on memory_entry
  for each row execute function maint_may_only_erase();

create function maint_may_only_log_expiry() returns trigger language plpgsql as $$
begin
  if current_user = 'redoubt_maint' and new.action <> 'expired' then
    raise exception 'redoubt_maint may only log expiry' using errcode = '42501';
  end if;
  return new;
end $$;
create trigger memory_change_maint_guard before insert on memory_change
  for each row execute function maint_may_only_log_expiry();

-- Firing a trigger needs no EXECUTE, so nobody needs to call these directly.
revoke all on function forbid_real_to_synthetic() from public;
revoke all on function maint_may_only_erase() from public;
revoke all on function maint_may_only_log_expiry() from public;
