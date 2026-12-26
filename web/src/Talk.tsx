import { useCallback, useEffect, useRef, useState } from "react";
import { get, post, type Answer, type Run, type Section } from "./api";
import { asText, Heading, Message, plural, useAction, when } from "./shared";
import { Trace, type Step } from "./Trace";

const SOURCES: Record<string, string> = {
  question: "from your question",
  default: "assumed",
  correction: "corrected by you",
  fixed: "the screen’s own question",
};
const ENDINGS: Record<string, string> = {
  answered: "Answered",
  declined: "Not answered",
  refused: "Refused",
  error: "No answer",
  limit_reached: "Stopped at a limit",
  budget_exhausted: "Stopped at a limit",
  awaiting_approval: "Waiting for approval",
  suggested: "Finished",
  imported: "Imported",
};
const RECENT = 5; // earlier runs shown until asked for the rest

/** An answer is kept only here, in the page. The trace holds the steps, never the result's rows. */
type Turn = { run: Run; answer: Answer; changes: number };

/** Something to open that is not in the list, or may not be. With `event`, at the refusal that
 * happened then. `change` is the name of a change to the data, which has a trace but is not a run. */
export type Target = { id: string; event?: string; change?: string };
/** Asked for elsewhere on the page. `at` tells two requests for the same one apart. */
export type Wanted = Target & { at: number };

/** The conversation on the left, and the trace of the open run on the right. */
export function Talk({
  example,
  shown,
  looks,
  changes,
  wanted,
}: {
  example: string;
  shown: boolean;
  looks: number;
  changes: number;
  wanted: Wanted | null;
}) {
  const [question, setQuestion] = useState("");
  const [runs, setRuns] = useState<Run[]>([]);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [open, setOpen] = useState<string | null>(null);
  const [step, setStep] = useState<Step | null>(null);
  const [pane, setPane] = useState<"talk" | "trace">("talk");
  const [all, setAll] = useState(false);
  const [said, setSaid] = useState("");
  const openRow = useRef<HTMLLIElement>(null);
  const list = useRef<HTMLOListElement>(null);
  const openNow = useRef<string | null>(null); // `open`, for code that waited for a reply
  const moveTo = useRef<"open" | "list" | null>(null); // where the keyboard goes after a redraw
  const loaded = useRef(false);
  const [read, setRead] = useState(false); // the list came, so an empty one is really empty
  const { busy, note, act, clear } = useAction();
  const opening = useAction();

  const refresh = useCallback(async () => {
    const { runs: latest } = await get<{ runs: Run[] }>("/api/runs");
    // The server lists only the newest. The open one stays, even when it is no longer among them.
    setRuns((old) => [
      ...latest,
      ...old.filter((run) => run.id === openNow.current && !latest.some((other) => other.id === run.id)),
    ]);
    loaded.current = true;
    setRead(true);
  }, []);
  // Again each time this screen or the window comes back: Review and the terminal make runs too.
  useEffect(() => {
    if (!shown) return;
    if (loaded.current) void refresh().catch(() => undefined);
    else void act(refresh);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [refresh, shown, looks]);
  useEffect(() => {
    // Braces, so nothing is returned. Newer browsers return a promise here, and React would call
    // it as the effect's clean-up and take the whole page down.
    openRow.current?.scrollIntoView({ block: "start" });
  }, [open]);
  // The button that was pressed is gone after the redraw. Without this the keyboard is nowhere.
  useEffect(() => {
    if (moveTo.current === "open") openRow.current?.querySelector("h2")?.focus({ preventScroll: true });
    if (moveTo.current === "list") list.current?.querySelector("button")?.focus();
    moveTo.current = null;
  }, [open, all]);

  const newest = useRef(0);
  const show = (id: string) => {
    newest.current += 1; // a slower reply must not take over from what is opened now
    openNow.current = id;
    setOpen(id);
    setStep(null);
  };
  const fetchAndOpen = ({ id, event, change }: Target) =>
    // Not `act`: that would make a question that is still running look finished.
    opening.act(async () => {
      const mine = ++newest.current;
      const path = `/api/runs/${encodeURIComponent(id)}`;
      const { sections } = await get<{ sections: Section[] }>(path);
      if (mine !== newest.current) return; // something else was asked for since
      const run = change === undefined ? runFrom(id, sections) : changeFrom(id, change, sections);
      setRuns((old) => (old.some((other) => other.id === id) ? old : [...old, run]));
      show(id);
      point(change !== undefined ? "proposal" : event !== undefined ? "blocked" : "run_start", undefined, event);
    });
  useEffect(() => {
    if (wanted) void fetchAndOpen(wanted);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wanted]);
  /** Point at one step of the open run. `at` is new each time, so the same link works twice. */
  const point = (type: string, field?: string, ts?: string) => {
    setPane("trace");
    setStep({ type, field, ts, at: Date.now() });
  };

  /** `corrects` is the run being asked again with something put right. */
  const ask = (text: string, corrections: Record<string, string>, typed: boolean, corrects: string | null = null) =>
    act(async () => {
      opening.clear();
      setSaid("");
      const at = new Date().toISOString();
      const before = openNow.current;
      try {
        const answer = await post<Answer>("/api/ask", { question: text, corrections, corrects }, false);
        // A correction that was refused leaves the last good answer and reading in place.
        if (answer.error && Object.keys(corrections).length > 0) throw new Error(answer.error);
        const ending = answer.error ? "error" : answer.table ? "answered" : "declined";
        const run = {
          id: answer.run_id,
          at,
          agent: "",
          surface: "web",
          input: text,
          stop_reason: ending,
          corrections,
          kind: "question" as const,
          corrects,
        };
        setTurns((old) => [...old, { run, answer, changes }]);
        // What the person did while waiting stands: another run they opened, or a next question.
        if (openNow.current === before) {
          if (!typed) moveTo.current = "open";
          show(answer.run_id);
        }
        if (typed) setQuestion((now) => (now === text ? "" : now));
        setSaid(`${ENDINGS[ending]}${inShort(answer)}. The steps are in the trace.`);
      } finally {
        // The run is in the trace even when it failed. Not being able to list it is no reason to
        // hide the answer, or to replace the message that says what went wrong.
        await refresh().catch(() => undefined);
      }
    });

  // The server's list, plus any answer it has not listed yet, oldest first.
  const listed = new Set(runs.map((run) => run.id));
  const items = [...runs, ...turns.map((turn) => turn.run).filter((run) => !listed.has(run.id))].sort(
    (a, b) => time(a) - time(b),
  );
  const mine = new Map(turns.map((turn) => [turn.run.id, turn]));
  const recent = new Set(items.slice(-RECENT).map((run) => run.id));
  const visible = items.filter((run) => all || recent.has(run.id) || mine.has(run.id) || run.id === open);
  const current = items.find((run) => run.id === open);

  return (
    <div className="panes" data-pane={pane}>
      <div className="pick" role="group" aria-label="Show">
        {(["talk", "trace"] as const).map((name) => (
          <button key={name} aria-pressed={pane === name} onClick={() => setPane(name)}>
            {name === "talk" ? "Conversation" : "Trace"}
          </button>
        ))}
      </div>
      <section className="talk" aria-label="Conversation">
        <div className="scroller">
          {items.length === 0 && (read || !busy) && (
            <p className="quiet">
              {read ? "No questions yet. Ask one below." : "Your earlier questions can’t be read right now."}
            </p>
          )}
          {visible.length < items.length && (
            <button
              className="small"
              onClick={() => {
                moveTo.current = "list";
                setAll(true);
              }}
            >
              Show {items.length - visible.length} earlier
            </button>
          )}
          <ol className="runs" ref={list}>
            {visible.map((run) =>
              run.id === open ? (
                <li key={run.id} ref={openRow} className="open">
                  <Opened
                    run={run}
                    turn={mine.get(run.id)}
                    stale={(mine.get(run.id)?.changes ?? changes) !== changes}
                    busy={busy}
                    onAsk={(corrections, corrects) => void ask(run.input, corrections, false, corrects)}
                    onFirst={(id) => void fetchAndOpen({ id })}
                    onPoint={point}
                  />
                </li>
              ) : (
                <li key={run.id}>
                  <button className="run" 
                    onClick={() => {
                      opening.clear();
                      clear(); // it was about something else
                      moveTo.current = "open";
                      show(run.id);
                    }}
                  >
                    <time dateTime={run.at}>{run.at ? shortTime(run.at) : "Time not known"}</time>
                    <span className="asked">{run.input || "(no question)"}</span>
                    <span className="ending">{ending(run)}</span>
                  </button>
                </li>
              ),
            )}
          </ol>
        </div>
        <form
          className="ask"
          onSubmit={(event) => {
            event.preventDefault();
            void ask(question, {}, true);
          }}
        >
          <Message note={note ?? opening.note} />
          <label>
            <span>Question</span>
            <input
              value={question}
              required
              maxLength={2000}
              autoComplete="off"
              placeholder={example}
              onChange={(e) => setQuestion(e.target.value)}
            />
          </label>
          <button className="main" disabled={busy}>
            {busy ? "Working…" : "Ask"}
          </button>
          <p role="status" className="heard">
            {said}
          </p>
        </form>
      </section>
      <section className="steps" aria-label="Trace">
        <Trace key={open} run={current ?? null} step={step} changes={changes} />
      </section>
    </div>
  );
}

/** The answer itself, for someone who hears the page rather than sees it. */
function inShort({ table }: Answer): string {
  if (!table) return "";
  const only = table.rows.length === 1 && table.columns.length === 1 ? table.rows[0] : undefined;
  return only ? `: ${asText(only[0])}` : `, ${plural(table.rows.length, "row")}`;
}

/** A run as the list would show it, from its trace. */
function runFrom(id: string, sections: Section[]): Run {
  const events = sections[0]?.events ?? [];
  const start = events[0];
  const last = events.at(-1);
  if (start?.type !== "run_start") throw new Error("The trace of that run can’t be read.");
  const reading = events.find((event) => event.type === "reading");
  return {
    id,
    at: start.ts,
    agent: String(start.agent),
    surface: String(start.surface),
    input: String(start.user_input),
    stop_reason: last?.type === "run_end" ? String(last.stop_reason) : null,
    corrections: (reading?.corrections ?? {}) as Record<string, string>,
    // Opening a screen is no question to ask again either.
    kind: start.kind === "job" || start.kind === "screen" ? "job" : "question",
    corrects: typeof start.corrects === "string" ? start.corrects : null,
  };
}

function changeFrom(id: string, name: string, sections: Section[]): Run {
  const first = sections.flatMap((section) => section.events)[0];
  return {
    id,
    at: first?.ts ?? "", // not known, and the page must not make one up
    agent: "",
    surface: "",
    input: name,
    stop_reason: null,
    corrections: {},
    kind: "change",
    corrects: null,
  };
}

/** For the order of the list: something with no known time goes last. */
const time = (run: Run) => (run.at ? Date.parse(run.at) : Number.MAX_SAFE_INTEGER);

const ending = (run: Run) =>
  run.kind === "change"
    ? "Change"
    : run.stop_reason === null ? "Did not finish" : (ENDINGS[run.stop_reason] ?? run.stop_reason);

/** The time for today, and the day for anything older. */
function shortTime(iso: string) {
  const at = new Date(iso);
  return at.toDateString() === new Date().toDateString()
    ? at.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
    : at.toLocaleDateString([], { month: "short", day: "numeric" });
}

function Opened({
  run,
  turn,
  stale,
  busy,
  onAsk,
  onFirst,
  onPoint,
}: {
  run: Run;
  turn: Turn | undefined;
  stale: boolean;
  busy: boolean;
  onAsk: (corrections: Record<string, string>, corrects: string | null) => void;
  onFirst: (id: string) => void;
  onPoint: (type: string, field?: string) => void;
}) {
  const changed = Object.entries(run.corrections);
  const again = (
    <button disabled={busy} onClick={() => onAsk(run.corrections, null)}>
      Ask again
    </button>
  );
  const heading = (
    <>
      <p className="quiet">
        {run.at ? when(run.at) : "Time not known"}
        {run.surface === "cli" && (run.kind === "job" ? " · from the terminal" : " · asked in the terminal")}
      </p>
      <h2 tabIndex={-1}>{run.input || "(no question)"}</h2>
      {changed.length > 0 && (
        <p className="said">You changed {changed.map(([name, value]) => `${name} to ${value}`).join(", ")}</p>
      )}
      {run.corrects && (
        <p className="row">
          <button className="go" onClick={() => onFirst(run.corrects as string)}>
            See the question this corrects
          </button>
        </p>
      )}
    </>
  );
  if (!turn) {
    return (
      <>
        {heading}
        <p>
          {run.kind === "change" ? (
            "A change to your data, not a question. The trace shows who asked for it, and each decision on it."
          ) : run.kind === "job" ? (
            <>
              <strong>{ending(run)}.</strong> A job, not a question. The trace shows what it did.
            </>
          ) : (
            <>
              <strong>{ending(run)}.</strong> Answers are not kept after you leave the page. The trace shows
              how this one was made.
            </>
          )}
        </p>
        <div className="row">
          <button className="go" onClick={() => onPoint(run.kind === "change" ? "proposal" : "run_start")}>
            See the steps
          </button>
          {/* "suggested" is a job from before jobs were marked. A refused correction is not in the list, so asking again would quietly ask without it. */}
          {run.kind === "question" && run.input && !["refused", "suggested"].includes(run.stop_reason ?? "") && again}
        </div>
      </>
    );
  }
  const { answer } = turn;
  return (
    <>
      {heading}
      {stale && <p className="note">Your data may have changed since this answer. Ask again to be sure.</p>}
      {answer.error && (
        <div className="stopped failed">
          <strong>No answer</strong>
          <p>{answer.error}</p>
        </div>
      )}
      {!answer.error && answer.missing.length > 0 && (
        <div className="stopped">
          <strong>Not answered. The reading is not complete.</strong>
          <ul>
            {answer.missing.map((why, index) => (
              <li key={index}>{why}</li>
            ))}
          </ul>
        </div>
      )}
      {answer.table && <Result table={answer.table} truncated={answer.truncated} />}
      <div className="row">
        <button className="go" onClick={() => onPoint(answer.table ? "tool_result" : "run_end")}>
          {answer.table ? "See the step that found this" : "See where it stopped"}
        </button>
        {(answer.error || stale) && again}
      </div>
      {answer.fields.length > 0 && (
        <Reading
          answer={answer}
          busy={busy}
          onPoint={onPoint}
          onCorrect={(fixes) => onAsk({ ...run.corrections, ...fixes }, run.id)}
        />
      )}
      {answer.sql && (
        <>
          <Heading about="sql">SQL</Heading>
          <pre>{answer.sql}</pre>
        </>
      )}
    </>
  );
}

function Result({ table, truncated }: { table: NonNullable<Answer["table"]>; truncated: boolean }) {
  const only = table.rows.length === 1 && table.columns.length === 1 ? table.rows[0] : undefined;
  if (only) return <p className="answer">{asText(only[0])}</p>;
  if (table.rows.length === 0) return <p className="quiet">No rows matched.</p>;
  return (
    <div className="scroll">
      <table className={table.columns.length === 2 ? "pairs" : ""}>
        <thead>
          <tr>
            {table.columns.map((column) => (
              <th key={column}>{column}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {table.rows.map((row, index) => (
            <tr key={index}>
              {row.map((cell, at) => (
                <td key={at}>{asText(cell)}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      {truncated && <p className="note bad">Only the first rows are shown.</p>}
    </div>
  );
}

function Reading({
  answer,
  busy,
  onPoint,
  onCorrect,
}: {
  answer: Answer;
  busy: boolean;
  onPoint: (type: string, field?: string) => void;
  onCorrect: (fixes: Record<string, string>) => void;
}) {
  // Only the fields being changed are here. What a field shows is a description, not something
  // to edit, so a change starts from an empty box.
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [next, setNext] = useState("");
  const pick = useRef<HTMLSelectElement>(null);
  const given = Object.fromEntries(Object.entries(edits).filter(([, value]) => value.trim() !== ""));
  const stated = answer.fields.filter((field) => field.source !== "default");
  const assumed = answer.fields.filter((field) => field.source === "default");
  const left = answer.fields.filter((field) => !(field.name in edits));
  const chosen = left.some((field) => field.name === next) ? next : "";
  return (
    <>
      <Heading about="reading">How it was read</Heading>
      <ul className="stated">
        {stated.map((field) => (
          <li key={field.name}>
            <span className="quiet">
              {field.name} · {SOURCES[field.source] ?? field.source}
            </span>
            <button className="go" onClick={() => onPoint("reading", field.name)}>
              {field.value}
            </button>
          </li>
        ))}
      </ul>
      {assumed.length > 0 && (
        <>
          <h3>Assumed</h3>
          <dl className="assumed">
            {assumed.map((field) => (
              <div key={field.name}>
                <dt>{field.name}</dt>
                <dd>{field.value}</dd>
              </div>
            ))}
          </dl>
        </>
      )}
      <form
        onSubmit={(event) => {
          event.preventDefault();
          onCorrect(given);
        }}
      >
        {answer.fields
          .filter((field) => field.name in edits)
          .map((field) => (
            <label key={field.name} className="field">
              <span>New value for {field.name}</span>
              <input
                value={edits[field.name]}
                autoComplete="off"
                autoFocus
                onChange={(e) => setEdits({ ...edits, [field.name]: e.target.value })}
              />
              <small>{field.help}</small>
            </label>
          ))}
        {/* A button, not a change as soon as a field is picked: with the arrow keys, some browsers
            pick every field on the way to the one you want. */}
        <div className="row">
          <select
            ref={pick}
            aria-label="Field to change"
            value={chosen}
            onChange={(e) => setNext(e.target.value)}
          >
            <option value="">Something wrong?</option>
            {left.map((field) => (
              <option key={field.name}>{field.name}</option>
            ))}
          </select>
          <button
            type="button"
            className="small"
            disabled={chosen === ""}
            onClick={() => {
              setEdits({ ...edits, [chosen]: "" });
              setNext("");
            }}
          >
            Change
          </button>
        </div>
        {Object.keys(edits).length > 0 && (
          <div className="row">
            <button className="main" disabled={busy || Object.keys(given).length === 0}>
              Ask again with my changes
            </button>
            <button
              type="button"
              onClick={() => {
                setEdits({});
                pick.current?.focus();
              }}
            >
              Cancel
            </button>
          </div>
        )}
      </form>
    </>
  );
}
