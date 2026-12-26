import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Agent } from "./Agent";
import { Sentence } from "./Sentence";
import {
  get,
  post,
  postQuietly,
  type Block,
  type Fact,
  type ListedRow,
  type Pack,
  type Proposal,
  type ScreenShown,
  type Since,
  type Way,
} from "./api";
import { address, Changed, Figures, Growing, NoFigures, OLD, OneQuestion, Rows, share, Small } from "./Figures";
import { Memory } from "./Memory";
import { Info, Message, NoModel, useAction } from "./shared";
import { Pencil } from "./Pencil";
import { Review } from "./Review";
import { Taught } from "./Taught";
import type { Target } from "./Talk";

/** The papers that every pack's letter comes with. */
export const REVIEW = "review";
export const FILES = "files";
export const STEPS = "steps";
export const NOTES = "notes";
export const LIMITS = "limits";
const TAUGHT = "taught";

type Around = {
  pack: Pack;
  name: string; // the letter's own screen
  owner: boolean;
  mended: number;
  onChanged: () => void;
  onAnswered: () => void; // something the letter asked, so its words are now different
  onReview: () => void;
  onSteps: (open: Target) => void;
  asked: ReadonlySet<string>; // changes asked for here, that now wait in Review
  onAsked: (key: string, proposal: string) => void;
};

/** The pack's page of sentences, and the papers that come with it. The page knows how to set a
 * sentence and open what is behind it, and not what any of it is about. */
export function Letter({
  pack,
  reader,
  owner,
  looks,
  changes,
  open,
  onOpen,
  asked,
  onAsk,
  onChanged,
  onReview,
  onSteps,
  mended,
  files,
  steps,
}: {
  pack: Pack;
  reader: string;
  owner: boolean;
  looks: number;
  changes: number;
  open: string | null; // the paper that is open, by name
  onOpen: (paper: string | null) => void;
  asked: string | null; // the sentence that is answered beside the letter
  onAsk: (sentence: string | null) => void;
  onChanged: () => void;
  onReview: () => void;
  onSteps: (open: Target) => void;
  mended: number; // times everything was read again after trouble
  files: ReactNode; // the paper that adds a file, or null where the pack takes none
  steps: ReactNode; // the paper to ask the model on, with every step. It stays, unseen, when closed
}) {
  const name = pack.letter?.name ?? null; // a pack without one has only the papers
  const [shown, setShown] = useState<ScreenShown | null>(null);
  const loaded = useRef({ at: 0, changes: -1 });
  const newest = useRef(0);
  const { busy, note, act } = useAction();
  const load = useCallback(
    () =>
      act(async () => {
        if (name === null) return;
        const mine = ++newest.current;
        const reply = await get<ScreenShown>(address(name));
        if (mine !== newest.current) return;
        // The same words again: keep them, so that what the person has open stays open.
        setShown((old) => (old && same(old, reply) ? old : reply));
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

  // The button that was pressed is gone by then, so the keyboard goes to the new words.
  const words = useRef<HTMLDivElement>(null);
  const answered = useRef(false);
  useEffect(() => {
    if (!answered.current) return;
    answered.current = false;
    words.current?.focus();
  }, [shown]);
  const onAnswered = () => {
    answered.current = true;
    onChanged();
  };

  // What this member had not seen yet. Reading the letter is what counts as looking.
  const [news, setNews] = useState<Since | "lost" | null>(null);
  const [waiting, setWaiting] = useState<ReadonlySet<string> | null>(null); // null: can't tell
  const look = useCallback(async () => {
    const [since, proposals] = await Promise.allSettled([
      postQuietly<Since>("/api/visit"),
      get<{ proposals: Proposal[] }>("/api/proposals"),
    ]);
    setNews(since.status === "fulfilled" ? since.value : "lost");
    setWaiting(proposals.status === "fulfilled" ? new Set(proposals.value.proposals.map(({ id }) => id)) : null);
  }, []);
  useEffect(() => {
    void look();
  }, [look, looks, changes, mended]);
  // What was asked for here, and as which proposal. Once that is decided, its button works again.
  const [sent, setSent] = useState<ReadonlyMap<string, string>>(new Map());
  const asks = new Set([...sent].filter(([, id]) => waiting === null || waiting.has(id)).map(([key]) => key));
  const [askedFor, setAskedFor] = useState(0); // times, so that an open Review looks again
  const onAsked = (key: string, proposal: string) => {
    setAskedFor((n) => n + 1);
    setWaiting((before) => before && new Set(before).add(proposal));
    setSent((before) => new Map(before).set(key, proposal));
  };

  const papers = [
    { name: REVIEW, title: `Review${waiting === null ? "" : waiting.size > 0 ? ` (${waiting.size} waiting)` : ""}` },
    ...pack.screens,
    { name: TAUGHT, title: "What you taught me" },
    { name: NOTES, title: "Your notes" },
    { name: LIMITS, title: "What I may do" },
    ...(pack.importer && files ? [{ name: FILES, title: pack.importer.title }] : []),
    { name: STEPS, title: "Ask the model, and see every step" },
  ];
  const paper = papers.find((one) => one.name === open);
  const view = shown?.view ?? null;
  return (
    <div className="letter">
      <Message note={note} />
      {name !== null && <article className="sheet">
        <div className="edge" aria-hidden="true" />
        <div ref={words} className="words" tabIndex={-1}>
          {!shown && busy && <p className="quiet">Adding it up…</p>}
          {shown?.error && <NoFigures error={shown.error} />}
          {shown && view && (
            <>
              <p className="quiet dated">{view.headline}</p>
              <p>{reader},</p>
              {owner && pack.no_model !== null && <NoModel why={pack.no_model} />}
              {view.blocks.map((block, index) => (
                <Part
                  // What was settled in the queue outlives new figures. The rest starts again.
                  key={block.type === "queue_link" ? block.type : `${shown.run_id} ${index}`}
                  block={block}
                  shown={shown}
                  around={{ pack, name: name ?? "", owner, mended, onChanged, onAnswered, onReview, onSteps, asked: asks, onAsked }}
                />
              ))}
              {news && <Changed news={news} />}
              <details>
                <summary>What this leaves out</summary>
                <ul>
                  {view.limits.map((limit) => (
                    <li key={limit}>{limit}</li>
                  ))}
                </ul>
              </details>
            </>
          )}
        </div>
      </article>}
      {pack.asking !== null && (
        <Sentence
          name={pack.asking}
          pack={pack}
          owner={owner}
          changes={changes}
          asked={asked}
          onAsk={onAsk}
          waiting={asks}
          onWaiting={onAsked}
          onChanged={onChanged}
          onReview={onReview}
          onSteps={onSteps}
        />
      )}
      <section className="enclosed" aria-labelledby="enclosed">
        <div className="papers">
          <h2 id="enclosed">Enclosed</h2>
          {papers.map((one) => (
            <button
              key={one.name}
              aria-expanded={open === one.name}
              onClick={() => onOpen(open === one.name ? null : one.name)}
            >
              {one.title}
            </button>
          ))}
        </div>
        {paper && paper.name !== STEPS && (
          <Paper key={paper.name} title={paper.title}>
            {paper.name === REVIEW ? (
              <Review
                key={mended}
                pack={pack}
                owner={owner}
                news={changes + askedFor}
                onChanged={onChanged}
                onSteps={onSteps}
                onTeach={() => onOpen(TAUGHT)}
              />
            ) : paper.name === FILES ? (
              files
            ) : paper.name === NOTES ? (
              <Memory key={mended} onChanged={onChanged} />
            ) : paper.name === TAUGHT ? (
              <Taught key={mended} pack={pack} owner={owner} asked={asks} onAsked={onAsked} onChanged={onChanged} onReview={onReview} />
            ) : paper.name === LIMITS ? (
              <Agent key={mended} owner={owner} onChanged={onChanged} />
            ) : (
              <Figures
                name={paper.name}
                pack={pack}
                owner={owner}
                looks={looks}
                changes={changes}
                asked={asks}
                onAsked={onAsked}
                onChanged={onChanged}
                onReview={onReview}
                onSteps={onSteps}
              />
            )}
          </Paper>
        )}
        {/* Hidden, not removed: an answer is kept only in the page, so it must outlive a look at
            another paper. */}
        <Paper title="Ask the model, and see every step" open={open === STEPS} wide>
          {steps}
        </Paper>
        {shown && (
          <div className="made">
            <p>Code added this up on this computer. No model wrote it.</p>
            <Info about="letter" />
            <button className="link" onClick={() => onSteps({ id: shown.run_id })}>
              See every step
            </button>
          </div>
        )}
      </section>
    </div>
  );
}

const same = (a: ScreenShown, b: ScreenShown) =>
  JSON.stringify([a.view, a.error, a.questions]) === JSON.stringify([b.view, b.error, b.questions]);

/** One that was opened. The keyboard goes to it, also after a reload or Back. */
function Paper({
  title,
  open = true,
  wide = false,
  children,
}: {
  title: string;
  open?: boolean;
  wide?: boolean; // for two things side by side
  children: ReactNode;
}) {
  const paper = useRef<HTMLElement>(null);
  useEffect(() => {
    if (!open) return;
    paper.current?.focus({ preventScroll: true });
    paper.current?.scrollIntoView({ block: "start" });
  }, [open]);
  return (
    <section ref={paper} className={`sheet paper ${wide ? "wide" : ""}`} tabIndex={-1} aria-label={title} hidden={!open}>
      {children}
    </section>
  );
}

/** One block of the letter. Sentences, a question and the way to the queue have a place in it. */
function Part({ block, shown, around }: { block: Block; shown: ScreenShown; around: Around }) {
  const [open, setOpen] = useState<number | null>(null); // which of its facts is pressed
  const pressed = useRef<HTMLElement | null>(null); // where the keyboard goes when it closes
  if (block.type === "queue_link") {
    if (around.pack.queue) {
      const { pack, owner, mended, onChanged, onReview } = around;
      const to = { pack, owner, mended, onChanged, onReview };
      return <Pencil asOf={shown.run_id} {...to} />;
    }
    if (!around.owner) return null; // only an owner can decide there
    return (
      <p>
        <button className="link" onClick={around.onReview}>
          {block.label}
        </button>
      </p>
    );
  }
  if (block.type === "asking") {
    return (
      <div className="opened">
        <OneQuestion
          block={block}
          owner={around.owner}
          onPress={() => {
            pressed.current = document.activeElement as HTMLElement | null;
            setOpen(0);
          }}
          onAnswered={around.onAnswered}
        />
        {open !== null && (
          <Behind
            fact={{ text: block.label, question: block.question, pick: null, rows: true }}
            shown={shown}
            around={around}
            onClose={() => {
              setOpen(null);
              pressed.current?.focus();
            }}
          />
        )}
      </div>
    );
  }
  if (block.type === "buildup" || block.type === "lines") {
    return <Drawn block={block} shown={shown} around={around} />;
  }
  if (block.type !== "paragraph") return null;
  const said = (
    <>
      {block.start && (
        <>
          <strong>{block.start}</strong>{" "}
        </>
      )}
      {block.said.map((piece, index) =>
        typeof piece === "string" ? (
          piece
        ) : piece.pick !== null || piece.rows ? (
          <Pressable
            key={index}
            open={open === index}
            onPress={(element) => {
              pressed.current = element;
              setOpen(open === index ? null : index);
            }}
          >
            {piece.text}
          </Pressable>
        ) : (
          <span key={index}>{piece.text}</span>
        ),
      )}
    </>
  );
  const fact = open === null ? undefined : block.said[open];
  const close = () => {
    setOpen(null);
    pressed.current?.focus();
  };
  return (
    <>
      {block.title ? <h1>{said}</h1> : <p>{said}</p>}
      {around.owner && block.ways.length > 0 && <Ways ways={block.ways} around={around} />}
      {fact !== undefined && typeof fact !== "string" && (
        <Behind key={open} fact={fact} shown={shown} around={around} onClose={close} />
      )}
    </>
  );
}

/** The buttons that settle what a paragraph says. Each asks for a change: Review decides it. */
function Ways({ ways, around }: { ways: Way[]; around: Around }) {
  const { busy, note, act } = useAction();
  return (
    <div>
      <Message note={note} />
      <div className="settles">
      {ways.map((way) => {
        const key = JSON.stringify([way.form, way.values]);
        return around.asked.has(key) ? (
          <button key={key} className="small" onClick={around.onReview}>
            Waiting in Review
          </button>
        ) : (
          <button
            key={key}
            className="small"
            disabled={busy}
            onClick={() =>
              void act(async () => {
                const { proposal } = await post<{ proposal: string }>(`/api/forms/${way.form}`, { values: way.values });
                around.onAsked(key, proposal);
                return "Nothing has changed yet. Approve it in Review.";
              })
            }
          >
            {way.label}
          </button>
        );
      })}
      </div>
    </div>
  );
}

/** A chart in the letter. What is behind it opens under it, as under a sentence. */
function Drawn({
  block,
  shown,
  around,
}: {
  block: Extract<Block, { type: "buildup" | "lines" }>;
  shown: ScreenShown;
  around: Around;
}) {
  const [question, setQuestion] = useState<string | null>(null);
  const pressed = useRef<HTMLElement | null>(null);
  const press = (id: string) => {
    pressed.current = document.activeElement as HTMLElement | null;
    setQuestion(id);
  };
  return (
    <div className="chart">
      {block.type === "buildup" ? <Growing block={block} onPress={press} /> : <Small block={block} onPress={press} />}
      {question !== null && (
        <Behind
          key={question}
          fact={{ text: block.label, question, pick: null, rows: true }}
          shown={shown}
          around={around}
          onClose={() => {
            setQuestion(null);
            pressed.current?.focus();
          }}
        />
      )}
    </div>
  );
}

/** A button made of words in a sentence. A real one is a box, which can't break across two lines. */
function Pressable({
  open,
  onPress,
  children,
}: {
  open: boolean;
  onPress: (element: HTMLElement) => void;
  children: string;
}) {
  return (
    <span
      className="fact"
      role="button"
      tabIndex={0}
      aria-expanded={open}
      onClick={(event) => onPress(event.currentTarget)}
      onKeyDown={(event) => {
        if (event.key !== "Enter" && event.key !== " ") return;
        event.preventDefault(); // Space would scroll the page
        onPress(event.currentTarget);
      }}
    >
      {children}
    </span>
  );
}

/** What is behind a number: its parts, then theirs, and at the end the rows. */
function Behind({
  fact,
  shown,
  around,
  onClose,
}: {
  fact: Fact;
  shown: ScreenShown;
  around: Around;
  onClose: () => void;
}) {
  const [trail, setTrail] = useState<{ pick: string; shown: ScreenShown }[]>([]); // the last is seen
  const [rows, setRows] = useState<string | null>(fact.pick === null ? fact.question : null);
  const heading = useRef<HTMLHeadingElement>(null);
  const newest = useRef(0);
  const { busy, note, act } = useAction();
  const here = trail[trail.length - 1];
  const look = (pick: string) =>
    act(async () => {
      const mine = ++newest.current;
      const found = await get<ScreenShown>(address(around.name, pick));
      if (mine === newest.current) setTrail((before) => [...before, { pick, shown: found }]);
    });
  useEffect(() => {
    if (fact.pick !== null) void look(fact.pick);
    // Once: another fact makes another one of these.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    if (rows === null) heading.current?.focus();
  }, [trail.length, rows]);

  const source = here?.shown ?? shown; // whose question the rows are for
  const question = source.questions.find((one) => one.id === rows);
  const view = here?.shown.view ?? null;
  const back = trail[trail.length - 2];
  return (
    <section
      className="opened"
      aria-label="Behind this number"
      onKeyDown={(event) => {
        if (event.key === "Escape") onClose();
      }}
    >
      <Message note={note} />
      <p role="status" className="quiet">
        {busy ? "Adding it up…" : ""}
      </p>
      {question ? (
        <Rows
          key={`${here?.pick} ${question.id}`}
          address={address(around.name, here?.pick ?? null, question.id)}
          question={question}
          owner={around.owner}
          asked={around.asked}
          onAsked={around.onAsked}
          onClose={() => (here ? setRows(null) : onClose())}
          onReview={around.onReview}
          onSteps={() => around.onSteps({ id: source.run_id })}
        />
      ) : (
        here && (
          <>
            <h2 ref={heading} tabIndex={-1}>
              {view?.headline ?? "No figures"}
            </h2>
            {here.shown.error && <NoFigures error={here.shown.error} />}
            {view?.summary && <p>{view.summary}</p>}
            {view?.blocks.map((block, index) =>
              block.type === "listing" ? (
                <Parts
                  key={index}
                  label={block.label === view.headline ? null : block.label}
                  rows={block.rows}
                  note={block.note}
                  disabled={busy}
                  onPick={(pick) => void look(pick)}
                  onRows={setRows}
                />
              ) : block.type === "lines" ? (
                <Small key={index} block={block} onPress={setRows} />
              ) : null,
            )}
          </>
        )
      )}
      <div className="ways">
        {!question && back && (
          <button className="link" onClick={() => setTrail((before) => before.slice(0, -1))}>
            Back to {back.shown.view?.headline ?? "the last one"}
          </button>
        )}
        {!question && (
          <button className="link" onClick={onClose}>
            Close
          </button>
        )}
      </div>
    </section>
  );
}

function Parts({
  label,
  rows,
  note,
  disabled,
  onPick,
  onRows,
}: {
  label: string | null;
  rows: ListedRow[];
  note: string;
  disabled: boolean;
  onPick: (pick: string) => void;
  onRows: (question: string) => void;
}) {
  const most = Math.max(0, ...rows.map((row) => row.high ?? row.size));
  return (
    <>
      {label && <h3>{label}</h3>}
      <ul>
        {rows.map((row) => {
          const { pick, question } = row;
          const inside = (
            <>
              <span className="what">
                {row.label}
                {row.details.map((detail) => (
                  <small key={detail}>{detail}</small>
                ))}
              </span>
              <span className="bar" aria-hidden="true">
                <span style={{ width: `${share(row.size, most)}%` }} />
                {row.high !== null && (
                  <span className="maybe" style={{ width: `${share(row.high, most) - share(row.size, most)}%` }} />
                )}
              </span>
              <strong>{row.value}</strong>
            </>
          );
          return (
            <li key={row.label}>
              {pick === null && question === null ? (
                <div className="part">{inside}</div>
              ) : (
                <button
                  className="part"
                  disabled={disabled}
                  onClick={() => (pick !== null ? onPick(pick) : question !== null && onRows(question))}
                >
                  {inside}
                </button>
              )}
            </li>
          );
        })}
      </ul>
      <p className="quiet">{note}</p>
    </>
  );
}
