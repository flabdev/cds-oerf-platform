"""DynamoDB incident store and shipment lock.

The client is injected. This module never constructs one.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from oerf.platform.incidents.lock import LockResult
from oerf.platform.incidents.repository import (
    TERMINAL_STATES,
    Incident,
    IncidentNotFound,
    StaleIncidentUpdate,
    TimelineEvent,
    TransitionResult,
    _profile_id,
    ensure_transition,
    reading_item,
)
from oerf.platform.ingest.signals import GenericMeasurement
from oerf.platform.storage.dynamo import (
    Item,
    incident_pk,
    is_conditional_failure,
    iso_z,
    key,
    lock_pk,
    n,
    number,
    required_text,
    s,
    text,
)
from oerf.platform.tenancy.context import TenantContext

_NAMES = {"#pk": "pk"}


class DynamoOpenIncidentLock:
    """Conditional lock item on the incident table."""

    def __init__(self, client: Any, table_name: str) -> None:
        self._client = client
        self._table = table_name

    def acquire_lock(self, tenant_id: str, shipment_id: str, incident_id: str) -> LockResult:
        context = TenantContext(tenant_id=tenant_id)
        shipment = required_text(shipment_id, "shipment_id")
        incident = required_text(incident_id, "incident_id")
        pk = lock_pk(context.tenant_id, shipment)
        item: Item = {
            **key(pk, "OPEN_INCIDENT"),
            "incident_id": s(incident),
            "tenant_id": s(context.tenant_id),
            "shipment_id": s(shipment),
        }
        try:
            self._client.put_item(
                TableName=self._table,
                Item=item,
                ConditionExpression="attribute_not_exists(#pk)",
                ExpressionAttributeNames=_NAMES,
            )
        except Exception as exc:
            if not is_conditional_failure(exc):
                raise
            existing = self.get_lock(context.tenant_id, shipment)
            if existing is None:
                raise
            return LockResult(
                created=False,
                reason="OPEN_INCIDENT_EXISTS",
                incident_id=str(existing["incident_id"]),
            )
        return LockResult(created=True, incident_id=incident)

    def release_lock(self, tenant_id: str, shipment_id: str) -> None:
        context = TenantContext(tenant_id=tenant_id)
        shipment = required_text(shipment_id, "shipment_id")
        self._client.delete_item(
            TableName=self._table,
            Key=key(lock_pk(context.tenant_id, shipment), "OPEN_INCIDENT"),
        )

    def get_lock(self, tenant_id: str, shipment_id: str) -> dict[str, Any] | None:
        context = TenantContext(tenant_id=tenant_id)
        shipment = required_text(shipment_id, "shipment_id")
        pk = lock_pk(context.tenant_id, shipment)
        loaded = self._client.get_item(TableName=self._table, Key=key(pk, "OPEN_INCIDENT"))
        item = loaded.get("Item")
        if not item:
            return None
        return {
            "pk": pk,
            "sk": "OPEN_INCIDENT",
            "incident_id": text(item["incident_id"]),
            "tenant_id": text(item["tenant_id"]),
        }


class DynamoIncidentStore:
    """Incident meta, timeline, and shipment lock on one incident table.

    New ids come from an atomic counter on the tenant table,
    ``TENANT#{tid}`` / ``COUNTER#INCIDENT``. ``ADD`` starts at 1 for a missing
    attribute, so two processes cannot take the same number. The row is tenant
    configuration, not an incident item: reset does not delete tenant-table
    rows, and the next cold start continues the sequence.
    """

    def __init__(
        self,
        client: Any,
        table_name: str,
        *,
        tenant_table: str | None = None,
        clock: Callable[[], datetime] | None = None,
        next_id: Callable[[], str] | None = None,
    ) -> None:
        self._client = client
        self._table = table_name
        self._tenant_table = tenant_table or table_name
        self.lock = DynamoOpenIncidentLock(client, table_name)
        self._clock = clock or (lambda: datetime.now(UTC))
        self._next_id = next_id

    def create(
        self,
        *,
        tenant_id: str,
        shipment_id: str,
        reason: str,
        config_version: int | None = None,
        config_snapshot: dict[str, Any] | None = None,
        product_profile_id: str | None = None,
        domain: str | None = None,
    ) -> Incident:
        """Put the meta row, the opening event, and the lock in one transaction.

        A concurrent create that loses the lock appends to the incident already stored.
        """

        context = TenantContext(tenant_id=tenant_id)
        shipment = required_text(shipment_id, "shipment_id")
        cause = required_text(reason, "reason")
        incident_id = self._allocate_id(context.tenant_id)
        opened_at = iso_z(self._clock())
        pk = incident_pk(context.tenant_id, incident_id)
        meta = _meta_item(
            pk=pk,
            incident_id=incident_id,
            tenant_id=context.tenant_id,
            shipment_id=shipment,
            state="OPEN",
            reason=cause,
            opened_at=opened_at,
            event_seq=1,
            config_version=config_version,
            config_snapshot=config_snapshot,
            product_profile_id=_profile_id(product_profile_id),
            domain=_profile_id(domain),
        )
        try:
            self._client.transact_write_items(
                TransactItems=[
                    _put(self._table, meta),
                    _put(
                        self._table,
                        {
                            **key(lock_pk(context.tenant_id, shipment), "OPEN_INCIDENT"),
                            "incident_id": s(incident_id),
                            "tenant_id": s(context.tenant_id),
                            "shipment_id": s(shipment),
                        },
                    ),
                    _put(
                        self._table,
                        _event_item(
                            pk=pk,
                            sk=f"EVT#{opened_at}#0001",
                            tenant_id=context.tenant_id,
                            previous_state="",
                            state="OPEN",
                            reason=cause,
                        ),
                    ),
                ]
            )
        except Exception as exc:
            if not is_conditional_failure(exc):
                raise
            existing = self.lock.get_lock(context.tenant_id, shipment)
            if existing is None:
                raise
            return self._append(context.tenant_id, str(existing["incident_id"]), cause)
        return _incident(meta)

    def _allocate_id(self, tenant_id: str) -> str:
        """The next ``INC-{n:06d}`` for this tenant, or the injected test id."""

        if self._next_id is not None:
            return self._next_id()
        response = self._client.update_item(
            TableName=self._tenant_table,
            Key=key(f"TENANT#{tenant_id}", "COUNTER#INCIDENT"),
            UpdateExpression="ADD #n :one",
            ExpressionAttributeNames={"#n": "n"},
            ExpressionAttributeValues={":one": n(1)},
            ReturnValues="UPDATED_NEW",
        )
        allocated = number(response["Attributes"]["n"])
        return f"INC-{allocated:06d}"

    def get(self, tenant_id: str, incident_id: str) -> Incident:
        context = TenantContext(tenant_id=tenant_id)
        item = self._load(context.tenant_id, required_text(incident_id, "incident_id"))
        if item is None:
            raise IncidentNotFound(f"incident {incident_id!r} does not exist")
        return _incident(item)

    def events(self, tenant_id: str, incident_id: str) -> list[TimelineEvent]:
        incident = self.get(tenant_id, incident_id)
        response = self._client.query(
            TableName=self._table,
            KeyConditionExpression="#pk = :pk AND begins_with(#sk, :prefix)",
            ExpressionAttributeNames={"#pk": "pk", "#sk": "sk"},
            ExpressionAttributeValues={":pk": s(incident.pk), ":prefix": s("EVT#")},
        )
        return [_timeline(item) for item in response.get("Items", [])]

    def record_note(self, tenant_id: str, incident_id: str, reason: str) -> bool:
        """Append a same-state timeline event using conditional sequence update."""

        context = TenantContext(tenant_id=tenant_id)
        incident_key = required_text(incident_id, "incident_id")
        note = required_text(reason, "reason")
        for _attempt in range(5):
            current = self._load(context.tenant_id, incident_key)
            if current is None:
                raise IncidentNotFound(f"incident {incident_id!r} does not exist")
            sequence = number(current["event_seq"])
            stamp = iso_z(self._clock())
            pk = text(current["pk"])
            try:
                self._client.transact_write_items(
                    TransactItems=[
                        {
                            "Update": {
                                "TableName": self._table,
                                "Key": key(pk, "META"),
                                "UpdateExpression": "SET #event_seq = #event_seq + :one",
                                "ConditionExpression": "#event_seq = :current",
                                "ExpressionAttributeNames": {"#event_seq": "event_seq"},
                                "ExpressionAttributeValues": {
                                    ":one": n(1),
                                    ":current": n(sequence),
                                },
                            }
                        },
                        _put(
                            self._table,
                            _event_item(
                                pk=pk,
                                sk=f"EVT#{stamp}#{sequence + 1:04d}",
                                tenant_id=context.tenant_id,
                                previous_state=text(current["state"]),
                                state=text(current["state"]),
                                reason=note,
                            ),
                        ),
                    ]
                )
                return True
            except Exception as exc:
                if not is_conditional_failure(exc):
                    raise
        return False

    def readings(self, tenant_id: str, incident_id: str) -> list[dict[str, Any]]:
        """Return temperature readings ordered by their DynamoDB sort key."""
        incident = self.get(tenant_id, incident_id)
        response = self._client.query(
            TableName=self._table,
            KeyConditionExpression="#pk = :pk AND begins_with(#sk, :prefix)",
            ExpressionAttributeNames={"#pk": "pk", "#sk": "sk"},
            ExpressionAttributeValues={":pk": s(incident.pk), ":prefix": s("READ#")},
        )
        return [
            {
                "ts": text(item["ts"]),
                "temperature_c": float(item["temperature_c"]["N"]),
                "sk": text(item["sk"]),
                **_measurement_fields(item),
            }
            for item in response.get("Items", [])
        ]

    def record_reading(
        self,
        tenant_id: str,
        shipment_id: str,
        *,
        event_id: str,
        timestamp: str,
        temperature_c: float,
        sequence: int,
        measurement: GenericMeasurement | dict[str, Any] | None = None,
    ) -> bool:
        context = TenantContext(tenant_id=tenant_id)
        shipment = required_text(shipment_id, "shipment_id")
        lock = self.lock.get_lock(context.tenant_id, shipment)
        if lock is None:
            return False
        incident_id = str(lock["incident_id"])
        incident = self.get(context.tenant_id, incident_id)
        if incident.state in TERMINAL_STATES:
            return False
        plain = reading_item(
            pk=incident.pk,
            tenant_id=context.tenant_id,
            event_id=event_id,
            timestamp=timestamp,
            temperature_c=temperature_c,
            sequence=sequence,
            measurement=measurement,
        )
        row: Item = {
            **key(plain["pk"], plain["sk"]),
            "tenant_id": s(plain["tenant_id"]),
            "ts": s(plain["ts"]),
            "expires_at": n(plain["expires_at"]),
        }
        if "temperature_c" in plain:
            row["temperature_c"] = {"N": _plain_temperature(plain["temperature_c"])}
        if "metric" in plain:
            row.update(
                {
                    "metric": s(str(plain["metric"])),
                    "value": {"N": _plain_temperature(float(plain["value"]))},
                    "unit": s(str(plain["unit"])),
                    "time": s(str(plain["time"])),
                }
            )
            location = plain.get("location")
            if isinstance(location, dict):
                row["location"] = {
                    "M": {
                        name: {"N": _plain_temperature(float(value))}
                        for name, value in location.items()
                    }
                }
        try:
            self._client.put_item(
                TableName=self._table,
                Item=row,
                ConditionExpression="attribute_not_exists(#pk)",
                ExpressionAttributeNames=_NAMES,
            )
        except Exception as exc:
            if is_conditional_failure(exc):
                return False
            raise
        return True

    def transition(
        self,
        tenant_id: str,
        incident_id: str,
        *,
        from_state: str,
        to_state: str,
    ) -> TransitionResult:
        context = TenantContext(tenant_id=tenant_id)
        incident_key = required_text(incident_id, "incident_id")
        current = self._load(context.tenant_id, incident_key)
        if current is None:
            raise IncidentNotFound(f"incident {incident_id!r} does not exist")
        ensure_transition(from_state, to_state, domain=_optional_text(current, "domain"))
        sequence = number(current["event_seq"])
        nxt = sequence + 1
        stamp = iso_z(self._clock())
        pk = text(current["pk"])
        actions: list[dict[str, Any]] = [
            {
                "Update": {
                    "TableName": self._table,
                    "Key": key(pk, "META"),
                    "UpdateExpression": (
                        "SET #state = :state, #event_seq = #event_seq + :one, "
                        "#gsi1pk = :gsi1pk, #gsi1sk = :gsi1sk"
                    ),
                    "ConditionExpression": "#state = :from_state AND #event_seq = :current",
                    "ExpressionAttributeNames": {
                        "#state": "state",
                        "#event_seq": "event_seq",
                        "#gsi1pk": "GSI1PK",
                        "#gsi1sk": "GSI1SK",
                    },
                    "ExpressionAttributeValues": {
                        ":state": s(to_state),
                        ":from_state": s(from_state),
                        ":one": n(1),
                        ":current": n(sequence),
                        ":gsi1pk": s(f"TENANT#{context.tenant_id}#STATUS#{to_state}"),
                        ":gsi1sk": s(text(current["opened_at"])),
                    },
                }
            },
            _put(
                self._table,
                _event_item(
                    pk=pk,
                    sk=f"EVT#{stamp}#{nxt:04d}",
                    tenant_id=context.tenant_id,
                    previous_state=from_state,
                    state=to_state,
                    reason=None,
                ),
            ),
        ]
        if to_state in TERMINAL_STATES:
            actions.append(
                {
                    "Delete": {
                        "TableName": self._table,
                        "Key": key(
                            lock_pk(context.tenant_id, text(current["shipment_id"])),
                            "OPEN_INCIDENT",
                        ),
                    }
                }
            )
        try:
            self._client.transact_write_items(TransactItems=actions)
        except Exception as exc:
            if not is_conditional_failure(exc):
                raise
            latest = self._load(context.tenant_id, incident_key)
            if latest is None:
                raise IncidentNotFound(f"incident {incident_id!r} does not exist") from exc
            raise StaleIncidentUpdate(
                f"incident {incident_id} is {text(latest['state'])}, not {from_state}"
            ) from exc
        return TransitionResult(
            incident_id=incident_key,
            previous_state=from_state,
            state=to_state,
        )

    def _append(self, tenant_id: str, incident_id: str, reason: str) -> Incident:
        for _ in range(5):
            current = self._load(tenant_id, incident_id)
            if current is None:
                raise IncidentNotFound(f"incident {incident_id!r} does not exist")
            sequence = number(current["event_seq"])
            nxt = sequence + 1
            stamp = iso_z(self._clock())
            pk = text(current["pk"])
            try:
                self._client.transact_write_items(
                    TransactItems=[
                        {
                            "Update": {
                                "TableName": self._table,
                                "Key": key(pk, "META"),
                                "UpdateExpression": "SET #event_seq = #event_seq + :one",
                                "ConditionExpression": "#event_seq = :current",
                                "ExpressionAttributeNames": {"#event_seq": "event_seq"},
                                "ExpressionAttributeValues": {
                                    ":one": n(1),
                                    ":current": n(sequence),
                                },
                            }
                        },
                        _put(
                            self._table,
                            _event_item(
                                pk=pk,
                                sk=f"EVT#{stamp}#{nxt:04d}",
                                tenant_id=tenant_id,
                                previous_state=text(current["state"]),
                                state=text(current["state"]),
                                reason=reason,
                            ),
                        ),
                    ]
                )
            except Exception as exc:
                if not is_conditional_failure(exc):
                    raise
                continue
            return _incident(current)
        raise IncidentNotFound(f"incident {incident_id!r} could not be updated")

    def _load(self, tenant_id: str, incident_id: str) -> Item | None:
        loaded = self._client.get_item(
            TableName=self._table,
            Key=key(incident_pk(tenant_id, incident_id), "META"),
        )
        item = loaded.get("Item")
        return item if item else None


def _put(table: str, item: Item) -> dict[str, Any]:
    return {
        "Put": {
            "TableName": table,
            "Item": item,
            "ConditionExpression": "attribute_not_exists(#pk)",
            "ExpressionAttributeNames": _NAMES,
        }
    }


def _meta_item(
    *,
    pk: str,
    incident_id: str,
    tenant_id: str,
    shipment_id: str,
    state: str,
    reason: str,
    opened_at: str,
    event_seq: int,
    config_version: int | None = None,
    config_snapshot: dict[str, Any] | None = None,
    product_profile_id: str | None = None,
    domain: str | None = None,
) -> Item:
    item = {
        **key(pk, "META"),
        "incident_id": s(incident_id),
        "tenant_id": s(tenant_id),
        "shipment_id": s(shipment_id),
        "state": s(state),
        "reason": s(reason),
        "opened_at": s(opened_at),
        "event_seq": n(event_seq),
        "GSI1PK": s(f"TENANT#{tenant_id}#STATUS#{state}"),
        "GSI1SK": s(opened_at),
    }
    if config_version is not None:
        item["config_version"] = n(config_version)
    if config_snapshot is not None:
        item["config_snapshot"] = s(json.dumps(config_snapshot, sort_keys=True))
    if product_profile_id:
        item["product_profile_id"] = s(product_profile_id)
    if domain:
        item["domain"] = s(domain)
    return item


def _event_item(
    *,
    pk: str,
    sk: str,
    tenant_id: str,
    previous_state: str,
    state: str,
    reason: str | None,
) -> Item:
    item = {
        **key(pk, sk),
        "tenant_id": s(tenant_id),
        "previous_state": s(previous_state),
        "state": s(state),
    }
    if reason is not None:
        item["reason"] = s(reason)
    return item


def _incident(item: Item) -> Incident:
    return Incident(
        incident_id=text(item["incident_id"]),
        tenant_id=text(item["tenant_id"]),
        shipment_id=text(item["shipment_id"]),
        state=text(item["state"]),
        reason=text(item["reason"]),
        opened_at=text(item["opened_at"]),
        pk=text(item["pk"]),
        sk=text(item["sk"]),
        config_version=_optional_number(item, "config_version"),
        config_snapshot=_optional_json(item, "config_snapshot"),
        product_profile_id=_optional_text(item, "product_profile_id"),
        domain=_optional_text(item, "domain"),
    )


def _optional_text(item: Item, name: str) -> str | None:
    if name not in item:
        return None
    value = text(item[name]).strip()
    return value or None


def _measurement_fields(item: Item) -> dict[str, Any]:
    """Decode optional normalized measurement attributes from a DynamoDB row."""
    if "metric" not in item:
        return {}
    fields: dict[str, Any] = {
        "metric": text(item["metric"]),
        "value": float(item["value"]["N"]),
        "unit": text(item["unit"]),
        "time": text(item["time"]),
    }
    location = item.get("location", {}).get("M")
    if isinstance(location, dict):
        fields["location"] = {
            name: float(attribute["N"]) for name, attribute in location.items()
        }
    else:
        fields["location"] = None
    return fields



def _optional_number(item: Item, name: str) -> int | None:
    if name not in item:
        return None
    return number(item[name])


def _optional_json(item: Item, name: str) -> dict[str, Any] | None:
    if name not in item:
        return None
    parsed = json.loads(text(item[name]))
    return parsed if isinstance(parsed, dict) else None


def _plain_temperature(value: float) -> str:
    rendered = format(value, "f").rstrip("0").rstrip(".")
    return rendered or "0"


def _timeline(item: Item) -> TimelineEvent:
    reason = item.get("reason")
    return TimelineEvent(
        sk=text(item["sk"]),
        previous_state=text(item["previous_state"]),
        state=text(item["state"]),
        reason=text(reason) if reason else None,
    )
