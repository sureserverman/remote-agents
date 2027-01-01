"""Every kit skip is a declaration's doing — the reconciliation is derived, not eyeballed.

One skip per UNSUPPORTED declaration plus one per CONDITIONAL declaration whose condition
is unmet (the capability wired None). The Stage 1 gate performed the live reconciliation
once — summed the run's SKIPPED report and compared it to this derivation (6 == 6) — and
what stands guard afterwards is this pin: a declaration change moves the derived number and
fails here, prompting the gate's summed-grep comparison to be re-run rather than trusted.

**9 -> 8 on 2026-09-06**, and the pin doing its job is the record of why: opencode's `hooks`
stopped being an UNSUPPORTED declaration when the provider gained a plugin installer, so one
skip became one driven contract test. The number was re-derived and the live comparison re-run
at that stage's gate, which is exactly the prompt this assertion exists to produce.

**8 -> 9 on 2026-09-09**, the same mechanism in the other direction: `trust_dialog` joined the
descriptor and `opencode` declares it UNSUPPORTED, because it raises no folder-trust dialog on
any host measured. It caught something on the way, which is the better half of the record: the
first version of `test_trust_dialog_contracts.py` wrote its own `if state is UNSUPPORTED`
branch instead of calling `drive_or_skip`, so the derivation said 9 while the run reported 8 --
a declared skip that never became a skip. The test was moved onto the kit's own idiom and the
live comparison re-run (9 == 9).
"""

from __future__ import annotations

from requirements import DECLARATIONS, Requirement

from remote_agents.adapters.agents.registry import provider_descriptors


def expected_skips() -> int:
    skips = 0
    for descriptor in provider_descriptors():
        for capability, (state, _reason) in DECLARATIONS[str(descriptor.profile_id)].items():
            if state is Requirement.UNSUPPORTED:
                skips += 1
            elif state is Requirement.CONDITIONAL and getattr(descriptor, capability) is None:
                skips += 1
    return skips


def test_the_skip_count_is_fully_accounted_for() -> None:
    # 9 -> 12 on 2026-09-28: `limit_screen` joined the capability set declared for codex,
    # opencode and cursor-agent as unsupported (Sub-plan 1 Task 2.1 of the limit-lifecycle plan).
    # 12 -> 10 the same day: Task 2.2 declared codex's and cursor-agent's.
    # 10 -> 9 on 2026-10-09: cursor-agent's `hooks` became SUPPORTED (BL-106), so one declared
    # skip became a driven contract test. The live run, re-summed that day, reported 10 SKIPPED
    # lines from these 9 declarations: opencode's one `trust_dialog` declaration skips two tests.
    # 9 -> 5 on 2026-10-10: every vertical declared its hook licence in `activity` (BL-050), so
    # four CONDITIONAL skips became driven contract tests. The live run, re-summed that day,
    # reported 6 SKIPPED lines from these 5 declarations, for the same opencode reason.
    # 5 -> 7 on 2026-10-16: `adopt_template` joined the capability set, declared unsupported
    # for opencode and cursor-agent, which have no ported handoff writer (Sub-plan 4 Task 1.1 of
    # the codex-rollover plan). The live run, re-summed that day, reported 8 SKIPPED lines from
    # these 7 declarations, for the same opencode reason.
    # 7 -> 10: only Codex publishes managed permission presets.
    # 10 -> 13 on 2026-11-12: `thread_permissions` joined the capability set, declared
    # unsupported for claude, opencode and cursor-agent (Task 1.2 of the codex-permissions-on-
    # the-daemon plan). The live run, re-summed that day, reported 14 SKIPPED tests from these 13
    # declarations, for the same opencode reason.
    # 13 -> 16 on 2026-11-18: `daemon` joined the capability set, declared unsupported for
    # claude, opencode and cursor-agent, whose turns run in the pane (BL-147, DEC-140).
    # 16 -> 19 on 2026-11-20: `action_required_title` joined the capability set, declared
    # unsupported for claude, opencode and cursor-agent, whose hooks see every ask (BL-131).
    # 19 -> 20 on 2026-12-06: `screen_check` joined the capability set, declared unsupported
    # for cursor-agent, which needs a login (OD-1; Task 2.1 of the screen-change-hardening plan).
    # The live run, re-summed that day, reported 24 SKIPPED tests from these 20 declarations:
    # opencode's `trust_dialog` skips two tests and cursor-agent's `screen_check` four.
    # 20 -> 23 on 2026-12-08: `confirm_resume` joined the capability set, declared unsupported
    # for claude, codex and opencode, which resume an id their own catalogue listed (Task 4.2
    # of the grok-build-migration plan). No kit test drives it -- Grok's check is covered by
    # `tests/unit/adapters/agents/cursor/test_grok_resume.py` -- so these three add no
    # SKIPPED test: the kit's run reports 12 SKIPPED that day.
    # 23 -> 26 on 2026-12-15: `runtime` joined the capability set and is declared unsupported
    # for claude, codex and cursor-agent -- none of them runs a server outside its pane. No kit
    # test drives the field, so the three add no SKIPPED test; the kit's run is unchanged.
    # 26 -> 27 on 2026-12-18: `limits_source` joined the capability set, declared unsupported
    # for codex, which has no limits switch (ARCH-10, pluggable-frontends Sub-plan 2 Task 2.1).
    # `test_limits_source_contract` drives it, so codex adds one SKIPPED test.
    # 27 -> 30 the same day: `remote_control_default` joined the capability set, declared
    # unsupported for codex, opencode and cursor-agent (Task 2.2). Its contract drives it, so
    # the three add three SKIPPED tests.
    # 30 -> 29 on 2026-12-20: opencode's `adopt_template` became SUPPORTED once staged-planning
    # shipped its handoff writer (rollover-root-causes Sub-plan 5 Task 1.1, DEC-SP-039), so one
    # declared skip became a driven contract test.
    # 29 -> 32 on 2026-12-20: `programs` joined the descriptor (backlog-sweep Sub-plan 3 Task 1.1,
    # BL-154). Only cursor-agent declares it; claude, codex and opencode declare it UNSUPPORTED,
    # and `test_program_contracts.py` drives it through `drive_or_skip`, so they add three
    # SKIPPED tests.
    # 32 -> 31 on 2026-12-22: `cursor-agent` is Grok Build alone (project-first Sub-plan 3
    # Task 1.2), and `programs` became `program`. Its `adopt_template` and `screen_check` became
    # SUPPORTED and its `limit_screen` UNSUPPORTED (BL-112).
    # 31 -> 34 the same day: `context_screen` joined the capability set, declared unsupported for
    # claude, codex and opencode, which keep their figures in files of their own (project-first
    # Sub-plan 5 Task 2.2). Its contract drives it, so the three add three SKIPPED tests.
    # 34 -> 36 on 2026-12-22: `permission_presets` became SUPPORTED for claude, opencode and
    # cursor-agent, and the three ways to say one are three capabilities, of which each provider
    # declares exactly one: `launch_permissions` adds two and `server_permissions` three (project-
    # first Sub-plan 6 Tasks 1.1 and 1.3). Their contracts drive them.
    # 36 -> 39 the same day: `turn_interrupt` joined the capability set, declared by codex alone
    # (project-first Sub-plan 6 Task 2.1), and 39 -> 37 with cursor-agent's key and claude's
    # (Tasks 2.2, 2.3). Its contract drives it.
    # 37 -> 38 on 2026-12-23: `ask_answers` joined the capability set, declared by all but OpenCode
    # (project-first Sub-plan 7). Its contract drives it.
    # 38 -> 62 on 2026-12-23: Pi joined with every capability declared unsupported, each until
    # the change that wires it (the Pi plan, Task 2.1). 62 -> 61 the same day: its `sessions`;
    # 60, its `composer`; 59, its `trust_dialog`; 57, its `hooks` and `activity`; 56, its
    # `turn_interrupt`; 54, its `usage` and `context_screen`; 53, its `screen_check`.
    # 53 -> 77 on 2026-12-23: Antigravity joined the same way (the Antigravity plan, Task 2.1).
    # 77 -> 74 the same day: its `sessions`, `composer` and `trust_dialog`. 72 on 2026-12-24: its
    # `hooks` and `activity`; 71, its `action_required_title`;
    # 70, its `turn_interrupt`; 69, its `context_screen`; 67, its `permission_presets` and
    # `launch_permissions`; 66, its `ask_answers`; 64, its `usage` and `limits_source`;
    # 63, its `remote_control`; 62 on 2026-12-25, its `remote_control_default`.
    # 62 -> 67 on 2026-12-26: `key_store` joined the capability set, declared by OpenCode alone
    # (settings-and-limits-redesign Sub-plan 2 Task 3.2). No kit test drives it -- the store's own
    # unit tests do -- so the five add no SKIPPED test.
    # 67 -> 66 the same day: Pi declared its own (Sub-plan 3 Task 1.1).
    # 66 -> 71 on 2026-12-28: `live_permissions` joined the capability set (backlog-sweep
    # Sub-plan 4 Task 1.1); codex declares it, the other five are UNSUPPORTED for now and
    # `test_permission_preset_contracts.py` drives it through `drive_or_skip`.
    # 71 -> 70 the same day: OpenCode declared its live applier (Sub-plan 4 Task 2.2), so its
    # skip became a driven contract test.
    # 70 -> 69 the same day: Claude declared its live applier (Sub-plan 4 Task 3.3), so its
    # skip became a driven contract test.
    # 69 -> 68 the same day: Grok declared its live applier (Sub-plan 4 Task 4.2), so its skip
    # became a driven contract test.
    # 68 -> 67 the same day: Grok declared its panel-driven remote control (backlog-sweep
    # Sub-plan 6 Task 3.1), so its skip became a driven contract test.
    # 67 -> 66 on 2026-12-29: Pi declared its adopt_template (backlog-sweep Sub-plan 7 Task 2.1),
    # measured adopting on 1.12.0, so its skip became a driven contract test.
    # 66 -> 65 the same day: Antigravity declared its adopt_template (Task 2.2), measured
    # adopting on 1.6.4, so its skip became a driven contract test.
    # 65 -> 70 on 2026-12-29: `loaded_threads` joined the capability set (review-fixes Task 2.3);
    # codex declares it, and `test_permission_preset_contracts.py` drives it for the other five.
    # 70 -> 76 the same day: `message_route` joined the capability set (message-routes Sub-plan 1
    # Task 1.1), declared unsupported for all six until the change that wires each.
    # 76 -> 75 the same day: OpenCode declared its route (Task 2.2), so its skip became a driven
    # contract test.
    # 75 -> 74 on 2026-12-30: Codex declared its route (Sub-plan 2 Task 2.1), so its skip became a
    # driven contract test.
    # 74 -> 73 on 2026-12-30: Pi's `message_route` (message-routes Sub-plan 3 Task 2.1).
    # 73 -> 77 on 2026-12-30: `compact` joined the capability set (message-routes Sub-plan 4 Task
    # 3.2); Codex and OpenCode declare it.
    # 77 -> 82 the same day: `thread_watch` joined the capability set (Sub-plan 6 Task 2.2),
    # declared by Codex alone. No kit test drives it -- the reader's own unit tests do -- so the
    # five add no SKIPPED test.
    # 82 -> 87 on 2026-12-31: `standing_card` joined the capability set (agent-state Sub-plan 1
    # Task 4.3), declared by Grok alone and driven by its own unit tests.
    # 87 -> 92 on 2027-01-01: `last_answer` joined the capability set (agent-state Sub-plan 3 Task
    # 4.1), declared by Codex. No kit test drives it -- each reader's own tests do.
    # 92 -> 91 the same day: OpenCode declared its reader (Task 4.2).
    # 91 -> 96 the same day: `telemetry_launch` joined the capability set (agent-state Sub-plan 4
    # Task 2.1), declared by Claude alone and driven by its own unit tests.
    assert expected_skips() == 96, (
        "the kit's skip budget changed; re-derive the gate's grep expectation from this "
        "number rather than editing either side alone"
    )
