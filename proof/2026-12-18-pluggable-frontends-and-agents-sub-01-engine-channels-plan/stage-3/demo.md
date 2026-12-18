# Plan demo — 2026-12-18-pluggable-frontends-and-agents-sub-01-engine-channels-plan

Environment: (see below)

Fill in Verdict and Evidence under each Outcome. Do not edit the quoted lines.

Environment used (2026-12-18, tree ba025098, branch pluggable-frontends):
- The user was a developer writing a second frontend. Their route was `docs/architecture.md`
  "ARCH-08 — owner channels", then their own scripts that call `compose_service(...)` with
  builder functions, run from a shell with `uv run --locked python <script>` in the repo.
  Scripts: /tmp/claude-1000/s/761612581327/scratchpad/eval/ (`common.py`, `o1_serve.py`,
  `o2_nochannel.py`, `o2_driven.py`, `run_end.py`).
- Throwaway home `/tmp/claude-1000/s/761612581327/scratchpad/eval/home` (HOME set there), its
  own `config.toml`, its own `sessions.sqlite3` and `ui.sqlite3`. A one-project registry
  (`demo-proj`) under the scratchpad.
- tmux went to a private server: `TMUX_TMPDIR=.../scratchpad/eval/tmux`. Socket path printed as
  `/tmp/claude-1000/s/761612581327/scratchpad/eval/tmux/tmux-1000/remote-agents`.
- PATH was cut to `.../eval/bin:/usr/local/bin:/usr/bin:/bin`. `eval/bin/claude` is a fake agent
  (`echo; exec sleep 900`). No real agent ran. Codex, OpenCode and Cursor read
  `executable_missing`.
- No Telegram token. Neither the installed service nor `~/.config/remote-agents` was touched.
- Cleanup: the three `ra-*` sessions on the private socket were ended with `kill-session`.
  The script checked the socket path was under the scratchpad first. Afterwards it printed
  "no server running", and no `sleep 900` process was left.

# Stage 3

## Outcome 1
> Works: it is built from the engine's parts, gets the one `Backend`, and receives every notice a pass sends
Verdict: holds
Evidence:
- `o1_serve.py alpha,beta 200 --schedule` wires two builders. Each is a `Callable[[EngineParts], OwnerChannel]` and returns a recording channel. The script then runs `compose_service(config, connection, paths, ui_connection=ui, channels=(...))` and the serve runner the doc names, `_serve_with_reconciliation(comp, 5.0, 3.0)`. Output:
  - `channels: ['alpha', 'beta'] | one backend: True`. Both builders got the same `EngineParts` object, and `parts.backend is comp.backend`. An earlier probe printed the same `same parts object: True | same backend: True | composition.backend is parts.backend: True`.
  - The parts fields are `['backend', 'config', 'connection', 'descriptors', 'paths', 'relay', 'store', 'terminal', 'ui_connection']`. That is the nine fields ARCH-08 lists.
  - `isinstance(channel, OwnerChannel)`: True.
- Inside `run()`, the frontend used `parts.backend.schedules.add(...)` to schedule a prompt for the next minute. It got back `Schedule(id='2c9f42d5', ...)`. The engine's schedule pass then fired it and sent its notice. Both channels received it:
  - `[alpha] NOTICE FireReport ...`
  - `[beta] NOTICE FireReport ...`
  - `alpha: 1 notices: ['FireReport']`
  - `beta: 1 notices: ['FireReport']`
  - Exit 0.
- Run B repeated this with a third channel wired first. The notice was `FireReport {'outcome': LAUNCH_FAILED, 'reason': 'not_ready', 'session_id': 'c0ace180-...'}`. The failure is expected, because the agent is fake. The report object reached the channel unworded, as DEC-043 requires.
- The engine also called both channels' `refresh_catalogue` once and `deliver(...)` on each activity pass. Calls seen: `('alpha','refresh_catalogue'), ('beta','refresh_catalogue'), ('alpha','deliver',0), ('beta','deliver',0), ...`.
- Residual: every notice the passes sent in these runs reached every channel. Only one kind was provoked here: `FireReport`. The other seven `OwnerNotice` kinds would need real agents, a restart over live panes, or failed bindings. The fan-out the contract names is the same `_each` loop for every kind.

## Outcome 2
> Works: the engine runs every pass with no channel wired
Verdict: holds
Evidence:
- `o2_nochannel.py` composed with `channels=()` and got `channels wired: () | backend composed: True`. The engine composes with no channel.
- That script then scheduled a prompt (`ea974569`, due 15:16:00) and waited until it was due. Then it ran the serve runner with no channel. Output:
  - `serve with no channel returned after 0.03s`
  - `sessions before: 2 after: 2`
  - The schedule still read `last_fire_at=None`.
  - No log line was printed, and the exit code was 0.
  - So through `serve` itself, no pass runs with no channel. ARCH-08 says exactly this: "`serve` itself returns at once … A headless engine would need a channel whose `run` blocks". See finding M1.
- `o2_driven.py` composed with `channels=()` and ticked each pass that `ServiceComposition` exposes once, by hand. All twelve calls returned. None raised:
  - `schedule_pass.run`: ok in 20.0s. It returned `FireReport(schedule=...'ea974569'...)`, so the due schedule fired with no channel.
  - `rollover_pass.run_once`: ok.
  - `thread_binder.run_once`: ok.
  - `permission_apply.run_once`: ok.
  - `worktree_cleanup.pass_once`: ok, `CleanupReport(removed=(), kept={})`.
  - `limit_lift_watcher.pass_once`: ok, `0`.
  - `reconciler.reconcile`: ok, `terminal_live` results.
  - `prompt_relay.sweep`: ok.
  - `approval_watcher.poll`: ok, `()`.
  - `limit_screen_watcher.poll`: ok, `()`.
  - `screen_check_pass.run_once`: ok in 5.0s.
  - `channels.notice(...)` with no channel: ok.
  - Exit 0, and stderr was empty.
- So the passes run with no channel wired when a caller drives them. That is the sense ARCH-08 documents. The serve runner does not drive them when no channel is wired.

## Outcome 3
> A channel raises while taking a notice → the other channels still receive it, and the journal has one line naming the channel
Verdict: holds
Evidence:
- Command: `o1_serve.py 'gamma!,alpha,beta' 200 --schedule`. Channel `gamma` is wired first, and its `notice()` raises `RuntimeError`. The service's own logging setup was used: `bootstrap._configure_service_logging()`, the same call `serve` makes, writing to stderr, which is what systemd captures.
- Stdout:
  - `[alpha] NOTICE FireReport {'outcome': LAUNCH_FAILED, 'reason': 'not_ready', ...}`
  - `[beta] NOTICE FireReport {...}`
  - `gamma: 0 notices`, `alpha: 1 notices: ['FireReport']`, `beta: 1 notices: ['FireReport']`
  - `serve returned`, exit 0
- So the two channels after the raising one still received the notice, and `serve` kept running until the channels' `run` returned.
- Stderr, which is the journal, in full:
  ```
  ERROR:remote_agents.application.owner_channel:the gamma channel failed to take FireReport
  Traceback (most recent call last):
    File ".../owner_channel.py", line 163, in _each
      await call(channel)
    File ".../eval/common.py", line 51, in notice
      raise RuntimeError(f"{self.name} cannot word {type(notice).__name__}")
  RuntimeError: gamma cannot word FireReport
  ```
  The log record that names the channel is one line: "the gamma channel failed to take FireReport". A traceback follows it. See finding m1.

## Other checks run
- One channel's `run` ending or raising ends `serve`. Script: `run_end.py`, wiring `long` (60 s) and then `short` (2 s).
  - `return` mode printed `serve returned after 2.0s`.
  - `crash` mode printed `serve raised after 2.0s: RuntimeError: short channel crashed`.
  - Both match ARCH-08.
- Gate commands, run one at a time in the foreground:
  - The goal command printed `[]` and exited 0.
  - `pytest -q tests/architecture/test_the_engine_names_no_frontend.py tests/integration/test_engine_channels.py tests/architecture/test_check_imports.py` gave `21 passed in 1.57s`.
  - `pytest -q tests/contract/bootstrap tests/unit/test_entry_routing.py` gave `69 passed in 1.41s`.
  - The full plan-scope pass was not run here.

## Findings

Blocking: none.

Material:
- M1. With no channel wired, `serve` runs nothing and exits 0. It returned after 0.03 s, and a due schedule did not fire. It logs no line saying why. ARCH-08 documents this, and Outcome 2 holds in the driven sense the doc gives. Two risks remain. A future headless or misconfigured `serve` with an empty channel list would stop cleanly under systemd and stay stopped. And the Outcome's wording, "the engine runs every pass", reads stronger than what `serve` does. Owner's call: accept it as documented, or have the runner refuse or warn when no channel is wired.

Minor:
- m1. A channel that raises in `notice`, `deliver`, `flush` or `store_changed` is logged with `_LOG.exception`. That writes one line naming the channel and then a full traceback, six journal lines for each failed notice here. `retire_line` and `line_settled` log a single line with no traceback. The Outcome's "one line naming the channel" holds only for the log record itself.
- m2. A second frontend's script has to call underscore-private names to run. The serve runner `_serve_with_reconciliation`, which ARCH-08 itself names, is private. So are the store opener `bootstrap._open_both_stores` and the journal setup `bootstrap._configure_service_logging`. `compose_service` is the only public step. Nothing in the `serve` CLI wires a channel other than Telegram. That is expected for this sub-plan, but the runner is part of the seam.
- m3. `Backend.schedules.add` refuses a plain project id with `unknown_project`. It wants `ProjectId(catalogue_entry.opaque_id)`. A script author passing the catalogue's string id gets the same refusal as for a missing project, with nothing saying which form is wanted. This predates this plan.
- Observation, not graded: in run A, one `reconciliation pass failed … incomplete terminal inventory, holding reconciliation` traceback appeared while the fake agent's pane was starting on the fresh private server. The pass was skipped, which is its designed behaviour, and the line did not appear in later runs.

## Judgment criteria
- Decisions in force, as far as using the product shows them:
  - DEC-046, one `Backend`: holds. It was the same object for every builder and the composition.
  - DEC-043, a notice carries the report and the channel words it: holds. A `FireReport` dataclass arrived, not text.
  - DEC-026, the fan-out holds nothing: consistent. The raising channel's notice was not retried.
  - DEC-090, two stores: holds. `ui_connection` is a required keyword.
  - Not observable from this route, left to the diff review: DEC-001, DEC-015, DEC-030, DEC-044, DEC-047, DEC-049, DEC-097.
- ARCH-08 seam: a second frontend can meet it. A builder over `EngineParts` was enough to:
  - get the one `Backend`;
  - drive a use case through it;
  - receive pass notices beside another channel;
  - stop `serve` by returning from `run`.

  Every ARCH-08 statement tested matched what happened:
  - the nine parts;
  - wiring order;
  - a raise logged and skipped;
  - `run` ending or raising stops the rest;
  - no channel returns at once.

  The seam is weakest at the run step. See M1 and m2.
