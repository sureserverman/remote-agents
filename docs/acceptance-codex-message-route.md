# Codex: what a turn started by a second client does

Date: 2026-12-30. Task: message-routes Sub-plan 2, 1.1.

Codex 0.180.0 with a short private `CODEX_HOME`, its own shared daemon and a stand-in model on
127.0.0.1. No account was used and no quota was spent. The panes ran on private tmux servers opened
by `scripts/dev/drill_tmux.sh`, with a throwaway `HOME` and `TMUX_TMPDIR`. The configured defaults
were `on-request` and `read-only`, which no preset sets, so a turn that ignored its preset shows it.

The call is `turn/start` with `{threadId, input: [{type: "text", text}], clientUserMessageId}`, over
the client in `adapters/agents/codex/thread_settings.py`. The connection was closed right after the
reply in every case.

## An idle pane

The model got the text once, line breaks kept, and the pane drew the prompt and the answer as its
own. A `$skill` mention brought the same skill text to the model posted and pasted, and so did a
plugin's, in the line a rollover sends (`$planning:executing-plans --adopt-handoff h-…`). Text that
begins with `/` reached the model as words: no command ran.

Verdict: pane follows -- the pane draws the message and its answer.

A thread nobody had written to took the turn too, both with only the binding `!` line in it and with
nothing at all. The failure of openai/codex issue 43053 is about resuming one, which the route does
not do.

Verdict: first turn -- a thread with no turn takes a message.

## The preset

| set before the message | what the turn recorded (`turn_context`) | a copy |
|---|---|---|
| Ask me, by `thread/settings/update` | `on-request`, `workspace-write`, `user` | to a place outside the sandbox: asked |
| Full access, the same way | `never`, `danger-full-access` | ran, not asked |

Verdict: preset -- the turn runs under the preset the service set, first turn included.

**After the daemon restarts**, the pane joins the new one by itself in about 2 seconds, and Ask me
has lost its sandbox: a posted turn and a typed one both recorded `on-request` with the configured
`read-only`. Full access was kept, both ways. So a paste is no safer there than the route, and it is
the permission pass that gives the preset again.

What the owner picks in the pane reaches the daemon at once, before anything is typed there. After
Shift+Tab a posted message ran in Plan mode, and after `/permissions` it ran under the new choice. A
message posted while the `/permissions` list was open ran, and the list stayed open.

Verdict: the pane's own choice -- a posted message runs under it, as a typed one does.

## Our connection has gone

The pane drew `Would you like to run the following command?` with our connection closed since the
reply. `y` in the pane ran the command and the turn went on.

Verdict: disconnect -- the pane still asks, and its answer counts.

## A turn is running

`turn/start` is taken, and answers with the id of the turn **already running**. The text joins that
turn: the model gets it as a second message of the same turn. While a question was open the reply
named a new turn, the question stayed, and the model got the text after the answer.

Verdict: busy -- a message sent then is a steer, and nothing refuses it. The route must look first.

## A draft in the composer

The turn ran, the pane drew it, the draft was still in the input afterwards, and the model never
saw it.

Verdict: draft -- untouched, and no reason to refuse.

## The reply

It comes within 3 ms, before the turn runs:

```json
{"turn": {"id": "01a2c473-9ca4-…", "clientTurnId": null, "rootTurnId": "01a2c473-9ca4-…",
 "items": [], "itemsView": "notLoaded", "status": "inProgress", "startedAt": null, "error": null}}
```

It does not repeat our `clientUserMessageId`. The same id sent twice started two turns, so it
protects from nothing. A thread the daemon has not loaded is `thread not found`. A method it does not have
is error -32600, `unknown variant`.

`turn/start` with no parameters is refused for what is missing and starts nothing. So `doctor` can
ask a running daemon whether it has the method (`tests/live/test_codex_message_route.py`).

Verdict: accepted -- a reply with a turn's id proves the daemon took the message. An error proves it
did not. Nothing else proves either.

## A pane that has left its conversation

After `/new`, a message sent to the old thread **ran there, and the pane showed nothing of it**. The
same holds after `/resume`, and for a thread whose pane was closed. The service learns of a `/new`
at its next look at the daemon, and of a `/resume` to a thread still loaded only at that thread's
next turn (`docs/acceptance-codex-rebinding.md`). Until then its last proof names the wrong thread.

The pane's terminal title changes at once. It is `<name> | <project>`, where the name is the
daemon's own (`thread/read`, `name`):

| the pane shows | its title | the daemon's `name` |
|---|---|---|
| a conversation with no turn yet, `/new` included | `workspace` | none |
| one with a turn, idle | `MARK_S0 first words \| workspace` | the same |
| just after `/resume` to it | `MARK_S0 first words \| workspace` | the same |
| one whose turn runs | `⠇ plain \| workspace` | `plain` |
| one that asks | `[ . ] Action Required \| plain \| workspace` | `plain` |
| a name of 153 characters | `word word … word ... \| workspace`, 60 in all | the whole name |

The project is the checkout the folder is in: `workspace` for `workspace/sub`, and the worktree's own
folder in a worktree. Without one it is the folder. It is cut at 24 characters
(`a-very-long-project-f...`).

A tab or two spaces in a name are drawn as one space. Two live panes of the owner's, with their own
configuration, had titles of this form that matched the daemon's names (compared, not recorded).

Two conversations can have one name, and every new one has none. `/resume` takes one from another
folder too: Codex asks whether to use its folder or this one. `thread/loaded/list` holds each
conversation a pane can show, and `thread/read` its name and folder. Sub-agents' threads and the one
that writes a title are on it too, told apart by `parentThreadId` and `ephemeral`.

Verdict: the pane's own conversation -- the title is no proof of a thread, but one that does not
match shows that the proof is out of date. A message may be posted only to the proven thread, while
the title is that thread's, and while no other conversation would read the same.

## `/fork`, `/side`, `/compact` and a `!` command

Asked of the route itself, in the state each one leaves:

| in the pane | what the route answers |
|---|---|
| after `/fork` | closed: the fork has the same name, and both are loaded |
| a side conversation in use | closed: the title is the side one's |
| `/compact` running | busy: the thread is `active` |
| a `!` command running | busy, the same way |

A fork and a side thread carry `forkedFromId`; `parentThreadId` is a sub-agent's alone. Both commands
failed in a session whose preset the service had set (`The server did not confirm the requested fork
permissions or directories`), Ask me and Full access alike, and the pane stayed on its conversation.
They worked without it. *(2027-01-01: why, and what was done, is in the next section.)*

Verdict: other commands of the pane -- none lets a message in beside it or into a conversation the
pane does not show.

## `/fork` on a real session, and the form of the preset

Date: 2027-01-01, Codex 0.180.0. One managed session, started through the installed service
(v7.5.0) in an empty folder with the owner's login and configuration, and sent no message. The
service had set Approve for me by itself. `/fork` was typed once, and the pane answered:

> Failed to fork current session through the app server: The server did not confirm the requested
> fork permissions or directories.

It stayed on its conversation. Codex had made the fork (`01a2d0c0-d28d-…`) and archived it again. The
session (`28812ee3-…`, conversation `01a2d0c0-a672-…`) was then closed with *Stop and close*, and its
folder removed.

**What the pane compares.** After a fork it holds the new thread's folder, roots, active permission
profile, approval policy, reviewer and file rules against its own copy of the old thread's, and
refuses on any difference (`tui/src/app_server_session.rs`, `rust-v0.180.0`). On the real session
only the file rules differed. We set the sandbox as a `sandboxPolicy`, which leaves the thread with no
active profile and a list of rules the fork does not repeat as they stand.

**The form both agree on** is the profile's name, `permissions: ":workspace"` or
`":danger-full-access"`, which the pane itself sends. Codex has taken it since 0.167.2 at the latest.
Measured on the stand-in, each in a session of its own:

| preset | sent as `sandboxPolicy` | sent by name |
|---|---|---|
| Ask me | `/fork` refused | `/fork` and `/side` work |
| Approve for me | `/fork` refused | `/fork` and `/side` work |
| Full access | `/fork` works | `/fork` works |

That Full access forked either way differs from the line above, which had both presets failing.

**It allows no more than before.** For all three presets the turn recorded the same approval policy,
reviewer, sandbox and set of file rules in both forms. So did Ask me after Full access, and after a
handoff folder's grant was withdrawn. With `network_access = true` and both temporary folders excluded
in the configuration, neither form took any of it over. With another folder in its `writable_roots`,
as in the owner's, the folder was writable in both forms alike, and `/fork` worked by name.

The name cannot carry a folder, and Codex refuses it beside a `sandboxPolicy`. So a rollover's
successor in another project keeps the old form while its grant stands, and cannot `/fork` until the
rollover ends. A session whose preset an earlier release set can after its mode is picked again.

Verdict: fork on a real session -- refused, as on the stand-in, and made to work by sending the
preset by its profile's name. The repaired form was measured on the stand-in, not on a second real
session.

## With no daemon

Since a message waits for its session's preset (BL-222), one sent while the daemon is gone is refused
after 15 seconds and nothing is typed. Before, it was pasted and waited in the input, to run on the
next daemon without its preset.

A daemon that was killed (`kill -9`, private home, 0.180.0, 2027-01-01) leaves its `daemon.pid` behind,
so the record alone still named it. Its process is now looked for as well, and it counts as gone.

Verdict: no daemon -- refused, and the owner is told to send it again.

Not measured: a real provider's turn, since the stand-in showed every case. A pane with
`tui.terminal_title` changed (it would not match, so its messages stay pasted). `/fork` and `/new`
into a separate worktree. Any other Codex version.
