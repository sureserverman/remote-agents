# What each agent states about a session's tokens and cost (2027-01-01)

Codex 0.180.0, OpenCode 2.6.7, Pi 1.12.0 and Claude 2.1.358 on Linux, each in a throwaway home with a
stand-in model on 127.0.0.1: no login, no real turn. Request number n was answered with n times a fixed
set of counts, so each sum names the requests in it. Where a model has a price it was set, or is
Claude's own. "On this host" marks sums over the owner's own files, read only, for numbers only.
Grok 2.0.31's file was read. Antigravity was not run.
How an agent's last answer is read was measured beside it: `acceptance-last-answer.md`.

## Verdicts

Verdict (Codex): tokens yes, cost no. The rollout's last `token_count` with an `info` holds the conversation's total in `info.total_token_usage`. The daemon's `thread/tokenUsage/updated` has the same numbers within 2 ms, so neither is newer and the file is enough. Cached input is inside `input_tokens`, and reasoning is inside `output_tokens`. The total goes on through `/compact` and a resume. A helper's use is not in it.
Verdict (OpenCode): tokens and cost yes, from the session's row in `session_v2`, and `GET /api/session/{id}` says the same. `cost` is in dollars. Input excludes cache reads and writes, and reasoning is beside output. After the first turn the row is more than the turn's message: the request that names the session is in it too. A helper has a row of its own, which is not in its parent's.
Verdict (Pi): tokens and cost yes. The `usage` of `message_end` is one message's. Pi hands an extension no ready total, but the sum over `ctx.sessionManager.getEntries()` was the one Pi draws in its footer and in `/session`. `input` excludes the cache, `output` includes reasoning, `cost.total` is in dollars.
Verdict (Claude): cost yes, as an estimate: `cost.total_cost_usd` of the status line's document, in dollars, for the whole session with its helpers. It is 0 after `/clear` and is kept by a resume. The document gives no session total of tokens. The transcript gives them, if each `message.id` is counted once.
Verdict (Grok): no. `meta.json` states no tokens and no cost: its nine keys are ids, folders, a title, dates, a version, an origin and an archive mark (125 files on this host).
Verdict (Antigravity): no. No payload in `docs/acceptance-agy-hooks.md` has a count or a cost. What it states is a share, `ctx 5%`, drawn in its pane (`docs/acceptance-agy-screens.md` § Context mark).

Not measured: a real model or a real bill; Codex's `/fork`, and a helper of the stand-in's (Codex refused its call, so helpers were read on this host); OpenCode's undo, and a model with no price; a Pi provider that states its own bill, and a Pi tool that uses a model; Claude's `modelPricing` setting; a turn that the provider refuses; macOS. Only the bill would need a real turn, and the line does not claim to be one.

## One meaning for "in" and "out"

**In** is what the model read for the first time: input without cache reads, with cache writes.
**Out** is all it wrote, reasoning included.

| Agent | In | Out | Cost |
|---|---|---|---|
| Codex | `input_tokens` − `cached_input_tokens` | `output_tokens` | none |
| OpenCode | `tokens_input` + `tokens_cache_write` | `tokens_output` + `tokens_reasoning` | `cost` |
| Pi | `input` + `cacheWrite` | `output` | `cost.total` |
| Claude | `input_tokens` + `cache_creation_input_tokens` | `output_tokens` | `cost.total_cost_usd` |

What would mislead:

- **Cache reads in "in".** Each request reads the whole conversation again. One Codex conversation on
  this host says 173.1M input, of which 170.3M is cached: 2.8M were new. One of OpenCode says 0.47M
  and 45.8M cached.
- **Claude's `input_tokens` alone.** Nearly all new input is a cache write: 304 against 1.02M in one session.
- **Reasoning added for Codex or Pi** counts it twice. Left out for OpenCode, it is lost.
- **Tokens without the helpers beside a cost with them.** Claude's cost cannot be had without them. So
  the one meaning that fits all is *with helpers*; the places to find them are below.

## Codex

| Moment | The file's total | The daemon's |
|---|---|---|
| after each answer, before the turn ends | the sum of all answers | the same, 1.7 ms later to 0.5 ms earlier; the file was looked at every 2 ms |
| `/compact` | the summary's request is added | the same |
| a listener that joins later | | nothing until the next answer |
| the daemon stopped, `codex resume`, one turn | the old total and the new answer | the same |

- An answer of 1009 new, 307 cached, 97 written, 211 text and 53 reasoning became `input_tokens` 1413,
  `cached_input_tokens` 307, `cache_write_input_tokens` 97, `output_tokens` 264,
  `reasoning_output_tokens` 53, `total_tokens` 1677.
- The same total is written more than once around a compaction. Take the last record, never a sum.
- The request that names the session is another thread's and is in no total.
- On this host, 306 rollouts: no total ever fell, and the last count stood at most 58 kB before the end.
- **A helper has its own rollout**, and its first line has the conversation's id as `session_id` and its
  own as `id`. That held for all 241 on this host: 119 helpers, which also name the parent in
  `source.subagent.thread_spawn.parent_thread_id`, and 122 of Codex's own reviewers (`guardian`), which
  name none. The new input was 30.5M in the conversations, 13.0M in the helpers and 12.3M in the reviewers.
- **A reviewer may start with another one's total.** In 5 of the 122 the first count was a copy of the
  newest count of another reviewer of the same conversation, so its total was more than its own answer.
  Take such a first total off, or the first reviewer is counted twice.

## OpenCode

Prices per million set to 2 in, 30 out, 0.5 cache read, 7 cache write.

| After | Row: input, output, reasoning, cache read | What is in it |
|---|---|---|
| the first turn | 30021, 2103, 303, 9003 | the answer (20014, 1402, 202, 6002) and the naming request |
| a turn with a command | 100070, 7010, 1010, 30010 | both its answers added |
| a turn with a helper | 290203, 20329, 2929, 87029 | its three answers; not the helper's 70049, 4907, 707, 21007 |
| one more turn and a compaction | 710497, 49771, 7171, 213071 | that turn, and the summary's two requests |

- That first answer cost 0.091149: 20014 × 2 + 6002 × 0.5 + (1402 + 202) × 30, in millionths of a dollar.
- With a provider that states cache writes, `tokens_cache_write` held them and `tokens_input` did not.
- The row moves at each answer, also in mid-turn. A fork is a new row that starts at 0, with no parent.
- On this host, 155 sessions: the row was more than its messages in 95, equal in 60 and less in none.
  So read the row, and do not sum the messages.
- **With helpers:** follow `parent_id` down, for a helper can have helpers. Over 92 parents that took
  0.45 ms at most, and turned $25.02 into $40.35.

## Pi

| What happened | `getEntries()` | `getBranch()` |
|---|---|---|
| `/compact`, and `/tree` with a summary | the summary's use is added | the same for `/compact` |
| `/tree` back to an earlier message | unchanged | falls |
| `/reload`, quit and `pi -c` | unchanged | unchanged |
| `/new` | 0 | 0 |
| `/fork`, `/clone` | starts with the use of the messages it copied | the same |

- **Keep no running count.** Add up `getEntries()` anew each time and replace the file. Then nothing is
  counted twice or lost, whatever reloaded the extension.
- Use the `usage` of each `assistant` and `toolResult` message, and of each `usage`, `compaction` and
  `branch_summary` entry. Pi's own code counts these five.
- At `message_end` the message is not in the list yet. At `turn_end` it is. Our `measure` already runs at
  the right moments: `session_start`, `turn_end`, `session_compact`, `session_tree`, `agent_settled`.
- An answer ended with Escape stated 0. A compaction that failed had made two requests, and Pi counts neither.
- The sum over 10000 entries took 0.5 to 1.4 ms.

## Claude

| What happened | `total_cost_usd` |
|---|---|
| a turn, a command, a helper, `/compact` | every request, Claude's small ones and the helper's too |
| `/clear` | 0, with a new `session_id` |
| `--continue`, or `--resume` of an older session | the session's old cost, before any turn |
| `--resume --fork-session` | starts with the old session's cost |
| a resume after a `kill -9` | the cost at the last proper end; what came after it is lost |
| a model name Claude does not know | a cost all the same, at a price of Claude's choosing |

- 1009 in, 307 read, 97 written, 211 out cost 0.00664785: dollars, at the list price. The maker's page
  calls it an estimate that may differ from the bill. On a plan nobody is billed it: mark it `~`.
- `context_window.total_input_tokens` is the newest request's, not the session's.
- **One answer is one transcript line per block**, each with the same `message.id` and the same `usage`. An
  answer with a text and two commands took three lines. A sum of lines gave three times the output in one
  session on this host. No id had two different counts in the 250 newest transcripts.
- A helper's lines are in `<session>/subagents/` beside the transcript. Small requests and the summary of
  a compaction are in no `assistant` line.
- On this host, 99 sessions of 30 answers or more, against Claude's own totals: the transcript alone gave 0.65 of the new input in
  the middle case, and with the helpers' files 0.96. So add those files, or the tokens do not fit the cost.
- Claude's own totals are a `cost-state` line, written when a session is left or cleared, and not while it runs.
- **Size:** 0.35 MB in the middle case, 8.8 MB at the ninetieth percentile, 89 MB at most. The largest
  took 1.1 s to read. The page is drawn often: keep the offset and the counts, and read only what was added.
