# Security controls

This page summarizes the security controls in the repository and how each is
verified. It is descriptive, not a threat model; the threat model is in
[threat-model.md](threat-model.md) and the remaining least-privilege wildcards
are listed in [iam-exceptions.md](iam-exceptions.md).

## Controls

| Id | Control | Verification |
| --- | --- | --- |
| SEC-01 | WebSocket `$connect` accepts the dashboard hosted-UI client, not only the HTTP API client. | In code: SSM `/oerf/ws-allowed-clients/dashboard`; the desk `VITE_USER_POOL_CLIENT_ID` is that client. Verify on a live socket after deploy. |
| SEC-02 | Least-privilege IAM; remaining wildcards are listed. | Synth assertions in the compute, data, and API tests; [iam-exceptions.md](iam-exceptions.md). |
| SEC-03 | A non-admin cannot publish config; an allowance publish is audited. | `tests/unit/api/test_dashboard.py`. |
| SEC-04 | No default tenant on unauthenticated calls. | `tests/unit/security/test_no_default_tenant.py`. |
| SEC-06 | Phones, tokens, and secrets are redacted from handler logs and WebSocket envelopes. | Broadcaster and desk event tests. |
| SEC-07 | TLS on buckets and APIs. | `enforce_ssl` and HTTPS-only CloudFront. |
| SEC-08 | Evidence expiry. | Evidence bucket lifecycle, 90 days. |
| SEC-10 | Synth must not embed secret-shaped values. | `tests/unit/security/test_synth_secrets.py`. |
| SEC-12 | CloudFront Content-Security-Policy. | The custom `DashboardSecurityHeaders` policy on `OerfApiStack` (default-src none; connect-src Cognito and execute-api). |
| Pagination | `GET /incidents` pages by incident-id cursor, max 50. | `oerf/platform/api/queries.py`. |
| Secrets scan | Working-tree Gitleaks scan. | `.gitleaks.toml`; CI runs `gitleaks detect --no-git` before pytest. `tests/unit/security/test_gitleaks_config.py` records the config checksum. Full history, on a full clone: `gitleaks detect --source . --config .gitleaks.toml`. |
| Login enumeration | Cognito must not reveal whether a username exists. | The dashboard user-pool client sets `PreventUserExistenceErrors=ENABLED`. |

## Reporting

Report a vulnerability through a private GitHub security advisory on this
repository. See [SECURITY.md](../../SECURITY.md). Do not open a public issue for
a security report, and do not include live credentials, phone numbers, or
session tokens.
