-- What a person was shown is what gets applied (ADR 0014). See docs/technical-design.md section 5.
--
-- 0001's default privileges let redoubt_app change any column of a proposal, so a payload could be
-- edited between showing it and approving it. The app may now change only the status. A changed
-- mind is a new proposal. Decisions are append-only, like write_log.
revoke update, delete on proposal from redoubt_app;
grant update (status) on proposal to redoubt_app;
revoke update, delete on approval from redoubt_app;
