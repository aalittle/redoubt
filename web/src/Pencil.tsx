import { useEffect, useRef, useState } from "react";
import { get, type Pack, type Queue } from "./api";
import { NextRule, save, useNextTime } from "./GroupRow";
import { version, type Also } from "./groups";
import { inPencil, penciled, standing, toSave, type Kind, type Penciled, type Settled } from "./penciled";
import { Heading, Message, Options, plural, useAction } from "./shared";

const FIRST = 8; // of a kind, until asked for the rest
const TITLES: Record<Kind, string> = {
  before: "Seen before",
  guess: "Guessed by the model on this computer",
  none: "Nobody knows yet",
};

/** What still needs a choice, set apart by who says so. Confirming or changing a guess takes it out
 * of pencil. That is kept only here, until the button that saves it is pressed. */
export function Pencil({
  pack,
  owner,
  asOf,
  onChanged,
  onReview,
}: {
  pack: Pack;
  owner: boolean;
  asOf: string; // the run the letter came from: new figures, so look at the queue again
  onChanged: () => void;
  onReview: () => void;
}) {
  const [queue, setQueue] = useState<Queue | null>(null);
  // By version, so that a choice is forgotten when the rows it was made about are others.
  const [settled, setSettled] = useState<ReadonlyMap<string, Settled>>(new Map());
  const [all, setAll] = useState<ReadonlySet<Kind>>(new Set());
  const heading = useRef<HTMLDivElement>(null);
  const [lost, setLost] = useState(false); // the queue could not be read
  const { busy, note, act } = useAction();
  useEffect(() => {
    // Not `act`: it would take away what the last save said.
    const found = (queue: Queue) => {
      setQueue(queue);
      setLost(false);
    };
    get<Queue>("/api/queue").then(found, () => setLost(true));
  }, [asOf]);

  const settle = (key: string, choice: string | null) =>
    setSettled((before) => {
      const next = new Map(before);
      if (choice === null) next.delete(key);
      else next.set(key, { choice });
      return next;
    });
  const keep = (one: Penciled, choice: string, also: Also) =>
    act(async () => {
      const said = await save(one.group.items, choice, pack.wording.item, also);
      onChanged(); // new figures come with a new look at the queue
      setQueue(await get<Queue>("/api/queue"));
      heading.current?.focus(); // the row that was pressed is gone
      return said;
    });

  const every = queue ? penciled(queue) : [];
  const guesses = every.filter((one) => one.kind === "guess");
  const waiting = guesses.filter((one) => inPencil(one, settled.get(version(one.group)))).length;
  return (
    <div className="opened pencil">
      <div ref={heading} tabIndex={-1}>
        <Heading about="pencil">What each one was for</Heading>
      </div>
      <Message note={note} />
      {lost && <p className="note bad">What needs a choice can’t be read right now.</p>}
      {queue && every.length === 0 && <p>Every {pack.wording.item} has one.</p>}
      {guesses.length > 0 && (
        <p role="status">
          {waiting === 0
            ? "You have looked at every guess."
            : `${waiting} ${waiting === 1 ? "guess is" : "guesses are"} still in pencil. A guess is never saved until you confirm or change it.`}
        </p>
      )}
      {every.length > 0 && !owner && <p className="quiet">You are a viewer. Only an owner can decide these.</p>}
      {(["before", "guess", "none"] as const).map((kind) => {
        const ones = every.filter((one) => one.kind === kind);
        if (ones.length === 0) return null;
        const shown = all.has(kind) ? ones : ones.slice(0, FIRST);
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
                    onSettle={(choice) => settle(key, choice)}
                    onSave={(choice, also) => void keep(one, choice, also)}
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
  onSave,
}: {
  one: Penciled;
  settled: Settled | undefined;
  queue: Queue;
  owner: boolean;
  busy: boolean;
  onSettle: (choice: string | null) => void;
  onSave: (choice: string, also: Also) => void;
}) {
  const { name, items } = one.group;
  const choice = toSave(one, settled);
  const [add, setAdd] = useState(true);
  const { found, looking } = useNextTime(items, settled?.choice ?? "", owner);
  const pencil = inPencil(one, settled);
  const confirmed = one.kind === "guess" && settled?.choice === one.suggested;
  return (
    <li className={pencil ? "guess" : undefined}>
      <div>
        <strong className="label">{name}</strong>
        <span className="quiet">
          {one.note} · {plural(items.length, "row")}
        </span>
        <span className="standing">{standing(one, settled)}</span>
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
          {choice !== null && (
            <button
              className="small"
              disabled={busy || looking}
              onClick={() => onSave(choice, found === null ? null : add ? found.values : "no")}
            >
              Save {plural(items.length, "row")}
              {found && add && " and the rule"}
              <span className="heard"> for {name}</span>
            </button>
          )}
        </div>
      )}
      {found && <NextRule found={found} add={add} disabled={busy} onAdd={setAdd} />}
    </li>
  );
}
