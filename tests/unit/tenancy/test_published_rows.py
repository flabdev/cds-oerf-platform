"""Published PROFILE, CHANNELS, CADENCE, COMMS, and PLATFORM#SETTINGS rows."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from oerf.platform.cadence.policy import load_policies
from oerf.platform.tenancy.config_errors import ConfigInvalid, DomainNotFound
from oerf.platform.tenancy.dynamo_config import DynamoConfigRepository
from oerf.platform.tenancy.lifecycle import (
    check_domains,
    delete_tenant_config,
    provision,
    reject_secrets,
)
from oerf.platform.tenancy.published import (
    WHATSAPP_PHONE_PARAM,
    ChannelAccount,
    DynamoRows,
    MemoryRows,
    eligible_priority,
    load_message_catalog,
    packaged_channels,
    platform_settings,
    policies_for,
    resolve_channels,
    resolve_profile,
    version_pins,
    write_versioned,
)
from oerf.platform.tenancy.publisher import ConfigPublisher
from tests.unit.support.fake_dynamo import FakeDynamoClient

CLOCK = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)


def test_packaged_profile_keeps_the_seed_timezone_and_no_country() -> None:
    profile = resolve_profile("t1")

    assert profile.time_zone == "Asia/Kolkata"
    assert profile.locale == "en"
    assert profile.country == ""
    assert profile.region == ""
    assert profile.source == "packaged"


def test_packaged_channels_name_the_existing_parameter_and_file_priority() -> None:
    account = packaged_channels("t1")

    assert account.version == 0
    assert account.whatsapp_phone_id_param == WHATSAPP_PHONE_PARAM
    assert account.whatsapp_account_param == ""
    assert account.priority[0] == "whatsapp"
    assert "voice" in account.priority
    assert account.source == "packaged"


def test_router_drops_a_channel_the_account_does_not_list() -> None:
    from oerf.platform.channels.router import _eligible

    chosen = _eligible(
        "t1",
        ["WHATSAPP", "SMS"],
        {
            "country": "ZZ",
            "version": 1,
            "priority": ["sms"],
            "locale": "en",
            "whatsapp_phone_id_param": WHATSAPP_PHONE_PARAM,
            "whatsapp_account_param": "",
            "source": "dynamo",
        },
    )

    assert chosen == ["SMS"]


def test_a_channel_missing_from_the_country_row_is_not_eligible() -> None:
    account = ChannelAccount(
        country="ZZ",
        version=2,
        priority=["whatsapp", "email"],
        locale="en",
        source="dynamo",
    )

    assert eligible_priority(["WHATSAPP", "SMS", "EMAIL"], account) == ["WHATSAPP", "EMAIL"]


def test_published_cadence_replaces_one_policy_and_a_missing_row_stays_packaged() -> None:
    packaged = load_policies()["critical_field"].model_dump()
    packaged["exhaust_after"] = "PT9M"
    store = MemoryRows(cadence={("t1", "critical_field"): {"version": 4, "policy": packaged}})

    resolved = policies_for("t1", store=store)

    assert resolved["critical_field"].exhaust_after == "PT9M"
    packaged_partner = load_policies()["partner_request"].exhaust_after
    assert resolved["partner_request"].exhaust_after == packaged_partner
    assert policies_for("t1")["critical_field"].exhaust_after != "PT9M"


def test_published_comms_row_replaces_the_catalog() -> None:
    packaged = load_message_catalog("t1")
    store = MemoryRows(
        comms={
            ("t1", "default"): {
                "version": 3,
                "messages": {"driver_checkin": {"sms": "from-the-row"}},
            }
        }
    )

    loaded = load_message_catalog("t1", store=store)

    assert packaged["source"] == "packaged"
    assert packaged["version"] == 0
    assert loaded["source"] == "dynamo"
    assert loaded["version"] == 3
    assert loaded["messages"]["driver_checkin"]["sms"] == "from-the-row"


def test_comms_is_keyed_by_domain() -> None:
    """B3 #113: two domains of one tenant must not share a message catalog."""

    store = MemoryRows(
        comms={
            ("t1", "cold_chain_excursion#default"): {
                "version": 2,
                "messages": {"driver_checkin": {"sms": "cold"}},
            },
            ("t1", "building_fire_alert#default"): {
                "version": 5,
                "messages": {"resident_alert": {"whatsapp": "fire"}},
            },
        }
    )

    cold = load_message_catalog("t1", store=store, domain="cold_chain_excursion")
    fire = load_message_catalog("t1", store=store, domain="building_fire_alert")

    assert cold["source"] == "dynamo"
    assert cold["version"] == 2
    assert cold["messages"]["driver_checkin"]["sms"] == "cold"
    assert fire["source"] == "dynamo"
    assert fire["version"] == 5
    assert fire["messages"]["resident_alert"]["whatsapp"] == "fire"


def test_missing_platform_settings_keep_the_current_constants() -> None:
    settings = platform_settings(None)

    assert settings.dedupe_ttl_days == 7
    assert settings.media_url_ttl_seconds == 300
    assert settings.opt_out_keywords == ("STOP", "UNSUBSCRIBE")
    assert settings.sandbox_audience_tenant == "t1"
    assert settings.media_region
    assert settings.source == "packaged"


def test_platform_settings_row_overrides_keywords_and_ttl() -> None:
    settings = platform_settings(
        MemoryRows(
            settings={
                "dedupe_ttl_days": 9,
                "media_url_ttl_seconds": 120,
                "opt_out_keywords": ["STOP", "CANCEL"],
                "sandbox_audience_tenant": "t1",
            }
        )
    )

    assert settings.dedupe_ttl_days == 9
    assert settings.media_url_ttl_seconds == 120
    assert settings.opt_out_keywords == ("STOP", "CANCEL")
    assert settings.source == "dynamo"


def test_dynamo_cadence_row_round_trips_the_active_version() -> None:
    packaged = load_policies()["critical_field"].model_dump()
    packaged["exhaust_after"] = "PT9M"
    client = FakeDynamoClient()
    write_versioned(
        client,
        "tenant",
        "t1",
        "CADENCE#critical_field",
        {"policy": packaged},
        version=4,
    )

    found = DynamoRows(client, "tenant").cadence("t1", "critical_field")

    assert found is not None
    assert found["version"] == 4
    assert found["policy"]["exhaust_after"] == "PT9M"


def test_version_pins_use_zero_for_packaged_files() -> None:
    pins = version_pins("t1", config_version=1)

    assert pins.config == 1
    assert pins.channels == 0
    assert pins.comms == 0
    assert pins.cadence["critical_field"] == 0


def test_provision_publishes_once_and_rejects_an_unknown_domain() -> None:
    client = FakeDynamoClient()
    repository = DynamoConfigRepository(client, "tenant")
    publisher = ConfigPublisher(repository, clock=lambda: CLOCK)

    created = provision(
        repository,
        "t9",
        ["cold_chain_excursion"],
        actor="tester",
        publisher=publisher,
    )
    again = provision(
        repository,
        "t9",
        ["cold_chain_excursion"],
        actor="tester",
        publisher=publisher,
    )

    assert created["published"] == [{"domain": "cold_chain_excursion", "version": 1}]
    assert again["published"] == []
    assert created["audit"]["operation"] == "register_tenant"
    with pytest.raises(DomainNotFound):
        check_domains(["missing_pack"])
    with pytest.raises(ConfigInvalid):
        provision(repository, "T9", ["cold_chain_excursion"], actor="tester")
    with pytest.raises(ConfigInvalid):
        reject_secrets({"tenant_id": "t9", "domains": ["cold_chain_excursion"], "phone": "no"})


def test_published_profile_country_selects_its_channel_row() -> None:
    store = MemoryRows(
        profiles={"t1": {"country": "ZZ", "locale": "en", "time_zone": "UTC"}},
        channels={
            ("t1", ""): {"version": 1, "priority": ["sms"], "locale": "en"},
            ("t1", "ZZ"): {"version": 2, "priority": ["whatsapp"], "locale": "en"},
        },
    )

    account = resolve_channels("t1", store)
    override = resolve_channels("t1", store, country="")

    assert account.country == "ZZ"
    assert account.version == 2
    assert account.priority == ["whatsapp"]
    assert account.source == "dynamo"
    assert override.country == ""
    assert override.version == 1
    assert override.priority == ["sms"]


def test_delete_removes_only_that_tenant() -> None:
    client = FakeDynamoClient()
    repository = DynamoConfigRepository(client, "tenant")
    repository.register_tenant("t9", ["cold_chain_excursion"])
    repository.register_tenant("t2", ["cold_chain_excursion"])

    deleted = delete_tenant_config(client, "tenant", "t9")

    assert deleted == 1
    assert repository.domains("t9") == ()
    assert repository.domains("t2") == ("cold_chain_excursion",)


def test_delete_follows_every_query_page() -> None:
    client = _PagingTenantClient()

    deleted = delete_tenant_config(client, "tenant", "t9")

    assert deleted == 2
    assert len(client.queries) == 2
    assert client.queries[1]["ExclusiveStartKey"] == {"pk": {"S": "TENANT#t9"}, "sk": {"S": "META"}}
    assert ("tenant", "TENANT#t9", "META") not in client.items
    assert ("tenant", "TENANT#t9", "PROFILE") not in client.items
    assert ("tenant", "TENANT#t2", "META") in client.items


class _PagingTenantClient:
    """Two query pages for one tenant, plus a row that must stay."""

    def __init__(self) -> None:
        self.items = {
            ("tenant", "TENANT#t9", "META"): {
                "pk": {"S": "TENANT#t9"},
                "sk": {"S": "META"},
            },
            ("tenant", "TENANT#t9", "PROFILE"): {
                "pk": {"S": "TENANT#t9"},
                "sk": {"S": "PROFILE"},
            },
            ("tenant", "TENANT#t2", "META"): {
                "pk": {"S": "TENANT#t2"},
                "sk": {"S": "META"},
            },
        }
        self.queries: list[dict] = []

    def query(self, **kwargs: object) -> dict:
        self.queries.append(kwargs)
        if kwargs.get("ExclusiveStartKey") is None:
            return {
                "Items": [self.items[("tenant", "TENANT#t9", "META")]],
                "LastEvaluatedKey": {"pk": {"S": "TENANT#t9"}, "sk": {"S": "META"}},
            }
        return {"Items": [self.items[("tenant", "TENANT#t9", "PROFILE")]]}

    def delete_item(self, *, TableName: str, Key: dict, **_: object) -> dict:
        self.items.pop((TableName, Key["pk"]["S"], Key["sk"]["S"]), None)
        return {}


def test_version_pins_are_honoured_for_cadence_comms_and_channels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B8: publishing a newer ACTIVE version does not alter an open pinned incident."""

    from oerf.platform.cadence.engage import compute_rung
    from oerf.platform.channels import router
    from oerf.platform.tenancy.published import (
        catalog_for,
        pinned_channels_version,
        pinned_comms_version,
    )

    client = FakeDynamoClient()
    base = load_policies()["critical_field"].model_dump()
    v1_cadence = {**base, "exhaust_after": "PT11M"}
    v2_cadence = {**base, "exhaust_after": "PT25M"}
    write_versioned(
        client, "tenant", "t1", "CADENCE#critical_field", {"policy": v1_cadence}, version=1
    )
    write_versioned(
        client, "tenant", "t1", "CADENCE#critical_field", {"policy": v2_cadence}, version=2
    )

    write_versioned(
        client,
        "tenant",
        "t1",
        "COMMS#default",
        {"messages": {"driver_checkin": {"text": "v1 prompt"}}},
        version=1,
    )
    write_versioned(
        client,
        "tenant",
        "t1",
        "COMMS#default",
        {"messages": {"driver_checkin": {"text": "v2 prompt"}}},
        version=2,
    )

    write_versioned(
        client,
        "tenant",
        "t1",
        "CHANNELS#IN",
        {"priority": ["whatsapp"], "locale": "en-IN"},
        version=1,
    )
    write_versioned(
        client,
        "tenant",
        "t1",
        "CHANNELS#IN",
        {"priority": ["sms", "email"], "locale": "en-IN"},
        version=2,
    )

    store = DynamoRows(client, "tenant")

    # 1. Cadence pins: v1 pin gets PT11M, v0 pin keeps packaged, unpinned gets ACTIVE v2.
    assert policies_for("t1", store=store)["critical_field"].exhaust_after == "PT25M"
    assert (
        policies_for("t1", store=store, versions={"critical_field": 1})[
            "critical_field"
        ].exhaust_after
        == "PT11M"
    )
    assert (
        policies_for("t1", store=store, versions={"critical_field": 0})[
            "critical_field"
        ].exhaust_after
        == base["exhaust_after"]
    )

    # Engagement cadence step honours workflow["published_versions"]["cadence"].
    now = CLOCK
    v1_rung = compute_rung(
        {
            "tenant_id": "t1",
            "policy_id": "critical_field",
            "role": "driver",
            "published_versions": {"cadence": {"critical_field": 1}},
            "history": [],
        },
        now,
        store=store,
    )
    v2_rung = compute_rung(
        {
            "tenant_id": "t1",
            "policy_id": "critical_field",
            "role": "driver",
            "published_versions": {"cadence": {"critical_field": 2}},
            "history": [],
        },
        now,
        store=store,
    )
    # Rung 1 succeeds on both; at +12m v1 (PT11M) is exhausted while v2 (PT25M) is not.
    exhausted_v1 = compute_rung(
        {
            **v1_rung,
            "history": [{"rung": 1, "sent_at": now.isoformat()}],
        },
        now + timedelta(minutes=12),
        store=store,
    )
    active_v2 = compute_rung(
        {
            **v2_rung,
            "history": [{"rung": 1, "sent_at": now.isoformat()}],
        },
        now + timedelta(minutes=12),
        store=store,
    )
    assert exhausted_v1["cadence"]["exhausted"] is True
    assert active_v2["cadence"]["exhausted"] is False

    # 2. Comms pins: v1 gets v1 catalog, v0 keeps packaged fallback, unpinned gets ACTIVE v2.
    assert (
        load_message_catalog("t1", store=store)["messages"]["driver_checkin"]["text"]
        == "v2 prompt"
    )
    assert (
        load_message_catalog("t1", store=store, version=1)["messages"]["driver_checkin"]["text"]
        == "v1 prompt"
    )
    assert load_message_catalog("t1", store=store, version=0)["source"] == "packaged"

    monkeypatch.setattr("oerf.platform.tenancy.published.published_store_from_env", lambda: store)
    fallback_catalog = {"source": "packaged", "messages": {"driver_checkin": {"text": "pack"}}}
    assert (
        catalog_for(
            "t1",
            fallback_catalog,
            version=pinned_comms_version({"published_versions": {"comms": 1}}),
        )["messages"]["driver_checkin"]["text"]
        == "v1 prompt"
    )
    assert (
        catalog_for(
            "t1",
            fallback_catalog,
            version=pinned_comms_version({"published_versions": {"comms": 0}}),
        )
        is fallback_catalog
    )

    # 3. Channels pins: v1 pin allows only whatsapp, v0 keeps packaged, unpinned gets ACTIVE v2.
    assert resolve_channels("t1", store, country="IN").priority == ["sms", "email"]
    assert resolve_channels("t1", store, country="IN", version=1).priority == ["whatsapp"]
    assert resolve_channels("t1", store, country="IN", version=0).source == "packaged"

    # Channel router _eligible honours pinned channels version from the event.
    client.put_item(
        TableName="tenant",
        Item={
            "pk": {"S": "TENANT#t1"},
            "sk": {"S": "PROFILE"},
            "document": {"S": json.dumps({"country": "IN", "locale": "en-IN", "time_zone": "UTC"})},
        },
    )
    assert router._eligible(
        "t1",
        ["WHATSAPP", "SMS", "EMAIL"],
        None,
        version=pinned_channels_version({"published_versions": {"channels": 1}}),
    ) == ["WHATSAPP"]
    assert router._eligible(
        "t1",
        ["WHATSAPP", "SMS", "EMAIL"],
        None,
        version=pinned_channels_version({"published_versions": {"channels": 2}}),
    ) == ["SMS", "EMAIL"]
