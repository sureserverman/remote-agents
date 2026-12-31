# Review scope and the opt-out rules

How many agents a run pays to check its work. Declared once at Preflight, from the plan's
**cumulative diff**, and repeated in each gate report. Undeclared is `standard`.

| Scope | When | Code review | Demo |
|---|---|---|---|
| **none** | docs, config, comments or version bumps only, and none of that prose states what a command, flag, exit code, default or path does | — | — |
| **light** | no new behavior, or under ~200 changed lines in ≤5 files; docs that state such facts | one, over the whole plan diff, before close-out | — |
| **standard** | everything else | one per stage, at its gate; one over the whole diff for a Direct or Light plan | one, at the plan's last gate |

- Read it top-down; the first row that fits wins. Size alone never moves a plan up.
- **A diff that touches security, authentication, data deletion, a public API or a schema is
  `standard`, however small.** That names a path the diff touches, never what the project is about.
- An older plan's `high` runs as `standard`, and a task's `Review: required` adds nothing: the
  stage's review reads that task's diff.
- On a master, each sub-plan has its own scope. The master's close-out adds no review of its own:
  the last sub-plan's demo covers the master's Goal.
- If the diff turns out larger or riskier than it looked, move up and say so. Never move down quietly.

No other agent checks anything on schedule. The decisions check is read by the executor; the plan's
tests and gate checks run at every scope.

## Opting out

A review the scope calls for is skipped for one of two reasons:

- **The owner said so** — quote their words and where they said them
  (`Review skipped — owner, Preflight: "don't bother with the reviewer on this one"`). A
  `Review: skip` field that was in the plan before the run started counts; one the run added does not.
- **The diff is trivial or holds no code.**

"I judged it unnecessary" is not a reason. A reviewer that cannot be dispatched is not one either:
that is a Stop condition (`../SKILL.md` § Stop conditions), and the owner chooses. If they allow the
run to review its own work instead, the gate report says so and quotes them.
