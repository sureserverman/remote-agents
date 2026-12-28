# Acceptance: a listed Grok session resumes by its id (2026-12-22)

Project-first Sub-plan 4, Task 1.2. One short turn on this host, on the owner's Grok login
(master OD-32), with Grok's month at 69.5 %. The page holds no token, account id or session id.

Verdict: resumes
Evidence: the screen of the resumed pane, below.

## What ran

- **Grok Build 2.0.25** (`grok 2.0.25 (d45bc0d81417, public 1.0.116) [unified]`), in an empty
  throwaway folder, on a private tmux server opened by `scripts/dev/drill_tmux.sh`, 200 columns,
  with `GROK_CLAUDE_HOOKS_ENABLED=0`.
- **The product's own code** for both halves: `CursorSessionCatalogue` listed the folder and
  resolved the row, and `build_resume_profile` made the command, `cursor-agent --resume <id>`.

## What happened (UTC)

| Time | Event |
|---|---|
| 11:58:51 | composer ready, after the folder-trust question was answered `y` |
| 11:58:54 | the prompt `Reply with only the word marigold` was sent, and its session was in the catalogue: one row, its title the prompt |
| 11:59:38 | a new pane started with the resolved id drew the earlier conversation |

The first attempt ended before the resume, on a fault in the drill's own script. The listing was
then read again by a new process, from the same record, and that id was the one resumed.

## The resumed screen

Right-hand column, spacing shortened:

```
[Sidebar] /t/c/s/9/s/drill/grok-list-9C4G                      31k / 256k
❯ Reply with only the word marigold                              11:58 AM
◆ Thought for 0.1s
marigold                                                         11:58 AM
```

No "Resume session" picker was drawn. After the quit, Grok printed the same id in its own
`grok --resume <id>` line, and the folder still had one session: a resume adds to the record it
reopened and makes no second one.

## Left behind

The throwaway session stays in Grok's own list on this host. The trust answer for the throwaway
folder was taken back out of `~/.grok/trusted_folders.toml`.
