// Every request goes through here. The server refuses a change without this session's token.

import { isTrouble, next, type Trouble } from "./trouble.ts";

export type Member = { id: string; name: string; role: string };
export type Session = { members: Member[]; member: Member | null; csrf: string };
/** A heading in a long list of options, and the options under it. */
export type OptionSection = { label: string; options: string[] };
export type Field = {
  name: string;
  label: string;
  help: string;
  options: string[];
  default: string;
  required: boolean;
  sections: OptionSection[];
};
/** What the importer must be told before it can read a file. Nothing has been saved yet. */
export type FileQuestion = {
  title: string;
  intro: string;
  row: [string, string][];
  fields: Field[];
  reads: string[];
  note: string;
  problem: string;
};
export type Pack = {
  queue: { title: string } | null;
  forms: { name: string; title: string; fields: Field[] }[];
  importer: { title: string; fields: Field[] } | null;
  /** Whether the pack offers a first list of groups. */
  starting: boolean;
  screens: { name: string; title: string }[];
  /** The page of sentences, and which of the screens come with it. */
  letter: { name: string; enclosed: string[] } | null;
  /** The screen with a question to change word by word. */
  asking: string | null;
  wording: Wording;
  /** Why the model on this computer can't be asked, or null. */
  no_model: string | null;
};
/** What the pack calls things. The page itself has no words for what the data is about. */
export type Wording = { example: string; item: string; group: string; guarded: string };
export type Point = { label: string; size: number; value: string; unfinished: boolean };
/** `question` is set when the row has rows of its own to open, and `pick` when there is a closer look. */
export type ListedRow = {
  label: string;
  size: number;
  value: string;
  high: number | null;
  question: string | null;
  details: string[];
  pick: string | null;
};
/** Words in a sentence that were worked out. Pressing them opens a closer look, or the rows. */
export type Fact = { text: string; question: string; pick: string | null; rows: boolean };
/** A pack's screen: what its fixed questions came to. `size` only sets how long a bar is. */
export type Block =
  | { type: "figure"; label: string; value: string; question: string; note: string }
  | {
      type: "series";
      label: string;
      points: Point[];
      question: string;
      note: string;
    }
  | { type: "listing"; label: string; rows: ListedRow[]; question: string; note: string }
  | {
      type: "lines";
      label: string;
      lines: {
        label: string;
        points: Point[];
        question: string;
        note: string;
      }[];
      note: string;
    }
  | {
      type: "buildup";
      label: string;
      so_far: Point[];
      usual: Point[];
      spread: { low: number; high: number }[];
      ends: Point[];
      marks: Point[];
      names: { so_far: string; usual: string; spread: string; ends: string };
      question: string;
      note: string;
    }
  | {
      type: "sliders";
      label: string;
      sliders: { label: string; start: Point; top: number; step: number; past: Point[]; question: string }[];
      times: number;
      names: { unit: string; each: string; all: string; past: string };
      note: string;
    }
  | {
      type: "notices";
      label: string;
      items: {
        label: string;
        detail: string;
        question: string;
        action: string;
        form: string;
        values: Record<string, string>;
      }[];
      note: string;
    }
  | {
      type: "asking";
      label: string;
      detail: string[];
      question: string;
      form: string;
      answers: { label: string; values: Record<string, string> }[];
      note: string;
    }
  | {
      type: "differences";
      label: string;
      items: { label: string; size: number; value: string; question: string; details: string[] }[];
      top: number;
      question: string;
      note: string;
    }
  | {
      type: "choice";
      label: string;
      prompt: string;
      options: { pick: string; label: string }[];
      action: string;
      note: string;
    }
  | { type: "paragraph"; said: (string | Fact)[]; start: string; title: boolean; ways: Way[] }
  | {
      type: "sentence";
      words: {
        name: string;
        before: string;
        options: { pick: string; label: string; under: string }[];
        chosen: string;
      }[];
      end: string;
    }
  | { type: "queue_link"; label: string; note: string; show: number };
export type ScreenQuestion = {
  id: string;
  label: string;
  fields: { name: string; value: string; source: string }[];
  sql: string | null;
  error: string | null;
};
export type ScreenShown = {
  run_id: string;
  title: string;
  error: string | null;
  view: { headline: string; summary: string; blocks: Block[]; limits: string[] } | null;
  questions: ScreenQuestion[];
};
/** Which sentence some typed words fill in. `declined`: it is only the nearest, and no answer. */
export type Way = { label: string; form: string; values: Record<string, string> };
export type Heard = { run_id: string; error: string | null; pick: string | null; note: string; declined: boolean };
export type ScreenRows = {
  run_id: string;
  error: string | null;
  table: { columns: string[]; rows: unknown[][] } | null;
  truncated: boolean;
  action: { label: string; form: string; column: string; values: Record<string, string> } | null;
};
type Decided = { kept: number; changed: number; dropped: number; decided: number };
export type AgentShown = {
  sources: ({ label: string; months: ({ month: string } & Decided)[] } & Decided)[];
  taught: { label: string; detail: string; form: string; values: Record<string, string>; under: string }[];
  limits: { what: string; allowed: string }[];
  tests: {
    latest: {
      started: string;
      machine: string;
      model: string | null;
      scores: { suite: string; measures: string; result: string; goal: string; passed: boolean | null }[];
    } | null;
    unread: number;
  };
};
/** What changed since this member last looked. No `since`: they never did. */
export type Since = { since: string | null; items: { label: string; detail: string }[] };
export type Proposal = {
  id: string;
  kind: string;
  payload: Record<string, unknown>;
  summary: [string, string][];
  reason: string;
  by_model: boolean;
  personal: boolean; // the member's own, so they decide it whatever their role
  source: string;
  proposed_by: string;
  affected_rows: number | null;
  expires_at: string;
};
export type QueueItem = {
  id: string;
  group: string;
  label: string;
  detail: string;
  current: string | null;
  suggested: string | null;
  source: string;
  confidence: number | null;
  /** A model suggested it, so a person has to confirm it. */
  guess: boolean;
  /** Nothing written this way was ever decided. */
  unseen: boolean;
};
export type Queue = {
  items: QueueItem[];
  choices: string[];
  sections: OptionSection[];
  first: { group: string; note: string }[];
};
/** A second change that would go with a choice. All of it is shown before anyone decides. */
export type NextTime = { label: string; lines: [string, string][]; values: Record<string, string> };
/** One short round of asking the local model. `asked` goes back in the next one. */
export type Guesses = { suggested: number; unsure: number; asked: string[]; left: number; failed: string | null };
/** The first list of groups, and how the model is getting on with it. */
export type StartingShown = {
  title: string;
  form: string;
  model: boolean;
  work: { state: "idle" | "working" | "done"; asked: number; of: number; message: string };
  view: {
    list: string;
    intro: string;
    groups: { name: string; holds: string }[];
    notes: string[];
    suggested: boolean;
  } | null;
};
/** The newest signature that was not taken back. */
export type LastSigned = { id: string; at: string; by: string; changes: number };
export type Outcome = { status: string; message: string; changes: number; proposal?: string | null };
export type Answer = {
  run_id: string;
  error: string | null;
  fields: { name: string; value: string; source: string; help: string }[];
  missing: string[];
  sql: string | null;
  table: { columns: string[]; rows: unknown[][] } | null;
  truncated: boolean;
};
export type Run = {
  id: string;
  at: string;
  agent: string;
  surface: string;
  input: string;
  stop_reason: string | null;
  corrections: Record<string, string>;
  kind: "question" | "job" | "change"; // a change is not in the server's list: it is not a run
  corrects: string | null;
};
export type TraceEvent = { type: string; seq: number; ts: string } & Record<string, unknown>;
export type Section = { title: string; events: TraceEvent[] };

/** A request the server refused or could not do, with its status. */
export class Failed extends Error {
  readonly status: number; // 0: no reply at all
  readonly unsure: boolean; // it may have been saved all the same
  constructor(message: string, status: number, unsure = false) {
    super(message);
    this.status = status;
    this.unsure = unsure;
  }
}

/** For the promises strip: something is about to change ("before"), or may have, or the server
 * just failed at something ("after"). Any of these can make its last answer untrue. */
export type News = "before" | "after";
export const listeners = new Set<(news: News) => void>();
const tell = (news: News) => listeners.forEach((listener) => listener(news));

/** What is wrong with the whole page, for the banner. Every reply can start or end it. */
let trouble: Trouble | null = null;
export const watchers = new Set<(trouble: Trouble | null) => void>();
const found = (now: Trouble | null) => {
  if (now === trouble) return;
  trouble = now;
  watchers.forEach((watcher) => watcher(now));
};
/** The person has looked, and everything could be read. */
export const settled = () => found(null);

let csrf = "";

export function setToken(value: string) {
  csrf = value;
}

async function send<T>(path: string, options: RequestInit, saves = false): Promise<T> {
  let reply: Response;
  try {
    reply = await fetch(path, options);
  } catch (error) {
    // One that we gave up on ourselves says nothing about the server.
    if (options.signal?.aborted) throw error;
    // It may have arrived, and only the reply been lost.
    found(next(trouble, saves ? "unsure" : "stopped"));
    throw new Failed("The server did not answer. Is `redoubt web` still running?", 0, saves);
  }
  const body = await reply.json().catch(() => ({ error: "The server failed. See its terminal." }));
  if (reply.ok) found(next(trouble, null));
  else if (isTrouble(body.trouble)) found(next(trouble, body.trouble));
  if (!reply.ok) throw new Failed(String(body.error ?? "The request failed."), reply.status, body.trouble === "unsure");
  return body as T;
}

export const get = <T>(path: string) =>
  send<T>(path, {}).catch((error: unknown) => {
    tell("after");
    throw error;
  });

/** For the strip itself: tells it nothing, or a failure would make it ask again for ever. */
export const getQuietly = (path: string, signal: AbortSignal) => send<unknown>(path, { signal });

/** For what changes nothing that the strip shows. */
export const postQuietly = <T>(path: string, body: unknown = {}, saves = false) =>
  send<T>(
    path,
    {
      method: "POST",
      headers: { "content-type": "application/json", "x-csrf-token": csrf },
      body: JSON.stringify(body),
    },
    saves,
  );

/** `saves` is false for a post that keeps nothing, so losing its reply leaves nothing unknown. */
export function post<T>(path: string, body: unknown = {}, saves = true) {
  tell("before"); // while a question runs, nobody knows how it will be answered
  return postQuietly<T>(path, body, saves).finally(() => tell("after")); // a refused one is news as well
}
