-- Money in can be pay, a payment to a card, or a refund, and the bank doesn't say which. Until now
-- each deposit without a category counted as a refund, so pay made spending negative (ADR 0049).
-- An import marks the ones to ask about, and none of those counts until a person has answered.
alter table txn
  -- What the person is asked: is this your pay, or is this a payment to your card?
  add column money_in text check (money_in in ('pay', 'card_payment')),
  -- 'yes', 'refund' (money back from a store) or 'unsure'. Null: nobody has answered yet.
  add column money_in_answer text check (money_in_answer in ('yes', 'refund', 'unsure')),
  add constraint money_in_is_in check (money_in is null or amount_cents > 0),
  add constraint answered_only_if_asked check (money_in_answer is null or money_in is not null);

-- `money_in` and `money_in_answer` are new and last, because CREATE OR REPLACE can only add columns
-- at the end. An answer has to say what it does not count. `spend` is 0 for those rows too. The
-- others are as in 0010. It drops security_barrier (see 0004), so that is set again below.
create or replace view ask.transactions as
  select t.id, t.posted_on, (t.amount_cents / 100.0)::numeric(12,2) as amount,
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
              else (-t.amount_cents / 100.0)::numeric(12,2) end as spend,
         -- What is suggested for a row that has no category, while it waits for a person. Nobody has
         -- agreed to it, so it must never be counted as the category.
         case when t.category_id is null then
           (select case when count(distinct s.category_id) = 1 then min(sc.name) end
              from category_suggestion s join category sc on sc.id = s.category_id
             where s.txn_id = t.id and s.status = 'pending') end as suggested_category,
         not t.in_totals as left_out,            -- this one row, whatever its category
         -- Only while the answer still matters: a category, or a pair, says what the row is.
         case when t.category_id is null and t.transfer_pair_id is null
              then t.money_in end as money_in,
         case when t.category_id is null and t.transfer_pair_id is null
              then t.money_in_answer end as money_in_answer
  from txn t
  join account a on a.id = t.account_id
  left join category c on c.id = t.category_id
  where t.superseded_by is null;

alter view ask.transactions set (security_barrier = true);
