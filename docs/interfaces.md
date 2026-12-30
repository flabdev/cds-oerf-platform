# OERF interface contract

This document defines deployed event envelopes, storage keys, API routes, handler entry points, and runtime environment shared by the platform and its domain packs.

## 1. Versioning and change control

- **Major:** a breaking change to a field, key, route, environment variable, or entry point.
- **Minor:** an optional field or enum value existing consumers can ignore.
- **Patch:** wording that does not change a parser, key, or IAM boundary.

Update this document with implementation changes that alter the deployed interface.

## 2. Tenant and auth claims

The user pool `oerf-users` has three groups: `platform_admin`, `tenant_admin`, `ops_user`.

| Claim | Source | Rule |
| --- | --- | --- |
| Tenant | `custom:tenant_id` | The only tenant input. The API copies it onto every write and every queued message. |
| Role | `cognito:groups` | Resolved by [oerf/platform/api/claims.py](../oerf/platform/api/claims.py). `platform_admin` wins when that group is present. An empty group list is `ops_user`. |
| Subject | `sub` | Stored as `user_id` on dashboard actions. |

`custom:role` is not part of this contract.

`platform_admin` may pass an explicit tenant only where an admin route says so (`/admin/tenants/...`). `tenant_admin` and `ops_user` operate inside the tenant on their token. Party roles (driver, facility, QA, and the escalation roles) do not log in.

The pool schema is create-only, so CDK does not set `custom_attributes` on `OerfUserPool`. A custom resource calls `AddCustomAttributes` for string `tenant_id` (stored as `custom:tenant_id`), mutable, not required. `oerf-pre-token` is a V2 pre-token-generation trigger: it copies that attribute onto the ID token and the access token ([ADR-034](adr/ADR-034-cognito-tenant-claim.md)). [oerf/platform/api/ws_authorizer.py](../oerf/platform/api/ws_authorizer.py) denies `$connect` when the attribute is missing. The dashboard handler reads the same claim. Demo seeding sets the attribute on users it creates. Existing users that were never seeded still have no tenant until that attribute is set.

The REST API authorizer checks the Cognito JWT. The WebSocket authorizer calls `GetUser`, which returns user attributes. Both paths need the attribute on the user. The pre-token trigger copies the claim onto the tokens.

Example access-token claims this contract expects:

```json
{
  "sub": "user-1",
  "cognito:groups": ["ops_user"],
  "custom:tenant_id": "t1",
  "token_use": "access",
  "client_id": "app-client-id"
}
```

## 3. Config and dashboard actions

### 3.1 Domain config

Publish result, as produced by [oerf/platform/tenancy/publisher.py](../oerf/platform/tenancy/publisher.py):

```json
{
  "tenant_id": "t1",
  "domain": "cold_chain_excursion",
  "config_version": 2,
  "status": "published",
  "published_at": "2026-10-18T12:00:00Z",
  "published_by": "user-1",
  "previous_version": 1
}
```

ADR-013: incident open stores `config_version` and `config_snapshot` on the incident. Later publishes apply only to new incidents. Tenant keys: `PK=TENANT#{tid}`, `SK=CONFIG#{domain}#v{n}` and `SK=CONFIG#{domain}#ACTIVE`. `PK=TENANT#{tid}` / `SK=META` carries `domains`, the list of domain ids the tenant subscribes to (ADR-044 §4). The list is authoritative and is stored as a JSON array string. A native string list is also read. Any other shape is invalid. An empty list is not a cold-chain default.

### 3.2 Dashboard actions

Frozen route: `POST /incidents/{id}/actions` on the OerfApiStack REST API (`RestApiUrl`, `oerf.platform.api.dashboard.handler`). Cognito JWT. The body schema rejects unknown fields, so `tenant_id` is not a client field. `oerf-http-api` has no routes.

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://oerf.local/interfaces/dashboard-action.json",
  "type": "object",
  "additionalProperties": false,
  "required": ["action", "action_id"],
  "properties": {
    "action": { "enum": ["confirm_transfer", "pick_option", "cancel"] },
    "action_id": { "type": "string", "minLength": 1 },
    "engagement_id": { "type": "string", "minLength": 1 },
    "option_id": { "type": "string", "minLength": 1 },
    "reason": { "type": "string" }
  },
  "allOf": [
    {
      "if": { "properties": { "action": { "const": "confirm_transfer" } } },
      "then": { "required": ["engagement_id"] }
    },
    {
      "if": { "properties": { "action": { "const": "pick_option" } } },
      "then": { "required": ["engagement_id", "option_id"] }
    }
  ]
}
```

The API responds `202` with `{ "action_id": "<client id>", "status": "queued" }`. It writes an SQS message and returns. It does not call `states:SendTaskSuccess`.

Queued message (tenant and user come from the token):

```json
{
  "tenant_id": "t1",
  "incident_id": "INC-000123",
  "engagement_id": "ENG-03",
  "channel": "dashboard",
  "provider_msg_id": null,
  "context_msg_id": null,
  "action_id": "act-9f3c",
  "action": "pick_option",
  "option_id": "OPT-B",
  "user_id": "user-1",
  "role": "ops_user",
  "type": "text",
  "text": null,
  "media_ref": null,
  "received_at": "2026-10-18T12:00:00Z"
}
```

Dedupe key: `INMSG#{action_id}` (section 5). An action whose engagement is no longer waiting is ignored and logged, without a task-token call.

The route is `POST /incidents/{id}/actions` with `confirm_transfer`, `pick_option`, or `cancel`. The REST dashboard handler queues those verbs and serves incident reads. `oerf-action-handler` has no routes and does not call `SendTaskSuccess`.

`cancel` enters through this queue. The inbound handler stops the execution ingest started (`states:StopExecution` on that machine's executions only). The execution name is `{tenant}-{incident}` after characters outside `A-Za-z0-9_-` are replaced with `-`, the same value ingest passes to `StartExecution`. A pair longer than 80 characters keeps a 20-character tenant prefix, an 8-character SHA-256 of the pair, and the start of the incident id. Inbound rebuilds that name from the stored tenant and incident id under `STATE_MACHINE_ARN`. The handler then sets the incident to `CANCELLED` through the repository, which writes the timeline event and releases the shipment lock (ADR-019). It does not call `states:SendTaskSuccess`. A duplicate `action_id`, or an incident already `CLOSED` or `CANCELLED`, does not call `StopExecution` again. `ExecutionDoesNotExist` means the execution is already finished and is not an error. Authorised roles are `platform_admin`, `tenant_admin`, and `ops_user`. Any other role is ignored. The queued `role` is the token role, not a client field. When `engagement_id` is present, the tenant cancelled is that stored engagement's tenant. Otherwise it is the stored incident's tenant. A message `tenant_id` that does not match the stored engagement is ignored.

## 4. Event envelopes

### 4.1 TemperatureReading

The simulator keeps `tenant_id` and `shipment_id` on `Detail`. Bus name: `oerf-events`.

```json
{
  "Source": "sim.reefer",
  "DetailType": "TemperatureReading",
  "EventBusName": "oerf-events",
  "Time": "2026-10-20T10:16:00Z",
  "Detail": {
    "tenant_id": "t1",
    "shipment_id": "PH-2841",
    "device_id": "RF-7781",
    "ts": "2026-10-20T10:16:00Z",
    "temperature_c": 8.1,
    "lat": 17.44,
    "lon": 78.38,
    "seq": 412
  }
}
```

Ingest loads `PK=DEVICE#{device_id}`, `SK=META` on the routing table. That item's tenant and shipment are the ones used to open or update the incident. The row also carries `domain`, `subject_type`, and `subject_id` (ADR-044 §4). `tenant_id`, `shipment_id`, and `asset_id` stay. For cold chain, `subject_type` is `shipment` and `subject_id` is the shipment id. Ingest uses the device's `domain` when it is set. Otherwise a tenant whose `META.domains` has exactly one id uses that id. A domain the tenant does not subscribe to, a device registered to another tenant, or several subscriptions with no device domain is `unresolvable_domain`: the event is ignored and no incident is opened. The event is also dropped when `Detail.tenant_id` is present and differs from the registry tenant. An unknown device is dropped.  writes the row through `register_device`. Demo rows come from `sim/seed/*/shipments.json` (`device`, `truck`) and the tenant's `domains` list. Ingest only reads the row. The EventBridge rule matches source and detail-type only. Thresholds stay in tenant config.

### 4.2 Lifecycle

```json
{
  "source": "oerf.incident",
  "detail-type": "IncidentStateChanged",
  "detail": {
    "tenant_id": "t1",
    "incident_id": "INC-000123",
    "from_state": "OPEN",
    "to_state": "DIAGNOSING",
    "version": 2,
    "emitted_at": "2026-10-18T12:00:00Z"
  }
}
```

`from_state` and `to_state` are states in [oerf/platform/incidents/repository.py](../oerf/platform/incidents/repository.py) (`OPEN`, `DIAGNOSING`, `ASSESSING`, `AWAITING_APPROVAL`, `SECURING_FACILITY`, `ESCALATED`, `IN_TRANSIT`, `VERIFYING`, `CONTAINED`, `REOPENED`, `AWAITING_DISPOSITION`, `CLOSED`, `CANCELLED`). The stream path is the only consumer. A future EventBridge put uses this body unchanged.

### 4.4 WhatsApp event destination

Context `whatsapp:wabaId` is empty by default. When it is a `waba-...` id, `OerfComputeStack` does two things and otherwise leaves the inbound topic unchanged.

The inbound topic policy allows `social-messaging.amazonaws.com` to call `sns:Publish` on that topic. Both conditions are `StringEquals`: `aws:SourceAccount` is this account, and `aws:SourceArn` is `arn:aws:social-messaging:{region}:{account}:waba/{id}`. `{id}` is context `whatsapp:wabaId` with a leading `waba-` removed. `get_linked_whatsapp_business_account` returns that resource segment without the prefix. The API id stays the prefixed `waba-...` value.

A custom resource calls `PutWhatsAppBusinessAccountEventDestinations` with `id` set to the WABA id and one destination, the topic ARN. Delete calls the same API with `eventDestinations` set to `[]`. The API allows 0 or 1 items, and 0 clears the destination. The physical id is the WABA id. The handler role may call `social-messaging:PutWhatsAppBusinessAccountEventDestinations` and `social-messaging:GetLinkedWhatsAppBusinessAccount` on that WABA ARN, and write its own log group.

The inbound topic is created without a customer-managed KMS key. There is no key policy grant. An AWS owned key has no policy to edit.

Context `whatsapp:sharedInboundTopicArn` is empty by default. `stage=main` fails synthesis when it is set. `stage=dev` accepts only an SNS topic ARN in this stack's account and region. When it is set, the dev inbound queue subscribes to that imported topic and not to the dev topic. The subscription uses the same defaults as main's queue subscription: protocol `sqs`, raw message delivery off, no filter policy, and no subscription redrive. The queue's own redrive stays `maxReceiveCount` 3. The dev topic remains, with its SSL-only publish deny and with no queue grant. Main's topic policy is not part of the dev template. The dev queue policy allows `sqs:SendMessage` from `sns.amazonaws.com` when `aws:SourceArn` is the shared topic and `aws:SourceAccount` is this account, and it still denies non-SSL.

### 4.3 SQS inbound envelope

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "https://oerf.local/interfaces/inbound-message.json",
  "type": "object",
  "additionalProperties": false,
  "required": ["channel", "received_at"],
  "properties": {
    "tenant_id": { "type": ["string", "null"] },
    "incident_id": { "type": ["string", "null"] },
    "engagement_id": { "type": ["string", "null"] },
    "channel": { "enum": ["whatsapp", "sms", "rcs", "email", "dashboard"] },
    "provider_msg_id": { "type": ["string", "null"] },
    "context_msg_id": { "type": ["string", "null"] },
    "action_id": { "type": ["string", "null"] },
    "action": { "enum": ["confirm_transfer", "pick_option", "cancel", null] },
    "option_id": { "type": ["string", "null"] },
    "user_id": { "type": ["string", "null"] },
    "role": { "enum": ["platform_admin", "tenant_admin", "ops_user"] },
    "type": { "enum": ["button", "text", "image", "audio", "document"] },
    "text": { "type": ["string", "null"] },
    "media_ref": { "type": ["string", "null"] },
    "received_at": { "type": "string", "minLength": 1 }
  }
}
```

Provider messages may omit tenant and incident until correlation fills them. Dashboard messages include both before they are queued. `tenant_id` on a dashboard message is the token claim.

Pre-correlation WhatsApp normalization is `NormalizedMessage` in [oerf/platform/inbound/normalize.py](../oerf/platform/inbound/normalize.py): `provider_msg_id`, `channel`, `sender`, `received_at`, `text`, `type` (`text|image|audio|document`), `media[]`. That model covers WhatsApp only. SMS, RCS, email, and dashboard are still this queue schema.

## 5. Inbound, JOIN, and correlation

### Phase 1 free-text driver reply contract

A correlated inbound message resumes the existing engagement task token through the inbound handler. Inbound remains the only task-token resumer; it does not call AgentCore. Known buttons and policy-scoped keywords are mapped by deterministic Interpret rules and bypass AgentCore. Only an otherwise-unmatched free-text reply whose `policy_id` is `critical_field` (driver diagnose) may be offered to the optional `task=interpret` classifier after the task token has resumed. Any other policy, or a missing policy, maps that reply to `clarify` and does not call the classifier or read the tenant table.

The classifier's proposal has exactly these keys:

```json
{
  "category": "answer",
  "intent": "unit_running",
  "fields": {},
  "confidence": 0.91
}
```

- `category` is the corpus `expected_intent` / FR-M3 evaluation label: `answer`, `decline`, `help`, `concern`, `call-me`, or `unrelated`. It is not the dataset's descriptive slice label (such as `clean_code`, `hinglish`, or `driving_safety`); that descriptive label stays in the evaluation corpus only.
- Proposed `intent` must be one of the ASL routing values: `unit_running`, `unit_stopped`, `unknown`, `decline`, `call_me`, or `clarify`. The corpus label `answer` is never an ASL route. These values are proposals only; deterministic Interpret rules set the final `intent` and `valid`.
- `fields` is an object with no keys other than `fault_code` (string) and `setpoint_temp_c` (number). Extracted fault codes remain unverified proposals: `fault_code` is accepted into the final response only after the existing tenant `EvidencePolicy.knows_fault_code` catalog check succeeds. A missing or unreadable tenant catalog fails closed. `sim/seed/t1/faultcodes.json` writes synthetic demo rows for E17, E05, E22, and E09 so the t1 demo can accept them; that file is not an authoritative catalog. Other tenants still have no rows and fail closed. Do not add a global allow-list or bypass the tenant policy.
- `confidence` is a finite number in the inclusive range [0, 1]. It is advisory metadata, not authority to route or validate. A result below the configured deterministic acceptance floor, or with no usable floor, is unusable and maps to clarification;  must document the floor it implements.

The workflow's `$.response` contract is `{category, intent, valid, fields, confidence, evidence_refs}`. `category` is the validated corpus label, distinct from the ASL `intent`. `intent` and `valid` are set by deterministic rules, never copied as authoritative model decisions. `fields` contains only allow-listed, policy-validated values; `evidence_refs` is `[]` for text-only Phase 1. The mapping and outcome are:

| Corpus `expected_intent` / `response.category` | Final ASL `response.intent` | Deterministic result | Existing engagement outcome |
| --- | --- | --- | --- |
| `answer` | `unit_running`, `unit_stopped`, or `unknown` (use `unknown` when state is not clearly supported) | `valid: true` only for a schema- and policy-valid answer; fault-code fields must pass tenant catalog policy | `AcknowledgeType?` → `AcknowledgeReply` → `Answered` |
| `decline` | `clarify` | `valid: false`. A decline is not a diagnosis on `critical_field` | Existing `ResetLadder`; do not consume the reply |
| `call-me` | `call_me` | Valid callback request | Existing `HandleCallback` |
| `help`, `concern`, `unrelated` | `clarify` | `valid: false` | Existing `ResetLadder`; do not consume the reply |
| Unmatched, malformed, out-of-range/low-confidence, unavailable, guardrail-blocked, or timed out | `clarify` | `valid: false` | Existing `ResetLadder`; do not consume the reply |

A valid unit-state free-text answer may be represented as:

```json
{
  "category": "answer",
  "intent": "unit_running",
  "valid": true,
  "fields": {"setpoint_temp_c": 5.0},
  "confidence": 0.91,
  "evidence_refs": []
}
```

This example assumes the deterministic rules validate the state and numeric field. A proposed fault code absent from the tenant catalog is not copied into validated `fields` and cannot make the answer valid. The final response is workflow data. Classifier proposals are not stored. A reply whose task token is not being waited on is the exception: inbound stores the sanitized callback object on the incident `ENG#` document so the next cadence send can hand it to Interpret. Never write reply text, prompts, raw model output, or model proposals to logs or traces. The existing inbound cap is 4,000 characters; any absent, malformed, low-confidence, blocked, unavailable, or timed-out classifier result fails closed to `clarify` and `ResetLadder`. The classifier adds no media interpretation, facility or operations classification, or generated chat.

Order for a provider message:

1. Dedupe. Duplicate `INMSG#` rows are dropped.
2. Opt-out keywords (`STOP`, `UNSUBSCRIBE`, and the tenant's local equivalents) before correlation. Set opt-in false and stop that contact's engagements.
3. `JOIN` (exact text, case-insensitive) when `PHONE#{e164}` has no item whose sort key is a non-sandbox tenant. A number registered to any non-sandbox tenant is not joined. A repeat `JOIN` returns that judge's existing sandbox shipment. The daily counter is `PK=SANDBOX#JOINS#{date}`, `SK=META`, conditional increment while `count` is below `sandbox.max_joins_per_day` (platform setting, default 20). Over the cap, the reply logical name is `sandbox_full`. Under the cap, the sandbox tenant gains a contact (opted in) and a shipment, and the logical reply is `judge_welcome`. Both replies go out through the channel router. `JOIN` runs only when `SANDBOX_JOIN_ENABLED` is true (dev). `JOIN DRIVER` (exact text, case-insensitive, after `JOIN` handling) runs only when `AUDIENCE_JOIN_ENABLED` is true on dev and is ignored on main together with `JOIN`. Audience join registers the sender on the audience tenant (ADR-040), assigns a free pool shipment when `created`, and maps outcomes to catalog logical names: `audience_join_welcome`, `audience_join_duplicate`, `audience_join_rejected`, `audience_join_daily_full`, and `audience_join_pool_full`. After a non-ignored audience outcome, inbound best-effort invokes `oerf-channel-router` asynchronously with dedupe key `audience-join:{provider_msg_id}` and `incident_id` `AUDIENCE-JOIN`: `EngagementSendOneWay` with `role` `driver` when the outcome carries a `contact_id`, otherwise a direct recipient send with rendered WhatsApp text for `daily_full` and `pool_full`. Router or invoke failure does not fail inbound processing.
4. Correlation. `context_msg_id` loads `OUTMSG#{id}`. A miss, and a reply with no context id, load `ADDR#{channel}#{address}`. Exactly one match is used. Zero or several are ignored; the handler does not send a disambiguation reply. `SendWhatsAppMessage` `messageId` and the Meta wamid on `context.id` are different ids. The router stores each id the send response carries. A status-only webhook stores `statuses[].id` on `OUTMSG#` when that recipient has one waiting engagement. It does not resume. The channel router writes that address row, SK `ENG#{tid}#{iid}#{eid}`, when it registers an outbound message, and deletes it when the engagement leaves `WAITING`. A simulated provider result with a message id writes the same `OUTMSG#` and `ADDR#` rows and leaves the engagement `WAITING`, with `delivered` false. The address is the phone or email that was sent; it is not taken from the inbound body.
5. WhatsApp media is stored by End User Messaging `GetWhatsAppMessageMedia`. A `metadataOnly` call must return an allowed `mimeType` (`image/jpeg`, `image/png`, `image/webp`, `application/pdf`) and a `fileSize` at or under `INBOUND_MEDIA_MAX_BYTES` (default 10 MB). The handler then signs a presigned PUT for `tenants/{tenant_id}/inbound/{sha256(message_id)}/{uuid}{ext}` with SigV4 in `us-east-1`, a 300 second expiry, and no extra headers. It does not set server-side encryption; the evidence bucket default SSE-KMS `aws/s3` applies. A second call passes that URL as `destinationS3PresignedUrl`. The handler does not download the bytes and does not read a Meta token. A disallowed type, an oversize file, or an invalid media id is acknowledged and omitted from the callback. Throttling and a 5xx are retried. A missing origination phone id fails closed. The handler then calls `states:SendTaskSuccess` on the current rung token. Classification happens in the engagement Interpret step (ADR-017), not here. Vision later writes `evidence_analysis` and `evidence_verification` on incident META.

Dashboard messages skip steps 2–4 and correlate on `engagement_id`.

The handler resumes only when the resolved sender's `tenant_id` and `contact_id` both match the correlated engagement: a quoted message id cannot cross a tenant boundary, and a shared number stays bound to the party that was contacted. When that engagement is `WAITING` but `SendTaskSuccess` returns `TaskTimedOut`, `TaskDoesNotExist`, or `InvalidToken`, there is no live wait: the handler marks the row `ANSWERED`, stores the sanitized callback object on the `ENG#` document, and acknowledges the record. The reply text is not logged. A row that is already not `WAITING` is ignored and is not rewritten. Every duplicate, unknown, invalid, or mismatched record is acknowledged and logged without a callback. An event this stage does not own writes nothing, including no `INMSG#` row, and logs `inbound.ignored reason=not_owned` with `kind` `status`, `button`, `text`, `opt_out`, or `media`. A status whose recipient has one waiting engagement, and a reply with exactly one waiting engagement for that sender, stay owned. `STOP` and `UNSUBSCRIBE` are recorded only for a sender already in this stage's phone registry. A WhatsApp image, audio, document, video, or sticker id is copied onto the normalized message so an unmatched photo is acknowledged instead of retried.

`oerf.platform.inbound.handler` covers steps 1 and 2, step 3 when `SANDBOX_JOIN_ENABLED` and/or `AUDIENCE_JOIN_ENABLED` allow it, both halves of step 4, media storage in step 5, and the resume. Sandbox `JOIN` and audience `JOIN DRIVER` acknowledgements use `lambda:InvokeFunction` on the stage channel-router ARN (scoped like reroute ack in v1.74). Sandbox logical names are `judge_welcome` and `sandbox_full` with dedupe `sandbox-join:{provider_msg_id}` and `incident_id` `SANDBOX-JOIN`.

Dedupe item, agreed by the spec and [oerf/platform/inbound/dedupe.py](../oerf/platform/inbound/dedupe.py):

| Key | Value |
| --- | --- |
| Table | routing |
| PK | `INMSG#{provider_msg_id}` or `INMSG#{action_id}` |
| SK | `META` |
| Retention | 7 days from accept time, not from `received_at`. `expires_at` is a number of epoch seconds (§6.1). |

Correlation keys, agreed by the LLD and [oerf/platform/storage/dynamo.py](../oerf/platform/storage/dynamo.py):

| Key | Item |
| --- | --- |
| `OUTMSG#{provider_msg_id}` | Outbound id → tenant, incident, engagement. SK `ENG#{tid}#{iid}#{eid}`. |
| `ADDR#{channel}#{address}` | Address → open engagements. Same engagement SK. |
| `PHONE#{e164}` | SK `TENANT#{tid}#CONTACT#{cid}`. JOIN guard and correlation fallback (ADR-029). |

## 6. Repository access patterns

`PK=TENANT#{tid}#INC#{iid}`, `SK=META`. Create writes `domain`, the domain ingest resolved for this incident (ADR-044 §4), and `product_profile_id`, the profile ingest resolved from the shipment row. The `config_snapshot` is the configuration resolved for that same domain. Timeline rows: `SK=EVT#{iso-timestamp}#{seq}`. Temperature rows, written by `IncidentStore.record_reading` only while `OPEN_INCIDENT` is present and the incident is not terminal: `SK=READ#{ts}#{seq}#{sha256}`. `ts` is `YYYY-MM-DDTHH:MM:SSZ`. `seq` is twelve digits. `sha256` is the hex SHA-256 of `event_id`. Stored attributes are `pk`, `sk`, `tenant_id`, `ts`, `temperature_c`, and `expires_at` (epoch seconds of `ts` plus 90 days). `device_id`, coordinates, `shipment_id`, and `event_id` are not attributes. A second put of the same key does not replace the row.

Ingest writes the authoritative key. The retired trigger route no longer writes a separate incident item.

Lock item (ADR-016): `PK=TENANT#{tid}#SHIP#{sid}`, `SK=OPEN_INCIDENT`, conditional put, deleted on close or cancel.

| # | Pattern | Table | Key |
| --- | --- | --- | --- |
| 1 | Tenant profile, including `domains` | tenant | `PK=TENANT#{tid}`, `SK=META` |
| 2 | Active domain config | tenant | `SK=CONFIG#{d}#ACTIVE`, then `SK=CONFIG#{d}#v{n}` |
| 3 | Config versions | tenant | `SK` begins_with `CONFIG#{d}#v` |
| 4 | Cadence, comms profile, calendar | tenant | `SK=CADENCE#{p}#v{n}`, `COMMS#{p}#v{n}`, `CALENDAR#{id}` |
| 5 | Contacts, facilities, fault codes | tenant | `SK` begins_with `CONTACT#`, `FACILITY#`, `FAULTCODE#` |
| 6 | Shipment | tenant | `SK=SHIPMENT#{id}` |
| 7 | Config audit | tenant | `SK` begins_with `AUDIT#` |
| 8 | Device → tenant, asset, shipment, domain, subject | routing | `PK=DEVICE#{id}`, `SK=META` |
| 9 | Open incident for a shipment | incident | lock item, pattern above |
| 10 | Full incident | incident | `PK=TENANT#{tid}#INC#{iid}` |
| 11 | Timeline in order | incident | `SK` begins_with `EVT#` |
| 12 | Incidents by status | incident GSI1 | `GSI1PK=TENANT#{tid}#STATUS#{state}`, `GSI1SK=opened_at` |
| 13 | Reply by outbound id | routing | `PK=OUTMSG#{id}` |
| 14 | Open engagements for an address | routing | `PK=ADDR#{channel}#{address}` |
| 15 | Inbound dedupe | routing | conditional put `PK=INMSG#{id}`, `SK=META` |
| 16 | Domain template | platform | `PK=DOMAIN#{d}`, `SK=TEMPLATE#v{n}` |
| 17 | Phone registry | routing | `PK=PHONE#{e164}` |
| 18 | Sandbox JOIN counter | routing | `PK=SANDBOX#JOINS#{date}`, `SK=META` |
| 19 | Platform settings | platform | `PK=SETTINGS`, `SK=PLATFORM` |
| 20 | Temperature readings in order | incident | `SK` begins_with `READ#` |
| 21 | One-way send dedupe | routing | conditional put `PK=TENANT#{tid}#OUTBOX#{dedupe_key}`, `SK=META` |

Pattern 12 is deployed on the incident table (`GSI1`, projection ALL). Create and state transitions write `GSI1PK=TENANT#{tid}#STATUS#{state}` and `GSI1SK=opened_at`. `GET /incidents` queries that index once per state ([ADR-035](adr/ADR-035-incident-gsi1.md)). Other tables have no GSI.

### 6.1 DynamoDB retention

`expires_at` is a number of Unix epoch seconds. DynamoDB TTL on that attribute is enabled on the incident table and the routing table, and on no other table. Each table has one TTL attribute. Deletion can lag by hours, so readers still compare `expires_at` with the clock.

| Item | Table | Key | Retention | TTL deletes the row |
| --- | --- | --- | --- | --- |
| `INGEST#` | incident | `PK=INGEST#{event_id}`, `SK=META` | 7 days from accept | yes |
| `READ#` | incident | `PK=TENANT#{tid}#INC#{iid}`, `SK=READ#{ts}#{seq}#{sha256}` | 90 days from the reading `ts`. `expires_at` is epoch seconds of `ts` plus 90 days. Attributes: `pk`, `sk`, `tenant_id`, `ts`, `temperature_c`, `expires_at`. | yes |
| `QA_REVIEW` | incident | `PK=TENANT#{tid}#INC#{iid}`, `SK=QA_REVIEW` | 7 days from callback-token write | yes. Contains the private Step Functions task token while a human QA review is pending. |
| `DEBOUNCE#` | incident | `PK=DEBOUNCE#{tid}#{shipment_id}#{device_id}`, `SK=META` | 10 minutes from the reading | yes |
| `INMSG#` | routing | `PK=INMSG#{id}`, `SK=META` | 7 days from accept, not from `received_at` | yes |
| `OUTBOX#` | routing | `PK=TENANT#{tid}#OUTBOX#{dedupe_key}`, `SK=META` | 7 days from the sent or simulated result. Attributes: `pk`, `sk`, `tenant_id`, `dedupe_key`, `status`, `expires_at`, and `provider_msg_id` when one was returned. Written only after `sent` or `simulated`. | yes |
| `OUTMSG#` | routing | `PK=OUTMSG#{provider_msg_id}`, `SK=ENG#{tid}#{iid}#{eid}` | 90 days from registration | yes |
| `ADDR#` | routing | `PK=ADDR#{channel}#{address}`, `SK=ENG#{tid}#{iid}#{eid}` | until the engagement leaves `WAITING` | no. `expires_at` is not written; the row is deleted then. |
| `SBXSESSION` | tenant | `PK=TENANT#sbx`, `SK=SBXSESSION#{e164}` | 24 hours in the application | no. The row stays so an expired or opted-out session can still be read. |
| `WS#` | routing | `PK=WS#{connection_id}`, `SK=METADATA` | 24 hours from the write | yes |
| `WS_SUB#` | routing | `PK=WS_SUB#{tid}`, `SK=CONN#{connection_id}` | 24 hours from the subscribe write | yes |
| `MSG#` | routing | `PK=TENANT#{tid}#INCIDENT#{iid}`, `SK=MSG#{message_id}` | 7 days from the send record | yes. Legacy `router.handler` audit row only. No `task_token`. |

`ACTIVE_TASK_TOKEN` and `MSG_CORRELATION#` are not written. `MSG#` does not store a task token. The engagement send path stores the token on incident `ENG#` and correlates on `OUTMSG#`. Reset still deletes leftover `ACTIVE_TASK_TOKEN` rows from older deploys.

These items are not written with `expires_at` and must not expire: incident `SK=META`, timeline `EVT#`, the `OPEN_INCIDENT` lock, the engagement item `SK=ENG#{eid}` on the incident table, `CONTACTENG#`, and tenant config rows (`CONFIG#`, `CADENCE#`, `COMMS#`, `CALENDAR#`, contacts, facilities, fault codes, shipments, audit).

No item writes an attribute named `ttl`. Expiry is `expires_at`, a number of epoch seconds.

S3 prefixes start with `tenants/{tid}/`.

### 6.2 Object storage retention

Evidence objects expire 90 days after they are written. A noncurrent evidence version expires 30 days after it is replaced. Report objects are the audit record and are not expired. A noncurrent report version expires 90 days after it is replaced. Both buckets keep versioning on.

## 7. API and WebSocket events

### 7.1 Incident reads

`oerf-http-api` has no routes. `GET /incidents` and `GET /incidents/{id}` are on the OerfApiStack REST API (`RestApiUrl`, `oerf.platform.api.dashboard.handler`). Cognito JWT. The desk `config.json` `apiUrl` is that URL.

| Route | Contract |
| --- | --- |
| `GET /incidents/{id}` | Incident for the token tenant and path id. META fields: `incident_id`, `tenant_id`, `shipment_id`, `domain`, `state`, `stage`, `version`, `reason`, `opened_at`, `config_version`, `config_snapshot`, `product_profile_id`. `domain` is null when the incident was opened before it was stored. `version` is `event_seq` when `version` is absent. `range_c` and `allowance_remaining` use the profile named by `product_profile_id` in the pinned snapshot. A META row without that id uses the shipment row (`PK=TENANT#{tid}`, `SK=SHIPMENT#{sid}`, `product_profile` or `product_profile_id`). Both are null when that profile is unknown. `allowance_remaining` is also null when the readings cannot compute it. The first snapshot profile is not used. Also `driver_label` (a name, blank when it looks like a phone), `qa_review_pending` (true only while `SK=QA_REVIEW` exists; the token is not returned), `evidence` (`fault_codes`, plus `photos` when `last_analyzed_key` is set), `recommendation`, `options`, `engagement_id`, `engagement_status`, `timeline`, and `readings`. Timeline and readings are the tenant's incident partition, `EVT#` and `READ#`, paged, oldest first. `pk`, `sk`, task tokens, and raw step output stay off the wire. |
| `GET /incidents` | List for the token tenant. Blocked on GSI1 (pattern 12). Each row is `incident_id`, `state`, `stage`, `version`, and `shipment_id` when META has one. |
| `GET /desk/metadata` | The token tenant's desk contract. `domain` (the one named by `?domain=`, else the first subscribed), `domains` (every subscribed domain, in stored order), `pack` (`pack.json`), `desk` (`labels`, `units`, and workflow-owned `stages` / `states`), `schema` (the pack's `domain_schema`, not the legacy `schema.json`), and `settings` (defaults merged with the tenant config; tenant/platform admin only). `404 domain_not_subscribed` when `?domain=` names a domain the tenant does not subscribe, `403 tenant_required`, `503 configuration_invalid`. Settings may include a Drivers roster UI that calls the driver routes below. |
| `DELETE /admin/tenants/{tenant_id}/config` | Platform-admin-only deletion of that tenant's CONFIG/DRAFT/ACTIVE rows on the tenant table. Does not delete the tenant META row, incidents, resources, routing rows, S3 objects, or Cognito users. `403 forbidden` for non-platform admins; `200 {deleted_config_rows}` on success. The bare `DELETE /admin/tenants/{id}` route is not supported. `scripts.provision_tenant --delete-config` performs the corresponding operator action with explicit stage protection. |
| `GET /drivers` | Audience and team drivers for the token tenant. Each row: `contact_id`, `name`, `number` (masked, never E.164), `shipment_id` when assigned, `audience` (`true` for `AUD-*`). `403 tenant_required`. |
| `POST /shipments/{shipment_id}/driver` | Assign one shipment to a driver `contact_id` in the body. `tenant_admin` or `platform_admin` only. Audience `AUD-*` assignment follows pool rules. `200` with `shipment_id` and `contact_id`; `404 not_found` when the shipment or contact is missing. |
| `DELETE /drivers/{contact_id}` | Remove an audience driver (`AUD-*` only). `tenant_admin` or `platform_admin` only. Restores the seeded team driver on that shipment and clears routing `PHONE#` / audience rows. `403 forbidden` for seeded `C-*` team contacts or when remove is not allowed. `200` with `removed`. |

Dashboard `POST /incidents/{id}/actions` is section 3.2 on the same REST API. Ingest (`sim.reefer` / `TemperatureReading`) is the only way an incident and its execution start.

### 7.2 Subscribe

WebSocket API `oerf-ws-api`, stage `prod`. `$connect` is authorized. The client sends the Cognito access token as the `token` query parameter. The authorizer accepts that token when `token_use` is `access`, it has not expired, `GetUser` succeeds, and `client_id` is the HTTP API client or the dashboard hosted-UI client. The dashboard client id is SSM `/oerf/ws-allowed-clients/dashboard`, written by `OerfApiStack`, because that stack already depends on the authorizer's stack. The authorizer binds the connection to `custom:tenant_id`.

Route `subscribe`. Two scopes, both the bound tenant:

```json
{ "scope": "incident", "incident_id": "INC-000123" }
```

```json
{ "scope": "tenant" }
```

`incident` requires `incident_id`. `tenant` rejects `incident_id`. A body `tenant_id` is not a field; a client that sends one fails validation. The values `ALL` and `*` are rejected. A missing incident id is rejected.

Connection items stay on the routing table: `PK=WS#{connection_id}` / `SK=METADATA`, and `PK=WS_SUB#{tenant_id}` / `SK=CONN#{connection_id}`, with `scope` and, for incident scope, `incident_id`.

### 7.3 Dashboard events

Shared by ingest and the step handlers. Times are UTC `YYYY-MM-DDTHH:MM:SSZ`.

`version` is the integer `version` on incident META when that attribute exists, otherwise `event_seq`, otherwise `1`. `stage` is `stage` when that attribute is set, otherwise `current_stage`, otherwise `state`. `emitted_at` is the time the broadcaster built the message.

The envelope is exactly these keys. `scope` is not a field. The subscription row chooses which `data` object is sent. Adding a `data` key is a minor version of this contract.

Incident scope (`event_type` `INCIDENT_UPDATE`). `data` is `incident_id`, `state`, `stage`, and integer `version`, plus `updated_at` when the image has one. `incident_id` is the same value as the envelope. `version` is the same integer as the envelope. `state` and `stage` are always present. `updated_at` is copied only when it is `YYYY-MM-DDTHH:MM:SSZ` or a non-negative integer epoch second. `opened_at`, `recommended_option`, and `option_ids` are not sent. The desk also allows `config_version`, `from_state`, `latest_reading`, `shipment_id`, `timeline`, and `to_state`; this broadcaster does not send them.

```json
{
  "event_type": "INCIDENT_UPDATE",
  "tenant_id": "t1",
  "incident_id": "INC-000123",
  "version": 4,
  "emitted_at": "2026-10-18T12:00:00Z",
  "data": {
    "incident_id": "INC-000123",
    "state": "VERIFYING",
    "stage": "verify",
    "updated_at": "2026-10-18T12:00:00Z",
    "version": 4
  }
}
```

Tenant-list scope (`event_type` `INCIDENT_SUMMARY`). `data` is exactly these four fields:

```json
{
  "event_type": "INCIDENT_SUMMARY",
  "tenant_id": "t1",
  "incident_id": "INC-000123",
  "version": 4,
  "emitted_at": "2026-10-18T12:00:00Z",
  "data": {
    "incident_id": "INC-000123",
    "state": "VERIFYING",
    "stage": "verify",
    "version": 4
  }
}
```

Neither payload carries a raw DynamoDB image, `opened_at`, `recommended_option`, `option_ids`, `timeline`, `evidence_analysis`, message text, phone numbers, names, task tokens, prompts, images, or model output. A record whose key is not `TENANT#{tid}#INC#{id}` / `META`, or that has no tenant id and incident id, is skipped. `REMOVE` is skipped. This contract has no removed event. A connection subscribed to tenant A never receives tenant B. An incident subscription receives only that incident's `INCIDENT_UPDATE`. A row whose `scope` is missing, `ALL`, or `*` receives nothing. A `scope` of `tenant` is the tenant list and receives `INCIDENT_SUMMARY` only.

## 8. Handler entry points

IAM column is the target. Current wildcards are called out and are not the target.

| Module | Function | Trigger | IAM target | Status |
| --- | --- | --- | --- | --- |
| `domains.cold_chain_excursion.steps.context` | `handler` | Step Functions `GatherContext` | Read tenant and incident for the execution's tenant. No messaging, no task token. | `oerf-step-context` |
| `domains.cold_chain_excursion.steps.open` | `handler` | Step Functions `OPEN` | Get the incident ingest opened and pin its config snapshot. Put the step result. No messaging, no task token. | `oerf-step-open` |
| `domains.cold_chain_excursion.steps.approval` | `handler` | Step Functions `Approval` (`waitForTaskToken`) | Read the incident and pinned config. Record the approver's verdict or an in-limits auto-proceed. No send; the router sends and inbound resumes the token. | `oerf-step-approval` |
| `domains.cold_chain_excursion.steps.secure_facility` | `handler` | Step Functions `SecureFacility` | Read the pinned facility catalog and incident state. Write the facility gate. No messaging. | `oerf-step-secure-facility` |
| `domains.cold_chain_excursion.steps.record_containment` | `handler` | Step Functions `RecordContainment` | Move `VERIFYING` → `CONTAINED`. Put the step result. No messaging. | `oerf-step-record-containment` |
| `domains.cold_chain_excursion.steps.begin_disposition` | `handler` | Step Functions `BeginDisposition` | Move `CONTAINED` → `AWAITING_DISPOSITION`. Put the step result. No messaging. | `oerf-step-begin-disposition` |
| `domains.cold_chain_excursion.steps.handle_reopen` | `handler` | Step Functions `HandleReopen` | Move a rejected review back to `REOPENED`. Put the step result. No messaging. | `oerf-step-handle-reopen` |
| `domains.cold_chain_excursion.steps.generate_report` | `handler` | Step Functions `GenerateReport` | Read the incident META, `EVT#`, and `READ#` rows. Write one immutable report object. No SES, no messaging. | `oerf-step-generate-report` |
| `domains.cold_chain_excursion.steps.no_response` | `handler` | Step Functions `NoResponse` | Read the incident and record the expired approval wait. Does not move the incident. No messaging. | `oerf-step-no-response` |
| `domains.cold_chain_excursion.steps.diagnose` | `handler` | Step Functions `Diagnose` | Get incident and tenant. Put the step result. Query `FACILITY#` on the tenant table. No update, no send, no task token. Policy id is the pinned `driver.diagnose` entry. | `oerf-step-diagnose` |
| `domains.cold_chain_excursion.steps.assess` | `handler` | Step Functions `Assess` | Read incident and config snapshot. Write `OPTION#` items. No messaging. | `oerf-step-assess` |
| `domains.cold_chain_excursion.steps.act` | `handler` | Step Functions `Act` | Read/write incident state for act transitions. Sends go through the router, not from this role. | `oerf-step-act` |
| `domains.cold_chain_excursion.steps.verify` | `handler` | Step Functions `VerifyLoop` | Read incident and readings. Write containment state. | `oerf-step-verify` |
| `domains.cold_chain_excursion.steps.qa` | `handler` | Step Functions `QA` | Read incident and report pointer. No SES. | `oerf-step-qa` |
| `domains.cold_chain_excursion.steps.close` | `handler` | Step Functions `Close` | Write `CLOSED`, delete the lock item. No messaging. | `oerf-step-close` |
| `domains.cold_chain_excursion.steps.record_failure` | `handler` | Step Functions `RecordFailure` | Get and put on the incident table. No update, no delete, no tenant-table read. Leaves `incident_state` unchanged. | `oerf-step-record-failure` |
| `domains.cold_chain_excursion.steps.escalate` | `handler` | Step Functions `Escalate` | Get, put, and update on the incident table. No delete. Writes `ESCALATED`, keeps the shipment lock, and records `workflow.escalation.notify`. The supervisor WhatsApp send is the parent ASL step `NotifySupervisor` (channel router), not this Lambda. | `oerf-step-escalate` |
| `domains.cold_chain_excursion.steps.cancel` | `handler` | Step Functions `Cancel` | Get, put, update, and delete on the incident table. Writes `CANCELLED` and releases the lock. | `oerf-step-cancel` |
| `domains.building_fire_alert.steps.fire_open` | `handler` | Step Functions `FireOpen` | Get the incident and pin its fire config. Put the step result. No messaging, no task token. | `oerf-fire-step-open` |
| `domains.building_fire_alert.steps.fire_context` | `handler` | Step Functions `FireContext` | Read the building, trigger, and nearest resources. No messaging. | `oerf-fire-step-context` |
| `domains.building_fire_alert.steps.fire_broadcast` | `handler` | Step Functions `FireBroadcast` | Record the roll-call recipient list and deadline. Sends go through the router's `EngagementBroadcast`. | `oerf-fire-step-broadcast` |
| `domains.building_fire_alert.steps.fire_assess` | `handler` | Step Functions `FireAssess` | Rank the nearest assembly point and fire station by distance. No messaging. | `oerf-fire-step-assess` |
| `domains.building_fire_alert.steps.fire_coordinate` | `handler` | Step Functions `FireCoordinate` | Record the coordination and the roles to notify. No messaging. | `oerf-fire-step-coordinate` |
| `domains.building_fire_alert.steps.fire_act` | `handler` | Step Functions `FireAct` | Record the evacuation notice. Sends go through the router. | `oerf-fire-step-act` |
| `domains.building_fire_alert.steps.fire_verify` | `handler` | Step Functions `FireVerify` | Check the roll call: everyone accounted for. Reports without moving. | `oerf-fire-step-verify` |
| `domains.building_fire_alert.steps.fire_record_accounted` | `handler` | Step Functions `FireRecordAccounted` | Move `VERIFYING` → `ACCOUNTED`. Put the step result. No messaging. | `oerf-fire-step-record-accounted` |
| `domains.building_fire_alert.steps.fire_begin_disposition` | `handler` | Step Functions `FireBeginDisposition` | Move `ACCOUNTED` → `AWAITING_DISPOSITION`. No messaging. | `oerf-fire-step-begin-disposition` |
| `domains.building_fire_alert.steps.fire_generate_report` | `handler` | Step Functions `FireGenerateReport` | Publish the incident report from the stored rows. No messaging. | `oerf-fire-step-generate-report` |
| `domains.building_fire_alert.steps.fire_close` | `handler` | Step Functions `FireClose` | Write `CLOSED`, record the disposition, release the lock. No messaging. | `oerf-fire-step-close` |
| `domains.building_fire_alert.steps.fire_no_response` | `handler` | Step Functions `FireNoResponse` | Record the expired roll call. Does not move the incident. | `oerf-fire-step-no-response` |
| `domains.building_fire_alert.steps.fire_note_send_issue` | `handler` | Step Functions `FireNoteSendIssue` | Note a partial/failed security or reminder send on the timeline and continue the roll call. Does not move the incident. | `oerf-fire-step-note-send-issue` |
| `domains.building_fire_alert.steps.fire_record_failure` | `handler` | Step Functions `FireRecordFailure` | Record a failed fire step. Leaves `incident_state` unchanged. | `oerf-fire-step-record-failure` |
| `domains.building_fire_alert.steps.fire_escalate` | `handler` | Step Functions `FireEscalate` | Writes `ESCALATED` and records the fire-brigade notice. | `oerf-fire-step-escalate` |
| `domains.building_fire_alert.steps.fire_cancel` | `handler` | Step Functions `FireCancel` | Writes `CANCELLED` and releases the lock. | `oerf-fire-step-cancel` |
| `oerf.platform.ingest.handler` | `handler` | EventBridge `sim.reefer` / `TemperatureReading` | Read routing device item and tenant config. `dynamodb:UpdateItem` on the tenant table for `COUNTER#INCIDENT` only. Transact incident META plus lock. `states:StartExecution` on `STATE_MACHINE_ARN` only. | deployed `oerf-ingest` |
| `oerf.platform.inbound.handler` | `handler` | SQS inbound queue | Read/write routing and incident. Write evidence objects to `tenants/{tenant}/inbound/{incident}/{message_sha256}/{uuid}{ext}`. `states:SendTaskSuccess` only; section 5 keeps reply classification in Interpret, so this role sends no `states:SendTaskFailure`. `states:StopExecution` on executions of `oerf-cold-chain` only. No direct WhatsApp/SMS/SES APIs; audience join acks use `lambda:InvokeFunction` on the stage channel-router ARN only. | deployed `oerf-inbound` |
| `oerf.platform.channels.router` | `handler` | Step Functions `SendViaRouter`, `SendOneWay`, `AcknowledgeReply`, `NotifyContinue`, `NotifyDivert`, and direct invoke | Read/write routing (`OUTMSG#`, `ADDR#`, `OUTBOX#`). Engagement sends also get, put, update, and transact on the incident table and read the tenant table. The only role with WhatsApp, SMS, and SES send. `INCIDENT_TABLE_NAME` and `TENANT_TABLE_NAME` are set. | deployed `oerf-channel-router` |
| `oerf.platform.report.generator` | `handler` | Step Functions | Read incident META, `EVT#`, and `READ#`. Write `REPORT_BUCKET_NAME` as versioned HTML (`reports/{tid}/{iid}/v{n}.html`) only when the key is absent. No SES. PDF is not a published artefact. | deployed `oerf-report-generator` |
| `oerf.platform.api.stream_broadcaster` | `handler` | Incident table stream | Read incident stream. Read routing subscriptions. Delete gone connections. `execute-api:ManageConnections` on this API. No Step Functions, no incident writes. No EventBridge `IncidentStateChanged` consumer. | deployed `oerf-stream-broadcaster` |
| `oerf.platform.api.ws_handler` | `handler` | `$connect`, `$disconnect`, `subscribe` | Read/write routing connection items only. | deployed `oerf-ws-handler` |
| `oerf.platform.api.ws_authorizer` | `handler` | WebSocket `$connect` authorizer | `cognito-idp:GetUser`. Write the connection binding. | deployed `oerf-ws-authorizer` |
| `oerf.platform.api.action_handler` | `handler` | none | No routes. The function and its name export stay until  so the deployed observability stack can update. Incident reads are the REST dashboard query function. | deployed `oerf-action-handler`, removed in |
| `oerf.platform.evidence.vision` | `handler` | EventBridge `Object Created` for `tenants/*/inbound/*/*/*.jpg`, `.png`, or `.webp` key patterns (five path segments) | Read evidence object. Write the evidence result on the incident. `bedrock:InvokeModel` on the approved model ARN. `bedrock:ApplyGuardrail` on the guardrail ARN and on `us.guardrail.v1:0` in us-east-1, us-east-2, and us-west-2. | deployed `oerf-evidence-analyzer` |
| AgentCore runtime | `oerf/platform/agent/agentcore/app.py` | Invoke from Interpret | Read incident and tenant tables. `bedrock:InvokeModel` on Nova Lite. `bedrock:ApplyGuardrail` on the guardrail ARN and on `us.guardrail.v1:0` in us-east-1, us-east-2, and us-west-2. Pull the CDK asset repository. No incident writes, no channel send, no task token. | synth when context `agentcore:enabled` is true; default false |

`oerf-cold-chain` invokes these functions by fixed name: `GatherContext`, `Diagnose`, `Assess`, `Act`, `VerifyLoop` (payload step `Verify`), `QA`, `Close`, `RecordFailure`, `Escalate`, and `Cancel`. `Assess` ranks after `EngageDriverDiagnosis` returns. The data stack writes `arn:aws:lambda:{region}:{account}:function:{name}` into the definition and does not reference `OerfComputeStack`. `NotifyContinue` and `NotifyDivert` invoke `oerf-channel-router` (`step_name` `EngagementSendOneWay`) after `Act`, when `$.workflow.action.kind` is `continue` or `facility`. A missing kind goes to `VerifyLoop`. After `Escalate`, `NotifyEscalation?` runs `NotifySupervisor` when `$.workflow.escalation.notify.message` is present: channel router `EngagementSendOneWay`, message `supervisor_escalation`, role from the notify payload, `ResultPath: null` so a send failure does not fail the execution. `OPEN`, `Approval`, `SecureFacility`, and every later cold-chain task that is not in that list still invoke `ColdChainWorkflowStub`.

`oerf-engage-party` invokes `oerf-engage-cadence` for `ComputeNextRung` and `AdvanceRung` (`oerf.platform.cadence.engage.handler`), `oerf-channel-router` for `SendViaRouter`, `SendOneWay`, `AcknowledgeReply`, and `SendFinalQuestion`, `oerf-engage-interpret` for `Interpret` (`oerf.platform.cadence.interpret.handler`), and `oerf-engage-lifecycle` for callback, ladder-reset, final-question preparation, and exhaustion steps (`oerf.platform.cadence.engagement_lifecycle.handler`). The lifecycle handler resolves the tenant's configured callback role and wait, records the requesting role, and routes the next rung to the mapped callback role; callback pause does not extend the original deadline. Final question is prepared by lifecycle code as inline text, bypasses template lookup (the MVP template entry is empty), and is sent through the same router/task-token contract as a normal rung; its timeout is bounded by the remaining final-question interval. Exhaustion returns the configured action as data and does not itself mutate incident state. After recall, it best-effort expires the waiting ENG/ADDR rows so inbound no longer treats that number as waiting on the exhausted engagement. `HandleCallback`, `ResetLadder`, `PrepareFinalQuestion`, and `ApplyExhaustAction` no longer point at the generic workflow stub.

`EngagementSendViaRouter` passes `step_name`, `task_token`, and `workflow` from `SendViaRouter` and `SendFinalQuestion`. The handler stores the token on `ENG#` and then calls `route_outbound`. That Lambda return is not the task success. Inbound remains the only `SendTaskSuccess` caller. `RecallAnswer` calls the same step with `workflow` and no task token. When the `ENG#` row is `ANSWERED`, a reply with text is stored, and `workflow.response.intent` is not `clarify`, the return is `{status: already_answered, reply: <stored callback>}`. `AlreadyAnswered?` sends that object through `UseStoredReply` to `$.reply` and then `Interpret`. The return is `{status: pending, reply: null}` when the row can still be sent, and `SendViaRouter` opens the wait. Any other non-`WAITING` status raises. A `clarify` intent still reopens the row on the token send. The child result is stored at `$.workflow.diagnosis.engagement_result`.

`python -m scripts.demo_reply` reads `InboundQueueUrl` from `OerfComputeStack` and posts one provider message. It does not call `SendTaskSuccess`. Button ids are the slugs of `oerf_driver_checkin` in `scripts/whatsapp/templates.json`. In mocked mode the sender is the contact registry row written by `scripts.seed_runtime` (synthetic 555-01xx `e164`). The seeder also writes `PHONE#{e164}` on the routing table. Inbound treats a sender with or without `+` as that same E.164. End User Messaging delivers the digits without `+` in `whatsAppWebhookEntry`. In live mode the sender is SSM `/oerf/demo-numbers/{tid}/{role}`. `scripts.seed_runtime --live-contacts` reads that SecureString and writes the matching `PHONE#` ownership row. A missing parameter is skipped (`skipped {tid} live-contacts {role} (no parameter)`). An empty or invalid value stops the command. `--roles` limits the roles. It prints the role and the count, not the value. Without the flag the seeder does not read SSM.

Incident ids are allocated on the tenant table, `pk=TENANT#{tid}` / `sk=COUNTER#INCIDENT`, attribute `n`. `ADD` of 1 with `ReturnValues=UPDATED_NEW` yields `INC-{n:06d}`. Two tenants each start at `INC-000001`. Reset does not delete that row, tenant config, `INGEST#` dedupe rows, or `reports/{tid}/`. Reset does delete `TENANT#{tid}#OUTBOX#` rows on the routing table. With `python -m scripts.reset --reseed`, the same command also rewrites that tenant's demo device rows, **shipment** rows from `sim/seed/{tenant}`, and config from seed, without clearing the incident counter.

The execution input's `workflow.domain` is the domain ingest resolved (ADR-044 §4). `EngageDriverDiagnosis` and `EngageFacilityAccept` copy it to the nested `oerf-engage-party` input as `domain`. The execution input's `workflow.shipment` is a copy of the tenant shipment row. When that row has `product_profile` and no `product_profile_id`, ingest sets `product_profile_id` to the profile value. `PH-2841` stores `product_profile` `PP-2-8-45`, so GatherContext receives `product_profile_id` `PP-2-8-45`. The stored row is not rewritten. The start input does not include `cancel_requested`. A missing flag is not a cancel: `CancelRequested?` and each `CancelAfter*` choice require `IsPresent` before `BooleanEquals`.

The evidence bucket enables EventBridge notifications (not an S3 Lambda notification, to avoid a data/compute stack dependency cycle). Compute owns `EvidenceObjectCreatedRule`, matching `aws.s3` / `Object Created`, the evidence bucket, and `tenants/*/inbound/*/*/*.jpg`, `.png`, or `.webp` key patterns (five path segments); it targets `oerf-evidence-analyzer`. The analyzer derives tenant and incident only from the matching key and writes analysis/verification to the canonical incident META item. The analyzer does not write objects, so it cannot recursively trigger itself. PDFs are retained but excluded from automatic vision analysis. The existing tenant-only `tenant_key` guard remains as a compatibility check for direct invocation; object-event parsing accepts only incident-scoped inbound image keys.

Current IAM that the target replaces:

- Channel router: `ses:SendEmail` on the SES identity when `SES_SOURCE_EMAIL` is set, `sns:Publish`. `social-messaging:SendWhatsAppMessage` is the phone-number-id ARN when `whatsapp:phoneNumberId` is set, otherwise `*` on a mocked synth. `channels:live` requires the id.
- Evidence analyzer: `bedrock:InvokeModel` on the approved foundation-model ARN. `bedrock:ApplyGuardrail` on the guardrail ARN and on `us.guardrail.v1:0` in us-east-1, us-east-2, and us-west-2.
- Report generator: no `ses:SendEmail`. Writes the report bucket only. HTML is the published document (`REPORT_PDF_BACKEND=none`).
- `oerf-action-handler` has no routes and no alarm. The inbound role holds `states:SendTaskSuccess` (ADR-028). A decline or an unusable reply travels through the engagement decision branch (section 5). Dashboard actions are `POST /incidents/{id}/actions` on the REST dashboard handler, queued to SQS. Incident reads are the same REST API.

`states:SendTaskSuccess` is not resource-scopable. The wildcard resource stays, limited to the inbound role, and is recorded in `docs/security/iam-exceptions.md` when that file exists. `states:SendTaskFailure` is not granted to the inbound role.

The deployed handler names follow the entries above.
## 9. Runtime environment

Resource identifiers use the deployed suffix. 's short names (`TENANT_TABLE`, `INCIDENT_TABLE`, `ROUTING_TABLE`, `PLATFORM_TABLE`, `EVIDENCE_BUCKET`, `REPORT_BUCKET`) are not used.

Environment-variable names remain stable for deployed functions. Add a missing name when a new or existing function starts reading it.

| Name | Status | Set by |
| --- | --- | --- |
| `TENANT_TABLE_NAME` | required on new readers | the deployment stack |
| `INCIDENT_TABLE_NAME` | deployed | compute stack |
| `ROUTING_TABLE_NAME` | deployed on inbound, router, and related readers; also on OerfApiStack `DashboardQueryFunction` for audience driver remove (`PHONE#` and audience rows) | compute stack, API stack |
| `PLATFORM_TABLE_NAME` | required on new readers | the deployment stack |
| `EVIDENCE_BUCKET_NAME` | Inbound uses it to store evidence. EventBridge passes the bucket name to `oerf-evidence-analyzer`; analyzer reads the object from the event bucket/key. | compute stack |
| `REPORT_BUCKET_NAME` | deployed on the report function | compute stack |
| `EVENT_BUS_NAME` | value `oerf-events`. Required on ingest and any publisher. | the deployment stack |
| `STATE_MACHINE_ARN` | Inbound and ingest. Ingest uses it for `StartExecution`. Inbound uses it to derive the execution ARN for `StopExecution`. | compute stack |
| `INBOUND_QUEUE_URL` | Inbound queue URL. Set on the OerfApiStack dashboard action function, which sends the dashboard action. | the deployment stack |
| `CONFIG_ROOT` | directory of domain packages inside the asset. Value `domains`. The config library currently resolves the installed `domains` package and does not read this variable. | the deployment stack, when a function needs an explicit root |
| `LOG_LEVEL` | logging level name. Default `INFO` when unset. | the deployment stack |
| `METRIC_NAMESPACE` | Ingest. `OERF/Channels` on main and `OERF/Dev/Channels` on dev. The `UnresolvableDomain` count is written there. An unknown value is treated as `OERF/Channels`. | compute stack |
| `USER_POOL_ID` | deployed on the WebSocket authorizer | compute stack |
| `USER_POOL_CLIENT_ID` | deployed on the WebSocket authorizer. The HTTP API client. Also included in the socket allow-list. | compute stack |
| `ALLOWED_CLIENT_IDS` | Comma-separated app client ids that may open the socket, together with `USER_POOL_CLIENT_ID`. Deployed as the HTTP API client. | compute stack |
| `DASHBOARD_CLIENT_PARAMETER` | SSM name `/oerf/ws-allowed-clients/dashboard`. The authorizer reads it once per cold start. `OerfApiStack` sets the value to the hosted-UI client id. A missing parameter adds no client. | compute stack reads, API stack writes |
| `WEBSOCKET_ENDPOINT` | deployed on the broadcaster | compute stack |
| `WHATSAPP_PHONE_NUMBER_ID` | Router and inbound. Value is context `whatsapp:phoneNumberId`, default empty. Used only when `WA_PHONE_NUMBER_ID_PARAM` is unset. | WhatsApp infra |
| `SES_SOURCE_EMAIL` | deployed on the router only | compute stack |
| `REPORT_PDF_BACKEND` | deployed on the report function as `none`. The handler publishes HTML even if another value is set. | compute stack |
| `USE_MOCK_WHATSAPP` | Router. Default `true`. `false` only when context `channels:live` is true. | WhatsApp infra |
| `USE_MOCK_SMS` | Router. Same default as `USE_MOCK_WHATSAPP`. | WhatsApp infra |
| `USE_MOCK_EMAIL` | Router. Same default as `USE_MOCK_WHATSAPP`. | WhatsApp infra |
| `USE_MOCK_BEDROCK` | Vision. Default `true`. `false` only when context `channels:live` is true. | ADR-020 |
| `BEDROCK_MODEL_ID` | Vision. Context `bedrock:modelId`, default `amazon.nova-lite-v1:0`. | ADR-020 |
| `WA_PHONE_NUMBER_ID_PARAM` | Router and inbound. Value `/oerf/whatsapp/phone-number-id`. The handler reads that SSM parameter once per process. An empty or failed read does not fall back to `WHATSAPP_PHONE_NUMBER_ID`. | WhatsApp infra |
| `INBOUND_MEDIA_MAX_BYTES` | Inbound. Default `10485760` (10 MB). WhatsApp `fileSize` above this is rejected. | compute stack |
| `GUARDRAIL_ID` | Vision only. Id of the guardrail in `OerfComputeStack`. | the deployment stack |
| `GUARDRAIL_VERSION` | Vision only. Published version of that guardrail. | the deployment stack |
| `AGENT_RUNTIME_ARN` | Value of stack output `AgentRuntimeArn` when context `agentcore:enabled` is true. Cross-stack export name is `AGENT-RUNTIME-ARN` because an export name cannot contain underscores. Set on Interpret only in that case. Default synth leaves it unset. | the deployment stack |
| `AGENTCORE_CONNECT_TIMEOUT` | Interpret. `1`. Clamped to 1–2. | the deployment stack |
| `AGENTCORE_READ_TIMEOUT` | Interpret. `10`. Clamped to 1–10. | the deployment stack |
| `AGENTCORE_MAX_ATTEMPTS` | Interpret. `2`, including the first try. Clamped to 1–2. | the deployment stack |
| `CLASSIFIER_CONNECT_TIMEOUT` | AgentCore runtime. `1`. Clamped to 1–2. | the deployment stack |
| `CLASSIFIER_READ_TIMEOUT` | AgentCore runtime. `6`. Clamped to 1–6. | the deployment stack |
| `CLASSIFIER_MAX_ATTEMPTS` | AgentCore runtime. `1`. An override above 1 is ignored. | the deployment stack |
| `SANDBOX_JOIN_ENABLED` | Inbound. `true` on `stage=dev`, `false` on `stage=main`. Gates sandbox `JOIN`. | compute stack |
| `AUDIENCE_JOIN_ENABLED` | Inbound. `true` on `stage=dev`, `false` on `stage=main`. Gates `JOIN DRIVER`. | compute stack |
| `CHANNEL_ROUTER_FUNCTION_NAME` | Inbound. Stage-qualified name of `oerf-channel-router` for audience join ack and reroute ack invoke. | compute stack |

`GUARDRAIL_ID` and `GUARDRAIL_VERSION` are set on `oerf-evidence-analyzer` only. Values come from `infra/config/guardrail.json`. Content filters use the Standard tier at high strength. That tier requires the US guardrail profile `us.guardrail.v1:0`, which the stack passes as `arn:aws:bedrock:{region}:{account}:guardrail-profile/us.guardrail.v1:0`. Denied topics are a product release or rejection, and a medical or safety claim. Phone, email, and name are anonymized on input and output. The vision role may call `bedrock:ApplyGuardrail` on that guardrail ARN and on `arn:aws:bedrock:{region}:{account}:guardrail-profile/us.guardrail.v1:0` for `region` in us-east-1, us-east-2, and us-west-2. It may call `bedrock:InvokeModel` on the Nova Lite foundation-model ARN. Those three profile ARNs are the destination regions for source us-east-1 in the [guardrail profile permissions guide](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrail-profiles-permissions.html).

The live Converse call sends `guardrailConfig` with `trace` set to `disabled` when `GUARDRAIL_ID` is set. The mock path does not. The [Converse guardrail guide](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-use-converse-api.html) evaluates message text and `guardContent`. It does not list the model `image` content block. Image filters are off by default and, in the [image-filter guide](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-mmfilter.html), are shown on ApplyGuardrail and on image-generation InvokeModel. This guardrail leaves the image modality unset. Vision may still send a WebP image, which those filters do not accept.

### 9.1 Agent runtime

Context `agentcore:enabled` defaults to false so synth does not build an image. When it is true, `OerfComputeStack` adds an AgentCore runtime (`aws_cdk.aws_bedrockagentcore.Runtime` and `CfnRuntime` underneath). The image context is [oerf/platform/agent/agentcore/](../oerf/platform/agent/agentcore/). `oerf/platform/agent/runtime.py` stays the step composition root.

The placeholder listens on port 8080. `POST /invocations` reads a JSON object with `tenant_id`, `incident_id`, `task`, `inputs`, and `trace_id`. It returns `{"status": "placeholder", "fallback": true}` and does not echo those fields. `GET /ping` returns `{"status": "Healthy"}`. The handler is a placeholder and does not implement behavior.

For Phase 1 free-text driver classification (`task=interpret`), the only reply content supplied in `inputs` is `reply_text`, capped at 4,000 characters by inbound. Do not add reply text to the invocation envelope outside `inputs.reply_text`, or load it from a message/media store. The runtime proposes strict JSON with exactly `category`, `intent`, `fields`, and `confidence`; `category` is the corpus `expected_intent` label, and `intent` is only a proposal from the closed ASL intent enum. The Interpret Lambda offers that classifier only when `policy_id` is `critical_field`. The deterministic Interpret caller validates the schema, category-to-intent mapping, confidence, allow-listed fields, and tenant policy, and sets the final `response.category`, `response.intent`, `response.valid`, `response.fields`, `response.confidence`, and empty `response.evidence_refs`. On that policy, category `answer` and `call-me` are the only accepted proposals; a `decline` proposal maps to `clarify`. A missing, malformed, blocked, low-confidence, unavailable, or timed-out proposal is unusable and maps to `clarify`/`ResetLadder`. The Lambda uses the tenant's effective `evidence.min_confidence` (packaged default `0.8`). `CLASSIFIER_CONFIDENCE_FLOOR` remains `0.8` for callers that inject no tenant policy, including the offline evaluator. A missing, unreadable, or out-of-range tenant floor fails closed and does not widen acceptance. The tenant-table read uses a connect timeout of 1 second, a read timeout of 2 seconds, and 1 attempt. The AgentCore client uses a connect timeout of 1 second, a read timeout of 10 seconds, and at most 2 attempts (worst case 22 seconds). Those two calls run in sequence, so their combined worst case is 25 seconds. The classifier Bedrock client uses a connect timeout of 1 second, a read timeout of 6 seconds, and 1 attempt, inside one AgentCore read. All of this stays under the 30-second Interpret timeout. The existing advisory task remains separate and backward-compatible; this contract does not authorize runtime side effects.

The `task=interpret` proposal is produced by `oerf/platform/agent/agentcore/classifier.py`. The runtime schema is closed: `category` and `intent` are `Literal` enums, `fields` allows only `fault_code` and `setpoint_temp_c`, `confidence` is a float in `[0, 1]`, and an unknown key or a non-finite number is rejected. The prompt marks the reply as untrusted data and the existing Bedrock Guardrail applies. The runtime returns `{"status": "proposal", "fallback": false, "proposal": {...}}` or the documented fallback; the proposal has no `valid` key. A `fault_code` field is kept only when the tenant's own `FAULTCODE#` catalog (pattern 5) contains it. The runtime and the Interpret Lambda both read that catalog with a read-only tenant-table grant. `scripts.seed_runtime` writes synthetic demo rows for tenant t1 (`TENANT#t1` / `FAULTCODE#{E17,E05,E22,E09}`) from `sim/seed/t1/faultcodes.json`. That file is not an authoritative catalog. Other tenants have no rows, so a code proposal for them fails closed. There is no global allow-list. The row shape is `TENANT#{tenant_id}` / `FAULTCODE#{code}`.

The runtime idle timeout is 60 seconds and the max lifetime is 5 minutes. The network mode is public. The execution role may pull the image, write its log group, call X-Ray, invoke Nova Lite, apply the guardrail, and read the incident and tenant tables. It cannot write those tables or call Step Functions, WhatsApp, SMS, SES, or SNS.

The stack adds placeholder role `oerf-agent-caller`, trusted by `lambda.amazonaws.com`, with `bedrock-agentcore:InvokeAgentRuntime` on the runtime ARN only. A deployment-specific caller role replaces the placeholder when configured.

The image is published to the CDK asset repository. The execution role pulls that repository: `ecr:BatchGetImage` and `ecr:GetDownloadUrlForLayer` on its ARN. `ecr:GetAuthorizationToken` is `*` because ECR authorization has no resource type.

Provider secrets stay in Secrets Manager, referenced by name or ARN. They are not environment variables.

Synth: [infra/app.py](../infra/app.py) takes the account from context `account`, then `CDK_DEFAULT_ACCOUNT`, then the placeholder `000000000000`. A CloudFormation rule rejects a deploy of that placeholder. Region resolves context `region`, then `CDK_DEFAULT_REGION`, then `us-east-1`.

## 10. Logger

`ts` is UTC `YYYY-MM-DDTHH:MM:SSZ`. `level` and `msg` are always present. `tenant_id`, `incident_id`, and `engagement_id` are omitted when the caller does not pass them. `channel`, `outcome`, and `count` are the other outcome fields. A WhatsApp template send may also keep `template` (`oerf_[a-z0-9_]+`, not masked as a task token) and `stage` (`dev`, `default`, or `main`).

The filter drops `task_token`, `body`, `text`, `message`, `phone`, `to`, `recipient`, `e164`, `email`, `name`, `address`, and `authorization`. It masks an E.164 number, an email address, or a task-token-shaped value inside `msg` and the fields that remain. A caller that passes a prompt, an image, raw model output, or a raw DynamoDB image gets the same treatment: the key is dropped, and the value is not written.

```json
{
  "ts": "2026-10-18T12:00:00Z",
  "level": "INFO",
  "msg": "route_complete",
  "tenant_id": "t1",
  "incident_id": "INC-000123",
  "engagement_id": "ENG-03"
}
```

The channel router (including mock sends), the vision handler, and the report handler use this logger. They log ids, channel, outcome, and counts.

### 10.1 Model-call trace

The mapping has exactly `model_id`, `latency_ms`, `input_tokens`, `output_tokens`, `guardrail_action`, and `outcome`. With an open X-Ray segment, each one is an annotation. `record_invocation` raises `TraceRejected` for any other field, including a prompt, an image, raw model output, a phone number, an email address, or a name. `guardrail_action` and `outcome` are short tokens such as `NONE`, `BLOCKED`, `ANONYMIZED`, `SUCCESS`, or `ERROR`. The guardrail trace is not an argument.

## 11. Message templates

WhatsApp template name: `oerf_<logical_name>` on main, and on dev while `WHATSAPP_STAGE_URL_TEMPLATES` is unset or not `true`. When that variable is `true`, the two URL-button templates are `oerf_dev_ops_escalation_options` and `oerf_dev_qa_report_ready`. The router learns this from the variable, which `OerfComputeStack` sets only for `stage=dev` and context `whatsapp:stageUrlTemplates=true`. The twenty names in `templates.json` are the Utility templates. Category `UTILITY`, language `en`.

The two URL-button templates send a `button` component after the body parameters: `type` `button`, `sub_type` `url`, one `text` parameter. `index` is `"1"` for `ops_escalation_options` (quick reply, then the dashboard URL) and `"3"` for `qa_report_ready` (three quick replies, then the report URL). The text is the incident id or `facts.report_id`. It must match `^[A-Za-z0-9_-]+$`. When `WHATSAPP_STAGE_URL_TEMPLATES` is true, a missing or unsafe value fails that WhatsApp attempt with reason `invalid_button_data` and the router tries the next channel. The send log records that reason and does not record the suffix, the number, or the body. With the flag off, a missing or unsafe value still raises and the message is not sent. `templates submit --stage dev` creates only the two `oerf_dev_*` copies. Their button host is `DashboardUrl` from `OerfApiStack-dev` at submit time. `templates status --stage dev` lists those copies and the shared names. A dev run does not create or change main's templates.

Free-form in-session replies, voice scripts, SMS and email text do not get a WhatsApp template. Catalog names in that bucket:

- Voice script: `driver_call`.
- In-session free-form: `final_question` (cold-chain policies set it null for the MVP), `evidence_confirm`, `evidence_unreadable`, `concern_reply`, `evidence_resubmitted`, `disambiguation`, `voice_note_unsupported`, `callback_ack`, `reopened_late_reply`, `judge_welcome`, `sandbox_full`, `audience_join_welcome`, `audience_join_duplicate`, `audience_join_rejected`, `audience_join_daily_full`, `audience_join_pool_full` (WhatsApp bodies in the domain catalog; sent as one-way acks after `JOIN DRIVER`, not as named Utility templates).

SMS and email strings are renderings of a logical message, not extra template names. No catalog name sits outside `templates.json` and that bucket.
