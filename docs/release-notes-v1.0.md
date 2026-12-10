# OERF v1.0 release notes (draft)

**Status:** draft, pending the K25 repository decision and the history rewrite.
**Prepared:** 2026-12-08. **Owner:** Vivek (K25).

This is the release-notes text for the `v1.0` tag. It is written for the tag on
`develop` (or on the rewritten repository's default branch after the K25
history rewrite). Nothing here creates a tag or changes repository settings.

## What v1.0 is

OERF (Operational Exception Resolution Framework) is a serverless, pooled
multi-tenant platform for operational exceptions. Rules decide; a model may
advise; a person approves. v1.0 ships two domain packs on one deployment:

- **Cold-chain excursion** — a sensor reading opens one incident, ranks
  recovery options, engages the driver on WhatsApp, and runs to a report and
  close.
- **Building fire alert** — a detector event opens a roll call, broadcasts to
  residents, ranks assembly points and fire stations, and runs to close.

The platform is domain-agnostic: a new domain is a new pack under `domains/`,
declared by its `pack.json` and `workflow.json`, including its own state graph,
step positions and handlers. The core names no domain's step or state.

## Highlights since the 28 Oct MVP tag

- **Domain packs and config v2 (ADR-044).** Core / domain pack / tenant config
  are separate layers. A new domain is a new pack; a new tenant of an existing
  domain is configuration only.
- **A second domain (K20).** The building fire alert pack runs end to end on the
  shared core: detector → broadcast/roll-call → accounted-for → report → close.
- **Multi-tenant foundations.** Per-tenant profile, channels by country, cadence,
  comms, questions and platform settings are published rows; an incident pins the
  versions it opened with.
- **Decision model (Jev).** Pluggable `none` / `bedrock` / `jev` providers,
  off by default, opt-in per tenant with recorded data-egress consent.
- **Generic engine.** Generic signal ingest, generic scalar triggers, and
  distance-ranked resources.
- **Desk.** Pack-driven labels, units, stages and settings forms; live updates;
  a QA review control.
- **Open-source hygiene (K24).** Full-history Gitleaks scan recorded; operator
  docs neutralized; internal handoff and task-export files removed.

## Compatibility and migration

- Python 3.14 for every Lambda.
- Configuration v2 is validated by each pack's JSON Schema. Legacy pre-v2
  string `communication_profile` snapshots are accepted and mapped to defaults.
- One deployment, four DynamoDB tables (ADR-003). No customer-managed keys
  (ADR-033).

## Known limitations

- Main and dev share one AWS account and one WhatsApp number (ADR-037, ADR-038).
  A separate dev account is deferred (E8).
- The fire WhatsApp templates are in the template catalog and ready for operator submission. Emergency wording in the alert/reminder names the configured emergency and fire-service numbers; it is not a substitute for locally approved emergency guidance.
- SMS, voice and custom-domain email are deferred (D2, D3, D4).

## Verification

- Unit suite and `ruff check .` pass on `develop`.
- `cdk synth` for `stage=main` and `stage=dev` passes in CI.
- Merged PRs from the 28 Oct MVP tag to `v1.0` are listed in the K25 runbook.

## Repository strategy (K25)

The K25 decision is **history rewrite on this repository** (not a clean new
repository). A repository admin runs `git filter-repo` to purge the internal
artifacts from history, then force-pushes and re-protects the branches. The
step-by-step plan and the pre-flight checks are in
[`docs/runbook-public-release.md`](runbook-public-release.md).
