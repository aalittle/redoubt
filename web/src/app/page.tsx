"use client";

import { useCallback, useEffect, useState } from "react";
import { get, post, setToken, type Pack, type Session } from "../api";
import { Agent } from "../Agent";
import { Figures } from "../Figures";
import { Import } from "../Import";
import { Memory } from "../Memory";
import { Review } from "../Review";
import { Info, Message, useAction } from "../shared";
import { Strip } from "../Strip";
import { Talk, type Target, type Wanted } from "../Talk";

const SCREENS = ["Ask", "Import", "Review", "Memory", "Agent"] as const;
/** One of ours, or one of the pack's, which has its name after a colon. */
type Screen = (typeof SCREENS)[number] | `pack:${string}`;

export default function Page() {
  const [session, setSession] = useState<Session | null>(null);
  const [pack, setPack] = useState<Pack | null>(null);
  const [chosen, setScreen] = useState<Screen | null>(null); // null: nobody has chosen one yet
  const [switches, setSwitches] = useState(0);
  const [changes, setChanges] = useState(0); // times something here may have changed the data
  const [looks, setLooks] = useState(0); // times the person came back to this window
  const [wanted, setWanted] = useState<(Wanted & { member: string }) | null>(null); // to open
  const { busy, note, act } = useAction();

  const load = useCallback(async () => {
    const now = await get<Session>("/api/session");
    setToken(now.csrf);
    setSession(now);
    const ready = now.member !== null || now.members.length === 0;
    setPack(ready ? await get<Pack>("/api/pack") : null);
    if (now.members.length === 0) setScreen("Import");
  }, []);

  useEffect(() => {
    void act(load);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [load]);

  const become = (id: string) =>
    act(async () => {
      try {
        setToken((await post<{ csrf: string }>("/api/session", { member: id })).csrf);
      } finally {
        // Even when it failed: the switch may have happened and only the reply been lost. If the
        // server can't say who this is now, show nobody rather than the old name.
        setSwitches((n) => n + 1);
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
  const screen = chosen ?? start;
  const owner = member?.role === "owner";
  return (
    <>
      <a className="skip" href="#main">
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
          {own.map(({ name, title }) => (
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
          {SCREENS.map((name) => (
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
      <Strip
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
      />
      {/* The key makes each screen start again after a switch, so nothing of the last member stays.
          It has the member too, because another tab can switch the profile for this one. */}
      <main key={`${switches} ${member?.id}`} id="main" tabIndex={-1}>
        <Message note={note} />
        {session && !member && !first && <p className="plain">Choose who you are, at the top right.</p>}
        {/* Hidden, not removed: an answer is kept only in the page, so it must outlive a look at
            another screen. */}
        {pack && member && (
          <div className="screen" hidden={screen !== "Ask"}>
            <Talk example={pack.wording.example} shown={screen === "Ask"} looks={looks} changes={changes} wanted={wanted?.member === member.id ? wanted : null} />
          </div>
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
        {pack && member && screen === "Review" && <Review pack={pack} owner={owner} onChanged={reload} onSteps={openSteps} />}
        {pack && member && screen === "Memory" && <Memory onChanged={reload} />}
        {pack && member && screen === "Agent" && (
          <Agent owner={owner} onChanged={reload} onReview={() => setScreen("Review")} />
        )}
        {pack?.importer && screen === "Import" && (
          <Import importer={pack.importer} first={first ?? false} owner={owner || (first ?? false)} onChanged={reload} />
        )}
      </main>
    </>
  );
}
