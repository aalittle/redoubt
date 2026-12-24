// One group of the review queue, and what its buttons do. Used by Review and by a pack's screen, so
// a decision means the same in both places.

import { useState } from "react";
import { post, type Outcome, type QueueItem } from "./api";
import { about, agreed, suggestion, ticked, toReject, toSend, type Group } from "./groups";
import { plural } from "./shared";

const choices = (items: QueueItem[], choice: (item: QueueItem) => string) =>
  items.map((item) => ({ id: item.id, current: item.current, choice: choice(item) }));

export const done = (outcome: Outcome) =>
  outcome.status === "already" ? outcome.message : `Done: ${plural(outcome.changes, "row")} changed.`;

export const decide = (items: QueueItem[], choice: (item: QueueItem) => string) =>
  post<Outcome>("/api/queue/decide", { items: choices(items, choice) });

/** `item` is what the pack calls one of them. */
export async function save(items: QueueItem[], choice: string, item: string) {
  const send = toSend(items, choice);
  const outcome = await post<Outcome>(send.path, { items: send.items });
  if (send.path === "/api/queue/decide") return done(outcome);
  // Without a rule, the server's message says so if something went wrong.
  const rule = outcome.proposal
    ? "A rule for next time is waiting for approval."
    : outcome.message === "applied"
      ? ""
      : `Note: ${outcome.message}.`;
  return `${plural(outcome.changes, item)} set to ${choice}. ${rule}`;
}

export async function reject(ids: string[]) {
  const dropped = await post<{ rejected: number }>("/api/queue/reject", { ids });
  return `${plural(dropped.rejected, "suggestion")} dropped.`;
}

export function GroupRow({
  group,
  note,
  same,
  off,
  setOff,
  options,
  disabled,
  onSave,
  onReject,
}: {
  group: Group;
  note?: string; // what it is worth, where the pack says
  same: string; // what the rows of a group have in common
  off: ReadonlySet<string>;
  setOff: (off: ReadonlySet<string>) => void;
  options: string[];
  disabled: boolean;
  onSave: (items: QueueItem[], choice: string) => void;
  onReject: (ids: string[]) => void;
}) {
  const [choice, setChoice] = useState(agreed(group.items) ?? "");
  const items = ticked(group, off);
  const suggested = toReject(items);
  const differ = agreed(group.items) === null && toReject(group.items).length > 0;
  function tick(id: string, on: boolean) {
    const next = new Set(off);
    if (on) next.delete(id);
    else next.add(id);
    setOff(next);
  }
  return (
    <li>
      <details>
        <summary>
          <span className="label">{group.name}</span>
          <span className="quiet">
            {note && `${note} · `}
            {about(group)}
          </span>
        </summary>
        <p className="quiet">Untick a row that is not this {same}, or needs another choice. Every button here, and the one that approves by confidence, leaves unticked rows alone.</p>
        <ul className="details">
          {group.items.map((item) => (
            <li key={item.id}>
              <label className="tick">
                <input
                  type="checkbox"
                  checked={!off.has(item.id)}
                  disabled={disabled}
                  onChange={(e) => tick(item.id, e.target.checked)}
                />
                <span>
                  <span className="label">{item.label}</span>
                  <span className="quiet">
                    {item.detail}
                    {differ && ` · ${suggestion(item)}`}
                  </span>
                </span>
              </label>
            </li>
          ))}
        </ul>
      </details>
      <div className="row">
        <select
          aria-label={`Choice for ${group.name}`}
          value={choice}
          disabled={disabled}
          onChange={(e) => setChoice(e.target.value)}
        >
          <option value="">Choose…</option>
          {options.map((option) => (
            <option key={option}>{option}</option>
          ))}
        </select>
        <button disabled={disabled || choice === "" || items.length === 0} onClick={() => onSave(items, choice)}>
          {choice !== "" && choice === agreed(items) ? "Approve" : "Save"} {plural(items.length, "row")}
        </button>
        {toReject(group.items).length > 0 && (
          <button disabled={disabled || suggested.length === 0} onClick={() => onReject(suggested)}>
            Reject {plural(suggested.length, "suggestion")}
          </button>
        )}
      </div>
    </li>
  );
}
