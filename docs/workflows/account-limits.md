# Account limits

Contracts for the limits of the accounts the agents spend: how reading one is switched on and off, and how
the readings are drawn. An account is an agent's own plan, or a plan of a provider such as Ollama Cloud,
whichever agent spends it. Human review is still required before these become canonical.

## WF-LIM-001 — Turn an account's limits on or off

- **Entry:** Settings → Usage limits → the account's row, on the bot and on the console.
- **Preconditions:** The account declares a switch. Codex has none: its limits are always read. Pi publishes
  no limits, so it has neither a switch nor a row.
- **What each value reads and calls:** the first value is the default.

  | Account | Key in `config.toml` | Value | What Settings says of it |
  |---|---|---|---|
  | Claude | `claude_limits_source` in `[limits]` | `"status-line"` | status line |
  | | | `"usage-api"` | usage API (reads your Claude credential, calls Anthropic) |
  | OpenCode | `opencode_limits_source` in `[limits]` | `"off"` | off |
  | | | `"usage-api"` | on (reads the OpenCode service, which calls opencode.ai; unqualified, so withheld) |
  | Grok | `cursor_limits_source` in `[limits]` | `"off"` | off |
  | | | `"usage-api"` | on (reads your Cursor login, calls Cursor; then Grok's usage command) |
  | Antigravity | `agy_limits_source` in `[limits]` | `"off"` | off |
  | | | `"usage-command"` | on (reads `agy usage`, which calls Google with your login) |
  | Ollama Cloud | `ollama-cloud` in `[limit_accounts]` | `"off"` | off |
  | | | `"on"` | on (reads your stored Ollama Cloud key, calls ollama.com) |
  | OpenCode Go | `opencode-go` in `[limit_accounts]` | `"off"` | off |
  | | | `"on"` | on (reads your stored OpenCode Go key, calls opencode.ai, which does not document this call and may stop answering) |
  | OpenRouter | `openrouter` in `[limit_accounts]` | `"off"` | off |
  | | | `"on"` | on (reads your stored OpenRouter key, calls openrouter.ai) |

- **Steps:**
  1. The row shows the value held. The words of the value a press sets are shown before the press.
     On the console the row of an account that takes a key opens a step instead (WF-LIM-003).
  2. One press writes the next value and asks nothing. The rules of a press are WF-SET-001's.
  3. The next reading follows the switch. Nothing is restarted.
  4. An account that was switched off has no row in the limits. Its row in Settings stays.
- **OpenCode Go is asked one thing**, `/zen/go/v1/usage`, which sends no prompt. OpenCode documents the
  call at another address: what this one answered on 2026-12-26, and what the page says, are in
  [its record](../acceptance-opencode-go-usage.md). A window whose status is `rate-limited` is used up and reads
  `full`. Any other that is not what was measured then is left out, and with none left the row reads `unreadable`. No figure is guessed.
- **OpenRouter is asked two things**, `/api/v1/key` and `/api/v1/credits`. Neither sends a prompt. Where the
  second refuses the key, the row says what was spent and not what is left. The credit and the free requests are
  the whole account's. What was spent `today` and this `month`, and the spend shown where the second refuses, are
  that one key's: OpenRouter gives no other figure.
- **An account's key** is looked for in OpenCode's login store, then in Pi's, then among the keys the owner
  entered (`account-keys.json`), and the first one found is used. It is read at each request and never copied,
  and it is sent to the account's own host only, at most once a minute from each process that shows limits.
  A value Pi would run or expand (`!…`, `$NAME`) is no key: nothing is run. The limits row says what is wrong:
  `no key found, set one in Settings`, `OpenCode's key was refused`, or `the key file is not private`.
- **A file from before 0.98.0** may say `opencode_limits_source = "ollama-cloud"`. It reads as Ollama Cloud on
  and OpenCode off. Nothing rewrites the file until a press on either row, which writes Ollama Cloud's key first
  and OpenCode's second.
- **Postconditions:** `config.toml` holds the value, and `remote-agents doctor` says it on that switch's line:
  the key's name for `[limits]`, `limit_accounts.<account>` for `[limit_accounts]`. A provider account's line
  also names the place its key is read from.
- **Side effects:** One write to `config.toml`, or two for the old value above.
- **Refusals:**
  - The value is not the one the row showed: nothing is written and the row is drawn again.
  - `config.toml` cannot be read: no login or key is read and nothing is called. The limits row of each account
    with a switch reads `unreadable`, but Claude's shows its status line's reading, as with that value.
- **Invariants:**
  - An account whose switch is off is never asked, and no login or key is read for its limits.
  - No key is logged, drawn or put in an error.
  - A provider account's reading starts and lifts no limit stop. While its `5h` or `week` window is full, a
    rollover of a session waits for the reset if that agent's login store holds the account's key. A full month
    holds no rollover: the session may run another provider's model, and the wait would be weeks.
- **Rollback:** delete the `[limit_accounts]` table before going below 0.97.0: an older version refuses the file.
- **See also:** WF-LIM-003, WF-SET-001, WF-OC-005, DEC-088, DEC-118, DEC-167, DEC-169, DEC-170, DEC-200, DEC-214.
- **Last verified:** 2026-12-26 on branch `account-keys`, by `tests/account_contract`,
  `tests/integration/test_limit_accounts_composition.py`,
  `tests/frontend_contract/test_provider_settings_surfaces.py`,
  `tests/security/test_account_keys_are_never_kept.py` and one run each of `tests/live/test_ollama_cloud_balance.py`
  and `tests/live/test_opencode_go_limits.py`. OpenRouter's real answer was not seen: no key was at hand.

## WF-LIM-002 — Read the limits

- **Entry:** Console: the limits pane, or the limits region of `remote-agents tui`. Bot: `/limits`, or the
  `Limits` block of the Sessions screen.
- **Preconditions:** none.
- **Steps:**
  1. Every account that is on, or that has no switch, has one row. First come the accounts with `5h` and `week`
     windows, then those with cells of other names (Grok's `Cursor pool` and `other pool`, OpenRouter's
     `free today` and `credit`). Inside each group
     the agents come first and the provider accounts after them, always in the same order.
  2. On a wide pane one header, `5h`, `week`, stands over the first group. Each account of the second has a
     header of its own. `↻` is in the headers and marks the time left to a reset.
  3. After the bars is one slot. It says the first of these that holds: `as of 3h` for an old reading,
     `■ at limit` when a window in the row's columns is full, the pace of the week. A window that has no column
     (OpenCode Go's month) has a line of its own under the row, whatever its figure: one bar from the start of the
     `5h` bar to the end of the `week` bar, then its share, its time to the reset and its own slot, each in the
     cells the week's stand in. It costs a line of height. The slot is as wide as the
     longest words in it, the month's included, so at some widths those words shorten the other rows' week bars.
  4. Enter opens a row: every window with its reset, for a month the day it resets and an even daily share of
     what is left, a count in full (`312 of 1,000 free requests used today ·
     688 left`), the dollars, how old the reading is, where it came from and whose key was read, and the
     banked resets. For a withheld reading it lists what else the switch can be. Enter again closes it.
     A row that has none of these, such as `no key found, set one in Settings`, has nothing to open: the cursor
     steps over it.
  5. A narrow pane stacks the same rows in the same order, one window to a line. An account with a window
     that has no column says each pace beside its own window (`▼9`, `▲10`), or where that does not fit the worse
     of them after its name (`mo ▲ 10 over`). A low one draws one line for each account.
  6. `/limits` has one section for each row and says what an opened row says, but for the month's day and daily
     share. Its `Refresh` button reads again. The Sessions screen ends in one line: the account closest
     to its limit, with its fullest window and that window's own pace, under a heading that says of how many
     accounts it is the tightest. With no figure at all the line is left out.
- **An account with no figures** keeps its place and says why in words: `no reading yet`, `unreadable`,
  `sign in to …`, `… limits: withheld, see Settings`, or what is wrong with its key (WF-LIM-001).
- **Postconditions:** none.
- **Side effects:** A reload asks each account that is on. Ollama Cloud, OpenCode Go, OpenRouter, Grok's and
  Antigravity's are asked at most once a minute.
- **Invariants:**
  - The order never follows what was read.
  - Both surfaces draw the same accounts in the same order, with the same figures.
  - One account that fails costs no other account its row.
- **See also:** WF-LIM-001, DEC-043, DEC-229, DEC-100, DEC-106, DEC-117, DEC-153, DEC-200, DEC-210, DEC-214.
- **Last verified:** the bot's two views, 2026-12-31 on branch `bot-redesign`, by
  `tests/unit/adapters/telegram/test_bot_golden_sessions.py`. The console: 2026-12-29 on branch `ra/876470c3`, by
  `tests/unit/adapters/tui/test_limits_pane_grid.py`, `tests/unit/adapters/tui/test_limits_pane_narrow.py`,
  `tests/unit/adapters/telegram/test_limits_golden.py`, `tests/frontend_contract/test_limits_parity.py` and
  `tests/live/test_tui_parity.py`.

## WF-LIM-003 — Give an account a key of your own

- **Entry:** Console: Settings → Usage limits → the row of an account that takes a key (Ollama Cloud,
  OpenCode Go, OpenRouter). Only the console takes a key. The bot's Usage limits page says so and offers on and off alone.
- **Preconditions:** none. A key can be entered while the account is off.
- **Steps:**
  1. The row says `off`, or `on` and whose key is read: `on · OpenCode's key`, `on · Pi's key`, `on · own key`,
     `on · no key`.
  2. Enter on the row opens the step and changes nothing, and neither does a second Enter or a double click
     that lands on the step. It lists the places a key is looked for, in order,
     and marks the one read now. Where two hold a key, the second says that it is held and not read.
  3. `Turn on` or `Turn off` writes the switch, by the rules of WF-LIM-001.
  4. `Enter a key of your own` (`Replace your own key` once there is one) opens a masked field. Enter stores
     the key and shows the places again. The next reading uses it.
  5. `Remove your own key` is there while one is held. It asks nothing and says that the key was removed.
- **Postconditions:** the key is in `~/.config/remote-agents/account-keys.json`, mode 0600, under the account's
  id. With the last key removed the file is gone.
- **Side effects:** one write of that file. Nothing is sent to the provider by entering a key: the next reading
  of an account that is on is what uses it.
- **Refusals:**
  - Nothing typed, a space, a line break, a character no key can hold, or more than 512 characters: the step
    says why, nothing is stored, and the field is emptied.
  - Escape in the field: nothing is stored and the step closes.
  - The file is a link, belongs to another user, is open to other users, or cannot be written: the step says
    so, and the file and the row stay as they were.
  - The switch is not what the step showed: nothing is written and the step is drawn again.
- **Invariants:**
  - A stored key is drawn on no screen, and no surface can read one back.
  - What is typed is held by the field alone, until enter, escape or the end of the step. It cannot be copied out.
  - The bot has no action that takes a key.
- **Rollback:** delete `account-keys.json`. A version below 0.99.0 does not read it.
- **See also:** WF-LIM-001, WF-LIM-002, WF-SET-001, DEC-025, DEC-169, DEC-199, DEC-200.
- **Last verified:** 2026-12-26 on branch `account-keys`, by `tests/unit/adapters/tui/test_account_key_step.py`,
  `tests/unit/adapters/accounts/test_entered_keys.py`, `tests/security/test_account_keys_are_never_kept.py` and
  `tests/live/test_account_key_step_live.py`.
