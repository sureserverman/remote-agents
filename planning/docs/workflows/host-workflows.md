# Host workflows

Draft captured with the `workflow-spec` skill on 2026-12-26 against commit `ffb53762`.
Live host behavior is marked `[?]` where it has not been observed in a signed-in
session; every block is a draft pending observation until reviewed on the host.

## WF-HOST-001 — Installing the plugin on a host

- **Entry:** the host's documented install command, then
  `python3 planning/scripts/host-status.py --host <host> --expect planning@staged-planning`.
- **Preconditions:** a clone of this repository at the wanted commit; the host CLI is
  installed.
- **Steps:**
  1. Choose the host install path from `README.md`: Claude Code, Codex, Grok, OpenCode,
     Antigravity or Pi.
  2. Run the host's install command; for Pi project scope use `--local` and trust with
     `--approve` only for this package. For Antigravity and Codex approve host hook or
     trust prompts only for the installed `planning` package.
  3. Confirm the loaded package and identity with the host list or status command, and
     with `python3 planning/scripts/host-status.py --host <host> --expect planning@staged-planning`.
  4. `[?]` Invoke one skill and confirm its output on the signed-in host.
- **Outcome:** the host lists `planning@staged-planning` enabled with its skills and
  available roles; the same core skill layout is present on every host.
- **Negative case:** a missing or broken CLI, a package replaced by a different copy, or
  an untrusted project package fails visibly; a second copy reads as `planning@local` or
  another marketplace and fails the `--expect` check; credentials are never copied.
- **Postconditions:** only the chosen host's settings change; unrelated settings are
  preserved; no permission is granted beyond the installed package.
- **Invariants:** one installed copy per host identity; hooks and project trust are
  explicit and scoped to the package the user installed.
- **Last verified:** draft 2026-12-26 against commit `ffb53762` — pending observation.

## WF-HOST-002 — Planning a change with records in or out of the repo

- **Entry:** the `planning-projects` skill (or `brainstorming` first), and
  `python3 <planning-plugin>/lib/records_home.py --project <repo>` to inspect where
  records go.
- **Preconditions:** a project repository; no configuration works when records should
  stay in `<repo>/docs/`.
- **Steps:**
  1. Start `brainstorming` or `planning-projects` and answer the scope questions.
  2. Without a resolver, plans and records are written under `<repo>/docs/`.
  3. To move records, set `records_resolver` in `$STAGED_PLANNING_CONFIG`, or in
     `$XDG_CONFIG_HOME/staged-planning/config.yaml`.
  4. Check the resolved home with
     `python3 <planning-plugin>/lib/records_home.py --project <repo>` before writing.
  5. Review and approve the staged plan; each stage carries its goal, outcomes and a
     runnable gate.
- **Outcome:** the plan is saved at the resolved records home in today's plan format.
- **Negative case:** a malformed resolver value, a relative named config path, a missing
  config file named by `$STAGED_PLANNING_CONFIG`, or missing PyYAML stops the skills with
  exit 2 instead of falling back; with no resolver the records stay in the repo.
- **Postconditions:** the plan is in the records home and the resolver is unchanged.
- **Last verified:** draft 2026-12-26 against commit `ffb53762` — pending observation.

## WF-HOST-003 — Answering an owner question and stopping safely

- **Entry:** an owner-decision question raised while planning or executing: the session's
  question tool, `ask_owner` on Pi, or `ask_question` on Antigravity.
- **Preconditions:** a pending decision that the plan or run cannot answer by inference.
- **Steps:**
  1. The run batches questions into one prompt where the case allows, naming the options.
  2. Answer only through the host's question route; an interactive session waits for the
     reply.
  3. In a headless Pi run the pending question is recorded in
     `.claude/pending-question.json` and the run stops safely instead of continuing.
  4. Quote the owner's answer with its date in the plan's `## Owner decisions` entry.
  5. `[?]` The host UI shows the prompt and the cancel control on the signed-in host.
- **Outcome:** the answer is recorded verbatim, and execution continues only after the
  reply.
- **Negative case:** timeout, cancellation or an aborted turn is never consent; an
  unanswered question blocks the decision; a stale pending marker is cleared when the
  owning session resumes or sends a new prompt.
- **Postconditions:** the plan holds the owner's quoted answer; no question is answered
  on the owner's behalf.
- **Last verified:** draft 2026-12-26 against commit `ffb53762` — pending observation.

## WF-HOST-004 — Executing a plan through its stage gates

- **Entry:** the `executing-plans` skill (`/planning:executing-plans <plan>` on Claude
  Code and bare `/executing-plans` on Antigravity and Grok; invoke the skill by name on
  OpenCode and Pi).
- **Preconditions:** an approved plan; a git worktree on a working branch; Preflight
  green.
- **Steps:**
  1. Run Preflight and start the owned run with
     `python3 <planning-plugin>/skills/executing-plans/scripts/plan-state.py init --repo <repo> --expected-revision 0 --operation-id <id>`.
  2. Run ready tasks Red-Green, committing each green task and flipping its plan status.
  3. Run each stage gate: stage-scope checks, independent review, and a fresh demo at the
     final gate.
  4. On a failed gate, spend at most the recorded fix round and re-run only what failed.
  5. Finish with close-out evidence and hand off or merge only under its owner decision.
- **Outcome:** every task and stage gate holds; the plan records commits and evidence.
- **Negative case:** a failed Preflight stops before Stage 1; a RED test is cleared before
  implementation; an exhausted Red-Green budget stops; a fix that breaks working
  behavior is removed whole.
- **Postconditions:** the plan's statuses and run state record the completed work; the
  state snapshot is retained as terminal evidence.
- **Last verified:** draft 2026-12-26 against commit `ffb53762` — pending observation.

## WF-HOST-005 — Showing progress in the host's UI

- **Entry:** the host's progress display loaded from
  `python3 <planning-plugin>/skills/executing-plans/scripts/plan-progress.py --json`:
  Claude Code band or `/planning:statusline`, Codex **Plan progress** in `/statusline`,
  Grok `/planning:statusline install`, OpenCode TUI plugin entry and `/plan-view`, Pi
  widget and `/plan-view`, and Antigravity's
  `python3 <planning-plugin>/scripts/statusline-install.py --install`.
- **Preconditions:** a run state file exists for the project or plan in flight.
- **Steps:**
  1. Install the host's opt-in display where required: Antigravity
     `python3 <planning-plugin>/scripts/statusline-install.py --preview` then
     `python3 <planning-plugin>/scripts/statusline-install.py --install`; use `--chain`
     only to keep an existing custom status line and `--remove` to clear it.
  2. Open the whole plan beside the chat, on demand:
     - Claude Code: `/plan-view` opens a pane.
     - OpenCode: `/plan-view` in an open session, or a click on `[ Plan ]` at the end of the
       bar's first row, opens a panel and leaves the keyboard in
       the prompt; `Ctrl+X` then `→` gives the panel the keyboard to scroll, and `q` there,
       `/plan-view` again or a second click closes it. Under 108 columns it fills the screen, with the keyboard, and `q` closes it.
     - Pi: `/plan-view`, or in fullscreen mode a click on `[ Plan ]` at the end of the bar's
       first row, opens a pane and leaves the keyboard in the editor;
       `/plan-view focus` gives the pane the keyboard, Esc gives it back, and `q` in the
       pane, `/plan-view` again or a second click closes it. Under 100 columns it is a centred overlay that
       has the keyboard until Esc closes it.
     - Codex: `Ctrl+X` then `t`, down to `plan-view.md`, Enter opens the file in the
       sidebar. The run's first report links it; asked to show the plan, Codex opens it as
       a snapshot, which `Ctrl+X` then `s`, then Enter makes live.
     - Antigravity has no pane:
       `python3 <planning-plugin>/scripts/plan-view.py --cwd <repo>` prints the plan.
  3. Watch stage, task, progress bar and tail markers update from the shared core
     renderer. `[?]` Confirm the visual row and colours in the signed-in host UI.
- **Outcome:** the host shows the current plan, stage, task and status, preserving any
  existing footer or unrelated status-line entries. An open plan view lists each stage with
  its gate count and each task with its mark, and shows a ticked task within 5 seconds; in
  Codex only while **Plan progress** is the status line. The bar's filled cells have the
  host's own colour (`docs/configuration.md`); every other colour is the same on every host.
- **Negative case:** with no plan in flight, OpenCode's panel reads `No plan in flight`,
  Codex's file reads `No plan in flight.`, and Pi opens no pane and says
  `no plan in flight`; on OpenCode's home screen `/plan-view` opens nothing and says
  `Open a session to see the plan view`. Pi in regular mode, an OpenCode with no session
  panels, and a bar narrower than 24 columns draw no `[ Plan ]` button. A missing or malformed state file and a stale or
  foreign sample produce no bar or `unknown`, never an invented figure; a duplicate status-line installer
  or an already configured custom line is refused unless `--chain` is given; removal
  keeps unrelated settings and later user edits.
- **Postconditions:** only the expected status-line key (or widget) is added; removing
  it restores or preserves the previous configuration.
- **Last verified:** draft 2026-12-26 against commit `ffb53762` — pending observation.

## WF-HOST-006 — Reviewing work and evaluating the outcome

- **Entry:** the execution review dispatch to `code-reviewer` and the final-gate demo
  dispatch to a fresh evaluator; on Antigravity and Pi through the host's dispatch tool.
- **Preconditions:** a committed stage diff or a completed final gate.
- **Steps:**
  1. Dispatch a fresh `code-reviewer` with the diff range, goal and task list; the
     reviewer reads only its brief and read-only tools.
  2. Triage Critical and Important findings against the project; run at most one fix
     round and re-check only the affected work.
  3. At the final gate, a fresh demo agent uses the built product as a user would and
     reports every outcome as holds, does not hold, or not shown here.
  4. Record any not-shown outcome in the report and carry it to close-out.
- **Outcome:** the stage or plan has independent review findings resolved and an honest
  outcome report.
- **Negative case:** a reviewer that cannot write or execute is rejected by the read-only
  role; a demo the session cannot perform is disclosed as not shown here, never replaced
  by reading code; a missing reviewer stops the run instead of self-review.
- **Postconditions:** the gate report names the reviewer, scope, fix round and demo
  result.
- **Last verified:** draft 2026-12-26 against commit `ffb53762` — pending observation.

## WF-HOST-007 — Recovering after compaction or across a handoff

- **Entry:** automatic compaction recovery (host hook or extension marker) or the manual
  fallback `python3 <planning-plugin>/skills/executing-plans/scripts/run-card.py --root <repo>`;
  cross-session continuation through `handoff-envelope.py` (`checkpoint`, `verify`,
  `accept`) and `--adopt-handoff <id>`.
- **Preconditions:** an owned run in flight; for automatic continuation the hook or
  extension is trusted/opted in; for a supervised handoff a supervisor supplies
  `$PLANNING_SUPERVISOR_ID_CMD`.
- **Steps:**
  1. After a real compaction boundary, the host adapter injects the verified run card
     once for the bound top-level session; Pi's `session_compact` arms the next context,
     Antigravity's `PreInvocation` fires on an explicit boundary, and Claude Code, Codex
     and OpenCode use their native compaction triggers.
  2. When no boundary signal exists, run `run-card.py --root <repo>` manually or read the
     last `RESUME HERE` block in the plan.
  3. For a handoff, `handoff-envelope.py checkpoint --root <repo> --handoff-id <id> --plan <plan> --next <locator> --reason <text> --notes <file>`,
     then `verify`, then one-shot `accept`; the successor resumes the named task.
  4. For manual context checks use `context-usage.py --limit <n>`.
- **Outcome:** the next session or the same session gets its plan, stage, task and
  fallback path back; a handoff successor resumes at the right task with one owner.
- **Negative case:** foreign, held, stale, ambiguous or wrong-branch state gets no card
  and no acceptance; a replay or second acceptance is refused; an interrupted claim
  publishes no outcome; without a supervisor the manual fallback still works; live hook
  delivery remains `[?]` until observed.
- **Postconditions:** the run keeps its existing id and ownership; no state pointer is
  copied to another root.
- **Last verified:** draft 2026-12-26 against commit `ffb53762` — pending observation.

## WF-HOST-008 — Migrating a plan from an earlier format

- **Entry:** the `migrating-plans` skill and
  `python3 <planning-plugin>/skills/migrating-plans/scripts/plan-migrate.py inspect --json --repo <repo> <plan>`.
- **Preconditions:** an existing plan written by an earlier version, a clean recorded
  snapshot path, and no conflicting active run.
- **Steps:**
  1. Inspect the plan (a master reads its linked sub-plans) and read the action per
     row: skip, in-place, regenerate, ask or refuse.
  2. Ask one batched owner round for `unknown_stages`, `confirm_stages` or open owner
     decisions; quote each answer with its date.
  3. Run `plan-migrate.py snapshot <plan>` before any rewrite.
  4. Rewrite in place or regenerate the plan, then run
     `plan-migrate.py verify <plan> --before <snapshot>` (or `--regenerated`).
  5. Record the migrated line and keep the snapshot beside the plan.
- **Outcome:** the plan is in the current format with finished work and history
  preserved, and `verify` exits 0.
- **Negative case:** an active run, legacy run state or missing register link returns
  `refuse` before any write; an unreadable structure exits 3; a stale or missing snapshot
  is exit 2; an unanswered owner question is not invented and no write follows.
- **Postconditions:** the original plan is snapshotted and only the plan is changed.
- **Last verified:** draft 2026-12-26 against commit `ffb53762` — pending observation.

## WF-HOST-009 — Removing, disabling and coexisting with other integrations

- **Entry:** host disable/remove commands (`agy plugin disable planning`,
  `agy plugin enable planning`; `scripts/statusline-install.py --remove` if the status line
  was installed, then `agy plugin uninstall planning`;
  `pi remove git:github.com/sureserverman/remote-agents`), the shared local design fixture at
  `planning/docs/workflows/fixtures/local-design-pack`, and
  `python3 <planning-plugin>/scripts/design-intake.py --source planning/docs/workflows/fixtures/local-design-pack --dest <new-pack> --json`.
- **Preconditions:** an installed package; for design intake, a new destination path
  that does not exist.
- **Steps:**
  1. Disable or remove the package with the host command, keeping the project's existing
     records and unrelated settings.
  2. Check the package is gone or disabled and that other integrations still load;
     `python3 planning/scripts/host-status.py --host <host> --expect planning@staged-planning --forbid <other>`.
  3. For a design handoff, import the shared fixture with
     `design-intake.py --source <pack> --dest <new-pack> --json`; the import copies
     read-only files and records snapshot hashes with `connector: null`.
  4. Inspect for an available connector with
     `python3 <planning-plugin>/scripts/design-intake.py --probe-connector --json`;
     report what the installed surface exposes and do not assume a connector exists.
     Generic MCP support is not a design connector and Claude Design access is not
     claimed.
- **Outcome:** removing the plugin leaves other integrations untouched; disabling keeps
  existing records; a local design pack imports into the same format; the connector probe
  reports its observation without assuming or inventing a connector.
- **Negative case:** an existing destination, symlink, missing declared asset, denied
  read or mismatched snapshot refuses the import with no partial destination; a second
  installed copy is reported as a duplicate; an absent CLI or connector reports that fact
  and leaves only local intake; project trust is not assumed.
- **Postconditions:** no copied credentials, no overwritten packs, no shadowed user
  commands or settings.
- **Last verified:** draft 2026-12-26 against commit `ffb53762` — pending observation.
