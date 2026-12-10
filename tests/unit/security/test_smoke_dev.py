"""The dev smoke command skips when no profile is configured."""

import os
from types import SimpleNamespace

from scripts.smoke_dev import check_dev, main


def test_smoke_skips_without_a_profile(monkeypatch, capsys) -> None:
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    assert os.environ.get("AWS_PROFILE") in (None, "")
    assert main() == 0
    assert "skipped" in capsys.readouterr().out


class _Client:
    def __init__(self, **handlers):
        self._handlers = handlers

    def __getattr__(self, name):
        def call(**kwargs):
            return self._handlers[name](kwargs)

        return call


def test_smoke_checks_broadcaster_bedrock_and_agentcore(capsys) -> None:
    session = SimpleNamespace(
        client=lambda name, region_name="us-east-1": {
            "cloudformation": _Client(
                describe_stacks=lambda kwargs: {
                    "Stacks": [{"StackStatus": "UPDATE_COMPLETE"}]
                }
            ),
            "lambda": _Client(get_function=lambda kwargs: {"Configuration": {}}),
            "bedrock": _Client(
                get_foundation_model=lambda kwargs: {
                    "modelDetails": {"modelId": kwargs["modelIdentifier"]}
                }
            ),
            "bedrock-agentcore-control": _Client(
                get_agent_runtime=lambda kwargs: {"agentRuntimeName": kwargs["agentRuntimeName"]}
            ),
        }[name]
    )

    assert check_dev(session) == 0
    out = capsys.readouterr().out
    assert "PASS function oerf-dev-stream-broadcaster" in out
    assert "PASS bedrock amazon.nova-lite-v1:0" in out
    assert "PASS agentcore oerf_dev_agent" in out
