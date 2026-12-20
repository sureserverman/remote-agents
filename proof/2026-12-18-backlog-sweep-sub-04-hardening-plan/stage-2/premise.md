# Stage 2 premises — 2026-12-18-backlog-sweep-sub-04-hardening-plan

Goal: a plan run hands off into a new branch in another repository, and a note rollover works for a project registered below its repository's top.
Risk: MEDIUM — the branch check decides where an unattended session starts.

Outcomes:
- Works: a handoff into a branch that does not exist yet in another repository opens its successor there, and the successor creates the branch
- Works: "Rollover with a note" on a Codex session working in a subfolder of a repository writes the note and hands over
- A handoff naming another existing branch, a detached checkout, or an absent branch in the same repository → refused `branch-mismatch`, as today
- A project whose path holds a space, a quote or a `$` → the note rollover fails `no-handoff-root` and the notice says the folder name cannot be typed safely
- A note request that went stale → the notice names how long that case waited

These Outcomes are what `Stage N green` is checked against. Changing one after
this point needs the owner's words in its amendment note: owner, <date>: "<words>".

One entry per thing the Goal, Outcomes or Risk assume about what the code does
not control (the platform, another app, a permission, the engine, a service).
Check each on the real environment before building on it. Verdict: holds, false,
or not checkable here — <why>. A false premise is a Stop condition.

## Premise 1
Assumption: git's own branch-name rule (`check-ref-format --branch`) is what decides whether a frozen branch can be created in the destination (Task 2.1, the Risk line).
Checked: 2026-12-20, git 2.43.0 on this host: `git check-ref-format --branch` on `a/b`, `bad..name`, `ends.lock`, `-leading`, `has space`, `feature/next`.
Result: `a/b` and `feature/next` are echoed back; the other four are refused "is not a valid branch name".
Verdict: holds

## Premise 2
Assumption: a session working below its repository's top has that folder recorded (`session_folders`), so the note folder can be made there (Task 2.2).
Checked: 2026-12-20, read-only `sessions.sqlite3`: every distinct `session_folders.folder` against `git -C <folder> rev-parse --show-toplevel`.
Result: 68 recorded folders; none lies below its repository's top on this host — no project here is registered at a subfolder.
Verdict: not checkable here — no subfolder project exists on this host; Task 2.2's tests build one in a real repository.
