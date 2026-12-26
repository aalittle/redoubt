# ADR 0058: Taking a signature back is one approval that follows the write log

Status: proposed (#199)

Builds on [ADR 0057](0057-one-signature.md). [ADR 0047](0047-one-signature-for-what-was-read.md) asked for it.

## Context

One press now files what used to take many. A mistake is as large as the press, so undoing it must be one press too. Until now nothing could return a purchase to no category.

## Decision

- **The letter shows the newest signature that still stands**: when, by whom, how many changes, and **Take it back**. Once that is done, the one before it is shown.
- **It is a proposal of its own kind that holds only the signature's id.** What to undo is read from the write log when it is applied, so the page can't choose other rows.
- **All of it or nothing.** If a row has another category now, was decided about again since, was replaced by its posted version, or was paired as a transfer, nothing is taken back and the letter names the row. The same goes for a rule that was removed since.
- **What was suggested waits again.** A guess is back in pencil. Its suggestion was closed in the signature's own transaction, and so at the same time, which is how it is found.
- **What rested on it goes.** Another purchase at the store may be suggested the same category only because of what is taken back. That suggestion is dropped, and the next look finds what still holds.
- **A rule goes out of use, as in Remove on the Agent screen.** What other signatures filed with its help stays.
- **The write log gets a new row for each change undone.** Nothing in it is edited, and the first signature stays in the record.

## Rejected

- **Deleting the signature's log entries.** The log says what happened, and it did happen.
- **Undoing the rows that didn't change and skipping the others.** Then nobody knows which signature a page reflects.
- **Taking back any older signature from a list.** Later ones can rest on it. In order, each is undone from a state that was really there.
- **A time limit.** A changed row already stops it.

## Consequences

- One changed row blocks the whole undo. The person can then change the others in Review.
- What was approved in Review and not in the letter can't be taken back this way.
- A household where two owners sign sees one newest signature, and either can take it back.
