// Every request goes through here. The server refuses a change without this session's token.

export type Member = { id: string; name: string; role: string };
export type Session = { members: Member[]; member: Member | null; csrf: string };
export type Field = {
  name: string;
  label: string;
  help: string;
  options: string[];
  default: string;
  required: boolean;
};
export type Pack = {
  queue: { title: string } | null;
  forms: { name: string; title: string; fields: Field[] }[];
  importer: { title: string; fields: Field[] } | null;
};
export type Proposal = {
  id: string;
  kind: string;
  payload: Record<string, unknown>;
  summary: [string, string][];
  reason: string;
  by_model: boolean;
  source: string;
  proposed_by: string;
  affected_rows: number | null;
  expires_at: string;
};
export type QueueItem = {
  id: string;
  label: string;
  detail: string;
  current: string | null;
  suggested: string | null;
  source: string;
  confidence: number | null;
};
export type Queue = { items: QueueItem[]; choices: string[] };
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

let csrf = "";

export function setToken(value: string) {
  csrf = value;
}

async function send<T>(path: string, options: RequestInit): Promise<T> {
  let reply: Response;
  try {
    reply = await fetch(path, options);
  } catch {
    throw new Error("The server did not answer. Is `redoubt web` still running?");
  }
  const body = await reply.json().catch(() => ({ error: "The server failed. See its terminal." }));
  if (!reply.ok) throw new Error(String(body.error ?? "The request failed."));
  return body as T;
}

export const get = <T>(path: string, signal?: AbortSignal) => send<T>(path, { signal });

/** Called after every POST, whether it worked or not: a refused one is news as well. */
export const afterPost = new Set<() => void>();

export const post = <T>(path: string, body: unknown = {}) =>
  send<T>(path, {
    method: "POST",
    headers: { "content-type": "application/json", "x-csrf-token": csrf },
    body: JSON.stringify(body),
  }).finally(() => afterPost.forEach((tell) => tell()));
