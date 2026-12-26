import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { get, post, type Guesses, type Outcome, type Pack, type Proposal, type Queue } from "./api";
import { decide, done, GroupRow, reject, save } from "./GroupRow";
import { grouped, sureOf, version } from "./groups";
import { asText, Fields, filled, Heading, Message, NoModel, plural, sentence, useAction, when } from "./shared";
import type { Target } from "./Talk";

const PAGE = 50;
const FAILURES = 2; // rounds with no answer; then more tries won't help
const NO_QUEUE: Queue = { items: [], choices: [], sections: [], first: [] };

const stored = (payload: Proposal["payload"]): [string, string][] =>
  Object.entries(payload).map(([name, value]) => [name, asText(value)]);

/** A payload with lists inside it reads badly, so if the pack describes it, that goes first. */
const folded = (proposal: Proposal) =>
  proposal.summary.length > 0 &&
  Object.values(proposal.payload).some((value) => typeof value === "object" && value !== null);

/** What a card's buttons are called to a screen reader, or a list of cards would be a list of
 * buttons with one name. */
const named = (proposal: Proposal, at: number, all: number) => {
  const words = Object.values(proposal.payload).filter((value) => typeof value === "string");
  return [sentence(proposal.kind), ...(words.length > 0 ? words : [`${at + 1} of ${all}`])].join(", ");
};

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
  const [queue, setQueue] = useState<Queue>(NO_QUEUE);
  const [read, setRead] = useState(false); // the last look worked, so an empty list is really empty
  const [shown, setShown] = useState(PAGE);
  // The ids of unticked rows. Here and not in each group, because the button for all of them counts.
  const [off, setOff] = useState<ReadonlySet<string>>(new Set());
  const [above, setAbove] = useState("0.9");
  const { busy, note, act } = useAction();

  const hasQueue = pack.queue !== null; // not the object: that is new after every reload
  const load = useCallback(async () => {
    setRead(false);
    const [p, q] = await Promise.all([
      get<{ proposals: Proposal[] }>("/api/proposals"),
      hasQueue ? get<Queue>("/api/queue") : Promise.resolve(NO_QUEUE),
    ]);
    setProposals(p.proposals);
    setQueue(q);
    setRead(true);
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

  const [progress, setProgress] = useState<string | null>(null);
  const stop = useRef(false);
  /** First what is known without a model, then the model, a few groups at a time. Each round is saved
   * and shown as it comes, so stopping keeps what there is. */
  async function suggest(): Promise<string> {
    const { message } = await post<{ message: string }>("/api/queue/refresh");
    if (queue.choices.length === 0) return `${message}.`;
    stop.current = false;
    setProgress("Asking the model on this computer. It has to load first, so the start is slow.");
    const asked: string[] = [];
    let suggested = 0;
    let unsure = 0;
    let failures = 0;
    let why = "";
    try {
      for (;;) {
        const round = await post<Guesses>("/api/queue/guess", { asked });
        asked.push(...round.asked);
        suggested += round.suggested;
        unsure += round.unsure;
        if (round.failed !== null) {
          failures += 1;
          why = round.failed;
        }
        if (round.left === 0 || stop.current || failures === FAILURES) break;
        const all = asked.length + round.left;
        setProgress(`The model has read ${asked.length} of ${plural(all, pack.wording.group)}.`);
        await load();
      }
    } finally {
      setProgress(null);
    }
    if (asked.length === 0) return `${message}. The model had no ${pack.wording.group} to look at.`;
    const none = unsure === 0 ? "" : ` It had no answer for ${plural(unsure, pack.wording.group)}.`;
    const stopped = failures === FAILURES ? "It stopped early" : "One round had no answer";
    const failed = failures === 0 ? "" : ` ${stopped}: ${why}.`;
    return `${message}. The model suggested ${suggested} more.${none}${failed} Check each one: it guesses.`;
  }

  const groups = useMemo(() => grouped(queue.items), [queue.items]);
  const limit = Number(above);
  const sure =
    above.trim() === "" || Number.isNaN(limit)
      ? []
      : sureOf(queue.items, off, limit);

  return (
    <>
      <Message note={note} />
      <section className="band blue">
        <Heading about="proposal">Waiting for approval ({read ? proposals.length : "…"})</Heading>
        {!owner && <p>You are a viewer. Only an owner can approve or change household data. Your own notes are yours to decide.</p>}
        {proposals.length === 0 && read && <p>Nothing is waiting.</p>}
        {!read && !busy && <p>I can’t tell if anything is waiting. It could not be read.</p>}
        {proposals.map((proposal, at) => (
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
              {(owner || proposal.personal) && (["approve", "reject"] as const).map((action) => (
                <button
                  key={action}
                  className={action === "approve" ? "main" : ""}
                  aria-label={`${action === "approve" ? "Approve" : "Reject"}: ${named(proposal, at, proposals.length)}`}
                  disabled={busy}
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
              <button
                aria-label={`Show the steps: ${named(proposal, at, proposals.length)}`}
                onClick={() => onSteps({ id: proposal.id, change: sentence(proposal.kind) })}
              >
                Show the steps
              </button>
            </div>
          </article>
        ))}
        {owner && <div className="forms">
          {pack.forms.filter((form) => form.fields.length > 0).map((form) => (
            <AddForm key={form.name} form={form} disabled={busy} change={change} />
          ))}
        </div>}
      </section>

      {pack.queue && (
        <section className="band">
          <Heading about="queue">
            {pack.queue.title} to set ({read ? queue.items.length : "…"})
          </Heading>
          {owner && pack.no_model !== null && <NoModel why={pack.no_model} />}
          {owner && <div className="row">
            <button
              disabled={busy}
              onClick={() => change(suggest)}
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
              disabled={busy || sure.length === 0}
              onClick={() =>
                change(async () => done(await decide(sure, (item) => item.suggested ?? "")))
              }
            >
              Approve {plural(sure.length, "suggestion")}
            </button>
          </div>}
          {progress !== null && (
            <div className="row" role="status">
              <span>{progress}</span>
              <button
                onClick={() => {
                  stop.current = true;
                  setProgress("Stopping after this round.");
                }}
              >
                Stop
              </button>
            </div>
          )}
          {groups.length === 0 && read && <p className="quiet">Every {pack.wording.item} has one.</p>}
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
                sections={queue.sections}
                owner={owner}
                disabled={busy}
                onSave={(items, choice, also) => change(() => save(items, choice, pack.wording.item, also))}
                onReject={(ids) => change(() => reject(ids))}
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

export function AddForm({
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
