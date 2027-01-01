# What each agent can do here

Generated from the provider registry; do not edit it by hand. After a change, run
`uv run --locked python scripts/dev/render_agent_parity.py --write`.

Each **no** names the decision (`DEC`) or open backlog entry (`BL`) that explains it. The
reasons are below the table.

| | Claude | Codex | OpenCode | Grok | Pi | Antigravity |
|---|---|---|---|---|---|---|
| Start a session, and resume an earlier one | yes | yes | yes | yes | yes | yes |
| Checked before a restart resumes it that its conversation still exists | **no** (DEC-127) | **no** (DEC-127) | **no** (DEC-127) | yes | **no** (DEC-127) | **no** (DEC-127) |
| Choose its permissions at launch | yes, as a launch argument | yes, set on its daemon after launch | yes, set on its server before the pane opens | yes, as a launch argument | **no** (DEC-193) | yes, as a launch argument |
| The "Approve for me" choice | yes | yes | **no** (BL-176) | yes | **no** (DEC-193) | **no** (DEC-191) |
| An "edits without asking" choice | **no** (DEC-201) | **no** (DEC-201) | **no** (DEC-201) | **no** (DEC-201) | **no** (DEC-193) | **no** (DEC-201) |
| Change its permission mode mid-session | yes, by guarded Shift+Tab steps | yes, through its daemon, on the conversation the pane shows | yes, through its server | yes, by guarded Shift+Tab steps | **no** (DEC-193) | **no** (BL-174) |
| Set its model and effort | yes, as a launch argument | yes, told after launch | yes, told after launch | yes, as a launch argument | yes, as a launch argument | yes, as a launch argument |
| Send it a message | yes, typed into its pane | yes, through its daemon | yes, through its server | yes, typed into its pane | yes, through this project's extension | yes, typed into its pane |
| Send a message into a running turn | **no** (DEC-218) | yes | yes | **no** (DEC-218) | yes | **no** (DEC-218) |
| Send it a `/` command | yes | yes | **no** (DEC-176) | yes | yes | yes |
| Compact it without a command | **no** (DEC-219) | yes | yes | **no** (DEC-219) | **no** (DEC-217) | **no** (DEC-219) |
| Interrupt a running turn, session kept | yes, with `Escape` in its pane | yes, through its daemon | yes, through its server | yes, with `C-c` in its pane | yes, with `Escape` in its pane | yes, with `Escape` in its pane |
| Interrupt a running turn together with its subagents | **no** (DEC-203) | **no** (DEC-203) | yes, with Interrupt all (drops queued messages) | **no** (DEC-203) | **no** (DEC-203) | **no** (DEC-203) |
| Told when it finishes or asks | yes, from its hooks; says when it paused on its own work | yes, from its hooks, its daemon and its pane's title; says when it paused on its own work | yes, from its hooks; says when it paused on its own work | yes, from its hooks; says when it paused on its own work; a helper's waiting card alerts once | yes, from its hooks | yes, from its hooks and its pane's title; says when it paused on its own work |
| Shows what it is doing now | yes, from a hook of its own | yes, from its daemon | yes, from our plugin in its server | **no** (BL-251) | yes, from our extension in it | yes, from its hooks |
| Says when it was last active | yes | **no** (DEC-235) | **no** (DEC-235) | **no** (DEC-235) | **no** (DEC-235) | **no** (DEC-235) |
| Answer its permission question from the bot | yes, for any tool | yes, for a command, a file edit or wider permissions | yes | yes, for a command | **no** (DEC-193) | yes, for a command |
| Answer a question of its own, with its options | **no** (DEC-192) | yes | yes | **no** (DEC-192) | **no** (DEC-217) | **no** (DEC-192) |
| Answer its folder-trust question | yes | yes | **no** (DEC-079) | yes | yes | yes |
| See how full its context is | yes, from its own files | yes, from its own files | yes, from its own files | yes, off its screen | yes, reported by this project's extension, or off its screen | yes, off its screen |
| Shows what it used | yes, tokens and an estimated cost | yes, tokens; it states no cost | yes, tokens and cost | **no** (DEC-233) | yes, tokens and cost | **no** (DEC-233) |
| Last answer on the bot | its pane's screen instead | yes, its own words | yes, its own words | its pane's screen instead | its pane's screen instead | its pane's screen instead |
| See its account's limits | yes, from the source set in Settings | yes, always | yes, from the source set in Settings | yes, from the source set in Settings | **no** (DEC-193) | yes, from the source set in Settings |
| A provider's key it stores can fill that provider's own limits row | **no** (DEC-200) | **no** (DEC-200) | yes | **no** (DEC-200) | yes | **no** (DEC-200) |
| A usage limit is read off its screen | yes | yes | **no** (DEC-107) | **no** (BL-112) | **no** (BL-184) | **no** (BL-188) |
| Roll a plan over to a fresh session | yes | yes | yes | yes | yes | yes |
| Roll over with a note | yes | yes | yes | yes | yes | **no** (BL-186) |
| Reach it from its maker's own app | yes, per session, with a default in Settings | yes, one switch for this computer | yes, by pairing this computer | yes, one switch for this computer, where a phone that asks to pair is answered too | **no** (DEC-193) | yes, one switch for this computer, and per session, with a default in Settings |
| Where its turns run | in its pane | in its shared daemon | on its server | in its pane | in its pane | in its pane |
| A new version's screens are checked | yes | yes | yes | yes | yes | **no** (DEC-196) |
| The program in its pane is verified before keys | **no** (DEC-177) | **no** (DEC-177) | **no** (DEC-177) | yes | **no** (DEC-177) | **no** (DEC-177) |

## Why not

- **Checked before a restart resumes it that its conversation still exists** (Claude, Codex, OpenCode, Pi, Antigravity): The check exists because Grok took over the `cursor-agent` command, and an old id could belong to the program before it. No other agent's command changed hands. DEC-127.
- **Choose its permissions at launch** (Pi): Pi has no permission modes. A session runs with the access Pi gives. DEC-193.
- **The "Approve for me" choice** (OpenCode): OpenCode has no rule that lets something review a request for you. BL-176.
- **The "Approve for me" choice** (Antigravity): It needs Antigravity's own sandbox, which this computer refuses. Antigravity then asks instead, and does not say so. DEC-191.
- **The "Approve for me" choice** (Pi): Pi has no permission modes. A session runs with the access Pi gives. DEC-193.
- **An "edits without asking" choice** (Claude, Codex, OpenCode, Grok, Antigravity): The owner does not want it. It would be a fifth choice beside four. DEC-201.
- **An "edits without asking" choice** (Pi): Pi has no permission modes. A session runs with the access Pi gives. DEC-193.
- **Change its permission mode mid-session** (Antigravity): Its `/config` and `/permissions` pages save a change to its own settings, which this project never writes (DEC-196); change it in the pane. BL-174.
- **Change its permission mode mid-session** (Pi): Pi has no permission modes. A session runs with the access Pi gives. DEC-193.
- **Send a message into a running turn** (Claude, Grok, Antigravity): It has no way in but its pane, so the message waits for the end of the turn. DEC-218.
- **Send it a `/` command** (OpenCode): Its command menu cannot be read well enough to know what `Enter` would run. DEC-176.
- **Compact it without a command** (Claude, Grok, Antigravity): It has no such call but in its pane. Send its own `/` command instead. DEC-219.
- **Compact it without a command** (Pi): This project's extension only reports and delivers messages. Send `/compact` instead. DEC-217.
- **Interrupt a running turn together with its subagents** (Claude, Codex, Grok, Pi, Antigravity): Only OpenCode declares a control that can end a session with its subagents; the others have no family to interrupt. DEC-203.
- **Shows what it is doing now** (Grok): Whether Grok tells a hook of each tool call, and what that costs it, was not measured. BL-251.
- **Says when it was last active** (Codex, OpenCode, Grok, Pi, Antigravity): The service takes in Claude's own export and no other agent's. DEC-235.
- **Answer its permission question from the bot** (Pi): Pi asks for no permission. DEC-193.
- **Answer a question of its own, with its options** (Claude, Grok, Antigravity): Its hook or its card takes Allow or Deny and no option. Pick one in the pane. DEC-192.
- **Answer a question of its own, with its options** (Pi): This project's extension only reports and delivers messages. DEC-217.
- **Answer its folder-trust question** (OpenCode): OpenCode asks no such question. DEC-079.
- **Shows what it used** (Grok, Antigravity): It states no tokens and no cost of a session. DEC-233.
- **See its account's limits** (Pi): Pi publishes none. It runs on whichever provider you log in to. DEC-193.
- **A provider's key it stores can fill that provider's own limits row** (Claude, Codex, Grok, Antigravity): Only the keys OpenCode and Pi store are read. Each agent's own plan has a row whatever it stores. DEC-200.
- **A usage limit is read off its screen** (OpenCode): A limit is read only from words that were measured, and OpenCode's were not. DEC-107.
- **A usage limit is read off its screen** (Grok): Grok's words at a limit have not been seen yet. BL-112.
- **A usage limit is read off its screen** (Pi): The words differ by provider, and none have been seen yet. BL-184.
- **A usage limit is read off its screen** (Antigravity): Antigravity's words at a limit have not been seen yet. BL-188.
- **Roll over with a note** (Antigravity): Antigravity has not been measured writing a note, or going on from one. BL-186.
- **Reach it from its maker's own app** (Pi): Pi has no such app. DEC-193.
- **A new version's screens are checked** (Antigravity): The check runs in an empty home, and there Antigravity stops at terms that only you can accept. DEC-196.
- **The program in its pane is verified before keys** (Claude, Codex, OpenCode, Pi, Antigravity): Only `cursor-agent` has named two different programs. The others are known by their own command. DEC-177.
