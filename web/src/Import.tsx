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
  owner,
  onChanged,
}: {
  importer: NonNullable<Pack["importer"]>;
  first: boolean;
  owner: boolean;
  onChanged: () => void;
}) {
  const [values, setValues] = useState<Record<string, string>>({});
  const [file, setFile] = useState<File | null>(null);
  const [lines, setLines] = useState<string[]>([]);
  const { busy, note, act } = useAction();
  return (
    <section className="band amber">
      <Heading about="import">{importer.title}</Heading>
      {first && <p>Nothing is stored yet. Your first file creates the household, with you as its owner.</p>}
      <p>An import writes its rows at once. It doesn’t wait in Review, because you chose the file.</p>
      {!owner && <p>You are a viewer. Only an owner can import.</p>}
      <div className="two">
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
        <button className="main" disabled={busy || !file || !owner}>
          {busy ? "Importing…" : "Import"}
        </button>
      </form>
      <div className="card">
        <h3>{busy ? "Importing…" : lines.length > 0 ? "What it did" : "Nothing imported yet"}</h3>
        <Message note={note} />
        {lines.length === 0 && !busy && !note && <p>The result shows here.</p>}
        <ul>
          {lines.map((line, index) => (
            <li key={index}>{line}</li>
          ))}
        </ul>
      </div>
      </div>
    </section>
  );
}
