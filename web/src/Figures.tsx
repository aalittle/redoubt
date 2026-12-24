import { useCallback, useEffect, useRef, useState } from "react";
import { get, type Block, type ScreenQuestion, type ScreenRows, type ScreenShown } from "./api";
import { asText, Heading, Message, useAction } from "./shared";
import type { Target } from "./Talk";

const OLD = 60_000; // ms. Coming back to the window sooner than this shows what is already here.

/** A pack's screen. The page knows how to draw a figure, and not what any of them is about. */
export function Figures({
  name,
  looks,
  changes,
  onReview,
  onSteps,
}: {
  name: string;
  looks: number;
  changes: number;
  onReview: () => void;
  onSteps: (open: Target) => void;
}) {
  const [shown, setShown] = useState<ScreenShown | null>(null);
  const [open, setOpen] = useState<string | null>(null); // the question whose rows are shown
  const loaded = useRef({ at: 0, changes: -1 });
  const newest = useRef(0);
  const pressed = useRef<HTMLElement | null>(null); // where the keyboard goes when the rows close
  const { busy, note, act } = useAction();

  const load = useCallback(
    () =>
      act(async () => {
        const mine = ++newest.current;
        const reply = await get<ScreenShown>(`/api/screens/${encodeURIComponent(name)}`);
        if (mine === newest.current) setShown(reply);
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [name],
  );
  useEffect(() => {
    const { at, changes: then } = loaded.current;
    if (then === changes && Date.now() - at < OLD) return;
    loaded.current = { at: Date.now(), changes };
    void load();
  }, [load, looks, changes]);

  const press = (question: string) => {
    pressed.current = document.activeElement as HTMLElement | null;
    setOpen(question);
  };
  const close = () => {
    setOpen(null);
    pressed.current?.focus();
  };
  const view = shown?.view ?? null;
  const question = shown?.questions.find((one) => one.id === open);
  return (
    <div className="figures" onKeyDown={(event) => event.key === "Escape" && open && close()}>
      <Message note={note} />
      {!shown && busy && <p className="quiet">Adding it up…</p>}
      {shown?.error && (
        <div className="stopped failed">
          <strong>No figures</strong>
          <p>{shown.error}</p>
        </div>
      )}
      {view && (
        <>
          <Heading about="figures">{view.headline}</Heading>
          <p className="lead">{view.summary}</p>
          <div className="tiles">
            {view.blocks.map((block, index) =>
              block.type === "figure" ? <Tile key={index} block={block} open={open} onPress={press} /> : null,
            )}
          </div>
          {question && shown && (
            <Rows
              key={`${question.id} ${shown.run_id}`}
              screen={name}
              question={question}
              onClose={close}
              onSteps={() => onSteps({ id: shown.run_id })}
            />
          )}
          {view.blocks.map((block, index) =>
            block.type === "series" ? (
              <Bars key={index} block={block} onPress={press} />
            ) : block.type === "listing" ? (
              <Parts key={index} block={block} onPress={press} />
            ) : block.type === "queue_link" ? (
              <section key={index} className="band blue">
                <p>{block.note}</p>
                <button onClick={onReview}>{block.label}</button>
              </section>
            ) : null,
          )}
          <section>
            <h3>What this leaves out</h3>
            <ul>
              {view.limits.map((limit, index) => (
                <li key={index}>{limit}</li>
              ))}
            </ul>
          </section>
        </>
      )}
    </div>
  );
}

type Of<Name extends Block["type"]> = Extract<Block, { type: Name }>;

function Tile({ block, open, onPress }: { block: Of<"figure">; open: string | null; onPress: (id: string) => void }) {
  return (
    <button className="tile" aria-expanded={open === block.question} onClick={() => onPress(block.question)}>
      <span>{block.label}</span>
      <strong>{block.value}</strong>
      <span className="quiet">{block.note}</span>
    </button>
  );
}

/** How long a bar is, from 0 to 100. Money coming back can be more than money out: that is no bar. */
const share = (size: number, most: number) => (most > 0 ? Math.max(0, (size / most) * 100) : 0);

function Bars({ block, onPress }: { block: Of<"series">; onPress: (id: string) => void }) {
  const most = Math.max(0, ...block.points.map((point) => point.size));
  return (
    <section>
      <h3>{block.label}</h3>
      <ol className="bars">
        {block.points.map((point) => (
          <li key={point.label} className={point.unfinished ? "unfinished" : undefined}>
            <span>{point.label}</span>
            <span className="bar" aria-hidden="true">
              <span style={{ width: `${share(point.size, most)}%` }} />
            </span>
            <span className="amount">
              {point.value}
              {point.unfinished && " so far"}
            </span>
          </li>
        ))}
      </ol>
      <p className="quiet">{block.note}</p>
      <button className="go" onClick={() => onPress(block.question)}>
        See the rows
      </button>
    </section>
  );
}

function Parts({ block, onPress }: { block: Of<"listing">; onPress: (id: string) => void }) {
  const most = Math.max(0, ...block.rows.map((row) => row.size));
  return (
    <section>
      <h3>{block.label}</h3>
      <ul className="bars">
        {block.rows.map((row) => (
          <li key={row.label}>
            <span>{row.label}</span>
            <span className="bar" aria-hidden="true">
              <span style={{ width: `${share(row.size, most)}%` }} />
            </span>
            <span className="amount">{row.value}</span>
          </li>
        ))}
      </ul>
      <p className="quiet">{block.note}</p>
      <button className="go" onClick={() => onPress(block.question)}>
        See the rows
      </button>
    </section>
  );
}

/** What a number was made from: the rows, how it was asked, and the query. */
function Rows({
  screen,
  question,
  onClose,
  onSteps,
}: {
  screen: string;
  question: ScreenQuestion;
  onClose: () => void;
  onSteps: () => void;
}) {
  const [found, setFound] = useState<ScreenRows | null>(null);
  const heading = useRef<HTMLDivElement>(null);
  const { busy, note, act } = useAction();
  useEffect(() => {
    heading.current?.focus();
    void act(async () => {
      const path = `/api/screens/${encodeURIComponent(screen)}/${encodeURIComponent(question.id)}`;
      setFound(await get<ScreenRows>(path));
    });
    // Once: a new question, or new figures, makes a new one of these.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return (
    <section className="card behind" aria-label="Behind this number">
      <div ref={heading} tabIndex={-1}>
        <Heading about="rows">{question.label}</Heading>
      </div>
      <button className="small" onClick={onClose}>
        Close
      </button>
      <Message note={note} />
      {question.error && <p className="note bad">There is no answer: {question.error}</p>}
      {busy && <p className="quiet">Looking…</p>}
      {found?.error && <p className="note bad">{found.error}</p>}
      {found?.table && found.table.rows.length === 0 && <p className="quiet">No rows count for this.</p>}
      {found?.table && found.table.rows.length > 0 && (
        <div className="scroll" tabIndex={0} role="group" aria-label="Rows">
          <table>
            <thead>
              <tr>
                {found.table.columns.map((column) => (
                  <th key={column}>{column}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {found.table.rows.map((row, index) => (
                <tr key={index}>
                  {row.map((cell, at) => (
                    <td key={at}>{asText(cell)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {found?.truncated && (
        <p className="note">Only the first {found.table?.rows.length} rows are shown. The number counts all of them.</p>
      )}
      <details>
        <summary>How it was asked</summary>
        <dl>
          {question.fields.map((field) => (
            <div key={field.name}>
              <dt>{field.name}</dt>
              <dd>{field.value}</dd>
            </div>
          ))}
        </dl>
        {question.sql && <pre>{question.sql}</pre>}
      </details>
      <button className="go" onClick={onSteps}>
        See the steps
      </button>
    </section>
  );
}
