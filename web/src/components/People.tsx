import { useState } from "react";
import { Icon } from "./Icon";
import { RailSection } from "./Bits";

export interface Person { name: string; role?: string | null; photo?: string | null }

function Face({ p }: { p: Person }) {
  const [bad, setBad] = useState(false);
  const initials = p.name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]).join("").toUpperCase();
  return (
    <div className="face">
      <div className="face-photo">{p.photo && !bad ? <img src={p.photo} alt="" loading="lazy" decoding="async" onError={() => setBad(true)} /> : <span aria-hidden="true">{initials || <Icon name="info" />}</span>}</div>
      <b className="ellipsis">{p.name}</b>
      {p.role && <span className="ellipsis faint">{p.role}</span>}
    </div>
  );
}

/** The cast, as portraits on a rail. */
export function People({ title = "Cast", of }: { title?: string; of: Person[] }) {
  if (!of.length) return null;
  return <RailSection title={title} kind="faces">{of.map((p, i) => <Face key={p.name + i} p={p} />)}</RailSection>;
}
