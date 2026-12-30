# CDS OERF Platform

<img src="docs/images/oerf-logo.png" alt="OERF" width="128">

OERF (Operational Exception Resolution Framework) is a serverless, pooled multi-tenant platform for resolving operational exceptions. It turns incoming signals into traceable incidents, applies deterministic rules to guide a response, coordinates people through messaging, and gives operators a live desk. Optional models may advise; rules and people remain in control.

The repository includes two reference domain packs: **cold-chain excursion** and **building fire alert**.

## How it works

![OERF architecture on AWS](docs/images/architecture.png)

The platform core handles signal ingestion, tenant-scoped incidents, workflow orchestration, human engagement, messaging, audit history, reports, and the operations desk. A domain pack supplies its own workflow, rules, schemas, messages, and configuration defaults. Tenant configuration customizes a pack without forking its implementation.

Typical flow:

1. A device or detector signal is validated and associated with a tenant and asset.
2. The platform opens or updates an incident and starts the domain workflow.
3. Deterministic rules evaluate the situation and identify response options.
4. People receive the relevant requests or alerts; inbound replies are correlated to the incident.
5. Operators monitor progress and act through the desk. The incident history records decisions and outcomes.

## Reference domain packs

- **Cold-chain excursion** — evaluates temperature readings, ranks recovery options against the remaining time allowance, coordinates driver and facility responses, and records the outcome.
- **Building fire alert** — handles detector events, resident roll call, security responses, assembly-resource selection, and incident closure.

Both packs use the shared platform services while keeping domain-specific behavior in `domains/<domain_id>/`.

## Quickstart

Requirements: Python 3.14 or newer. To create a local environment and install development dependencies:

```bash
python -m venv .venv
# macOS / Linux
. .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

The simulator produces sample event payloads without publishing them to AWS. For example:

```bash
python -m sim.temperature --tenant t1 --shipment PH-2841 --scenario excursion --dry-run
python -m sim.fire --tenant t3 --building BLD-1 --scenario smoke
```

For an end-to-end local walkthrough, see [Run the demo](docs/run-the-demo.md). For the web operations desk, see [`web/README.md`](web/README.md).

## Deploying

Infrastructure is defined with AWS CDK in `infra/`. Deployments use stage-specific configuration and GitHub Actions OIDC; deployment requires an AWS account, configured IAM trust, and any channel credentials or provider approvals needed for live messaging. Start with the [deployment runbook](docs/runbook-deploy.md) and [adopter guides](docs/adopter-guides/README.md). Use mocked channels for initial evaluation; live messaging can contact real recipients.

## Extending OERF

A domain is packaged under `domains/<domain_id>/`. Its manifest describes the workflow and handlers; the pack also provides schemas, defaults, cadence policies, message catalogs, and its state-machine definition. See [Author a domain pack](docs/adopter-guides/03-domain-packs.md).

## Further reading

- [Architecture overview](docs/architecture.md)
- [Architecture decision records](docs/adr/README.md)
- [Adopter guides](docs/adopter-guides/README.md)
- [Interface contract](docs/interfaces.md)
