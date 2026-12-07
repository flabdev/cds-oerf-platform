# Third-party notices

This repository is released under the MIT licence in [LICENSE](LICENSE). The packages below are dependencies declared in `pyproject.toml`. They are not vendored. A generated software bill of materials is not checked in; `pyproject.toml` is the list of direct dependencies.

## Runtime

| Package | Licence |
| --- | --- |
| aws-cdk-lib | Apache-2.0 |
| aws-cdk.asset-awscli-v1 | Apache-2.0 |
| boto3 | Apache-2.0 |
| constructs | Apache-2.0 |
| jsonschema | MIT |
| pydantic | MIT |

## Development

| Package | Licence |
| --- | --- |
| pytest | MIT |
| ruff | MIT |
| pip | MIT |

## Optional

`strands-agents` is an optional extra (`runtime-agent`). It is not installed by the unit suite and is not vendored. Its licence is the one published with that package.

**TypeSafe Jev** (`api.typesafe.ai`) is an optional external commercial decision-model API, wired through the pluggable provider interface (`oerf/platform/cadence/providers.py`). It is off by default — the default deployment provider is `none` (buttons and keywords only) or `bedrock` (Amazon Nova Lite via Bedrock AgentCore, inside AWS). No TypeSafe code, SDK, or API keys are vendored or stored in this repository. Operators who enable Jev (`jev:enabled` or `decision_model:provider=jev`) and tenant `data_egress_consent` send driver reply text and question prompts outside AWS subject to TypeSafe's service terms and their own data-processing review. See [docs/jev.md](docs/jev.md).
