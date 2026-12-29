"""GitHub OIDC trust subjects are exact and configurable through CDK context."""

from __future__ import annotations

from types import SimpleNamespace

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Template

from infra.github_oidc import subjects
from infra.naming import Stage
from infra.stacks.data_stack import OerfDataStack

DEFAULTS = {
    "github:oidcOwner": "flabdev",
    "github:oidcRepository": "cds-oerf-platform",
    "github:oidcOwnerId": "25605151",
    "github:oidcRepositoryId": "1408373494",
}
ACCOUNT = "123456789012"
REGION = "us-east-1"



def _scope(context: dict[str, str] | None = None) -> SimpleNamespace:
    values = {**DEFAULTS, **(context or {})}
    return SimpleNamespace(node=SimpleNamespace(try_get_context=values.get))


def test_subjects_preserve_current_main_and_dev_trust() -> None:
    scope = _scope()

    assert subjects(scope, "ref:refs/heads/main") == [
        "repo:flabdev@25605151/cds-oerf-platform@1408373494:ref:refs/heads/main",
        "repo:flabdev/cds-oerf-platform:ref:refs/heads/main",
    ]
    assert subjects(scope, "environment:dev") == [
        "repo:flabdev@25605151/cds-oerf-platform@1408373494:environment:dev",
        "repo:flabdev/cds-oerf-platform:environment:dev",
    ]


def test_subjects_use_adopter_context_without_widening_conditions() -> None:
    scope = _scope(
        {
            "github:oidcOwner": "sample-org",
            "github:oidcRepository": "oerf-deployment",
            "github:oidcOwnerId": "12345",
            "github:oidcRepositoryId": "67890",
        }
    )

    assert subjects(scope, "ref:refs/heads/main") == [
        "repo:sample-org@12345/oerf-deployment@67890:ref:refs/heads/main",
        "repo:sample-org/oerf-deployment:ref:refs/heads/main",
    ]


@pytest.mark.parametrize(
    "context",
    [
        {"github:oidcOwner": "owner/repo"},
        {"github:oidcRepository": "repo:branch"},
        {"github:oidcOwnerId": "not-an-id"},
        {"github:oidcRepositoryId": "12/34"},
    ],
)
def test_subjects_reject_invalid_context(context: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="GitHub OIDC"):
        subjects(_scope(context), "ref:refs/heads/main")


def test_subjects_reject_unsupported_or_wildcard_suffix() -> None:
    for suffix in ("", "ref:refs/heads/*", "pull_request", "environment:dev:extra"):
        with pytest.raises(ValueError, match="suffix"):
            subjects(_scope(), suffix)


def test_data_stack_reads_configured_github_subjects() -> None:
    app = cdk.App(context={**DEFAULTS, "github:oidcOwner": "sample-org"})
    stack = OerfDataStack(
        app,
        "OerfDataStack",
        stage=Stage("main"),
        env=cdk.Environment(account=ACCOUNT, region=REGION),
    )
    template = Template.from_stack(stack).to_json()
    encoded = str(template)

    assert "repo:sample-org@25605151/cds-oerf-platform@1408373494:ref:refs/heads/main" in encoded
    assert "repo:sample-org/cds-oerf-platform:ref:refs/heads/main" in encoded
    assert "repo:flabdev/cds-oerf-platform:ref:refs/heads/main" not in encoded
