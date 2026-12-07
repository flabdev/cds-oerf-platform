# Deploy into your own AWS account with mocked channels

This is the smallest path to a running OERF deployment that sends nothing to a
real provider. You deploy the four application stacks with `channels:live`
off, which sets `USE_MOCK_WHATSAPP`, `USE_MOCK_SMS`, and `USE_MOCK_EMAIL` to
`true` on the channel router. A mocked send is recorded as `simulated` and is
never a delivery ([provider-onboarding.md](../provider-onboarding.md)).

This guide summarises the operator procedure. The authoritative, longer
versions are [runbook-deploy.md](../runbook-deploy.md) and
[infra/bootstrap/README.md](../../infra/bootstrap/README.md). Where they and
this guide disagree, those files win.

## What you deploy

One CDK app in `infra/app.py` builds up to five stacks for one stage:

| Stack | Holds |
| --- | --- |
| `OerfDataStack` | The four DynamoDB tables, the evidence and report buckets, the event bus, Cognito, the per-pack state machines, and the GitHub deploy role. |
| `OerfComputeStack` | The channel router, inbound, ingest, the per-pack step Lambdas, and (when enabled) the AgentCore runtime. |
| `OerfApiStack` | The REST dashboard API, the WebSocket API, and the desk, created only when `dashboard:enabled` is `true`. |
| `OerfObservabilityStack` | Alarms for the dead-letter queues, state machines, and Lambda errors, with an alarm topic. |
| `OerfCiStack` | The GitHub deploy role for a stage. Dev only, and only from a laptop. |

`stage` decides every name. `main` keeps today's names (`OerfDataStack`,
`oerf-cold-chain`, `/oerf/...`). `dev` inserts `dev` (`OerfDataStack-dev`,
`oerf-dev-cold-chain`, `/oerf/dev/...`). See
[ADR-037](../adr/ADR-037-stage-aware-deployments.md) and
`infra/naming.py`.

## 1. Prerequisites

- Python 3.14 with the project venv. `aws_cdk` must import.
- Node and Docker. Docker is needed only when `agentcore:enabled=true`, which
  builds the ARM64 AgentCore image.
- An AWS profile with permission to create the toolkit stack and the
  application stacks.
- A region. The repo deploys to `us-east-1` throughout; the examples here keep
  that default.

```bash
export AWS_PROFILE=<your-profile>
export AWS_DEFAULT_REGION=us-east-1
source .venv/bin/activate
python3 -c "import aws_cdk; print('ok')"
aws sts get-caller-identity --profile "$AWS_PROFILE" --region us-east-1
```

If `aws sts get-caller-identity` fails with `InvalidClientTokenId`, unset stale
session variables (`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`,
`AWS_SESSION_TOKEN`) and retry.

## 2. Bootstrap CDK

The account and region must be bootstrapped once. Main uses the CDK default
qualifier `hnb659fds` and the toolkit stack `CDKToolkit`:

```bash
cdk bootstrap aws://<account-id>/us-east-1 \
  --profile "$AWS_PROFILE"
```

Dev uses a **second** bootstrap so its deploy role cannot change main's
stacks. The qualifier is `oerfdev`, the toolkit stack is `CDKToolkit-dev`, and
the template is the repo's copy `infra/bootstrap/dev-bootstrap.yaml`:

```bash
cdk bootstrap aws://<account-id>/us-east-1 \
  --profile "$AWS_PROFILE" \
  --toolkit-stack-name CDKToolkit-dev \
  --qualifier oerfdev \
  --template infra/bootstrap/dev-bootstrap.yaml \
  --cloudformation-execution-policies arn:aws:iam::aws:policy/AdministratorAccess \
  -c stage=dev \
  -c account=<account-id>
```

The dev template limits the deploy role to `*-dev` stacks and carries a
permissions-boundary hand-off. The full sequence — including the `OerfCiStack-dev`
GitHub role, the boundary policies, and IAM simulations — is in
[infra/bootstrap/README.md](../../infra/bootstrap/README.md). Do not apply the
dev template to main's `CDKToolkit`.

## 3. The CDK contexts that matter

Context is passed with `-c key=value`. CDK context values are read as strings,
so pass `true` and `false` as the literal words.

| Context | Default | What it does |
| --- | --- | --- |
| `stage` | none | **Required.** `main` or `dev`. Synthesis fails with any other value. `infra/naming.py`. |
| `account` | `CDK_DEFAULT_ACCOUNT`, else `000000000000` | The 12-digit account. A synth on the placeholder account succeeds, but a deploy is rejected by a CloudFormation rule. Context wins over the environment. |
| `region` | `CDK_DEFAULT_REGION`, else `us-east-1` | The deploy region. |
| `channels:live` | `false` | Off keeps the router mocked: it sets `USE_MOCK_WHATSAPP`, `USE_MOCK_SMS`, and `USE_MOCK_EMAIL` to `true`. On (`true`) makes live sends possible and **requires** `whatsapp:phoneNumberId`. |
| `dashboard:enabled` | `false` | `true` adds `OerfApiStack` (the REST API, WebSocket, and desk). The default synth leaves it out. |
| `desk:publish` | `false` | `true` uploads the built desk (`web/dist`) and writes `/config.json` from the stage outputs. Needs `web/dist` from `cd web && npm ci && npm run build`. |
| `agentcore:enabled` | `false` | `true` builds the ARM64 AgentCore runtime image (needs Docker) and adds the account-wide X-Ray Transaction Search config. |
| `jev:enabled` | `false` | `true` lets Interpret ask Jev first for a free-text driver reply. The API key is an SSM SecureString an operator writes; it is never in the template. See [jev.md](../jev.md). |
| `whatsapp:phoneNumberId` | empty | The End User Messaging **phone-number id** (for example `phone-number-id-…`), never an E.164. Required when `channels:live=true`, so WhatsApp IAM is scoped to that ARN. |
| `whatsapp:wabaId` | empty | The `waba-…` id. Main needs it to add the topic statement and the WABA event destination. **Dev must not pass it** — the WABA has one event destination and main owns it. |
| `whatsapp:sharedInboundTopicArn` | empty | Dev only. An SNS topic ARN in the same account and region. Dev subscribes its queue to main's inbound topic instead of owning the event destination. Passing it for `stage=main` is refused. |
| `whatsapp:stageUrlTemplates` | `false` | Dev only. `true` sends the two dev URL-button copies `oerf_dev_ops_escalation_options` and `oerf_dev_qa_report_ready`. Leave it off until both are `APPROVED`. |
| `auth:managedLogin` | `false` | `true` sets the dashboard domain's managed login to version 2 and creates one `ManagedLoginBranding`. |
| `demo:seedDevices` | `false` | `true` adds the device-seed function and the `DemoDeviceSeed` custom resource that writes the demo `DEVICE#` rows. Tick it only for a first demo deploy or after a reset. |
| `alarms:email` | empty | Adds an email subscription to the alarm topic. |
| `dynamodb:kmsManaged` | `false` | `true` moves the four tables to the AWS managed key `aws/dynamodb`. Do not toggle it in a deploy that might roll back. |
| `bedrock:modelId` | `amazon.nova-lite-v1:0` | The model the vision and runtime roles may invoke. |
| `ingest:reservedConcurrency` | `5` | Reserved concurrency on the ingest function. |
| `api:throttleRate` / `api:throttleBurst` | `20` / `40` | REST API throttling. |
| `ci:deployRoleStack` | `false` | Dev only. `true` synthesizes `OerfCiStack-dev` from a laptop. Needs `github:oidcProviderArn` and `dev:guardrailArn`. |
| `github:oidcProviderArn` | none | The existing GitHub OIDC provider ARN. Required with `ci:deployRoleStack=true`. |
| `dev:guardrailArn` | none | `arn:aws:bedrock:<region>:<account>:guardrail/<id>`. Required with `ci:deployRoleStack=true`. |

The code defaults stay off, so a local `cdk synth` does not turn on AgentCore,
the dashboard, or live channels.

## 4. Build the desk (only when `dashboard:enabled`)

One production build is used for every stage. CDK writes `/config.json` from
this stage's outputs when `desk:publish=true`. Do not bake `VITE_*` into the
build, and do not `aws s3 sync` the desk by hand.

```bash
cd web
npm ci
npm run build
cd ..
```

## 5. Deploy the four application stacks

Mocked channels, dashboard on, AgentCore off. This is the minimal useful
deploy.

```bash
cdk deploy \
  --profile "$AWS_PROFILE" \
  OerfDataStack OerfComputeStack OerfApiStack OerfObservabilityStack \
  -c stage=main \
  -c account=<account-id> \
  -c region=us-east-1 \
  -c dashboard:enabled=true \
  -c desk:publish=true \
  -c channels:live=false \
  -c demo:seedDevices=true
```

Notes:

- `demo:seedDevices=true` is for the **first** demo deploy only, or after a
  reset. Later deploys omit it. A normal compute-stack deploy does not write
  those rows.
- `auth:managedLogin=true` is a dev flag (the dev deploy passes it); main does
  not pass it. Add it for a dev deploy.
- Add `-c agentcore:enabled=true` (with Docker running) and, optionally,
  `-c jev:enabled=true` when you want the model paths.
- For dev, use the `-dev` stack names, add `-c stage=dev`, and add
  `-c whatsapp:phoneNumberId=<id>` and
  `-c whatsapp:sharedInboundTopicArn=<main inbound topic ARN>`. Do **not** pass
  `whatsapp:wabaId` on dev.

Before deploying, `cdk diff` with the same context shows what will change.

## 6. Confirm the deploy

```bash
aws cloudformation describe-stacks \
  --profile "$AWS_PROFILE" \
  --region us-east-1 \
  --stack-name OerfApiStack \
  --query "Stacks[0].Outputs[?OutputKey=='DashboardUrl'].OutputValue | [0]" \
  --output text
```

Open `<DashboardUrl>/config.json` and confirm `apiUrl` and `userPoolClientId`
are non-empty. Do not paste that file into a ticket or a log.

## 7. Run the mocked demo

The operator commands are in [run-the-demo.md](../run-the-demo.md). They run on
a laptop, require `PROFILE`, `TENANT`, `ACCOUNT`, and `STAGE`, and refuse
`STAGE=main` unless `ALLOW_MAIN=1`.

```bash
make demo-preflight TENANT=t1 PROFILE="$AWS_PROFILE" ACCOUNT=<account-id> STAGE=main ALLOW_MAIN=1
make demo-run       TENANT=t1 PROFILE="$AWS_PROFILE" ACCOUNT=<account-id> STAGE=main ALLOW_MAIN=1
```

`demo-run` is prep, a sensor reading, a mocked driver reply, and status. On
mocked channels the reply resolves from the contact registry; the runtime seed
writes fictional `555-01xx` numbers and does not read SSM. `demo-reply` refuses
`--live`; `demo-run --live` skips the scripted reply.

Dev has its own targets (`make dev-preflight`, `dev-seed`, `dev-sensor`,
`dev-reply`, `dev-reset`, `dev-check`, `dev-diff`, `dev-deploy`). `dev-diff`
and `dev-deploy` are the laptop form of the develop workflow; normal dev
deploys happen by merging to `develop`.

## 8. Turn mock mode off (when you are ready)

Mocking is the default. A live send needs the external approvals in
[provider-onboarding.md](../provider-onboarding.md) — template approval, the
inbound webhook, and (for dev) the two URL-button copies. When those are done,
set `channels:live=true` and pass `whatsapp:phoneNumberId`. `channels:live`
refuses synth without the phone id, so WhatsApp IAM is never `*`.

The rollback for any demo is the reverse: set `channels:live=false` (or set
`USE_MOCK_WHATSAPP`/`USE_MOCK_SMS`/`USE_MOCK_EMAIL` to `true` directly). Those
modes do not delete secrets.
