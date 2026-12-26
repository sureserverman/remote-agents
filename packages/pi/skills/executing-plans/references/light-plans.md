# Light plans

How `executing-plans` runs a `*-light-plan.md`: one stage of 2–5 tasks with one gate. Format:
`../../planning-projects/references/light-plan-format.md`. It runs through the normal flow with
these differences:

1. **Preflight is the git bootstrap and a green baseline.** Cite a recorded pass on this tree, or
   run it once (`preflight-checks.md` § Baseline: once, and never on a proven tree).
2. **Every task runs inline**, in listed order; honor a `Depends on`.
3. **One code review of the whole plan diff**, after the last task and before the gate, at `light`
   and `standard`. The demo follows the scope too (`review-scope.md`): at `standard`, for a stage
   with `**Outcomes:**` that no gate command decides.
4. **One full suite run.** Land the review's fixes first, then run it at the gate; that run is the
   close-out run as well. A later fix is proven by the tests of what it touched, not by another full
   run.
5. **Close-out is one stated version bump** with its mirrors, the backlog items the plan closes, and
   the `**Completed:**` line.

Everything else is a Standard plan's: Status flips, a commit per task, the cycle budget, `../SKILL.md` § Fixing,
the Stop conditions, one handoff note at the gate.
