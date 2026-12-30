# Deploy and restore the GitHub deploy role

`OerfGitHubDeployRole` is the role GitHub Actions assumes for `cdk deploy`. SEC-1 narrows it. The first deploy of that change has to run while the live role still has `AdministratorAccess`. After it succeeds, GitHub can no longer widen the role.

The workflow is `.github/workflows/deploy.yml`. It runs only for `refs/heads/main`. Repository variables `AWS_ACCOUNT_ID` and `DEPLOY_ROLE_NAME` (`OerfGitHubDeployRole`) supply the account and the role name. Region is `us-east-1`. The workflow does not print the OIDC token.

## What the role allows

The trust policy allows `sts:AssumeRoleWithWebIdentity` only when both of these are exact:

| Condition | Value |
| --- | --- |
| `token.actions.githubusercontent.com:aud` | `sts.amazonaws.com` |
| `token.actions.githubusercontent.com:sub` | `repo:flabdev@25605151/cds-oerf-platform@1408373494:ref:refs/heads/main` or `repo:flabdev/cds-oerf-platform:ref:refs/heads/main` |

The repository uses an immutable subject prefix `repo:flabdev@25605151/cds-oerf-platform@1408373494`. Check it with `gh api repos/flabdev/cds-oerf-platform/actions/oidc/customization/sub`.

There is no wildcard on the subject. A pull request, a feature branch, and a GitHub Environment use a different `sub`, so they cannot assume the role.

The identity policy has one statement: `sts:AssumeRole` on `arn:aws:iam::<account>:role/cdk-hnb659fds-*-<account>-us-east-1`. That is the CDK bootstrap family (`deploy`, `file-publishing`, `image-publishing`, `lookup`). `cdk deploy` assumes those roles and then calls CloudFormation and SSM as the deploy role. The bootstrap template puts `cloudformation:DescribeStacks` and `ssm:GetParameter` on `/cdk-bootstrap/hnb659fds/version` on `DeploymentActionRole` (sids `CliPermissions` and `ReadVersion`), not on `OerfGitHubDeployRole`. See the [bootstrapping guide](https://docs.aws.amazon.com/cdk/v2/guide/bootstrapping.html) and the [bootstrap template](https://github.com/aws/aws-cdk-cli/blob/main/packages/aws-cdk/lib/api/bootstrap/bootstrap-template.yaml).

The `*` also matches `cdk-hnb659fds-cfn-exec-role-<account>-us-east-1`. That role trusts only `cloudformation.amazonaws.com`. GitHub cannot assume it. The exception is recorded in `docs/security/iam-exceptions.md`.

The account must already be bootstrapped (`CDKToolkit` in `us-east-1`). This role cannot create the bootstrap stack.

## Demo deploy inputs

**Deploy CDK Infrastructure** is `workflow_dispatch` on `main`. CDK context defaults in code stay off. CI synth does not pass these inputs.

| Input | Default | Passed as |
| --- | --- | --- |
| `agentcore` | true | `agentcore:enabled` |
| `dashboard` | true | `dashboard:enabled` |
| `channels_live` | false | `channels:live` |
| `seed_demo_devices` | false | `demo:seedDevices=true` only when true. Tick it only for a deploy that must write the demo `DEVICE#` rows (first demo deploy, or after a reset). |
| `waba_id` | empty | `whatsapp:wabaId` when the resolved value is not empty |
| `phone_number_id` | empty | `whatsapp:phoneNumberId` when the resolved value is not empty |
| `alarm_email` | empty | `alarms:email` when the resolved value is not empty |

An empty `waba_id`, `phone_number_id`, or `alarm_email` uses repository variables `WABA_ID`, `WA_PHONE_NUMBER_ID`, and `ALARM_EMAIL`. If that variable is also empty, the context key is omitted. AgentCore's default builds the ARM64 image.

## X-Ray Transaction Search

`agentcore:enabled=true` adds one account-wide `AWS::XRay::TransactionSearchConfig` to `OerfDataStack`, and the CloudWatch Logs resource policy `TransactionSearchXRayAccess`. AgentCore can deliver traces to X-Ray only after CloudWatch Logs is the trace segment destination. That config turns it on. Indexing stays at the service default (`IndexingPercentage` is not set).

The account has a single Transaction Search configuration. Deleting the resource turns Transaction Search off for the whole account. A stack delete does that. A later deploy with `agentcore:enabled` unset or `false` does too, because the resource leaves the template and CloudFormation deletes it. `OerfComputeStack` is deployed after `OerfDataStack`, so the runtime's trace delivery is created only once that config exists.

## DynamoDB encryption

Context `dynamodb:kmsManaged` defaults to `false`. The four tables then omit `encryption` and stay on the AWS owned key. Pass `dynamodb:kmsManaged=true` only to move them to the AWS managed key `aws/dynamodb` (ADR-033). The evidence and report buckets still use SSE-KMS `aws/s3` either way.

A table's encryption mode can change 4 times per 24 hours, then once per 6 hours. Never toggle the flag in a deploy that might roll back. A failed deploy and its rollback each count as a change. Enable it after the demo, in a single deploy, once that window has reset.

## Demo device seed

`seed_demo_devices` writes `DEVICE#{device_id}` / `META` on the routing table from `sim/seed/*/shipments.json`. The row carries `tenant_id`, `shipment_id`, and `asset_id` (`truck`). Ingest only reads that row and still drops an unknown device. The files are the demo tenants `t1`, `t2`, and `sbx`. A second run replaces the same ids.

A normal `OerfComputeStack` deploy does not write those rows. Pass CDK context `demo:seedDevices=true` to add `oerf-device-seed` and the custom resource `DemoDeviceSeed` (`SeedVersion` `1`). The code default is off, so `cdk synth` and CI stay unseeded. On GitHub, **Deploy CDK Infrastructure** defaults `seed_demo_devices` to false. Tick it for the first demo deploy or after a reset. Delete of the resource does not remove the rows.

Unit tests do not prove the deployed table. After a deploy with `demo:seedDevices=true` and `python -m scripts.seed_runtime --profile <profile> --tenant t1 --yes`, run `python -m scripts.verify_seed --profile <profile> --tenant t1`. That command confirms every seed `DEVICE#` row (including `RF-7781` → `t1` / `PH-2841`) and that each `CONTACT#` row has the seeded `opt_in`. A missing row prints the id and exits 1.

## Demo incident trigger

`POST /incidents/trigger` is retired (interfaces v1.14). The action handler does not call `StartExecution`. Ingest (`sim.reefer` / `TemperatureReading` on EventBridge) is the only start of an incident and its execution. Dashboard actions are `POST /incidents/{id}/actions` and do not write incident state.

Simulator readings must be published with `aws events put-events` (a new EventBridge id per event). A direct Lambda invoke of the same JSON is deduped by `INGEST#` for 7 days, and reset does not clear those rows.

## t1 demo driver contact rename (dev migration)

This PR renames the two t1 demo driver contact IDs to `C-T1-DRV-002` and
`C-T1-DRV-003`, and the matching seed placeholders to `PHONE_T1_DRIVER_002` /
`PHONE_T1_DRIVER_003`. Dev may still contain the pre-rename `CONTACT#` /
`PHONE#` rows and SSM demo-number parameter names. Before relying on dev after
deploy/reseed:

- wait for open t1 incidents to close;
- delete the pre-rename t1 driver `CONTACT#` rows and their `PHONE#` index rows
  (the two IDs replaced by `C-T1-DRV-002` / `C-T1-DRV-003`);
- copy the existing SSM demo-number parameter values to the new parameter names,
  then delete the old parameter names;
- update local `.env` files to `PHONE_T1_DRIVER_002` / `PHONE_T1_DRIVER_003`.

Do not run a t1 reseed against a live tenant until the old rows are removed;
otherwise one number can resolve to two contacts and reply fallback will treat
it as ambiguous.

## Demo reset

`python -m scripts.reset` clears one demo tenant so the cold-chain walk can be run again. It is an operator tool. It is not a Lambda and it is not part of CI. `--profile` is required. `--tenant` is `t1`, `t2`, or `sbx`. `--tenant all` is refused, including on a dry run, unless `--yes-all` is also set, and that refusal happens before any AWS call. The default is a dry run. `--yes` deletes. `--reseed` rewrites that tenant's demo devices and, when `PP-2-8-45` is not 45 minutes, publishes the seed cold-chain config for that tenant only.

The command stops that tenant's `RUNNING` executions of `oerf-engage-party` and then `oerf-cold-chain`. An execution is selected by `tenant_id` in its input. It deletes that tenant's incident items, shipment locks (including `ESCALATED`), debounce rows, the routing rows tied to its engagements, and one-way dedupe rows `TENANT#{tid}#OUTBOX#`. Evidence under `tenants/{tid}/` is deleted. `reports/{tid}/` is the audit record and is kept. The tenant-table counter `TENANT#{tid}` / `COUNTER#INCIDENT` is kept, so the next incident id continues. Tenant config, live websocket rows, `INGEST#` dedupe rows, and the platform table are kept.

```text
make reset-test TENANT=t1 PROFILE=<aws-profile> STAGE=main ALLOW_MAIN=1
make reset-demo TENANT=t1 PROFILE=<aws-profile> STAGE=main ALLOW_MAIN=1
```

`reset-test` is the dry run. `reset-demo` applies and reseeds. A second apply reports zero for every kind.

## Run the PH-2841 demo

`python -m scripts.demo` is the operator rehearsal. It is not a Lambda and it is not part of CI. It calls `scripts.reset`, `scripts.seed_runtime`, and `scripts.demo_reply` in process. `--profile` and `--account` are required. Region is `us-east-1`. `--tenant` is `t1`, `t2`, or `sbx`. The shipment and device default to that tenant's seed (`t1` is `PH-2841` and `RF-7781`). A failure prints one error and exits non-zero. The commands do not print phone numbers, task tokens, ARNs, account ids, or raw payloads.

`STAGE` is `main` or `dev`. There is no default. `STAGE=main` also needs `ALLOW_MAIN=1`; without it the command stops before it calls AWS. Dev rehearsals use the `dev-*` targets. The command list and the live-rehearsal checklist are in [run-the-demo.md](run-the-demo.md).

```text
make demo-preflight TENANT=t1 PROFILE=<aws-profile> ACCOUNT=<account-id> STAGE=main ALLOW_MAIN=1
make demo-prep TENANT=t1 PROFILE=<aws-profile> ACCOUNT=<account-id> STAGE=main ALLOW_MAIN=1
make demo-sensor TENANT=t1 PROFILE=<aws-profile> ACCOUNT=<account-id> STAGE=main ALLOW_MAIN=1
make demo-reply TENANT=t1 PROFILE=<aws-profile> ACCOUNT=<account-id> STAGE=main ALLOW_MAIN=1 BUTTON=running
make demo-review-qa TENANT=t1 PROFILE=<aws-profile> ACCOUNT=<account-id> STAGE=main ALLOW_MAIN=1 INCIDENT=<incident-id> DECISION=qa_pass
make demo-status TENANT=t1 PROFILE=<aws-profile> ACCOUNT=<account-id> STAGE=main ALLOW_MAIN=1
make demo-cleanup TENANT=t1 PROFILE=<aws-profile> ACCOUNT=<account-id> STAGE=main ALLOW_MAIN=1
make demo-run TENANT=t1 PROFILE=<aws-profile> ACCOUNT=<account-id> STAGE=main ALLOW_MAIN=1
```

`demo-run` is prep, the sensor, the mocked driver reply, then status. `BUTTON` defaults to `running`. `demo-reply` also accepts `stopped`.

Preflight prints one `PASS` or `FAIL` line per check. The caller must be the account passed as `--account`. Any other account stops the command before it reads another service. The stage's four stacks must be in a `*_COMPLETE` status. On main those are `OerfDataStack`, `OerfComputeStack`, `OerfApiStack`, and `OerfObservabilityStack`. The stage state machines must exist (`oerf-cold-chain` and `oerf-engage-party` on main, `oerf-dev-cold-chain` and `oerf-dev-engage-party` on dev). A runtime-seed dry run must report no changes. `--live` also requires the seeded drivers' parameters under that stage's demo-number prefix, `{prefix}/{tenant}/driver/{contact_id}`. The values are not printed.

Prep applies the tenant reset with reseed, writes the runtime seed, and requires the next reset dry run to report zero. It prints one summary line.

The sensor is the on-camera command. It publishes two `sim.reefer` / `TemperatureReading` events on the stage bus (`oerf-events` on main, `oerf-dev-events` on dev), 8.1 °C then 8.6 °C. Each reading is stamped when it is published. The default `--pause` is four seconds, so the readings are four seconds apart (`--temps`, `--pause`). `--backdate` stamps them thirty seconds apart, ending when the command starts, and `--pause` only spaces the publishes. The detail carries `tenant_id`, `shipment_id`, `device_id`, `ts`, `temperature_c`, `lat` 17.44, `lon` 78.38, and `seq`. It then polls the stage cold-chain state machine for up to 30 seconds for a new `{tenant}-INC-*` execution. `debounce_readings` is 2, so the second reading above 8 °C opens the incident. One reading opens nothing. A reset does not clear `INGEST#` rows, so each sensor run gets a new EventBridge id. Replaying the same reading id is ignored for 7 days. Direct Lambda invoke of the same JSON is deduped the same way.

`demo-reply` is for mocked channels only. It waits until the new `oerf-engage-party` execution is `RUNNING` in `SendViaRouter`, then posts the driver reply. It refuses `--live`. On a live router the driver replies on WhatsApp to template `oerf_driver_checkin`. `demo-run --live` skips the scripted reply. If the router is live and `--live` was not passed, the run stops instead of posting one. Mocked channels resolve the party from the contact registry. The runtime seed writes fictional 555-01xx numbers and does not read SSM.

`demo_reply` only posts a WhatsApp provider message to the inbound queue. It does not send a dashboard action and it does not call `SendTaskSuccess`. The check-in temperature parameter is one decimal place (`8.5`, not `8.4824`). The child sends one session message before it ends: `Thanks, noted: Running. We're checking the shipment now.` It then ends `answered` / `unit_running`. The parent then runs `Assess`. A running unit, or no answer after the engagement is exhausted, keeps continue. `Stopped` (`unit_stopped`) marks continue infeasible, so PH-2841 recommends FAC-A. The parent takes the default of `NeedApproval?` into `SecureFacility` (still the stub), then real `Act`. Continue sends template `oerf_status_update`. The parameters, in order, are the shipment id, `continue to your destination`, and `we're monitoring the temperature`. A facility decision sends `oerf_driver_reroute`: shipment id, facility name, minutes, and `https://maps.google.com/?q={lat},{lon}` (or `n/a` when a coordinate is missing). A failed or skipped notice does not stop the run. The next state is `VerifyLoop`, which does not close this excursion by itself. While the incident is still `DIAGNOSING` and Assess has not run, the desk options area says `Waiting for the driver's answer`.

Status prints the parent execution name and state, the child state, the last eight states on the parent path, and the latest incident state.

Cleanup resets the tenant and requires the dry run to report zero. `make reset-test` and `make reset-demo` remain the lower-level reset. Function log groups have CDK-generated names, so they are not `/aws/lambda/<function-name>`. Find one with `aws logs describe-log-groups --profile <aws-profile> --region us-east-1` and grep the construct id, for example `IngestFunctionLogGroup`.

## Before deploying domain resolution

Do this on the stage you are about to deploy, before `cdk deploy` of the change that makes ingest resolve a domain from `TENANT#{tid}` / `META`. `make dev-reset` is `scripts.reset --stage dev --yes --reseed`. That rewrites demo device rows and cold-chain config. It does not write `META.domains`. `scripts/reset.py` only reads the seed `domains` list so it can stamp device rows. `scripts.seed_runtime` writes the whole META item, including `domains`, and only when that seed is applied.

The backfill adds `domains` for t1, t2, and sbx where the META row exists and the attribute is missing, empty, or not a JSON array or a string list. A dry run lists the empty and unparseable rows. A row that already has a usable list is left as it is. A missing META row is not created. Dry run is the default. The value written is a JSON string, the same shape `scripts.seed_runtime` stores, from the seed file's `domains` list (`["cold_chain_excursion"]` for each of those three).

```bash
python -m scripts.migrate_tenant_domains --stage dev --profile <profile>
python -m scripts.migrate_tenant_domains --stage dev --profile <profile> --apply
```

Main is the same command with `--stage main` and `ALLOW_MAIN=1`.

Before the next dev fire walk, complete these in order:

1. Run `python -m scripts.audit_reason_codes --profile <profile> --stage dev` now;
   repeat with `--stage main` before the main deploy.
2. Run `python -m scripts.whatsapp.templates status --stage dev --profile <profile>`
   and confirm the five review-added templates are `APPROVED` on the WABA:
   `oerf_security_help`, `oerf_security_escalation`, `oerf_all_clear_security`,
   `oerf_resident_alert_no_numbers`, and `oerf_resident_reminder_no_numbers`.
   If a no-number resident template is not approved, do not run the uncovered-country
   live path; it must not fall back to a numbered template.
3. Run the dev fire walk: verify security HELP delivery after a closed session,
   all-clear delivery, no-number wording on a non-IN building, and the no-reply
   notification. Record the outcomes and the WABA status in the run log.
4. Keep judge-login retirement, live route/user-path verification, and the
   repository-admin history purge in the private release tracker (not in this
   public repo) before any public release.

```bash
python -m scripts.audit_reason_codes --profile <profile> --stage dev
python -m scripts.whatsapp.templates status --stage dev --profile <profile>
```

## Before the next fire walk (review #141–#143 gates)

1. Run `python -m scripts.audit_reason_codes --profile <profile> --stage dev`
   now; do not proceed if it reports any `HC-0xx`. Repeat on main before the
   main deploy.
2. Run the WABA status check and verify all five templates added for fire/
   no-number sends are `APPROVED`: `oerf_security_help`,
   `oerf_security_escalation`, `oerf_all_clear_security`,
   `oerf_resident_alert_no_numbers`, and `oerf_resident_reminder_no_numbers`.
3. List RUNNING executions on dev for `oerf-dev-cold-chain` and
   `oerf-dev-building-fire-alert` that started before the `published_versions`
   default fix. Let them finish or stop them before deploying.
4. Walk the fire scenario on dev: HELP reaches security after the session
   closes; all-clear reaches security; an uncovered-country building gets only
   the no-number wording; and no-reply alerts security.

```bash
python -m scripts.audit_reason_codes --profile <profile> --stage dev
python -m scripts.whatsapp.templates status --stage dev --profile <profile>
aws stepfunctions list-executions --state-machine-arn <dev-machine-arn> --status-filter RUNNING --profile <profile> --region us-east-1
```

`FireNoResponse`/notification behavior and template approval are operational
checks, not established by unit tests. Record command outputs and the live walk
result before closing the work items.

## Before deploying the reason-code pattern (B7/V1)

`GenericTriggerConfig.reason_code` must match `^[A-Z][A-Z0-9_]+$`; a hyphenated
audit id such as `HC-014` is rejected. **Run the audit on dev now** (the new
pattern is already deployed there), and run it on main before the next main
deploy. The stage-aware `scripts.audit_reason_codes` command loads `CONFIG#`
documents and incident `config_snapshot` values and inspects them recursively;
it does not use DynamoDB `contains()` (which misses map attributes) or depend
on JSON whitespace. It reports tenant/incident ids and JSON paths, not whole
config documents.

```bash
python -m scripts.audit_reason_codes --profile <profile> --stage dev
python -m scripts.audit_reason_codes --profile <profile> --stage main  # ALLOW_MAIN=1
```

The script reports candidate rows for migration. Republish a bad active config
with a pack-style reason code. For an open incident snapshot, wait for that
incident to finish or follow an approved snapshot migration procedure; do not
deploy while the audit reports any `HC-0xx` reason code.

## Dev stage

Main and dev share the account and `us-east-1`. Dev stacks are `OerfDataStack-dev`, `OerfComputeStack-dev`, `OerfApiStack-dev`, `OerfObservabilityStack-dev`, and `OerfCiStack-dev`. Physical names insert `dev` (`oerf-dev-cold-chain`, `/oerf/dev/...` SSM paths, Cognito and APIs on the same account). Every `cdk` command needs `-c stage=dev` and `-c account=<account-id>`.

Laptop bootstrap, the CI role stack, the first full deploy flags, and IAM simulations live in [infra/bootstrap/README.md](../infra/bootstrap/README.md). That file is the operator procedure for the A6 bootstrap work. This section is the desk-facing summary.

### GitHub

`.github/workflows/deploy.yml` deploys **dev only**. A push to `develop` (except Markdown-only changes) runs CI, then `cdk deploy` with AgentCore and the dashboard on, `desk:publish=true`, `demo:seedDevices` off, and `channels:live` from the GitHub **dev** environment variable `CHANNELS_LIVE` (false when unset). Manual runs: **Actions → Deploy OERF → Run workflow**, **Use workflow from: develop**. The OIDC subject is `environment:dev`. The role is `OerfGitHubDeployRole-dev`; it may change only `*-dev` stacks.

Do not run this workflow from `main`. Main still uses the older GitHub deploy role and stack names without `-dev` (see **First deploy from main** below).

### Laptop

Use your operator AWS profile (`<aws-profile>`), Python 3.14 with `aws_cdk` importable, and the oerfdev bootstrap (`CDKToolkit-dev`, qualifier `oerfdev`). First deploy also needs `web/dist` (`cd web && npm ci && npm run build`) when `desk:publish=true`. Pass `whatsapp:phoneNumberId` (End User Messaging phone-number id, never an E.164) and `whatsapp:sharedInboundTopicArn` (main inbound topic). Seed devices only on the first deploy (`demo:seedDevices=true`); later deploys omit that flag.

After deploy, `OerfApiStack-dev` output `DashboardUrl` is the desk. Open `<DashboardUrl>/config.json` and confirm `apiUrl` and `userPoolClientId` are set. Do not paste that file into a ticket. Dev does not use a hand-built `VITE_*` upload.

Post-deploy checks, now that the first dev deploy has run: stack status `*_COMPLETE`, `oerf-dev-cold-chain` and `oerf-dev-engage-party` exist, and `python -m scripts.seed_runtime` dry-run against the dev tables. `make demo-sensor` takes `SHIPMENT` and `DEVICE` (defaults `PH-2841` and `RF-7781`).

Operator commands take one stage. `make dev-preflight`, `dev-seed`, `dev-users`, `dev-sensor`, `dev-reply`, `dev-reset`, `dev-check`, `dev-diff`, and `dev-deploy` set `STAGE=dev` and resolve the dev names. `make demo-*` and `make reset-*` require `STAGE`. `STAGE=main` also needs `ALLOW_MAIN=1`. The targets and the live-rehearsal checklist (driver parameters, `live_contacts`, the dev desk user, `CHANNELS_LIVE`, Bedrock model access) are in [run-the-demo.md](run-the-demo.md).

## First deploy from main

Do this once, from `main`, before any later deploy uses the narrowed role.

1. Merge the SEC-1 commit to `main`.
2. Confirm the live role still has `AdministratorAccess`. If it does not, use the restore steps below before trying again.
3. In GitHub, run **Deploy CDK Infrastructure** on `main`. The defaults turn AgentCore and the dashboard on and leave live channels and demo device seeding off; tick `seed_demo_devices` for the first demo deploy or after a reset. `waba_id`, `phone_number_id`, and `alarm_email` are empty unless this release sets them; an empty input uses repository variables `WABA_ID`, `WA_PHONE_NUMBER_ID`, and `ALARM_EMAIL`. A variable that is also empty omits that context key. CDK context defaults in code stay off, so a local synth does not turn these on.
4. Read the `cdk diff` step. The data stack change replaces `AdministratorAccess` with the bootstrap `AssumeRole` statement and tightens the trust.
5. Wait until the deploy finishes. A second run waits on the concurrency group `cdk-deploy-us-east-1`.

## If deploy breaks

GitHub Actions cannot put `AdministratorAccess` back. Restore from a laptop with an IAM principal that can update `OerfDataStack`. Do not use `OerfGitHubDeployRole` for the restore.

1. If the stack is stuck in `UPDATE_ROLLBACK_FAILED`, continue the rollback in CloudFormation for `OerfDataStack` first. The admin principal does that. The GitHub role cannot.
2. Check out the parent of the commit that removed `AdministratorAccess` from `OerfGitHubDeployRole`.
3. Export admin credentials in the shell. Do not commit them and do not echo them.
4. From the repository root, with the account id from `AWS_ACCOUNT_ID`:

```text
CDK_DEFAULT_ACCOUNT=<account-id> CDK_DEFAULT_REGION=us-east-1 cdk deploy --all
```

5. Confirm `OerfGitHubDeployRole` has `AdministratorAccess` again and the old trust policy. Fix the failure, then repeat the first deploy from `main`.

`cdk diff` in the workflow uses `--fail-on never`, so a non-empty change set does not by itself fail the job. An access error after the role has been narrowed does. That is the case for this restore.
