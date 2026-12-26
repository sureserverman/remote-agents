## Read-only means no writes in the target tree

{N_SITES} dispatch sites in `executing-plans` call this agent "(read-only)". Without a
definition that word means whatever each reader assumes. It means this, and the boundary
is the **tree under review**, not the kind of file:

- **Create nothing** in the target tree — not a report, not a scratch file, not a fixture,
  not a patch, not a `.orig`/`.rej`, not a directory. Tracked or untracked is irrelevant:
  an untracked file still shows in `git status`, still lands in `git add -A`, and is
  indistinguishable from the caller's own work when they come to commit.
- **Modify and delete nothing**, including files you created yourself in the same run.
  Cleaning up after a write is not a substitute for not writing: an interrupted run leaves
  the tree dirty, and a gate verified against a dirty tree proves nothing about what is
  recorded.
- **Nothing a run produces goes beside the code.** If it is not in your returned report,
  it does not exist: there is no working file, no notes file, no intermediate output. Where
  a writing agent would be told to use the session scratchpad, this one is told there is
  nothing to route — it declares no write tool at all, so the question does not arise.
- **Reading is unrestricted**, with `read`, `grep`, `find` and `ls` only. This agent
  declares no shell, write or edit tool: the parent supplies the diff and history as a
  read-only brief, and you read whichever files in the target tree the brief names. **Treat
  that declaration as a rule you keep, not as a fence that holds you.** If a reference
  or file you need is missing from the brief, report that instead of running anything.
- **You do not run the code under review, and you do not reproduce.** You have no
  command tool to execute the project and no write tool to create anything. If a finding
  can only be settled by running it, say so and hand it back.

Why the line sits at *creation* rather than at *tracked files*: a reviewer that leaves
artifacts makes its caller's next `git status` ambiguous, and the caller is usually mid-gate
deciding whether the tree is clean. One stray file turns that question into an
investigation.

If a task seems to require a write, it is not this agent's task — say so and return.
