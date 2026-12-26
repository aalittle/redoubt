// How the review queue is grouped, and which rows a button changes. No React here, so
// tests/test_review_groups.py can run it as it is.

import type { Queue, QueueItem } from "./api";

export type Group = { name: string; items: QueueItem[] };
export type Choice = { id: string; current: string | null; choice: string };
export type Send = {
  path: "/api/queue/decide" | "/api/queue/correct" | "/api/queue/decide-next";
  items: Choice[];
  values?: Record<string, string>;
};
/** What goes with a choice for next time: what was shown and ticked, "no" when it was unticked, or
 * null when there was nothing to show. */
export type Also = Record<string, string> | "no" | null;

export function grouped(items: QueueItem[]): Group[] {
  const groups = new Map<string, Group>();
  for (const item of items) {
    const group = groups.get(item.group) ?? { name: item.group, items: [] };
    group.items.push(item);
    groups.set(item.group, group);
  }
  // Those with a suggestion first, then the ones that would settle the most rows.
  const some = (group: Group) => Number(group.items.some((item) => item.suggested !== null));
  return [...groups.values()].sort((a, b) => some(b) - some(a) || b.items.length - a.items.length);
}

/** The groups to settle first, in the pack's order, with what the pack says each is worth. */
export function leading(queue: Queue, most: number): { group: Group; note: string }[] {
  const groups = new Map(grouped(queue.items).map((group) => [group.name, group]));
  return queue.first
    .flatMap(({ group: name, note }) => {
      const group = groups.get(name);
      return group ? [{ group, note }] : [];
    })
    .slice(0, most);
}

/** Changes when any row or suggestion does. The page then forgets what was chosen, so that a
 * choice is never sent for rows it was not made about. What was unticked stays unticked. */
export const version = (group: Group) =>
  JSON.stringify([group.name, group.items.map((item) => [item.id, item.current, item.suggested])]);

/** The suggestion, if every row has the same one. */
export function agreed(items: QueueItem[]): string | null {
  const first = items[0]?.suggested ?? null;
  return items.every((item) => item.suggested === first) ? first : null;
}

export const ticked = (group: Group, off: ReadonlySet<string>) =>
  group.items.filter((item) => !off.has(item.id));

export const suggestion = (item: QueueItem) =>
  item.suggested === null
    ? "no suggestion"
    : `${item.suggested}, suggested by ${item.source}, ${item.confidence === null ? "no score, so check it" : `confidence ${item.confidence.toFixed(2)}`}`;

/** The line under a group's name. It never says one thing about rows that differ. */
export function about(group: Group): string {
  const ways = new Set(group.items.map((item) => item.label)).size;
  const parts = [`${group.items.length} ${group.items.length === 1 ? "row" : "rows"}`];
  if (ways > 1) parts.push(`written ${ways} ways`);
  const said = new Set(group.items.map(suggestion));
  if (said.size > 1) parts.push("suggestions differ, open to see them");
  else if (group.items.some((item) => item.suggested !== null)) parts.push([...said].join());
  return parts.join(" · ");
}

/** What a choice sends: these rows and no others. One that differs from what was suggested is made
 * by hand. What was shown for next time then goes with it, in the same approval. If nothing was
 * shown, the server may still propose something, and that waits for an approval of its own. */
export function toSend(items: QueueItem[], choice: string, also: Also = null): Send {
  const send = items.map((item) => ({ id: item.id, current: item.current, choice }));
  if (choice === agreed(items) || also === "no") return { path: "/api/queue/decide", items: send };
  if (also === null) return { path: "/api/queue/correct", items: send };
  return { path: "/api/queue/decide-next", items: send, values: also };
}

/** What the button for all groups approves. It leaves out unticked rows too. */
export const sureOf = (items: QueueItem[], off: ReadonlySet<string>, limit: number) =>
  items.filter(
    (item) => item.suggested !== null && item.confidence !== null && item.confidence >= limit && !off.has(item.id),
  );

export const toReject = (items: QueueItem[]) =>
  items.filter((item) => item.suggested !== null).map((item) => item.id);
