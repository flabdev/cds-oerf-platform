# Author a domain pack

A **domain pack** is everything that makes a domain what it is: its schema,
defaults, trigger rules, questions, message catalog, cadence ladders, state
machine, and step handlers. The core platform does not contain a domain id, a
domain metric, a domain role, or domain wording. A new domain is a new pack.

This guide is grounded in the two packs that ship today:

- `domains/cold_chain_excursion/` — the platform's first pack, unchanged in
  behaviour.
- `domains/building_fire_alert/` — the second pack (K20), added without
  changing the core.

The design is [ADR-044](../adr/ADR-044-domain-packs-and-config-v2.md). The
loader is `oerf/platform/workflow/registry.py` (the workflow manifest) and
`oerf/platform/tenancy/schema_registry.py` (the pack files). The handler
wiring is `oerf/platform/agent/runtime.py`. The handler contract is
[interfaces.md](../interfaces.md) section 8.

## What a pack directory holds

A pack lives at `domains/<domain_id>/`. The domain id is the directory name and
must be a plain name (no slashes). Files, using the fire pack as the example:

| File | Required? | Holds |
| --- | --- | --- |
| `pack.json` | yes | Manifest: id, version, the domain-schema filename, desk labels, resource types, report sections. |
| `domain_schema.json` | yes | JSON Schema (2020-12) for the pack's section of tenant config. Named by `pack.json` `domain_schema`. |
| `workflow.json` | optional | The state machine slug, steps, stages, statuses, actions, timeouts, and the engagement block. A pack with only config can omit it. |
| `statemachine.asl.json` | with `workflow.json` | The Amazon States Language definition. Named by `workflow.json` `asl_file`. |
| `engage_party.asl.json` | optional | The nested engagement machine. Named by `workflow.json` `engage_asl_file`. |
| `defaults.json` | yes | The pack's published defaults for its config section. |
| `cadence.json` + `cadence_schema.json` | yes | Reminder/escalation ladders and their schema. |
| `messages.json` | yes | The message catalog by logical name. |
| `steps/*.py` | with `workflow.json` | One entry point per step phase. |
| `schema.json` | no | The **legacy** whole-document schema. Superseded by `domain_schema.json`; a new pack does not need it. |

`domains/__init__.py` makes `domains` an importable package so the JSON ships
with the install.

A pack is **registered** when its directory contains `pack.json`
(`DomainSchemaRegistry.registered_domains`). It has a **workflow** when it also
contains `workflow.json` (`WorkflowRegistry.registered_domains`). Only packs
with a workflow get a state machine.

## `pack.json`

```json
{
  "id": "building_fire_alert",
  "version": 1,
  "domain_schema": "domain_schema.json",
  "desk": {
    "labels": {
      "product": "Building",
      "product_plural": "Buildings",
      "resource_plural": "Assembly points",
      "temperature": "Temperature",
      "range": "Safe range",
      "allowance": "Response window",
      "desk": "Fire alert desk"
    },
    "units": { "temperature": "°C", "time": "min" }
  },
  "resources": {
    "ranking": "distance",
    "types": [
      {"id": "assembly_point", "label": "Assembly point", "roles": ["security"]},
      {"id": "fire_station", "label": "Fire station", "roles": ["fire_brigade"]}
    ]
  },
  "report": {
    "sections": [
      {"id": "incident", "title": "Incident"},
      {"id": "building", "title": "Building"}
    ]
  }
}
```

- `id` must equal the directory name (`ConfigRepository.read_pack` rejects a
  mismatch).
- `domain_schema` names the schema file for the config section.
- `desk.labels` and `desk.units` drive the desk and report wording. The core no
  longer hardcodes `Shipment`, `Facility`, or `°C`.
- `resources` is optional. `resources.ranking` is `distance` or
  `allowance_projection`; `types` is a non-empty list with unique ids. A pack
  with no `resources` block resolves to the cold-chain default (one `facility`
  type, `allowance_projection`). See `oerf/platform/workflow/resources.py` and
  [ADR-044 §7](../adr/ADR-044-domain-packs-and-config-v2.md).
- `report.sections` is the report layout for this pack.

## `workflow.json`

`workflow.json` is the manifest `WorkflowRegistry` reads. Cold chain's is the
reference for field names; fire's shows a second pack. The registry validates
each field and raises `ConfigInvalid` on a wrong shape.

```json
{
  "domain": "cold_chain_excursion",
  "version": 1,
  "state_machine_slug": "cold-chain",
  "asl_file": "statemachine.asl.json",
  "engage_asl_file": "engage_party.asl.json",
  "stages": [
    { "id": "detect", "label": "Detect" }
  ],
  "statuses": [
    { "state": "OPEN", "label": "Open", "tone": "neutral", "stage": "detect" }
  ],
  "actions": [
    { "id": "cancel", "label": "Cancel",
      "roles": ["platform_admin", "tenant_admin", "ops_user"],
      "needs_engagement": false }
  ],
  "timeouts": { "step_seconds": 30, "task_seconds": 60, "state_machine_seconds": 691200 },
  "steps": [
    { "phase": "open", "function": "oerf-step-open",
      "handler": "domains.cold_chain_excursion.steps.open.handler",
      "timeout_seconds": 30, "step": "OPEN" }
  ],
  "engagement": {
    "state_machine_slug": "engage-party",
    "channel_router": "oerf-channel-router",
    "tasks": [
      { "task": "cadence", "function": "oerf-engage-cadence",
        "handler": "oerf.platform.cadence.engage.handler" }
    ]
  }
}
```

Field by field, exactly as `registry.py` parses it:

- `domain` — optional; if present it must match the directory.
- `version` — integer.
- `state_machine_slug` — non-empty string. It becomes the physical state
  machine name (`stage.res(slug)`), so cold chain is `cold-chain` and fire is
  `building-fire`. The construct ids are derived from it (`camel(slug)`), for
  example `OerfBuildingFireStateMachine`.
- `asl_file` — the ASL file name inside the pack.
- `engage_asl_file` — optional nested engagement ASL file.
- `stages` — non-empty list of `{id, label}`, in display order. Every
  `statuses[].stage` must name a declared stage or be `null`.
- `statuses` — non-empty list of `{state, label, tone, stage}`. `state` is the
  incident state (for example `OPEN`, `ROLL_CALL`); `tone` is a desk tone
  (`neutral`, `info`, `amber`, `green`, `red`, `grey`); `stage` is a stage id
  or `null`.
- `actions` — non-empty list of `{id, label, roles, needs_engagement}`.
  `roles` is a non-empty list of strings; `needs_engagement` is a boolean.
- `timeouts` — `{step_seconds, task_seconds, state_machine_seconds}`, integers.
- `steps` — non-empty list of step entries (`phase`, `function`, `handler`,
  `timeout_seconds`, and optionally `step`/`runtime_phase`/`aliases`).
  This is the step-handler map. See the next section.
- `engagement` — optional. When present it needs `state_machine_slug`,
  `channel_router`, and a non-empty `tasks` list of `{task, function,
  handler}`.

### The step fields

Each entry in `steps` describes one runtime **phase**. The runtime phase map is
pack-driven (K28); each entry may declare:

| Key | Meaning |
| --- | --- |
| `phase` | The step module's name, e.g. `open` or `fire_open`. The default runtime phase key. |
| `function` | The deployed Lambda function name, e.g. `oerf-fire-step-open`. It becomes a real ARN at synth time. |
| `handler` | The frozen `module.attribute` path the function invokes, e.g. `domains.cold_chain_excursion.steps.open.handler`. The contract in [interfaces.md](../interfaces.md) section 8. |
| `timeout_seconds` | The step timeout. |
| `step` | The ASL `step_name` this phase serves, e.g. `FireOpen`. |
| `runtime_phase` | Optional override of the runtime phase key when two packs reuse a `phase` (fire uses `fire_open`). |
| `aliases` | Optional map of extra `phase_key` -> `step_name` this phase also serves (cold-chain `secure_facility` serves `SecureFacilityFallback` and `FacilityDecision`). |

The ASL state's `Parameters.step_name` (for example `FireOpen`) is what the
Lambda receives. `runtime.phase_for(step_name)` maps it back to the phase, and
`run_step(phase, event, context)` refuses an event whose step belongs to
another phase.

`oerf/platform/agent/runtime.py` derives `PHASES` and `MODULES` from every
registered pack's `step_names()`/`step_handlers()`, so adding a pack adds its
phases with no core edit. Cadence (`cadence.json`/`cadence_schema.json`) and the
message catalog (`messages.json`) are likewise read from the pack the incident
belongs to.

### Engagement block

The `engagement` block names the shared nested machine and the tasks the pack
routes into it. Cold chain and fire both use slug `engage-party`, channel
router `oerf-channel-router`, and three tasks: `cadence`, `interpret`,
`lifecycle`. A pack that omits `engagement` gets no engagement wiring.

### ASL placeholders

The ASL files do not contain real ARNs. They use placeholders that
`OerfDataStack` replaces at synth time, from the pack's `steps` and
`engagement` entries (`DomainWorkflow.asl_step_placeholders` and
`asl_engage_placeholders`):

- `__STEP_<PHASE>_ARN__` — for each step phase, upper-cased (for example
  `__STEP_OPEN_ARN__`, `__STEP_RECORD_ACCOUNTED_ARN__`).
- `__ENGAGE_<TASK>_ARN__` — for each engagement task.
- `__CHANNEL_ROUTER_ARN__` — the pack's channel router.
- `__ENGAGE_PARTY_ARN__` — the shared engagement state machine (referenced by
  the cold-chain machine).

`OerfDataStack` builds one Standard state machine per registered pack, with its
own role and log group. Cold-chain construct ids, names, and outputs are
unchanged. See
[docs/change-requests/2026-12-06-k20-second-domain-deploy.md](../change-requests/2026-12-06-k20-second-domain-deploy.md).

## `domain_schema.json` and `defaults.json`

`domain_schema.json` is the JSON Schema for the pack's section of tenant
config. The validator runs the tenant's resolved section against it
(`get_config` → `validate_config_sections`). Keep `additionalProperties:
false` so an unknown field is rejected, as both packs do.

`defaults.json` is the pack's published defaults, the base the tenant config
merges over. It carries `domain`, `version`, `status`, and the same keys the
schema requires. Cold chain's `defaults.json` sets profile `PP-2-8-45` (2–8 °C,
45 minutes), debounce 2, and the assessment rates. Fire's sets the
`smoke_alarm`/`heat_c` triggers, the `safety` question, the closure roles, and
the channel priority.

The value order is **platform defaults → pack defaults → tenant config →
entity profile** ([ADR-044 §6](../adr/ADR-044-domain-packs-and-config-v2.md)).
Lists and scalars from the tenant replace the default; nested objects merge.

## `cadence.json` and `cadence_schema.json`

`cadence.json` holds the reminder and escalation ladders. Each policy has
`policy_id`, `urgency` (`critical` or `normal`), `respect_quiet_hours`,
`exhaust_after` (an ISO-8601 duration), `exhaust_action`, an optional
`final_question`, and `rungs`. Each rung has `after`, `anchor`
(`engagement_start` or `previous_rung`), `action` (`send`, `call`, or
`escalate`), `channel` (`whatsapp`, `sms`, `voice`, or `email`), `message` (a
logical name from `messages.json`), and an optional `to_role`.

`cadence_schema.json` is the schema for that file. `oerf/platform/cadence/policy.py`
loads and validates it. The pack's `defaults.json` `cadence` block maps a
`role.ask` (for example `driver.diagnose`) to a policy id (for example
`critical_field`).

## `messages.json`

The catalog by logical name. A value is a map of channel to text (for example
`{"whatsapp": "…", "sms": "…"}`). The live WhatsApp name is `oerf_<logical_name>`
(see [WhatsApp onboarding](02-whatsapp-onboarding.md)). A logical name with no
body on a channel fails that channel with `no_template`. Free-form in-session
replies and the voice script do not get a WhatsApp template; their catalog
entries are empty.

## `steps/*.py`

Each phase has one entry point. Cold chain's `steps/open.py` is the whole
pattern:

```python
"""``OPEN`` step entry point. The ingest-created incident is pinned and recorded."""

from __future__ import annotations

from typing import Any

from oerf.platform.agent.runtime import run_step

PHASE = "open"


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    return run_step(PHASE, event, context)
```

- One module serves one phase. It names its own phase so a task carrying
  another phase's step is rejected instead of running under the wrong role.
- Fire's entry points follow the same shape with a `fire_*` phase
  (`domains/building_fire_alert/steps/fire_open.py`, `PHASE = "fire_open"`).
- The `handler` attribute path in `workflow.json` must match the file.
- Cold chain keeps `steps/workflow_stub.py` for the offline simulator and unit
  fixtures; no deployed task invokes it.

## What the publisher needs

`ConfigPublisher` (`oerf/platform/tenancy/publisher.py`) validates a draft
against the pack's **section** schema before publishing a version
(`read_domain_schema` reads the file named by `pack.json` `domain_schema`), then
runs the pack's config adapter for the typed checks the schema cannot express,
and finally the pack's optional `validate_publish` hook. A pack therefore needs
`pack.json` `domain_schema`, `defaults.json`, and its config adapter. The
legacy whole-document `schema.json` is no longer required; the cold-chain pack
still ships one for older callers, but it is not read on the publish path.

The fire pack ships only `domain_schema.json` and publishes normally. Its
`safety.emergency_numbers` must cover every known building/profile country, or
`validate_publish` refuses the publish (see below).

The fire pack also ships a no-number alert template and message for countries
without an emergency-number entry. The direct `SendRollCall` state selects it
when `context.safety.has_numbers` is false. A no-number reminder variant is in
the catalog but is not selected by the current fire ASL because reminder
scheduling is not launched there; do not rely on it until cadence scheduling is
wired to the same flag.

## Publish-time checks (`validate_publish`)

A pack's config-adapter module may define:

```python
def validate_publish(config, *, tenant_id: str, countries: frozenset[str]) -> list[str]:
    """Return human-readable reasons the configuration must not be published."""
```

The publisher calls the hook with the typed pack config, tenant id, and every
`country` named by the tenant's building/entity rows plus the tenant `PROFILE`
country used as fallback. A non-empty return blocks publish and is shown to the
operator.     `country` named by tenant building/entity rows and the tenant `PROFILE`
    country used as fallback. If this lookup fails, publish is allowed only
    because runtime emits the safe no-number wording; it does not guess a
    country or number. The fire
pack refuses a known building country with no emergency-number entry. A pack
with no hook publishes unchanged.

## Checklist for a new pack

1. Create `domains/<id>/` and add `pack.json` with `id` equal to the directory.
2. Write `domain_schema.json` and `defaults.json` (with `additionalProperties:
   false`).
3. Write `cadence.json` and `cadence_schema.json`.
4. Write `messages.json`.
5. Write `workflow.json`: `state_machine_slug`, `stages`, `statuses`,
   `actions`, `timeouts`, `steps`, a `runtime` block (the state graph
   `transitions`; each step's `stage`, `accepts`, `target`, optional
   `downstream`; the `handlers` module; and the optional `config_adapter`), and
   (if the flow engages a person) the `engagement` block.
6. Write `statemachine.asl.json` using the `__STEP_*_ARN__` and
   `__ENGAGE_*_ARN__` placeholders, and `engage_party.asl.json` if needed.
7. Add one `steps/<phase>.py` per phase, each calling `run_step` with its
   phase, and the pack's handler module named by `runtime.handlers` (for
   example `domains/<domain_id>/runtime/handlers.py`). The runtime phase map,
   the step positions, the state graph and the config adapter are all read from
   the pack manifest (K28, B3), so no core edit is needed.
8. Add the tenant seed and simulator signals if you want a demo tenant.
9. `cdk synth -c stage=main -c account=000000000000` and
   `ruff check .` must pass.

`cdk synth` reads every registered pack and builds one state machine per pack,
so a malformed manifest fails the synth early.
