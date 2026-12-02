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

Jev, from TypeSafe, is an external service. It is not a library in this repository. A deployment that turns it on is subject to that service's terms. Its key is not stored here.
