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
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from remote_agents.adapters.agents.current_steps import FileCurrentSteps
from remote_agents.adapters.agents.hook_identity import RosterEntry, roster_path, write_roster
from remote_agents.adapters.agents.opencode.plugin import PLUGIN_RELATIVE_PATH, plugin_source
from remote_agents.adapters.agents.turn_markers import FileConversationOwners
from remote_agents.ports.current_step import CurrentStep, StepKind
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
    harness: str = _V2_HARNESS,
) -> list[dict]:
    """What the v2 half hands its spool command for `events`, with nothing in its environment."""
    home = tmp_path / "home"
    activity = (
        ProductionPaths.for_home(home).activity_directory
        if default_directory
        else tmp_path / "spool"
    )
    path = roster_path(activity, "opencode")
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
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
    (tmp_path / "probe.mjs").write_text(harness, encoding="utf-8")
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


_JOBS_HARNESS = """
import fs, { lstatSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import { dirname, join } from "node:path";
// How often a step was put in its place, by all the copies together.
let puts = 0;
const rename = fs.renameSync;
fs.renameSync = (...paths) => { puts += 1; return rename(...paths); };
syncBuiltinESMExports();
const steps = JSON.parse(readFileSync("events.json", "utf8"));
const listening = new Set();
// Each copy hears the events published while it is subscribed, in its own queue.
const subscribe = async function* ({ types, signal }) {
  const queue = [];
  let wake = () => {};
  const hear = (event) => {
    if (event && types.includes(event.type)) queue.push(event);
    if (!hear.slow) wake();
  };
  signal.addEventListener("abort", () => wake());
  listening.add(hear);
  try {
    while (!signal.aborted) {
      while (queue.length) yield queue.shift();
      if (!signal.aborted) await new Promise((resolve) => { wake = resolve; });
    }
  } finally { listening.delete(hear); }
};
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
// What stands in the folder of the steps, once every copy has heard what was said.
const folder = join(dirname(dirname(process.argv[2])), "steps");
const looks = [];
const look = async () => {
  await pause(20);
  const found = {};
  try {
    for (const name of readdirSync(folder)) {
      const file = join(folder, name);
      found[name] = [lstatSync(file).mode & 0o777, readFileSync(file, "utf8")];
    }
  } catch (error) {}
  return found;
};
const copies = [];
const load = async () => {
  const plugin = (await import(`./index.mjs?copy=${copies.length}`)).default;
  copies.push(plugin.setup({ event: { subscribe } }));
  await pause(5);
};
await load();
for (const step of steps) {
  if (step.wait !== undefined) await pause(step.wait);
  else if (step.load) await load();
  else if (step.look) looks.push(await look());
  else if (step.slow !== undefined) [...listening][step.slow].slow = true;
  else if (step.catch_up !== undefined) {
    const hear = [...listening][step.catch_up];
    hear.slow = false;
    hear();
    await pause(5);
  } else if (step.unload !== undefined) await copies[step.unload]();
  else {
    // The newest copy hears it first, so what only an older one knows has to be shared.
    for (const hear of [...listening].reverse()) hear(step);
    await new Promise((resolve) => setImmediate(resolve));
  }
}
const plain = (key, value) =>
  value instanceof Map ? [...value] : value instanceof Set ? [...value] : value;
const held = Object.getOwnPropertySymbols(globalThis)
  .filter((symbol) => String(symbol.description).startsWith("remote-agents."))
  .map((symbol) => globalThis[symbol]);
writeFileSync("held.json", JSON.stringify(held, plain));
for (const cleanup of copies) await cleanup();
looks.push(await look());
writeFileSync("looks.json", JSON.stringify(looks));
writeFileSync("puts.json", JSON.stringify(puts));
"""

#: How long the plugin waits for a wake in these tests, and a wait that outlasts it.
_SETTLE_MS = 300
_OUTLAST = {"wait": 700}

_JOB = "experimental.job.updated"
_ENDED = "remote-agents.work.ended"

#: What a job says of itself in the agent's or the owner's words. None of it may be kept or sent.
_JOB_WORDS = ("secret-title", "secret-command", "secret-words", "secret-agent", "secret-output")


def _job(
    name: str,
    status: str = "running",
    *,
    session: str = "ses_root",
    child: str | None = None,
    kind: str | None = None,
) -> dict:
    """One job event in its measured shape: no `data.sessionID`, and the private fields filled."""
    info: dict[str, object] = {
        "kind": kind or ("shell" if child is None else "subagent"),
        "id": child or name,
        "sessionID": session,
        "status": status,
        "title": "secret-title",
        "output": "secret-output",
        "time": {"started": 1},
    }
    if child is None:
        info |= {"shellID": name, "command": "secret-command"}
    else:
        info |= {"childSessionID": child, "agent": "secret-agent", "description": "secret-words"}
    return {"id": f"evt_{next(_numbers):026d}", "created": 1, "type": _JOB, "data": {"info": info}}


def _helper(status: str = "running", *, session: str = "ses_root", child: str = "ses_help") -> dict:
    return _job(child, status, session=session, child=child)


def _start(session: str = "ses_root") -> dict:
    return _wire("session.execution.started", session)


def _end(session: str = "ses_root", how: str = "succeeded") -> dict:
    return _wire(f"session.execution.{how}", session)


def _with_jobs(
    tmp_path: Path, steps: list[dict], managed: tuple[str, ...] = ("ses_root",)
) -> list[dict]:
    """What the v2 half sends while `steps` happen in one server: events, waits, and copies of
    the plugin that load and unload."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            "remote_agents.adapters.agents.opencode.plugin._SETTLE_MILLISECONDS",
            _SETTLE_MS,
        )
        return _v2(tmp_path, steps, managed, harness=_JOBS_HARNESS)


def _told(delivered: list[dict]) -> list[object]:
    """What the owner's service hears of turn ends: the counts of a pause, or the finish."""
    said: list[object] = []
    for record in delivered:
        if record["hook_event_name"] == "session.execution.succeeded":
            work = record.get("background")
            said.append(
                "finished" if work is None else (work["shells"], work["helpers"], work["other"])
            )
        elif record["hook_event_name"] == _ENDED:
            said.append("work ended")
    return said


def test_v2_a_turn_that_leaves_a_shell_running_pauses_and_its_wake_finishes(tmp_path: Path) -> None:
    text = _wire("session.text.ended", text="It builds.")
    paused = _end()

    delivered = _with_jobs(
        tmp_path,
        [_start(), _job("sh_1"), text, paused, _job("sh_1", "completed"), {"wait": 20}]
        + [_start(), _end(), _OUTLAST],
    )

    assert _told(delivered) == [(1, 0, 0), "finished"]
    assert delivered[1] == {
        "hook_event_name": "session.execution.succeeded",
        "session_id": "ses_root",
        "event_id": paused["id"],
        "detail": "It builds.",
        "background": {"shells": 1, "helpers": 0, "other": 0},
    }


def test_the_recorded_payloads_have_the_fields_the_plugin_sends(tmp_path: Path) -> None:
    """`stop_background.json` and `stop_after_background.json` stand for the plugin elsewhere."""
    first, second = _event("stop_background"), _event("stop_after_background")
    session = first["session_id"]
    ends = [_end(session) | {"id": one["event_id"]} for one in (first, second)]

    delivered = _with_jobs(
        tmp_path,
        [
            _start(session),
            _job("sh_1", session=session),
            _helper(session=session),
            _wire("session.text.ended", session, text=first["detail"]),
            ends[0],
            _job("sh_1", "completed", session=session),
            _helper("completed", session=session),
            _start(session),
            _wire("session.text.ended", session, text=second["detail"]),
            ends[1],
        ],
        (session,),
    )

    assert [r for r in delivered if r["hook_event_name"] == first["hook_event_name"]] == [
        first,
        second,
    ]


def test_v2_two_shells_end_one_by_one_and_only_the_last_wake_finishes(tmp_path: Path) -> None:
    steps = [_start(), _job("sh_1"), _job("sh_2"), _end()]
    steps += [_job("sh_1", "completed"), _start(), _end()]
    steps += [_job("sh_2", "error"), _start(), _end(), _OUTLAST]

    assert _told(_with_jobs(tmp_path, steps)) == [(2, 0, 0), (1, 0, 0), "finished"]


def test_v2_a_helper_at_work_is_one_helper_and_its_report_finishes_once(tmp_path: Path) -> None:
    """The helper is on no roster, so nothing is sent for its own turn."""
    steps = [_start(), _helper(), _start("ses_help"), _end(), _OUTLAST]
    steps += [_end("ses_help"), _helper("completed"), {"wait": 20}, _start(), _end(), _OUTLAST]

    delivered = _with_jobs(tmp_path, steps)

    assert _told(delivered) == [(0, 1, 0), "finished"]
    assert {record["session_id"] for record in delivered} == {"ses_root"}


@pytest.mark.parametrize("how", ["failed", "interrupted"])
def test_v2_a_helper_whose_turn_did_not_succeed_is_no_longer_at_work(
    tmp_path: Path, how: str
) -> None:
    steps = [_start(), _helper(), _start("ses_help"), _end()]
    steps += [_end("ses_help", how), _helper("error"), _start(), _end(), _OUTLAST]

    assert _told(_with_jobs(tmp_path, steps)) == [(0, 1, 0), "finished"]


def test_v2_a_helpers_own_shell_holds_the_session_until_the_last_wake(tmp_path: Path) -> None:
    """The helper is reported done while its shell runs on. The shell wakes the helper, and the
    helper wakes the session with no job event of its own (measured, 5 of 5)."""
    steps = [_start(), _helper(), _start("ses_help"), _end()]
    steps += [_job("sh_1", session="ses_help"), _end("ses_help"), _helper("completed")]
    steps += [_start(), _end(), _OUTLAST]
    steps += [_job("sh_1", "completed", session="ses_help"), {"wait": 20}, _start("ses_help")]
    steps += [_OUTLAST, _end("ses_help"), {"wait": 20}, _start(), _end(), _OUTLAST]

    assert _told(_with_jobs(tmp_path, steps)) == [(0, 1, 0), (1, 0, 0), "finished"]


@pytest.mark.parametrize("woken", [False, True])
def test_v2_a_turn_that_ends_while_a_helper_is_woken_is_a_pause(
    tmp_path: Path, woken: bool
) -> None:
    """No job runs anywhere then: only the helper's own turn shows the work, or just before it
    the end of the job that wakes the helper."""
    steps = [_start(), _helper(), _start("ses_help"), _job("sh_1", session="ses_help")]
    steps += [_end("ses_help"), _helper("completed")]
    steps += [_job("sh_1", "completed", session="ses_help")]
    steps += [_start("ses_help"), _end()] if woken else [_end(), _start("ses_help")]
    steps += [_OUTLAST, _end("ses_help"), _start(), _end(), _OUTLAST]

    assert _told(_with_jobs(tmp_path, steps)) == [(0, 1, 0), "finished"]


def test_v2_a_command_that_ends_inside_a_helpers_turn_does_not_end_the_turn(tmp_path: Path) -> None:
    """The helper reads it there, however long it works on."""
    steps = [_start(), _helper(), _helper("completed"), _start("ses_help")]
    steps += [_job("sh_1", "completed", session="ses_help"), _OUTLAST, _end()]

    assert _told(_with_jobs(tmp_path, steps)) == [(0, 1, 0)]


def test_v2_a_helpers_helper_is_work_of_the_session_too(tmp_path: Path) -> None:
    steps = [_start(), _helper(), _start("ses_help")]
    steps += [_helper(session="ses_help", child="ses_deep"), _start("ses_deep")]
    steps += [_job("sh_1", session="ses_deep"), _end("ses_help"), _helper("completed"), _end()]

    assert _told(_with_jobs(tmp_path, steps)) == [(1, 1, 0)]


def test_v2_an_ended_id_that_returns_is_running_again(tmp_path: Path) -> None:
    """A helper used a second time has the same id."""
    steps = [_start(), _helper(), _end(), _helper("completed"), _start(), _helper(), _end()]
    steps += [_helper("completed"), _start(), _end(), _OUTLAST]

    assert _told(_with_jobs(tmp_path, steps)) == [(0, 1, 0), (0, 1, 0), "finished"]


def test_v2_an_end_nobody_saw_start_is_no_work(tmp_path: Path) -> None:
    """A foreground command sends its end alone."""
    steps = [_start(), _job("sh_1", "completed"), _end(), _OUTLAST]

    assert _told(_with_jobs(tmp_path, steps)) == ["finished"]


def test_v2_a_job_that_ends_inside_the_turn_leaves_an_ordinary_finish(tmp_path: Path) -> None:
    steps = [_start(), _job("sh_1"), _job("sh_1", "completed"), _end(), _OUTLAST]

    assert _told(_with_jobs(tmp_path, steps)) == ["finished"]


@pytest.mark.parametrize("kind", ["image", "video", "codemode", "constructor"])
def test_v2_a_kind_not_counted_by_name_is_other_work(tmp_path: Path, kind: str) -> None:
    steps = [_start(), _job("job_1", kind=kind), _end()]

    assert _told(_with_jobs(tmp_path, steps)) == [(0, 0, 1)]


def test_v2_a_quiet_cancel_finishes_the_pause_by_the_end_of_the_work(tmp_path: Path) -> None:
    """No turn follows it, so the cancel is the last word (measured)."""
    paused = _end()
    steps = [_start(), _job("sh_1"), paused, _OUTLAST, _job("sh_1", "cancelled")]
    steps += [_OUTLAST, _OUTLAST]

    delivered = _with_jobs(tmp_path, steps)

    assert _told(delivered) == [(1, 0, 0), "work ended"]
    assert delivered[-1] == {
        "hook_event_name": _ENDED,
        "session_id": "ses_root",
        "event_id": f"{paused['id']}-ended",
    }


def test_v2_a_quiet_cancel_of_a_helpers_shell_finishes_the_pause_too(tmp_path: Path) -> None:
    steps = [_start(), _helper(), _start("ses_help"), _job("sh_1", session="ses_help")]
    steps += [_end("ses_help"), _helper("completed"), _start(), _end()]
    steps += [_job("sh_1", "cancelled", session="ses_help"), _OUTLAST]

    assert _told(_with_jobs(tmp_path, steps)) == [(1, 0, 0), "work ended"]


def test_v2_one_of_two_jobs_cancelled_leaves_the_pause_standing(tmp_path: Path) -> None:
    steps = [_start(), _job("sh_1"), _job("sh_2"), _end(), _job("sh_1", "cancelled"), _OUTLAST]

    assert _told(_with_jobs(tmp_path, steps)) == [(2, 0, 0)]


@pytest.mark.parametrize("how", ["interrupted", "failed"])
def test_v2_a_turn_that_did_not_succeed_means_what_it_did_whatever_runs(
    tmp_path: Path, how: str
) -> None:
    steps = [_start(), _job("sh_1"), _end(how=how), _job("sh_1", "cancelled"), _OUTLAST]

    delivered = _with_jobs(tmp_path, steps)

    assert [sorted(record) for record in delivered] == [
        ["event_id", "hook_event_name", "session_id"]
    ] * 2
    assert delivered[1]["hook_event_name"] == f"session.execution.{how}"


def test_v2_a_copy_loaded_late_knows_the_job_that_already_ran(tmp_path: Path) -> None:
    """It hears the turn's end first here, and never heard the job start (measured, 3 of 3)."""
    steps = [_start(), _job("sh_1"), {"load": True}, _end()]
    steps += [_job("sh_1", "completed"), {"wait": 20}, _start(), _end(), _OUTLAST]

    assert _told(_with_jobs(tmp_path, steps)) == [(1, 0, 0), "finished"]


def test_v2_two_copies_tell_the_end_of_the_work_once(tmp_path: Path) -> None:
    steps = [{"load": True}, _start(), _job("sh_1"), _end(), _job("sh_1", "cancelled"), _OUTLAST]

    assert _told(_with_jobs(tmp_path, steps)) == [(1, 0, 0), "work ended"]


def test_v2_a_copy_that_falls_behind_counts_nothing_twice(tmp_path: Path) -> None:
    """Its old turn start must not take away the pause that the other copy told since."""
    steps = [{"load": True}, {"slow": 1}, _start(), _job("sh_1"), _end()]
    steps += [{"catch_up": 1}, _job("sh_1", "cancelled"), _OUTLAST]

    assert _told(_with_jobs(tmp_path, steps)) == [(1, 0, 0), "work ended"]


@pytest.mark.parametrize("gone", [0, 1])
def test_v2_a_copy_that_unloads_does_not_take_the_finish_with_it(tmp_path: Path, gone: int) -> None:
    steps = [{"load": True}, _start(), _job("sh_1"), _end(), _job("sh_1", "cancelled")]
    steps += [{"unload": gone}, _OUTLAST]

    assert _told(_with_jobs(tmp_path, steps)) == [(1, 0, 0), "work ended"]


def test_v2_jobs_nobody_was_there_to_follow_hold_no_later_turn(tmp_path: Path) -> None:
    """With no copy loaded a job's end is lost, and a job kept for good would never finish."""
    steps = [_start(), _job("sh_1"), _end(), {"unload": 0}, _job("sh_1", "completed")]
    steps += [{"load": True}, _start(), _end(), _OUTLAST]

    assert _told(_with_jobs(tmp_path, steps)) == [(1, 0, 0), "finished"]


def test_v2_another_sessions_jobs_are_not_this_ones(tmp_path: Path) -> None:
    steps = [_start(), _job("sh_1", session="ses_owner"), _end()]

    assert _told(_with_jobs(tmp_path, steps)) == ["finished"]


def test_v2_a_server_that_sends_no_job_events_tells_each_end_as_before(tmp_path: Path) -> None:
    delivered = _with_jobs(
        tmp_path, [*_turn("ses_root", "one"), _OUTLAST, *_turn("ses_root", "two")]
    )

    assert _told(delivered) == ["finished", "finished"]
    assert [record.get("detail") for record in delivered] == [None, "one", None, "two"]


@pytest.mark.parametrize(
    "info",
    [None, 7, {}, {"id": "sh_1"}, {"id": 7, "sessionID": "ses_root", "status": "running"}]
    + [{"id": "x" * 200, "sessionID": "ses_root", "status": "running"}]
    + [{"id": "sh_1", "sessionID": {}, "status": "running"}],
)
def test_v2_a_job_it_cannot_read_costs_no_finish(tmp_path: Path, info: object) -> None:
    odd = {"id": "evt_odd", "type": _JOB, "data": {"info": info}}
    steps = [_start(), odd, {"id": "evt_none", "type": _JOB}, _end()]

    assert _told(_with_jobs(tmp_path, steps)) == ["finished"]


def test_v2_no_words_of_a_job_are_sent_or_held(tmp_path: Path) -> None:
    steps = [_start(), _job("sh_1"), _helper(), _start("ses_help"), _end()]

    delivered = _with_jobs(tmp_path, steps)

    held = (tmp_path / "held.json").read_text(encoding="utf-8")
    assert _told(delivered) == [(1, 1, 0)]
    assert "sh_1" in held and "ses_help" in held
    for words in _JOB_WORDS:
        assert words not in held
        assert words not in json.dumps(delivered)


def test_v2_what_it_holds_of_jobs_is_bounded(tmp_path: Path) -> None:
    """A shared server runs for weeks. The oldest go first."""
    steps = [_helper(session=f"ses_p{n}", child=f"ses_c{n}") for n in range(1100)]

    _with_jobs(tmp_path, steps)

    held = (tmp_path / "held.json").read_text(encoding="utf-8")
    assert '"ses_c0"' not in held and '"ses_c1099"' in held


# --- what a session does now ------------------------------------------------------------------

_LOOK = {"look": True}
_CREATED = 1798718400250
#: What a call may hold beside its command or its path. None of it may be written, sent or held.
_CALL_WORDS = {"content": "secret-content", "oldString": "secret-string"}


def _patch(*files: str) -> str:
    """A patch in its measured shape. A line of the owner's file has a sign before it."""
    body = "\n".join(f"{each}\n@@\n-secret-old\n+*** Add File: secret-new" for each in files)
    return f"*** Begin Patch\n{body}\n*** End Patch"


def _call(
    name: str, call: str = "call_0", *, session: str = "ses_root", at: int = 0, **given: object
) -> list[dict]:
    """A call as it begins, in its measured shape: its name first, and then its input."""
    ids = {"id": call, "assistantMessageID": "msg_1"}
    return [
        _wire("session.tool.input.started", session, **ids, name=name),
        _wire("session.tool.called", session, **ids, input=_CALL_WORDS | given)
        | {"created": _CREATED + at},
    ]


def _over(call: str = "call_0", how: str = "success", *, session: str = "ses_root") -> dict:
    return _wire(f"session.tool.{how}", session, id=call, assistantMessageID="msg_1")


def _looks(tmp_path: Path, steps: list[dict], managed: tuple[str, ...] = ("ses_root",)) -> list:
    """What a page reads at each look, and once the server is gone: each session's step."""
    for old in ("events.json", "looks.json"):
        (tmp_path / old).unlink(missing_ok=True)
    delivered = _with_jobs(tmp_path, steps, managed)
    assert {record["hook_event_name"].split(".")[1] for record in delivered} <= {"execution"}
    assert "secret-" not in json.dumps(delivered)
    seen = []
    for number, found in enumerate(json.loads((tmp_path / "looks.json").read_text("utf-8"))):
        folder = tmp_path / f"look-{number}" / "steps"
        folder.mkdir(parents=True)
        shown: dict[str, CurrentStep | None] = {}
        for name, (mode, text) in found.items():
            assert mode == 0o600 and "secret-" not in text and len(text) < 1024
            (folder / name).write_text(text, encoding="utf-8")
            (folder / name).chmod(0o600)
            work = FileCurrentSteps(folder.parent).read(name)
            shown[name] = None if work is None else work.step
        seen.append(shown)
    return seen


def _step(kind: StepKind, text: str, call: str = "call_0", at: int = 0) -> CurrentStep:
    began = datetime.fromtimestamp(0, UTC) + timedelta(milliseconds=_CREATED + at)
    return CurrentStep(kind, text, began, call)


@pytest.mark.parametrize(
    ("name", "given", "kind", "text"),
    [
        ("shell", {"command": "make test"}, StepKind.COMMAND, "make test"),
        ("bash", {"command": "make test"}, StepKind.COMMAND, "make test"),
        ("shell", {"cmd": "make test"}, StepKind.COMMAND, ""),
        ("shell", {"command": ["make"]}, StepKind.COMMAND, ""),
        ("shell", {"command": "cat <<E\n\x1b[31mred\nE"}, StepKind.COMMAND, "cat <<E red E"),
        ("shell", {"command": "x" * 300_000}, StepKind.COMMAND, "x" * 159 + "…"),
        ("edit", {"path": "/work/src/service.py"}, StepKind.FILE, "service.py"),
        ("write", {"path": "notes.txt"}, StepKind.FILE, "notes.txt"),
        ("write", {"filePath": "notes.txt"}, StepKind.FILE, ""),
        ("patch", {}, StepKind.FILE, ""),
        ("patch", {"patchText": ["secret-list"]}, StepKind.FILE, ""),
        ("patch", {"patchText": _patch("*** Add File: src/new.py")}, StepKind.FILE, "new.py"),
        (
            "patch",
            {
                "patchText": _patch(
                    "*** Update File: /w/one.py",
                    "*** Move to: two.py",
                    "*** Add File: three.py",
                    "*** Delete File: four.py",
                )
            },
            StepKind.FILE,
            "one.py and 2 more",
        ),
        ("grep", {"pattern": "secret-pattern"}, StepKind.TOOL, "grep"),
    ],
)
def test_v2_a_call_is_the_sessions_step_until_it_ends(
    tmp_path: Path, name: str, given: dict, kind: StepKind, text: str
) -> None:
    steps = [_start(), *_call(name, **given), _LOOK, _over(), _LOOK, _end()]

    assert _looks(tmp_path, steps) == [{"managed-0": _step(kind, text)}, {}, {}]


def test_v2_an_end_takes_its_own_step_and_no_newer_one(tmp_path: Path) -> None:
    one, two = _call("shell", "a", command="one"), _call("shell", "b", at=5, command="two")
    steps = [_start(), *one, *two, _over("a"), _LOOK]
    steps += [*_call("shell", "c", at=9, command="three"), _over("c", "failed"), _LOOK]

    second = {"managed-0": _step(StepKind.COMMAND, "two", "b", 5)}
    assert _looks(tmp_path, steps) == [second, second, {}]


def test_v2_the_same_id_in_another_message_is_another_call(tmp_path: Path) -> None:
    again = _call("shell", command="two", at=5)
    late = _over()
    for event in again:
        event["data"]["assistantMessageID"] = "msg_2"

    steps = [_start(), *_call("shell", command="one"), *again, late, _LOOK]

    assert _looks(tmp_path, steps)[0] == {"managed-0": _step(StepKind.COMMAND, "two", at=5)}


@pytest.mark.parametrize("how", ["succeeded", "interrupted", "failed"])
def test_v2_a_turns_end_leaves_no_step(tmp_path: Path, how: str) -> None:
    steps = [_start(), *_call("shell", command="sleep 9"), _end(how=how), _LOOK, _start(), _LOOK]

    assert _looks(tmp_path, steps) == [{}, {}, {}]


def test_v2_a_turn_begins_without_what_a_stopped_server_left(tmp_path: Path) -> None:
    left = tmp_path / "spool" / "steps"
    left.mkdir(parents=True, mode=0o700)
    (left / "managed-0").write_text('{"step": 1}', encoding="utf-8")

    assert _looks(tmp_path, [_start(), _LOOK]) == [{}, {}]


def test_v2_a_helpers_call_is_a_step_of_the_session_that_owns_the_helper(tmp_path: Path) -> None:
    """The call that starts a helper is over at once, and is no step."""
    began = [_start(), *_call("subagent", "s", agent="secret-agent"), _LOOK, _helper(), _over("s")]
    works = [_LOOK, _start("ses_help"), *_call("shell", session="ses_help", command="ls"), _LOOK]
    nested = [_helper(session="ses_help", child="ses_deep"), _over(session="ses_help")]
    deep = [*_call("edit", session="ses_deep", at=7, path="/w/deep.py"), _LOOK]
    ends = [_end("ses_deep"), _helper("completed", session="ses_help", child="ses_deep")]
    ends += [_end("ses_help"), _helper("completed"), _LOOK]

    looks = _looks(tmp_path, [*began, *works, *nested, *deep, *ends])

    helper = CurrentStep(StepKind.HELPER, "", datetime.fromtimestamp(0.001, UTC), "ses_help")
    assert looks == [
        {},
        {"managed-0": helper},
        {"managed-0": _step(StepKind.COMMAND, "ls")},
        {"managed-0": _step(StepKind.FILE, "deep.py", at=7)},
        {},
        {},
    ]


def test_v2_a_helper_that_works_on_after_the_turn_writes_nothing(tmp_path: Path) -> None:
    steps = [_start(), _helper(), _end(), *_call("shell", session="ses_help", command="ls"), _LOOK]

    assert _looks(tmp_path, steps)[0] == {}


def test_v2_a_session_that_is_not_managed_has_no_step(tmp_path: Path) -> None:
    steps = [_start("ses_owner"), *_call("shell", session="ses_owner", command="ls"), _LOOK]

    assert _looks(tmp_path, steps) == [{}, {}]


@pytest.mark.parametrize(
    ("owner", "shown"), [("managed-1", "managed-1"), (None, None), ("managed-7", None)]
)
def test_v2_a_conversation_of_two_sessions_is_shown_by_its_owner(
    tmp_path: Path, owner: str | None, shown: str | None
) -> None:
    """A resume shares the conversation. Without an owner on the roster nobody is guessed."""
    if owner is not None:
        assert FileConversationOwners(tmp_path / "spool").record("ses_root", owner)
    steps = [_start(), *_call("shell", command="ls"), _LOOK, _over(), _LOOK]

    looks = _looks(tmp_path, steps, ("ses_root", "ses_root"))

    step = _step(StepKind.COMMAND, "ls")
    assert looks == [{} if shown is None else {shown: step}, {}, {}]


def test_v2_a_step_goes_from_every_session_of_its_conversation(tmp_path: Path) -> None:
    """The owner may change while a call runs, and the earlier one's page must not keep it."""
    left = tmp_path / "spool" / "steps"
    left.mkdir(parents=True, mode=0o700)
    for session in ("managed-0", "managed-1"):
        (left / session).write_text('{"step": 1}', encoding="utf-8")
    assert FileConversationOwners(tmp_path / "spool").record("ses_root", "managed-1")

    assert _looks(tmp_path, [_start(), _LOOK], ("ses_root", "ses_root")) == [{}, {}]


def test_v2_several_copies_write_one_step_and_a_slow_one_brings_none_back(tmp_path: Path) -> None:
    steps = [{"load": True}, {"load": True}, {"slow": 0}, _start()]
    steps += [*_call("shell", command="one"), _over(), _LOOK]
    steps += [*_call("shell", "b", command="two"), {"catch_up": 0}, _LOOK, {"unload": 1}, _LOOK]

    looks = _looks(tmp_path, steps)

    second = {"managed-0": _step(StepKind.COMMAND, "two", "b")}
    assert looks == [{}, second, second, {}]
    assert json.loads((tmp_path / "puts.json").read_text("utf-8")) == 2, "one for each call"


@pytest.mark.parametrize("stands", ["link", "file"])
def test_v2_a_folder_that_is_none_of_ours_costs_the_step_alone(tmp_path: Path, stands: str) -> None:
    (tmp_path / "spool").mkdir(mode=0o700)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "managed-0").write_text("the owner's", encoding="utf-8")
    folder = tmp_path / "spool" / "steps"
    if stands == "link":
        folder.symlink_to(elsewhere)
    else:
        folder.write_text("a file", encoding="utf-8")

    delivered = _with_jobs(tmp_path, [_start(), *_call("shell", command="ls"), _over(), _end()])

    assert _told(delivered) == ["finished"]
    assert [each.name for each in elsewhere.iterdir()] == ["managed-0"]
    assert (elsewhere / "managed-0").read_text(encoding="utf-8") == "the owner's"


@pytest.mark.parametrize(
    "data",
    [{}, {"id": 7}, {"id": "call_0", "input": None}, {"id": "call_0", "input": "secret-words"}],
)
def test_v2_a_call_it_cannot_read_costs_no_finish(tmp_path: Path, data: dict) -> None:
    odd = [_wire(f"session.tool.{kind}", **data) for kind in ("input.started", "called", "failed")]
    named = [_wire("session.tool.input.started", **(data | {"name": "shell"})), odd[1]]

    delivered = _with_jobs(tmp_path, [_start(), *odd, *named, _end()])

    assert _told(delivered) == ["finished"]


def test_the_v1_handler_is_the_one_that_was_measured() -> None:
    """OpenCode 1 keeps its pane rule, so an edit meant for v2 must not reach this half."""
    source = plugin_source(["/bin/true"])
    start = source.index("// Sub-agent sessions, by id.")
    legacy = source[start : source.index("// The roster beside the spool", start)]

    assert hashlib.sha256(legacy.rstrip().encode()).hexdigest() == (
        "851ff6737a1075658273b6dfa67ec69aa951a666a0f1a015513ccb3c853b61d2"
    )
