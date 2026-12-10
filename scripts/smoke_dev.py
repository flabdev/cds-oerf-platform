"""Credential-free skip, or a read-only check of the dev stage.

    python -m scripts.smoke_dev

prints ``skipped`` and exits 0 when ``AWS_PROFILE`` is unset, so CI can import
the module without a deploy. With a profile set it reads stack status, the
stream broadcaster, Nova Lite model access, and the AgentCore runtime name.
It does not print parameters, phone numbers, or tokens.

    AWS_PROFILE=<aws-profile> python -m scripts.smoke_dev
"""

from __future__ import annotations

import os
from typing import Any

_STACKS = (
    "OerfDataStack-dev",
    "OerfComputeStack-dev",
    "OerfApiStack-dev",
    "OerfObservabilityStack-dev",
)
_BROADCASTER = "oerf-dev-stream-broadcaster"
_MODEL_ID = "amazon.nova-lite-v1:0"
_AGENT_RUNTIME = "oerf_dev_agent"


def main() -> int:
    profile = os.environ.get("AWS_PROFILE", "").strip()
    if not profile:
        print("skipped: set AWS_PROFILE to check the dev stacks")
        return 0
    import boto3

    session = boto3.Session(profile_name=profile, region_name="us-east-1")
    return check_dev(session)


def check_dev(session: Any) -> int:
    """Read-only smoke: stacks, broadcaster, Bedrock model, AgentCore runtime."""

    failed = False
    formed = session.client("cloudformation", region_name="us-east-1")
    for name in _STACKS:
        if _stack_ready(formed, name):
            print(f"PASS stack {name}")
        else:
            print(f"FAIL stack {name}")
            failed = True
    lambdas = session.client("lambda", region_name="us-east-1")
    if _function_ready(lambdas, _BROADCASTER):
        print(f"PASS function {_BROADCASTER}")
    else:
        print(f"FAIL function {_BROADCASTER}")
        failed = True
    bedrock = session.client("bedrock", region_name="us-east-1")
    if _model_ready(bedrock, _MODEL_ID):
        print(f"PASS bedrock {_MODEL_ID}")
    else:
        print(f"FAIL bedrock {_MODEL_ID}")
        failed = True
    agent = session.client("bedrock-agentcore-control", region_name="us-east-1")
    if _runtime_ready(agent, _AGENT_RUNTIME):
        print(f"PASS agentcore {_AGENT_RUNTIME}")
    else:
        print(f"FAIL agentcore {_AGENT_RUNTIME}")
        failed = True
    return 1 if failed else 0


def _stack_ready(client: Any, name: str) -> bool:
    try:
        response = client.describe_stacks(StackName=name)
    except Exception:
        return False
    stacks = response.get("Stacks") if isinstance(response, dict) else None
    if not isinstance(stacks, list) or not stacks:
        return False
    status = stacks[0].get("StackStatus")
    return isinstance(status, str) and status.endswith("COMPLETE") and "ROLLBACK" not in status


def _function_ready(client: Any, name: str) -> bool:
    try:
        client.get_function(FunctionName=name)
    except Exception:
        return False
    return True


def _model_ready(client: Any, model_id: str) -> bool:
    try:
        found = client.get_foundation_model(modelIdentifier=model_id)
    except Exception:
        return False
    model = found.get("modelDetails") if isinstance(found, dict) else None
    return isinstance(model, dict) and bool(model.get("modelId"))


def _runtime_ready(client: Any, name: str) -> bool:
    try:
        found = client.get_agent_runtime(agentRuntimeName=name)
    except Exception:
        try:
            listed = client.list_agent_runtimes()
        except Exception:
            return False
        runtimes = listed.get("agentRuntimes") if isinstance(listed, dict) else None
        if not isinstance(runtimes, list):
            return False
        return any(
            isinstance(item, dict) and name in str(item.get("agentRuntimeName") or "")
            for item in runtimes
        )
    return isinstance(found, dict)


if __name__ == "__main__":
    raise SystemExit(main())
