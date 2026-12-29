# Acceptance: OpenCode's default model at the first prompt (2026-12-29)

Real OpenCode 2.6.7 in a throwaway `HOME`, with a loopback stand-in model and no login. The panes
ran on a private tmux server opened with `scripts/dev/drill_tmux.sh`. The drill is
`tests/live/test_opencode_first_prompt_model.py`. The owner's own `opencode.json` in that home
named `proof/proof` and asked before every shell command.

Verdict: create at launch

| | Created before the pane | Left to the first prompt |
|---|---|---|
| `GET /api/session/<id>` with the pane open, before a prompt | 200 | 404 |
| Create | `POST /api/session` with `id` and `location` only: 200 | none |
| Model | `POST /api/session/<id>/model`: 204, before the pane opened | cannot be set yet |
| The conversation's own permission rules | none | none |
| Composer line before a prompt | `Build · Second Proof` | `Build · Proof Proof` |
| Model named by the first prompt's request | `second` | `proof` |
| The first shell command | asked, by the owner's own rule | asked, by the owner's own rule |

- A conversation created without a `permissions` key carries no rule of its own, so the owner's
  configuration decides, as it does for one OpenCode creates itself.
- OpenCode creates a conversation only at its first prompt. Until then the model route has nothing
  to change, however long the pane is open.

Not measured: a create while a pane is already open on the missing conversation.
