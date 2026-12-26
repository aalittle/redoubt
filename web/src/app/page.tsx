"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { get, post, setToken, type Pack, type Session } from "../api";
import { Import } from "../Import";
import { Letter, LIMITS, NOTES, REVIEW, STEPS } from "../Letter";
import { usePlace } from "../places";
import { Info, Message, useAction } from "../shared";
import { Starting } from "../Starting";
import { Strip } from "../Strip";
import { Talk, type Target, type Wanted } from "../Talk";
import { Banner, useTrouble } from "../Banner";

const LETTER = "Letter";
const START = "Import"; // the first file and the first list, before there is a letter to read

/** Addresses from before the letter held everything, and the paper that has it now. */
const MOVED: Record<string, string> = { Ask: STEPS, Review: REVIEW, Memory: NOTES, Agent: LIMITS };

export default function Page() {
  const [session, setSession] = useState<Session | null>(null);
  const [pack, setPack] = useState<Pack | null>(null);
  const [place, go] = usePlace(); // null: nobody has chosen one yet
  const [switches, setSwitches] = useState(0);
  const [changes, setChanges] = useState(0); // times something here may have changed the data
  const [looks, setLooks] = useState(0); // times the person came back to this window
  const [wanted, setWanted] = useState<(Wanted & { member: string }) | null>(null); // to open
  const nobody = useRef(false); // nobody existed yet when this page last looked
  // The person the first import made. Nobody was here before them, so nothing needs clearing away.
  const [founder, setFounder] = useState<string | null>(null);
  const { busy, note, act } = useAction();
  const trouble = useTrouble();
  const [mended, setMended] = useState(0); // times everything had to be read again after trouble

  const load = useCallback(async () => {
    const now = await get<Session>("/api/session");
    setToken(now.csrf);
    setSession(now);
    if (nobody.current && now.member) setFounder(now.member.id);
    nobody.current = now.members.length === 0;
    const ready = now.member !== null || now.members.length === 0;
    setPack(ready ? await get<Pack>("/api/pack") : null);
    if (now.members.length === 0) go({ screen: START, part: null }); // and it stays there to say how it went
  }, []);

  useEffect(() => {
    void act(load);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [load]);

  const become = (id: string) =>
    act(async () => {
      setWanted(null); // the last member's, and this one may not open it
      try {
        setToken((await post<{ csrf: string }>("/api/session", { member: id }, false)).csrf);
      } finally {
        // Even when it failed: the switch may have happened and only the reply been lost. If the
        // server can't say who this is now, show nobody rather than the old name.
        setSwitches((n) => n + 1);
        if (place?.asked) go({ ...place, asked: null }); // the last member's
        await load().catch((error: unknown) => {
          setSession(null);
          throw error;
        });
      }
    });

  // Another tab may have switched the profile, or the terminal may have run something.
  useEffect(() => {
    const back = () => {
      setLooks((n) => n + 1);
      void load().catch(() => undefined); // the next thing they do will say what is wrong
    };
    window.addEventListener("focus", back);
    return () => window.removeEventListener("focus", back);
  }, [load]);

  const reload = () => {
    setChanges((n) => n + 1);
    void act(load);
  };
  /** After trouble. The screens that keep what they read start again, so nothing old is left. */
  const lookAgain = async () => {
    await load();
    setMended((n) => n + 1);
    setChanges((n) => n + 1);
    setLooks((n) => n + 1);
    main.current?.focus(); // the button that was pressed goes away
  };
  const member = session?.member ?? null;
  const first = session?.members.length === 0;
  const letter = !first && place?.screen !== START;
  // The address can be an old one, or name a paper that this pack doesn't have.
  const part = place === null ? null : (MOVED[place.screen] ?? place.part ?? (/^pack:(.+)$/.exec(place.screen)?.[1] ?? null));
  const asked = letter ? (place?.asked ?? null) : null;
  const open = (paper: string | null) => go({ screen: LETTER, part: paper, asked });
  const openSteps = (target: Target) => {
    if (!member) return;
    open(STEPS);
    setWanted({ ...target, at: Date.now(), member: member.id });
  };
  const owner = member?.role === "owner";

  // The letter has a header of its own, so the button that was pressed is gone.
  const main = useRef<HTMLElement>(null);
  const was = useRef(letter);
  useEffect(() => {
    if (was.current === letter) return;
    was.current = letter;
    main.current?.focus();
    window.scrollTo(0, 0);
  }, [letter]);
  const files = pack && (
    <>
      {pack.importer && (
        <Import importer={pack.importer} first={first ?? false} owner={owner || (first ?? false)} onChanged={reload} />
      )}
      {pack.starting && member && (
        <Starting
          owner={owner}
          changes={changes}
          thing={pack.wording.group}
          onChanged={reload}
          onDone={() => open(null)}
        />
      )}
    </>
  );
  return (
    <div className={letter ? "desk" : undefined}>
      <a
        className="skip"
        href="#main"
        onClick={(event) => {
          event.preventDefault(); // or the address would no longer say which screen this is
          main.current?.focus();
        }}
      >
        Skip to the page
      </a>
      <header>
        <h1>
          <svg width="28" height="28" viewBox="0 0 28 28" aria-hidden="true">
            <path d="M3 24V10l11-7 11 7v14H3z" fill="none" stroke="currentColor" strokeWidth="3" strokeLinejoin="round" />
            <circle cx="14" cy="15" r="4" />
          </svg>
          Redoubt
        </h1>
        {!letter && !first && (
          <button className="link" onClick={() => open(null)}>
            Read your letter
          </button>
        )}
        {session && !first && (
          <div className="who">
            <label>
              <span>Profile (not a login)</span>
              <select value={member?.id ?? ""} disabled={busy} onChange={(e) => void become(e.target.value)}>
                {!member && <option value="">Choose…</option>}
                {session.members.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.name} ({m.role})
                  </option>
                ))}
              </select>
            </label>
            <Info about="profile" />
          </div>
        )}
      </header>
      <Banner trouble={trouble} onLook={lookAgain} />
      {/* The key makes each screen start again after a switch, so nothing of the last member stays.
          It has the member too, because another tab can switch the profile for this one. */}
      <main key={`${switches} ${member?.id === founder ? undefined : member?.id}`} id="main" ref={main} tabIndex={-1}>
        {/* The banner says it better. */}
        <Message note={trouble === null ? note : null} />
        {session && !member && !first && <p className="plain">Choose who you are, at the top right.</p>}
        {pack && member && letter && (
          <Letter
            pack={pack}
            reader={member.name}
            owner={owner}
            looks={looks}
            changes={changes}
            open={part}
            onOpen={open}
            asked={asked}
            onAsk={(sentence) => go({ screen: LETTER, part, asked: sentence })}
            onChanged={reload}
            onReview={() => open(REVIEW)}
            onSteps={openSteps}
            mended={mended}
            files={files}
            steps={
              <Talk
                example={pack.wording.example}
                shown={part === STEPS}
                looks={looks}
                changes={changes}
                wanted={wanted?.member === member.id ? wanted : null}
              />
            }
          />
        )}
        {!letter && files}
      </main>
      <Strip
        key={`strip ${switches} ${member?.id}`}
        idle={
          member ? null : first ? "There is no data yet. Import a file first." : "Choose who you are, at the top right."
        }
        guarded={pack?.wording.guarded ?? null}
        looks={looks}
        onReview={() => open(REVIEW)}
        onRun={openSteps}
        member={member?.id ?? null}
        onLost={() => void load().then(() => setLooks((n) => n + 1), () => undefined)}
      />
    </div>
  );
}
