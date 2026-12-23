# What each agent can do here

Generated from the provider registry; do not edit it by hand. After a change, run
`uv run --locked python scripts/dev/render_agent_parity.py --write`.

Each **no** names the decision (`DEC`) or open backlog entry (`BL`) that explains it. The
reasons are below the table.

| | Claude | Codex | OpenCode | Grok | Pi | Antigravity |
|---|---|---|---|---|---|---|
| Start a session, and resume an earlier one | yes | yes | yes | yes | yes | **no** (DEC-061) |
| Checked before a restart resumes it that its conversation still exists | **no** (DEC-127) | **no** (DEC-127) | **no** (DEC-127) | yes | **no** (DEC-127) | **no** (DEC-127) |
| Choose its permissions at launch | yes, as a launch argument | yes, set on its daemon after launch | yes, set on its server before the pane opens | yes, as a launch argument | **no** (DEC-193) | **no** (DEC-061) |
| The "Approve for me" choice | yes | yes | **no** (BL-176) | yes | **no** (DEC-193) | **no** (DEC-061) |
| An "edits without asking" choice | **no** (BL-177) | **no** (BL-177) | **no** (BL-177) | **no** (BL-177) | **no** (DEC-193) | **no** (BL-177) |
| Change its permission mode mid-session | **no** (BL-174) | yes, through its daemon | **no** (BL-174) | **no** (BL-174) | **no** (DEC-193) | **no** (BL-174) |
| Set its model and effort | **no** (BL-175) | **no** (BL-175) | **no** (BL-175) | **no** (BL-175) | **no** (BL-175) | **no** (BL-175) |
| Send it a message | yes | yes | yes | yes | yes | **no** (DEC-061) |
| Send it a `/` command | yes | yes | **no** (DEC-176) | yes | yes | **no** (DEC-061) |
| Interrupt a running turn, session kept | yes, with `Escape` in its pane | yes, through its daemon | yes, through its server | yes, with `C-c` in its pane | yes, with `Escape` in its pane | **no** (DEC-061) |
| Told when it finishes or asks | yes, from its hooks | yes, from its hooks and its pane's title | yes, from its hooks | yes, from its hooks | yes, from its hooks | **no** (DEC-061) |
| Answer its permission question from the bot | yes | yes | yes | yes | **no** (DEC-193) | **no** (DEC-061) |
| Answer its folder-trust question | yes | yes | **no** (DEC-079) | yes | yes | **no** (DEC-061) |
| See how full its context is | yes, from its own files | yes, from its own files | yes, from its own files | yes, off its screen | yes, off its screen | **no** (DEC-061) |
| See its account's limits | yes, from the source set in Settings | yes, always | yes, from the source set in Settings | yes, from the source set in Settings | **no** (DEC-193) | **no** (DEC-061) |
| A usage limit is read off its screen | yes | yes | **no** (DEC-107) | **no** (BL-112) | **no** (BL-184) | **no** (DEC-061) |
| Roll a plan over to a fresh session | yes | yes | yes | yes | **no** (BL-183) | **no** (DEC-061) |
| Roll over with a note | yes | yes | yes | yes | **no** (BL-183) | **no** (DEC-061) |
| Reach it from its maker's own app | yes, per session, with a default in Settings | yes, one switch for this computer | yes, by pairing this computer | **no** (BL-173) | **no** (DEC-193) | **no** (DEC-061) |
| Where its turns run | in its pane | in its shared daemon | on its server | in its pane | in its pane | in its pane |
| A new version's screens are checked | yes | yes | yes | yes | yes | **no** (DEC-061) |
| The program in its pane is verified before keys | **no** (DEC-177) | **no** (DEC-177) | **no** (DEC-177) | yes | **no** (DEC-177) | **no** (DEC-177) |

## Why not

- **Start a session, and resume an earlier one** (Antigravity): Not wired for Antigravity yet, and declared absent until it is. DEC-061.
- **Checked before a restart resumes it that its conversation still exists** (Claude, Codex, OpenCode, Pi, Antigravity): The check exists because Grok took over the `cursor-agent` command, and an old id could belong to the program before it. No other agent's command changed hands. DEC-127.
- **Choose its permissions at launch** (Pi): Pi has no permission modes. A session runs with the access Pi gives. DEC-193.
- **Choose its permissions at launch** (Antigravity): Not wired for Antigravity yet, and declared absent until it is. DEC-061.
- **The "Approve for me" choice** (OpenCode): OpenCode has no rule that lets something review a request for you. BL-176.
- **The "Approve for me" choice** (Pi): Pi has no permission modes. A session runs with the access Pi gives. DEC-193.
- **The "Approve for me" choice** (Antigravity): Not wired for Antigravity yet, and declared absent until it is. DEC-061.
- **An "edits without asking" choice** (Claude, Codex, OpenCode, Grok, Antigravity): It would be a fifth choice, and the database holds four. BL-177.
- **An "edits without asking" choice** (Pi): Pi has no permission modes. A session runs with the access Pi gives. DEC-193.
- **Change its permission mode mid-session** (Claude, OpenCode, Grok, Antigravity): Not built yet. Claude and Grok change theirs with a key that steps through the modes, so the mode has to be read first. BL-174.
- **Change its permission mode mid-session** (Pi): Pi has no permission modes. A session runs with the access Pi gives. DEC-193.
- **Set its model and effort** (every agent): Each agent starts on its own setting. BL-175.
- **Send it a message** (Antigravity): Not wired for Antigravity yet, and declared absent until it is. DEC-061.
- **Send it a `/` command** (OpenCode): Its command menu cannot be read well enough to know what `Enter` would run. DEC-176.
- **Send it a `/` command** (Antigravity): Not wired for Antigravity yet, and declared absent until it is. DEC-061.
- **Interrupt a running turn, session kept** (Antigravity): Not wired for Antigravity yet, and declared absent until it is. DEC-061.
- **Told when it finishes or asks** (Antigravity): Not wired for Antigravity yet, and declared absent until it is. DEC-061.
- **Answer its permission question from the bot** (Pi): Pi asks for no permission. DEC-193.
- **Answer its permission question from the bot** (Antigravity): Not wired for Antigravity yet, and declared absent until it is. DEC-061.
- **Answer its folder-trust question** (OpenCode): OpenCode asks no such question. DEC-079.
- **Answer its folder-trust question** (Antigravity): Not wired for Antigravity yet, and declared absent until it is. DEC-061.
- **See how full its context is** (Antigravity): Not wired for Antigravity yet, and declared absent until it is. DEC-061.
- **See its account's limits** (Pi): Pi publishes none. It runs on whichever provider you log in to. DEC-193.
- **See its account's limits** (Antigravity): Not wired for Antigravity yet, and declared absent until it is. DEC-061.
- **A usage limit is read off its screen** (OpenCode): A limit is read only from words that were measured, and OpenCode's were not. DEC-107.
- **A usage limit is read off its screen** (Grok): Grok's words at a limit have not been seen yet. BL-112.
- **A usage limit is read off its screen** (Pi): The words differ by provider, and none have been seen yet. BL-184.
- **A usage limit is read off its screen** (Antigravity): Not wired for Antigravity yet, and declared absent until it is. DEC-061.
- **Roll a plan over to a fresh session** (Pi): staged-planning cannot write a handoff under Pi yet. BL-183.
- **Roll a plan over to a fresh session** (Antigravity): Not wired for Antigravity yet, and declared absent until it is. DEC-061.
- **Roll over with a note** (Pi): Pi has not been measured writing a note, or going on from one. BL-183.
- **Roll over with a note** (Antigravity): Not wired for Antigravity yet, and declared absent until it is. DEC-061.
- **Reach it from its maker's own app** (Grok): Grok has a switch for it. Whether to offer it here is your decision. BL-173.
- **Reach it from its maker's own app** (Pi): Pi has no such app. DEC-193.
- **Reach it from its maker's own app** (Antigravity): Not wired for Antigravity yet, and declared absent until it is. DEC-061.
- **A new version's screens are checked** (Antigravity): Not wired for Antigravity yet, and declared absent until it is. DEC-061.
- **The program in its pane is verified before keys** (Claude, Codex, OpenCode, Pi, Antigravity): Only `cursor-agent` has named two different programs. The others are known by their own command. DEC-177.
