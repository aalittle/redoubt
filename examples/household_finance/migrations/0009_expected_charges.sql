-- A charge that the screens flag can be marked as expected (ADR 0033). The table is from 0001, and
-- nothing has written to it before. One row says: at this store, a charge of this amount is not a
-- reason for this flag. The two flags are kept apart, because a new price that is right can still be
-- charged twice.
alter table flag_dismissal
  add column flag text not null check (flag in ('double charge', 'price rise')),
  alter column amount_band_cents set not null;
create unique index flag_dismissed_once on flag_dismissal (flag, norm_description, amount_band_cents);

-- The read role needs it to leave those flags out. Not proposal_id: that is the harness's own.
create view ask.expected_charges with (security_barrier = true) as
  select flag, norm_description as store,
         (lower(amount_band_cents) / 100.0)::numeric(12,2) as low,
         ((upper(amount_band_cents) - 1) / 100.0)::numeric(12,2) as high
  from flag_dismissal;
