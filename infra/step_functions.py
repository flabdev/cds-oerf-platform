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

from infra.naming import Stage
from oerf.platform.workflow import DomainWorkflow, cold_chain_workflow, load_workflow

#: The platform's first pack. Named once so the cold-chain projections have a
#: single source.
COLD_CHAIN_DOMAIN = cold_chain_workflow().domain

#: Phase name to the deployed function name, from the cold-chain pack.
STEP_FUNCTION_NAMES = cold_chain_workflow().step_function_names()

#: Engagement task to the deployed function name. ``SendViaRouter`` invokes the
#: existing channel router; it does not get a function of its own.
ENGAGE_FUNCTION_NAMES = cold_chain_workflow().engage_function_names()

CHANNEL_ROUTER_NAME = cold_chain_workflow().channel_router or "oerf-channel-router"


def workflow_for(domain: str) -> DomainWorkflow:
    """The workflow manifest for one pack, read from ``domains/``."""

    return load_workflow(domain)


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
