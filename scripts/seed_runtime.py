"""Write the tenant rows ingest and assess read. Incidents stay unseeded.

Operator tool. Without ``--yes`` the command reads the tenant table and prints
how many rows would change. ``--yes`` writes. A second run writes nothing when
the stored numbers already match the seed files.

    python -m scripts.seed_runtime --profile <aws-profile> --tenant t1
    python -m scripts.seed_runtime --profile <aws-profile> --tenant t1 --yes
    python -m scripts.seed_runtime --profile <aws-profile> --tenant t1 --yes --live-contacts
    python -m scripts.seed_runtime --profile <aws-profile> --tenant t1 --yes \
        --live-contacts --roles driver,qa

This writes tenant META, the seed shipment, the two facilities, the contact
rows, the ``PHONE#`` index on the routing table, any ``faultcodes.json`` rows,
and publishes the cold-chain config when no config is stored or ``PP-2-8-45``
is not already 45 minutes. Only t1 has those fault-code rows, and they are
synthetic demo data, not an authoritative catalog. Contact phones come from
``SYNTHETIC_E164`` (the fictional 555-01xx range). It does not read SSM, write
a real number, or write incidents. It does not publish readings unless
``--live-contacts`` is set. That flag reads one stage
prefix for every role: ``{prefix}/{tenant}/driver/{contact_id}`` for drivers
and ``{prefix}/{tenant}/{role}`` for everyone else. The prefix is the stage
(``/oerf/demo-numbers`` or ``/oerf/dev/demo-numbers``). ``DEMO_NUMBERS_PREFIX``
is an explicit override and is logged. The command writes one ``PHONE#``
ownership row per seeded contact and prints role and count only. A missing
parameter is skipped. An empty or invalid value stops the command. ``--roles``
limits the read to those seeded roles. ``--stage`` or ``STAGE`` is required.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Collection
from decimal import Decimal, InvalidOperation
from typing import Any

from oerf.platform.channels.address import (
    demo_number_name,
    demo_numbers_prefix,
    driver_demo_number_name,
)
from oerf.platform.storage.dynamo import canonical_e164, contact_sk, key, phone_pk, s, text
from oerf.platform.tenancy.config_errors import ConfigInvalid, DomainNotFound
from oerf.platform.tenancy.dynamo_config import DynamoConfigRepository
from oerf.platform.tenancy.publisher import ConfigPublisher
from scripts._stage import add_stage_argument, remember_stage, require_stack, resolve_stage
from sim.seed.load import load_seed

REGION = "us-east-1"
STACK = "OerfDataStack"
DEMO_TENANTS = ("t1", "t2", "sbx", "t3")
PROFILE_ID = "PP-2-8-45"
#: Fictional NANP numbers. 555-0100 through 555-0199 are reserved for fiction.
#: Live numbers stay in SSM under the stage prefix. The values are never logged.
SYNTHETIC_E164 = {
    "driver": "+15550100001",
    "ops": "+15550100002",
    "ops_manager": "+15550100002",
    "facility": "+15550100003",
    "qa": "+15550100004",
    "fleet_supervisor": "+15550100005",
    "ops_director": "+15550100006",
    "qa_lead": "+15550100007",
    # Building fire alert (t3) roles.
    "resident": "+15550100021",
    "security": "+15550100022",
    "facility_manager": "+15550100023",
    "fire_brigade": "+15550100024",
}
#: Extra t1 drivers. Live numbers stay in SSM, never in this map.
SYNTHETIC_E164_BY_CONTACT = {
    "C-T1-DRV-ANANDA": "+15550100011",
    "C-T1-DRV-VIVEK": "+15550100012",
    # Second t3 resident so the roll call has two distinct numbers.
    "C-T3-RES2": "+15550100025",
}
_KINDS = ("meta", "shipments", "facilities", "contacts", "phones", "faultcodes", "config")
_SKIP = frozenset({"PK", "SK", "pk", "sk"})
_DRAFT_SKIP = frozenset(
    {
        "tenant_id",
        "PK",
        "SK",
        "pk",
        "sk",
        "version",
        "status",
        "published_by",
        "published_at",
        "previous_version",
        "domain",
    }
)


def tenants_for(tenant: str) -> tuple[str, ...]:
    """One demo tenant. ``all`` is refused so a seed run cannot span tenants."""

    if tenant == "all":
        raise SystemExit("--tenant all is refused")
    if tenant not in DEMO_TENANTS:
        raise SystemExit(f"unknown tenant {tenant!r}")
    return (tenant,)


def seed_runtime(
    client: Any,
    table_name: str,
    tenant_id: str,
    *,
    apply: bool,
    routing_table: str | None = None,
) -> dict[str, int]:
    """Put the rows this tenant's seed files define. Returns how many would change.

    ``routing_table`` receives one ``PHONE#`` row per contact. Inbound resolves
    the sender from that index. Omit it only when the caller has no routing table.
    """

    if tenant_id not in DEMO_TENANTS:
        raise ValueError(f"unknown tenant {tenant_id!r}")
    seed = load_seed(tenant_id)
    contacts = seed["contacts"]
    counts = {
        "meta": _put(client, table_name, _meta_item(seed["tenant"]), apply=apply),
        "shipments": sum(
            _put(client, table_name, _record_item(row), apply=apply)
            for row in seed["shipments"]
        ),
        "facilities": sum(
            _put(client, table_name, _record_item(row), apply=apply)
            for row in _facility_rows(seed)
        ),
        "contacts": sum(
            _put(client, table_name, _contact_item(row), apply=apply) for row in contacts
        ),
        "faultcodes": sum(
            _put(client, table_name, _record_item(row), apply=apply)
            for row in seed.get("faultcodes") or []
        ),
        "phones": (
            0
            if routing_table is None
            else sum(
                _put(client, routing_table, _phone_item(row), apply=apply) for row in contacts
            )
        ),
        "config": _publish_config(client, table_name, tenant_id, seed, apply=apply),
    }
    return counts


def main(argv: list[str] | None = None) -> int:
    """Read the table, then write only when ``--yes`` is set.

    Prints one count line per record kind. A dry run still calls
    ``seed_runtime(apply=False)`` so the counts are the rows that differ.
    """

    args = _parser().parse_args(argv)
    target = remember_stage(resolve_stage(args.stage))
    tenant_id = tenants_for(args.tenant)[0]
    chosen = _role_filter(args.roles)
    if chosen is not None and not args.live_contacts:
        raise SystemExit("--roles needs --live-contacts")
    import boto3

    session = boto3.Session(profile_name=args.profile, region_name=REGION)
    stack = require_stack(args.stack, target.data_stack)
    table_name, routing_table = table_names(session, stack)
    target.announce(tables={"tenant": table_name, "routing": routing_table})
    client = session.client("dynamodb", region_name=REGION)
    counts = seed_runtime(
        client, table_name, tenant_id, apply=args.yes, routing_table=routing_table
    )
    verb = "applied" if args.yes else "would change"
    for name in _KINDS:
        print(f"{verb} {tenant_id} {name} {counts[name]}")
    if args.live_contacts:
        roles = seed_live_contacts(
            client,
            routing_table,
            tenant_id,
            session.client("ssm", region_name=REGION),
            apply=args.yes,
            roles=chosen,
            numbers_prefix=target.demo_numbers_prefix(),
        )
        for role, count in roles.items():
            print(f"{verb} {tenant_id} live-contacts {role} {count}")
    return 0


def verify_opt_in_contacts(client: Any, table_name: str, tenant_id: str) -> list[str]:
    """Return contact ids whose ``opt_in`` row is missing or not ``true``.

    Empty means ``scripts.seed_runtime`` has written the opted-in contacts.
    """

    if tenant_id not in DEMO_TENANTS:
        raise ValueError(f"unknown tenant {tenant_id!r}")
    missing: list[str] = []
    for row in load_seed(tenant_id)["contacts"]:
        contact_id = str(row["contact_id"])
        loaded = client.get_item(
            TableName=table_name,
            Key=key(f"TENANT#{tenant_id}", f"CONTACT#{contact_id}"),
        )
        item = loaded.get("Item")
        wanted = "true" if row.get("opt_in") is True else "false"
        if not item or text(item["opt_in"]) != wanted:
            missing.append(contact_id)
    return missing


def verify_fault_codes(client: Any, table_name: str, tenant_id: str) -> list[str]:
    """Return seed fault codes whose ``FAULTCODE#`` row is missing or mismatched.

    A tenant with no ``faultcodes`` file has nothing to check. The rows are
    synthetic demo data; this only confirms the seeder wrote them.
    """

    if tenant_id not in DEMO_TENANTS:
        raise ValueError(f"unknown tenant {tenant_id!r}")
    missing: list[str] = []
    for row in load_seed(tenant_id).get("faultcodes") or []:
        code = str(row.get("code") or "")
        sk = str(row["SK"])
        loaded = client.get_item(
            TableName=table_name,
            Key=key(f"TENANT#{tenant_id}", sk),
        )
        item = loaded.get("Item")
        stored = text(item["code"]) if item and "code" in item else ""
        if (
            not item
            or not sk.startswith("FAULTCODE#")
            or stored.upper() != code.upper()
            or sk != f"FAULTCODE#{code}"
        ):
            missing.append(code or sk)
    return missing


def _meta_item(tenant: dict[str, Any]) -> dict[str, Any]:
    tenant_id = str(tenant["tenant_id"])
    return {
        **key(f"TENANT#{tenant_id}", "META"),
        "tenant_id": s(tenant_id),
        "brand_name": s(str(tenant["brand_name"])),
        "timezone": s(str(tenant["timezone"])),
        "domains": s(json.dumps(list(tenant["domains"]))),
        "demo": {"BOOL": bool(tenant["demo"])},
        "clock_multiplier": {"N": str(int(tenant["clock_multiplier"]))},
    }


def _synthetic_contact(row: dict[str, Any]) -> tuple[str, str, str, str, str]:
    """Tenant, contact, role, canonical E.164, and the ``opt_in`` string."""

    role = str(row["party_role"])
    contact_id = str(row["contact_id"])
    number = SYNTHETIC_E164_BY_CONTACT.get(contact_id) or SYNTHETIC_E164.get(role)
    if number is None:
        raise ValueError(f"no synthetic number for role {role!r}")
    opted_in = "true" if row.get("opt_in") is True else "false"
    return (
        str(row["tenant_id"]),
        str(row["contact_id"]),
        role,
        canonical_e164(number),
        opted_in,
    )


def _contact_item(row: dict[str, Any]) -> dict[str, Any]:
    """One ``CONTACT#`` row in the shape ``DynamoPhoneRegistry.get_contact`` reads.

    ``role``, ``e164``, and ``opt_in`` are strings. ``opt_in`` is ``"true"`` or
    ``"false"`` because the reader compares that text. The phone is the
    synthetic number for ``party_role``, never the seed token or a literal
    ``+91`` value. An email on the seed becomes ``{role}@example.com``.
    """

    tenant_id, contact_id, role, number, opted_in = _synthetic_contact(row)
    item = {
        **key(f"TENANT#{tenant_id}", f"CONTACT#{contact_id}"),
        "tenant_id": s(tenant_id),
        "contact_id": s(contact_id),
        "role": s(role),
        "e164": s(number),
        "opt_in": s(opted_in),
    }
    label = row.get("label")
    if isinstance(label, str) and label.strip():
        digits = "".join(ch for ch in label if ch.isdigit())
        if len(digits) < 6:
            item["label"] = s(" ".join(label.split()))
    if isinstance(row.get("email"), str) and row["email"].strip():
        item["email"] = s(f"{role}@example.com")
    return item


def _phone_item(row: dict[str, Any]) -> dict[str, Any]:
    """One routing ``PHONE#`` row in the shape ``resolve_sender`` queries."""

    tenant_id, contact_id, role, number, opted_in = _synthetic_contact(row)
    return _ownership_item(tenant_id, contact_id, role, number, opted_in)


def _ownership_item(
    tenant_id: str, contact_id: str, role: str, number: str, opted_in: str
) -> dict[str, Any]:
    """``PHONE#{e164}`` / ``TENANT#{tid}#CONTACT#{id}`` for sender ownership."""

    return {
        **key(phone_pk(number), contact_sk(tenant_id, contact_id)),
        "tenant_id": s(tenant_id),
        "contact_id": s(contact_id),
        "role": s(role),
        "e164": s(canonical_e164(number)),
        "opt_in": s(opted_in),
    }


def contact_is_live(row: dict[str, Any]) -> bool:
    """True unless the seed sets live_contacts false. The string false counts too."""

    if "live_contacts" not in row:
        return True
    value = row.get("live_contacts")
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return value is True


def seed_live_contacts(
    client: Any,
    routing_table: str,
    tenant_id: str,
    ssm: Any,
    *,
    apply: bool,
    roles: Collection[str] | None = None,
    numbers_prefix: str | None = None,
) -> dict[str, int]:
    """Write one ``PHONE#`` row per seeded contact from that contact's SSM number.

    The return value is ``role -> row count`` for parameters that exist. It
    does not contain the number. A missing parameter is printed and omitted.
    Non-driver roles share one SecureString per role. Each driver has its own
    ``{prefix}/{tenant}/driver/{contact_id}`` parameter, and the ``PHONE#``
    row keeps that contact id, which is what inbound ownership compares.
    ``numbers_prefix`` is that one prefix. Omitted, both roles use
    :func:`demo_numbers_prefix`.
    """

    if tenant_id not in DEMO_TENANTS:
        raise ValueError(f"unknown tenant {tenant_id!r}")
    if not routing_table:
        raise SystemExit("live contacts need the routing table")
    prefix = numbers_prefix if numbers_prefix is not None else demo_numbers_prefix()
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in load_seed(tenant_id)["contacts"]:
        grouped.setdefault(str(row["party_role"]), []).append(row)
    if roles is not None:
        for role in roles:
            if role not in grouped:
                raise SystemExit(f"unknown role {role}")
        grouped = {role: grouped[role] for role in roles}
    counts: dict[str, int] = {}
    cache: dict[str, str | None] = {}
    for role, rows in grouped.items():
        live_rows = [row for row in rows if contact_is_live(row)]
        changed = 0
        missing: list[str] = []
        for row in live_rows:
            contact_id = str(row["contact_id"])
            name = _demo_number_name(
                tenant_id,
                role,
                contact_id if role == "driver" else None,
                prefix=prefix,
            )
            if name not in cache:
                cache[name] = _demo_number(ssm, name)
            number = cache[name]
            if number is None:
                missing.append(contact_id)
                continue
            changed += _put(
                client,
                routing_table,
                _ownership_item(
                    str(row["tenant_id"]),
                    contact_id,
                    role,
                    number,
                    "true" if row.get("opt_in") is True else "false",
                ),
                apply=apply,
            )
        if missing and len(missing) == len(live_rows):
            print(f"skipped {tenant_id} live-contacts {role} (no parameter)")
            continue
        for contact_id in missing:
            print(f"skipped {tenant_id} live-contacts {role}/{contact_id} (no parameter)")
        counts[role] = changed
    return counts


def _demo_number_name(
    tenant_id: str,
    role: str,
    contact_id: str | None,
    *,
    prefix: str,
) -> str:
    """The SSM name for one seeded contact. Drivers are contact-scoped."""

    if role == "driver" and contact_id is not None:
        return driver_demo_number_name(tenant_id, contact_id, prefix=prefix)
    return demo_number_name(tenant_id, role, prefix=prefix)


def _demo_number(ssm: Any, name: str) -> str | None:
    """Read one SecureString. A missing parameter returns ``None``.

    An empty or invalid value exits. The value is not included in an error.
    """

    try:
        found = ssm.get_parameter(Name=name, WithDecryption=True)
    except Exception as exc:
        if _parameter_missing(exc):
            return None
        raise SystemExit(f"could not read {name}") from None
    parameter = found.get("Parameter") if isinstance(found, dict) else None
    raw = parameter.get("Value") if isinstance(parameter, dict) else None
    number = canonical_e164(raw.strip()) if isinstance(raw, str) else ""
    digits = number[1:]
    if not (number.startswith("+") and digits.isdigit() and 8 <= len(digits) <= 15):
        raise SystemExit(f"could not read {name}")
    return number


def _parameter_missing(exc: BaseException) -> bool:
    """True only for SSM ``ParameterNotFound``. Other errors stay fatal."""

    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return False
    error = response.get("Error")
    return isinstance(error, dict) and error.get("Code") == "ParameterNotFound"


def _role_filter(raw: str | None) -> tuple[str, ...] | None:
    """Comma-separated roles, in the order given. ``None`` means every role."""

    if raw is None:
        return None
    chosen = tuple(dict.fromkeys(part.strip() for part in raw.split(",") if part.strip()))
    if not chosen:
        raise SystemExit("--roles needs at least one role")
    return chosen


def _record_item(row: dict[str, Any]) -> dict[str, Any]:
    item = key(str(row["PK"]), str(row["SK"]))
    for name, value in row.items():
        if name in _SKIP or value is None:
            continue
        item[name] = _attribute(value)
    return item


def _facility_rows(seed: dict[str, Any]) -> list[dict[str, Any]]:
    """Legacy ``FACILITY#`` rows plus generic ``RESOURCE#`` rows for a tenant.

    Cold-chain tenants store ``facilities.json``. A domain pack that ranks
    assembly points and fire stations stores ``resources.json``. Both write to
    the same table under the ``facilities`` count so the record kinds a seed
    run reports do not change.
    """

    rows: list[dict[str, Any]] = []
    for name in ("facilities", "resources"):
        for row in seed.get(name) or []:
            if isinstance(row, dict):
                rows.append(row)
    return rows


def _attribute(value: Any) -> dict[str, Any]:
    """Encode one seed value the way the low-level readers decode it.

    Shipment lookup understands ``S``, ``N``, ``BOOL``, ``L``, and ``M``.
    Facility lookup reads ``S``, ``N``, and ``BOOL``. Lists and maps stay
    native. ``domains`` is the exception: META stores it as a JSON string
    (``S``), which is the shape ``DynamoConfigRepository.domains`` reads.
    """

    if isinstance(value, bool):
        return {"BOOL": value}
    if isinstance(value, int):
        return {"N": str(value)}
    if isinstance(value, float):
        return {"N": format(Decimal(str(value)), "f")}
    if isinstance(value, list):
        return {"L": [_attribute(item) for item in value]}
    if isinstance(value, dict):
        return {"M": {str(name): _attribute(item) for name, item in value.items()}}
    return {"S": str(value)}


def _put(client: Any, table_name: str, item: dict[str, Any], *, apply: bool) -> int:
    current = client.get_item(TableName=table_name, Key={"pk": item["pk"], "sk": item["sk"]}).get(
        "Item"
    )
    if _same_item(current, item):
        return 0
    if apply:
        client.put_item(TableName=table_name, Item=item)
    return 1


def _same_item(current: dict[str, Any] | None, wanted: dict[str, Any]) -> bool:
    """True when every attribute matches, with numbers compared as ``Decimal``."""

    if not isinstance(current, dict) or current.keys() != wanted.keys():
        return False
    return all(_same_attribute(current[name], wanted[name]) for name in wanted)


def _same_attribute(current: Any, wanted: Any) -> bool:
    if not isinstance(current, dict) or not isinstance(wanted, dict):
        return False
    if "N" in current or "N" in wanted:
        return _decimal(current.get("N")) == _decimal(wanted.get("N"))
    if "L" in current or "L" in wanted:
        left = current.get("L")
        right = wanted.get("L")
        if not isinstance(left, list) or not isinstance(right, list) or len(left) != len(right):
            return False
        return all(_same_attribute(item, other) for item, other in zip(left, right, strict=True))
    if "M" in current or "M" in wanted:
        return _same_item(current.get("M"), wanted.get("M"))
    return current == wanted


def _decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal, str)):
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _publish_config(
    client: Any,
    table_name: str,
    tenant_id: str,
    seed: dict[str, Any],
    *,
    apply: bool,
) -> int:
    """Publish each ``domains/*.json`` override this tenant ships.

    Every pack is published the same way when it ships a section schema
    (``pack.json`` ``domain_schema``); a pack without one is left to the file
    repository, which ingest reads. The return value counts the domains that
    changed.
    """

    repository = DynamoConfigRepository(client, table_name)
    changed = 0
    for domain, document in _domain_documents(seed):
        if not _publisher_has_schema(repository, domain):
            continue
        stored = repository.read_tenant_config(tenant_id, domain)
        if _config_matches(stored, document):
            continue
        if apply:
            draft = {
                name: value for name, value in document.items() if name not in _DRAFT_SKIP
            }
            publisher = ConfigPublisher(repository)
            publisher.save_draft(tenant_id, domain, draft)
            publisher.publish(tenant_id, domain, published_by="seed_runtime")
        changed += 1
    return changed


def _domain_documents(seed: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """``(domain, document)`` for each ``domains/<domain>.json`` seed file."""

    found: list[tuple[str, dict[str, Any]]] = []
    for name, document in sorted(seed.items()):
        if not name.startswith("domains/") or not isinstance(document, dict):
            continue
        found.append((name.split("/", 1)[1], document))
    return found


def _publisher_has_schema(repository: DynamoConfigRepository, domain: str) -> bool:
    """True when the pack has a section schema the publisher can validate.

    The publisher validates against ``read_domain_schema`` (the file named by
    ``pack.json``), not the legacy ``schema.json``. A pack that ships a section
    schema publishes; one without is left to the file repository.
    """

    try:
        repository.read_domain_schema(domain)
    except (ConfigInvalid, DomainNotFound):
        return False
    return True


def _config_matches(stored: Any, document: dict[str, Any]) -> bool:
    """A missing row (``None`` or ``{}``) is not a match, so the first run publishes."""

    if not isinstance(stored, dict) or not stored:
        return False
    return _allowance(stored) == _allowance(document)


def _allowance(document: dict[str, Any]) -> Decimal | None:
    profiles = document.get("product_profiles")
    if not isinstance(profiles, list):
        return None
    for profile in profiles:
        if not isinstance(profile, dict) or profile.get("id") != PROFILE_ID:
            continue
        return _decimal(profile.get("excursion_allowance_min"))
    return None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Write one demo tenant's runtime seed rows.")
    parser.add_argument("--profile", required=True)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--yes", action="store_true")
    parser.add_argument(
        "--live-contacts",
        action="store_true",
        help="Write PHONE# rows from role/contact SSM demo-number parameters.",
    )
    parser.add_argument(
        "--roles",
        default=None,
        help="Comma-separated roles for --live-contacts, for example driver,qa.",
    )
    parser.add_argument("--stack", default=None, help="Must be this stage's data stack")
    add_stage_argument(parser)
    return parser


def table_names(session: Any, stack: str) -> tuple[str, str]:
    response = session.client("cloudformation", region_name=REGION).describe_stacks(StackName=stack)
    outputs = {
        item.get("OutputKey"): str(item.get("OutputValue") or "").strip()
        for item in response["Stacks"][0].get("Outputs") or []
    }
    tenant = outputs.get("TenantTableName") or ""
    routing = outputs.get("RoutingTableName") or ""
    if not tenant or not routing:
        raise LookupError("TenantTableName and RoutingTableName")
    return tenant, routing


if __name__ == "__main__":
    sys.exit(main())
