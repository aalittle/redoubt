-- Member memory. See docs/technical-design.md section 8 and ADR 0021.

-- A run acts as one agent and sees that agent's notes and the shared ones. The member themselves
-- sees all of their own. '*' stands for them, and no agent can have that name.
alter policy own_memory on memory_entry
  using (membership_id = nullif(current_setting('app.membership_id', true), '')::uuid
         and (agent is null or agent = nullif(current_setting('app.agent', true), '')
              or current_setting('app.agent', true) = '*'));

alter table memory_change drop constraint memory_change_action_check;
alter table memory_change add constraint memory_change_action_check
  check (action in ('proposed','approved','rejected','deleted','expired','shared','unshared'));

-- The log refers to every entry, so an entry's row stays and only its text goes.
revoke delete on memory_entry from redoubt_app;
