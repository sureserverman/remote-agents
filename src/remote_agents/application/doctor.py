"""Technology-neutral health reporting for configured core dependencies."""

from collections import Counter
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import UTC
from typing import Literal

from remote_agents.application.health import health_report
from remote_agents.domain.conversations import ProfileResumeCapability
from remote_agents.domain.profiles import ProfileCompatibility
from remote_agents.domain.remote_control import HostConnection, HostRemoteControlStatus
from remote_agents.ports.hook_review import HookState
from remote_agents.ports.screen_check import ScreenCheckOutcome, ScreenCheckRecord
from remote_agents.ports.service_supervisor import LivenessMeaning, SupervisorKind

#: Whose label decides whether a pane can start a sandbox, in the order the fixes must run:
#: a confined service re-confines every server it starts, and a confined server every daemon.
SandboxHolder = Literal["service", "tmux_server", "agent_daemon"]


@dataclass(frozen=True, slots=True)
class SandboxReading:
    """One process's AppArmor label. `fix` is the provider's own wording, for a daemon only."""

    holder: SandboxHolder
    label: str
    fix: str | None = None


_REMOTE_CONTROL_WORDS = {
    HostConnection.CONNECTED: "on",
    HostConnection.DISABLED: "off",
    HostConnection.CONNECTING: "connecting",
    HostConnection.DAEMON_ABSENT: "no daemon is running",
    HostConnection.ERRORED: "on, but the link is broken",
}


def remote_control_line(status: HostRemoteControlStatus | None) -> str:
    """How one agent's Remote Control for this computer stands, None when the read failed. The
    computer's name is left out: a report is pasted into issues."""
    word = "unknown" if status is None else _REMOTE_CONTROL_WORDS.get(status.connection, "unknown")
    return word if status is None or not status.reason else f"{word} ({status.reason})"


TYPED_AGAIN = "typed into its pane again: the version that runs no longer takes them another way"
"""Of an agent whose messages had a way of their own (`ports.message_route`) that has gone."""


_HEARD = {
    True: "heard from its daemon, beside its hooks and its pane's title",
    False: "by its hooks and its pane's title: no daemon that runs tells of them",
}
"""How the end of a turn and a question reach the owner, for an agent that declares a
`thread_watch`."""


def hooks_line(provider: str, state: HookState, *, review: str | None, waiting: int | None) -> str:
    """One agent's hooks in a sentence that ends with what the reader can do.

    `provider` is the name the installer takes. `review` is the question the agent asks its owner
    before it runs a new hook, None for an agent that asks none, and `waiting` how many wait for
    its answer now, None when that could not be read.
    """
    run = f"run remote-agents install-agent-hooks --provider {provider}"
    if state is HookState.EDITED:
        entry = f"take the agent-event entry out of the {provider} settings"
        return f"{state.value} ({entry}, then {run})"
    if state is not HookState.INSTALLED:
        return f"{state.value} ({run})"
    if review is None or waiting == 0:
        return state.value
    if waiting is None:
        return f"{state.value} (whether any wait for your review could not be read)"
    hooks = "1 new or changed hook" if waiting == 1 else f"{waiting} new or changed hooks"
    return (
        f"{state.value}, waiting for you: {hooks}, from any source, will not run until you trust "
        f'them (open a {provider} session and answer "{review}")'
    )


def telemetry_line(port: int | None, *, held: int | None, taken: bool) -> str:
    """Whether the service hears what its sessions export: `port` is the one that is set, `held`
    the one the service listens on now, and `taken` says that something else answers on `port`."""
    if held is not None:
        listens = f"on: the service listens on 127.0.0.1:{held}"
        if held == port:
            return listens
        return (
            f"{listens} until it restarts, and then {'nowhere' if port is None else f'on {port}'}"
        )
    if port is None:
        return "off: [telemetry] port is not set"
    if taken:
        return (
            f"off: another program holds port {port}, so sessions launch without the export"
            " (set another [telemetry] port, then restart the service)"
        )
    return f"off: port {port} is set, and the service does not listen on it"


def doctor(
    *,
    database_ready: bool,
    registered_projects: int,
    catalogue_projects: int,
    registry_error: str | None,
    fake_terminal: bool,
) -> dict[str, object]:
    """Return structured status from adapter observations without starting a runtime."""
    registry_ready = registry_error is None
    return {
        "healthy": database_ready and registry_ready and fake_terminal,
        "database": {"ready": database_ready},
        "projects": {
            "registered": registered_projects,
            "catalogue": catalogue_projects,
            "registry_ready": registry_ready,
            "degraded_reason": registry_error,
        },
        "terminal": {"fake_ready": fake_terminal},
    }


def credential_file_report(
    *, readable: bool, names_resolved: bool, reason: str | None
) -> dict[str, object]:
    """Render what the in-process parser made of the credential file, and nothing it contains.

    Arrives as plain data for the same reason `config_drift` does: DEC-015 confines this layer
    to `application`, `domain` and `ports`, so the parser -- which lives beside the composition
    root -- is not importable here.

    The report is deliberately three booleans and a code. Retiring `EnvironmentFile=` hands
    this file from systemd's parser to ours, and the two disagree about quoting, `;` comments,
    lines without `=`, backslash escapes and line continuations. An operator needs to know
    *that* the file no longer resolves, which is actionable; they do not need the diagnostic to
    read their bot token back to them, which is the one thing this must never do.
    """
    report: dict[str, object] = {"readable": readable, "names_resolved": names_resolved}
    if reason is not None:
        report["reason"] = reason
    return report


def profile_doctor(
    profiles: tuple[ProfileCompatibility, ...],
    resume_capabilities: tuple[ProfileResumeCapability, ...] = (),
) -> dict[str, object]:
    """Render independent non-secret profile probe evidence for operator diagnostics."""
    capability_by_profile = {
        capability.profile_id: capability for capability in resume_capabilities
    }
    return {
        "profiles": [
            {
                "id": str(profile.profile_id),
                "available": profile.available,
                "version": profile.version,
                "status": profile.status,
                "reason": profile.reason,
                "resume": _resume_status(capability_by_profile.get(profile.profile_id)),
            }
            for profile in profiles
        ]
    }


def _resume_status(capability: ProfileResumeCapability | None) -> dict[str, object]:
    if capability is None:
        return {
            "catalogue_available": False,
            "selected_resume_available": False,
            "reason": "capability_unqualified",
        }
    return {
        "catalogue_available": capability.catalogue_available,
        "selected_resume_available": capability.selected_resume_available,
        "reason": capability.reason,
    }


def _missing_agents(
    profiles: tuple[ProfileCompatibility, ...],
    agents_in_use: Mapping[str, tuple[str, ...]],
    service_lacks: Collection[str] | None,
) -> dict[str, str]:
    """Each agent that is in use and cannot be started, with what uses it (BL-204).

    The service starts them, so what it lacks decides. None is "not known": then what this shell
    finds does. Cron and a plain ssh command have a shorter PATH than the service."""
    missing: dict[str, str] = {}
    for profile in profiles:
        name = str(profile.profile_id)
        uses = agents_in_use.get(name)
        found = profile.available if service_lacks is None else name not in service_lacks
        if not uses or found:
            continue
        where = " by the service, only from this shell" if profile.available else ""
        missing[name] = f"cannot be found{where}, and is in use: {', '.join(uses)}"
    return missing


def production_doctor(
    *,
    core_ready: bool,
    database_ready: bool,
    tmux_ready: bool,
    telegram_ready: bool,
    service_ready: bool,
    profiles: tuple[ProfileCompatibility, ...],
    registered_projects: int,
    catalogue_projects: int,
    config_drift: dict[str, object] | None = None,
    tmux_console_ready: bool | None = None,
    credential_file: dict[str, object] | None = None,
    platform: dict[str, object] | None = None,
    supervisor_kind: SupervisorKind | None = None,
    liveness_meaning: LivenessMeaning | None = None,
    release: dict[str, object] | None = None,
    claude_limits: str | None = None,
    limit_accounts: Mapping[str, str] | None = None,
    schedule_zone: str | None = None,
    ui_store_ready: bool | None = None,
    console_marks: tuple[tuple[str, str, bool], ...] | None = None,
    worktrees: tuple[tuple[str, str, str], ...] | None = None,
    unbound_sessions: int | None = None,
    permission_failures: int | None = None,
    sandbox: tuple[SandboxReading, ...] | None = None,
    hooks: Mapping[str, str] | None = None,
    grok_hook: str | None = None,
    opencode_plugin: str | None = None,
    screen_checks: Mapping[str, str] | None = None,
    remote_control: Mapping[str, str] | None = None,
    typed_again: tuple[str, ...] = (),
    heard_from_daemon: Mapping[str, bool] | None = None,
    telemetry: str | None = None,
    agents_in_use: Mapping[str, tuple[str, ...]] | None = None,
    service_lacks: Collection[str] | None = None,
) -> dict[str, object]:
    """Render the installed service's non-secret dependency health report.

    `config_drift` arrives as plain data, already compared against the schema by the caller.
    The comparison cannot happen here: DEC-015 confines this layer to `application`, `domain`
    and `ports`, so `remote_agents.config` -- where the schema constants live -- is not
    importable, and `tests/architecture/check_imports.py` fails the build if it becomes so.

    It is carried as its own sub-dict, following the `projects` precedent below, rather than
    as a health reason. `health.py`'s `_safe_code` raises on anything outside `[a-z0-9_]+`, so
    the drifted key names could not travel through a reason code even though they are exactly
    what makes the report actionable: the runbook's fix for this incident is four lines of
    TOML, and naming the keys turns that into a copy-paste.
    """
    # **`any`, not `all`, and the reason code says which question this answers (BL-001).**
    #
    # It was `all`, so a host missing any one of the five curated agent CLIs was reported
    # unhealthy -- while `application/dependencies.REQUIRED_DEPENDENCIES` deliberately leaves
    # those CLIs out, on the stated grounds that "a host with only one of the five installed is a
    # working host". Two positions in one codebase, and they only collided once onboarding
    # adopted `healthy` as its exit status: a correct install on an ordinary machine reported
    # failure, and an unattended installer reading that status concluded it had failed.
    #
    # Owner's decision, 2026-08-25: an un-installed *optional* agent is not ill health. Having
    # nothing to launch at all still is -- that is an inability rather than a preference, and it
    # is the question this component now asks. Which agents are missing is not lost: it is what
    # `doctor --profiles` reports, per profile, which is where a reader can act on it.
    #
    # Narrowed by the owner on 2026-12-31 (BL-204): an agent that is missing *and in use* -- a
    # live session, a schedule, a rollover under way -- is ill health, and is named. In December
    # the service could not find OpenCode, its rollovers failed, and this read healthy.
    # `agents_in_use` is None where the store could not say, and `service_lacks` where the
    # service's PATH is not known.
    any_agent = any(profile.available for profile in profiles)
    missing = _missing_agents(profiles, agents_in_use or {}, service_lacks)
    components = {
        "core": (core_ready, "registry_unavailable"),
        "store": (database_ready, "database_unavailable"),
        "tmux": (tmux_ready, "tmux_unavailable"),
        "telegram": (telegram_ready, "credentials_unavailable"),
        "service": (service_ready, "service_inactive"),
        "profiles": (
            any_agent and not missing,
            "agent_in_use_missing" if any_agent else "no_profile_available",
        ),
    }
    # The surface store (`ui.sqlite3`) holds the bot's callback tokens and standing messages. A
    # missing or unreadable one used to leave this report healthy while the bot's buttons could
    # not be read (BL-092). `None` is a caller that does not know, and adds no component.
    if ui_store_ready is not None:
        components["ui_store"] = (ui_store_ready, "ui_store_unavailable")
    report = health_report(components)
    if missing:
        report["missing_agents"] = missing
    report["projects"] = {
        "registered": registered_projects,
        "catalogue": catalogue_projects,
    }
    # Reported beside `projects` and outside `components`, which is what keeps it out of the
    # `healthy` verdict. Being a release behind is not ill health -- DEC-002 settled that for the
    # agent CLIs' versions and the same answer holds for this tool's own. It is here so that
    # falling behind is something an operator *passively* learns from the command they already
    # run, rather than discovering by accident weeks later, which is how this host came to be
    # running three versions behind its own checkout.
    #
    # Arrives as plain data for the reason `config_drift` does: finding out what the newest tag
    # is means a network call, and ARCH-02 keeps this layer free of adapters. The caller gathers.
    if release is not None:
        report["release"] = release
    # Where the Claude figure on the limits pane comes from, in one sentence: whether this
    # project's status-line hop is wrapped into the owner's Claude settings. Reported beside
    # `release` and outside `components`, for DEC-056's reason applied to a hop rather than
    # an agent CLI: a host that never installed it has a pane reading "no reading yet" for
    # Claude, which is worth naming here and not worth failing a healthy deploy over.
    # Arrives as a sentence the root composed, because the settings file is an adapter's to
    # read (DEC-015) and the wording is the plan's.
    if claude_limits is not None:
        report["claude_limits"] = claude_limits
    # Which source each declared limits switch names, under its config key, in a sentence
    # that carries the setting's cost: a reading that calls out says what it reads and where
    # it calls, so the trust-boundary decision the owner made is legible from the report that
    # shows it. Never aggregated, for the reason the line above is not. Keyed by the
    # vertical's spec, so a new switch costs no edit here (BL-164).
    for key, line in (limit_accounts or {}).items():
        report[key] = line
    # Each agent's Remote Control for this whole computer. Never aggregated: off is a choice.
    if remote_control is not None:
        report["remote_control"] = dict(remote_control)
    # The agents whose own way in for a message has gone. Never a verdict: messages still arrive.
    if typed_again:
        report["messages"] = dict.fromkeys(typed_again, TYPED_AGAIN)
    # Never a verdict either: what the daemon does not tell, the hooks and the title do.
    if heard_from_daemon:
        report["turns_and_waits"] = {key: _HEARD[on] for key, on in heard_from_daemon.items()}
    # Nor this one: without the export a session's page says what it said before.
    if telemetry is not None:
        report["telemetry"] = telemetry
    # The zone a schedule's wall-clock time is read in, or the UTC fallback named as one.
    # Reported, never aggregated: a host with no readable zone still fires, an hour or so off.
    if schedule_zone is not None:
        report["schedule_zone"] = schedule_zone
    # Reported, deliberately not aggregated: nothing live depends on the console until the
    # console-surface plan's Stage 3 composes it, so an incapable tmux is worth naming to
    # the operator and not worth failing an otherwise healthy deploy over. The stage that
    # makes the console load-bearing is the one entitled to move this into `components`.
    if tmux_console_ready is not None:
        report["console"] = {"panes_splittable": tmux_console_ready}
    # Each slot-marked pane as (session, slot, held by a session of ours), read off the
    # production server by the composition root (DEC-015). Reported, never aggregated, for the
    # paragraph above's reason (BL-043). A renamed `ra-console` makes the F-keys, F2 and prefix
    # `h` go inert, and the next entry builds a second console whose marks then exist twice.
    if console_marks is not None:
        console = report.setdefault("console", {})
        assert isinstance(console, dict)
        console["unexpected_sessions"] = sorted(
            {session for session, _slot, ours in console_marks if not ours}
        )
        slots = Counter(slot for _session, slot, _ours in console_marks)
        console["duplicate_slots"] = sorted(slot for slot, count in slots.items() if count > 1)
    if config_drift is not None:
        report["config"] = config_drift
        # A config the code cannot load is not a healthy deploy, whatever else is answering.
        # Every other component here can be green while the service crash-loops on startup --
        # which is precisely what happened, three restarts running, and why reporting the
        # drift without letting it move `healthy` would leave the report agreeing with the
        # failure it just diagnosed.
        if not config_drift.get("readable", True):
            report["healthy"] = False
    if credential_file is not None:
        report["credential_file"] = credential_file
        # Same reasoning as an unreadable config: every other component can be green while the
        # service cannot authenticate. Once `EnvironmentFile=` is retired this parser is the
        # only reader, so a file it cannot resolve is a service that will not start -- and a
        # report that stayed green would agree with the failure it just diagnosed.
        if not credential_file.get("names_resolved", True):
            report["healthy"] = False
    if platform is not None:
        # Reported, never aggregated -- DEC-002's rule about versions, applied to the host.
        # An installed thing's identity is diagnostic; it is not a component that can be
        # unwell, and a `components` entry keyed on the platform would make a correctly
        # installed Mac report itself broken for being a Mac. That matters more than it did
        # before DEC-058, which made an unattended `onboard` take its exit status from a
        # health report: a platform able to move `healthy` would be a platform able to fail
        # the install on the supported OS this exists to support.
        #
        # Arrives as plain data for the reason `config_drift` and `credential_file` do. DEC-015
        # confines this layer to `application`, `domain` and `ports`, and reading the host is
        # the composition root's job -- the same root that already decides, once, which
        # supervisor owns the host. Two readings of the platform in two layers is how they
        # drift apart.
        report["platform"] = platform
    if supervisor_kind is not None:
        # Which supervisor answered, not a component of its own -- the `service` component
        # already carries whether it is up. Named because a false negative is otherwise
        # unreadable: "service_inactive" produced by probing for the Linux service manager on
        # a Mac, where it is not installed, says nothing about the service and everything
        # about the probe.
        #
        # `SupervisorKind` is a ports value, which this layer may hold; the platform *verbs*
        # stay in the adapters where DEC-001 puts them. This comment names neither tool on
        # purpose -- the gate check for this layer's platform-agnosticism greps the tool names
        # as a proxy, and prose that trips it would make the guard unpassable while the
        # property it guards still held. Twice in this plan a check has had to be rewritten
        # for exactly that; wording around it is cheaper than loosening the guard.
        report["service_supervisor"] = supervisor_kind.value
    if liveness_meaning is not None:
        # What a green `service` component actually establishes. Both supervisors currently
        # answer "running", but that is a fact about the adapters rather than a guarantee of
        # the port -- a supervisor able to confirm only registration would report so here, and
        # the operator would see the difference instead of reading "healthy" for a service that
        # had exited. Reported rather than assumed, which is the whole point of the field.
        # Named `..._meaning`, not `service_liveness`. The value is what a GREEN check would
        # establish, not what the service is doing -- so on an unhealthy host the old key
        # rendered `'service': {'status': 'degraded', 'reason': 'service_inactive'}` beside
        # `'service_liveness': 'running'`, in one undelimited dict, and read as the opposite of
        # the truth. A close-out evaluator hit it on the exact recovery path `install.sh` sends
        # a failed operator down. The field is right; only its name was doing the damage.
        report["service_liveness_meaning"] = liveness_meaning.value
    if unbound_sessions is not None:
        # A count, and never a verdict: an unbound session works, and only its handoffs refuse.
        report["unbound_sessions"] = unbound_sessions
    if permission_failures is not None:
        # Running sessions whose apply failed and stands; one still waiting is not counted.
        # A count, and never a verdict: the session works, on its agent's own configuration,
        # and nothing automatic is typed into it until its preset is applied.
        report["permission_failures"] = permission_failures
    if hooks:
        # One sentence per agent that takes hooks (`hooks_line`). Never a verdict: a session
        # without them works, and only its activity goes unreported.
        report["hooks"] = dict(hooks)
    if grok_hook is not None:
        report["grok_hook"] = grok_hook
    if opencode_plugin is not None:
        # One sentence, already worded by the caller: whether the installed OpenCode plugin is
        # this build's. Never a verdict: a stale one still reports activity, and only a restart
        # skips its sessions as `no-conversation` (BL-134).
        report["opencode_plugin"] = opencode_plugin
    if sandbox:
        # Whether a pane can start an agent's sandbox (BL-147, DEC-140): one reading per
        # process that decides it -- the service, whose label the next tmux server inherits;
        # the tmux server, whose label every pane inherits; and any provider daemon that runs
        # the turns and outlives the server. Reported, never aggregated: a
        # pane without a sandbox still runs its agent, and Codex escalates each command
        # instead. Nothing readable -- no AppArmor, macOS -- omits the line.
        report["sandbox"] = _sandbox_line(sandbox)
    if worktrees is not None:
        # Every session worktree recorded and not removed, as `path · branch · reason kept`
        # (BL-116). Reported beside `console` and for its reason: a worktree kept because its
        # branch is unmerged or its tree holds work is the cleanup refusing to lose something,
        # which is the owner's to act on and no ill health. Arrives as plain rows, read by the
        # composition root (DEC-015). A folder git could not be asked about is its own row,
        # `git: ...`; None -- the store unreadable, or the listing past its bound -- omits it.
        report["worktrees"] = [" · ".join(row) for row in worktrees]
    if screen_checks is not None:
        # Whether remote-agents can read each installed agent's screens, as the service last
        # checked them (`application/screen_checks.py`). A report, never a verdict (DEC-002): an
        # agent that failed still launches, and only messages to it are refused.
        report["screen_checks"] = dict(screen_checks)
    report.update(profile_doctor(profiles))
    return report


def screen_check_lines(
    records: Mapping[str, ScreenCheckRecord],
    *,
    checkable: tuple[str, ...],
    unchecked: Mapping[str, str],
) -> dict[str, str]:
    """One line per agent: what its last screen check read, or why there is none.

    `checkable` names the agents that declare a check, `unchecked` the others with the reason.
    """
    lines: dict[str, str] = {}
    for profile in checkable:
        record = records.get(profile)
        if record is None:
            lines[profile] = "not checked yet"
            continue
        if record.outcome is ScreenCheckOutcome.PASS:
            verdict = "PASS"
        elif record.outcome is ScreenCheckOutcome.FAIL:
            verdict = f"FAIL at {record.step} ({record.reason})"
            if record.captures is not None:
                verdict += f"; screens in {record.captures}"
        else:
            verdict = f"not checked: {record.reason}"
        when = record.checked_at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")
        checked = (
            record.agent_version
            if record.agent_name is None
            else f"{record.agent_name} {record.agent_version}"
        )
        lines[profile] = (
            f"{checked}: {verdict} · checked {when} by remote-agents {record.remote_agents_version}"
        )
    for profile, reason in unchecked.items():
        lines[profile] = f"not checked: {reason}"
    return lines


_SANDBOX_FIXES: dict[str, tuple[str, str]] = {
    "service": (
        "service_cannot_sandbox",
        "re-run `remote-agents onboard --install-daemon` (the installed unit confines the service)",
    ),
    "tmux_server": ("panes_cannot_sandbox", "restart the dedicated tmux server"),
    "agent_daemon": ("agent_daemon_cannot_sandbox", "stop the agent's daemon"),
}


def _confines(label: str) -> bool:
    """Only an enforcing `unprivileged_userns` stops the namespace; complain mode allows it."""
    return label.startswith("unprivileged_userns") and label.endswith("(enforce)")


def _sandbox_line(readings: tuple[SandboxReading, ...]) -> dict[str, object]:
    """One line naming every confined process's fix, in order, and the first one's reason."""
    order = list(_SANDBOX_FIXES)
    confined = sorted(
        (reading for reading in readings if _confines(reading.label)),
        key=lambda reading: order.index(reading.holder),
    )
    if not confined:
        return {"line": "sandbox: ok", "reason": None}
    fixes: list[str] = []
    for reading in confined:
        fix = reading.fix or _SANDBOX_FIXES[reading.holder][1]
        if fix not in fixes:
            fixes.append(fix)
    return {
        "line": f"sandbox: panes cannot start a sandbox; {'; then '.join(fixes)}",
        "reason": _SANDBOX_FIXES[confined[0].holder][0],
    }
