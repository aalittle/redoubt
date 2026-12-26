# ADR 0055: Ask by changing the words of a sentence

Status: proposed (#200)

## Context

Ask got 5 of the audit's 14 plain questions right. It declined 6 and answered something else for 3. Free text has to be read, and each fix to the reader moves the mistakes. A sentence whose words are lists has nothing to misread.

## Decision

1. **A `Sentence` block has words, and each word is a list the pack gives.** The page joins the chosen ones with a full stop, and that is a `pick`, as for any closer look (ADR 0028). So the answer is a screen: the same trace, the same rows, the same read role. A pick comes from the browser and is only compared with the lists.
2. **Each sentence states a whole `FinanceReading`.** The SQL builder is the one typed questions in Ask use. Regular payments and what made a month differ open the screens that already answer them.
3. **Seven things to ask**: what was spent, what income came in, which stores took the most, which categories did, the biggest purchases, what is paid every month, and what was different from usual. Income is its own question, so it can't come back as spending.
4. **"Everything but Travel" and "everything" are two words.** Home leaves travel out. The sentence says so where the person can see it and change it.
5. **A month that isn't over is compared up to the same day**, as in the letter.
6. **Typed words fill in the sentence, in code.** No model runs, also when something is typed. A word that isn't understood is never dropped: the question is declined and the word is named. What the lists can't say (an account, an amount, a person, a count, two categories) is declined too.
7. **Advice is declined.** If the subject is known, what it came to is shown under "Not answered".
8. **The question is in the address**, after the `#`, as the names of the words. A category or store is a hash there. The server never sees that part, and nothing is stored in the browser.

## Rejected

- **Let the local model choose the words.** It would read more questions, and some of them wrongly, with a sentence that looks sure. It can be added later behind the same lists, measured first.
- **Answer with the part that was understood.** That is what gave 3 wrong answers in the audit.
- **A button after every change.** The answer is only read, so changing a word asks at once. The first sentence has a button, so opening the letter asks nothing.

## Consequences

- Moving through a list with the arrow keys can ask for each word on the way in some browsers. Only the last reply is shown, and each one is in the trace.
- The strict rule for words declines some questions a person would find clear, and says which word it was.
- Months go back 13. Older ones are only in "last year".
- Ask, with its free text and corrections, stays as it is. The harness's published score is for that reader and is not changed by this.
