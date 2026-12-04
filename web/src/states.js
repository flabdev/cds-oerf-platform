/** Workflow stage/status labels come from the active domain pack. */

const PICK_STATES = new Set(["ASSESSING", "AWAITING_APPROVAL", "SECURING_FACILITY"]);
const CONFIRM_STATES = new Set(["IN_TRANSIT", "VERIFYING"]);

export function incidentState(value) {
  return String(value || "").trim().toUpperCase();
}

export function stateMeta(value, metadata) {
  const name = incidentState(value);
  const configured = metadata?.states?.[name];
  return {
    label: configured?.label || name || "Unknown",
    tone: configured?.tone || "neutral",
    stage: configured?.stage || null,
  };
}

export function readTransitions(item) {
  if (Array.isArray(item?.transitions) && item.transitions.length) {
    return item.transitions.map(normalizeTransition).filter(Boolean);
  }
  if (!Array.isArray(item?.timeline)) {
    return [];
  }
  return item.timeline.map(parseTimelineEntry).filter(Boolean);
}

export function stageProgress(item, metadata) {
  const stages = Array.isArray(metadata?.stages) ? metadata.stages : [];
  const stageIndexById = new Map(stages.map((stage, index) => [stage.id, index]));
  const name = incidentState(item?.state);
  const meta = stateMeta(name, metadata);
  const frozen = name === "CANCELLED" || name === "ESCALATED" ? name : "";
  const fromTimeline = reachedIndex(readTransitions(item), metadata, stageIndexById);
  const fromState = meta.stage ? stageIndexById.get(meta.stage) : -1;
  const index = frozen ? fromTimeline : (fromState >= 0 ? fromState : fromTimeline);
  const marker = frozen === "CANCELLED" ? "cancelled" : frozen === "ESCALATED" ? "escalated" : "current";
  const progressStages = stages.map((stage, stageIndex) => ({
    id: stage.id,
    label: stage.label,
    status: statusAt(stageIndex, index, marker),
  }));
  const here = index >= 0 ? stages[index].label : "";
  let banner = "";
  if (frozen === "CANCELLED") {
    banner = here ? `Cancelled at ${here}` : "Cancelled";
  } else if (frozen === "ESCALATED") {
    banner = here ? `Escalated at ${here}` : "Escalated";
  }
  return { stages: progressStages, banner, activeLabel: here };
}

export function visibleActions(item) {
  const name = incidentState(item?.state);
  if (name === "CLOSED" || name === "CANCELLED" || !name) {
    return { pick: false, confirm: false, cancel: false, qa: false };
  }
  const engagement = typeof item?.engagement_id === "string" && item.engagement_id.trim()
    ? item.engagement_id.trim()
    : "";
  const status = incidentState(item?.engagement_status);
  const waiting = Boolean(engagement) && (status === "" || status === "WAITING");
  return {
    pick: PICK_STATES.has(name),
    confirm: CONFIRM_STATES.has(name) && waiting,
    cancel: true,
    qa: item?.qa_review_pending === true,
  };
}

function reachedIndex(transitions, metadata, stageIndexById) {
  let reached = -1;
  for (const entry of transitions) {
    reached = Math.max(
      reached,
      stageIndex(entry?.from_state, metadata, stageIndexById),
      stageIndex(entry?.to_state, metadata, stageIndexById),
    );
  }
  return reached;
}

function stageIndex(value, metadata, stageIndexById) {
  const stage = stateMeta(value, metadata).stage;
  return stage ? (stageIndexById.get(stage) ?? -1) : -1;
}

function statusAt(stageIndex, current, marker) {
  if (current < 0) {
    return "future";
  }
  if (stageIndex < current) {
    return "done";
  }
  if (stageIndex === current) {
    return marker;
  }
  return "future";
}

function normalizeTransition(entry) {
  if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
    return null;
  }
  const from = text(entry.from_state);
  const to = text(entry.to_state) || text(entry.state);
  if (!from && !to) {
    return null;
  }
  return { at: text(entry.at), from_state: from, to_state: to };
}

function parseTimelineEntry(entry) {
  const structured = normalizeTransition(entry);
  if (structured) {
    return structured;
  }
  if (typeof entry !== "string") {
    return null;
  }
  const arrow = entry.match(/(\d{2}:\d{2})?\s*([A-Za-z_]+)?\s*→\s*([A-Za-z_]+)/);
  if (arrow) {
    return {
      at: arrow[1] || "",
      from_state: arrow[2] ? arrow[2].toUpperCase() : "",
      to_state: arrow[3].toUpperCase(),
    };
  }
  const words = entry.match(/(\d{2}:\d{2})\s+([A-Za-z_]+)/);
  if (!words) {
    return null;
  }
  const token = words[2].toUpperCase();
  return {
    at: words[1],
    from_state: "",
    to_state: token === "OPENED" ? "OPEN" : token,
  };
}

function text(value) {
  return typeof value === "string" ? value.trim() : "";
}
