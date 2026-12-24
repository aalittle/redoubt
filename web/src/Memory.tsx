import { useCallback, useEffect, useState } from "react";
import { get, post, type Outcome } from "./api";
import { Heading, Message, useAction, when } from "./shared";

export type Note = {
  id: string;
  type: string;
  text: string;
  agent: string | null;
  status: string;
  created_at: string;
  expires_at: string | null;
};
export type NoteType = { name: string; shareable: boolean; retention_days: number | null };

/** What this member's agents may remember. Only this member ever sees it. */
export function Memory({ onChanged }: { onChanged: () => void }) {
  const [notes, setNotes] = useState<Note[] | null>(null);
  const [types, setTypes] = useState<NoteType[]>([]);
  const [type, setType] = useState("");
  const [text, setText] = useState("");
  const [everyAgent, setEveryAgent] = useState(true);
  const { busy, note, act } = useAction();

  const load = useCallback(async () => {
    const now = await get<{ entries: Note[]; types: NoteType[] }>("/api/memory");
    setNotes(now.entries);
    setTypes(now.types);
  }, []);
  useEffect(() => {
    void act(load);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [load]);

  const change = (work: () => Promise<string>) =>
    act(async () => {
      try {
        return await work();
      } finally {
        await load();
        onChanged();
      }
    });

  const chosen = types.find((t) => t.name === type) ?? types[0];
  return (
    <section className="band">
      <Heading about="memory">What your agents remember ({notes?.length ?? "…"})</Heading>
      <p>
        Only you can see these. They are used when a model answers. The usual answers here come from
        fixed rules, which don’t read them.
      </p>
      <Message note={note} />
      <div className="two">
        <form
          onSubmit={(event) => {
            event.preventDefault();
            void change(async () => {
              await post<Outcome>("/api/memory", {
                type: chosen?.name ?? "",
                text,
                private: !(chosen?.shareable && everyAgent),
              });
              setText("");
              return "Saved.";
            });
          }}
        >
          <label className="field">
            <span>Kind of note</span>
            <select value={chosen?.name ?? ""} onChange={(e) => setType(e.target.value)}>
              {types.map((t) => (
                <option key={t.name}>{t.name}</option>
              ))}
            </select>
            <small>
              {chosen?.retention_days ? `Erased after ${chosen.retention_days} days.` : "Kept until you delete it."}
            </small>
          </label>
          <label className="field">
            <span>Note</span>
            <input value={text} required maxLength={300} autoComplete="off" onChange={(e) => setText(e.target.value)} />
          </label>
          {chosen?.shareable && (
            <label className="inline">
              <input type="checkbox" checked={everyAgent} onChange={(e) => setEveryAgent(e.target.checked)} />
              All my agents may use it
            </label>
          )}
          <button className="main" disabled={busy || text.trim() === ""}>
            Remember this
          </button>
        </form>
        <div>
          {notes && <Notes notes={notes} types={types} busy={busy} change={change} />}
        </div>
      </div>
    </section>
  );
}

/** Each note, with a way to erase it. Used here and by the Agent screen. */
export function Notes({
  notes,
  types,
  busy,
  change,
}: {
  notes: Note[];
  types: NoteType[];
  busy: boolean;
  change: (work: () => Promise<string>) => void;
}) {
  const canShare = (name: string) => types.some((t) => t.name === name && t.shareable);
  if (notes.length === 0) return <p>Nothing is remembered.</p>;
  return notes.map((n) => (
    <article key={n.id} className="card">
      <h3>{n.text}</h3>
      <p>
        {n.type} · {n.agent === null ? "all your agents" : `only ${n.agent}`} ·{" "}
        {n.expires_at === null ? "kept until you delete it" : `kept until ${when(n.expires_at)}`}
      </p>
      {n.status === "pending" && <p>An agent suggested this. Approve or reject it in Review.</p>}
      <div className="row">
        <button
          disabled={busy}
          onClick={() =>
            change(async () => {
              await post(`/api/memory/${n.id}/delete`);
              return "Erased.";
            })
          }
        >
          Erase
        </button>
        {n.status === "live" && canShare(n.type) && (
          <button
            disabled={busy}
            onClick={() =>
              change(async () => {
                await post(`/api/memory/${n.id}/${n.agent === null ? "unshare" : "share"}`);
                return n.agent === null ? "One agent may use it now." : "All your agents may use it now.";
              })
            }
          >
            {n.agent === null ? "Keep it for one agent" : "Let all my agents use it"}
          </button>
        )}
      </div>
    </article>
  ));
}
