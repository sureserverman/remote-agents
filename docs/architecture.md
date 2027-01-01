# Architecture

This describes the tree as it is built, not a design it is meant to grow into. Every
structural claim below was checked against `src/remote_agents/`,
`tests/architecture/check_imports.py` and `src/remote_agents/bootstrap.py` before it was
written down; where the code and the intent behind it differ, the code is what is described
and the difference is said out loud. It claims only what it checked (DEC-019).

The decision register it cites is not in this repository. It lives at
the owner's private decision register, and a `DEC-NNN` here is a
pointer into it. What this document adds is the part the register cannot carry: the shape the
four sub-plans of the "one backend, two frontends" refactor left behind, stated once, in one
place, instead of being reachable only by grepping module docstrings for a decision id.

## The four layers, and the one rule a script enforces

`src/remote_agents/` has four layers, plus a package root that is not one of them:

| Layer | Directory | May import from |
| --- | --- | --- |
| `domain` | `domain/` | `domain` only |
| `ports` | `ports/` | `domain`, `ports` |
| `application` | `application/` | `application`, `domain`, `ports` |
| `adapters` | `adapters/`, one family per folder | `domain`, `ports`, and its own family |

No module count is written here: every one that was went stale. To count a layer, run `find src/remote_agents/<layer> -name '*.py' | wc -l`.

`tests/architecture/check_imports.py` parses every module under `src/` with `ast`, resolves
relative imports to absolute names, assigns each module a layer from its path, and reports
every internal import that crosses one of those boundaries inward-only rules. It is not a
grep: it reads the import statements, so a decision id mentioned in prose is not a hit and an
aliased import is still an import. `tests/architecture/test_check_imports.py` runs it over
`src/` itself — the caller the script would otherwise never have — and the tree currently
reports zero violations.

Two exceptions are written into the checker, and both are narrow:

- **Driver adapters may also import `application` and `config`.** `DRIVER_ADAPTERS` is
  `{"telegram", "tui"}`. The other adapter families — `accounts`, `agents`, `git`,
  `projects`, `sqlite`, `supervisor`, `telemetry`, `tmux`, `workflow` — may not; they see `domain`,
  `ports` and themselves. An adapter family may never import another adapter family, driver or not.
- **The modules that may compose adapters are enumerated by name.**
  `COMPOSITION_ROOTS = {"bootstrap.py", "agent_event.py", "statusline.py"}`, and the package
  `composition/` — a closed set, not a position.
  A module at the package root that is *not* in that set — `__init__.py`, `__main__.py`,
  `config.py`, `production.py`, `service_probe.py` — may import only the composition roots
  themselves, `config` and `production`; it may not reach an adapter. This is DEC-015: *"The rule is that
  the set stays closed and enumerated, not that it has one member."* `agent_event.py` exists
  as a second root precisely so the hook command installed into the operator's global agent
  settings — which fires in every Claude session on the machine — does not import
  `bootstrap` to be told it has nothing to do. Two constraints travel with that entry and are
  live in the tree: `agent_event` imports nothing from `bootstrap` — its module-level imports
  are `argparse`, `sys` and `pathlib`, and it defers
  `adapters.agents.activity_spool`, `config` and `production` into `run_agent_event`, which is
  *why* it needs to be in the set at all: `check_imports.py` walks the whole tree, so a
  function-scope adapter import is an import like any other — and `__main__.main` stays at
  module scope, because
  `[project.scripts]` resolves `remote_agents.__main__:main` and deferring the *definition*
  rather than the imports breaks the console script and the systemd unit with it.

`check_imports.py` is the only place any of this is enforced. Everything in the four sections
below is a rule the type system does not hold, guarded — where it is guarded at all — by the
tests in `tests/architecture/`.

## ARCH-B1 — one `Backend`, and both frontends receive it

`application/backend.py: Backend` is a frozen, slotted dataclass carrying these fields
(DEC-046), in declaration order, as derived from the type on 2026-12-18:
`sessions`, `permission_presets`, `projects`, `conversations`, `catalogue`,
`refresh_catalogue`, `profiles`, `capture`, `activity_feed`, `usage`, `git_summary`,
`shared_server`, `limits`, `account_limits`, `close_usage_readers`, `last_words`, `last_answers`, `mark_at`,
`forget_usage_records`, `pane_reconnect`, `host_pairing`, `host_remote_control`,
`limit_accounts`, `remote_control_defaults`, `resume_after_limit`, `early_reset_notice`,
`auto_rollover`, `resume_interrupted`, `state_events`, `schedules`, `rollovers`,
`unbound_watch`, `permission_failures`, `max_label_length`.
`tests/architecture/test_frontends_share_one_backend.py` pins the count; read it there, not
here. *(This list gave a count of twenty-one, and still named four provider fields ARCH-10
removed, until 2026-12-18: the third drift of the kind the next sentences describe.)*
(It read "nine" and omitted
`usage` before `limits` was added beside it; a count in prose next to the list it counts is a
second copy to keep agreeing, and this one had already drifted. **It then drifted a second
time, the same way**: it read "eleven" and listed eleven while the type had grown to sixteen,
because five fields were added over four plans — `close_usage_readers`, `host_remote_control`,
`claude_remote_control_default` and `claude_limits_source` from the three sub-plans of the
2026-09-13 master, and `state_events` from `2026-09-14-store-split-watcher-signal-plan.md`
(DEC-090), which is a different plan that happens to sit in the same decision-number range — and
each one changed the type without changing the prose. Derive both halves from the type before
trusting either —
`python3 -c "import ast; ..."` over `backend.py`'s `Backend` body is what produced this list,
and a sweep of `grep -n 'field' docs/architecture.md` is what found the count.) It is the whole
set of use cases a frontend may drive. Before it, `bootstrap` composed the Telegram service and
the local surface separately — two `SessionService` instances over one domain SQLite file, two catalogue providers,
two profile probes — and only one of the two halves was typed at all: `PrivateBotBoundary`
declared its launcher `object | None` and reached into it by name, so a capability the
composition root forgot to wire produced no error, just a row that quietly stopped being
offered on one surface.

The module imports `application.profiles`, `application.project_catalog`, `domain.models` and
`ports.agent_activity`, and nothing else from the package. `application.profiles` is where the
two per-surface profile types were merged into one that keeps both their invariants and splits
the field they disagreed about (DEC-045). An adapter type here would be an
ARCH-02 violation the checker fails on (DEC-015), and the mistake is not hypothetical:
`bootstrap.LocalRuntime` used to be typed against a Telegram wizard type and hand it to the
local surface, which converted it back.

**Every field names its type (ARCH-09).** Seven fields were typed `object | None` for a
release that lasted from 2026-09 to 2026-12, their real types only in docstrings. They name
their classes now, imported under `TYPE_CHECKING` so that reading a `Backend` loads no more of
the port graph than before. The project runs no type checker; three tests stand in for one
(see ARCH-09 below).

**Optionality is a record of what a process wired, not a licence to skip wiring.** The bot's
boundary has always answered "that is unavailable" rather than failing to start — at thirteen
guarded entry points. **Take the number as inherited rather than as checked**: it is stated in
`backend.py:66` and `context.py:80`, no test asserts it, and it is not reproducible from any
mechanical partition of the guards -- two readers tried. What *is* reproducible is the command
rather than any number it returned:
`grep -c 'backend\.[a-z_]* is None' src/remote_agents/adapters/telegram/service.py`, whose hits
sit in that many distinct functions, handlers and internal predicates together — 26 of them when
last run, on 2026-09-17. This document said "nineteen" for one commit, which was a miscount, and
then "twenty" for rather longer, which was accurate when written and had drifted to 26 by the
time anyone re-ran the command it offers. **Run it; do not read the number here** — a figure
printed beside the command that produces it is the second copy this document keeps failing to
keep in step. The point the paragraph is making does not depend on the figure: the guards are
many, they are everywhere, and a count is recorded in both `backend.py` and `TuiContext` — so the
type has to be able to represent a host that wired nothing. *(That sentence read "The figure
`backend.py` and `TuiContext` both record — so the type has to…" until 2026-09-17: a subject with
no predicate, left by an earlier editing pass.)* The
local surface takes the opposite contract and enforces it: `TuiContext.__post_init__` refuses
a backend missing `sessions` or `projects`. Nothing anywhere probes for a capability by name
any more — absence is a declared field checked as `is None`, which is what
`tests/architecture/test_frontends_share_one_backend.py` rule 2 exists to keep true.

**One field's values live in the operator's file rather than in the composition.** Each
entry of `limit_accounts` with a switch holds a `ports.limits_source` port (DEC-200). Claude's decides
whether the service reads the owner's Claude credential and calls Anthropic on a timer, so its
value is
`limits.claude_limits_source` in `config.toml` — `"status-line"` | `"usage-api"`, default
`"status-line"`, optional in the schema the way `claude_context_window` is (DEC-087/DEC-088).
`config.write_limits_key(path, "claude_limits_source", value)` is the **one** writer, called by
the Settings row's port and by nothing else (Cursor's and OpenCode's switches write their own
keys the same way); `config.read_limits_choice` is the **total** reader, which
answers the default rather than raising on a file that never mentions the key. `AppConfig`
records the path it was loaded from and the compositions read the switch back from that file on
every account read, so a flip needs no restart and no recompose — the entry on `Backend` holds
the port, not a value captured at composition time. That is the distinction to keep: every other
field here is what a process *wired*, and this one is where a process *looks*.

## ARCH-B2 — composed once per process, not once globally

`bootstrap.compose_backend(config, connection, paths, ...)` is the single function that builds
a `Backend`, and it is called twice in production (DEC-046): once from `compose_service` (the `serve`
composition) and once from `local_context` (the local surface composition). What used to be
four call sites that happened to agree is one, so a capability added for one surface cannot
miss the other.

**The connection is the caller's, and `compose_backend` never opens one.** This is the
sharpest constraint on the shape, and the two strategies must not be described as collapsed:

- `serve` opens one connection with `paths.open_database(...)` and holds it for the life of
  the process.
- A surface process opens `leased_connection(config.database_path)` — `LeasedConnection` in
  `adapters/sqlite/database.py`, per-operation open and close, nested transactions refused
  loudly (`RuntimeError("leased transactions do not nest")`), a transaction owned by the
  asyncio task that opened it and refused to any other. This is DEC-035, which
  replaced the old "the terminal execs away" guarantee with a narrower and stronger one: the
  surface may now live indefinitely beside attached sessions because it holds no database
  handle between store operations. The README states the same guarantee in the same words.

DEC-035's guarantee is therefore a property of the connection handed in, not of the backend.
`tests/integration/test_composition_lifecycle.py` pins both halves —
`test_compose_backend_opens_no_connection_of_its_own` and its neighbours. A `compose_backend`
that opened its own handle would not be a tidy-up; it would remove the thing that makes the
concurrent writer count safe (DEC-005 as corrected, below).

Four of its keyword parameters exist so the caller can share objects it needs anyway rather
than have them built twice: `projects` and `runtime` (the profile probe shells out once per
profile, and the caller needs the terminal and gateway regardless), `store` (the service's
reconciler and approval watcher are meant to be looking at the same one), and `activity_feed`
(its bound lives in the terminal package, and importing it here would make `serve` load the
terminal library at composition time). Passing `projects` in does **not** skip a catalogue
refresh — `compose_backend` always calls `refresh()`, so the backend's snapshot is its own.

## ARCH-B3 — per-surface wiring stays per-surface

Anything only one process has stays out of `Backend` and is wired by that process's own
composer.

**`serve` owns**: the shared `SessionLocks` instance — constructed exactly once in
`composition/service.py: compose_service` and handed to both `SessionService` and
`ReconciliationService`, which is the whole of DEC-030's fix; the `ReconciliationService`
itself, constructed in exactly one place in `src/`; the Codex approval watcher; and the durable
Telegram stores (callbacks, chat-view anchors, standing notifications, trust notifications),
which since the store split live in `ui.sqlite3` rather than the domain file.

`SessionService.__init__` still falls back to `locks or SessionLocks()`, so the local
surface's service builds a lock map of its own. That is per-process by design and is not
cross-process serialization — see the process model below.

**The local surface owns**: console *hosting*. `local_context` builds a `ConsoleComposer` only
when `hosting_mode(os.environ)` says this process is inside the console, and wires
`open_in_console`, `console_sync`, `console_flash` and a `RecoveryReport` from it; and
`attach_argv`, which goes onto `TuiContext` rather than onto `Backend` (DEC-039 decides what
that command names; DEC-040 is the exchange model it names it under).

**Both processes wire `hide_in_console`, from two different composers**, and the asymmetry is
in what each composer is allowed to do rather than in who has one. Both are built by
`_console_composer`, so both name the same lock file. The surface's composer builds and
arranges the console — it calls `ensure()`, and the recovery report and the layout come from
it. The bot's is hide-only: nothing in `compose_service` calls `ensure`, and `hide` degrades
to nothing on a host with no console at all, which is every host that has never run
`remote-agents`. It exists for one operation — stepping the console out of the way before a
stop destroys a pane — because without it, stopping a displayed session from a phone left the
agent's pane to be killed inside the console window and the console sat a pane short until its
next reload.

`hide_in_console` reaches `SessionService` as a composition-time argument, not as a `Backend`
field, so each process gets whatever its own composer wired and neither stop dispatch has to
know which it got.

## ARCH-B4 — what a shared use case is

A shared use case is a function under `application/` that both frontends call. It takes an
already-decided input and returns a value the frontend renders. It does not call back into a
screen, it does not mint or scope a callback token, and it reaches neither PTB nor Textual —
no module under `application/` imports either library, and every occurrence of "mint" or a
callback-state name there is prose.

The modules of this shape:

- `application/stops.py` — the one stop dispatch. Ending a session used to be written twice,
  in `adapters/telegram/stops.py` and `adapters/tui/app.py`, against the same vocabulary, and
  the two drifted for six days on the one path that destroys a session. The re-read of the
  record lives here rather than in the caller, because DEC-007 and DEC-008 both say that what
  refuses a second stop is re-reading and re-checking at issue time. It never asks a question:
  DEC-025 says a confirmation is only ever awaited from a screen's own handler, so a shared use
  case taking a confirmation callback would be the forbidden shape with an extra step. The bot
  keeps its two-press force confirmation and the surface keeps its modal. It reports rather
  than renders — the outcome carries which refusal happened, and each surface writes its own
  sentence from it. That is DEC-043: the decision is shared, the sentence stays the surface's.
- `application/session_actions.py` — the single authority over which lifecycle actions a
  session offers. Availability is a narrowing of the domain's legal transitions, never a
  widening, and `tests/architecture/test_policy_matches_domain.py` enforces that direction.
- `application/session_form.py` — what an answer to a provider's form is an answer to
  (`form_exact`), which fields a surface may offer at all (`answerable`, `answerable_form`) and
  which one press can settle (`settles_inline`). Both frontends answer a form through the same
  use case, so the boundary is asked once here and each surface keeps its own sentence and its
  own rendering (DEC-043). A field that takes several values is refused to the pane: the
  measured shape lets the owner choose several, and no single keyed value is an answer to it.
- `application/project_sessions.py` — what a project opens on: its listed sessions, `New
  session` and one history of every agent, with their order, a history row's words and the line
  naming an agent that did not answer. How a surface shows a long history stays its own: the bot
  turns pages and mints its own tokens (DEC-011), the local surface scrolls (DEC-050).
- `application/resume_flow.py` — how many saved conversations a page holds, which agents a
  restart may reopen, and the sentence for a resume whose existing pane cannot be verified.

`tests/architecture/test_frontends_share_one_backend.py` rule 3 pins that these names are
defined once, under `application/`, and that an adapter does not redefine one. That file also
states its own limits, at length: it is a static lexical sweep -- over
`src/remote_agents/adapters/` for rules 1 to 3, and over `application/` as well for rule 4 --
and it does not see a shared use case copied into an adapter under a different name.

## DEC-044 — the rule moves, its state does not

This is the entry that explains why `application/` modules take containers as arguments, and
it is easy to misread the layering without it. When a rule is lifted out of a driver adapter
into `application/`, the **rule** moves and the **state it operates on stays behind**.

`application/notification_policy.py` is the worked example. `ActivityNotifier` in
`adapters/telegram/notifications.py` owns its backlog deque and its refusal counts; the policy
module holds the grouping collapse, the eviction rule, the what-is-unheard rule and the
what-is-still-owed rule, and is handed the container to apply them to. Nothing there reads a
clock, a bot, a session store or a socket.

The suppression taper this paragraph used to describe — and the suppression map beside it —
went with DEC-048 on 2026-08-23, and the code went with Task 2.2 of the 2026-09-19 plan. The
clock-free property is kept even though the eight-hour proof that motivated it is gone,
because it is what lets every remaining rule be tested without a fake clock threaded through
a Telegram double.

Two consequences a reader should carry: the module is **clock-free but not side-effect-free**
(`grouped_for_delivery` is pure; `enqueue` and `refused` mutate the
caller's container), and encapsulation cannot enforce the split, so the guard is a test that
sweeps for the *write into the container* rather than for the type of what is written.

## DEC-099 and DEC-215 — the one path a message takes to an agent

The Telegram adapter drives lifecycle actions, one message relay and the owner's answer to a
permission request (`application/ask_answers.py`); it takes no keystrokes, paths,
arguments or shell commands from the owner. The relay amends DEC-004, DEC-005 and ARCH-08 for that one
action on managed panes, and is built so the bot never decides anything about a pane:

- `adapters/telegram/service.py` asks `ports/message_relay.py` (`MessageRelay`). The port is
  named for *messages* because `tests/architecture/check_telegram_actions.py` forbids the
  word the rest of the code uses anywhere in the adapter package.
- `application/prompt_relay.py` decides send, steer, queue or refuse. A message for a working agent
  goes into the running turn where the agent's route `steers` (DEC-218), through
  `MessageDelivery.steer`, which only the relay calls. It names no provider: which
  agents can queue is read off the descriptors that install a "finished" hook
  (`registry.profiles_with_finished_events`).
- `application/message_delivery.py` (`MessageDelivery`) is the only way to an agent, for the relay
  and for every message the service sends itself. It asks the agent's own route
  (`ports/message_route.py`, declared as `ProviderDescriptor.message_route`) whether it is ready,
  and pastes otherwise. A `/` message is always pasted. A routed send whose answer proves nothing
  is unconfirmed and never pasted after it. `tests/architecture/test_one_message_door.py` keeps
  every other module off the paste.
- Three agents declare a route. `adapters/agents/opencode/message_route.py` posts to the server the
  session runs on, while the pane shows that conversation under the agent and model the server
  holds. `adapters/agents/codex/message_route.py` starts a turn on Codex's daemon (DEC-216), in the
  conversation the pane has proven (DEC-207), while the pane's title still reads as that one.
  `adapters/agents/pi/message_route.py` leaves a file in the session's inbox
  (`ports/message_inbox.py`), which this project's extension inside Pi takes and gives to Pi
  (DEC-217), while the extension there is this release's.
- Compact is no message. `SessionService.compact` asks the agent's own `SessionCompact`
  (`ports/session_compact.py`, declared as `ProviderDescriptor.compact` by OpenCode and Codex) once,
  under the session's lock (DEC-219). It aims with the same looks as those two routes.
- `TerminalPort.send_prompt` is the paste, and `adapters/tmux/composer.py` is its judge.
  Each vertical declares a `ComposerScreen` (idle composer, busy and dialog marks, optional
  command menu); a vertical that declares none is never offered the button. The gateway pastes,
  captures again, and presses `Enter` only on a draft with no dialog. Every key sender to a pane
  holds its `SessionKeyLock`.
- What an agent did reaches the owner through the service's activity pass, from up to three sources.
  The agent's hook leaves a record in the spool. The pane's title shows that it waits
  (`CodexApprovalWatcher`). And an agent whose shared server tells a second client declares a
  `thread_watch` (`ports/thread_watch.py`; Codex, `adapters/agents/codex/thread_watch.py`), which only
  listens and answers nothing (DEC-222). `application/codex_watch.py` keeps one listener for each
  running session, makes of what it hears what a hook would write, and tells each edge once: a
  finished turn by its id, which the hook takes in the same store (`FileFinishedTurns`,
  `HookLicence.watched_turn_field`), and a wait by the report that came just before it.
- A turn that ends while the agent's own work runs is `ActivityKind.PAUSED`, with three counts
  (`BackgroundWork`). A vertical says so in its hook licence (`HookLicence.paused`), and Codex's watch from
  what its daemon tells. `composition/service.py: _follow_pauses` is the one rule: no timer makes a finish.
  A later turn that ends with nothing running does, or the end of the work itself (`ends_pause`) for an
  agent that does not wake (DEC-230). An end that another wake follows is not one: the report of a paused
  session stays in the spool until it is two seconds old (`application/activity.py: settling`), and Grok's
  pane is read for the turn no hook tells of (`HookLicence.wakes_unseen`, `UnseenWakes`). A Codex session's
  report is read at once: Codex does not wake by itself, and its watch relies on it (`CodexWatchPass.follows`).
- Before a pass looks at a Grok pane, it has stored and told every other session's activities. The look
  is bounded by ten seconds. `ProviderDescriptor.standing_card` says which card of a helper agent stands, so
  that one card rings once (`SelfAnsweredAsks`, DEC-213, DEC-231).
- What a running turn does now is a `CurrentStep` (`ports/current_step.py`): a command, a file, a tool or a
  helper agent, one line of text and when it began. It is one file for each session, `activity/steps/`
  (`adapters/agents/current_steps.py`), because the console is another program than the service. Codex's
  watch has the service write it (`codex_watch.py`); Claude's `step_event.py`, Antigravity's hook, OpenCode's
  plugin and Pi's extension write it themselves. A vertical says so in `ProviderDescriptor.step_source`. The
  end of the turn removes it (`FileTurnMarkers.end`). Both pages draw it with `session_views.work_lines`,
  only while a turn runs and waits for nobody, and nothing else reads it (DEC-232).
- How full a Pi session's context is comes from a file its extension writes in the session's inbox
  (`adapters/agents/pi/reported_context.py`, DEC-221), and from Pi's footer where there is none. The
  shared rule is `composition/backend.py: _usage_reader`: an agent's own reader before its screen.
- What a session used is a `SessionSpend` (`ports/agent_usage.py`) on the same reading: the agent's own
  tokens and cost, with its helpers', and one meaning of in and out for all (DEC-233). Each vertical's
  `usage.py` reads it. Claude's cost comes with its context from the status-line hop (`statusline.py`), and
  Pi's figures from its extension's file. Both pages draw it with `session_views.spend_line`.
- What a Claude session exports about itself reaches the service over HTTP on 127.0.0.1, only where
  `[telemetry] port` is set (`adapters/telemetry/receiver.py`, DEC-235). The launch adds the environment and
  the arguments that `ProviderDescriptor.telemetry` declares, and only while the service holds
  `<state>/telemetry.port`: a lock on that file tells the console that it listens. The vertical reads an event
  (`claude/telemetry_events.py`), and `adapters/agents/session_telemetry.py` keeps numbers and a tool's name in
  one file for each session, `activity/telemetry/`. Both pages draw `session_views.active_lines` from it.
  Claude's usage reader takes its sums where they are not lower than the transcript's.
- An agent's last answer is no usage and no activity. `application/last_answer.py: LastAnswers` asks the
  vertical's `LastAnswerReader` (`ports/last_answer.py`, declared as `ProviderDescriptor.last_answer` by Codex
  and OpenCode) when the owner presses, and hands the text to the bot. The reader proves the conversation
  with the looks of the message route. Nothing keeps the text (DEC-234,
  `tests/security/test_last_answer_is_never_kept.py`).
- The queue is `queued_prompts` in `ui.sqlite3` (DEC-090), not the watched domain store. The
  service's activity pass retries it on a `COMPLETED` activity only, then sweeps the rows of
  sessions that stopped or ended.

## DEC-114 — scheduled sessions

A schedule is a project, an agent profile, a message and a *when*, and the service fires it.

- `ports/schedules.py` holds `Schedule`, its `when` (`Once` — a naive local date and time — or
  `Repeat` — weekdays and a time) and the `ScheduleStore` protocol. `next_fire_at` is the
  instant `when` resolves to, in UTC.
- `adapters/sqlite/schedule_store.py` stores them in the **domain** store (migration 17), so a
  change wakes `StoreWatch`: the bot's list redraws, and the terminal's re-reads on Refresh
  (DEC-090). Instants are fixed-width UTC text,
  which `due` compares as text.
- `application/schedule_times.py` computes the next fire on the host's wall clock
  (`next_fire`), and holds the presets and the typed-time parser both surfaces use.
- `application/schedule_book.py` (`ScheduleBook`, `Backend.schedules`) is what both surfaces
  manage schedules through. It checks a message with `ports/prompt_rules.pre_paste_refusal`,
  the rule `TmuxTerminal.send_prompt` asks before it pastes (DEC-043).
- `application/schedules.py` (`SchedulePass`) fires what is due: missed, limit-stopped and
  still-working runs are passed over, the rest launched through `SessionService.launch` under
  the key `sched:<id>:<time>` (DEC-005), recorded, then sent its message through
  `MessageDelivery`.
  `application/prompt_delivery.py` reads the send's answer; `limit_resume` reads it too.
- `composition/service.py` runs the pass every 30 s in the bot's service only;
  `adapters/telegram/schedule_notifications.py` says what each run came to, one message each.
- `application/session_views.schedule_lines` is the listed line both surfaces draw (DEC-091);
  `tests/frontend_contract/test_schedule_parity.py` holds them to it.

## DEC-115 — workflow rollover

A plan-executing session that hands off at a gate is replaced by one fresh session of the same
agent that adopts its work, and is stopped only after that successor accepted. Which agents roll
over, and what each successor is typed, is each vertical's `ProviderDescriptor.adopt_template`
(DEC-122): Claude's `/planning:...` command and Codex's `$planning:...` skill mention;
OpenCode's plain sentence and Grok Build's `/planning:...` command.

- `domain/rollover.py` holds the states, the legal-move matrix, the restart table
  (`recovery_action`) and `may_stop_predecessor`, the one gate on stopping.
- `ports/handoff_envelopes.py` and `adapters/workflow/handoff_envelopes.py` read the planning
  plugin's envelopes and write `request.json` under each session's handoff root: the git top
  level its writer last reported (DEC-131), else its worktree's, else its project's
  (`adapters/workflow/roots.py`). Every envelope is untrusted until checked.
  The bodies both sides must agree on are written once, in `planning/contracts/handoff/`.
  The writer's tests and the reader's tests both run them, so a change to the envelope starts there.
- `adapters/sqlite/rollover_store.py` stores rollovers and their append-only history in the
  **domain** store (migration 18), so a move wakes `StoreWatch` (DEC-090). Lineage is derived
  from COMPLETED rows, never stored on a session.
- `application/rollover_book.py` (`RolloverBook`, `Backend.rollovers`) is what both surfaces
  request, cancel and read rollovers through.
- `application/rollover.py` (`RolloverPass`) walks each rollover one step a pass, persisting
  each state before the action it licenses: it launches through `SessionService.launch` under
  `rollover:<handoff_id>`, sends the successor's adopt template through `MessageDelivery`, and stops through
  `SessionService.graceful_stop` -- only behind `may_stop_predecessor`, never by force.
  `TmuxTerminal.pane_idle` is the idle look it launches and stops against.
- `composition/service.py` builds the pass (`build_rollover_pass`) and runs it every 30 s in
  the bot's service only; the switch `rollover.auto_rollover`, off by default, is read each pass.

### Frozen continuation ownership (DEC-131, amended by DEC-134)

A writer reports its control-channel Git top level through `PLANNING_HANDOFF_ROOT`
when the bounded supervisor identity command succeeds. Only an owned, acceptable Git
root is recorded. A new v2 transaction freezes that source channel independently of
its destination root, branch, plan and locator. Later root reports cannot move an
in-flight transaction. The destination must resolve to exactly one registered project
or its live canonical worktree; unavailable, alias, changed-branch and ambiguous inputs
refuse with the predecessor preserved.

The application persists source, destination project/root and the inherited permission
snapshot before launch. A registered destination successor belongs to that project;
a worktree also retains its cleanup binding. Legacy v1 retains its source project and
validated channel rather than inferring a new project. Destination folder trust is an
explicit hold. After the matching successor accepts, stopping still requires an idle,
empty predecessor composer. Restart reuses recorded state; an unrecorded launch remains
`successor-unknown` and cannot launch again. A v2 finished response must match the exact
outstanding request identity/time and whole-workflow completion; it launches or stops
nothing. See [session continuation contracts](workflows/session-continuation.md).

Folder authority now includes recorded outside-folder conversations in manual and
restart recovery. The original project association survives; a restart keeps the
predecessor's confirmed permission mode, and a manual resume takes the current default. A missing,
moved or noncanonical root, ambiguous ownership, or legacy automatic row without root
provenance holds instead of falling back to the project's current folder. Reusing an
existing conversation also requires a matching live/preserved pane; failure produces a
named hold without another process. These are source contracts, not an installation claim.

### The handoff writer's identity — `remote-agents session-id` (DEC-128, amended by DEC-134)

The writer runs `PLANNING_SUPERVISOR_ID_CMD`, this install's interpreter with
`-I -m remote_agents session-id`, with no shell. Exit0 prints the managed session id;
exit3 prints nothing and refuses attribution; exit2 is invalid command usage. Every
nonzero result means no supervised envelope. Older retired writer protocol identities
remain refused (DEC-132).

A Codex tool shell's `CODEX_THREAD_ID` must match exactly one independently recorded
managed conversation binding (`resume_source_id`). Its inherited daemon-starter
`REMOTE_AGENTS_SESSION_ID`, shell folder, reported root and folder/time hook bootstrap
cannot establish that binding. Current hook marks may veto a conflict but do not supply
independent identity. Fresh unbound threads refuse, including their first cross-repository
writer call; that native capability remains unqualified. Hook attribution retains its
separate folder/time rule. Other shells use the bounded provider-specific environment
rule, refusing a missing thread where a payload-thread roster requires it.

`agent_event.py` remains the bounded composition root for the verb. It reads the roster
and reports only an acceptable root after successful identity resolution; it does not
open the database. No provider selection, profile mutation or hook-trust change is implied.

## DEC-127 — resuming after a restart

When a reboot or a tmux crash takes the managed panes, `serve` resumes each interrupted
session once, in its own conversation, and nudges the ones that were mid-turn.

- `adapters/agents/turn_markers.py` (`FileConversationMarks`) reads the conversation marks the
  hook writes at a turn's start, only when that agent owns the session's turn marker.
- `TerminalPort.server_started_at()` tells a lost server from a service-only restart. A record
  was interrupted when its pane is not listed and the server is absent or newer than the record,
  and it is RUNNING or is FAILED with a conversation mark (`may_be_interrupted`, DEC-135).
- `application/interrupted_resume.py`: `plan_resumes` is the pure decision over a
  `RestartSnapshot` taken before the first reconcile. `InterruptedResumePass` resumes through
  `SessionService.resume` under `restart:<session>`, then sends `limit_resume.NUDGE` through
  `MessageDelivery` to the sessions that had a turn marker.
- `adapters/sqlite/interrupted_resumes.py` stores every decision before the first launch
  (migration 20, `ports/interrupted_resumes.py`), so a restart never acts twice (DEC-114).
- `composition/service.py` (`build_restart_resume`, `_resume_after_restart`) takes the snapshot,
  reads `restart.resume_interrupted` with `read_resume_interrupted(when_unsure=False)`, and runs
  the pass beside polling. The worktree cleanup's first pass waits for it (DEC-124).
  `adapters/telegram/restart_notifications.py` (`RestartNotifier`) sends the one summary.
- `Backend.resume_interrupted` (`ports.restart_resume_setting`) is the Settings row's port on
  both surfaces. `serve` does not read it: it reads the file itself, toward off.

## ARCH-08 — owner channels

`serve` is an engine with owner channels wired into it. The engine is
`composition/service.py`: `compose_service(config, connection, paths, *, ui_connection,
channels)` builds every pass, and `_serve_with_reconciliation` runs them. A channel is a
frontend that runs inside `serve`. Today there is one, the Telegram bot.

**The engine names no frontend.** `composition/service.py` imports no
`remote_agents.adapters.telegram` or `remote_agents.adapters.tui` module, no `telegram` or
`textual` package, and no `TelegramSecrets`. Two tests check it.
`tests/architecture/test_the_engine_names_no_frontend.py` reads the module's source for such
imports and for notifier fields, and starts a fresh interpreter that imports the module and
lists the frontend modules it loaded; the answer must be empty. The source read cannot see a
transitive import, so the interpreter check is the one that would catch
`composition/tui.py` loading `remote_agents.adapters.tui` at module scope. That is why
`composition/tui.py` imports the TUI's `FRONTEND` inside `local_context`.

**A channel is wired by a builder.** A builder is a `Callable[[EngineParts], OwnerChannel]`.
`EngineParts` is what a builder may read: `config`, `paths`, `descriptors`, `backend`,
`terminal`, `store`, `relay`, `connection` and `ui_connection`. The engine builds each of
those once, then calls every builder with the same parts, so every channel gets the one
`Backend` (DEC-046). `composition/telegram.py: telegram_channel(secrets, *, runner)` is the
Telegram builder: it checks the bot's capability claim against `parts.backend` and builds the
bot over the parts, composing nothing the engine has. `_private_boundary` is
`compose_service` with that one builder, and `bootstrap._serve` calls it.

**The contract.** `application/owner_channel.py: OwnerChannel` has eleven members:

- `name`, and `run()`, which serves the owner until stopped; `serve` ends when a channel's
  `run` returns.
- `refresh_catalogue()`, before the first screen is drawn, and `store_changed()`, when the
  watched store changes.
- `deliver(activities)`, each activity pass's observations.
- `notice(notice)`, one pass's news. `OwnerNotice` has eight kinds: `FireReport`,
  `RolloverReport`, `ScreenCheckAlert`, `BindingNotice`, `PermissionNotice`, `RestartNotice`,
  `ScreenCheckResolved` and `RelayNotice`. A notice carries the report; the channel words it
  (DEC-043).
- `flush()` resends what a refused send left held. `holding()` says whether a notice that
  gives up on its own is still held; for Telegram that is the restart notice alone. The restart
  flush runs once a second while the restart pass runs or any channel says it is holding. A
  notice held with no deadline does not count, or the loop would never end; the activity pass
  flushes it.
- `retire_line(...)` and `line_settled(...)`, for the limit-lift pass: retire the line
  `deliver` drew for one stop, and ask whether it has reached the owner.
- `watches()`, the passes the channel owns, for the engine to put on their clocks.

`OwnerChannels` is the fan-out the engine holds. It calls each channel in wiring order. A call
that raises in one channel is logged, naming it, and the next channel is still called. `run`
is the exception: one channel's `run` ending or raising stops the others, and a raise
propagates, so a crash ends `serve` with an error systemd restarts. `retire_line` and
`line_settled` answer done only when every channel does, and a channel that raises counts as
not done. With no channel wired, the passes still tick when driven
(`tests/integration/test_engine_channels.py`), but `serve` refuses to start:
`_serve_with_reconciliation` raises `ValueError` before any pass runs, since `serve` ends when
its channels' `run` does and with none it would end at once, silently. A headless engine would
need a channel whose `run` blocks.

**What stays the channel's.** Each Telegram notifier keeps its held list, its flood gate and
its wording (DEC-044); `ActivityNotifier` is reached through `deliver` unchanged (DEC-049).
The trust question (DEC-047) and the early-reset news (DEC-097) are watches the Telegram
channel owns, not notices. So are the three passes that delete messages that are over: their
clocks are the old loops' (binding 3 s, rollover 30 s, screen check 3600 s), and `flush` runs
a notifier's pass only when it holds something.

## ARCH-09 — a typed `Backend`

Every `Backend` field names its type. A field typed `object` told a frontend author nothing:
they read the docstring, guessed, and nothing checked the guess. The classes a field names come
from `application/`, `ports/` or `domain/`, never an adapter (ARCH-02), and are imported under
`TYPE_CHECKING`. A fresh interpreter importing `application/backend.py` loads the same project
modules it did before the annotations (pinned).

The project runs no type checker (ruff only). Three tests stand in for one:

1. `tests/architecture/test_backend_fields_name_their_types.py`: no field's annotation holds
   the bare name `object`, and each names a class from an allowed package.
2. `tests/integration/test_composition_lifecycle.py::test_what_composition_wires_into_each_backend_field_meets_its_annotation`:
   what `serve` and the console wire into each field is what its annotation says.
3. `tests/architecture/test_frontends_call_what_backend_declares.py`: every
   `backend.<field>.<member>` a frontend writes, and every `<local>.<member>` on a local bound
   from a field, names a member the field's class declares.

**What the third cannot see**: a field passed as an argument and used under a parameter name,
a field kept on an attribute, a member reached by `getattr`, and a field whose annotation is
not one class. Those are the cost of standing in for a checker with three tests.

## ARCH-10 — declared provider settings

A provider's Settings rows are declared by its vertical and reach both surfaces through two
`Backend` fields keyed by profile id. Adding a provider with a switch adds entries, never a
field, and no frontend edit.

- **Declared on the descriptor.** `ports/provider_descriptor.py: LimitsSourceSpec` holds a
  limits switch's title, labels, cycle, config key, default; each label says what
  that value reads and where it calls, since the press asks nothing (DEC-169). `RemoteControlDefaultSpec` holds a stored Remote
  Control default's title, its states, and where it is kept: a port factory over the agent's own
  settings file, or a key of `[remote_control]` in `config.toml` for an agent with no such setting.
  Each vertical declares its own
  (`adapters/agents/<provider>/limits_source.py: LIMITS_SOURCE`,
  `adapters/agents/<provider>/remote_control_default.py: REMOTE_CONTROL_DEFAULT`). Claude, OpenCode,
  Cursor and Antigravity declare a limits switch. Claude declares a Remote Control default in its own
  file, and Antigravity one in `config.toml`.
- **Carried on `Backend`.** `limit_accounts: Mapping[AccountId, LimitAccountSetting]`
  (`application/limit_accounts.py`), one entry per agent that publishes limits and then one per
  provider account of `adapters/accounts/registry.py` (DEC-200), and
  `remote_control_defaults: Mapping[ProfileId, RemoteControlDefaultSetting]`
  (`application/provider_settings.py`), in registry order. `compose_backend` builds the
  entries from the descriptors; an account whose agent declares no switch has none. A limits port is `composition/limits_source.ConfigChoiceSetting`
  over the spec's key in the file the config was loaded from: in `[limits]` for an agent, in
  `[limit_accounts]` for a provider account, whose package declares its spec the same way. A Remote Control port is the
  same object `SessionService` reads at launch. Empty is a host with no such switch, and
  draws no row; there is no "unavailable" row for a switch nobody declared.
- **Drawn by both surfaces.** The bot's Settings and the console's Settings each draw one row
  per entry, with the spec's words, and one handler serves every limits row. The console
  tells rows apart by account; the bot's buttons all carry one action, `settings.limits.step`,
  with the account and the value the row shows, so a press on an outdated message changes
  nothing. The bot still answers the actions older versions minted for each switch.
- **Read by the vertical's own reader through one factory.** `provider_descriptors` takes
  `limits_switch_for`, and asks it for each spec a vertical declares; composition passes
  `composition/limits_source.limits_switch_from_config(path)` once, which reads the spec's key
  through `config.read_limits_choice` on every account read. No composition module names a
  provider's switch (`tests/architecture/test_limits_switches_are_built_from_specs.py`).
- **Reported by `doctor`.** `bootstrap` loops over the declared specs and reports each under
  its config key, in the spec's `report` words for the value the loaded config states.
- **Checked.** `tests/architecture/test_backend_names_no_provider.py`: no field name holds a
  profile id or hook name the registry declares.
  `tests/frontend_contract/test_provider_settings_surfaces.py`: a profile id no frontend
  names, with its own words and question, gets its row on both surfaces.

**What a new provider's limits switch needs** (BL-164): its `LimitsSourceSpec` in its vertical,
with a `report` sentence for each value, and its key in `config.py` (the closed set, the default,
the `AppConfig` field, the schema's key lists and the loader's check of the value), and
`switch(<vertical>.LIMITS_SOURCE)` passed to its `descriptor()` in the one registry entry every
provider has (DEC-070; `tests/architecture/test_limits_switches_are_built_from_specs.py` fails
when a declaring vertical is not given its switch). Nothing else: no composition argument, no
reader wrapper, no `doctor` line and no frontend edit.

Config keys keep their provider names: they are the operator's file. **The cost**: the Remote Control default and the limits switch stay two capabilities,
not one general "provider setting"; a third kind of setting would be a third mapping.

## The process model — one `serve`, three pane processes, two SQLite files

The processes that *serve* the owner all open the same **domain** database file and refuse to
open any other: `serve`, `_run_surface` and `doctor --history` go through `_private_state_config`,
which raises unless `config.database_path` is exactly the private state directory's. Sharing
the store is not a configuration accident.

The confinement is applied per entry point rather than universally, and two commands sit
outside it deliberately: `doctor` loads its config with a plain `load_config` and opens
whatever `database_path` names **read-only** (`database_is_ready` → `_read_only_connection`),
and `restore-database --database <path>` writes the path it is given. Both are owner-invoked
diagnostics rather than surfaces, which is the line — `doctor --history` reads *session
content* and is confined for that reason, in a comment that says so at `bootstrap.py:1285`.

- **`remote-agents serve`** — one process. It holds one long-lived connection and runs the
  engine over it: the reconciler, the Codex approval watcher, the activity poller and every
  other pass. The owner channels run inside it (ARCH-08); today that is the Telegram bot.
- **`remote-agents pane <name>`** — one process per console pane. `PANE_NAMES` is
  `("projects", "sessions", "feed")` and the parser's `choices` is keyed off it, so the count
  is three and cannot drift from `PANE_SURFACES`. A Textual app owns a terminal, so the
  console's three tmux panes are three processes rather than three widgets; each composes the
  same surface through `_run_surface` over its own `LeasedConnection`.
- **`remote-agents tui`** — the combined dashboard, the same `_run_surface` body with a
  different runner, for a bare shell outside the console.

**On the writer count, the register and this document agree on the number and not on the
unit, so both are given.** DEC-005 as corrected 2026-08-20 says there may be **up to five
concurrent writers: the bot, the reconciler, and one process per console pane** — five
writers across four processes, because the bot and the reconciler share `serve`. The count of
concurrent *surface processes* the tree supports is three (the console's panes); a
`remote-agents tui` in another terminal would compose a fourth, and nothing prevents it, but
no code or decision enumerates that arrangement. The reasoning is what carries either way, and
it is DEC-035's lease: no surface holds a handle between store operations, so more writers is
more contention and not a new hazard.

**Two files, and which is which.** `sessions.sqlite3` holds session state — `sessions`,
`session_events`, `agent_activity` and `idempotency_claims`. `ui.sqlite3` beside it holds what
the Telegram surface writes about itself: `callback_states`, `chat_views`,
`standing_notifications` and `trust_notifications`. The split exists because `StoreWatch`
fingerprints a *file*: while the surface's own writes landed in the watched one, a keyboard
being minted was indistinguishable from a session changing, so an open sessions page
republished its own change and redrew about thirty times a minute until Telegram flood-banned
the bot. `watched_paths` names the domain file only, so what remains in it is written by another
process. `idempotency_claims` deliberately stayed: it is the session store's, and the
cross-process guarantee below is the reason.

What that costs, and what it does not, is set out in `docs/operator-runbook.md` under
"Terminal and service on one database". In short: duplicate-command protection *is* durable
across processes, because every launch claims an idempotency key with a unique insert
(DEC-011's `claim_mutation` is the same shape and for the same reason). The per-process
`SessionLocks` are *not* — each `SessionService` constructs its own, so the reconciler's
shared-lock fix (DEC-030) covers `serve` and does not extend across the process boundary. On a
single-owner host that costs nothing; a writer that cannot take the SQLite file lock within
one second fails rather than waits, which surfaces as a reported error rather than a damaged
record. Each process also holds its own catalogue snapshot and its own profile probe, taken
when it started, which is why two surfaces can disagree about which projects or agents exist
without either being wrong.
