# Security

## Reporting

Report a vulnerability through a private GitHub security advisory on this repository. Do not open a public issue for a security report. Do not include live credentials, phone numbers, or session tokens in the report.

## Credentials

Desk, judge, and demo passwords are not stored in this repository. `make dev-users` reads the desk password from the terminal. Do not commit a password, an AWS access key, a private key, or a live phone number.

Configuration may name an SSM or Secrets Manager path. It must not contain the secret value. `communication_profile` holds tone, locale, and branding only.

## Scope

This policy covers the code in this repository. A deployment's AWS account, Cognito users, and channel credentials are the operator's responsibility.
