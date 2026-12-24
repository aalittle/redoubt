-- A rule can be taken back (ADR 0030). It is marked and not deleted: suggestions that were decided
-- still name it, and they are the record of how it did.
alter table rule add column removed_at timestamptz;

-- The same rule may be added again after it was removed.
alter table rule drop constraint rule_pattern_match_kind_key;
create unique index rule_in_use on rule (pattern, match_kind) where removed_at is null;
