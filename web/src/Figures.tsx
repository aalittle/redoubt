import { useCallback, useEffect, useRef, useState } from "react";
import {
  get,
  post,
  postQuietly,
  type Block,
  type Outcome,
  type Pack,
  type Queue,
  type ScreenQuestion,
  type ScreenRows,
  type ScreenShown,
  type Since,
} from "./api";
import { GroupRow, reject, save } from "./GroupRow";
import { leading, version } from "./groups";
import { asText, Heading, Info, Message, useAction, when } from "./shared";
import { amount, before, place, said, type Moved, type Sliders } from "./sliders";
import type { Target } from "./Talk";

export const OLD = 60_000; // ms. Coming back to the window sooner than this shows what is already here.

/** Where a screen is, or the closer look at one of its options, or the rows behind a question. */
export const address = (screen: string, pick: string | null = null, question: string | null = null) =>
  `/api/screens/${encodeURIComponent(screen)}` +
  (question === null ? "" : `/${encodeURIComponent(question)}`) +
  (pick === null ? "" : `?pick=${encodeURIComponent(pick)}`);

/** What everything that draws a screen's figures needs to know. */
type Around = {
  name: string; // the screen
  pack: Pack;
  owner: boolean;
  asked: ReadonlySet<string>; // changes that now wait in Review
  onAsked: (key: string) => void;
  onChanged: () => void;
  onAnswered: () => void; // something the page asked, so what is drawn next is all different
  onReview: () => void;
  onSteps: (open: Target) => void;
};

/** A pack's screen. The page knows how to draw a figure, and not what any of them is about. */
export function Figures({
  name,
  first,
  pack,
  owner,
  looks,
  changes,
  onChanged,
  onReview,
  onSteps,
}: {
  name: string;
  first: boolean; // the screen the page opens with, which says what changed since the last visit
  pack: Pack;
  owner: boolean;
  looks: number;
  changes: number;
  onChanged: () => void;
  onReview: () => void;
  onSteps: (open: Target) => void;
}) {
  const [shown, setShown] = useState<ScreenShown | null>(null);
  const [asked, setAsked] = useState<ReadonlySet<string>>(new Set()); // changes that now wait in Review
  const onAsked = (key: string) => setAsked((before) => new Set(before).add(key));
  const [news, setNews] = useState<Since | "lost" | null>(null);
  const loaded = useRef({ at: 0, changes: -1 });
  const newest = useRef(0);
  const { busy, note, act } = useAction();

  const load = useCallback(
    () =>
      act(async () => {
        const mine = ++newest.current;
        const reply = await get<ScreenShown>(address(name));
        if (mine === newest.current) setShown(reply);
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [name],
  );
  const visit = useCallback(async () => {
    try {
      setNews(await postQuietly<Since>("/api/visit"));
    } catch {
      setNews("lost");
    }
  }, []);
  useEffect(() => {
    const { at, changes: then } = loaded.current;
    if (then === changes && Date.now() - at < OLD) return;
    loaded.current = { at: Date.now(), changes };
    void load();
    if (first) void visit();
  }, [load, visit, first, looks, changes]);

  // The button that was pressed is gone by then, so the keyboard goes to what took its place.
  const top = useRef<HTMLDivElement>(null);
  const answered = useRef(false);
  useEffect(() => {
    if (!answered.current) return;
    answered.current = false;
    top.current?.focus();
  }, [shown]);
  const onAnswered = () => {
    answered.current = true;
    onChanged();
  };

  const view = shown?.view ?? null;
  const around = { name, pack, owner, asked, onAsked, onChanged, onAnswered, onReview, onSteps };
  return (
    <div className="figures">
      <Message note={note} />
      {!shown && busy && <p className="quiet">Adding it up…</p>}
      {shown?.error && <NoFigures error={shown.error} />}
      {shown && view && (
        <>
          <div ref={top} tabIndex={-1}>
            <Heading about="figures">{view.headline}</Heading>
          </div>
          <p className="lead">{view.summary}</p>
          {news && <Changed news={news} />}
          <Blocks shown={shown} view={view} pick={null} around={around} />
        </>
      )}
    </div>
  );
}

export const NoFigures = ({ error }: { error: string }) => (
  <div className="stopped failed">
    <strong>No figures</strong>
    <p>{error}</p>
  </div>
);

/** A screen's blocks, the rows behind the one that was pressed, and what is left out. `pick` is set
 * for the closer look inside a screen, whose headings are one step down. */
export function Blocks({
  shown,
  view,
  pick,
  around,
}: {
  shown: ScreenShown;
  view: NonNullable<ScreenShown["view"]>;
  pick: string | null;
  around: Around;
}) {
  const { pack, owner, asked, onAsked, onChanged, onAnswered, onReview, onSteps } = around;
  const [open, setOpen] = useState<string | null>(null); // the question whose rows are shown
  const pressed = useRef<HTMLElement | null>(null); // where the keyboard goes when the rows close
  const Title = pick === null ? "h3" : "h5";
  const press = (question: string) => {
    pressed.current = document.activeElement as HTMLElement | null;
    setOpen(question);
  };
  const close = () => {
    setOpen(null);
    pressed.current?.focus();
  };
  const question = shown.questions.find((one) => one.id === open);
  return (
    <div
      className="blocks"
      onKeyDown={(event) => {
        if (event.key !== "Escape" || !open) return;
        event.stopPropagation(); // the rows of the screen around this one stay
        close();
      }}
    >
      <div className="tiles">
        {view.blocks.map((block, index) =>
          block.type === "figure" ? <Tile key={index} block={block} open={open} onPress={press} /> : null,
        )}
      </div>
      {question && (
        <Rows
          key={`${question.id} ${shown.run_id}`}
          address={address(around.name, pick, question.id)}
          question={question}
          owner={owner}
          onClose={close}
          asked={asked}
          onAsked={onAsked}
          onReview={onReview}
          onSteps={() => onSteps({ id: shown.run_id })}
        />
      )}
      {view.blocks.map((block, index) =>
        block.type === "series" ? (
          <Bars key={index} block={block} onPress={press} />
        ) : block.type === "listing" ? (
          <Parts key={index} block={block} onPress={press} />
        ) : block.type === "lines" ? (
          <Small key={index} block={block} onPress={press} />
        ) : block.type === "buildup" ? (
          <Growing key={index} block={block} onPress={press} />
        ) : block.type === "sliders" ? (
          <WhatIf key={index} block={block} onPress={press} />
        ) : block.type === "notices" ? (
          <Looks
            key={index}
            block={block}
            owner={owner}
            asked={asked}
            onAsked={onAsked}
            onPress={press}
            onReview={onReview}
          />
        ) : block.type === "asking" ? (
          <OneQuestion
            key={block.question}
            block={block}
            owner={owner}
            onPress={press}
            onAnswered={onAnswered}
          />
        ) : block.type === "differences" ? (
          <Apart key={index} block={block} title={Title} onPress={press} />
        ) : block.type === "choice" ? (
          <Closer key={index} block={block} asOf={shown.run_id} around={around} />
        ) : block.type === "queue_link" && pack.queue ? (
          <Decisions
            key={index}
            block={block}
            pack={pack}
            owner={owner}
            asOf={shown.run_id}
            onChanged={onChanged}
            onReview={onReview}
          />
        ) : null,
      )}
      <section>
        <Title>What this leaves out</Title>
        <ul>
          {view.limits.map((limit, index) => (
            <li key={index}>{limit}</li>
          ))}
        </ul>
      </section>
    </div>
  );
}

/** What changed since this member last looked. On their first visit there is nothing to say. */
function Changed({ news }: { news: Since | "lost" }) {
  if (news === "lost") return <p className="quiet">What changed since you last looked can't be read right now.</p>;
  if (news.since === null) return null;
  if (news.items.length === 0) {
    return <p className="quiet">Nothing has changed since you last looked, on {when(news.since)}.</p>;
  }
  return (
    <section>
      <Heading about="since">Since you last looked</Heading>
      <p className="quiet">That was on {when(news.since)}.</p>
      <ul className="lines">
        {news.items.map((item) => (
          <li key={item.label}>
            <div>
              <strong>{item.label}</strong>
              <p className="quiet">{item.detail}</p>
            </div>
          </li>
        ))}
      </ul>
    </section>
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
export const share = (size: number, most: number) => (most > 0 ? Math.max(0, (size / most) * 100) : 0);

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
  const most = Math.max(0, ...block.rows.map((row) => row.high ?? row.size));
  if (block.rows.some((row) => row.details.length > 0)) {
    return (
      <section>
        <h3>{block.label}</h3>
        <Described
          items={block.rows.map((row) => ({ ...row, question: row.question ?? block.question }))}
          top={most}
          onPress={onPress}
        />
        <p className="quiet">{block.note}</p>
      </section>
    );
  }
  return (
    <section>
      <h3>{block.label}</h3>
      <ul className="bars">
        {block.rows.map((row, index) => (
          <li key={index}>
            <span>{row.label}</span>
            <span className="bar" aria-hidden="true">
              <span style={{ width: `${share(row.size, most)}%` }} />
              {row.high !== null && (
                <span className="maybe" style={{ width: `${share(row.high, most) - share(row.size, most)}%` }} />
              )}
            </span>
            <span className="amount">{row.value}</span>
            {row.question !== null && <SeeRows of={row.label} question={row.question} onPress={onPress} />}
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

/** Says which rows it opens. The end is only heard, because the label stands beside it. */
function SeeRows({ of, question, onPress }: { of: string; question: string; onPress: (id: string) => void }) {
  return (
    <button className="small" onClick={() => onPress(question)}>
      See the rows<span className="heard"> for {of}</span>
    </button>
  );
}

/** Parts with something to say about each one: too much to fit beside its bar. */
function Described({
  items,
  top,
  onPress,
}: {
  items: { label: string; size: number; value: string; question: string; details: string[] }[];
  top: number;
  onPress: (id: string) => void;
}) {
  return (
    <ul className="lines">
      {items.map((item, index) => (
        <li key={index}>
          <div className="apart">
            <div className="line-head">
              <strong>{item.label}</strong>
              <strong className="amount">{item.value}</strong>
            </div>
            <span className="bar" aria-hidden="true">
              <span style={{ width: `${share(item.size, top)}%` }} />
            </span>
            {item.details.map((detail, index) => (
              <p key={index} className="quiet">
                {detail}
              </p>
            ))}
          </div>
          <SeeRows of={item.label} question={item.question} onPress={onPress} />
        </li>
      ))}
    </ul>
  );
}

/** What made one amount differ from another, each part with what it was made of. */
function Apart({
  block,
  title: Title,
  onPress,
}: {
  block: Of<"differences">;
  title: "h3" | "h5";
  onPress: (id: string) => void;
}) {
  return (
    <section>
      <Title>{block.label}</Title>
      <Described items={block.items} top={block.top} onPress={onPress} />
      <p className="quiet">{block.note}</p>
      <button className="go" onClick={() => onPress(block.question)}>
        See how it was worked out<span className="heard">: {block.label}</span>
      </button>
    </section>
  );
}

/** A list to pick one thing from, and the closer look at it. The server is asked only when the
 * button is pressed: moving through a list with the keyboard must not start anything. */
function Closer({ block, asOf, around }: { block: Of<"choice">; asOf: string; around: Around }) {
  const [chosen, setChosen] = useState<string | null>(null);
  const [look, setLook] = useState<{ pick: string; shown: ScreenShown } | null>(null);
  const [arrived, setArrived] = useState(0); // looks that were asked for, and not only refreshed
  const result = useRef<HTMLDivElement>(null);
  const newest = useRef(0);
  const drawn = useRef(asOf);
  const { busy, note, act } = useAction();
  // A new month, or other data, may have taken the chosen one off the list.
  const known = block.options.find((option) => option.pick === chosen) ?? block.options[0];

  const load = (pick: string, asked: boolean) =>
    act(async () => {
      const mine = ++newest.current;
      try {
        const shown = await get<ScreenShown>(address(around.name, pick));
        if (mine !== newest.current) return;
        setLook({ pick, shown });
        if (asked) setArrived((n) => n + 1);
      } catch (error) {
        if (mine !== newest.current) return; // a later one is on its way
        setLook(null); // the old figures may no longer hold
        throw error;
      }
    });
  useEffect(() => {
    if (drawn.current === asOf) return;
    drawn.current = asOf; // the figures around this one were asked again, so ask these again too
    if (look) void load(look.pick, false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [asOf]);
  useEffect(() => {
    if (arrived > 0) result.current?.focus();
  }, [arrived]);

  if (!known) return null;
  const view = look?.shown.view ?? null;
  return (
    <section>
      <div className="heading">
        <h3>{block.label}</h3>
        <Info about="choice" />
      </div>
      <p className="quiet">{block.note}</p>
      <form
        className="row"
        onSubmit={(event) => {
          event.preventDefault();
          void load(known.pick, true);
        }}
      >
        <label className="inline">
          <span>{block.prompt}</span>
          <select value={known.pick} onChange={(event) => setChosen(event.target.value)}>
            {block.options.map((option) => (
              <option key={option.pick} value={option.pick}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
        <button className="small">{block.action}</button>
      </form>
      <Message note={note} />
      <p role="status" className="quiet">
        {busy ? "Adding it up…" : ""}
      </p>
      {look && (
        <div className="look">
          <div ref={result} tabIndex={-1}>
            {view ? <h4>{view.headline}</h4> : <NoFigures error={look.shown.error ?? "There is no answer."} />}
          </div>
          {view && (
            <>
              <p className="lead">{view.summary}</p>
              <Blocks key={look.pick} shown={look.shown} view={view} pick={look.pick} around={around} />
            </>
          )}
        </div>
      )}
    </section>
  );
}

/** A chart's own numbers, for a person who can't see it or wants them exactly. */
function Numbers({ of, heads, rows }: { of: string; heads?: string[]; rows: string[][] }) {
  return (
    <details className="numbers">
      <summary aria-label={`The numbers: ${of}`}>The numbers</summary>
      <table>
        {heads && (
          <thead>
            <tr>
              {heads.map((head) => (
                <th key={head} scope="col">
                  {head}
                </th>
              ))}
            </tr>
          </thead>
        )}
        <tbody>
          {rows.map(([first, ...others]) => (
            <tr key={first}>
              <th scope="row">{first}</th>
              {others.map((value, at) => (
                <td key={at}>{value}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </details>
  );
}

const WIDE = 300; // of a line's own drawing, which is then stretched to fit
const HIGH = 56;

/** A small line for each thing. Each has its own scale, from zero, so only its shape is compared. */
export function Small({ block, onPress }: { block: Of<"lines">; onPress: (id: string) => void }) {
  return (
    <section>
      <h3>{block.label}</h3>
      <p className="quiet">{block.note}</p>
      <ul className="small-lines">
        {block.lines.map((line) => {
          const first = line.points[0];
          const last = line.points[line.points.length - 1];
          const most = Math.max(0, ...line.points.map((point) => point.size));
          const least = Math.min(0, ...line.points.map((point) => point.size));
          const x = (at: number) => (line.points.length > 1 ? (at / (line.points.length - 1)) * WIDE : WIDE / 2);
          const y = (size: number) => (most > least ? HIGH - 3 - ((size - least) / (most - least)) * (HIGH - 6) : HIGH / 2);
          const at = line.points.map((point, index) => `${x(index)},${y(point.size)}`);
          const whole = line.points.filter((point) => !point.unfinished).length;
          return (
            <li key={line.question}>
              <div className="line-head">
                <strong>{line.label}</strong>
                <button className="small" onClick={() => onPress(line.question)}>
                  See the rows
                </button>
              </div>
              <svg
                viewBox={`0 0 ${WIDE} ${HIGH}`}
                preserveAspectRatio="none"
                role="img"
                aria-label={line.points
                  .map((point) => `${point.label}: ${point.value}${point.unfinished ? " so far" : ""}`)
                  .join(", ")}
              >
                <line className="zero" x1="0" x2={WIDE} y1={y(0)} y2={y(0)} />
                <polyline points={at.slice(0, whole).join(" ")} />
                {whole > 0 && whole < at.length && (
                  <polyline className="so-far" points={at.slice(whole - 1).join(" ")} />
                )}
              </svg>
              <div className="ends">
                <span>
                  {first?.label}: {first?.value}
                </span>
                <span>
                  {last?.label}: {last?.value}
                  {last?.unfinished && " so far"}
                </span>
              </div>
              {line.note && <p className="note">{line.note}</p>}
              <Numbers
                of={line.label}
                rows={line.points.map((point) => [point.label, point.value + (point.unfinished ? " so far" : "")])}
              />
            </li>
          );
        })}
      </ul>
    </section>
  );
}

const TALL = 1000; // of the drawing, which is then stretched to fit

/** One total step by step, beside how earlier ones grew. The slider only looks back: it changes the
 * sentence and the marker, and asks nothing. */
export function Growing({ block, onPress }: { block: Of<"buildup">; onPress: (id: string) => void }) {
  const last = block.so_far.length - 1;
  const [back, setBack] = useState(0); // steps before the last one, so new figures don't move it
  const at = Math.max(0, last - back);
  const steps = block.usual.length;
  const top = block.marks[block.marks.length - 1]?.size ?? 1;
  const all = [...block.so_far, ...block.usual, ...block.ends].map((point) => point.size);
  const least = Math.min(0, ...all, ...block.spread.map((span) => span.low));
  const x = (step: number) => (steps > 1 ? (step / (steps - 1)) * TALL : TALL);
  const y = (size: number) => TALL - ((size - least) / (top - least)) * TALL;
  const path = (sizes: number[]) => sizes.map((size, step) => `${x(step)},${y(size)}`).join(" ");
  const percent = (of: number) => `${of / 10}%`;
  const band = [
    ...block.spread.map((span, step) => `${x(step)},${y(span.high)}`),
    ...block.spread.map((span, step) => `${x(step)},${y(span.low)}`).reverse(),
  ].join(" ");
  const now = block.so_far[at];
  const then = block.usual[at];
  const newest = block.so_far[last];
  if (!now || !then || !newest) return null;
  const said = `${now.label}: ${now.value}. By then, ${block.names.usual} had ${then.value}.`;
  return (
    <section className="growing">
      <Heading about="buildup">{block.label}</Heading>
      <ul className="key">
        <li className="so-far">{block.names.so_far}</li>
        {block.ends.length > 0 && <li className="end">{block.names.ends}</li>}
        <li className="usual">{block.names.usual}</li>
        <li className="spread">{block.names.spread}</li>
      </ul>
      <div className="room">
        <div
          className="drawing"
          role="img"
          aria-label={[
            `${newest.label}: ${newest.value}`,
            ...block.ends.map((end) => `${block.names.ends}, ${end.label}: ${end.value}`),
          ].join(". ")}
        >
          {block.marks.map((mark) => (
            <span key={mark.label} className="mark" style={{ top: percent(y(mark.size)) }}>
              {mark.value}
            </span>
          ))}
          <svg viewBox={`0 0 ${TALL} ${TALL}`} preserveAspectRatio="none" aria-hidden="true">
            <polygon points={band} />
            <polyline className="usual" points={path(block.usual.map((point) => point.size))} />
            {block.ends.map((end) => (
              <polyline
                key={end.label}
                className="end"
                points={`${x(last)},${y(newest.size)} ${TALL},${y(end.size)}`}
              />
            ))}
            <polyline className="so-far" points={path(block.so_far.map((point) => point.size))} />
          </svg>
          <span className="at" style={{ left: percent(x(at)), top: percent(y(now.size)) }} />
          {block.ends.map((end, index) => (
            <span key={end.label} className={index === 0 ? "ending low" : "ending"} style={{ top: percent(y(end.size)) }}>
              {end.value}
            </span>
          ))}
        </div>
        <div className="ends">
          <span>{block.usual[0]?.label}</span>
          <span>{block.usual[steps - 1]?.label}</span>
        </div>
        {last > 0 && (
          <input
            type="range"
            aria-label="Look back"
            aria-valuetext={said}
            min={0}
            max={last}
            value={at}
            onChange={(event) => setBack(last - Number(event.target.value))}
          />
        )}
      </div>
      <p>{said}</p>
      {block.note && <p className="quiet">{block.note}</p>}
      <Numbers
        of={block.label}
        heads={["Day", block.names.so_far, block.names.usual]}
        rows={[
          ...block.usual.map((usual, step) => [usual.label, block.so_far[step]?.value ?? "none yet", usual.value]),
          ...block.ends.map((end) => [`${block.names.ends}, ${end.label}`, end.value, ""]),
        ]}
      />
      <button className="go" onClick={() => onPress(block.question)}>
        See the rows
      </button>
    </section>
  );
}

/** Amounts to move, and what that comes to. It is worked out here, and nothing is sent or kept. */
function WhatIf({ block, onPress }: { block: Sliders; onPress: (id: string) => void }) {
  const [moved, setMoved] = useState<Moved>({});
  return (
    <section className="what-if">
      <Heading about="sliders">{block.label}</Heading>
      <p aria-live="polite">
        <strong>{said(block, moved)}</strong>
      </p>
      {before(block, moved).map((line) => (
        <p key={line}>{line}</p>
      ))}
      <ul className="small-lines">
        {block.sliders.map((slider) => {
          const now = slider.label in moved ? amount(block, place(slider, moved)) : slider.start.value;
          return (
            <li key={slider.label}>
              <div className="line-head">
                <strong>{slider.label}</strong>
                <button className="small" onClick={() => onPress(slider.question)}>
                  See the rows
                </button>
              </div>
              <input
                type="range"
                aria-label={slider.label}
                aria-valuetext={`${now} ${block.names.each}`}
                min={0}
                max={slider.top}
                step={slider.step}
                value={place(slider, moved)}
                onChange={(event) => setMoved({ ...moved, [slider.label]: Number(event.target.value) })}
              />
              <div className="ends">
                <span>
                  {now} {block.names.each}
                </span>
                <span>
                  {slider.start.value} {slider.start.label}
                </span>
              </div>
            </li>
          );
        })}
      </ul>
      {Object.keys(moved).length > 0 && (
        <button className="go" onClick={() => setMoved({})}>
          Put them back
        </button>
      )}
      <p className="quiet">{block.note}</p>
    </section>
  );
}

/** What the pack found worth a second look. Settling one asks for a change: Review decides it. */
function Looks({
  block,
  owner,
  asked,
  onAsked,
  onPress,
  onReview,
}: {
  block: Of<"notices">;
  owner: boolean;
  asked: ReadonlySet<string>;
  onAsked: (key: string) => void;
  onPress: (id: string) => void;
  onReview: () => void;
}) {
  const { busy, note, act } = useAction();
  return (
    <section>
      <Heading about="notices">{block.label}</Heading>
      <Message note={note} />
      <ul className="lines">
        {block.items.map((item) => {
          const key = JSON.stringify([item.form, item.values]);
          return (
            <li key={key}>
              <div>
                <strong>{item.label}</strong>
                <p className="quiet">{item.detail}</p>
              </div>
              <div className="both">
                <button className="small" onClick={() => onPress(item.question)}>
                  See the rows
                </button>
                {asked.has(key) ? (
                  <button className="small" onClick={onReview}>
                    Waiting in Review
                  </button>
                ) : owner && (
                  <button
                    className="small"
                    disabled={busy}
                    onClick={() =>
                      void act(async () => {
                        await post(`/api/forms/${item.form}`, { values: item.values });
                        onAsked(key);
                        return "Nothing has changed yet. Approve it in Review.";
                      })
                    }
                  >
                    {item.action}
                  </button>
                )}
              </div>
            </li>
          );
        })}
      </ul>
      <p className="quiet">{block.note}</p>
      {!owner && <p className="quiet">Only an owner can settle these.</p>}
    </section>
  );
}

/** Something only the person knows. The answers say all that they do, so pressing one approves it. */
export function OneQuestion({
  block,
  owner,
  onPress,
  onAnswered,
}: {
  block: Of<"asking">;
  owner: boolean;
  onPress: (id: string) => void;
  onAnswered: () => void;
}) {
  const { busy, note, act } = useAction();
  const answer = (values: Record<string, string>) =>
    void act(async () => {
      const { proposal } = await post<{ proposal: string }>(`/api/forms/${block.form}`, { values });
      await post<Outcome>(`/api/proposals/${proposal}/approve`); // a refusal throws, with its reason
      onAnswered();
    });
  return (
    <section>
      <Heading about="asking">{block.label}</Heading>
      <Message note={note} />
      {block.detail.map((line) => (
        <p key={line}>{line}</p>
      ))}
      <div className="row">
        {owner && block.answers.map((one) => (
          <button key={one.label} disabled={busy} onClick={() => answer(one.values)}>
            {one.label}
          </button>
        ))}
        <button className="small" onClick={() => onPress(block.question)}>
          See the rows
        </button>
      </div>
      <p className="quiet">{block.note}</p>
      {!owner && <p className="quiet">Only an owner can answer.</p>}
    </section>
  );
}

const EMPTY: Queue = { items: [], choices: [], sections: [], first: [] };

/** The few decisions most worth making, here beside the figures they change. */
function Decisions({
  block,
  pack,
  owner,
  asOf,
  onChanged,
  onReview,
}: {
  block: Of<"queue_link">;
  pack: Pack;
  owner: boolean;
  asOf: string; // the run the figures came from: new figures, so look at the queue again
  onChanged: () => void;
  onReview: () => void;
}) {
  const [queue, setQueue] = useState(EMPTY);
  const [lost, setLost] = useState(false); // the queue could not be read
  const [off, setOff] = useState<ReadonlySet<string>>(new Set());
  const { busy, note, act } = useAction();
  const load = useCallback(async () => {
    try {
      setQueue(await get<Queue>("/api/queue"));
      setLost(false);
    } catch {
      setQueue(EMPTY);
      setLost(true);
    }
  }, []);
  useEffect(() => {
    void load();
  }, [load, asOf]);
  const change = (work: () => Promise<string>) =>
    act(async () => {
      try {
        return await work();
      } finally {
        await load();
        onChanged(); // and the figures are asked again
      }
    });
  const groups = leading(queue, block.show);
  if (groups.length === 0 && !lost && !note) return null;
  return (
    <section className="decisions">
      <Heading about="queue">Worth settling first</Heading>
      <Message note={note} />
      {lost && <p className="note bad">What is waiting can't be read right now.</p>}
      {groups.length > 0 && <p>{block.note}</p>}
      {groups.length > 0 && !owner && <p className="quiet">You are a viewer. Only an owner can decide these.</p>}
      {groups.length > 0 && queue.choices.length === 0 && (
        <p className="quiet">There is nothing to choose from yet. Add some in Review.</p>
      )}
      <ul className="groups">
        {groups.map(({ group, note }) => (
          <GroupRow
            key={version(group)}
            group={group}
            note={note}
            same={pack.wording.group}
            off={off}
            setOff={setOff}
            options={queue.choices}
            sections={queue.sections}
            owner={owner}
            disabled={busy}
            onSave={(items, choice, also) => change(() => save(items, choice, pack.wording.item, also))}
            onReject={(ids) => change(() => reject(ids))}
          />
        ))}
      </ul>
      <button className="go" onClick={onReview}>
        {block.label}
      </button>
    </section>
  );
}

const WHOLE = 16; // characters: a date, an amount or a short name stays on one line

/** What a number was made from: the rows, how it was asked, and the query. */
export function Rows({
  address,
  question,
  owner,
  asked,
  onAsked,
  onClose,
  onReview,
  onSteps,
}: {
  address: string;
  question: ScreenQuestion;
  owner: boolean;
  asked: ReadonlySet<string>;
  onAsked: (key: string) => void;
  onClose: () => void;
  onReview: () => void;
  onSteps: () => void;
}) {
  const [found, setFound] = useState<ScreenRows | null>(null);
  const heading = useRef<HTMLDivElement>(null);
  const { busy, note, act } = useAction();
  useEffect(() => {
    heading.current?.focus();
    void act(async () => {
      setFound(await get<ScreenRows>(address));
    });
    // Once: a new question, or new figures, makes a new one of these.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  // What a row's button sends is not for reading, so its column is not shown.
  const action = found?.action ?? null;
  const offered = action !== null && owner;
  const sent = action && found?.table ? found.table.columns.indexOf(action.column) : -1;
  const read = (cells: unknown[]) => cells.filter((_, at) => at !== sent);
  const wanted = (row: unknown[]) => ({ ...action?.values, [action?.column ?? ""]: asText(row[sent]) });
  const keyOf = (row: unknown[]) => JSON.stringify([action?.form, wanted(row)]);
  const ask = (row: unknown[]) =>
    void act(async () => {
      await post(`/api/forms/${action?.form}`, { values: wanted(row) });
      onAsked(keyOf(row));
      return "Nothing has changed yet. Approve it in Review.";
    });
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
                {read(found.table.columns).map((column) => (
                  <th key={asText(column)}>{asText(column)}</th>
                ))}
                {offered && sent >= 0 && <th>change</th>}
              </tr>
            </thead>
            <tbody>
              {found.table.rows.map((row, index) => (
                <tr key={index}>
                  {read(row).map((cell, at) => (
                    <td key={at} className={asText(cell).length > WHOLE ? "long" : ""}>
                      {asText(cell)}
                    </td>
                  ))}
                  {offered && sent >= 0 && (
                    <td>
                      {asked.has(keyOf(row)) ? (
                        <button className="small" onClick={onReview}>
                          Waiting in Review
                        </button>
                      ) : (
                        <button className="small" disabled={busy} onClick={() => ask(row)}>
                          {action.label}
                        </button>
                      )}
                    </td>
                  )}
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
