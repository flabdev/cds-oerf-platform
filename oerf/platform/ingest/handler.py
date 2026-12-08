"""EventBridge temperature ingestion for cold-chain incidents.

The device registry is authoritative for tenant/shipment identity. The
EventBridge ``detail`` is validated against it, then tenant configuration,
debounce, trigger evaluation, incident locking, and execution start run through
injected ports. No AWS client is created at import time.

This module is the deployed ``oerf-ingest`` entry point
(``oerf.platform.ingest.handler.handler``). The compute stack already wires the
EventBridge rule for ``sim.reefer`` / ``TemperatureReading``, the dead-letter
queue, ``states:StartExecution`` on the cold-chain state machine, and the
environment below. Ingest state is kept on the incident table. The tenant
table is read for configuration, and one ``UpdateItem`` allocates the next
incident id (``TENANT#{tid}`` / ``COUNTER#INCIDENT``). Routing access is
read-only.
While the shipment lock is present, each accepted reading is one ``READ#``
row, written by ``IncidentStore.record_reading``.

DynamoDB TTL is enabled on the incident and routing tables for ``expires_at``
rows. Ingest dedupe and debounce rows expire from the incident table; the
platform and tenant tables intentionally have no TTL (tenant ``SBXSESSION`` rows
remain queryable after their nominal expiry). See ``docs/interfaces.md`` section
6.1 for the retention contract. Device rows are written by
``oerf.platform.channels.devices.register_device``. Ingest only reads them and
still drops an unknown device.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

import boto3
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from oerf.platform.incidents.debounce import DebounceStore, observe
from oerf.platform.incidents.dynamo import DynamoIncidentStore
from oerf.platform.incidents.repository import IncidentStore
from oerf.platform.ingest.signals import (
    COLD_CHAIN_TEMPERATURE,
    SignalDefinition,
    signal_for_event,
)
from oerf.platform.observability.logging import emit_count, get_logger, log
from oerf.platform.rules.trigger import (
    TemperatureEvent,
    breach_reason,
    evaluate_measurement_trigger,
    evaluate_trigger,
)
from oerf.platform.storage.dynamo import is_conditional_failure, iso_z, key, n, text
from oerf.platform.tenancy.config_resolver import (
    FileConfigRepository,
    ResolvedConfig,
    get_config,
)
from oerf.platform.tenancy.dynamo_config import DynamoConfigRepository
from oerf.platform.tenancy.published import version_pins
from oerf.platform.tenancy.registry import (
    DeviceBinding,
    DomainResolutionError,
    TenantDomains,
    resolve_domain,
)

logger = get_logger(__name__)
logger.setLevel(logging.INFO)

SOURCE = COLD_CHAIN_TEMPERATURE.source
DETAIL_TYPE = COLD_CHAIN_TEMPERATURE.detail_type
EVENT_RETENTION_SECONDS = 7 * 24 * 60 * 60
_EXECUTION_NAME = re.compile(r"[^A-Za-z0-9_-]")
_EXECUTION_NAME_LIMIT = 80


class Reading(BaseModel):
    """Validated EventBridge Detail; tenant and shipment are untrusted claims."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tenant_id: str | None = None
    shipment_id: str | None = None
    device_id: str = Field(min_length=1)
    ts: datetime
    temperature_c: float
    lat: float | None = None
    lon: float | None = None
    seq: int = Field(ge=0)

    @field_validator("device_id")
    @classmethod
    def _required_device_id(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("device_id must be non-empty")
        return normalized

    @field_validator("temperature_c", "lat", "lon")
    @classmethod
    def _finite_number(cls, value: float | None) -> float | None:
        if value is not None and not (-1e9 < value < 1e9):
            raise ValueError("numeric reading fields must be finite")
        return value


class DeviceResolver(Protocol):
    def resolve(self, device_id: str) -> tuple[str, str] | None:
        """Return trusted ``(tenant_id, shipment_id)`` for one registered device."""


class ShipmentReader(Protocol):
    def get(self, tenant_id: str, shipment_id: str) -> dict[str, Any] | None:
        """Load one tenant-scoped shipment record."""


class ConfigReader(Protocol):
    def get(self, tenant_id: str, domain: str) -> ResolvedConfig:
        """Resolve current tenant configuration."""


class ReadingDedupe(Protocol):
    def register(self, event_id: str, *, now: datetime) -> bool:
        """Return true for a new event, false for a still-retained duplicate."""

    def forget(self, event_id: str) -> None:
        """Release a newly inserted event id when processing fails."""


class ExecutionStarter(Protocol):
    def start(self, *, name: str, input: dict[str, Any]) -> str:
        """Start one named execution; an already-running name is idempotent."""


@dataclass(frozen=True)
class IngestDependencies:
    devices: DeviceResolver
    shipments: ShipmentReader
    configs: ConfigReader
    debounce: DebounceStore
    incidents: IncidentStore
    dedupe: ReadingDedupe
    executions: ExecutionStarter
    state_machine_arn: str
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)


class DynamoDeviceResolver:
    """Resolve a device from the trusted ``DEVICE#{id}`` routing row."""

    def __init__(self, client: Any, routing_table: str) -> None:
        self._client = client
        self._table = routing_table

    def resolve(self, device_id: str) -> tuple[str, str] | None:
        item = self._item(device_id)
        if not item:
            return None
        return text(item["tenant_id"]), text(item["shipment_id"])

    def load(self, device_id: str) -> DeviceBinding | None:
        """The device row, including domain and subject when they are stored."""

        item = self._item(device_id)
        if not item:
            return None
        return DeviceBinding(
            tenant_id=text(item["tenant_id"]),
            shipment_id=_optional_text(item, "shipment_id"),
            domain=_optional_text(item, "domain"),
            subject_type=_optional_text(item, "subject_type"),
            subject_id=_optional_text(item, "subject_id"),
        )

    def _item(self, device_id: str) -> dict[str, Any] | None:
        loaded = self._client.get_item(
            TableName=self._table,
            Key=key(f"DEVICE#{device_id}", "META"),
        )
        item = loaded.get("Item")
        return item if item else None


class DynamoShipmentReader:
    """Tenant-scoped shipment lookup in the tenant table."""

    def __init__(self, client: Any, tenant_table: str) -> None:
        self._client = client
        self._table = tenant_table

    def get(self, tenant_id: str, shipment_id: str) -> dict[str, Any] | None:
        loaded = self._client.get_item(
            TableName=self._table,
            Key=key(f"TENANT#{tenant_id}", f"SHIPMENT#{shipment_id}"),
        )
        item = loaded.get("Item")
        if not item:
            return None
        return {name: _attribute(value) for name, value in item.items() if name not in {"pk", "sk"}}


class DynamoReadingDedupe:
    """Conditional event dedupe rows on the platform table."""

    def __init__(self, client: Any, table_name: str) -> None:
        self._client = client
        self._table = table_name

    def register(self, event_id: str, *, now: datetime) -> bool:
        expires_at = int(now.timestamp()) + EVENT_RETENTION_SECONDS
        try:
            self._client.put_item(
                TableName=self._table,
                Item={
                    **key(f"INGEST#{event_id}", "META"),
                    "expires_at": n(expires_at),
                },
                ConditionExpression="attribute_not_exists(#pk) OR #expires_at <= :now",
                ExpressionAttributeNames={"#pk": "pk", "#expires_at": "expires_at"},
                ExpressionAttributeValues={":now": n(int(now.timestamp()))},
            )
        except Exception as exc:
            if is_conditional_failure(exc):
                return False
            raise
        return True

    def forget(self, event_id: str) -> None:
        self._client.delete_item(
            TableName=self._table,
            Key=key(f"INGEST#{event_id}", "META"),
        )


class StepFunctionsStarter:
    """Named Standard execution adapter; handles already-started retries.

    Holds one ARN per domain (``STATE_MACHINE_ARNS``) plus a default. A domain
    with its own machine (the building fire alert pack) starts that machine; any
    other domain uses the default, which is the cold-chain machine.
    """

    def __init__(
        self,
        client: Any,
        state_machine_arn: str,
        *,
        state_machine_arns: dict[str, str] | None = None,
    ) -> None:
        self._client = client
        self._arn = state_machine_arn
        self._arns = dict(state_machine_arns or {})

    def arn_for(self, domain: str | None) -> str:
        return self._arns.get((domain or "").strip(), self._arn)

    def start(self, *, name: str, input: dict[str, Any], domain: str | None = None) -> str:
        try:
            response = self._client.start_execution(
                stateMachineArn=self.arn_for(domain),
                name=name,
                input=json.dumps(input, separators=(",", ":"), sort_keys=True),
            )
            return str(response["executionArn"])
        except Exception as exc:
            if not _execution_conflict(exc):
                raise
            return ""


def handler(
    event: dict[str, Any],
    context: Any,
    *,
    dependencies: IngestDependencies | None = None,
) -> dict[str, Any]:
    """Process one EventBridge reading; malformed/unknown input is safely ignored."""
    del context
    event_id = _event_identity(event)
    signal = signal_for_event(event.get("source"), event.get("detail-type"))
    if signal is None:
        return {"status": "ignored", "reason": "unsupported_event"}
    if signal != COLD_CHAIN_TEMPERATURE:
        return _handle_generic_event(event, signal, event_id, dependencies)
    try:
        reading = Reading.model_validate(event.get("detail"))
        measurement = signal.normalize(event.get("detail"))
    except (ValidationError, TypeError, ValueError):
        log(
            logger,
            logging.INFO,
            f"Ignoring malformed temperature reading event_id={event_id}",
            outcome="ignored",
            count=1,
        )
        return {"status": "ignored", "reason": "invalid_reading"}

    ports = dependencies or build_dependencies()
    now = ports.clock()
    if not ports.dedupe.register(event_id, now=now):
        return {"status": "duplicate", "event_id": event_id}

    try:
        trusted = ports.devices.resolve(reading.device_id)
        if trusted is None:
            return {"status": "ignored", "reason": "unknown_device", "event_id": event_id}
        tenant_id, shipment_id = trusted
        if not tenant_id.strip() or not shipment_id.strip():
            return {"status": "ignored", "reason": "invalid_device_registry", "event_id": event_id}
        if reading.tenant_id is not None and reading.tenant_id != tenant_id:
            return {"status": "ignored", "reason": "tenant_mismatch", "event_id": event_id}
        if reading.shipment_id is not None and reading.shipment_id != shipment_id:
            return {"status": "ignored", "reason": "shipment_mismatch", "event_id": event_id}

        binding = _device_binding(ports.devices, reading.device_id, tenant_id, shipment_id)
        try:
            domain = resolve_domain(_tenant_domains(ports, tenant_id), binding)
        except DomainResolutionError:
            emit_count("UnresolvableDomain", tenant_id=tenant_id)
            return {"status": "ignored", "reason": "unresolvable_domain", "event_id": event_id}

        shipment = ports.shipments.get(tenant_id, shipment_id)
        if shipment is None:
            return {"status": "ignored", "reason": "unknown_shipment", "event_id": event_id}
        profile_id = str(
            shipment.get("product_profile") or shipment.get("product_profile_id") or ""
        )
        if not profile_id:
            return {"status": "ignored", "reason": "shipment_missing_profile", "event_id": event_id}

        config = ports.configs.get(tenant_id, domain)
        reading_event = TemperatureEvent(
            tenant_id=tenant_id,
            shipment_id=shipment_id,
            temperature_c=reading.temperature_c,
            timestamp=reading.ts.isoformat(),
        )
        reason = breach_reason(reading_event, config, profile_id=profile_id)
        snapshot = {
            "event_id": event_id,
            "timestamp": iso_z(reading.ts),
            "temperature_c": reading.temperature_c,
            "sequence": reading.seq,
            "measurement": measurement.model_dump(mode="json"),
        }
        streak = observe(
            ports.debounce,
            tenant_id=tenant_id,
            shipment_id=shipment_id,
            device_id=reading.device_id,
            in_breach=reason is not None,
            reading=snapshot if reason is not None else None,
        )
        decision = evaluate_trigger(
            reading_event,
            config,
            profile_id=profile_id,
            consecutive_breaches=max(1, streak),
        )
        if not decision.triggered:
            _record_reading(ports, tenant_id, shipment_id, reading, event_id, measurement)
            return {
                "status": "accepted",
                "reason": "debouncing" if streak else "within_range",
                "consecutive_breaches": streak,
                "event_id": event_id,
            }

        incident = ports.incidents.create(
            tenant_id=tenant_id,
            shipment_id=shipment_id,
            reason=decision.reason or "TEMPERATURE_EXCURSION",
            config_version=config.version,
            config_snapshot=config.model_dump(mode="json"),
            product_profile_id=profile_id,
            domain=domain,
        )
        first = ports.debounce.first_reading(
            tenant_id=tenant_id,
            shipment_id=shipment_id,
            device_id=reading.device_id,
        )
        if first is not None and first.get("event_id") != event_id:
            ports.incidents.record_reading(
                tenant_id,
                shipment_id,
                event_id=str(first["event_id"]),
                timestamp=str(first["timestamp"]),
                temperature_c=float(first["temperature_c"]),
                sequence=int(first["sequence"]),
                measurement=first.get("measurement")
                or COLD_CHAIN_TEMPERATURE.normalize(
                    {"temperature_c": first["temperature_c"], "ts": first["timestamp"]}
                ),
            )
        _record_reading(ports, tenant_id, shipment_id, reading, event_id, measurement)
        execution_name = _execution_name(tenant_id, incident.incident_id)
        if ports.incidents.get(tenant_id, incident.incident_id).state != "OPEN":
            return {
                "status": "already_open",
                "event_id": event_id,
                "tenant_id": tenant_id,
                "shipment_id": shipment_id,
                "incident_id": incident.incident_id,
            }
        execution_arn = ports.executions.start(
            name=execution_name,
            domain=domain,
            input={
                "step": "OPEN",
                "tenant_id": tenant_id,
                "incident_id": incident.incident_id,
                "shipment_id": shipment_id,
                "context": {},
                "workflow": {
                    "domain": domain,
                    "trigger": {
                        "device_id": reading.device_id,
                        "timestamp": reading.ts.isoformat(),
                        "temperature_c": reading.temperature_c,
                        "latitude": reading.lat,
                        "longitude": reading.lon,
                        "sequence": reading.seq,
                        "reason": decision.reason,
                    },
                    "shipment": _shipment_for_execution(shipment),
                    "config_version": config.version,
                    "config_snapshot": config.model_dump(mode="json"),
                    "published_versions": _published_versions(tenant_id, config.version),
                },
            },
        )
        log(
            logger,
            logging.INFO,
            (
                "Started cold-chain execution"
                f" tenant={tenant_id}"
                f" shipment={shipment_id}"
                f" incident={incident.incident_id}"
            ),
            tenant_id=tenant_id,
            incident_id=incident.incident_id,
            outcome="started",
        )
        return {
            "status": "triggered",
            "event_id": event_id,
            "tenant_id": tenant_id,
            "shipment_id": shipment_id,
            "incident_id": incident.incident_id,
            "execution_arn": execution_arn or None,
        }
    except Exception:
        ports.dedupe.forget(event_id)
        raise


def _handle_generic_event(
    event: dict[str, Any],
    signal: SignalDefinition,
    event_id: str,
    dependencies: IngestDependencies | None,
) -> dict[str, Any]:
    """Ingest a generic scalar signal for a shipment-bound device."""
    detail = event.get("detail")
    try:
        measurement = signal.normalize(detail)
        if not isinstance(detail, dict):
            raise ValueError("detail must be an object")
        device_id = detail.get("device_id")
        sequence = detail.get("seq", 0)
        if not isinstance(device_id, str) or not device_id.strip():
            raise ValueError("device_id is required")
        if not isinstance(sequence, int) or isinstance(sequence, bool) or sequence < 0:
            raise ValueError("seq must be a non-negative integer")
    except (ValidationError, TypeError, ValueError):
        return {"status": "ignored", "reason": "invalid_reading"}

    ports = dependencies or build_dependencies()
    if not ports.dedupe.register(event_id, now=ports.clock()):
        return {"status": "duplicate", "event_id": event_id}
    try:
        trusted = ports.devices.resolve(device_id)
        if trusted is None:
            return {"status": "ignored", "reason": "unknown_device", "event_id": event_id}
        tenant_id, shipment_id = trusted
        if not tenant_id.strip() or not shipment_id.strip():
            return {"status": "ignored", "reason": "invalid_device_registry", "event_id": event_id}
        if detail.get("tenant_id") not in (None, tenant_id):
            return {"status": "ignored", "reason": "tenant_mismatch", "event_id": event_id}
        if detail.get("shipment_id") not in (None, shipment_id):
            return {"status": "ignored", "reason": "shipment_mismatch", "event_id": event_id}
        binding = _device_binding(ports.devices, device_id, tenant_id, shipment_id)
        try:
            domain = resolve_domain(_tenant_domains(ports, tenant_id), binding)
        except DomainResolutionError:
            emit_count("UnresolvableDomain", tenant_id=tenant_id)
            return {"status": "ignored", "reason": "unresolvable_domain", "event_id": event_id}
        shipment = ports.shipments.get(tenant_id, shipment_id)
        if shipment is None:
            return {"status": "ignored", "reason": "unknown_shipment", "event_id": event_id}
        config = ports.configs.get(tenant_id, domain)
        generic_trigger = next(
            (item for item in config.generic_triggers if item.metric == measurement.metric), None
        )
        if generic_trigger is None:
            return {"status": "ignored", "reason": "unconfigured_metric", "event_id": event_id}
        reason = evaluate_measurement_trigger(
            measurement.value, config, metric=measurement.metric,
            consecutive_breaches=generic_trigger.debounce_readings,
        )
        breach = reason is not None
        reading = {
            "event_id": event_id,
            "timestamp": iso_z(measurement.time),
            "temperature_c": measurement.value,
            "sequence": sequence,
            "measurement": measurement.model_dump(mode="json"),
        }
        streak = observe(
            ports.debounce, tenant_id=tenant_id, shipment_id=shipment_id,
            device_id=f"{device_id}:{measurement.metric}", in_breach=breach,
            reading=reading if breach else None,
            window_seconds=generic_trigger.window_seconds,
        )
        reason = evaluate_measurement_trigger(
            measurement.value, config, metric=measurement.metric,
            consecutive_breaches=max(1, streak),
        )
        if reason is None:
            return {"status": "accepted", "reason": "debouncing" if streak else "within_range",
                    "consecutive_breaches": streak, "event_id": event_id}
        incident = ports.incidents.create(
            tenant_id=tenant_id, shipment_id=shipment_id, reason=reason,
            config_version=config.version,
            config_snapshot=config.model_dump(mode="json"),
            domain=domain,
        )
        first = ports.debounce.first_reading(
            tenant_id=tenant_id,
            shipment_id=shipment_id,
            device_id=f"{device_id}:{measurement.metric}",
        )
        if first is not None and first.get("event_id") != event_id and first.get("measurement"):
            ports.incidents.record_reading(
                tenant_id,
                shipment_id,
                event_id=str(first["event_id"]),
                timestamp=str(first["timestamp"]),
                temperature_c=float(first["temperature_c"]),
                sequence=int(first["sequence"]),
                measurement=first["measurement"],
            )
        ports.incidents.record_reading(
            tenant_id, shipment_id, event_id=event_id, timestamp=iso_z(measurement.time),
            temperature_c=measurement.value, sequence=sequence, measurement=measurement,
        )
        if ports.incidents.get(tenant_id, incident.incident_id).state != "OPEN":
            return {"status": "already_open", "event_id": event_id, "tenant_id": tenant_id,
                    "shipment_id": shipment_id, "incident_id": incident.incident_id}
        trigger_payload = {
            "device_id": device_id, "timestamp": measurement.time.isoformat(),
            "metric": measurement.metric, "value": measurement.value, "unit": measurement.unit,
            "location": measurement.location, "sequence": sequence, "reason": reason,
        }
        execution_arn = ports.executions.start(
            name=_execution_name(tenant_id, incident.incident_id),
            domain=domain,
            input={"step": "OPEN", "tenant_id": tenant_id, "incident_id": incident.incident_id,
                   "shipment_id": shipment_id, "context": {}, "workflow": {
                       "domain": domain, "trigger": trigger_payload,
                       "shipment": _shipment_for_execution(shipment),
                       "config_version": config.version,
                       "config_snapshot": config.model_dump(mode="json"),
                       "published_versions": _published_versions(tenant_id, config.version),
                   }},
        )
        return {"status": "triggered", "event_id": event_id, "tenant_id": tenant_id,
                "shipment_id": shipment_id, "incident_id": incident.incident_id,
                "execution_arn": execution_arn or None}
    except Exception:
        ports.dedupe.forget(event_id)
        raise


def build_dependencies() -> IngestDependencies:
    """Build lazy AWS ports from the deployed ``oerf-ingest`` environment.

    The compute stack sets ``INCIDENT_TABLE_NAME``, ``TENANT_TABLE_NAME``,
    ``ROUTING_TABLE_NAME``, ``EVENT_BUS_NAME``, ``STATE_MACHINE_ARN`` and
    ``LOG_LEVEL``. Event identity, debounce streaks and the shipment lock all
    live on the incident table, which is the only table this role writes;
    ``EVENT_BUS_NAME`` is read by publishers, not by this handler.
    """
    incident_table = os.environ.get("INCIDENT_TABLE_NAME", "")
    tenant_table = os.environ.get("TENANT_TABLE_NAME", "")
    routing_table = os.environ.get("ROUTING_TABLE_NAME", "")
    state_machine_arn = os.environ.get("STATE_MACHINE_ARN", "")
    state_machine_arns = _domain_state_machine_arns(os.environ.get("STATE_MACHINE_ARNS", ""))
    missing = [
        name
        for name, value in (
            ("INCIDENT_TABLE_NAME", incident_table),
            ("TENANT_TABLE_NAME", tenant_table),
            ("ROUTING_TABLE_NAME", routing_table),
            ("STATE_MACHINE_ARN", state_machine_arn),
        )
        if not value
    ]
    if missing:
        raise RuntimeError(f"missing ingest environment variables: {', '.join(missing)}")
    dynamodb = boto3.client("dynamodb")
    return IngestDependencies(
        devices=DynamoDeviceResolver(dynamodb, routing_table),
        shipments=DynamoShipmentReader(dynamodb, tenant_table),
        configs=_DynamoConfigReader(DynamoConfigRepository(dynamodb, tenant_table)),
        debounce=_configured_debounce(dynamodb, incident_table),
        incidents=DynamoIncidentStore(dynamodb, incident_table, tenant_table=tenant_table),
        dedupe=DynamoReadingDedupe(dynamodb, incident_table),
        executions=StepFunctionsStarter(
            boto3.client("stepfunctions"),
            state_machine_arn,
            state_machine_arns=state_machine_arns,
        ),
        state_machine_arn=state_machine_arn,
    )


def _domain_state_machine_arns(raw: str) -> dict[str, str]:
    """Parse ``STATE_MACHINE_ARNS`` (a JSON object of domain -> ARN)."""

    text = raw.strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, dict):
        return {}
    return {
        str(domain): str(arn)
        for domain, arn in parsed.items()
        if isinstance(domain, str) and isinstance(arn, str) and arn.strip()
    }


def _configured_debounce(client: Any, table_name: str) -> DebounceStore:
    from oerf.platform.incidents.debounce import DynamoDebounce

    return DynamoDebounce(client, table_name)


class _DynamoConfigReader:
    def __init__(self, repository: DynamoConfigRepository) -> None:
        self._repository = repository
    def get(self, tenant_id: str, domain: str) -> Any:
        """Resolve the domain's configuration into its typed view.

        The pack names its own config adapter in its ``workflow.json``
        ``runtime`` block (B3): cold chain keeps ``ResolvedConfig``, the
        building fire alert pack gets its ``FireConfig``. A pack that names no
        adapter returns the generic ``ResolvedDocument`` so a new pack needs no
        ingest change.
        """

        document = get_config(tenant_id, domain, repository=self._repository)
        adapter = _config_adapter(domain)
        return adapter(document) if adapter is not None else document

    def domains(self, tenant_id: str) -> tuple[str, ...]:
        return self._repository.domains(tenant_id)


def _config_adapter(domain: str) -> Any:
    """The pack's config adapter callable (``module:function``), or ``None`` (B3)."""

    from importlib import import_module

    from oerf.platform.workflow import config_adapter_for

    path = config_adapter_for(domain)
    if not path:
        return None
    module_name, _, function_name = path.partition(":")
    module = import_module(module_name)
    return getattr(module, function_name)


def _device_binding(
    devices: DeviceResolver,
    device_id: str,
    tenant_id: str,
    shipment_id: str,
) -> DeviceBinding:
    """The device row when the resolver can load it, otherwise the identity pair."""

    loader = getattr(devices, "load", None)
    if callable(loader):
        loaded = loader(device_id)
        if isinstance(loaded, DeviceBinding):
            return loaded
    return DeviceBinding(tenant_id=tenant_id, shipment_id=shipment_id)


def _tenant_domains(ports: IngestDependencies, tenant_id: str) -> TenantDomains:
    """Subscriptions from the config port, or the packaged tenant seed."""

    reader = getattr(ports.configs, "domains", None)
    if callable(reader):
        listed = reader(tenant_id)
    else:
        listed = FileConfigRepository().domains(tenant_id)
    return TenantDomains(tenant_id=tenant_id, domains=tuple(listed))


def _optional_text(item: Mapping[str, Any], name: str) -> str | None:
    if name not in item:
        return None
    value = text(item[name]).strip()
    return value or None


def _record_reading(
    ports: IngestDependencies,
    tenant_id: str,
    shipment_id: str,
    reading: Reading,
    event_id: str,
    measurement: Any,
) -> None:
    """Store a generic measurement on the open incident; keep legacy cold-chain fields."""

    ports.incidents.record_reading(
        tenant_id,
        shipment_id,
        event_id=event_id,
        timestamp=iso_z(reading.ts),
        temperature_c=reading.temperature_c,
        sequence=reading.seq,
        measurement=measurement,
    )


def _event_identity(event: Mapping[str, Any]) -> str:
    provider_id = event.get("id")
    if isinstance(provider_id, str) and provider_id.strip():
        raw = provider_id.strip()
    else:
        detail = event.get("detail")
        detail = detail if isinstance(detail, Mapping) else {}
        raw = f"{detail.get('device_id', '')}#{detail.get('seq', '')}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _published_versions(tenant_id: str, config_version: int) -> dict[str, Any]:
    """Versions pinned at open. A missing row is the packaged file, version 0."""

    try:
        from oerf.platform.tenancy.published import published_store_from_env

        store = published_store_from_env()
    except Exception:
        store = None
    return version_pins(tenant_id, config_version=config_version, store=store).model_dump(
        mode="json"
    )


def _shipment_for_execution(shipment: Mapping[str, Any]) -> dict[str, Any]:
    """Copy the row and expose ``product_profile`` as ``product_profile_id``.

    GatherContext reads ``product_profile_id``. The PH-2841 seed stores
    ``product_profile``. The stored row is left unchanged.
    """

    copied = dict(shipment)
    profile_id = copied.get("product_profile_id")
    profile = copied.get("product_profile")
    if isinstance(profile_id, str) and profile_id.strip():
        return copied
    if isinstance(profile, str) and profile.strip():
        copied["product_profile_id"] = profile.strip()
    return copied


def _execution_name(tenant_id: str, incident_id: str) -> str:
    """The execution name ingest starts and inbound cancel rebuilds.

    Incident ids are ``INC-{n:06d}`` from a per-tenant counter, so two tenants
    both open ``INC-000001``. The tenant is in the name so ``StartExecution``
    and ``StopExecution`` do not land on the other tenant. Step Functions
    allows 80 characters from ``A-Za-z0-9_-``. A longer pair keeps a tenant
    prefix, an 8-character hash of the pair, and the start of the incident id.
    """

    tenant = _execution_token(tenant_id, "tenant")
    incident = _execution_token(incident_id, "incident")
    combined = f"{tenant}-{incident}"
    if len(combined) <= _EXECUTION_NAME_LIMIT:
        return combined
    digest = hashlib.sha256(f"{tenant}\n{incident}".encode()).hexdigest()[:8]
    prefix = f"{tenant[:20]}-{digest}"
    room = _EXECUTION_NAME_LIMIT - len(prefix) - 1
    return f"{prefix}-{incident[:room]}"


def _execution_token(value: str, fallback: str) -> str:
    cleaned = _EXECUTION_NAME.sub("-", value.strip())
    return cleaned or fallback


def _execution_conflict(error: BaseException) -> bool:
    response = getattr(error, "response", None)
    return (
        isinstance(response, dict)
        and response.get("Error", {}).get("Code") == "ExecutionAlreadyExists"
    )


def _attribute(value: dict[str, Any]) -> Any:
    if "S" in value:
        return value["S"]
    if "N" in value:
        raw = value["N"]
        return float(raw) if "." in raw else int(raw)
    if "BOOL" in value:
        return value["BOOL"]
    if "M" in value:
        return {name: _attribute(item) for name, item in value["M"].items()}
    if "L" in value:
        return [_attribute(item) for item in value["L"]]
    return None
