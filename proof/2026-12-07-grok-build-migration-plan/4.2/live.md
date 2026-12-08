# Task 4.2 — Grok resume measured, 2026-12-08

Grok 2.0.13 (candidate, checksum-verified) in bwrap with a disposable HOME and the owner's
`~/.grok/auth.json` bound read-only (unchanged afterwards); private tmux socket
`remote-agents-test-drill-42`, ended with kill-session; no prompt was sent, no quota spent.

| Step | Observed |
|------|----------|
| `grok --session-id <uuid>` in ws1, then Ctrl+D twice | `agent-host/sessions/<uuid>/meta.json` written before any turn: `sessionId`, `workspacePaths: [ws1]`, `origin: host-native` |
| `--resume <uuid>` from ws1 | reopened, header shows ws1 |
| `--resume <uuid>` from ws2 | reopened **in ws1** (its recorded folder), with "This session is open in another Grok window (pid …)" |
| `--resume 00000000-0000-4000-8000-000000000001` | "No session found with ID …" and Grok's **Resume session picker** with the id in its search box |
| `--resume no-such-title` | the same picker |
| `grok sessions list --help` | `--limit`, `--all`; no `--json` |

Against that real record: `GrokConversations.holds` with the alias taken as Grok answers True
for (id, ws1), False for (id, ws2), an unknown id and a title. On this host now the real
`cursor-agent` alias runs legacy Cursor 2026.12.04: `alias_is_grok()` False, `holds` False,
and the Cursor capability reads catalogue False, reopen False.

Not shown here: a whole service restart over a lost tmux server with a signed-in Grok pane;
the pass is covered by `tests/unit/application/test_interrupted_resume.py` and
`tests/e2e/test_terminal_restart_resume.py`, and reaches Grok only after the switch (Stage 5).
