-- One purchase can be left out of spending totals (ADR 0034), as a whole category can since 0003. A
-- gift someone paid back, or a purchase made for work, belongs in its category and in no total.
alter table txn add column in_totals boolean not null default true;

-- `left_out` is new and last, because CREATE OR REPLACE can only add columns at the end. An answer
-- has to say what it leaves out, so the read role must be able to see which rows those are. `spend`
-- is 0 for them too. The others are as in 0006. It drops security_barrier (see 0004), so that is set
-- again below.
create or replace view ask.transactions as
  select t.id, t.posted_on, (t.amount_cents / 100.0)::numeric(12,2) as amount,
         t.status, t.norm_description as description, c.name as category,
         a.name as account, a.kind as account_kind,
         (t.transfer_pair_id is not null) as is_transfer,
         extract(year from t.posted_on)::int as year,
         to_char(t.posted_on, 'YYYY-MM') as month,
         to_char(t.posted_on, 'YYYY') || '-Q' || to_char(t.posted_on, 'Q') as quarter,
         -- Positive for purchases, negative for refunds. 0 for income, paired transfers, money paid
         -- into savings, and categories or single rows left out of totals, so SUM(spend) is
         -- spending. A transfer with no other side counts when money left the household, unless it
         -- or its category is left out.
         case when t.transfer_pair_id is not null or c.name is not distinct from 'Income'
                or c.in_totals is false or not t.in_totals
                or (a.kind = 'savings' and t.amount_cents > 0) then 0
              else (-t.amount_cents / 100.0)::numeric(12,2) end as spend,
         -- What is suggested for a row that has no category, while it waits for a person. Nobody has
         -- agreed to it, so it must never be counted as the category.
         case when t.category_id is null then
           (select case when count(distinct s.category_id) = 1 then min(sc.name) end
              from category_suggestion s join category sc on sc.id = s.category_id
             where s.txn_id = t.id and s.status = 'pending') end as suggested_category,
         not t.in_totals as left_out             -- this one row, whatever its category
  from txn t
  join account a on a.id = t.account_id
  left join category c on c.id = t.category_id
  where t.superseded_by is null;

alter view ask.transactions set (security_barrier = true);
