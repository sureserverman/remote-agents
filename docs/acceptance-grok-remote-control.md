# Acceptance: Grok's Remote Control panel (2026-12-28)

Backlog-sweep Sub-plan 6, Task 1.1. Real Grok Build 2.0.25 on the owner's login, in a throwaway
folder on a private tmux server. The switch was turned on only for the captures and is off at the
end.

Verdict (switch): the panel is a switch on the Remote Control row; Enter turns it on from Off, and while it is on the row reads Connected with a Target id and the footer `↑↓ move | Enter pause | x remove | r refresh | Esc close`; Enter pauses it (Paused, `Enter resume`), and x then Enter remove returns it to Off (`Enter turn on`)
Verdict (across windows): while the first Grok still has it on, a second Grok reads `On in another Grok window` with `t take over`; after the first has ended, a new Grok reads Connected; after the remove, a new Grok reads Off
Verdict (first start in a new folder): Grok asks `Do you trust the contents of this directory?` (`Yes, proceed  y`, `No, quit  n`); there is no separate workspace question, and the composer names the folder
Verdict (menu): `/remote` is a one-entry command menu, drawn one column left, showing `Control this computer from your phone`
Verdict (pairing): not measured: no device asked
Switch after the measurement: Off
permission_mode after: unchanged
Result (built path): passed
Not measured: what the panel shows while a device asks and the row and key that approve or refuse it — the owner agreed to make their phone ask, the switch was Connected in a private Grok pane for ten minutes, and no device asked; what pause or remove does to a paired device; whether a first start in a folder trusted by the owner asks the trust question; any version other than Grok Build 2.0.25

## What was done

- **Grok Build 2.0.25** (`cursor-agent --version`: `grok 2.0.25 (d45bc0d81417, public 1.0.116) [unified]`),
  with the owner's own `HOME` and login, in `/tmp/opencode/grok-remote-measure-final`, on the
  private tmux server made by `scripts/dev/drill_tmux.sh`. The window was 120×50 columns.
- `GROK_CLAUDE_HOOKS_ENABLED=0`, `GROK_DISABLE_AUTOUPDATER=1` and `NO_OPEN_BROWSER=1` were set;
  no prompt was sent and no turn was run. Grok's `session.sqlite` was not opened by this project.
- `/remote` was typed character by character into the empty composer, Enter was pressed on the
  one-entry menu, and the panel was read at each step. Only the keys the panel's own footer named
  were pressed.
- The fresh folder asked the trust question; it was answered `y` for the measurement and the
  entry was taken out of `~/.grok/trusted_folders.toml` afterwards. The throwaway folder remains
  in Grok's own recent Remote Control workspaces list, as older drills' folders do.
- `~/.grok/config.toml` held `permission_mode = "auto"` before the measurement and the same after
  it. No `[ui] permission_mode` was written.

The saved screens are under `tests/fixtures/grok_migration/remote_*_120.txt`. The computer's name
is replaced by `<this host's name>` and the Target id by `xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx`.

## The panel and its footer

| State | Remote Control row | Footer | Notes |
|---|---|---|---|
| Off | `Off` | `↑↓ move  \|  Enter turn on  \|  r refresh  \|  Esc close` | `No device is paired or asking to pair` |
| Connected | `Connected` | `↑↓ move  \|  Enter pause  \|  x remove  \|  r refresh  \|  Esc close` | adds `Target` and `Pair from Grok Build on your phone` |
| Paused | `Paused` | `↑↓ move  \|  Enter resume  \|  x remove  \|  r refresh  \|  Esc close` | Enter resumes |
| On in another Grok window | `On in another Grok window` | `↑↓ move  \|  Enter pause  \|  t take over  \|  x remove  \|  r refresh  \|  Esc close` | while the first Grok has it on; the footer wraps onto two rows |

The second row is `Computer name` followed by the host's name; Enter renames it. With the switch
on the panel shows a `Target` line with an id. Under `Controlling this computer`, Connected and the
removal confirmation show `No device is paired or asking to pair` and
`Pair from Grok Build on your phone`; Paused shows only the first line; a second Grok while the
first is still on shows `Reading the devices…` while it loads the list.

Turning it off is `x` then Enter on the confirmation:

```text
   Are you sure?     Remove this computer
   Computer name     <this host's name>
   Target            xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
   Resets pairing    It returns as a new computer
```

with the footer `Enter remove  |  Esc cancel`. Enter remove returns the panel to Off immediately,
with `Enter turn on` back in the footer. A Grok started afterwards also reads Off.

## Files

- `tests/fixtures/grok_migration/remote_trust_120.txt` — the fresh-folder trust question.
- `tests/fixtures/grok_migration/remote_menu_120.txt` — the one-entry `/remote` menu.
- `tests/fixtures/grok_migration/remote_off_120.txt` — the panel before turning it on.
- `tests/fixtures/grok_migration/remote_connected_120.txt` — after Enter turned it on.
- `tests/fixtures/grok_migration/remote_other_window_120.txt` — a second Grok while the first is on.
- `tests/fixtures/grok_migration/remote_after_first_ended_120.txt` — a new Grok after the first ended.
- `tests/fixtures/grok_migration/remote_paused_120.txt` — after Enter paused it.
- `tests/fixtures/grok_migration/remote_remove_confirm_120.txt` — after x asked to remove it.
- `tests/fixtures/grok_migration/remote_off_after_remove_120.txt` — after Enter remove turned it off.

## Pairing measurement (Task 1.2)

The owner was asked under OD-25 and answered, 2026-12-28: "Yes — I will make my phone ask".
The switch was turned on in a fresh throwaway folder on the owner's login and the panel read
Connected for ten minutes while the measurement waited. No device asked to pair during that
time, nothing was approved, and the switch was returned to Off by `x` then Enter remove. That
throwaway folder's trust entry was taken out of `~/.grok/trusted_folders.toml` afterwards too. The
panel while a device asks, its code, and the keys that approve or refuse it remain unmeasured.
The panel was polled every second without a refresh key; a waiting device that only appears on
`r refresh` was not tried.

## Built path (Task 3.3)

Owner decision OD-2, 2026-12-28: "Yes, run it once". Through the built service path
(`HostRemoteControlService` over `cursor-agent`'s declared `remote_control`, with no idle Grok
session open) the service opened its short-lived Grok pane in
`~/.local/state/remote-agents/remote-control/cursor-agent`, read Grok's panel, turned the switch
on, read it back as on, turned it off by `x` then `Enter remove`, read it back as off, and closed
the temporary pane. The first use needed Grok's folder-trust question for that fixed folder answered
once: the drill's one-off Grok pane verified its process as Grok, pressed the measured trust answer
(`y`) once, then ended (the folder is now in the owner's `trusted_folders.toml`). The service itself
presses no trust key. The owner's `~/.grok/config.toml` was unchanged (`permission_mode = "auto"`
before and after), the switch is Off, and `reap_drill_leftovers.py --check` listed nothing.

The live run found two states the Stage 1 captures did not show: the panel can show `Loading…`,
`Working…` or `Connecting…` while it fetches or applies the switch, and after turning on it briefly
closes to the composer with a connecting toast. The control now waits through those transient
states, reopens `/remote` on the idle composer to read the resulting state, clears a `/remote` draft
if that reopen fails, and only then reports it. Pinned by
`tests/unit/adapters/agents/cursor/test_remote_control.py` (transitions, the reopen after the toast,
the failed-reopen draft clear and the timeout) and `tests/live/test_grok_remote_control.py` (opt in
with `REMOTE_AGENTS_LIVE_ACCEPTANCE=1` and `REMOTE_AGENTS_GROK_REMOTE_LIVE=1`).

## Shared reading (2026-12-29)

Owner decision OD-3 of the review-fixes plan, 2026-12-29: "Yes, once". On the finished code of that
plan's Tasks 4.1 to 4.3, `tests/live/test_grok_remote_control.py` ran once on the owner's login with
Grok Build 2.0.25: 1 passed in 12.76 s. The switch went on and off through the service's own path, in
its short-lived pane. The readings kept, in order: off (the panel as it opened), unknown (before
Enter), on; then on (the panel as it opened), unknown (before `x`), unknown (before Enter on the
confirmation), off. A second control read on from the file after the first press and off after the
second. The switch is Off, and `~/.grok/config.toml` is unchanged. The drill keeps its reading in a
scratch file, so the installed service gained none.
