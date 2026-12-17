# Adopter guides

These guides are for someone outside the core team who wants to run OERF in
their own AWS account, understand how WhatsApp onboarding works, add a domain,
or read tenant configuration. They describe what the repository does today and
call out what is still open.

OERF is a serverless, multi-tenant platform. The core (signal ingest, incident
record, engagement, channel router, desk, audit, reports) is the same for every
tenant. Everything that makes a domain what it is lives in a **domain pack**
under `domains/<id>/`. Everything that differs between tenants of the same
domain lives in **tenant configuration** (DynamoDB). The three layers are
defined in [ADR-044](../adr/ADR-044-domain-packs-and-config-v2.md).

## Read in this order

| Guide | What it covers |
| --- | --- |
| [Deploy with mocked channels](01-deploy-mocked-channels.md) | Bootstrap, the CDK contexts that matter, and how to run with `USE_MOCK_*` on so nothing is sent. |
| [WhatsApp onboarding and templates](02-whatsapp-onboarding.md) | The `oerf_<logical_name>` convention, template lint/plan/submit/status, and the two dev URL-button copies. |
| [Author a domain pack](03-domain-packs.md) | Add `domains/<id>/`: `pack.json`, `workflow.json`, schemas, cadence, messages, ASL, and step handlers. |
| [Configuration reference](04-config-reference.md) | The tenant config v2 item types and the order values resolve in. |

## What is already real, and what is not

Read these before you promise a demo to anyone:

- **Mocked channels work.** A deploy with `channels:live` off sets
  `USE_MOCK_WHATSAPP`, `USE_MOCK_SMS`, and `USE_MOCK_EMAIL` to `true`, and a
  simulated send is recorded as `simulated`, never as a delivery.
- **WhatsApp templates track Meta approval.** The catalog in
  `scripts/whatsapp/templates.json` is the wording to approve; check
  `python -m scripts.whatsapp.templates status` for which of the 29 are
  approved on your WABA. A template Meta has not approved cannot be sent live.
  See [provider-onboarding.md](../provider-onboarding.md).
- **Packs publish through `domain_schema.json`.** `ConfigPublisher` validates a
  tenant's config against the pack's section schema and config adapter, not the
  legacy whole-document `schema.json`. See
  [Author a domain pack](03-domain-packs.md#what-the-publisher-needs).
- **No channel is production-ready.** `channel_readiness` never returns
  `production_ready`; it returns `simulated`, `not_configured`, or
  `external_approval`.

Related docs that already exist and are not repeated here:
[runbook-deploy.md](../runbook-deploy.md),
[run-the-demo.md](../run-the-demo.md),
[provider-onboarding.md](../provider-onboarding.md),
[interfaces.md](../interfaces.md), and
[infra/bootstrap/README.md](../../infra/bootstrap/README.md).
