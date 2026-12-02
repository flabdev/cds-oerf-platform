# Contributing

Thanks for helping improve OERF.

## Setup

Python 3.14 or newer. From the repository root:

```text
python -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

On Unix, use `.venv/bin/python` instead of the Windows path above.

## Checks

```text
python -m pytest
ruff check .
```

The default suite does not call AWS. Tests marked `aws` are opt-in.

## Changes

- Keep tenant data, phone numbers, and credentials out of the diff. Passwords are typed at a prompt. See [SECURITY.md](SECURITY.md).
- Domain behaviour belongs in a pack under `domains/<domain_id>/`, with a `pack.json` and a schema for that pack's section. Shared fields stay in the platform section.
- Do not commit generated secrets, `.env` files, or AWS session material.
