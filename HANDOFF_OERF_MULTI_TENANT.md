# OERF Multi-Tenant Programme — Carry-Forward Handoff (Vivek's bucket)

**Document owner:** Vivek (flabdev)
**Purpose:** survive chat auto-compression and chat switches. Any fresh chat or agent must be able to pick up
OERF multi-tenant work without re-deriving context.
**Last verified:** 2026-12-06 against live GitHub PR state, CI checks and the tracker workbook.
**Canonical copies of this file:**
- `/Users/fl_lpt-544/PycharmProjects/cds-oerf-platform/HANDOFF_OERF_MULTI_TENANT.md` (IDE checkout)
- `/private/tmp/k20-work/HANDOFF_OERF_MULTI_TENANT.md` (K20 worktree — where the code work happens)

> ### RULE 0 — two mandatory references, every time
> Before planning or implementing **anything**, always consult these two sources and reconcile them with the
> live git/PR state. Do not trust memory, the tracker's Status column, or an old chat.
>
> 1. **Tracker workbook:** `/Users/fl_lpt-544/Downloads/OERF Ananda's Tracker Latest.xlsx`
>    (Google Sheets source: `https://docs.google.com/spreadsheets/d/1lQQaZHKDt7Mzr4KZ_FIhevL3HzctrpKY/edit?gid=456552179#gid=456552179`;
>    importer/backup tooling in `docs/tracker-replacement/`). Sheet **`Work items`** is the authoritative scope.
>    Read `Read me` first for the conventions.
> 2. **Approach document:** `/Users/fl_lpt-544/Downloads/OERF_Multi-Tenant_Platform_Approach.docx`
>    ("OERF as a multi-tenant, domain-agnostic platform", 27 Nov 2026). This is the *what/why* behind items K0–K28.
>    Its decisions are recorded as **ADR-044** in-repo: `docs/adr/ADR-044-domain-packs-and-config-v2.md`.
>
> Also useful and already in-repo: `docs/interfaces.md` (contract; §7 reads, §8 handler map, §12 path ownership),
> `docs/architecture.md`, `docs/adr/ADR-037-stage-aware-deployments.md`.

---

## 1. How to use this document

| If you need to… | Read |
| --- | --- |
| Know exactly what we own and what is left | §4 (our bucket), §6 (backlog) |
| Review K13 completion and remaining work | §7 |
| Recall what K4 / K11 actually shipped and why | §5 |
| Avoid breaking the environment | §8 (cautions), §9 (commands) |
| Understand the target platform design | §3 + the two mandatory references |

---

## 2. Repository, branches, worktrees, stage

```
remote origin : https://github.com/flabdev/cds-oerf-platform.git
default/base  : develop   (feature branches merge into develop; every merge deploys dev)
```

Verified branch/worktree state (2026-12-03):

| Location | Branch | Tip | Notes |
| --- | --- | --- | --- |
| `origin/develop` | `develop` | `1fc12ed` | **PR #116 merge** — current integration target as of 2026-12-04 |
| `/private/tmp/k14-work` | `feature/geo-ranked-resources` | `1fc12ed` + K14 | **K14 worktree.** Base = develop tip. K14 implementation + handoff edits (this file). |
| `/private/tmp/k13-work` | `feature/domain-pack-workflows` | `0eb4b03` (stale; based on pre-merge develop) | K13 PR #115 is merged; local worktree retains handoff edits, do not treat as integration tip |
| `/private/tmp/k11-work` | `feature/k12-generic-measurement-triggers` | `bebedce` | K12 PR #114 merged; local branch is now stale |
| IDE checkout `/Users/fl_lpt-544/PycharmProjects/cds-oerf-platform` | `refactor/domain-from-incident` | `5b3b459` (behind origin) | **Dirty.** Has uncommitted K4-scope edits not on any remote branch (see §5.6, §8) |
| local `develop` | `develop` | `b460865` | Stale; do not work from it. |

- **CDK stage** is mandatory: `-c stage=main` or `-c stage=dev` (`infra/naming.py`). `main` keeps today's physical
  names (`oerf-*`); `dev` inserts `dev` (`oerf-dev-*`). See ADR-037.
- One account (906048429638), one region (us-east-1) for both stages.
- Tests: `pytest -q -m "not aws"` (the `make test` target). Lint: `ruff check .`. Scenario gate: `make demo-check`.
- CI (`.github/workflows/ci.yml`) runs: ruff → pytest (`not aws`) → `make demo-check` → security marker →
  6 × `cdk synth` (main/dev, dashboard, WhatsApp WABA, AgentCore, dev CI role) → web `npm ci/build/check:build`.

---
## 3. The target platform in one screen (from the approach doc + ADR-044)

**Four layers, each owning one kind of change:**
1. **Core platform** (code, identical for every tenant): signal ingest, incident record, the seven-stage workflow
   (Detect → Understand → Assess → Coordinate → Act → Verify → Close), engagement primitives (ask-one, broadcast/roll-call),
   channel router, decision models (rules decide; Jev/LLM advise), desk, audit, reports, tenant lifecycle.
2. **Domain pack** (versioned JSON + ASL + handlers, in-repo under `domains/<domain_id>/`): signal types, trigger rules,
   roles/parties, questions + closed answer sets, decision rules, resource types, message catalog, verify/close criteria,
   report layout, and **its own state machine and step handlers** built from core building blocks.
3. **Tenant configuration** (DynamoDB, versioned): profile, subscribed domains + overrides, contacts, resources with
   locations, channel accounts, cadence, decision-model settings/consent.
4. **Geo rules:** resources by distance; channel order/sender/template language by country.

**Done means:** a new tenant in an existing domain goes live by config + onboarding only; a new domain is a new pack
with **no change to core code**; an outside team can deploy into their own AWS account.

**Workflow decision (ADR-044 §3):** *one state machine per domain pack* (not one generic interpreter).
Cold-chain becomes the `cold_chain_excursion` pack with **no behaviour change**. This is exactly K13.

Cold-chain vs the second domain (approach doc table), useful when building the fire pack later:

| Concern | Cold-chain excursion (built) | Apartment fire alert (config target) |
| --- | --- | --- |
| Signal and trigger | Reefer temperature above range, 2 readings | Smoke/heat detector event, or a manual report |
| Parties | Driver, cold store, ops manager, QA | Residents, building security, facility manager, fire brigade contact |
| Question | Is the unit running? (buttons or free text) | Are you safe? (I'm safe / I need help) |
| Resource choice | Nearest approved cold store within the allowance | Nearest assembly point and fire station |
| Act | Reroute the driver after approval | Broadcast evacuation notice; send help to those who need it |
| Verify and close | Temperature back in range; QA release | Everyone accounted for; alarm cleared; report |

**What configuration cannot solve (approach doc §5):** Meta template approval and messaging limits; per-country channel
registration (India DLT, US 10DLC; RCS/voice availability) taking weeks; life-safety positioning (a fire pack supplements,
never replaces, certified alarms / emergency services); genuinely new calculations still need a small per-domain handler;
Jev is a commercial third party so it ships **off by default, optional per-tenant**; real integrations and in-country
data residency stay simulated / later-phase.

---

## 4. Our bucket — Vivek's tickets (scope of record)

Owners follow Vivek's list where his ticket names one. **The tracker and this table are snapshots** — reconcile with `git`/`gh` before believing either. Verified status below.

### 4.1 Multi-tenant platform track (K-series) — ours

| ID | Item | Wave | Deps | Tracker status | **Verified actual status** |
| --- | --- | --- | --- | --- | --- |
| **K4** | Remove DOMAIN constants | 6 | K3 | Done | **DONE — PR #110 merged 2026-12-02** (see §5.1) |
| **K11** | Generic signal ingest | 7 | K3, K4 | Done | **DONE — PR #112 merged 2026-12-02** (see §5.2) |
| **K12** | Generic trigger evaluator | 7 | K11 | Done | **DONE — PR #114 merged 2026-12-04** (see §5.3) |
| **K13** | Domain-pack workflow deployment | 8 | K4, K5 | Done | **DONE — PR #115 merged 2026-12-04** (desk metadata remains K18) (see §7) |
| K14 | Geo-ranked resources | 8 | K5 | Not started | **IN REVIEW — PR #119 open on `feature/geo-ranked-resources`** (see §5.5) |
| **K16** | Broadcast and roll-call engagement | 8 | K13 | Done | **DONE — PR #116 merged 2026-12-04** (see §5.4) |
| **K17** | Generic report sections | 8 | K13 | Done | **DONE — PR #116 merged 2026-12-04** (see §5.4) |
| **K18** | Generic desk | 8 | K8, K13 | Done | **DONE — PR #118 merged 2026-12-04** (see §5.6) |
| K20 | Second domain: building fire alert | 9 | K11–K16 | Not started | **IN REVIEW — PR #120 open on `feature/domain-building-fire-alert`** (see §5.8) |
| K21 | Multi-tenant test matrix | 9 | K20 | Not started | Not started |
| K23 | Adopter guides | 9 | K20, K22 | Not started | Not started |
| K25 | Public release | 9 | K21, K23, K24 | Not started | Not started |
| K28 | Complete domain-pack runtime routing + reconcile incident API routes | 6 | K4, K13, K20 | Not started | Not started (follow-up to K4) |
| J6 | Jev unavailable path and alarm | — | J5 | Not started | Not started |
| C17 | Acknowledge the driver's "On my way" | — | C13 | Not started | Not started |
| C18 | Immediate re-ask after an unclear reply | — | C9 | Not started | Not started |
| C19 | Report wording for a facility timeout | — | C13 | Not started | Not started |

**Already Done in our bucket (this effort and before):** B2, B3, C0, C1, C2, C3, C4, C6, C7, C8, C9, C13, C15, F3.
(Mudita owns the config/DB items K5–K10, K15, K19, K22, K24; Ananda owns K0–K3, K26, K27.)

### 4.2 Intended delivery order for the K-track

```
K4 done  ─┐
          ├─ K11 done ── K12 done ───────┐
K3 done  ─┘                                      ├─ K20 ── K21 ── K25
K5(Mudita)─┐                                     │        └─ K23 ──┘
           ├─ K13 ─┬─ K16 ───────────────────────┘
           │       ├─ K17
           │       └─ K18 (also needs K8)
           └─ K14
K28 needs K4 + K13 + K20
```

## 5. What we already shipped

### 5.1 K4 — Remove DOMAIN constants (PR #110, merged 2026-12-02T13:05Z)

**Tracker detail (verbatim):** *"Audit F-02, HC-002, 005, 006, 007, 008 (S): ingest, agent context, engagement
lifecycle, evidence policy and AgentCore decision read the domain from the incident or execution input. Read the
domain from `workflow.domain` (not a top-level field). For pre-K3 incidents/executions without a domain, fall back
only when the tenant has exactly one subscription; fail closed otherwise. Remove the unreachable GET/list branches
from `action_handler` (the live REST incident routes remain in dashboard). Remaining domain-pack runtime literals
are explicitly tracked in K28."*

**Branch:** `refactor/domain-from-incident` · **Head:** `5b3b459` ("Thread incident domains through K4 consumers")
· **Merge commit on develop:** `84cbd5e` (PR #110).

**PR #110 summary (from the PR body):**
- Removed hardcoded domain constants from evidence policy, AgentCore decision/context, and engagement-lifecycle consumers.
- Threaded the incident/workflow domain through policy/config resolution, evidence analysis, the classifier payload, and lifecycle config reads.
- Kept cold-chain domain literals only in seed/reset/demo fixtures and legacy fallback paths.
- Added non-cold-chain domain coverage.
- Validation reported: **full suite 1,404 passed, 4 skipped**; targeted 307 passed, 3 skipped; ruff + `git diff --check` pass.

**Files touched by PR #110:** `oerf/platform/agent/agentcore/app.py`, `…/agentcore/decision.py`,
`oerf/platform/agent/context.py`, `oerf/platform/cadence/engagement_lifecycle.py`, `oerf/platform/cadence/interpret.py`,
`oerf/platform/evidence/policy.py`, `oerf/platform/evidence/vision.py`, `scripts/{demo,reset,seed_runtime}.py`,
and 8 unit-test files.

**Contract facts that must not regress:** the domain is read from **`workflow.domain`** on the execution input
(never a top-level field); `EngageDriverDiagnosis`/`EngageFacilityAccept` copy it into the nested
`oerf-engage-party` input as `domain` (`docs/interfaces.md` §8). Domain resolution for ingest comes from
`resolve_domain(tenant, device)` in `oerf/platform/tenancy/registry.py` (device wins; else a single subscription;
else fail closed) — introduced by K3, PR #105/#106.

### 5.2 K11 — Generic signal ingest (PR #112, merged 2026-12-02T16:08Z)

**Tracker detail (verbatim):** *"Audit W-01, HC-001, 035, 044 (M): source/detail-type registry; reading becomes
metric, value, unit, location, time; EventBridge rule built from the registry; `READ#` keeps a generic shape
(`temperature_c` stays as a cold-chain metric)."*

**Branch:** `feature/generic-signal-ingest` (head `45a4d81`, merge on develop `ad8aea2`).

**PR #112 summary (from the PR body):**
- Added a **validated signal registry** for EventBridge identities → generic measurement (`metric, value, unit, location, time`).
- Ingest routes events and **synthesizes EventBridge rules from that same registry**, while preserving the deployed
  `TemperatureReadingRule` logical id (renaming it would delete/recreate the live rule and drop its target).
- Persists generic measurements in incident `READ#` records and debounce first-reading state; retains `temperature_c`
  for existing cold-chain consumers.
- Validation reported: **42 focused tests passed**; `compileall` + `git diff --check` pass.

**Files touched:** `infra/stacks/compute_stack.py`, `oerf/platform/incidents/{debounce,dynamo,repository}.py`,
`oerf/platform/ingest/{handler,signals}.py`, and 4 unit-test files.
**Key module:** `oerf/platform/ingest/signals.py` — `SignalDefinition`, `GenericMeasurement`, `SIGNAL_REGISTRY`,
`signal_for_event()`; the registry is the single source of truth for event routing and metric metadata (CDK rules and
the Lambda guard both read it). Its own docstring notes: *adding a registry entry alone does not make a new signal
executable end to end* — domain-specific interpretation stays in the pack's trigger/evaluation path.

---

Practical sequence for us: **K12 (finish review) → K13 → K16 → K17 → K20 → K21**, with K14/K18/K28 as gap-fillers.
**Do not start K16/K17/K18/K28 before K13**, and do not start K20 work before K13+K16 land.

---
### 5.3 K12 — Generic trigger evaluator (PR #114, merged 2026-12-04)

**Tracker detail (verbatim):** *"Audit W-03, HC-013, 014, 022, 023 (M): conditions above, below, outside range,
equals, boolean, count in window; reason codes from config. Done when a non-temperature metric opens an incident in tests."*

**Branch:** `feature/k12-generic-measurement-triggers`; PR #114 merged 2026-12-04. Python and Web CI passed. PR title: *"K12: Generic scalar measurement triggers"*.

**PR #114 summary (from the PR body):**
- Validated generic scalar measurement triggers keyed by metric; existing temperature flow unchanged.
- Threshold operators incl. `outside_range`, reason-code validation, per-metric configurable debounce windows.
- Non-temperature signals routed through device, tenant, shipment and domain resolution; incidents created and
  normalized measurement readings persisted.
- Extended domain schemas/defaults (`domains/cold_chain_excursion/{defaults,domain_schema,schema}.json`).
- Validation reported: **70 targeted rules/ingest/incidents/tenancy tests passed**; `tests/unit/test_compute_stack.py`
  exceeded the local wait limit when run.

**Files touched:** `oerf/platform/rules/trigger.py` (+54/‑), `oerf/platform/ingest/handler.py` (+143),
`oerf/platform/ingest/signals.py`, `oerf/platform/incidents/{debounce,dynamo,repository}.py`,
`oerf/platform/tenancy/config_resolver.py` (+66), 3 domain JSON files, 7 test files.

**Result:** PR #114 merged 2026-12-04; K12 is Done. The tracker Branch column previously named `feature/generic-trigger-evaluator`; the actual branch was `feature/k12-generic-measurement-triggers`.

### 5.4 K16/K17 — Broadcast validation and pack-defined reports (PR #116, merged 2026-12-04T09:53Z)

**Branch:** `feature/k16-k17-platform`; merge commit `1fc12ed60914ca679fe864218cda70f67ce45392`.
**CI:** Python and Web checks passed.

- **K16:** validates the entire broadcast recipient list before sending; sends each recipient via the existing deduped path with recipient-scoped keys. Roll-call state/store is tenant/incident/broadcast scoped; validation covers duplicate/blank recipients and naive deadlines, with reminder and one-shot timeout escalation tracking. Router handles `EngagementBroadcast` and returns sent/simulated/skipped/failed counts and `sent`/`partial` status.
- **K17:** reads and validates report section layouts from `report.sections` in the domain pack, preserving cold-chain defaults. Generic sections escape and filter PII; signal charts support generic measurements and legacy temperature rows. Private-field filtering normalizes snake/camel/nested forms.
- `docs/interfaces.md` v1.70 documents the event/result contract and pack-defined report sections. PR validation: `ruff check .`; touched suites `tests/unit/channels`, `tests/unit/report`, `tests/unit/inbound` — 276 passed. Full suite was not run locally; CI was the merge arbiter.

### 5.5 K14 — Geo-ranked resources (IN REVIEW, `feature/geo-ranked-resources`)

**Tracker detail (verbatim):** *"Audit G-02, HC-017, 047, 048, 073 (M): `RESOURCE#{type}#{id}` with lat/lon, roles,
capacity; ranking by distance, optional Amazon Location travel time, ranking model chosen by the pack (cold-chain
keeps drive_min and allowance maths)."* Depends on K5 (done). Branch `feature/geo-ranked-resources`.

**What it adds (no core-code change to add a resource type):**
- `oerf/platform/tenancy/resources.py` — `ResourceCatalog` (`Memory`/`Dynamo`). Reads `RESOURCE#{type}#{id}` **and**
  legacy `FACILITY#{id}` rows; `normalize_resource` maps a legacy facility onto the generic shape (type `facility`,
  keeps `facility_id`, `drive_min`, `approved`, `emergency_fee_usd`, `contact_id`). Decodes `lat`/`lon`/`roles`/capacity.
- `oerf/platform/rules/geo.py` — `haversine_km`, `GeoPoint`, `rank_by_distance` (nearest-first, optional radius/limit,
  tie-break on id). Cold-chain `rank_options` is untouched.
- `oerf/platform/workflow/resources.py` — pack loader for `pack.json` `resources` block (`types`, `ranking` model:
  `distance` | `allowance_projection`). Missing block → cold-chain default (one `facility` type, `allowance_projection`).
  Re-exported from `oerf/platform/workflow/__init__.py`.
- Wiring: `StepDependencies.resources`; `runtime.py` builds `DynamoResourceCatalog`; `Diagnose` uses the pack's first
  declared type and ranking model (distance ranking needs the trigger `latitude`/`longitude`), falling back to the
  legacy facility catalog.
- `domains/cold_chain_excursion/pack.json` declares its `resources` block explicitly (same behaviour).
- Tests: `tests/unit/tenancy/test_resources.py`, `tests/unit/rules/test_geo.py`,
  `tests/unit/workflow/test_pack_resources.py` (incl. a synthetic distance-ranked second pack),
  `tests/unit/agent/test_diagnose_resources.py`.
- Docs: `docs/interfaces.md` entry + `docs/change-requests/2026-12-04-k14-geo-ranked-resources.md`.

**Cold-chain parity:** candidates and order are unchanged; `Assess` still calls `rank_options`. Full suite:
**1508 passed, 1 skipped** (`pytest -q -m "not aws"`), `ruff check .` clean.

**Status:** PR #119 open against `develop`; Python + Web CI green. Rebased onto `develop` after K18 (PR #118) merged. Not yet merged.

**Scope boundary — what K14 does NOT finish (so it is not mistaken for done):**
- K14 makes the *selection* generic (catalog + distance ranking + pack ranking model). It does **not** make
  `Assess` domain-generic. `Assess` still applies the cold-chain allowance/drive-time projection
  (`rank_options`) to whatever `Diagnose` produced. A non-cold-chain domain that needs different maths ships a
  small per-domain handler — that is by design (ADR-044 §5, approach doc §5), not a K14 gap.
- **K20 "Second domain: building fire alert"** is where assembly point / fire station selection and its workflow
  are built on top of K14, and **K21 "Multi-tenant test matrix"** is where it is verified. K14 alone does not
  prove a second domain end to end.

**Open coordination:** resolved for now. K18 merged as `docs/interfaces.md` **v1.71**; K14 renumbered to **v1.72** on rebase. PR #117 (`decision_model`/`QUESTION#`) still claims v1.71 and must renumber when it rebases. The K14 change request notes this.

### 5.6 IMPORTANT — uncommitted K4-scope work in the IDE checkout (not on any remote)

The IDE checkout `/Users/fl_lpt-544/PycharmProjects/cds-oerf-platform` (branch `refactor/domain-from-incident`,
`5b3b459`) has **uncommitted, local-only** edits that are **not present on `origin/develop` nor
`origin/refactor/domain-from-incident`** (verified with `git log --all -S`):

- `oerf/platform/api/action_handler.py` — rewritten to a **no-route placeholder** (docstring says
  *"HTTP API placeholder. The deployed HTTP API has no routes … F8 removes it."*), dead GET/list branches deleted.
- `oerf/platform/tenancy/config_resolver.py` + `tenancy/__init__.py` — new `single_subscribed_domain(tenant_id, repository)`
  helper (fail-closed fallback when the incident has no domain and the tenant has exactly one subscription).
- `oerf/platform/agent/context.py`, `cadence/{interpret,engagement_lifecycle}.py`, `evidence/policy.py` — consume the
  fail-closed fallback instead of `"cold_chain_excursion"`.
- `oerf/platform/ingest/handler.py`, `infra/stacks/compute_stack.py`, and several unit tests.
- Also untracked here: a **stale/divergent** `oerf/platform/ingest/signals.py` (an older, reduced copy — the real one
  is on `origin/develop`), plus many unrelated local files:
  `backups/  cache/  plugins/  projects/  .claude/  settings.json  history.jsonl  task_exports/*  docs/requests/*`
  `docs/tracker-replacement/  OERF_Spec.html` …

**Decision needed (do not silently absorb into K13):** these uncommitted changes are either (a) a K4 follow-up,
(b) part of **K28** (which explicitly owns action_handler route reconciliation and the remaining fail-closed
fallback), or (c) to be discarded. Agree with the user before touching that checkout. **Never `git reset`/`clean` it.**

---

### 5.7 K18 — Generic desk (`feature/generic-desk`, PR #118 merged 2026-12-04)

**Tracker detail (verbatim):** *"Audit C-04, HC-051–053/055/088: labels, units, stage names and settings schema from the
pack; remove `PH-2841`/`FAC-A` fixtures and the 2–8 °C copy from the bundle; schema-driven settings forms."*

**What shipped:**
- Pack `desk` block (labels + units) added: `domains/cold_chain_excursion/pack.json`. Stage/status label+tone+stage are
  not duplicated there — the desk endpoint reads them from the K13 workflow registry.
- New tenant-scoped `GET /desk/metadata` (`oerf/platform/api/dashboard.py` `_desk_metadata` + `_desk_contract`; route in
  `infra/stacks/api_stack.py`). Resolves claim-tenant domains → pack, schema, effective settings, and the desk
  label/unit/stage/status contract. `services_from_env` now also builds the Dynamo config repository + publisher.
- Web reads it: `web/src/session.js` `loadDeskMetadata` (+ `publishDomainConfig` generalized off the cold-chain
  literal), `web/src/live.jsx` loads incidents and metadata together and clears metadata on sign-out.
- `web/src/states.js` no longer bundles stage/state tables — `stateMeta`/`stageProgress` render entirely from the pack
  metadata. `StatePill` passes the metadata through. The `PH-2841`/`FAC-A` fixtures and the 2–8 °C copy are gone from
  `App.jsx`; desk chrome (nav, search, empty states, brand) reads pack labels with neutral fallbacks.
- Units: `displayTemperature`/`formatTemperature`/`formatLimit` are unit-aware (°C/°F/K); `buildDesk`/`temperaturePlot`
  convert values and the range band for display while keeping Celsius as the wire format.
- Settings: new `web/src/components/SchemaForm.jsx` renders a schema-driven form beside the advanced JSON editor.

**Tests:** `web/src/deskView.test.js`, `format.test.js`, `session.test.js` cover unit-aware display and the metadata
endpoint; `tests/unit/api/test_dashboard.py` covers the tenant-scoped metadata contract. Verified green:
`npm test` (67), `node scripts/check-no-stage-values.mjs` (0), `pytest -q -m "not aws"` (1487 passed, 1 skipped).

**Remaining/watch:** K28 still owns the platform-runtime cold-chain literals (`agent/runtime.py`, cadence schema,
engagement messages). K18 changes the desk wire shape, so `docs/interfaces.md` §7.1 (owned by Ananda) should be
reconciled before merge.

---

### 5.8 K20 — Second domain: building fire alert (IN PROGRESS, `feature/domain-building-fire-alert`)

**Tracker detail (verbatim):** *"Audit D-01 (L): pack `building_fire_alert` (schema, defaults, ASL, handlers,
questions, messages, report), simulator events, tenant `t3`, WhatsApp templates submitted to Meta. Done when
detector event → broadcast → roll-call → closed runs with no change to core code."* Depends K11–K16 (all done).

**Circular dependency with K28 (found 2026-12-06).** "No change to core code" is not reachable today: ingest
started a **single** `STATE_MACHINE_ARN`, `as_cold_chain` was the **only** config adapter, and `HANDLERS`/`PHASES`/
`TRANSITIONS` were **one** global cold-chain map. Those literals are what **K28** owns, and K28's deps include K20.
K20 therefore includes the minimal per-domain routing it needs; the rest of K28 (cadence schemas, engagement
messages, `action_handler` routes) stays open.

**What it adds:**
- `domains/building_fire_alert/` — `pack.json` (distance-ranked `assembly_point`/`fire_station`), `workflow.json`
  (slug `building-fire`, `Fire*` steps), `domain_schema.json`, `defaults.json`, `cadence.json`+`cadence_schema.json`,
  `messages.json`, `statemachine.asl.json`, `engage_party.asl.json`, `steps/fire_*.py`.
- `oerf/platform/fire/` — `states.py` (fire transition graph + step positions), `config.py` (`as_fire`),
  `handlers.py` (15 `Fire*` handlers).
- Core extended **additively** (cold chain unchanged): per-domain transition graph (`transitions_for`), fire step
  positions/stages merged into the shared maps, `Fire*` step names in the envelope, `fire_*` runtime phases,
  ingest selects the machine by domain (`STATE_MACHINE_ARNS`) and resolves `as_fire`, reason codes are pack-supplied.
- `oerf/platform/tenancy/contacts.py` (list `CONTACT#` rows), `oerf/platform/channels/roll_call_store.py`
  (durable `RollCall` on the incident table), and `oerf/platform/channels/roll_call_correlation.py`
  (router writes a per-recipient correlation row keyed by provider message id; inbound matches a
  quoted reply to it) for the broadcast/roll-call.
- Tenant `t3` seed, `sim.fire` signals + `sim/fire.py` simulator, WhatsApp fire message catalog.
- Infra: `data_stack` iterates `registered_domains()` and builds one state machine per pack;
  `compute_stack` creates each pack's step functions and sets `STATE_MACHINE_ARNS` on `oerf-ingest`.
  Cold-chain construct ids, names, outputs, and the engage machine are unchanged.

**Fire flow:** `FireOpen → FireContext → FireBroadcast` (router `EngagementBroadcast`) `→ FireAssess` (nearest
assembly point / fire station) `→ FireCoordinate → FireAct → FireVerify → FireRecordAccounted →
FireBeginDisposition → FireGenerateReport → FireClose`, with `NoResponse`/`RecordFailure`/`Escalate`/`Cancel` exits.
A quoted resident reply matches the router's correlation row and records `im_safe`/`need_help`/`unclear` against the
durable roll call; no task token is created.

**Verified 2026-12-07:** rebased onto `develop` (K9/J7 #117 merged); `ruff` clean; `cdk synth` succeeds for
**main and dev**; full `pytest -q -m "not aws"` green. Fire e2e (`tests/e2e/test_fire_scenarios.py`), fire handlers,
pack loader, roll-call store/correlation, t3 seed, and `sim.fire` tests pass.

**Open gaps / not yet done:** PR #120 is open against `develop` (Python + Web CI running). Dev deploy was **not** run: the dev context enables AgentCore, which needs Docker to build the runtime image, and Docker/Colima is broken on the machine (VM disk "in use"). The `ConfigPublisher` still requires the legacy `schema.json`, which the fire pack does not ship, so `t3` config resolves from files. WhatsApp templates are not submitted to Meta (per ADR-044 §5). Two change requests: `2026-12-06-k20-second-domain-deploy.md`, `2026-12-07-k20-roll-call-reply-correlation.md`.

---


## 6. Backlog detail for our remaining K-items (tracker wording)

- **K13 — Domain-pack workflow deployment (DONE, PR #115).** Tracker acceptance includes pack-driven timeline/desk metadata; PR #115 defers the desk/web portion to K18, so that gap is tracked there.
  *"CDK deploys a state machine and step-handler map per domain pack; stage names, statuses, action kinds and timeouts
  from the pack; the timeline and desk read them. Cold-chain runs unchanged."* → §7.
- **K14 — Geo-ranked resources** (M). Audit G-02, HC-017/047/048/073: `RESOURCE#{type}#{id}` with lat/lon, roles,
  capacity; ranking by distance (optional Amazon Location travel time); ranking model chosen by the pack
  (cold-chain keeps drive_min + allowance maths).
- **K16 — Broadcast and roll-call engagement** (L). Audit D-02: one-to-many send with per-recipient replies, aggregate
  state (all accounted for or timeout), reminders to non-responders, escalation list, live count on the desk;
  respects WhatsApp messaging limits.
- **K17 — Generic report sections** (M). HC-074: report layout/sections from the pack; timeline, signal chart and
  decisions generic; cold-chain keeps temperature sections.
- **K18 — Generic desk** (M). Audit C-04, HC-051–053/055/088: labels, units, stage names and settings schema from the
  pack; remove `PH-2841`/`FAC-A` fixtures and the 2–8 °C copy from the bundle; schema-driven settings forms.
- **K20 — Second domain: building fire alert** (L). Audit D-01: pack `building_fire_alert` (schema, defaults, ASL,
  handlers, questions, messages, report), simulator events, tenant `t3`, WhatsApp templates submitted to Meta.
  *"Done when detector event → broadcast → roll-call → closed runs with no change to core code."*
- **K21 — Multi-tenant test matrix** (M). t1, t2 (cold chain), t3 (fire), sbx in CI: isolation, per-tenant config and
  decision model, per-country channels, publish during a running incident.
- **K23 — Adopter guides** (S). Audit O-01: deploy into your own AWS account with mocked channels, all CDK contexts,
  WhatsApp onboarding + template submission, domain-pack authoring guide, config reference.
- **K25 — Public release** (M). Decide clean new repo vs history rewrite; repo admin sets protection; tag v1.0; release notes.
- **K28 — Complete domain-pack runtime routing + reconcile incident API routes** (M). Follow-up to K4: remove remaining
  cold-chain literals from **platform runtime** by resolving *state-machine handler modules, cadence schemas/policies and
  engagement messages* from the selected domain pack; keep cold-chain behaviour unchanged; prove a second-pack routing test.
  Known remaining literal sites (verified today): `oerf/platform/agent/runtime.py` (line ~110: builds
  `domains.cold_chain_excursion.steps.{phase}` handler map), `oerf/platform/api/dashboard.py` (line ~502:
  `domains/cold_chain_excursion/cadence_schema.json`), `oerf/platform/cadence/policy.py` (line ~69),
  `oerf/platform/channels/engagement_send.py` (line ~259: `messages.json`). `infra/step_functions.py`'s
  `STEP_HANDLERS` also hardcodes cold-chain handler paths — K13 replaces that with a pack-driven map.
- **J6 — Jev unavailable path and alarm.** Prove on dev that a Jev timeout/error falls back to Nova Lite then re-asks with
  no lost task token; add metric + alarm on Jev error rate/latency; forced Jev failure still completes the incident.
- **C17/C18/C19** — small cold-chain UX gaps (ack "On my way"; immediate re-ask after unclear reply; report wording for a
  facility timeout) — confirm still open against current develop before starting.

**Completed in this sequence:** K12 (#114), K13 (#115), K16/K17 (#116). **K14 is now in review** (PR open on `feature/geo-ranked-resources`). Remaining dependency-ready work includes K18; K20 follows the remaining K11–K16 prerequisites.

---

## 7. K13 — Domain-pack workflow deployment (DONE — PR #115 merged 2026-12-04)

### 7.1 Goal and acceptance (tracker wording)

> *"Audit W-02, HC-009 to 012, 034, 036, 054, 065, 081, 088 (L): CDK deploys a state machine and step-handler map
> per domain pack; stage names, statuses, action kinds and timeouts from the pack; the timeline and desk read them.
> Cold-chain runs unchanged."*

Split into three deliverables:
1. **Pack manifest already exists** (`domains/cold_chain_excursion/workflow.json`) describing the pack's state machine
   slug, ASL file, **stages**, **statuses** (label/tone/stage), **actions** (id/label/roles/needs_engagement),
   **timeouts**, and the **step → handler map**. K13 must make the platform *load and serve* it.
2. **Infra (CDK) deploys one state machine per pack** from the pack's `asl_file` + step-handler map, with stage-level
   `-c stage=main|dev` naming. Cold-chain machine, names and behaviour must be byte-for-byte unchanged.
3. **Timeline and desk read stage/status/action metadata from the pack**, not from hardcoded lists — replacing the
   duplicated tables in `oerf/platform/api/queries.py`, `oerf/platform/api/dashboard.py`, `web/src/states.js`.

### 7.2 Where the work lives (verified 2026-12-03)

**Worktree / branch:** `/private/tmp/k13-work` on `feature/domain-pack-workflows` (base = `origin/develop` tip `ad8aea2`).
Tracker Branch column also says `feature/domain-pack-workflows`. **All K13 edits happen in this worktree**, not in the
IDE checkout.

**Untracked starting files already present (someone/we started):**
- `domains/cold_chain_excursion/workflow.json` (61 lines) — the pack workflow manifest described above. **Not yet committed.**
- `oerf/platform/workflow/__init__.py` — docstring only: *"Domain-pack workflow registry and its read-only public view (K13)."*
  **The implementation is to be written here.**

**Existing code to read before writing anything (do not duplicate):**
| Path | Why it matters |
| --- | --- |
| `domains/cold_chain_excursion/workflow.json` | The pack contract you are implementing |
| `domains/cold_chain_excursion/pack.json` | `{id, version, domain_schema}` — the pack manifest root |
| `domains/cold_chain_excursion/statemachine.asl.json` | The ASL with `__STEP_*_ARN__`, `__STUB_ARN__`, `__CHANNEL_ROUTER_ARN__`, `__ENGAGE_PARTY_ARN__` placeholders |
| `domains/cold_chain_excursion/engage_party.asl.json` | The reusable nested engagement machine |
| `infra/step_functions.py` | `STEP_FUNCTION_NAMES`, `ENGAGE_FUNCTION_NAMES`, `STEP_HANDLERS`, `ASL_STEP_PLACEHOLDERS`, `ASL_ENGAGE_PLACEHOLDERS`, `WIRED_STATES` — **currently all cold-chain literals; K13 makes this pack-driven** |
| `infra/stacks/data_stack.py` | Reads the ASL from `domains/cold_chain_excursion/`, does placeholder substitution, creates `workflow_stub` + `workflow_role` + `OerfColdChainStateMachine` and `EngagePartyStateMachine` (~lines 360–560) |
| `infra/stacks/compute_stack.py` | `_step_functions()` (~line 870) & `_engage_functions()` (~line 1016) create one Lambda per phase from `STEP_HANDLERS[phase]`; `STATE_MACHINE_ARN` wired at ~671/~769 |
| `infra/naming.py` | `Stage.res(name)` → `oerf-{name}` (main) / `oerf-dev-{name}` (dev) |
| `oerf/platform/api/queries.py` | `_summary`/`_detail` already emit `"stage"` (falls back to `state`); transition projection. Desk-facing |
| `oerf/platform/api/dashboard.py` | `"stage": item.get("stage") or item.get("state")` (~539/568) |
| `oerf/platform/api/stream_broadcaster.py` | `_SUMMARY_DATA` includes `stage`; `_stage` helpers (~437/450/476) |
| `web/src/states.js` | Front-end `STAGES` + `STATES` maps — the **desk** copy of the same metadata |
| `tests/unit/test_stages.py`, `tests/unit/test_workflow_stub.py` | Existing expectations (stage synthesis, synth name-overlap) |
| `docs/interfaces.md` §7.1 | `GET /incidents/{id}` META includes `state` **and** `stage`; §8 handler map |

---

### 7.3 Proposed implementation plan (align with user before coding)

> **Rule:** cold-chain must keep working unchanged. Every step below must be provable by the existing suite plus a
> new pack-routing test. Nothing here changes behaviour for `cold_chain_excursion`.

1. **Pack loader** in `oerf/platform/workflow/__init__.py` (or a sibling module): discover packs under `domains/`,
   read `pack.json` + the pack's workflow manifest, validate required keys, cache. Expose a read-only view:
   `stages()`, `statuses()`, `status(state)`, `stage_for(state)`, `actions()`, `timeouts()`, `step_handlers()`,
   `asl_path()`, `state_machine_slug()`. Follow `oerf/platform/tenancy/config_resolver.py` (`_package_path`) for
   locating packaged files so it works from source **and** inside the Lambda image (mirror how `domains/` is shipped).
2. **Infra: drive `infra/step_functions.py` from the loader.** Replace the module-level cold-chain dicts with functions
   that build `STEP_FUNCTION_NAMES`/`STEP_HANDLERS`/placeholders from the selected pack's manifest, so a second pack
   gets its own handler map. Keep `stage.res()` naming; keep the **construct ids** stable (`OerfColdChainStateMachine`,
   `ColdChainWorkflowStub`, `EngagePartyStateMachine`, `ColdChainStateMachineLogGroup`) so CloudFormation does not
   delete/recreate live resources — exactly the lesson from the K11 `TemperatureReadingRule` logical id.
3. **Infra: parametrise `data_stack.py`.** Iterate packs; for each, read its ASL, substitute placeholders from its
   step-handler map, and create one `sfn.StateMachine`. Cold-chain keeps slug `cold-chain` → `stage.res("cold-chain")`.
   Guard against cross-stack export breakage (ADR-037 §6 / the A0 lesson: no flag-dependent cross-stack exports).
4. **Serve metadata to desk/timeline.** Resolve stage/status label+tone from the workflow registry instead of the
   hardcoded maps in `queries.py` / `dashboard.py` / `stream_broadcaster.py`, and let the web read the pack metadata
   (either via the existing incident payload's `stage` + a new metadata endpoint, or by shipping the pack JSON to the
   bundle). **Decide this contract deliberately** — `docs/interfaces.md` §7.1 is the frozen surface, owned by Ananda
   (OERF-304); a change needs an interface bump, not a silent edit.
5. **Tests.** Add a `tests/unit/` pack-routing test proving the loader returns cold-chain's stages/statuses and that a
   synthetic second pack resolves its own handler map and ASL. Extend `tests/unit/test_stages.py`, and if infra
   changes affect synthesis, `tests/unit/test_compute_stack.py`. Keep `pytest -q -m "not aws"` green.
6. **Docs.** Update `docs/architecture.md` and, if the wire contract changes, `docs/interfaces.md` (coordinate
   §7.1/§8 ownership with Ananda). The K28 remainder (cadence schemas, engagement messages, `agent/runtime.py`)
   stays **out** of K13.

### 7.4 Definition of done (K13)

- A pack's workflow manifest drives **both** the deployed state machine + step-handler map **and** the stage / status /
  action metadata the timeline and desk display.
- Cold-chain deploys and runs identically (existing stage/state tests + `make demo-check` pass).
- A second pack can be routed by pack loading **without editing core code** (proven by a test).
- `ruff check .` clean; `pytest -q -m "not aws"` green; relevant `cdk synth` (**main and dev**) succeeds; `make demo-check` green.

### 7.5 Risks / cautions specific to K13

- **Renaming a deployed resource** (state-machine name, construct id, EventBridge rule logical id) deletes and
  recreates it and can drop targets. Keep every cold-chain physical/logical id stable.
- **Cross-stack imports:** `data_stack` deliberately uses literal Lambda ARNs to avoid depending on `compute_stack`
  (comment at ~line 402). Preserve that dependency direction.
- **Interface ownership:** `docs/interfaces.md` §7.1/§8 and `oerf/platform/api/action_handler.py` belong to Mudita;
  `web/**` is Mudita's. Coordinate before changing the incident-read payload.
- **Worktree hygiene:** `/private/tmp/k13-work` lives under `/tmp`; confirm it still exists (or re-create a worktree
  from `origin/develop`) at the start of a new session, then re-add the two untracked starter files if needed.

---

## 8. Working agreements & environment cautions

1. **Always read the two mandatory references first** (RULE 0). Reconcile the tracker's Status column with live
   `git`/`gh` — verify the tracker against live GitHub state; statuses are reconciled as of 2026-12-04.
2. **Work in a worktree**, never the shared IDE checkout. The IDE checkout is dirty with uncommitted K4-scope edits
   (§5.4) and a lot of unrelated untracked user files. **Never `git reset`, `git clean`, `git checkout --`, or
   `git stash` it.** Do not commit its unrelated files.
3. **Branch per ticket**, named exactly as the tracker's Branch column *intends* where possible (K13 =
   `feature/domain-pack-workflows`). Commit style in this repo is Conventional Commits, e.g.
   `feat(cold-chain): complete C13 facility contact flow`, `fix(api): …`, `docs(adr): …`, `test(...)`.
4. **Never change a deployed resource's physical or logical name** without an explicit migration note
   (state machines, EventBridge rules, Lambda names, stack outputs, exports). This has caused rollbacks (A0).
5. **Cold-chain parity:** every refactor must keep t1/t2 cold-chain behaviour identical. Prove it with the existing
   suite and `make demo-check`, not by assertion in a PR description.
6. **Respect path ownership** (`docs/interfaces.md` §12): `infra/stacks/data_stack.py` is the data-stack owner's
   (contract says changes go through `docs/change-requests/`, but that folder does not exist yet in the repo —
   create it with the change request if you need to touch the data stack); `infra/app.py` + `compute_stack.py` are
   Ananda's; `web/**`, `api/action_handler.py`, `channels/router.py`, `report/` are Mudita's; `docs/interfaces.md`
   is Ananda's. Coordinate before editing someone else's path.
7. **Environment quirks seen in this project's sessions:**
   - `rg` is not installed; use `grep -rn`.
   - `read_files` sometimes returns stale "outdated" markers; fall back to `sed -n 'A,Bp'` / `awk` via the shell.
   - `gh` here lacks the `pr list`/`pr view` subcommands; use `gh api repos/flabdev/cds-oerf-platform/pulls/<n>` and
     `…/pulls/<n>/files`.
   - `python-docx` / `openpyxl` are **not** pre-installed in `.venv`; install with
     `.venv/bin/pip install openpyxl python-docx` when you need to read the tracker/approach doc.
   - Some files have CRLF line endings (e.g. `.github/workflows/deploy.yml`, `data_stack.py`); don't rewrite whole
     files over line-ending mismatches.

---

## 9. Commands that matter

```bash
# --- state ---
git -C /private/tmp/k13-work fetch origin && git -C /private/tmp/k13-work rev-list --left-right --count origin/develop...HEAD
git --no-pager log --oneline --first-parent origin/develop | head
gh api 'repos/flabdev/cds-oerf-platform/pulls?state=open&per_page=20' --jq '.[]|{number,title,head:.head.ref}'
gh api repos/flabdev/cds-oerf-platform/pulls/114 --jq '{state,mergeable_state,merged}'

# --- read the two mandatory references ---
.venv/bin/python - <<'PY'
import openpyxl; wb=openpyxl.load_workbook("/Users/fl_lpt-544/Downloads/OERF Ananda's Tracker Latest.xlsx", data_only=True)
ws=wb['Work items']
for r in range(2, ws.max_row+1):
    if str(ws.cell(r,2).value).startswith(('K','J')): print(ws.cell(r,2).value, ws.cell(r,8).value, ws.cell(r,9).value)
PY
.venv/bin/python - <<'PY'
import docx; [print(p.text) for p in docx.Document("/Users/fl_lpt-544/Downloads/OERF_Multi-Tenant_Platform_Approach.docx").paragraphs if p.text.strip()]
PY

# --- validate (run from the worktree root) ---
ruff check .
pytest -q -m "not aws"
make demo-check
cdk synth --lookups false --quiet -c account=000000000000 -c region=us-east-1 -c stage=main   # + stage=dev
```

---

## 10. Key facts to keep in the model's head

- **Domains are never constants.** Read the domain from the incident / `workflow.domain`; fall back only for a
  single-subscription tenant; fail closed otherwise (K3/K4, `oerf/platform/tenancy/registry.py`,
  `config_resolver.single_subscribed_domain`).
- **One state machine per pack** (ADR-044 §3). Cold-chain pack = `domains/cold_chain_excursion/` with
  `statemachine.asl.json`, `engage_party.asl.json`, `workflow.json`, `pack.json`, `defaults.json`, `schema.json`,
  `cadence.json`+`cadence_schema.json`, `messages.json`, and `steps/*.py` handlers.
- **Seven stages:** Detect, Understand, Assess, Coordinate, Act, Verify, Close. Cold-chain states include
  OPEN, DIAGNOSING, ASSESSING, AWAITING_APPROVAL, SECURING_FACILITY, IN_TRANSIT, VERIFYING, CONTAINED, REOPENED,
  AWAITING_DISPOSITION, CLOSED, ESCALATED, CANCELLED (labels/tones/stage mapping live in `workflow.json` and,
  duplicated, in `web/src/states.js`).
- **Incident store:** `PK=TENANT#{tid}#INC#{iid}`; timeline `EVT#`, readings `READ#`. Tenant table carries
  `META.domains`, `CONFIG#{domain}#v{n}` / `#ACTIVE`; `DEVICE#{id}` maps a source to domain+subject.
- **Config layering (ADR-044 §6):** platform defaults → pack defaults → tenant config → entity profile; publish
  validates against the pack schema; opening an incident pins `CONFIG#`/`CADENCE#`/`COMMS#`/`QUESTION#` versions (ADR-013).
- **Signal registry** (`oerf/platform/ingest/signals.py`) is the single source of truth for EventBridge routing and
  metric metadata (K11); trigger evaluation + reason codes come from config (K12). `temperature_c` remains a
  cold-chain metric inside the generic `metric / value / unit / location / time` shape.
- **Stage-aware naming:** `-c stage=main|dev` is mandatory; main keeps `oerf-*`, dev uses `oerf-dev-*` (ADR-037).

---

## 11. Change log for this handoff doc

| Date | Change |
| --- | --- |
| 2026-12-03 | Created. Verified K4 (#110) and K11 (#112) merged; K12 (#114) and K13 (#115) were then open. Captured K13 worktree state and implementation plan. |
| 2026-12-04 | K14 "Geo-ranked resources" implemented in `/private/tmp/k14-work` (`feature/geo-ranked-resources`, base `origin/develop` `1fc12ed`): `oerf/platform/tenancy/resources.py`, `oerf/platform/rules/geo.py`, `oerf/platform/workflow/resources.py`, `Diagnose`/`runtime`/`StepDependencies` wiring, cold-chain `pack.json` `resources` block, 4 new test files, `docs/interfaces.md` entry + K14 change request. Full suite 1508 passed, 1 skipped; ruff clean. §4.1, §5.5, §11 updated. |
| 2026-12-05 | K14 PR #119 opened against `develop` (Python + Web CI green, `clean`). Recorded the K14 scope boundary in §5.5: selection is generic, `Assess` stays cold-chain allowance maths by design; second-domain selection + verification are K20/K21. |
| 2026-12-07 | K14 PR #119 merged. K20 "building fire alert" implemented in `/private/tmp/k20-work` (`feature/domain-building-fire-alert`): full `domains/building_fire_alert/` pack + `oerf/platform/fire/` runtime, per-domain transition graph, ingest domain routing (`STATE_MACHINE_ARNS`), contacts catalog, durable roll-call store + reply correlation, t3 seed, `sim.fire`, infra one machine per pack. Rebased onto `develop` (K9/J7 #117). ruff clean; `cdk synth` main+dev succeed; full suite 1579 passed, 1 skipped. **PR #120 opened.** Dev deploy blocked: Docker/Colima broken on the machine (AgentCore image build). §4.1/§5.8/§11 updated. |

**When you finish or start a ticket:** update §4.1 (status), §5 (add what shipped), and §7 (advance K13 → next ticket),
then commit this file on the ticket branch (`docs: update multi-tenant handoff`) so a fresh chat inherits the truth.

