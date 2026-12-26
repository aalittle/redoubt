// One group of the review queue, and what its buttons do. Used by Review and by a pack's screen, so
// a decision means the same in both places.

import { useEffect, useState } from "react";
import { post, postQuietly, type NextTime, type OptionSection, type Outcome, type QueueItem } from "./api";
import { about, agreed, suggestion, ticked, toReject, toSend, type Also, type Group } from "./groups";
import { Options, plural } from "./shared";

const choices = (items: QueueItem[], choice: (item: QueueItem) => string) =>
  items.map((item) => ({ id: item.id, current: item.current, choice: choice(item) }));

export const done = (outcome: Outcome) =>
  outcome.status === "already" ? outcome.message : `Done: ${plural(outcome.changes, "row")} changed.`;

export const decide = (items: QueueItem[], choice: (item: QueueItem) => string) =>
  post<Outcome>("/api/queue/decide", { items: choices(items, choice) });

/** `item` is what the pack calls one of them. */
export async function save(items: QueueItem[], choice: string, item: string, also: Also) {
  const { path, ...body } = toSend(items, choice, also);
  const outcome = await post<Outcome>(path, body);
  if (path === "/api/queue/decide") return done(outcome);
  if (path === "/api/queue/decide-next") {
    // One of the changes is the rule itself.
    return `${plural(outcome.changes - 1, item)} set to ${choice}, and the rule was added.`;
  }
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
  sections,
  owner,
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
  sections: OptionSection[];
  owner: boolean; // anyone else sees the rows, and nothing to press
  disabled: boolean;
  onSave: (items: QueueItem[], choice: string, also: Also) => void;
  onReject: (ids: string[]) => void;
}) {
  const [choice, setChoice] = useState(agreed(group.items) ?? "");
  const items = ticked(group, off);
  // What could go with this choice, and which choice and rows it was asked for.
  const [next, setNext] = useState<{ asked: string; found: NextTime | null } | null>(null);
  const [add, setAdd] = useState(true);
  const send = choice === "" || disabled || items.length === 0 ? null : toSend(items, choice);
  const asked = send?.path === "/api/queue/correct" ? JSON.stringify({ items: send.items }) : null;
  useEffect(() => {
    if (asked === null) return;
    let late = false;
    postQuietly<{ next: NextTime | null }>("/api/queue/next", JSON.parse(asked))
      // Without it the choice can still be saved. What it would have been then waits in Review.
      .catch(() => ({ next: null }))
      .then((reply) => {
        if (!late) setNext({ asked, found: reply.next });
      });
    return () => {
      late = true;
    };
  }, [asked]);
  const looking = asked !== null && next?.asked !== asked;
  const found = asked !== null && next?.asked === asked ? next.found : null;
  const also: Also = found === null ? null : add ? found.values : "no";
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
        {owner && <p className="quiet">Untick a row that is not this {same}, or needs another choice. Every button here, and the one that approves by confidence, leaves unticked rows alone.</p>}
        <ul className="details">
          {group.items.map((item) => (
            <li key={item.id}>
              <label className="tick">
                {owner && (
                  <input
                    type="checkbox"
                    checked={!off.has(item.id)}
                    disabled={disabled}
                    onChange={(e) => tick(item.id, e.target.checked)}
                  />
                )}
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
      {owner && <div className="row">
        <select
          aria-label={`Choice for ${group.name}`}
          value={choice}
          disabled={disabled}
          onChange={(e) => setChoice(e.target.value)}
        >
          <option value="">Choose…</option>
          <Options options={options} sections={sections} />
        </select>
        <button
          disabled={disabled || choice === "" || items.length === 0 || looking}
          onClick={() => onSave(items, choice, also)}
        >
          {choice !== "" && choice === agreed(items) ? "Approve" : "Save"} {plural(items.length, "row")}
          {found && add && " and the rule"}
        </button>
        {toReject(group.items).length > 0 && (
          <button disabled={disabled || suggested.length === 0} onClick={() => onReject(suggested)}>
            Reject {plural(suggested.length, "suggestion")}
          </button>
        )}
      </div>}
      {owner && found && (
        <div className="next">
          <label className="tick">
            <input type="checkbox" checked={add} disabled={disabled} onChange={(e) => setAdd(e.target.checked)} />
            <span className="label">{found.label}</span>
          </label>
          <dl>
            {found.lines.map(([name, value], index) => (
              <div key={index}>
                <dt>{name}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
        </div>
      )}
    </li>
  );
}
