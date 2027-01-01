# Claude: its telemetry export, to a receiver on this computer (2027-01-01)

Measured on Claude Code 2.1.358 on Linux, in throwaway homes, with a stand-in model and a stand-in
OTLP receiver, both on 127.0.0.1. No login and no real turn were used. Each Claude ran in a pane on a
server opened by `scripts/dev/drill_tmux.sh`, with only the loopback network, so nothing could reach
the maker. The model name was `claude-sonnet-5`; the stand-in made up the answers and the token
counts. The maker's page is code.claude.com/docs/en/monitoring-usage, read the same day. What
follows is what was seen, unless it says "the page".

Build: yes

All five conditions held. Two things must go with it. The owner's own `settings.json` can overrule
the launch's variables, so the content switches are also set to 0 through `--settings` (see
"Content"). The receiver keeps named attributes only, and drops the rest.

## Verdicts

Verdict: events -- six variables at launch switch it on. Claude then POSTs JSON to `/v1/logs`. A plain turn sends `user_prompt`, `tool_decision`, `tool_result`, `api_request` and `assistant_response`.

Verdict: delay -- holds (condition 1). Over twenty tool calls, each result's event came at most 0.99 s after the result with a 1 s interval, and at most 4.99 s after it with the default 5 s.

Verdict: session -- holds (condition 2). The header set at launch was on every request: 9 of 9, across a helper, two background shells and a `/clear`. `/clear` changed Claude's own `session.id`; the header stayed.

Verdict: content -- holds (condition 3). With the launch's variables, no prompt, answer, command or output marker was in any received byte. The provider's error text and a custom command's name were.

Verdict: cost -- holds (condition 4). A turn of twenty calls took 1.3% longer with the export on where the model answered at once, and 0.2% longer where each answer took 0.2 s. Two sessions that both had it off differed by 0.4% and under 0.1%.

Verdict: receiver down -- holds (condition 5). With nothing listening the pane showed no error and the turn took 0.9% longer at most, within the noise of one round. A receiver that never answers and one that answers 401 were as quiet: 1.4% and 1.6%.

Verdict: helpers and shells -- a helper's calls arrive one by one, marked with `agent_id`, and its end is `subagent_completed`. A background shell's exit has no event of its own; the turn that Claude starts on hearing of it does.

## What the launch sets

| Variable | Value | Left out |
|---|---|---|
| `CLAUDE_CODE_ENABLE_TELEMETRY` | `1` | nothing is sent |
| `OTEL_LOGS_EXPORTER` | `otlp` | nothing is sent |
| `OTEL_EXPORTER_OTLP_LOGS_PROTOCOL` | `http/json` | protobuf is sent |
| `OTEL_EXPORTER_OTLP_LOGS_ENDPOINT` | `http://127.0.0.1:<port>/v1/logs` | nothing arrives |
| `OTEL_EXPORTER_OTLP_LOGS_HEADERS` | `<header>=<token>` | the header is missing |
| `OTEL_LOGS_EXPORT_INTERVAL` | `1000` (milliseconds) | every 5 seconds |

- The names without `LOGS_` (`OTEL_EXPORTER_OTLP_PROTOCOL`, `…_ENDPOINT`, `…_HEADERS`) work too, and
  then the endpoint has no path. The "Left out" column was measured with those.
- **Use the `LOGS_` names.** With an endpoint, headers and metrics of the owner's own in
  `settings.json`, the launch's events still came here with our header, and the owner's metrics went
  to the owner's receiver. The owner's own header came here as well. With the general names the
  owner's settings won: the events went to the owner's receiver, with our token.
- An owner who sends events to a collector of their own would lose them there. Set nothing in that case.
- The token may be `<uuid>.<64 hex digits>`; it arrived unchanged.
- `DISABLE_TELEMETRY`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` and `DO_NOT_TRACK` each left the
  export as it was. So an owner who has them set gets the events.
- A command and a hook that Claude starts see `CLAUDE_CODE_ENABLE_TELEMETRY`, but no `OTEL_…`
  variable and not the token.
- Metrics are needed for nothing here. None were sent, because `OTEL_METRICS_EXPORTER` was not set.
  Tokens, cost and tool names are all in the events.

Never set these to 1. Each was tried alone, with the same markers:

| Variable | What it then exported |
|---|---|
| `OTEL_LOG_USER_PROMPTS` | prompts, and answers too where the next one is not set |
| `OTEL_LOG_ASSISTANT_RESPONSES` | answers |
| `OTEL_LOG_TOOL_DETAILS` | commands, file paths, the text of edits, a helper's prompt |
| `OTEL_LOG_RAW_API_BODIES` | the whole conversation, with output and `CLAUDE.md` |

`OTEL_LOG_TOOL_CONTENT` added nothing to events; the page says it fills trace spans. So leave it, and
`OTEL_TRACES_EXPORTER`, `CLAUDE_CODE_ENHANCED_TELEMETRY_BETA`, `ENABLE_BETA_TRACING_DETAILED` and
`BETA_TRACING_ENDPOINT`, unset too.

**The launch's environment is not the last word.** With the four variables at 1 in the `env` of the
owner's `settings.json` and at 0 in the launch's environment, prompts and answers were exported. With
`--settings '{"env": {"OTEL_LOG_USER_PROMPTS": "0", …}}'` at launch they were not. The token does not
belong there: a command line can be read by others.

## The requests

- `POST /v1/logs`, HTTP/1.1, `content-type: application/json`, with a `content-length`. Not
  compressed. The connection is kept and used again. `200` with `{}` was accepted.
- With a 1 s interval the first request comes about 1.1 s after the start: 13 events, 18.5 KB; 24 KB
  with six hooks. Twelve of the 13 are `plugin_loaded`, which say nothing of use here.
- An event takes about 1.6 KB. A body with one second of work was typically 5 KB. A fast turn of twenty
  calls made one of 95 KB. The largest was 199 KB, after a receiver had not answered. No upper limit was
  looked for.
- An idle session sends nothing: no request in 40 s.

One event, with invented values. All attributes are a list of key and typed value:

```json
{"resourceLogs": [{
  "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "claude-code"}}], "droppedAttributesCount": 0},
  "scopeLogs": [{
    "scope": {"name": "com.anthropic.claude_code.events", "version": "2.1.358"},
    "logRecords": [{
      "timeUnixNano": "1700000000000000000", "observedTimeUnixNano": "1700000000000000000",
      "body": {"stringValue": "claude_code.tool_result"},
      "attributes": [
        {"key": "event.name", "value": {"stringValue": "tool_result"}},
        {"key": "event.sequence", "value": {"intValue": 41}},
        {"key": "session.id", "value": {"stringValue": "00000000-0000-4000-8000-000000000000"}},
        {"key": "tool_name", "value": {"stringValue": "Bash"}},
        {"key": "duration_ms", "value": {"stringValue": "12"}}],
      "droppedAttributesCount": 0}]}]}]}
```

`timeUnixNano` is a string and `intValue` a number. `duration_ms` is a string in `tool_result` and a
number in `api_request`.

## Attributes

Resource: `host.arch`, `os.type`, `os.version`, `service.name`, `service.version`, all strings.
Scope: a name and a version, no attributes. Every record has `event.name`, `event.timestamp`,
`session.id`, `user.id`, `terminal.type`, `anthropic.provider` (strings), `event.sequence` (integer) and
`anthropic.custom_base_url` (boolean). All but the start's events have `prompt.id` (string).

| Event | Its own attributes (string unless marked: i integer, d double, b boolean, a array) |
|---|---|
| `user_prompt` | `prompt_length`, `prompt` and `prompt_text` (both `<REDACTED>`), `message.uuid`, `command_name`, `command_source` |
| `tool_decision` | `decision`, `source`, `tool_name`, `tool_use_id`, `tool_source`, `permission_mode`, `request_id`, `model`, `canonical_model`, `agent_id` |
| `tool_result` | `tool_name`, `tool_use_id`, `success`, `duration_ms`, `tool_input_size_bytes`, `tool_result_size_bytes`, `decision_source`, `decision_type`, `error_type`, `request_id`, `agent_id` |
| `api_request` | `model`, `canonical_model`, `input_tokens` i, `output_tokens` i, `cache_read_tokens` i, `cache_creation_tokens` i, `cache_creation_5m_tokens` i, `cache_creation_1h_tokens` i, `cost_usd` d, `cost_usd_micros` i, `context_window_size` i, `duration_ms` i, `ttft_ms` i, `query_source`, `request_status`, `request_id`, `speed`, `effort`, `cache_outcome`, `cache_ttl`, `agent.name`, `agent_id` |
| `assistant_response` | `response_length` i, `response` (`<REDACTED>`), `model`, `canonical_model`, `query_source`, `request_id`, `message.uuid`, `agent_id` |
| `api_error` | `error`, `status_code` i, `attempt` i, `duration_ms` i, `model`, `canonical_model`, `speed`, `effort`, `query_source`, `skill.name` |
| `subagent_completed` | `agent_type`, `agent.source`, `is_built_in` b, `is_async` b, `total_tokens` i, `total_tool_uses` i, `duration_ms` i, `model`, `final_model`, `canonical_model`, `model_swapped` b, `agent_id` |
| `skill_activated` | `skill.name`, `invocation_trigger`, `skill.source` |
| `hook_registered` | `hook_event`, `hook_type`, `hook_source`, `safe_mode` |
| `hook_execution_start` | `hook_event`, `hook_name`, `num_hooks`, `managed_only`, `hook_source`, `safe_mode`, `agent_id` |
| `hook_execution_complete` | the same, and `num_success`, `num_blocking`, `num_non_blocking_error`, `num_cancelled`, `total_duration_ms`, `num_outputs_persisted`, and four `…_chars` counts |
| `plugin_loaded` | `plugin.name`, `marketplace.name`, `plugin.scope`, `enabled_via`, `plugin_id_hash`, `safe_mode`, `has_hooks` b, `has_mcp` b, `host_owned_mcp` b, `skill_path_count` i, `command_path_count` i, `agent_path_count` i |
| `managed_settings_resolved` | `managed_settings.` and: `trigger`, `sources` a, `source_behavior`, `helper.state`, `helper.applied` |

- **Tokens and cost** are in `api_request` only, one event per request. The sum over a session includes
  helpers and Claude's own small requests (`query_source` `generate_session_title`).
- **The tool's name** is in `tool_decision` and `tool_result`; `tool_use_id` joins the two.

## Content

Each marker was a made-up word put in one place. Every received header and body was searched.

| Exported | Where the marker was |
|---|---|
| no | the prompt; the answer; a command, its description, its output; a failed command's error output; a file's name and text; an edit's new text; `CLAUDE.md`; a helper's prompt, description, command and answer; a command typed with `!`; a custom command's text; a hook's command; the folder; the home path |
| yes | the provider's error text, in `api_error` as `error`; a custom command's name, in `api_error` as `skill.name`; the tool call's id |

The same search with `OTEL_LOG_RAW_API_BODIES=1` found every marker except the hook's command, so the
search works. The error text is the provider's words: do not keep `error`. Both
exported names stayed with all the content variables at 0.

## Delay

Twenty calls, one after another: 14 short commands, 3 reads, 3 edits. Seconds from the model
receiving the result to the receiver receiving its event:

| Interval | Model waits before each answer | Least | Median | Most | Arrived before the turn ended |
|---|---|---|---|---|---|
| 1 s | 1 s | 0.48 | 0.98 | 0.99 | 20 of 20 |
| 5 s (also the default) | 1 s | 0.38 | 2.69 | 4.99 | 16 of 20 |
| 0.2 s | 1 s | 0.15 | 0.18 | 0.19 | 20 of 20 |
| 1 s | none; a 4 s turn | 0.24 | 0.91 | 0.99 | 16 of 20 |

From the stamp each command wrote itself, the delays were about 0.01 s longer. 1 s is the shortest
sensible interval: 0.2 s makes more requests, and nobody reads a page that fast.

**Is there an event when a tool starts?** Yes, in effect. `tool_decision` with `accept` is made when the
call is allowed, just before it runs. It arrived 0.5 s into a 15 s command; `tool_result` came after
the end.

| What happened | What was sent |
|---|---|
| a question waits for the owner | nothing until it is answered; then `tool_decision`, `source` `user_temporary` |
| the owner refused it with Esc | `tool_decision` with `reject`, and no more |
| Esc during a command | `tool_result`, `success` `false`, `error_type` `ShellError` |
| Esc during an answer | `api_request`, `request_status` `cancelled` |
| a 12 s answer, a 15 s command | nothing in between |
| a session with hooks | `hook_execution_start` and `…_complete` for each; a turn's bytes grow by about 1.5 KB per event |
| the provider answers 529 | nothing in the first 12 s, while Claude tried again |

So "last active" stands still during a long command or a long answer. That alone is no sign of a stuck
session. A command is running while an accepted `tool_decision` has no `tool_result` with its
`tool_use_id`. The last event is no guide: the `api_request` of the same answer is made after the
`tool_decision`.

## Helpers and background shells

- A helper's `tool_decision`, `tool_result`, `api_request` and `assistant_response` came while it worked,
  each with `agent_id`, and after the session's own turn had ended. `subagent_completed` came at its end.
  `query_source` was `agent:builtin:general-purpose`.
- A background shell sent `tool_result` at once, when it was started. Nothing was sent at its exit as such.
  Claude then started a turn by itself, which sent `user_prompt`, `api_request` and `assistant_response`.
- So a `user_prompt` is not always the owner's. The one after a helper or a shell has the same
  attributes as the owner's.

## Cost

The twenty calls were 14 commands (`ls`, `grep`, `wc`, `sed`, `sort`, `find`, `tail`, `stat`, `date`,
three of `git`, one short `python3`), four reads and two edits, one call per answer, in a small git
folder. All sessions were open at once. Each round gave every session one turn, in a new random order.
The time is the stand-in model's own clock, from the turn's first request to the one with the twentieth
result. Each turn was compared with the mean of the two "off" turns of the same round, because turns
grew longer as the conversation did (0.48 s to 1.1 s).

| Form | Model answers at once: 120 rounds, a 0.8 s turn | Each answer takes 0.2 s: 30 rounds, a 4.6 s turn |
|---|---|---|
| off, one session against the other | -0.4% (-2.2 to +1.4) | 0.0% (-0.2 to +0.2) |
| on, 1 s interval | +1.3% (-0.5 to +2.9), 10 ms | +0.2% (0.0 to +0.3), 8 ms |
| on, 0.2 s interval | +1.1% (-0.2 to +2.5), 8 ms | not run |
| nothing listening | +0.9% (-0.6 to +2.8), 6 ms | +0.1% (-0.1 to +0.3), 5 ms |
| receiver never answers | +1.4% (-0.3 to +3.3), 11 ms | +0.1% (-0.1 to +0.2), 5 ms |
| receiver answers 401 | +1.6% (-0.4 to +3.2), 12 ms | +0.1% (0.0 to +0.4), 6 ms |

Medians, with the middle half in brackets. Three sets of fresh sessions each, on 16 cores, with a load
average of 1.3 to 3.0 and another drill on the host. The noise of one round is larger than the effect;
the median over all rounds is not, and its 95% range for "on" was +0.5% to +1.9% and +0.1% to +0.3%.

## Receiver down

- **Nothing listening:** events made while it is down are lost after a few seconds. When the receiver came
  back, a turn from 2 s before was delivered and one from 18 s before was not. Claude needed no restart.
- **A receiver that never answers:** Claude waits 10 s, drops the batch and goes on to the next one, so
  requests come every 11 s. `/exit` took 2.0 s in place of 0.02 s, in 3 of 3.
- **401:** each batch was sent once and dropped.
- In all three the pane was read about six times a second for 121 s, over eight turns, and never showed a
  word of it: no error, no warning, no name of the export. Nor did it after 41 turns. `/exit` was as
  fast as with the export off, except as above.

## The owner's own compression and proxy

Measured on 2027-01-01 by `tests/live/test_claude_telemetry_live.py`, and by a copy of it with a proxy.

- With `OTEL_EXPORTER_OTLP_COMPRESSION` at `gzip` in the owner's settings Claude compresses this export too.
  The service does not read it, and the page said nothing. `OTEL_EXPORTER_OTLP_LOGS_COMPRESSION` at `none` in
  `--settings` is the way round.
- With `HTTP_PROXY` in the owner's settings and no `NO_PROXY`, the requests to the model went to the proxy.
  The export did not, and neither did its token.

## Limits

Not measured: a signed-in account, for which the page says events also carry the e-mail address and the account and organization ids, so the receiver must not keep them; a real model, and whether a real provider's error text ever quotes a prompt; MCP tools (Anthropic's page says that a tool of a server the owner added is named `mcp_tool`) and third-party plugins and skills; auto mode; agent teams; `claude --bg`; compaction; a proxy variable in the environment rather than the settings, or `HTTPS_PROXY`; managed settings; the time to start; a busy or slow host; macOS; any version other than 2.1.358.

A session keeps the address and the token it was started with. While the service is stopped, any user of this
computer can listen on that port and take what the session sends.
