"""Load a domain pack's workflow manifest and expose it read-only (K13).

A pack lives in ``domains/<domain_id>/``. ``pack.json`` names the domain
schema; ``workflow.json`` names the pack's state machine, its step-handler map,
and the stage / status / action metadata the timeline and desk read. This
module reads those files and hands back a frozen view. It does not call AWS.

ADR-044 section 3: one state machine per domain pack. ``OerfDataStack`` and
``OerfComputeStack`` build that machine and its handlers from this manifest
instead of a hardcoded cold-chain table.

Cold-chain parity: the cold-chain pack reproduces exactly the names, handlers,
placeholders, and metadata that lived in ``infra/step_functions.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import Any

from oerf.platform.tenancy.config_errors import ConfigInvalid
from oerf.platform.tenancy.schema_registry import DomainSchemaRegistry

#: The pack file that carries the workflow manifest. It is optional: a pack
#: that only supplies configuration ships ``pack.json`` without it.
WORKFLOW_FILE = "workflow.json"

#: The pack the platform ships first. Named here once so callers and tests can
#: ask for "the cold-chain workflow" without repeating the literal.
COLD_CHAIN_DOMAIN = "cold_chain_excursion"


@dataclass(frozen=True)
class WorkflowStage:
    """One workflow stage, in display order."""

    id: str
    label: str


@dataclass(frozen=True)
class WorkflowStatus:
    """One incident state's label, tone, and stage."""

    state: str
    label: str
    tone: str
    stage: str | None


@dataclass(frozen=True)
class WorkflowAction:
    """One desk action and the roles that may take it."""

    id: str
    label: str
    roles: tuple[str, ...]
    needs_engagement: bool


@dataclass(frozen=True)
class WorkflowTimeouts:
    """The pack's step, task, and whole-execution caps, in seconds."""

    step_seconds: int
    task_seconds: int
    state_machine_seconds: int


@dataclass(frozen=True)
class WorkflowStep:
    """One step phase and its deployed function, handler, and ASL step name.

    ``phase`` is the runtime phase key (the step module's name, e.g. ``open``
    or ``fire_open``). ``step`` is the state-machine ``step_name`` the ASL
    sends (e.g. ``OPEN`` or ``FireOpen``). ``aliases`` names extra ASL states a
    phase serves, as ``(phase_key, step_name)`` pairs (cold-chain
    ``secure_facility`` serves ``SecureFacilityFallback`` and ``FacilityDecision``).
    """

    phase: str
    function: str
    handler: str
    timeout_seconds: int
    step: str = ""
    runtime_phase: str = ""
    aliases: tuple[tuple[str, str], ...] = ()

    @property
    def placeholder(self) -> str:
        """The ASL placeholder the pack substitutes for this function's ARN."""

        return f"__STEP_{self.phase.upper()}_ARN__"

    @property
    def key(self) -> str:
        """The runtime phase key. Defaults to ``phase`` when not overridden."""

        return self.runtime_phase or self.phase


@dataclass(frozen=True)
class StepRuntime:
    """One step's pack-declared runtime metadata (B3).

    ``accepts`` is the set of states the step may start from; ``target`` is the
    state it leaves the incident in, or ``None`` for a gate. ``downstream`` is
    the set of states that mean the step already ran; ``None`` means "use the
    platform default" (the terminal states). ``stage`` is the ``current_stage``
    the step reports.
    """

    step: str
    stage: str
    accepts: frozenset[str]
    target: str | None
    downstream: frozenset[str] | None


@dataclass(frozen=True)
class PackRuntime:
    """A pack's runtime metadata: its state graph, positions, and table needs (B3/S-g).

    The core merges positions for routing and uses ``data_access`` only to grant
    the least table operations required by each pack step.
    """

    handlers: str
    config_adapter: str | None
    transitions: dict[str, frozenset[str]]
    positions: dict[str, StepRuntime]
    data_access: dict[str, frozenset[str]]


@dataclass(frozen=True)
class EngagementTask:
    """One nested engagement task and its deployed function and handler."""

    task: str
    function: str
    handler: str

    @property
    def placeholder(self) -> str:
        """The ASL placeholder the pack substitutes for this function's ARN."""

        return f"__ENGAGE_{self.task.upper()}_ARN__"


@dataclass(frozen=True)
class DomainWorkflow:
    """A validated, read-only view of one pack's workflow manifest."""

    domain: str
    version: int
    state_machine_slug: str
    asl_file: str
    engage_asl_file: str | None
    stages: tuple[WorkflowStage, ...]
    statuses: tuple[WorkflowStatus, ...]
    actions: tuple[WorkflowAction, ...]
    timeouts: WorkflowTimeouts
    steps: tuple[WorkflowStep, ...]
    engage_slug: str | None
    channel_router: str | None
    engage_tasks: tuple[EngagementTask, ...]
    root: Path
    runtime: PackRuntime | None = None

    def status(self, state: str) -> WorkflowStatus | None:
        """The status metadata for ``state``, or ``None`` when it is unknown."""

        wanted = state.strip().upper()
        for status in self.statuses:
            if status.state == wanted:
                return status
        return None

    def stage_for(self, state: str) -> str | None:
        """The stage id ``state`` belongs to, or ``None``."""

        status = self.status(state)
        return status.stage if status is not None else None

    def action(self, action_id: str) -> WorkflowAction | None:
        for action in self.actions:
            if action.id == action_id:
                return action
        return None

    def asl_path(self) -> Path:
        return self.root / self.asl_file

    def engage_asl_path(self) -> Path | None:
        if self.engage_asl_file is None:
            return None
        return self.root / self.engage_asl_file

    def step_handlers(self) -> dict[str, str]:
        """Phase to the frozen handler path (``docs/interfaces.md`` section 8)."""

        return {step.phase: step.handler for step in self.steps}

    def step_names(self) -> dict[str, str]:
        """Runtime phase key to the ASL ``step_name`` it serves.

        Includes a phase's aliases, keyed by their own phase key.
        """

        mapping: dict[str, str] = {}
        for step in self.steps:
            if step.step:
                mapping[step.key] = step.step
            for phase_key, state in step.aliases:
                mapping[phase_key] = state
        return mapping

    def step_function_names(self) -> dict[str, str]:
        """Phase to the deployed function name."""

        return {step.phase: step.function for step in self.steps}

    def asl_step_placeholders(self) -> dict[str, str]:
        """ASL placeholder to the phase whose function replaces it."""

        return {step.placeholder: step.phase for step in self.steps}

    def engage_function_names(self) -> dict[str, str]:
        """Engagement task to the deployed function name."""

        return {task.task: task.function for task in self.engage_tasks}

    def asl_engage_placeholders(self) -> dict[str, str]:
        """ASL placeholder to the engagement task whose function replaces it."""

        return {task.placeholder: task.task for task in self.engage_tasks}


class WorkflowRegistry:
    """Discover and read the workflow manifests under a domains directory."""

    def __init__(self, domains_dir: Path) -> None:
        self._schema = DomainSchemaRegistry(domains_dir)

    def registered_domains(self) -> tuple[str, ...]:
        """Domains that ship a workflow manifest, sorted by name."""

        return tuple(
            domain
            for domain in self._schema.registered_domains()
            if self._has_workflow(domain)
        )

    def load(self, domain: str) -> DomainWorkflow:
        """Read and validate one pack's workflow manifest."""

        document = self._schema.read(domain, WORKFLOW_FILE, kind="workflow manifest")
        root = self._schema.path(domain, WORKFLOW_FILE).parent
        return _parse(domain, root, document)

    def _has_workflow(self, domain: str) -> bool:
        try:
            return self._schema.path(domain, WORKFLOW_FILE).is_file()
        except ConfigInvalid:
            return False


@cache
def _default_registry() -> WorkflowRegistry:
    return WorkflowRegistry(Path(str(files("domains"))))


@cache
def load_workflow(domain: str) -> DomainWorkflow:
    """Load a pack's workflow manifest from the installed ``domains`` package.

    The result is cached. Callers that need a different root (a test, or a
    synthetic second pack) construct ``WorkflowRegistry`` directly.
    """

    return _default_registry().load(domain)


@cache
def _default_workflow_registry() -> WorkflowRegistry:
    return WorkflowRegistry(Path(str(files("domains"))))


@cache
def registered_workflow_domains() -> tuple[str, ...]:
    """Every installed pack that ships a workflow manifest (B3)."""

    return _default_workflow_registry().registered_domains()


@cache
def pack_runtimes() -> dict[str, PackRuntime]:
    """Domain id to its pack-declared runtime metadata (B3).

    A pack that ships no ``runtime`` block contributes nothing, so the core
    keeps only the platform default for it.
    """

    runtimes: dict[str, PackRuntime] = {}
    for domain in registered_workflow_domains():
        workflow = load_workflow(domain)
        if workflow.runtime is not None:
            runtimes[domain] = workflow.runtime
    return runtimes


@cache
def merged_step_runtime() -> dict[str, StepRuntime]:
    """Every pack's step runtime, merged into one step -> runtime map (B3).

    Two packs must not declare the same step name; a collision would let one
    pack's position silently shadow another's.
    """

    merged: dict[str, StepRuntime] = {}
    for domain, runtime in pack_runtimes().items():
        for step, position in runtime.positions.items():
            if step in merged:
                raise ConfigInvalid(
                    f"step {step!r} is declared by more than one pack (at {domain!r})"
                )
            merged[step] = position
    return merged


@cache
def domain_transitions() -> dict[str, dict[str, frozenset[str]]]:
    """Domain id to its state graph, from every pack's runtime block (B3)."""

    return {domain: dict(runtime.transitions) for domain, runtime in pack_runtimes().items()}


def config_adapter_for(domain: str | None) -> str | None:
    """The pack's config adapter path (``module:function``), or ``None`` (B3)."""

    runtime = pack_runtimes().get((domain or "").strip())
    return runtime.config_adapter if runtime is not None else None


@cache
def pack_handler_modules() -> tuple[str, ...]:
    """Every pack's handler module, so importing them registers their steps (B3)."""

    return tuple(
        runtime.handlers for runtime in pack_runtimes().values()
    )


def cold_chain_workflow() -> DomainWorkflow:
    """The cold-chain pack's workflow. Convenience for the platform default."""

    return load_workflow(COLD_CHAIN_DOMAIN)


def _parse(domain: str, root: Path, document: dict[str, Any]) -> DomainWorkflow:
    declared = _optional_text(document.get("domain"))
    if declared not in {None, domain}:
        raise ConfigInvalid(f"workflow manifest domain {domain!r} does not match its directory")

    stages = tuple(
        WorkflowStage(
            id=_required_text(item, "id", "stage"),
            label=_required_text(item, "label", "stage"),
        )
        for item in _required_list(document, "stages")
    )
    known_stages = {stage.id for stage in stages}
    statuses = tuple(
        _status(item, known_stages) for item in _required_list(document, "statuses")
    )
    actions = tuple(_action(item) for item in _required_list(document, "actions"))
    steps = tuple(_step(item) for item in _required_list(document, "steps"))
    engage_slug, channel_router, engage_tasks = _engagement(document.get("engagement"))

    return DomainWorkflow(
        domain=domain,
        version=_required_int(document, "version"),
        state_machine_slug=_required_text(document, "state_machine_slug", "manifest"),
        asl_file=_required_text(document, "asl_file", "manifest"),
        engage_asl_file=_optional_text(document.get("engage_asl_file")),
        stages=stages,
        statuses=statuses,
        actions=actions,
        timeouts=_timeouts(_required_mapping(document, "timeouts")),
        steps=steps,
        engage_slug=engage_slug,
        channel_router=channel_router,
        engage_tasks=engage_tasks,
        root=root,
        runtime=_runtime(document.get("runtime")),
    )


def _status(item: Any, known_stages: set[str]) -> WorkflowStatus:
    stage = _optional_text(item.get("stage")) if isinstance(item, dict) else None
    if stage is not None and stage not in known_stages:
        raise ConfigInvalid(f"status stage {stage!r} is not a declared stage")
    return WorkflowStatus(
        state=_required_text(item, "state", "status"),
        label=_required_text(item, "label", "status"),
        tone=_required_text(item, "tone", "status"),
        stage=stage,
    )


def _action(item: Any) -> WorkflowAction:
    roles = item.get("roles") if isinstance(item, dict) else None
    if not isinstance(roles, list) or not roles or not all(isinstance(role, str) for role in roles):
        raise ConfigInvalid("action roles must be a non-empty list of strings")
    needs_engagement = item.get("needs_engagement")
    if not isinstance(needs_engagement, bool):
        raise ConfigInvalid("action needs_engagement must be a boolean")
    return WorkflowAction(
        id=_required_text(item, "id", "action"),
        label=_required_text(item, "label", "action"),
        roles=tuple(roles),
        needs_engagement=needs_engagement,
    )


def _timeouts(document: dict[str, Any]) -> WorkflowTimeouts:
    return WorkflowTimeouts(
        step_seconds=_required_int(document, "step_seconds"),
        task_seconds=_required_int(document, "task_seconds"),
        state_machine_seconds=_required_int(document, "state_machine_seconds"),
    )


def _step(item: Any) -> WorkflowStep:
    raw_aliases = item.get("aliases") if isinstance(item, dict) else None
    aliases: tuple[tuple[str, str], ...] = ()
    if isinstance(raw_aliases, dict) and raw_aliases:
        aliases = tuple(
            (str(phase), str(state))
            for phase, state in raw_aliases.items()
            if isinstance(phase, str) and isinstance(state, str)
        )
    return WorkflowStep(
        phase=_required_text(item, "phase", "step"),
        function=_required_text(item, "function", "step"),
        handler=_required_text(item, "handler", "step"),
        timeout_seconds=_required_int(item, "timeout_seconds"),
        step=_optional_text(item.get("step")) or "",
        runtime_phase=_optional_text(item.get("runtime_phase")) or "",
        aliases=aliases,
    )


def _engagement(value: Any) -> tuple[str | None, str | None, tuple[EngagementTask, ...]]:
    if value is None:
        return None, None, ()
    if not isinstance(value, dict):
        raise ConfigInvalid("engagement must be a mapping when present")
    tasks = tuple(
        EngagementTask(
            task=_required_text(item, "task", "engagement task"),
            function=_required_text(item, "function", "engagement task"),
            handler=_required_text(item, "handler", "engagement task"),
        )
        for item in _required_list(value, "tasks")
    )
    return (
        _required_text(value, "state_machine_slug", "engagement"),
        _required_text(value, "channel_router", "engagement"),
        tasks,
    )


def _runtime(value: Any) -> PackRuntime | None:
    """Parse a pack's optional ``runtime`` block (B3)."""

    if value is None:
        return None
    if not isinstance(value, dict):
        raise ConfigInvalid("runtime must be a mapping when present")
    handlers = _required_text(value, "handlers", "runtime")
    config_adapter = _optional_text(value.get("config_adapter"))
    transitions_raw = _required_mapping(value, "transitions")
    access_raw = value.get("data_access", {})
    if not isinstance(access_raw, dict):
        raise ConfigInvalid("runtime data_access must map step phases to operation lists")
    data_access: dict[str, frozenset[str]] = {}
    allowed_access = {"query_tenant", "query_incident"}
    for phase, operations in access_raw.items():
        if not isinstance(phase, str) or not isinstance(operations, list):
            raise ConfigInvalid("runtime data_access entries must be lists")
        unknown = set(operations) - allowed_access
        if unknown:
            raise ConfigInvalid(
                f"runtime data_access has unsupported operations: {sorted(unknown)}"
            )
        data_access[phase] = frozenset(str(operation) for operation in operations)
    transitions: dict[str, frozenset[str]] = {}
    for state, hops in transitions_raw.items():
        if not isinstance(state, str) or not isinstance(hops, list):
            raise ConfigInvalid("runtime transitions must map a state to a list of states")
        transitions[state] = frozenset(str(hop) for hop in hops)
    positions_raw = _required_mapping(value, "positions")
    positions: dict[str, StepRuntime] = {}
    for step, entry in positions_raw.items():
        if not isinstance(step, str) or not isinstance(entry, dict):
            raise ConfigInvalid("runtime positions must map a step to a mapping")
        stage = _required_text(entry, "stage", f"runtime position {step}")
        accepts_raw = entry.get("accepts")
        if not isinstance(accepts_raw, list):
            raise ConfigInvalid(f"runtime position {step!r} accepts must be a list")
        target = entry.get("target")
        if target is not None and (not isinstance(target, str) or not target.strip()):
            raise ConfigInvalid(f"runtime position {step!r} target must be a string or null")
        downstream_raw = entry.get("downstream")
        downstream: frozenset[str] | None
        if downstream_raw is None:
            downstream = None
        elif isinstance(downstream_raw, list):
            downstream = frozenset(str(state) for state in downstream_raw)
        else:
            raise ConfigInvalid(f"runtime position {step!r} downstream must be a list")
        positions[step] = StepRuntime(
            step=step,
            stage=stage,
            accepts=frozenset(str(state) for state in accepts_raw),
            target=target.strip() if isinstance(target, str) else None,
            downstream=downstream,
        )
    return PackRuntime(
        handlers=handlers,
        config_adapter=config_adapter,
        transitions=transitions,
        positions=positions,
        data_access=data_access,
    )


def _required_mapping(document: Any, name: str) -> dict[str, Any]:
    value = document.get(name) if isinstance(document, dict) else None
    if not isinstance(value, dict):
        raise ConfigInvalid(f"manifest field {name!r} must be a mapping")
    return value


def _required_list(document: Any, name: str) -> list[Any]:
    value = document.get(name) if isinstance(document, dict) else None
    if not isinstance(value, list) or not value:
        raise ConfigInvalid(f"manifest field {name!r} must be a non-empty list")
    return value


def _required_text(document: Any, name: str, kind: str) -> str:
    value = document.get(name) if isinstance(document, dict) else None
    if not isinstance(value, str) or not value.strip():
        raise ConfigInvalid(f"{kind} field {name!r} must be a non-empty string")
    return value.strip()


def _optional_text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _required_int(document: Any, name: str) -> int:
    value = document.get(name) if isinstance(document, dict) else None
    if not isinstance(value, int) or isinstance(value, bool):
        raise ConfigInvalid(f"manifest field {name!r} must be an integer")
    return value
