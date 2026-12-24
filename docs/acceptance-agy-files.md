# Antigravity's files and usage, measured (2026-12-23)

Antigravity CLI 1.6.3 on Linux with `--no-server`. The files are under
`~/.gemini/antigravity-cli/`. They were read as SQLite and JSON; no title of the owner's was printed.

## Conversation list

| File | What it holds | Whether it is current |
|---|---|---|
| `conversation_summaries.db` | one row a conversation, in `conversation_summaries` | yes, with its `-wal` |
| `cache/conversation_metadata.json` | the same as JSON | only as of the last start of an `agy` |
| `conversations/<id>.db` | one conversation's steps, in binary | yes |
| `brain/<id>/` | the transcript and the conversation's files | yes |

The row's columns that matter: `conversation_id`, `title`, `preview`, `step_count`,
`last_modified_time`, `last_user_input_time`, `workspace_uris`, `parent_conversation_id`,
`nesting_depth`. Times are UTC text, `2026-12-23 20:43:51.481072212+00:00`, with nine decimals.

Three kinds of row are not a conversation to go back to:

- a subagent: `parent_conversation_id` is set and `nesting_depth` is 1, with an empty title;
- a session where only a command such as `/config` was typed: `step_count` 0 and a time in year 0001;
- a deleted one has no row.

The database holds the words of every conversation as well, in its search tables. Only the columns
above are for reading.

## Folder of a conversation

`workspace_uris`, a JSON list in text: `["file:///home/owner/project"]`, percent-encoded: `with space`
is `with%20space`. Two of the owner's rows held
two folders. The first folder stays: a conversation resumed and answered from another folder kept its
own.

The payload of every hook gives the folder too, as `cwd`.

Verdict history: offered

## Reading without writing

While an `agy` is open the database has a `-wal` and a `-shm` beside it, and its newest rows are in
the `-wal` alone. When the last `agy` ends, both are folded in and removed.

| Read | An `agy` is open | None is open | Left behind |
|---|---|---|---|
| `?mode=ro&immutable=1` | misses the newest conversation | complete | nothing |
| a private copy of the `.db` and its `-wal`, opened as usual | complete | complete | nothing |
| `cache/conversation_metadata.json` | misses it | misses it | nothing |

"Nothing" is the size and time of every file beside it, listed before and after. A plain read-only
open was not tried: it shares the `-shm` with Antigravity.

So the read is the private copy. A checkpoint moves rows from the `-wal` into the `.db`, and no order
of copying is safe across one: the last `agy` may end between the two copies. So both files are
compared, by size and time, before and after, and copied again if either changed. No copy was taken
across a checkpoint here.

## Resume

`agy --conversation <id>`, with the other arguments as at a launch.

- **From the same folder:** the old turns are drawn, then the empty box. The id is unchanged.
- **From another folder:** the same, with that folder in the header. If it is not trusted yet the
  trust question comes first. The conversation keeps its first folder in the list.
- **An id that is not there:** no error. A new, empty conversation opens.

## Usage rows

`agy usage --json` prints one JSON object in about three seconds, and spends nothing. The fixture is
`tests/provider_contract/fixtures/agy/usage.json`.

This project runs it as `agy --no-server --log-file /dev/null usage --json`, from `/`, with stdin closed
and only `HOME`, `PATH=/usr/bin:/bin` and `LANG` set. That answered the same in 2.4 seconds (1.6.4,
2026-12-24) and left no process. Without `--log-file` each run leaves a log of about 15 KB in
`~/.gemini/antigravity-cli/log/`.

With no login it prints `Error: Please sign in to view account usage. Launch the CLI without arguments
to sign in.` and ends with status 1.

`command.data.groups[]` has a `name` and `buckets[]`. A bucket has `id`, `name`, `description`,
`window`, `remaining_fraction` (from 0 to 1, what is **left**) and `reset_time` (UTC). This account
has one group, `Gemini Models`, with one bucket, `gemini-weekly`. It names no account.

The 70 or so short messages of this stage took the weekly allowance from 100 to 70 percent.
