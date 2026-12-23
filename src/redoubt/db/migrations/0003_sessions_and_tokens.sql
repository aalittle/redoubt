-- Sessions and capability tokens for agent runs. See docs/technical-design.md section 5.

-- A session ends after 30 minutes without use, so something must say when it was last used.
alter table session add column last_used_at timestamptz not null default now();

-- A token is for one run. No token was ever stored before this migration, so the table is empty.
alter table capability_token add column run_id uuid not null references run(id);

-- A token's row says what was allowed, to whom and for how long, and a proposal points at it. The
-- app may revoke one. It may not widen one, extend one, or remove the record.
revoke update, delete on capability_token from redoubt_app;
grant update (revoked_at) on capability_token to redoubt_app;
