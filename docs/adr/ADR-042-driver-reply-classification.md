# ADR-042: Classify free-text driver replies with rule-owned routing

- **Status:** Accepted
- **Date:** 2026-11-17
- **Amended:** 2026-12-04
- **Tracker:** OERF-209

## Amendment (2026-12-04)

This amendment is the gate ADR-044 required before question rows and per-question proposers. It amends decisions 4 and 6. Rules still own routing.

1. **Question content is configuration.** `QUESTION#{policy}#v{n}` holds that question's keywords, facility answers, prompt, and fault-code pattern. A missing row keeps the packaged keyword map. A published row overrides those fields for that tenant; keyword and facility-answer overrides must match the policy's supported `(intent, valid, fields)` outcomes. A keyword match still does not call a model, and a facility word that the question map marks valid, including `decline` on `partner_request`, stays a valid answer. Opening an incident pins `published_versions.questions[policy]` (`0` pins the packaged defaults), and Interpret reads that pinned version so later publishes do not alter an open incident. A published `prompt` overrides the question text passed to the proposer while keeping the closed vocabulary and untrusted-reply framing.
2. **Proposers are per tenant and per question.** `decision_model` on `CONFIG#` sets, for each supported question, which proposers are on, their order, `min_confidence`, and whether the tenant consents to data leaving AWS. The Jev key stays in SSM. Jev runs only when the deployment has that parameter, the question turns Jev on, and consent is true. AgentCore runs only when the deployment flag is on and the question turns it on. A tenant that has not published `decision_model` keeps Jev off (no recorded egress consent), while AgentCore may follow the deployment flag. Publishing the model is what lets one tenant use Jev while another does not, without a new deploy. Only `critical_field` currently has a closed proposer vocabulary and validator; `decision_model` rejects unsupported policies (such as `partner_request`) until they define their own proposer vocabulary and validation.

## Context

The existing inbound handler correlates a driver reply to one engagement and resumes that engagement's task token. Interpret already maps known buttons and keywords without calling AgentCore. Free-text replies need a closed-vocabulary interpretation to continue the existing ASL engagement safely; the model must not become a workflow authority.

## Decision

1. **Keep the boundary:** AgentCore may propose a constrained classification for bounded free text only. Deterministic Interpret validation owns final `response.intent` and `response.valid`. The model cannot send messages, write incident state, resume a task token, or select an arbitrary workflow action.
2. **Keep labels distinct:** `response.category` is the corpus `expected_intent`/FR-M3 label (`answer`, `decline`, `help`, `concern`, `call-me`, `unrelated`). The dataset's descriptive evaluation-slice `category` (for example `clean_code`, `hinglish`, or `driving_safety`) remains a separate evaluation-only value. `response.intent` is the ASL-routing vocabulary: `unit_running`, `unit_stopped`, `unknown`, `decline`, `call_me`, or `clarify`. The unsupported corpus label `answer` is never sent to ASL as an intent.
3. **Validate the proposal:** the proposal has only `category`, proposed `intent`, `fields`, and `confidence`. `fields` is allow-listed to `fault_code` and numeric `setpoint_temp_c`; confidence is in [0, 1]. Text-only Phase 1 has no evidence references. Proposed values are not authoritative. Fault-code extraction is unverified until it passes the existing tenant catalog policy; missing or unreadable catalog data fails closed.
4. **Use the approved routing, and only for driver diagnose:** the classifier runs only when `policy_id` is `critical_field`. Any other policy, or a missing policy, maps an unknown reply to invalid `clarify` and does not call the classifier or read the tenant table. On `critical_field`, `answer` maps to `unit_running`, `unit_stopped`, or `unknown`; only a schema- and policy-valid answer is valid. A fault-code field must pass tenant catalog validation. A valid answer follows existing `AcknowledgeType?` → `AcknowledgeReply` → `Answered`. `call-me` maps to valid callback intent `call_me` and existing `HandleCallback`. A `decline` proposal is not a diagnosis: it maps to invalid `clarify`. `help`, `concern`, `unrelated`, and any unmatched, malformed, low-confidence, unavailable, or timed-out classification also map to invalid `clarify` and existing `ResetLadder`; these do not consume the reply. Keyword maps stay policy-scoped and do not call the classifier, so a facility `decline` word on `partner_request` is still a valid answer.
5. **Preserve ingress authority:** inbound remains the only component that resumes a task token. Known buttons and keywords bypass AgentCore. The reply text is sensitive, bounded to 4,000 characters (the existing inbound limit), and is not newly persisted or written to logs or traces.
6. **Keep Phase 1 narrow:** no media interpretation, facility/operations classification, generated chat, or new ASL state. Classification is `critical_field` only.

## Consequences

- Existing task-token lifecycle, correlation, and state-machine structure remain unchanged. Unclear replies use `clarify` and the existing reset/retry behavior.
- The classifier may be unavailable or return unusable output without advancing an engagement on an unsupported answer; Interpret fails closed to clarification.
- Tenant t1's seed includes a synthetic demo catalog for E17, E05, E22, and E09 (`sim/seed/t1/faultcodes.json`). It is not an authoritative catalog. Other tenants still have no `FAULTCODE#` rows, so a code proposal for them fails closed. There is no global allow-list.
- OERF-210–214 implement and validate the contract; the interface and runtime changes remain subject to their owners' sign-off.

## Alternatives considered

- **Let the model choose an arbitrary ASL route or mark its own answer valid:** rejected; the workflow boundary must remain deterministic.
- **Pass corpus `answer` directly to ASL:** rejected; it is an evaluation label, not a supported ASL route.
- **Treat extracted fault codes as trusted or add a global allow-list:** rejected; policy must be tenant-scoped and fail closed.
- **Add new states for unclear replies:** rejected; existing `clarify`/`ResetLadder` behavior is sufficient.
