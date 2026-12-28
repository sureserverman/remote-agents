"""The import-boundary checker, and the source tree it is supposed to be checking.

The synthetic-tree tests below prove the checker can *recognise* a violation. Until the
first test in this file existed, nothing ever pointed it at `src/` — so ARCH-02 was a rule
with a detector, a CLI, and no caller, and three real violations had accumulated under it
(an adapter importing the application's stop vocabulary, the tui adapter importing the tmux
codec, and the console composer importing the tmux codec's console name). A gate that is
never run is indistinguishable from a gate that passes, which is the whole of why it is
here rather than in a CI file nobody in this repo has.
"""

import re
from pathlib import Path

from check_imports import COMPOSITION_ROOTS, DRIVER_ADAPTERS, find_violations, module_layer

_SOURCE_ROOT = Path(__file__).resolve().parents[2] / "src"


def test_the_real_source_tree_observes_its_own_boundaries() -> None:
    """ARCH-02 over `src/` itself — the caller the checker never had.

    Every layer rule the checker encodes is enforced here or nowhere: `domain` imports only
    `domain`, `application` only inward, `ports` only `domain`/`ports`, an adapter only its
    own family plus `domain`/`ports` (a driver adapter also `application`/`config`), and the
    composition roots are the enumerated exception (DEC-001, DEC-015).
    """
    violations = find_violations(_SOURCE_ROOT)

    assert violations == [], "\n".join(
        ["the source tree crosses a forbidden boundary:", *(v.render() for v in violations)]
    )


def write_module(source_root: Path, relative_path: str, content: str) -> None:
    path = source_root / relative_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_checker_rejects_a_domain_import_of_an_adapter(tmp_path: Path) -> None:
    source_root = tmp_path / "src"
    write_module(
        source_root,
        "remote_agents/domain/models.py",
        "import remote_agents.adapters.tmux.gateway\n",
    )

    violations = find_violations(source_root)

    assert len(violations) == 1
    assert violations[0].reason == "forbidden from domain"


def test_checker_accepts_domain_internal_imports(tmp_path: Path) -> None:
    source_root = tmp_path / "src"
    write_module(
        source_root,
        "remote_agents/domain/state.py",
        "import remote_agents.domain.models\n",
    )

    assert find_violations(source_root) == []


def test_checker_rejects_imports_between_adapter_families(tmp_path: Path) -> None:
    source_root = tmp_path / "src"
    write_module(
        source_root,
        "remote_agents/adapters/tmux/gateway.py",
        "import remote_agents.adapters.sqlite.database\n",
    )

    assert len(find_violations(source_root)) == 1


def test_checker_allows_the_driving_telegram_adapter_to_invoke_application(tmp_path: Path) -> None:
    source_root = tmp_path / "src"
    write_module(
        source_root,
        "remote_agents/adapters/telegram/service.py",
        "import remote_agents.application.commands\nimport remote_agents.config\n",
    )

    assert find_violations(source_root) == []


def test_checker_rejects_telegram_to_tmux_coupling(tmp_path: Path) -> None:
    source_root = tmp_path / "src"
    write_module(
        source_root,
        "remote_agents/adapters/telegram/service.py",
        "import remote_agents.adapters.tmux.gateway\n",
    )

    violations = find_violations(source_root)

    assert len(violations) == 1
    assert violations[0].reason == "forbidden from adapters"


def test_checker_rejects_non_bootstrap_composition_import(tmp_path: Path) -> None:
    source_root = tmp_path / "src"
    write_module(
        source_root,
        "remote_agents/config.py",
        "import remote_agents.adapters.sqlite.session_store\n",
    )

    violations = find_violations(source_root)

    assert len(violations) == 1
    assert violations[0].reason == "forbidden from root"


def test_checker_resolves_and_rejects_relative_domain_to_adapter_import(tmp_path: Path) -> None:
    source_root = tmp_path / "src"
    write_module(
        source_root,
        "remote_agents/domain/models.py",
        "from ..adapters.tmux import gateway\n",
    )

    assert len(find_violations(source_root)) == 1


def test_checker_names_its_composition_roots_rather_than_allowing_the_package_root(
    tmp_path: Path,
) -> None:
    """Three files may compose adapters. A fourth one at the same level still may not.

    `agent_event` was split out of `bootstrap` so the installed hook command would stop
    loading the whole composition root in every Claude session on the machine, which made the
    set of composing modules two rather than one. The risk in that edit is that it reads
    afterwards as "the package root may import adapters" -- so this pins the difference:
    membership is by name, and a new root module gains nothing from the change. `statusline`
    made it three for the same reason, taken further: it runs on every status-line update.
    """
    source_root = tmp_path / "src"
    write_module(
        source_root,
        "remote_agents/agent_event.py",
        "import remote_agents.adapters.agents.activity_spool\n",
    )
    write_module(
        source_root,
        "remote_agents/statusline.py",
        "import remote_agents.adapters.agents.hook_settings\n",
    )
    write_module(
        source_root,
        "remote_agents/helpers.py",
        "import remote_agents.adapters.agents.activity_spool\n",
    )

    violations = find_violations(source_root)

    assert [violation.path.name for violation in violations] == ["helpers.py"]
    assert violations[0].reason == "forbidden from root"


def test_checker_recognises_the_composition_package_as_a_composition_root(tmp_path: Path) -> None:
    """A module inside `composition/` is a member of the closed root set (DEC-015).

    The set widens from two named files to two named files plus one named package; it is
    still membership by name, never "anything at the package root may compose".
    """
    source_root = tmp_path / "src"
    write_module(
        source_root,
        "remote_agents/composition/backend.py",
        "import remote_agents.adapters.sqlite.session_store\n"
        "import remote_agents.application.commands\n",
    )

    assert module_layer(source_root / "remote_agents/composition/backend.py", source_root) == (
        "bootstrap"
    )
    assert find_violations(source_root) == []


def test_the_composition_packages_module_list_is_pinned() -> None:
    """The widened root set stays closed one level down: the package's members are named.

    DEC-015's rule survives the widening only if "composition/ may compose" cannot quietly
    become "anything dropped into composition/ may compose". A new module there is a
    deliberate, reviewable act, recorded by updating this list.
    """
    from check_imports import COMPOSITION_PACKAGES

    assert COMPOSITION_PACKAGES == frozenset({"composition"})
    members = sorted(
        path.name for path in (_SOURCE_ROOT / "remote_agents" / "composition").glob("*.py")
    )
    assert members == [
        "__init__.py",
        "backend.py",
        # Settings-and-limits redesign, 2026-12-26 (DEC-200): the accounts' registry meets the
        # agents' key stores and the config file here, since no account may import either.
        "limit_accounts.py",
        # Sub-plan 02, 2026-09-15. Admitted here deliberately, which is what this list is for.
        # It composes `config.read_limits_choice` and `config.write_limits_key` into the
        # port the Settings rows drive, and it is in this package because it *must* be: the
        # obvious home, `adapters/agents/claude/limits_source.py`, is not a driver adapter and
        # may not import `remote_agents.config` at all. Sub-plan 01 met the same wall on the
        # read side and answered it from a composition root too. A file path meeting an adapter
        # is exactly what DEC-015 says belongs here and nowhere else.
        "limits_source.py",
        "onboarding.py",
        "service.py",
        "telegram.py",
        "tui.py",
    ]


def test_checker_rejects_an_unenumerated_package_importing_across_adapters(
    tmp_path: Path,
) -> None:
    """A package outside the enumerated set gains nothing from the widening."""
    source_root = tmp_path / "src"
    write_module(
        source_root,
        "remote_agents/extras/glue.py",
        "import remote_agents.adapters.tmux.gateway\n",
    )

    violations = find_violations(source_root)

    assert len(violations) == 1
    assert violations[0].reason == "forbidden from extras"


def test_the_architecture_page_lists_every_adapter_family_and_composition_root() -> None:
    """Its lists had fallen behind twice; a list a reader trusts is compared with the tree."""
    page = (_SOURCE_ROOT.parent / "docs" / "architecture.md").read_text(encoding="utf-8")
    families = {
        path.parent.name for path in (_SOURCE_ROOT / "remote_agents/adapters").glob("*/__init__.py")
    }
    (others,) = re.findall(r"The other adapter families — (.+?) — may not", page, re.DOTALL)
    assert set(re.findall(r"`(\w+)`", others)) == families - DRIVER_ADAPTERS
    (roots,) = re.findall(r"COMPOSITION_ROOTS = \{(.+?)\}", page)
    assert set(re.findall(r'"([^"]+)"', roots)) == COMPOSITION_ROOTS
