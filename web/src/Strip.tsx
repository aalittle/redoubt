import { useCallback, useEffect, useRef, useState } from "react";
import { Failed, getQuietly, listeners, type News } from "./api";
import { CANT, factsFrom, judge, NAMES, type Facts, type Name, type Verdict } from "./promises";
import { Info, plural, sentence, when } from "./shared";
import type { Target } from "./Talk";

const SAID: Record<Name, { long: string; short: string }> = {
  approval: { long: "Changes wait for approval", short: "Approval" },
  cloud: { long: "No question is answered by a cloud model", short: "Cloud" },
  blocked: { long: "You can see what was blocked", short: "Blocked" },
};
const GIVE_UP = 10_000; // ms. A slow answer is "can't confirm", not the last answer.
const AGAIN = 60_000; // The terminal, another tab and midnight all change the numbers.

const ROUTES: Record<string, string> = {
  rules: "Code only, no model",
  classifier: "A small model on this computer",
  local: "The model on this computer",
  api: "A cloud model",
  none: "Ended before it needed an answer",
  unknown: "Not known",
};

/** Three promises, always in view, each with its proof one click away. `idle` says why there is
 * nobody to check for yet; then nothing is asked of the server. `onLost` is called when the server
 * says this browser is someone else, or nobody, so that the page can find out who. */
export function Strip({
  member,
  guarded,
  idle,
  looks,
  onRun,
  onReview,
  onLost,
}: {
  member: string | null;
  guarded: string | null; // what the pack calls the things only an approval changes, once known
  idle: string | null;
  looks: number;
  onRun: (open: Target) => void;
  onReview: () => void;
  onLost: () => void;
}) {
  const [facts, setFacts] = useState<Facts | null>(null);
  const [checking, setChecking] = useState(idle === null);
  const [problem, setProblem] = useState("");
  const [at, setAt] = useState<Date | null>(null); // the last complete answer
  const [open, setOpen] = useState<Name | null>(null);
  const [said, setSaid] = useState("");
  const newest = useRef(0);
  const lost = useRef(false); // set once the page was told, so that it is told once
  const heading = useRef<HTMLHeadingElement>(null);
  const pressed = useRef(false); // "Check again" was pressed
  const buttons = useRef<Partial<Record<Name, HTMLButtonElement | null>>>({});

  /** `quiet` leaves the last answer up while it asks. Only for the timer, when nothing is known to
   * have changed. After anything else, the old answer is not shown as if it still held. */
  const check = useCallback(async (quiet: boolean) => {
    const mine = ++newest.current;
    if (!quiet) setChecking(true);
    let found: Facts | null = null;
    let wrong = "";
    let gone = false;
    try {
      const reply = await getQuietly("/api/promises", AbortSignal.timeout(GIVE_UP));
      found = member === null ? null : factsFrom(reply, member);
      if (!found) wrong = "The server’s answer was not complete, or not about this profile.";
    } catch (error) {
      wrong = error instanceof Error ? error.message : String(error);
      gone = error instanceof Failed && error.status === 401;
    }
    if (mine !== newest.current) return; // a later check is on its way, and knows more
    if (found) lost.current = false;
    else if (gone || wrong.startsWith("The server’s answer")) {
      if (!lost.current) onLost();
      lost.current = true;
    }
    setFacts(found);
    setProblem(wrong);
    setChecking(false);
    if (found) setAt(new Date());
    const now = judge(found);
    setSaid(
      found
        ? NAMES.map((name) => `${SAID[name].short}: ${now[name].text}.`).join(" ")
        : "None of the three promises can be confirmed.",
    );
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [member]);

  useEffect(() => {
    if (idle !== null) return;
    void check(false);
  }, [check, idle, looks]);
  useEffect(() => {
    if (idle !== null) return;
    const heard = (news: News) => {
      if (news === "after") {
        void check(false);
        return;
      }
      newest.current += 1; // an answer from before the change says nothing about after it
      setChecking(true);
    };
    listeners.add(heard);
    // Not when there is nobody to ask for: the server records each of those as a refusal.
    const timer = setInterval(() => {
      if (!lost.current) void check(true);
    }, AGAIN);
    return () => {
      listeners.delete(heard);
      clearInterval(timer);
      newest.current += 1; // an answer that comes after this is for nobody
    };
  }, [check, idle]);
  useEffect(() => {
    if (open) heading.current?.focus();
  }, [open]);
  // A failed check takes the list away, and maybe the button the keyboard was on.
  useEffect(() => {
    if (checking || document.activeElement !== document.body) return;
    if (open && !facts) heading.current?.focus();
    else if (pressed.current) buttons.current.approval?.focus(); // "Check again" is gone: it worked
    pressed.current = false;
  }, [open, facts, checking]);

  const close = () => {
    if (open) buttons.current[open]?.focus();
    setOpen(null);
  };
  const settled = checking || idle !== null ? null : facts;
  const verdicts = judge(settled, idle !== null ? "Not checked yet" : checking ? "Checking…" : CANT);
  const long = (name: Name) =>
    name === "approval" && guarded ? `No ${guarded} changes without approval` : SAID[name].long;
  const failed = idle === null && !facts && problem !== ""; // also while it is asked again
  return (
    <section
      className={failed ? "promises failed" : "promises"}
      aria-label="What Redoubt promises"
      onKeyDown={(event) => {
        if (event.key !== "Escape" || !open) return;
        const info = event.currentTarget.querySelector<HTMLDetailsElement>("details[open]");
        if (!info) return close();
        info.open = false;
        info.querySelector("summary")?.focus();
      }}
    >
      <div className="three">
        {NAMES.map((name) => (
          <button
            key={name}
            ref={(button) => {
              buttons.current[name] = button;
            }}
            aria-expanded={open === name}
            aria-controls="proof"
            onClick={() => (open === name ? close() : setOpen(name))}
          >
            <Sign verdict={verdicts[name]} checking={checking} />
            <span>
              <span className="long">{long(name)}</span>
              <span className="brief">{SAID[name].short}</span>
              <strong className="long">{verdicts[name].text}</strong>
              <strong className="brief">{verdicts[name].short}</strong>
            </span>
          </button>
        ))}
      </div>
      <p role="status" className="heard">
        {said}
      </p>
      {failed && (
        <div className="cant">
          <strong>None of these can be confirmed.</strong> <span>{problem}</span>
          <button
            className="small"
            onClick={() => {
              pressed.current = true;
              void check(false);
            }}
          >
            {checking ? "Checking…" : "Check again"}
          </button>
        </div>
      )}
      <div id="proof" className="proof" hidden={open === null}>
        {open && (
          <>
            <div className="heading">
              <h2 ref={heading} tabIndex={-1}>
                {long(open)}
              </h2>
              <Info about={`promise_${open}`} />
              <button className="small" onClick={close}>
                Close
              </button>
            </div>
            {idle !== null ? (
              <p>{idle}</p>
            ) : facts ? (
              <Proof
                name={open}
                facts={facts}
                verdict={judge(facts)[open]}
                checking={checking}
                at={at}
                onReview={onReview}
                onRun={(target) => {
                  // On a narrow screen the proof would cover the steps it leads to.
                  if (window.matchMedia("(max-width: 899px)").matches) setOpen(null);
                  onRun(target);
                }}
              />
            ) : (
              <p>
                {checking ? "Checking…" : "This can’t be confirmed right now."}
                {at && ` The last complete check was at ${at.toLocaleTimeString()}. Something may have changed since.`}
              </p>
            )}
          </>
        )}
      </div>
    </section>
  );
}

/** Each state has its own shape, so that none of them depends on colour. */
function Sign({ verdict, checking }: { verdict: Verdict; checking: boolean }) {
  const { state, count } = verdict;
  const text = { fine: "✓", waiting: count > 99 ? "99+" : String(count), blocked: "", broken: "✕", unknown: checking ? "…" : "?" };
  return (
    <span className={`sign ${state}`} aria-hidden="true">
      <span>{text[state]}</span>
    </span>
  );
}

function Proof({
  name,
  facts,
  verdict,
  checking,
  at,
  onRun,
  onReview,
}: {
  name: Name;
  facts: Facts;
  verdict: Verdict;
  checking: boolean;
  at: Date | null;
  onRun: (open: Target) => void;
  onReview: () => void;
}) {
  const { changes, runs, blocks } = facts;
  return (
    <div className="columns">
      <div>
        {checking && at && (
          <p className="note">Checking again. Below is the answer from {at.toLocaleTimeString()}, and it may no longer hold.</p>
        )}
        {verdict.why.length > 0 && (
          <div className="note">
            {verdict.state === "unknown" ? "This can’t be confirmed. " : "There may be more. "}
            {verdict.why.join(" ")}
          </div>
        )}
        {name === "approval" && (
          <ul className="found">
            {changes.waiting > 0 && (
              <li>
                <strong>{plural(changes.waiting, "change")} waiting. Nothing is written until someone approves.</strong>
                <button className="small" onClick={onReview}>
                  Go to Review
                </button>
              </li>
            )}
            {changes.decided.map((item) => (
              <li key={`${item.id} ${item.decided_at}`}>
                <div>
                  <strong>{sentence(item.kind)}</strong>
                  <span className="quiet">
                    {sentence(item.decision)} by {item.decided_by}, {when(item.decided_at)}
                  </span>
                </div>
                <span>{plural(item.changes, "row")} written</span>
                <button className="small" onClick={() => onRun({ id: item.id, change: sentence(item.kind) })}>
                  Show the steps
                </button>
              </li>
            ))}
            {changes.waiting + changes.decided_total === 0 && <li>No change is waiting, and none was decided today.</li>}
            {changes.decided_total > changes.decided.length && (
              <li className="quiet">Only the newest {changes.decided.length} are shown.</li>
            )}
          </ul>
        )}
        {name === "cloud" && (
          <ul className="found">
            {Object.entries(runs.by_route).map(([route, count]) => (
              <li key={route}>
                <strong>{ROUTES[route] ?? route}</strong>
                <span>{plural(count, "question")}</span>
              </li>
            ))}
            {runs.total === 0 && <li>There are no questions that you can see today.</li>}
          </ul>
        )}
        {name === "blocked" && (
          <ul className="found">
            {blocks.items.map((item, index) => (
              <li key={index}>
                <div>
                  <strong>{REFUSED[item.what] ?? `Refused: ${item.what}`}</strong>
                  <span>{item.detail}</span>
                  <span className="quiet">
                    {item.by && `${item.by}, `}
                    {when(item.at)}
                  </span>
                </div>
                {item.run_id && (
                  <button className="small" onClick={() => onRun({ id: item.run_id as string, event: item.at })}>
                    Show the steps
                  </button>
                )}
              </li>
            ))}
            {blocks.total === 0 && <li>No refusals that you can see today.</li>}
            {blocks.total > blocks.items.length && (
              <li className="quiet">Only the newest {blocks.items.length} are shown.</li>
            )}
          </ul>
        )}
      </div>
      <div className="limits">
        <p>
          <strong>What this doesn’t cover.</strong> {LIMITS[name]}
        </p>
        {name === "approval" && changes.imports > 0 && <p>Files imported today, demo data included: {changes.imports}.</p>}
        <p className="quiet">{at && `Checked at ${at.toLocaleTimeString()}. Counts start at midnight.`}</p>
      </div>
    </div>
  );
}

/** What was refused, in plain words. The recorded reason is shown under it, as it was written. */
const REFUSED: Record<string, string> = {
  proposal: "A change was refused",
  correction: "A correction to a reading was refused",
  query: "A database query was refused",
  limit: "Something was stopped at a limit",
  import: "An import was refused",
  role: "Someone tried what their role may not do",
  capability: "A tool was refused",
  injection: "Text that looked like an instruction was taken out",
  sandbox: "Code was stopped",
  budget: "A model was stopped at its budget",
  cloud: "A question was kept from the cloud model",
  web: "A request to this page’s server was refused",
};

const LIMITS: Record<Name, string> = {
  approval:
    "Importing a file adds its rows at once, so answers can change. Demo data is loaded at once too, with the choices it came with. Suggestions in Review are not counted: they change nothing until you choose. And Redoubt can’t see a change made straight in the database.",
  cloud:
    "Only questions you may see are counted: your own, and for an owner also those from the terminal that don’t say who asked. A job, such as an import, is counted only if it used a model. Network traffic is not recorded, so this does not say that nothing left your computer.",
  blocked:
    "Only what Redoubt refused and recorded. It can’t list something it failed to notice. What was refused inside another member’s questions or imports is not shown or counted here, nor, for a viewer, inside those from the terminal that don’t say who ran them.",
};
