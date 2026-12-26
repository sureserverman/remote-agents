# Acceptance: OpenCode's session permission rules (2026-12-22)

Project-first Sub-plan 6, Task 1.3. Real OpenCode, a stand-in model, no login.

Verdict: rules hold
Evidence: the tables below.

## What was done

- **OpenCode 2.6.4**, `opencode serve` on a free loopback port, in a scratch home. The owner's service,
  database and login were not used.
- The model was a small program on this host that answers a prompt with one named tool call. OpenCode
  decided whether to ask. An answer to every ask was `reject`.
- Rules were sent as `permissions` on `POST /api/session`, or `PATCH /api/session/{id}`.
- "Ran" for an edit and a command means the file they write was there afterwards.

## The rules, and what was asked about

| Preset | Rules sent |
| --- | --- |
| Ask me | `ask` on `*` for `edit`, `shell`, `webfetch`, `websearch`, `*_*` |
| Full access | `allow` on `*` for `*` |
| Agent's own configuration | none |
| Approve for me | none exists; not declared |

Against an empty configuration:

| Call | None | Ask me | Full access |
| --- | --- | --- | --- |
| Edit | ran | asked | ran |
| Shell command | ran | asked | ran |
| Read in the project, `grep` | ran | ran | ran |
| Read outside the project | ran | asked (`external_directory`) | ran |
| Web fetch, web search | not asked | asked | not asked |
| MCP tool, direct and through `execute` | ran | asked (`<server>_<tool>`) | ran |

The Ask me and Full access columns were the same against a configuration that allows everything. Two
other configurations differ, because the last matching rule wins and a session's rules come last:

| Configuration | Ask me | Full access |
| --- | --- | --- |
| Asks about everything | also asks about reads | asks about nothing |
| Denies the shell and one file | asks about the command; **the file stays denied** | **runs the command and reads the file** |

So Ask me turns a denied command into a question, which the owner can allow. It holds only `ask` rules: an `allow` for reads would undo a denied file. Asking about every
action (`ask` on `*` for `*`) was tried and asks about each read and `grep` too.

**Full access lifts denials.** A session of the plan agent, which may not edit, wrote the file under it.

## How rules behave on a session

- They are kept when the server restarts, and a child session asks as its parent does.
- `POST` with an existing id answers 200 and leaves its rules unchanged, so a resume uses `PATCH`.
- `PATCH` with `[]` clears them. `PATCH` with `null` changes nothing.
- **A conversation opened with `/new` in the pane has no rules.** From a session on Ask me, its first
  command ran unasked. The old conversation kept its rules.
- A saved "Always allow" answers a later ask: OpenCode's own documents say so; it was not measured.

## Through this project's code

`OpenCodeSessionRules` created the session, then a real pane joined it (`opencode --server … --session
…`, private tmux socket) and a prompt was typed. Ask me: the pane drew `△ Permission required` for the
command and for the edit, and neither file was written. Full access: the command ran.

## 2.6.7

Measured 2026-12-26 on **OpenCode 2.6.7**, in scratch homes with a local loopback model, no
login, as above.

- **Rule actions still are `allow`, `ask` and `deny` only.** `PATCH /api/session/<id>` accepted
  each of those three (`204`). `review`, `auto`, `approve`, `always` and `never` were all refused
  with `400 InvalidRequestError: Expected Permission.Effect at ["permissions"][0]["effect"]`:
  there is still no rule action that reviews a request.
- **`--auto` only approves permissions that are not explicitly denied.** With a `permissions`
  rule `ask` on `shell` in the scratch home's `.config/opencode/opencode.json` (and the deny
  case set the same way) and a local model asking for `touch proof-ran`, `opencode run
  --standalone --model proof/proof --auto` ran the command under `ask` (file created, exit 0).
  Under `deny` it did not run even with `--auto`. Without `--auto`, the same non-interactive run
  refused the ask (auto-rejected, file not created). `--auto` is not a reviewing mode: it
  approves what no rule denies and never inspects the request.
