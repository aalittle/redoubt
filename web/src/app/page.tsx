"use client";

import { useCallback, useEffect, useState } from "react";
import { get, post, setToken, type Pack, type Session } from "../api";
import { Import } from "../Import";
import { Review } from "../Review";
import { Info, Message, useAction } from "../shared";
import { Talk } from "../Talk";

const SCREENS = ["Ask", "Import", "Review"] as const;
type Screen = (typeof SCREENS)[number];

export default function Page() {
  const [session, setSession] = useState<Session | null>(null);
  const [pack, setPack] = useState<Pack | null>(null);
  const [screen, setScreen] = useState<Screen>("Ask");
  const [switches, setSwitches] = useState(0);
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
      setToken((await post<{ csrf: string }>("/api/session", { member: id })).csrf);
      setSwitches((n) => n + 1);
      await load();
    });

  const reload = () => void act(load);
  const member = session?.member ?? null;
  const first = session?.members.length === 0;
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
      {/* The key makes each screen start again after a switch, so nothing of the last member stays. */}
      <main key={switches} id="main" tabIndex={-1}>
        <Message note={note} />
        {session && !member && !first && <p className="plain">Choose who you are, at the top right.</p>}
        {/* Hidden, not removed: an answer is kept only in the page, so it must outlive a look at
            another screen. */}
        {pack && member && (
          <div className="screen" hidden={screen !== "Ask"}>
            <Talk />
          </div>
        )}
        {pack && member && screen === "Review" && <Review pack={pack} owner={owner} onChanged={reload} />}
        {pack?.importer && screen === "Import" && (
          <Import importer={pack.importer} first={first ?? false} owner={owner || (first ?? false)} onChanged={reload} />
        )}
      </main>
    </>
  );
}
