# OpenCode 2 control

Draft contracts captured from the implemented source and measured OpenCode v2.5.1 behaviour.
Human review is still required before they become canonical. OpenCode 1 keeps its earlier
behaviour: the generated plugin reports `session.idle` completion and a permission ask's class,
and it gains none of the v2 server, turn, form, pairing or account-limit workflows below.

Scope and measurement records: `docs/acceptance-2026-12-14-opencode-events.md`,
`docs/acceptance-2026-12-16-opencode-queue.md`,
`docs/acceptance-2026-12-16-opencode-commands-not-routed.md`,
`docs/acceptance-opencode-pairing-scope.md`,
`docs/acceptance-2026-12-17-opencode-shared-service.md` and
`docs/acceptance-opencode-metered-limits.md`. Three claims stay explicitly open:
OD-10's read-only check was blocked before 2026-12-26 and one unqualified metered reading was then captured (shape still withheld), OD-11's disposable-host internet
pairing receipt is outstanding (the owner turned internet exposure on without it, DEC-164), and no OpenCode
limit-stop screen has been observed. The local model produced a terminal failure. A dedicated
failure alert remains unclaimed.

## WF-OC-001 — Review and answer an OpenCode request

- **Entry:** Both surfaces' session detail when an OpenCode 2 session has a pending permission
  request or form — `adapters/telegram/sessions.py` (`session.ask.*` callbacks),
  `adapters/tui/screens/sessions.py` and `screens/form.py` — through the shared use case in
  `application/services.py`, `application/session_form.py`, `ports/agent_control.py` and
  `adapters/agents/opencode/{control,api}.py`.
- **Preconditions:** A running managed OpenCode 2 session whose launch and control resolve to
  one verified conversation root and canonical folder, a reachable server generation (the shared service,
  or the session's private server), and a server-side pending request. OpenCode 1, a legacy
  `--standalone` session without a server, an ended session or a server that does not hold the conversation offers no
  remote answer; the pane remains the path.
- **Steps:**
  1. Read pending requests from the session's own server at the moment the surface is drawn.
     Bind an opaque in-memory handle scoped to the message and request: owner, managed session,
     provider conversation root, server generation, request id, ask kind, and the complete
     displayed payload — every permission resource and save pattern, or every form field's key,
     type, title, description, options (value, label and description) and custom/multiple flags
     in wire order.
  2. Permission requests show the complete escaped command and any persistent grant pattern
     before the decision buttons: Allow once, Always allow and Deny. Multiple resources and
     line breaks are shown faithfully; a request that cannot be shown completely (oversized or
     unsafe to render) gets no approval buttons and points to the pane. A one-use approval never
     authorises a wider rule the owner was not shown.
  3. Forms show every field, paging eight options per page (four inline), with option
     descriptions and separate wire values and labels. A field declaring `custom` gets a typed
     route bound to that form and field index, capped at 1000 characters; Review precedes
     Submit; Back submits nothing; Dismiss settles nothing and explicitly cancels. Only a
     measured `string` field with options or a custom route is answerable. A multi-select or
     unobserved field type stays pane-only; no surface settles the first field in place of a
     form the owner never reviewed.
  4. Every press or typed submit re-checks message ownership, the running session state, the
     server generation, the exact pending request and the whole displayed payload under the
     session lock. Sibling choices of one drawn request are consumed together. The provider's
     acknowledgement is checked once; the surface distinguishes stale, refused, unavailable and
     uncertain outcomes, refreshes after a restart or an ambiguous delivery, and never replays a
     decision. A handle is invalidated when used, refreshed or cancelled.
- **Postconditions:** An unchanged request receives at most one intended decision. A changed,
  missing or replaced request receives none, and the replacement request is untouched. A refusal
  names the reason and the remaining safe path (refresh or answer in the pane).
- **Side effects:** One provider reply route call for a verified unchanged request
  (`decision` once/always/reject, keyed form answer, or form cancel). No pane keystroke.
- **Failure states and unavailable paths:** Missing or unreachable server, an old standalone
  session, a conversation/folder/generation mismatch, an unreadable screen or request, an
  oversized or malformed request, a stale or replaced request, a refused reply, an ambiguous
  acknowledgement, and a request from another provider session all refuse or hold without
  touching a different request. Unknown form types and multi-select refuse to the pane.
- **Retention:** Request ids and payloads stay in surface memory and message-bound callback
  handles; they are not written to SQLite callback rows or logs. The activity spool retains
  only the bounded detail line the licence admits — the permission's `resources[0]` command or
  the form's first field description/title — capped again by the feed's 240-character line.
  Typed form answers are bounded to 1000 characters and sent once, not stored by this project.
- **Confirmation and invariants:** Every answer is an explicit press or reviewed Submit; Dismiss
  is explicit; Always allow shows the save pattern that will persist. Nothing is reinterpreted
  as a command, path, key or shell input, and nothing is sent without a request still present
  at issue time.
- **State ownership:** OpenCode's server owns the pending request and settles it. This service
  owns the session, server record and generation, conversation/folder binding, turn markers and
  activity records. The surface owns only the short-lived handle bound to the displayed message.
- **Last verified:** 2026-12-16 against branch `opencode-parity-2026-12-14` (v2.5.1 fixtures and
  unit/frontend/security suites); exact-request replacement and full-review checks are pinned by
  `tests/unit/adapters/agents/opencode/test_control.py`,
  `tests/unit/adapters/telegram/test_session_ask_action.py` and
  `tests/frontend_contract/test_form_answer_surfaces.py`.

## WF-OC-002 — Turn notices, engines and restart recovery

- **Entry:** Generated plugin at `$XDG_CONFIG_HOME/opencode/remote-agents-activity/index.mjs`
  (installed by `remote-agents install-agent-hooks --provider opencode`) → `agent-event` spool
  → `application/activity.py` notification policy; pane server lifecycle through
  `adapters/agents/opencode/server.py` and `adapters/tmux/runtime.py`;
  `application/interrupted_resume.py` on service start.
- **Preconditions:** A managed OpenCode 2 session launched with the plugin installed. The
  plugin is a global config entry. Its v2 handler reads no identity from its environment: it
  sends only the events of conversations in the private roster this service writes
  (`identity/opencode.json`), so unmanaged sessions spool nothing. OpenCode 1 uses the v1
  handler only.
- **Steps:**
  1. The v2 handler subscribes to `session.execution.started|succeeded|interrupted|failed`,
     `session.text.ended`, `permission.asked`, `form.created` and `session.model.selected`, filtered to managed
     conversations and dropping sub-agents. The shared service loads several copies of the
     plugin; one sends each event, and the spool counts each event id once. Each deliverable record is written by a bounded local
     child (5 s wait); every path is guarded so the plugin can lose one record but not disturb
     the agent. `session.text.ended` is held in memory for its turn, capped at 4096 bytes, and
     attached only to that turn's `succeeded` record.
  2. `started` leaves a turn marker and, under the owner guard, the content-free conversation
     mark naming the provider session to resume. `succeeded` records a `completed` notice with
     the bounded final words (blank text carries no quotation), or a `paused` one with three counts
     while a job of the session or of its helper agents runs (WF-TURN-002). The plugin follows the
     jobs from `experimental.job.updated`. When the last one ends and no turn follows within 3
     seconds, it sends `remote-agents.work.ended`, and that is the finish. `interrupted` records an
     `interrupted` notice and is not a completion; `failed` ends the marker and announces
     nothing, unless the session was paused: then it records `interrupted` (retries are not failures;
     a terminal failed notice is unclaimed). Neither limit
     kind is claimed. A `permission.asked` or `form.created` carries its ask class and bounded
     question detail into the same activity pipeline. A `session.model.selected` that names another
     model records `model_changed` with both names, and with both providers where the provider
     changed. For the first model a session is given it has the new name alone. It is one line in
     the console's Feed, whoever or whatever made the change. The bot
     does not send it, and a question, a limit stop or a paused turn stands as it did before.
  3. On launch, OpenCode 2 runs on its shared background service, started when it is stopped:
     the pane is `opencode --session <id>`, and a 0600 binding names the session's conversation.
     When that service is turned off in OpenCode's settings, the session gets a per-session
     server this service owns: `opencode serve --hostname 127.0.0.1 --port <ephemeral>` with a minted `OPENCODE_PASSWORD` in its
     environment (never argv), readiness through authenticated `/api/info`, and a 0600 state
     record holding pid, port, credential and conversation under `opencode-servers/`. Ensure,
     adoption, stop and sweep are serialized by a per-session cross-process lock; process
     identity (start time, executable, owner, expected listener) is re-read before any signal.
     Every stop first interrupts the session's running turn and its subagents, and no other
     session's. A failed start is reaped; cleanup/force-stop stops the session's private server; a reconciler
     sweep stops only a provably idle orphan after a two-minute grace, holding when the server's
     work state is running or unknown. A server that cannot be started or verified holds the
     launch with `SERVER_UNAVAILABLE`, and both surfaces say why. Nothing falls back to an
     unmanaged engine.
  4. Startup recovery uses the same folder authority and recorded preset as session
     continuation (WF-CONT-004). It verifies the conversation and canonical folder before
     reusing or adopting an engine. A session on the shared service comes back there. One whose
     private server is gone may move to the shared service; one whose private server still runs
     stays on it. The stored device and inode must still match.
     A missing identity (including an older record), a replacement directory, a failed
     write or probe, and an unreadable active map each hold recovery. The root binding,
     roster, private owner record and transfer of both marks bind an
     adopted engine to the newest verified successor. A pending ask survives reattachment and
     can be answered once. Recovery checks the new owner after transfer.
     A running or unknown turn receives nothing (`not nudged:work survived` or a hold). A
     confirmed lost turn is resumed once and nudged once. A restart of the shared service alone
     loses no turn: OpenCode continues it by itself, and a waiting request returns under a new
     id, so a button drawn before the restart answers nothing. Every restart decision is persisted
     in `interrupted_resumes` before the first launch, so repeated starts or a crash mid-pass
     never create a second successor or nudge.
- **Postconditions:** Each turn's own ending produces its one correct notice for the original
  root; a first-turn loss is recoverable; a surviving turn is left alone; an orphaned owned
  server is stopped only after proof and grace; the shared service is
  never stopped with a session; a second start produces no duplicate work.
- **Side effects:** One 0600 binding per active OpenCode 2 session on the shared service, or one
  owned server process and 0600 record on a private server; a
  tmux pane; bounded activity records and content-free markers/marks; one restart decision row.
- **Failure states and unavailable paths:** An old plugin or a session with no conversation
  mark is skipped on restart with `no-conversation`; a plugin that predates the start mark is
  skipped likewise. `session.execution.failed` never becomes a terminal-failure notice; a server
  that sends no job events tells each end as a finish; an
  unreadable or ambiguous server/active/folder answer holds; a wrong folder or failed sibling
  probe holds before any launch; a failed server start holds the launch; a plugin version mismatch is reported as `OpenCode plugin out of date`. The
  unsent draft is lost with a lost tmux server (OD-13, 2026-12-16): OpenCode keeps drafts in
  its client, and this project intentionally stores no prompt text or keystrokes to restore it.
- **Retention:** `agent_activity` keeps the bounded final-words/detail line indefinitely
  (DEC-037, owner-only store); the spool bounds detail at 240 characters after the plugin's
  4096-byte pre-bound. Conversation marks hold only the provider session id; turn markers carry
  a turn start time; the owned-server record holds the minted credential at 0600, hidden from
  `repr`, argv and logs. No prompt, transcript, draft or keystroke is stored.
- **Confirmation and invariants:** Recovery is automatic only under the existing
  `restart.resume_interrupted` setting (default on). The plugin cannot answer, approve or type;
  it only reports licensed events. Nothing is typed into a busy, drafted, nested, ambiguous or
  unknown session, and no orphaned server is signalled without verified ownership.
- **State ownership:** OpenCode owns its conversations, active work and requests. The plugin
  runs inside the session's server. This service owns the tmux pane, the bindings, the
  owned-server record, locks, process identity, markers/marks, activity spool/feed and restart
  decision store. The shared OpenCode background service belongs to the host and also runs the
  owner's own sessions.
- **Upgrade and verification:** Re-run `remote-agents install-agent-hooks --provider opencode`
  after upgrading. `remote-agents doctor --json` reports `opencode_plugin` as `OpenCode plugin
  current`, `OpenCode plugin out of date (run remote-agents install-agent-hooks)` or
  `OpenCode plugin path holds something the installer did not write (move it aside, then run
  remote-agents install-agent-hooks)` naming the path; it is plain diagnostic data and does not
  move `healthy`.
  Until it is reinstalled, sessions on the shared service send no notices. A running OpenCode 2
  server loads the reinstalled plugin by itself, with no restart. Sessions launched before this build on `--standalone` keep working for pane
  and relay use but have no server and therefore no remote request, queue or interrupt
  controls until restarted as a new managed session.
- **Last verified:** 2026-12-17 against branch `opencode-parity-2026-12-14` using
  `tests/live/test_opencode_restart_pass_ownership.py` and `tests/live/test_opencode_parity.py`.
  A controlled HTTP 400 ended the turn silently. A retry after HTTP 500 produced a single
  completion on success. A screen-read limit stop remains unobserved and unclaimed.

## WF-OC-003 — Relay, provider queue, interrupt and command refusal

- **Entry:** Session detail's **Send message** relay, provider queue block with cancel and
  replacement, **Interrupt** and **Interrupt all** rows and stop actions on both surfaces;
  `application/prompt_relay.py`, `application/session_queue.py`, `application/services.py`
  (`queued`, `cancel_queued`, `replace_queued`, `interrupt`, `at_work`, `interrupt_all`),
  `application/message_delivery.py`, `ports/prompt_rules.py` and
  `adapters/agents/opencode/{control,api,message_route}.py`.
- **Preconditions:** A running managed OpenCode 2 session with a verified conversation root and
  a reachable server for provider routes; the relay's paste additionally needs a readable composer
  and an empty idle composer to type; interrupt needs a verified running turn marker and busy
  screen; interrupt all needs a control that declares `interrupts_subagents` and a family at
  work (`at_work`, including when the session's own turn has ended); stop uses the existing
  lifecycle. OpenCode 1 keeps the relay's existing screen rules
  and has no provider queue/interrupt routes.
- **Steps:**
  1. **Relay.** A message to an idle session goes through its server, or is pasted when the server
     cannot be reached (DEC-215). It is pasted too when the pane shows another conversation than
     the session's own, a title that another conversation shares or none yet, or an agent, model
     or variant the server was not told. Through the server it is Sent once the server's answer
     names it, and a draft in the composer stays; any other answer is unconfirmed, and nothing is
     sent again. Pasted, the bounded text goes into a freshly captured empty composer
     under the key lock and is Sent only after the composer clears. A busy
     session is steered: the message goes into its running turn through the server, and nothing is
     queued (WF-CTRL-005, DEC-218). An asking session, and a busy one that cannot be steered,
     queues one local deferred message (newest replaces older) in `ui.sqlite3`, sent
     only after that session's next `completed` event when the session is checked again; a Cancel
     is honest about a message already being sent. The session's page says which way a message
     goes now. Refusals of the paste name the reason (`!` shell,
     `/` command with no readable menu, draft, dialog, unreadable screen); an unconfirmed paste
     is never retried.
  2. **Provider queue.** Provider inbox items are listed separately from, and never mirrored
     into, the local deferred queue. Only `user` items for the conversation with measured
     delivery `queue` or `steer` and a non-empty id and whole text are bound. Cancel re-reads
     the item and deletes only when id, delivery and full text still match. An item already gone
     is reported gone. OpenCode 2.5.1's DELETE answers 204 even for an unavailable or delivered
     item, so the provider declares no affirmative cancellation evidence: a delete that answers
     success is reported `uncertain`, never cancelled.
  3. **Replacement.** Replacement text passes the relay's own text rules plus a `/` refusal
     before anything is removed. Only a `queue` item is replaceable; a `steer` item is never
     replaced. On OpenCode, where cancellation cannot be confirmed, replacement is withheld
     whole as `uncertain` before any delete or enqueue and the owner's replacement text is
     preserved on both surfaces. On a provider with affirmative evidence, removal is confirmed
     by re-reading before one enqueue with a `msg_`-prefixed idempotency id; a partial result
     reports `removed-not-replaced` and keeps the text for manual recovery. No provider item
     is ever cancelled and duplicated into the local queue.
  4. **Interrupt.** The row appears only for a verified running turn whose marker start time is
     drawn into the row. The press re-reads the record, the turn marker and the screen under
     the session lock; a changed or absent turn is refused as stale and interrupts nothing. One
     provider `POST /interrupt` is issued, and only the provider's own
     `{"interrupted": true}` is reported as Interrupted. The session stays running, the pane
     is untouched, and an unconfirmed reply is not dressed up as success. It ends the turn of
     the session's own conversation and keeps its queue: a subagent it started may work on.
  5. **Interrupt all.** A second action beside Interrupt, offered only when the control
     declares `interrupts_subagents` and `at_work` is True for the session or a subagent of it
     — including when the session's own turn has ended. One press calls `interrupt_all`, which
     uses `OpenCodeApi.interrupt_family`: it polls the active family, interrupts the session
     and every running descendant by `parentID` at most once a second, never a same-folder
     sibling, and stops after two quiet readings inside the 5 s deadline. The press is bound to
     the family its row showed; another family is refused. It returns how many conversations
     ended, or says nothing was running; the label is the shared
     `Interrupt all - drops queued messages`. Measured on 2.6.7 for the shared and the private
     server: calls are under 30 ms, the loop takes 1.6–2.1 s, a steering message or a message
     that starts a turn is lost, and a `queue` item behind a running parent turn stays in the
     inbox for a later turn (DEC-203).
  6. **Commands never executed.** OpenCode 2.5.1's command route was measured and is not
     routed: discovery names carry no immutable provider identifier, a project template can
     shadow a built-in name, a 204 does not prove completion or a clear composer, and invalid
     names/payloads answer 404/400. No surface offers a command row, picker, callback or
     text-to-command path for OpenCode; a `/` line is refused on the provider replacement route
     because an enqueue bypasses the composer's menu guard. Ordinary relay still meets the
     composer's menu guard. Nothing here runs a shell command, raw argument, keystroke or
     provider command route, and nothing retries an uncertain mutation blindly.
- **Postconditions:** A message reaches the agent once through the intended path; provider and
  local queues remain separate and correctly owned; cancellation/replacement never claims a
  confirmation OpenCode cannot give; a stale interrupt affects no newer turn; `Interrupt all`
  ends the session and every descendant and answers with the count or that nothing ran; no
  command is run from a message.
- **Side effects:** One prompt posted to the server or one guarded paste/Enter, local deferred row, one provider inbox delete
  and/or enqueue where the provider allows it, one interrupt call, or one refusal with text
  retained. `Interrupt all` issues one or more interrupt calls until the family is quiet; it
  leaves a same-folder sibling alone and its label warns that queued messages are dropped. No
  slash-command route or shell.
- **Failure states and unavailable paths:** No server (including old standalone
  sessions) or unreadable inbox leaves provider queue/cancel/replace unavailable; a `steer`
  item is not replaceable; changed/delivered item is `changed`/`gone`; OpenCode cancel and
  replacement are `uncertain`; refusal text keeps the draft; interrupt is stale, not running,
  already done, unknown or unavailable with a distinct sentence; interrupt all is not offered
  without a declaring control and family work, and an unconfirmed family end says so; unsupported command is
  refused, not guessed. Negative command coverage is pinned in
  `docs/acceptance-2026-12-16-opencode-commands-not-routed.md`; the positive command case is
  **NOT COVERED** and recorded as the plan's original refusal exception.
- **Retention:** The local deferred queue remains in the existing owner-only UI store with its
  existing bounds and newest-wins rule; provider queue text is read from the provider at draw
  and mutation time and is not copied into a second durable store. The replacement text stays
  only in the owner's surface/pane while a partial/uncertain result is shown. Commands and
  arguments are never stored. Activity records carry only the bounded detail line already
  licensed by WF-OC-001/002.
- **Confirmation and invariants:** Send is one confirmed relay action; Cancel/replacement are
  explicit actions whose outcome sentences distinguish confirmed, uncertain and partial; an
  interrupt and interrupt all are one deliberate press each and never a stop (DEC-169; only a
  force stop asks). `Interrupt all` is a second action beside `Interrupt`, never a widening of
  it, and is offered only for a declaring control with family work; plain `Interrupt` keeps
  its queue (DEC-203). No message is silently duplicated,
  retried, reinterpreted or converted into a command; no provider item is acted on after it
  changed.
- **State ownership:** The provider owns its inbox items and running turn. This service owns
  the local deferred message, session lock, turn marker and idempotency claim; surfaces own
  only the bound row/handle and the typed replacement text. The family loop runs over the
  provider's active map and parent links through `OpenCodeApi.interrupt_family`.
- **Last verified:** 2026-12-16 against branch `opencode-parity-2026-12-14`; queue and
  interrupt decision tables, both-surface contract suites and the live queue-race replay
  (`tests/live/test_opencode_queue_race.py`) pass. Positive command execution remains not
  covered by design. Updated 2026-12-27 for `Interrupt all` (backlog-sweep Sub-plan 3,
  Task 2.4): `docs/acceptance-opencode-interrupt-all.md`, both engines measured on 2.6.7, and
  the control, service and both-surface tests. Updated 2026-12-29 for the relay step
  (message-routes Sub-plan 1): `docs/acceptance-opencode-message-route.md`, measured on 2.6.7 on
  the shared service and a private server. The queue-race replay passes on 2.6.7 too.

## WF-OC-004 — OpenCode host pairing

- **Entry:** Settings on both surfaces under **OpenCode Remote Control** (Telegram
  `/settings` and terminal `F2`), with `/pair` as a shortcut to the same use case;
  `application/host_remote_control.py` (`HostPairingService`, shared
  `opencode_pairing_*` policy/labels), `ports/host_pairing.py` and
  `adapters/agents/opencode/pairing.py`.
- **Preconditions:** OpenCode 2's shared background service may or may not exist; its config
  (`$XDG_CONFIG_HOME/opencode/service.json`), recorded state
  (`$XDG_STATE_HOME/opencode/service.json`) and fixed loopback listener are read independently.
  A local pairing link requires an enabled, verified-serving shared service. Internet exposure is offered:
  `REMOTE_EXPOSURE_QUALIFIED = True` since the owner turned it on before the OD-11
  disposable-host check ran (DEC-164, 2026-12-18), so revocation over the internet route is
  unproven. The test-only qualification subclass under
  `tests/support/opencode_pairing_qualification.py` still drives the OD-11 live check once a
  disposable host exists.
- **Scope verdict:** Pairing is host-wide. A paired client can see every OpenCode session on
  this host, and can answer, prompt and continue each one on the shared service, managed or
  not; the original pane follows. A managed session on a private server is out of its reach:
  the service may list it and a copy of its request, but answering there settles nothing (404,
  or a 204 for the copy), and a prompt sent there starts a separate engine. Forwarding a private
  server's password and starting a public listener are rejected designs. Measured on loopback in
  `docs/acceptance-opencode-pairing-scope.md` and
  `docs/acceptance-2026-12-17-opencode-shared-service.md`; a real phone has not been tried.
- **Steps:**
  1. Read independent facts — configured (`enabled`/`disabled`/`unreadable`), availability
     (serving/stopped/absent/foreign listener/unreadable, with recorded identity verified
     through a bounded loopback `/api/info` probe), remote route (`none`/`configured`/`broken`/
     `unreadable`) — and derive one truthful state: running, stopped, disabled in OpenCode
     settings, OpenCode not installed, port held by another process, remote route broken or
     unreadable. A stored remote object alone is a broken route, never a working route; an
     unreadable state is not shown as off.
  2. Both surfaces render the same line, host-scope statement and state note. A loopback link
     is labelled local-only and never a working phone connection; link redemption (single use,
     five minutes) is distinguished from granted client access (about 400 days, survives
     stopping/restarting the service, ended only by revocation).
  3. Offer only the actions the reading allows: Start shared service (only when configured
     enabled and stopped; never overrides OpenCode's disabled setting), Stop shared service,
     Mint local-only link, Expose and pair, Disable remote route, Revoke paired clients. Each
     acts on one press (DEC-169, superseding DEC-163 and DEC-164); there is no confirmation
     after it. So the action list is the warning: before any press, each offered action is
     listed with what its press does (`opencode_pairing_offer_text`, one entry shared by both
     surfaces). A link's entry says that it grants access to every OpenCode session on this
     host, and names the managed sessions it cannot control, or says that they could not be
     read. Revoking clients and disabling the route say how many managed sessions the restart
     interrupts, how many of them are working, and which could not say. An action the service
     would refuse now is listed with why. Stop is refused, with their number, while managed
     sessions use the service: an open pane starts it again at once. The list is drawn from
     `HostPairingService.offered` (one reading, one proposal per action), and each press
     carries the state key of the proposal it was drawn from.
  4. A press re-proposes its action and is refused `STALE_STATE` when the reading or the
     sessions no longer match the key it carries; nothing runs. Otherwise it confirms under
     the in-process and cross-process lock, which re-reads the current state, refuses a
     changed state without claiming a key or mutating, then performs the provider operation
     and re-reads its postcondition. After a restart each managed session is asked again, for
     up to ten seconds, and one that does not answer is named. Telegram claims the press's
     token first, so a redelivered press acts on nothing; a question button an older bot sent
     (`pair.<action>.ask`) redraws the list and changes nothing, and its confirmation button
     (`pair.<action>.confirm`) acts under the same key check, so one drawn against an older
     state is refused. Today's buttons carry `pair.<action>.run`. Leaving the console chooser
     claims nothing and invokes nothing.
  5. A minted link is delivered once: one Telegram message apart from the live view with no
     edit/retry, or an ephemeral console modal with no snapshot, history, log or announcement.
     A local link's message is protected and barless. An internet link exists to reach a phone,
     so its message is copyable, tappable and carries one Copy link button, with the link
     preview off (a preview fetch would open the one-time link first), and the console modal
     draws it as a QR code to scan (0.84.2). The link is never in `repr`, logs, exception text, durable
     callbacks or retained evidence; the adapter accepts only the expected `/auth/connect/`
     route.
- **Commands and provider operations:** Start/stop use `opencode service start|stop`; route
  disablement uses `opencode service set remote false` (and restarts a running service so a
  live tunnel closes); client revocation uses `opencode service unset password` then a restart
  (or the next start), verifying the password rotated and the old credential now fails with
  401. Stopping the process is **not** revocation: stored route, password and prior grants
  survive a later start. The product never runs `opencode service set password <value>` (a
  secret in argv), never starts a disabled service, never overrides a foreign listener or
  unreadable state, never runs `opencode pair --remote --yes` without an owner press for that call,
  and never runs `opencode pair` against a private server for host pairing.
  Provider children get an allowlisted environment and bounded output; the recorded service
  password is only sent to a loopback URL and never copied or logged.
- **Postconditions:** Both surfaces show the same verified status/route and offered actions;
  each accepted transition is confirmed by re-read; a failed remote attempt rolls back route
  and client credentials or reports that cleanup could not be verified; stopping does not
  claim revocation; revocation is distinct from stopping and from disabling the route.
- **Side effects:** One shared-service operation or link mint per press; at most one link delivery. No change to the owner's OpenCode configuration apart from the explicit
  route/password operation performed, and no running session is moved to that service. A
  restart interrupts the sessions on it; their panes stay open and OpenCode continues their turns.
- **Failure states and unavailable paths:** Disabled configuration, foreign listener, broken
  route, unreadable state, missing executable/service, lock busy, stale reading, managed sessions
  in use (Stop), an unreadable list of managed sessions (Stop, revoke, disable route),
  a press drawn from an older reading (`STALE_STATE`), provider mutation failure and cleanup failure each refuse by name without a
  false success. External internet reachability was not tested here;
  internet exposure is offered without the OD-11 check (DEC-164). A physical phone demo remains a
  separate owner-action item (OD-3).
- **Retention:** No pairing code, link, password or token is stored by this project or written
  to logs/callbacks/snapshots; the console modal is memory-only. OpenCode itself keeps
  `service.json` and granted client state; the service's rotation changes its password. This
  project keeps only ordinary idempotency rows for claimed presses.
- **Confirmation and invariants:** Every action, a local link mint and an exposure included,
  acts on one press (DEC-169), and its consequence is on the list before the press; an
  exposure needs its own press every time; the adapter still refuses `pair(remote=True)`
  without `confirmed=True`; leaving the chooser mutates nothing; stale/changed readings never
  proceed. Nothing here exposes a listener, copies a credential or claims reachability from a
  URL name.
- **State ownership:** OpenCode owns its shared service configuration, route, password and
  granted clients. This service owns only the reading, the drawn proposals' state keys and the
  claimed action row; no separate copy of the service state is stored.
- **Last verified:** 2026-12-17 against branch `opencode-parity-2026-12-14`; local
  unit/frontend/security/e2e suites and the isolated bubblewrap live scope, revocation and
  shared-service probes pass. The OD-11 external disposable-host check and revocation receipt remain outstanding;
  since 2026-12-18 internet exposure is on in the product anyway (DEC-164).

## WF-OC-005 — Opt-in OpenCode account limits

- **Entry:** Shared Settings row **OpenCode limits** on both surfaces (Telegram
  `/settings` → Usage limits, terminal `F2` → Settings), declared as `LIMITS_SOURCE` in
  `adapters/agents/opencode/limits_source.py` (ARCH-10); preference `limits.opencode_limits_source` in `config.toml`
  (`"off"` default, optional, closed set `off` or `usage-api`) through
  `config.py`; reader `adapters/agents/opencode/usage.py` (`OpenCodeLimitsSource`,
  `OpenCodeAccountLimitsReader`); shared limit renderers
  `application/session_views.py`/`adapters/{telegram,tui}`; `doctor`'s
  `opencode_limits_source` line; opt-in live probe
  `tests/live/test_opencode_metered_read.py`.
- **Preconditions:** The preference is off unless the owner turns it on. One press turns it on
  and asks nothing (DEC-169); the row draws, before the press, the label of the value the
  press sets, and the on label says what it reads, where it calls and that readings are
  withheld: `on (reads the OpenCode service, which calls opencode.ai; unqualified, so
  withheld)`. The OD-10 read-only check was blocked before 2026-12-26; one unqualified metered
  reading (the Go meters, with no Console budget entry) was then captured in
  `docs/acceptance-opencode-metered-limits.md`, and the shape remains unqualified: the product
  gate `METERED_SHAPE_QUALIFIED = False` withholds all unmeasured windows from normal display
  and decisions. The Ollama Cloud plan, the switch's third value from 0.86.0 to 0.97.0, is an
  account of its own since 0.98.0, with its own row and its own switch (DEC-170, DEC-200). The
  press, and what every account's switch reads, are [WF-LIM-001](account-limits.md).
- **Steps:**
  1. While the switch is `off`, the service makes no account request and the limits have no
     OpenCode row; Settings keeps its row, reading `off`. A file from before 0.98.0 that says
     `ollama-cloud` reads as `off` here and as on for the Ollama Cloud account; the first press on
     either row writes that account's switch first and then this one. Where `config.toml` cannot be read, the row
     reads `unreadable` and no request is made either. Session
     context is a separate local read, whatever the switch says: the newest counted assistant
     token total from `opencode.db`'s `session_message`/`session` tables, opened read-only, and
     that row's model's window from the running shared service's `GET /api/model`. Each process
     keeps that list five minutes, and asks a service with none yet again after ten seconds. With no service, or a model it does not list, the count stands alone.
  2. While the switch is on but the metered shape is unqualified, the product route returns
     `LimitsAbsence.UNQUALIFIED` (`OpenCode limits: withheld, see Settings` on both surfaces,
     with the switch's other values on the opened row and `/limits`) and makes zero account
     requests. Turning the switch off again takes the row away and leaves other providers
     untouched.
  3. Once a separately authorized measured sample qualifies the shape, the account reader
     would read the running shared service's 0600 state record, require a loopback URL, verify
     its identity through `/api/info` (pid/version), then issue one bounded, unredirected GET to
     `/api/experimental/usage/limits`, memoized at most once per minute per reader. `data:
     null` becomes `NO_READING` with sign-in; missing, partial, unknown, malformed, denied,
     timed-out or faulted answers become `UNREADABLE`; expired meters/budgets are dropped
     rather than shown; nothing is estimated or invented.
  4. Qualified readings render source (`via OpenCode API`), freshness (`as of …`), each
     window's used percent and reset on both surfaces, preserving neighbour rows and off/
     unreadable states. The reader never reads or copies the Console workspace login, never
     starts the shared service, changes no OpenCode setting and spends no quota. The OD-10 probe
     is a separate explicit opt-in path (`RA_OC_READ_METERED_LIMITS=1` with the live flag) that
     calls the reader's `probe()` and writes a sanitized receipt marked `qualified: false` and
     `live: false`; it must not be repeated as a substitute for qualification.
  5. No OpenCode limit screen or terminal stop evidence has been captured, so OpenCode declares
     no `limit_screen` and no limit-reached event; failed/interrupted events, near-full/stale/
     absent readings and quoted limit messages create no inferred stop. The existing once-only
     lift path (matching stop/window/fresh reset, switch/lock/fresh-composer guards, claim
     before typing, no blind retry) is unchanged; a time-controlled OpenCode replay proves one
     delivery across restart but a simulated lift is regression evidence only and cannot
     qualify a measured reading.
- **Postconditions:** Off makes no account call; on without a qualified sample reports
  `withheld, see Settings` and makes no account call; no account identifier, credential or invented reset
  reaches a surface or fixture; other providers' rows/decisions are unaffected.
- **Side effects:** One preference write in `config.toml` on first Settings use; no provider
  setting, login or credential write; bounded loopback read of the limits route only when the
  shape is qualified, and of the model list whatever the switch says, both with the service's
  recorded password.
- **Failure states and unavailable paths:** No measured sample/OD-10 blocked → unqualified and
  withheld; switch off → no row; `data: null` → no reading/sign-in; malformed,
  partial, denied, timeout or read fault → unreadable; stale reading dims and loses countdown;
  missing terminal/screen evidence → no OpenCode stop or lift qualification. The on label
  states the read, the call and the withheld behavior; doctor reports whether the switch is
  off or on with its cost.
- **Retention:** The preference lives in the owner's config; readings are transient process
  state (60 s memo); the service state record's password is never exposed; the sanitized
  fixture and receipts contain no credentials, URLs, identifiers, transcript or raw responses.
  No quota sample is deliberately induced and no owner login is copied or linked.
- **Confirmation and invariants:** No confirmation in either direction (DEC-169); each row
  also draws the label of the value its press sets, so from off the on label names the read
  and the call before the press; off reads nothing; unqualified windows are withheld from
  display, stop detection and lift; no simulated or fixture reading is labelled live or qualified; source and freshness
  travel with any qualified figure.
- **State ownership:** The owner's config owns the preference. OpenCode's running shared
  service owns the provider login and contacts opencode.ai; this service only reads its own
  loopback record and documented read-only route when qualified. The local token reader owns
  session context from `opencode.db`, read-only. Shared limit policy owns the rendered words
  on both surfaces.
- **Rollback:** Turn the switch off (or delete `limits.opencode_limits_source` from
  `config.toml`) and keep other providers unchanged. Before rolling back below 0.97.0, delete the
  `[limit_accounts]` table, and below 0.86.0 also set the switch to `off` or `usage-api` (or
  delete the key) if it still reads `ollama-cloud`: older versions refuse each and the service
  would not start. Before rolling the code back below
  0.84.0, finish all managed OpenCode sessions, let the service
  publish an empty roster, then stop the service and console. The command below refuses while a
  managed session is still on the shared service or on a private server. Run
  `remote-agents install-agent-hooks --provider opencode --prepare-downgrade` with 0.84.0.
  Keep the service stopped and delete `opencode_limits_source` from `[limits]` first: the Settings row writes it on
  first use and older versions refuse an unknown config key. Re-run
  `remote-agents install-agent-hooks --provider opencode` with the older version so its
  generated plugin matches its parser, and expect existing OpenCode 2 sessions' new controls to
  require a relaunch.
- **Last verified:** 2026-12-16 against branch `opencode-parity-2026-12-14`; Tasks 5.1–5.3
  suites, Stage 5 local gate (182 passed), wide/narrow parity and the opt-in probe marked
  BLOCKED/unqualified. The OD-10 live metered receipt and captured stop evidence remain open
  holds.

## WF-OC-006 — Reconnect a stuck pane

- **Entry:** Session detail on both surfaces, **Reconnect**, offered only for a pane that is
  stuck — `adapters/telegram/sessions.py`, `adapters/tui/screens/sessions.py` — through
  `application/pane_reconnect.py` and the terminal port's `reopen`.
- **Preconditions:** A running managed OpenCode 2 session whose pane draws a question that no
  longer waits: the server holds no pending request for the session or its subagents, and no turn
  runs. Measured on 2.5.1: interrupting a turn that waits on an approval ends both, and the pane
  keeps drawing the question for good.
- **Steps:**
  1. Read the pane, then the pending requests, then the running turn. Wait two seconds and read
     them again. Both looks must agree, because a pane draws an answered question a moment
     longer. Any doubt offers nothing.
  2. The detail says that the pane is stuck, warns that text typed in the pane but not sent is
     lost, and offers **Reconnect**. **Send message** is refused with the same explanation. A
     failed read makes a message wait instead.
  3. Reconnect acts on one press (DEC-169). The warning was shown with the stuck notice, before
     the press. A second press on the same bot button does nothing more.
  4. On the press, read everything again under the session's lock. Then close this one pane and
     open the same conversation again on the same server.
- **Postconditions:** The session keeps its record, name, server and conversation, and its pane
  shows the composer. Every other session is untouched.
- **Side effects:** One pane closed and one opened. Nothing is typed, no request is answered and
  no server is stopped.
- **Failure states and unavailable paths:** Not running, no longer stuck and unreadable each leave
  the pane as it is and say so. A folder or server that cannot be used leaves the pane open. An
  agent that was started again but did not become ready is reported, with the conversation kept
  for the project's history.
- **Retention:** Nothing is stored. An unsent draft is lost (OD-13).
- **Confirmation and invariants:** No confirmation; the stuck notice names the loss before the
  press. No key is ever typed into a stuck pane: it might answer something the owner cannot see.
- **State ownership:** OpenCode owns the conversation and its requests. This service owns the pane.
- **Last verified:** 2026-12-17 against branch `opencode-parity-2026-12-14` using the `stuck pane`
  scenario of `tests/live/test_opencode_shared_service.py` on OpenCode 2.5.1.
