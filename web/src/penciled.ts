// Which groups of the letter's queue are guesses, and what a person has said about each. No React
// here, so tests/test_pencil.py can run it as it is.

import type { NextTime, Queue, QueueItem } from "./api";
import { agreed, leading, version, type Choice, type Group } from "./groups.ts";

/** `before`: known from what a person did. `guess`: the model's. `none`: nobody has an idea. */
export type Kind = "before" | "guess" | "none";
export type Penciled = { group: Group; note: string; kind: Kind; suggested: string | null };
/** What a person settled on for one group. Kept only in the page. */
export type Settled = {
  choice: string;
  /** What goes with it for next time. "looking" until the server has said. */
  next: NextTime | null | "looking";
  add: boolean; // whether that is ticked
};
/** One group in a signature. `how` is what the server checks it against. */
export type Signed = { how: "before" | "chosen"; items: Choice[]; values: Record<string, string> | null };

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

/** What a signature would hold: what was seen before, and what the person confirmed or chose. A
 * guess that nobody touched is not in it. */
export function toSign(every: Penciled[], settled: ReadonlyMap<string, Settled>): Signed[] {
  return every.flatMap((one): Signed[] => {
    const said = settled.get(version(one.group));
    const choice = said?.choice ?? (one.kind === "before" ? one.suggested : null);
    if (choice === null) return [];
    const items = one.group.items.map((item) => ({ id: item.id, current: item.current, choice }));
    const next = said?.add && said.next !== "looking" ? said.next : null;
    return [{ how: said === undefined ? "before" : "chosen", items, values: next?.values ?? null }];
  });
}

/** How many changes that is: each row is one, and so is what goes with a choice. */
export const changesIn = (signed: Signed[]) =>
  signed.reduce((sum, one) => sum + one.items.length + (one.values === null ? 0 : 1), 0);

/** Ways of writing a name that nobody has decided about, for a group that is known. */
export const unseen = ({ group, kind }: Penciled): string[] =>
  kind === "before" ? [...new Set(group.items.filter((item) => item.unseen).map((item) => item.label))] : [];
