"""Tracked docs must not publish a password or a key."""

from __future__ import annotations

import re

import pytest

from oerf.platform.tenancy.config_resolver import find_repo_root

pytestmark = pytest.mark.security

_ASSIGNED = re.compile(
    r"(?i)\b(?:password|passwd|judge_password|secret_access_key)\b\s*[:=]\s*\S+"
)
_KEY = re.compile(r"(?:AKIA|ASIA)[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----")


def test_readme_and_docs_do_not_publish_credentials() -> None:
    root = find_repo_root()
    documents = [root / "README.md", *(root / "docs").rglob("*.md")]
    hits = [
        f"{path.relative_to(root)}:{number}"
        for path in documents
        if path.is_file()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if _ASSIGNED.search(line) or _KEY.search(line)
    ]

    assert hits == []
