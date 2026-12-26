import { useCallback, useEffect, useState } from "react";
import { get, post, type Member, type Outcome, type Session } from "./api";
import { Heading, Message, useAction } from "./shared";

const MAY: Record<string, string> = {
  viewer: "can look and ask, and keep notes of their own",
  owner: "can also approve changes, import files and add people",
};

/** Who uses this household. An owner can add someone. Pressing the button says all that it does, so
 * it asks for the change and approves it, and both are in the record. */
export function People({ owner, onChanged }: { owner: boolean; onChanged: () => void }) {
  const [members, setMembers] = useState<Member[] | null>(null);
  const [name, setName] = useState("");
  const [role, setRole] = useState("viewer");
  const { busy, note, act } = useAction();
  const load = useCallback(async () => {
    setMembers((await get<Session>("/api/session")).members);
  }, []);
  useEffect(() => {
    void act(load);
    // Once: after that, adding someone reloads.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [load]);
  const add = () =>
    act(async () => {
      const { proposal } = await post<{ proposal: string }>("/api/people", { name, role });
      await post<Outcome>(`/api/proposals/${proposal}/approve`); // a refusal throws, with its reason
      const added = name.trim();
      setName("");
      setRole("viewer");
      await load();
      onChanged();
      return `${added} is added. They can pick their name at the top right.`;
    });
  return (
    <section>
      <Heading about="people">Who uses this</Heading>
      <Message note={note} />
      <ul className="lines">
        {members?.map((member) => (
          <li key={member.id}>
            <div>
              <strong>{member.name}</strong>
              <p className="quiet">
                {member.role}: {MAY[member.role]}
              </p>
            </div>
          </li>
        ))}
      </ul>
      {owner && (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            void add();
          }}
        >
          <label className="field">
            <span>Name of the person to add</span>
            <input value={name} required maxLength={60} autoComplete="off" onChange={(e) => setName(e.target.value)} />
          </label>
          <fieldset className="field">
            <legend>What they may do</legend>
            {Object.entries(MAY).map(([one, may]) => (
              <label key={one} className="tick">
                <input type="radio" name="role" checked={role === one} onChange={() => setRole(one)} />
                <span>
                  {one === "viewer" ? "Viewer" : "Owner"}: {may}
                </span>
              </label>
            ))}
          </fieldset>
          <button className="main" disabled={busy || name.trim() === ""}>
            Add this person
          </button>
          <p className="quiet">This is not a login. Anyone at this computer can pick any name.</p>
        </form>
      )}
    </section>
  );
}
