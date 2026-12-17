# Configuration reference

Tenant configuration lives in DynamoDB. It is versioned, and it is what makes
two tenants of the same domain different (including geography). The core does
not read a domain id, a metric, a role, or wording from code; those come from
the domain pack and the tenant config.

This is the configuration model v2 from
[ADR-044 §5–§6](../adr/ADR-044-domain-packs-and-config-v2.md), as implemented
in `oerf/platform/tenancy/` and described in
[interfaces.md](../interfaces.md) §3 and §6.

## The item types

Tenant rows use `PK=TENANT#{tid}`. The sort key selects the item type.

| Item (`SK`) | Holds |
| --- | --- |
| `META` | Name, status, and the `domains` list the tenant subscribes to. |
| `PROFILE` | Country, region, locale, time zone. |
| `CHANNELS#{country}#v{n}` and `#ACTIVE` | Channel order, sender, the WhatsApp account and phone id as SSM references, mock overrides. |
| `CONFIG#{domain}#v{n}` and `CONFIG#{domain}#ACTIVE` | The core section plus a domain section validated by the pack's schema; `decision_model` settings. |
| `CADENCE#{policy}#v{n}` | Reminder and escalation cadence. |
| `COMMS#{profile}#v{n}` | The message catalog per language and the logical-name → WhatsApp template map. |
| `QUESTION#{policy}#v{n}` | Question text, answer sets, keywords, prompts, per-tenant overrides of the pack. |
| `RESOURCE#{type}#{id}` | Facilities, assembly points, responders: location (`lat`/`lon`), roles, capacity. |
| `DEVICE#{id}` / `ENTITY#{id}` | Source → domain and subject. |

The platform table holds `PLATFORM#SETTINGS` (ADR-044) for TTLs, inbound
keywords, and the sandbox audience; `DynamoRows` reads it as partition key
`PLATFORM`, sort key `SETTINGS`.

Notes that matter in practice:

- **`domains` is authoritative.** `META.domains` is the list of domain ids the
  tenant subscribes to ([ADR-044 §4](../adr/ADR-044-domain-packs-and-config-v2.md)).
  It is stored as a JSON array string; a native string list is also read, and
  any other shape is invalid. An empty list is not a cold-chain default. Ingest
  resolves the incident's domain from the device's `domain` when set, otherwise
  from a tenant subscribed to exactly one domain, and rejects a domain the
  tenant does not subscribe to.
- **Versioned items** are `CHANNELS#`, `CADENCE#`, `COMMS#`, `QUESTION#`, and
  `CONFIG#`. Each has an `#ACTIVE` pointer naming the current version. A
  version row (`#v{n}`) is immutable; publishing writes a new version and moves
  the pointer. A normal read loads `ACTIVE`, takes its `version`, then loads
  that version row.
- **`TEMPLATEMAP#` is retired**; its content moved into `COMMS#`.
- **`communication_profile`** means tone, locale, and branding only. Credentials
  never go in config; config holds SSM or Secrets Manager references.
- **`RESOURCE#{type}#{id}`** replaces the legacy `FACILITY#{id}` row, which is
  still read as a resource of type `facility` for backward compatibility.
- **`DEVICE#{id}` / `ENTITY#{id}`** map a source to its domain and subject.
  Cold-chain seed rows use `subject_type` `shipment` and the shipment id as
  `subject_id`; fire rows use `subject_type` `building`.

## Resolution order

Values resolve in this order ([ADR-044 §6](../adr/ADR-044-domain-packs-and-config-v2.md)):

1. **Platform defaults**
2. **Domain pack defaults** (`domains/<id>/defaults.json`)
3. **Tenant config** (the published `CONFIG#{domain}` version, or the seed file)
4. **Entity profile**

Nested objects merge; lists and scalars from the tenant replace the default.
`get_config` deep-merges the pack defaults with the tenant override and
validates the result against the platform schema and the pack's
`domain_schema.json`. A pack's product profiles (ADR-026) become the
cold-chain pack's entity profiles.

For a published row, `DynamoConfigRepository` reads the `CONFIG#{domain}#ACTIVE`
pointer and then the version it names. A `v1` row is readable when no ACTIVE
pointer exists. If there is no published row, resolution falls back to the
packaged files.

## Publishing and snapshot

- **Publishing validates against the pack's schema.** `ConfigPublisher` saves a
  draft, merges it over the pack defaults, validates it against the pack's
  `domain_schema` (the file named by `pack.json`), runs the pack's config
  adapter and its optional `validate_publish` hook, and, if clean, writes a new
  immutable version row and moves the `ACTIVE` pointer. The result is
  `{tenant_id, domain, config_version, status, published_at, published_by,
  previous_version}`.
- **Opening an incident pins the versions it uses.** The incident stores
  `config_version` and `config_snapshot` at open ([ADR-013](../adr/ADR-013-config-snapshot.md)).
  Later publishes apply only to new incidents. The pinned set covers `CONFIG#`,
  `CADENCE#`, `COMMS#`, and `QUESTION#` (`VersionPins`). A packaged file pins
  as `0`.
- The read patterns for these items are in
  [interfaces.md](../interfaces.md) §6 (patterns 1–8).

## `decision_model` and `QUESTION#`

`CONFIG#` may carry `decision_model`: `min_confidence`, `data_egress_consent`,
and per-question `providers` (`jev`, `agentcore`) plus `proposer_order`. The Jev
key is never in the model; it is the SSM parameter named by `JEV_API_KEY_PARAM`.
Jev is asked only when that parameter is set, the question enables Jev, and
consent is true. AgentCore is asked only when `AGENTCORE_ENABLED` is `true` and
the question enables it. Proposers run in `proposer_order`. Only
`critical_field` currently has a closed proposer vocabulary and validator. A
tenant that has **not** published `decision_model` keeps the deployment flags
for AgentCore, but **Jev stays off**: Jev needs recorded egress consent, which
only a published `decision_model` with `data_egress_consent: true` provides. See
[interfaces.md](../interfaces.md) v1.75 and
[ADR-043](../adr/ADR-043-jev-reply-classifier.md).

`QUESTION#{policy}#v{n}` with `QUESTION#{policy}#ACTIVE` holds keywords,
facility answers, prompt, and `fault_code_pattern`. A missing row keeps the
packaged keyword map. A published `prompt` overrides the question text passed
to a proposer. Opening an incident pins `published_versions.questions[policy]`,
and Interpret resolves against that pinned version.

## What is not yet fully wired

- **`CADENCE#` and `COMMS#` are read** through `published.py`, but the cold
  chain still ships and reads its packaged `cadence.json` and `messages.json`
  as the base; a published row replaces the packaged one. The remaining
  cold-chain literals in the runtime are the K28 work.
- **`CHANNELS#{country}`** supplies channel order, sender, and template
  language; the router keeps only the channels registered for that country.
- **A new pack publishes through `domain_schema.json`.** `ConfigPublisher`
  validates against the pack's section schema (named by `pack.json`) and its
  config adapter; the legacy `schema.json` is not required. See
  [Author a domain pack](03-domain-packs.md#what-the-publisher-needs).
