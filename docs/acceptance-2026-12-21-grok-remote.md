# Acceptance: Grok's Remote Control panel (2026-12-22)

Project-first Sub-plan 5, Task 3.2. Real Grok, on the owner's login, in an empty throwaway folder on
a private tmux server. Measured only: nothing was switched on, and nothing was built.

Verdict: offered
Evidence: the panel's own words, below.

## What was done

- **Grok Build 2.0.25** through the `cursor-agent` alias, 120 columns.
- `/remote` was typed into a new session with no message in it, `Enter` was pressed once the command
  menu showed `/remote` as its only entry, and `Esc` closed the panel four seconds later.
- No prompt was sent. The hook log holds `SessionStart` and nothing else.

## What the panel shows

```text
┌─ Remote Control ─────────────────────────────────────────────── [✗] ─┐
│   This computer ──────────────────────────────────────────────────   │
│   Remote Control    Off                                              │
│   Computer name     <this host's name>                               │
│   Controlling this computer ──────────────────────────────────────   │
│   No device is paired or asking to pair                              │
│        ↑↓ move  |  Enter turn on  |  r refresh  |  Esc close         │
└──────────────────────────────────────────────────────────────────────┘
```

- **It is a switch for the whole computer, off by default.** Grok's own document says it is "where you
  turn on controlling this computer from your phone and approve devices that ask to pair".
- **Pairing runs the other way from Codex.** The phone asks and this computer approves. With the
  switch off the panel shows no pairing code, so none was seen here.
- **Is its code a secret?** With the switch off there is none to judge. Whether an asking device
  comes with a code to compare was not measured, because that needs the switch on. Until then
  anything the panel shows beside an asking device is to be treated as a secret, as Codex's code is.
- While the panel is open this project reads the screen as held text, so it types nothing there. After
  `Esc` the screen reads as idle.

## What was seen beside it

- Grok keeps the last ten folders a session was opened in as Remote Control workspaces
  (`~/.grok/agent-host/remote-control-workspaces.json`), with the switch off too. The drills' folders
  are on that list until newer ones push them off.
- A command menu with a single entry is drawn one column further left than the recorded ones
  (`command_menu_open_120.txt`), so `ComposerScreen.command_menu` does not read it. That refuses the
  command and never runs a wrong one, and this project's own sends paste, which opens no menu.

## Left behind

The throwaway sessions stay in Grok's own list. The folder's trust entry was taken out of
`~/.grok/trusted_folders.toml`.
