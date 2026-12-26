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

- **Steps:**
  1. The row shows the value held. The words of the value a press sets are shown before the press.
  2. One press writes the next value and asks nothing. The rules of a press are WF-SET-001's.
  3. The next reading follows the switch. Nothing is restarted.
  4. An account that was switched off has no row in the limits. Its row in Settings stays.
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
  - A provider account's reading starts and lifts no limit stop. While one of its windows is full, a rollover of
    a session waits for the reset if that agent's login store holds the account's key.
- **Rollback:** delete the `[limit_accounts]` table before going below 0.97.0: an older version refuses the file.
- **See also:** WF-SET-001, WF-OC-005, DEC-088, DEC-118, DEC-167, DEC-169, DEC-170, DEC-200.
- **Last verified:** 2026-12-26 on branch `limit-accounts`, by `tests/account_contract`,
  `tests/integration/test_limit_accounts_composition.py`,
  `tests/frontend_contract/test_provider_settings_surfaces.py`,
  `tests/security/test_account_keys_are_never_kept.py` and one run of `tests/live/test_ollama_cloud_balance.py`.

## WF-LIM-002 — Read the limits

- **Entry:** Console: the limits pane, or the limits region of `remote-agents tui`. Bot: `/limits`, or the
  `Limits` block of the Sessions screen.
- **Preconditions:** none.
- **Steps:**
  1. Every account that is on, or that has no switch, has one row. First come the accounts with `5h` and `week`
     windows, then those with windows of other names (Grok's `Cursor pool` and `other pool`). Inside each group
     the agents come first and the provider accounts after them, always in the same order.
  2. On a wide pane one header, `5h`, `week`, stands over the first group. Each account of the second has a
     header of its own. `↻` is in the headers and marks the time left to a reset.
  3. After the bars is one slot. It says the first of these that holds: `as of 3h` for an old reading,
     `■ at limit` when a window drawn is full, a window that has no column and is nearer its limit than those
     drawn (`month 71%`), the pace of the week.
  4. Enter opens a row: every window with its reset, how old the reading is and where it came from, and the
     banked resets. For a withheld reading it lists what else the switch can be. Enter again closes it.
     A row that has none of these, such as `no key found, set one in Settings`, has nothing to open: the cursor
     steps over it.
  5. A narrow pane stacks the same rows in the same order, one window to a line, so there the slot names no
     extra window. A low one draws one line for each account.
  6. `/limits` has one section for each row and says what an opened row says. The Sessions block has one line
     for each row, with its fullest window.
- **An account with no figures** keeps its place and says why in words: `no reading yet`, `unreadable`,
  `sign in to …`, `… limits: withheld, see Settings`, or what is wrong with its key (WF-LIM-001).
- **Postconditions:** none.
- **Side effects:** A reload asks each account that is on. Ollama Cloud, Grok's and Antigravity's are asked at
  most once a minute.
- **Invariants:**
  - The order never follows what was read.
  - Both surfaces draw the same accounts in the same order, with the same figures.
  - One account that fails costs no other account its row.
- **See also:** WF-LIM-001, DEC-043, DEC-100, DEC-106, DEC-117, DEC-153, DEC-200.
- **Last verified:** 2026-12-26 on branch `limit-accounts`, by
  `tests/unit/adapters/tui/test_limits_pane_grid.py`, `tests/unit/adapters/tui/test_limits_pane_narrow.py`,
  `tests/unit/adapters/telegram/test_limits_golden.py`, `tests/frontend_contract/test_limits_parity.py` and
  `tests/live/test_tui_parity.py`.
