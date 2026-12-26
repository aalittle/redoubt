// Which groups of the letter's queue are guesses, and what a person has said about each. No React
// here, so tests/test_pencil.py can run it as it is.

import type { Queue, QueueItem } from "./api";
import { agreed, leading, type Group } from "./groups.ts";

/** `before`: known from what a person did. `guess`: the model's. `none`: nobody has an idea. */
export type Kind = "before" | "guess" | "none";
export type Penciled = { group: Group; note: string; kind: Kind; suggested: string | null };
/** What a person settled on for one group. Kept only in the page. */
export type Settled = { choice: string };

export function penciled(queue: Queue): Penciled[] {
  return leading(queue, queue.items.length).map(({ group, note }) => {
    const suggested = agreed(group.items);
    // One guess among the rows makes the whole group one: it must not pass as known.
    const guessed = group.items.some((item: QueueItem) => item.guess);
    return { group, note, suggested, kind: suggested === null ? "none" : guessed ? "guess" : "before" };
  });
}

/** Where a group stands, in words: how it looks is never the only sign. */
export function standing({ kind, suggested }: Penciled, settled: Settled | undefined): string {
  if (settled !== undefined) {
    if (settled.choice !== suggested) return `You chose ${settled.choice}. Not saved yet`;
    return kind === "guess"
      ? `Guess confirmed: ${settled.choice}. Not saved yet`
      : `${settled.choice}. Not saved yet`;
  }
  if (suggested === null) return "No idea yet";
  return kind === "guess" ? `A guess: ${suggested}` : `${suggested}, as before`;
}

/** Still drawn in pencil: a guess that nobody confirmed or changed. */
export const inPencil = (one: Penciled, settled: Settled | undefined) =>
  one.kind === "guess" && settled === undefined;

/** What would be saved, or null. A guess nobody touched never is. One seen before may be. */
export const toSave = (one: Penciled, settled: Settled | undefined): string | null =>
  settled !== undefined ? settled.choice : one.kind === "before" ? one.suggested : null;
