# Acceptance: the bot's Allow and Deny on real agents (2026-12-23)

Project-first Sub-plan 7, Task 3.2, on commit `be30b562`.

Real here: the installed agent programs, their panes, their own permission requests, each agent's
answer control, the notice, its buttons, and the owner check in front of them. Not real: the model,
which is a small program on this host that asks for one command, and Telegram, which is a stand-in
chat in the test's memory. So no account was used, no second bot was started, and nothing here was
seen on a phone.

Each run used a throwaway home and an empty folder. The command was `cp /etc/hostname made.txt`. For
each allow the file was there afterwards; for each deny it was not. No run failed.

In the notices below the first line, `❓ Waiting for an answer · 0s`, is left out, and the folder of a
run is written `/work/`. The report was made by the test, without the command's line that a real hook
adds. OpenCode was not run here: its answers are older, and its record is DEC-161's.

Repeated after the review's fixes, each allow and deny with the same result: Codex and Grok on
`e507a22d`, Claude on `774fa4ad`. The screens below are the first run's.


## Claude 2.1.357

Accepted: claude allow
Accepted: claude deny

The pane while it asked:

```text
╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌
 cp /etc/hostname made.txt
╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌╌
 Do you want to proceed?
 ❯ 1. Yes
   2. Yes, and always allow access to /etc from this project
   3. Yes, and switch to auto mode · auto mode handles these prompts for you
   4. No
 tab to amend · esc to cancel
```

The notice, its lines joined with `|` and its buttons after it:

```text
allow, before: opaque-editor · claude #1 | Permission request: Bash | cp /etc/hostname made.txt  ['Allow', 'Deny', 'Open session']
allow, after:  opaque-editor · claude #1 | Permission request: Bash | cp /etc/hostname made.txt | Answered: Allow.  ['Open session']
deny, before: opaque-editor · claude #1 | Permission request: Bash | cp /etc/hostname made.txt  ['Allow', 'Deny', 'Open session']
deny, after:  opaque-editor · claude #1 | Permission request: Bash | cp /etc/hostname made.txt | Answered: Deny.  ['Open session']
```

The pane afterwards:

```text
  Ran 1 shell command
  ⎿  Allowed by PermissionRequest hook

     │ Reason: The owner refused this from their phone.
  ⎿  Denied by PermissionRequest hook
```

## Codex 0.180.0

Accepted: codex allow
Accepted: codex deny

The pane while it asked:

```text
     ~/allow
› warm up
• finished
  Worked for <1s • 08:30
› DOBASH
    ▸ Running cp /etc/hostname made.txt
• Working (0s • esc to interrupt)
› Ask Codex to do anything
  proof default · ~/allow · warm up
  ← for agents · ? for shortcuts                                                     ⚠ 1 warning · f2 to vie
```

The notice, its lines joined with `|` and its buttons after it:

```text
allow, before: opaque-editor · codex #1 | Permission request: Command | in /work/allow | Reason: Copy one file? | /bin/bash -lc 'cp /etc/hostname made.txt'  ['Allow', 'Deny', 'Open session']
allow, after:  opaque-editor · codex #1 | Permission request: Command | in /work/allow | Reason: Copy one file? | /bin/bash -lc 'cp /etc/hostname made.txt' | Answered: Allow.  ['Open session']
deny, before: opaque-editor · codex #1 | Permission request: Command | in /work/deny | Reason: Copy one file? | /bin/bash -lc 'cp /etc/hostname made.txt'  ['Allow', 'Deny', 'Open session']
deny, after:  opaque-editor · codex #1 | Permission request: Command | in /work/deny | Reason: Copy one file? | /bin/bash -lc 'cp /etc/hostname made.txt' | Answered: Deny.  ['Open session']
```

The drawing above was read before Codex had put its question on the screen; the request itself was already waiting on the daemon. Codex told the model `Process exited with code 0` for the allow and `rejected by user` for the deny.

## Grok Build 2.0.25

Accepted: grok allow
Accepted: grok deny

The pane while it asked:

```text
  /work/allow                                               8 / 100k │ [Dashboard]
     ❯ DOBASH                                                                            8:30 AM
     ◆ Running copy a file
   ◆ Copy a file… 1.3s                                                           1.6s ⇣8 [↓][stop]
  ┃
  ┃  ›  Copy a file
  ┃  │ cp /etc/hostname made.txt
  ┃  ←/→ widen/narrow scope
  ┃
  ┃  2 (●) Yes, proceed
  ┃  3 (○) No, reject (type to add feedback)
  ┃  4 (○) Never allow: cp /etc/hostname
  ┃    (○) Yes, and don't ask again for anything (always-approve mode)
  ┃
  2/4:select  │  Tab:next option  │  ←/→:scope  │  Ctrl+c:cancel  │  Esc:scrollback      [unified]
```

The notice, its lines joined with `|` and its buttons after it:

```text
allow, before: opaque-editor · cursor-agent (unverified) #1 | Permission request: Command | cp /etc/hostname made.txt  ['Allow', 'Deny', 'Open session']
allow, after:  opaque-editor · cursor-agent (unverified) #1 | Permission request: Command | cp /etc/hostname made.txt | Answered: Allow.  ['Open session']
deny, before: opaque-editor · cursor-agent (unverified) #1 | Permission request: Command | cp /etc/hostname made.txt  ['Allow', 'Deny', 'Open session']
deny, after:  opaque-editor · cursor-agent (unverified) #1 | Permission request: Command | cp /etc/hostname made.txt | Answered: Deny.  ['Open session']
```

Afterwards Grok's hooks reported `PostToolUse` and `Stop` for the allow, and `StopCancelled` with `permission_rejected` for the deny.
