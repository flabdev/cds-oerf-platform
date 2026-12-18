import assert from "node:assert/strict";
import test from "node:test";

import { buildDesk as buildDeskWithMetadata, heroNote, temperaturePlot } from "./deskView.js";
import { stageProgress as stageProgressWithMetadata, stateMeta as stateMetaWithMetadata, visibleActions } from "./states.js";

const COLD_CHAIN_DESK = {
  stages: [
    { id: "detect", label: "Detect" },
    { id: "understand", label: "Understand" },
    { id: "assess", label: "Assess" },
    { id: "coordinate", label: "Coordinate" },
    { id: "act", label: "Act" },
    { id: "verify", label: "Verify" },
    { id: "close", label: "Close" },
  ],
  states: {
    OPEN: { label: "Open", tone: "neutral", stage: "detect" },
    DIAGNOSING: { label: "Diagnosing", tone: "info", stage: "understand" },
    ASSESSING: { label: "Assessing", tone: "info", stage: "assess" },
    AWAITING_APPROVAL: { label: "Awaiting approval", tone: "info", stage: "assess" },
    SECURING_FACILITY: { label: "Securing facility", tone: "info", stage: "coordinate" },
    IN_TRANSIT: { label: "In transit", tone: "amber", stage: "act" },
    VERIFYING: { label: "Verifying", tone: "amber", stage: "verify" },
    CONTAINED: { label: "Contained", tone: "green", stage: "verify" },
    REOPENED: { label: "Reopened", tone: "amber", stage: "verify" },
    AWAITING_DISPOSITION: { label: "Awaiting disposition", tone: "amber", stage: "close" },
    CLOSED: { label: "Closed", tone: "green", stage: "close" },
    ESCALATED: { label: "Escalated", tone: "red", stage: null },
    CANCELLED: { label: "Cancelled", tone: "grey", stage: null },
  },
};

function buildDesk(item, at = now, metadata = COLD_CHAIN_DESK) {
  return buildDeskWithMetadata(item, at, metadata);
}

function stageProgress(item, metadata = COLD_CHAIN_DESK) {
  return stageProgressWithMetadata(item, metadata);
}

function stateMeta(value, metadata = COLD_CHAIN_DESK) {
  return stateMetaWithMetadata(value, metadata);
}

const now = Date.parse("2026-10-28T14:12:00Z");

test("cancelled is grey, never green, and freezes at the last reached stage", () => {
  assert.equal(stateMeta("CANCELLED").tone, "grey");
  assert.notEqual(stateMeta("CANCELLED").tone, "green");
  assert.equal(stateMeta("CLOSED").tone, "green");
  assert.equal(stateMeta("ESCALATED").tone, "red");
  assert.equal(stateMeta("OPEN").tone, "neutral");
  assert.equal(stateMeta("IN_TRANSIT").tone, "amber");
  const item = {
    state: "CANCELLED",
    shipment_id: "PH-2841",
    opened_at: "2026-10-28T13:40:00Z",
    timeline: [
      { at: "2026-10-28T13:50:00Z", from_state: "SECURING_FACILITY", to_state: "IN_TRANSIT" },
      { at: "2026-10-28T14:00:00Z", from_state: "IN_TRANSIT", to_state: "CANCELLED" },
    ],
  };
  const progress = stageProgress(item);
  assert.equal(progress.banner, "Cancelled at Act");
  assert.equal(progress.stages.find((stage) => stage.id === "act").status, "cancelled");
  assert.equal(progress.stages.find((stage) => stage.id === "verify").status, "future");
  assert.equal(progress.stages.filter((stage) => stage.status === "done").length, 4);
  const desk = buildDesk(item, now);
  assert.equal(desk.actions.pick, false);
  assert.equal(desk.actions.confirm, false);
  assert.equal(desk.actions.cancel, false);
  assert.match(desk.terminalLabel, /^Cancelled at \d{2}:\d{2} .+/);
  assert.equal(desk.feed.some((entry) => /whatsapp/i.test(entry.text)), false);
});

test("actions follow the state, and escalation freezes on the timeline", () => {
  assert.deepEqual(visibleActions({ state: "ASSESSING", engagement_id: "ENG-1", engagement_status: "WAITING" }), {
    pick: true,
    confirm: false,
    cancel: true,
    qa: false,
  });
  assert.equal(visibleActions({ state: "AWAITING_DISPOSITION", qa_review_pending: true }).qa, true);
  assert.equal(visibleActions({ state: "CLOSED", qa_review_pending: true }).qa, false);
  assert.equal(visibleActions({ state: "AWAITING_DISPOSITION" }).qa, false);
  assert.equal(visibleActions({ state: "IN_TRANSIT", engagement_id: "ENG-1", engagement_status: "WAITING" }).confirm, true);
  assert.equal(visibleActions({ state: "IN_TRANSIT", engagement_id: "ENG-1", engagement_status: "ANSWERED" }).confirm, false);
  assert.equal(visibleActions({ state: "VERIFYING" }).confirm, false);
  assert.equal(visibleActions({ state: "CLOSED" }).cancel, false);
  const progress = stageProgress({
    state: "ESCALATED",
    timeline: [
      { at: "2026-10-28T13:00:00Z", from_state: "ASSESSING", to_state: "SECURING_FACILITY" },
      { at: "2026-10-28T13:05:00Z", from_state: "SECURING_FACILITY", to_state: "ESCALATED" },
    ],
  });
  assert.equal(progress.banner, "Escalated at Coordinate");
  assert.equal(progress.stages.find((stage) => stage.id === "coordinate").status, "escalated");
});

test("stage labels and state stages come from desk metadata", () => {
  const metadata = {
      stages: [{ id: "detect", label: "Notice" }, { id: "resolve", label: "Resolve" }],
      states: { ASSESSING: { label: "Evaluating", tone: "info", stage: "resolve" } },
  };
  assert.equal(stateMeta("ASSESSING", metadata).label, "Evaluating");
  assert.equal(stageProgress({ state: "ASSESSING" }, metadata).activeLabel, "Resolve");
});

test("the chart draws the band, the upper limit, and red points above it", () => {
  assert.equal(temperaturePlot([], [2, 8]).empty, true);
  const plot = temperaturePlot([
    { ts: "2026-10-28T13:00:00Z", temperature_c: 7.4 },
    { ts: "2026-10-28T13:10:00Z", temperature_c: 9.1 },
  ], [2, 8], { openedAt: "2026-10-28T12:58:00Z" }, now);
  assert.equal(plot.yLabel, "°C");
  assert.equal(plot.yMin, 1);
  assert.equal(plot.yMax, 10.1);
  assert.deepEqual(plot.ticks.map((tick) => tick.label), ["2", "4", "6", "8", "10"]);
  assert.equal(plot.points[0].hot, false);
  assert.equal(plot.points[1].hot, true);
  assert.ok(plot.band);
  assert.ok(plot.threshold);
  assert.equal(plot.markers[0].label, "Opened");
  assert.equal(plot.line.split(" ").length, 2);
});

test("temperature display follows tenant unit metadata", () => {
  const item = {
    state: "ASSESSING",
    range_c: [2, 8],
    readings: [{ ts: "2026-10-28T14:00:00Z", temperature_c: 9 }],
  };
  const desk = buildDesk(item, now, { ...COLD_CHAIN_DESK, units: { temperature: "°F" } });
  assert.equal(desk.rangeLabel, "35.6–46.4 °F");
  assert.equal(desk.kpis.temperature.value, "48.2 °F");
  assert.equal(desk.chart.yLabel, "°F");
  assert.equal(desk.chart.points[0].title.includes("48.2 °F"), true);
  assert.equal(desk.chart.points[0].hot, true);
});

test("diagnosing with no assessment waits for the driver's answer", () => {
  const now = Date.parse("2026-10-28T14:00:00Z");
  const waiting = buildDesk({ state: "DIAGNOSING", shipment_id: "PH-2841" }, now);
  assert.equal(waiting.options.length, 0);
  assert.equal(waiting.recommendationLabel, "Waiting for the driver's answer");
  const later = buildDesk({ state: "ASSESSING", shipment_id: "PH-2841" }, now);
  assert.equal(later.recommendationLabel, "");
});

test("options keep the rules order and name continue without inventing a facility", () => {
  const desk = buildDesk({
    state: "ASSESSING",
    product_profile_id: "PP-2-8-45",
    config_snapshot: {
      product_profiles: [{ id: "PP-2-8-45", name: "Biologic 2-8", excursion_allowance_min: 45, range_c: [2, 8] }],
    },
    range_c: [2, 8],
    allowance_remaining: 33,
    recommendation: { recommended_option: "FAC-A" },
    options: [
      { id: "FAC-B", spare_minutes: 9, projected_minutes: 36, feasible: false },
      { id: "continue", spare_minutes: 41, projected_minutes: 4, feasible: true },
      { id: "FAC-A", spare_minutes: 24, projected_minutes: 21, feasible: true },
    ],
    readings: [{ ts: "2026-10-28T14:00:00Z", temperature_c: 8.4 }],
  }, now);
  assert.deepEqual(desk.options.map((option) => option.id), ["continue", "FAC-A", "FAC-B"]);
  assert.equal(desk.options[0].name, "Continue to destination");
  assert.equal(desk.options[2].name, "FAC-B");
  assert.equal(desk.options[2].feasible, false);
  assert.equal(desk.options.find((option) => option.id === "FAC-A").recommended, true);
  assert.equal(desk.profileName, "Biologic 2-8");
  assert.equal(desk.kpis.temperature.value, "8.4 °C");
  assert.equal(desk.kpis.temperature.hot, true);
  assert.equal(desk.driverName, "");
  assert.equal(buildDesk({ driver_label: "Driver A" }, now).driverName, "Driver A");
  assert.equal(buildDesk({ driver_label: "+15550100001" }, now).driverName, "");
  assert.equal(desk.kpis.evidence.value, "None");
  assert.equal(buildDesk({ evidence: { fault_codes: ["E17"] } }, now).kpis.evidence.value, "E17");
  assert.equal(buildDesk({
    evidence: { fault_codes: ["E17", "AL02"], labels: { E17: "compressor fault" } },
  }, now).kpis.evidence.value, "E17 — compressor fault, AL02");
  assert.equal(buildDesk({
    evidence: { photos: ["shot.jpg"], fault_codes: ["E17"] },
  }, now).kpis.evidence.value, "1 photo");
  assert.match(desk.kpis.allowance.value, /33\.0 \/ 45\.0 min left/);
  assert.equal(desk.kpis.allowance.estimated, true);
  assert.equal(desk.kpis.allowance.remaining, 33);
  assert.equal(desk.kpis.allowance.total, 45);
  assert.equal(desk.kpis.allowance.level, "steady");
  assert.equal(desk.feed.some((entry) => entry.text.startsWith("Rules recommended FAC-A")), true);
});

test("allowance remaining ticks with the clock and stops at zero", () => {
  const item = {
    product_profile_id: "PP-2-8-45",
    config_snapshot: { product_profiles: [{ id: "PP-2-8-45", excursion_allowance_min: 45, range_c: [2, 8] }] },
    range_c: [2, 8],
    allowance_remaining: 40,
    readings: [{ ts: "2026-10-28T14:00:00Z", temperature_c: 9.1 }],
    options: [
      { id: "FAC-A", spare_minutes: 12, projected_minutes: 33, feasible: true },
      { id: "FAC-B", spare_minutes: 2, projected_minutes: 43, feasible: true },
    ],
  };
  const ten = buildDesk(item, Date.parse("2026-10-28T14:10:00Z"));
  assert.equal(ten.kpis.allowance.remaining, 35);
  assert.equal(ten.kpis.above.value, "10 min");
  assert.equal(ten.options.find((option) => option.id === "FAC-A").feasible, true);
  const forty = buildDesk(item, Date.parse("2026-10-28T14:40:00Z"));
  assert.equal(forty.kpis.allowance.remaining, 5);
  assert.equal(forty.options.find((option) => option.id === "FAC-B").feasible, false);
  assert.match(forty.options.find((option) => option.id === "FAC-B").reason, /45/);
  const spent = buildDesk(item, Date.parse("2026-10-28T15:00:00Z"));
  assert.equal(spent.kpis.allowance.remaining, 0);
  assert.equal(spent.kpis.allowance.level, "spent");
  assert.equal(spent.options.every((option) => option.feasible === false), true);
  const contained = {
    ...item,
    state: "CONTAINED",
    timeline: [{ at: "2026-10-28T14:10:00Z", from_state: "VERIFYING", to_state: "CONTAINED" }],
  };
  const stillOpen = buildDesk(contained, Date.parse("2026-10-28T14:20:00Z"));
  assert.equal(stillOpen.kpis.allowance.remaining, 25);
  assert.notEqual(stillOpen.kpis.allowance.remaining, 35);
  const closed = buildDesk({
    ...item,
    state: "CLOSED",
    timeline: [{ at: "2026-10-28T14:10:00Z", from_state: "CONTAINED", to_state: "CLOSED" }],
  }, Date.parse("2026-10-28T14:20:00Z"));
  assert.equal(closed.kpis.allowance.remaining, 35);
});

test("repeated diagnosing events collapse to one activity line", () => {
  const desk = buildDesk({
    opened_at: "2026-10-28T13:50:00Z",
    timeline: [
      { at: "2026-10-28T13:51:00Z", from_state: "OPEN", to_state: "DIAGNOSING" },
      { at: "2026-10-28T13:51:20Z", from_state: "DIAGNOSING", to_state: "DIAGNOSING" },
      { at: "2026-10-28T13:51:40Z", from_state: "OPEN", to_state: "DIAGNOSING" },
      { at: "2026-10-28T13:52:00Z", from_state: "DIAGNOSING", to_state: "ASSESSING" },
    ],
  }, now);
  const states = desk.feed.filter((entry) => entry.kind === "state").map((entry) => entry.text);
  assert.deepEqual(states, [
    "Incident opened",
    "Open → Diagnosing",
    "Diagnosing → Assessing",
  ]);
});

test("the allowance level warms at a third left and when it is used up", () => {
  const profile = {
    product_profile_id: "PP-2-8-45",
    config_snapshot: { product_profiles: [{ id: "PP-2-8-45", excursion_allowance_min: 45, range_c: [2, 8] }] },
  };
  assert.equal(buildDesk({ ...profile, allowance_remaining: 15 }, now).kpis.allowance.level, "low");
  assert.equal(buildDesk({ ...profile, allowance_remaining: 0 }, now).kpis.allowance.level, "spent");
  assert.equal(buildDesk({ ...profile, allowance_remaining: 0 }, now).kpis.allowance.ratio, 0);
  assert.equal(buildDesk({}, now).kpis.allowance.level, "unknown");
});

test("the allowance note follows the action on screen", () => {
  const profile = {
    product_profile_id: "PP-2-8-45",
    config_snapshot: { product_profiles: [{ id: "PP-2-8-45", excursion_allowance_min: 45, range_c: [2, 8] }] },
  };
  const waiting = { engagement_id: "ENG-1", engagement_status: "WAITING" };
  const transit = buildDesk({ ...profile, ...waiting, state: "IN_TRANSIT", allowance_remaining: 33 }, now);
  assert.equal(transit.kpis.allowance.level, "steady");
  assert.equal(heroNote(transit), "Inside the allowance. Confirm the transfer.");
  const assessing = buildDesk({ ...profile, state: "ASSESSING", allowance_remaining: 33 }, now);
  assert.equal(heroNote(assessing), "Inside the allowance. Choose where the shipment goes before it runs out.");
  const open = buildDesk({ ...profile, state: "OPEN", allowance_remaining: 33 }, now);
  assert.equal(heroNote(open), "Inside the allowance.");
  const lowTransit = buildDesk({ ...profile, ...waiting, state: "IN_TRANSIT", allowance_remaining: 10 }, now);
  assert.equal(lowTransit.kpis.allowance.level, "low");
  assert.equal(heroNote(lowTransit), "Allowance is running low. Confirm the transfer.");
  const spent = buildDesk({ ...profile, state: "ASSESSING", allowance_remaining: 0 }, now);
  assert.equal(heroNote(spent), "Allowance is used up. The product is outside its excursion limit.");
  const cancelled = buildDesk({
    ...profile,
    state: "CANCELLED",
    allowance_remaining: 33,
    opened_at: "2026-10-28T13:40:00Z",
    timeline: [{ at: "2026-10-28T14:00:00Z", from_state: "IN_TRANSIT", to_state: "CANCELLED" }],
  }, now);
  assert.match(heroNote(cancelled), /^Cancelled at /);
});
