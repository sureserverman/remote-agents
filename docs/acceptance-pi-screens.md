# Pi's screens and keys, measured (2026-12-23)

Pi 0.85.1 on Linux, tmux 3.4 with the managed server's own settings (no configuration file,
`extended-keys off`). Every Pi ran in a throwaway agent folder and home, offline, on a stand-in
model at 127.0.0.1 (`tests/support/pi_stand_in.py`), on a server opened with
`scripts/dev/drill_tmux.sh`. No login was used and no quota was spent.

Each state was captured at 100 and at 50 columns. The captures are in `tests/fixtures/panes/pi/`;
a name ending in `_50` is the narrow one, and `_styled` keeps the colours. Only the account name and
the drill's own folder in the paths were changed, each to another name of the same length.

## Ready

`%/` is the sign that Pi has started. It is part of the context figure on the last row, `0.0%/128k`
at first, drawn with the prompt box about 0.27 s after the launch.

- The words `pi v0.85.1` are not used: with `quietStartup` set, Pi draws no header
  (`idle_quiet.txt`).
- `(auto)` is not used either: it goes away when automatic compaction is off
  (`idle_no_auto_compact.txt`).
- The figure is there with no login too, as `0.0%/0`.
- A session opened with `--session` starts with its own figure, `1.0%/128k`, which `0.0%/` would
  miss.

## Idle

The box is two full-width rules with one empty row between them. The folder is on the row below,
and then the figures with the model's name on the right.

- The folder row may also name the git branch, `~/project (main)`, and the session,
  `~/project • my session`.
- An extension may add one more row at the very bottom (`idle_status_line.txt`).
- A shell command leaves the same rules in the conversation above the box
  (`idle_after_shell.txt`), so only the box at the bottom counts.

## Draft

The draft stands between the two rules, from the first column, with no mark in front of it. It is
wrapped at a word.

- A paste of more than ten lines, or of more than 1,000 characters, is folded: 15 lines to
  `[paste #1 +15 lines]`, 1,500 characters to `[paste #1 1500 chars]`. Ten lines and 1,000
  characters were not. The model gets the whole text.
- The box shows at most three tenths of the pane's rows and never fewer than five, by Pi's own
  rule: 7 rows were drawn on a pane of 24, 9 on one of 30, and all ten of the draft on one of 40.
  So a message well under the folding limit can be taller than its box, above all on a narrow pane.
- A draft taller than the box shows its end, and **the upper rule itself** reads `─── ↑ 3 more ───`:
  the sign is not on a row of the draft. With the cursor moved up, the lower rule reads
  `↓ 5 more`. `draft_scrolled.txt` and `busy_draft_scrolled.txt` are of a pane of 24 rows, and
  every other capture is of 40.
- `Enter` sends a draft of several lines whole.
- `!` at the start makes the draft a shell command. Only the colour of the rules changes.

## Busy

While the model answers or a command of its runs, the upper rule carries the word:
`── ⠧ Working ───`. For other work both rules are plain, and a row above the box names it:

| What runs | The words | Part of a turn |
|---|---|---|
| A wait before trying the model again | `⠼ Retrying (1/3) in 3s... (escape to cancel)` | yes |
| A compaction Pi starts by itself | `⠧ Auto-compacting... (escape to cancel)` | yes |
| `/compact` | `⠇ Compacting context... (escape to cancel)` | no |
| A shell command the owner typed with `!` | `⠹ Running... (escape/ctrl+c to cancel)` | no |

So `Working` is **not** there for the whole of a turn. Pi is busy when the upper rule carries it
**or** one of these rows stands above the box, and a reader that knows the word alone would type
into a turn that is waiting or compacting (`busy_retrying.txt`, `busy_auto_compacting.txt`).

Pi's own code also has `Summarizing branch... (escape to cancel)`, read there and not seen. An
extension can put its own word in place of `Working`, or hide it.

An extension can also keep rows of its own (`ctx.ui.setWidget`): between this row and the box, or
between the box and the folder (`busy_retrying_widget_above.txt`, `idle_widget_below.txt`). Pi cuts
one extension's at ten. A running `!` command draws a rule under its row first, and the extension's
rows come after that (`busy_shell_widget_above.txt`). At 40 columns the row itself wraps, before
`cancel)` (`busy_retrying_bare_40.txt`).

A message sent during a turn is taken at once: Pi shows `Steering: <text>` above the box and gives
it to the running turn. During a compaction it says `Queued message for after compaction`. So the
relay may type only when none of the signs above is on the screen.

## Command menu

Typing `/` opens a list **below** the box, the chosen entry marked `→`. Typed letters narrow it,
and `Enter` runs the marked entry: `/mo` ran `/model`.

A pasted command opens no list, with or without arguments. `Enter` then runs exactly what was
pasted. A pasted command Pi does not know goes to the model as a message.

The pickers a command opens take the box's place between the same two rules, so a picker looks like
a box holding a draft of many lines. What tells each apart, at both widths:

| Picker | Words that stay whole at 50 columns |
|---|---|
| `/model`, `/thinking` | `Escape/Ctrl+C to cancel` |
| `/login`, `/trust`, an extension's choice or yes-or-no | `escape/ctrl+c cancel`, after `↑↓ navigate` |
| An extension's text question | `escape/ctrl+c cancel`, after `enter submit` |
| `/settings` | `Type to search · Enter/Space to change` |
| `/scoped-models` | `Enter toggle · Ctrl+A all` |
| `/tree` | `Type to search:` |
| `/fork` | `Fork from Message` |
| `/resume` | `◉ Current Folder` |

## Trust question

Pi asks `Trust project folder?` before it draws anything else, about 0.23 s after the launch. The
ready sign was never on screen before it, in six launches. It asks when there is no saved answer
and the folder has one of these:

- its own resources in `.pi/`, such as `settings.json`; an empty `.pi/` asks nothing;
- `.agents/skills`, in the folder **or in any folder above it**. The one in the home folder itself
  does not count.

`AGENTS.md` and `.claude/skills` ask nothing.

| Row | Saved in `trust.json` |
|---|---|
| `Trust` (marked `→` when it opens) | yes, for this folder |
| `Trust parent folder (…)` | yes, for the parent |
| `Trust (this session only)` | no |
| `Do not trust` | yes, as a no |
| `Do not trust (this session only)` | no |

- `Enter` on the first row trusts, and Pi goes on to its prompt box.
- The question and the first three rows all hold the word `Trust`, and both of the last two rows
  begin with `Do not trust`. So a row is told only by its whole text, and `Trust` and `Do not trust`
  are three rows apart.
- Three `Down` and `Enter` choose `Do not trust`. Pi **does not quit**: it opens its prompt box and
  says it ignores the folder's resources (`idle_after_decline.txt`). The saved no is not asked
  about again.
- `Escape` and `Ctrl+C` do the same without saving anything, wherever the mark is. `Ctrl+D` does
  nothing.
- At 50 columns the parent's path wraps, and every answer's words still stand on their own row.

## Interrupt

`Escape`, once.

| When it was pressed | What happened |
|---|---|
| An answer is streaming | It ended in about 0.06 s. The answer so far stays, with `Operation aborted` under it. |
| A command is running | It ended, the command with it: `Command aborted`, then `Error: This operation was aborted`. |
| A turn is running, text in the box | The turn ended. The text stayed. |
| A turn is running, two messages waiting | The turn ended. Both messages went back into the box, unsent (`draft_restored_by_interrupt.txt`). |
| Pi waits to try the model again | It stopped: `Retry failed after 1 attempts: Retry cancelled`. **A message queued behind it was then sent**, and Pi was busy again. |
| Pi is compacting by itself | The compaction stopped: `Auto-compaction cancelled`. The answer was complete before it. A message queued behind it was then sent. |
| A shell command typed with `!` is running | It ended: `(cancelled)`. |
| The command list is open | Only the list closed. |
| Nothing is running, text in the box or not | Nothing, once. **Twice within half a second on an empty box opens `/tree`**; a second apart it does not. |

`Ctrl+C` does not interrupt. It clears the box.

## Quit

`Ctrl+C`, then `Ctrl+D`. Sent together they ended Pi in about 0.1 s from each of these states: an
empty box, a draft, the command list, a picker, a running answer with and without a draft, a
running command, and a shell command. The running command ended with it each time.

- `Ctrl+D` alone ends Pi from an empty box, also during a turn. With a draft in the box it does
  nothing.
- `Ctrl+C` clears the draft first. Two of them within half a second end Pi too.
- `/quit` works from an empty box.

On the trust question `Ctrl+C` answers "no" for this session, and Pi then opens its prompt box. Sent
together, the `Ctrl+D` came before the box was there and was lost, and Pi stayed open, three times
of three. With 0.15 s between the two keys Pi ended, three times of three.

## Footer

The figure is `<percent>%/<window>`, before the model's name: `0.0%/128k (auto)` at the start and
`↑1.2k ↓80 1.0%/128k (auto)` after a turn. Amounts of tokens and a price may stand in front of it.

- After `/compact` it reads `?/128k` until the next answer.
- With no login it reads `0.0%/0`.
- The window is rounded: under 10,000 it has one decimal (`8.2k`), then whole thousands, then
  `1.0M`.
- The figure stands last, after the tokens, the cache and the price, and a row that is too long is
  cut at its end with `...`. The model's name goes first, then `(auto)`, then **the figure itself**:
  `51.1%/12...` (`idle_footer_figure_cut_50.txt`; its price is made up). So a window is read only
  when it is whole.

## Function keys

None. Pi's own list of bindings names no function key, and neither does the one extension it comes
with. `F1` to `F12` were pressed one by one over a draft, and the screen did not change.

## Screen mode

Pi's default is `regular`. `fullscreen` is a setting and a launch argument (`--tui-mode`), and
draws on the terminal's second screen. `tmux capture-pane` reads both whole, and the box, the busy
word and the figures are the same in both (`idle_fullscreen.txt`).

## Signed out

With no login Pi opens on the same empty box, under
`Warning: No models available. Use /login to log into a provider via OAuth or API key.` The figures
read `0.0%/0 (auto)` and the model `unknown`. A message sent there gets
`Error: No API key found for the selected model.`, and no turn starts
(`idle_signed_out_after_message.txt`).
