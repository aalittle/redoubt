import { useCallback, useEffect, useState } from "react";
import { get, post, type AgentShown } from "./api";
import { Notes, type Note, type NoteType } from "./Memory";
import { People } from "./People";
import { Heading, Message, plural, useAction, when } from "./shared";

/** How the agent has done, what it was taught, and what it may do. The same page for any pack. */
export function Agent({
  owner,
  onChanged,
  onReview,
}: {
  owner: boolean;
  onChanged: () => void;
  onReview: () => void;
}) {
  const [shown, setShown] = useState<AgentShown | null>(null);
  const [notes, setNotes] = useState<{ entries: Note[]; types: NoteType[] } | null>(null);
  const [asked, setAsked] = useState<ReadonlySet<string>>(new Set()); // what a change now waits for
  const { busy, note, act } = useAction();

  const load = useCallback(async () => {
    const [agent, memory] = await Promise.all([
      get<AgentShown>("/api/agent"),
      get<{ entries: Note[]; types: NoteType[] }>("/api/memory"),
    ]);
    setShown(agent);
    setNotes(memory);
  }, []);
  useEffect(() => {
    void act(load);
    // Once: after that, each change here reloads.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [load]);

  const change = (work: () => Promise<string>) =>
    act(async () => {
      try {
        return await work();
      } finally {
        await load();
        onChanged();
      }
    });

  if (!shown) {
    return (
      <div className="figures">
        <Message note={note} />
        {busy && <p className="quiet">Looking…</p>}
      </div>
    );
  }
  const latest = shown.tests.latest;
  return (
    <div className="figures">
      <Message note={note} />
      <Heading about="agent_record">How its suggestions turned out</Heading>
      <p className="lead">
        A suggestion counts as right if you approved it and never changed it since. One that was approved without a
        close look counts as right too, so read this as the best case.
      </p>
      {shown.sources.length === 0 && <p>Nobody has decided a suggestion yet.</p>}
      {shown.sources.map((source) => (
        <section key={source.label}>
          <h3>{source.label}</h3>
          <p>
            <strong>
              {source.kept} of {source.decided} right ({percent(source.kept, source.decided)})
            </strong>
            . You chose something else for {source.changed} and rejected {source.dropped}.
          </p>
          <ol className="bars">
            {source.months.map((month) => (
              <li key={month.month}>
                <span>{month.month}</span>
                <span className="bar" aria-hidden="true">
                  <span style={{ width: `${(100 * month.kept) / month.decided}%` }} />
                </span>
                <span className="amount">
                  {month.kept} of {month.decided}
                </span>
              </li>
            ))}
          </ol>
        </section>
      ))}

      <section>
        <Heading about="taught">What you taught it</Heading>
        {shown.taught.length === 0 && <p>Nothing yet. It suggests a rule when you correct it.</p>}
        <ul className="lines">
          {shown.taught.map((rule) => {
            const key = JSON.stringify([rule.form, rule.values]);
            return (
              <li key={key}>
                <div>
                  <strong>{rule.label}</strong>
                  <p className="quiet">{rule.detail}</p>
                </div>
                {asked.has(key) ? (
                  <button className="small" onClick={onReview}>
                    Waiting in Review
                  </button>
                ) : (
                  <button
                    className="small"
                    disabled={busy || !owner}
                    onClick={() =>
                      void change(async () => {
                        await post(`/api/forms/${rule.form}`, { values: rule.values });
                        setAsked((before) => new Set(before).add(key));
                        return "Nothing is removed yet. Approve it in Review.";
                      })
                    }
                  >
                    Remove
                  </button>
                )}
              </li>
            );
          })}
        </ul>
        {!owner && shown.taught.length > 0 && <p className="quiet">Only an owner can remove one.</p>}
      </section>

      <section>
        <Heading about="memory">What it remembers about you ({notes?.entries.length ?? "…"})</Heading>
        {notes && (
          <Notes notes={notes.entries} types={notes.types} busy={busy} change={(work) => void change(work)} />
        )}
      </section>

      <People owner={owner} onChanged={onChanged} />

      <section>
        <Heading about="agent_limits">What it may do</Heading>
        <dl>
          {shown.limits.map((limit) => (
            <div key={limit.what}>
              <dt>{limit.what}</dt>
              <dd>{limit.allowed}</dd>
            </div>
          ))}
        </dl>
      </section>

      <section>
        <Heading about="agent_tests">Its test scores</Heading>
        {shown.tests.unread > 0 && (
          <p className="note bad">
            {plural(shown.tests.unread, "saved result")} could not be read, so a newer one may be missing here.
          </p>
        )}
        {!latest && <p>No test was run on this computer. Run “redoubt evals” in the terminal.</p>}
        {latest && (
          <>
            <p>
              From {when(latest.started)}, on made-up data and not on yours. Machine: {latest.machine}. Model:{" "}
              {latest.model ?? "none"}.
            </p>
            <div className="scroll" tabIndex={0} role="group" aria-label="Test scores">
              <table>
                <thead>
                  <tr>
                    <th>Test</th>
                    <th>Result</th>
                    <th>Goal</th>
                    <th></th>
                  </tr>
                </thead>
                <tbody>
                  {latest.scores.map((score, index) => (
                    <tr key={index}>
                      <td>
                        {score.suite}: {score.measures}
                      </td>
                      <td>{score.result}</td>
                      <td>{score.goal}</td>
                      <td>{score.passed === null ? "" : score.passed ? "Met" : "Missed"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </section>
    </div>
  );
}

/** Rounded down, so that one wrong is never shown as 100%. */
const percent = (part: number, whole: number) => `${Math.floor((100 * part) / whole)}%`;
