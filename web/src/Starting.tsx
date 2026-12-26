import { useCallback, useEffect, useRef, useState } from "react";
import { get, post, type Outcome, type StartingShown } from "./api";
import { Heading, Message, plural, useAction } from "./shared";

const EVERY = 1500; // milliseconds between looks at how the model is doing

/** What the person made of each group: its name now, and the group it was joined with. */
type Edit = { name: string; into: string; dropped: boolean };

/** The first list of groups, right after the first import. The model suggests it, the person changes
 * it, and nothing is saved before they press Save on the list they see. */
export function Starting({
  owner,
  changes,
  thing,
  onChanged,
  onDone,
}: {
  owner: boolean;
  changes: number;
  thing: string;
  onChanged: () => void;
  onDone: () => void;
}) {
  const [shown, setShown] = useState<StartingShown | null>(null);
  const [edits, setEdits] = useState<Record<string, Edit>>({}); // by list and group
  const [saved, setSaved] = useState<{ count: number; guesses: boolean } | null>(null);
  const { busy, note, act } = useAction();
  const heading = useRef<HTMLHeadingElement>(null);

  const load = useCallback(async () => setShown(await get<StartingShown>("/api/starting")), []);
  const suggest = useCallback(async () => {
    await post("/api/starting/suggest");
    await load();
  }, [load]);

  useEffect(() => {
    void act(async () => {
      const now = await get<StartingShown>("/api/starting");
      setShown(now);
      // Only after something was imported here, and once: a person who stopped it meant it.
      const fresh = changes > 0 && now.view !== null && !now.view.suggested;
      if (owner && fresh && now.model && now.work.state === "idle") await suggest();
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [changes]);

  const working = shown?.work.state === "working";
  useEffect(() => {
    if (!working) return;
    const timer = window.setInterval(() => void load().catch(() => undefined), EVERY);
    return () => window.clearInterval(timer);
  }, [working, load]);

  useEffect(() => {
    if (saved) heading.current?.focus();
  }, [saved]);

  if (saved) {
    return (
      <section className="band">
        <h2 ref={heading} tabIndex={-1}>
          Saved
        </h2>
        <p>
          You have {saved.count} to sort into. Nothing is sorted yet.{" "}
          {saved.guesses
            ? `The guess for each ${thing} waits in Review for you to check.`
            : "Review is where you sort them."}
        </p>
        <button className="main" onClick={onDone}>
          See your figures
        </button>
      </section>
    );
  }
  if (!shown || (!working && !shown.view)) return null;
  const { work, view } = shown;

  if (working) {
    return (
      <section className="band">
        <Heading about="starting">{shown.title}</Heading>
        <p role="status">
          {work.asked === 0
            ? "Asking the model on this computer. It has to load first, so the start is slow."
            : `The model has read ${work.asked} of ${plural(work.of, thing)}.`}
        </p>
        <progress value={work.asked} max={work.of || 1} aria-label="How far the model is" />
        {owner && <div className="row">
          <button onClick={() => void act(async () => void (await post("/api/starting/stop")))}>
            Stop, and use what it has
          </button>
        </div>}
      </section>
    );
  }
  if (!view) return null;

  const key = (name: string) => `${view.list}/${name}`;
  const of = (name: string): Edit => edits[key(name)] ?? { name, into: "", dropped: false };
  const change = (name: string, edit: Partial<Edit>) =>
    setEdits((all) => ({ ...all, [key(name)]: { ...(all[key(name)] ?? of(name)), ...edit } }));
  /** A group that is dropped or joined can't hold others, so those stand by themselves again. */
  const release = (name: string) => {
    for (const other of view.groups) if (of(other.name).into === name) change(other.name, { into: "" });
  };
  /** The control that was used is about to go, so the keyboard stays on its row. */
  const stay = (control: HTMLElement) => control.closest("li")?.focus();
  const names = view.groups.map((group) => group.name);
  const kept = names.filter((name) => !of(name).dropped && of(name).into === "");
  const plain = (text: string) => text.trim().replace(/\s+/g, " ").toLowerCase();
  const twice = kept.find((name) => kept.some((other) => other !== name && plain(of(other).name) === plain(of(name).name)));
  const empty = kept.some((name) => plain(of(name).name) === "");
  const wrong = empty
    ? "One of them has no name. Give it one, or drop it."
    : twice !== undefined
      ? `Two of them are called “${of(twice).name.trim()}”. Rename one, or join them.`
      : kept.length === 0
        ? "Keep at least one."
        : "";

  const save = () =>
    act(async () => {
      const values: Record<string, string> = { list: view.list };
      for (const name of names) {
        const edit = of(name);
        values[`name:${name}`] = edit.dropped ? "" : edit.name;
        if (!edit.dropped && edit.into !== "") values[`into:${name}`] = edit.into;
      }
      try {
        const { proposal } = await post<{ proposal: string }>(`/api/forms/${shown.form}`, { values });
        await post<Outcome>(`/api/proposals/${proposal}/approve`);
      } catch (error) {
        await load().catch(() => undefined); // it may be another list by now
        throw error;
      }
      setSaved({ count: kept.length, guesses: view.suggested });
      onChanged();
    });

  return (
    <section className="band">
      <Heading about="starting">{shown.title}</Heading>
      {work.message && <p>{work.message}</p>}
      <p>{view.intro}</p>
      {owner && !view.suggested && shown.model && (
        <div className="row">
          <button disabled={busy} onClick={() => void act(suggest)}>
            {work.state === "done" ? "Ask the model again" : "Ask the model for a list"}
          </button>
        </div>
      )}
      <ul className="groups starting">
        {view.groups.map((group) => {
          const edit = of(group.name);
          const others = kept.filter((name) => name !== group.name);
          return (
            <li key={key(group.name)} tabIndex={-1} className={edit.dropped ? "dropped" : ""}>
              <div>
                {!owner ? (
                  <strong>{edit.name}</strong>
                ) : edit.dropped || edit.into !== "" ? (
                  <strong>
                    {edit.dropped ? `${edit.name}, dropped` : `${edit.name}, joined with ${of(edit.into).name}`}
                  </strong>
                ) : (
                  <input
                    aria-label={`Name for ${group.name}`}
                    value={edit.name}
                    maxLength={40}
                    autoComplete="off"
                    onChange={(event) => change(group.name, { name: event.target.value })}
                  />
                )}
                {group.holds && <p className="quiet">{group.holds}</p>}
              </div>
              {owner && <div className="row">
                {edit.dropped || edit.into !== "" ? (
                  <button
                    className="small"
                    aria-label={`Bring back ${group.name}`}
                    onClick={(event) => {
                      stay(event.currentTarget);
                      change(group.name, { dropped: false, into: "" });
                    }}
                  >
                    Bring back
                  </button>
                ) : (
                  <>
                    <select
                      aria-label={`Join ${group.name} with`}
                      value=""
                      disabled={others.length === 0}
                      onChange={(event) => {
                        stay(event.currentTarget);
                        release(group.name);
                        change(group.name, { into: event.target.value });
                      }}
                    >
                      <option value="">Join with…</option>
                      {others.map((name) => (
                        <option key={name} value={name}>
                          {of(name).name}
                        </option>
                      ))}
                    </select>
                    <button
                      className="small"
                      aria-label={`Drop ${group.name}`}
                      onClick={(event) => {
                        stay(event.currentTarget);
                        release(group.name);
                        change(group.name, { dropped: true });
                      }}
                    >
                      Drop
                    </button>
                  </>
                )}
              </div>}
            </li>
          );
        })}
      </ul>
      {view.notes.map((line) => (
        <p key={line} className="quiet">
          {line}
        </p>
      ))}
      {!owner && <p>You are a viewer. Only an owner can save this.</p>}
      <p role="status">{wrong}</p>
      <Message note={note} />
      {owner && <button className="main" disabled={busy || wrong !== ""} onClick={() => void save()}>
        Save {kept.length}
      </button>}
    </section>
  );
}
