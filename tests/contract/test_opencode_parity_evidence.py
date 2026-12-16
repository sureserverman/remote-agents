"""The OpenCode parity evidence checker owns its inventory and rejects unsafe receipts.

This is a contract test for `scripts/check_opencode_parity.py`, not a live run. It builds a
complete synthetic receipt set in a temporary directory to prove the checker can go green, then
mutates one receipt at a time to prove every required failure mode turns the verdict red:
empty/missing evidence, a removed required case or second surface, duplicates, another revision,
skipped rows, invented cases/facts, redaction leaks, simulated evidence posing as live,
missing controls, wrong CLI version, and earlier external evidence with unchanged or changed
implementation digests.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _ROOT / "scripts" / "check_opencode_parity.py"
_SPEC = importlib.util.spec_from_file_location("check_opencode_parity", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
checker = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = checker
_SPEC.loader.exec_module(checker)

REVISION = "a" * 40
OTHER_REVISION = "b" * 40


def _receipt(case: str, surface: str, **overrides: object) -> dict[str, object]:
    requirement = checker.RELEASE_INVENTORY[case]
    receipt: dict[str, object] = {
        "schema": 1,
        "case": case,
        "surface": surface,
        "source_commit": REVISION,
        "cli_version": checker.EXPECTED_CLI_VERSION,
        "evidence_class": requirement.allowed_classes[0],
        "observed_result": "passed",
        "facts": dict(requirement.facts),
        "controls": {name: "passed" for name in requirement.controls},
    }
    receipt.update(overrides)
    return receipt


def _write_all(directory: Path) -> dict[Path, dict[str, object]]:
    directory.mkdir(parents=True, exist_ok=True)
    written: dict[Path, dict[str, object]] = {}
    for case, requirement in checker.RELEASE_INVENTORY.items():
        for surface in requirement.surfaces:
            receipt = _receipt(case, surface)
            path = directory / f"{case}.{surface}.json"
            path.write_text(json.dumps(receipt, sort_keys=True), encoding="utf-8")
            written[path] = receipt
    return written


def _rewrite(path: Path, receipt: dict[str, object]) -> None:
    path.write_text(json.dumps(receipt, sort_keys=True), encoding="utf-8")


def _report(directory: Path) -> object:
    return checker.check_evidence(directory, REVISION, repo_root=_ROOT)


def _reasons(report: object) -> set[str]:
    return {failure["reason"] for failure in report.failures}


def test_the_inventory_covers_all_eight_release_families_and_both_surfaces() -> None:
    families = {requirement.family for requirement in checker.RELEASE_INVENTORY.values()}
    assert families == {
        "Lifecycle",
        "Recovery",
        "Events",
        "Actions",
        "Queue and commands",
        "Host",
        "Limits",
        "Compatibility",
    }
    assert len(checker.RELEASE_INVENTORY) >= 60
    assert any(
        set(requirement.surfaces) == {"telegram", "console"}
        for requirement in checker.RELEASE_INVENTORY.values()
    )
    assert all(
        requirement.facts and requirement.controls and requirement.floor
        for requirement in checker.RELEASE_INVENTORY.values()
    )


def test_complete_valid_receipts_are_green_and_every_required_case_matters(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    written = _write_all(evidence)
    report = _report(evidence)
    assert report.verdict == "green", report.as_dict()
    assert report.required == report.covered == len(written)
    assert not report.failures and not report.uncovered

    # Removing one required case/surface pair turns the verdict red everywhere in the inventory.
    for path in written:
        saved = path.read_text(encoding="utf-8")
        path.unlink()
        red = _report(evidence)
        assert red.verdict == "red", f"removing {path.name} left the verdict green"
        assert red.uncovered, f"removing {path.name} reported no uncovered case"
        path.write_text(saved, encoding="utf-8")


def test_empty_or_missing_evidence_is_red(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    assert _report(empty).verdict == "red"
    assert "no_evidence" in _reasons(_report(empty))
    missing = tmp_path / "missing"
    assert _report(missing).verdict == "red"
    assert "no_evidence" in _reasons(_report(missing))


def test_absent_second_surface_is_red(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    written = _write_all(evidence)
    path = evidence / "actions.permission_once.console.json"
    assert path in written
    path.unlink()
    report = _report(evidence)
    assert report.verdict == "red"
    assert {"case": "actions.permission_once", "surface": "console"} in report.uncovered


def test_duplicate_receipt_is_red(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence)
    source = evidence / "actions.permission_once.telegram.json"
    duplicate = evidence / "duplicate-copy.json"
    duplicate.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    report = _report(evidence)
    assert report.verdict == "red"
    assert "duplicate" in _reasons(report)


def test_unrelated_revision_is_red(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence)
    path = evidence / "lifecycle.fresh_origin.host.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["source_commit"] = OTHER_REVISION
    _rewrite(path, receipt)
    report = _report(evidence)
    assert report.verdict == "red"
    assert "unrelated_revision" in _reasons(report)


def test_skipped_receipt_is_red(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence)
    path = evidence / "events.completion_final_words.telegram.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["observed_result"] = "skipped"
    _rewrite(path, receipt)
    report = _report(evidence)
    assert report.verdict == "red"
    assert "skipped" in _reasons(report)


def test_invented_case_surface_and_fact_are_red(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence)
    invented = evidence / "invented.json"
    invented_receipt = _receipt("lifecycle.fresh_origin", "host")
    invented_receipt["case"] = "lifecycle.invented_case"
    invented.write_text(json.dumps(invented_receipt), encoding="utf-8")
    report = _report(evidence)
    assert report.verdict == "red"
    assert "invented_case" in _reasons(report)

    invented.write_text(json.dumps(_receipt("lifecycle.fresh_origin", "web")), encoding="utf-8")
    report = _report(evidence)
    assert report.verdict == "red"
    assert "invented_surface" in _reasons(report)

    invented.unlink()
    path = evidence / "lifecycle.fresh_origin.host.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["facts"]["invented_fact"] = True
    _rewrite(path, receipt)
    report = _report(evidence)
    assert report.verdict == "red"
    assert "invented_fact" in _reasons(report)


@pytest.mark.parametrize(
    "evidence_class",
    [
        "https://example.invalid/auth/connect/secret-token",
        "password=hunter2",
        "echo proof",
        "line one\nline two",
    ],
)
def test_redaction_failing_receipt_is_red(tmp_path: Path, evidence_class: str) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence)
    path = evidence / "actions.permission_once.telegram.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["evidence_class"] = evidence_class
    _rewrite(path, receipt)
    report = _report(evidence)
    assert report.verdict == "red"
    assert any(reason.startswith("redaction_failure") for reason in _reasons(report))


def test_redaction_rejects_raw_content_keys_and_safe_fields_are_exempt(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence)
    path = evidence / "actions.permission_once.telegram.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["transcript"] = "agent said something private"
    _rewrite(path, receipt)
    report = _report(evidence)
    assert report.verdict == "red"
    assert "invented_fields" in _reasons(report)
    assert not checker._redaction_issue({"facts": {"note": "safe short phrase"}})


def test_simulated_as_live_is_red(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence)
    path = evidence / "lifecycle.fresh_origin.host.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["evidence_class"] = "simulated"
    _rewrite(path, receipt)
    report = _report(evidence)
    assert report.verdict == "red"
    assert "simulated_as_live" in _reasons(report)


def test_missing_control_and_version_mismatch_are_red(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence)
    path = evidence / "events.permission_ask.telegram.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["controls"]["positive"] = "failed"
    _rewrite(path, receipt)
    report = _report(evidence)
    assert report.verdict == "red"
    assert "control_not_passed:positive" in _reasons(report)

    receipt["controls"]["positive"] = "passed"
    receipt["cli_version"] = "opencode v1.18.16"
    _rewrite(path, receipt)
    report = _report(evidence)
    assert report.verdict == "red"
    assert "version_mismatch" in _reasons(report)


def test_earlier_external_evidence_is_labeled_and_digest_mismatch_is_red(
    tmp_path: Path,
) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence)
    digests = checker.implementation_digests(_ROOT, REVISION)
    for surface in ("telegram", "console"):
        path = evidence / f"host.od11_external_receipt_and_signoff.{surface}.json"
        receipt = json.loads(path.read_text(encoding="utf-8"))
        receipt["source_commit"] = OTHER_REVISION
        receipt["evidence_class"] = "external_observation"
        receipt["earlier_evidence"] = True
        receipt["implementation_digests"] = digests
        _rewrite(path, receipt)
    report = _report(evidence)
    assert report.verdict == "green", report.as_dict()
    assert len(report.earlier_evidence) == 2
    assert all("earlier" in row["label"] for row in report.earlier_evidence)
    assert all(
        row["earlier"] for row in report.qualified_cases if row["case"].startswith("host.od11")
    )

    changed = copy.deepcopy(digests)
    first_key = sorted(changed)[0]
    changed[first_key] = "0" * 64
    for surface in ("telegram", "console"):
        path = evidence / f"host.od11_external_receipt_and_signoff.{surface}.json"
        receipt = json.loads(path.read_text(encoding="utf-8"))
        receipt["implementation_digests"] = changed
        _rewrite(path, receipt)
    report = _report(evidence)
    assert report.verdict == "red"
    assert "earlier_evidence_digest_mismatch" in _reasons(report)


def test_earlier_evidence_cannot_cover_a_local_case(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence)
    path = evidence / "lifecycle.fresh_origin.host.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["source_commit"] = OTHER_REVISION
    receipt["evidence_class"] = "external_observation"
    receipt["earlier_evidence"] = True
    receipt["implementation_digests"] = checker.implementation_digests(_ROOT, REVISION)
    _rewrite(path, receipt)
    report = _report(evidence)
    assert report.verdict == "red"
    assert "unrelated_revision" in _reasons(report)


def test_cli_exits_zero_only_for_a_green_verdict(tmp_path: Path, capsys) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence)
    assert checker.main(["--evidence", str(evidence), "--revision", REVISION]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["verdict"] == "green"
    assert output["required"] == output["covered"]
    assert "http://" not in json.dumps(output)
    (evidence / "actions.permission_once.telegram.json").unlink()
    assert checker.main(["--evidence", str(evidence), "--revision", REVISION]) == 1
    output = json.loads(capsys.readouterr().out)
    assert output["verdict"] == "red"


def test_the_script_runs_as_the_documented_plan_command(tmp_path: Path) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence)
    result = subprocess.run(
        [
            sys.executable,
            str(_SCRIPT),
            "--evidence",
            str(evidence),
            "--revision",
            REVISION,
        ],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["verdict"] == "green"
