-- Home shows how much a category could still come to (#143), so the read role has to see what is
-- suggested for a row that has no category yet. It gets the suggested name and nothing else: not
-- who or what suggested it, and not the suggestions a person has already decided.
--
-- `suggested_category` is new and last, because CREATE OR REPLACE can only add columns at the end.
-- The others are as in 0005. It drops security_barrier (see 0004), so that is set again below.
create or replace view ask.transactions as
  select t.id, t.posted_on, (t.amount_cents / 100.0)::numeric(12,2) as amount,
         t.status, t.norm_description as description, c.name as category,
         a.name as account, a.kind as account_kind,
         (t.transfer_pair_id is not null) as is_transfer,
         extract(year from t.posted_on)::int as year,
         to_char(t.posted_on, 'YYYY-MM') as month,
         to_char(t.posted_on, 'YYYY') || '-Q' || to_char(t.posted_on, 'Q') as quarter,
         -- Positive for purchases, negative for refunds. 0 for income, paired transfers, money paid
         -- into savings, and categories left out of totals, so SUM(spend) is spending. A transfer
         -- with no other side counts when money left the household, unless its category is left out.
         case when t.transfer_pair_id is not null or c.name is not distinct from 'Income'
                or c.in_totals is false or (a.kind = 'savings' and t.amount_cents > 0) then 0
              else (-t.amount_cents / 100.0)::numeric(12,2) end as spend,
         -- What is suggested for a row that has no category, while it waits for a person. Nobody has
         -- agreed to it, so it must never be counted as the category.
         case when t.category_id is null then
           (select case when count(distinct s.category_id) = 1 then min(sc.name) end
              from category_suggestion s join category sc on sc.id = s.category_id
             where s.txn_id = t.id and s.status = 'pending') end as suggested_category
  from txn t
  join account a on a.id = t.account_id
  left join category c on c.id = t.category_id
  where t.superseded_by is null;

alter view ask.transactions set (security_barrier = true);
