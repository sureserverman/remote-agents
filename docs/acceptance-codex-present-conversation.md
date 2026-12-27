# Acceptance: a Codex conversation changed in its pane (2026-12-27)

Backlog-sweep Sub-plan 3, Task 1.1 — the measurement behind BL-180.

Codex 0.180.0 with a short private `CODEX_HOME`, its own shared daemon, the service's generated
hooks, and a stand-in model on 127.0.0.1. No account or login was used and no quota was spent.
Each pane ran on a private tmux server opened by `scripts/dev/drill_tmux.sh`, with a throwaway
`HOME` and `TMUX_TMPDIR`; every Codex process and home was retired afterwards and
`python3 scripts/dev/reap_drill_leftovers.py --check` reported nothing.

## Preset on a new thread

The old thread's preset was set the way the service sets it: `thread/settings/update` over the
shared daemon, with no permission flag on the launch. The policy is what the next turn's
`turn_context` recorded in its rollout.

| Case | `approval_policy` | sandbox | `approvals_reviewer` |
|---|---|---|---|
| First turn, no preset applied | `on-request` | `read-only` | `user` |
| Old thread after the service set Full access | `never` | `danger-full-access` | `user` |
| Thread opened by `/new` | `on-request` | `read-only` | `user` |

Verdict (settings): a thread opened by `/new` does not keep the preset set on the old thread; it runs with the configured default (`on-request`, `read-only`, `user`), not the old thread's Full access.

## Mark after `/new` and `/resume`

One managed session in one folder, its hooks writing the conversation mark under the spool's
`conversations/<session>`.

| Moment | Conversation mark |
|---|---|
| After the first turn | first thread |
| Just after `/new` (before a turn in the new conversation) | first thread, unchanged |
| After the first turn in the new conversation | new thread |
| Just after `/resume <first>` (before a turn) | new thread, unchanged |
| After the next turn in the resumed conversation | first thread |

Verdict (mark): the conversation mark changes on the first turn submitted in the new or resumed conversation, never at `/new` or `/resume` itself.

## Two Codex sessions in one folder

Two managed sessions A and B started in the same folder, A first, then B. Their first turns
wrote their own threads to their own marks (`A` → A's thread, `B` → B's thread). When A then
typed `/new` and ran a turn, its new thread was minted after B had started: the hook attributed
that thread to B by the folder-and-time rule. After A's `/new` turn, A's mark still named A's
old thread, while B's mark named A's new thread.

So two sessions in one folder do not each write only their own conversation: a thread the older
session opens after the newer one started lands in the newer session's mark, overwriting it.

Not measured: `/fork`, a subagent or reviewer thread, `/resume` from another session's pane, a
preset applied to `/new` through the pane's own controls rather than by the service, and any
Codex version other than 0.180.0.
