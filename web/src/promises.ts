// What the strip may say. No React here, so tests/test_promises_page.py can run it as it is.
//
// The rule: a tick needs a complete, successful answer in which everything was checked.
// Anything else, including an answer in a form we don't expect, is "Can't confirm". What was
// found is still shown when something else could not be checked, as "at least".

export type Name = "approval" | "cloud" | "blocked";
export type State = "fine" | "waiting" | "blocked" | "broken" | "unknown";
export type Verdict = { state: State; count: number; text: string; short: string; why: string[] };

export type Decided = {
  id: string;
  kind: string;
  decision: string;
  decided_by: string;
  decided_at: string;
  changes: number;
};
export type Block = { at: string; what: string; detail: string; by: string | null; run_id: string | null };
export type Facts = {
  changes: { waiting: number; decided: Decided[]; decided_total: number; imports: number };
  runs: { total: number; by_route: Record<string, number> };
  blocks: { items: Block[]; total: number; more: boolean };
  not_checked: number;
};

export const NAMES: readonly Name[] = ["approval", "cloud", "blocked"];
export const CANT = "Can’t confirm";
const LOCAL = ["rules", "classifier", "local", "none"];

const isCount = (value: unknown): value is number => Number.isInteger(value) && (value as number) >= 0;
const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const isBlock = (item: unknown) =>
  isObject(item) &&
  [item.at, item.what, item.detail].every((part) => typeof part === "string") &&
  [item.by, item.run_id].every((part) => part === null || typeof part === "string");
const isDecided = (item: unknown) =>
  isObject(item) &&
  [item.id, item.kind, item.decision, item.decided_by, item.decided_at].every((part) => typeof part === "string") &&
  isCount(item.changes);

/** The answer, or null if any part of it is missing, not what we expect, or about someone else:
 * another tab can switch the profile that this one is showing. */
export function factsFrom(reply: unknown, member: string): Facts | null {
  if (!isObject(reply) || reply.member !== member) return null;
  const { changes, runs, blocks, not_checked } = reply;
  if (!isObject(changes) || !isObject(runs) || !isObject(blocks) || !isObject(runs.by_route)) return null;
  const counts = [changes.waiting, changes.decided_total, changes.imports, runs.total, blocks.total, not_checked];
  const routes = Object.values(runs.by_route);
  if (![...counts, ...routes].every(isCount) || typeof blocks.more !== "boolean") return null;
  if (!Array.isArray(changes.decided) || !changes.decided.every(isDecided)) return null;
  if (!Array.isArray(blocks.items) || !blocks.items.every(isBlock)) return null;
  // Numbers that disagree with each other can't be trusted either.
  if ((routes as number[]).reduce((sum, n) => sum + n, 0) !== runs.total) return null;
  if (blocks.items.length > (blocks.total as number)) return null;
  if (blocks.total !== 0 && blocks.items.length === 0) return null;
  if (changes.decided.length > (changes.decided_total as number)) return null;
  return reply as Facts;
}

const many = (n: number, one: string, more: string) => `${n} ${n === 1 ? one : more}`;

export function judge(facts: Facts | null, unknown = CANT): Record<Name, Verdict> {
  if (facts === null) {
    const verdict: Verdict = { state: "unknown", count: 0, text: unknown, short: unknown, why: [] };
    return { approval: verdict, cloud: verdict, blocked: verdict };
  }
  const { changes, runs, blocks } = facts;
  const cloud = runs.by_route.api ?? 0;
  const local = LOCAL.reduce((sum, route) => sum + (runs.by_route[route] ?? 0), 0);
  const unclear = runs.total - local - cloud; // "unknown", or a route this page has never heard of
  const why: string[] = [];
  if (facts.not_checked > 0) {
    why.push(`${many(facts.not_checked, "record", "records")} from today could not be checked. A question that is still running counts as one.`);
  }
  if (unclear > 0) why.push(`${many(unclear, "question does", "questions do")} not show how it was answered.`);
  const sure = why.length === 0;
  const verdict = (state: State, count: number, text: string, short: string): Verdict =>
    state === "fine" && !sure
      ? { state: "unknown", count: 0, text: CANT, short: CANT, why }
      : { state, count, text, short, why };

  const approval =
    changes.waiting > 0
      ? verdict("waiting", changes.waiting, `${changes.waiting} waiting for a decision`, `${changes.waiting} waiting`)
      : verdict(
          "fine",
          0,
          changes.decided_total > 0 ? `No change waiting, ${changes.decided_total} decided today` : "No change waiting",
          "0 waiting",
        );
  // "You can see", because an owner also sees runs from the terminal, and nobody sees everyone's.
  const ran = `of the ${many(runs.total, "question", "questions")} you can see today did`;
  const answered =
    cloud > 0
      ? verdict("broken", cloud, `${cloud} ${ran}`, `${cloud} of ${runs.total} did`)
      : runs.total > 0
        ? verdict("fine", 0, `0 ${ran}`, `0 of ${runs.total} did`)
        : verdict("fine", 0, "No questions you can see today", "No questions");
  let blocked: Verdict;
  if (blocks.total > 0) {
    const least = blocks.more || !sure ? "At least " : "";
    blocked = verdict("blocked", blocks.total, `${least}${blocks.total} blocked today`, `${blocks.total}${least && "+"} today`);
  } else {
    blocked = verdict("fine", 0, "Nothing blocked that you can see", "None seen");
  }
  if (blocks.more) {
    // Something was refused and the trace of it was not kept, so a total of 0 is not "nothing".
    const lost = [...why, "More was refused than the trace kept."];
    blocked =
      blocks.total > 0
        ? { ...blocked, why: lost }
        : { state: "unknown", count: 0, text: CANT, short: CANT, why: lost };
  }
  return { approval, cloud: answered, blocked };
}
