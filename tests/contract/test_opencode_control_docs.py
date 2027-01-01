"""Current documents match OpenCode 2's implemented control, pairing and limit boundaries.

These are documentation contracts, not feature tests. They pin the workflow index, the
measured generation split, the doctor/install commands an operator actually has, the opt-in
limit switch and its unqualified gate, the safe refusal paths, the commands the product never
runs, and the rollback steps. Dated acceptance records stay historical and are only cited here.
"""

from __future__ import annotations

import re
from pathlib import Path

from limits_words import (
    OPENCODE_LIMITS_SOURCE_LABELS,
    OPENCODE_LIMITS_SOURCE_TITLE,
)

from remote_agents.adapters.agents.opencode.server import servable_version
from remote_agents.bootstrap import _OPENCODE_PLUGIN_LINES
from remote_agents.config import (
    DEFAULT_OPENCODE_LIMITS_SOURCE,
    OPENCODE_LIMITS_SOURCES,
    read_limits_choice,
)
from remote_agents.ports.host_pairing import REMOTE_EXPOSURE_QUALIFIED

_ROOT = Path(__file__).resolve().parents[2]
_WORKFLOWS = _ROOT / "docs" / "workflows"
_OPENCODE = _WORKFLOWS / "opencode-control.md"
_RUNBOOK = _ROOT / "docs" / "operator-runbook.md"
_README = _ROOT / "README.md"
_COMPATIBILITY = _ROOT / "docs" / "profile-compatibility.md"


def _flat(text: str) -> str:
    return " ".join(text.split())


def _workflow_ids(path: Path) -> list[str]:
    return re.findall(r"^## (WF-[A-Z]+-\d{3}) — ", path.read_text(encoding="utf-8"), re.M)


def _workflow_blocks(text: str) -> dict[str, str]:
    blocks: dict[str, str] = {}
    matches = list(re.finditer(r"^## (WF-[A-Z]+-\d{3}) — .*$", text, re.M))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        blocks[match.group(1)] = text[match.start() : end]
    return blocks


def test_the_workflow_index_names_every_workflow_document_and_id_range() -> None:
    index = (_WORKFLOWS / "README.md").read_text(encoding="utf-8")
    documents = sorted(path.name for path in _WORKFLOWS.glob("*.md") if path.name != "README.md")

    assert documents == [
        "account-limits.md",
        "agent-controls.md",
        "antigravity-remote-control.md",
        "ask-answers.md",
        "grok-remote-control.md",
        "opencode-control.md",
        "project-sessions.md",
        "session-continuation.md",
        "settings.md",
        "turn-notices.md",
    ]
    for name in documents:
        assert f"]({name})" in index, f"workflow index does not link {name}"
    assert "WF-OC-001 through WF-OC-006" in index
    assert "WF-CONT-001 through WF-CONT-008" in index
    assert "WF-PROJ-001 through WF-PROJ-004" in index
    assert "WF-CTRL-001 through WF-CTRL-006" in index
    assert "WF-ASK-001 through WF-ASK-003" in index
    assert "WF-AGY-001 through WF-AGY-002" in index
    assert "WF-GROK-001 through WF-GROK-002" in index
    assert "WF-SET-001" in index
    assert "WF-TURN-001 through WF-TURN-003" in index
    assert "WF-LIM-001 through WF-LIM-003" in index

    assert _workflow_ids(_OPENCODE) == [f"WF-OC-{number:03d}" for number in range(1, 7)]
    assert _workflow_ids(_WORKFLOWS / "session-continuation.md") == [
        f"WF-CONT-{number:03d}" for number in range(1, 9)
    ]
    assert _workflow_ids(_WORKFLOWS / "project-sessions.md") == [
        f"WF-PROJ-{number:03d}" for number in range(1, 5)
    ]
    assert _workflow_ids(_WORKFLOWS / "settings.md") == ["WF-SET-001"]
    assert _workflow_ids(_WORKFLOWS / "account-limits.md") == [
        "WF-LIM-001",
        "WF-LIM-002",
        "WF-LIM-003",
    ]
    assert _workflow_ids(_WORKFLOWS / "agent-controls.md") == [
        f"WF-CTRL-{number:03d}" for number in range(1, 7)
    ]
    assert _workflow_ids(_WORKFLOWS / "ask-answers.md") == [
        f"WF-ASK-{number:03d}" for number in range(1, 4)
    ]
    assert _workflow_ids(_WORKFLOWS / "antigravity-remote-control.md") == [
        f"WF-AGY-{number:03d}" for number in range(1, 3)
    ]
    assert _workflow_ids(_WORKFLOWS / "grok-remote-control.md") == [
        "WF-GROK-001",
        "WF-GROK-002",
    ]


def test_every_opencode_workflow_states_its_failure_retention_and_ownership_boundaries() -> None:
    text = _OPENCODE.read_text(encoding="utf-8")
    blocks = _workflow_blocks(text)
    assert set(blocks) == {f"WF-OC-{number:03d}" for number in range(1, 7)}

    required = (
        "- **Entry:**",
        "- **Preconditions:**",
        "- **Steps:**",
        "- **Postconditions:**",
        "- **Side effects:**",
        "- **Failure states",
        "- **Retention:**",
        "- **Confirmation",
        "- **State ownership:**",
        "- **Last verified:**",
    )
    for workflow_id, block in blocks.items():
        for heading in required:
            assert heading in block, f"{workflow_id} is missing {heading!r}"
    # The two flows DEC-169 took the question out of say so in that field, rather than
    # describing a confirmation the product no longer asks: pairing (WF-OC-004) and the
    # limits switch (WF-OC-005).
    for workflow_id in ("WF-OC-004", "WF-OC-005"):
        field = blocks[workflow_id].split("- **Confirmation", 1)[1].split("\n- **", 1)[0]
        assert "DEC-169" in field, f"{workflow_id}'s Confirmation field predates DEC-169"


def test_documented_doctor_install_and_limit_commands_match_the_real_sources() -> None:
    docs = {
        name: _flat(raw)
        for name, raw in (
            ("README", _README.read_text(encoding="utf-8")),
            ("runbook", _RUNBOOK.read_text(encoding="utf-8")),
            ("workflow", _OPENCODE.read_text(encoding="utf-8")),
            ("compatibility", _COMPATIBILITY.read_text(encoding="utf-8")),
        )
    }
    for name, text in docs.items():
        assert "install-agent-hooks --provider opencode" in text, name
        assert "opencode_plugin" in text, name
        assert "opencode_limits_source" in text, name
    assert "install-agent-hooks --provider opencode --remove" in docs["runbook"]
    assert "remote-agents doctor --json" in docs["runbook"]

    for line in _OPENCODE_PLUGIN_LINES.values():
        assert line in docs["runbook"] or line in docs["workflow"], line
    assert "not ours" in docs["runbook"] or _OPENCODE_PLUGIN_LINES["not_ours"] in docs["runbook"]
    assert "not ours" in docs["workflow"] or _OPENCODE_PLUGIN_LINES["not_ours"] in docs["workflow"]

    assert OPENCODE_LIMITS_SOURCES == ("off", "usage-api")
    assert DEFAULT_OPENCODE_LIMITS_SOURCE == "off"
    assert "`off`" in docs["workflow"] and "`usage-api`" in docs["workflow"]
    assert "limits.opencode_limits_source" in docs["workflow"]
    assert "closed set `off` or `usage-api`" in docs["workflow"]
    assert "`limits.opencode_limits_source`" in docs["compatibility"]
    assert OPENCODE_LIMITS_SOURCE_TITLE in docs["runbook"]
    assert OPENCODE_LIMITS_SOURCE_TITLE in docs["workflow"]
    assert OPENCODE_LIMITS_SOURCE_LABELS["off"] == "off"
    assert "unqualified" in OPENCODE_LIMITS_SOURCE_LABELS["usage-api"]
    # No question asks before it (DEC-169): the on label names the read and the call, and the
    # workflow quotes that label as it is.
    assert "reads" in OPENCODE_LIMITS_SOURCE_LABELS["usage-api"]
    assert "opencode.ai" in OPENCODE_LIMITS_SOURCE_LABELS["usage-api"]
    assert OPENCODE_LIMITS_SOURCE_LABELS["usage-api"] in " ".join(docs["workflow"].split())
    assert "unqualified" in docs["workflow"].lower()
    assert "blocked" in docs["workflow"].lower()
    # The switch is a real config key read from the file and is off by default.
    assert "opencode_limits_source" in (_ROOT / "src" / "remote_agents" / "config.py").read_text(
        encoding="utf-8"
    )
    assert (
        read_limits_choice(
            _ROOT / "pyproject.toml",
            "opencode_limits_source",
            OPENCODE_LIMITS_SOURCES,
            DEFAULT_OPENCODE_LIMITS_SOURCE,
        )
        == "off"
    )


def test_documented_generation_claims_match_the_provider_rule() -> None:
    workflow = _OPENCODE.read_text(encoding="utf-8")
    assert "v2.5.1" in workflow
    assert "OpenCode 1" in workflow
    assert "v1" in workflow.lower()
    assert servable_version("2.5.1") is True
    assert servable_version("opencode 2.5.1") is True
    assert servable_version("1.18.16") is False
    assert servable_version(None) is False
    assert "v2" in workflow and "--standalone" in workflow
    assert "2.x" not in workflow


def test_current_claims_about_opencode_permanent_gaps_and_stale_buttons_are_corrected() -> None:
    documents = {
        name: _flat(raw)
        for name, raw in (
            ("README", _README.read_text(encoding="utf-8")),
            ("runbook", _RUNBOOK.read_text(encoding="utf-8")),
            ("workflow", _OPENCODE.read_text(encoding="utf-8")),
            ("compatibility", _COMPATIBILITY.read_text(encoding="utf-8")),
        )
    }
    retired = (
        "OpenCode publishes no rate limits at all",
        "OpenCode publishes none, ever",
        "so it gets no row",
        "a form's first four options plus Dismiss",
        "Pairing with internet access is a separate press behind",
        "a stale press answers nothing",
        "OpenCode and Cursor publish no rate limits",
        "its `completed` carries no closing sentence — the event",
        "no closing sentence — the event it comes from has no field",
    )
    joined = "\n".join(documents.values())
    for phrase in retired:
        assert phrase not in joined, f"a current document still makes the retired claim: {phrase}"

    # The corrected claims are present with their qualifying generation or bound.
    assert "OpenCode 1" in documents["README"]
    assert "no closing sentence" in documents["README"]
    assert "bounded final words" in documents["README"]
    assert "OpenCode 1's `completed` carries no closing sentence" in documents["runbook"]
    assert "refuses by name" in documents["README"]
    assert "exact pending request" in documents["README"]
    assert "stale or changed request refuses by name" in documents["compatibility"]


def test_documented_safe_refusal_paths_and_never_run_commands_are_pinned() -> None:
    workflow = _flat(_OPENCODE.read_text(encoding="utf-8")).replace("**", "").lower()
    runbook = _flat(_RUNBOOK.read_text(encoding="utf-8")).replace("**", "").lower()
    readme = _flat(_README.read_text(encoding="utf-8")).replace("**", "").lower()

    for phrase in (
        "pane-only",
        "uncertain",
        "steer",
        "never replaced",
        "session.text.ended",
        "server_unavailable",
        "not nudged:work survived",
        "od-13",
    ):
        assert phrase in workflow, phrase

    assert "commands never executed" in workflow
    for phrase in (
        "never runs `opencode service set password",
        "never starts a disabled service",
        "never overrides a foreign listener",
        "never runs `opencode pair --remote --yes` without an owner press",
        "never starts the shared service",
        "never reads or copies the console",
    ):
        assert phrase in workflow, phrase
    assert "commands never executed" in workflow or (
        "command route was measured and is not" in workflow
    )
    assert "`/` line is refused" in workflow
    assert "positive command case is" in workflow and "not covered" in workflow

    assert REMOTE_EXPOSURE_QUALIFIED is True
    for text in (workflow, runbook, readme):
        assert "dec-164" in text and "exposure" in text and "withheld until" not in text
    # Both halves of what a link grants, and no document that still has the older scope.
    for text in (workflow, runbook, _flat(_COMPATIBILITY.read_text(encoding="utf-8")).lower()):
        assert "pairing is host-wide" in text
        assert "managed-phone parity" not in text
        assert "reaches only sessions owned by the shared" not in text
    assert "every opencode session on this host" in readme
    assert "stop is refused, with their number" in workflow
    assert "stopping" in workflow and "not revocation" in workflow
    assert "disable remote route" in workflow or "route disablement" in workflow

    assert "terminal failure" in workflow and "unclaimed" in workflow
    assert "no opencode stop/lift is inferred" in workflow or "no opencode stop" in workflow
    assert "zero account requests" in workflow
    assert "makes zero account requests" in runbook or "zero account requests" in runbook
    assert "the limits have no opencode row" in workflow.lower()
    assert "unqualified" in workflow


def test_plugin_reinstall_session_handling_and_rollback_are_documented() -> None:
    workflow = _flat(_OPENCODE.read_text(encoding="utf-8"))
    runbook = _flat(_RUNBOOK.read_text(encoding="utf-8"))
    compatibility = _flat(_COMPATIBILITY.read_text(encoding="utf-8"))

    for text in (workflow, runbook):
        # Measured 2026-12-17 on 2.5.1: a running server takes the new file up by itself.
        assert "loads the reinstalled plugin by itself" in text
        assert "keep the plugin they loaded" not in text
        assert "0.84.0" in text
        assert "opencode_limits_source" in text
        assert "install-agent-hooks --provider opencode" in text
        assert "relaunch" in text.lower() or "relaunched" in text.lower()
    assert "delete `opencode_limits_source`" in workflow
    assert "delete `opencode_limits_source`" in runbook
    assert "with the older version" in workflow
    assert "with the older version" in runbook
    for doc in (workflow, runbook, compatibility):
        assert "install-agent-hooks --provider opencode --prepare-downgrade" in doc
    assert "with the older version" in compatibility
    assert "opencode_plugin" in compatibility
    assert "out of date (run remote-agents install-agent-hooks)" in compatibility


def _wf_oc_005() -> str:
    text = _OPENCODE.read_text(encoding="utf-8")
    start = text.index("## WF-OC-005 — ")
    end = text.index("\n## WF-", start + 1)
    return _flat(text[start:end])


def test_the_runbook_says_what_ollama_clouds_switch_sends_where_and_how_to_turn_it_off() -> None:
    """DEC-170: what turning it on reads, the one host it calls, and that the key is read in
    place and never copied. `doctor`'s sentence is the one the account declares."""
    from remote_agents.adapters.accounts.registry import account_descriptors

    (account,) = [a for a in account_descriptors() if str(a.id) == "ollama-cloud"]
    text = _flat(_RUNBOOK.read_text(encoding="utf-8"))
    said = text[text.index("- **The Ollama Cloud plan.**") :].partition(" - **")[0]

    for words in (
        f"Settings **{account.switch.row}**",
        "`[limit_accounts]`",
        "`~/.local/share/opencode/auth.json`",
        "`https://ollama.com/api/balance`",
        "never copied",
        "at most once a minute",
        "`limit_accounts.ollama-cloud`",
        f"`{account.switch.report['on']}`",
        "To turn it off",
        "DEC-170",
    ):
        assert words in said, words


def test_opencodes_own_flow_no_longer_reads_ollama() -> None:
    """Changed in 0.98.0 (DEC-200): the flow says where the value went, and how its file reads."""
    workflow = _wf_oc_005()

    assert "https://ollama.com" not in workflow
    assert "account of its own since 0.98.0" in workflow
    assert "writes that account's switch first and then this one" in workflow


def test_the_documents_name_the_rollback_step_for_the_old_value_and_the_new_table() -> None:
    """`load_config` refuses `ollama-cloud` below 0.86.0 and `[limit_accounts]` below 0.97.0, so
    a rollback with either would leave the service unable to start."""
    runbook = _flat(_RUNBOOK.read_text(encoding="utf-8"))
    workflow = _wf_oc_005()
    compatibility = _flat(_COMPATIBILITY.read_text(encoding="utf-8"))

    assert "`ollama-cloud`" in runbook
    assert "turn it off" in runbook.lower()
    for text in (runbook, workflow, compatibility):
        assert "below 0.86.0" in text, text[:80]
        assert "below 0.97.0" in text, text[:80]
        assert "`[limit_accounts]`" in text or "that table" in text, text[:80]
        assert "`ollama-cloud`" in text


def test_opencodes_flow_points_at_the_contract_every_account_shares() -> None:
    assert "[WF-LIM-001](account-limits.md)" in _wf_oc_005()


def test_the_account_contract_lists_every_switch_as_it_is_declared() -> None:
    """WF-LIM-001's table is each switch both surfaces draw: its key, its table in `config.toml`,
    its values with the default first, and what Settings says of each. Red if an account is
    added, or one of these changes, and the contract is left behind."""
    from remote_agents.adapters.accounts.registry import account_descriptors
    from remote_agents.adapters.agents.registry import provider_descriptors

    text = (_WORKFLOWS / "account-limits.md").read_text(encoding="utf-8")
    listed = [
        tuple(cell.strip() for cell in line.strip().strip("|").split("|"))
        for line in text.splitlines()
        if line.startswith("  |")
    ][2:]

    declared = []
    agents = [(d.name, d.limits_source, "limits") for d in provider_descriptors()]
    accounts = [(a.name, a.switch, "limit_accounts") for a in account_descriptors()]
    for name, switch, table in agents + accounts:
        if switch is None:
            continue
        assert switch.cycle[0] == switch.default, name
        where = (name, f"`{switch.config_key}` in `[{table}]`")
        for value in switch.cycle:
            declared.append((*where, f'`"{value}"`', switch.labels[value]))
            where = ("", "")
    assert listed == declared


def test_no_guide_says_a_switched_off_account_has_a_row() -> None:
    """Since 0.98.0 an account whose switch is off has no limits row (DEC-200)."""
    for path in (_RUNBOOK, Path("README.md"), *_WORKFLOWS.glob("*.md")):
        assert "off in Settings" not in _flat(path.read_text(encoding="utf-8")), path
