# Preflight checks — the machinery behind each one

The trunk (`../SKILL.md` § Phase 2 — Preflight) carries the rule each of these
checks imposes on every run. This file carries the procedure, the worked
reasoning and the reasons behind them — read the entry for the check
you are actually running.

## Baseline: once, and never on a proven tree

Before the baseline runs, read the tree hash: `git rev-parse HEAD^{tree}`.

- **A recorded full pass names this tree hash** → cite it and run nothing. A recorded pass
  is the previous sub-plan's plan-scope pass (the `**Full pass:**` line of its closing note),
  a gate's full pass (its `Stage N green` commit body), or CI's run on a commit with this
  tree (`gh run list --commit <sha>`). The citation gives the commit, the tree hash, the count and the seconds
  (`baseline: cited — plan-scope pass at a1b2c3d, tree 9f8e7d6, 108 suites, 412 s`). The
  calibration re-check takes its timing from those recorded seconds. The citation also
  holds when only code-free commits followed the recorded pass, with both commits and the name-only diff
  (`../../planning-projects/references/test-scope-tiers.md` § A stage that changes no code).
- **No recorded pass names it** → run the baseline once, its output written to a log file
  and its time measured. Read the result from the log. A second run to read the first one's
  output is never made.

## Decisions re-check (the plan's snapshot can be stale)

The decisions register **accretes between planning and execution**. A plan written last
month can be executed against a register that has since gained a constraint, or superseded
one the plan still honors — the same staleness problem the plan's own age signals, applied
to a second artifact.

So Preflight does not trust the recorded section: re-run the scan and diff it.

1. Call the `decisions` skill's `relevant` operation for this project. It digests the
   project's register and any register the configured records resolver lists.
2. Diff the result against the plan's `## Decisions in force`:
   - **New entry in scope** → surface it before Stage 1. It may invalidate a task.
   - **An entry the plan honors is now superseded** → surface it. The plan may be
     implementing a constraint that no longer holds.
   - **Unchanged** → say so in one line and proceed.
3. **A plan with no section** (an older or hand-written plan): report the scan result as
   the working set and proceed. Absence is not exemption.

Surfacing at Preflight is cheap; discovering it at the gate costs a stage. This is a report,
not a stop condition — unless the diff invalidates a task outright, in which case it is a
plan defect and returns to `planning-projects` (`../SKILL.md` § When to revisit earlier steps).

## Calibration re-check (the plan's ceremony can be stale)

A plan froze its review scope and test-scope commands when it was written. Recompute both from
today's rules (`review-scope.md`,
`../../planning-projects/references/test-scope-tiers.md`), use the new values, and say what changed
in one line. **Time the stage-scope command at the baseline run**; over ~5 minutes, narrow it to the
trees the stage's commits touch or depend on (`test-scope-tiers.md` § *A declared stage-scope
command is subject to the same cost threshold*).

**What is never recomputed: the plan's facts** — tasks, their `Test:` fields, what a gate check
proves, `Scope:` sets.

## Changing a gate check

The note beside it says why and keeps the old text: `*(amended, <why> — was: <old text>)*`. A check
that fails because the project is wrong is never changed, and no suite is dropped from one to save
time: that part is `[~]` (`../../honest-gates/SKILL.md`).

**A check that cannot run as written** — a wrong path, a wrong count, a selector that collects
nothing — is corrected once so that it proves the same claim (`../SKILL.md` § Fixing, rule 4), unless
a `Rule wrong-check` entry in the plan says to stop.

## Access probe (hardware and remote targets are proven by I/O, not by environment)

An unset environment variable is not evidence that hardware is missing: the repo's own
deploy script may name the host, and only a gate that tries the connection can tell.

So for every device, board, VM or remote host a task or gate depends on:

1. **Resolve the target from the repo's own deploy, HIL or provisioning scripts** — the
   address, port, user and serial the project already uses — before concluding anything
   from an environment variable. An unset variable is **missing configuration**; only an
   executed probe can report **missing hardware**, and the two have opposite consequences
   for a gate.
2. **Run a probe** (ssh, ping, a serial identity read — whatever the project's scripts do)
   and **record what answered**, verbatim, in the Preflight report.
3. **Nothing answered** → the target is unreachable: Preflight fails on that line, and every
   gate needing it is **BLOCKED**, written `[~]`. **Something answered but was not what was
   expected** (wrong serial, wrong identity, auth refused) → **investigate before excusing**:
   a failed probe is as often the tool's fault as the device's — the probe's own
   `BatchMode=yes` against a password-only host, a defect in the serial comparison — and an
   env-var check reports "no hardware" at every one of them.

Once, at Preflight. `../scripts/probe-device.sh` encodes exactly the split in step 3: it exits 78
when nothing answered, 1 when something answered but was not what was expected, and 0 on
a match, and its `--discover <repo root>` does step 1. Its header is the authority on
its modes. For a toolchain, `../scripts/probe-toolchain.sh android --repo <project root>`
proves the SDK and NDK where the build will look for them, not where the plan says. It
reads literal pins only, and says so when a `compileSdk` comes from a variable or a
version catalog.

## Gate-selector probe (a gate that cannot pass is a plan defect, not a gate failure)

`planning-projects` cross-references every `pytest <file> -k <expr>` in a gate against the
plan's task `Test:` fields at authoring time (its `validate-gate-checks.py` reports
SELECTOR-UNMATCHED). That check is static, because at authoring time the selected tests
usually do not exist yet. **Preflight runs the half that authoring could not**: here, the
tests either exist or are about to be created by a named task.

For every gate check invoking pytest whose target file exists now:

```
pytest --collect-only -q <the check's selector>
```

- **Collects ≥1 test** → fine, proceed.
- **Collects 0, and no task in the plan creates that test** → **plan defect**. Stop and
  return it to `planning-projects` (`../SKILL.md` § When to revisit earlier steps), exactly
  as an invalidated task in the decisions re-check does. The gate cannot pass however well
  the work goes, so discovering it now saves the stage it would otherwise fail at.
- **Collects 0, but a task's `Test:` builds toward it** → expected. Record which task
  satisfies the selector (`gate-selector: Stage 1 gate `-k restart` — created by Task 1.4`)
  so the gate report can say why an empty collection at Preflight was not a defect.
- **Target file does not exist yet** → same as the previous case: name the task that creates
  it, or it is a defect.

**The same probe for the other two runners** the authoring check reads (`validate-gate-checks.py`
reports their unmatched selectors as advisory, because some match tests that already exist —
this is where each one is settled):

- **cargo** — a gate's `cargo test <filter>` is probed with `cargo test <filter> -- --list`
  (the gate's own package and target flags kept), which builds and lists the matching tests
  without running them. It must list at least one test.
- **Gradle** — a gate's `--tests '<pattern>'` must match a test class or method name under the
  project's test source sets. Gradle has no cheap "what would this filter collect" mode, so
  search the sources instead, on the simple name: drop the package (`com.x.FooTest.parses`
  → `FooTest`, then `parses`), read `*` as `.*`, and search every test source set at any
  depth, the root module's included:
  `grep -rlsE --include='*.kt' --include='*.java' '<name as a regex>' $(find . -type d \( -path '*/src/test' -o -path '*/src/androidTest' \))`.

A zero result is a plan defect at Preflight for every runner, exactly as for pytest — and, as
there, a zero that a task's `Test:` builds toward is expected and recorded with the task that
satisfies it.

## Git bootstrap (hard prerequisite for commit-per-task)

Every task commits its own work (`../SKILL.md` § Step 3.3 — Red-Green loop (per task), rule
7), so a working repo must exist before Stage 1:

```
git rev-parse --is-inside-work-tree  →  is this a repo?
├── NO → `git init`, ensure a sane .gitignore, and make an initial commit of the
│        current tree ("chore: initial commit before plan execution") so the
│        first task has a parent. Then offer to create a GitHub remote
│        (`gh repo create <name> --private --source=. --remote=origin`) — create
│        it only on user confirmation (an owner decision naming the remote,
│        one `owner-decision.py match --at preflight` lists, is one); never
│        push a repo public without consent.
│        Execution proceeds locally whether or not a remote is created.
└── YES ↓
On main / master?  → do NOT execute here. Create a feature branch (or worktree)
                     per the Safety rails before Stage 1.
Working tree dirty with unrelated changes? → surface them; don't sweep them into
                     the first task's commit.
```

**A worktree goes inside the repository**, at `<main checkout>/.claude/worktrees/<topic>`
on the run's branch, never beside it: a folder in the projects root is listed as a project
by every tool that scans it. First, from the main checkout, when `git check-ignore -q
.claude/worktrees/<topic>` exits 1 (not ignored), append `/.claude/worktrees/` to the file
`git rev-parse --git-path info/exclude` names (`.git` may be a file). The run that creates
a worktree removes it at close-out (`close-out.md`).

A missing remote is **not** a stop condition — local commits are the unit of
record. Only an un-initializable repo (e.g. read-only filesystem) blocks here.
