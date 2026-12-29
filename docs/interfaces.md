# OERF interface contract

**FROZEN v1.84** — authored 2026-10-18 by OERF-304 (Ananda).

- v1.84 (2026-12-17, K29/K30) Amends v1.83. K30: `FireBroadcast` records the resident reminder message (numbered or no-number) and the reminder due time from the pack `roll_call` cadence; `FireVerify` marks the still-pending residents owed one reminder; the fire ASL sends it once (`RemindResidents`, `EngagementBroadcast`) before waiting again. K29: the fire ASL also sends a security roll call (`SendSecurityRollCall`, `EngagementBroadcast`, `broadcast_id` `security-roll-call`) to the pack's `closure.security_role` with a `reply.kind = security` block. A security `Area clear`/`Need help` reply is recorded on the incident timeline (`IncidentStore.note`) and acknowledged (`security_ack`, session text); `Need help` also one-way notifies the pack's `closure.security_help_role`. A security reply never satisfies resident accountability (separate `security_intent` vocabulary); the security reply block carries no `safe_words`, and the resident `safe_words` default is `[]`. A quoted security reply whose provider id does not match reuses the unquoted-reply fallback, extended to the security answer role. Fire `closure` gains `security_role`, `security_rollcall_message`, `security_ack_message`, `security_help_message`, `security_help_role`.

- v1.83 (2026-12-17, review #141–#143 follow-up) Amends v1.82. Adds `DELETE /admin/tenants/{tenant_id}/config` as a platform-admin-only deletion of tenant CONFIG/DRAFT/ACTIVE rows; the bare `DELETE /admin/tenants/{id}` route is unsupported. Fire roll-call broadcast payloads pass the pack `reply` block once at the event root, not per recipient. `workflow.runtime.data_access` declares per-phase `query_tenant`/`query_incident` needs used by CDK grants. The active fire state machine selects dedicated no-number alert copy/templates; the cadence `resident_reminder_no_numbers` variant exists but reminder scheduling is not launched by the current fire ASL. `account_confirm` targets security while durable roll-call correlation tracks residents only; security’s “Area clear” response is not correlated and must not be treated as resident accountability.
- v1.82 (2026-12-17, N1–N3/S-a–S-g) Amends v1.81. N1: the exact real-looking phone number replaced by #143 is not repeated in repository docs; it is held only on the external history-purge list. N2: fire `verification.help_count` counts distinct recipients with any HELP in current responses/history, not duplicate storage events. N3: `OPEN` and `FireOpen` seed `workflow.published_versions` to `{}` for legacy/manual starts before any later channel-router JSONPath uses it. S-a/S-b: fire publish validation checks building country plus PROFILE fallback country; if the country lookup is unavailable, runtime uses safe generic wording, and publisher behavior is covered by fire and cold-chain tests. S-c: missing-country alert wording uses dedicated no-number copy/templates, not a number-shaped slot. S-d: security escalation caps the pending-name parameter and appends a “more” count. S-e: pack reply metadata is passed once per broadcast, not repeated on each recipient. S-f: security reminder says residents must reply SAFE/HELP; the security button is not treated as resident accountability. S-g: table query permissions are declared per phase under `workflow.runtime.data_access` and consumed by `OerfComputeStack`, not keyed on the domain name.
- v1.81 (2026-12-15, M2/M4/S4) Amends v1.80. The building-fire pack has no emergency-number default; uncovered-country messages use safe wording. Channel-router ASL tasks pass pinned versions. Desk metadata supports `domains`, `?domain=`, and the pack `domain_schema`.
- v1.80 (2026-12-16, PR #141/#142) Amends v1.79. Fire security notices and resident all-clear use approved Meta templates; resident acknowledgements remain session text. `FireNoResponse` has tenant-table `dynamodb:Query` permission to read contacts.

- v1.79 (2026-12-11) Amends v1.78. A live send to a guest contact (`AUD-` from `JOIN DRIVER`, `C-SBX-` from sandbox `JOIN`) uses the phone stored on that contact. It does not read `/oerf/dev/demo-numbers/.../driver/{contact_id}`. Seeded drivers still use that SSM parameter. Join acknowledgements (`audience_join_*`, `judge_welcome`, `sandbox_full`) are session text, not `oerf_*` templates. `oerf_driver_checkin` to an audience driver is unchanged as a template and is addressed to the stored guest number.
- v1.78 (2026-12-11) Amends v1.77. After `RecallBeforeExhaust` finds no stored reply, `ApplyExhaustAction` still returns the configured exhaustion action as workflow data and does not mutate incident META. It best-effort marks the waiting engagement `EXPIRED` (ADDR `ENG#` deleted; `OUTMSG#` status updated). A store failure is logged and the child still ends `{status: exhausted}`. An unquoted late reply on that number no longer matches the exhausted row. `oerf-engage-lifecycle` may `GetItem` and `UpdateItem` on the incident table and `Query`, `UpdateItem`, and `DeleteItem` on the routing table for that expire path only. It has no `PutItem`, `Scan`, or `BatchWriteItem`, and it still cannot send or `SendTaskSuccess`.
- v1.77 (2026-12-10, A9/B7/C20) Amends v1.76. `OerfComputeStack` sets `AUDIENCE_JOIN_ENABLED` to `true` on `stage=dev` and `false` on `stage=main`, matching `SANDBOX_JOIN_ENABLED`. After inbound handles sandbox `JOIN` (`created`, `duplicate`, `full`), it best-effort invokes `oerf-channel-router` with `judge_welcome` or `sandbox_full` (`incident_id` `SANDBOX-JOIN`, dedupe `sandbox-join:{provider_msg_id}`). After inbound handles audience `JOIN DRIVER` (`created`, `duplicate`, `rejected`, `daily_full`, `pool_full`), it best-effort invokes `oerf-channel-router` (`EngagementSendOneWay` when a driver `contact_id` exists, otherwise a direct WhatsApp send with rendered catalog text). Dedupe key `audience-join:{provider_msg_id}`, `incident_id` `AUDIENCE-JOIN`; send failure does not fail inbound. Five catalog logical names back those replies: `audience_join_welcome`, `audience_join_duplicate`, `audience_join_rejected`, `audience_join_daily_full`, `audience_join_pool_full`. The cold-chain `Escalate` Lambda still only writes `workflow.escalation.notify` and `ESCALATED`; the parent ASL then runs `NotifyEscalation?` → `NotifySupervisor` (`EngagementSendOneWay`, message `supervisor_escalation`, `ResultPath: null`), amending v1.62/v1.52. The REST dashboard query handler serves `GET /drivers`, `POST /shipments/{shipment_id}/driver`, and `DELETE /drivers/{contact_id}` (tenant-scoped Cognito JWT; assign/remove require `tenant_admin` or `platform_admin`; wire rows carry masked numbers only; `DELETE` applies to audience `AUD-*` contacts, not seeded `C-*` team drivers). That function reads `ROUTING_TABLE_NAME` for audience remove. `scripts.reset --reseed` also rewrites tenant shipment rows from seed files; `scripts.dev_preflight` accepts optional `--tenant`.
- v1.76 (2026-12-08, B1–B4/B6/B7/B9) Amends v1.75. Roll-call replies: `need_help` always overrides an earlier reply and alerts security at once; `unclear` is not a response (the recipient stays pending and is reminded); a later reply replaces an earlier one and the history is kept; `ok`/`okay` are no longer "safe". Fire templates name `{building_name}` from the building entity, never a literal. The fire pack's runtime (state graph, step positions, handlers, config adapter) moved under `domains/building_fire_alert/runtime/` and each pack now declares its `runtime` block in `workflow.json`, so the core holds no fire step or state name (`envelope.STEPS`, `context.STEP_POSITIONS`/`STAGE_BY_STEP`/`_DOWNSTREAM`, and `incidents.repository.transitions_for` are pack-driven). `GET /desk/metadata` resolves the pack's `domain_schema` (not the legacy `schema.json`), lists every subscribed domain, accepts `?domain=`, and returns `settings` only to a tenant/platform admin. `HANDOFF_OERF_MULTI_TENANT.md` is removed and git-ignored. `GenericTriggerConfig.reason_code` must match `^[A-Z][A-Z0-9_]+$`. The generic band trigger restores `None` for an in-range reading. Should-fixes: geo ranking drops non-finite/out-of-range coordinates and reads a nested `location`; Diagnose returns no candidates when the pack's primary type matches none; a mid-broadcast send error keeps partial results; `delete_tenant_config` is named for its scope and `scripts.provision_tenant` requires a stage (`ALLOW_MAIN=1` for main); COMMS rows are keyed `COMMS#{domain}#{profile}`.
- v1.75 (2026-12-08, B5/B8/B10) Amends v1.73. With no published `decision_model`, Interpret keeps Jev off (no recorded egress consent), while AgentCore/Bedrock may follow `AGENTCORE_ENABLED`. Jev runs only when the deployment enables it and the tenant publishes `decision_model` with `data_egress_consent: true` and `questions.critical_field.providers.jev: true`. `policies_for`, `load_message_catalog` / `catalog_for`, and `resolve_channels` / channel-router honour incident `published_versions` pins (`0` pins packaged defaults; positive pins read `#v{n}` instead of `#ACTIVE`). `ResolvedConfig` and `get_config` accept legacy pre-v2 string `communication_profile` values (such as `cp_default_v1`) on in-flight `config_snapshot` documents and stored `CONFIG#` rows by mapping them to defaults, while `validate_config_sections` continues to require the `{tone, locale, branding}` object for new publishes.

- v1.74 (2026-12-08, C17) Cold-chain `NotifyDivert` remains one-way (no engagement row, task token, or `OUTMSG#`). On a successful `driver_reroute` one-way send, the router path records an expiring `REROUTEMSG#{provider_msg_id}` / `META` correlation row on the routing table containing only `tenant_id`, `incident_id`, `contact_id`, `shipment_id`, `created_at`, and `expires_at` (7 days); no phone, body, or task token. Inbound checks a quoted reply against that row before engagement matching. Only the exact normalized `On my way` response from the same registered driver contact is accepted; inbound invokes `oerf-channel-router` with `step_name=EngagementSendOneWay`, `message=driver_ack`, and a tenant/incident/contact-scoped dedupe key, with no task token. Sender mismatch is ignored; other replies continue through normal correlation. Inbound's `lambda:InvokeFunction` permission is scoped to the stage's channel-router function ARN and qualifier. Inbound remains the only `SendTaskSuccess` caller.

- v1.73 (2026-12-04) Amends v1.58. `CONFIG#` may carry `decision_model`: `min_confidence`, `data_egress_consent`, and per-question `providers` (`jev`, `agentcore`) plus `proposer_order`. The Jev key stays the SSM parameter named by `JEV_API_KEY_PARAM`; the model never contains it. Jev is asked only when that parameter is set, the question enables Jev, and consent is true. AgentCore is asked only when `AGENTCORE_ENABLED` is `true` and the question enables it. Proposers run in `proposer_order`. Only `critical_field` currently has a closed proposer vocabulary and validator; `decision_model` rejects unsupported policies (such as `partner_request`), and a tenant with no published `decision_model` keeps the v1.65 deployment flags. `QUESTION#{policy}#v{n}` with `QUESTION#{policy}#ACTIVE` holds keywords, facility answers, prompt, and `fault_code_pattern`. A missing row keeps the packaged keyword map. Published keyword and facility-answer overrides must match that policy's supported `(intent, valid, fields)` outcomes; keyword matches still do not call a model, and a facility `decline` that the map marks valid stays a valid answer. A published `prompt` overrides the question text passed to Jev (`state.asked`) and AgentCore (`inputs.question_prompt`). Opening an incident pins `published_versions.questions[policy]` (`0` pins the packaged defaults), forwards `published_versions` into `EngageDriverDiagnosis` and `EngageFacilityAccept`, and Interpret resolves keywords, fault-code pattern, and prompt against that pinned version.

- v1.72 (2026-12-04, K14) Tenant resources live at `TENANT#{tid}` / `RESOURCE#{type}#{id}` and carry `type`, `resource_id`, an optional location (`lat`/`lon`), `roles`, and `capacity_available`. The legacy `FACILITY#{id}` row keeps working: it is read as a resource of type `facility`, and its `facility_id`, `drive_min`, `approved`, `emergency_fee_usd`, and `contact_id` are unchanged. `Diagnose` loads the pack's first declared resource type from `pack.json` `resources.types`, and orders candidates by `resources.ranking`: `distance` orders nearest-first from the trigger `latitude`/`longitude`; `allowance_projection` (the cold-chain pack) keeps the existing facility order and the `Assess` allowance maths. A pack without a `resources` block resolves to the cold-chain default (one `facility` type, `allowance_projection`). Cold-chain candidates and order are unchanged.

- v1.71 (2026-12-04, K18 generic desk) The OerfApiStack REST API serves `GET /desk/metadata` (Cognito JWT, `dashboard.handler`). It resolves the token tenant's subscribed domain (first entry of `META.domains`; `404 domain_not_subscribed` when empty) and returns `domain`, `pack` (the pack `pack.json`), `desk`, `schema`, and `settings`. `desk` carries the pack `labels` and `units` plus the workflow-owned `stages` (ordered `{id, label}`) and `states` (map of state → `{label, tone, stage}`) read from the domain-pack workflow registry — the desk no longer bundles stage/state tables. Temperature stays Celsius on the wire; the desk converts for display using `desk.units.temperature`. A tenant-less token returns `403 tenant_required`; invalid configuration returns `503 configuration_invalid`.

- v1.70 (2026-12-04) `oerf-channel-router` accepts `step_name=EngagementBroadcast` with the existing one-way event fields, a non-empty `recipients` list, and top-level `dedupe_key`. Every recipient requires unique non-blank `recipient_id` and non-blank `role`; optional `contact_id` overrides `facts.contact_id`. The whole list is validated before sending. Each recipient uses the one-way policy/address path and dedupe key `{dedupe_key}:{recipient_id}`; no reply-correlation row or task token is created. The result is `{status, results, recipient_count, sent_count, simulated_count, skipped_count, failed_count}`; status is `sent` when all outcomes are `sent`, `simulated`, or `skipped`, otherwise `partial`. Missing/empty recipients return `failed` / `recipients_required`; invalid recipient input returns `failed` / `invalid_broadcast` with no sends.

  Domain packs may define report layout as non-empty `report.sections`, an array of unique `{id, title}` objects (`id` is an identifier; title defaults to id). Missing layout uses the cold-chain-compatible default; invalid layout fails report generation. The ordered layout drives rendered HTML section IDs/titles and `ReportReceipt.sections`. Unknown section IDs render `report_sections` data persisted on the incident or step workflow; generic values are HTML-escaped and recursively filtered for private keys (including normalized snake/camel forms such as `contact_id`, `providerMsgId`, and `taskToken`).

- v1.69 (2026-11-30) `GET /incidents/{id}` on the REST dashboard handler returns top-level `domain` from incident META. The read layer always loaded it; the dashboard detail projection now passes it through (`null` when absent).

- v1.68 (2026-11-30) `META.domains` is stored as a JSON array string, the same JSON-string shape as the other document fields on META. A native string list is also read. A bare string, an empty value, or any other shape is invalid and is not iterated. `scripts.migrate_tenant_domains` treats an empty or unparseable value as missing and a dry run lists that row.

- v1.67 (2026-11-29) Ingest sets `METRIC_NAMESPACE` from the stage channel namespace (`OERF/Channels` on main, `OERF/Dev/Channels` on dev). An event ignored as `unresolvable_domain` writes one Embedded Metric Format count named `UnresolvableDomain` in that namespace, dimension `tenant`, and the same count with no dimension. The operations alarm is the no-dimension sum, greater than zero in five minutes.

- v1.66 (2026-11-29, ADR-044 §4) A tenant's `PK=TENANT#{tid}` / `SK=META` `domains` list is the authoritative subscription. `DEVICE#{id}` / `META` also stores `domain`, `subject_type`, and `subject_id` beside `tenant_id`, `shipment_id`, and `asset_id`. Cold-chain seed rows use `subject_type` `shipment` and the shipment id as `subject_id`. Ingest resolves one domain from the device's `domain` when it is set, otherwise from a tenant subscribed to exactly one domain, and rejects a domain the tenant does not subscribe to. An event that cannot be resolved is ignored (`unresolvable_domain`) and opens no incident. The resolved domain is the one `get_config` pins into `config_snapshot`, the `domain` attribute on incident `SK=META`, and `workflow.domain` on the playbook execution input. `EngageDriverDiagnosis` and `EngageFacilityAccept` pass that value into the nested `oerf-engage-party` input as `domain`.

- v1.65 (2026-11-23, ADR-043) Interpret asks up to two proposers for a `critical_field` free-text reply, in order: Jev when `JEV_API_KEY_PARAM` is set (the `/oerf[/dev]/jev/api-key` SecureString; context `jev:enabled`), then AgentCore when `AGENTCORE_ENABLED` is `true`. Each proposal goes through the same `validate_proposal`, floor, and routing. A proposer that raises, or whose confidence is missing or below the tenant floor, hands over to the next; a confident proposal stops there even when it clarifies, and with no usable floor no second proposer is asked. When every proposer fails the reply clarifies. The response carries `source` (`jev` or `llm`) for the proposer whose proposal decided it; Interpret sets it, the proposer cannot, and keyword answers and clarifications without a proposal have none. Jev (`oerf/platform/cadence/jev_classifier.py`, pinned `JEV_MODEL`, default `jev-1.14.0`) receives only the reply text and the question. A fault code is proposed only when exactly one pattern candidate is in the tenant catalog; `setpoint_temp_c` is not proposed. Budget: after a Jev try AgentCore gets one attempt instead of `AGENTCORE_MAX_ATTEMPTS`. Worst case is the tenant read (3 s) + the key read (3 s, first call per container) + Jev (`JEV_TIMEOUT_SECONDS`, 3, at most 5) + one AgentCore attempt (1 + 10 s) = 20 s, at most 22 s, under the unchanged 30-second Interpret timeout. Assess now requires approval only when the recommended option's action (`facility` → `divert`, `continue`) is in `approval.required_for` and the pre-approved limits do not cover it: an approved facility whose `emergency_fee_usd` is known and at most `max_spend` (USD). GatherContext copies `emergency_fee_usd` onto the facility candidate when the row has it. **Until the approver request is built, a divert over the pre-approved limits escalates:** `Approval` has no verdict to read, raises `MissingStepInput`, and the run goes to `RecordFailure` and `Escalate`.

- v1.64 (2026-11-22) `critical_field` has no rung after `supervisor_escalation`. The next `ComputeNextRung` is exhaustion. `CheckStop` then runs `RecallBeforeExhaust`, the same no-token `EngagementSendViaRouter` read as `RecallAnswer`. A stored reply returns `{status: already_answered, reply}`, `UseStoredReply` places it at `$.reply`, and `Interpret` runs. No stored reply continues to `HasFinalQuestion` and `ApplyExhaustAction`. The recall does not send.

- v1.63 (2026-11-22) A cadence rung whose `to_role` differs from the engagement role is a one-way notification. `ComputeNextRung` sets `cadence.awaits_reply` false and `cadence.send_role` to that role. `SendOneWay` addresses `send_role`, stores no task token, and writes no `OUTMSG#` or `ADDR#`. `RecallAnswer` still runs first, so a reply stored during the wait is interpreted and the notice is not sent. The engagement role stays the original party, so that party's reply still matches the engagement and a reply from the notified role does not. `critical_field` `supervisor_escalation` notifies `ops_manager` with `oerf_supervisor_escalation`; the dev parameter is `/oerf/dev/demo-numbers/t1/ops_manager`. That send carries `shipment_id` and `minutes` (whole minutes since `engagement_started_at`, rounded down, measured at send time). `partner_request` `ops_escalation` notifies `ops_manager` the same way. `approval_fast` `ops_escalation` names `ops_director`, and that rung is due at the policy exhaust instant, so the engine exhausts instead of sending it.

- v1.62 (2026-11-22) The `critical_field` rung `supervisor_escalation` is sent with `minutes`: whole minutes since `engagement_started_at`, rounded down, computed when the send is built so the wait before the rung counts. That value is `{{2}}` on `oerf_supervisor_escalation` (how long the driver has not replied). A missing start time uses the first history `sent_at`. No start time leaves `minutes` unset, including a value copied from the engagement facts. `Escalate` still only records `workflow.escalation.notify` and does not send it. A missing template fact fails that channel attempt with reason `missing_facts` and the router tries the next channel. The Lambda does not fail, and the log names the template and the missing fact names. It does not record the number or the body.

- v1.61 (2026-11-21) A reply that arrives while no task token is being waited on is kept on the incident `ENG#` document. `SendTaskSuccess` codes `TaskTimedOut`, `TaskDoesNotExist`, and `InvalidToken` still mark the row `ANSWERED` and now store the sanitized callback object (`text` capped at 4,000 characters) on that row. The text is not logged. A row that is already not `WAITING` is ignored and is not rewritten. Before each `SendViaRouter`, `RecallAnswer` invokes `EngagementSendViaRouter` with no task token. `send_rung` returns `{status: already_answered, reply}` when the row is `ANSWERED`, a reply with text is recorded, and `workflow.response.intent` is not `clarify`, and it does not send. `UseStoredReply` places that object at `$.reply` and `Interpret` runs as it would for a resumed wait. Any other non-`WAITING` status still raises. A `clarify` intent still reopens the row and sends the next rung. No later cadence rung is sent once that reply is recorded.

- v1.60 (2026-11-20) Synth region resolves context `region`, then `CDK_DEFAULT_REGION`, then `us-east-1`, matching account resolution. CI passes `-c region=us-east-1` on every `cdk synth` so a runner or CDK CLI default cannot move the stack off us-east-1.

- v1.59 (2026-11-20) `scripts.seed_runtime` writes synthetic `FAULTCODE#` rows for tenant t1 only: E17, E05, E22, and E09 (`sim/seed/t1/faultcodes.json`). E17 is labeled compressor fault because the repo already says that; the other three carry the code and a neutral label. The file is demo data, not an authoritative catalog. `scripts.verify_seed` checks those rows. Other tenants still have no catalog and fail closed.

- v1.58 (2026-11-20) Free-text classification runs only for `policy_id` `critical_field` (driver diagnose). Any other policy, or a missing policy, maps an unknown reply to `clarify` and does not call the classifier or read the tenant table. On `critical_field`, a proposal is accepted only for category `answer` (`unit_running`, `unit_stopped`, `unknown`) or `call-me` (`call_me`). A `decline` proposal maps to `clarify`. Keyword maps stay policy-scoped and do not call the classifier; a facility `decline` word on `partner_request` is still a valid answer.

- v1.57 (2026-11-18, OERF-216/217/219) The Interpret Lambda validates a free-text proposal against the tenant's effective `evidence.min_confidence`, not the hardcoded `0.8`. A missing, unreadable, or out-of-range floor fails closed to `clarify` and does not fall back to a lower floor. `interpret_workflow` still accepts an injected floor so the offline evaluator stays deterministic. Interpret may read the tenant table. A `fault_code` is verified only when that tenant's `FAULTCODE#` row is present; no seed writes those rows, and E17/E05/E22/E09 stay unverified. The AgentCore caller and the classifier Bedrock client use explicit timeouts whose worst case stays under the 30-second Interpret limit, so a hang returns `clarify` instead of `EngagementFailed`.

- v1.56 (2026-11-18, OERF-214) Documents the OERF-214 operator checklist and credential-free synthetic acceptance rehearsal for the existing `agentcore:enabled`/`AGENTCORE_ENABLED` gate, including the expected validated intents and ASL terminal paths. No live dev runtime, model, or guardrail result is claimed: this session had no usable AWS identity, and authoritative tenant `FAULTCODE#` catalog provisioning remains open. The documented runtime/model metadata and prompt/schema version fields must be measured from a future authorized dev invocation before live acceptance can close.

- v1.55 (2026-11-18, OERF-212/213) The validated-intent route is covered per row for all 42 privacy-safe corpus entries: `answer`/`decline` acknowledge and consume (`AcknowledgeReply` → `Answered`), `call-me` routes to `HandleCallback` without a consumption acknowledgment, and `help`/`concern`/`unrelated` clarify through `ResetLadder` without consuming the response. `scripts.eval_driver_replies` still reports the historical exact `map_reply` baseline as 0/42 and now adds a separately labeled deterministic offline fixture evaluation with per-row predicted corpus label, proposed fields, validated ASL intent, validity, route, and consumption outcome; the offline fixture score is an evaluator/route contract check, never a model or Bedrock score, and its synthetic catalog (E17, E05, E22, E09) is not tenant data. Rejected, malformed, low-confidence, timeout, exception, and missing-catalog proposals fail closed to `clarify`.

- v1.54 (2026-11-17, OERF-211) Chooses the numeric confidence floor the v1.53 contract left open: `CLASSIFIER_CONFIDENCE_FLOOR` is `0.8`, the same default as the tenant `evidence.min_confidence`, and a proposal below it is unusable and maps to `clarify`. The optional `task=interpret` runtime path is implemented in `oerf/platform/agent/agentcore/classifier.py` with a closed Pydantic schema (`extra="forbid"`, closed `category`/`intent` enums, allow-listed `fields`, `confidence` in `[0, 1]`), the existing Bedrock Guardrail, and the existing sanitized trace; it returns a bare proposal and never a `valid` flag. A proposed `fault_code` is kept only when the tenant's own `FAULTCODE#` catalog (pattern 5) contains it, so a missing or unreadable catalog drops the code. No seed file or seed run writes `FAULTCODE#` rows yet, so E17/E05/E22/E09 stay unverified and fail closed; there is no global allow-list.

- v1.53 (2026-11-17, OERF-209) Defines the bounded free-text driver-reply proposal contract: corpus `expected_intent` is `response.category`, ASL routing is `response.intent`, and deterministic Interpret rules own final `intent`/`valid`. Free text is capped at 4,000 characters, is not newly persisted or logged/traced, and classification failures fail closed to `clarify`/`ResetLadder`. Only inbound resumes task tokens; buttons and known keywords bypass AgentCore.

- v1.52 (2026-11-15) An unclear driver or facility reply reopens the engagement for the next cadence rung: inbound still marks the row `ANSWERED`, and `EngagementSendViaRouter` returns it to `WAITING` only when `workflow.response.intent` is `clarify`. A failed `oerf-engage-party` child runs `RecordFailure` and `FailureRoute` default `Escalate`, not `Cancel`. `Escalate` may move `DIAGNOSING` to `ESCALATED` and records `workflow.escalation.notify` with `supervisor_escalation` facts from context and ship time when assessment has not run; no step sends that notify payload yet.

- v1.51 (2026-11-14) The facility engagement id is `ENG-{incident_id}-facility-{facility_id}-accept`. The fallback facility is contacted through `EngageFacilityAccept` before it is accepted. Reply words are scoped by `policy_id`: `critical_field` and `partner_request` each keep their own words, and other policies keep the combined list. When `WHATSAPP_STAGE_URL_TEMPLATES` is true, a missing or unsafe URL-button suffix fails that WhatsApp attempt with reason `invalid_button_data` and the router tries the next channel. That send log records the reason and does not record the suffix, the number, or the body. With the flag off, a missing or unsafe suffix still raises and the message is not sent.

- v1.50 (2026-11-13) `GET /incidents` rows include `shipment_id` when the incident META has one. The desk list keeps that shipment as the row title and shows the incident id beside it. Selecting a row does not move it.

- v1.49 (2026-11-12) `JOIN` still runs only when `SANDBOX_JOIN_ENABLED` is true (dev). `JOIN DRIVER` runs only when `AUDIENCE_JOIN_ENABLED` is true. That flag is false on main and on dev until it is turned on. The audience pool is the t1 shipments marked `audience_pool`. `PH-2841` and `PH-2842` stay out of that pool.

- v1.48 (2026-11-12) Desk detail includes `qa_review_pending` when an incident `SK=QA_REVIEW` row exists. The callback token stays off the wire. `POST /incidents/{id}/actions` with `review_qa` is unchanged: `tenant_admin` and `platform_admin` only, body `approved` and `disposition` (`release`, `quarantine`, or `reject`). The desk keeps a tenant-list subscription while an incident is open, and refetches that incident when its update arrives.

- v1.47 (2026-11-12) Live WhatsApp sends `oerf_<logical_name>` on main and on dev until `WHATSAPP_STAGE_URL_TEMPLATES` is `true`. That variable is set only for `stage=dev` when context `whatsapp:stageUrlTemplates` is true (dev environment variable `STAGE_URL_TEMPLATES`, default false). While it is true, `ops_escalation_options` is sent as `oerf_dev_ops_escalation_options` and `qa_report_ready` as `oerf_dev_qa_report_ready`. Every other template keeps `oerf_<logical_name>`. Those two templates also send a URL button component: `sub_type` `url`, `index` `"1"` for the escalation template and `"3"` for the report template (the URL button's position after the quick replies), and one `text` parameter. The escalation suffix is the incident id. The report suffix is `facts.report_id`. The suffix is letters, digits, `-`, and `_`. The send log keeps `template` and `stage` (`dev` or `default`) and does not keep the number or the body. No step sends these two templates yet; `route_outbound` passes `incident_id` and `facts.report_id` when a caller does.

- v1.46 (2026-11-11) `oerf-http-api` no longer serves `GET /incidents` or `GET /incidents/{id}`, and it has no other routes. Those reads are on the OerfApiStack REST API (`RestApiUrl`, `oerf.platform.api.dashboard.handler`). `oerf-action-handler` stays deployed with no routes so its name export survives until F8. Observability no longer alarms it. The desk `config.json` `apiUrl` and `scripts.demo` already use `RestApiUrl`.

- v1.45 (2026-11-10) Human QA review window is seven days. `QAReviewWait` in `domains/cold_chain_excursion/statemachine.asl.json` waits `604800` seconds for the reviewer's verdict and the cold-chain execution cap rises to `691200` seconds so the task can time out into `RecordFailure`. The pending callback token is stored as incident `SK=QA_REVIEW` with `expires_at` seven days out (§6.1). The token still never reaches the wire or a caller-supplied field.

- v1.44 (2026-11-10) Operator scripts take one stage (`--stage` or `STAGE`; `main` needs `ALLOW_MAIN=1`). Demo-number parameters for every role use that stage's prefix (`/oerf/dev/demo-numbers` on dev, `/oerf/demo-numbers` on main): drivers `{prefix}/{tenant}/driver/{contact_id}`, other roles `{prefix}/{tenant}/{role}`. `DEMO_NUMBERS_PREFIX`, when set, overrides that prefix and is logged. `scripts.seed_runtime --live-contacts` reads those names. The router still resolves the same shapes from `DEMO_NUMBERS_PREFIX` on the function.

- v1.43 (2026-11-10) Dev-only sandbox and audience join. Inbound `SANDBOX_JOIN_ENABLED` is `true` on `stage=dev` and `false` on `stage=main`. Exact `JOIN` still opens an `sbx` session only when that flag is on. `JOIN DRIVER` (ADR-040) registers the sender as a t1 audience driver for 24 hours, assigns one free seeded shipment, and is capped at 20 joins per UTC day. From v1.49 it follows `AUDIENCE_JOIN_ENABLED`, which defaults to false. The desk detail may include `driver_label` (a name, never a number) and `evidence.photos` when `last_analyzed_key` is set. The readout summary stays off the wire.
- v1.42 (2026-11-09) C0 wiring. Every cold-chain Task state in `domains/cold_chain_excursion/statemachine.asl.json` now names its own function; the shared `__STUB_ARN__` placeholder is gone from the deployed definition. Section 8 gains rows for `open`, `approval`, `secure_facility`, `record_containment`, `begin_disposition`, `handle_reopen`, `generate_report`, and `no_response`, and each has one role in `OerfComputeStack`. `GenerateReport` invokes the model-backed `oerf.platform.report.generator` through `oerf.platform.agent.reports.GeneratorReportPublisher`; the step does not move the incident, so it stays inside the disposition stage. `NoResponse` records the expired approval wait and leaves the incident in `AWAITING_APPROVAL` for `FailureRoute`.

- v1.41 (2026-11-09) B2/B3 live driver addressing is contact-specific: router resolves `{DEMO_NUMBERS_PREFIX}/{tenant}/driver/{contact_id}` from the shipment's `driver` contact, where the prefix is stage-scoped (`/oerf/dev/demo-numbers` on dev, `/oerf/demo-numbers` on main). `scripts.seed_runtime --live-contacts` reads one `/oerf/dev/demo-numbers/{tenant}/driver/{contact_id}` parameter per seeded driver and writes its tenant/contact `PHONE#` ownership row. Non-driver parameters remain `/oerf/demo-numbers/{tenant}/{role}`. Inbound still correlates on the engagement's registered address or quoted message id and verifies sender ownership against the engagement contact. The three-driver t1 roster is pending B1; no live rollout is implied.

- v1.41 (2026-11-05) Context `whatsapp:sharedInboundTopicArn` is empty by default and is rejected for `stage=main`. For `stage=dev` it must be an SNS topic ARN in the stack account and region. When set, the dev inbound queue subscribes to that topic (no raw delivery, no filter, no subscription redrive) and does not subscribe to the dev topic. Main's topic and policy are unchanged. An inbound event this stage does not own writes nothing and logs `inbound.ignored reason=not_owned kind=status|button|text|opt_out|media`. A status or reply with exactly one waiting engagement stays owned. `STOP` or `UNSUBSCRIBE` is recorded only when the sender is in this stage's phone registry.
- v1.40 (2026-11-04) Wave 2/3 contract reconciliation. `custom:tenant_id` is added with `AddCustomAttributes` (the pool schema is unchanged) and copied onto tokens by `oerf-pre-token`. Incident GSI1 (`TENANT#{tid}#STATUS#{state}`) is on the incident table and is how `GET /incidents` lists. The report generator publishes versioned HTML only, has no SES grant, and does not set `SES_SOURCE_EMAIL`. Lifecycle detail in §4.2 stays a reserved EventBridge body; the only consumer is `oerf-stream-broadcaster` on the incident stream. Vivek (OERF-206) signed off v1.40 on 2026-11-04; other owners' sign-offs remain pending.
- v1.39 (2026-11-03) OERF-203/206/207 implementation update: the engagement lifecycle adapter now handles configured callbacks, ladder reset, final-question preparation, and advisory exhaustion output. `SendFinalQuestion` routes through `oerf-channel-router` with a deadline-bounded wait. The evidence bucket publishes to EventBridge; `EvidenceObjectCreatedRule` invokes the analyzer only for tenant/inbound JPG, PNG, and WEBP objects. Inbound keys are `tenants/{tenant_id}/inbound/{incident_id}/{sha256(provider_msg_id)}/{uuid}{ext}`; PDF remains stored but is not auto-analyzed. A credential-free `scripts.eval_driver_replies` baseline reports 0/42 deterministic `map_reply` intent accuracy; this is not a model score. Implementation is not owner sign-off or deployment acceptance.
- v1.38 (2026-11-03) OERF-116/311: `channels:live` requires `whatsapp:phoneNumberId` so WhatsApp IAM is the phone-number-id ARN, never `*`. SMS stays on `sns:Publish`. The engagement send path does not write `ACTIVE_TASK_TOKEN` or `MSG_CORRELATION#`; resume is `ENG#` / `OUTMSG#`. Legacy `MSG#` audit rows have no `task_token`. After `demo:seedDevices=true` and `scripts.seed_runtime --yes`, `python -m scripts.verify_seed` confirms the `DEVICE#` and opted-in `CONTACT#` rows.
- v1.37 (2026-10-28) `Assess` runs after `EngageDriverDiagnosis`. The child input is `$.context` from Diagnose (shipment, trigger, facilities) plus `$.workflow.diagnosis`; it does not read `$.decision`. `Assess` reads `$.workflow.diagnosis.engagement_result.intent`. `unit_stopped` marks continue infeasible and ranks again. A pinned `assessment.stopped_rise_rate_c_per_min`, when present, is the facility rise rate for that ranking. `unit_running` and a result with no intent keep the ranking from `rise_rate_c_per_min`. `Act` still follows the recommendation, so a facility option sets `action.kind` to `facility` and `NotifyDivert` sends `oerf_driver_reroute`. A driver template parameter named `temperature_c` is one decimal place, half up.
- v1.36 (2026-10-28) `EngagementSendOneWay` on `oerf-channel-router` sends one WhatsApp message and stores no task token. `oerf-engage-party` uses it for `SendOneWay` and, after a valid reply, `AcknowledgeReply` (`driver_ack` session text: `Thanks, noted: {answer}. We're checking the shipment now.`). `oerf-cold-chain` uses it after `Act`: `DecisionKind?` sends `NotifyContinue` (`oerf_status_update`, parameters shipment id, `continue to your destination`, `we're monitoring the temperature`) or `NotifyDivert` (`oerf_driver_reroute`, parameters shipment id, facility name, minutes, `https://maps.google.com/?q={lat},{lon}` or `n/a`). Each notice is followed by `CancelAfterNotify…?`. A provider or address error returns `{status: failed}` and the execution continues. The dedupe row `PK=TENANT#{tid}#OUTBOX#{dedupe_key}`, `SK=META` is written only after `sent` or `simulated`, with `expires_at` seven days. The same key then returns `skipped`. Reset deletes that tenant's `OUTBOX` rows. `OerfColdChainStateMachineRole` may invoke `function:oerf-channel-router` and that ARN with a qualifier suffix. No `Resource: *`.
- v1.35 (2026-10-28) A quoted WhatsApp reply whose `context.id` misses `OUTMSG#` uses the same single `ADDR#` match as an unquoted reply. `SendWhatsAppMessage` returns `messageId`. The quote's `context.id` and a status event's `statuses[].id` are the Meta wamid. The router stores every id on the send response. A status-only event stores that wamid when the recipient has one waiting engagement and does not resume. Template quick-reply `button` text/payload and `interactive.button_reply` title/id are the reply text. `SendTaskSuccess` codes `TaskTimedOut`, `TaskDoesNotExist`, and `InvalidToken` are a late reply: the engagement is answered, the record is acknowledged, and the log is `late reply, token expired` plus the code. Throttling and other transient callback errors still retry.
- v1.34 (2026-10-28) Incident create stores `product_profile_id` on META. That is the profile ingest resolved from the shipment row (`product_profile`, or `product_profile_id` when the row already has it). `GET /incidents/{id}` selects that id from the pinned `config_snapshot` for `range_c` and `allowance_remaining`. A META row without the field uses the shipment row `PK=TENANT#{tid}` / `SK=SHIPMENT#{sid}`. Both fields are null when the profile is still unknown. The first profile in the snapshot is not a default.
- v1.33 (2026-10-28) `GET /incidents/{id}` adds the desk detail: `version` (`event_seq` when `version` is absent, same integer as the broadcaster), `allowance_remaining` from the pinned profile and `READ#` rows (null when it cannot be computed), `evidence.fault_codes`, the Assess `recommended_option` and ranked options (`id`, `spare_minutes`, `projected_minutes`, `feasible`), `engagement_id` and `engagement_status`, `timeline` (`at`, `from_state`, `to_state` from `EVT#`, oldest first), and `readings` (`ts`, `temperature_c` from `READ#`, oldest first). `pk`, `sk`, task tokens, and step output stay off the wire. The list `version` uses `event_seq` the same way.
- v1.32 (2026-10-28) The WebSocket authorizer allows an access token whose `client_id` is `USER_POOL_CLIENT_ID` or listed in `ALLOWED_CLIENT_IDS`, plus the dashboard client id in SSM `/oerf/ws-allowed-clients/dashboard` when `OerfApiStack` has published it. An ID token and any other client id are denied. `GetUser`, expiry, and the tenant claim stay.
- v1.31 (2026-10-27) `scripts.seed_runtime --live-contacts` skips a role whose `/oerf/demo-numbers/{tid}/{role}` parameter does not exist and prints `skipped {tid} live-contacts {role} (no parameter)`. A parameter that exists but is empty or not E.164 stops the command. `--roles` limits the roles. The value is not printed.
- v1.30 (2026-10-27) `scripts.seed_runtime --live-contacts` reads SSM `/oerf/demo-numbers/{tid}/{role}` (SecureString, decrypted) and writes the `PHONE#` ownership row for each seeded contact of that role. The command prints the role and the count. Without the flag it does not read SSM.
- v1.29 (2026-10-27) `scripts.seed_runtime` writes a routing `PHONE#{e164}` row for each synthetic contact. Inbound ownership is that row's tenant and contact. A WhatsApp sender with or without `+` is the same E.164. End User Messaging delivers `from` as digits inside `whatsAppWebhookEntry`. `ColdChainWorkflowStub` returns an unknown `step_name` unchanged.
- v1.28 (2026-10-27) Ingest does not put `cancel_requested` on the `StartExecution` input. `CancelRequested?` and each `CancelAfter*` choice test `IsPresent` before `BooleanEquals`, so a missing flag is not a cancel.
- v1.27 (2026-10-27) Mocked channel sends and `scripts.demo_reply` resolve the party from the contact registry. `scripts.seed_runtime` writes each `CONTACT#` row from `sim/seed/<tenant>/contacts.json` with `role`, `e164`, and `opt_in` as strings. `e164` is a fictional 555-01xx number from `SYNTHETIC_E164` (driver `+15550100001`, ops `+15550100002`, facility `+15550100003`). The seeder does not read SSM. A live run (`USE_MOCK_WHATSAPP=false`) ignores those rows and reads `/oerf/demo-numbers/{tid}/{role}`.
- v1.26 (2026-10-27) Social-messaging IAM and the inbound topic `aws:SourceArn` use the resource id without the API prefix: `arn:aws:social-messaging:{region}:{account}:waba/{id}` and `...:phone-number-id/{id}`. Context `whatsapp:wabaId` (`waba-...`) and `whatsapp:phoneNumberId` (`phone-number-id-...`) stay prefixed on the custom resource and on `WHATSAPP_PHONE_NUMBER_ID`. An unset phone-number id still uses Resource `*`.
- v1.25 (2026-10-25) `Diagnose` is `oerf-step-diagnose`. It reads `driver.diagnose` from the pinned cadence map and facility rows from the tenant table. It does not send. `oerf-engage-cadence` serves `ComputeNextRung` and `AdvanceRung`. `oerf-engage-interpret` serves `Interpret`. `SendViaRouter` invokes `oerf-channel-router` (`step_name` `EngagementSendViaRouter`). That path calls `send_rung`: the task token is stored on `ENG#` before `route_outbound`. It does not write `ACTIVE_TASK_TOKEN` or `MSG_CORRELATION#`. A simulated send still writes `OUTMSG#` and `ADDR#` and leaves the engagement `WAITING`. Live WhatsApp with a template id sends `oerf_<logical_name>` (`oerf_driver_checkin` for the driver check-in) and body parameters in template order. A mocked send renders the WhatsApp body and does not call the API. The party address is the contact registry when WhatsApp is mocked, and SSM `/oerf/demo-numbers/{tid}/{role}` when `channels:live` is true. `OerfComputeStack` outputs `InboundQueueUrl`. `python -m scripts.demo_reply` posts a provider message to that queue. The body is `channel=whatsapp` with `provider_msg_id`, `sender`, `received_at`, `text`, `type=text`, and `media`. It has no `action` and no `action_id`, and the script does not call `SendTaskSuccess`.
- v1.24 (2026-10-25) Incident ids are `INC-{n:06d}` from an atomic counter on the tenant table: `pk=TENANT#{tid}`, `sk=COUNTER#INCIDENT`, attribute `n` (`UpdateItem` `ADD`, `ReturnValues=UPDATED_NEW`). Each tenant starts at `INC-000001`. Ingest is the only code path that allocates the incident counter; this change adds dynamodb:UpdateItem on the tenant table to the ingest role. A demo reset does not delete the counter row. Cold-chain execution names are `{tenant}-{incident}` (80 characters, `A-Za-z0-9_-`); inbound cancel rebuilds the same name. `oerf-step-record-failure`, `oerf-step-escalate`, and `oerf-step-cancel` serve `RecordFailure`, `Escalate`, and `Cancel`. `RecordFailure` leaves `incident_state` unchanged. `Escalate` writes `ESCALATED` and keeps the shipment lock. `Cancel` writes `CANCELLED` and the repository releases the lock.
- v1.23 (2026-10-25) The six cold-chain step functions are `oerf-step-context`, `oerf-step-assess`, `oerf-step-act`, `oerf-step-verify`, `oerf-step-qa`, and `oerf-step-close` in `OerfComputeStack`. `oerf-cold-chain` invokes them for `GatherContext`, `Assess`, `Act`, `VerifyLoop`, `QA`, and `Close`. Every other task in that machine, and every task in `oerf-engage-party`, still invokes `ColdChainWorkflowStub`. Ingest copies a shipment row's `product_profile` onto `workflow.shipment.product_profile_id` when that id is absent. The stored shipment row is unchanged.
- v1.22 (2026-10-25) The HTTP API action route is retired. Section 3.2 places frozen `POST /incidents/{id}/actions` on the OerfApiStack REST API. Section 7.1 lists `GET /incidents` and `GET /incidents/{id}` on `oerf-http-api`. `INBOUND_QUEUE_URL` is set only on the REST dashboard action function. Section 9 resolves the account as context `account`, then `CDK_DEFAULT_ACCOUNT`, then the placeholder `000000000000`, and the region as context `region`, then `CDK_DEFAULT_REGION`, then `us-east-1`.
- v1.21 (2026-10-25) Dashboard `POST /incidents/{id}/actions` is served by the OerfApiStack REST API (`oerf.platform.api.dashboard.handler`). `oerf-http-api` does not expose that route. `oerf-action-handler` reads `GET /incidents` and `GET /incidents/{id}` and does not send to the inbound queue. Its role has no `sqs:SendMessage` on that queue. `INBOUND_QUEUE_URL` is set on the REST dashboard action function.
- v1.20 (2026-10-24) One `READ#` writer: ingest calls `IncidentStore.record_reading` while the shipment lock is present and the incident is not terminal. `PK=TENANT#{tid}#INC#{iid}`, `SK=READ#{ts}#{seq}#{sha256}` where `ts` is `YYYY-MM-DDTHH:MM:SSZ`, `seq` is twelve digits, and `sha256` is the hex SHA-256 of `event_id`. Stored attributes are `pk`, `sk`, `tenant_id`, `ts`, `temperature_c`, and `expires_at`. `expires_at` is the reading `ts` in epoch seconds plus 90 days. Incident-table TTL deletes on `expires_at`. `device_id`, `latitude`, `longitude`, `shipment_id`, and `event_id` are not stored. A conditional put leaves an existing key unchanged. The broadcaster stream filter stays `SK=META`. `EVT#` and `READ#` are not delivered. A record whose `tenant_id` contradicts `TENANT#{tid}#INC#{iid}` is dropped.
- v1.19 (2026-10-23) Ingest writes one temperature row while the shipment lock is present: `PK=TENANT#{tid}#INC#{iid}`, `SK=READ#{ts}#{seq}` with `seq` six digits, attributes `ts` and `temperature_c` only, `expires_at` 90 days from the reading. A conditional put leaves an existing key unchanged. The report temperature section reads those rows. The broadcaster stream filter stays on `SK=META`, so `READ#` is not delivered.
- v1.18 (2026-10-23) Combined with origin/main (PR #30). `DemoDeviceSeed` is created only when context `demo:seedDevices` is true; a normal deploy does not write seed rows. `DeviceSeedFunctionRole` and its X-Ray `Resource: *` exist only in that synth (`docs/security/iam-exceptions.md`). The report generator writes an S3 key only when it is absent (`IfNoneMatch`), pages through every list result, fills the temperature section from `READ#`, and the state timeline from `EVT#`. A missing tenant, a missing incident, or a META `tenant_id` that does not match the event still fails closed. The broadcaster envelope stays the v1.16 shape. The desk rejects another tenant, another incident, and a private field; this broadcaster does not send `shipment_id`, `config_version`, `latest_reading`, `from_state`, `to_state`, or `timeline`.
- v1.17 (2026-10-23) WhatsApp media is stored by End User Messaging `GetWhatsAppMessageMedia`. The handler checks `mimeType` and `fileSize` with `metadataOnly`, then signs a presigned PUT (`headers` empty, no SSE header, 300 seconds) for `tenants/{tenant_id}/inbound/{sha256}/{uuid}{ext}`. The bucket default SSE-KMS `aws/s3` applies. Allowed types are `image/jpeg`, `image/png`, `image/webp`, and `application/pdf`. The size cap is `INBOUND_MEDIA_MAX_BYTES`, default 10 MB. The origination phone id is `WA_PHONE_NUMBER_ID_PARAM` from SSM, or `WHATSAPP_PHONE_NUMBER_ID` when that parameter name is unset. No Meta token is read.
- v1.16 (2026-10-23) Incident-scope `INCIDENT_UPDATE` `data` is `incident_id`, `state`, `stage`, integer `version`, and `updated_at` when the image has one. `incident_id` and `version` match the envelope. `opened_at`, `recommended_option`, and `option_ids` are not sent. `INCIDENT_SUMMARY` is unchanged. The desk allowlist in `web/src/deskEvents.js` accepts this payload.
- v1.15 (2026-10-23) Combined with origin/main (PRs #28 and #29). An unquoted provider reply resumes only when exactly one waiting engagement is stored for that sender; zero or several are ignored. WhatsApp media is downloaded with the Meta Graph API (`https://graph.facebook.com/v21.0/{media_id}`, secret `oerf/whatsapp/access_token`) and stored at `tenants/{tenant_id}/inbound/{sha256}/{uuid}`. Vision writes `evidence_analysis` and `evidence_verification` on incident META. `DemoDeviceSeed` is the only device-seed custom resource and runs on every `OerfComputeStack` deploy. WebSocket `event_type` values stay `INCIDENT_SUMMARY` and `INCIDENT_UPDATE`. `POST /incidents/trigger` stays retired.
- v1.14 (2026-10-23) `POST /incidents/trigger` is retired. The action handler does not call `states:StartExecution`. Ingest (`sim.reefer` on EventBridge) is the only start of an incident and its execution.
- v1.13 (2026-10-23, ADR-019) `cancel` is implemented in the inbound handler. It stops the execution ingest started, sets the incident to `CANCELLED` through the repository, and does not resume a task token. A duplicate action or a `CLOSED` or `CANCELLED` incident does not call `StopExecution` again. `ExecutionDoesNotExist` is already finished and is not an error. Authorised roles are `platform_admin`, `tenant_admin`, and `ops_user`. The queued message carries that token `role`.
- v1.12 (2026-10-23, OERF-308) the broadcaster envelope is `event_type`, `tenant_id`, `incident_id`, `version`, `emitted_at`, and `data`. Incident `data` is `state`, `stage`, `opened_at`, `updated_at`, `recommended_option`, and `option_ids`. Tenant-list `data` is `incident_id`, `state`, `stage`, and `version`. `timeline` and `evidence_analysis` are not sent. A subscription row with no `scope` receives nothing. `REMOVE` is not an event.
- v1.11 (2026-10-22, ADR-019) a `cancel` action is handled by the inbound handler. It stops the `oerf-cold-chain` execution, sets the incident to `CANCELLED`, and the repository releases the lock. That handler logic is not implemented. The action handler has no task-token actions.
- v1.10 (2026-10-22, OERF-303) the logger writes each JSON object to stdout and does not pass the record to a logging handler. A failed route sets `channel` to `none` when no channel was selected.
- v1.9 (2026-10-22, ADR-018) records object retention. Evidence objects expire after 90 days, and noncurrent evidence versions after 30. Report objects stay. Noncurrent report versions expire after 90 days.
- v1.8 (2026-10-22, OERF-303) fills the logger section. A line is JSON with `ts`, `level`, `msg`, and optional `tenant_id`, `incident_id`, `engagement_id`. The placeholder keys `timestamp` and `message` are `ts` and `msg`. Sensitive keys are dropped. E.164 numbers, email addresses, and task-token values are masked.
- v1.7 (2026-10-21, WhatsApp) documents the WABA event destination on the inbound topic. It is created only when context `whatsapp:wabaId` is set.
- v1.6 (2026-10-21, OERF-312) documents the AgentCore placeholder: envelope, timeout, fallback, and `AGENT_RUNTIME_ARN`.
- v1.5 (2026-10-21, OERF-310) sets `GUARDRAIL_ID` and `GUARDRAIL_VERSION` on the vision function, and documents `record_invocation`.
- v1.4 (2026-10-21, OERF-301) records DynamoDB retention. TTL attribute `expires_at` is enabled on the incident and routing tables only. Routing rows that used `ttl` now write `expires_at`. The `ttl` attribute is not used.
- v1.3 (2026-10-21, ADR-020) vision uses `amazon.nova-lite-v1:0`. `USE_MOCK_BEDROCK` defaults to true unless context `channels:live` is true. `BEDROCK_MODEL_ID` comes from context `bedrock:modelId`.

- v1.2 (2026-10-21, WhatsApp) channel mocks default to true unless context `channels:live` is true. `WHATSAPP_PHONE_NUMBER_ID` comes from context `whatsapp:phoneNumberId`. `WA_PHONE_NUMBER_ID_PARAM` is set on the router.
- v1.1 (2026-10-21, OERF-301) adds env `INBOUND_QUEUE_URL` on the action handler.

OERF-306 maintains this file after the sign-off table is complete. Tickets may build against this text now. A signed row is that owner's acceptance of the sections they own.

The deployed runtime is `OerfComputeStack` in [infra/stacks/compute_stack.py](../infra/stacks/compute_stack.py). There is no `OerfAppStack` and no `api_stack.py`. Where a ticket uses those names, it means this stack.

## 1. Versioning and change control

Owner: OERF-304 until sign-off, then OERF-306.

Semver on this document:

- **Major.** A breaking change: removing or renaming a field, key, route, env var, or entry point, or tightening a required set in a way existing producers fail.
- **Minor.** An optional field or a new enum value that old consumers can ignore.
- **Patch.** Wording that does not change a parser, a key, or an IAM boundary.

Change process: a pull request, plus sign-off from the owner of each section the diff touches. OERF-306 merges documentation-only changes after freeze. A code owner does not edit another owner's handler to match a change; the PR updates this file, and the handler owner adopts it.

| Ticket | Owner | Signs | Status |
| --- | --- | --- | --- |
| OERF-201 | | | pending — name to be filled by Ananda |
| OERF-202 | | | pending — name to be filled by Ananda |
| OERF-203 | | | pending — name to be filled by Ananda |
| OERF-204 | | | pending — name to be filled by Ananda |
| OERF-205 | | | pending — name to be filled by Ananda |
| OERF-206 | | agent behaviour | pending — name to be filled by Ananda |
| OERF-207 | | vision behaviour | pending — name to be filled by Ananda |
| OERF-209 | TBD | inbound, agent behaviour | pending section-owner sign-off |
| OERF-208 | Mudita | action handler, incident key, action route | pending |
| OERF-117 | Mudita | report generator | pending |
| OERF-301 | Ananda | env names (acked), `SendTaskSuccess` move, synth | pending |
| OERF-302 | Mudita | HTTP routes, WebSocket subscribe, list API | pending |
| OERF-308 | Ananda | stream broadcaster scopes and envelope | pending |

## 2. Tenant and auth claims

Owner: Mudita (OERF-302) for enforcement on HTTP and WebSocket. Data-stack owner for the user-pool attribute (change request below).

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

Owner: OERF-201 (name pending). The file on disk is [domains/cold_chain_excursion/schema.json](../domains/cold_chain_excursion/schema.json) (JSON Schema 2020-12).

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

Owner: Mudita (OERF-208 implements the handler, OERF-302 owns the route).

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

The frozen route is `POST /incidents/{id}/actions` with `confirm_transfer`, `pick_option`, or `cancel`. The REST dashboard handler queues those verbs and serves the incident reads. `oerf-action-handler` has no routes and does not call `SendTaskSuccess`. F8 removes the function after main and dev have deployed this release.

`cancel` enters through this queue. The inbound handler stops the execution ingest started (`states:StopExecution` on that machine's executions only). The execution name is `{tenant}-{incident}` after characters outside `A-Za-z0-9_-` are replaced with `-`, the same value ingest passes to `StartExecution`. A pair longer than 80 characters keeps a 20-character tenant prefix, an 8-character SHA-256 of the pair, and the start of the incident id. Inbound rebuilds that name from the stored tenant and incident id under `STATE_MACHINE_ARN`. The handler then sets the incident to `CANCELLED` through the repository, which writes the timeline event and releases the shipment lock (ADR-019). It does not call `states:SendTaskSuccess`. A duplicate `action_id`, or an incident already `CLOSED` or `CANCELLED`, does not call `StopExecution` again. `ExecutionDoesNotExist` means the execution is already finished and is not an error. Authorised roles are `platform_admin`, `tenant_admin`, and `ops_user`. Any other role is ignored. The queued `role` is the token role, not a client field. When `engagement_id` is present, the tenant cancelled is that stored engagement's tenant. Otherwise it is the stored incident's tenant. A message `tenant_id` that does not match the stored engagement is ignored.

## 4. Event envelopes

### 4.1 TemperatureReading

Owner: OERF-118 for the simulator payload. Ingest owner (name pending) for the accept/drop rule. OERF-301 wires the EventBridge rule.

The simulator keeps `tenant_id` and `shipment_id` on `Detail` (OERF-118). Bus name: `oerf-events`.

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

Ingest loads `PK=DEVICE#{device_id}`, `SK=META` on the routing table. That item's tenant and shipment are the ones used to open or update the incident. The row also carries `domain`, `subject_type`, and `subject_id` (ADR-044 §4). `tenant_id`, `shipment_id`, and `asset_id` stay. For cold chain, `subject_type` is `shipment` and `subject_id` is the shipment id. Ingest uses the device's `domain` when it is set. Otherwise a tenant whose `META.domains` has exactly one id uses that id. A domain the tenant does not subscribe to, a device registered to another tenant, or several subscriptions with no device domain is `unresolvable_domain`: the event is ignored and no incident is opened. The event is also dropped when `Detail.tenant_id` is present and differs from the registry tenant. An unknown device is dropped. OERF-116 writes the row through `register_device`. Demo rows come from `sim/seed/*/shipments.json` (`device`, `truck`) and the tenant's `domains` list. Ingest only reads the row. The EventBridge rule matches source and detail-type only. Thresholds stay in tenant config.

### 4.2 Lifecycle

Owner: Ananda (OERF-308). The incident-table DynamoDB stream is consumed by `oerf-stream-broadcaster` and delivered to WebSocket subscribers. No EventBridge consumer or lifecycle rule is registered. The JSON below is the canonical lifecycle-event shape for any future EventBridge publisher; it is not the stream broadcaster's WebSocket envelope.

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

Owner: Ananda (WhatsApp channel infrastructure).

Context `whatsapp:wabaId` is empty by default. When it is a `waba-...` id, `OerfComputeStack` does two things and otherwise leaves the inbound topic unchanged.

The inbound topic policy allows `social-messaging.amazonaws.com` to call `sns:Publish` on that topic. Both conditions are `StringEquals`: `aws:SourceAccount` is this account, and `aws:SourceArn` is `arn:aws:social-messaging:{region}:{account}:waba/{id}`. `{id}` is context `whatsapp:wabaId` with a leading `waba-` removed. `get_linked_whatsapp_business_account` returns that resource segment without the prefix. The API id stays the prefixed `waba-...` value.

A custom resource calls `PutWhatsAppBusinessAccountEventDestinations` with `id` set to the WABA id and one destination, the topic ARN. Delete calls the same API with `eventDestinations` set to `[]`. The API allows 0 or 1 items, and 0 clears the destination. The physical id is the WABA id. The handler role may call `social-messaging:PutWhatsAppBusinessAccountEventDestinations` and `social-messaging:GetLinkedWhatsAppBusinessAccount` on that WABA ARN, and write its own log group.

The inbound topic is created without a customer-managed KMS key. There is no key policy grant. An AWS owned key has no policy to edit.

Context `whatsapp:sharedInboundTopicArn` is empty by default. `stage=main` fails synthesis when it is set. `stage=dev` accepts only an SNS topic ARN in this stack's account and region. When it is set, the dev inbound queue subscribes to that imported topic and not to the dev topic. The subscription uses the same defaults as main's queue subscription: protocol `sqs`, raw message delivery off, no filter policy, and no subscription redrive. The queue's own redrive stays `maxReceiveCount` 3. The dev topic remains, with its SSL-only publish deny and with no queue grant. Main's topic policy is not part of the dev template. The dev queue policy allows `sqs:SendMessage` from `sns.amazonaws.com` when `aws:SourceArn` is the shared topic and `aws:SourceAccount` is this account, and it still denies non-SSL.

### 4.3 SQS inbound envelope

Owner: inbound handler (name pending, OERF-201–207). The queue message, after the normalizer and after correlation for provider traffic, and immediately for dashboard actions:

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

Owner: inbound handler (`oerf-inbound`). Library pieces that already exist: `oerf.platform.inbound.normalize`, `dedupe`, `dynamo`, and `oerf.platform.inbound.handler`.

### Phase 1 free-text driver reply contract (OERF-209)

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
- `confidence` is a finite number in the inclusive range [0, 1]. It is advisory metadata, not authority to route or validate. A result below the configured deterministic acceptance floor, or with no usable floor, is unusable and maps to clarification; OERF-211 must document the floor it implements.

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

Owner: OERF-112 for the repository (Mudita). Data-stack owner for indexes. Authoritative incident key, from the LLD and `incident_pk()`:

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

Owner: Mudita (OERF-302) for routes and the subscribe message. Ananda (OERF-308) for the broadcast payload. Both sign this section.

### 7.1 Incident reads

`oerf-http-api` has no routes. `GET /incidents` and `GET /incidents/{id}` are on the OerfApiStack REST API (`RestApiUrl`, `oerf.platform.api.dashboard.handler`). Cognito JWT. The desk `config.json` `apiUrl` is that URL.

| Route | Contract |
| --- | --- |
| `GET /incidents/{id}` | Incident for the token tenant and path id. META fields: `incident_id`, `tenant_id`, `shipment_id`, `domain`, `state`, `stage`, `version`, `reason`, `opened_at`, `config_version`, `config_snapshot`, `product_profile_id`. `domain` is null when the incident was opened before it was stored. `version` is `event_seq` when `version` is absent. `range_c` and `allowance_remaining` use the profile named by `product_profile_id` in the pinned snapshot. A META row without that id uses the shipment row (`PK=TENANT#{tid}`, `SK=SHIPMENT#{sid}`, `product_profile` or `product_profile_id`). Both are null when that profile is unknown. `allowance_remaining` is also null when the readings cannot compute it. The first snapshot profile is not used. Also `driver_label` (a name, blank when it looks like a phone), `qa_review_pending` (true only while `SK=QA_REVIEW` exists; the token is not returned), `evidence` (`fault_codes`, plus `photos` when `last_analyzed_key` is set), `recommendation`, `options`, `engagement_id`, `engagement_status`, `timeline`, and `readings`. Timeline and readings are the tenant's incident partition, `EVT#` and `READ#`, paged, oldest first. `pk`, `sk`, task tokens, and raw step output stay off the wire. |
| `GET /incidents` | List for the token tenant. Blocked on GSI1 (pattern 12). Each row is `incident_id`, `state`, `stage`, `version`, and `shipment_id` when META has one. |
| `GET /desk/metadata` | The token tenant's desk contract (K18). `domain` (the one named by `?domain=`, else the first subscribed), `domains` (every subscribed domain, in stored order), `pack` (`pack.json`), `desk` (`labels`, `units`, and workflow-owned `stages` / `states`), `schema` (the pack's `domain_schema`, not the legacy `schema.json`), and `settings` (defaults merged with the tenant config; tenant/platform admin only). `404 domain_not_subscribed` when `?domain=` names a domain the tenant does not subscribe, `403 tenant_required`, `503 configuration_invalid`. Settings may include a Drivers roster UI that calls the driver routes below. |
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

Shared by OERF-302 and OERF-308. Times are UTC `YYYY-MM-DDTHH:MM:SSZ`.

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

Owner of the table: OERF-304. Each row's owner owns the module. All of these functions, once deployed, live in `OerfComputeStack`. One role per function. Do not add a second function for a row that already exists.

IAM column is the target. Current wildcards are called out and are not the target.

| Module | Function | Owner | Trigger | IAM target | Status |
| --- | --- | --- | --- | --- | --- |
| `domains.cold_chain_excursion.steps.context` | `handler` | pending (OERF-201–207) | Step Functions `GatherContext` | Read tenant and incident for the execution's tenant. No messaging, no task token. | `oerf-step-context` |
| `domains.cold_chain_excursion.steps.open` | `handler` | C0 (OERF-202 wiring) | Step Functions `OPEN` | Get the incident ingest opened and pin its config snapshot. Put the step result. No messaging, no task token. | `oerf-step-open` |
| `domains.cold_chain_excursion.steps.approval` | `handler` | C0 (OERF-203 wiring) | Step Functions `Approval` (`waitForTaskToken`) | Read the incident and pinned config. Record the approver's verdict or an in-limits auto-proceed. No send; the router sends and inbound resumes the token. | `oerf-step-approval` |
| `domains.cold_chain_excursion.steps.secure_facility` | `handler` | C0 (OERF-203 wiring) | Step Functions `SecureFacility` | Read the pinned facility catalog and incident state. Write the facility gate. No messaging. | `oerf-step-secure-facility` |
| `domains.cold_chain_excursion.steps.record_containment` | `handler` | C0 (OERF-203 wiring) | Step Functions `RecordContainment` | Move `VERIFYING` → `CONTAINED`. Put the step result. No messaging. | `oerf-step-record-containment` |
| `domains.cold_chain_excursion.steps.begin_disposition` | `handler` | C0 (OERF-203 wiring) | Step Functions `BeginDisposition` | Move `CONTAINED` → `AWAITING_DISPOSITION`. Put the step result. No messaging. | `oerf-step-begin-disposition` |
| `domains.cold_chain_excursion.steps.handle_reopen` | `handler` | C0 (OERF-203 wiring) | Step Functions `HandleReopen` | Move a rejected review back to `REOPENED`. Put the step result. No messaging. | `oerf-step-handle-reopen` |
| `domains.cold_chain_excursion.steps.generate_report` | `handler` | C0 (OERF-207 wiring) | Step Functions `GenerateReport` | Read the incident META, `EVT#`, and `READ#` rows. Write one immutable report object. No SES, no messaging. | `oerf-step-generate-report` |
| `domains.cold_chain_excursion.steps.no_response` | `handler` | C0 (OERF-203 wiring) | Step Functions `NoResponse` | Read the incident and record the expired approval wait. Does not move the incident. No messaging. | `oerf-step-no-response` |
| `domains.cold_chain_excursion.steps.diagnose` | `handler` | pending (OERF-201–207) | Step Functions `Diagnose` | Get incident and tenant. Put the step result. Query `FACILITY#` on the tenant table. No update, no send, no task token. Policy id is the pinned `driver.diagnose` entry. | `oerf-step-diagnose` |
| `domains.cold_chain_excursion.steps.assess` | `handler` | pending (OERF-201–207) | Step Functions `Assess` | Read incident and config snapshot. Write `OPTION#` items. No messaging. | `oerf-step-assess` |
| `domains.cold_chain_excursion.steps.act` | `handler` | pending (OERF-201–207) | Step Functions `Act` | Read/write incident state for act transitions. Sends go through the router, not from this role. | `oerf-step-act` |
| `domains.cold_chain_excursion.steps.verify` | `handler` | pending (OERF-201–207) | Step Functions `VerifyLoop` | Read incident and readings. Write containment state. | `oerf-step-verify` |
| `domains.cold_chain_excursion.steps.qa` | `handler` | pending (OERF-201–207) | Step Functions `QA` | Read incident and report pointer. No SES. | `oerf-step-qa` |
| `domains.cold_chain_excursion.steps.close` | `handler` | pending (OERF-201–207) | Step Functions `Close` | Write `CLOSED`, delete the lock item. No messaging. | `oerf-step-close` |
| `domains.cold_chain_excursion.steps.record_failure` | `handler` | pending (OERF-201–207) | Step Functions `RecordFailure` | Get and put on the incident table. No update, no delete, no tenant-table read. Leaves `incident_state` unchanged. | `oerf-step-record-failure` |
| `domains.cold_chain_excursion.steps.escalate` | `handler` | pending (OERF-201–207) | Step Functions `Escalate` | Get, put, and update on the incident table. No delete. Writes `ESCALATED`, keeps the shipment lock, and records `workflow.escalation.notify`. The supervisor WhatsApp send is the parent ASL step `NotifySupervisor` (channel router), not this Lambda. | `oerf-step-escalate` |
| `domains.cold_chain_excursion.steps.cancel` | `handler` | pending (OERF-201–207) | Step Functions `Cancel` | Get, put, update, and delete on the incident table. Writes `CANCELLED` and releases the lock. | `oerf-step-cancel` |
| `domains.building_fire_alert.steps.fire_open` | `handler` | K20 | Step Functions `FireOpen` | Get the incident and pin its fire config. Put the step result. No messaging, no task token. | `oerf-fire-step-open` |
| `domains.building_fire_alert.steps.fire_context` | `handler` | K20 | Step Functions `FireContext` | Read the building, trigger, and nearest resources. No messaging. | `oerf-fire-step-context` |
| `domains.building_fire_alert.steps.fire_broadcast` | `handler` | K20 | Step Functions `FireBroadcast` | Record the roll-call recipient list and deadline. Sends go through the router's `EngagementBroadcast`. | `oerf-fire-step-broadcast` |
| `domains.building_fire_alert.steps.fire_assess` | `handler` | K20 | Step Functions `FireAssess` | Rank the nearest assembly point and fire station by distance. No messaging. | `oerf-fire-step-assess` |
| `domains.building_fire_alert.steps.fire_coordinate` | `handler` | K20 | Step Functions `FireCoordinate` | Record the coordination and the roles to notify. No messaging. | `oerf-fire-step-coordinate` |
| `domains.building_fire_alert.steps.fire_act` | `handler` | K20 | Step Functions `FireAct` | Record the evacuation notice. Sends go through the router. | `oerf-fire-step-act` |
| `domains.building_fire_alert.steps.fire_verify` | `handler` | K20 | Step Functions `FireVerify` | Check the roll call: everyone accounted for. Reports without moving. | `oerf-fire-step-verify` |
| `domains.building_fire_alert.steps.fire_record_accounted` | `handler` | K20 | Step Functions `FireRecordAccounted` | Move `VERIFYING` → `ACCOUNTED`. Put the step result. No messaging. | `oerf-fire-step-record-accounted` |
| `domains.building_fire_alert.steps.fire_begin_disposition` | `handler` | K20 | Step Functions `FireBeginDisposition` | Move `ACCOUNTED` → `AWAITING_DISPOSITION`. No messaging. | `oerf-fire-step-begin-disposition` |
| `domains.building_fire_alert.steps.fire_generate_report` | `handler` | K20 | Step Functions `FireGenerateReport` | Publish the incident report from the stored rows. No messaging. | `oerf-fire-step-generate-report` |
| `domains.building_fire_alert.steps.fire_close` | `handler` | K20 | Step Functions `FireClose` | Write `CLOSED`, record the disposition, release the lock. No messaging. | `oerf-fire-step-close` |
| `domains.building_fire_alert.steps.fire_no_response` | `handler` | K20 | Step Functions `FireNoResponse` | Record the expired roll call. Does not move the incident. | `oerf-fire-step-no-response` |
| `domains.building_fire_alert.steps.fire_note_send_issue` | `handler` | K20 | Step Functions `FireNoteSendIssue` | Note a partial/failed security or reminder send on the timeline and continue the roll call. Does not move the incident. | `oerf-fire-step-note-send-issue` |
| `domains.building_fire_alert.steps.fire_record_failure` | `handler` | K20 | Step Functions `FireRecordFailure` | Record a failed fire step. Leaves `incident_state` unchanged. | `oerf-fire-step-record-failure` |
| `domains.building_fire_alert.steps.fire_escalate` | `handler` | K20 | Step Functions `FireEscalate` | Writes `ESCALATED` and records the fire-brigade notice. | `oerf-fire-step-escalate` |
| `domains.building_fire_alert.steps.fire_cancel` | `handler` | K20 | Step Functions `FireCancel` | Writes `CANCELLED` and releases the lock. | `oerf-fire-step-cancel` |
| `oerf.platform.ingest.handler` | `handler` | pending (OERF-201–207) | EventBridge `sim.reefer` / `TemperatureReading` | Read routing device item and tenant config. `dynamodb:UpdateItem` on the tenant table for `COUNTER#INCIDENT` only. Transact incident META plus lock. `states:StartExecution` on `STATE_MACHINE_ARN` only. | deployed `oerf-ingest` |
| `oerf.platform.inbound.handler` | `handler` | pending (OERF-201–207) | SQS inbound queue | Read/write routing and incident. Write evidence objects to `tenants/{tenant}/inbound/{incident}/{message_sha256}/{uuid}{ext}`. `states:SendTaskSuccess` only; section 5 keeps reply classification in Interpret, so this role sends no `states:SendTaskFailure`. `states:StopExecution` on executions of `oerf-cold-chain` only. No direct WhatsApp/SMS/SES APIs; audience join acks use `lambda:InvokeFunction` on the stage channel-router ARN only. | deployed `oerf-inbound` |
| `oerf.platform.channels.router` | `handler` | Mudita | Step Functions `SendViaRouter`, `SendOneWay`, `AcknowledgeReply`, `NotifyContinue`, `NotifyDivert`, and direct invoke | Read/write routing (`OUTMSG#`, `ADDR#`, `OUTBOX#`). Engagement sends also get, put, update, and transact on the incident table and read the tenant table. The only role with WhatsApp, SMS, and SES send. `INCIDENT_TABLE_NAME` and `TENANT_TABLE_NAME` are set. | deployed `oerf-channel-router` |
| `oerf.platform.report.generator` | `handler` | Mudita (OERF-117) | Step Functions | Read incident META, `EVT#`, and `READ#`. Write `REPORT_BUCKET_NAME` as versioned HTML (`reports/{tid}/{iid}/v{n}.html`) only when the key is absent. No SES. PDF is not a published artefact. | deployed `oerf-report-generator` |
| `oerf.platform.api.stream_broadcaster` | `handler` | Ananda (OERF-308) | Incident table stream | Read incident stream. Read routing subscriptions. Delete gone connections. `execute-api:ManageConnections` on this API. No Step Functions, no incident writes. No EventBridge `IncidentStateChanged` consumer. | deployed `oerf-stream-broadcaster` |
| `oerf.platform.api.ws_handler` | `handler` | Mudita (OERF-302) | `$connect`, `$disconnect`, `subscribe` | Read/write routing connection items only. | deployed `oerf-ws-handler` |
| `oerf.platform.api.ws_authorizer` | `handler` | Mudita (OERF-302) | WebSocket `$connect` authorizer | `cognito-idp:GetUser`. Write the connection binding. | deployed `oerf-ws-authorizer` |
| `oerf.platform.api.action_handler` | `handler` | Mudita (OERF-208) | none | No routes. The function and its name export stay until F8 so the deployed observability stack can update. Incident reads are the REST dashboard query function. | deployed `oerf-action-handler`, removed in F8 |
| `oerf.platform.evidence.vision` | `handler` | OERF-207 (behaviour, name pending). Ananda (OERF-310) for model and guardrail env. | EventBridge `Object Created` for `tenants/*/inbound/*/*/*.jpg`, `.png`, or `.webp` key patterns (five path segments) | Read evidence object. Write the evidence result on the incident. `bedrock:InvokeModel` on the approved model ARN. `bedrock:ApplyGuardrail` on the guardrail ARN and on `us.guardrail.v1:0` in us-east-1, us-east-2, and us-west-2. | deployed `oerf-evidence-analyzer` |
| AgentCore runtime | `oerf/platform/agent/agentcore/app.py` | OERF-206 behaviour. Ananda (OERF-312) for the runtime. | Invoke from Interpret | Read incident and tenant tables. `bedrock:InvokeModel` on Nova Lite. `bedrock:ApplyGuardrail` on the guardrail ARN and on `us.guardrail.v1:0` in us-east-1, us-east-2, and us-west-2. Pull the CDK asset repository. No incident writes, no channel send, no task token. | synth when context `agentcore:enabled` is true; default false |

`oerf-cold-chain` invokes these functions by fixed name: `GatherContext`, `Diagnose`, `Assess`, `Act`, `VerifyLoop` (payload step `Verify`), `QA`, `Close`, `RecordFailure`, `Escalate`, and `Cancel`. `Assess` ranks after `EngageDriverDiagnosis` returns. The data stack writes `arn:aws:lambda:{region}:{account}:function:{name}` into the definition and does not reference `OerfComputeStack`. `NotifyContinue` and `NotifyDivert` invoke `oerf-channel-router` (`step_name` `EngagementSendOneWay`) after `Act`, when `$.workflow.action.kind` is `continue` or `facility`. A missing kind goes to `VerifyLoop`. After `Escalate`, `NotifyEscalation?` runs `NotifySupervisor` when `$.workflow.escalation.notify.message` is present: channel router `EngagementSendOneWay`, message `supervisor_escalation`, role from the notify payload, `ResultPath: null` so a send failure does not fail the execution. `OPEN`, `Approval`, `SecureFacility`, and every later cold-chain task that is not in that list still invoke `ColdChainWorkflowStub`.

`oerf-engage-party` invokes `oerf-engage-cadence` for `ComputeNextRung` and `AdvanceRung` (`oerf.platform.cadence.engage.handler`), `oerf-channel-router` for `SendViaRouter`, `SendOneWay`, `AcknowledgeReply`, and `SendFinalQuestion`, `oerf-engage-interpret` for `Interpret` (`oerf.platform.cadence.interpret.handler`), and `oerf-engage-lifecycle` for callback, ladder-reset, final-question preparation, and exhaustion steps (`oerf.platform.cadence.engagement_lifecycle.handler`). The lifecycle handler resolves the tenant's configured callback role and wait, records the requesting role, and routes the next rung to the mapped callback role; callback pause does not extend the original deadline. Final question is prepared by lifecycle code as inline text, bypasses template lookup (the MVP template entry is empty), and is sent through the same router/task-token contract as a normal rung; its timeout is bounded by the remaining final-question interval. Exhaustion returns the configured action as data and does not itself mutate incident state. After recall, it best-effort expires the waiting ENG/ADDR rows so inbound no longer treats that number as waiting on the exhausted engagement. `HandleCallback`, `ResetLadder`, `PrepareFinalQuestion`, and `ApplyExhaustAction` no longer point at the generic workflow stub. Owner sign-off remains pending.

`EngagementSendViaRouter` passes `step_name`, `task_token`, and `workflow` from `SendViaRouter` and `SendFinalQuestion`. The handler stores the token on `ENG#` and then calls `route_outbound`. That Lambda return is not the task success. Inbound remains the only `SendTaskSuccess` caller. `RecallAnswer` calls the same step with `workflow` and no task token. When the `ENG#` row is `ANSWERED`, a reply with text is stored, and `workflow.response.intent` is not `clarify`, the return is `{status: already_answered, reply: <stored callback>}`. `AlreadyAnswered?` sends that object through `UseStoredReply` to `$.reply` and then `Interpret`. The return is `{status: pending, reply: null}` when the row can still be sent, and `SendViaRouter` opens the wait. Any other non-`WAITING` status raises. A `clarify` intent still reopens the row on the token send. The child result is stored at `$.workflow.diagnosis.engagement_result`.

`python -m scripts.demo_reply` reads `InboundQueueUrl` from `OerfComputeStack` and posts one provider message. It does not call `SendTaskSuccess`. Button ids are the slugs of `oerf_driver_checkin` in `scripts/whatsapp/templates.json`. In mocked mode the sender is the contact registry row written by `scripts.seed_runtime` (synthetic 555-01xx `e164`). The seeder also writes `PHONE#{e164}` on the routing table. Inbound treats a sender with or without `+` as that same E.164. End User Messaging delivers the digits without `+` in `whatsAppWebhookEntry`. In live mode the sender is SSM `/oerf/demo-numbers/{tid}/{role}`. `scripts.seed_runtime --live-contacts` reads that SecureString and writes the matching `PHONE#` ownership row. A missing parameter is skipped (`skipped {tid} live-contacts {role} (no parameter)`). An empty or invalid value stops the command. `--roles` limits the roles. It prints the role and the count, not the value. Without the flag the seeder does not read SSM.

Incident ids are allocated on the tenant table, `pk=TENANT#{tid}` / `sk=COUNTER#INCIDENT`, attribute `n`. `ADD` of 1 with `ReturnValues=UPDATED_NEW` yields `INC-{n:06d}`. Two tenants each start at `INC-000001`. Reset does not delete that row, tenant config, `INGEST#` dedupe rows, or `reports/{tid}/`. Reset does delete `TENANT#{tid}#OUTBOX#` rows on the routing table. With `python -m scripts.reset --reseed`, the same command also rewrites that tenant's demo device rows, **shipment** rows from `sim/seed/{tenant}`, and config from seed, without clearing the incident counter.

The execution input's `workflow.domain` is the domain ingest resolved (ADR-044 §4). `EngageDriverDiagnosis` and `EngageFacilityAccept` copy it to the nested `oerf-engage-party` input as `domain`. The execution input's `workflow.shipment` is a copy of the tenant shipment row. When that row has `product_profile` and no `product_profile_id`, ingest sets `product_profile_id` to the profile value. `PH-2841` stores `product_profile` `PP-2-8-45`, so GatherContext receives `product_profile_id` `PP-2-8-45`. The stored row is not rewritten. The start input does not include `cancel_requested`. A missing flag is not a cancel: `CancelRequested?` and each `CancelAfter*` choice require `IsPresent` before `BooleanEquals`.

The evidence bucket enables EventBridge notifications (not an S3 Lambda notification, to avoid a data/compute stack dependency cycle). Compute owns `EvidenceObjectCreatedRule`, matching `aws.s3` / `Object Created`, the evidence bucket, and `tenants/*/inbound/*/*/*.jpg`, `.png`, or `.webp` key patterns (five path segments); it targets `oerf-evidence-analyzer`. The analyzer derives tenant and incident only from the matching key and writes analysis/verification to the canonical incident META item. The analyzer does not write objects, so it cannot recursively trigger itself. PDFs are retained but excluded from automatic vision analysis. The existing tenant-only `tenant_key` guard remains as a compatibility check for direct invocation; object-event parsing accepts only incident-scoped inbound image keys.

Current IAM that the target replaces:

- Channel router: `ses:SendEmail` on the SES identity when `SES_SOURCE_EMAIL` is set, `sns:Publish`. `social-messaging:SendWhatsAppMessage` is the phone-number-id ARN when `whatsapp:phoneNumberId` is set, otherwise `*` on a mocked synth. `channels:live` requires the id.
- Evidence analyzer: `bedrock:InvokeModel` on the approved foundation-model ARN. `bedrock:ApplyGuardrail` on the guardrail ARN and on `us.guardrail.v1:0` in us-east-1, us-east-2, and us-west-2.
- Report generator: no `ses:SendEmail`. Writes the report bucket only. HTML is the published document (`REPORT_PDF_BACKEND=none`).
- `oerf-action-handler` has no routes and no alarm. The inbound role holds `states:SendTaskSuccess` (ADR-028). A decline or an unusable reply travels through the engagement decision branch (section 5). Dashboard actions are `POST /incidents/{id}/actions` on the REST dashboard handler, queued to SQS. Incident reads are the same REST API. F8 removes the function and its export.

`states:SendTaskSuccess` is not resource-scopable. The wildcard resource stays, limited to the inbound role, and is recorded in `docs/security/iam-exceptions.md` when that file exists. `states:SendTaskFailure` is not granted to the inbound role.

Package markers for `domains.cold_chain_excursion.steps` are not in the tree yet. OERF-301 wires the handler strings above and does not invent a second path.

## 9. Runtime environment

Owner: Ananda (OERF-301). Env-name convention acked by 301.

Resource identifiers use the deployed suffix. OERF-301's short names (`TENANT_TABLE`, `INCIDENT_TABLE`, `ROUTING_TABLE`, `PLATFORM_TABLE`, `EVIDENCE_BUCKET`, `REPORT_BUCKET`) are not used.

This ticket does not rename variables on deployed functions. OERF-301 sets missing names on new functions and adds a missing name to an existing function only when that function starts reading it.

| Name | Status | Set by |
| --- | --- | --- |
| `TENANT_TABLE_NAME` | required on new readers | OERF-301 |
| `INCIDENT_TABLE_NAME` | deployed | compute stack |
| `ROUTING_TABLE_NAME` | deployed on inbound, router, and related readers; also on OerfApiStack `DashboardQueryFunction` for audience driver remove (`PHONE#` and audience rows) | compute stack, API stack |
| `PLATFORM_TABLE_NAME` | required on new readers | OERF-301 |
| `EVIDENCE_BUCKET_NAME` | Inbound uses it to store evidence. EventBridge passes the bucket name to `oerf-evidence-analyzer`; analyzer reads the object from the event bucket/key. | compute stack |
| `REPORT_BUCKET_NAME` | deployed on the report function | compute stack |
| `EVENT_BUS_NAME` | value `oerf-events`. Required on ingest and any publisher. | OERF-301 |
| `STATE_MACHINE_ARN` | Inbound and ingest. Ingest uses it for `StartExecution`. Inbound uses it to derive the execution ARN for `StopExecution`. | compute stack |
| `INBOUND_QUEUE_URL` | Inbound queue URL. Set on the OerfApiStack dashboard action function, which sends the dashboard action. | OERF-301 |
| `CONFIG_ROOT` | directory of domain packages inside the asset. Value `domains`. The config library currently resolves the installed `domains` package and does not read this variable. | OERF-301, when a function needs an explicit root |
| `LOG_LEVEL` | logging level name. Default `INFO` when unset. | OERF-301 / OERF-303 |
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
| `GUARDRAIL_ID` | Vision only. Id of the guardrail in `OerfComputeStack`. | OERF-310 |
| `GUARDRAIL_VERSION` | Vision only. Published version of that guardrail. | OERF-310 |
| `AGENT_RUNTIME_ARN` | Value of stack output `AgentRuntimeArn` when context `agentcore:enabled` is true. Cross-stack export name is `AGENT-RUNTIME-ARN` because an export name cannot contain underscores. Set on Interpret only in that case. Default synth leaves it unset. | OERF-312 |
| `AGENTCORE_CONNECT_TIMEOUT` | Interpret. `1`. Clamped to 1–2. | OERF-217 |
| `AGENTCORE_READ_TIMEOUT` | Interpret. `10`. Clamped to 1–10. | OERF-217 |
| `AGENTCORE_MAX_ATTEMPTS` | Interpret. `2`, including the first try. Clamped to 1–2. | OERF-217 |
| `CLASSIFIER_CONNECT_TIMEOUT` | AgentCore runtime. `1`. Clamped to 1–2. | OERF-217 |
| `CLASSIFIER_READ_TIMEOUT` | AgentCore runtime. `6`. Clamped to 1–6. | OERF-217 |
| `CLASSIFIER_MAX_ATTEMPTS` | AgentCore runtime. `1`. An override above 1 is ignored. | OERF-217 |
| `SANDBOX_JOIN_ENABLED` | Inbound. `true` on `stage=dev`, `false` on `stage=main`. Gates sandbox `JOIN`. | compute stack |
| `AUDIENCE_JOIN_ENABLED` | Inbound. `true` on `stage=dev`, `false` on `stage=main`. Gates `JOIN DRIVER`. | compute stack |
| `CHANNEL_ROUTER_FUNCTION_NAME` | Inbound. Stage-qualified name of `oerf-channel-router` for audience join ack and reroute ack invoke. | compute stack |

`GUARDRAIL_ID` and `GUARDRAIL_VERSION` are set on `oerf-evidence-analyzer` only. Values come from `infra/config/guardrail.json`. Content filters use the Standard tier at high strength. That tier requires the US guardrail profile `us.guardrail.v1:0`, which the stack passes as `arn:aws:bedrock:{region}:{account}:guardrail-profile/us.guardrail.v1:0`. Denied topics are a product release or rejection, and a medical or safety claim. Phone, email, and name are anonymized on input and output. The vision role may call `bedrock:ApplyGuardrail` on that guardrail ARN and on `arn:aws:bedrock:{region}:{account}:guardrail-profile/us.guardrail.v1:0` for `region` in us-east-1, us-east-2, and us-west-2. It may call `bedrock:InvokeModel` on the Nova Lite foundation-model ARN. Those three profile ARNs are the destination regions for source us-east-1 in the [guardrail profile permissions guide](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrail-profiles-permissions.html).

The live Converse call sends `guardrailConfig` with `trace` set to `disabled` when `GUARDRAIL_ID` is set. The mock path does not. The [Converse guardrail guide](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-use-converse-api.html) evaluates message text and `guardContent`. It does not list the model `image` content block. Image filters are off by default and, in the [image-filter guide](https://docs.aws.amazon.com/bedrock/latest/userguide/guardrails-mmfilter.html), are shown on ApplyGuardrail and on image-generation InvokeModel. This guardrail leaves the image modality unset. Vision may still send a WebP image, which those filters do not accept.

### 9.1 Agent runtime

Context `agentcore:enabled` defaults to false so synth does not build an image. When it is true, `OerfComputeStack` adds an AgentCore runtime (`aws_cdk.aws_bedrockagentcore.Runtime` and `CfnRuntime` underneath). The image context is [oerf/platform/agent/agentcore/](../oerf/platform/agent/agentcore/). `oerf/platform/agent/runtime.py` stays the step composition root.

The placeholder listens on port 8080. `POST /invocations` reads a JSON object with `tenant_id`, `incident_id`, `task`, `inputs`, and `trace_id`. It returns `{"status": "placeholder", "fallback": true}` and does not echo those fields. `GET /ping` returns `{"status": "Healthy"}`. The docstring on `handle` is `placeholder, behaviour owned by OERF-206`.

For Phase 1 free-text driver classification (`task=interpret`), the only reply content supplied in `inputs` is `reply_text`, capped at 4,000 characters by inbound. Do not add reply text to the invocation envelope outside `inputs.reply_text`, or load it from a message/media store. The runtime proposes strict JSON with exactly `category`, `intent`, `fields`, and `confidence`; `category` is the corpus `expected_intent` label, and `intent` is only a proposal from the closed ASL intent enum. The Interpret Lambda offers that classifier only when `policy_id` is `critical_field`. The deterministic Interpret caller validates the schema, category-to-intent mapping, confidence, allow-listed fields, and tenant policy, and sets the final `response.category`, `response.intent`, `response.valid`, `response.fields`, `response.confidence`, and empty `response.evidence_refs`. On that policy, category `answer` and `call-me` are the only accepted proposals; a `decline` proposal maps to `clarify`. A missing, malformed, blocked, low-confidence, unavailable, or timed-out proposal is unusable and maps to `clarify`/`ResetLadder`. The Lambda uses the tenant's effective `evidence.min_confidence` (packaged default `0.8`). `CLASSIFIER_CONFIDENCE_FLOOR` remains `0.8` for callers that inject no tenant policy, including the offline evaluator. A missing, unreadable, or out-of-range tenant floor fails closed and does not widen acceptance. The tenant-table read uses a connect timeout of 1 second, a read timeout of 2 seconds, and 1 attempt. The AgentCore client uses a connect timeout of 1 second, a read timeout of 10 seconds, and at most 2 attempts (worst case 22 seconds). Those two calls run in sequence, so their combined worst case is 25 seconds. The classifier Bedrock client uses a connect timeout of 1 second, a read timeout of 6 seconds, and 1 attempt, inside one AgentCore read. All of this stays under the 30-second Interpret timeout. The existing advisory task remains separate and backward-compatible; this contract does not authorize runtime side effects.

The `task=interpret` proposal is produced by `oerf/platform/agent/agentcore/classifier.py`. The runtime schema is closed: `category` and `intent` are `Literal` enums, `fields` allows only `fault_code` and `setpoint_temp_c`, `confidence` is a float in `[0, 1]`, and an unknown key or a non-finite number is rejected. The prompt marks the reply as untrusted data and the existing Bedrock Guardrail applies. The runtime returns `{"status": "proposal", "fallback": false, "proposal": {...}}` or the documented fallback; the proposal has no `valid` key. A `fault_code` field is kept only when the tenant's own `FAULTCODE#` catalog (pattern 5) contains it. The runtime and the Interpret Lambda both read that catalog with a read-only tenant-table grant. `scripts.seed_runtime` writes synthetic demo rows for tenant t1 (`TENANT#t1` / `FAULTCODE#{E17,E05,E22,E09}`) from `sim/seed/t1/faultcodes.json`. That file is not an authoritative catalog. Other tenants have no rows, so a code proposal for them fails closed. There is no global allow-list. The row shape is `TENANT#{tenant_id}` / `FAULTCODE#{code}`.

The runtime idle timeout is 60 seconds and the max lifetime is 5 minutes. The network mode is public. The execution role may pull the image, write its log group, call X-Ray, invoke Nova Lite, apply the guardrail, and read the incident and tenant tables. It cannot write those tables or call Step Functions, WhatsApp, SMS, SES, or SNS.

Section 8 does not name a caller role for OERF-206. The stack adds placeholder role `oerf-agent-caller`, trusted by `lambda.amazonaws.com`, with `bedrock-agentcore:InvokeAgentRuntime` on the runtime ARN only. OERF-206 replaces that role when it names the real caller.

The image is published to the CDK asset repository. The execution role pulls that repository: `ecr:BatchGetImage` and `ecr:GetDownloadUrlForLayer` on its ARN. `ecr:GetAuthorizationToken` is `*` because ECR authorization has no resource type.

Provider secrets stay in Secrets Manager, referenced by name or ARN. They are not environment variables.

Synth: [infra/app.py](../infra/app.py) takes the account from context `account`, then `CDK_DEFAULT_ACCOUNT`, then the placeholder `000000000000`. A CloudFormation rule rejects a deploy of that placeholder. Region resolves context `region`, then `CDK_DEFAULT_REGION`, then `us-east-1`.

## 10. Logger

Owner: OERF-303. Module: [oerf/platform/observability/logging.py](../oerf/platform/observability/logging.py). `get_logger(name)` returns a stdlib logger with a redaction filter. `log(logger, level, msg, **fields)` writes one JSON object to stdout with `sys.stdout.write` and a flush. The filter does not pass the record to a logging handler, so the CloudWatch log event is that object. A failed channel-router line sets `channel` to `none` when the route has no channel.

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

Owner: Ananda (OERF-310). Module: [oerf/platform/observability/ai_trace.py](../oerf/platform/observability/ai_trace.py). OERF-206 and OERF-207 call `record_invocation` from their own handlers. This contract does not wire it into a handler owned by someone else.

The mapping has exactly `model_id`, `latency_ms`, `input_tokens`, `output_tokens`, `guardrail_action`, and `outcome`. With an open X-Ray segment, each one is an annotation. `record_invocation` raises `TraceRejected` for any other field, including a prompt, an image, raw model output, a phone number, an email address, or a name. `guardrail_action` and `outcome` are short tokens such as `NONE`, `BLOCKED`, `ANONYMIZED`, `SUCCESS`, or `ERROR`. The guardrail trace is not an argument.

## 11. Message templates

Owner: Ananda (WhatsApp channel infrastructure) for [scripts/whatsapp/templates.json](../scripts/whatsapp/templates.json). Logical names live in [domains/cold_chain_excursion/messages.json](../domains/cold_chain_excursion/messages.json).

WhatsApp template name: `oerf_<logical_name>` on main, and on dev while `WHATSAPP_STAGE_URL_TEMPLATES` is unset or not `true`. When that variable is `true`, the two URL-button templates are `oerf_dev_ops_escalation_options` and `oerf_dev_qa_report_ready`. The router learns this from the variable, which `OerfComputeStack` sets only for `stage=dev` and context `whatsapp:stageUrlTemplates=true`. The twenty names in `templates.json` are the Utility templates. Category `UTILITY`, language `en`.

The two URL-button templates send a `button` component after the body parameters: `type` `button`, `sub_type` `url`, one `text` parameter. `index` is `"1"` for `ops_escalation_options` (quick reply, then the dashboard URL) and `"3"` for `qa_report_ready` (three quick replies, then the report URL). The text is the incident id or `facts.report_id`. It must match `^[A-Za-z0-9_-]+$`. When `WHATSAPP_STAGE_URL_TEMPLATES` is true, a missing or unsafe value fails that WhatsApp attempt with reason `invalid_button_data` and the router tries the next channel. The send log records that reason and does not record the suffix, the number, or the body. With the flag off, a missing or unsafe value still raises and the message is not sent. `templates submit --stage dev` creates only the two `oerf_dev_*` copies. Their button host is `DashboardUrl` from `OerfApiStack-dev` at submit time. `templates status --stage dev` lists those copies and the shared names. A dev run does not create or change main's templates.

Notion page 20 sections 3 and 4 (free-form in-session replies, voice script, SMS and email text) do not get a WhatsApp template. Catalog names in that bucket:

- Voice script: `driver_call`.
- In-session free-form: `final_question` (cold-chain policies set it null for the MVP), `evidence_confirm`, `evidence_unreadable`, `concern_reply`, `evidence_resubmitted`, `disambiguation`, `voice_note_unsupported`, `callback_ack`, `reopened_late_reply`, `judge_welcome`, `sandbox_full`, `audience_join_welcome`, `audience_join_duplicate`, `audience_join_rejected`, `audience_join_daily_full`, `audience_join_pool_full` (WhatsApp bodies in the domain catalog; sent as one-way acks after `JOIN DRIVER`, not as named Utility templates).

SMS and email strings are renderings of a logical message, not extra template names. No catalog name sits outside `templates.json` and that bucket.

## 12. Path ownership

No `CODEOWNERS` file is in the repo. This map is the contract until one is added.

| Path | Owner |
| --- | --- |
| `infra/stacks/data_stack.py` | Data-stack owner. Changes only through `docs/change-requests/`. |
| `infra/app.py`, `infra/stacks/compute_stack.py` | Ananda (OERF-301) |
| `oerf/platform/channels/router.py` | Mudita |
| `oerf/platform/report/` | Mudita (OERF-117) |
| `oerf/platform/api/action_handler.py` | Mudita (OERF-208) |
| `oerf/platform/api/ws_handler.py`, `ws_authorizer.py` | Mudita (OERF-302) |
| `oerf/platform/api/stream_broadcaster.py` | Ananda (OERF-308). Stays in `api/` unless OERF-302 agrees to move it. |
| `oerf/platform/evidence/vision.py` | OERF-207 for behaviour. Ananda (OERF-310) for model, guardrail, and IAM scope. |
| `oerf/platform/observability/ai_trace.py` | Ananda (OERF-310). `logging.py` is OERF-303. |
| `web/**` | Mudita (OERF-302 and the dashboard tickets) |
| `scripts/whatsapp/` | Ananda (WhatsApp channel infrastructure) |
| `docs/interfaces.md` | Ananda (OERF-304), then OERF-306 |
| `.github/workflows/` | DevOps (OERF-313) |
| OERF-112–118, 309, 311 | Mudita |
| OERF-303, 304, 305, 306, 307, 308, 310, 312 | Ananda |

Mudita's other ticket numbers in this table are ownership for coordination. They do not extend this file's sign-off table.

## 13. Decisions recorded with this version

| # | Decision | Owner |
| --- | --- | --- |
| 1 | Resource env vars use `*_TABLE_NAME` and `*_BUCKET_NAME`. | Ananda, 301 (acked) |
| 2 | Role comes from `cognito:groups`. `custom:role` is dropped. | contract |
| 3 | Actions are `POST /incidents/{id}/actions` with `confirm_transfer`, `pick_option`, or `cancel`, plus `action_id`, via SQS. | Mudita, 208/302 |
| 4 | Incident key `TENANT#{tid}#INC#{iid}` is authoritative. Ingest writes it. | Mudita, 208 |
| 5 | `states:SendTaskSuccess` belongs only to the inbound handler. | Ananda, 301 |
| 6 | WebSocket scopes are incident (full sanitized event) and tenant list (summary only). No `ALL`. | Ananda 308, Mudita 302 |
| 7 | Simulator `Detail` keeps `tenant_id` and `shipment_id`. Ingest uses `DEVICE#{id}` and drops the event when `detail.tenant_id` disagrees. | OERF-118 and ingest |
| 8 | GSI1 by status is how `GET /incidents` lists. Partition `TENANT#{tid}#STATUS#{state}`. | data-stack, 302 |
| 9 | Lifecycle shape uses source `oerf.incident`, detail-type `IncidentStateChanged`, and the detail in section 4.2. The incident-table stream drives WebSocket broadcasts; no EventBridge consumer or lifecycle rule is registered. | Ananda, 308 |
| 10 | Page 20 sections 3–4 need no WhatsApp template. The outside list is empty (section 11). | Ananda, WhatsApp infra |
| 11 | OERF-201–207 owner names stay blank until Ananda fills them. | Ananda |
| 12 | Free-text driver interpretation uses an agent-proposed closed vocabulary; deterministic validation owns routing and validity; inbound alone resumes task tokens (ADR-042). | OERF-209 |

## 14. Open items

1. OERF-201–207 owner names. Blank on purpose.
2. Retired in v1.14. `POST /incidents/trigger` is removed. Ingest is the only start path.
3. Closed in v1.40. The report function publishes HTML and does not send email. SES stays on the channel router (ADR-008).
4. Closed in v1.40. `custom:tenant_id` is added without replacing the pool; the pre-token trigger copies it onto access tokens. Demo users still need the attribute set at seed time.
5. Closed in v1.40. Incident GSI1 is defined and `GET /incidents` queries it.

## 15. Sign-off request

Post this:

> Interface contract v1.41 is in `docs/interfaces.md`. Please sign the row for your ticket.
>
> Already decided: env vars use `*_TABLE_NAME` / `*_BUCKET_NAME` (301 acked). Role is `cognito:groups`. Tenant is `custom:tenant_id` on the pool (AddCustomAttributes) and on the access token (pre-token trigger). Dashboard actions are `POST /incidents/{id}/actions` with `confirm_transfer`, `pick_option`, or `cancel` and a client `action_id`, queued to SQS. Incident key is `TENANT#{tid}#INC#{iid}`. `GET /incidents` uses GSI1 `TENANT#{tid}#STATUS#{state}`. `SendTaskSuccess` is inbound only. WebSocket subscriptions are incident (sanitized full event) or tenant list (summary: incident_id, state, stage, version); no ALL. Simulator readings keep tenant_id and shipment_id; ingest trusts `DEVICE#{id}` and drops a mismatch. Lifecycle delivery is the incident stream (`oerf-stream-broadcaster`); there is no EventBridge `IncidentStateChanged` consumer. Reports are versioned HTML; the report role does not send SES.
> OERF-201–207 names are still blank. Reply on your row if this matches what you will build. Vivek (OERF-206) has signed off; remaining owner sign-offs are pending.
