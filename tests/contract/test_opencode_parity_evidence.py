"""The OpenCode parity evidence checker owns its inventory and rejects unsafe receipts.

This is a contract test for `scripts/check_opencode_parity.py`, not a live run. It builds a
complete synthetic receipt set against real Git commits created in a temporary repository, then
mutates one receipt at a time to prove every required failure mode turns the verdict red:
empty/missing evidence, a removed required case or second surface, duplicates, unknown or
unrelated revisions, missing implementation files, invalid/changed digests, skipped rows,
invented fields/cases/facts, redaction leaks (including inside digest fields), simulated
evidence posing as live, missing/failed controls, wrong CLI version, non-ancestor earlier
evidence, and a failed managed-phone control observation masquerading as success.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _ROOT / "scripts" / "check_opencode_parity.py"
_SPEC = importlib.util.spec_from_file_location("check_opencode_parity", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
checker = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = checker
_SPEC.loader.exec_module(checker)


def _git(repo: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo), *args],
        text=True,
        timeout=30,
    ).strip()


def _commit(repo: Path, message: str) -> str:
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, timeout=30)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Parity Test",
            "-c",
            "user.email=parity@example.invalid",
            "commit",
            "-q",
            "-m",
            message,
        ],
        check=True,
        timeout=30,
    )
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture(scope="module")
def repo(tmp_path_factory: pytest.TempPathFactory) -> SimpleNamespace:
    root = tmp_path_factory.mktemp("parity-git")
    for relative in checker.RELEVANT_IMPLEMENTATION_PATHS:
        destination = root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(_ROOT / relative, destination)
    (root / "README.txt").write_text("base\n", encoding="utf-8")
    _git(root, "init", "-q", "--template=")
    earlier = _commit(root, "base")
    (root / "README.txt").write_text("revision\n", encoding="utf-8")
    revision = _commit(root, "revision")
    config = root / "src/remote_agents/config.py"
    original = config.read_text(encoding="utf-8")
    config.write_text(original + "\n# changed implementation\n", encoding="utf-8")
    changed = _commit(root, "changed implementation")
    removed = root / checker.RELEVANT_IMPLEMENTATION_PATHS[-1]
    removed_text = removed.read_text(encoding="utf-8")
    removed.unlink()
    missing_target = _commit(root, "missing relevant file")
    removed.write_text(removed_text, encoding="utf-8")
    restored = _commit(root, "restored relevant file")
    tree = _git(root, "rev-parse", f"{revision}^{{tree}}")
    orphan = subprocess.check_output(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Parity Test",
            "-c",
            "user.email=parity@example.invalid",
            "commit-tree",
            tree,
            "-m",
            "orphan",
        ],
        text=True,
        timeout=30,
    ).strip()
    return SimpleNamespace(
        path=root,
        earlier=earlier,
        revision=revision,
        changed=changed,
        missing_target=missing_target,
        restored=restored,
        orphan=orphan,
    )


def _receipt(
    case: str, surface: str, repo: SimpleNamespace, **overrides: object
) -> dict[str, object]:
    requirement = checker.RELEASE_INVENTORY[case]
    receipt: dict[str, object] = {
        "schema": 1,
        "case": case,
        "surface": surface,
        "source_commit": repo.revision,
        "cli_version": checker.EXPECTED_CLI_VERSION,
        "evidence_class": requirement.allowed_classes[0],
        "observed_result": "passed",
        "facts": dict(requirement.facts),
        "controls": {name: "passed" for name in requirement.controls},
    }
    receipt.update(overrides)
    return receipt


def _current_repo() -> SimpleNamespace:
    head = subprocess.check_output(
        ["git", "-C", str(_ROOT), "rev-parse", "HEAD"], text=True, timeout=30
    ).strip()
    return SimpleNamespace(path=_ROOT, revision=head, earlier=head, changed=head)


def _write_all(
    directory: Path, repo: SimpleNamespace | None = None, *, revision: str | None = None
) -> dict[Path, dict[str, object]]:
    repo = repo or _current_repo()
    directory.mkdir(parents=True, exist_ok=True)
    written: dict[Path, dict[str, object]] = {}
    for case, requirement in checker.RELEASE_INVENTORY.items():
        for surface in requirement.surfaces:
            receipt = _receipt(case, surface, repo)
            receipt["source_commit"] = revision or repo.revision
            path = directory / f"{case}.{surface}.json"
            path.write_text(json.dumps(receipt, sort_keys=True), encoding="utf-8")
            written[path] = receipt
    return written


def _rewrite(path: Path, receipt: dict[str, object]) -> None:
    path.write_text(json.dumps(receipt, sort_keys=True), encoding="utf-8")


def _report(directory: Path, repo: SimpleNamespace, *, revision: str | None = None) -> object:
    return checker.check_evidence(directory, revision or repo.revision, repo_root=repo.path)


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
    assert (
        "draft_observed_before_loss"
        in checker.RELEASE_INVENTORY["recovery.draft_loss_documented"].facts
    )


def test_complete_valid_receipts_are_green_and_every_required_case_matters(
    tmp_path: Path, repo: SimpleNamespace
) -> None:
    evidence = tmp_path / "evidence"
    written = _write_all(evidence, repo)
    report = _report(evidence, repo)
    assert report.verdict == "green", report.as_dict()
    assert report.required == report.covered == len(written)
    assert not report.failures and not report.uncovered

    # Removing one required case/surface pair turns the verdict red everywhere in the inventory.
    for path in written:
        saved = path.read_text(encoding="utf-8")
        path.unlink()
        red = _report(evidence, repo)
        assert red.verdict == "red", f"removing {path.name} left the verdict green"
        assert red.uncovered, f"removing {path.name} reported no uncovered case"
        path.write_text(saved, encoding="utf-8")


def test_empty_or_missing_evidence_is_red(tmp_path: Path, repo: SimpleNamespace) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    assert _report(empty, repo).verdict == "red"
    assert "no_evidence" in _reasons(_report(empty, repo))
    missing = tmp_path / "missing"
    assert _report(missing, repo).verdict == "red"
    assert "no_evidence" in _reasons(_report(missing, repo))


def test_absent_second_surface_is_red(tmp_path: Path, repo: SimpleNamespace) -> None:
    evidence = tmp_path / "evidence"
    written = _write_all(evidence, repo)
    path = evidence / "actions.permission_once.console.json"
    assert path in written
    path.unlink()
    report = _report(evidence, repo)
    assert report.verdict == "red"
    assert {"case": "actions.permission_once", "surface": "console"} in report.uncovered


def test_duplicate_receipt_is_red(tmp_path: Path, repo: SimpleNamespace) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence, repo)
    source = evidence / "actions.permission_once.telegram.json"
    duplicate = evidence / "duplicate-copy.json"
    duplicate.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    report = _report(evidence, repo)
    assert report.verdict == "red"
    assert "duplicate" in _reasons(report)


def test_unknown_and_unrelated_revisions_are_red(tmp_path: Path, repo: SimpleNamespace) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence, repo)
    path = evidence / "lifecycle.fresh_origin.host.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["source_commit"] = repo.earlier
    _rewrite(path, receipt)
    report = _report(evidence, repo)
    assert report.verdict == "red"
    assert "unrelated_revision" in _reasons(report)

    receipt["source_commit"] = "b" * 40
    _rewrite(path, receipt)
    report = _report(evidence, repo)
    assert report.verdict == "red"
    assert "unknown_source_commit" in _reasons(report)

    assert _report(evidence, repo, revision="b" * 40).verdict == "red"
    assert "unknown_revision" in _reasons(_report(evidence, repo, revision="b" * 40))


def test_missing_implementation_files_in_either_revision_are_red(
    tmp_path: Path, repo: SimpleNamespace
) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence, repo)
    assert _report(evidence, repo, revision=repo.missing_target).verdict == "red"
    assert any(
        reason.startswith("missing_implementation_file")
        for reason in _reasons(_report(evidence, repo, revision=repo.missing_target))
    )

    _write_all(evidence, repo, revision=repo.restored)
    path = evidence / "lifecycle.fresh_origin.host.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["source_commit"] = repo.missing_target
    receipt["evidence_class"] = "external_observation"
    receipt["earlier_evidence"] = True
    receipt["implementation_digests"] = checker.implementation_digests(repo.path, repo.restored)
    _rewrite(path, receipt)
    report = _report(evidence, repo, revision=repo.restored)
    assert report.verdict == "red"
    assert "missing_implementation_file" in _reasons(report)


def test_skipped_receipt_is_red(tmp_path: Path, repo: SimpleNamespace) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence, repo)
    path = evidence / "events.completion_final_words.telegram.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["observed_result"] = "skipped"
    _rewrite(path, receipt)
    report = _report(evidence, repo)
    assert report.verdict == "red"
    assert "skipped" in _reasons(report)


def test_invented_case_surface_and_fact_are_red(tmp_path: Path, repo: SimpleNamespace) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence, repo)
    invented = evidence / "invented.json"
    invented_receipt = _receipt("lifecycle.fresh_origin", "host", repo)
    invented_receipt["case"] = "lifecycle.invented_case"
    invented.write_text(json.dumps(invented_receipt), encoding="utf-8")
    report = _report(evidence, repo)
    assert report.verdict == "red"
    assert "invented_case" in _reasons(report)

    invented.write_text(
        json.dumps(_receipt("lifecycle.fresh_origin", "web", repo)), encoding="utf-8"
    )
    report = _report(evidence, repo)
    assert report.verdict == "red"
    assert "invented_surface" in _reasons(report)

    invented.unlink()
    path = evidence / "lifecycle.fresh_origin.host.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["facts"]["invented_fact"] = True
    _rewrite(path, receipt)
    report = _report(evidence, repo)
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
def test_redaction_failing_receipt_is_red(
    tmp_path: Path, repo: SimpleNamespace, evidence_class: str
) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence, repo)
    path = evidence / "actions.permission_once.telegram.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["evidence_class"] = evidence_class
    _rewrite(path, receipt)
    report = _report(evidence, repo)
    assert report.verdict == "red"
    assert any(reason.startswith("redaction_failure") for reason in _reasons(report))


def test_redaction_rejects_raw_content_keys_and_digest_leaks(
    tmp_path: Path, repo: SimpleNamespace
) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence, repo)
    path = evidence / "actions.permission_once.telegram.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["transcript"] = "agent said something private"
    _rewrite(path, receipt)
    report = _report(evidence, repo)
    assert report.verdict == "red"
    assert "invented_fields" in _reasons(report)
    assert not checker._redaction_issue({"facts": {"note": "safe short phrase"}})

    receipt = json.loads((evidence / "lifecycle.fresh_origin.host.json").read_text())
    receipt["implementation_digests"] = {"invalid": "https://example.invalid/synthetic"}
    _rewrite(evidence / "lifecycle.fresh_origin.host.json", receipt)
    report = _report(evidence, repo)
    assert report.verdict == "red"
    assert any(
        reason.startswith("redaction_failure") or reason == "invalid_digest"
        for reason in _reasons(report)
    )


def test_simulated_as_live_is_red(tmp_path: Path, repo: SimpleNamespace) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence, repo)
    path = evidence / "lifecycle.fresh_origin.host.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["evidence_class"] = "simulated"
    _rewrite(path, receipt)
    report = _report(evidence, repo)
    assert report.verdict == "red"
    assert "simulated_as_live" in _reasons(report)


def test_missing_control_and_version_mismatch_are_red(
    tmp_path: Path, repo: SimpleNamespace
) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence, repo)
    path = evidence / "events.permission_ask.telegram.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["controls"]["positive"] = "failed"
    _rewrite(path, receipt)
    report = _report(evidence, repo)
    assert report.verdict == "red"
    assert "control_not_passed:positive" in _reasons(report)

    receipt["controls"]["positive"] = "passed"
    del receipt["controls"]["negative"]
    _rewrite(path, receipt)
    report = _report(evidence, repo)
    assert report.verdict == "red"
    assert "missing_control" in _reasons(report)

    receipt["controls"] = {"positive": "passed", "negative": "passed"}
    receipt["cli_version"] = "opencode v1.18.16"
    _rewrite(path, receipt)
    report = _report(evidence, repo)
    assert report.verdict == "red"
    assert "version_mismatch" in _reasons(report)


def test_controls_must_be_supplied_explicitly_by_the_evidence_writer(tmp_path: Path) -> None:
    from opencode_parity import EvidenceWriter

    writer = EvidenceWriter(tmp_path, revision="a" * 40)
    with pytest.raises(TypeError):
        writer.write(  # type: ignore[call-arg]
            "lifecycle.fresh_origin",
            "host",
            checker.RELEASE_INVENTORY["lifecycle.fresh_origin"].facts,
        )
    written = writer.write(
        "lifecycle.fresh_origin",
        "host",
        checker.RELEASE_INVENTORY["lifecycle.fresh_origin"].facts,
        controls={"positive": "passed", "negative": "passed"},
    )
    assert json.loads(written.read_text())["controls"] == {
        "positive": "passed",
        "negative": "passed",
    }


def test_earlier_external_evidence_is_labeled_and_digest_rules_are_strict(
    tmp_path: Path, repo: SimpleNamespace
) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence, repo)
    digests = checker.implementation_digests(repo.path, repo.earlier)
    assert digests == checker.implementation_digests(repo.path, repo.revision)
    for surface in ("telegram", "console"):
        path = evidence / f"host.od11_external_receipt_and_signoff.{surface}.json"
        receipt = json.loads(path.read_text(encoding="utf-8"))
        receipt["source_commit"] = repo.earlier
        receipt["evidence_class"] = "external_observation"
        receipt["earlier_evidence"] = True
        receipt["implementation_digests"] = digests
        _rewrite(path, receipt)
    report = _report(evidence, repo)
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
    report = _report(evidence, repo)
    assert report.verdict == "red"
    assert "digest_mismatch" in _reasons(report)

    receipt = json.loads(
        (evidence / "host.od11_external_receipt_and_signoff.telegram.json").read_text()
    )
    receipt["implementation_digests"] = digests
    receipt["source_commit"] = repo.orphan
    _rewrite(evidence / "host.od11_external_receipt_and_signoff.telegram.json", receipt)
    report = _report(evidence, repo)
    assert report.verdict == "red"
    assert "revision_not_ancestor" in _reasons(report)

    receipt["source_commit"] = repo.earlier
    receipt.pop("implementation_digests")
    _rewrite(evidence / "host.od11_external_receipt_and_signoff.telegram.json", receipt)
    report = _report(evidence, repo)
    assert report.verdict == "red"
    assert "missing_implementation_digests" in _reasons(report)

    # An earlier revision with a changed implementation cannot support this candidate.
    evidence_changed = tmp_path / "changed-evidence"
    _write_all(evidence_changed, repo, revision=repo.changed)
    path = evidence_changed / "host.od11_external_receipt_and_signoff.telegram.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["source_commit"] = repo.earlier
    receipt["evidence_class"] = "external_observation"
    receipt["earlier_evidence"] = True
    receipt["implementation_digests"] = digests
    _rewrite(path, receipt)
    report = _report(evidence_changed, repo, revision=repo.changed)
    assert report.verdict == "red"
    assert "earlier_evidence_digests_changed" in _reasons(report)


def test_earlier_evidence_cannot_cover_a_local_case(tmp_path: Path, repo: SimpleNamespace) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence, repo)
    path = evidence / "lifecycle.fresh_origin.host.json"
    receipt = json.loads(path.read_text(encoding="utf-8"))
    receipt["source_commit"] = repo.earlier
    receipt["evidence_class"] = "external_observation"
    receipt["earlier_evidence"] = True
    receipt["implementation_digests"] = checker.implementation_digests(repo.path, repo.earlier)
    _rewrite(path, receipt)
    report = _report(evidence, repo)
    assert report.verdict == "red"
    assert "unrelated_revision" in _reasons(report)


def test_negative_managed_root_observation_cannot_satisfy_managed_phone_control(
    tmp_path: Path, repo: SimpleNamespace
) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence, repo)
    # The old negative reconstruction facts no longer satisfy the positive round-trip case.
    for surface in ("telegram", "console"):
        path = evidence / f"host.managed_root_round_trip.{surface}.json"
        receipt = json.loads(path.read_text(encoding="utf-8"))
        receipt["facts"] = {
            "reconstructed_read_only": True,
            "owned_ask_not_settled_by_shared": True,
            "shared_prompt_not_bridged": True,
        }
        _rewrite(path, receipt)
    report = _report(evidence, repo)
    assert report.verdict == "red"
    assert any(
        reason.startswith(("fact_mismatch", "invented_fact", "missing_fact"))
        for reason in _reasons(report)
    )
    assert {
        "case": "host.managed_root_round_trip",
        "surface": "telegram",
    } in report.uncovered

    # The separate negative-scope case still requires both surfaces and does not cover it.
    path = evidence / "host.managed_root_negative_scope.telegram.json"
    path.unlink()
    report = _report(evidence, repo)
    assert report.verdict == "red"
    assert {
        "case": "host.managed_root_negative_scope",
        "surface": "telegram",
    } in report.uncovered


def test_cli_exits_zero_only_for_a_green_verdict(
    tmp_path: Path, repo: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence, repo)
    assert (
        checker.main(
            [
                "--evidence",
                str(evidence),
                "--revision",
                repo.revision,
                "--repo-root",
                str(repo.path),
            ]
        )
        == 0
    )
    output = json.loads(capsys.readouterr().out)
    assert output["verdict"] == "green"
    assert output["required"] == output["covered"]
    assert "http://" not in json.dumps(output)
    (evidence / "actions.permission_once.telegram.json").unlink()
    assert (
        checker.main(
            [
                "--evidence",
                str(evidence),
                "--revision",
                repo.revision,
                "--repo-root",
                str(repo.path),
            ]
        )
        == 1
    )
    output = json.loads(capsys.readouterr().out)
    assert output["verdict"] == "red"


def test_the_script_runs_as_the_documented_plan_command(
    tmp_path: Path, repo: SimpleNamespace
) -> None:
    evidence = tmp_path / "evidence"
    _write_all(evidence, repo)
    result = subprocess.run(
        [
            sys.executable,
            str(_SCRIPT),
            "--evidence",
            str(evidence),
            "--revision",
            repo.revision,
            "--repo-root",
            str(repo.path),
        ],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["verdict"] == "green"


@pytest.fixture
def collector():
    spec = importlib.util.spec_from_file_location(
        "collector", _SCRIPT.with_name("collect_opencode_parity_evidence.py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_passing_live_filename_and_surface_checks_do_not_invent_a_measurement(collector):
    case = "queue.delivery_race"
    nodes = collector.CASE_TESTS[case]["telegram"]
    observed = {node: {} for node in nodes}
    assert collector._measurement(case, nodes, observed) is None
    observed[nodes[0]][case] = {"facts": {"measured": True}}
    assert collector._measurement(case, nodes, observed) == observed[nodes[0]][case]
    assert collector._measurement(case, collector.CASE_TESTS[case]["console"], observed) is None
    assert collector._measurement("recovery.lost_server_restart_twice", nodes, observed) is None


def test_collector_demands_case_facts_controls_and_the_exact_producer(collector):
    import xml.etree.ElementTree as ET

    from opencode_parity import measured_controls

    suite = ET.fromstring(
        '<testsuite><testcase classname="tests.live.probe" name="test_x">'
        "<properties/></testcase></testsuite>"
    )
    node = "tests/live/probe.py::test_x"
    with pytest.raises(SystemExit, match="missing test result"):
        collector._observations(suite, ["tests/live/probe.py::test_y"])
    case = "queue.delivery_race"
    prop = ET.SubElement(suite.find(".//properties"), "property", name=case)
    facts = {"old_item_delivered_only": True, "synthetic_replacement_never_reached_model": True}
    controls = measured_controls(positive=True, negative=True)
    for record in (
        {"facts": facts},
        {"controls": controls, "facts": {}},
        {"controls": {**controls, "negative": "failed"}, "facts": facts},
    ):
        prop.set("value", json.dumps(record))
        with pytest.raises(SystemExit, match="incomplete or failed"):
            collector._observations(suite, [node])
    with pytest.raises(ValueError):
        measured_controls(positive=True, negative=False)
    prop.set("value", json.dumps({"facts": facts, "controls": controls}))
    assert collector._observations(suite, [node])[node][case]["facts"] == facts


def test_collection_rejects_dirty_checkout_and_false_revision(collector, tmp_path, monkeypatch):
    _git(tmp_path, "init", "-q", "--template=")
    path = tmp_path / "adapter.py"
    path.write_text("1")
    head = _commit(tmp_path, "initial")
    monkeypatch.setattr(collector, "ROOT", tmp_path)
    assert collector._verified_revision(None) == head
    with pytest.raises(SystemExit, match="checked-out commit"):
        collector._verified_revision("a" * 40)
    path.write_text("2")
    with pytest.raises(SystemExit, match="clean checkout"):
        collector._verified_revision(head)


def test_a_receipt_still_claiming_the_old_host_only_scope_is_red(
    tmp_path: Path, repo: SimpleNamespace
) -> None:
    """Managed sessions moved to the shared service, so "held" no longer describes the product."""
    evidence = tmp_path / "evidence"
    _write_all(evidence, repo)
    for surface in ("telegram", "console"):
        path = evidence / f"host.verified_route_and_scope.{surface}.json"
        receipt = json.loads(path.read_text(encoding="utf-8"))
        receipt["facts"] = {
            "host_only_scope": True,
            "managed_phone_parity_held": True,
            "remote_exposure_withheld": True,
        }
        _rewrite(path, receipt)

    report = _report(evidence, repo)

    assert report.verdict == "red"
    assert {"case": "host.verified_route_and_scope", "surface": "telegram"} in report.uncovered
    assert {"case": "host.verified_route_and_scope", "surface": "console"} in report.uncovered


def test_every_source_file_of_the_provider_voids_an_earlier_receipt() -> None:
    package = _ROOT / "src/remote_agents/adapters/agents/opencode"
    files = {str(path.relative_to(_ROOT)) for path in package.glob("*.py")}

    assert files <= set(checker.RELEVANT_IMPLEMENTATION_PATHS)


def _named_tests(value: object) -> set[str]:
    if isinstance(value, str):
        return {value} if value.startswith("tests/") and "::" in value else set()
    if isinstance(value, dict):
        return set().union(*map(_named_tests, value.keys()), *map(_named_tests, value.values()))
    if isinstance(value, (tuple, list, set, frozenset)):
        return set().union(set(), *map(_named_tests, value))
    return set()


def test_every_test_the_collector_names_still_exists() -> None:
    """A renamed test leaves a receipt nobody can earn; the collector then stops half way."""
    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location(
        "collect_evidence_names", root / "scripts" / "collect_opencode_parity_evidence.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    named = set().union(*(_named_tests(value) for value in vars(module).values()))
    assert len(named) > 50, "the walk found the collector's node ids"
    missing = []
    for node in sorted(named):
        path, _, name = node.partition("::")
        source = root / path
        function = name.split("::")[-1].split("[")[0]
        if not source.is_file() or not re.search(
            rf"^\s*(async )?def {re.escape(function)}\(", source.read_text(), re.MULTILINE
        ):
            missing.append(node)
    assert missing == []
