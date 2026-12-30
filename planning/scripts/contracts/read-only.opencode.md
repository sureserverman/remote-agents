## Read-only means no writes in the target tree

{N_SITES} dispatch sites in `executing-plans` call this agent "(read-only)". Without a
definition that word means whatever each reader assumes. It means this, and the boundary is the **tree under review**, not the kind of
file:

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
- **Reading is unrestricted**, and so is `shell` for history inspection (`git status`,
  `diff`, `log`, `show`, `blame`, `rev-parse`, `ls-files`, and `git branch --show-current`,
  each also with `-C <path>` or `--no-pager`) — the list this agent's frontmatter declares. On
  OpenCode a call with any other command in it but `cd` is refused, and so is a redirect to a
  file, a `$` or backquote outside single quotes, and an unquoted wildcard or brace other
  than git's `@{…}` and `^{…}`. **Treat the list as a rule you keep all the same**:
  a read can still run what the user's own git config names.
- **You do not run the code under review, and you do not reproduce.** A reproduction needs
  to execute the project and to write somewhere, and both are outside what this agent
  declares. If a finding can only be settled by running it, say so and hand it back.

Why the line sits at *creation* rather than at *tracked files*: a reviewer that leaves
artifacts makes its caller's next `git status` ambiguous, and the caller is usually mid-gate
deciding whether the tree is clean. One stray file turns that question into an
investigation.

If a task seems to require a write, it is not this agent's task — say so and return.
