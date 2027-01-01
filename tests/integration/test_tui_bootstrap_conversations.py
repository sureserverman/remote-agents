"""`local_context` composes the same conversation service the bot gets, with no secrets."""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest
from backends import backend_for

from remote_agents.adapters.tui.context import TuiContext
from remote_agents.application.backend import Backend
from remote_agents.application.conversations import ConversationService


def test_the_context_carries_a_conversation_service_field() -> None:
    """On the backend now, which is where the bot's has always come from too."""
    assert "conversations" in Backend.__dataclass_fields__


def test_conversations_is_optional_so_a_host_without_one_still_starts() -> None:
    field = Backend.__dataclass_fields__["conversations"]
    assert field.default is None


def test_local_context_composes_the_same_service_the_bot_composes() -> None:
    """Both compositions take their conversation service from the one backend.

    Parsed rather than counted, and that is the point of this version. This test has now
    broken twice without the invariant ever being false: first it pinned the literal
    `conversations=conversations`, which described how the two compositions happened to be
    written when each built its own service; then it pinned
    `conversations=backend.conversations` twice, which described the moment after
    `compose_backend` arrived and before the boundary took the whole backend as one
    argument. Each time the spelling moved and the fact did not, and each time a green
    stage gate went red for a wiring that was correct.

    The fact is narrower than any of those spellings: `ProfileConversationCatalogue` and
    `_conversation_service` are each constructed exactly once in this module, and that once
    is inside `compose_backend`. If that holds, no composition can be carrying a second
    conversation service, however the one it has reaches it (DEC-019 — claim only what you
    check).
    """
    package = Path("src/remote_agents/composition")
    trees = {
        path.stem: ast.parse(path.read_text(encoding="utf-8"))
        for path in sorted(package.glob("*.py"))
    }
    composer = next(
        node
        for node in trees["backend"].body
        if isinstance(node, ast.FunctionDef) and node.name == "compose_backend"
    )

    def calls(scope: ast.AST, callee: str) -> list[ast.Call]:
        return [
            node
            for node in ast.walk(scope)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == callee
        ]

    for callee in ("ProfileConversationCatalogue", "_conversation_service"):
        found = [call for tree in trees.values() for call in calls(tree, callee)]
        assert len(found) == 1, (
            f"{callee} is constructed {len(found)} times; the two surfaces must share one "
            "composition rather than each build their own"
        )

    # `ProfileConversationCatalogue` is built inside `_conversation_service`, so the single
    # count above is the whole of its claim. The service itself is the one that has to be
    # reached from the shared composer, which is what makes both surfaces' copy the same.
    assert len(calls(composer, "_conversation_service")) == 1, (
        "the conversation service is composed outside compose_backend, so a surface can "
        "hold one the other never sees"
    )

    # The other half, and it is not redundant. "Composed once" only means both surfaces
    # share it if both surfaces are actually *handed* it — the version of this test that
    # counted `conversations=backend.conversations` twice was checking exactly that, in a
    # spelling that broke when the boundary started taking the whole backend. Asserted here
    # as the fact rather than the spelling: each composition calls `compose_backend` once
    # and passes the result to its frontend.
    # `serve` composes in the engine and hands the backend to every channel builder through
    # `EngineParts`; the bot's builder composes none and hands what it was given to the bot.
    for module, name, frontend, composes in (
        ("service", "compose_service", "EngineParts", 1),
        ("telegram", "telegram_channel", "build_private_bot", 0),
        ("tui", "local_context", "TuiContext", 1),
    ):
        function = next(
            node
            for node in trees[module].body
            if isinstance(node, ast.FunctionDef) and node.name == name
        )
        assert len(calls(function, "compose_backend")) == composes, (
            f"{name} does not compose exactly {composes} backend(s)"
        )
        handed = [
            keyword
            for node in calls(function, frontend)
            for keyword in node.keywords
            if keyword.arg == "backend"
        ]
        assert len(handed) == 1, (
            f"{name} composes a backend but does not hand it to {frontend}, so its surface "
            "is driving something the other surface never sees"
        )


def test_local_context_needs_no_telegram_secrets() -> None:
    """The terminal is documented to run on a host with no Telegram credentials."""
    source = Path("src/remote_agents/composition/tui.py").read_text(encoding="utf-8")
    start = source.index("def local_context(")
    end = source.index("def _profile_factory(")
    body = source[start:end]
    for forbidden in ("TelegramSecrets", "owner_user_id", "owner_chat_id", "bot_token"):
        assert forbidden not in body, f"local_context must not require {forbidden}"


def test_local_context_signature_is_unchanged_for_callers() -> None:
    from remote_agents.bootstrap import local_context

    parameters = list(inspect.signature(local_context).parameters)
    assert parameters == ["config", "connection", "paths"]


@pytest.mark.parametrize("field_name", ["capture", "conversations"])
def test_the_context_was_widened_by_exactly_the_two_planned_fields(field_name: str) -> None:
    """The TUI-parity widening, now carried by the backend both surfaces receive."""
    assert field_name in Backend.__dataclass_fields__


def test_no_further_capability_leaked_into_the_context() -> None:
    """The sealed surface widens only deliberately; anything unlisted here is scope creep.

    Two sets now, because the fields split in two and collapsing them back into one would
    lose the distinction the split was for. The **backend** carries what both surfaces
    drive; the **context** carries what is this surface's alone. A capability arriving on
    the wrong side is exactly what this test is for: `attach_argv` on the backend would
    make the bot inherit a route DEC-039 says is not its, and `conversations` on the
    context would put the resume service back to being composed twice.

    Growing either set is a decision, and this is where it is made visible.
    """
    surface = {
        "backend",
        # Read straight off the backend now. It is still named here because the surface
        # declares its own field for it, not because it narrows it a second time -- that
        # second narrowing is what sub-plan 4 removed.
        "profiles",
        # DEC-039: deliberately not host-following, unlike the bot's.
        "attach_argv",
        # What each provider calls itself, for the limits rows (0.88.1): a fact, not a
        # capability. The root folds it from the descriptors, as it does for the bot.
        "names",
        # A parameter of `backend.capture`, not a capability of its own.
        "capture_redactions",
        # Added by the 2026-09-17 plan's Task 1.1 (BL-097), and listed here because this test
        # is where growing the set is supposed to be a decision. It is the one console field
        # that is **not a capability**: a plain fact, "this surface is a pane of the console",
        # rather than something the surface may do. `console_recovery` is the precedent for a
        # non-callable here, and the reason a fact is needed at all is that one console
        # decision is not a call the surface makes -- `RemoteAgentsTui.BINDINGS` is a class
        # attribute evaluated at import, so which entries the footer draws has to be settled
        # when the app is *constructed*, from something it was told.
        #
        # Deliberately not derived from `console_holds_slot is not None`, the nearest existing
        # probe: that field is `None` on a console pane for which tmux set no `$TMUX_PANE`, so
        # deriving hosting from it would tell a real console pane it is a bare terminal -- and
        # the entry it would then advertise is the one that closes the pane.
        "console_hosted",
        "console_present_overlay",
        "console_agent_focused",
        "console_pane_focused",
        "console_visible_selection",
        "console_prefix",
        "console_cycle_session",
        "console_focus_session",
        "console_displayed_session",
        "console_toggle_panes",
        "pane_idle",
        # The console capabilities (DEC-040), wired only under console hosting.
        "open_in_console",
        "console_sync",
        "console_flash",
        "console_recovery",
        # Settings opened in the projects pane from a right-hand pane (2026-10-01).
        "console_show_settings",
        # Added by this plan's Task 1.5, and listed here because that is what this test is for:
        # growing the set is a decision, not a diff nobody reads. Same family as
        # `console_show_settings` on the axes that matter -- console hosting's alone, absent in
        # a bare terminal, wired by the composition root rather than probed for (DEC-046).
        #
        # **Where it differs, and the difference is the reason it earns its own field rather
        # than riding on `console_hosted`.** Every other console capability rearranges the
        # console; this one ends it (DEC-096). And it is a *launch*: whatever is wired here
        # returns as soon as the detached closer is started, because the process that runs the
        # teardown must not be one of the panes the teardown removes. A surface holding
        # `composer.close` directly would be exactly that process.
        "console_close",
        # The console-wide selection: which session the sessions pane has highlighted, so that
        # the panes without a cursor can act on it. Two fields rather than one, and the split is
        # the decision this test exists to make visible — **publishing is the sessions pane's
        # alone and reading is every other position's**, so a pane holding only the reader
        # cannot become a second writer of a fact that must have exactly one. Same family as
        # `console_flash` otherwise: console hosting's alone, `None` in a bare terminal, wired
        # rather than probed for (DEC-046/DEC-061).
        #
        # These are the first console capabilities that carry a *session id*, and that is what
        # makes them worth arguing over rather than nodding through: the chord layer above them
        # ends sessions without confirmation (DEC-018), so what the surface is being handed is
        # the ability to act on a row it is not showing.
        "console_publish_selection",
        "console_read_selection",
        # Added by Stage 3's Task 3.1: the *read side's gate*, and the reason it is a third
        # field rather than folded into the reader above. `hosting_mode` classifies by tmux
        # socket name, so two processes that are not console panes are wired the reader -- a
        # plain `remote-agents tui` on the console's server, and the projects pane after a
        # DEC-040 exchange parks it in an agent's own window -- and both would otherwise answer
        # from the real console's selection. This asks, at press time, whether the pane this
        # process runs in is one of the console's own.
        #
        # Separate because it must be askable *before* the read: a process that is not one of
        # the console's panes makes no claim on the console's selection at all. A capability
        # rather than a pane id (DEC-046) -- the surface asks a question and never handles a
        # target. Given what the paragraph above says about these carrying a session id, this
        # is the field that decides who may be handed one.
        "console_holds_slot",
        # Added by the console facelift's sub-plan 2 (DEC-105): the function-key bar on the
        # console's tmux status line. Same family as `console_publish_selection` -- console
        # hosting's alone, `None` in a bare terminal, wired rather than probed for (DEC-046) --
        # and four fields rather than one handle for that field's reason: each has exactly one
        # kind of writer. The sessions pane alone publishes `selected` (inside its selection
        # lock), a commitment screen `typing`, the console's limits pane the Remote Control
        # words, and the app re-issues the bar on a theme switch. None of them carries a session
        # id; each writes a fact the bar draws, and each is cleared by whoever set it
        # (`tests/architecture/test_bar_options_are_cleared.py`).
        "console_status_bar",
        "console_publish_session_selected",
        "console_publish_typing",
        "console_publish_remote_control",
        # The console facelift's cell budget: resizes this process's own tmux pane (bound to
        # `$TMUX_PANE`) to the rows it draws. Only the limits pane asks, and only for itself.
        "console_fit_pane",
        # Added by Stage 5's Task 5.2, and listed here because that is what this test is for.
        # It is *not* the console family above: it is wired on every host, not only a hosted
        # one, and it is a **path** rather than a callable -- the declared writable boundary's
        # answer to where a surface preference lives (DEC-046 again: wired, never derived by
        # the adapter). What makes it this surface's alone rather than the backend's is that
        # the bot has one project order by decision (DEC-053) and so has nothing to remember;
        # putting it on the backend would offer the bot a preference it must not have.
        #
        # It is also the only optional field here whose absence is *routine* rather than
        # host-shaped: `adapters/tui/preferences.py` reads and writes totally, so a host that
        # wires no path forgets the choice between runs and behaves identically otherwise.
        "preferences_path",
        # Added 2026-10-07 (DEC-116): says when the file above moved, so a theme another surface
        # process stored is followed here. Not a capability the surface acts with -- a watcher
        # it listens to, composed per process beside the path and `None` in a test context.
        "preference_events",
    }
    shared = {
        # Thread-binding Task3.4: both surfaces share the persisted binding-give-up notice.
        "unbound_watch",
        # Codex permissions Task 2.4: both surfaces share the failed-apply notice.
        "permission_failures",
        # Sub-plan1 adds the shared launch permission Settings capability.
        "permission_presets",
        # Model and effort Settings: the declarations and stored defaults both surfaces draw.
        "model_defaults",
        # The read both surfaces draw their limits rows from, beside `limits` (DEC-200).
        "account_limits",
        # Each account's declared limits switch with its port (pluggable-frontends Sub-plan 2,
        # ARCH-10), replacing the three named switches. It is on the **backend** rather than
        # on the surface -- unlike `preferences_path` two paragraphs up -- because both
        # surfaces render a row per entry. Putting it on the context would have made the phone
        # unable to reach the settings it has most reason to want, since each decides whether
        # this service reads a credential and calls out.
        "limit_accounts",
        # Limit-lifecycle sub-plan 2 Task 3.2: the resume switch, drawn as a Settings row on
        # both surfaces for `limit_accounts`' reason.
        "resume_after_limit",
        # 2026-10-18: whether an early limits reset is told and for how long, a Settings row on
        # both surfaces for `resume_after_limit`'s reason -- it decides what this service does.
        "early_reset_notice",
        # Workflow-rollover sub-plan 2 Task 2.1: the auto-rollover switch, a Settings row on
        # both surfaces for `resume_after_limit`'s reason -- it decides what this service does.
        "auto_rollover",
        # Restart-resume sub-plan 1 Task 3.1: the restart-resume switch, a Settings row on both
        # surfaces for `auto_rollover`'s reason -- it decides what this service does.
        "resume_interrupted",
        # Scheduled sessions, 2026-10-02: both surfaces list and manage schedules through the
        # one book, so it is a backend capability rather than a surface's own.
        "schedules",
        # Workflow rollover, 2026-10-05: both surfaces show a session's rollover and lineage
        # and ask for or cancel one through the one book; acting on it is the service's alone.
        "rollovers",
        "sessions",
        "projects",
        "conversations",
        # A project's history leaves out what its open sessions hold (project-first 1.4).
        "conversation_of",
        "catalogue",
        "refresh_catalogue",
        "profiles",
        "capture",
        "activity_feed",
        # One session's context window and rate-limit windows, read from the provider's own
        # files. **Shared** rather than the surface's, and the test for which side a capability
        # belongs on is the one this docstring states: it is not this surface's alone. What it
        # reads is a fact about a *session* — the same fact whichever screen asks — so putting
        # it on the context would mean the bot either goes without it or composes a second
        # reader, which is the double-composition `conversations` is named above for having had.
        #
        # Only the bot renders it today. That is a presentation decision and not a composition
        # one, and the distinction is the point: `capture` sat here before both surfaces drew
        # on it too.
        "usage",
        # What one session's pane asks the owner now: both surfaces word its row by it.
        "waiting_reason",
        # Whether an agent's turns go unreported here (Pi, Stage 3): both surfaces' rows say so.
        "activity_unreported",
        # One session's git summary (BL-117), shared for `usage`'s reason: a fact about a
        # session, the same whichever surface asks, and both render it -- the bot as a detail
        # fact and a row mark, the terminal as a detail row and a row mark.
        "git_summary",
        # Whether one session's agent server is the shared service a paired phone reaches: a
        # fact about a session, drawn as a detail row on both surfaces.
        "shared_server",
        # Closes and reopens one session's stuck pane: an act on a session, offered as a row on
        # both surfaces, and never by a host whose agents keep no server.
        "pane_reconnect",
        # How a message reaches each agent: its own route or the paste, one chooser for all.
        "message_delivery",
        # The account-wide sibling of `usage`, and shared for the same reason with one
        # difference that is the whole point of it existing: it names no session. Both
        # providers that publish a rate-limit window publish it for the *plan*, so the fact is
        # the same fact whichever session — or no session — is open, which is exactly what
        # makes it the backend's rather than a surface's. Keeping it beside `usage` rather than
        # folding it into `usage` is deliberate: one takes a `SessionId` and one takes nothing,
        # and a capability reachable only by naming a session would keep alive the confusion
        # this stage exists to remove (a window rendered under a session reads as that
        # session's spend).
        #
        # Neither surface renders it yet; both will. Composition is settled here, presentation
        # follows — the same order `capture` and `usage` each arrived in.
        "limits",
        # The first capability whose subject is neither a session nor a project but the
        # *machine*: Codex's Remote Control is a property of the shared app-server daemon
        # this host runs, and more than one agent may declare one. It sits here for the
        # reason `limits` does -- the fact is the same fact whichever session is open, or
        # none -- and it reaches the surfaces from the provider registry, so a host whose
        # providers declare no host-level toggle carries an empty mapping, and both surfaces
        # draw no row (DEC-061/067).
        "host_remote_controls",
        # Its sibling, and the pair is worth reading together because the difference is easy to
        # miss: `host_remote_controls` asks a live daemon what is true *now*, while this reads an
        # intention out of a file that decides what happens *next* time. Both are about the
        # machine rather than a session, which is why both are here; neither can answer for the
        # other, which is why there are two. Unenrolling Codex's daemon says nothing about
        # whether the next `claude` pane comes up connected, and a surface that derived one row
        # from the other would state that falsehood.
        #
        # Shared rather than the local surface's own because both surfaces render it and both
        # write it -- the Settings screen exists on the phone and in the terminal, and the value
        # they write is a key in `claude`'s own settings file, which is a host fact and not a UI
        # preference (so not `adapters/tui/preferences.py`'s, which DEC-053 governs). Keyed by
        # the declaring provider since ARCH-10, which replaced Claude's named field.
        "remote_control_defaults",
        # The first capability that is a *source* rather than a use case: it answers no
        # question and carries no subject, it only says the session store moved. Shared for
        # the reason the ones above are — the fact is the same fact on whichever surface is
        # listening, and a second watcher would mean two `stat` pairs a second saying the
        # same thing at slightly different moments (DEC-046).
        #
        # Its absence is readable on purpose. A host that wires no watcher leaves both
        # surfaces on the intervals they already had, which is what makes subscribing an
        # improvement rather than a new way for a list to stop updating — and is why it is a
        # declared field rather than something an adapter discovers by `getattr`.
        "state_events",
        # The way out for what `usage`/`limits` hold open: Codex's account reader keeps one
        # `codex app-server` child from the first limits read (sub-plan 01, 2026-09-13). Shared
        # for the reason `host_remote_control` is -- the child is the process's, whichever
        # surface owns the process -- and a declared field rather than an `aclose` probed for
        # on the readers, so a host whose readers own nothing carries a `None` both surfaces
        # can see. Each surface calls it on its own way out; neither renders it.
        "close_usage_readers",
        # Drops each ended session's per-session usage record -- the Claude context figure the
        # status-line hop keeps (DEC-146). Called by the service after each reconciliation;
        # a declared field for `close_usage_readers`' reason, and no surface renders it.
        "forget_usage_records",
        # Each session's last finished-turn words, one store read per listing (BL-122); both
        # surfaces draw it as `agent said: ...`, and a host without it draws no such line.
        "last_words",
        # An agent's last answer, read at a press (DEC-234). The bot alone draws it: the console
        # has the pane beside its list.
        "last_answers",
        # The sessions whose turn is over while their own work still runs: both surfaces say it.
        "paused_turns",
        # What a session's agent is doing now: both surfaces' session pages say it.
        "current_work",
        # When a session's agent last said that it worked: both surfaces' session pages say it.
        "last_active",
        # `[rollover] mark_at`, as configured: both surfaces mark the same rows (BL-119).
        "mark_at",
        "max_label_length",
        # OpenCode's machine-wide pairing: a second host subject beside the toggle that refuses
        # two owners, and a declared field for the same reason (2026-12-13 parity plan).
        "host_pairing",
        # Why the project registry could not be read, if it could not: both surfaces say so on
        # their project lists rather than show an empty one (backlog-sweep, beb6a56e).
        "registry_error",
    }

    assert set(TuiContext.__dataclass_fields__) == surface
    assert set(Backend.__dataclass_fields__) == shared
    assert surface & shared == {"profiles"}, (
        "`profiles` is the one name on both, and deliberately -- but no longer because the "
        "two hold different types. They hold the same tuple: the surface's field is seeded "
        "from `Backend.profiles`, which is the whole of sub-plan 4's profile work. Any other "
        "overlap is a capability composed twice."
    )


def test_a_none_conversations_context_is_constructible() -> None:
    context = TuiContext(
        backend=backend_for(
            sessions=object(),  # type: ignore[arg-type]
            projects=object(),  # type: ignore[arg-type]
            refresh_catalogue=tuple,
        ),
        profiles=(),
        attach_argv=lambda session_id: ("tmux",),
    )
    assert context.backend.conversations is None
    assert context.backend.capture is None


def test_a_wired_conversations_context_holds_the_service() -> None:
    service = ConversationService(object())  # type: ignore[arg-type]
    context = TuiContext(
        backend=backend_for(
            sessions=object(),  # type: ignore[arg-type]
            projects=object(),  # type: ignore[arg-type]
            refresh_catalogue=tuple,
            conversations=service,
        ),
        profiles=(),
        attach_argv=lambda session_id: ("tmux",),
    )
    assert context.backend.conversations is service
