import { useState, type ReactNode } from "react";
import type { Field, OptionSection } from "./api";
import docs from "./docs.json";

const REPO = "https://github.com/aalittle/redoubt/blob/main/";

/** The "i" beside each element: what it is, and the document that explains it. */
export function Info({ about }: { about: string }) {
  const entry = (docs as Record<string, { text: string; doc: string }>)[about];
  if (!entry) return null;
  return (
    <details className="info">
      <summary aria-label={`About ${about.replaceAll("_", " ")}`}>i</summary>
      <div>
        <p>{entry.text}</p>
        <a href={REPO + entry.doc} target="_blank" rel="noreferrer">
          {entry.doc}
        </a>
      </div>
    </details>
  );
}

export function Heading({ about, children }: { about: string; children: ReactNode }) {
  return (
    <div className="heading">
      <h2>{children}</h2>
      <Info about={about} />
    </div>
  );
}

/** The model on this computer can't be asked. What code adds up does not need it. */
export function NoModel({ why }: { why: string }) {
  return (
    <aside className="no-model">
      <p>
        <strong>There is no model to ask on this computer.</strong> The reason: {why}. Every total is still right,
        because code adds it up, and questions still work. You get no suggestions from a model, so you choose
        yourself.
      </p>
      <p>To get one, run “scripts/prepare.sh” in a terminal.</p>
    </aside>
  );
}

export type Note = { text: string; bad: boolean } | null;

export function Message({ note }: { note: Note }) {
  return (
    <p role="status" className={note ? (note.bad ? "note bad" : "note") : "note empty"}>
      {note?.text}
    </p>
  );
}

/** Runs one action at a time, and turns its result or error into a message. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<Note>(null);
  async function act(work: () => Promise<string | void>) {
    setBusy(true);
    setNote(null);
    try {
      const text = await work();
      if (text) setNote({ text, bad: false });
    } catch (error) {
      setNote({ text: error instanceof Error ? error.message : String(error), bad: true });
    } finally {
      setBusy(false);
    }
  }
  return { busy, note, act, clear: () => setNote(null) };
}

/** What a list offers: under its headings, where the pack gives them. */
export function Options({ options, sections }: { options: string[]; sections: OptionSection[] }) {
  const each = (names: string[]) => names.map((name) => <option key={name}>{name}</option>);
  if (sections.length === 0) return each(options);
  return sections.map((section) => (
    <optgroup key={section.label} label={section.label}>
      {each(section.options)}
    </optgroup>
  ));
}

export function Fields({
  fields,
  values,
  onChange,
}: {
  fields: Field[];
  values: Record<string, string>;
  onChange: (values: Record<string, string>) => void;
}) {
  return fields.map((field) => {
    const value = values[field.name] ?? startValue(field);
    const change = (next: string) => onChange({ ...values, [field.name]: next });
    return (
      <label key={field.name} className="field">
        <span>{field.label}</span>
        {field.options.length > 0 ? (
          <select value={value} onChange={(e) => change(e.target.value)}>
            <Options options={field.options} sections={field.sections} />
          </select>
        ) : (
          <input
            value={value}
            required={field.required}
            autoComplete="off"
            onChange={(e) => change(e.target.value)}
          />
        )}
        {field.help && <small>{field.help}</small>}
      </label>
    );
  });
}

const startValue = (field: Field) => field.default || (field.options[0] ?? "");

export function filled(fields: Field[], values: Record<string, string>) {
  return Object.fromEntries(fields.map((f) => [f.name, values[f.name] ?? startValue(f)]));
}

/** Any value as plain text. React escapes it, so markup in the data is shown, never run. */
export function asText(value: unknown): string {
  if (value === null || value === undefined) return "–";
  return typeof value === "object" ? JSON.stringify(value, null, 2) : String(value);
}

export const when = (iso: string) => new Date(iso).toLocaleString();
export const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;
/** "add_rule" as "Add rule". */
export const sentence = (text: string) => {
  const words = text.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
};
