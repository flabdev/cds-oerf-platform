# Architecture

![OERF on AWS](images/architecture.png)

The drawing and the diagram below follow the deployed `oerf-cold-chain` machine. After Diagnose the machine runs EngageDriverDiagnosis, then Assess, then SecureFacility and EngageFacilityAccept, then Act, Verify, QA review, and Close.

A reefer reading becomes an incident, a WhatsApp conversation, and a live desk. The sensor path is EventBridge, then ingest, then Step Functions. The channel router sends WhatsApp through AWS End User Messaging Social. SMS is `sns:Publish` and is mocked. Email is code ready and not live. Voice is a cadence rung and not live. The driver, the facility, or the ops manager replies, inbound resumes the waiting step, and the workflow sends an acknowledgement and, after the rules choose, a decision notice. The incident stream updates the desk. For a `critical_field` free-text reply, engage-interpret selects proposers through a pluggable provider interface (`none`, `bedrock`, `jev`; default `none`, or `bedrock` when `agentcore:enabled` is true) narrowed by the tenant's published `decision_model` and `data_egress_consent`. When Jev is enabled for the deployment and tenant, it is asked in `proposer_order` alongside Bedrock AgentCore (Amazon Nova Lite with a guardrail). Evidence photos reach the analyzer from an S3 Object Created event. Rules decide. The model advises.

The same diagram as a drawing file: [SVG](images/architecture.svg).

## Flow

```mermaid
flowchart LR
  %% ---------- Field ----------
  subgraph FIELD["Field"]
    SENSOR["Reefer sensor<br/>(simulator: sim.reefer)"]
    DRIVER["Driver · facility · ops manager<br/>WhatsApp"]
  end

  %% ---------- AWS End User Messaging ----------
  subgraph EUM["Outbound channels"]
    EUMS["End User Messaging Social<br/>WhatsApp Business Account<br/>20 approved templates"]
    EUMSMS["Amazon SNS<br/>sns:Publish · mocked"]
    SES["Amazon SES email<br/>code ready, not live"]
    VOICE["Voice rung<br/>not live · no provider"]
  end

  %% ---------- Ingest & orchestration ----------
  subgraph CORE["OerfComputeStack + OerfDataStack"]
    EB["Amazon EventBridge<br/>bus: oerf-events"]
    INGEST["Lambda: ingest<br/>device registry · debounce · lock"]
    subgraph SFN["AWS Step Functions"]
      CC["oerf-cold-chain<br/>OPEN → GatherContext → Diagnose<br/>→ EngageDriverDiagnosis → Assess<br/>→ SecureFacility → EngageFacilityAccept<br/>→ Act → Verify → QA review → Close"]
      EP["oerf-engage-party<br/>cadence ladder · voice not live<br/>waitForTaskToken · Interpret"]
    end
    STEPS["Lambda step functions<br/>open · context · diagnose · assess · approval<br/>secure-facility · act · verify · record-containment<br/>begin-disposition · handle-reopen · generate-report<br/>qa · close · no-response · record-failure · escalate · cancel"]
    CAD["Lambda: engage-cadence<br/>Lambda: engage-interpret"]
    ROUTER["Lambda: channel-router<br/>only sender (ADR-008)"]
    SNSIN["Amazon SNS<br/>inbound topic"]
    SQSIN["Amazon SQS<br/>inbound queue + DLQ"]
    INBOUND["Lambda: inbound<br/>normalise · ownership · correlate<br/>SendTaskSuccess / StopExecution"]
    VISION["Lambda: evidence-analyzer"]
    REPORT["Lambda: report-generator"]
  end

  %% ---------- AI ----------
  subgraph AI["AI (advises, rules decide)"]
    BEDROCK["Amazon Bedrock<br/>Nova Lite + Guardrail"]
    AGENTCORE["Bedrock AgentCore runtime<br/>InvokeAgentRuntime · ARM64"]
    JEV["TypeSafe Jev · external<br/>jev:enabled, off by default<br/>reply text leaves AWS"]
  end

  %% ---------- Data ----------
  subgraph DATA["Data (tenant-scoped keys)"]
    DDB[("Amazon DynamoDB<br/>tenant · incident (stream) · routing · platform")]
    S3E[("Amazon S3<br/>evidence · reports (SSE-KMS)")]
    SSM["AWS Systems Manager<br/>Parameter Store<br/>demo numbers · phone id<br/>Jev key · SecureString"]
  end

  %% ---------- Desk ----------
  subgraph DESK["OerfApiStack: ops desk"]
    CF["Amazon CloudFront<br/>+ S3 (React desk)"]
    COGNITO["Amazon Cognito<br/>hosted UI · tenant claim (pre-token)"]
    REST["API Gateway REST<br/>dashboard query / action"]
    WS["API Gateway WebSocket<br/>authorizer · broadcaster"]
  end
  OPS["Ops user<br/>browser"]

  %% ---------- Observability ----------
  subgraph OBS["OerfObservabilityStack"]
    CW["Amazon CloudWatch<br/>alarms · dashboard"]
    XRAY["AWS X-Ray<br/>Transaction Search"]
  end

  %% ---------- Delivery ----------
  subgraph IAC["Infrastructure as code"]
    CDK["AWS CDK (Python)<br/>4 stacks"]
    GHA["GitHub Actions<br/>OIDC deploy role"]
  end

  %% ---------- Flows ----------
  SENSOR -->|TemperatureReading| EB --> INGEST
  INGEST -->|incident + READ# rows| DDB
  INGEST -->|StartExecution| CC
  CC --> STEPS
  STEPS <--> DDB
  CC -->|startExecution.sync| EP
  EP --> CAD
  CAD -->|InvokeAgentRuntime · 2nd · critical_field| AGENTCORE
  AGENTCORE -->|InvokeModel| BEDROCK
  CAD -.->|1st · critical_field| JEV
  EP -->|SendViaRouter + task token| ROUTER
  CC -->|decision notice| ROUTER
  ROUTER -->|SendWhatsAppMessage| EUMS
  ROUTER -.->|sns:Publish · mocked| EUMSMS
  ROUTER -.->|not live| SES
  ROUTER -.->|not live| VOICE
  ROUTER --> SSM
  EUMS <-->|templates / replies| DRIVER
  EUMS -->|event destination| SNSIN --> SQSIN --> INBOUND
  INBOUND -->|GetWhatsAppMessageMedia| EUMS
  INBOUND -->|media| S3E
  INBOUND -->|resume / cancel| SFN
  INBOUND <--> DDB
  VISION --> BEDROCK
  S3E -->|Object Created · EventBridge| VISION
  REPORT --> S3E

  OPS --> CF
  OPS --> COGNITO
  CF --> REST
  REST --> DDB
  REST -->|actions| SQSIN
  DDB -->|stream| WS -->|live updates| OPS

  CORE -.-> CW
  CORE -.-> XRAY
  CDK --> GHA
  GHA -. deploys .-> CORE
  GHA -. deploys .-> DESK
  GHA -. deploys .-> OBS
```

The cold-chain label is the main line of `domains/cold_chain_excursion/statemachine.asl.json`. Diagnose goes to EngageDriverDiagnosis, and that engagement returns to Assess. SecureFacility then EngageFacilityAccept, then Act, Verify, the QA review, and Close. Approval is the branch in front of SecureFacility when the machine takes it. Notify, RecordContainment, BeginDisposition, and GenerateReport sit between Verify and Close and are not on the label.

1. The simulator (`sim.reefer`) publishes `TemperatureReading` to the bus `oerf-events`.
2. Ingest reads the device registry, debounces, takes the shipment lock, writes the incident, and starts `oerf-cold-chain`.
3. After Diagnose, the cold-chain machine starts `oerf-engage-party` and waits for it. The engagement sends through the channel router and pauses on a task token.
4. End User Messaging Social delivers the WhatsApp template. The driver's reply arrives on the inbound topic and queue.
5. Inbound deduplicates, checks ownership, and calls `SendTaskSuccess`. Interpret resolves keywords, fault-code pattern, and optional custom question prompt from the incident-pinned `QUESTION#` version and maps buttons and keywords itself. Only a `critical_field` free-text reply calls a model, selected via the pluggable provider registry (`none`, `bedrock`, `jev`) and the tenant's `CONFIG#` `decision_model` (`data_egress_consent`, `providers`, `proposer_order`, `min_confidence`). TypeSafe Jev is off by default; Bedrock AgentCore (`InvokeAgentRuntime`) calls Nova Lite with the guardrail inside AWS. Interpret keeps the rule result.
6. A valid reply gets an acknowledgement through the router (`Thanks, noted: …`). Assess then ranks options from the rules. Act follows that ranking. The router sends the decision notice: continue, or divert to a facility.
7. The incident stream updates the desk over WebSocket. An operator can confirm, pick an option, or cancel. Those actions re-enter through the inbound queue. Cancel stops the execution.

## Stacks

CDK (Python) deploys four application stacks in us-east-1. There is no VPC. The same app can synth **main** or **dev** (`-c stage=main` or `-c stage=dev`). Dev CloudFormation names are `*-dev` and physical names are `oerf-dev-*`. GitHub Actions assumes an OIDC deploy role (`OerfGitHubDeployRole` on main, `OerfGitHubDeployRole-dev` from `develop`). The data stack does not depend on the compute stack: state machines refer to Lambda functions by name.

One state machine per domain pack (ADR-044 section 3). `domains/<domain_id>/workflow.json` is the pack's workflow manifest: it names its ASL file, its step-handler map, and the stage, status, and action metadata the timeline and desk read. `oerf/platform/workflow/registry.py` reads the manifest and `infra/step_functions.py` derives the deployed function names and handler map from it, so a second pack deploys without a change to core code. The cold-chain pack is the first; it reproduces today's `oerf-cold-chain` / `oerf-engage-party` machines and `oerf-step-*` names exactly.

The second pack is the building fire alert domain (K20). `domains/building_fire_alert/` ships its own schema, defaults, cadence, messages, workflow manifest, ASL (`oerf-building-fire`), and `Fire*` step handlers and config adapter under `domains/building_fire_alert/runtime/`. Its state graph and per-step positions are declared in the pack's `workflow.json` `runtime` block, so the core holds no fire step or state name (B3). It reuses the shared building blocks: the incident store (a per-domain transition graph), the engagement and broadcast/roll-call primitives, distance-ranked resources (`assembly_point`, `fire_station`), the report generator, and the channel router. Ingest selects the state machine by the incident's domain (`STATE_MACHINE_ARNS`), so a detector event opens a fire incident and runs the fire machine while cold chain is unchanged. The two domains run side by side in one deployment.

| Stack | What it holds |
| --- | --- |
| `OerfDataStack` | Four DynamoDB tables, evidence and report buckets, Cognito (tenant claim and pre-token trigger), `oerf-cold-chain`, `oerf-building-fire`, `oerf-engage-party`, the deploy role. |
| `OerfComputeStack` | Ingest, the step and engagement functions, the channel router, inbound, evidence analyzer, report generator, the HTTP API (GET), and the WebSocket API and broadcaster. |
| `OerfApiStack` | The desk: CloudFront, the React app, and the REST API for query and action. Synth includes it when `dashboard:enabled` is true. |
| `OerfObservabilityStack` | Alarms and the operations dashboard. |
| `OerfCiStack-dev` | Dev only: GitHub deploy role for the `dev` environment. Laptop, not GitHub, deploys this stack. |

Decisions are indexed in [docs/adr/README.md](adr/README.md). The wire contract is [docs/interfaces.md](interfaces.md). Operator pages: [deploy](runbook-deploy.md), [dev bootstrap](../infra/bootstrap/README.md), [Bedrock](bedrock-access.md), [AgentCore](agentcore.md), [decision models and Jev](jev.md), [provider onboarding](provider-onboarding.md).

## What is live, mocked, and planned

| Piece | Today |
| --- | --- |
| Sensor to incident | Live path: EventBridge, ingest, the shipment lock, `StartExecution`. The sensor is the simulator. |
| Cold-chain steps | All eighteen states have their own function. OPEN, GatherContext, Diagnose, Assess, Approval, SecureFacility, Act, Verify, RecordContainment, BeginDisposition, HandleReopen, GenerateReport, QA, Close, NoResponse, RecordFailure, Escalate, and Cancel. The shared stub is no longer invoked by the machine. |
| Engagement | Cadence, interpret, lifecycle, and router sends are live, including the task-token wait. Callback handling, ladder reset, the final question, and the exhaustion action are wired to `oerf-engage-lifecycle`; the engagement definition no longer references the stub. |
| WhatsApp | End User Messaging Social, sent only by the channel router. Mocked unless `channels:live` is true. The event destination is created when a WhatsApp Business account id is set. |
| Acknowledgement and decision notice | The router sends them as one-way WhatsApp messages after a valid reply and after Act. |
| Inbound resume and cancel | Live. Resume is `SendTaskSuccess`. Cancel is `StopExecution` on the cold-chain execution, then `CANCELLED` and the lock is released. |
| SMS | Mocked unless channels are live. A live send is `sns:Publish` from the router (OERF-116; not End User Messaging SMS). The diagram's dashed SMS rung is that path. |
| Email | The router can send with SESv2 when email is not mocked and a source address is set. The diagram says code ready, not live. A custom sending domain is not configured. |
| Voice | The cadence names a voice rung. The router does not place a call (`voice_provider_not_configured`). The diagram shows that rung as not live. |
| Evidence | Inbound stores media with `GetWhatsAppMessageMedia`. An S3 Object Created event on the default bus, not SNS and not `oerf-events`, invokes the analyzer. The analyzer calls Nova Lite and a guardrail when Bedrock is not mocked (`channels:live`). Otherwise it is mocked. |
| Decision models (AgentCore / Jev) | Pluggable providers (`none`, `bedrock`, `jev`) in `oerf/platform/cadence/providers.py`, narrowed per tenant by `CONFIG#` `decision_model` (`data_egress_consent`, `providers`, `proposer_order`, `min_confidence`). Default is `none`, or `bedrock` when `agentcore:enabled` is true (ARM64 AgentCore runtime calling Nova Lite inside AWS). TypeSafe Jev (`jev:enabled` or `decision_model:provider=jev`) defaults off; its key stays in an SSM SecureString, and only `critical_field` free-text replies and the question prompt leave AWS. Interpret keeps the rule result. See [jev.md](jev.md). |
| Desk | The React desk, Cognito hosted UI, REST query and action, and the WebSocket updates. The API stack is behind `dashboard:enabled`. The incident header shows the driver name from `driver_label` and never the number. A stored evidence photo shows as a photo count. |
| Audience drivers | Dev only (`SANDBOX_JOIN_ENABLED`). `JOIN DRIVER` adds a 24-hour t1 driver and assigns one free seeded shipment ([ADR-040](adr/ADR-040-audience-drivers.md)). Main ignores the keyword. |
| Reports | `oerf-report-generator` publishes versioned HTML for one incident, or PDF when WeasyPrint is selected. The `GenerateReport` step invokes it through `oerf-step-generate-report`; the role reads the incident rows and writes the report bucket, and it does not send SES. |
| Encryption | AWS managed keys. Table encryption with the managed KMS key is behind `dynamodb:kmsManaged` and defaults off ([ADR-033](adr/ADR-033-encryption-at-rest.md)). |

Document extraction and audio transcription are not in this release. There is no second region.
