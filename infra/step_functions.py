"""Fixed names for the cold-chain step functions, built from the pack (K13).

``OerfDataStack`` writes these names into the cold-chain state machine as
literal Lambda ARNs. It does not reference ``OerfComputeStack``.
``OerfComputeStack`` creates the functions with the same names.

The maps below are the cold-chain projections of
``domains/cold_chain_excursion/workflow.json``. ADR-044 section 3: one state
machine and step-handler map per domain pack. ``workflow_for`` returns a pack's
manifest; the ``*_for(domain, stage)`` helpers build another pack's maps from
it, so a second pack needs no change here. ``_apply`` applies a ``Stage``.
"""

from __future__ import annotations

from importlib.resources import files
from pathlib import Path

from infra.naming import Stage
from oerf.platform.workflow import (
    DomainWorkflow,
    WorkflowRegistry,
    cold_chain_workflow,
    load_workflow,
)

#: The pack the platform ships first. Named here once so the cold-chain
#: projections have a single source.
COLD_CHAIN_DOMAIN = cold_chain_workflow().domain

#: The installed ``domains`` package root. The pack registry and the workflow
#: stub asset roots are read from here, so no stack hardcodes a pack path.
DOMAINS_DIR = Path(str(files("domains")))

#: Phase name to the deployed function name, from the cold-chain pack.
STEP_FUNCTION_NAMES = cold_chain_workflow().step_function_names()

#: Engagement task to the deployed function name. ``SendViaRouter`` invokes the
#: existing channel router; it does not get a function of its own.
ENGAGE_FUNCTION_NAMES = cold_chain_workflow().engage_function_names()

CHANNEL_ROUTER_NAME = cold_chain_workflow().channel_router or "oerf-channel-router"


def workflow_for(domain: str) -> DomainWorkflow:
    """The workflow manifest for one pack, read from ``domains/``."""

    return load_workflow(domain)


def registered_domains() -> tuple[str, ...]:
    """Every registered pack with a workflow manifest, cold chain first.

    Cold chain leads so its stub, role, and machine keep their creation order
    relative to each other; the rest follow sorted. A pack with only
    ``pack.json`` is not listed.
    """

    domains = WorkflowRegistry(DOMAINS_DIR).registered_domains()
    if COLD_CHAIN_DOMAIN in domains:
        return (COLD_CHAIN_DOMAIN, *(domain for domain in domains if domain != COLD_CHAIN_DOMAIN))
    return domains


def camel(text: str) -> str:
    """``cold-chain`` / ``record_failure`` become ``ColdChain`` / ``RecordFailure``.

    Used for a pack's state-machine construct ids (from ``state_machine_slug``)
    and, via :func:`handler_construct_id`, its step-handler ids (from the phase).
    """

    return "".join(part.capitalize() for chunk in text.split("-") for part in chunk.split("_"))


def handler_construct_id(function_name: str) -> str:
    """The Lambda construct id for a pack step's deployed function name.

    ``oerf-step-context`` becomes ``ContextFunction`` (the cold-chain id the
    deployed template already uses); ``oerf-fire-step-context`` becomes
    ``FireContextFunction``. The ``step`` segment is structural, not part of
    the id.
    """

    parts = [part for part in function_name.split("-")[1:] if part != "step"]
    return "".join(part.capitalize() for part in parts) + "Function"


def _apply(stage: Stage, main_name: str) -> str:
    """``oerf-step-context`` stays that on main and becomes ``oerf-dev-step-context``."""

    prefix = "oerf-"
    if not main_name.startswith(prefix):
        raise ValueError(f"expected an oerf- name, got {main_name!r}")
    return stage.res(main_name[len(prefix) :])


def step_function_names_for(stage: Stage) -> dict[str, str]:
    return step_function_names(workflow_for(COLD_CHAIN_DOMAIN), stage)


def engage_function_names_for(stage: Stage) -> dict[str, str]:
    return engage_function_names(workflow_for(COLD_CHAIN_DOMAIN), stage)


def channel_router_name_for(stage: Stage) -> str:
    return _apply(stage, CHANNEL_ROUTER_NAME)


def step_function_names(workflow: DomainWorkflow, stage: Stage) -> dict[str, str]:
    """One pack's phase to deployed-function-name map under a ``Stage``."""

    return {
        phase: _apply(stage, name) for phase, name in workflow.step_function_names().items()
    }


def engage_function_names(workflow: DomainWorkflow, stage: Stage) -> dict[str, str]:
    """One pack's engagement-task to deployed-function-name map under a ``Stage``."""

    return {
        task: _apply(stage, name) for task, name in workflow.engage_function_names().items()
    }


def channel_router_name(workflow: DomainWorkflow, stage: Stage) -> str:
    """One pack's channel-router function name under a ``Stage``."""

    name = workflow.channel_router
    if not name:
        raise ValueError(f"pack {workflow.domain!r} declares no channel router")
    return _apply(stage, name)


#: Phase name to the frozen handler path in ``docs/interfaces.md`` section 8.
STEP_HANDLERS = cold_chain_workflow().step_handlers()

#: ASL placeholder to the phase whose function replaces it.
ASL_STEP_PLACEHOLDERS = cold_chain_workflow().asl_step_placeholders()

ASL_ENGAGE_PLACEHOLDERS = cold_chain_workflow().asl_engage_placeholders()

#: Cold-chain state name to the phase that serves it. ``VerifyLoop`` calls the
#: verify handler; its payload step name stays ``Verify``. This is cold-chain
#: ASL structure, not pack metadata, so it stays here as test support.
WIRED_STATES = {
    "OPEN": "open",
    "GatherContext": "context",
    "Diagnose": "diagnose",
    "Assess": "assess",
    "Approval": "approval",
    "SecureFacility": "secure_facility",
    "SecureFacilityFallback": "secure_facility",
    "FacilityDecision": "secure_facility",
    "Act": "act",
    "VerifyLoop": "verify",
    "RecordContainment": "record_containment",
    "BeginDisposition": "begin_disposition",
    "HandleReopen": "handle_reopen",
    "GenerateReport": "generate_report",
    "QA": "qa",
    "Close": "close",
    "NoResponse": "no_response",
    "RecordFailure": "record_failure",
    "Escalate": "escalate",
    "Cancel": "cancel",
}


def function_arn(region: str, account: str, name: str) -> str:
    """Unqualified Lambda ARN for a fixed function name."""

    return f"arn:aws:lambda:{region}:{account}:function:{name}"
