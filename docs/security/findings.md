# Security findings (SWEEP-1)

Status is in-repo unless noted. Live confirmation waits on the first **dev**
deploy (sheet A6).

## Demo blockers (E1)

| Id | Finding | Status |
| --- | --- | --- |
| SEC-01 | WebSocket `$connect` must accept the dashboard hosted-UI client, not only the HTTP API client. | In code: SSM `/oerf/ws-allowed-clients/dashboard`; desk `VITE_USER_POOL_CLIENT_ID` is that client. Verify on a live socket after A6. |
| SEC-03 | Non-admin cannot publish config; T2 allowance publish is audited. | Unit tests in `tests/unit/api/test_dashboard.py`. |
| SEC-12 | CloudFront CSP. | Custom `DashboardSecurityHeaders` policy on `OerfApiStack` (default-src none, connect-src Cognito and execute-api). |

## Rest of the sweep (E2)

| Id | Finding | Status |
| --- | --- | --- |
| SEC-02 | Least-privilege IAM; remaining `*` in [iam-exceptions.md](iam-exceptions.md). | Synth assertions in compute/data/api tests. |
| SEC-04 | No default tenant on unauthenticated calls. | `tests/unit/security/test_no_default_tenant.py`. |
| SEC-06 | Redact phones, tokens, and secrets from handler logs and WS envelopes. | Broadcaster and desk event tests. |
| SEC-07 | TLS on buckets and APIs. | `enforce_ssl` and HTTPS-only CloudFront. |
| SEC-08 | Evidence expiry. | Evidence bucket lifecycle 90 days. |
| SEC-10 | Synth must not embed secret-shaped values. | `tests/unit/security/test_synth_secrets.py`. |
| Pagination | `GET /incidents` pages by incident id cursor, max 50. | `oerf/platform/api/queries.py`. |
| Secrets scan | Working-tree gitleaks. | `.gitleaks.toml`; CI `gitleaks detect --no-git` runs before pytest. `tests/unit/security/test_gitleaks_config.py` records the config checksum. History, on a full clone: `gitleaks detect --source . --config .gitleaks.toml`. |
| Login enumeration | Cognito told a caller whether the username existed. | Dashboard user-pool client sets `PreventUserExistenceErrors=ENABLED`. |

## Older tickets (E6)

Checked in this repo. A live dev execution is still required before calling them accepted.

| Ticket | What the repo shows |
| --- | --- |
| OERF-208 | Action idempotency is covered by the action-handler and inbound tests. The trigger route stays retired. |
| OERF-112a | Incident GSI1 is on the data stack and `GET /incidents` queries it. Verify the index on the deployed table. |
| OERF-118 | The scripted responder is the demo reply path (`scripts.demo_reply`). It refuses `--live`. |

## Contract sign-off (G3)

`docs/interfaces.md` is v1.43. Vivek signed v1.40 for OERF-206 on 2026-11-04. OERF-201 through OERF-205 and OERF-207 still need their owners. This change does not record those signatures.

## Residual

- Demo numbers live in SSM, never in this repo or the tracker sheet.
- Unseeded Cognito users have no `custom:tenant_id` until `scripts.seed_demo_users`.
- Sandbox JOIN is in-process; channel send of `judge_welcome` still uses empty catalog entries until templates are filled.

## K24 open-source hygiene and full-history scan (2026-12-08)

Full Git-history secret scan completed on a non-shallow clone (738 total commits, 478 non-merge commits across all local and remote refs) using `gitleaks v8.21.2` (matching `.github/workflows/ci.yml`):

- `gitleaks detect --source . --config .gitleaks.toml --log-opts="--all" --redact`: **0 leaks found**.
- `gitleaks detect --source . --log-opts="--all" --redact` (default rules, no allowlist): **0 leaks found**.
- `gitleaks detect --no-git --source . --config .gitleaks.toml --redact` (working tree): **0 leaks found**.
- Secondary history audit across diffs and historical `DELETE-ME/*.docx` artifacts confirmed **no live credentials, passwords, API keys, or private keys** were committed; no credential revocation or rotation is required.
- **Correction (M3, 2026-12-15):** the scan did not catch a real-looking Indian mobile number written as plain prose. `+919654555042` was committed in `tests/unit/inbound/test_roll_call_correlation_inbound.py` (#139/#140). It has been replaced with the placeholder `+910000000201`; the old value is on the release runbook's history-purge list. Gitleaks matches secret shapes, not phone numbers, so the release checklist now checks for it by hand.

### Hackathon judge login (V2)

The K24 scan found no *secret-shaped* credential, which is not the same as "no login exists". A hackathon judge login created in Cognito can carry a plainly-written password. Gitleaks does not reliably catch that. Before the repository is tagged for public release, confirm on every deployed stage that the judge login is **disabled** or its password **rotated** (invalidating the old value), and record the confirmation here. This is a repository-admin/operator step, not a code change.

### Widened write permissions (S9)

Three grants are wider than read-only and are justified by a route the handler
serves. They are listed here so a reviewer does not have to re-derive them from
the stacks (#134, #135, #136).

| Function | Grant | Why it is needed | Constraint |
| --- | --- | --- | --- |
| `DashboardQueryFunction` (api) | `grant_read_write_data` on the tenant and routing tables | The desk Settings page publishes tenant config (DRAFT/ACTIVE/version rows), registers tenants, edits contacts/facilities/faultcodes, and manages the driver roster and audience `PHONE#` rows. | Incident table stays read-only. Every write is behind a Cognito JWT with `tenant_admin`/`platform_admin` and is audited. |
| `InboundFunction` (compute) | `grant_read_write_data` on the tenant table | Audience `JOIN DRIVER`, sandbox `JOIN`, and contact opt-in/out write `AUDIENCE#`, `CONTACT#`, and `SHIPMENT#` driver rows. | Also read-write on the routing table (dedupe, `ADDR#`, engagement `ENG#`). No `Scan`. |
| State-machine / router invoke grants | `lambda:InvokeFunction` on `arn:...:function:<name>` and `:<name>:*` | Step Functions and the router invoke a function by name; the `:*` qualifier covers a version/alias the same function may be published under. | Scoped to the exact named functions, never `*`. See [iam-exceptions.md](iam-exceptions.md) for the `Resource: *` grants that remain (X-Ray and the WABA resource id). |

### K24 checklist status and handoffs

| Item | Status | Owner | Notes |
| --- | --- | --- | --- |
| Full Git-history Gitleaks scan & credential check | Complete | Mudita | 0 credential leaks; remediation procedure documented in [SECURITY.md](../../SECURITY.md). |
| Neutralize org AWS profile, account ID, laptop path, and hackathon wording in operator docs & script docstrings | Complete | Mudita | Cleaned `SECURITY.md`, `infra/bootstrap/README.md`, `docs/runbook-deploy.md`, `docs/adr/ADR-037-stage-aware-deployments.md`, `docs/tenant-lifecycle-approach.md`, `docs/agentcore-implementation-approach.md`, and `scripts/{seed_runtime,smoke_dev,check_dev_boundary}.py`. |
| Remove `HANDOFF_OERF_MULTI_TENANT.md` (B9) and `task_exports/you_tasks/Vivek_task_status_2026-11-10.md` from the working tree & `.gitignore` | Complete | Vivek | The handoff and task export are deleted from this PR branch; both paths are ignored. Existing local copies are not changed. |
| Scrub non-secret internal artifacts from Git history prior to making repo public | Handed off | Repo Admin | `git filter-repo` cleanup for `HANDOFF_OERF_MULTI_TENANT.md`, `task_exports/`, `DELETE-ME/`, `boundary-check.txt`, `handler-check.txt`, and early commits carrying the internal AWS account ID. |
| Parameterize GitHub OIDC trust subjects (`repo:<org>/<repo>:...`) in `infra/stacks/{data_stack,ci_stack}.py` | Handed off | Ananda (`/infra/` owner) | Kept pinned to current repo so live deploys are not broken; parameterize via CDK context before public release. |
| Rename internal demo contact IDs (`C-T1-DRV-ANANDA`, `C-T1-DRV-VIVEK`) and `judge_welcome` logical key | Handed off | Follow-up (K28) | Referenced across `sim/seed/t1/`, SSM demo-number paths, WhatsApp catalog, and unit tests. |
