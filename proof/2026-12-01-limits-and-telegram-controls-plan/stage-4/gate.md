# Stage 4 verification

**Closed with the native Cursor timeout accepted by the owner on 4 December 2026 (OD-2).** The sole failing test stopped inside Cursor’s native workspace trust screen before the application could request its graceful stop. The same screen timed out on the baseline.

The final checks ran on `a5e57c46`, tree `a15c3333e3465255aa016e354a39caecda6743c4`, in the feature worktree. The project version is 0.75.0 on this branch. The tests used umask 0022, the qualified staged-planning fixture, a writable native Cursor home and disabled private Telegram and optional live acceptance.

| Check | Observed result |
| --- | --- |
| Combined fixture journey and frontend contracts | 117 passed in 22.05s |
| Full clean suite | 1 failed, 11028 passed, 174 skipped, 44 warnings in 1639.96s (0:27:19) |

The first full run on `b37bd457` found six failing assertions. Two detected the same SQLite import crossing an architecture boundary. The other four concerned the retired inline footer, a missing Resume capability in a test fixture, inventory headings mixed into the window-gauge test and the migration count. Commit `871bf053` repaired them and fixed recovery after the final acknowledgement is lost or F6 closes the original first. The next full run found one additional architecture violation on the new closed-source branch. Commit `a5e57c46` moves the closed-state predicate onto the session record for both Fresh and session listing. The focused recovery and visibility run passed 362 tests. A full run on the corrected tree was interrupted before a result. The complete run above used a dedicated verification socket.

## Native Cursor qualification

Cursor Agent 2026.12.02-5c6ebdc reported a logged-in session, accepted the trust key and wrote the temporary workspace trust marker. Its native pane continued to display “Trusting workspace…” past the 60-second readiness deadline. The test never reached the call to graceful_stop.

| Same native test | Observed result |
| --- | --- |
| Feature branch full suite | Timed out during workspace trust |
| Feature branch in isolation | 1 failed in 61.43s |
| Baseline 8a11c271 in isolation | 1 failed in 61.38s at the same readiness check |

The Cursor adapter, pane classifier and native test are identical to the baseline. The earlier full runs on b37bd457 and dbd9f2c1 passed this native case. No provider settings or tests were changed to obtain a different result. Both authorized Stage 4 repair rounds have been accounted for. The owner selected option 1 and accepted this specific failure for close-out using the recorded full-suite result.

## Running fixture capture

The keyboard is the serialized outbound Bot API payload. The console text is the painted Textual pane. All three session IDs belong to disposable SQLite records. The dictionary prints the confirmed source, the other session in the project and the replacement in launch order.

```text
Keyboard {"is_persistent": true, "keyboard": [[{"style": "primary", "text": "Sessions"}, {"style": "primary", "text": "Limits"}], [{"style": "success", "text": "Launch"}, {"text": "Resume"}], [{"text": "Settings"}]], "resize_keyboard": true}
TUI pane
5h         week               vs pace
codex  ░░░░░░░░   ░░░░░░░░░░░░░░░░  no reading yet
codex · Banked resets · 3 held
via fixture
Weekly × 2 · expires 01 Jan 2027, 12:00 GMT
Session × 1 · no expiry
Claude Remote Control · unavailable
Codex Remote Control · unavailable
Telegram Limits
<b>Limits</b>
<b>codex</b>
<code>no reading yet</code>
<code>Banked resets · 3 held</code>
<code>via fixture</code>
<code>Weekly × 2 · expires 01 Jan 2027, 12:00 GMT</code>
<code>Session × 1 · no expiry</code>
Affirmative request Codex does not expose the hook versions held by this open review. Open the native pane and select Review hooks to inspect and trust them there.
Decline Codex continued without trusting the reviewed hooks. Its composer is open. The thread binding is unverified. Bound operations may still be waiting.
Session outcomes {'f89dc3b2-8874-4b81-9834-bcf22f1e70f7': 'ended', '3b604d27-3155-413a-9a90-cab0bea72e6a': 'running', 'dae64f4a-4ecd-5ff5-a2ba-aada85cb785f': 'running'}
```

## Review and conformance

| Scope | Evidence and disposition |
| --- | --- |
| Task 4.1 | Tier 1 reviewed the selected-session route. A guided-input loss was corrected and the reviewer approved the repair. The task ran 233 tests and the source-idle guard mutation failed its check as expected. |
| Stage 4 | Two independent Tier 2 reviews of `d07e1468..b37bd457`. One approved with a missing Sources section in its review catalog. The other found post-close acknowledgement recovery needed work. A separate reviewer approved `b37bd457..871bf053` after a red regression and an additional test where F6 had already closed the original. The same reviewer approved the final lifecycle and documentation repair in `dbd9f2c1..a5e57c46`. |
| Evaluation | The independent evaluator recorded all eight outcomes in demo.md and qualified the handset and account observations separately. |
| DEC-011, 078, 080, 082 and 099 | The bot binds mutation tokens to owner, chat and message, rechecks the selected pane, and keeps hook answers apart from relayed text and folder trust. Declining a hook review leaves the session running. |
| DEC-043, 061, 070 and 087 | Claude and Codex interpret their own inventory. Both UIs render shared limits rows with provenance. Claude's network read retains its opt-in condition. |
| DEC-032, 151 and 152 | The canonical register records OD-1 and the keyboard amendment. Persistent destinations have their own carrier. Record-specific controls retain their inline message binding. |
| DEC-150 | The canonical amendment covers Telegram. Both entry points use the same source, folder, effective permissions and successor checks. F6 additionally verifies desktop focus. SQLite binds the pair in the same transaction as the launch claim. |

## Workflow and backlog audit

| Workflow | Audit of 8a11c271..a5e57c46 |
| --- | --- |
| WF-CONT-001 and 002 | Present. Settings and launch/resume still use the shared permission resolver. Fresh uses the resolved source preset and stores its confirmed value. |
| WF-CONT-003 and 005 | Untouched. Frozen routing and finished-envelope consumption remain in RolloverPass. |
| WF-CONT-004 | Present. The Resume picker retains its capability gate and catalogue refresh. SessionService.resume remains the folder-bound entry point. |
| WF-CONT-006 and 007 | Present. Permission and note-rollover entries remain on the selected session's card and call their existing use cases. |
| WF-CONT-008 | Modified as declared. The updated block records the Telegram entry, successor-first presentation, guarded close and recovery alongside the F6 focus checks. |

The role assignments and verdicts are in the gate commit body. The worktree has no hook-generated dispatch log, so review-ledger-check returned NOT RUN for its independent log cross-check. The review verdicts were received directly from the named agents. The plan-wide dispatch check returned 0 of 0 rostered tasks dispatched. All eight implementation tasks ran inline as planned. No backlog item was identified for closure. The branch-local version change adjusts the same six mirrors as the preceding version bump.

## Qualifications

The account observations are dated in the Stage 1 report. Codex reported one credit with a matching expiry. Claude returned an empty list on a successful preflight read. The final paired render lacked a fresh Claude reading. Positive Claude grants and partial inventories were exercised with fixtures. See ../stage-1/demo.md.

On Codex CLI 0.173.0, the disposable native trials demonstrated remote decline and a still-running process. The current configuration cannot identify the frozen hook versions behind an open review. Telegram therefore refers affirmative trust to the native pane. See ../3.1/native.md.

An actual handset is still needed to check persistent portrait placement and colors, opening Limits while retaining an unsent Telegram draft, and landing on the intended session after Fresh.

## Full-suite skips

Pytest reported the following reasons. Counts are combined when several tests reported the same reason.

| Cases | Reason |
| ---: | --- |
| 85 | BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled |
| 22 | not a modal |
| 13 | BLOCKED: native acceptance was not requested |
| 11 | BLOCKED: REMOTE_AGENTS_LIVE_ACCEPTANCE is not enabled (spends agent turns) |
| 5 | profile was not selected |
| 3 | unsupported by declaration: no permission presets; the registry declares None [requirements.py] |
| 3 | unsupported by declaration: turns run in the pane; the registry declares None [requirements.py] |
| 3 | unsupported by declaration: its hooks see every ask; draws no approval title [requirements.py] |
| 3 | unsupported by declaration: no curated permission preset mapping [requirements.py] |
| 2 | BLOCKED: claude_profile_not_selected |
| 2 | BLOCKED: codex_profile_not_selected |
| 2 | BLOCKED: not asked for; run with REMOTE_AGENTS_FIRST_LOOK_CAPTURE=1 |
| 2 | BLOCKED: the launchd drill can only run on macOS |
| 2 | BLOCKED: not asked for; run with `-m live_acceptance` or REMOTE_AGENTS_LIVE_ACCEPTANCE=1 (a real Claude run, up to 15 minutes) |
| 2 | BLOCKED: not asked for; run with REMOTE_AGENTS_LIVE_ACCEPTANCE=1 (a real Claude and Codex turn each) |
| 2 | unsupported by declaration: opencode raises no folder-trust dialog at all; the registry declares None [requirements.py] |
| 1 | ORPHANED is the one state that does not use its own value |
| 1 | opt-in: run with `-m live_network` |
| 1 | no systemd user manager answers here (needs XDG_RUNTIME_DIR and a login) |
| 1 | opt in to the isolated model-free native qualification |
| 1 | BLOCKED: Telegram environment is not loaded |
| 1 | BLOCKED: cursor-agent_profile_not_selected |
| 1 | unsupported by declaration: no handoff writer ported to opencode (BL-123); the registry declares None [requirements.py] |
| 1 | unsupported by declaration: no handoff writer ported to cursor (BL-123); the registry declares None [requirements.py] |
| 1 | unsupported by declaration: claude's toggle is a pane action, not a host one; the registry declares None [requirements.py] |
| 1 | unsupported by declaration: opencode has no remote control; the registry declares None [requirements.py] |
| 1 | unsupported by declaration: cursor has no remote control; the registry declares None [requirements.py] |
| 1 | unsupported by declaration: no limit sentence measured for opencode; the registry declares None [requirements.py] |
