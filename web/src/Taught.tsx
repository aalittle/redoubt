import { useCallback, useEffect, useState } from "react";
import { get, post, type AgentShown, type Pack } from "./api";
import { Fields, filled, Heading, Message, useAction } from "./shared";

type One = AgentShown["taught"][number];

/** What a person approved for the agent to go by, each with the way to take it back. It only asks:
 * the change waits for approval like any other. */
export function TaughtList({
  taught,
  owner,
  busy,
  asked,
  onAsked,
  change,
  onReview,
}: {
  taught: One[];
  owner: boolean;
  busy: boolean;
  asked: ReadonlySet<string>; // what a change now waits for
  onAsked: (key: string, proposal: string) => void;
  change: (work: () => Promise<string>) => void;
  onReview: () => void;
}) {
  const groups: { under: string; items: One[] }[] = [];
  for (const one of taught) {
    const last = groups[groups.length - 1];
    if (last && last.under === one.under) last.items.push(one);
    else groups.push({ under: one.under, items: [one] });
  }
  return (
    <>
      {taught.length === 0 && <p>Nothing yet. It suggests a rule when you correct it.</p>}
      {groups.map(({ under, items }) => (
        <div key={under}>
          {under && <h4>{under}</h4>}
          <ul className="lines">
            {items.map((one) => {
              const key = JSON.stringify([one.form, one.values]);
              return (
                <li key={key}>
                  <div>
                    <strong>{one.label}</strong>
                    <p className="quiet">{one.detail}</p>
                  </div>
                  {asked.has(key) ? (
                    <button className="small" onClick={onReview}>
                      Waiting in Review
                    </button>
                  ) : owner && (
                    <button
                      className="small"
                      aria-label={`Remove: ${one.label}`}
                      disabled={busy}
                      onClick={() =>
                        change(async () => {
                          const { proposal } = await post<{ proposal: string }>(`/api/forms/${one.form}`, { values: one.values });
                          onAsked(key, proposal);
                          return "Nothing is removed yet. Approve it in Review.";
                        })
                      }
                    >
                      Remove
                    </button>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      ))}
      {!owner && taught.length > 0 && <p className="quiet">Only an owner can remove one.</p>}
    </>
  );
}

/** It on a paper of its own, with the forms that teach it something new. */
export function Taught({
  pack,
  owner,
  asked,
  onAsked,
  onChanged,
  onReview,
}: {
  pack: Pack;
  owner: boolean;
  asked: ReadonlySet<string>;
  onAsked: (key: string, proposal: string) => void;
  onChanged: () => void;
  onReview: () => void;
}) {
  const [taught, setTaught] = useState<One[] | null>(null);
  const { busy, note, act } = useAction();
  const load = useCallback(async () => setTaught((await get<AgentShown>("/api/agent")).taught), []);
  useEffect(() => {
    void act(load);
    // Once: after that, each change here reloads.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [load]);
  const change = (work: () => Promise<string>) =>
    void act(async () => {
      try {
        return await work();
      } finally {
        await load();
        onChanged();
      }
    });
  return (
    <div className="figures">
      <Heading about="taught">What you taught me</Heading>
      <Message note={note} />
      {taught === null && busy && <p className="quiet">Looking…</p>}
      {taught && (
        <TaughtList
          taught={taught}
          owner={owner}
          busy={busy}
          asked={asked}
          onAsked={onAsked}
          change={change}
          onReview={onReview}
        />
      )}
      {owner && (
        <section>
          <h3>Teach me something</h3>
          <p className="quiet">Each one is only proposed. Approve it in Review.</p>
          <div className="forms">
            {pack.forms.filter((form) => form.fields.length > 0).map((form) => (
              <AddForm key={form.name} form={form} disabled={busy} change={change} />
            ))}
          </div>
        </section>
      )}
    </div>
  );
}

function AddForm({
  form,
  disabled,
  change,
}: {
  form: Pack["forms"][number];
  disabled: boolean;
  change: (work: () => Promise<string>) => void;
}) {
  const [values, setValues] = useState<Record<string, string>>({});
  return (
    <details className="card">
      <summary>{form.title}</summary>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          change(async () => {
            await post(`/api/forms/${form.name}`, { values: filled(form.fields, values) });
            setValues({});
            return "Proposed. It is waiting for approval.";
          });
        }}
      >
        <Fields fields={form.fields} values={values} onChange={setValues} />
        <button disabled={disabled}>Propose</button>
      </form>
    </details>
  );
}
