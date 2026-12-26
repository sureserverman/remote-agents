# OpenCode Go: what its usage call answers

Date: 2026-12-26

OpenCode documents no call for how much of a Go plan is used (<https://opencode.ai/docs/go/>, and
<https://github.com/anomalyco/opencode/issues/31084>). `remote-agents` asks this one, for the OpenCode Go account
(`src/remote_agents/adapters/accounts/opencode_go/reader.py`):

```
GET https://opencode.ai/zen/go/v1/usage
Authorization: Bearer <the key stored under opencode-go>
```

## How it was measured

One request on 2026-12-26, with the key Pi stores under `opencode-go`, with the owner's yes. It sent no prompt and
spent nothing. No figure and no key was kept.

## What came back

Status 200, `application/json`, 240 bytes:

```
{"usage": {"rolling": <window>, "weekly": <window>, "monthly": <window>}}
```

| Field of a window | Type | Seen |
|---|---|---|
| `status` | text | `ok` in all three |
| `percent` | a whole number | 0 to 100, the share used |
| `resetsAt` | text, an ISO time in UTC | later than the request in all three |

No window says when it began, and no amount of money is given.

## What is not known

- **What a spent window says.** Only `ok` was seen. A window with any other `status` is left out of the row, so a
  full one may be missing instead of reading `full`.
- **How long the call stays.** Nobody promises it. When it stops, or answers another shape, the row reads
  `unreadable` and no figure is guessed.

Two other programs ask the same address with the same key: CodexBar
(<https://raw.githubusercontent.com/steipete/CodexBar/main/docs/opencode.md>) and `pi-opencode-go-usage`
(<https://raw.githubusercontent.com/Dakai/pi-opencode-go-usage/main/extensions/opencode-go-usage.ts>). A second
address, `/console/api/go/status`, needs a browser's cookie and is not used.
