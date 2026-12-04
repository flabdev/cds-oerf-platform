import { stateMeta } from "../states.js";

export function StatePill({ state, metadata }) {
  const meta = stateMeta(state, metadata);
  return <span className={`pill tone-${meta.tone}`}>{meta.label}</span>;
}
