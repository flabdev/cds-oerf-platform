# Security

## Reporting

Report a vulnerability through a private GitHub security advisory on this repository. Do not open a public issue for a security report. Do not include live credentials, phone numbers, or session tokens in the report.

## Credentials

Desk and demo passwords are not stored in this repository. `make dev-users` reads the desk password from the terminal. Do not commit a password, an AWS access key, a private key, or a live phone number.

Configuration may name an SSM or Secrets Manager path. It must not contain the secret value. `communication_profile` holds tone, locale, and branding only.

## History scan and remediation

`.gitleaks.toml` is the secret scan for this repository, covering both the working tree (`gitleaks detect --no-git --source . --config .gitleaks.toml`) and full Git history (`gitleaks detect --source . --config .gitleaks.toml --log-opts="--all" --redact`). Do not add an allowlist entry for README, docs, or seed data.

If a real credential is ever found in the working tree or Git history:

1. Revoke and rotate the credential immediately in the owning service (AWS IAM/SSM, Cognito, WhatsApp/Meta, or external provider).
2. Do not paste the secret value into issues, pull requests, tickets, or terminal logs.
3. Coordinate with the repository admin to rewrite Git history (`git filter-repo`) and force-push affected refs, then re-run the full-history Gitleaks scan to confirm zero findings.

## Scope

This policy covers the code in this repository. A deployment's AWS account, Cognito users, and channel credentials are the operator's responsibility.
