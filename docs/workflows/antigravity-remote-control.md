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
    after the list of directions was cancelled, or after a press that it dropped.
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
