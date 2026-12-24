# ADR 0035: Home says what changed since each member last looked

Status: proposed

## Context

Two people can use one household. One imports a file on Sunday and files forty purchases, and on Monday the other sees different numbers with no reason given. The write log knows what happened, and nobody reads a log.

## Decision

- **The harness keeps one bookmark for each member** (`visit`): when they last looked, and when this visit began. It keeps no history of visits.
- **Looking again within 30 minutes is the same visit**, the time after which a session ends. So a reload keeps the list, and so does working through the page.
- **The pack says what happened** (`News`), from the import batches and the write log. The finance pack lists what moves its figures: imports, and what was given a category, moved, left out or counted again. Each line says who did it.
- **What a member did in this visit is not in their list.** What they did before it is, such as an import from the terminal.
- **The first visit says nothing.** Everything would be new.
- **Noting a visit is a `POST`**, though the page sends it by itself. A `GET` must change nothing.

## Rejected

- **A bookmark in the browser.** The page keeps nothing there, and it would be wrong on another browser or profile.
- **A "mark as read" button.** One more thing to manage.
- **Notifications.** They need something running in the background.
- **Every change, one by one.** A week's filing is hundreds of lines. The Ask screen's trace has each one.

## Consequences

- A page left open and looked at again after 30 minutes starts a new visit, so the list then covers only that gap.
- The bookmark can be read by the harness for every member. It is a time and nothing else, and no screen shows one member's to another.
- Rules and notes are not listed, because they change no figure.
