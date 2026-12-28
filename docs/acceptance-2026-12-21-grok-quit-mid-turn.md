# Acceptance: quitting Grok while a turn runs (2026-12-22)

Project-first Sub-plan 5, Task 3.1. Real Grok, on the owner's login, in an empty throwaway folder on
a private tmux server. The page holds no token, account id or session id.

Verdict: closes cleanly
Evidence: the screens and the hook events of the first run, below.

## What ran

- **Grok Build 2.0.25** through the `cursor-agent` alias, 100 columns, `GROK_CLAUDE_HOOKS_ENABLED=0`,
  with no mode label on the composer.
- A logging hook in the throwaway project, which kept each event's name, reason and time only.
- The prompt asked for one shell command in the foreground, a `sleep` of 91 seconds with a figure
  nothing else on the host used.

## What happened (UTC)

| Time | What | Seen |
|---|---|---|
| 16:45:17.6 | `UserPromptSubmit` | the turn starts |
| 16:45:21.9 | `PreToolUse` | the command runs; `ps` shows it |
| 16:45:24.4 | first `Ctrl+D` | the hint row reads `Ctrl+d:press again to quit`; the turn runs on |
| 16:45:24.6 | second `Ctrl+D` | |
| 16:45:24.8 | `StopCancelled`, reason `unknown` | the turn is ended by the quit |
| 16:45:24.8 | `SessionEnd`, `Stop`, reason `shutdown` | |
| 16:45:24.9 | | the command is gone from `ps` |
| 16:45:25 | | the pane is dead, status 0, and prints how to resume the session |

Fourteen seconds later the command was still gone and no process of that session was left. So the
exit takes the turn with it: no interrupt is needed first, and nothing goes on unseen, as a Codex
turn did.

The screens at the two keys, the folder's path shortened:

```text
     ◆ Running sleep for 91.109 seconds
   ⠋ Sleep for 91.109 seconds… 2.4s                                          7.6s ⇣31.7k [↓][stop]
  ╰──────────────────────────────────────────────────────────────────────────── Grok 4.7 (high) ─╯
  Shift+Tab:mode  │  Ctrl+c:cancel  │  Ctrl+b:send to bg  │  Ctrl+x:shortcuts            [unified]
```

```text
   ⠹ Sleep for 91.109 seconds… 2.7s                                          7.9s ⇣31.7k [↓][stop]
  ╰──────────────────────────────────────────────────────────────────────────── Grok 4.7 (high) ─╯
  Ctrl+d:press again to quit                                                             [unified]
```

## What it changed

`ComposerScreen.exit_ends_turn` is declared for Grok, so the owner's "Stop and close" now goes into a
running turn, as it does for the other agents. A rollover's own stop still goes only onto an idle
screen (DEC-115). A draft, a question or a screen nothing recognises still gets no key.

The second run sent the product's own stop (`TmuxTerminal.graceful_stop`, this branch) into an answer
while it streamed, with no tool running:

| Time | What | Seen |
|---|---|---|
| 16:48:41.1 | the product's guarded send | the prompt is accepted |
| 16:48:48.1 | | the answer is at "thirty", the screen reads as a running turn |
| 16:48:48.5 | `StopCancelled`, then `SessionEnd` and `Stop` (`shutdown`) | |
| 16:48:49.3 | the stop returns | pane dead, status 0; 1.1 s in all; the process is gone |

Two prompts were spent, the plan's bound for this task.

## Not measured

A workflow run. By Grok's document its quit notice has other words (`1 workflow still running;
quitting stops it.`), which the second key does not accept, so the stop then sends one key and says
it did not finish.

## Left behind

The throwaway sessions stay in Grok's own list. The folder's trust entry was taken out of
`~/.grok/trusted_folders.toml`; its hash is the same before and after.
