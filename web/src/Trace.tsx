import { useEffect, useRef, useState, type ReactNode } from "react";
import { get, type Run, type Section, type TraceEvent } from "./api";
import { asText, Heading, Info, Message, plural, useAction } from "./shared";

/** One step to point at: the last of its type, or the one at `ts`. `at` tells two requests for the same step apart. */
export type Step = { type: string; field?: string; ts?: string; at: number };

type Mark = "stop" | "blocked" | "error";

/** Each kind of step in plain words. A kind that is not here shows its own name. */
const TITLES: Record<string, string> = {
  run_start: "Question received",
  route: "Way to answer chosen",
  model_call: "Model called",
  capability_check: "Access checked",
  capability_token: "Permission",
  tool_call: "Tool called",
  tool_result: "Result came back",
  injection_check: "Data scanned",
  blocked: "Blocked",
  memory_read: "Notes read",
  memory_write: "Note changed",
  proposal: "Change proposed",
  approval: "Change decided",
  budget: "Model use counted",
  reading: "Question read",
  notice: "Note",
  error: "Error",
  run_end: "Run ended",
};

function title(event: TraceEvent): string {
  if (event.type === "tool_result" && !event.ok) return "The tool failed";
  if (event.type === "run_start" && event.kind === "job") return "Job started";
  if (event.type === "run_start" && event.kind === "screen") return "Screen opened";
  if (event.type === "run_start" && event.surface !== "web" && event.surface !== "cli") return "Run started";
  return TITLES[event.type] ?? event.type.replaceAll("_", " ");
}

const ROUTES: Record<string, string> = {
  rules: "Code only, no model",
  classifier: "A small model on this computer",
  local: "The model on this computer",
  api: "A cloud model",
};

/** One line about a step. Everything it recorded is one click away, so this may leave things out. */
function gist(event: TraceEvent): string {
  switch (event.type) {
    case "run_start":
      return `${asText(event.role)}, from ${event.surface === "web" ? "the web page" : event.surface === "cli" ? "the terminal" : asText(event.surface)}`;
    case "route":
      return ROUTES[String(event.route)] ?? asText(event.route);
    case "model_call":
      return `${asText(event.tokens_in)} tokens in, ${asText(event.tokens_out)} out`;
    case "capability_check":
      return `${event.allowed ? "allowed" : "refused"}: ${asText(event.tool)}`;
    case "capability_token":
      return `${asText(event.action)}: ${asText(event.tool)}`;
    case "tool_call":
      return asText(event.tool);
    case "tool_result":
      if (!event.ok) return asText(event.error);
      return typeof event.row_count === "number" ? plural(event.row_count, "row") : asText(event.summary);
    case "budget":
      return `${asText(event.used)} of ${asText(event.cap)} used, ${event.action === "none" ? "no action" : asText(event.action)}`;
    case "injection_check":
      return `${asText(event.fields_checked)} fields, ${Array.isArray(event.flagged) ? event.flagged.length : "?"} flagged`;
    case "blocked":
      return asText(event.detail);
    case "proposal":
      return asText(event.kind).replaceAll("_", " ");
    case "approval":
      return `${asText(event.decision)}, ${event.applied ? "written" : "nothing written"}`;
    case "reading": {
      const missing = Array.isArray(event.missing) ? event.missing.length : 0;
      const fields = plural(Object.keys((event.fields ?? {}) as object).length, "field");
      return missing > 0 ? `${fields}, not complete` : fields;
    }
    case "notice":
      return asText(event.text);
    case "error":
      return asText(event.message);
    case "run_end":
      return asText(event.stop_reason).replaceAll("_", " ");
    default:
      return "";
  }
}

function markOf(event: TraceEvent): Mark {
  if (event.type === "blocked" || (event.type === "capability_check" && !event.allowed)) return "blocked";
  if (event.type === "error" || (event.type === "tool_result" && !event.ok)) return "error";
  return event.type === "run_end" && event.error ? "error" : "stop";
}

/** Every step is numbered from 0, so a gap means a line of the file was lost. */
const whole = (events: TraceEvent[]) => events.every((event, index) => event.seq === index);

/** What answered this run. The same rules as `_read` and `_route` in api/promises.py: a trace with
 * a gap, a run that did not end, or a model call that no route explains could have used the cloud,
 * and we would not know. */
function answeredBy(events: TraceEvent[]): string {
  const routes = new Set(events.filter((e) => e.type === "route").map((e) => String(e.route)));
  if (routes.has("api")) return ROUTES.api as string;
  if (!whole(events)) return "Not known: part of the trace is missing";
  if (events.at(-1)?.type !== "run_end") return "Not known: the run did not finish";
  for (const route of ["local", "classifier"]) if (routes.has(route)) return ROUTES[route] as string;
  if (events.some((e) => e.type === "model_call")) return "Not known: a model was used, and not which";
  return routes.has("rules") ? (ROUTES.rules as string) : "Nothing: it ended first";
}

function tokens(events: TraceEvent[]): string {
  const end = events.at(-1);
  if (end?.type !== "run_end" || !whole(events)) return "Not known";
  return `${Number(end.tokens_in) + Number(end.tokens_out)} used`;
}

/** `changes` counts what this page may have changed. A change to the data gets more steps after it
 * is opened, when someone decides on it, so it is read again then and each time it is asked for. */
export function Trace({ run, step, changes }: { run: Run | null; step: Step | null; changes: number }) {
  const [sections, setSections] = useState<Section[]>([]);
  const [opened, setOpened] = useState<ReadonlySet<string>>(new Set());
  const [field, setField] = useState<string>();
  const target = useRef<HTMLButtonElement>(null);
  const [aim, setAim] = useState<string | null>(null);
  const [tries, setTries] = useState(0);
  const { busy, note, act } = useAction();
  const id = run?.id;
  const fresh = run?.kind === "change" ? `${changes}.${step?.at}` : "";
  const top = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (id === undefined) return;
    let gone = false; // another run was opened first, so this reply is no longer the one to show
    void act(async () => {
      const found = (await get<{ sections: Section[] }>(`/api/runs/${encodeURIComponent(id)}`)).sections;
      if (gone) return;
      setSections(found);
      const first = keys(found).find(([, event]) => markOf(event) !== "stop");
      if (first) setOpened(new Set([first[0]]));
    });
    return () => {
      gone = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, tries, fresh]);

  // A link in the conversation opens its step here, and moves the keyboard to it. On a narrow
  // screen the link has just been hidden, so the keyboard would otherwise be nowhere.
  useEffect(() => {
    if (!step) return;
    const found = keys(sections).findLast(
      ([, event]) => event.type === step.type && (step.ts === undefined || Date.parse(event.ts) === Date.parse(step.ts)),
    );
    if (!found) {
      if (sections.length > 0) top.current?.focus(); // it can't be read: go to where that is said
      return;
    }
    setOpened(new Set([found[0]]));
    setField(step.field);
    setAim(found[0]);
  }, [step, sections]);
  useEffect(() => {
    if (aim === null) return;
    target.current?.focus();
    setAim(null);
  }, [aim]);

  const head = <Heading about="trace">Trace</Heading>;
  if (!run) {
    return (
      <>
        {head}
        <p className="quiet">Ask a question, or open one on the left, to see every step it took.</p>
      </>
    );
  }
  const events = sections[0]?.events ?? [];
  const every = keys(sections).map(([key]) => key);
  const allOpen = every.length > 0 && every.every((key) => opened.has(key));
  return (
    <>
      <div className="top" ref={top} tabIndex={-1}>
        {head}
        {every.length > 0 && (
          <button className="small" onClick={() => setOpened(new Set(allOpen ? [] : every))}>
            {allOpen ? "Close all steps" : "Open all steps"}
          </button>
        )}
      </div>
      <p className="quiet mono">{run.id}</p>
      <Message note={note} />
      {note?.bad && (
        <button className="small" onClick={() => setTries(tries + 1)}>
          Try again
        </button>
      )}
      {busy && <p className="quiet">Reading the trace…</p>}
      {events[0]?.type === "run_start" && (
        <dl className="facts">
          <Fact name="Handled by" about="route">
            {answeredBy(events)}
          </Fact>
          <Fact name="Model tokens" about="model_call">
            {tokens(events)}
          </Fact>
        </dl>
      )}
      {sections.map((section, at) => (
        <div key={at}>
          {sections.length > 1 && <h3>{section.title}</h3>}
          {section.events.length === 0 && <p className="note bad">This part of the trace can’t be read.</p>}
          {!whole(section.events) && (
            <p className="note bad">Part of this trace is missing, so it does not show everything that happened.</p>
          )}
          <ol className="line">
            {section.events.map((event) => {
              const key = `${at}.${event.seq}`;
              return (
                <Stop
                  key={key}
                  event={event}
                  open={opened.has(key)}
                  field={event.type === "reading" ? field : undefined}
                  button={key === aim ? target : undefined}
                  onToggle={() => {
                    const next = new Set(opened);
                    if (!next.delete(key)) next.add(key);
                    setOpened(next);
                  }}
                />
              );
            })}
          </ol>
        </div>
      ))}
    </>
  );
}

const keys = (sections: Section[]): [string, TraceEvent][] =>
  sections.flatMap((section, at) =>
    section.events.map((event): [string, TraceEvent] => [`${at}.${event.seq}`, event]),
  );

function Fact({ name, about, children }: { name: string; about: string; children: ReactNode }) {
  return (
    <div>
      <dt>
        {name} <Info about={about} />
      </dt>
      <dd>{children}</dd>
    </div>
  );
}

function Stop({
  event,
  open,
  field,
  button,
  onToggle,
}: {
  event: TraceEvent;
  open: boolean;
  field: string | undefined;
  button: React.Ref<HTMLButtonElement> | undefined;
  onToggle: () => void;
}) {
  const { seq: _seq, ts, ...rest } = event;
  const mark = markOf(event);
  // Every field the event has, whatever its type. A reading shows its own fields better below.
  const facts = Object.entries(rest).filter(
    ([name, value]) =>
      value !== null &&
      value !== "" &&
      JSON.stringify(value) !== "{}" &&
      !(event.type === "reading" && (name === "fields" || name === "sources")),
  );
  const read = event.type === "reading" ? Object.entries((event.fields ?? {}) as Record<string, string>) : [];
  const sources = (event.sources ?? {}) as Record<string, string>;
  return (
    <li className={mark === "stop" ? "" : mark}>
      <div className={open ? "stop on" : "stop"}>
        <button ref={button} aria-expanded={open} onClick={onToggle}>
          <strong>{title(event)}</strong>
          <span className="quiet">{gist(event)}</span>
        </button>
        <time className="mono" dateTime={ts}>
          {new Date(ts).toLocaleTimeString()}
        </time>
        <Info about={event.type} />
      </div>
      {open && (
        <div className="detail">
          {read.length > 0 && (
            <dl className="read">
              {read.map(([name, value]) => (
                <div key={name} className={name === field ? "hit" : ""}>
                  <dt>{name}</dt>
                  <dd>{value}</dd>
                  <dd className="quiet">{sources[name]}</dd>
                </div>
              ))}
            </dl>
          )}
          <dl>
            {facts.map(([name, value]) => (
              <div key={name}>
                <dt>{name.replaceAll("_", " ")}</dt>
                <dd>{asText(value)}</dd>
              </div>
            ))}
          </dl>
        </div>
      )}
    </li>
  );
}
