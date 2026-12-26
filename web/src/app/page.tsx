"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { get, post, setToken, type Pack, type Session } from "../api";
import { Agent } from "../Agent";
import { Figures } from "../Figures";
import { Import } from "../Import";
import { Letter } from "../Letter";
import { Memory } from "../Memory";
import { usePlace } from "../places";
import { Review } from "../Review";
import { Info, Message, useAction } from "../shared";
import { Starting } from "../Starting";
import { Strip } from "../Strip";
import { Talk, type Target, type Wanted } from "../Talk";
import { Banner, useTrouble } from "../Banner";

const SCREENS = ["Ask", "Import", "Review", "Memory", "Agent"] as const;
const LETTER = "Letter";
/** One of ours, or one of the pack's, which has its name after a colon. */
type Screen = (typeof SCREENS)[number] | typeof LETTER | `pack:${string}`;

export default function Page() {
  const [session, setSession] = useState<Session | null>(null);
  const [pack, setPack] = useState<Pack | null>(null);
  const [place, go] = usePlace(); // null: nobody has chosen one yet
  const lastAsked = useRef<string | null>(null); // so that the letter still has it on the way back
  useEffect(() => {
    if (place?.screen === LETTER) lastAsked.current = place.asked ?? null;
  }, [place]);
  const setScreen = (screen: Screen) =>
    go({ screen, part: null, asked: screen === LETTER ? lastAsked.current : null });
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
    if (now.members.length === 0) setScreen("Import"); // and it stays there to say how it went
  }, []);

  useEffect(() => {
    void act(load);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [load]);

  const become = (id: string) =>
    act(async () => {
      try {
        setToken((await post<{ csrf: string }>("/api/session", { member: id }, false)).csrf);
      } finally {
        // Even when it failed: the switch may have happened and only the reply been lost. If the
        // server can't say who this is now, show nobody rather than the old name.
        setSwitches((n) => n + 1);
        lastAsked.current = null; // the last member's
        if (place?.asked) go({ ...place, asked: null });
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
  const openSteps = (target: Target) => {
    if (!member) return;
    setScreen("Ask");
    setWanted({ ...target, at: Date.now(), member: member.id });
  };
  const first = session?.members.length === 0;
  const own = pack?.screens ?? [];
  // The pack's first screen opens the page. A person who has just arrived has no question yet.
  const start: Screen = own[0] && !first ? `pack:${own[0].name}` : "Ask";
  const known = [...SCREENS, ...own.map(({ name }) => `pack:${name}` as const), ...(pack?.letter ? [LETTER] : [])];
  // The address can be an old one, or name a screen that this pack doesn't have.
  const screen: Screen = first
    ? "Import"
    : ((known as Screen[]).find((name) => name === place?.screen) ?? start);
  const letter = screen === LETTER;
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
        <nav aria-label="Screens">
          {letter && (
            <button className="link" onClick={() => setScreen(own[0] ? `pack:${own[0].name}` : "Ask")}>
              All screens
            </button>
          )}
          {!letter && pack?.letter && (
            <button className="own" disabled={first} onClick={() => setScreen(LETTER)}>
              Letter
            </button>
          )}
          {!letter && own.map(({ name, title }) => (
            <button
              key={name}
              className="own"
              aria-current={screen === `pack:${name}` ? "page" : undefined}
              disabled={first}
              onClick={() => setScreen(`pack:${name}`)}
            >
              {title}
            </button>
          ))}
          {!letter && SCREENS.map((name) => (
            <button
              key={name}
              className={name.toLowerCase()}
              aria-current={screen === name ? "page" : undefined}
              disabled={first && name !== "Import"}
              onClick={() => setScreen(name)}
            >
              {name === "Ask" ? "Ask and trace" : name}
            </button>
          ))}
        </nav>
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
      {!letter && <Strip
        key={`strip ${switches} ${member?.id}`}
        idle={
          member ? null : first ? "There is no data yet. Import a file first." : "Choose who you are, at the top right."
        }
        guarded={pack?.wording.guarded ?? null}
        looks={looks}
        onReview={() => setScreen("Review")}
        onRun={openSteps}
        member={member?.id ?? null}
        onLost={() => void load().then(() => setLooks((n) => n + 1), () => undefined)}
      />}
      {/* The key makes each screen start again after a switch, so nothing of the last member stays.
          It has the member too, because another tab can switch the profile for this one. */}
      <main key={`${switches} ${member?.id === founder ? undefined : member?.id}`} id="main" ref={main} tabIndex={-1}>
        {/* The banner says it better. */}
        <Message note={trouble === null ? note : null} />
        {session && !member && !first && <p className="plain">Choose who you are, at the top right.</p>}
        {/* Hidden, not removed: an answer is kept only in the page, so it must outlive a look at
            another screen. */}
        {pack && member && (
          <div className="screen" hidden={screen !== "Ask"}>
            <Talk example={pack.wording.example} shown={screen === "Ask"} looks={looks} changes={changes} wanted={wanted?.member === member.id ? wanted : null} />
          </div>
        )}
        {pack && member && letter && (
          <Letter
            pack={pack}
            reader={member.name}
            owner={owner}
            looks={looks}
            changes={changes}
            open={place?.part ?? null}
            onOpen={(part) => go({ screen: LETTER, part, asked: place?.asked })}
            asked={place?.asked ?? null}
            onAsk={(asked) => go({ screen: LETTER, part: place?.part ?? null, asked })}
            onChanged={reload}
            onReview={() => setScreen("Review")}
            onSteps={openSteps}
            mended={mended}
          />
        )}
        {pack &&
          member &&
          own
            .filter(({ name }) => screen === `pack:${name}`)
            .map(({ name }) => (
              <Figures
                key={name}
                name={name}
                first={name === own[0]?.name}
                pack={pack}
                owner={owner}
                looks={looks}
                changes={changes}
                onChanged={reload}
                onReview={() => setScreen("Review")}
                onSteps={openSteps}
              />
            ))}
        {pack && member && screen === "Review" && <Review key={mended} pack={pack} owner={owner} onChanged={reload} onSteps={openSteps} />}
        {pack && member && screen === "Memory" && <Memory key={mended} onChanged={reload} />}
        {pack && member && screen === "Agent" && (
          <Agent key={mended} owner={owner} onChanged={reload} onReview={() => setScreen("Review")} />
        )}
        {pack?.importer && screen === "Import" && (
          <Import importer={pack.importer} first={first ?? false} owner={owner || (first ?? false)} onChanged={reload} />
        )}
        {pack?.starting && member && screen === "Import" && (
          <Starting
            owner={owner}
            changes={changes}
            thing={pack.wording.group}
            onChanged={reload}
            onDone={() => go({ screen: start, part: null })}
          />
        )}
      </main>
    </div>
  );
}
