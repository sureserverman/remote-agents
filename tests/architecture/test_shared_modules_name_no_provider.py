"""No module outside the four verticals compares a provider name or lists two of them.

BL-050 grew in a module this project's sweeps already covered: the activity spool compared
`provider == "opencode"`, `"cursor"` and `"codex"` and kept `MARKED_PROVIDERS`, and nothing
failed, because the provider sweep (`test_a_provider_lives_in_one_package.py`) read only
`ProfileId(...)` literals. A provider fact a shared module needs is declared in the vertical and
reached through the registry, `hook_licences` or composition (DEC-070); a shared module that
branches on a name is a second copy of that fact, and the one a fifth provider would miss.

The shapes, read from the AST so prose that *discusses* a provider is never a finding. A
"name" is a string constant that is a hook name or a profile id, or `ProfileId("<one>")`:

- a comparison with a name (`provider == "codex"`, `profile_id != ProfileId("claude")`);
- a comparison whose right side is a collection holding any name (`p in ("codex",)`);
- a set, tuple or list literal holding two or more names -- `frozenset({...})` included, since
  its argument is one;
- a `case` pattern matching a name.

- a module-level constant holding exactly one name -- a set, frozenset, tuple or list member,
  or a dict key, seen through one wrapping call -- since that is how a module says "this
  profile is special" and is then compared *through*: `GENERATIONAL_PROFILES =
  frozenset({"cursor-agent"})` and `PROFILE_LAUNCH_TOKENS = {"cursor-agent": "grok"}` were
  (BL-154). A declared program's name (`ProviderDescriptor.program`) is a name too.

Not caught, and said so rather than implied: a name bound to a module constant *inside a
function* or on a class and compared through it, a constant built by an expression this
sweep does not unwrap, and a method call taking a name (`.startswith("codex")`). A table of
several names keyed by profile is not a one-name constant and is not caught: see below.

Not a lookup keyed by name. `adapters/tmux/profiles.py` and `domain/profiles.py` key their
curated tables by profile, and DEC-070 kept those tables where they are; this rule is about
deciding behaviour by comparing a name, not about naming a row.

The names come from the registry rather than a word list, so a fifth provider is covered the day
its descriptor lands. A provider account's id is a name by the same rule, from the accounts'
registry (DEC-200), and its package is the one place that may compare it.
"""

from __future__ import annotations

import ast
import pathlib

_SOURCE = pathlib.Path(__file__).resolve().parents[2] / "src" / "remote_agents"
_VERTICALS = ("claude", "codex", "opencode", "cursor", "pi", "agy")

#: Module, assigned name: the one place a list of provider names is the point. `HOOK_PROVIDERS`
#: is the `--provider` choices, spelled in `agent_event.py` so the hook stays importable without
#: the adapters; `tests/integration/test_agent_hook_install.py` holds it equal to the
#: descriptors' hook names. `MARK_AT_PROFILES` is the same shape for the same reason: the
#: profile ids `[rollover] mark_at` may name, spelled in `config.py`, which is a root module and
#: may not import the domain or the registry, so that `load_config` itself refuses an unknown
#: profile (BL-119); `tests/unit/test_config.py::test_mark_at_profiles_are_the_closed_profiles`
#: holds it equal to `closed_profiles()`. It decides nothing by a name: it is the set a key is
#: checked against.
#: `_TOP_LEVEL_KEYS` and `_OPTIONAL_TOP_LEVEL_KEYS` are the config file's section names, and
#: `[codex]` is one: a key `load_config` checks the file against, not a provider decision.
#: `_MOVED_TO_ACCOUNT` is the one switch value a file from before 0.98.0 may hold that is an
#: account now: read as that account, which only the loader can do.
#: The three `adapters/tmux/profiles.py` entries are rows of DEC-070's curated launch tables
#: (ARCH-02), keyed by profile like `_READINESS_MARKERS` beside them, and each has one row
#: today: OpenCode's private session, Claude's pre-trust line, Codex's handshake marker.
#: Allowed by name, so a new one-row table there is a finding and is moved or listed here
#: with its reason -- as Grok's banner and launch variable were moved into the cursor
#: vertical's `program` declaration (BL-154).
_ALLOWED = frozenset(
    {
        ("agent_event.py", "HOOK_PROVIDERS"),
        ("config.py", "MARK_AT_PROFILES"),
        ("config.py", "MODEL_DEFAULT_PROFILES"),
        ("config.py", "_TOP_LEVEL_KEYS"),
        ("config.py", "_OPTIONAL_TOP_LEVEL_KEYS"),
        ("config.py", "_MOVED_TO_ACCOUNT"),
        ("adapters/tmux/profiles.py", "_PRIVATE_SESSIONS"),
        ("adapters/tmux/profiles.py", "_PRE_TRUST_SCREENS"),
        ("adapters/tmux/profiles.py", "_HANDSHAKE_MARKERS"),
    }
)

#: Module, function: the four places that ask "is this claude?" for Remote Control, which is a
#: pane action only Claude has and which DEC-070 did not move into the vertical. The same four
#: modules are on `test_a_provider_lives_in_one_package.py`'s `PROFILE_LITERAL_ALLOWLIST` for
#: the same reason. Recorded here so the next comparison is a finding, not a fifth site; moving
#: Remote Control's provider fact into the claude vertical would empty this set.
_ALLOWED_FUNCTIONS = frozenset(
    {
        ("application/session_actions.py", "remote_control_available"),
        ("application/services.py", "set_remote_control"),
        ("adapters/tmux/runtime.py", "_remote_control"),
        ("adapters/tmux/runtime.py", "remote_control_state"),
    }
)


def _provider_names() -> frozenset[str]:
    from remote_agents.adapters.accounts.registry import account_descriptors
    from remote_agents.adapters.agents.registry import provider_descriptors

    names: set[str] = {str(account.id) for account in account_descriptors()}
    for descriptor in provider_descriptors():
        names.add(str(descriptor.profile_id))
        if isinstance(descriptor.hooks, str):
            names.add(descriptor.hooks)
        if descriptor.program is not None:
            names.add(descriptor.program.name)
    return frozenset(names)


def _is_vertical(relative: pathlib.Path) -> bool:
    parts = relative.parts
    if len(parts) <= 3 or parts[0] != "adapters":
        return False
    return parts[1] == "accounts" or (parts[1] == "agents" and parts[2] in _VERTICALS)


def _allowed_nodes(relative: str, tree: ast.Module) -> set[int]:
    """The ids of every node inside an allow-listed assignment."""
    allowed: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if (relative, node.name) in _ALLOWED_FUNCTIONS:
                allowed |= {id(inner) for inner in ast.walk(node)}
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and (relative, target.id) in _ALLOWED:
                    allowed |= {id(inner) for inner in ast.walk(node)}
    return allowed


def provider_name_branches(source: pathlib.Path, names: frozenset[str]) -> list[str]:
    """Every comparison with, or collection of, provider names outside the verticals."""

    def named(node: ast.AST) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            # `--provider=agy` names it too.
            said = node.value.rpartition("=")[2]
            return said if said in names else None
        call = isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        if call and node.func.id == "ProfileId" and len(node.args) == 1:
            return named(node.args[0])
        return None

    def collected(node: ast.AST) -> list[str]:
        if isinstance(node, (ast.Set, ast.Tuple, ast.List)):
            return [hit for hit in map(named, node.elts) if hit]
        return []

    def held(node: ast.AST | None) -> list[str]:
        """The names a module constant's value holds: a collection's members, or a dict's keys,
        seen through one wrapping call (`frozenset({...})`, `MappingProxyType({...})`)."""
        if isinstance(node, ast.Call) and len(node.args) == 1 and not node.keywords:
            node = node.args[0]
        if isinstance(node, ast.Dict):
            return [hit for hit in map(named, node.keys) if hit]
        return collected(node) if node is not None else []

    modules = [
        path
        for path in sorted(source.rglob("*.py"))
        if "__pycache__" not in path.parts and not _is_vertical(path.relative_to(source))
    ]
    if not modules:
        raise AssertionError(f"the sweep found no modules under {source}; refusing to pass")
    offenders = []
    for path in modules:
        relative = str(path.relative_to(source))
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        allowed = _allowed_nodes(relative, tree)
        for statement in tree.body:
            if id(statement) in allowed or not isinstance(statement, (ast.Assign, ast.AnnAssign)):
                continue
            targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
            hits = held(statement.value)
            if len(hits) == 1:
                target = ", ".join(t.id for t in targets if isinstance(t, ast.Name))
                offenders.append(
                    f"{relative}:{statement.lineno}: holds one name {hits} in {target}"
                )
        for node in ast.walk(tree):
            if id(node) in allowed:
                continue
            if isinstance(node, ast.Compare):
                operands = [node.left, *node.comparators]
                hits = [hit for hit in map(named, operands) if hit]
                hits += [hit for operand in operands for hit in collected(operand)]
                # Reported as the comparison; the collection itself is not a second finding.
                allowed |= {id(operand) for operand in operands}
                if hits:
                    offenders.append(f"{relative}:{node.lineno}: compares {hits}")
            elif isinstance(node, ast.MatchValue) and named(node.value):
                offenders.append(f"{relative}:{node.lineno}: matches {[named(node.value)]}")
            elif len(collected(node)) >= 2:
                offenders.append(f"{relative}:{node.lineno}: lists {collected(node)}")
    return offenders


def test_no_shared_module_compares_or_lists_provider_names() -> None:
    assert provider_name_branches(_SOURCE, _provider_names()) == []


def test_the_names_cover_every_hook_name_and_profile_id() -> None:
    """Grok's hook is `grok` and its profile `cursor-agent`; both spellings are names."""
    names = _provider_names()
    assert {"claude", "codex", "opencode", "grok", "cursor-agent", "pi", "agy"} <= names


def test_the_allowed_tuple_is_still_there_to_allow() -> None:
    """An allow-list entry whose assignment is gone allows nothing and should go with it."""
    for relative, name in _ALLOWED:
        tree = ast.parse((_SOURCE / relative).read_text(encoding="utf-8"))
        assigned = {
            target.id
            for node in ast.walk(tree)
            if isinstance(node, (ast.Assign, ast.AnnAssign))
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
            if isinstance(target, ast.Name)
        }
        assert name in assigned, f"{name} is no longer assigned in {relative}"


def test_a_comparison_in_a_shared_module_is_reported(tmp_path: pathlib.Path) -> None:
    module = tmp_path / "remote_agents" / "application" / "branchy.py"
    module.parent.mkdir(parents=True)
    module.write_text(
        'def f(provider):\n    if provider == "codex":\n        pass\n'
        '    return provider in frozenset({"claude", "cursor-agent"})\n',
        encoding="utf-8",
    )

    offenders = provider_name_branches(tmp_path / "remote_agents", _provider_names())

    assert offenders == [
        "application/branchy.py:2: compares ['codex']",
        "application/branchy.py:4: lists ['claude', 'cursor-agent']",
    ]


def test_the_shapes_a_review_found_unseen_are_reported(tmp_path: pathlib.Path) -> None:
    """Found by the Stage 3 reviews, which ran the first version of this sweep against them."""
    module = tmp_path / "remote_agents" / "application" / "shapes.py"
    module.parent.mkdir(parents=True)
    module.write_text(
        "def f(p, record):\n"
        '    a = p in ["claude", "codex"]\n'
        '    b = p in ("codex",)\n'
        '    c = record.profile_id != ProfileId("claude")\n'
        "    match p:\n"
        '        case "opencode":\n'
        "            pass\n"
        '    d = "--provider=agy" in p\n'
        '    e = ("--provider", "agy") in p\n',
        encoding="utf-8",
    )

    offenders = provider_name_branches(tmp_path / "remote_agents", _provider_names())

    assert offenders == [
        "application/shapes.py:2: compares ['claude', 'codex']",
        "application/shapes.py:3: compares ['codex']",
        "application/shapes.py:4: compares ['claude']",
        "application/shapes.py:8: compares ['agy']",
        "application/shapes.py:9: compares ['agy']",
        "application/shapes.py:6: matches ['opencode']",
    ]


def test_every_allowed_function_still_exists_to_allow() -> None:
    """An allowance whose function is gone allows nothing and should go with it."""
    for relative, function in _ALLOWED_FUNCTIONS:
        tree = ast.parse((_SOURCE / relative).read_text(encoding="utf-8"))
        names = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        assert function in names, f"{relative} no longer defines {function}"


def test_a_vertical_may_name_itself_and_prose_is_never_a_finding(tmp_path: pathlib.Path) -> None:
    vertical = tmp_path / "remote_agents" / "adapters" / "agents" / "codex" / "hooks.py"
    vertical.parent.mkdir(parents=True)
    vertical.write_text('X = "codex" == "codex"\n', encoding="utf-8")
    shared = tmp_path / "remote_agents" / "application" / "prose.py"
    shared.parent.mkdir(parents=True)
    shared.write_text('"""Unlike codex, claude never..."""\nNAME = "codex"\n', encoding="utf-8")

    assert provider_name_branches(tmp_path / "remote_agents", _provider_names()) == []


def test_a_module_constant_naming_one_provider_or_program_is_reported(
    tmp_path: pathlib.Path,
) -> None:
    """A one-name constant is how a shared module says "this profile is special" without a
    comparison in sight: `GENERATIONAL_PROFILES = frozenset({"cursor-agent"})` and
    `PROFILE_LAUNCH_TOKENS = {"cursor-agent": "grok"}` were compared through, which the
    comparison rule cannot see (BL-154). A declared program's name counts as a name."""
    module = tmp_path / "remote_agents" / "domain" / "constants.py"
    module.parent.mkdir(parents=True)
    module.write_text(
        'ONE = frozenset({"cursor-agent"})\n'
        'TOKENS = {"cursor-agent": "grok"}\n'
        'PROGRAMS = ("grok",)\n'
        'LISTED: list[str] = ["codex"]\n'
        'WRAPPED = MappingProxyType({"claude": 1})\n'
        'TABLE = {"claude": 1, "codex": 2}\n'
        'OTHER = ("not-a-provider",)\n'
        "def f():\n"
        '    local = ("codex",)\n',
        encoding="utf-8",
    )

    offenders = provider_name_branches(tmp_path / "remote_agents", _provider_names())

    assert offenders == [
        "domain/constants.py:1: holds one name ['cursor-agent'] in ONE",
        "domain/constants.py:2: holds one name ['cursor-agent'] in TOKENS",
        "domain/constants.py:3: holds one name ['grok'] in PROGRAMS",
        "domain/constants.py:4: holds one name ['codex'] in LISTED",
        "domain/constants.py:5: holds one name ['claude'] in WRAPPED",
    ]


def test_the_names_cover_every_declared_program() -> None:
    """Grok Build is no profile, but `cursor-agent` declares it."""
    assert "grok" in _provider_names()


def test_the_sweep_fails_when_it_parsed_no_file(tmp_path: pathlib.Path) -> None:
    empty = tmp_path / "remote_agents"
    empty.mkdir()
    try:
        provider_name_branches(empty, _provider_names())
    except AssertionError as error:
        assert "found no modules" in str(error)
    else:
        raise AssertionError("a sweep over no file passed")
