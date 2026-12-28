# Antigravity's Remote Control

Contracts for making this computer reachable from Antigravity's own app and website. Human review is
still required before these become canonical.

## WF-AGY-001 — Switch Antigravity's Remote Control for this computer

- **Entry:** Bot: Settings → Remote Control → `Antigravity Remote Control`. Console: Settings →
  `Antigravity Remote Control`.
- **Preconditions:** `agy` is installed and signed in. There is no pairing: whoever is signed in to the
  same Google account can use it.
- **Steps:**
  1. The page reads the state from `agy remote-control status`: on, off, or unknown with a reason. A
     console that has no answer yet says `unavailable` and is drawn again when it lands.
  2. It says what the offered press does, before the press. Off offers only on, and on offers only off.
     Unknown offers both, so that one which may be on can always be stopped (OD-46). On the console the
     press then asks which.
  3. One press acts; nothing is asked after it. On reads the state again, and runs
     `agy remote-control start --session` only if it is off. Off runs `agy remote-control stop`,
     whatever the state is.
  4. After a command that was accepted, the state is read again. The page says which it is and what that
     means. A command that failed or was late is not read after: its result is unknown, with the reason.
- **Postconditions:** The page shows the state that was read after the press, never the one asked for.
- **Side effects:** On adds and enables a unit of the user's own systemd, `antigravity-cli-daemon.service`;
  off removes it. While it is on, that daemon can resume conversations that were cut off in the middle of
  a turn or with a question standing. Such a turn may run commands and uses quota.
- **Refusals:**
  - No login: nothing starts, and the page says to sign in with `agy`.
  - `agy` is missing, fails, is late, or answers in words that were not measured: unknown, with the reason.
    From an unknown state nothing is started.
  - A start or a stop that failed or did not answer in time is unknown, since it may have taken effect.
  - It does not run and its systemd unit is still set to start: unknown, since it would come back at the
    next login. Off runs `stop`; if the unit is still set to start after it, the page names the command
    that ends that. This case was not seen on a real computer. On another system it is not looked for.
  - Pairing: there is none, so no button for it.
  - A second quick press does nothing. A console row takes no press for 2 seconds after its result,
    after the list of directions was cancelled, after a press that it dropped, or after it was drawn anew
    with another press on it (a first reading that came late, or a refresh).
  - The state is not the one the console's row was drawn with, or the row had none yet: nothing is done,
    and the row is drawn again. The bot's button names its direction.
  - Another change is still running after 5 seconds, or 9 for off, or, for on, the lock file cannot be opened: nothing
    is changed.
- **Invariants:**
  - Unknown is never shown as off.
  - The warning before "on" and the result both say that old work can go on, that it uses quota, and that
    a restart does not turn it off (OD-44).
  - "Off" is never told as "this computer cannot be reached": a session that was started connected has a
    connection of its own.
  - The account's address and the link that `agy` prints are in no page, log or record (DEC-037).
  - Work started from Antigravity's app is not shown or managed here.
- **See also:** DEC-071, DEC-167, DEC-169; `docs/acceptance-agy-remote-control.md` for what was measured.
- **Last verified:** 2026-12-24 on branch `agy-remote`, by
  `tests/frontend_contract/test_agy_remote_control_row.py` with a stand-in program.

## WF-AGY-002 — Start Antigravity sessions connected

- **Entry:** Bot: Settings → Remote Control → `Antigravity sessions start connected`. Console: Settings →
  the same row.
- **Preconditions:** none to set it. A session connects only where `agy` is signed in and has a network.
- **Steps:**
  1. The row says on or off, and under it (on the bot, above the buttons) what the press sets and what that
     opens or ends.
  2. One press writes `remote_control.agy_start_connected` in this project's `config.toml` and reads it
     back. Nothing is asked.
  3. The answer says what the file now holds and that it holds for sessions started or resumed from then on.
  4. Each later Antigravity launch, resume and resume after a restart reads the file and adds
     `--remote-control` only where it says `true`.
- **Postconditions:** The row shows what the file holds, never what was asked for.
- **Side effects:** On: whoever is signed in to the same Google account can use each such session from
  Antigravity's app or website until it ends. It needs no daemon and does not change the switch of
  WF-AGY-001 or Antigravity's own settings.
- **Refusals:**
  - `config.toml` cannot be written, or spells the key in a way that Settings does not rewrite (a dotted
    key, an inline table): nothing changes, and the answer says what it still is and which key to change by
    hand. Where the file is broken, nothing changes, and what the file holds counts again once it is
    repaired: so the row says `Could not read` or `Last known:`, never off, and a press on the console says
    that the change could not be confirmed. The bot draws no button.
  - The file holds something else than `true` or `false`: the service and the console do not start, and
    they and `doctor` name the key. Where the value breaks the file over several lines, they say only where
    the file breaks. In those that already run, the row reads off and no session starts connected. With a
    file that is no longer TOML no session starts connected either, and the row says that it could not be
    read. Until it is repaired, no start works that has to look up the agent's launch permissions there.
  - The other surface changed it since the row was drawn: the bot's button writes the value it named. The
    console changes nothing, draws the row again and asks for another press.
  - A second quick press does not undo the first. The console ignores presses for two seconds after a
    result, and after a refresh that turned the row over; on the bot one drawn button acts once, and the page drawn after it has a button of its own.
- **Invariants:**
  - Off until the owner turns it on. Whatever cannot be read is off.
  - Two states. There is no "as Antigravity decides", because it has no such setting.
  - The console's bar marks Antigravity on for this too, also with the switch of WF-AGY-001 off. It reads
    both once a minute, so it can be that much behind a press.
  - A connected session's pane shows a link that opens it. Whatever shows the pane shows the link, and
    Inspect in the bot sends it to the chat.
  - A conversation that was connected and is resumed with this off does not connect again.
  - No running session changes, on or off. One that was started connected stays reachable until it ends.
  - Claude's row keeps its three states and its own file.
- **See also:** DEC-085, DEC-088, DEC-169; `docs/acceptance-agy-remote-control.md` § Launch connected.
- **Last verified:** 2026-12-25 on branch `agy-remote`, by
  `tests/frontend_contract/test_connected_sessions_row.py` and
  `tests/integration/test_launch_permission_arguments.py`.
