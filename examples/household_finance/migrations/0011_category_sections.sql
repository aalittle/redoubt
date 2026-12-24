-- A category can be put in a section by hand (ADR 0038). Null means the section comes from the
-- category's name. `parent_id` from 0001 is not used for this: a parent is itself a category, and
-- would then be one more thing to choose, to file purchases under and to count.
alter table category
  add column section text check (length(section) between 1 and 40);
