-- Money paid into a savings account is not a refund (#122). Every row with money coming in, no
-- category and no pair had a negative `spend`, which is right for a refund to a card and wrong for
-- the bank's interest: "refunds this year" counted it, and it lowered every spending total.
--
-- It is told apart by the account and not by its words, because banks name interest in many ways.
-- So a refund paid into savings is no longer counted either. Money leaving savings still counts.
--
-- Only `spend` changes. CREATE OR REPLACE keeps the columns' order and redoubt_ask's grant. It drops
-- security_barrier (see 0004), so that is set again below.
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
              else (-t.amount_cents / 100.0)::numeric(12,2) end as spend
  from txn t
  join account a on a.id = t.account_id
  left join category c on c.id = t.category_id
  where t.superseded_by is null;

alter view ask.transactions set (security_barrier = true);
