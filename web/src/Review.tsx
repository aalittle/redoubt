import { useCallback, useEffect, useMemo, useState } from "react";
import { get, post, type Outcome, type Pack, type Proposal, type Queue, type QueueItem } from "./api";
import { about, agreed, grouped, suggestion, sureOf, ticked, toReject, toSend, version, type Group } from "./groups";
import { asText, Fields, filled, Heading, Message, plural, sentence, useAction, when } from "./shared";
import type { Target } from "./Talk";

const PAGE = 50;

const stored = (payload: Proposal["payload"]): [string, string][] =>
  Object.entries(payload).map(([name, value]) => [name, asText(value)]);

/** A payload with lists inside it reads badly, so if the pack describes it, that goes first. */
const folded = (proposal: Proposal) =>
  proposal.summary.length > 0 &&
  Object.values(proposal.payload).some((value) => typeof value === "object" && value !== null);

const choices = (items: QueueItem[], choice: (item: QueueItem) => string) =>
  items.map((item) => ({ id: item.id, current: item.current, choice: choice(item) }));

export function Review({
  pack,
  owner,
  onChanged,
  onSteps,
}: {
  pack: Pack;
  owner: boolean;
  onChanged: () => void;
  onSteps: (open: Target) => void;
}) {
  const [proposals, setProposals] = useState<Proposal[]>([]);
  const [queue, setQueue] = useState<Queue>({ items: [], choices: [] });
  const [shown, setShown] = useState(PAGE);
  // The ids of unticked rows. Here and not in each group, because the button for all of them counts.
  const [off, setOff] = useState<ReadonlySet<string>>(new Set());
  const [above, setAbove] = useState("0.9");
  const { busy, note, act } = useAction();

  const hasQueue = pack.queue !== null; // not the object: that is new after every reload
  const load = useCallback(async () => {
    const [p, q] = await Promise.all([
      get<{ proposals: Proposal[] }>("/api/proposals"),
      hasQueue ? get<Queue>("/api/queue") : Promise.resolve({ items: [], choices: [] }),
    ]);
    setProposals(p.proposals);
    setQueue(q);
  }, [hasQueue]);

  useEffect(() => {
    void act(load);
    // Once: after that, each change reloads.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [load]);

  /** Do something, then show the stored state again, whether or not it worked. */
  const change = (work: () => Promise<string>) =>
    act(async () => {
      try {
        return await work();
      } finally {
        await load();
        onChanged();
      }
    });

  const groups = useMemo(() => grouped(queue.items), [queue.items]);
  const limit = Number(above);
  const sure =
    above.trim() === "" || Number.isNaN(limit)
      ? []
      : sureOf(queue.items, off, limit);

  const done = (outcome: Outcome) =>
    outcome.status === "already" ? outcome.message : `Done: ${plural(outcome.changes, "row")} changed.`;
  const decide = (items: QueueItem[], choice: (item: QueueItem) => string) =>
    post<Outcome>("/api/queue/decide", { items: choices(items, choice) });

  async function save(items: QueueItem[], choice: string) {
    const send = toSend(items, choice);
    const outcome = await post<Outcome>(send.path, { items: send.items });
    if (send.path === "/api/queue/decide") return done(outcome);
    // Without a rule, the server's message says so if something went wrong.
    const rule = outcome.proposal
      ? "A rule for next time is waiting for approval."
      : outcome.message === "applied"
        ? ""
        : `Note: ${outcome.message}.`;
    return `${plural(outcome.changes, pack.wording.item)} set to ${choice}. ${rule}`;
  }

  return (
    <>
      <Message note={note} />
      <section className="band blue">
        <Heading about="proposal">Waiting for approval ({proposals.length})</Heading>
        {!owner && <p>You are a viewer. Only an owner can approve or change household data. Your own notes are yours to decide.</p>}
        {proposals.length === 0 && <p>Nothing is waiting.</p>}
        {proposals.map((proposal) => (
          <article key={proposal.id} className="card">
            <h3>{proposal.kind.replaceAll("_", " ")}</h3>
            <dl>
              {/* First exactly what would be written, then what the pack says about it. One with
                  lists inside is folded below what the pack says. */}
              {[...(folded(proposal) ? [] : stored(proposal.payload)), ...proposal.summary].map(
                ([name, value], index) => (
                  <div key={index}>
                    <dt>{name}</dt>
                    <dd>{value}</dd>
                  </div>
                ),
              )}
              <div>
                <dt>Rows it changes</dt>
                <dd>{proposal.affected_rows ?? "not stated"}</dd>
              </div>
              <div>
                <dt>Why</dt>
                <dd>
                  {proposal.reason}
                  {proposal.by_model && <strong> (written by a model)</strong>}
                </dd>
              </div>
              <div>
                <dt>Asked by</dt>
                <dd>
                  {proposal.proposed_by}, {proposal.source}
                </dd>
              </div>
              <div>
                <dt>Expires</dt>
                <dd>{when(proposal.expires_at)}</dd>
              </div>
            </dl>
            {folded(proposal) && (
              <details>
                <summary>Exactly what is stored</summary>
                <pre>{asText(proposal.payload)}</pre>
              </details>
            )}
            <div className="row">
              {(["approve", "reject"] as const).map((action) => (
                <button
                  key={action}
                  className={action === "approve" ? "main" : ""}
                  disabled={busy || !(owner || proposal.personal)}
                  onClick={() =>
                    change(async () => {
                      const outcome = await post<Outcome>(`/api/proposals/${proposal.id}/${action}`);
                      return action === "approve" || outcome.status === "already" ? done(outcome) : "Rejected. Nothing was changed.";
                    })
                  }
                >
                  {action === "approve" ? "Approve" : "Reject"}
                </button>
              ))}
              <button onClick={() => onSteps({ id: proposal.id, change: sentence(proposal.kind) })}>Show the steps</button>
            </div>
          </article>
        ))}
        <div className="forms">
          {pack.forms.filter((form) => form.fields.length > 0).map((form) => (
            <AddForm key={form.name} form={form} disabled={busy || !owner} change={change} />
          ))}
        </div>
      </section>

      {pack.queue && (
        <section className="band">
          <Heading about="queue">
            {pack.queue.title} to set ({queue.items.length})
          </Heading>
          <div className="row">
            <button
              disabled={busy || !owner}
              onClick={() =>
                change(async () => (await post<{ message: string }>("/api/queue/refresh")).message)
              }
            >
              Look for suggestions
            </button>
            <label className="inline">
              Confidence at least
              <input
                className="short"
                inputMode="decimal"
                value={above}
                onChange={(e) => setAbove(e.target.value)}
              />
            </label>
            <button
              className="main"
              disabled={busy || !owner || sure.length === 0}
              onClick={() =>
                change(async () => done(await decide(sure, (item) => item.suggested ?? "")))
              }
            >
              Approve {plural(sure.length, "suggestion")}
            </button>
          </div>
          {groups.length === 0 && <p className="quiet">Every {pack.wording.item} has one.</p>}
          {groups.length > 0 && queue.choices.length === 0 && (
            <p className="quiet">There is nothing to choose from yet. Add some above and approve them.</p>
          )}
          <ul className="groups">
            {groups.slice(0, shown).map((group) => (
              <GroupRow
                key={version(group)}
                group={group}
                same={pack.wording.group}
                off={off}
                setOff={setOff}
                options={queue.choices}
                disabled={busy || !owner}
                onSave={(items, choice) => change(() => save(items, choice))}
                onReject={(ids) =>
                  change(async () => {
                    const done = await post<{ rejected: number }>("/api/queue/reject", { ids });
                    return `${plural(done.rejected, "suggestion")} dropped.`;
                  })
                }
              />
            ))}
          </ul>
          {groups.length > shown && (
            <button onClick={() => setShown(shown + PAGE)}>
              Show more ({groups.length - shown} left)
            </button>
          )}
        </section>
      )}
    </>
  );
}

function GroupRow({
  group,
  same,
  off,
  setOff,
  options,
  disabled,
  onSave,
  onReject,
}: {
  group: Group;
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
          <span className="quiet">{about(group)}</span>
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

function AddForm({
  form,
  disabled,
  change,
}: {
  form: Pack["forms"][number];
  disabled: boolean;
  change: (work: () => Promise<string>) => void;
}) {
  const [values, setValues] = useState<Record<string, string>>({});
  return (
    <details className="card">
      <summary>{form.title}</summary>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          change(async () => {
            await post(`/api/forms/${form.name}`, { values: filled(form.fields, values) });
            setValues({});
            return "Proposed. It is waiting for approval.";
          });
        }}
      >
        <Fields fields={form.fields} values={values} onChange={setValues} />
        <button disabled={disabled}>Propose</button>
      </form>
    </details>
  );
}
