# Decision-model providers and Jev runbook

Interpret uses a pluggable decision-model provider interface (`oerf/platform/cadence/providers.py`) to propose classifications for free-text driver replies on `critical_field`. Three providers ship out of the box:

| Provider | Name | Default? | Where data stays |
| --- | --- | --- | --- |
| Disabled | `none` | Default when neither flag is set (buttons and keywords only) | Inside AWS |
| Bedrock AgentCore (Nova Lite) | `bedrock` (`agentcore` in tenant `decision_model`) | Default when `agentcore:enabled=true` | Inside AWS |
| TypeSafe Jev | `jev` | Off by default | Reply text and question prompt leave AWS |

Providers only propose. Interpret still decides with `validate_proposal`, the confidence floor, and deterministic routing ([ADR-042](adr/ADR-042-driver-reply-classification.md), [ADR-043](adr/ADR-043-jev-reply-classifier.md), [ADR-044](adr/ADR-044-domain-packs-and-config-v2.md)). See [agentcore.md](agentcore.md) for the Bedrock AgentCore runtime runbook.

## Where a decision model helps, and where it does not

| Question in the workflow | Decision model? | Why |
| --- | --- | --- |
| Driver free text on `critical_field`: unit running, stopped, unknown, call-me, decline, help, concern, or unrelated | **Yes** (when enabled) | Closed choice. Jev returns one option key and a probability, so the reply cannot steer output outside the option set. Bedrock AgentCore returns a schema-constrained proposal. |
| Fault code in that reply (`E17`, `e-17`, `E 1 7`) | No: regex pattern plus tenant `FAULTCODE#` catalog | Jev picks options; it does not extract values. Only a single catalog code is kept. A published `QUESTION#critical_field` row can replace the fault-code regex. |
| Setpoint temperature in that reply | No on Jev; optional on Bedrock | Not extracted on the Jev path. AgentCore can propose `setpoint_temp_c`. |
| Facility and approver free text (`partner_request`, `approval_fast`) | No | ADR-042 and interface v1.73 limit free-text classification to `critical_field`. `decision_model` rejects unsupported policies; these stay on buttons and keywords. |
| Buttons and known words | No | `map_reply` handles packaged and published `QUESTION#` keywords without any model call. |
| Divert approval, recovery choice, containment | No | Rules (`assess`, `approval`, `verify`) always decide. |

## Behaviour

1. A reply on `critical_field` that matches no button or keyword reaches Interpret.
2. Interpret loads the incident-pinned `QUESTION#critical_field` version from `published_versions.questions` (`0` keeps packaged defaults) for keywords, fault-code pattern, and optional custom question prompt.
3. Interpret reads the tenant's published `CONFIG#` `decision_model` (if any) and resolves the enabled providers through `ProviderRegistry` (`oerf/platform/cadence/providers.py`). A tenant without a published `decision_model` keeps Jev off (no recorded egress consent), while Bedrock AgentCore may follow `AGENTCORE_ENABLED`. If the tenant table is configured and `decision_model` cannot be read, all proposers close fail-safe.
4. When Jev runs, `JevReplyClassifier` sends one `choice` question to `POST https://api.typesafe.ai/v1/systemone` (or `JEV_ENDPOINT`). The state carries only `asked` (the published `QUESTION#` prompt or packaged question) and `reply` (the driver's free text).
5. The chosen Jev option maps to an ADR-042 proposal:

   | Jev option | Category | Proposed intent | Interpret outcome |
   | --- | --- | --- | --- |
   | `unit_running` / `unit_stopped` / `unknown` | `answer` | same | Answered, when confidence >= floor |
   | `call_me` | `call-me` | `call_me` | HandleCallback, when confidence >= floor |
   | `decline` | `decline` | `decline` | clarify (ResetLadder) |
   | `help` / `concern` / `unrelated` | same | `clarify` | clarify (ResetLadder) |

5. `validate_proposal` applies the floor, the field rules, and the `critical_field` intent set.
6. **Fallback.** When Jev errors (no key, timeout, non-200, malformed body, a different model version) or its confidence is below the tenant floor, Interpret asks AgentCore, if `agentcore:enabled` is on, with one attempt. A confident Jev answer stops there, even a `decline` or `help` that clarifies. If AgentCore also fails, or is off, the reply clarifies. The engagement never fails because of Jev.
7. The response carries `source`: `jev` or `llm` (AgentCore), whichever proposal decided it. Interpret sets it.
8. Each Jev call writes a sanitized trace: model id, latency, token counts, and an outcome token (`OK`, `TIMEOUT`, `HTTP_429`, `MODEL_MISMATCH`, …). The reply text and the key are never logged.
9. Each Jev call also writes one Embedded Metric Format line in the stage channel namespace (`OERF/Channels` on main, `OERF/Dev/Channels` on dev): `JevError` (one unless the call succeeded) and `JevLatencyMs`, dimensioned by the same outcome token and again with no dimension. The reply text, prompt, model output, and key are never in the line. When `jev:enabled` is on, `OerfObservabilityStack` adds a `JevError` alarm (no-dimension sum, greater than zero in five minutes) and a dashboard widget; with the flag off there is no line and no alarm.

## Deployment settings and flags

Default synth uses provider `none` (no model env vars, no SSM or AgentCore invoke permissions). Passing `-c agentcore:enabled=true` selects `bedrock` as the default provider. Jev stays **off by default**.

| CDK context | Lambda env var | Default | Purpose |
| --- | --- | --- | --- |
| `decision_model:provider` | `DECISION_MODEL_PROVIDER` | unset (`none` or `bedrock` from flags) | Explicitly pin the deployment provider to `none`, `bedrock`, or `jev`. `none` blocks all proposers; `bedrock` blocks Jev; unknown values fail closed to `none`. |
| `jev:enabled` | `JEV_API_KEY_PARAM` | `false` | Enables Jev and grants `ssm:GetParameter` on `/oerf/jev/api-key` (main) or `/oerf/dev/jev/api-key` (dev). |
| `jev:model` | `JEV_MODEL` | `jev-1.14.0` | Pinned Jev model version. A response from any other version fails closed (`MODEL_MISMATCH`). |
| `jev:endpoint` | `JEV_ENDPOINT` | `https://api.typesafe.ai/v1/systemone` | Optional HTTPS endpoint override. Non-HTTPS endpoints are rejected at synth and runtime. |
| _(fixed)_ | `JEV_TIMEOUT_SECONDS` | `3` | Single-attempt timeout (Interpret clamps to 1-5 s). |
| `agentcore:enabled` | `AGENTCORE_ENABLED`, `AGENT_RUNTIME_ARN` | `false` | Enables the Bedrock AgentCore proposer (alone or as Jev fallback). |

Time budget, inside the unchanged 30-second Interpret timeout:

| Step | Worst case |
| --- | --- |
| Tenant read | 3 s |
| Jev key read (first call per warm container) | 3 s |
| Jev call | 3 s (at most 5) |
| AgentCore, one attempt after Jev | 11 s |
| **Total** | **20 s (at most 22)** |

## Enabling Jev (deployment and per-tenant)

1. **Data-processing review.** Confirm legal/privacy approval for sending driver reply text outside AWS to TypeSafe.
2. **Store the key in SSM** (never commit keys or put them in CDK templates):

   ```bash
   aws ssm put-parameter \
     --name /oerf/dev/jev/api-key \
     --type SecureString \
     --value '<key>'
   ```

   Use `/oerf/jev/api-key` on `main`.
3. **Score before enabling** against the synthetic evaluation corpus (see [Evaluation fixtures](#evaluation-fixtures) below). Enable only when the cascade's category accuracy is at least Bedrock's and Jev's `>=0.9` band is calibrated.
4. **Deploy** with Jev enabled (keeping AgentCore for fallback):

   ```bash
   cdk deploy -c stage=dev -c agentcore:enabled=true -c jev:enabled=true
   ```

   Or select the provider explicitly with `-c decision_model:provider=jev` (and optionally `-c jev:model=<version>` and `-c jev:endpoint=https://...`).
5. **Enable per tenant in `CONFIG#`** (without a redeploy for additional tenants) by publishing `decision_model`:

   ```json
   {
     "decision_model": {
       "min_confidence": 0.8,
       "data_egress_consent": true,
       "questions": {
         "critical_field": {
           "providers": { "jev": true, "agentcore": true },
           "proposer_order": ["jev", "agentcore"]
         }
       }
     }
   }
   ```

   Set `"data_egress_consent": false` or `"jev": false` on any tenant that must stay inside AWS (Bedrock only) or off (`"jev": false, "agentcore": false`).
6. **Verify** that a free-text `critical_field` reply returns `source: jev` and logs a trace with `outcome: OK` and `model_id: jev-1.14.0`.

## Turning Jev off

- **One tenant:** publish `decision_model` with `data_egress_consent: false` or `questions.critical_field.providers.jev: false`. No deploy required.
- **Whole deployment:** deploy without `jev:enabled` (or with `-c decision_model:provider=bedrock` or `-c decision_model:provider=none`). Interpret returns to Bedrock alone or buttons and keywords only. No data migrates.

## Rotating the Jev API key

Interpret reads the SecureString named by `JEV_API_KEY_PARAM` with decryption on first use and caches it in memory (`_jev_key_cache`) for the lifetime of the Lambda container. Failed or empty reads are never cached.

1. Generate a new API key in TypeSafe while keeping the old key active during rollout.
2. Overwrite the SSM SecureString parameter (do not echo the key to logs or commit it):

   ```bash
   aws ssm put-parameter \
     --name /oerf/dev/jev/api-key \
     --type SecureString \
     --value '<new-key>' \
     --overwrite
   ```

   Use `/oerf/jev/api-key` on `main`.
3. **Recycle warm Interpret containers** if immediate cutover is required (otherwise warm containers keep the cached key until they recycle naturally). Either redeploy `OerfComputeStack` or update a harmless Lambda setting such as the function description:

   ```bash
   aws lambda update-function-configuration \
     --function-name oerf-dev-engage-interpret \
     --description "Rotated Jev key $(date -u +%Y-%m-%dT%H:%M:%SZ)"
   ```

   Use `oerf-engage-interpret` on `main`.
4. Confirm fresh invocations log `outcome: OK` in CloudWatch, then revoke the old key in TypeSafe. If a revoked key ever causes `HTTP_401`, Interpret fails closed to Bedrock fallback (when enabled) or `clarify`.

## Upgrading the Jev model

The model is pinned (`JEV_MODEL`, default `jev-1.14.0`). A response served by another version is rejected (`MODEL_MISMATCH`) and falls back to Bedrock or `clarify`. To upgrade, re-score with `JEV_MODEL=<version>` against the evaluation corpus, then deploy with `-c jev:model=<version>`.

## What leaves AWS

With provider `none` or `bedrock` (the defaults), **no data leaves AWS**.

When Jev is enabled for both the deployment and the tenant (`data_egress_consent: true`):

| Data | Leaves AWS? | Notes |
| --- | --- | --- |
| Driver free-text reply on `critical_field` (`state.reply`) | **Yes** | Sent only when `map_reply` found no button or keyword match. Bounded to 4,000 characters. |
| Question text (`state.asked`) | **Yes** | Packaged `ASKED` text or the incident-pinned `QUESTION#critical_field` `prompt`. |
| Closed option definitions (`instructions`, `criteria`) | **Yes** | Static ADR-042 option descriptions from `jev_classifier.py`. |
| `tenant_id`, `incident_id`, `shipment_id` | **No** | Never included in the Jev request. |
| Driver phone number, contact info, channel IDs | **No** | Never reaches Interpret or Jev. |
| Tenant `FAULTCODE#` catalog and `setpoint_temp_c` | **No** | Fault-code validation runs locally in Interpret after Jev returns. |
| Buttons, known keywords, `partner_request`, `approval_fast` | **No** | Handled deterministically by `map_reply`; no model is called. |
| Bedrock AgentCore calls | **No** | Stay inside AWS (`us-east-1`). |
| Traces and logs | **No** | Only `model_id`, `latency_ms`, token counts, and `outcome` are logged; reply text and API keys are never logged. |

## Evaluation fixtures

All evaluation fixtures are synthetic and privacy-safe (no real driver messages or real tenant data):

| Artifact | Location | Purpose |
| --- | --- | --- |
| Driver reply corpus (42 rows) | `tests/ai-evals/driver_replies.jsonl` | Canonical synthetic free-text replies across `answer`, `call-me`, `decline`, `help`, `concern`, and `unrelated`. |
| Deterministic route table & notes | [docs/driver-reply-routing.md](driver-reply-routing.md) | Expected ASL route and consumption outcome for all 42 rows. |
| Offline routing evaluator | `scripts/eval_driver_replies.py` | Credential-free check of `map_reply` baseline and `interpret_workflow` validation (`python -m scripts.eval_driver_replies`). |
| Live model scorer | `scripts/eval_driver_replies_live.py` | Scores Bedrock, Jev, or cascade against the 42-row corpus with explicit confirmation flags. |
| Routing unit tests | `tests/unit/evals/test_driver_reply_routing.py` | Exercises valid, rejected, malformed, low-confidence, and missing-catalog paths. |
| Provider, Jev, and config unit tests | `tests/unit/cadence/test_providers.py`, `tests/unit/cadence/test_jev_classifier.py`, `tests/unit/agent/test_jev.py`, `tests/unit/tenancy/test_decision_and_questions.py` | Unit coverage for `none`/`bedrock`/`jev` providers, Jev HTTP strictness, `decision_model`, and pinned `QUESTION#` rows. |
| Photo evidence fixtures (vision) | `tests/ai-evals/photos/` (`labels.json`, `render.py`, `README.md`) | Separate synthetic fixture set for the Bedrock vision analyzer. |

Live scoring commands:

```bash
python -m scripts.eval_driver_replies_live --confirm-bedrock-call --json > nova.json
JEV_API_KEY='<key>' python -m scripts.eval_driver_replies_live --backend jev \
    --confirm-jev-call --json > jev.json
JEV_API_KEY='<key>' python -m scripts.eval_driver_replies_live --backend cascade \
    --confirm-jev-call --confirm-bedrock-call --json > cascade.json
```

## Code

- `oerf/platform/cadence/providers.py`: `DecisionProvider` protocol, `NoneProvider`, `BedrockProvider`, `JevProvider`, `ProviderRegistry`, and deployment/tenant proposer selection.
- `oerf/platform/tenancy/decision_model.py`: per-tenant `decision_model` schema (`min_confidence`, `data_egress_consent`, per-question providers and order).
- `oerf/platform/tenancy/questions.py`: incident-pinned `QUESTION#{policy}` keyword, prompt, and fault-code pattern resolution.
- `oerf/platform/agent/jev.py`: strict stdlib HTTPS client for TypeSafe Jev (no retries, pinned version check).
- `oerf/platform/cadence/jev_classifier.py`: closed choice question, option mapping, published prompt override, and catalog fault-code check.
- `oerf/platform/cadence/interpret.py`: deterministic `map_reply`, provider invocation, `validate_proposal`, `is_unsure`, `source` stamping, and SSM key caching.
- `infra/stacks/compute_stack.py`: `decision_model:provider`, `jev:enabled`, `jev:model`, `jev:endpoint`, environment, and scoped SSM IAM.
