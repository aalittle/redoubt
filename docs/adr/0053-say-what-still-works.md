# ADR 0053: When something is gone, the page says what still works

Status: proposed (#203)

## Context

With the server stopped, Review said "Nothing is waiting". It had no answer, and showed an empty list. Every other failure was one line beside the button that was pressed. A viewer saw greyed forms and buttons that they can never use.

## Decision

1. **Trouble with the whole page has one banner**, at the top. There are three kinds: the server gave no reply, the database can't be opened, and the connection went while something was being saved. Each says what still works and gives one thing to do.
2. **The server says which.** A failed reply has a `trouble` field, `database` or `unsure`. The page doesn't guess it from the words. No reply at all is `stopped`.
3. **"I don't know if that was saved" stays until the person looks.** The page loads its lists again by itself after every press. If that took the warning away, they could sign twice.
4. **A save with no reply is `unsure`, not `stopped`.** The server may have done it before it went.
5. **An empty list is called empty only after a read that worked.**
6. **A missing model is a notice and not trouble.** Totals and questions don't need it. The server checks for the model's file each time, and remembers why it last failed to load.
7. **A control that this member can't use is left out.** The server still refuses the request, as before. The page only stops offering it.

## Rejected

- **Asking the server every few seconds.** The page would write to the log all day, and the next press finds out anyway.
- **Working out whether it was saved.** Each kind of change would need its own check. Reading the records again shows it.
- **Hiding the page behind an error.** What was read is still right, and may be all they need.

## Consequences

- If the server was already stopped when they press Save, the page says that it doesn't know, although nothing was saved. That is the safe mistake.
- Opening Redoubt while it is stopped shows the browser's own error. There is no page to say more.
