# Run the demo

Operator commands for one cold-chain rehearsal. They run on a laptop, in `us-east-1`. They are not Lambdas and they are not part of CI.

`PROFILE` is the AWS shared-config profile. `ACCOUNT` is the 12-digit account id that profile must be using. `TENANT` is `t1`, `t2`, or `sbx`. `STAGE` is `main` or `dev`. There is no default. `main` also needs `ALLOW_MAIN=1`; without it the command stops before it calls AWS. The commands refuse a caller in any other account before they read or write anything else. They do not print phone numbers, task tokens, ARNs, account ids, or raw payloads.

```text
make demo-preflight TENANT=t1 PROFILE=<aws-profile> ACCOUNT=<account-id> STAGE=main ALLOW_MAIN=1
make demo-prep      TENANT=t1 PROFILE=<aws-profile> ACCOUNT=<account-id> STAGE=main ALLOW_MAIN=1
make demo-sensor    TENANT=t1 PROFILE=<aws-profile> ACCOUNT=<account-id> STAGE=main ALLOW_MAIN=1
make demo-cleanup   TENANT=t1 PROFILE=<aws-profile> ACCOUNT=<account-id> STAGE=main ALLOW_MAIN=1
```

`PROFILE`, `TENANT`, `ACCOUNT`, and `STAGE` are required. A missing one stops Make before Python starts. `STAGE=main` without `ALLOW_MAIN=1` stops the same way.

## Dev stage

Dev targets set `STAGE=dev`. They publish and read the dev names (`oerf-dev-events`, `OerfDataStack-dev`, `/oerf/dev/...`). They do not take `ALLOW_MAIN`.

```text
make dev-preflight PROFILE=<aws-profile>
make dev-seed      PROFILE=<aws-profile> TENANT=t1
make dev-users     PROFILE=<aws-profile> TENANT=t1 ROLE=ops_user EMAIL=ops@example.com
make dev-sensor    PROFILE=<aws-profile> ACCOUNT=<account-id> TENANT=t1 SHIPMENT=PH-2841 DEVICE=RF-7781 SCENARIO=excursion
make dev-reply     PROFILE=<aws-profile> ACCOUNT=<account-id> TENANT=t1
make dev-reset     PROFILE=<aws-profile> TENANT=t1
make dev-check     PROFILE=<aws-profile> TENANT=t1
make dev-diff      PROFILE=<aws-profile> ACCOUNT=<account-id>
make dev-deploy    PROFILE=<aws-profile> ACCOUNT=<account-id>
```

`dev-seed` runs `seed_runtime --yes` and then `verify_seed`. `TENANT` is `t1`, `t2`, or `sbx`. `dev-users` reads the password from the terminal; it is not an argument and it is not a file. `dev-sensor` publishes the scenario on `oerf-dev-events`. `dev-reset` applies a reseeded reset. `dev-check` is `verify_seed`. `dev-diff` and `dev-deploy` build `web/` and run CDK on the four `*-dev` stacks with the same context the dev workflow uses. Normal dev deploys happen by merging to `develop`. The laptop targets are for a rehearsal from this machine.

`dev-deploy` resolves `WA_PHONE_NUMBER_ID`, `ALARM_EMAIL`, `SHARED_INBOUND_TOPIC_ARN`, `CHANNELS_LIVE`, and `STAGE_URL_TEMPLATES` the way the dev workflow does: an environment variable wins, then `gh variable get <NAME> --env dev`, then the repository variable. The phone id then falls back to `/oerf/dev/whatsapp/phone-number-id`. Phone, topic, and email context keys are omitted only when that value is empty. `STAGE_URL_TEMPLATES` is always passed and defaults to false. The phone id is required only when channels are live. If the deployed dev router already has a phone id, the dev alarm topic already has an email subscription, or the dev compute stack already subscribes to main's inbound topic, an empty resolution stops before CDK. `DEV_DEPLOY_ALLOW_OMIT=1` allows that omission. The command prints the source of each value and whether it is set or omitted. It does not print the values.

### Live rehearsal

Before a live dev run:

- Put one SSM parameter per driver contact that should be live: `/oerf/dev/demo-numbers/{tenant}/driver/{contact_id}`. Other roles use `/oerf/dev/demo-numbers/{tenant}/{role}`. A role that needs its own per-contact number (for example two fire residents) also accepts `/oerf/dev/demo-numbers/{tenant}/{role}/{contact_id}`; the shared role number is tried first, so an existing role-only deployment is never re-routed. `make dev-preflight` prints the names and whether each one exists. It does not print the values.
- Set `live_contacts` true on those contacts in the seed. Contacts left false are skipped.
- Create the dev desk user with `make dev-users` (an `example.com` address, password typed at the prompt).
- Set `CHANNELS_LIVE=true` on the GitHub dev environment before the next develop deploy, or pass `CHANNELS_LIVE=true` to `make dev-deploy`.
- Confirm the account can call the Bedrock model the dev runtime uses. A missing model access fails the first live interpret, not the deploy.

For tenant `t1` the shipment and device default to `PH-2841` and `RF-7781`. Pass nothing else unless the rehearsal is for another seed row.

### Dev URL-button templates

One WABA serves both stages. `oerf_ops_escalation_options` and `oerf_qa_report_ready` were approved with main's desk in the URL button, so a dev send of those names opens main's desk. Dev uses two copies, `oerf_dev_ops_escalation_options` and `oerf_dev_qa_report_ready`, whose button base is the dev desk.

Submit them only after `OerfApiStack-dev` has a `DashboardUrl` output. The command reads that output. It creates the two copies and does not change any other template. Then list status. Listing is read-only.

```text
python -m scripts.whatsapp.templates submit --stage dev --profile <aws-profile>
python -m scripts.whatsapp.templates status --stage dev --profile <aws-profile>
make dev-provider-check PROFILE=<aws-profile>
```

Add `--yes` to `submit` to create the copies. Without it the command prints the names and stops. Leave the GitHub dev environment variable `STAGE_URL_TEMPLATES` false, or unset, until both copies are `APPROVED`. Then set `STAGE_URL_TEMPLATES=true` and deploy dev. That sets `WHATSAPP_STAGE_URL_TEMPLATES=true` on the dev router. Until then the router keeps sending today's names. `make dev-provider-check` prints a warning if the flag is already true while either copy is not `APPROVED`.

Deploy is a separate step. See [runbook-deploy.md](runbook-deploy.md).

## demo-preflight

Checks the account and stops on the first wrong caller. A matching account then prints one `PASS` or `FAIL` line for each of these:

- The stage's four stacks are in a `*_COMPLETE` status. On main those are `OerfDataStack`, `OerfComputeStack`, `OerfApiStack`, and `OerfObservabilityStack`. On dev each name ends in `-dev`.
- State machines `oerf-cold-chain` and `oerf-engage-party` exist on main. Dev uses `oerf-dev-cold-chain` and `oerf-dev-engage-party`.
- A runtime-seed dry run would change nothing.

Exit `0` only when every line is `PASS`.

## demo-prep

Resets that tenant, reseeds it, and writes the runtime rows. The following reset dry run must report zero. The command prints one summary line.

The reset stops that tenant's `RUNNING` executions of `oerf-engage-party` and then `oerf-cold-chain`. It deletes that tenant's incidents, shipment locks, debounce rows, engagement routing rows, and one-way dedupe rows. Evidence under `tenants/{tenant}/` is deleted. Reports under `reports/{tenant}/` stay. The incident-id counter stays, so the next id continues. Tenant config and `INGEST#` dedupe rows stay.

## demo-sensor

Publishes two `TemperatureReading` events on the stage bus (`oerf-events` on main, `oerf-dev-events` on dev), source `sim.reefer`: 8.1 °C, then 8.6 °C. Each reading is stamped when it is published. The default pause is four seconds, so the two readings are four seconds apart. `--backdate` stamps them thirty seconds apart, ending when the command starts, and the pause only spaces the publishes. Two readings above 8 °C open the incident. One reading opens nothing.

The command then waits up to 30 seconds for a new `{tenant}-INC-*` execution on `oerf-cold-chain`. Each run uses a new EventBridge id. Replaying the same id is ignored for 7 days, and prep does not clear those `INGEST#` rows.

## demo-review-qa

Queues the human QA verdict for an incident that is waiting at `QAReviewWait`.

```text
make demo-review-qa TENANT=t1 PROFILE=<aws-profile> ACCOUNT=<account-id> STAGE=dev \
  INCIDENT=INC-000123 DECISION=qa_pass
make demo-review-qa ... DECISION=qa_fail DISPOSITION=quarantine
```

`INCIDENT` and `DECISION` are required; `DECISION` is `qa_pass` or `qa_fail`. `DISPOSITION` defaults to `release` for `qa_pass` and `quarantine` for `qa_fail`; pass `reject` to override. The disposition must be one of the pinned closure dispositions on the tenant config, otherwise the `QA` step fails and the execution goes to `RecordFailure`.

The command first reads the incident's `SK=QA_REVIEW` row with `ProjectionExpression=pk`, so it learns whether a review is actually pending without fetching the callback token. No pending row stops the command with `no QA review is pending for <incident>`; the inbound handler would otherwise ignore the action silently.

It then posts to the dashboard route `POST /incidents/{id}/actions` (`RestApiUrl` on that stage's API stack). The REST methods use the Cognito user pool authorizer and set no authorization scopes, so API Gateway expects the ID token. The desk sends that token as `Authorization: Bearer` plus the value stored under session storage key `oerf.idToken`. Set the same value in `OERF_ID_TOKEN`:

```text
export OERF_ID_TOKEN=<tenant_admin or platform_admin Cognito ID token>
```

`OERF_ACCESS_TOKEN` still works. The command prints `OERF_ACCESS_TOKEN is deprecated; set OERF_ID_TOKEN` and does not print the token. If `OERF_ID_TOKEN` is unset and stdin is a terminal, the command prompts once with `getpass` and does not echo the value. An HTTP refusal prints the status code only. The response body is not printed.

To copy the token for the dev admin user, sign in to the dev desk as the tenant_admin user and read session storage key `oerf.idToken` (`ID_TOKEN_KEY` in `web/src/session.js`). The user pool client allows `USER_SRP_AUTH` and the authorization-code grant. `USER_PASSWORD_AUTH` is not enabled, so `aws cognito-idp initiate-auth` does not apply to this client.

The body is `action`, `action_id`, `approved`, and `disposition` only. Role and tenant come from the token, not from this tool, so the desk's own role gate decides whether the verdict is accepted. A token for `ops_user` is refused by the API with `403`. The command never reads, accepts, or prints a task token, and it never calls `SendTaskSuccess`; the inbound handler resolves the private token from the `QA_REVIEW` row and resumes the wait.

**Observable:** `queued QA review tenant=t1 incident=<id> decision=<qa_pass|qa_fail> disposition=<d>`. The dashboard answers `202`, the inbound handler writes the verdict to the waiting task, and the execution moves `QAReviewWait -> QA`. On `qa_pass` with `release` it continues to `Close`; on `qa_fail` the `QA` step records the rejection.

## demo-cleanup

Resets the tenant again and requires the dry run to report zero. Run this when the rehearsal is over. `make reset-test` and `make reset-demo` are the lower-level reset; they do not take `ACCOUNT`.
