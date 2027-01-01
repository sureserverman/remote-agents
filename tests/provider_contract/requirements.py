"""Three-state capability requirements per provider: the kit's single source of skips.

The SQLAlchemy dialect-suite shape: a contract test never writes `if x is None: skip` at
the test site — it asks this table, and the table answers SUPPORTED (drive it),
UNSUPPORTED (a named skip, visible in `pytest -rs`, carrying the declaration that caused
it), or CONDITIONAL (drive it when the named precondition holds). Every declaration must
match the registry's None-ness exactly (DEC-061: absence is declared, never invented —
in both directions: declaring `unsupported` over a wired capability hides coverage, and
`supported` over a None invents it). `test_requirements_match_registry.py` enforces the
agreement; the architecture tree's vacuity guard enforces completeness.

**The table covers `capability_fields()` and nothing else.** `ProviderDescriptor.reserved_keys`
is deliberately absent from every row: it is not a capability but a declared set whose empty
value is an answer (a provider that binds no function key the console would take from it), so
there is no absence for a state to describe -- UNSUPPORTED would turn three measurements into
three skips, and SUPPORTED would make `frozenset()` a contradiction. Its contracts drive
unconditionally in `test_reserved_key_contracts.py`, which also asserts no row here grows one.
"""

from __future__ import annotations

from enum import Enum


class Requirement(Enum):
    SUPPORTED = "supported"
    UNSUPPORTED = "unsupported"
    CONDITIONAL = "conditional"


SUPPORTED = Requirement.SUPPORTED
UNSUPPORTED = Requirement.UNSUPPORTED
CONDITIONAL = Requirement.CONDITIONAL

#: The capabilities CONDITIONAL may legally describe — a closed, pinned set, because an
#: unrestricted CONDITIONAL is an escape hatch from the supported/unsupported agreement
#: (declare a wired capability conditional and it silently stops being driven-or-refused).
#: Growing this set is a reviewed act with a reason, exactly like growing an allowlist.
#:
#: Empty since BL-050: `activity` was its one member while the field was a placeholder, and
#: every vertical that takes hooks now declares its hook licence there, so the row is SUPPORTED
#: wherever `hooks` is.
CONDITIONAL_CAPABILITIES: frozenset[str] = frozenset()

#: profile id -> capability -> declared state, with the reason a skip will carry.
DECLARATIONS: dict[str, dict[str, tuple[Requirement, str]]] = {
    "claude": {
        "runtime": (UNSUPPORTED, "no server outside the pane; nothing to declare"),
        "permission_presets": (SUPPORTED, "four closed permission presets, said at launch"),
        "launch_permissions": (SUPPORTED, "`--permission-mode`, measured 2026-12-22"),
        "server_permissions": (UNSUPPORTED, "told by a launch argument"),
        "live_permissions": (
            SUPPORTED,
            "Ask and Approve for me changed by guarded Shift+Tab steps, measured 2026-12-28",
        ),
        "ask_answers": (SUPPORTED, "its own `PermissionRequest` hook waits, measured 2026-12-23"),
        "turn_interrupt": (SUPPORTED, "one `Esc`, measured 2026-12-22 on 2.1.356"),
        "sessions": (SUPPORTED, "transcript catalogue over the workspace mapping"),
        "usage": (SUPPORTED, "transcript accounting plus the status-line hop's recording"),
        "hooks": (SUPPORTED, "settings.json hook groups (claude, flagless)"),
        "remote_control": (
            UNSUPPORTED,
            "claude's toggle is a pane action, not a host one; the registry declares None",
        ),
        "activity": (SUPPORTED, "hook licence: any plain event, PermissionRequest nested"),
        "trust_dialog": (
            SUPPORTED,
            "asks about folder trust; strings carried from 2.1.263 (this host never asks)",
        ),
        "composer": (SUPPORTED, "idle/busy/dialog patterns measured on 2.1.280, 2026-09-23"),
        "limit_screen": (SUPPORTED, "limit sentence read from the 2.1.284 bundle, 2026-09-28"),
        "context_screen": (UNSUPPORTED, "its transcript and status line carry the figures"),
        "adopt_template": (SUPPORTED, "the `/` command of the planning plugin (staged-planning)"),
        "thread_permissions": (UNSUPPORTED, "takes its preset at launch; no server to ask"),
        "loaded_threads": (UNSUPPORTED, "its panes share no server of threads"),
        "daemon": (UNSUPPORTED, "turns run in the pane; the registry declares None"),
        "confirm_resume": (UNSUPPORTED, "resumes its catalogued id; the registry declares None"),
        "action_required_title": (UNSUPPORTED, "its hooks see every ask; draws no approval title"),
        "screen_check": (SUPPORTED, "dummy key approved, project trusted; 2.1.337, 2026-12-06"),
        "limits_source": (SUPPORTED, "status line or usage API, `limits.claude_limits_source`"),
        "key_store": (UNSUPPORTED, "keeps its own login and no provider's key"),
        "remote_control_default": (SUPPORTED, "remoteControlAtStartup in its settings.json"),
        "program": (UNSUPPORTED, "read by its id alone; the registry declares None"),
        "model_defaults": (
            SUPPORTED,
            "launch: --model and --effort, measured 2026-12-28",
        ),
        "message_route": (UNSUPPORTED, "its messages are typed into its pane"),
        "compact": (UNSUPPORTED, "only by its own `/compact`"),
        "last_answer": (UNSUPPORTED, "the bot shows its pane's screen"),
        "thread_watch": (UNSUPPORTED, "no server outside the pane; its hooks tell"),
        "standing_card": (UNSUPPORTED, "reports no other ask while one question waits"),
        "telemetry_launch": (SUPPORTED, "its own OTLP export, measured 2027-01-01"),
    },
    "codex": {
        "runtime": (UNSUPPORTED, "the daemon predates this declaration; its toggle stays its own"),
        "permission_presets": (SUPPORTED, "four closed permission presets, applied after launch"),
        "launch_permissions": (UNSUPPORTED, "a launch flag takes it off its daemon (DEC-139)"),
        "server_permissions": (UNSUPPORTED, "told on its daemon, after launch"),
        "live_permissions": (SUPPORTED, "three explicit choices changed on its running thread"),
        "ask_answers": (SUPPORTED, "on its daemon, by the request it sends again (0.180.0)"),
        "turn_interrupt": (SUPPORTED, "`turn/interrupt` by the turn's id, measured 2026-12-22"),
        "sessions": (SUPPORTED, "rollout catalogue via the app-server client"),
        "usage": (
            SUPPORTED,
            "rollout token_count per session; the app server for the account, rollout fallback",
        ),
        "hooks": (SUPPORTED, "hooks.json hook groups (codex, flagged)"),
        "remote_control": (SUPPORTED, "daemon-level toggle over the fixed argv table"),
        "activity": (SUPPORTED, "hook licence: Stop and PermissionRequest, reviewer-gated"),
        "trust_dialog": (SUPPORTED, "asks about folder trust, measured 2026-09-09 at +0.22s"),
        "composer": (SUPPORTED, "idle/busy/dialog patterns measured on 0.155.1, 2026-09-23"),
        "limit_screen": (SUPPORTED, "limit sentence read from the 0.158.0 binary, 2026-09-28"),
        "context_screen": (UNSUPPORTED, "its rollout file carries the figures"),
        "adopt_template": (
            SUPPORTED,
            "planning@engineering-skills 0.2.1's `$` skill mention (engineering-skills DEC-045)",
        ),
        "thread_permissions": (SUPPORTED, "thread/settings/update on the shared daemon"),
        "loaded_threads": (SUPPORTED, "thread/loaded/list and thread/read on the shared daemon"),
        "daemon": (SUPPORTED, "the shared app-server daemon, named by its pid file"),
        "confirm_resume": (UNSUPPORTED, "resumes its catalogued id; the registry declares None"),
        "action_required_title": (SUPPORTED, "the approval title its watcher infers asks from"),
        "screen_check": (SUPPORTED, "dummy auth.json, project trusted; 0.174.0, 2026-12-06"),
        "limits_source": (UNSUPPORTED, "no limits switch; the registry declares None"),
        "key_store": (UNSUPPORTED, "keeps its own login and no provider's key"),
        "remote_control_default": (UNSUPPORTED, "no stored default; the registry declares None"),
        "program": (UNSUPPORTED, "read by its id alone; the registry declares None"),
        "model_defaults": (
            SUPPORTED,
            "after launch: thread/settings/update, measured 2026-12-28",
        ),
        "message_route": (SUPPORTED, "a turn started on its daemon, measured 2026-12-30"),
        "compact": (SUPPORTED, "`thread/compact/start` on its daemon, measured 2026-12-30"),
        "last_answer": (SUPPORTED, "`thread/turns/list` on its daemon, measured 2027-01-01"),
        "thread_watch": (
            SUPPORTED,
            "a second client hears turns and requests, measured 2026-12-30",
        ),
        "standing_card": (UNSUPPORTED, "reports no other ask while one question waits"),
        "telemetry_launch": (UNSUPPORTED, "exports no events to this service"),
    },
    "opencode": {
        "runtime": (
            SUPPORTED,
            "the shared service or a private server, its asks, and host pairing on v2",
        ),
        "permission_presets": (SUPPORTED, "three presets; nothing reviews a request for the owner"),
        "launch_permissions": (UNSUPPORTED, "takes no permission mode as a launch argument"),
        "server_permissions": (SUPPORTED, "session rules, measured 2026-12-22 on 2.6.4"),
        "live_permissions": (
            SUPPORTED,
            "Ask and Full access changed on its running session rules, measured 2026-12-28",
        ),
        "ask_answers": (UNSUPPORTED, "its runtime control answers them"),
        "turn_interrupt": (UNSUPPORTED, "its runtime control interrupts (DEC-155)"),
        "sessions": (SUPPORTED, "opencode.db catalogue via the CLI runner"),
        "usage": (SUPPORTED, "opencode.db message-token accounting"),
        "hooks": (SUPPORTED, "opencode.json plugin entry plus a generated plugin (flagged)"),
        "remote_control": (
            UNSUPPORTED,
            "no relay toggle: v2 is reached by pairing this host, declared in `runtime`",
        ),
        "activity": (
            SUPPORTED,
            "hook licence: v1's two dotted events, v2's turn edges and form ask",
        ),
        "trust_dialog": (
            UNSUPPORTED,
            "opencode raises no folder-trust dialog at all; the registry declares None",
        ),
        "composer": (SUPPORTED, "idle/busy/dialog patterns measured on 1.18.30/32, 2026-09-23"),
        "limit_screen": (
            UNSUPPORTED,
            "no limit sentence measured for opencode; the registry declares None",
        ),
        "context_screen": (UNSUPPORTED, "its own database carries the figures"),
        "adopt_template": (
            SUPPORTED,
            "a plain-text request naming the executing-plans skill (staged-planning DEC-SP-039)",
        ),
        "thread_permissions": (UNSUPPORTED, "set on its server before the pane, not after launch"),
        "loaded_threads": (
            UNSUPPORTED,
            "its sessions are named by their conversation, not by a list",
        ),
        "daemon": (UNSUPPORTED, "v2's turns run on its server, declared in `runtime`"),
        "confirm_resume": (UNSUPPORTED, "resumes its catalogued id; the registry declares None"),
        "action_required_title": (UNSUPPORTED, "its hooks see every ask; draws no approval title"),
        "screen_check": (SUPPORTED, "reaches its composer with no login; 1.19.3, 2026-12-06"),
        "limits_source": (SUPPORTED, "off or usage API, `limits.opencode_limits_source`"),
        "key_store": (SUPPORTED, "auth.json, one key per provider; read for DEC-200"),
        "remote_control_default": (UNSUPPORTED, "no stored default; the registry declares None"),
        "program": (UNSUPPORTED, "read by its id alone; the registry declares None"),
        "model_defaults": (
            SUPPORTED,
            "after launch: session model route, measured 2026-12-28",
        ),
        "message_route": (SUPPORTED, "a prompt posted to its server, measured 2026-12-29"),
        "compact": (SUPPORTED, "`POST …/compact` on its server, measured 2026-12-30"),
        "last_answer": (SUPPORTED, "its server's messages, measured 2027-01-01"),
        "thread_watch": (UNSUPPORTED, "its plugin tells turns and asks as events"),
        "standing_card": (UNSUPPORTED, "reports no other ask while one question waits"),
        "telemetry_launch": (UNSUPPORTED, "exports no events to this service"),
    },
    "cursor-agent": {
        "runtime": (UNSUPPORTED, "no server outside the pane; nothing to declare"),
        "permission_presets": (SUPPORTED, "four closed permission presets, said at launch"),
        "launch_permissions": (SUPPORTED, "`--permission-mode`, measured 2026-12-22"),
        "server_permissions": (UNSUPPORTED, "told by a launch argument"),
        "live_permissions": (
            SUPPORTED,
            "Ask and Approve for me changed by guarded Shift+Tab steps, measured 2026-12-28",
        ),
        "ask_answers": (SUPPORTED, "one key on its own card, read back (2.0.25)"),
        "turn_interrupt": (SUPPORTED, "one `Ctrl+C`, measured 2026-12-22 on 2.0.25"),
        "sessions": (SUPPORTED, "Grok's own session records, `meta.json` only, 2.0.25, 2026-12-22"),
        "usage": (
            SUPPORTED,
            "no session figures on disk; the account behind its limits switch",
        ),
        "hooks": (
            SUPPORTED,
            "Grok Build's user-level hook files (grok), measured on 2.0.13, 2026-12-07",
        ),
        "remote_control": (
            SUPPORTED,
            "its own /remote panel, read on demand and switched by guarded keys; 2.0.25",
        ),
        "activity": (SUPPORTED, "Grok's hook licence: a parent turn that ended"),
        "trust_dialog": (SUPPORTED, "asks about folder trust, `y` or `n`, measured 2026-12-07"),
        "composer": (SUPPORTED, "idle/busy/dialog patterns measured on 2.0.13, 2026-12-07"),
        "limit_screen": (UNSUPPORTED, "Grok's exhaustion screen is unmeasured (BL-112)"),
        "context_screen": (SUPPORTED, "the header's `17k / 256k`, 2.0.13 and 2.0.25"),
        "adopt_template": (
            SUPPORTED,
            "Claude Code's command spelling, measured adopting on 2.0.25, 2026-12-18",
        ),
        "thread_permissions": (UNSUPPORTED, "takes its preset at launch; no server to ask"),
        "loaded_threads": (UNSUPPORTED, "its panes share no server of threads"),
        "daemon": (UNSUPPORTED, "turns run in the pane; the registry declares None"),
        "confirm_resume": (
            SUPPORTED,
            "Grok's own session record, measured on 2.0.13, 2026-12-08 (Task 4.2)",
        ),
        "action_required_title": (
            UNSUPPORTED,
            "no approval title measured; its hooks report a permission prompt",
        ),
        "screen_check": (
            SUPPORTED,
            "opens signed out in a throwaway home, measured on 2.0.15, 2026-12-20 (BL-155)",
        ),
        "limits_source": (SUPPORTED, "off or usage API, `limits.cursor_limits_source`"),
        "key_store": (UNSUPPORTED, "keeps its own login and no provider's key"),
        "remote_control_default": (UNSUPPORTED, "no stored default; the registry declares None"),
        "program": (SUPPORTED, "Grok Build, read off each pane's process (DEC-177)"),
        "model_defaults": (
            SUPPORTED,
            "launch: --model and --reasoning-effort, measured 2026-12-28",
        ),
        "message_route": (UNSUPPORTED, "its messages are typed into its pane"),
        "compact": (UNSUPPORTED, "only by its own `/compact`"),
        "last_answer": (UNSUPPORTED, "the bot shows its pane's screen"),
        "thread_watch": (UNSUPPORTED, "no server outside the pane; its hooks tell"),
        "standing_card": (SUPPORTED, "a helper's card, by its words, measured 2026-12-31"),
        "telemetry_launch": (UNSUPPORTED, "exports no events to this service"),
    },
    "pi": {
        "runtime": (UNSUPPORTED, "no server outside the pane; nothing to declare"),
        "permission_presets": (UNSUPPORTED, "Pi has no permission modes, DEC-193"),
        "launch_permissions": (UNSUPPORTED, "Pi has no permission modes"),
        "server_permissions": (UNSUPPORTED, "Pi has no permission modes"),
        "live_permissions": (UNSUPPORTED, "Pi has no permission modes"),
        "ask_answers": (UNSUPPORTED, "Pi asks for no permission"),
        "turn_interrupt": (SUPPORTED, "one `Escape`, measured 2026-12-23 on 0.85.1"),
        "sessions": (SUPPORTED, "Pi's own session files, 0.85.1, 2026-12-23"),
        "usage": (SUPPORTED, "the context its extension reports, 1.12.0; Pi publishes no limit"),
        "hooks": (SUPPORTED, "one generated extension; 0.85.1, 2026-12-23"),
        "remote_control": (UNSUPPORTED, "no remote control of its own; the registry declares None"),
        "activity": (SUPPORTED, "its own turn events; 0.85.1, 2026-12-23"),
        "trust_dialog": (SUPPORTED, "asks about project trust, five rows; 0.85.1, 2026-12-23"),
        "composer": (SUPPORTED, "idle/busy/dialog patterns measured on 0.85.1, 2026-12-23"),
        "limit_screen": (UNSUPPORTED, "differs by provider, and none was seen, BL-184"),
        "context_screen": (SUPPORTED, "the footer's `1.0%/128k`, 0.85.1"),
        "adopt_template": (
            SUPPORTED,
            "its `/skill:` invocation, measured adopting on 1.12.0, 2026-12-29",
        ),
        "thread_permissions": (UNSUPPORTED, "Pi has no permission modes"),
        "loaded_threads": (UNSUPPORTED, "its panes share no server of threads"),
        "daemon": (UNSUPPORTED, "turns run in the pane; the registry declares None"),
        "confirm_resume": (UNSUPPORTED, "resumes its catalogued id; the registry declares None"),
        "action_required_title": (UNSUPPORTED, "no approval title: Pi asks for no permission"),
        "screen_check": (SUPPORTED, "opens on its box with no login; 0.85.1, 2026-12-23"),
        "limits_source": (
            UNSUPPORTED,
            "Pi publishes no account limits; the registry declares None",
        ),
        "key_store": (SUPPORTED, "auth.json, one entry per provider; 1.11.0, 2026-12-26"),
        "remote_control_default": (UNSUPPORTED, "no stored default; the registry declares None"),
        "program": (UNSUPPORTED, "read by its id alone; the registry declares None"),
        "model_defaults": (
            SUPPORTED,
            "launch: --model and --thinking, measured 2026-12-28",
        ),
        "message_route": (SUPPORTED, "through its extension, 1.12.0, measured 2026-12-30"),
        "compact": (UNSUPPORTED, "its extension delivers messages only"),
        "last_answer": (UNSUPPORTED, "the bot shows its pane's screen"),
        "thread_watch": (UNSUPPORTED, "no server outside the pane; its extension tells"),
        "standing_card": (UNSUPPORTED, "reports no other ask while one question waits"),
        "telemetry_launch": (UNSUPPORTED, "exports no events to this service"),
    },
    "agy": {
        "runtime": (UNSUPPORTED, "its launch keeps it off its own shared server (DEC-126)"),
        "permission_presets": (SUPPORTED, "three presets; its reviewing mode needs a sandbox"),
        "launch_permissions": (SUPPORTED, "one `--settings` object, or one flag; 1.6.4"),
        "server_permissions": (UNSUPPORTED, "told by a launch argument"),
        "live_permissions": (
            UNSUPPORTED,
            "its /config and /permissions pages save to its own settings, measured 2026-12-28",
        ),
        "ask_answers": (SUPPORTED, "one key on its own command card, read back; 1.6.3"),
        "turn_interrupt": (SUPPORTED, "one `Escape`; 1.6.3, 2026-12-23"),
        "sessions": (SUPPORTED, "its own list of conversations, read from a copy; 1.6.3"),
        "usage": (SUPPORTED, "its own `usage --json`, behind the owner's switch; 1.6.4"),
        "hooks": (SUPPORTED, "one named entry in its hooks.json; 1.6.3, 2026-12-24"),
        "remote_control": (SUPPORTED, "its own daemon, by three fixed commands; 1.6.4, 2026-12-24"),
        "activity": (SUPPORTED, "its own turn events; 1.6.3, 2026-12-24"),
        "trust_dialog": (SUPPORTED, "asks about project trust, two rows; 1.6.3, 2026-12-23"),
        "composer": (SUPPORTED, "idle/busy/dialog patterns measured on 1.6.3, 2026-12-23"),
        "limit_screen": (UNSUPPORTED, "its limit screen has not been seen"),
        "context_screen": (SUPPORTED, "the ` ctx 5% ` on its box's lower rule; 1.6.3"),
        "adopt_template": (
            SUPPORTED,
            "its `/executing-plans` skill command, measured adopting on 1.6.4, 2026-12-29",
        ),
        "thread_permissions": (UNSUPPORTED, "takes its preset at launch; no server to ask"),
        "loaded_threads": (UNSUPPORTED, "its panes share no server of threads"),
        "daemon": (UNSUPPORTED, "turns run in the pane; the registry declares None"),
        "confirm_resume": (UNSUPPORTED, "resumes its catalogued id; the registry declares None"),
        "action_required_title": (SUPPORTED, "`⚑ 1 needs you` while a card waits; 1.6.3"),
        "screen_check": (UNSUPPORTED, "a new home stops at terms only the owner can accept"),
        "limits_source": (SUPPORTED, "`agy_limits_source`, off until the owner turns it on"),
        "key_store": (UNSUPPORTED, "keeps its own login and no provider's key"),
        "remote_control_default": (SUPPORTED, "agy_start_connected in config.toml"),
        "program": (UNSUPPORTED, "read by its id alone; the registry declares None"),
        "model_defaults": (
            SUPPORTED,
            "launch: --model and --effort beside --settings, measured 2026-12-28",
        ),
        "message_route": (UNSUPPORTED, "its messages are typed into its pane"),
        "compact": (UNSUPPORTED, "only by its own `/compact`"),
        "last_answer": (UNSUPPORTED, "the bot shows its pane's screen"),
        "thread_watch": (UNSUPPORTED, "its sessions run apart from its shared server (DEC-196)"),
        "standing_card": (UNSUPPORTED, "reports no other ask while one question waits"),
        "telemetry_launch": (UNSUPPORTED, "exports no events to this service"),
    },
}
