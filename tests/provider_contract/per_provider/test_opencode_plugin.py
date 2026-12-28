"""The generated OpenCode plugin, driven by a real JavaScript runtime against real captures.

The plugin is the one artifact in this project that runs inside somebody else's process in
somebody else's language, so asserting its *source text* would prove nothing: a regex over
generated JavaScript cannot tell a handler that drops `metadata` from one that reads it and
then discards it later. `node` is therefore driven for real, with the plugin's spawned command
pointed at a capture script, and what is asserted is the document the plugin actually delivers
to `spool_agent_event`'s stdin.

The payloads come from `fixtures/opencode/*.json`, which carry their own capture provenance
(`docs/acceptance-2026-09-06-opencode-activity.md`) and whose identifiers and commands are
synthetic per GDEC-SEC-001 — deliberately recognisable, so the leak assertions below can name
the exact string that must not appear.

**A missing `node` skips rather than fails**, and the skip carries its reason (DEC-059: what is
not run is a named set). CI asserts `node --version` in its dependency step, so the skip is a
developer-machine allowance and never a hole in the badge.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from remote_agents.adapters.agents.hook_identity import RosterEntry, roster_path, write_roster
from remote_agents.adapters.agents.opencode.plugin import PLUGIN_RELATIVE_PATH, plugin_source
from remote_agents.production import ProductionPaths

pytestmark = pytest.mark.requires_node

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "opencode"

#: The literal command the `permission.asked` capture carries in three separate places
#: (`patterns`, `metadata.command`, and — as a glob — `always`). Nothing this plugin delivers
#: may contain any part of it.
_SYNTHETIC_COMMAND = "rm -rf /home/owner/secret-project"

#: The plugin factory's argument, shaped as OpenCode's own documented `PluginInput` rather than
#: as an empty object. The plugin ignores it today; the harness carries the real keys so that an
#: edit which starts destructuring one is checked against the shape OpenCode actually passes,
#: instead of against a stub that would accept anything. Raised as a Tier-1 suggestion.
_PLUGIN_INPUT = """{{
  client: {{}},
  app: {{}},
  $: () => {{}},
  directory: process.cwd(),
  worktree: process.cwd(),
}}"""

_HARNESS = """
import * as plugin from "./{module}";

// One event, or a list of them delivered in order to the same plugin instance.
const given = JSON.parse(process.argv[2]);
const events = Array.isArray(given) ? given : [given];
for (const exported of [plugin.default.server]) {{
  if (typeof exported !== "function") continue;
  const hooks = await exported({input});
  if (!hooks || typeof hooks.event !== "function") continue;
  for (const event of events) await hooks.event({{ event }});
}}
"""

_CAPTURE = """
import sys
from pathlib import Path

Path(sys.argv[1]).write_bytes(sys.stdin.buffer.read())
"""


#: The plugin's wait while a content test drives it: well inside `_run`'s 60 s timeout, and
#: far past any start-up a loaded runner has shown.
_CONTENT_WAIT_MS = 30_000


def _node() -> str:
    found = shutil.which("node")
    if found is None:
        pytest.skip("no `node` on this machine, so the generated plugin cannot be executed")
    return found


def _event(name: str) -> dict:
    """One captured payload, with the fixture's own provenance keys taken back off."""
    document = json.loads((_FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return {key: value for key, value in document.items() if not key.startswith("_")}


def _run(
    tmp_path: Path,
    event: dict | list[dict],
    command: list[str],
    *,
    session_id: str | None,
    timeout: float,
) -> float:
    """Render the plugin around `command`, drive one event through node, return the elapsed."""
    node = _node()
    plugin = tmp_path / PLUGIN_RELATIVE_PATH.name
    plugin.write_text(plugin_source(command), encoding="utf-8")
    harness = tmp_path / "harness.mjs"
    harness.write_text(
        _HARNESS.format(module=plugin.name, input=_PLUGIN_INPUT.format()), encoding="utf-8"
    )

    environment = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}
    if session_id is not None:
        environment["REMOTE_AGENTS_SESSION_ID"] = session_id
    started = time.monotonic()
    finished = subprocess.run(
        [node, str(harness), json.dumps(event)],
        capture_output=True,
        env=environment,
        timeout=timeout,
    )
    assert finished.returncode == 0, finished.stderr.decode()
    return time.monotonic() - started


def _drive(
    tmp_path: Path, event: dict | list[dict], *, session_id: str | None = "sess-opencode"
) -> bytes | None:
    """Run the generated plugin under node against one event; return what it delivered."""
    delivered = tmp_path / "delivered.json"
    capture = tmp_path / "capture.py"
    capture.write_text(_CAPTURE, encoding="utf-8")

    # The capture runs under this interpreter, as the real spool command runs under the
    # install's, and with the wait raised: these tests read *what* is delivered, and the
    # deadline has its own tests below. Measured on a macOS runner under `-n auto`
    # (2026-10-11): a bare `python3` there is Xcode's `/usr/bin/python3` stub, whose first
    # start did not reach the script's first line inside the 5 s wait, so nothing was delivered.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            "remote_agents.adapters.agents.opencode.plugin._WAIT_MILLISECONDS", _CONTENT_WAIT_MS
        )
        _run(
            tmp_path,
            event,
            [sys.executable, str(capture), str(delivered)],
            session_id=session_id,
            timeout=60,
        )
    return delivered.read_bytes() if delivered.exists() else None


def test_session_idle_delivers_its_occurrence_and_opencodes_own_session_id(tmp_path: Path) -> None:
    """The occurrence, and `properties.sessionID` as `session_id` -- the conversation a restart
    resumes with `opencode --session` (BL-134). Nothing else from the payload: not its `id`."""
    event = _event("session_idle")
    delivered = _drive(tmp_path, event)

    assert delivered is not None
    assert json.loads(delivered) == {
        "hook_event_name": "session.idle",
        "session_id": event["properties"]["sessionID"],
    }
    assert event["id"] not in delivered.decode()


@pytest.mark.parametrize("properties", [{}, {"sessionID": 7}, None])
def test_session_idle_sends_no_id_it_cannot_read_as_a_string(
    tmp_path: Path, properties: dict | None
) -> None:
    event = {**_event("session_idle"), "properties": properties}
    delivered = _drive(tmp_path, event)

    assert delivered is not None
    assert json.loads(delivered) == {"hook_event_name": "session.idle"}


def _child(kind: str = "session.created") -> dict:
    """A sub-agent's session as OpenCode announces it: `info.parentID` names its parent."""
    return {
        "type": kind,
        "properties": {
            "info": {
                "id": "ses_child00000000000000000000",
                "parentID": "ses_parent0000000000000000000",
                "title": "a secret task title",
                "directory": "/home/owner/secret-project",
            }
        },
    }


def _idle(session: str) -> dict:
    return {"type": "session.idle", "properties": {"sessionID": session}}


@pytest.mark.parametrize("kind", ["session.created", "session.updated"])
def test_a_child_sessions_idle_delivers_nothing(tmp_path: Path, kind: str) -> None:
    """A sub-agent finishing is not the managed session finishing, and its id is not the
    conversation a restart resumes (Stage 2 gate review)."""
    events = [_child(kind), _idle("ses_child00000000000000000000")]

    assert _drive(tmp_path, events) is None


def test_the_parents_idle_after_its_childs_is_still_delivered(tmp_path: Path) -> None:
    events = [
        _child(),
        _idle("ses_child00000000000000000000"),
        _idle("ses_parent0000000000000000000"),
    ]
    delivered = _drive(tmp_path, events)

    assert delivered is not None
    assert json.loads(delivered) == {
        "hook_event_name": "session.idle",
        "session_id": "ses_parent0000000000000000000",
    }
    for secret in ("secret task title", "secret-project", "ses_child"):
        assert secret not in delivered.decode()


@pytest.mark.parametrize("session", ["-x", "x" * 200, "has space", "a/b"])
def test_session_idle_with_an_id_that_is_no_token_still_delivers_its_occurrence(
    tmp_path: Path, session: str
) -> None:
    """The id is dropped, never the finished record (it would overflow the spool's bound)."""
    delivered = _drive(tmp_path, _idle(session))

    assert delivered is not None
    assert json.loads(delivered) == {"hook_event_name": "session.idle"}


def test_permission_asked_delivers_the_tool_class_and_never_the_command(tmp_path: Path) -> None:
    """`properties.permission` at most — `patterns`, `metadata`, `always` and `tool` stay put."""
    delivered = _drive(tmp_path, _event("permission_asked"))

    assert delivered is not None
    assert json.loads(delivered) == {
        "hook_event_name": "permission.asked",
        "permission": "bash",
    }
    text = delivered.decode()
    assert _SYNTHETIC_COMMAND not in text
    for forbidden in ("patterns", "metadata", "always", "tool", "sessionID", "per_synthetic"):
        assert forbidden not in text


def test_an_event_carrying_no_session_id_delivers_nothing(tmp_path: Path) -> None:
    """Identity comes from the environment variable, and without it there is nothing to key."""
    assert _drive(tmp_path, _event("session_idle"), session_id=None) is None


def test_an_empty_session_id_delivers_nothing_either(tmp_path: Path) -> None:
    """An exported-but-empty variable is the same absence, and must not spawn a command."""
    assert _drive(tmp_path, _event("session_idle"), session_id="") is None


@pytest.mark.parametrize(
    "unlicensed",
    [
        {"type": "permission.replied", "properties": {"reply": "reject"}},
        {"type": "plugin.added", "properties": {"name": "somebody-elses"}},
        {"type": "message.part.updated", "properties": {"text": "the agent's own words"}},
        {"type": "session.updated", "properties": {"sessionID": "ses_x"}},
    ],
    ids=["permission.replied", "plugin.added", "message.part.updated", "session.updated"],
)
def test_every_other_event_type_is_dropped_by_name(tmp_path: Path, unlicensed: dict) -> None:
    """The `event` stream carried 14 types across two short runs; 12 of them are not ours."""
    assert _drive(tmp_path, unlicensed) is None


def test_a_permission_ask_without_a_string_class_still_reports_the_wait(tmp_path: Path) -> None:
    """An unmeasured shape costs the ask class, never the notification that one is waiting."""
    event = _event("permission_asked")
    event["properties"]["permission"] = {"not": "a string"}

    delivered = _drive(tmp_path, event)

    assert delivered is not None
    assert json.loads(delivered) == {"hook_event_name": "permission.asked"}


def test_a_spool_command_that_never_finishes_is_killed_and_the_session_moves_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bounded wait must end the child, not merely stop waiting for it.

    A spawned process keeps the host's event loop alive by itself, so a handler that resolved
    its promise and walked away would hand OpenCode a process it cannot exit -- the hang the
    bound exists to prevent, arriving through the bound. What proves the kill happened is that
    `node` itself returns: the command below would otherwise sit there for a full minute, and
    the `timeout` on this run is a fifth of that.

    A Tier-1 review found the leak. It proposed `child.unref()` alongside the kill; that half is
    deliberately not taken, because unref'ing the child as well as the timer lets node exit with
    the delivery still pending, which loses the `session.idle` record the wait was added for.
    """
    monkeypatch.setattr("remote_agents.adapters.agents.opencode.plugin._WAIT_MILLISECONDS", 300)

    elapsed = _run(
        tmp_path,
        _event("session_idle"),
        ["python3", "-c", "import time; time.sleep(60)"],
        session_id="sess-opencode",
        timeout=12,
    )

    assert elapsed < 10, "node did not exit, so the hung spool command was left holding it open"


def test_a_child_that_ignores_sigterm_does_not_hold_the_host_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`kill()` sends SIGTERM, and SIGTERM is a request. A wedged child must not outrank it.

    The sibling case above proves the kill works on a child that respects it, and an adversarial
    review measured what that test could not see: a child ignoring SIGTERM left node alive past
    20 seconds, because a referenced child holds the event loop open whether it is dying or not.
    The child is now released as well as signalled, which is safe only at this point -- the wait
    has expired and the record is already given up on.
    """
    monkeypatch.setattr("remote_agents.adapters.agents.opencode.plugin._WAIT_MILLISECONDS", 300)

    elapsed = _run(
        tmp_path,
        _event("session_idle"),
        [
            "python3",
            "-c",
            "import signal,time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\ntime.sleep(30)\n",
        ],
        session_id="sess-opencode",
        timeout=12,
    )

    assert elapsed < 10, "node was held open by a child that would not take SIGTERM"


def test_the_handler_called_with_no_argument_does_not_throw(tmp_path: Path) -> None:
    """ "Every path is inside a try" has to include reading the argument.

    Destructuring in the parameter list runs before the try is entered, so a host calling this
    against its own documented `({ event })` signature would reject with a TypeError nothing
    here could catch -- which is the "nothing can fail the session it runs in" claim failing on
    its own doorstep. Found by an adversarial review.
    """
    node = _node()
    plugin = tmp_path / PLUGIN_RELATIVE_PATH.name
    plugin.write_text(plugin_source(["/nonexistent/interpreter"]), encoding="utf-8")
    harness = tmp_path / "bare.mjs"
    harness.write_text(
        f'import * as plugin from "./{plugin.name}";\n'
        "for (const exported of [plugin.default.server]) {\n"
        '  if (typeof exported !== "function") continue;\n'
        "  const hooks = await exported({});\n"
        '  if (hooks && typeof hooks.event === "function") await hooks.event();\n'
        "}\n",
        encoding="utf-8",
    )

    finished = subprocess.run(
        [node, str(harness)],
        capture_output=True,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "REMOTE_AGENTS_SESSION_ID": "s"},
        timeout=60,
    )

    assert finished.returncode == 0, finished.stderr.decode()
    assert b"TypeError" not in finished.stderr


_V2_HARNESS = """
import { readFileSync, writeFileSync } from "node:fs";
const events = JSON.parse(readFileSync("events.json", "utf8"));
const ctx = { event: { async *subscribe() {
  for (const event of events) {
    if (event.roster !== undefined) writeFileSync(process.argv[2], event.roster);
    else yield event;
  }
} } };
const running = [];
for (let copy = 0; copy < Number(process.argv[3]); copy += 1) {
  // A query makes each import its own module, as each load in one service is.
  const plugin = (await import(`./index.mjs?copy=${copy}`)).default;
  running.push(plugin.setup(ctx));
}
for (const cleanup of running) await cleanup();
"""


def _v2(
    tmp_path: Path,
    events: list[dict],
    managed: tuple[str, ...] = ("ses_root",),
    *,
    roster: str | None = None,
    default_directory: bool = False,
    copies: int = 1,
) -> list[dict]:
    """What the v2 half hands its spool command for `events`, with nothing in its environment."""
    home = tmp_path / "home"
    activity = (
        ProductionPaths.for_home(home).activity_directory
        if default_directory
        else tmp_path / "spool"
    )
    path = roster_path(activity, "opencode")
    path.parent.mkdir(parents=True, mode=0o700)
    if roster is None:
        write_roster(
            path,
            [
                RosterEntry(f"managed-{n}", "/work", datetime.now(UTC), None, conversation)
                for n, conversation in enumerate(managed)
            ],
        )
    elif roster:
        path.write_text(roster, encoding="utf-8")
    records = tmp_path / "records"
    command = [
        sys.executable,
        "-c",
        "import sys; open(sys.argv[1], 'ab').write(sys.stdin.buffer.read() + b'\\n')",
        str(records),
    ]
    if not default_directory:
        command += ["--activity-dir", str(activity)]
    (tmp_path / "index.mjs").write_text(plugin_source(command), encoding="utf-8")
    (tmp_path / "probe.mjs").write_text(_V2_HARNESS, encoding="utf-8")
    (tmp_path / "events.json").write_text(json.dumps(events), encoding="utf-8")
    subprocess.run(
        [_node(), "probe.mjs", str(path), str(copies)],
        cwd=tmp_path,
        env={"HOME": str(home), "PATH": "/bin:/usr/bin"},
        check=True,
        timeout=60,
    )
    if not records.exists():
        return []
    return [json.loads(row) for row in records.read_text(encoding="utf-8").splitlines()]


_numbers = itertools.count(1)


def _wire(kind: str, session: str = "ses_root", **data: object) -> dict:
    """One v2 event in its measured shape: an `evt_` id on top, the session inside `data`."""
    inside = (
        {"form": {"sessionID": session} | data}
        if kind == "form.created"
        else {"sessionID": session} | data
    )
    return {"id": f"evt_{next(_numbers):026d}", "type": kind, "data": inside}


def _turn(session: str, words: str) -> list[dict]:
    return [
        _wire("session.execution.started", session),
        _wire("session.text.ended", session, text=words),
        _wire("session.execution.succeeded", session),
    ]


def test_v2_delivers_each_licensed_event_with_its_id_and_its_conversation(tmp_path: Path) -> None:
    ask = _wire("permission.asked", action="shell", resources=["private fixture"])
    form = _wire("form.created", fields=[{"description": "Which target?", "title": "Target"}])
    turn = _turn("ses_root", "the final words")
    interrupted = [
        _wire("session.execution.started"),
        _wire("session.execution.interrupted"),
        _wire("session.execution.succeeded"),
    ]
    failed = [_wire("session.execution.started"), _wire("session.execution.failed")]

    delivered = _v2(
        tmp_path, [*interrupted, *failed, *turn, _wire("session.execution.succeeded"), ask, form]
    )

    def record(event: dict, **extra: object) -> dict:
        named = {"hook_event_name": event["type"], "session_id": "ses_root"}
        return named | {"event_id": event["id"]} | extra

    assert delivered == [
        record(interrupted[0]),
        record(interrupted[1]),
        record(failed[0]),
        record(failed[1]),
        record(turn[0]),
        record(turn[2], detail="the final words"),
        record(ask, permission="shell", detail="private fixture"),
        record(form, detail="Which target?"),
    ]


def _model(name: str, provider: str = "opencode-go", **more: str) -> dict:
    return {"id": name, "providerID": provider} | more


@pytest.mark.parametrize(
    ("previous", "model", "said"),
    [
        (_model("deepseek"), _model("kimi", variant="high"), "deepseek \u2192 kimi"),
        # The same model of another provider is another bill, so then both are named.
        (
            _model("deepseek", "opencode"),
            _model("deepseek"),
            "opencode/deepseek \u2192 opencode-go/deepseek",
        ),
        (None, _model("kimi"), "kimi"),
        # Only its effort changed.
        (_model("kimi", variant="high"), _model("kimi"), None),
        (_model("kimi"), None, None),
        (_model("kimi"), {"id": 7}, None),
    ],
)
def test_v2_says_which_model_a_session_went_to(tmp_path: Path, previous, model, said) -> None:
    named = {"model": model, "previous": previous}
    change = _wire("session.model.selected", **{k: v for k, v in named.items() if v is not None})

    delivered = _v2(tmp_path, [change, _wire("session.model.selected", "ses_owner", **named)])

    record = {"hook_event_name": change["type"], "session_id": "ses_root", "detail": said}
    assert delivered == ([] if said is None else [record | {"event_id": change["id"]}])


def test_v2_one_copy_sends_each_event_when_a_service_loads_several(tmp_path: Path) -> None:
    """A send blocks the whole service, so the other copies' sends would stall every session."""
    turns = [*_turn("ses_root", "first"), *_turn("ses_root", "second")]

    delivered = _v2(tmp_path, turns, copies=3)

    assert [(row["event_id"], row.get("detail")) for row in delivered] == [
        (turns[0]["id"], None),
        (turns[2]["id"], "first"),
        (turns[3]["id"], None),
        (turns[5]["id"], "second"),
    ]


def test_v2_interleaved_conversations_keep_their_own_words(tmp_path: Path) -> None:
    """One service runs both, so one turn's text or ending must not reach the other's."""
    one, two = _turn("ses_one", "words of one"), _turn("ses_two", "words of two")
    mixed = [one[0], two[0], one[1], two[1], one[2], two[2]]

    delivered = _v2(tmp_path, mixed, ("ses_one", "ses_two"))

    finished = [r for r in delivered if r["hook_event_name"] == "session.execution.succeeded"]
    assert [(r["session_id"], r["detail"]) for r in finished] == [
        ("ses_one", "words of one"),
        ("ses_two", "words of two"),
    ]


def test_v2_a_turn_without_words_does_not_repeat_the_last_ones(tmp_path: Path) -> None:
    silent = [_wire("session.execution.started"), _wire("session.execution.succeeded")]

    delivered = _v2(tmp_path, [*_turn("ses_root", "old words"), *silent])

    assert [r.get("detail") for r in delivered] == [None, "old words", None, None]


def test_v2_spawns_nothing_for_a_conversation_that_is_not_managed(tmp_path: Path) -> None:
    asks = [_wire("permission.asked", "ses_owner", action="shell", resources=["private"])]

    assert _v2(tmp_path, [*_turn("ses_owner", "private"), *asks]) == []


#: Names the conversation, and would be believed at any smaller size.
_OVERSIZED = '{"sessions": [{"conversation_id": "ses_root"}]}' + " " * 300_000


@pytest.mark.parametrize(
    "roster", ["", "{", "[]", '{"sessions": 1}', '{"sessions": [null]}', _OVERSIZED]
)
def test_v2_sends_nothing_beside_a_roster_it_cannot_read(tmp_path: Path, roster: str) -> None:
    """The empty case is no roster at all: the service has not said whose events these are."""
    assert _v2(tmp_path, _turn("ses_root", "words"), roster=roster) == []


def test_v2_reads_the_roster_again_for_every_event(tmp_path: Path) -> None:
    """The service is long-lived, and sessions join and leave the roster while it runs."""
    joined = json.dumps({"sessions": [{"conversation_id": "ses_late"}]})
    events = [*_turn("ses_late", "before"), {"roster": joined}, *_turn("ses_late", "after")]

    delivered = _v2(tmp_path, events)

    assert [r.get("detail") for r in delivered] == [None, "after"]


def test_v2_finds_the_roster_beside_the_spool_its_command_writes_to(tmp_path: Path) -> None:
    """Without `--activity-dir` both use the service's own directory under the home."""
    assert len(_v2(tmp_path, _turn("ses_root", "words"), default_directory=True)) == 2


def test_v2_forgets_the_oldest_conversation_past_its_bound(tmp_path: Path) -> None:
    """A service runs for weeks. What it holds per conversation is bounded, not kept for good."""
    names = tuple(f"ses_{n}" for n in range(257))
    held = [_wire("session.text.ended", name, text=f"words {name}") for name in names]
    ends = [_wire("session.execution.succeeded", name) for name in (names[0], names[-1])]

    delivered = _v2(tmp_path, [*held, *ends], names)

    assert [r.get("detail") for r in delivered] == [None, "words ses_256"]


def test_v2_a_conversation_in_use_outlasts_the_idle_ones(tmp_path: Path) -> None:
    names = tuple(f"ses_{n}" for n in range(257))
    held = [_wire("session.text.ended", name, text=f"words {name}") for name in names]
    held.insert(256, _wire("session.text.ended", names[0], text="still here"))
    ends = [_wire("session.execution.succeeded", name) for name in names[:2]]

    delivered = _v2(tmp_path, [*held, *ends], names)

    assert [r.get("detail") for r in delivered] == ["still here", None]


def test_the_v1_handler_is_the_one_that_was_measured() -> None:
    """OpenCode 1 keeps its pane rule, so an edit meant for v2 must not reach this half."""
    source = plugin_source(["/bin/true"])
    start = source.index("// Sub-agent sessions, by id.")
    legacy = source[start : source.index("// The roster beside the spool", start)]

    assert hashlib.sha256(legacy.rstrip().encode()).hexdigest() == (
        "851ff6737a1075658273b6dfa67ec69aa951a666a0f1a015513ccb3c853b61d2"
    )
