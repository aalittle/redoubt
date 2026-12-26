import { useEffect, useState } from "react";
import { settled, watchers } from "./api";
import { Info } from "./shared";
import { BACK, WORDS, type Trouble } from "./trouble";

/** What is wrong with the whole page, or null. */
export function useTrouble() {
  const [trouble, setTrouble] = useState<Trouble | null>(null);
  useEffect(() => {
    watchers.add(setTrouble);
    return () => {
      watchers.delete(setTrouble);
    };
  }, []);
  return trouble;
}

/** Says what still works and the one thing to do. `onLook` reads everything again, or throws. */
export function Banner({ trouble, onLook }: { trouble: Trouble | null; onLook: () => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState("");
  useEffect(() => {
    if (trouble !== null) setSaid("");
  }, [trouble]);
  const look = async (was: Trouble) => {
    setBusy(true);
    setSaid("");
    try {
      await onLook();
      settled();
      setSaid(BACK[was]);
    } catch {
      setSaid("Not yet. I tried just now.");
    } finally {
      setBusy(false);
    }
  };
  const words = trouble && WORDS[trouble];
  return (
    <>
      {words && (
        <section className="trouble" role="alert">
          <div>
            <h2>
              {words.title} <Info about="trouble" />
            </h2>
            <p>{words.still}</p>
            <p>{words.todo}</p>
          </div>
          <button className="main" disabled={busy} onClick={() => void look(trouble)}>
            {busy ? "Looking…" : words.button}
          </button>
        </section>
      )}
      <p role="status" className={said ? "note over" : "note empty"}>
        {said}
      </p>
    </>
  );
}
