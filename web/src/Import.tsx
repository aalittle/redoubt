import { useState } from "react";
import { post, type Pack } from "./api";
import { Fields, filled, Heading, Message, useAction } from "./shared";

/** The file's bytes as base64, which JSON can carry. */
function read(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("The file can't be read."));
    reader.onload = () => resolve(String(reader.result).split(",")[1] ?? "");
    reader.readAsDataURL(file);
  });
}

export function Import({
  importer,
  first,
  onChanged,
}: {
  importer: NonNullable<Pack["importer"]>;
  first: boolean;
  onChanged: () => void;
}) {
  const [values, setValues] = useState<Record<string, string>>({});
  const [file, setFile] = useState<File | null>(null);
  const [lines, setLines] = useState<string[]>([]);
  const { busy, note, act } = useAction();
  return (
    <section>
      <Heading about="import">{importer.title}</Heading>
      {first && <p>Nothing is stored yet. Your first file creates the household, with you as its owner.</p>}
      <form
        onSubmit={(event) => {
          event.preventDefault();
          void act(async () => {
            setLines([]);
            if (!file) throw new Error("Choose a file first.");
            const body = { values: filled(importer.fields, values), data: await read(file) };
            setLines((await post<{ lines: string[] }>("/api/import", body)).lines);
            onChanged();
            return "Imported.";
          });
        }}
      >
        <label className="field">
          <span>File</span>
          <input type="file" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        </label>
        <Fields fields={importer.fields} values={values} onChange={setValues} />
        <button className="main" disabled={busy || !file}>
          {busy ? "Importing…" : "Import"}
        </button>
      </form>
      <Message note={note} />
      <ul>
        {lines.map((line, index) => (
          <li key={index}>{line}</li>
        ))}
      </ul>
    </section>
  );
}
