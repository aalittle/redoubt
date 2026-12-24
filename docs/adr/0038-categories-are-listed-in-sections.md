# ADR 0038: A long list of categories is chosen from in sections

Status: proposed

## Context

A household can have dozens of categories. In one alphabetical list, "Alcohol", "Bank fees" and "Car insurance" sit next to each other, and each choice means reading most of it. The same list is chosen from in Review, on Home and in three forms.

## Decision

- **Every picker of categories lists them under headings**: Banking, Car, Children, Food & drink and so on. `Other` is last.
- **The section comes from the category's name.** The pack has a list of whole words for each section, and the first section with a match has it. No model is asked, so it is there at once and never changes by itself.
- **A person can move a category**, or name a new section, with a form in Review. It is a proposal like any other write (`set_category_section`), and the choice is kept in `category.section`.
- **A section is only a heading.** It changes no total and no suggestion. No view shows it, so the model that writes SQL doesn't know it is there.
- **A list of 12 or fewer has no headings**, unless someone has arranged it.
- **The harness knows "options under headings" and nothing else** (`Section` in `surface.py`). The page uses the browser's own list, which has headings, works with a keyboard and a screen reader, and finds a name as you type it.

## Rejected

- **`category.parent_id`, which 0001 has.** A parent is itself a category, so it would be one more thing to choose and to file purchases under. It is still unused.
- **Totals by section.** Useful, but it is another question, and a section that is guessed from a name should not decide a number.
- **Asking the household to sort every category first.** Most of the work is already in the names.
- **A search box of our own.** More to build and to get right for a screen reader. The browser's list already jumps to what is typed.

## Consequences

- The words are English, and some guesses will be wrong. A wrong one is only listed in another place, and can be moved.
- Moving one category takes a proposal and an approval, though nothing depends on it. One rule for every write is simpler than a list of exceptions.
