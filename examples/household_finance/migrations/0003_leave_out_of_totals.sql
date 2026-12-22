-- A category can be left out of spending totals (#89, ADR 0016): a payment to a card, a move to
-- savings. `Income` is out by its name already, and stays so.
alter table category add column in_totals boolean not null default true;

-- Only `spend` changes. CREATE OR REPLACE keeps the columns' order and redoubt_ask's grant.
create or replace view ask.transactions as
  select t.id, t.posted_on, (t.amount_cents / 100.0)::numeric(12,2) as amount,
         t.status, t.norm_description as description, c.name as category,
         a.name as account, a.kind as account_kind,
         (t.transfer_pair_id is not null) as is_transfer,
         extract(year from t.posted_on)::int as year,
         to_char(t.posted_on, 'YYYY-MM') as month,
         to_char(t.posted_on, 'YYYY') || '-Q' || to_char(t.posted_on, 'Q') as quarter,
         -- Positive for purchases, negative for refunds. 0 for income, paired transfers, and
         -- categories left out of totals, so SUM(spend) is spending. A transfer with no other
         -- side counts unless its category is left out: money left the household.
         case when t.transfer_pair_id is not null or c.name is not distinct from 'Income'
                or c.in_totals is false then 0
              else (-t.amount_cents / 100.0)::numeric(12,2) end as spend
  from txn t
  join account a on a.id = t.account_id
  left join category c on c.id = t.category_id
  where t.superseded_by is null;

create or replace view ask.categories as select id, name, parent_id, in_totals from category;
