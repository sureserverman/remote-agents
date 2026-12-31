"""One contract per capability, written once, driven per registered provider (ARCH-07).

Contracts assert capability *behavior* — a factory that composes over any workspace
mapping, a reader that answers rather than raises, a hook name the install surface
resolves — never implementation addresses, so a provider may relocate internals freely.

Hermeticity, stated precisely: every path a contract *chooses* is a throwaway. The usage
read is driven against a tmp workspace whose escaped name can match nothing, so its answer
is deterministic; `limits()` is deliberately NOT driven here, because the registry's
production readers resolve their account files from host defaults and a contract exercising
them would read the developer's real usage — that depth belongs to the per-provider quirks
modules, which inject sandbox roots (the pattern `tests/unit/adapters/agents/test_usage.py`
already uses).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from kit import drive_or_skip

from remote_agents.domain.models import SessionId
from remote_agents.domain.remote_control import RemoteControlState
from remote_agents.ports.agent_usage import AgentUsage, UsageQuery
from remote_agents.ports.ask_answer import AskAnswerContext, AskUnreadable
from remote_agents.ports.provider_descriptor import TurnEdge
from remote_agents.ports.turn_interrupt import InterruptKey


def test_sessions_contract(descriptor, tmp_path: Path) -> None:
    """The session source composes over an arbitrary workspace mapping."""
    factory = drive_or_skip(descriptor, "sessions")
    catalogue = factory({})
    assert catalogue is not None
    for required in ("list_conversations", "resolve_conversation", "resume_capabilities"):
        assert callable(getattr(catalogue, required, None)), (
            f"{descriptor.profile_id}'s session source lacks {required}"
        )


def test_usage_contract(descriptor, tmp_path: Path) -> None:
    """The usage reader answers — a value or None — and never raises at a caller."""
    reader = drive_or_skip(descriptor, "usage")
    query = UsageQuery(descriptor.profile_id, tmp_path / "nowhere", datetime.now(UTC), None)
    answer = reader.read(query)
    assert answer is None or isinstance(answer, AgentUsage)
    assert descriptor.profile_id in reader.profiles
    assert callable(reader.limits)  # driven with sandbox roots by the quirks modules only


def test_limits_absence_is_named_whenever_there_are_no_windows(descriptor) -> None:
    """An empty limits answer must say *which* silence it is (DEC-061).

    `limits()` is deliberately not driven for its figures here -- the production readers
    resolve their account files from host defaults, and a contract that exercised them would
    read the developer's real usage, which is why the quirks modules own that depth. What is
    driven is the *shape* of the answer, which is host-independent: windows and an absence are
    exclusive, and a reader that returns neither has left a silence unnamed, which renders as
    a blank cell the owner cannot act on.

    This is the guard a fifth provider meets on the day its descriptor lands, without an edit
    here: the kit parametrizes off the live registry.
    """
    reader = drive_or_skip(descriptor, "usage")
    answer = reader.limits()
    if answer.windows:
        assert answer.absence is None, (
            f"{descriptor.profile_id} reports windows *and* an absence; the two are exclusive"
        )
    else:
        assert answer.absence is not None, (
            f"{descriptor.profile_id} reports no windows and does not say why. One of "
            "LimitsAbsence's three answers must be filed, or the grid shows a blank cell that "
            "conflates 'publishes nothing' with 'nothing read' with 'read failed' (DEC-061)."
        )


def test_hooks_contract(descriptor, tmp_path: Path) -> None:
    """The declared hook name resolves through the install surface, against a tmp home."""
    name = drive_or_skip(descriptor, "hooks")
    from remote_agents.adapters.agents.registry import agent_event_command, default_settings_path

    # `environment={}`, so this answers about `tmp_path` and not about the shell that ran
    # pytest. A round-2 verification pass measured the alternative: with `XDG_CONFIG_HOME` set --
    # which is exactly what this stage's own acceptance measurement does -- the opencode case
    # resolved outside `tmp_path` and the suite went red on a developer's machine and stayed
    # green on the gate's.
    settings = default_settings_path(tmp_path, provider=name, environment={})
    assert settings.is_relative_to(tmp_path)
    command = agent_event_command(Path("/usr/bin/python3"), provider=name)
    assert "-m remote_agents agent-event" in command


def test_activity_contract(descriptor) -> None:
    """The hook licence admits exactly the events the installer subscribes the hook to.

    The one installed event a licence does not list is the event that means its agent came up:
    the spool answers it with a mark and returns before reading a record (DEC-135). The
    turn-start event is listed, since its licence's `turn` is what starts the marker (BL-131).
    A licence listing an event
    nobody installs admits what never fires; one missing an installed event drops every record
    that event carries, silently, on both surfaces (BL-050).

    `in_standard_names` may give an installed event a name of this project's own, for the end of
    work that a paused turn left running (Antigravity's subagent).
    """
    licence = drive_or_skip(descriptor, "activity")
    from remote_agents.adapters.agents.registry import _provider
    from remote_agents.ports.provider_descriptor import HookLicence

    assert isinstance(licence, HookLicence)
    assert descriptor.hooks is not None, (
        f"{descriptor.profile_id} licenses a hook it never installs"
    )
    installed = set(_provider(descriptor.hooks).installed_events)
    marker = set() if licence.started_event is None else {licence.started_event}
    renamed = set(licence.events) - installed
    assert not renamed or licence.in_standard_names is not None
    assert all(licence.events[each].ends_pause for each in renamed), renamed
    assert set(licence.events) - renamed == installed - marker, (
        f"{descriptor.profile_id}'s licence admits {sorted(licence.events)} but its hook is "
        f"installed for {sorted(installed)}"
    )
    # The event that names the conversation is one the licence admits, so its record is
    # still written; a name it does not admit would mark from an event nobody delivers.
    assert set(licence.conversation_events) <= set(licence.events), (
        f"{descriptor.profile_id} names its conversation on {licence.conversation_events!r}, "
        "which its licence does not admit"
    )


def test_only_a_provider_that_names_its_events_is_counted_by_them(descriptor) -> None:
    """The spool refuses an event without the id its licence names, so a licence may name one
    only where the provider's payload says whose event it is."""
    licence = drive_or_skip(descriptor, "activity")
    from remote_agents.ports.provider_descriptor import HookIdentity

    if licence.once_per_event_field is None:
        return
    assert licence.identity is HookIdentity.PAYLOAD_CONVERSATION
    assert licence.identity_events, "no event would ever be counted"


def test_every_installed_event_declares_what_it_means(descriptor) -> None:
    """Each event a licence admits says what it means, so shared code never has to (BL-131).

    A kind, a table by reason, a turn edge, or the declared answer "nothing". An entry with none
    of these is a licence that forgot to say: the hook would write no record for it, silently.
    """
    licence = drive_or_skip(descriptor, "activity")
    for name, event in licence.events.items():
        assert (
            event.kind is not None
            or event.kinds_by_reason
            or event.turn is not None
            or event.means_nothing
            or event.notes_ask
        ), f"{descriptor.profile_id}'s {name!r} declares no meaning"
        assert not (event.kind is not None and event.kinds_by_reason), (
            f"{descriptor.profile_id}'s {name!r} declares a kind and a table by reason"
        )
        assert set(event.detail_lead_by_reason) <= set(event.kinds_by_reason), (
            f"{descriptor.profile_id}'s {name!r} leads a detail for a reason that means nothing"
        )
        assert not (event.means_nothing and (event.kind or event.kinds_by_reason or event.turn))
        assert not (event.notes_ask and (event.kind or event.kinds_by_reason or event.turn))
    # A turn that starts must be able to end, or the marker never clears (DEC-104).
    edges = {event.turn for event in licence.events.values()} - {None}
    assert edges in (set(), {TurnEdge.STARTS, TurnEdge.ENDS}), (
        f"{descriptor.profile_id} marks only {sorted(e.value for e in edges)} of a turn"
    )
    # A note is of use only to a watcher that can hold it against the agent's screen.
    notes = any(event.notes_ask for event in licence.events.values())
    assert notes == (licence.ask_card is not None)
    # Every kind it can write is one it says it reports.
    written = {event.kind for event in licence.events.values()}
    written |= {event.kind_when_paused for event in licence.events.values()}
    written -= {None}
    for event in licence.events.values():
        written |= set(event.kinds_by_reason.values())
    assert written <= licence.reports, (
        f"{descriptor.profile_id} writes {sorted(k.value for k in written - licence.reports)} "
        "without reporting it"
    )


def test_thread_permissions_contract(descriptor) -> None:
    """A provider declaring `thread_permissions` applies a preset to a thread, awaited.

    Behavior, not address. Driving `apply` for real would reach the host's own daemon, so the
    recorded drive lives in the vertical's unit tests, which inject a fake daemon.
    """
    import inspect

    permissions = drive_or_skip(descriptor, "thread_permissions")
    assert inspect.iscoroutinefunction(getattr(permissions, "apply", None)), (
        f"{descriptor.profile_id}'s thread permissions cannot be awaited for apply"
    )
    assert inspect.iscoroutinefunction(getattr(permissions, "server_identity", None)), (
        f"{descriptor.profile_id}'s thread permissions cannot say which server is running"
    )


def test_daemon_contract(descriptor) -> None:
    """A provider declaring `daemon` names its pid without raising and says how to replace it.

    Called for real: the reader only reads a pid file and `/proc`, and answers None when no
    daemon runs, so the host's own daemon is read and never touched.
    """
    daemon = drive_or_skip(descriptor, "daemon")
    pid = daemon.pid()
    assert pid is None or (isinstance(pid, int) and pid > 0)
    assert daemon.stop_hint.strip(), f"{descriptor.profile_id}'s daemon has no stop hint"


def test_a_title_watch_and_an_approval_title_come_together(descriptor) -> None:
    """A `HYBRID` provider's hooks miss some asks, which only its approval title shows; one that
    forgot the title would be watched for nothing and lose those asks in silence. And a title
    on a provider whose hooks see every ask would never be read (BL-131)."""
    from remote_agents.ports.agent_activity import ActivitySource

    hybrid = descriptor.activity is not None and descriptor.activity.source is ActivitySource.HYBRID
    assert hybrid == (descriptor.action_required_title is not None), (
        f"{descriptor.profile_id}: HYBRID={hybrid} but action_required_title is "
        f"{descriptor.action_required_title!r}"
    )


def test_action_required_title_contract(descriptor) -> None:
    """A provider declaring `action_required_title` gives an anchored pattern that matches no
    title an agent draws when nothing is asked: an empty one, or a bare project name."""
    import re

    pattern = drive_or_skip(descriptor, "action_required_title")
    assert isinstance(pattern, re.Pattern)
    assert pattern.pattern.startswith("^"), "a title that merely contains the marker must not ask"
    assert pattern.match("") is None
    assert pattern.match("remote-agents") is None


def test_remote_control_contract(descriptor) -> None:
    """The host-level toggle answers three verbs, and states every word both surfaces draw.

    Behavior, not address: the contract is that a provider declaring `remote_control` can be
    asked to read, to flip, and to mint a pairing code. Driving `status()` for real would
    reach the host's own daemon, so the recorded-fixture drive lives in the per-provider
    quirks module, which injects a client -- the same split `usage`'s `limits()` already has.
    """
    import inspect

    spec = drive_or_skip(descriptor, "remote_control")
    where = descriptor.profile_id
    assert spec.title.strip() and spec.summary.strip(), f"{where}'s switch has no words"
    assert set(spec.cautions) == set(RemoteControlState) - {RemoteControlState.UNKNOWN}, (
        f"{where} does not say what each direction does before the press"
    )
    assert all(caution.strip() for caution in spec.cautions.values())
    control = spec.control
    for verb in ("status", "set_state", "pair"):
        method = getattr(control, verb, None)
        assert inspect.iscoroutinefunction(method), (
            f"{descriptor.profile_id}'s remote control cannot be awaited for {verb}"
        )


def test_limits_source_contract(descriptor) -> None:
    """A provider declaring a limits switch gives a row both Settings screens can draw: a
    title, a label for every value its cycle walks and no other, a default and a config key,
    and either no confirmation at all or one whose value is in its cycle (ARCH-10)."""
    spec = drive_or_skip(descriptor, "limits_source")
    where = descriptor.profile_id
    assert spec.title.strip(), f"{where}'s limits switch has no title"
    assert spec.cycle, f"{where}'s limits switch has no values"
    assert len(set(spec.cycle)) == len(spec.cycle), f"{where}'s cycle repeats a value"
    assert set(spec.labels) == set(spec.cycle), f"{where}: labels and cycle disagree"
    assert all(label.strip() for label in spec.labels.values())
    assert spec.default in spec.cycle, f"{where}'s default is not a value it offers"
    assert spec.cycle[0] == spec.default, (
        f"{where}'s cycle does not start at its default, so a press from a value the file "
        "cannot name would land somewhere the read does not"
    )
    assert spec.config_key.strip(), f"{where}'s limits switch names no config key"
    # No switch asks first (DEC-169), so the value that reads an account and calls out --
    # `usage-api` in every `[limits]` closed set -- says both in its label, before the press.
    if "usage-api" in spec.cycle:
        label = spec.labels["usage-api"]
        assert "reads" in label and "calls" in label, (
            f"{where}'s usage-api label names no read or no call: {label!r}"
        )


async def test_remote_control_default_contract(descriptor, tmp_path: Path) -> None:
    """A provider declaring a stored Remote Control default gives its row a title and a port
    factory, or the key of `config.toml` that keeps it where the provider has no setting; the
    port built over a settings file that does not exist yet answers a state
    rather than raising (DEC-085). A throwaway path, so the host's own file is never read."""
    from remote_agents.domain.remote_control import RemoteControlDefault

    spec = drive_or_skip(descriptor, "remote_control_default")
    assert spec.title.strip(), f"{descriptor.profile_id}'s default has no title"
    if spec.port is None:
        # Kept in this project's own file: the key is one its schema writes and reads back.
        from remote_agents.composition.limits_source import ConfigRemoteControlDefault

        port = ConfigRemoteControlDefault(tmp_path / "absent" / "config.toml", spec.config_key)
        stored = tmp_path / "config.toml"
        stored.write_text("[limits]\n")
        for state in spec.states:
            await ConfigRemoteControlDefault(stored, spec.config_key).write(state)
            assert await ConfigRemoteControlDefault(stored, spec.config_key).read() is state
    else:
        port = spec.port(tmp_path / "absent" / "settings.json")
    assert isinstance(await port.read(), RemoteControlDefault)
    assert not (tmp_path / "absent").exists(), "a read created the settings file"


async def test_ask_answers_contract(descriptor, tmp_path) -> None:
    """One way to answer an ask per provider, and a session nothing is known of has no ask."""
    declared = drive_or_skip(descriptor, "ask_answers")
    assert descriptor.runtime is None or descriptor.runtime.control is None
    assert descriptor.activity is not None, "the owner is told of an ask by the agent's hook"

    class Pane:
        async def shows_dialog(self, _session_id) -> None:
            return None

        async def screen(self, _session_id) -> None:
            return None

        async def press_when(self, *_args) -> bool:
            raise AssertionError("reading an ask pressed a key")

        async def settle_turn(self, _session_id) -> None:
            return None

    async def nothing(_value) -> None:
        return None

    built = declared(AskAnswerContext(tmp_path, nothing, Pane(), nothing))
    session = SessionId.new()
    try:
        assert await built.pending_permission(session) is None
    except AskUnreadable:
        pass


def test_turn_interrupt_contract(descriptor, tmp_path) -> None:
    """One way to end a turn per provider: a key onto a screen it declares, or its own server."""
    declared = drive_or_skip(descriptor, "turn_interrupt")
    assert descriptor.runtime is None or descriptor.runtime.control is None
    if isinstance(declared, InterruptKey):
        assert descriptor.composer is not None, "a key is sent only onto a screen that is read"
        assert descriptor.activity is not None, "the turn is named by its hook's marker"
        return

    async def resumed_from(_session_id) -> None:
        return None

    built = declared(tmp_path, resumed_from)
    assert callable(built.running_turn) and callable(built.interrupt_turn)
