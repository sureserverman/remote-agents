# Settings

The contract for how Settings is laid out and how one press changes a setting. What a single setting
does is in the contract that owns it. Human review is still required before this becomes canonical.

## WF-SET-001 — Change a setting

- **Entry:** Bot: `/settings`, or `Settings` on the keyboard. Console: `F2` or `,`.
- **Preconditions:** none. A control this host lacks reads `unavailable`. One that exists here and does not
  answer says so in the words of its own contract, such as `unknown`.
- **Steps:**
  1. Settings is in six sections, in this order: Remote Control, Launch permissions, Model and effort,
     Usage limits, Recovery, This terminal. The bot draws a button for each of the first five, and a
     section opens on a page of its own. The console draws all six on one screen, each under a heading.
     This terminal holds the theme and the project order of one console, so the bot has none of it.
     The bot's `Settings` shows each of the five under its mark and title (📡 🛡️ 🧠 📊 ♻️) with one
     line of what it holds now, and the mark leads the section's button and each of its rows. The
     lines: each switch of this computer (`on`, `off`, `unknown`) and then what each agent's new
     sessions start with; how many agents take launch permissions and what all or most of them start
     on; the first agent with a model set, with its effort, else `agents' own defaults`; how many
     accounts are read, which leaves out one that is switched off, and the early reset notice; resume
     after restart and roll over. A line reads only what the section's page reads. The readings run
     together and each is waited on for two seconds: one that fails or takes longer says
     `could not be read` in its own line, and the rest of the screen is drawn. A section this host
     lacks says `unavailable on this machine` and has no button.
  2. On the console every setting is one line: a short title and a short value, the values in one column.
     The cursor steps over the headings, and a click on one does nothing.
  3. Under the console's list a strip speaks of the row the cursor is on: the setting's full title and the
     full words of its value, then `Enter sets:` with the full words of the next value. Those words say what
     a value reads and where it calls. What a press costs is there too. A row that opens a list says that
     Enter opens it, an account that takes a key also says while it is off what turning it on reads and calls,
     and a switch that asks which way says what each way costs. On the bot the pages of
     Remote Control and Usage limits say above the buttons what a press does where it reads, calls or opens
     something. A button itself shows the value held.
  4. One press acts and nothing is asked after it. On the console that is Enter, or a click on the row the
     cursor is on. A click on another row only moves the cursor there, so that the strip is read first.
     Four kinds of row open a list to pick from instead: launch permissions, OpenCode's pairing, a switch
     of this computer where more than one direction is open, and an account that takes a key
     ([WF-LIM-003](account-limits.md)). A model row opens a one-field screen for a typed name, and the
     effort row steps through the agent's levels and its own; [WF-CTRL-004](agent-controls.md) holds
     those rows. A bot button for a switch of this computer opens a page of its own.
  5. A press that steps on from the value held reads the stored value again and writes only where that is
     the value the row showed. That is every row of the console but the four kinds above, the theme and the
     project order. A bot button carries either the value it showed, under the same rule, or the value that
     its page said it sets, and then it writes that one. A pick from a list writes what was picked. Then the
     setting is read back and drawn.
- **Postconditions:** The row shows what was read after the press, never what was asked for.
- **Side effects:** One write, to the place the setting lives in: this project's `config.toml`, the agent's
  own file or daemon, or this terminal's own preferences.
- **Refusals:**
  - The stored value is not the one shown, on a press that steps on from it: nothing is written, the row is
    drawn again, and the owner presses again. The bot says that the button was out of date and which
    setting changed. The same holds for a switch of this computer whose state
    changed. A bot button that names the value it sets writes that value. One that a version before 0.96.1
    sent names none and still steps on.
  - After such a refusal the console takes no press on that row for two seconds, and says so. Quick presses
    on a row that nobody else changed are all taken. A switch of this computer and a start-connected default
    that has a cost wait two seconds after each result too. Claude's default has no cost and never waits.
  - A value that cannot be read: the console's row says `Could not read`, or `Last known:` with the last
    value read. The bot's page says that it could not be read, and draws no button for it. While
    `config.toml` is broken this holds for every setting kept in it, and what acts on one takes its own
    safe answer: no rollover starts on its own, no session starts connected, and an early reset is told for
    an hour.
  - `config.toml` writes the setting's table on one line or its key as `table.key`: nothing is written, and
    the log says that the file needs a `[table]` line with one key on each line. A key in quotes is written.
  - The write fails: the answer says what the setting still is, or that the change could not be confirmed.
- **Invariants:**
  - Both surfaces put a setting under the same section, and neither leaves one out except This terminal.
  - What a press costs is on the screen before the press (DEC-169). The strip is four lines high and grows
    for a row with more to say, up to half the terminal. Past that it ends in `…`. A notice stands over the
    list and never over the strip.
  - The full title in the strip is the name the bot and the other contracts use. The short title is only
    the console's row: `Antigravity · this computer` is `Antigravity Remote Control`.
- **The rows other contracts own:** Antigravity's two, [WF-AGY-001 and
  WF-AGY-002](antigravity-remote-control.md). OpenCode's pairing and its limits,
  [WF-OC-004 and WF-OC-005](opencode-control.md). Launch permissions,
  [WF-CTRL-001](agent-controls.md). Model and effort, [WF-CTRL-004](agent-controls.md).
- **See also:** DEC-007, DEC-043, DEC-169, DEC-199, DEC-205.
- **Last verified:** the root's summaries and marks, 2026-12-31 on branch `bot-redesign`, by
  `tests/unit/adapters/telegram/test_bot_golden_settings.py`. Before that: 2026-12-28 on branch `backlog-sweep` (backlog-sweep Sub-plan 5, Task 3.4):
  six sections with Model and effort after Launch permissions, by
  `tests/frontend_contract/test_settings_sections.py`,
  `tests/frontend_contract/test_model_settings_surfaces.py` and
  `tests/unit/adapters/tui/test_settings_screen.py`. Before that: 2026-12-26 on branch
  `settings-sections`, by `tests/frontend_contract/test_settings_sections.py`,
  `tests/frontend_contract/test_one_press_acts.py`,
  `tests/unit/adapters/tui/test_settings_screen.py`, `tests/unit/adapters/tui/test_settings_strip.py`
  and `tests/live/test_provider_settings_live.py`.
