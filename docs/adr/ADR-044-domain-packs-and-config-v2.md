# ADR-044: Domain packs and tenant configuration v2

- **Status:** Accepted
- **Date:** 2026-11-29
- **Amends:** ADR-004, ADR-005, ADR-009, ADR-013, ADR-025, ADR-026, ADR-043
- **Evidence:** `docs/audits/multi-tenant-readiness-audit.md`, `docs/audits/hardcoded-parameters.csv`

## Context

OERF must become a domain-agnostic, multi-tenant platform that can be open sourced. Tenants from different domains share one deployment, and a new domain, such as a building fire alert, must not need changes to the core.

The 27 Nov code audit found a sound pooled base (ADR-002, ADR-013) but a cold-chain shape in the core:

- 90 hard-coded values; the domain id is a constant in five places.
- Ingest accepts only `sim.reefer` / `TemperatureReading`.
- One state machine, with cold-chain stages and statuses.
- `ResolvedConfig` has cold-chain fields only.
- Cadence and messages load from packaged files. `CADENCE#`, `COMMS#` and `TEMPLATEMAP#` were designed but are not read.
- Jev runs for every tenant once its key is set.
- Engagement reaches one party at a time.

## Decision

### 1. Three layers

- **Core platform (code, same for every tenant):** signal ingest, incident record, engagement (ask one party; broadcast and roll-call), channel router, interpret and decision models, QA gate, desk, audit, reports, tenant lifecycle.
- **Domain pack (versioned, in the repo):** everything that makes a domain what it is. A new domain is a new pack.
- **Tenant configuration (DynamoDB, versioned):** everything that differs between tenants of the same domain, including geography.

The core must not contain a domain id, a domain metric, a domain role or domain wording. Domain logic lives in a pack.

### 2. What a domain pack holds

A pack lives in `domains/<domain_id>/` and has a manifest, `pack.json`, that lists:

- id, version, and the JSON Schema for its tenant config section;
- defaults for that section;
- signal types and trigger rules;
- roles and parties;
- questions with their closed answer sets;
- decision rules and resource types, with the resource ranking model;
- a message catalog by logical name;
- verify and close criteria, and the report layout;
- its state machine definition and its step handlers.

### 3. One state machine per domain pack

CDK deploys one Standard state machine and its step-handler map for each pack. Packs build their flow from core building blocks (engage-party, broadcast and roll-call, router, interpret, QA gate). The cold-chain machine becomes the `cold_chain_excursion` pack with no behaviour change. This keeps ADR-004 (one machine per playbook) and makes the playbook a pack.

A pack also declares its **runtime** metadata in its `workflow.json` `runtime` block: its state graph (`transitions`), each step's stage, `accepts` set, `target`, and `downstream` states, its handler module, and its config adapter. The core merges every pack's positions into one map and looks the incident's domain up for its graph, so the core holds no domain's step or state name. This is the B3 follow-up: the building fire alert pack's runtime moved from `oerf/platform/fire/` to `domains/building_fire_alert/runtime/`, and `envelope.py`, `context.py` and `incidents/repository.py` no longer name a fire step or state.

### 4. Domains per tenant and per incident

- A tenant subscribes to one or more domains (`META.domains`).
- A device or entity registry maps a source to its domain and subject.
- Each incident belongs to exactly one domain. The incident and both executions carry it.
- Code reads the domain from the incident or execution input, never from a constant.

### 5. Configuration model v2

Tenant table, under `TENANT#{tid}`:

| Item | Holds |
| --- | --- |
| `META` | Name, status, subscribed domains |
| `PROFILE` | Country, region, locale, time zone |
| `CHANNELS#{country}#v{n}` | Channel order, sender, WhatsApp account and phone id as SSM references, mock overrides |
| `CONFIG#{domain}#v{n}` and `CONFIG#{domain}#ACTIVE` | Core section plus a domain section validated by the pack's schema; `decision_model` settings |
| `CADENCE#{policy}#v{n}` | Reminder and escalation cadence (ADR-005, ADR-025) |
| `COMMS#{profile}#v{n}` | Message catalog per language and the logical-name → WhatsApp template map |
| `QUESTION#{policy}#v{n}` | Question text, answer sets, keywords, prompts, per tenant overrides of the pack |
| `RESOURCE#{type}#{id}` | Facilities, assembly points, responders: location (lat/lon), roles, capacity |
| `DEVICE#{id}` / `ENTITY#{id}` | Source → domain and subject |

Platform table: `PLATFORM#SETTINGS` for TTLs, inbound keywords and the sandbox audience.

- `TEMPLATEMAP#` is retired; its content moves into `COMMS#`.
- `communication_profile` means tone, locale and branding only. Credentials never go in config; config holds SSM or Secrets Manager references.
- Product profiles (ADR-026) become the cold-chain pack's entity profiles.

### 6. Resolution and snapshot

Values resolve in this order: platform defaults → domain pack defaults → tenant config → entity profile. Publishing validates against the pack's schema. Opening an incident pins the versions of `CONFIG#`, `CADENCE#`, `COMMS#` and `QUESTION#` that it uses. This extends ADR-013.

### 7. Geography

- Resources are ranked by distance by default. A pack can choose another ranking model; cold chain keeps drive time and the allowance check.
- Travel time from Amazon Location is optional.
- The router picks channel order, sender and template language from the tenant's `CHANNELS#{country}`. Only channels registered for that country are eligible.

### 8. Decision models

- `decision_model` in `CONFIG#` sets, per tenant and per question: providers on or off, proposer order, minimum confidence, and data-egress consent.
- Jev is an optional provider, off by default. Its key stays in SSM or Secrets Manager. This amends ADR-043: the deployment flag becomes a tenant setting.
- Rules still decide (ADR-007).

### 9. Settings UI

The desk generates settings forms from the pack's schema. This completes the intent of ADR-009.

## Consequences

**Positive**

- A new tenant in an existing domain goes live by configuration and onboarding only.
- A new domain is a new pack. The core does not change.
- Tenants of different domains run side by side in one deployment.
- Adopters can deploy and configure without editing core code.

**Negative**

- A new domain is not configuration only: it needs a pack, including a state machine and handlers.
- Every handler must learn to read config v2. Migration must keep t1 and t2 behaviour unchanged, proven by the existing suite (baseline 1,373 passed, 2 failed, 4 skipped).
- More versioned item types to publish, validate and pin.
- Broadcast and roll-call is new core work, needed before the fire domain.

**Unchanged**

- Pooled tenancy (ADR-002), four tables (ADR-003), single router (ADR-008), agent advises and rules decide (ADR-007), single region (ADR-011).

## Alternatives considered

- **One generic interpreter state machine for all domains.** Rejected for now. It hides the flow in data, makes traces harder to read and needs a full rewrite. Revisit once two packs exist and the shared shape is clear.
- **One deployment per domain.** Rejected. It breaks pooled tenancy and multiplies operations.
- **Add fields for each new domain to the existing models.** Rejected. It keeps the core domain-bound.

## Follow-up

Tracker items K2–K26 and J6–J9 carry the work, starting with K3 (domain registry), K4 (remove domain constants) and K5 (config schema registry).

The ADR-042 amendment of 2026-12-04 and interface v1.73 are that gate. Question content and per-question proposer settings are in place. J8 and J9 stay separate.

### Cold-chain pack API routes (S6)

`GET /drivers`, `POST /shipments/{shipment_id}/driver`, and `DELETE /drivers/{contact_id}` (interface v1.77) name the cold-chain pack's nouns (driver, shipment) in the core REST API. They are a cold-chain pack API, recorded here as a follow-up rather than generalised now. The general route someone else's pack would want is `/parties?role=`; generalising is later work and is not required for the fire pack, which resolves residents from contacts. This is the same boundary K28 draws for runtime literals: a pack's vocabulary should not leak into core.
