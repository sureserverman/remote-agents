# What each agent can do here

Generated from the provider registry; do not edit it by hand. After a change, run
`uv run --locked python scripts/dev/render_agent_parity.py --write`.

Each **no** names the decision (`DEC`) or open backlog entry (`BL`) that explains it. The
reasons are below the table.

| | Claude | Codex | OpenCode | Grok | Pi |
|---|---|---|---|---|---|
| Start a session, and resume an earlier one | yes | yes | yes | yes | **no** (DEC-061) |
| Checked before a restart resumes it that its conversation still exists | **no** (DEC-127) | **no** (DEC-127) | **no** (DEC-127) | yes | **no** (DEC-127) |
| Choose its permissions at launch | yes, as a launch argument | yes, set on its daemon after launch | yes, set on its server before the pane opens | yes, as a launch argument | **no** (DEC-061) |
| The "Approve for me" choice | yes | yes | **no** (BL-176) | yes | **no** (DEC-061) |
| An "edits without asking" choice | **no** (BL-177) | **no** (BL-177) | **no** (BL-177) | **no** (BL-177) | **no** (BL-177) |
| Change its permission mode mid-session | **no** (BL-174) | yes, through its daemon | **no** (BL-174) | **no** (BL-174) | **no** (DEC-061) |
| Set its model and effort | **no** (BL-175) | **no** (BL-175) | **no** (BL-175) | **no** (BL-175) | **no** (BL-175) |
| Send it a message | yes | yes | yes | yes | **no** (DEC-061) |
| Send it a `/` command | yes | yes | **no** (DEC-176) | yes | **no** (DEC-061) |
| Interrupt a running turn, session kept | yes, with `Escape` in its pane | yes, through its daemon | yes, through its server | yes, with `C-c` in its pane | **no** (DEC-061) |
| Told when it finishes or asks | yes, from its hooks | yes, from its hooks and its pane's title | yes, from its hooks | yes, from its hooks | **no** (DEC-061) |
| Answer its permission question from the bot | yes | yes | yes | yes | **no** (DEC-061) |
| Answer its folder-trust question | yes | yes | **no** (DEC-079) | yes | **no** (DEC-061) |
| See how full its context is | yes, from its own files | yes, from its own files | yes, from its own files | yes, off its header | **no** (DEC-061) |
| See its account's limits | yes, from the source set in Settings | yes, always | yes, from the source set in Settings | yes, from the source set in Settings | **no** (DEC-061) |
| A usage limit is read off its screen | yes | yes | **no** (DEC-107) | **no** (BL-112) | **no** (DEC-061) |
| Roll a plan over to a fresh session | yes | yes | yes | yes | **no** (DEC-061) |
| Roll over with a note | yes | yes | yes | yes | **no** (DEC-061) |
| Reach it from its maker's own app | yes, per session, with a default in Settings | yes, one switch for this computer | yes, by pairing this computer | **no** (BL-173) | **no** (DEC-061) |
| Where its turns run | in its pane | in its shared daemon | on its server | in its pane | in its pane |
| A new version's screens are checked | yes | yes | yes | yes | **no** (DEC-061) |
| The program in its pane is verified before keys | **no** (DEC-177) | **no** (DEC-177) | **no** (DEC-177) | yes | **no** (DEC-177) |

## Why not

- **Start a session, and resume an earlier one** (Pi): Not wired for Pi yet, and declared absent until it is. DEC-061.
- **Checked before a restart resumes it that its conversation still exists** (Claude, Codex, OpenCode, Pi): The check exists because Grok took over the `cursor-agent` command, and an old id could belong to the program before it. No other agent's command changed hands. DEC-127.
- **Choose its permissions at launch** (Pi): Not wired for Pi yet, and declared absent until it is. DEC-061.
- **The "Approve for me" choice** (OpenCode): OpenCode has no rule that lets something review a request for you. BL-176.
- **The "Approve for me" choice** (Pi): Not wired for Pi yet, and declared absent until it is. DEC-061.
- **An "edits without asking" choice** (every agent): It would be a fifth choice, and the database holds four. BL-177.
- **Change its permission mode mid-session** (Claude, OpenCode, Grok): Not built yet. Claude and Grok change theirs with a key that steps through the modes, so the mode has to be read first. BL-174.
- **Change its permission mode mid-session** (Pi): Not wired for Pi yet, and declared absent until it is. DEC-061.
- **Set its model and effort** (every agent): Each agent starts on its own setting. BL-175.
- **Send it a message** (Pi): Not wired for Pi yet, and declared absent until it is. DEC-061.
- **Send it a `/` command** (OpenCode): Its command menu cannot be read well enough to know what `Enter` would run. DEC-176.
- **Send it a `/` command** (Pi): Not wired for Pi yet, and declared absent until it is. DEC-061.
- **Interrupt a running turn, session kept** (Pi): Not wired for Pi yet, and declared absent until it is. DEC-061.
- **Told when it finishes or asks** (Pi): Not wired for Pi yet, and declared absent until it is. DEC-061.
- **Answer its permission question from the bot** (Pi): Not wired for Pi yet, and declared absent until it is. DEC-061.
- **Answer its folder-trust question** (OpenCode): OpenCode asks no such question. DEC-079.
- **Answer its folder-trust question** (Pi): Not wired for Pi yet, and declared absent until it is. DEC-061.
- **See how full its context is** (Pi): Not wired for Pi yet, and declared absent until it is. DEC-061.
- **See its account's limits** (Pi): Not wired for Pi yet, and declared absent until it is. DEC-061.
- **A usage limit is read off its screen** (OpenCode): A limit is read only from words that were measured, and OpenCode's were not. DEC-107.
- **A usage limit is read off its screen** (Grok): Grok's words at a limit have not been seen yet. BL-112.
- **A usage limit is read off its screen** (Pi): Not wired for Pi yet, and declared absent until it is. DEC-061.
- **Roll a plan over to a fresh session** (Pi): Not wired for Pi yet, and declared absent until it is. DEC-061.
- **Roll over with a note** (Pi): Not wired for Pi yet, and declared absent until it is. DEC-061.
- **Reach it from its maker's own app** (Grok): Grok has a switch for it. Whether to offer it here is your decision. BL-173.
- **Reach it from its maker's own app** (Pi): Not wired for Pi yet, and declared absent until it is. DEC-061.
- **A new version's screens are checked** (Pi): Not wired for Pi yet, and declared absent until it is. DEC-061.
- **The program in its pane is verified before keys** (Claude, Codex, OpenCode, Pi): Only `cursor-agent` has named two different programs. The others are known by their own command. DEC-177.
