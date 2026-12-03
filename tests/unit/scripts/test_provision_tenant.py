"""The tenant command prints a plan and does not call AWS unless --yes."""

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
