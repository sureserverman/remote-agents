"""No key sequence in the terminal runtime escapes the check that it lands on the right screen.

`TmuxGateway.send_keys` types whatever it is given. Every sequence the runtime sends that ends in
`Enter` can approve a dialog it lands on -- every measured approval dialog opens on its yes
option (BL-055; DEC-063's never-approve clause) -- so such a sequence goes through
`send_keys_when`, which judges a styled capture under the key lock first. What still calls
`send_keys` directly is listed here, each with the reason it may, and anything new fails this
test until somebody writes its reason.
The rule is DEC-103.
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

_RUNTIME = Path(__file__).resolve().parents[2] / "src/remote_agents/adapters/tmux/runtime.py"
_CONTROL_PANE = (
    Path(__file__).resolve().parents[2] / "src/remote_agents/adapters/tmux/control_pane.py"
)

#: (method, keys expression) -> how many such calls, and why each may send unguarded.
_ALLOWED: dict[tuple[str, str], tuple[int, str]] = {
    ("_remote_control", "REMOTE_CONTROL_DISMISS_MENU_KEYS"): (
        2,
        "`Escape` alone approves nothing: it dismisses the menu our own `/remote-control` opened, "
        "and at worst declines a dialog or interrupts a turn",
    ),
}


def keyed_calls(source: str) -> Counter[tuple[str, str]]:
    """Every `self._gateway.send_keys(...)` in `source`, by enclosing method and keys expression.

    Syntactic: a call through an alias (`gateway = self._gateway`) would not be found. The
    runtime has none; one added would need this sweep widened in the same change.
    """
    found: Counter[tuple[str, str]] = Counter()
    for method in ast.walk(ast.parse(source)):
        if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(method):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "send_keys"
                and ast.unparse(node.func.value) == "self._gateway"
            ):
                found[(method.name, ast.unparse(node.args[1]))] += 1
    return found


def test_every_keyed_call_in_the_runtime_is_listed_with_its_reason() -> None:
    found = keyed_calls(_RUNTIME.read_text(encoding="utf-8"))
    allowed = Counter({key: count for key, (count, _reason) in _ALLOWED.items()})

    unlisted = found - allowed
    assert not unlisted, f"unguarded key sequences with no stated reason: {dict(unlisted)}"
    stale = allowed - found
    assert not stale, f"listed reasons for calls that no longer exist: {dict(stale)}"


def test_the_keyed_sweep_catches_an_unlisted_call() -> None:
    """The sweep itself, proved against a mutant: a stop sent the old way is found."""
    source = _RUNTIME.read_text(encoding="utf-8")
    mutant = source + (
        "\n\nclass _Mutant:\n"
        "    async def graceful_stop(self, session_id, profile):\n"
        "        await self._gateway.send_keys(session_id, profile.graceful_keys)\n"
    )

    added = keyed_calls(mutant) - keyed_calls(source)

    assert added == Counter({("graceful_stop", "profile.graceful_keys"): 1})


def test_every_agent_whose_stop_submits_declares_a_composer() -> None:
    """A stop ending in `Enter` is judged by the agent's composer; without one it goes unchecked.

    `TmuxTerminal.graceful_stop` sends an unguarded stop for an agent with no composer, which is
    only safe while no such agent's stop submits anything. This is what keeps that true.
    """
    from remote_agents.adapters.agents.registry import profile_composers
    from remote_agents.domain.profiles import closed_profiles

    composers = profile_composers()
    submitting = [
        str(profile.profile_id) for profile in closed_profiles() if "Enter" in profile.graceful_keys
    ]
    assert submitting, "no stop submits anything, so this check would be vacuous"

    assert [agent for agent in submitting if agent not in composers] == []


#: (method, keys expression) -> how many such guarded calls, and what their check refuses.
_GUARDED: dict[tuple[str, str], tuple[str, str, str]] = {
    ("graceful_stop", "profile.graceful_keys"): (
        "check",
        "unasked",
        "the owner's stop (`stoppable`): a draft, shell mode, a dialog or the open Remote Control "
        "menu; the rollover's (`idle`, DEC-115): anything but an idle composer; a dialog between "
        "keys",
    ),
    ("_confirm_trust_answer", "movement"): (
        "planned",
        "planned",
        "a trust dialog the movement was not planned from (DEC-078/079); the same before each "
        "later key",
    ),
    ("_confirm_trust_answer", "(keys[-1],)"): (
        "on_answer",
        "on_answer",
        "anything but the cursor seen on the chosen answer -- an Enter onto the other row "
        "answered no, or trusted a declined folder (2026-10-05 live run); for a dialog answered "
        "by its own letter (Grok Build's `y`/`n`), anything but that dialog still asking",
    ),
    ("_confirmed_exit", "keys"): (
        "stoppable",
        "noticed",
        "anything but an idle composer judged under the lock, or for an owner's stop a running "
        "turn where the exit was measured ending it (Grok Build's `Ctrl+D`, never onto a draft "
        "or a dialog); between keys, any screen without the exit notice",
    ),
    ("_answered_exit_tasks", "exit_tasks.keys"): (
        "asking",
        "asking",
        "anything but the exit's background-work question with the cursor on the answer that "
        "ends that work (R9, the rollover's stop only); the same before each later key",
    ),
    ("_deliver_binding_line", "_CLEAR_DRAFT_KEYS"): (
        "only_line",
        "only_line",
        "a dialog, or a composer holding anything but what is left of the service's own line",
    ),
    ("_clear_own_stale_line", "_CLEAR_DRAFT_KEYS"): (
        "own_stale_line",
        "own_stale_line",
        "a dialog, or a composer holding anything but this session's own earlier binding line",
    ),
    ("interrupt_turn", "(interrupt.key,)"): (
        "running",
        "running",
        "anything but the marked turn the owner's Interrupt named, still running: a dialog, an "
        "unread screen, another turn, and a draft where the key would delete it (one key, so "
        "nothing is ever sent after the first)",
    ),
    ("press_when", "(key,)"): (
        "still_shown",
        "still_shown",
        "anything but the permission card the owner was shown (an ask card), the same idle "
        "mode screen the mode stepper just read (Shift+Tab), or the same Remote Control panel "
        "row the switch just read, whole and unchanged, as the agent's own vertical reads it "
        "(one key, so nothing is ever sent after the first)",
    ),
    ("open_command_menu", "(command,)"): (
        "accepts",
        "accepts",
        "anything but the idle, empty composer the command is opened from, read under the "
        "pane's key lock and the agent's own vertical (Grok's `/remote` command)",
    ),
    ("open_command_menu", "('Enter',)"): (
        "still",
        "still",
        "anything but the command menu showing that command, polled briefly after the command "
        "and re-read under the pane's key lock before Enter; the menu then opens Grok's "
        "`/remote` panel",
    ),
    ("_interrupt_running_turn", "interrupt"): (
        "running",
        "running",
        "anything but a running turn (a dialog reads DIALOG, not BUSY); before each later key too",
    ),
    ("_remote_control", "REMOTE_CONTROL_ENABLE_KEYS"): (
        "lambda",
        "unasked",
        "anything but an idle composer not already on; a dialog between keys",
    ),
    ("_remote_control", "REMOTE_CONTROL_OPEN_MENU_KEYS"): (
        "lambda",
        "unasked",
        "anything but an idle composer with no menu up and not already off; a dialog between keys",
    ),
    ("_remote_control", "REMOTE_CONTROL_DISCONNECT_KEYS"): (
        "menu_up",
        "menu_up",
        "a screen whose menu is not open, before the first arrow and each after it",
    ),
}
"""(method, keys expression) -> (the check, the between-key check, what they refuse). One row per
call; the checks are named so that repointing either is a change to this table, not a silent one.
A lambda is listed as `lambda`: its body is what `_constant` reads."""


def guarded_calls(
    source: str,
) -> list[tuple[str, str, ast.Call, ast.FunctionDef | ast.AsyncFunctionDef]]:
    """Every `self._gateway.send_keys_when(...)`: method, keys expression, the call, the method."""
    found = []
    for method in ast.walk(ast.parse(source)):
        if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(method):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "send_keys_when"
                and ast.unparse(node.func.value) == "self._gateway"
            ):
                found.append((method.name, ast.unparse(node.args[1]), node, method))
    return found


def _constant(check: ast.expr, method: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """A check that decides nothing: a constant, a lambda of one, or a local function or local
    name bound to one. Syntactic, like the sweep: `lambda c: not False` would pass it."""
    if isinstance(check, ast.Constant):
        return True
    if isinstance(check, ast.Lambda):
        return isinstance(check.body, ast.Constant)
    if isinstance(check, ast.Name):
        for inner in ast.walk(method):
            if isinstance(inner, ast.FunctionDef) and inner.name == check.id:
                returns = [node for node in ast.walk(inner) if isinstance(node, ast.Return)]
                return all(isinstance(ret.value, ast.Constant) for ret in returns)
            if isinstance(inner, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == check.id for target in inner.targets
            ):
                return _constant(inner.value, method)
    return False


def _between(call: ast.Call) -> ast.expr | None:
    return next((kw.value for kw in call.keywords if kw.arg == "between"), None)


def test_every_guarded_send_is_listed_with_what_it_refuses() -> None:
    calls = guarded_calls(_RUNTIME.read_text(encoding="utf-8"))
    found = Counter((method, keys) for method, keys, _call, _where in calls)
    listed = Counter({key: 1 for key in _GUARDED})

    assert not found - listed, f"guarded sends nobody has described: {dict(found - listed)}"
    assert not listed - found, (
        f"described guarded sends that no longer exist: {dict(listed - found)}"
    )


def _named(check: ast.expr | None) -> str:
    return "lambda" if isinstance(check, ast.Lambda) else ast.unparse(check) if check else "none"


def test_every_guarded_send_uses_the_checks_listed_for_it() -> None:
    uses = {
        (method, keys): (_named(call.args[2]), _named(_between(call)))
        for method, keys, call, _where in guarded_calls(_RUNTIME.read_text(encoding="utf-8"))
    }

    assert uses == {key: (check, between) for key, (check, between, _why) in _GUARDED.items()}


def test_no_guarded_send_is_licensed_by_a_constant_check() -> None:
    """A guarded send with `lambda capture: True` is an unguarded send the first sweep misses."""
    constant = [
        (method, keys)
        for method, keys, call, where in guarded_calls(_RUNTIME.read_text(encoding="utf-8"))
        if _constant(call.args[2], where)
    ]

    assert constant == []


def test_every_guarded_send_rechecks_before_its_later_keys() -> None:
    """A guarded send with no `between=` -- or a constant one -- sends every key after the first
    blind, which is the `/exit Enter Enter` a dialog raised meanwhile would take (DEC-103)."""
    blind = [
        (method, keys)
        for method, keys, call, where in guarded_calls(_RUNTIME.read_text(encoding="utf-8"))
        if _between(call) is None or _constant(_between(call), where)
    ]

    assert blind == []


def test_the_guarded_sweep_catches_a_constant_check() -> None:
    """The sweep, proved against a mutant: a stop licensed by `lambda capture: True`."""
    mutant = _RUNTIME.read_text(encoding="utf-8") + (
        "\n\nclass _Mutant:\n"
        "    async def graceful_stop(self, session_id, profile):\n"
        "        await self._gateway.send_keys_when(\n"
        "            session_id, profile.graceful_keys, lambda capture: True\n"
        "        )\n"
    )

    flagged = [
        (method, keys)
        for method, keys, call, where in guarded_calls(mutant)
        if _constant(call.args[2], where)
    ]
    assert flagged == [("graceful_stop", "profile.graceful_keys")]


#: Every raw `send-keys` the temporary pane controller issues, and what licenses it.
_PANE_KEYED: dict[tuple[str, str], str] = {
    ("press_when", "key"): (
        "only after `_usable(capture)` and `allowed(main_area(capture, ...))`, under the pane's "
        "own lock; the pane is this project's private temporary one"
    ),
    ("open_command_menu", "command"): (
        "only after `_usable(capture)` and `allowed(main_area(capture, ...))` accepts the idle "
        "composer, under the pane's own lock"
    ),
    ("open_command_menu", "'Enter'"): (
        "only after a fresh capture and `between(...)` accepts the command menu the command opened"
    ),
}


def pane_keyed_calls(source: str) -> Counter[tuple[str, str]]:
    """Every raw `send-keys` through a temporary pane's runner, by method and key expression."""
    found: Counter[tuple[str, str]] = Counter()
    for method in ast.walk(ast.parse(source)):
        if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(method):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "_run"
                and ast.unparse(node.func.value) == "self"
                and node.args
                and ast.unparse(node.args[0]) == "'send-keys'"
            ):
                key = ast.unparse(node.args[3]) if len(node.args) > 3 else "<missing>"
                found[(method.name, key)] += 1
    return found


def test_every_temporary_pane_key_is_listed_with_what_it_refuses() -> None:
    found = pane_keyed_calls(_CONTROL_PANE.read_text(encoding="utf-8"))
    listed = Counter({key: 1 for key in _PANE_KEYED})

    assert not found - listed, f"temporary pane keys nobody described: {dict(found - listed)}"
    assert not listed - found, (
        f"described temporary pane keys no longer sent: {dict(listed - found)}"
    )


def test_the_temporary_pane_key_sweep_catches_an_unlisted_send() -> None:
    source = _CONTROL_PANE.read_text(encoding="utf-8")
    mutant = source + (
        "\n\nclass _Mutant:\n"
        "    async def escape(self):\n"
        "        await self._run('send-keys', '-t', self._pane_id or '', 'F2')\n"
    )
    added = pane_keyed_calls(mutant) - pane_keyed_calls(source)
    assert added == Counter({("escape", "'F2'"): 1})


def test_the_guarded_sweep_catches_a_blind_or_disguised_recheck() -> None:
    """Mutants: no `between=`, and a local name bound to `lambda capture: True`."""
    base = _RUNTIME.read_text(encoding="utf-8")
    no_between = base + (
        "\n\nclass _NoBetween:\n"
        "    async def graceful_stop(self, session_id, profile):\n"
        "        await self._gateway.send_keys_when(session_id, profile.graceful_keys, ok)\n"
    )
    disguised = base + (
        "\n\nclass _Disguised:\n"
        "    async def graceful_stop(self, session_id, profile):\n"
        "        check = lambda capture: True\n"
        "        await self._gateway.send_keys_when(\n"
        "            session_id, profile.graceful_keys, check, between=check\n"
        "        )\n"
    )

    for mutant in (no_between, disguised):
        extra = guarded_calls(mutant)[len(guarded_calls(base)) :]
        assert extra and all(
            _between(call) is None or _constant(_between(call), where)
            for _method, _keys, call, where in extra
        )


_COMPOSITION = Path(__file__).resolve().parents[2] / "src/remote_agents/composition/service.py"

#: The ways to give an agent text a turn reads: the message chooser, the paste behind it
#: (`test_one_message_door.py` keeps it out of every sender), and a binding `!` line.
_TYPING = ("delivery.send", "terminal.send_prompt", "terminal.send_binding_line")

#: Wirings that hand an unattended path the terminal's send as it is, how many in each
#: function, and the guard each relies on for a provider whose server says a turn runs
#: (BL-166). Every other wiring wraps it in `guarded_send`, the screen read first.
_BARE_SENDS: dict[str, tuple[int, str]] = {
    "build_restart_resume": (
        1,
        "InterruptedResumePass asks `working` itself and types nothing unless it answers False",
    ),
}


def _bare_sends(source: str) -> Counter[str]:
    """Every typing send in `source` not wrapped in `guarded_send`, by enclosing function."""
    found: Counter[str] = Counter()
    tree = ast.parse(source)
    wrapped = {
        id(node.args[0])
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "guarded_send" and node.args
    }
    for function in tree.body:
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(function):
            if (
                isinstance(node, ast.Attribute)
                and ast.unparse(node) in _TYPING
                and id(node) not in wrapped
            ):
                found[function.name] += 1
    return found


def test_every_unattended_send_asks_the_provider_whether_a_turn_runs() -> None:
    found = _bare_sends(_COMPOSITION.read_text(encoding="utf-8"))

    assert found == Counter({name: count for name, (count, _why) in _BARE_SENDS.items()})


def test_every_guarded_send_reads_the_screen_before_the_server() -> None:
    """Screen first: a dialog or a gone pane keeps its own refusal (a server answers "running"
    while an answer is pending)."""
    tree = ast.parse(_COMPOSITION.read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "guarded_send"
    ]

    assert len(calls) >= 4
    assert all(
        len(call.args) == 3 and ast.unparse(call.args[2]) == "terminal.pane_idle" for call in calls
    ), [ast.unparse(call) for call in calls]


def test_the_relay_and_the_rollover_are_wired_the_provider_s_word() -> None:
    """Their guards live inside them; dropping the keyword would undo BL-166 silently."""
    tree = ast.parse(_COMPOSITION.read_text(encoding="utf-8"))
    for name in ("PromptRelay", "RolloverPass"):
        (call,) = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and ast.unparse(node.func) == name
        ]
        given = {keyword.arg: ast.unparse(keyword.value) for keyword in call.keywords}
        assert "working" in given.get("turn_running", ""), (name, given)


def test_the_bare_send_sweep_catches_an_unwrapped_wiring() -> None:
    mutant = "def compose_service(terminal):\n    return dict(send=terminal.send_prompt)\n"
    wrapped = (
        "def compose_service(terminal):\n"
        "    return dict(send=guarded_send(terminal.send_prompt, None, terminal.pane_idle))\n"
    )

    assert _bare_sends(mutant) == Counter({"compose_service": 1})
    assert _bare_sends(mutant.replace("terminal.send_prompt", "delivery.send")) == Counter(
        {"compose_service": 1}
    )
    assert _bare_sends(wrapped) == Counter()
    assert _bare_sends(mutant + mutant.replace("compose_service", "x")) == Counter(
        {"compose_service": 1, "x": 1}
    )
