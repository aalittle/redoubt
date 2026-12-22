import { useState } from "react";
import { post, type Answer } from "./api";
import { asText, Heading, Info, Message, useAction } from "./shared";

const SOURCES: Record<string, string> = {
  question: "from your question",
  default: "assumed",
  correction: "corrected by you",
};

export function Ask({ onOpenRun }: { onOpenRun: (id: string) => void }) {
  const [question, setQuestion] = useState("");
  const [asked, setAsked] = useState("");
  const [corrections, setCorrections] = useState<Record<string, string>>({});
  const [answer, setAnswer] = useState<Answer | null>(null);
  const { busy, note, act } = useAction();

  const ask = (text: string, fixes: Record<string, string>) =>
    act(async () => {
      const reply = await post<Answer>("/api/ask", { question: text, corrections: fixes });
      // A correction that was refused leaves the last good answer and reading in place.
      if (reply.error && Object.keys(fixes).length > 0) throw new Error(reply.error);
      setAsked(text);
      setCorrections(fixes);
      setAnswer(reply);
    });

  return (
    <>
      <form
        className="ask"
        onSubmit={(event) => {
          event.preventDefault();
          void ask(question, {});
        }}
      >
        <label className="field">
          <span>Question</span>
          <input
            value={question}
            required
            maxLength={2000}
            autoComplete="off"
            placeholder="How much did I spend on groceries last month?"
            onChange={(e) => setQuestion(e.target.value)}
          />
        </label>
        <button className="main" disabled={busy}>
          Ask
        </button>
      </form>
      <Message note={note} />
      {answer && (
        <>
          <section aria-live="polite">
            <p className="asked">{asked}</p>
            {answer.error && <p className="note bad">{answer.error}</p>}
            {answer.table && <Result table={answer.table} truncated={answer.truncated} />}
          </section>
          {answer.fields.length > 0 && (
            <Reading
              key={answer.run_id}
              answer={answer}
              busy={busy}
              onCorrect={(fixes) => ask(asked, { ...corrections, ...fixes })}
            />
          )}
          {answer.sql && (
            <section>
              <Heading about="sql">SQL</Heading>
              <pre>{answer.sql}</pre>
            </section>
          )}
          <div className="row">
            <button onClick={() => onOpenRun(answer.run_id)}>Open the trace</button>
            <Info about="trace" />
          </div>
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
      <table>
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
  onCorrect,
}: {
  answer: Answer;
  busy: boolean;
  onCorrect: (fixes: Record<string, string>) => void;
}) {
  // Only the fields being changed are here. What a field shows is a description, not something
  // to edit, so a change starts from an empty box.
  const [edits, setEdits] = useState<Record<string, string>>({});
  const given = Object.fromEntries(Object.entries(edits).filter(([, value]) => value.trim() !== ""));
  return (
    <section>
      <Heading about="reading">How it was read</Heading>
      {answer.missing.length > 0 && (
        <p className="note bad">It needs a value for: {answer.missing.join(", ")}</p>
      )}
      <form
        onSubmit={(event) => {
          event.preventDefault();
          onCorrect(given);
        }}
      >
        <table className="reading">
          <tbody>
            {answer.fields.map((field) => (
              <tr key={field.name}>
                <th scope="row">{field.name}</th>
                <td>
                  {field.value}
                  {field.name in edits && (
                    <label className="field">
                      <small>{field.help}</small>
                      <input
                        aria-label={`New value for ${field.name}`}
                        value={edits[field.name]}
                        autoComplete="off"
                        autoFocus
                        onChange={(e) => setEdits({ ...edits, [field.name]: e.target.value })}
                      />
                    </label>
                  )}
                </td>
                <td className={`source ${field.source}`}>{SOURCES[field.source] ?? field.source}</td>
                <td>
                  {!(field.name in edits) && (
                    <button
                      type="button"
                      className="link"
                      aria-label={`Change ${field.name}`}
                      onClick={() => setEdits({ ...edits, [field.name]: "" })}
                    >
                      Change
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {Object.keys(edits).length > 0 && (
          <div className="row">
            <button className="main" disabled={busy || Object.keys(given).length === 0}>
              Ask again with my changes
            </button>
            <button type="button" onClick={() => setEdits({})}>
              Cancel
            </button>
          </div>
        )}
      </form>
    </section>
  );
}
