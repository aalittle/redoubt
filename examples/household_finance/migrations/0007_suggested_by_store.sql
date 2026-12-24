-- A category can be suggested because every other purchase at the store has it (#144, ADR 0029). That
-- is not a rule and not a model, so it has a source of its own, on the suggestion and on the
-- transaction once a person has approved it.
alter table category_suggestion
  drop constraint category_suggestion_source_check,
  add constraint category_suggestion_source_check
    check (source in ('rule', 'store', 'classifier', 'model'));

alter table txn
  drop constraint txn_category_source_check,
  add constraint txn_category_source_check
    check (category_source in ('rule', 'store', 'model', 'human'));
