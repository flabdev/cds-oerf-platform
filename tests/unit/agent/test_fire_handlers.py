"""The building fire alert pack runs end to end on the shared core (K20).

Detector event -> broadcast/roll-call -> accounted for -> report -> closed,
with no cold-chain behaviour changed. These tests drive the fire step handlers
directly with in-memory ports, the same way the cold-chain handler tests do.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from domains.building_fire_alert.runtime.handlers import _bounded_pending_label, _help_count
from oerf.platform.agent.context import StepDependencies
from oerf.platform.agent.handlers import HANDLERS
from oerf.platform.agent.idempotency import MemoryStepResultStore
from oerf.platform.incidents.repository import IncidentRepository
from tests.unit.support.fire_handlers import (
    BUILDING,
    NOW,
    TENANT,
    Contacts as _Contacts,
    Reporter as _Reporter,
    dependencies as _dependencies,
    envelope as _envelope,
    resources as _resources,
)


def test_fire_open_seeds_missing_published_versions() -> None:
    """N3: legacy/manual fire starts must satisfy later ASL JSONPaths."""

    dependencies = _dependencies()
    result = HANDLERS["FireOpen"](
        _envelope(
            "FireOpen",
            domain="building_fire_alert",
            trigger={"metric": "smoke_alarm", "value": 1},
            shipment={"building_id": BUILDING},
        ),
        dependencies,
    )
    assert result.workflow["published_versions"] == {}


def test_fire_security_reply_block_drops_safe_words() -> None:
    """P2: the security reply block carries no safe_words, so "Area clear"
    stays a security-only vocabulary and never counts as a resident answer."""

    from domains.building_fire_alert.runtime.config import FireClosure

    closure = FireClosure(
        accounted_for_role="security",
        dispositions=["safe"],
    )
    assert closure.safe_words == []
    assert closure.reply_block().get("safe_words") == []
    assert "safe_words" not in closure.security_block()


def test_fire_note_send_issue_records_failed_reminder_without_failing_step() -> None:
    """G1/F3: partial/failed reminder delivery is noted, but roll call continues."""

    class _NotesRepo:
        def __init__(self, inner):
            self._inner = inner
            self.reasons = []

        def get(self, *a, **k):
            return self._inner.get(*a, **k)

        def transition(self, *a, **k):
            return self._inner.transition(*a, **k)

        def record_note(self, tenant_id, incident_id, reason):
            self.reasons.append((tenant_id, incident_id, reason))
            return True

    from dataclasses import replace

    base = _dependencies()
    deps = replace(base, incidents=_NotesRepo(base.incidents))
    envelope = _envelope(
        "FireNoteSendIssue",
        roll_call={"reminder": {"status": "partial", "failed_count": 1, "results": []}},
    )

    result = HANDLERS["FireNoteSendIssue"](envelope, deps)

    assert deps.incidents.reasons == [
        (TENANT, "INC-000001", "fire alert: resident reminder send failed")
    ]
    assert result.workflow["send_issue_note"]["recorded"] is True
    record = deps.results.get(tenant_id=TENANT, incident_id="INC-000001", step="FireNoteSendIssue")
    assert record is not None
    assert record.result["status"] == "noted"


def test_fire_note_send_issue_handles_security_partial_and_continues() -> None:
    """G1: a partial security send is noted but does not escalate/end roll call."""

    class _NotesRepo:
        def __init__(self, inner):
            self._inner = inner
            self.reasons = []

        def get(self, *a, **k):
            return self._inner.get(*a, **k)

        def transition(self, *a, **k):
            return self._inner.transition(*a, **k)

        def record_note(self, tenant_id, incident_id, reason):
            self.reasons.append((tenant_id, incident_id, reason))
            return True

    from dataclasses import replace

    base = _dependencies()
    deps = replace(base, incidents=_NotesRepo(base.incidents))
    envelope = _envelope(
        "FireNoteSendIssue",
        roll_call={"security_send": {"status": "partial", "failed_count": 1, "results": []}},
    )

    result = HANDLERS["FireNoteSendIssue"](envelope, deps)

    assert deps.incidents.reasons == [
        (TENANT, "INC-000001", "fire alert: security roll call send failed")
    ]
    assert result.workflow["send_issue_note"]["recorded"] is True
    record = deps.results.get(tenant_id=TENANT, incident_id="INC-000001", step="FireNoteSendIssue")
    assert record is not None
    assert record.result["status"] == "noted"


def test_fire_note_send_issue_records_router_error_cause() -> None:
    """Router Lambda failure is recorded by the Catch-to-note path."""

    from dataclasses import replace

    class _NotesRepo:
        def __init__(self, inner):
            self._inner = inner
            self.reasons = []

        def get(self, *args, **kwargs):
            return self._inner.get(*args, **kwargs)

        def transition(self, *args, **kwargs):
            return self._inner.transition(*args, **kwargs)

        def record_note(self, tenant_id, incident_id, reason):
            self.reasons.append((tenant_id, incident_id, reason))
            return True

    base = _dependencies()
    deps = replace(base, incidents=_NotesRepo(base.incidents))
    envelope = _envelope(
        "FireNoteSendIssue",
        roll_call={"reminder": {"Error": "Lambda.ServiceException", "Cause": "router timeout"}},
    )

    result = HANDLERS["FireNoteSendIssue"](envelope, deps)

    assert deps.incidents.reasons == [
        (TENANT, "INC-000001", "fire alert: resident reminder send failed")
    ]
    assert result.workflow["send_issue_note"]["recorded"] is True


def test_fire_note_send_issue_preserves_verification_stage_on_reminder_failure() -> None:
    """H4: noting a reminder failure never changes the incident's current stage."""

    from dataclasses import replace

    base = _dependencies()
    incidents = IncidentRepository(clock=lambda: NOW)
    incidents.create(
        tenant_id=TENANT,
        shipment_id=BUILDING,
        reason="SMOKE_DETECTED",
        config_version=1,
        config_snapshot={"domain": "building_fire_alert", "version": 1},
        domain="building_fire_alert",
    )
    incidents.transition(
        TENANT,
        "INC-000001",
        from_state="OPEN",
        to_state="ALERTING",
    )
    incidents.transition(
        TENANT,
        "INC-000001",
        from_state="ALERTING",
        to_state="ROLL_CALL",
    )
    incidents.transition(
        TENANT,
        "INC-000001",
        from_state="ROLL_CALL",
        to_state="ASSESSING",
    )
    incidents.transition(
        TENANT,
        "INC-000001",
        from_state="ASSESSING",
        to_state="DISPATCHING",
    )
    incidents.transition(
        TENANT,
        "INC-000001",
        from_state="DISPATCHING",
        to_state="RESPONDING",
    )
    incidents.transition(
        TENANT,
        "INC-000001",
        from_state="RESPONDING",
        to_state="VERIFYING",
    )
    deps = replace(base, incidents=incidents)
    envelope = _envelope(
        "FireNoteSendIssue",
        roll_call={"reminder": {"status": "partial", "failed_count": 1, "results": []}},
    ).model_copy(update={"incident_state": "VERIFYING", "current_stage": "VERIFYING"})

    result = HANDLERS["FireNoteSendIssue"](envelope, deps)

    assert result.incident_state == "VERIFYING"
    assert result.current_stage == "VERIFYING"
    assert incidents.get(TENANT, "INC-000001").state == "VERIFYING"


def test_fire_record_failure_notes_failed_security_rollcall() -> None:
    """F3: a caught security-broadcast failure is recorded on the incident."""

    class _NotesRepo:
        def __init__(self, inner):
            self._inner = inner
            self.reasons = []

        def get(self, *a, **k):
            return self._inner.get(*a, **k)

        def transition(self, *a, **k):
            return self._inner.transition(*a, **k)

        def record_note(self, tenant_id, incident_id, reason):
            self.reasons.append((tenant_id, incident_id, reason))
            return True

    from dataclasses import replace

    base = _dependencies()
    deps = replace(base, incidents=_NotesRepo(base.incidents))
    envelope = _envelope(
        "FireRecordFailure",
        domain="building_fire_alert",
        incident_state="ROLL_CALL",
        last_completed_step="SendSecurityRollCall",
        roll_call={"security_send": {"status": "failed", "failed_count": 1}},
    )

    result = HANDLERS["FireRecordFailure"](envelope, deps)

    assert deps.incidents.reasons == [
        (TENANT, "INC-000001", "fire alert: security roll call send failed")
    ]
    assert result.workflow["failure"]["timeline_note_recorded"] is True


def test_fire_pack_registers_all_its_steps() -> None:
    assert {
        "FireOpen",
        "FireContext",
        "FireBroadcast",
        "FireAssess",
        "FireCoordinate",
        "FireAct",
        "FireVerify",
        "FireRecordAccounted",
        "FireBeginDisposition",
        "FireGenerateReport",
        "FireClose",
        "FireNoResponse",
        "FireRecordFailure",
        "FireEscalate",
        "FireCancel",
    } <= HANDLERS.keys()


def test_fire_incident_runs_detector_to_closed() -> None:
    dependencies = _dependencies()
    workflow = {
        "domain": "building_fire_alert",
        "trigger": {"metric": "smoke_alarm", "value": 1, "latitude": 17.46, "longitude": 78.41},
        "shipment": {"building_id": BUILDING},
    }

    # OPEN -> ALERTING
    result = HANDLERS["FireOpen"](_envelope("FireOpen", **workflow), dependencies)
    assert result.incident_state == "OPEN"

    result = HANDLERS["FireContext"](
        result.model_copy(update={"step": "FireContext"}), dependencies
    )
    assert result.incident_state == "ALERTING"
    assert result.workflow["context"]["resources"][0]["type"] == "assembly_point"

    # ALERTING -> ROLL_CALL
    result = HANDLERS["FireBroadcast"](
        result.model_copy(update={"step": "FireBroadcast"}), dependencies
    )
    assert result.incident_state == "ROLL_CALL"
    assert len(result.workflow["roll_call"]["recipients"]) == 2

    result = HANDLERS["FireAssess"](result.model_copy(update={"step": "FireAssess"}), dependencies)
    assert result.incident_state == "ASSESSING"
    assert result.workflow["assessment"]["recommended_assembly_point"] == "AP-1"
    assert result.workflow["assessment"]["recommended_fire_station"] == "FS-1"

    result = HANDLERS["FireCoordinate"](
        result.model_copy(update={"step": "FireCoordinate"}), dependencies
    )
    assert result.incident_state == "DISPATCHING"

    result = HANDLERS["FireAct"](result.model_copy(update={"step": "FireAct"}), dependencies)
    assert result.incident_state == "RESPONDING"

    # Everyone has replied, so verification reports accounted_for.
    roll_call = dict(result.workflow["roll_call"])
    roll_call["responses"] = {"C-1": {"intent": "im_safe"}, "C-2": {"intent": "im_safe"}}
    result = result.model_copy(update={"workflow": {**result.workflow, "roll_call": roll_call}})
    result = HANDLERS["FireVerify"](result.model_copy(update={"step": "FireVerify"}), dependencies)
    assert result.workflow["verification"]["accounted_for"] is True

    result = HANDLERS["FireRecordAccounted"](
        result.model_copy(update={"step": "FireRecordAccounted"}), dependencies
    )
    assert result.incident_state == "ACCOUNTED"

    result = HANDLERS["FireBeginDisposition"](
        result.model_copy(update={"step": "FireBeginDisposition"}), dependencies
    )
    assert result.incident_state == "AWAITING_DISPOSITION"

    result = HANDLERS["FireGenerateReport"](
        result.model_copy(update={"step": "FireGenerateReport"}), dependencies
    )
    assert "report" in result.workflow

    result = HANDLERS["FireClose"](result.model_copy(update={"step": "FireClose"}), dependencies)
    assert result.incident_state == "CLOSED"
    assert dependencies.incidents.get(TENANT, "INC-000001").state == "CLOSED"


def test_fire_incident_escalates_when_not_everyone_replies() -> None:
    dependencies = _dependencies()
    workflow = {
        "domain": "building_fire_alert",
        "trigger": {"metric": "smoke_alarm", "value": 1, "latitude": 17.46, "longitude": 78.41},
        "shipment": {"building_id": BUILDING},
    }
    result = HANDLERS["FireOpen"](_envelope("FireOpen", **workflow), dependencies)
    result = HANDLERS["FireContext"](
        result.model_copy(update={"step": "FireContext"}), dependencies
    )
    result = HANDLERS["FireBroadcast"](
        result.model_copy(update={"step": "FireBroadcast"}), dependencies
    )
    result = HANDLERS["FireAssess"](result.model_copy(update={"step": "FireAssess"}), dependencies)
    result = HANDLERS["FireCoordinate"](
        result.model_copy(update={"step": "FireCoordinate"}), dependencies
    )
    result = HANDLERS["FireAct"](result.model_copy(update={"step": "FireAct"}), dependencies)

    roll_call = dict(result.workflow["roll_call"])
    roll_call["responses"] = {"C-1": {"intent": "im_safe"}}  # C-2 silent
    result = result.model_copy(update={"workflow": {**result.workflow, "roll_call": roll_call}})
    result = HANDLERS["FireVerify"](result.model_copy(update={"step": "FireVerify"}), dependencies)
    assert result.workflow["verification"]["accounted_for"] is False

    escalated = HANDLERS["FireEscalate"](
        result.model_copy(update={"step": "FireEscalate"}), dependencies
    )
    assert escalated.incident_state == "ESCALATED"
    assert escalated.workflow["escalation"]["notify"] == "fire_brigade"


def test_fire_context_derives_the_building_name_from_the_entity() -> None:
    """B2: the fire context names the building from its row, not a literal."""

    dependencies = _dependencies()
    workflow = {
        "domain": "building_fire_alert",
        "trigger": {"metric": "smoke_alarm", "value": 1},
        "shipment": {"building_id": BUILDING, "building": "Meridian Tower"},
    }
    result = HANDLERS["FireOpen"](_envelope("FireOpen", **workflow), dependencies)
    result = HANDLERS["FireContext"](
        result.model_copy(update={"step": "FireContext"}), dependencies
    )

    assert result.workflow["context"]["building_name"] == "Meridian Tower"


def test_fire_context_falls_back_to_the_building_id() -> None:
    """B2: a building row with no name falls back to its id, never a literal."""

    dependencies = _dependencies()
    workflow = {
        "domain": "building_fire_alert",
        "trigger": {"metric": "smoke_alarm", "value": 1},
        "shipment": {"building_id": BUILDING},
    }
    result = HANDLERS["FireOpen"](_envelope("FireOpen", **workflow), dependencies)
    result = HANDLERS["FireContext"](
        result.model_copy(update={"step": "FireContext"}), dependencies
    )

    assert result.workflow["context"]["building_name"] == BUILDING


def test_fire_context_resolves_emergency_numbers_from_the_building_country() -> None:
    """K20 life-safety: the context carries the country's emergency numbers."""

    incidents = IncidentRepository(clock=lambda: NOW)
    incidents.create(
        tenant_id=TENANT,
        shipment_id=BUILDING,
        reason="SMOKE_DETECTED",
        config_version=1,
        config_snapshot={
            "domain": "building_fire_alert",
            "version": 1,
            "safety": {
                "emergency_numbers": {
                    "IN": {"emergency": "112", "fire": "101"},
                    "US": {"emergency": "911", "fire": "911"},
                }
            },
        },
        domain="building_fire_alert",
    )
    dependencies = StepDependencies(
        incidents=incidents,
        results=MemoryStepResultStore(clock=lambda: NOW),
        resources=_resources(),
        reports=_Reporter(),
        contacts=_Contacts([]),
        clock=lambda: NOW,
    )
    workflow = {
        "domain": "building_fire_alert",
        "trigger": {"metric": "smoke_alarm", "value": 1},
        "shipment": {"building_id": BUILDING, "building": "Meridian Tower", "country": "IN"},
    }
    result = HANDLERS["FireOpen"](_envelope("FireOpen", **workflow), dependencies)
    result = HANDLERS["FireContext"](
        result.model_copy(update={"step": "FireContext"}), dependencies
    )

    safety = result.workflow["context"]["safety"]
    assert safety["emergency"] == "112" and safety["fire"] == "101"
    assert safety["country"] == "IN" and safety["has_numbers"] is True


def test_fire_context_uses_a_no_number_phrase_for_a_missing_country() -> None:
    """M2: a country with no entry never gets another country's number.

    ``ZZ`` is not ``IN``, so the context must not carry ``101``. It carries the
    no-number phrase instead, and ``has_numbers`` is false.
    """

    incidents = IncidentRepository(clock=lambda: NOW)
    incidents.create(
        tenant_id=TENANT,
        shipment_id=BUILDING,
        reason="SMOKE_DETECTED",
        config_version=1,
        config_snapshot={
            "domain": "building_fire_alert",
            "version": 1,
            "safety": {"emergency_numbers": {"IN": {"emergency": "112", "fire": "101"}}},
        },
        domain="building_fire_alert",
    )
    dependencies = StepDependencies(
        incidents=incidents,
        results=MemoryStepResultStore(clock=lambda: NOW),
        resources=_resources(),
        reports=_Reporter(),
        contacts=_Contacts([]),
        clock=lambda: NOW,
    )
    workflow = {
        "domain": "building_fire_alert",
        "trigger": {"metric": "smoke_alarm", "value": 1},
        "shipment": {"building_id": BUILDING, "country": "GB"},
    }
    result = HANDLERS["FireOpen"](_envelope("FireOpen", **workflow), dependencies)
    result = HANDLERS["FireContext"](
        result.model_copy(update={"step": "FireContext"}), dependencies
    )

    safety = result.workflow["context"]["safety"]
    assert safety["has_numbers"] is False
    assert safety["emergency"] == "your local emergency number"
    assert "101" not in safety["emergency"]
    assert "101" not in safety["fire"]


def test_fire_broadcast_uses_no_number_message_when_country_uncovered() -> None:
    dependencies = _dependencies()
    workflow = {
        "domain": "building_fire_alert",
        "trigger": {"metric": "smoke_alarm", "value": 1},
        "shipment": {"building_id": BUILDING, "country": "GB"},
    }
    opened = HANDLERS["FireOpen"](_envelope("FireOpen", **workflow), dependencies)
    contextual = HANDLERS["FireContext"](
        opened.model_copy(update={"step": "FireContext"}), dependencies
    )
    broadcast = HANDLERS["FireBroadcast"](
        contextual.model_copy(update={"step": "FireBroadcast"}), dependencies
    )
    assert broadcast.workflow["roll_call"]["message"] == "resident_alert_no_numbers"


def test_a_later_help_reply_escalates_the_roll_call() -> None:
    """B1: a resident who first said safe then asks for help ends as help."""

    dependencies = _dependencies()
    workflow = {
        "domain": "building_fire_alert",
        "trigger": {"metric": "smoke_alarm", "value": 1, "latitude": 17.46, "longitude": 78.41},
        "shipment": {"building_id": BUILDING},
    }
    result = HANDLERS["FireOpen"](_envelope("FireOpen", **workflow), dependencies)
    for step in (
        "FireContext",
        "FireBroadcast",
        "FireAssess",
        "FireCoordinate",
        "FireAct",
    ):
        result = HANDLERS[step](result.model_copy(update={"step": step}), dependencies)

    # C-1 first replies safe, then help; C-2 is safe. The later help wins.
    roll_call = dict(result.workflow["roll_call"])
    roll_call["responses"] = {
        "C-1": {"intent": "need_help"},
        "C-2": {"intent": "im_safe"},
    }
    result = result.model_copy(update={"workflow": {**result.workflow, "roll_call": roll_call}})
    result = HANDLERS["FireVerify"](result.model_copy(update={"step": "FireVerify"}), dependencies)

    verification = result.workflow["verification"]
    assert verification["accounted_for"] is True
    assert verification["needs_help"] is True
    assert verification["help_count"] == 1


def test_an_earlier_help_survives_a_later_safe_reply() -> None:
    """S1: a HELP stays on the desk until a person clears it.

    C-1 asks for help, then later says safe. The current response is "safe"
    (accounted for) but the help is still in the history, so ``needs_help`` and
    ``help_count`` keep it.
    """

    dependencies = _dependencies()
    workflow = {
        "domain": "building_fire_alert",
        "trigger": {"metric": "smoke_alarm", "value": 1, "latitude": 17.46, "longitude": 78.41},
        "shipment": {"building_id": BUILDING},
    }
    result = HANDLERS["FireOpen"](_envelope("FireOpen", **workflow), dependencies)
    for step in (
        "FireContext",
        "FireBroadcast",
        "FireAssess",
        "FireCoordinate",
        "FireAct",
    ):
        result = HANDLERS[step](result.model_copy(update={"step": step}), dependencies)

    roll_call = dict(result.workflow["roll_call"])
    # The current response is safe; the history keeps the earlier help.
    roll_call["responses"] = {
        "C-1": {"intent": "im_safe"},
        "C-2": {"intent": "im_safe"},
    }
    roll_call["history"] = [
        {"recipient_id": "C-1", "intent": "need_help"},
        {"recipient_id": "C-1", "intent": "im_safe"},
        {"recipient_id": "C-2", "intent": "im_safe"},
    ]
    result = result.model_copy(update={"workflow": {**result.workflow, "roll_call": roll_call}})
    result = HANDLERS["FireVerify"](result.model_copy(update={"step": "FireVerify"}), dependencies)

    verification = result.workflow["verification"]
    assert verification["accounted_for"] is True
    assert verification["needs_help"] is True
    assert verification["help_count"] == 1


def test_help_count_deduplicates_current_reply_and_history() -> None:
    """N2: a durable HELP is present in both responses and history."""

    responses = {
        "C-1": {"intent": "need_help"},
        "C-2": {"intent": "im_safe"},
    }
    history = [
        {"recipient_id": "C-1", "intent": "need_help"},
        {"recipient_id": "C-2", "intent": "im_safe"},
    ]
    assert _help_count(responses, history) == 1


def test_help_count_counts_distinct_residents_from_history() -> None:
    responses = {"C-1": {"intent": "im_safe"}, "C-2": {"intent": "im_safe"}}
    history = [
        {"recipient_id": "C-1", "intent": "need_help"},
        {"recipient_id": "C-1", "intent": "need_help"},
        {"recipient_id": "C-2", "intent": "need_help"},
    ]
    assert _help_count(responses, history) == 2


def test_later_safe_keeps_the_help_counted_once() -> None:
    responses = {"C-1": {"intent": "im_safe"}}
    history = [
        {"recipient_id": "C-1", "intent": "need_help"},
        {"recipient_id": "C-1", "intent": "im_safe"},
    ]
    assert _help_count(responses, history) == 1


def test_security_pending_label_is_capped_for_meta_parameters() -> None:
    names = [f"Resident {index:03d} with a long display name" for index in range(1000)]
    label = _bounded_pending_label(names)
    assert len(label) <= 200
    assert label.endswith("more")


def test_fire_no_response_names_the_residents_still_pending() -> None:
    """The no-reply notice tells security which residents are unaccounted for."""

    dependencies = _dependencies()
    workflow = {
        "domain": "building_fire_alert",
        "trigger": {"metric": "smoke_alarm", "value": 1, "latitude": 17.46, "longitude": 78.41},
        "shipment": {"building_id": BUILDING},
    }
    result = HANDLERS["FireOpen"](_envelope("FireOpen", **workflow), dependencies)
    for step in (
        "FireContext",
        "FireBroadcast",
        "FireAssess",
        "FireCoordinate",
        "FireAct",
    ):
        result = HANDLERS[step](result.model_copy(update={"step": step}), dependencies)

    roll_call = dict(result.workflow["roll_call"])
    roll_call["responses"] = {"C-1": {"intent": "im_safe"}}  # C-2 silent
    result = result.model_copy(update={"workflow": {**result.workflow, "roll_call": roll_call}})

    expired = HANDLERS["FireNoResponse"](
        result.model_copy(update={"step": "FireNoResponse"}), dependencies
    )

    assert expired.workflow["no_response"]["pending"] == "C-2"


def test_fire_broadcast_prepares_a_security_roll_call() -> None:
    """K29: the broadcast also prepares the security roll call and its reply block."""

    from oerf.platform.channels.broadcast import MemoryRollCallStore

    deps = _dependencies(
        {
            "domain": "building_fire_alert",
            "version": 1,
            "closure": {
                "accounted_for_role": "security",
                "dispositions": ["safe"],
                "security_role": "security",
                "security_rollcall_message": "security_rollcall",
                "security_ack_message": "security_ack",
                "security_help_message": "security_help",
            },
        },
        contacts=[
            {"tenant_id": TENANT, "contact_id": "C-1", "role": "resident"},
            {"tenant_id": TENANT, "contact_id": "C-T3-SEC", "role": "security"},
        ],
        roll_calls=MemoryRollCallStore(),
    )
    workflow = {
        "domain": "building_fire_alert",
        "trigger": {"metric": "smoke_alarm", "value": 1},
        "shipment": {"building_id": BUILDING},
    }
    result = HANDLERS["FireOpen"](_envelope("FireOpen", **workflow), deps)
    result = HANDLERS["FireContext"](result.model_copy(update={"step": "FireContext"}), deps)
    result = HANDLERS["FireBroadcast"](result.model_copy(update={"step": "FireBroadcast"}), deps)

    roll_call = result.workflow["roll_call"]
    assert [row["recipient_id"] for row in roll_call["security_recipients"]] == ["C-T3-SEC"]
    assert roll_call["security_reply"]["kind"] == "security"
    assert roll_call["security_reply"]["answer_role"] == "security"
    assert roll_call["security_message"] == "security_rollcall"
    security_state = deps.roll_calls.get(TENANT, "INC-000001", "security-roll-call")
    assert security_state is not None
    assert security_state.recipients == ("C-T3-SEC",)
    # The resident roll call remains its own aggregate.
    assert [row["recipient_id"] for row in roll_call["recipients"]] == ["C-1"]


def test_roll_call_recipients_carry_a_human_label() -> None:
    """The security notice names the resident, not the raw contact id."""

    dependencies = _dependencies()
    workflow = {
        "domain": "building_fire_alert",
        "trigger": {"metric": "smoke_alarm", "value": 1},
        "shipment": {"building_id": BUILDING},
    }
    result = HANDLERS["FireOpen"](_envelope("FireOpen", **workflow), dependencies)
    result = HANDLERS["FireContext"](
        result.model_copy(update={"step": "FireContext"}), dependencies
    )
    result = HANDLERS["FireBroadcast"](
        result.model_copy(update={"step": "FireBroadcast"}), dependencies
    )

    recipients = result.workflow["roll_call"]["recipients"]
    assert [row["label"] for row in recipients] == ["C-1", "C-2"]


class _MutableClock:
    def __init__(self, start: datetime) -> None:
        self.current = start

    def __call__(self) -> datetime:
        return self.current


def _broadcast_with_store(clock: _MutableClock):
    from oerf.platform.channels.roll_call_store import DynamoRollCallStore
    from tests.unit.support.fake_dynamo import FakeDynamoClient

    store = DynamoRollCallStore(FakeDynamoClient(), "incident", clock=clock)
    dependencies = _dependencies(
        {
            "domain": "building_fire_alert",
            "version": 1,
            "safety": {"emergency_numbers": {"IN": {"emergency": "112", "fire": "101"}}},
        },
        clock=clock,
        roll_calls=store,
    )
    workflow = {
        "domain": "building_fire_alert",
        "trigger": {"metric": "smoke_alarm", "value": 1},
        "shipment": {"building_id": BUILDING, "country": "IN"},
    }
    result = HANDLERS["FireOpen"](_envelope("FireOpen", **workflow), dependencies)
    for step in ("FireContext", "FireBroadcast", "FireAssess", "FireCoordinate", "FireAct"):
        result = HANDLERS[step](result.model_copy(update={"step": step}), dependencies)
    return result, dependencies, store


def test_fire_verify_marks_reminders_due_for_pending_residents() -> None:
    """K30: after the reminder rung, a silent resident is a reminder target."""

    clock = _MutableClock(NOW)
    result, dependencies, store = _broadcast_with_store(clock)

    # C-1 replies safe; C-2 stays silent.
    store.record_response(TENANT, "INC-000001", "roll-call", "C-1", {"intent": "im_safe"})

    advertised = result.model_copy(update={"step": "FireVerify"})
    early = HANDLERS["FireVerify"](advertised, dependencies)
    # No deadline passed and before the reminder due time: nothing due yet.
    assert early.workflow["verification"]["reminders_due"] is False

    clock.current = clock.current + timedelta(seconds=70)
    later = HANDLERS["FireVerify"](result.model_copy(update={"step": "FireVerify"}), dependencies)
    assert later.workflow["verification"]["reminders_due"] is True
    targets = later.workflow["verification"]["reminder_targets"]
    assert [row["recipient_id"] for row in targets] == ["C-2"]
    assert later.workflow["verification"]["reminder_message"] == "resident_reminder"


def test_fire_reminder_not_repeated_once_sent() -> None:
    """K30: the reminder is sent once; a second verify does not re-target."""

    clock = _MutableClock(NOW)
    result, dependencies, store = _broadcast_with_store(clock)
    store.record_response(TENANT, "INC-000001", "roll-call", "C-1", {"intent": "im_safe"})
    clock.current = clock.current + timedelta(seconds=70)

    first = HANDLERS["FireVerify"](result.model_copy(update={"step": "FireVerify"}), dependencies)
    assert first.workflow["verification"]["reminders_due"] is True

    second = HANDLERS["FireVerify"](result.model_copy(update={"step": "FireVerify"}), dependencies)
    assert second.workflow["verification"]["reminders_due"] is False


def test_fire_reminder_uses_no_number_variant_when_country_uncovered() -> None:
    """K30/S-c: an uncovered-country building reminds with the no-number copy."""

    clock = _MutableClock(NOW)
    from oerf.platform.channels.roll_call_store import DynamoRollCallStore
    from tests.unit.support.fake_dynamo import FakeDynamoClient

    store = DynamoRollCallStore(FakeDynamoClient(), "incident", clock=clock)
    dependencies = _dependencies(clock=clock, roll_calls=store)
    workflow = {
        "domain": "building_fire_alert",
        "trigger": {"metric": "smoke_alarm", "value": 1},
        "shipment": {"building_id": BUILDING, "country": "GB"},
    }
    result = HANDLERS["FireOpen"](_envelope("FireOpen", **workflow), dependencies)
    for step in ("FireContext", "FireBroadcast", "FireAssess", "FireCoordinate", "FireAct"):
        result = HANDLERS[step](result.model_copy(update={"step": step}), dependencies)

    assert result.workflow["roll_call"]["message"] == "resident_alert_no_numbers"
    assert result.workflow["roll_call"]["reminder_message"] == "resident_reminder_no_numbers"


def test_fire_verify_does_not_remind_once_accounted() -> None:
    """K30: an accounted roll call owes no reminder."""

    clock = _MutableClock(NOW)
    result, dependencies, store = _broadcast_with_store(clock)
    for contact in ("C-1", "C-2"):
        store.record_response(TENANT, "INC-000001", "roll-call", contact, {"intent": "im_safe"})
    clock.current = clock.current + timedelta(seconds=70)

    verified = HANDLERS["FireVerify"](
        result.model_copy(update={"step": "FireVerify"}), dependencies
    )
    assert verified.workflow["verification"]["accounted_for"] is True
    assert verified.workflow["verification"]["reminders_due"] is False
