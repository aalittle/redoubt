-- One purchase can hold things of several categories (ADR 0060). A part is an amount taken out of
-- the purchase and filed somewhere else. What is left keeps the purchase's own category, and is
-- worked out below, never stored. So the parts and the rest always add up to the bank's amount.
create table txn_part (
  id           serial primary key,
  txn_id       uuid not null references txn(id),
  category_id  int not null references category(id),
  amount_cents bigint not null check (amount_cents < 0),  -- money out, as in txn
  proposal_id  uuid,                                      -- the approved proposal that made it
  unique (txn_id, category_id)
);

-- A split purchase is several rows here, one for each part, with the same id. So a sum counts the
-- parts and never the whole as well. `part_of` is new and last, because CREATE OR REPLACE can only
-- add columns at the end: the whole purchase, or null for one that is not split. The rest is as in
-- 0014. It drops security_barrier (see 0004), so that is set again below.
create or replace view ask.transactions as
  select t.id, t.posted_on, (p.amount_cents / 100.0)::numeric(12,2) as amount,
         t.status, t.norm_description as description, c.name as category,
         a.name as account, a.kind as account_kind,
         (t.transfer_pair_id is not null) as is_transfer,
         extract(year from t.posted_on)::int as year,
         to_char(t.posted_on, 'YYYY-MM') as month,
         to_char(t.posted_on, 'YYYY') || '-Q' || to_char(t.posted_on, 'Q') as quarter,
         -- Positive for purchases, negative for refunds. 0 for income, paired transfers, money paid
         -- into savings, categories or single rows left out of totals, and money in that a person
         -- has not yet said is a refund, so SUM(spend) is spending. A transfer with no other side
         -- counts when money left the household, unless it or its category is left out.
         case when t.transfer_pair_id is not null or c.name is not distinct from 'Income'
                or c.in_totals is false or not t.in_totals
                or (a.kind = 'savings' and t.amount_cents > 0)
                or (t.category_id is null and t.money_in is not null
                    and t.money_in_answer is distinct from 'refund') then 0
              else (-p.amount_cents / 100.0)::numeric(12,2) end as spend,
         -- What is suggested for a row that has no category, while it waits for a person. Nobody has
         -- agreed to it, so it must never be counted as the category.
         case when p.category_id is null then
           (select case when count(distinct s.category_id) = 1 then min(sc.name) end
              from category_suggestion s join category sc on sc.id = s.category_id
             where s.txn_id = t.id and s.status = 'pending') end as suggested_category,
         not t.in_totals as left_out,            -- this one row, whatever its category
         -- Only while the answer still matters: a category, or a pair, says what the row is.
         case when t.category_id is null and t.transfer_pair_id is null
              then t.money_in end as money_in,
         case when t.category_id is null and t.transfer_pair_id is null
              then t.money_in_answer end as money_in_answer,
         case when p.split then (-t.amount_cents / 100.0)::numeric(12,2) end as part_of
  from (
    select w.id as txn_id, w.category_id, w.amount_cents - coalesce(s.cents, 0) as amount_cents,
           s.cents is not null as split
      from txn w
      left join (select txn_id, sum(amount_cents)::bigint as cents from txn_part group by txn_id) s
        on s.txn_id = w.id
    union all
    select txn_id, category_id, amount_cents, true from txn_part
  ) p
  join txn t on t.id = p.txn_id
  join account a on a.id = t.account_id
  left join category c on c.id = p.category_id
  where t.superseded_by is null;

alter view ask.transactions set (security_barrier = true);

-- One row for each line of the bank's, whether it is split or not. For what looks at charges one by
-- one: a phone bill split in two is still one payment.
create view ask.charges with (security_barrier = true) as
  select id, posted_on, description, account, status, month,
         sum(amount)::numeric(12,2) as amount, sum(spend)::numeric(12,2) as spend
  from ask.transactions
  group by id, posted_on, description, account, status, month;
