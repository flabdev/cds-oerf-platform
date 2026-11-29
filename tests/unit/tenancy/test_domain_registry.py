"""Domain resolution from the tenant subscription and the device row."""

from __future__ import annotations

import pytest

from oerf.platform.tenancy.config_resolver import FileConfigRepository
from oerf.platform.tenancy.dynamo_config import DynamoConfigRepository
from oerf.platform.tenancy.registry import (
    DeviceBinding,
    DomainResolutionError,
    TenantDomains,
    resolve_domain,
)
from tests.unit.support.fake_dynamo import FakeDynamoClient


def test_seeded_tenants_expose_their_domain_list() -> None:
    reader = FileConfigRepository()

    for tenant_id in ("t1", "t2", "sbx"):
        assert reader.domains(tenant_id) == ("cold_chain_excursion",)
        assert reader.subscribed_domains(tenant_id) == {"cold_chain_excursion"}


def test_the_dynamo_reader_keeps_subscription_order() -> None:
    repository = DynamoConfigRepository(FakeDynamoClient(), "tenant")
    repository.register_tenant("t9", ["building_fire_alert", "cold_chain_excursion"])

    assert repository.domains("t9") == ("building_fire_alert", "cold_chain_excursion")
    assert repository.domains("missing") == ()


def test_the_device_domain_wins() -> None:
    tenant = TenantDomains("t1", ("cold_chain_excursion", "building_fire_alert"))
    device = DeviceBinding(
        "t1",
        domain="building_fire_alert",
        subject_type="building",
        subject_id="B-1",
    )

    assert resolve_domain(tenant, device) == "building_fire_alert"


def test_a_single_subscription_is_the_fallback() -> None:
    tenant = TenantDomains("t1", ("cold_chain_excursion",))
    device = DeviceBinding("t1", domain="  ", shipment_id="PH-2841")

    assert resolve_domain(tenant, device) == "cold_chain_excursion"


def test_several_domains_and_no_device_domain_raise() -> None:
    tenant = TenantDomains("t1", ("cold_chain_excursion", "building_fire_alert"))

    with pytest.raises(DomainResolutionError):
        resolve_domain(tenant, DeviceBinding("t1"))


def test_an_unsubscribed_domain_raises() -> None:
    tenant = TenantDomains("t1", ("cold_chain_excursion",))
    device = DeviceBinding("t1", domain="building_fire_alert")

    with pytest.raises(DomainResolutionError):
        resolve_domain(tenant, device)


def test_a_device_of_another_tenant_cannot_resolve() -> None:
    tenant = TenantDomains("t2", ("cold_chain_excursion",))
    device = DeviceBinding("t1", domain="cold_chain_excursion", shipment_id="PH-2841")

    with pytest.raises(DomainResolutionError):
        resolve_domain(tenant, device)
