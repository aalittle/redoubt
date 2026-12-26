import { useEffect, useRef, useState } from "react";
import { post, type FileQuestion, type Pack } from "./api";
import { Fields, filled, Heading, Info, Message, useAction } from "./shared";

/** The file's bytes as base64, which JSON can carry. */
function read(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("The file can't be read."));
    reader.onload = () => resolve(String(reader.result).split(",")[1] ?? "");
    reader.readAsDataURL(file);
  });
}

/** One row of the file, the parts to name, and what the answers come to in words. */
function Layout({
  question,
  answers,
  settled,
  onAnswer,
  onSure,
}: {
  question: FileQuestion;
  answers: Record<string, string>;
  settled: boolean;
  onAnswer: (answers: Record<string, string>) => void;
  onSure: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    heading.current?.focus();
  }, []);
  return (
    <div className="card layout">
      <div className="heading">
        <h3 ref={heading} tabIndex={-1}>
          {question.title}
        </h3>
        <Info about="file_layout" />
      </div>
      <p>{question.intro}</p>
      <dl className="parts">
        {question.row.map(([name, value], index) => (
          <div key={index}>
            <dt>{name}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          onSure();
        }}
      >
        <Fields fields={question.fields} values={answers} onChange={onAnswer} />
        {question.note && <p>{question.note}</p>}
        <div role="status">
          {question.problem && <p className="note bad">{question.problem}</p>}
          {question.reads.length === 0 && !question.problem && <p>Answer the ones that say “{question.fields[0]?.options[0]}”.</p>}
          {question.reads.length > 0 && <p>With these answers, Redoubt reads:</p>}
          {question.reads.map((line, index) => (
            <p key={index} className="read-back">
              {line}
            </p>
          ))}
        </div>
        <button className="main" disabled={!settled || question.reads.length === 0 || question.problem !== ""}>
          Yes, that’s right. Import it
        </button>
      </form>
    </div>
  );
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
  const [question, setQuestion] = useState<FileQuestion | null>(null);
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const latest = useRef(0);
  const result = useRef<HTMLHeadingElement>(null);
  const { busy, note, act } = useAction();

  /** Sends the file with the answers so far. Without `sure` it may ask again, and saves nothing. */
  function send(said: Record<string, string>, sure: boolean) {
    const turn = ++latest.current;
    void act(async () => {
      setLines([]);
      if (!file) throw new Error("Choose a file first.");
      const body = { values: { ...said, ...filled(importer.fields, values) }, data: await read(file), sure };
      const reply = await post<{ lines: string[]; question: FileQuestion | null }>("/api/import", body);
      if (turn !== latest.current) return; // an answer changed while this one was being read
      setQuestion(reply.question);
      if (reply.question) return setAnswers(filled(reply.question.fields, {}));
      setAnswers({});
      setLines(reply.lines);
      onChanged();
      return "Imported.";
    });
  }
  // The button that was pressed has gone, so the keyboard goes to what the import did.
  useEffect(() => {
    if (lines.length > 0) result.current?.focus();
  }, [lines]);
  function startAgain() {
    latest.current++;
    setQuestion(null);
    setAnswers({});
  }
  return (
    <section className="band amber">
      <Heading about="import">{importer.title}</Heading>
      {first && <p>Nothing is stored yet. Your first file creates the household, with you as its owner.</p>}
      {owner && <p>An import writes its rows at once. It doesn’t wait in Review, because you chose the file.</p>}
      {!owner && <p>You are a viewer. Only an owner can import. You can still ask questions, and keep notes of your own.</p>}
      {owner && <div className="two">
      <form
        onSubmit={(event) => {
          event.preventDefault();
          send({}, false);
        }}
      >
        <label className="field">
          <span>File</span>
          <input type="file" onChange={(e) => {
            setFile(e.target.files?.[0] ?? null);
            startAgain();
          }} />
        </label>
        <Fields fields={importer.fields} values={values} onChange={(next) => {
          setValues(next);
          startAgain();
        }} />
        <button className="main" disabled={busy || !file}>
          {busy ? "Importing…" : "Import"}
        </button>
        {question && <Message note={note} />}
      </form>
      {question ? (
        <Layout
          question={question}
          answers={answers}
          settled={!busy}
          onAnswer={(next) => {
            setAnswers(next);
            send(next, false);
          }}
          onSure={() => send(answers, true)}
        />
      ) : (
      <div className="card">
        <h3 ref={result} tabIndex={-1}>{busy ? "Importing…" : lines.length > 0 ? "What it did" : "Nothing imported yet"}</h3>
        <Message note={note} />
        {lines.length === 0 && !busy && !note && <p>The result shows here.</p>}
        <ul>
          {lines.map((line, index) => (
            <li key={index}>{line}</li>
          ))}
        </ul>
      </div>
      )}
      </div>}
    </section>
  );
}
