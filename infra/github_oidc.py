"""Build exact GitHub Actions OIDC subjects from CDK context."""

from __future__ import annotations

import re
from typing import Any

_OWNER = re.compile(r"^[A-Za-z0-9-]+$")
_REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+$")
_NUMERIC_ID = re.compile(r"^[0-9]+$")
_SUFFIX = re.compile(
    r"^(?:environment:[A-Za-z0-9_-]+|ref:refs/heads/[A-Za-z0-9._/-]+)$"
)

# Fallback for stack constructs instantiated without the CDK app's cdk.json.
# CLI synth/deploy reads these values from cdk.json and accepts -c overrides.
_DEFAULTS = {
    "github:oidcOwner": "flabdev",
    "github:oidcRepository": "cds-oerf-platform",
    "github:oidcOwnerId": "25605151",
    "github:oidcRepositoryId": "1408373494",
}


def subjects(scope: Any, suffix: str) -> list[str]:
    """Return exact name-form and immutable-id subjects for a ref/environment."""

    owner = _context_value(scope, "github:oidcOwner", _OWNER)
    repository = _context_value(scope, "github:oidcRepository", _REPOSITORY)
    owner_id = _context_value(scope, "github:oidcOwnerId", _NUMERIC_ID)
    repository_id = _context_value(scope, "github:oidcRepositoryId", _NUMERIC_ID)
    normalized_suffix = suffix.strip()
    if not _SUFFIX.fullmatch(normalized_suffix):
        raise ValueError(
            "GitHub OIDC subject suffix must be an exact environment or branch ref"
        )
    return [
        f"repo:{owner}@{owner_id}/{repository}@{repository_id}:{normalized_suffix}",
        f"repo:{owner}/{repository}:{normalized_suffix}",
    ]


def _context_value(scope: Any, key: str, pattern: re.Pattern[str]) -> str:
    """Read one validated string from CDK context, with local-synth fallback."""

    value = scope.node.try_get_context(key)
    if value is None:
        value = _DEFAULTS[key]
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError(f"CDK context '{key}' has an invalid GitHub OIDC value")
    return value
