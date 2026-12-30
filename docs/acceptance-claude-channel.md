# Claude: a channel of our own

Date: 2026-12-30. Task: message-routes Sub-plan 7, 1.2.

Claude Code 2.1.358 on Linux, in a throwaway home on a loopback stand-in model with a dummy key, on
a private tmux server. The channel was a throwaway MCP server in a scratch folder that declared
`claude/channel` and `claude/channel/permission`. Nothing here is built: Claude is still typed into.

**Only the launch was measured.** Claude did not open the channel without a real login, and the drill
did not get one: the tool that runs our commands refused to link the owner's login into a private
home. The other four cases below are what the maker's page says. They are not findings.

## The launch

A channel of our own is asked for with `--dangerously-load-development-channels server:<name>`. In
this home the pane started, connected the MCP server, and drew:

```text
▎ --dangerously-load-development-channels ignored (server:ra)
▎ Channels are not currently available
```

It drew the same with the program's own network traffic switched off and with it on. An event the
server sent reached no request to the model, and nothing told the server so.

The maker's page (<https://code.claude.com/docs/en/channels.md>) says who may use channels: "They
require Anthropic authentication through claude.ai or a Console API key, and are not available on
Amazon Bedrock, Google Cloud's Agent Platform, or Microsoft Foundry." It also says "Channels are a
research preview feature. The `--channels` flag syntax and protocol contract may change based on
feedback." With a login, it says, a warning comes first at each start and has to be answered
(`I am using this for local development`).

Verdict: launch -- the flag alone is not enough. Without a real login the pane ignores it and says so.

## What the maker's page says about the rest

Verdict: idle -- not shown here. The page says an event arrives in the session; no turn was seen.

Verdict: reads as -- not shown here. The page says the model gets a `<channel source="…">` block with
the server's name, and the pane one line, `← <name>: …`.

Verdict: busy -- not shown here. The page says events wait, and come together on the next turn.

Verdict: permission relay -- not shown here. The page says the server is sent
`notifications/claude/channel/permission_request` and answers with a `request_id` and `allow` or
`deny`, that the question stays in the pane too, and that the first answer counts.

Not measured: every case but the launch, on any login; what the pane shows once a channel is open; a
resume; macOS; any Claude version but 2.1.358. To measure them, start a private pane with a real
login and send one event: one short turn is enough.
