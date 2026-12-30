# Codex: a file edit, wider permissions and a question of its own, answered by a second client (2026-12-30)

Measured on Codex 0.180.0, on its own shared daemon in a private `CODEX_HOME`, with a stand-in
model and the "Ask me" preset. No login and no real turn were used. The pane was up throughout. "A
late client" connects after the question is on the pane, calls `thread/resume` and listens.

## A file edit: `item/fileChange/requestApproval`

```json
{"method": "item/fileChange/requestApproval", "id": 0, "params": {"threadId": "…", "turnId": "…",
 "itemId": "call_1", "startedAtMs": 1798636711329, "reason": null, "grantRoot": null}}
```

Verdict, answered from outside: yes. A late client is sent the request again under the same id. `accept` wrote the files, `decline` did not, and each time `serverRequest/resolved` came and the pane's question closed.
Verdict, what it approves can be shown: yes. The request names no file, but `thread/resume` first sends that client `item/started` with the edit, under the request's own `itemId`.

```json
{"method": "item/started", "params": {"item": {"type": "fileChange", "id": "call_1", "status": "inProgress",
 "changes": [
  {"path": "/…/d.txt", "kind": {"type": "delete"}, "diff": "gone\n"},
  {"path": "/…/m.txt", "kind": {"type": "update", "move_path": "/…/n.txt"}, "diff": "@@ -1,2 +1,2 @@…"},
  {"path": "/…/z.txt", "kind": {"type": "add"}, "diff": "z\n"}]}}}
```

- It came before the request in every run, with `excludeTurns` true, also when no other client had
  been there. An edit that had ended was not sent.
- The paths are absolute. The list holds every file of the edit, one inside the writable folder
  too, as the pane's does.
- `thread/turns/list`, `thread/items/list` and `thread/read` do not hold it. This is what the record
  of 2026-12-23 saw; it did not look at what `thread/resume` sends.
- A new file (`add`) writes over one that is there. The request does not say so.
- Its decisions are `accept`, `acceptForSession`, `decline` and `cancel`. `acceptForSession` lasts
  and `cancel` ends the turn.
- The `PermissionRequest` hook runs, with `apply_patch` as its tool.

## Wider permissions: `item/permissions/requestApproval`

```json
{"method": "item/permissions/requestApproval", "id": 0, "params": {"threadId": "…", "turnId": "…",
 "itemId": "call_1", "environmentId": "local", "startedAtMs": 1798636524018, "cwd": "/…/workspace",
 "reason": "Need a folder", "permissions": {"network": {"enabled": true}, "fileSystem": {
  "read": ["/etc/ssl"], "write": ["/…/w"], "entries": [
   {"path": {"type": "path", "path": "/etc/ssl"}, "access": "read"},
   {"path": {"type": "path", "path": "/…/w"}, "access": "write"}]}}}}
```

Verdict, answered from outside: yes. It is sent again under the same id, and the reply closes the pane's question.
Verdict, what it approves can be shown: yes. The request holds each folder it wants to read or write, and the network, in whole.

- The reply is not a decision but what is granted: `{"permissions": {…}, "scope": "turn"}`. An empty
  `permissions` is the refusal: the model was told that nothing was granted, and the turn went on.
- `turn` is the shortest scope there is. The grant holds for the rest of that turn, not for one
  command. In the next turn the same request was asked again, and a write to the folder failed.
- The model's tool for it is behind `request_permissions_tool`, which 0.180.0 has off and calls
  "under development". It was turned on for this measurement.
- No hook runs. Only the pane's title says `Action Required`.

## A question of its own: `item/tool/requestUserInput`

```json
{"method": "item/tool/requestUserInput", "id": 0, "params": {"threadId": "…", "turnId": "…",
 "itemId": "call_1", "isBlocking": false, "autoResolutionMs": null, "questions": [
  {"id": "colour", "header": "Colour", "question": "Which colour?", "isOther": true, "isSecret": false,
   "options": [{"label": "Red (Recommended)", "description": "Warm"}, {"label": "Blue", "description": "Cold"}]}]}}
```

Verdict, answered from outside: yes. It is sent again under the same id, and one reply answers all of its questions and closes the pane's.
Verdict, what it asks can be shown: yes. It holds each question, its options and whether other words are allowed (`isOther`, true each time).

- The thread's flag is `waitingOnUserInput`, not `waitingOnApproval`.
- The reply is `{"answers": {"colour": {"answers": ["Blue"]}}}`, by question id, with the option's label.
- For words of the owner's own the pane sends two: `["None of the above", "user_note: my words"]`. The
  model gets what is sent as it is.
- A reply that leaves a question out is taken, and the model sees it missing. One with no answer at
  all (`{"answers": {}}`) closes the pane's question too, and the turn goes on.
- Codex refuses a question with no options before anyone is asked. It passes on `isSecret`.
- As Codex comes, only Plan mode offers the tool to the model (`default_mode_request_user_input` is off).
- No hook runs. Only the pane's title says `Action Required`.

## An answer given in the pane first

The owner answered the question in the pane while a client held it. The client was sent
`serverRequest/resolved`, and what it replied after that changed nothing: the model had the pane's
answer. The pane of 0.180.0 kept no question that another client had answered (openai/codex 46169).

Not measured: a real model's requests; a permission named by a pattern or by a special place, which the schema has and the tool cannot ask for; two of these questions waiting at once; a sub-agent's.
