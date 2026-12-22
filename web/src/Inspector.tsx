import { useEffect, useState } from "react";
import { get, type Run, type Section, type TraceEvent } from "./api";
import { asText, Heading, Info, Message, useAction, when } from "./shared";

export function Inspector({ open, onOpen }: { open: string | null; onOpen: (id: string | null) => void }) {
  const [runs, setRuns] = useState<Run[]>([]);
  const [sections, setSections] = useState<Section[]>([]);
  const { note, act } = useAction();

  useEffect(() => {
    setSections([]);
    void act(async () => {
      if (open === null) setRuns((await get<{ runs: Run[] }>("/api/runs")).runs);
      else setSections((await get<{ sections: Section[] }>(`/api/runs/${encodeURIComponent(open)}`)).sections);
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  if (open === null) {
    return (
      <section>
        <Heading about="trace">Recent runs</Heading>
        <Message note={note} />
        {runs.length === 0 && <p className="quiet">No runs yet.</p>}
        <ul className="runs">
          {runs.map((run) => (
            <li key={run.id}>
              <button className="link" onClick={() => onOpen(run.id)}>
                {run.input || "(no question)"}
              </button>
              <span className="quiet">
                {when(run.at)} · {run.surface} · {run.stop_reason ?? "did not finish"}
              </span>
            </li>
          ))}
        </ul>
      </section>
    );
  }
  return (
    <section>
      <button onClick={() => onOpen(null)}>All runs</button>
      <Heading about="trace">Trace</Heading>
      <p className="quiet mono">{open}</p>
      <Message note={note} />
      {sections.map((section, index) => (
        <div key={index}>
          <h3>{section.title}</h3>
          <ol className="trace">
            {section.events.map((event) => (
              <Event key={event.seq} event={event} />
            ))}
          </ol>
        </div>
      ))}
    </section>
  );
}

function Event({ event }: { event: TraceEvent }) {
  const { type, seq: _seq, ts, ...rest } = event;
  const facts = Object.entries(rest).filter(
    ([, value]) => value !== null && value !== "" && JSON.stringify(value) !== "{}",
  );
  return (
    <li className={type === "blocked" || type === "error" ? "bad" : ""}>
      <div className="heading">
        <h4>{type.replaceAll("_", " ")}</h4>
        <Info about={type} />
        <time className="quiet" dateTime={ts}>
          {new Date(ts).toLocaleTimeString()}
        </time>
      </div>
      <dl>
        {facts.map(([name, value]) => (
          <div key={name}>
            <dt>{name.replaceAll("_", " ")}</dt>
            <dd>{asText(value)}</dd>
          </div>
        ))}
      </dl>
    </li>
  );
}
