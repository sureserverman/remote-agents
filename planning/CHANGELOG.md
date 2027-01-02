# Changelog

## 7.8.1 — 2027-01-02

- **Grok Remote Control says that a phone needs Grok open on this computer.** The switch read "on" while no Grok
  was running, and then no phone can reach this computer or ask to pair. The switch's page and the answer "No phone
  asks to pair now" say so, in the bot and the console.

## 7.8.0 — 2027-01-01

- **Antigravity 1.6.7 works again.** Antigravity replaces itself, and on 2026-12-31 it became 1.6.7, which 7.7.0
  cannot read: the Trust button did nothing, permission cards and questions were not known, no `/` command was sent,
  and a session in Auto mode never took a message. No key was sent to a screen that was not known.
- **An Antigravity session rolls over with a note**, as the other five agents do. Under "Ask" it asks before it
  writes the note, and the rollover waits for your answer.
- **A rollover that meets a usage limit:**
  - does not type its message a second time when the service died in the middle of typing it;
  - goes on naming the limit that still holds, when a shorter one was seen in between;
  - holds once more when the agent stops with no reset named after a dated limit has ended;
  - counts its 24 hours from its own turn when it is queued behind another session's request.
- **Planning plugin: "hand this over when Stage 1 is green", typed in chat, is taken at the next gate.** The run no
  longer looks for a request file that nobody wrote.
- **Planning plugin: CI runs on a pull request and on a manual run.** Before a release tag the plan starts that run
  once, waits for it and cites it. A merge, push or tag of a commit that has passed waits for no other. Your own
  workflow files are not changed.
- `planning/scripts/switch-install-address.sh` brings Claude, Codex and Grok to the new version in whatever order
  they are moved, and fails by name when one does not get there. It could leave one on the old version and report
  success.
- This repository's own CI no longer starts on a push to `main` or on a tag.

## 7.7.0 — 2027-01-01

- **An answer reaches the Claude helper agent that asked.** With two helpers asking, a press on the first one's
  question was dropped when the second one asked.
- **A helper's question that the bot cannot show with its buttons no longer holds the helper for 30 seconds.** The
  pane asks after 3 seconds, and the notice says to open the pane.
- **The console's answer form keeps what you typed** when you leave the field. "Review answers" names a question
  that has no answer yet, and a kept answer is shown on its field.
- **Down pages through a question that is taller than the list** before it goes to the next row.
- **An open session page in the console shows a new question by itself.** Its sentences name F5, the key that
  refreshes. A wait that is known only from the pane's title says "Waiting for your answer", no longer "Approval
  requested": the title does not say which of the two it is.
- **The bot's question pages lose less.** An option too long for its button stands in the message. A read that
  fails keeps your answers and says so. A long review is cut to one message, and each cut is marked. A question
  that no page can answer names the pane. An answer that is too long shows the question again.
- A message that waits for a permission change says that it goes out when the change ends.
- **Approve or refuse a phone that asks Grok to pair**, from the bot and from the console's Settings. Compare the
  code first: an approved phone can control this computer. The code is shown once. This was tried against a
  recording of Grok's panel, not yet with a real phone.
- **Grok's Remote Control switch is built for macOS too.** It was tried there with a stand-in, not with a real
  Grok. A temporary Grok that a killed service left running is ended at the next start.
- **`doctor` is not healthy when an agent in use cannot be found.** In use means a live session, a schedule that is
  not paused, or a rollover under way. `missing_agents` names it. It also looks where the running service looks.
  A monitor can turn red for an agent you removed while its schedule stays: delete or pause the schedule. The exit
  status is still 0; read `healthy`.
- **OpenCode's memory cap leaves your sessions' own panes alone.** A pane opened after the shared server was able
  to be taken for the place the server came from, and its session moved under the server's limit.
- The planning plugin is unchanged; its number follows the service's.

## 7.6.0 — 2027-01-01

- **A message to a Codex session waits for the session's permissions.** Codex's daemon forgets them when it
  restarts, and the service sets them again within seconds. Before, a message sent in between ran on Codex's own
  configuration. It now waits up to 15 seconds. After that nothing is sent, and the bot says "this session's
  permissions are not back yet. Send it again", also when no daemon runs. A message that was already queued
  is kept and goes later.
- A session just started, and one whose page says "its conversation is not proven", are still sent to without
  that wait. Such a message can run on Codex's own configuration.
- **`/fork` and `/side` work in a Codex session that this service started.** In a session whose mode an earlier
  version set, pick its mode once more first. A rollover's new session that was given a folder outside its project
  cannot use them until the rollover ends.
- **Picking the mode that a Codex session's page already shows sets it again** and says "applied again". Use it
  after you changed the mode by hand in the pane.
- **A conversation that Codex's daemon has loaded says so in the project's history**, before you resume it: it
  may be open in another pane. Resumed, both panes run with this session's permissions.
- After a restart of tmux, a Codex session whose pane had shown its conversation comes back in that one, also
  where a `codex` you started by hand ran in the same folder. Where a pane may have moved on, nothing is typed
  into it and the notice says so.
- With two Codex sessions in one folder, a conversation that one left and the other opens later now belongs to the
  other, so Interrupt, Allow and Deny reach it.
- **Compact and a message no longer meet on the bot.** One waits for the other, so Compact does not end the turn
  that a message just started. Compact pressed in the console is not covered. A Codex session whose helper
  agent still works now answers that it is busy.
- The planning plugin is unchanged; its number follows the service's.

## 7.5.0 — 2027-01-01

- **A Claude session's page says when it was last active:** "Active 4 s ago", on the bot and in the console,
  while it works or is paused. It is off until you set `[telemetry] port` in the config and restart the
  service. Then the service hears what the Claude sessions you launch from that moment export about
  themselves, on this computer only. It keeps the last event's name and time, a tool's name, and sums of
  tokens and cost, and never a prompt or an answer.
- With it on, the page also names a tool that Claude's hook did not, and "Used:" takes Claude's exported
  figures, which count its own small requests too.
- **Do not set the port where people you do not trust have an account on this computer.** While the service is
  stopped, another user's program could take the port and hear what running sessions send. The runbook says
  more.
- `remote-agents doctor` has a `telemetry` line. It names a port that another program holds.
- If you already send Claude's events to a collector of your own, nothing changes for you.
- **Before you go back below 7.5.0, take the `[telemetry]` table out of the config file.** Older versions refuse
  a file that has it.
- Two other ways into Claude were measured and are not built: its background sessions (`claude --bg`) and a
  channel of our own. The reasons are in `docs/`.
- The planning plugin is unchanged; its number follows the service's.

## 7.4.0 — 2027-01-01

- **A session's page says what the session used so far**, on the bot and in the console: "Used: 412k in,
  38k out · $1.84". Claude, Codex, OpenCode and Pi have it, each with its own figures and its helper
  agents counted in. Codex states no cost. Claude's cost has a `~`: it is Claude's own estimate, which on a
  subscription nobody is billed. Grok and Antigravity state neither, and have no line.
- **"Last answer" on the bot**, behind `⋯ More`, sends what Codex or OpenCode last answered. It is read when
  you press and kept nowhere on this computer. A long one is cut, and its end is kept. For Claude, Grok, Pi
  and Antigravity you get the pane's screen, and the message says so.
- The console's page shows how full the context is for every agent that tells it, as the bot's page does.
- **Inspect** attaches a screen full of `<`, `&` or quotes as a file. Before, Telegram refused the message.
- A session whose launch failed shows no figures. Before, its page could show the context of another session
  in the same folder.
- **After the upgrade run `remote-agents install-agent-hooks --provider pi`**, where you use Pi, and start
  running Pi sessions again. Until then their pages do not say what they used.
- The planning plugin is unchanged; its number follows the service's.

## 7.3.0 — 2027-01-01

- **A session's page says what its agent is doing now**, on the bot and in the console: "Now: running
  `make test` (12 s)", "Now: editing service.py (3 s)" or "Now: a helper agent (2 m)". Claude, Codex,
  OpenCode, Pi and Antigravity have it; Grok does not yet. The line is there only while a turn runs and
  waits for no answer.
- **Codex also shows how far its plan is**: "Plan: 3 of 7 steps done". Codex offers its model a plan only
  where its `config.toml` has `enabled = true` under `[tools.update_plan]`.
- What the line says is kept in one private file for each session, until the step ends; if the agent is
  killed in the middle of one, until the session ends. It is in no notice, no feed and no log. On the bot it goes to Telegram with the page, as a question's command does.
- **After the upgrade run `remote-agents install-agent-hooks` with `--provider claude`, `--provider
  opencode` and `--provider pi`**, each where you use that agent, and start running Claude and Pi sessions
  again. Until then their pages have no such line.
- Claude gets six more hooks, and waits for them at each tool call, about 20 ms before it and as long after
  it, in every Claude session on the computer. Before you go back below 7.3.0, take them out first: the runbook says how.
- The planning plugin is unchanged; its number follows the service's.

## 7.2.0 — 2026-12-31

- **A paused session says so.** When a turn ends while the agent's own shells or helper agents still
  run, the bot and the console say "Paused: 2 shells and 1 helper agent still running", without a
  sound. Claude, Codex, OpenCode, Grok and Antigravity have it; Antigravity gives no count.
- **"Finished" comes once, when nothing runs any more.** Before, a paused Claude session said
  "finished" after two quiet minutes, whatever still ran. A session left on a dev server now stays
  "paused" until its next turn ends with nothing running. Antigravity can still say it too early,
  when a helper agent ends beside a command that runs on.
- A message you left for a paused session is still typed after two quiet minutes.
- **Grok:** while a helper agent's question waits, further reports no longer ring. A question that
  waited behind it rings when its turn comes. A plan that waits for approval on a pane narrower than
  40 columns is told now.
- **Codex:** a question that only the pane's title shows is told also right after one that the daemon
  told.
- A slow look at a Grok pane, or a restart during it, no longer loses another session's notice.
- **After the upgrade run `remote-agents install-agent-hooks --provider opencode`.** Until then an
  OpenCode turn that leaves work running still says "finished".
- The planning plugin is unchanged; its number follows the service's.

## 7.1.0 — 2026-12-31

- **The Telegram bot has a new design.** Each screen, notice and result has one shape, every button
  a mark, and the keyboard is two rows of two. Sessions lists what needs attention first, and
  Settings says what each section holds.
- **Notices carry the agent's own answers.** A question has a button for each option, and one for an
  answer of your own where the agent takes one. A permission request has Always allow where the
  agent offers a lasting grant. A question the notice cannot show whole is answered on the
  session's page, and a permission request that cannot be shown whole in the pane.
- **The session card keeps what is done often.** Rename, Permissions, Remote Control, Compact, the
  rollovers, Fresh session, Interrupt all and Force stop are behind `⋯ More`.
- **New session has one Permissions button** in place of a row for each agent.
- A new optional setting, `[telegram.agent_icons]`, gives each agent a custom emoji.
- The planning plugin is unchanged; its number follows the service's.

## 7.0.0 — 2026-12-30

- **The plugin lives in `sureserverman/remote-agents` now**, in its `planning/` folder. The old
  repo gets no more releases. An installed plugin stays on its old version until you install it
  from the new address; `planning/README.md` § Moving from the old address says how.
- **New install commands**, one set per host:
  - Claude Code: `claude plugin marketplace add sureserverman/remote-agents`, then
    `claude plugin install planning@staged-planning`
  - Codex: `codex plugin marketplace add sureserverman/remote-agents`, then
    `codex plugin add planning@staged-planning`
  - Grok: `grok plugin marketplace add sureserverman/remote-agents`, then
    `grok plugin install planning@remote-agents --trust`. Grok names a marketplace after its
    repo, so the id's second half changes here and on no other host.
  - OpenCode:
    `opencode plugin add 'github:sureserverman/remote-agents#v7.0.0::path:planning/packages/opencode'`
  - Pi: `pi install git:github.com/sureserverman/remote-agents@v7.0.0`
  - Antigravity: `agy plugin install <clone>/planning/plugins/antigravity/planning`
- **The version follows the service's.** One tag, `vX.Y.Z`, releases both, so the number can
  move with no change in the plugin. No `planning--v*` tag is made any more.
- `v7.0.0` is the first tag of that repo with the plugin in it. Pi installs an older one without
  an error and loads no skill.

## 6.2.0 — 2026-12-29

- **A `[ Plan ]` button on the bar, on OpenCode and Pi.** It ends the bar's first row, as on
  Claude Code. A click opens the whole plan beside the chat, you go on typing in the prompt,
  and a second click closes it. In a narrow terminal the plan covers the chat and takes the
  keyboard, as it does from `/plan-view`: `q` closes it. `/plan-view` does the same as before, and either one closes
  what the other opened. A long row is cut to leave the button its place; a bar narrower than
  24 columns has none.
- On Pi the button is there in fullscreen mode, Pi's default. With `--tui-mode regular` the
  terminal keeps the mouse, so no button is drawn. An OpenCode build with no session panels
  has none either.
- **Each host's bar has its own colour**, so several open windows are easy to tell apart:
  Codex cyan, OpenCode orange, Pi violet, Grok grey, Antigravity blue. Claude Code's stays
  green. Only the filled cells change; every other colour means the same on every host.

## 6.1.0 — 2026-12-28

- **The whole plan opens beside the chat on OpenCode, Pi and Codex.** Until now only Claude
  Code had it. Each view lists every plan in flight, then one plan's stages with their gate
  counts and its tasks with their marks, and shows a ticked task within a few seconds. A
  master's sub-plans are listed too; in Pi, pick the master's row to see them. A view opens
  only when you ask. Grok and Antigravity keep the progress bar.
- **OpenCode: `/plan-view`** opens and closes a panel in a session. The prompt keeps the
  keyboard; `Ctrl+X`, then `→` moves it to the panel to scroll. In a terminal narrower than
  108 columns the panel fills the screen and `q` closes it. Measured on OpenCode
  2.6.7; a build with no session panels gets the bar and no command.
- **Pi: `/plan-view` now stays open while you type.** `/plan-view focus` gives the pane the
  keyboard to scroll and to pick a plan, Esc gives it back, and `q` or `/plan-view` again
  closes it. In a terminal narrower than 100 columns it is the centred overlay it was, and
  that now follows the run too.
- **Codex: the plan is a file, `plan-view.md`, in Codex's own sidebar.** A run's first report
  links it; press `Ctrl+X`, then `t`, move down to the file and press Enter. Or ask Codex to
  show the plan. The file follows the run while **Plan progress** is picked in `/statusline`.
  A new tool of the plugin's server, `plan_view`, writes the file on request.
- **Pi installs from Git, at a release.** `pi install
  git:github.com/sureserverman/staged-planning@v6.1.0` gives Pi its own clone, which stays at that
  tag until you install a newer one. The old instruction named a folder of your own clone, so
  Pi ran whatever that folder held. To move over, `pi remove <clone>/packages/pi` first.
- **OpenCode's instructions install a release too:** `opencode plugin add
  'github:sureserverman/staged-planning#v6.1.0::path:packages/opencode'`, in place of a folder
  of your own clone.
- **Codex's status line needs no feature flag** from 0.178.0: the README no longer asks for
  `codex features enable`.

## 6.0.0 — 2026-12-26

- **Two more hosts: Antigravity and Pi.** Both are additive builds from the shared core,
  bringing the delivery to six hosts. Antigravity installs as a local plugin with split
  skill trunks under its measured 24,000-byte load limit, five tool-scoped unpinned
  agents, opt-in hooks and a static plan view where the host exposes no panel. Pi installs
  as a local package with eleven skills under its 51,200-byte/2,000-line read limit, five
  unpinned roles, a progress widget and keyboard-navigable plan view, opt-in continuation
  and extension diagnostics. Both ship read-only local design-pack intake that probes for
  a connector without assuming one.
- **Handoffs and run state cross all six hosts.** Every built writer and reader is covered
  by the cross-host progress and handoff-adoption suites, including same-root and
  destination-aware v2 adoption, held runs, one-shot acceptance, refusal paths and no
  copied state pointers.
- **One offline parity sweep guards release readiness.** `scripts/check-host-parity.py`
  checks the six-host inventory, 78 feature cells, matrix, version mirrors and templates,
  skill/role routes, measured budgets and built trees (`--committed` runs in the existing
  Linux CI job). `scripts/probes/host-coexistence.py` runs a model-free joint lifecycle in
  one isolated HOME and git project: collision reporting, both installs, 0/2–1/2–2/2
  progress from each installed tree, upgrade/reload, removal in both orders, preserved
  preferences and cleanup.
- **User guides, workflow drafts and configuration.** The root and host READMEs document
  the shortest tested setup path, upgrade, pinning, disablement, removal, fallbacks and
  IDE/headless differences. `docs/configuration.md` covers host trust, coexistence and 5.x
  compatibility; `docs/workflows/` captures nine pending-observation workflow drafts and a
  shared synthetic local design fixture.
- **Known limits.** On Pi 1.11.0, one signed-in run took a two-stage plan to its finish:
  parallel workers, review and repair, continuation, automatic compaction with the recovery
  card, and a handoff to a new session. It needed a resumed session to finish, and a
  stand-in took the supervisor's place. On Antigravity 1.6.4 the same steps were seen across
  two runs, not in one. A signed-in run with a Gemini model showed planning, parallel
  workers, continuation and the recovery card. A run with a non-Google model, started from a
  finished plan, showed review and repair, a handoff and a finish, again in a resumed
  session and with a stand-in for the supervisor. Cancelling a running worker was not tried
  with a model there. The standalone
  Antigravity IDE window and a real connected design connector remain unverified; local
  design-pack import works without one. Antigravity's interactive band/pane parity is lost
  on 1.6.4, and duplicate skill names are only surfaced by plugin listings there. A Pi
  same-named skill collision is won by the first listed package.

## 5.7.0 — 2026-12-25

- **Running a plan no longer keeps records about itself.** Removed: the record audit
  (`plan-flip-audit.py`), claim proofs (`prove-claim.py` and the claim-verifier agent), the
  stage worksheets (`stage-brief.py`), the review and evaluation ledgers, and the three hooks
  that watched commits, proofs and agent launches. Much of the repair work in past runs went
  into these and not into the project.
- **Only a problem in the project itself earns a fix round, and a gate has one.** After it the
  work is cut back to what works. An Outcome is never cut, and nothing Critical is left,
  without the owner.
- **A fix that breaks something that worked comes out whole.** One different, smaller fix may
  follow. If that breaks something too, it comes out as well, and the run stops and says so.
- **A check that is itself wrong is corrected once, then dropped and named in the report.**
- **A bug is fixed where it was found.** The project-wide sweep for similar ones is gone; those
  go to the backlog.
- **`Rule spent-rounds` and `Rule outside-defect` answers in older plans no longer count**, and
  planning no longer asks for them. Plans written for earlier versions still run; their extra
  fields and `proof/` files are ignored.
- **Known limit.** Nothing checks by script any more that a ticked task was really done. That
  rests on the project's own tests, the code review and the try-out of the real product.

## 5.6.1 — 2026-12-25

- **A run no longer stops because its Preflight output was not committed.** The record audit
  still names each such box (finding 3), as advice. Finding 1 no longer counts Preflight boxes,
  so they cannot stop the run that way either. Where a repo ignores `evidence/`, the file stays
  on disk; nothing asks for a forced add.
- **The OpenCode package is ready for npm, and not published yet.** `scripts/pack-opencode.sh`
  builds it from committed sources and prints the publish commands; it publishes nothing. The
  package names its author and repository, and its README says where `opencode.json` lives.
- **The handoff protocol says that version 1's `ready` and `accept` do not check for a held run.**

## 5.6.0 — 2026-12-25

- **The checking loop of 5.5.0 is gone.** The attack on each check, the case sheets, the forced
  rethink before a fix round, and the `Decides:` and `Cases:` lines are removed.
  Every fix brought a new search for breaks, so stages went on for up to nine rounds after
  they worked. A plan written for 5.5.0 still runs; its extra lines and files are ignored.
- **A gate gets one fix round, not two.** After it, the plan's `spent-rounds` answer decides: cut
  the promise back to what works, or stop and ask. An Outcome is never cut without the
  owner's words. A plan can still set its own number.
- **Tasks the owner did not ask for are a question of their own** before a plan is presented.
  One they do not accept leaves the plan.
- **A project is no longer told to build a battery of deliberate breakages.** `Proof: required`
  still proves the claims a plan marks.
- **A run cannot finish on a plan with no closing line.** `plan-state.py finish` refuses it, and
  one that closes over a check that never ran and nobody accepted. It prints the line to write.
- **After the last sub-plan the run goes on to the master's own close-out.** The boundary check,
  the run card and `finish` say so. The continue hook sends a turn back that ends before it: on
  by default on OpenCode, where it is switched on elsewhere.
- **A check only a person can do no longer holds a run.** It is marked `[~]` with
  `*(person-check: <who does what>)*`, the next stage opens, and close-out lists it. Planning
  asks once what close-out does about it (`Rule person-check`, the fifth standing question).
- **The record audit names a ticked gate box whose own words say the check did not run**
  ("deferred to Stage 6"). Advisory.
- **Known limits.** A master closed on another branch, or by a squash merge the checkout does not
  have, reads as open there. A sub-plan that lists itself under `Depends on` is named as one
  that can start. `finish` does not check that every task and gate box is ticked. A review
  described as "Stages 1-2" counts for neither stage: describe each stage's review by its own
  number. On Codex, Grok and OpenCode this ran through the shipped scripts and hooks, not in a
  live session.

## 5.5.0 — 2026-12-23

- **A check is made from its rule, not from one example.** A new plan's task that builds a
  check states what it decides, from which evidence, what it cannot tell (`Decides:`) and what
  may vary (`Cases:`). `validate-gate-checks.py --authoring` refuses a new Standard or Light
  plan without them. A task that builds none says so. Old plans are not failed.
- **Each stage has a sheet.** `stage-brief.py checks` writes `proof/<plan>/stage-<N>/checks.md`,
  one line per combination of the cases. A stage starts when each line says what the rule
  gives, and closes when each names the test that runs it. An old plan gets the parts to fill.
- **Another agent tries to break each check** before the next stage builds on it, at every
  review tier. `stage-brief.py attack` writes its brief and reads its report. A break stays
  open until the same agent has tried it again on the fix. One attack took 58,000 to 138,000
  tokens in our runs. A stage that builds no check owes none.
- **A failure that comes back needs a rethink.** `begin-round` now has to name what the round
  is to fix (`failed`); a call without it is refused and says what to add. When a named failure
  returns, or two rounds are spent, the next round waits until `strategy-review` records the
  shared assumption and the new method.
- **Three readers ask by one rule**: `plan-state.py`, the record audit (finding 17) and the
  commit check. **An old plan in progress**: a stage with work on it and no `Stage N green`
  commit now owes its sheet and attack before the run moves on. One with that commit is named
  and not refused.
- **The record audit sees more.** A gate review that came after the green commit (finding 12), a commit
  whose date was moved (13), code changed after a green (14), gate evidence from another tree
  (15) and a dispatched task with no red run on record (16). `--dispatch-check` compares the
  trailers with the dispatch log.
- **Known limits.** A `Stage N green` committed while the attack is owed is reported by the
  commit check, not undone, and excuses the stage once the run is past it. Fix rounds count per run and per
  gate id: a new run starts from zero, and `init` says so when it replaces the earlier one.
  An attack report is read as it stands: a verdict changed by hand is not noticed, and a retry
  is taken on the report's word.
  Codex's log holds no dispatches, so who ran an attack reads NOT CHECKED there.

## 5.4.0 — 2026-12-22

- **A run hands off before its host compacts.** The context check compared a run with half
  of the model's window. No host compacts there, so long runs lost detail to a compaction
  first. `context-usage.py` now measures against `limit`, the point where the host compacts,
  and says where it read it (`limit_source`). `--limit N` sets it by hand.
  - Claude Code: hands off above 80% of the limit, or when the next stage would pass 90%.
  - Codex: the same two numbers, against Codex's own compaction point.
  - OpenCode: above 60%, or when the next stage would pass 90%. Its `compaction` settings
    are followed.
  - Grok still hands off above half of the window, until its runs are measured. Only a
    session's first stage may run on to 80%.
- **After a compaction the run knows its place.** On Claude Code, Codex and OpenCode the
  session gets the run card by itself: the plan, the stage and task, and the calls that
  phase uses. It is the card of the run the session drives. On Claude Code and Codex a
  session that drives none gets the one of its own folder. `run-card.py` prints it on any host.
- **OpenCode: the `executing-plans` skill loads whole.** OpenCode cuts the middle out of a
  skill over 51,200 bytes, so every run missed the task loop and the stage gate. The skill
  now fits, and a check fails if it grows past the limit again.
- **OpenCode: the reviewer and the architecture researcher read with git, and only read.**
  `git -C <path>` and other plain reads were refused. They now run. A redirect or an option that writes a file, which the
  old rules let through, is refused.
- **OpenCode: a run that ends its turn early is continued by default.** Start the server
  with `OPENCODE_PLAN_CONTINUE=0` to turn that off; it was off before.
- **Codex: a role follows its tier, not a model name.** `install-agents.py --install` puts
  each planning role on the newest model of its tier that your account lists. It replaces
  roles an earlier release installed and never one you edited. Run it again after updating.
- **Codex: agents start with only their brief**, and no more are started at once than Codex
  allows. Preflight says what the sandbox refuses and whether the hooks run
  (`host-check.py`).
- **A leftover run no longer blocks the next one.** `init` starts over a run that is
  finished or cancelled, or whose handoff a successor accepted; after a failed handoff only
  another plan may start. `plan-state.py release` clears another leftover and keeps a copy. A refusal names the command to run.
- **A handoff whose envelope is gone answers `resume-held`** instead of failing.
- **The dispatch log follows a run into its worktree**, on Claude Code and Codex, so a
  review is credited to the run that asked for it.

## 5.3.0 — 2026-12-21

- **The progress bar looks the same on every host.** OpenCode and Codex each drew their
  own version of it. They now draw the rows Claude Code's status line shows: a sub-plan
  sits under its master with a tree glyph, the names share one column, every bar is 20
  cells, and the colours are the same. Grok already drew these rows.
  - OpenCode: the bar no longer stretches to the width of the screen. A row longer than
    the screen is cut and ends with `…`.
  - Codex: the bar now needs codex-cli 0.178.0 or later (it was 0.177.1). An older Codex
    shows one line saying so.
  - `plan-progress.py --json` gives each plan's whole line as `line_spans`, for a front
    end that cannot print colour codes.
- **OpenCode 2.6.4: the context check works again.** `context-usage.py` looked for
  OpenCode's model list under the name 2.5.1 used. OpenCode 2.6.4 stores it under a new
  name, so every check answered `unknown` and no run ever handed off, however full its
  context was. The check now reads the list under any version's name, newest first.
- **Codex: the review roles move to `gpt-6.1-terra`.** Codex retires `gpt-5.6-terra` on
  2026-12-23, and every `planning:` role named it. The role files now name
  `gpt-6.1-terra`, at medium effort as before. `install-agents.py` never replaces a role
  that is already installed, so after updating, delete `planning-*.toml` in
  `$CODEX_HOME/agents` (`~/.codex/agents` when unset) and run
  `install-agents.py --install` again.

## 5.2.2 — 2026-12-21

- **A sub-plan running in another repo keeps its master on the progress bar.** The bar
  looked for plans only in the current repo's records home. A master plan kept in another
  repo's records home was never found, so its sub-plan was drawn alone. The bar now also
  follows the sub-plan's `Master:` link and draws that master above it, unless the master
  is completed or abandoned. This applies on every host.

## 5.2.1 — 2026-12-20

- **`migrating-plans`: a run you cancelled no longer blocks a migration.** `inspect --repo`
  refused every run that was not `complete`, so a run stopped with `plan-state.py
  set-blocker` (`cancelled: true`) still refused, while the message said "finish or stop
  it". A cancelled run resumes only on a fresh `authorize`, so it is now reported `stopped`
  and the migration goes ahead. A run only waiting on you, not cancelled, still refuses.
  The skill says how to stop a run.

## 5.2.0 — 2026-12-20

- **New skill: `migrating-plans`.** It brings a plan written by an earlier version of this
  plugin to the current format and keeps the work already done. One run takes one master
  and its unfinished sub-plans, or one plan. A partly executed plan is rewritten in place; a
  never-started one is planned again at the same path through `planning-projects`.
  `plan-migrate.py inspect` reports each file's state, action and gaps; `snapshot` copies a
  file to `.pre-migrate/<name>.orig` before any write; `verify` refuses a rewrite that
  drops, un-ticks, moves or edits done work, or ticks work without the owner's quoted answer,
  and holds the open part to today's rules. A run in flight, or a legacy run state, stops
  the migration before any write.
- **OpenCode: the progress bar has its own full-width line, directly above the prompt**
  (the `session.composer.top` slot), and stretches to that width. It no longer shares the
  footer row. It does not show on the home screen, which has no such slot.
- **Bars count terminal cells, not characters.** Chinese, Japanese and Korean characters
  and most emoji take two cells; the OpenCode line, the Claude Code band and the plan pane
  now measure them so, and a plan name full of them no longer pushes the counts off the
  line.

## 5.1.0 — 2026-12-20

- **The `RESUME HERE` block is written only by `handoff-envelope.py checkpoint`.** It puts
  one field per line, last in the plan the run is on, and reads it back. Every host's docs
  now tell the session to run it instead of writing the block by hand.
- **`ready` publishes only a handoff its successor would accept.** It checks the block the
  same way `accept` does, so a wrong id, folder, branch or plan stops the predecessor, not
  the successor.
- **A refused `accept` publishes its refusal** (`failed`, with the code), so a supervisor
  stops waiting at once instead of timing out.
- **A same-root stage successor that only resumed the run is accepted.** `accept` used to
  require the run to name the handoff's next task, which resuming never sets; it now holds
  the run to that task only once the successor has moved it.
- **The session stops every background task before a handoff and at close-out.** The old
  `running:` exception is gone.
- **OpenCode carries the supervised handoff, as Claude Code, Codex and Grok do.**
  `handoff-envelope.py` ships in the OpenCode package; its context check stops on the
  owner's rollover request and before a sub-plan that runs in another repository; its docs
  carry the handoff and adoption steps.
- **OpenCode can keep a plan run going after an early end of turn.** Opt in with
  `OPENCODE_PLAN_CONTINUE=1`: the package's `experimental.idle` hook continues an in-flight
  run, bounded and fail-open, like Codex's and Grok's opt-in hooks.

## 5.0.0 — 2026-12-17

- **The commit check is a plugin hook; nothing goes into your projects any more.** It used
  to be a git hook written into each repo, and that hook named one copy of the plugin by its
  full path, so an update that removed the copy switched the gate off in that repo. It now
  runs after each shell command, from the copy your tool has loaded, on all four hosts.
- **It is on wherever a plan is in flight, with no opt-in.** The rules are the same: a
  commit of a task marked `Proof: required` needs a valid proof, and a closed stage needs
  its reports. With no plan in flight it stays silent, except for a `Stage N green` commit.
- **It reports a commit instead of refusing it.** It runs after the command, so the commit
  exists; the agent is told what is missing and fixes it. Proof added by a later commit
  counts, so nothing pushed has to be rewritten. The record audit at each stage gate still
  fails the gate on a missing proof.
- **`proof-hooks-install.py` is gone. Remove the old git hook from each repo you opted in:**
  `head -2 .git/hooks/reference-transaction`, and if the second line starts
  `# planning commit gate — installed by`, `rm .git/hooks/reference-transaction`. Left in
  place it lets every commit through and says the gate is OFF each time.
- **`proof-guard` keeps one rule:** no commit while `prove-claim.py` has, or may have left,
  the code broken. It no longer stops commands that name `hooksPath` or `.git/hooks`.
- **Codex asks you to review the hooks again** after this update (`/hooks`): one is new.

## 4.0.0 — 2026-12-17

- **The OpenCode build is an OpenCode 2 plugin.** Name the package's folder in the
  `plugins` array of `opencode.json`; that one entry loads the skills, agents, commands and
  the progress bar. The entry is a plain `{ id, setup }` with no dependencies, and it
  registers everything through OpenCode 2's transforms. Agents carry a `permissions` list
  and no model, and a user's own agent, skill or command of the same name is kept. On
  OpenCode 1, stay on 3.1.1: this build does not load there.
- **The commit guard denies through OpenCode's permission hook.** A `shell` command the
  plan gate refuses is denied, and the agent sees the gate's reason. The dispatch log
  follows the `subagent` tool, and it takes a subagent's stop from the child session's
  own end, because OpenCode 2 runs every subagent in the background.
- **The OpenCode context reader reads OpenCode 2's session store.** A long run hands off
  when its context is more than half full, as on the other hosts. A store holding only
  version 1's tables reads `unknown` and says so.
- **The OpenCode skills and agents use OpenCode 2's tool names**: `shell` for `bash`,
  `subagent` for `task`, and an agent's `permissions` list.
- **The OpenCode install check and clean-machine run speak OpenCode 2.** They install by
  `plugins` and read OpenCode's lists from a private server. They carry the login as
  OpenCode 2 stores it: only the model's provider's `credential` rows, copied into the
  throwaway store and removed with it. `host-status.py` reads a `plugins` entry too.
- **Grok Build is the fourth host, and the Cursor build is gone.** `plugins/grok/planning`
  installs with `grok plugin marketplace add sureserverman/staged-planning` and
  `grok plugin install planning --trust`. It uses Grok's tool names, its hooks answer
  Grok's payloads, its agents carry no model and run on the session's model, and
  `/planning:statusline install` puts the bar in Grok's status row, which also gives the
  gate's context check its figure. Trust each project folder (`/hooks-trust`): Grok holds
  plugin hooks back until you do. Cursor Agent became Grok Build, so the Cursor build
  ended at 3.1.1. If you installed it, remove the copy:
  `rm -rf ~/.cursor/plugins/local/planning`. Grok 2.0.15 does not load a plugin from that
  folder (measured with the 3.1.1 copy in place), so the old copy does nothing there.
  If `/statusline` wired the bar into Cursor's own status line, run the old copy's
  `statusline-install.py --remove` first: `~/.cursor/cli-config.json` names a script in it.
  If that copy's `hooks-install.py --install --repo` put the commit gate in a project,
  the gate is OFF once the copy is gone, and git says so on each commit. Run
  `proof-hooks-install.py --install --repo <repo>` from another build once per project:
  it now takes over the old hook, which it used to refuse as someone else's.
- **The install check, the clean-machine run and `host-status.py` take `grok`.**
  `host-install-check.py --host grok --isolated` installs the build into a throwaway home
  and compares Grok's lists with it, with no model and no login. `check-agent-pins.py`
  reads the built Grok and OpenCode agents, so a pin a rewrite missed is caught.
- **The Grok bar survives an upgrade.** `grok plugin install` rewrites `config.toml`, and
  the row 3.x wrote came back as a multi-line string that `/planning:statusline install`
  refused to edit. It now repairs or removes its own row in that form; another command in
  that form is still left alone.

## 3.1.1 — 2026-12-14

- **A master plan's handoff note no longer blocks the next sub-plan.** A closed register
  entry with a bulleted handoff note under its `**Gate:**` list read as an unfinished
  gate, so `handoff-envelope.py ready --sub-plan-boundary` refused `pending-master-gate`
  and the next sub-plan had to be resumed by hand. A master entry's gate list now ends
  at the first unindented line that is not a bullet, as a stage gate's already did. An
  open or malformed check after the note still holds the gate.

## 3.1.0 — 2026-12-12

- **Codex keeps its own status line above the plan bar.** Picking **Plan progress** in
  `/statusline` used to replace the whole footer with the bar. The provider now draws the
  items in your `tui.status_line` first, in the words and colour slots Codex uses
  (measured on codex-cli 0.177.3), then one bar per plan under them. With no plan in
  flight the footer shows just your items. `task-progress` is left out: Codex does not
  send its task list to a provider. Path and rate-limit colours can be a shade off
  Codex's own.

## 3.0.2 — 2026-12-11

- **Grok's progress bar keeps up while the session is idle.** Grok redraws a command row
  only on its own session's events, so a plan another agent advanced did not move the
  bar until something happened in Grok. The installer now sets `refresh_interval = 5`
  in `[ui.status_line]`, unless the row already sets an interval, which it keeps.
  `--remove` takes the line back with the rest of the row.

## 3.0.1 — 2026-12-11

- **The Grok progress-bar installer writes a `config.toml` Grok can read.** Run from a
  Claude Code plugin cache, the route `/planning:statusline grok` takes, it wrote the
  row's command with a raw tab and newline, which TOML forbids in a string. Grok could
  not read its config, and `--status` then refused the file. Every control character is
  now escaped, and the installer reads the edited file back and changes nothing if it
  would not parse.

## 3.0.0 — 2026-12-11

- **`Dispatch: YES` marks a task safe to hand to a subagent; the executor decides whether
  it does.** It used to oblige a dispatch. Now two or more ready `YES` tasks go to agents
  together, and so does one whose work would crowd the session; any other runs inline,
  under a plain `Executor: inline` trailer. `planning-projects` writes the field that way:
  `YES` for a task that is safe to hand off, never as an order.
- **A plan written under 2.x still runs.** Its Preflight dispatch probe line is ignored,
  its `YES` tasks may run inline, and an `inline (user authorised)` trailer it left still
  reconciles.
- **Removed:** the Preflight dispatch probe, the stop when an execution dispatch is
  unavailable, the rule that an inline `YES` task is a deviation needing the user's word,
  the `inline (user authorised)` trailer and the per-task reason in the gate report. A
  routed task agent that is missing no longer stops a run: the task runs inline under
  `Executor: inline (dispatch failed)`. `plan-progress.py --dispatch-check` counts an
  inline `YES` task as inline (`dispatch: 4 of 5 rostered tasks dispatched; 1 inline`) and
  fails only a `YES` task with no `Executor:` trailer. The Codex and OpenCode builds ship
  core's `plan-progress.py` instead of a fork without the renderer.
- **Reviews and the gate evaluator are unchanged.** The tier still decides them, and a
  review or evaluator that cannot be dispatched still stops the run.
- **The progress bar on every host.** Each host draws the same bar through core's
  `plan-progress.py`:
  - **Claude Code** and **Cursor**: the status line, as before.
  - **Grok**: its status row. `/planning:statusline grok` (or
    `statusline-install-grok.py --install`) writes the `[ui.status_line]` command row in
    Grok's `config.toml`, keeps an existing command row on the line above, refuses a
    `builtin` row without `--force`, and `remove` puts back what was there.
  - **Codex** (experimental): the plugin's MCP server `scripts/statusline-provider.py`
    draws it in the footer. Turn it on with
    `codex features enable tui_extensions_statusline`, then pick **Plan progress** in
    `/statusline`; codex-cli 0.177.1 or later.
  - **OpenCode**: the package's TUI part (`./tui`) draws it under the prompt once the
    package is listed in `plugins` in `~/.config/opencode/cli.json`.
- **A run shows in every agent opened on the project.** Every host writes the run to
  `.claude/plan-progress.json`, so a run started in Codex shows in Claude Code, and the
  other way round. Grok gets the bar only; it is not yet a host of its own.
- **From the 2026-12-10 audit:** the code reviewer drops TaskCreate/TaskUpdate and its
  coaching (parallel reads, the protocol announcement, the "was done well" section); the
  executing-plans trunk says a light plan lacks `Dispatch` fields, not `Parallel`;
  `context-usage.py` knows the windows of claude-fable-5-2, claude-mythos-5-2,
  claude-sonnet-5-5 and claude-haiku-5-5.

## 2.7.2 — 2026-12-10

- **A same-root handoff that no successor can accept is refused before it is published.**
  At a sub-plan boundary in one repository, a session held the closed sub-plan's run and
  ran `ready --sub-plan-boundary`. The envelope was written. But `accept` needs that one run
  on the closed plan (to verify) and on the next plan (to accept) at the same time, so the
  successor's `accept` always failed `state-ownership`. `ready` now refuses `state-ownership`
  when the destination shares the source root but not the held run's plan, and prints the
  route that works on stderr: finish, then init and hold a run on the next sub-plan, then
  run `ready` on it without the boundary flags. `session-handoff.md` and
  `handoff-protocol.md` now say so where they show the boundary command.

## 2.7.1 — 2026-12-06

- **A plan run's worktree lives inside its repository and is removed at close-out.**
  Preflight puts a worktree at `<repo>/.claude/worktrees/<topic>`, excluded from the main
  checkout, never beside the repository: plan runs had left four sibling worktrees in the
  projects root, where every tool that lists projects showed them as projects. Close-out
  removes the run's worktree instead of offering to, before deleting its branch, once the
  branch is merged, pushed for a pull request, or dropped by the owner. Otherwise, or with
  uncommitted changes, it is left and named in the report.

## 2.7.0 — 2026-12-03

- **A sub-plan boundary hands off after a real close-out.** A stage handoff note's bullets
  no longer read as malformed gate rows. A boundary may name a branch its successor will
  create. Every `accept`/`fail` refusal now states its true cause: the OS error with its
  path, an existing outcome, or an unreadable claim. New `handoff-envelope.py
  release-claim` lets a person remove a claim that holds no publishable outcome.
- **A master runs one full pass and closes over a named abandoned sub-plan.** The last
  sub-plan defers its plan-scope pass to the master close-out. Sub-plan branches are kept
  until the master close-out deletes them. `check-master-register.py` accepts a master
  whose `**Completed:**` line names a sub-plan as abandoned.
- **The record audit and prove-claim judge the plans they were built for.** The
  record audit's finding 1 counts task commits across every `--repo` named. prove-claim
  can prove a checker through a separate `&&` test command. The proof-tools mutation
  battery finds its anchors again.
- **The repo's own checks report only real problems.** `run-tests.sh` skips git-ignored
  suites. An allowlisted skill description is pinned to its size. The corpus record names
  the commit it was written at, and refuses a dirty tree. `review-ledger-check` no longer
  reads an earlier sub-plan's `Stage N green` as this stage's end. `owner-decision.py
  check` refuses an entry naming more than one Sub-plan, as `match` already did.
- **The commit gates fail open on their own errors.** Cursor's commit gate allows, with a
  note, when its install check errors. An unreadable run state in another worktree no
  longer blocks a `Stage N green` commit.
- **The progress display reads the right records home and tells the truth.** The
  resolver maps a linked worktree to its main worktree, for every records caller. The
  renderer skips a reader it has no time left to wait for. The pane shows a gate round only
  while the gate is open. A recovered run is marked `⚠ recovered`, and `--json` groups
  gain `recovered` and `gate_id`. Reader tests never touch the real records home.
- **Reviewers and test authors get one environment checklist.** The Tier-2 and redesign
  briefs carry it for a diff that touches system files, runs as another user or talks to a
  peer. A `Test:` that touches system files names the variants its bed covers. A class
  sweep states its predicate and checks a reused function's preconditions.
- **`project-maturity get` holds each axis to its minimum.** The minimums have one
  definition in `maturity-axes.md`. Each axis reports `minimum_met`, `missing` and
  `na_not_accepted`, and a file short of a minimum is not ship-ready.

## 2.6.1 — 2026-12-01

- **CI is a cost, not a checkbox.** The maturity Testing axis is satisfied by one Linux
  workflow on default-branch pushes and pull requests; it never asks for macOS/Windows
  jobs, extra matrix axes or schedules (a macOS minute bills ten Linux minutes). The test
  scope reference says where CI runs instead of "every push".

## 2.6.0 — 2026-12-01

- **The record audit reports what a task owes.** Finding 9 reads a ticked task's
  requirement clauses only when the task owes a proof (`Proof: required`) or has a record,
  as finding 8 already did. The line saying proof records are kept outside git is now a
  note (`  note: …`, JSON `notes`), not a finding, and never sets the exit code: a run
  whose only advisories were these exits 0, not 4. Same in the Cursor fork. Measured on
  about 140 sessions: these two made up about 410 advisory findings over 335 audit runs.
- **`plan-state.py` answers with the call that works.** `<operation> --help` prints the
  payload's required and optional fields and a complete example for every operation;
  `--help` lists each operation with its required fields. One table holds the fields, read
  by both the help and the validation. A stale call names the current revision; a field
  refusal names each missing and unknown field and ends with `example:` on stderr; a
  verification refusal names each declared check it lacks or adds and each value that is
  not `passed` or `failed`. Status values, exit codes and accepted payloads are unchanged.
  Measured: about 400 reads of plugin script source and 250 `--help` runs to learn a call.
- **The trunk says who reads and when nobody re-reads.** Step 3.5 states that an Important
  fix closes on its fix-scope run (only a Critical fix re-dispatches the reviewer, over the
  fix diff), and that the executor reads decisions conformance itself, dispatching no agent.
  Both rules were only in references: 13 re-reviews after Important-only findings and 18
  conformance dispatches were counted.
- New contract suite `test-redundancy-cuts-contract.py` pins both trunk rules in core and
  every host copy.

## 2.5.0 — 2026-11-28

- **A full test pass is cited, not repeated.** Preflight reads `git rev-parse HEAD^{tree}`
  and, when a recorded full pass names that tree, cites it (commit, tree hash, count,
  seconds) and runs no baseline; otherwise it runs the baseline once into a log file and
  reads the result there, never running it again to see the output. A plan's close-out
  writes its pass as a `**Full pass:**` line in the closing note, where the next sub-plan's
  Preflight finds it. Measured on one master plan: the baseline repeated the previous full
  pass at 5 of 5 sub-plan boundaries on the same tree, and 4 of 6 Preflights ran it twice.
- **A stage that changes no code runs no suite, and none is authored for it.** When
  `git diff --name-only` lists only prose, docs and records, the gate runs the validators,
  the build check and each test that names a changed file, and a recorded full pass stands
  across those commits. A path in doubt counts as code. The authoring checklists and plan
  templates write no baseline or regression check for such a stage.
- **A master's register gate checks integration, not the suite.** The register template's
  cross-plan regression line is replaced by the suites of the modules both plans touch;
  each sub-plan's close-out already ran the full suite.
- **A design-handoff step tests what it touched.** Outside a plan, each step's commit is
  verified by the suites of what it touched, and the full suite runs once after the last
  slice.
- New contract suite `test-run-dedup-contract.py` pins the four rules in core and every
  host copy.

## 2.4.2 — 2026-11-21

- **`plan-progress.py --dispatch-check` reconciles a task made `Dispatch: YES` after
  Preflight.** The check read its roster only from Preflight's `Dispatch roster` line,
  so a task a mid-run amendment set to YES was never reconciled: an amended sub-plan
  reported `2 of 2` while its two late YES tasks had no executor trailer. It now also
  reads each task's own Dispatch field (the old `Parallel:` spelling too), names each
  task the roster line misses in a `note:` line, and reconciles it like a rostered one;
  a `0 tasks` roster no longer passes over a later YES task. The field reader skips
  ``` and ~~~ fences, and a `####` subheading inside a task does not end the task.

## 2.4.1 — 2026-11-21

- **`plan-flip-audit` reads a master plan's gate commits.** A sub-plan's stage closes
  with `Sub-plan K Stage N green`; the audit read only `Stage N green`, so it called a
  sub-plan's ticked gate boxes unbacked. It now accepts the prefixed form, and only for
  the plan that is sub-plan K (its file is named `-sub-0K-`): on a branch several
  sub-plans share, one sub-plan's green commit never backs another's gate. A bare
  `Stage N green` counts as before. The commit gate stays strict: any
  `[Sub-plan K ]Stage N green` closes stage N there.
- **Finding 3 reads access words from a gate box's prose, not its commands.** A word
  such as `credentials` inside a box's backticked command no longer marks the box as
  needing access.

## 2.4.0 — 2026-11-17

- **Four standing questions are asked in every plan, and their answers cover the whole
  plan.** The question round asks what the run does when an Outcome cannot be shown here,
  when it finds a defect outside the plan's tasks, when a gate has spent its fix rounds, and
  when a check cannot run as written. Each answer is one `Rule <kind>` entry in
  `## Owner decisions`; in a master it covers every sub-plan. The previous plan's answer is
  offered first.
- **The run reads a standing answer before it asks.** At those four events it runs
  `owner-decision.py match --plan <plan> --rule <kind>`, acts on the entry it lists and cites
  its `OD-N`. A standing answer never confirms a command: the merge still needs its own entry.
- **A question the run does ask names what each option changes**: the gate checks, the
  decisions in force and the later stages or sub-plans, so one answer settles them.
- **An Outcome the session cannot show carries a `needs:` note.** It ends with
  `*(needs: <what a person would need to show it>)*`. The demo sheet records it as
  `not shown here` with that need, and the evaluator leaves it as written.
- **A new Standard plan records its dry run.** Before it is presented the planner runs the
  Preflight checks that only read, probes each `Test:` and gate command, and checks each
  HIGH-risk premise, and records what came back in a `**Dry run**` block in `## Preflight`.
  `validate-gate-checks.py --authoring` checks for the block and reports `DRY-RUN-MISSING`.
- **The record audit no longer counts probed Preflight boxes.** A Preflight of any length
  backed by a committed probe file is not a bulk tick (finding 1). With no probe file the
  boxes count as before.
- **An existing plan needs no change.** Execution runs the validator without
  `--authoring`, so a plan with no dry-run block reports what it did under 2.3.0, and a plan
  with no `Rule` entry is asked as before.

## 2.3.0 — 2026-11-14

- **A wrong script call is answered with a working one.** When a plugin script an executor
  or planner calls gets a missing or wrong argument, its stderr ends with an `example:`
  line holding a complete call that the same script accepts. `prove-claim.py` answers a
  claim's text passed to `--claim` with "--claim takes the claim's number". Exit codes and
  accepted input are unchanged.
- **The skill shows the calls it mandates.** Every host's `executing-plans` trunk carries a
  literal `prove-claim.py claim` call and the `plan-state.py` calls for `init`, a task
  `transition` and `finish`, each with its payload. After writing an owner's mid-run answer
  into `## Owner decisions`, the run checks it with `owner-decision.py check`.
- **The owner-decisions reference lists every refusal `owner-decision.py check` reports**: an
  `applies to:` word the reader cannot place, a code span that holds no command, and a line
  that voids the section. `check` already reported these; the run now calls it after writing
  a mid-run answer, so a refusal shows when the entry is written, not when `match` needs it.
  `check` and `match` accept the same input as before.
- **The recommended option is the smallest that meets the request.** A larger option says
  what it adds, in tasks or stages. It is marked Recommended only when the request asks for
  it.
- **Outcomes cover what the request's user can meet.** They name the person or program that
  uses the product. A failure line is written only for a failure that user can cause through
  the product. A stage whose result only a later stage or the project's own tests consume
  has no Outcomes.
- **The goal check is written once.** A plan carries one `(goal)` check, in its final gate.
  An earlier gate repeats it only when that stage's own tasks can make it fail.
  `validate-gate-checks.py` still checks only that one is present.
- **An existing plan needs no change.** A plan with a `(goal)` check in every gate, or with
  Outcomes for every way of failing, still validates and still runs.

## 2.2.0 — 2026-11-14

- **A task owes a proof only when its plan marks it `Proof: required`.** Any other task goes
  from a green test to its commit, with no `prove-claim.py` record. Planners write the new
  optional field on a task whose diff touches a risk-listed path, or whose product is a
  checker that produces a verdict. The record audit and the commit gate agree on which tasks
  owe one. A record that exists is still checked against its commit.
- **Proof drift and a stray file under `proof/` are reported, not refused.** A later task
  editing a proven file is an advisory in the record audit, and the `Stage N green` commit
  lands. `prove-claim.py` and the commit gate name a non-record file under `proof/` and carry
  on. One exception on Cursor: its ref hook still refuses a green commit whose record does
  not match that commit's own tree.
- **The demo evaluator runs once per plan, at the last gate.** At `standard` and `high` it
  demos every stage's Outcomes there. At `light` and `none` no gate owes one. A gate with a
  `(judgment)` line still funds an evaluator at `standard` and `high`. There is no second
  evaluator at close-out.
- **An Outcome the session cannot show is a residual.** Its verdict is `not shown here`,
  with what a person would need to show it. It goes in the gate report and in a close-out
  `ACTION NEEDED:` item, not a Blocking finding, and the owner is not stopped to reword it.
  `does not hold` stays Blocking.
- **A finished run no longer blocks the next one.** `plan-state.py init` over a `complete`
  run moves its snapshot to `.claude/plan-state-archive/<run_id>.json` and starts the new
  run, on the same branch or another. An unfinished run still refuses, naming its plan and
  branch. On another branch than a finished run's, or under a detached HEAD, the status line
  shows no run and the hooks treat it as the finished run it is (they stand aside), instead
  of a `state_error`.
- **An existing plan needs no change.** Its tasks simply owe no proof unless you add
  `Proof: required`.

## 2.1.0 — 2026-11-12

- **The progress display marks the live run as current, from any worktree.** A session with
  no fresh run of its own now pins the one fresh run held in another worktree of the repo.
  Two or more fresh runs elsewhere mark none current, and each plan shows as an ordinary row.
  A run not updated for 12 h elsewhere does not compete. Where a records resolver manages
  the repo, a linked worktree shows the main worktree's plans.
- **A finished run stops pinning.** A run the hooks call finished, or a run over
  a plan carrying **Completed:** or **Abandoned:** (outside a fresh close-out), no longer
  holds the current row. Its state file is left where it is.
- **A stage opens with no task on the bar.** A `task` transition naming a stage and no task
  empties `task` and `task_desc`, so the bar reads `S2/…` without the last stage's task. A
  gate transition keeps them.
- **A plan with every task done and no close-out line says `◌ close-out pending`.**
- **The live-window sidecar follows the pinned run (Claude Code build).** `context-usage.py` keeps
  `plan-context.json` in the worktree of the run the display marks current, so the Claude
  mod writes it where the executor reads it.

## 2.0.0 — 2026-11-11

- **Breaking: the `dispatching-parallel-agents` skill is gone.** Its rules now live in
  `executing-plans`, the one skill that dispatches. The procedure is
  `executing-plans/references/dispatch.md`, and the routing table and its validator are
  `executing-plans/references/stack-routing.md` and `executing-plans/scripts/validate-stack-routing.py`.
  Every host lists ten planning skills; Cursor lists its own two besides. A plan whose roster
  line cites the old routing path no longer resolves it; cite
  `planning/skills/executing-plans/references/stack-routing.md`.
- **brainstorming keeps its gate and drops its ceremony.** It asks only what it cannot infer,
  in batches, through the host's question tool, and states the rest as assumptions. It presents
  the design once, and only an explicit yes approves it. It no longer claims every project:
  work that `planning-projects` would triage as Direct needs no brainstorm.
- **planning-projects' Phase -1 is one paragraph.** Ask only what would change the plan and the
  repo cannot answer; state an inferred answer as an assumption; batch the questions.
- **Shipped skills carry no Sources sections.** The citations moved to `docs/sources.md`.
- **On Codex, both skills still wait for the answers.** A new test builds the Codex host and
  fails if either rewrite pattern stops matching.
- **New, on demand only: `evals/behaviour-rules/`.** Three `claude plugin eval` cases, each with
  a sabotage control, plus `scripts/eval-variants.py` (a with/without build per rule) and
  `scripts/eval-report.py` (pilot, matrix, table and tool-used checks). It does not run in
  `scripts/run-tests.sh` or any gate. The measurement itself has not been taken: an eval case
  needs Bash under the OS sandbox, and the release machine could not create its namespaces.

## 1.4.3 — 2026-11-10

- **On Codex, a plan waits for the owner's answers.** Outside Plan mode, Codex asks through
  `request_user_input_async`, which returns at once with no answer. Planning sessions took that
  as leave to go on: they wrote the plan seconds later on guessed answers, always the narrowest
  scope, so a plan for a full app came out as a bare first release. `planning-projects` on Codex
  now treats its scope and owner-decision questions as required. While one is open it only
  reads; with no reply it ends the turn and repeats the questions. No reply is not a decline, and
  a list of features does not cap how complete the product should be. `brainstorming` on Codex
  follows the same rule for its questions, its section checks and the design's approval. Other
  hosts are unchanged.

## 1.4.2 — 2026-10-31

- **A skipped repository check says so.** If a sub-plan boundary under a version-2 reader cannot
  tell where the next sub-plan runs, because `--plan` is missing or names the master, or more
  than one sub-plan could run next, the reason now names why. A helper that cannot load is said
  on stderr, and the measured rules decide, instead of a crash. The Codex fork's rule has tests.

## 1.4.1 — 2026-10-31

- **A sub-plan in another repository gets its own session.** Under a version-2 reader, a master
  plan's boundary now hands off whenever the next sub-plan runs elsewhere, at any context use.
  Before, a short plan under 25% stayed in one session: all its repositories ran under the first
  project, without their own folder trust. Pass the closed sub-plan as `--plan` beside
  `--sub-plan-boundary`. With no version-2 reader, or a plan that cannot be resolved, the 25%
  floor rules as before.

## 1.4.0 — 2026-10-30

- **A handoff can name where the work continues.** Destination-aware version 2 envelopes carry
  a master's next sub-plan to another repository, and a same-root stage can adopt its handoff. A
  reader asks for version 2; with no such request the writer keeps writing version 1, so a
  running supervisor is unaffected. A writer can also tell a supervisor that a plan finished.
- **An envelope is never too big for the reader.** Over the reader's
  4096-byte limit, every writer refuses before writing and prints the size and the limit.
- **One outcome per handoff, even through a kill.** A claim now holds the whole outcome and
  appears in one step. The next writer to reach it publishes what a killed writer left, so the reader learns
  it, and succeeds only if it asked for that same outcome. Any other session, plan, event or code
  is refused.
- **`plan-state.py` waits on stdin less.** `show` never reads it. A detached HEAD, a missing
  option or a corrupt snapshot is refused before it reads. Closed, blank or unreadable stdin is a
  missing document, and the refusal names the operation. Other refusals still read first, such as
  a stale revision or a snapshot owned by another branch, so an open silent stdin can hang those.
- **Known limits.** An empty claim from an older writer, or a malformed claim, refuses both
  outcomes, so that id gets neither. A filesystem without hard links gets an exclusive create,
  which a kill can leave partial. A kill can leave a `.tmp` dotfile. Near the limit, a version 1
  `ready` can fit while its `accept` does not. Every writer failure still says "already accepted
  or failed", even on an I/O error. A supervisor that deletes a consumed outcome but keeps the
  claim can see a late writer publish it again. A `null` snapshot reads as no snapshot, so such a call waits
  for its document. No live supervisor consumes version 2 yet.

## 1.3.0 — 2026-10-30

- **A run can come back from a lost snapshot.** `plan-state.py recover` rebuilds a snapshot lost
  from under its pointer, from cited evidence. The run keeps its id and spent rounds, starts
  blocked with qualification `blocked`, and names what it cannot know. It refuses when any
  snapshot exists, valid or not. It grants no round.
- **The owner reviews the history before work resumes.** `plan-state.py resolve-recovery` records
  that review, from a different source than the recovery's. Until then no round starts or
  finishes, the ceiling cannot rise, the run cannot finish, and `--budget-check` reports
  `conflict`.
- **Known limits.** A citation binds a claim to hashed bytes; it does not prove the claim. Owner
  sources are recorded text, not authentication. An operation id from before the loss is refused
  only if the recovery lists it. A gate the recovery does not list reads as fresh. The status
  display does not mark a recovered run. A reader older than 1.3.0 refuses a recovered snapshot.

## 1.2.1 — 2026-10-30

- **The hooks see a run held in another worktree.** With no run of its own, a worktree
  answers to the one run in flight among the others, not only the main worktree's. A run in a
  linked worktree now gates commits from the main worktree and from siblings, takes their
  dispatch lines, and guards `core.hooksPath` for them, on Claude, Codex and Cursor.
- **Two or more runs elsewhere are not guessed between.** The commit hook refuses a commit
  naming a task or stage and lets any other land. A dispatch goes in neither log. The guards on
  config shared by every worktree deny.
- **Known limits.** An unrelated commit whose subject names a task is judged against the one
  run. A stale run counts until it is finished or its state file is moved away. With two runs,
  a neutral-subject commit ticking a gate box lands. A worktree on a mount that is down reads
  as holding no run.

## 1.2.0 — 2026-10-30

A sweep of the code-fixable backlog. One planned item is not in this release: the handoff
writer's size cap, its atomic claim and `plan-state.py`'s stdin read. Neither is any
destination-aware handoff work.

- **Proofs and the plan audit.** `prove-claim` finds the runner behind shell syntax and runs
  bash Tests under bash. A record binds the blobs a task touched and witnessed, so it survives
  the edits a run must make. Known limit: a bare `pytest` or `cargo test` names no file to
  bind, so its record is checked at its task commit only, and a later change to the code does
  not show as drift. The audit adds ORPHAN-PROOF-DIR and STRUCTURE-SHRANK, reads
  `### Stage N Gate` strictly, and every gate runs it with `--require-all-checks`.
- **Run state and hooks.** The commit gates and dispatch logger read their own worktree's run,
  then the main worktree's. `owner-decision.py match` finds the plan's run from any worktree.
  A commit that ticks a gate box is a stage close whatever its subject. A Light plan closes
  out cleanly. Known limit: the hooks do not see a run held in another linked worktree.
- **Repo checks.** The capability index lists mod-registered commands, and its drift check
  fails a registration it cannot place. LOST-REFERENT checks each § pointer's referent.
  NEGATED-RULE screens retention markers. `project-maturity get` runs a script.
- **Status line and Cursor.** The renderer reads the records home in a forked child and waits
  at most about 3 s. That child also writes the cache, after the bars are out, so a stalled
  write never holds the caller. A stalled reader never writes the cache, and redraws do not
  pile up stuck readers. Reads are capped, and non-regular files are refused without blocking. Each Cursor
  script fork has its own test. macOS and a real stuck mount are untested.
- **Dispatch and review cost.** Every dispatching file carries the background-work rules.
  `Review: required` follows the risk list, and a re-review covers the fix diff. Only drifted
  records are re-proved. The gate evaluator is skipped when a recorded command at the stage's
  final tree decides the goal. Nothing proves that command actually ran, and no live agent on
  Codex, Cursor or OpenCode has yet acted on the narrowed rules.

## 1.1.1 — 2026-10-26

- **A script decides whether an owner decision applies.** `executing-plans/scripts/
  owner-decision.py match --plan P --at preflight|stage|closeout` with `--stage`, `--task`
  and `--command` for the case lists the `## Owner decisions` entries that apply and refuses
  the rest with the reason. Every place an entry's `applies to:` names (`Preflight`,
  `close-out`, `Stage N`, `Task N.M`, `Sub-plan N`, a backticked command) must exist in the
  plan and match the case. An entry for "the Stage 2 close-out" in a one-stage plan is now
  refused ("names Stage 2; the plan has no Stage 2"). An entry without the owner's dated,
  quoted words, or saying `ask at execution`, is refused. A sub-plan also reads its master's
  entries for its own `Sub-plan N`. Exit 0 applies, 1 asks the owner. This closes 1.1.0's
  known limit.
- **The executor acts only on what `match` lists.** § Stop conditions, § Safety rails,
  close-out step 10 and the gate's § ACTION NEEDED run `match` before acting on an entry, in
  every host copy. A command is covered only by an entry naming that exact command, with
  or without `--require-command`, and the executor runs exactly the command it checked.
- **The author checks the entries before presenting.** `owner-decision.py check <plan>`
  reports each entry that cannot be an answer, with its line, and exits 1. Both checklists
  require it to exit 0, and `owner-decisions.md` § The record lists the place words.
- **The section has a strict format.** One line per entry, starting `- **OD-N** — ` at column
  0, in plain printable text, with commands compared as exact text. Any other line, markup,
  raw HTML or a comment voids every entry in the section, so what the script reads is what a
  reader sees. The threat model is careless writing and reading, not a plan crafted to
  deceive. The three plan templates keep their guidance above the heading, so a copied
  template does not void itself.

## 1.1.0 — 2026-10-26

- **Planning asks what execution would stop for.** `planning-projects` § *Ask execution's
  questions now*: once the draft exists and before it is presented, the author sweeps it
  against `references/owner-decisions.md` and asks every triggered question in one batched
  round. Triggers include the branch, a destructive command, a secret's mechanism, a
  shared-infrastructure stage and the merge. Each answer goes in the plan's new
  `## Owner decisions` section as `OD-N`, quoted and dated. The Standard, Light and master
  templates carry the section, and both checklists carry the item. The Light checklist is
  twelve items.
- **Execution reads the owner's answers before it asks.** `executing-plans` § Stop conditions:
  an entry naming the case is the answer, acted on and cited by its `OD-N`. An entry covers
  only the case it names. `ask at execution` is no answer, and a case no entry names still
  stops. A destructive command is confirmed by an entry naming that command, never by the plan
  (a task, gate check or close-out step) saying to run it. Close-out step 10 carries out a
  recorded merge, running `finish` before anything leaves the run's branch, and offers one
  only when none is recorded.
- **A master's plan pane shows every sub-plan.** `plan-progress.py --json` gives a master's
  breakdown its whole register as `subplans`. Both the `/plan-view` pane and a master's own
  pane list every entry in register order: `✔ done`, the executing one's phase and task,
  `not started`, or `plan not found`. A model without `subplans` draws as before.
- **A wrapped stage field keeps its bullets.** `stage_fields()` dropped every Outcome under a
  `**Outcomes:**` line that wrapped onto a second line. A wrapped field line now joins the
  field's text.
- **A run starts its state on its own branch.** `plan-state.py init` runs once git bootstrap
  has put the run on its branch, which owns the run. Starting it on `main` first stopped runs
  mid-way on a tracker question.
- **Known limit: an entry naming a stage the plan does not have can still be applied.** The
  executor reads `applies to:` itself. In testing, an entry scoped to "the Stage 2 close-out"
  in a one-stage plan was applied at that plan's close-out in 3 of 3 runs. Naming the exact
  commands in `applies to:` held in 3 of 3 runs. 1.1.1 moves the matching into a script.

## 1.0.5 — 2026-10-25

- **Verification scales to the change.** `test-scope-tiers.md` § *Outside a plan, and proven
  trees*: a release or follow-up fix runs what its change kind needs (docs: build `--check`,
  validators, leak/portability; tests: the touched tests; code: the touched modules' suites),
  and CI runs the full suite. A tree that already passed is not run again: no pre-tag rerun,
  no detached-clone rerun, no repeat of a gate's full pass after a fix that fix-scope proved.
  The gate-position runs stay: measured over about 20 plans, they caught 47 new failures, 8 of
  them product defects; the unmandated reruns caught none of value.
- **Fix-scope includes the repo's validators** and every test that doubles a changed
  signature. Every failure caught after a fix in the sample was one of those.
- **A task that adds to a closed set updates its pins** (an enum, event list, migration count,
  snapshot baseline), in the same task. That was the most common reason a first full pass
  went red. The Light checklist is eleven items.

## 1.0.4 — 2026-10-25

- **The OpenCode README no longer says the package is on npm.** It said "From npm (published
  by 1.0.0)" and led with `{ "plugin": ["opencode-staged-planning"] }`, which loads nothing
  because the package was never published. It now leads with the clone-and-path install, as
  the repository README does, and says npm comes later. No code change.
- **The repository no longer carries a backlog or decisions register.** `docs/backlog.md` and
  `docs/decisions.md` were the maintainer's working records; they moved out of the repo and
  are gitignored. The plugin's own `backlog` and `decisions` skills are unchanged.

## 1.0.3 — 2026-10-25

- **The break patch keeps its fallback.** 1.0.2 wrote the shell redirect as `"$TMPDIR"`, which
  points at `/` where `TMPDIR` is unset. Rule 4a and the dispatch brief now say
  `"${TMPDIR:-/tmp}"`, still in a shell redirect, still never a literal path in a file tool.
  Rule 4a covers every scratch file; the dispatch brief covers the patch (1.0.2's note said
  both covered scratch files).
- **Scope checks leave out the executor's own files.** The authoring checklist (Standard and
  Light) says a gate check over what a commit range changed (`git diff --name-only`) must
  leave out the `proof/` records and any `.gitignore` the executor commits, or the plan's own
  bookkeeping fails it. A clean-machine run's toy plan failed its own gate this way.

## 1.0.2 — 2026-10-25

- **Scratch files stay in the session's temp folder.** Rule 4a and the dispatch brief now
  say the break patch is written by a shell redirect into `"$TMPDIR"`, and that every
  scratch file goes there, never to a literal `/tmp/` path. They said "a patch file in
  `${TMPDIR:-/tmp}`", and a model saving the patch with a file tool, which cannot expand
  the variable, wrote it to `/tmp`, outside the session; a scratch gate script followed
  it there. Measured on a clean-machine run, where any write outside the session counts.

## 1.0.1 — 2026-10-25

- **Cursor:** `scripts/hooks-install.py --status` reads the plugin's quoted hook commands.
  It took each command's last path part as written, closing quote included, so it
  reported all three hooks unwired and exited 1 although Cursor ran them. It now splits
  a command as the shell does and takes the script from its last word.

## 1.0.0 — 2026-10-24

The first release of the `planning` plugin, built from one host-neutral core for four
hosts:

- **Claude Code** — `planning@staged-planning` from this repository's marketplace, with the
  plan-progress band on 2.1.288 or later;
- **Codex** — `planning@staged-planning` from this repository's marketplace, its agent
  roles copied by the command its README gives;
- **Cursor** — a local plugin synced from `plugins/cursor/planning`;
- **OpenCode** — the `opencode-staged-planning` package in `packages/opencode`.

Skills: brainstorming, architecting-projects, planning-projects, executing-plans,
honest-gates, dispatching-parallel-agents, applying-design-handoff, backlog, decisions,
workflow-spec and project-maturity, plus the bundled code-reviewer and the other agents.

Two seams connect it to tools outside it, and neither is needed to use it:

- **The records-resolver hook** — with no configuration a project's plans, backlog,
  decisions and maturity live in its `docs/`; a configured resolver names another home
  (`docs/records-resolver.md`, `docs/configuration.md`).
- **The supervisor handoff protocol** — `planning-handoff` version 1, the envelopes a run
  writes when it hands off at a gate, for a supervisor that starts the next session
  (`docs/handoff-protocol.md`).
