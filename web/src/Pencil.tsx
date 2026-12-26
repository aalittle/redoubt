import { useEffect, useRef, useState } from "react";
import { Failed, get, post, postQuietly, type LastSigned, type NextTime, type Outcome, type Pack, type Queue } from "./api";
import { NextRule } from "./GroupRow";
import { toSend, version } from "./groups";
import {
  changesIn,
  inPencil,
  penciled,
  standing,
  toSign,
  unseen,
  type Kind,
  type Penciled,
  type Settled,
} from "./penciled";
import { Heading, Info, Message, Options, plural, useAction, when } from "./shared";

const FIRST = 8; // of a kind that needs a press for each, until asked for the rest
const TITLES: Record<Kind, string> = {
  before: "Seen before",
  guess: "Guessed by the model on this computer",
  none: "Nobody knows yet",
};

/** What still needs a choice, set apart by who says so, and the signature that saves what the person
 * has settled. Until it is pressed, all of that is kept only here. */
export function Pencil({
  pack,
  owner,
  asOf,
  mended,
  onChanged,
  onReview,
}: {
  pack: Pack;
  owner: boolean;
  asOf: string; // the run the letter came from: new figures, so look at the queue again
  mended: number; // times everything was read again after trouble
  onChanged: () => void;
  onReview: () => void;
}) {
  const [queue, setQueue] = useState<Queue | null>(null);
  // By version, so that a choice is forgotten when the rows it was made about are others.
  const [settled, setSettled] = useState<ReadonlyMap<string, Settled>>(new Map());
  const [all, setAll] = useState<ReadonlySet<Kind>>(new Set());
  const heading = useRef<HTMLDivElement>(null);
  const [lost, setLost] = useState(false); // the queue could not be read
  const [doubt, setDoubt] = useState<string | null>(null); // a signature whose reply never came
  const [last, setLast] = useState<LastSigned | null>(null); // what could be taken back
  const { busy, note, act } = useAction();
  const reread = async () => {
    const [queue, signed] = await Promise.all([
      get<Queue>("/api/queue"),
      get<{ last: LastSigned | null }>("/api/queue/signed"),
    ]);
    setQueue(queue);
    setLast(signed.last);
    setLost(false);
  };
  useEffect(() => {
    // Not `act`: it would take away what the last signature said.
    reread().catch(() => setLost(true));
  }, [asOf, mended]);

  const change = (key: string, to: (was: Settled | undefined) => Settled | null) =>
    setSettled((before) => {
      const next = new Map(before);
      const now = to(before.get(key));
      if (now === null) next.delete(key);
      else next.set(key, now);
      return next;
    });
  const settle = (one: Penciled, choice: string | null) => {
    const key = version(one.group);
    if (choice === null) return change(key, () => null);
    // Only one that differs from what was suggested has something to add for next time.
    const send = toSend(one.group.items, choice);
    const ask = send.path === "/api/queue/correct";
    change(key, () => ({ choice, next: ask ? "looking" : null, add: true }));
    if (!ask) return;
    const tell = (next: NextTime | null) =>
      change(key, (was) => (was === undefined ? null : was.choice === choice ? { ...was, next } : was));
    // Without it the choice can still be signed. Nothing is then added for next time.
    postQuietly<{ next: NextTime | null }>("/api/queue/next", { items: send.items }).then(
      (reply) => tell(reply.next),
      () => tell(null),
    );
  };

  const every = queue ? penciled(queue) : [];
  const guesses = every.filter((one) => one.kind === "guess");
  const waiting = guesses.filter((one) => inPencil(one, settled.get(version(one.group)))).length;
  const signed = toSign(every, settled);
  const changes = changesIn(signed);
  const rules = signed.filter((one) => one.values !== null).length;
  const looking = [...settled.values()].some((one) => one.next === "looking");

  // Something here was saved. If the new queue can't be read, that must not look like a save that
  // failed, or offer the same thing again.
  const afresh = () => {
    setQueue(null);
    setLast(null);
    return reread().catch(() => setLost(true));
  };
  const saved = async (count: number) => {
    onChanged(); // new figures come with a new look at the queue
    setSettled(new Map());
    await afresh();
    return `Signed. ${plural(count, "change")} saved.`;
  };
  const sign = () =>
    act(async () => {
      // Made here, so that the record can be asked about it if the reply is lost.
      const signature = crypto.randomUUID();
      try {
        const outcome = await post<Outcome>("/api/queue/sign", { signature, signed, changes });
        return await saved(outcome.changes);
      } catch (error) {
        if (error instanceof Failed && error.unsure) setDoubt(signature);
        throw error;
      } finally {
        heading.current?.focus(); // the button may be gone
      }
    });
  const takeBack = (one: LastSigned) =>
    act(async () => {
      try {
        const outcome = await post<Outcome>("/api/queue/take-back", { signature: one.id, changes: one.changes });
        onChanged();
        await afresh();
        return `Taken back. ${plural(outcome.changes, "change")} undone.`;
      } finally {
        heading.current?.focus(); // the button may be gone
      }
    });
  const check = (signature: string) =>
    act(async () => {
      const record = await get<{ changes: number | null }>(`/api/queue/signed/${signature}`);
      setDoubt(null);
      heading.current?.focus(); // the button that was pressed is gone
      if (record.changes !== null) return saved(record.changes);
      return "I looked at the record. Your signature was not saved, so you can sign again.";
    });
  // The page has just read everything again. Ask the record before offering to sign again.
  useEffect(() => {
    if (doubt !== null && mended > 0) void check(doubt);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mended]);

  return (
    <div className="opened pencil">
      <div ref={heading} tabIndex={-1}>
        <Heading about="pencil">What each one was for</Heading>
      </div>
      <Message note={note} />
      {lost && <p className="note bad">What needs a choice can’t be read right now.</p>}
      {queue && every.length === 0 && <p>Every {pack.wording.item} has one.</p>}
      {every.length > 0 && !owner && <p className="quiet">You are a viewer. Only an owner can decide these.</p>}
      {(["before", "guess", "none"] as const).map((kind) => {
        const ones = every.filter((one) => one.kind === kind);
        if (ones.length === 0) return null;
        // Nothing that would be signed is ever folded away.
        const shown = ones.filter(
          (one, index) => kind === "before" || all.has(kind) || index < FIRST || settled.has(version(one.group)),
        );
        return (
          <section key={kind}>
            <h3>
              {TITLES[kind]} ({ones.length})
            </h3>
            <ul>
              {shown.map((one) => {
                const key = version(one.group);
                return (
                  <OneGroup
                    key={key}
                    one={one}
                    settled={settled.get(key)}
                    queue={queue as Queue}
                    owner={owner}
                    busy={busy}
                    onSettle={(choice) => settle(one, choice)}
                    onAdd={(add) => change(key, (was) => (was ? { ...was, add } : null))}
                  />
                );
              })}
            </ul>
            {ones.length > shown.length && (
              <button className="link" onClick={() => setAll((before) => new Set(before).add(kind))}>
                Show {ones.length - shown.length} more
              </button>
            )}
          </section>
        );
      })}
      {owner && every.length > 0 && (
        <div className="signature">
          <div className="heading">
            <h3>Your signature</h3>
            <Info about="signature" />
          </div>
          <p role="status">
            {changes === 0
              ? "There is nothing to sign yet."
              : `It saves ${plural(changes - rules, pack.wording.item)} from ${plural(signed.length, "name")}${rules > 0 ? ` and ${plural(rules, "rule")}` : ""}, all together or not at all.`}
            {waiting > 0 &&
              ` ${waiting === 1 ? "1 guess is" : `${waiting} guesses are`} still in pencil. A guess is never saved until you confirm or change it, so the next letter shows it again.`}
          </p>
          {doubt !== null ? (
            <p>I don’t know if your signature was saved. I’ll check the record before you can sign again.</p>
          ) : (
            changes > 0 && (
              <button className="main" disabled={busy || looking} onClick={() => void sign()}>
                Sign and save {plural(changes, "change")}
              </button>
            )
          )}
        </div>
      )}
      {last && (
        <p>
          Last signed on {when(last.at)} by {last.by}: {plural(last.changes, "change")}.{" "}
          {owner && (
            <button className="link" disabled={busy || doubt !== null} onClick={() => void takeBack(last)}>
              Take it back
            </button>
          )}
        </p>
      )}
      {owner && (
        <button className="link" onClick={onReview}>
          Decide row by row in Review
        </button>
      )}
    </div>
  );
}

function OneGroup({
  one,
  settled,
  queue,
  owner,
  busy,
  onSettle,
  onAdd,
}: {
  one: Penciled;
  settled: Settled | undefined;
  queue: Queue;
  owner: boolean;
  busy: boolean;
  onSettle: (choice: string | null) => void;
  onAdd: (add: boolean) => void;
}) {
  const { name, items } = one.group;
  const pencil = inPencil(one, settled);
  const confirmed = one.kind === "guess" && settled?.choice === one.suggested;
  const found = settled === undefined || settled.next === "looking" ? null : settled.next;
  const others = unseen(one);
  return (
    <li className={pencil ? "guess" : undefined}>
      <div>
        <strong className="label">{name}</strong>
        <span className="quiet">
          {one.note} · {plural(items.length, "row")}
        </span>
        <span className="standing">{standing(one, settled)}</span>
        {others.length > 0 && <span className="quiet">Written a new way: {others.join(", ")}</span>}
        <details>
          <summary>
            See the rows<span className="heard"> for {name}</span>
          </summary>
          <ul>
            {items.map((item) => (
              <li key={item.id}>
                {item.label} <span className="quiet">{item.detail}</span>
              </li>
            ))}
          </ul>
        </details>
      </div>
      {owner && (
        <div className="row">
          {/* One button that changes its words, so the keyboard stays on it. */}
          {one.kind === "guess" && (pencil || confirmed) && (
            <button className="small" disabled={busy} onClick={() => onSettle(confirmed ? null : one.suggested)}>
              {confirmed ? "Back to pencil" : `${one.suggested} is right`}
              <span className="heard"> for {name}</span>
            </button>
          )}
          <select
            aria-label={`Choice for ${name}`}
            value={settled?.choice ?? one.suggested ?? ""}
            disabled={busy}
            onChange={(event) => {
              const picked = event.target.value;
              // The guess picked again by hand is confirmed. One seen before is as it was.
              onSettle(picked === "" || (one.kind === "before" && picked === one.suggested) ? null : picked);
            }}
          >
            {one.suggested === null && <option value="">Choose…</option>}
            <Options options={queue.choices} sections={queue.sections} />
          </select>
          {settled !== undefined && !confirmed && one.kind !== "before" && (
            <button className="small" disabled={busy} onClick={() => onSettle(null)}>
              Undo<span className="heard"> the choice for {name}</span>
            </button>
          )}
        </div>
      )}
      {found && <NextRule found={found} add={settled?.add ?? true} disabled={busy} onAdd={onAdd} />}
    </li>
  );
}
