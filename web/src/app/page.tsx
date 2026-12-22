"use client";

import { useCallback, useEffect, useState } from "react";
import { get, post, setToken, type Pack, type Session } from "../api";
import { Ask } from "../Ask";
import { Import } from "../Import";
import { Inspector } from "../Inspector";
import { Review } from "../Review";
import { Info, Message, useAction } from "../shared";

const SCREENS = ["Review", "Ask", "Import", "Inspector"] as const;
type Screen = (typeof SCREENS)[number];

export default function Page() {
  const [session, setSession] = useState<Session | null>(null);
  const [pack, setPack] = useState<Pack | null>(null);
  const [screen, setScreen] = useState<Screen>("Review");
  const [run, setRun] = useState<string | null>(null);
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
      setRun(null);
      setSwitches((n) => n + 1);
      await load();
    });

  const reload = () => void act(load);
  const member = session?.member ?? null;
  const first = session?.members.length === 0;
  return (
    <>
      <header>
        <h1>Redoubt</h1>
        <nav>
          {SCREENS.map((name) => (
            <button
              key={name}
              aria-current={screen === name ? "page" : undefined}
              disabled={first && name !== "Import"}
              onClick={() => {
                setScreen(name);
                if (name === "Inspector") setRun(null);
              }}
            >
              {name}
            </button>
          ))}
        </nav>
        {session && !first && (
          <div className="who">
            <label>
              Profile (not a login)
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
      <main key={switches}>
        <Message note={note} />
        {session && !member && !first && <p>Choose who you are, at the top right.</p>}
        {member && member.role !== "owner" && (
          <p className="quiet">You are a viewer. Only an owner can import or approve.</p>
        )}
        {pack && member && screen === "Review" && (
          <Review pack={pack} owner={member.role === "owner"} onChanged={reload} />
        )}
        {pack && member && screen === "Ask" && (
          <Ask
            onOpenRun={(id) => {
              setRun(id);
              setScreen("Inspector");
            }}
          />
        )}
        {pack?.importer && screen === "Import" && (
          <Import importer={pack.importer} first={first ?? false} onChanged={reload} />
        )}
        {member && screen === "Inspector" && <Inspector open={run} onOpen={setRun} />}
      </main>
    </>
  );
}
