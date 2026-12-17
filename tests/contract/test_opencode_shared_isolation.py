"""No test may reach the owner's OpenCode shared service.

That service listens on one port for the whole machine, so a throwaway home is not isolation
enough: a plain `opencode` started there joins, or collides with, the service the owner is
using. Every test file that can run the installed program must therefore do one of these:

- run it in a private network namespace (`tests/support/opencode_shared.py`, or its own bwrap
  `--unshare-net`);
- switch the shared service off in its throwaway home (`disabled: true`);
- start only a private one (`--standalone`).

It reads source text, so it sees a file that names no guard at all. It cannot see a guard that
is present and unused, or a program found by a name built at runtime.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

_TESTS = Path(__file__).resolve().parents[1]

#: Files whose guard is elsewhere, each with the text that must be there for it to hold.
_ELSEWHERE = {
    # Its home is written by the parity drill, which switches the service off.
    "live/test_opencode_frontends.py": "drill._settings(",
    # OD-11: only on a disposable host, which the drill checks before anything starts.
    "live/test_opencode_internet_pairing.py": "OD-11 refused",
    # The composed runtime is given paths that name no program.
    "contract/test_profiles.py": 'Path(f"/tools/{executable}")',
    "integration/test_composition_lifecycle.py": 'Path(f"/tools/{executable}")',
}


def _called(call: ast.Call) -> str:
    function = call.func
    if isinstance(function, ast.Attribute):
        return function.attr
    return function.id if isinstance(function, ast.Name) else ""


def _runs_opencode(tree: ast.AST, source: str) -> bool:
    """Whether the file can resolve the installed program, by name or by a name it computes."""
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        if _called(call) == "_local_runtime" and '"opencode"' in source:
            return True
        if _called(call) == "which" and call.args:
            name = call.args[0]
            if not isinstance(name, ast.Constant):
                if '"opencode"' in source:
                    return True
            elif name.value == "opencode":
                return True
    return False


def _switched_off(text: str) -> bool:
    try:
        document = json.loads(text)
    except ValueError:
        return False
    return isinstance(document, dict) and document.get("disabled") is True


def _guarded(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _called(node) == "run_isolated":
            return True
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value in {"--unshare-net", "--standalone"} or _switched_off(node.value):
                return True
        if isinstance(node, ast.List | ast.Tuple):
            words = [part.value for part in node.elts if isinstance(part, ast.Constant)]
            if words[-4:] == ["service", "set", "disabled", "true"]:
                return True
    return False


def _unguarded(root: Path) -> list[str]:
    found = []
    for path in sorted(root.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if not re.search("opencode", source, re.IGNORECASE):
            continue
        tree = ast.parse(source)
        name = path.relative_to(root).as_posix()
        if not _runs_opencode(tree, source) or _guarded(tree):
            continue
        if name in _ELSEWHERE and _ELSEWHERE[name] in source:
            continue
        found.append(name)
    return found


def test_every_test_that_runs_opencode_stays_off_the_owners_shared_service() -> None:
    assert _unguarded(_TESTS) == []


def test_the_scan_sees_the_drills_it_is_about() -> None:
    """A scan that matched nothing would pass whatever the drills did."""
    seen = {
        path.relative_to(_TESTS).as_posix()
        for path in _TESTS.rglob("*.py")
        if _runs_opencode(ast.parse(text := path.read_text(encoding="utf-8")), text)
    }
    assert {
        "support/opencode_shared.py",
        "live/test_opencode_lifecycle.py",
        "live/test_opencode_restart_pass_ownership.py",
        "live/test_other_profiles.py",
    } <= seen


@pytest.mark.parametrize(
    ("body", "guarded"),
    [
        ('exe = shutil.which("opencode")\nsubprocess.run([exe])', False),
        ('for name in ("codex", "opencode"):\n    shutil.which(name)', False),
        ('runtime = _local_runtime(config, paths)\nlaunch("opencode")', False),
        ('exe = which("opencode")\nsettings.write_text(\'{"disabled": true}\')', True),
        ('exe = which("opencode")\nsettings.write_text(\'{"disabled": false}\')', False),
        ('exe = which("opencode")\nrun_isolated(script, "control", folder)', True),
        ('exe = which("opencode")\nrun([exe, "service", "set", "disabled", "true"])', True),
        ('exe = which("codex")\nprofile = "opencode"', True),
    ],
)
def test_a_planted_drill_is_judged_by_its_guard(tmp_path: Path, body: str, guarded: bool) -> None:
    (tmp_path / "test_planted.py").write_text(body, encoding="utf-8")

    assert _unguarded(tmp_path) == ([] if guarded else ["test_planted.py"])
