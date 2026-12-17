"""Pack workflow metadata tests, including declared infrastructure needs (S-g)."""

from oerf.platform.workflow.registry import load_workflow


def test_fire_contact_queries_are_declared_in_the_pack_manifest() -> None:
    runtime = load_workflow("building_fire_alert").runtime
    assert runtime is not None
    assert runtime.data_access == {
        "fire_context": frozenset({"query_tenant"}),
        "fire_broadcast": frozenset({"query_tenant"}),
        "fire_assess": frozenset({"query_tenant"}),
        "fire_no_response": frozenset({"query_tenant"}),
    }


def test_pack_data_access_is_not_domain_name_hardcoded() -> None:
    from pathlib import Path

    from infra.stacks import compute_stack

    source = Path(compute_stack.__file__).read_text(encoding="utf-8")
    assert 'domain == "building_fire_alert"' not in source


def test_cold_chain_does_not_declare_extra_tenant_queries() -> None:
    runtime = load_workflow("cold_chain_excursion").runtime
    assert runtime is not None
    assert runtime.data_access == {}
