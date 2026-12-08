# Stage 4 gate drill — the conversation mark is Grok's session id (2026-12-08)

Answers pass A's Important 2: nothing had shown that the mark the native hook records for a
plain `cursor-agent` launch is the id under `~/.grok/agent-host/sessions/`.

Harness: `drill_mark.py` beside this file. Grok 2.0.13 (`/tmp/ra-grok-run.Hh0tXHLw/grok`,
sha256 1f7bb540…879d), signed in through the owner's `~/.grok/auth.json` bound read-only into
a disposable HOME with bwrap (DEC-145). The hook was installed by
`install_agent_hooks(provider="grok")` with a private spool. Private tmux server, sessions
ended with kill-session. No prompt was sent. The pane had `REMOTE_AGENTS_SESSION_ID` and
`GROK_CLAUDE_HOOKS_ENABLED=0`, as production launches set them.

```
launch: composer seen
mark recorded: True
grok session records: 1
mark == the one record's directory name: True
holds(mark, workspace): True
resume: first screen word: ❯
resume: picker shown: False
resume: workspace name on screen: True
records after resume: 1 same id: True
latest mark after resume == first mark: True
owner login unchanged: True
```

So: a plain launch (no `--session-id`) records a mark equal to Grok's own session id; after
the session is lost, `--resume <mark>` opens that conversation in its folder with no picker,
and the resumed pane's `SessionStart` names the same conversation. No Grok process or tmux
server remained afterwards.
