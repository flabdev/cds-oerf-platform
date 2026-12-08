"""The tenant command prints a plan and does not call AWS unless --yes."""

import pytest

from scripts.provision_tenant import main


def test_dry_run_prints_the_plan(capsys) -> None:
    assert main(["--tenant", "t9", "--domain", "cold_chain_excursion"]) == 0
    printed = capsys.readouterr().out
    assert '"operation": "provision"' in printed
    assert "cold_chain_excursion" in printed


def test_unknown_domain_and_bad_id_fail_before_a_write(capsys) -> None:
    assert main(["--tenant", "T9", "--domain", "cold_chain_excursion"]) == 2
    assert main(["--tenant", "t9", "--domain", "missing_pack"]) == 2
    assert capsys.readouterr().err


def test_config_delete_plan_is_explicit() -> None:
    from scripts.provision_tenant import plan

    assert plan("t9", [], delete_config=True) == {
        "tenant_id": "t9",
        "operation": "delete_config",
    }


def test_write_requires_a_stage_before_touching_aws(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("STAGE", raising=False)
    monkeypatch.delenv("ALLOW_MAIN", raising=False)
    try:
        main([
            "--tenant", "t9", "--domain", "cold_chain_excursion", "--yes", "--table", "tenant"
        ])
    except SystemExit as exc:
        assert "stage is required" in str(exc)
    else:
        raise AssertionError("a write without --stage must be refused")


def test_legacy_ambiguous_delete_flag_is_not_accepted(capsys) -> None:
    try:
        main(["--tenant", "t9", "--delete", "--yes", "--stage", "dev", "--table", "tenant"])
    except SystemExit as exc:
        assert exc.code == 2
    else:
        raise AssertionError("--delete must be replaced by --delete-config")