-- Helper columns on ask.transactions: the view the local model was measured on (#18, #51).
-- See docs/spikes/r7b.md. Without them the model must work out signs and date ranges itself,
-- and it gets those wrong more often.
--
-- CREATE OR REPLACE can only add columns at the end, so the old columns keep their order and
-- redoubt_ask keeps its grant.
create or replace view ask.transactions as
  select t.id, t.posted_on, (t.amount_cents / 100.0)::numeric(12,2) as amount,
         t.status, t.norm_description as description, c.name as category,
         a.name as account, a.kind as account_kind,
         (t.transfer_pair_id is not null) as is_transfer,
         extract(year from t.posted_on)::int as year,
         to_char(t.posted_on, 'YYYY-MM') as month,
         to_char(t.posted_on, 'YYYY') || '-Q' || to_char(t.posted_on, 'Q') as quarter,
         -- Positive for purchases, negative for refunds, 0 for income and paired transfers, so
         -- SUM(spend) is spending. A transfer with no other side counts: money left the household.
         case when t.transfer_pair_id is not null or c.name is not distinct from 'Income' then 0
              else (-t.amount_cents / 100.0)::numeric(12,2) end as spend
  from txn t
  join account a on a.id = t.account_id
  left join category c on c.id = t.category_id
  where t.superseded_by is null;
