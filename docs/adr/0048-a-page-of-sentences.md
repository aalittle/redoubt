# ADR 0048: A pack can write a page of sentences, and every number in it opens

Status: proposed (#196)

## Context

Home is a screen of tiles, a chart and lists. It holds the right figures and leaves the person to work out what matters. The new design is a letter: a few sentences about this month, what looks odd, and what needs an answer. The other screens come with it as enclosed papers.

ADR 0028 has no shape for a sentence. It also has a rule that must hold here: every number names its question. A number is easy to slip into prose, where nobody could check it.

## Decision

1. **A letter is a screen.** A pack offers it as `PackSurface.letter`. It has fixed questions, a trace and closer looks, like any other. `enclosed` names the screens that come with it.
2. **A sentence is a list of pieces.** A piece is the pack's own words, or a `Fact`: words that were worked out, with the question they came from. A `Paragraph` holds the pieces.
3. **A digit outside a fact is refused.** `screen_json` raises, so the page shows no figures, and the pack's tests fail first. It can't see a number written as a word, such as "two". Those are counts of what is listed right there.
4. **A fact opens its rows, or a closer look.** The finance letter goes from the month to categories, to stores, to purchases. Each level adds up to the one above.
5. **Code writes the sentences.** No model runs, so the same data gives the same letter, and each sentence can be tested.
6. **The figures are Home's.** The letter asks the same questions. When two answers disagree, because an import came between them, it says that it can't tell.
7. **This month is compared up to the same day.** ADR 0044 explains only a full month against full months. Here both sides stop on the last day with anything on it, as Home's chart does (ADR 0032).
8. **The page's place is in the address, after the `#`.** Back and a reload work. The server serves a fixed list of files, so a path of its own would need new routes. Only names the page knows are followed.
9. **It asks for no change yet.** Its rows have no button. Home keeps "Leave it out" until the letter can sign. (Changed by [ADR 0059](0059-the-letter-holds-everything.md).)

## Rejected

- **A model writes the letter.** It could get a figure wrong in a fluent sentence, and opening the page would wait for it.
- **One string with marks for the numbers.** The page would have to read a small language, and text from a bank could hold the same marks (rule 10).
- **Replacing Home now.** The letter does less than Home until the later issues are done (#204).

## Consequences

- A name from the data is a fact too, so a store with a digit in its name is no problem.
- The page has a second font, Source Serif 4, pinned and served by the harness.
- A fact is a `span` with the role of a button. A real button is a box, and can't break across two lines on a phone.
- "Letter", "Enclosed" and "Your notes" are the harness's words. Every pack gets them.
