import { useCallback, useEffect, useRef, useState } from "react";
import { get, post, type Block, type Heard, type Pack, type ScreenShown } from "./api";
import { address, Blocks, NoFigures } from "./Figures";
import { Heading, Message, useAction } from "./shared";
import type { Target } from "./Talk";

type Words = Extract<Block, { type: "sentence" }>;
type Word = Words["words"][number];

/** A question whose words are lists, and its answer. The page knows how to change a word and send
 * the sentence back, and not what any of it asks. */
export function Sentence({
  name,
  pack,
  owner,
  changes,
  asked,
  onAsk,
  waiting,
  onWaiting,
  onChanged,
  onReview,
  onSteps,
}: {
  name: string; // the screen that has it
  pack: Pack;
  owner: boolean;
  changes: number;
  asked: string | null; // the sentence that is answered, or null before the first
  onAsk: (sentence: string | null) => void;
  waiting: ReadonlySet<string>; // changes asked for, that now wait in Review
  onWaiting: (key: string, proposal: string) => void;
  onChanged: () => void;
  onReview: () => void;
  onSteps: (open: Target) => void;
}) {
  const [shown, setShown] = useState<ScreenShown | null>(null);
  // The words as they are picked. A list can be changed again before the last answer is here.
  const [chosen, setChosen] = useState<string[] | null>(null);
  const [text, setText] = useState("");
  const [heard, setHeard] = useState<Heard | null>(null);
  const newest = useRef(0);
  const { busy, note, act } = useAction();
  const typing = useAction();

  const load = useCallback(
    (pick: string | null) =>
      act(async () => {
        const mine = ++newest.current;
        try {
          const reply = await get<ScreenShown>(address(name, pick));
          if (mine !== newest.current) return;
          setShown(reply);
          setChosen(null);
        } catch (error) {
          // An old address can name a word that is no longer in its list. The rest still works.
          const plain = pick === null ? null : await get<ScreenShown>(address(name)).catch(() => null);
          if (mine !== newest.current) return;
          setShown(plain);
          setChosen(null);
          throw plain ? new Error("That question can’t be asked any more. Start again from this one.") : error;
        }
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [name],
  );
  useEffect(() => {
    void load(asked);
  }, [load, asked, changes]);

  const view = shown?.view ?? null;
  const sentence = view?.blocks.find((block): block is Words => block.type === "sentence");
  const picks = chosen ?? sentence?.words.map((word) => word.chosen) ?? [];
  const change = (at: number, pick: string) => {
    const next = picks.map((old, index) => (index === at ? pick : old));
    setChosen(next);
    setHeard(null); // it was about the words before
    onAsk(next.join("."));
  };
  const type = () =>
    typing.act(async () => {
      const reply = await post<Heard>(`${address(name)}/typed`, { text });
      if (reply.error) throw new Error(reply.error);
      setHeard(reply);
      if (reply.pick !== null) onAsk(reply.pick);
    });

  // What was typed has no answer here, so the answer to something else must not stand under it.
  const refused = heard !== null && heard.pick === null;
  const answered = asked !== null && !refused && view !== null && view.headline !== "";
  const around = {
    name,
    pack,
    owner,
    asked: waiting,
    onAsked: onWaiting,
    onChanged,
    onAnswered: onChanged,
    onReview,
    onSteps,
  };
  return (
    <section className="sheet asks" aria-label="Ask by changing words">
      <Heading about="sentence">Ask</Heading>
      <Message note={note} />
      {sentence && (
        <p className="sentence">
          {sentence.words.map((word, at) =>
            word.options.length > 0 ? (
              <span key={word.name}>
                {word.before && (word.before.startsWith(",") ? word.before : ` ${word.before}`)}{" "}
                <Choices word={word} chosen={picks[at] ?? word.chosen} onChoose={(pick) => change(at, pick)} />
              </span>
            ) : null,
          )}
          {sentence.end}
        </p>
      )}
      {sentence && asked === null && (
        <button className="main" disabled={busy} onClick={() => onAsk(picks.join("."))}>
          Ask this
        </button>
      )}
      <form
        className="row typed"
        onSubmit={(event) => {
          event.preventDefault();
          void type();
        }}
      >
        <label>
          <span>Or type it, and it fills in the sentence</span>
          <input
            value={text}
            required
            maxLength={500}
            autoComplete="off"
            placeholder={pack.wording.example}
            onChange={(event) => setText(event.target.value)}
          />
        </label>
        <button className="small" disabled={typing.busy}>
          Fill it in
        </button>
      </form>
      <Message note={typing.note} />
      {heard && (heard.declined || heard.note) && (
        <div className={heard.declined ? "stopped" : "quiet"}>
          {heard.declined && <strong>Not answered</strong>}
          <p>{heard.note}</p>
        </div>
      )}
      <p role="status" className="heard">
        {busy ? "Adding it up" : refused ? `Not answered. ${heard.note}` : answered ? `${view.headline}. ${view.summary}` : ""}
      </p>
      {shown?.error && !refused && <NoFigures error={shown.error} />}
      {answered && shown && (
        <div className="figures" aria-busy={busy}>
          <h3 className="answer-line">{view.headline}</h3>
          {view.summary && <p className="lead">{view.summary}</p>}
          <Blocks key={asked} shown={shown} view={view} pick={asked} around={around} />
          <button className="link" onClick={() => onSteps({ id: shown.run_id })}>
            See every step of this answer
          </button>
        </div>
      )}
    </section>
  );
}

/** One word: a list, set in the sentence. Its options stand under headings where the pack has any. */
function Choices({ word, chosen, onChoose }: { word: Word; chosen: string; onChoose: (pick: string) => void }) {
  const groups: { under: string; options: Word["options"] }[] = [];
  for (const option of word.options) {
    const last = groups[groups.length - 1];
    if (last && last.under === option.under) last.options.push(option);
    else groups.push({ under: option.under, options: [option] });
  }
  return (
    <select aria-label={word.name} value={chosen} onChange={(event) => onChoose(event.target.value)}>
      {groups.map(({ under, options }) => {
        const listed = options.map((option) => (
          <option key={option.pick} value={option.pick}>
            {option.label}
          </option>
        ));
        return under ? (
          <optgroup key={under} label={under}>
            {listed}
          </optgroup>
        ) : (
          listed
        );
      })}
    </select>
  );
}
