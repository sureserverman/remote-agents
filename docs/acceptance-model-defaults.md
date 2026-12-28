# Acceptance: model and effort launch defaults (2026-12-28)

Backlog-sweep Sub-plan 5, Tasks 1.1-1.3. Real Claude Code 2.1.358, Grok Build 2.0.25
(`cursor-agent`) and Pi 1.12.0, each in a throwaway `HOME` with a loopback stand-in model, no
login and no account quota; Codex 0.180.0 on a private daemon and OpenCode 2.6.7 on a private
server, also with stand-in models. Antigravity 1.6.4 (`agy`) ran with `--no-server` on the
owner's login and home in throwaway folders and the session-only `--settings` argument, with one
short real turn (master OD-23); no shared daemon was started. Every pane ran on a private tmux
server opened with `scripts/dev/drill_tmux.sh` and its own `TMUX_TMPDIR`. No real turn was
needed for the other five agents: the stand-ins showed every case, so master OD-22 and OD-31's
short real turns were not used. The owner's `settings.json` and `config.json` hashes were
unchanged after the Antigravity checks.

Verdict (Claude): told at launch
Verdict (Grok): told at launch
Verdict (Pi): told at launch
Verdict (Codex): told after launch
Verdict (OpenCode): told after launch
Verdict (Antigravity): told at launch

| Agent | How it is told | Effort levels the program accepts | Unknown model | Unknown level |
|---|---|---|---|---|
| Claude | launch: `--model`, `--effort` | `low`, `medium`, `high`, `xhigh`, `max`; default `high` | warning on the startup screen, starts with the name | warning on stderr, falls back to default `high` |
| Grok | launch: `-m`/`--model`, `--reasoning-effort` (alias `--effort`) | canonical `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`; a model accepts only the levels its `reasoning_efforts` menu declares (a model with none ignores the flag with a warning) | with no login: opens sign-in / exits 1 `Not signed in`; logged-in behaviour not measured | refused at start, exit 1, naming the model's allowed levels |
| Pi | launch: `--model` (`provider/id`, optional `:thinking` suffix), `--thinking` | `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`; default `medium` | bare `bogus`: refused at start, exit 1; `provider/bogus`: warning and starts with the custom id | warning on stderr, falls back to default `medium` |
| Codex | after launch: daemon `thread/settings/update` with `model` and `effort` | schema's `ReasoningEffort` is a non-empty string; `effort` nullable | not measured (no model or effort goes on its launch line, DEC-139) | not measured |
| OpenCode | after launch: `POST /api/session/<id>/model` with `{model: {id, providerID, variant}}` | the model's declared `variants`; `variant` is optional | not measured | not measured |
| Antigravity | launch: `--model` and `--effort` beside `--settings` | CLI accepts `none`, `low`, `medium`, `high`, `xhigh`, `max`; `Gemini Hydrogen` offers `low`, `medium`, `high`, `xhigh` (`none`/`max` warn and fall back); `--model` takes a family alias (`gemini-4-hydrogen`) or a full id (`gemini-4-hydrogen-high`) | warning and falls back to `Gemini Helium (High)` | warning and falls back to `Gemini Helium (High)` |

## Claude Code 2.1.358

- **Launch words:** `--model <model>` and `--effort <level>`.
- **Effort levels:** `low`, `medium`, `high`, `xhigh`, `max` (the help text and the invalid-value
  warning both list them). With no `--effort` the session runs at the default `high`.
- **On the screen:** the startup header names the chosen model and, when `--effort` was given,
  the effort: `standin-model with high effort · API Usage Billing`. The bottom-right hint shows
  the level too: `● high · /effort`; `--effort low` drew `○ low · /effort` and `--effort max` drew
  `◈ max · /effort`. With no `--effort` the header is `standin-model · API Usage Billing` and the
  hint still shows `● high · /effort`. The icon for the remaining levels was not captured.
- **Unknown model:** `--model bogus-model --effort high` does not refuse at start. The header
  shows `bogus-model with high effort · API Usage Billing` and the startup screen carries
  `⚠ Model "bogus-model" isn't recognized · context assumed to be 1m tokens · update Claude Code,
  or see the docs`. The program starts on the name given; what the provider does with it was not
  measured here (the stand-in answered it).
- **Unknown level:** `--effort bogus` printed on stderr
  `Warning: Unknown --effort value 'bogus' — ignoring it and using the default effort. Valid
  values: low, medium, high, xhigh, max.` and started at the default `high` (header without
  `with ... effort`, hint `● high · /effort`). The warning is not drawn on the idle TUI after it
  starts: the fallback is silent on the screen.

## Grok Build 2.0.25 (`cursor-agent`)

- **Launch words:** `-m`/`--model <MODEL>` and `--reasoning-effort <EFFORT>` (alias `--effort`).
- **Effort levels:** the CLI's canonical levels are `none`, `minimal`, `low`, `medium`, `high`,
  `xhigh`, `max`; a model's own menu comes from `[[model.<id>.reasoning_efforts]]` (entries with
  `value`/`label`) or the endpoint's `/v1/models` row. Measured two ways:
  - A stand-in model declaring no effort levels: every canonical level above was accepted on the
    command line but ignored with `warning: Stand-in has no effort levels; ignoring
    --effort/--reasoning-effort <level>`; `bogus` was refused with `unknown effort level 'bogus'`.
  - A stand-in model declaring `low`, `medium`, `high`, `xhigh`: those four were accepted with no
    warning and put in the request body as `reasoning_effort`; `max`, `none` and `bogus` were
    refused at start with `--effort/--reasoning-effort: unknown effort level '<value>'; use one
    of: low, medium, high, xhigh` (exit 1).
- **On the screen:** with declared effort levels, the composer's bottom-right border shows the
  configured model `name` and the effort in parentheses: `Stand-in (high)` for
  `--reasoning-effort high`. With no declared effort levels the border shows only `Stand-in` (the
  flag was ignored with the warning above). A non-default permission mode appends its own label
  (for example `· auto-review`); with `--permission-mode default` only `Stand-in (high)` appears.
- **Unknown model:** in the throwaway home with no login, `--model bogus` opened the sign-in
  screen in the TUI (`A browser window will open for authentication.` / `Waiting for login to
  complete…`); headless exited 1 with `Error: Not signed in.` In that unauthenticated run it did
  not start on the configured stand-in model. What a logged-in home does with an unknown model
  was not measured.
- **Unknown level:** refused at start before the TUI, exit 1, with the `use one of: ...` message
  above.

## Pi 1.12.0

Pi's installed version moved from 1.11.0 (the plan's research) to 1.12.0; `--model` and
`--thinking` still carry the same meanings and levels.

- **Launch words:** `--model <pattern>` accepts `provider/id`, a bare id or name pattern, and an
  optional `:<thinking>` suffix; `--thinking <level>` sets the level directly (`--provider` can
  restrict the provider). A fuzzy match resolved `stand-in/stand-in-mod` to the one stand-in
  model.
- **Effort levels:** `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` (help text and the
  invalid-value warning both list them). With no `--thinking` the default is `medium`. On a model
  with `reasoning: true` and no `thinkingLevelMap`, the offered levels run `off` through `high`;
  `--thinking xhigh` was accepted and drawn as `high` (clamped, no warning), and `max` was not
  separately launched. A model without `reasoning: true` drew no level in the footer.
- **On the screen:** the footer's right side shows the model id and thinking level for a
  reasoning model: `stand-in-model • high` for `--thinking high`, `stand-in-model • medium` for
  the default. Without a reasoning model it shows only `stand-in-model`. The left side is the
  context figure, for example `0.0%/128k (auto)`.
- **Unknown model:**
  - A bare `--model bogus` is refused at start, exit 1: `Error: Model "bogus" not found. Use
    --list-models to see available models.`
  - A provider-qualified `--model stand-in/bogus-model --thinking high` starts with the startup
    warning `Warning: Model "bogus-model" not found for provider "stand-in". Using custom model
    id.` and the footer shows the custom id and the chosen level (`bogus-model • high`).
- **Unknown level:** `--thinking bogus` prints on stderr `Warning: Invalid thinking level
  "bogus". Valid values: off, minimal, low, medium, high, xhigh, max` and starts at the default
  `medium` (footer `stand-in-model • medium`). The warning is not drawn on the idle TUI after
  startup: the fallback is silent on the screen.

## Codex 0.180.0

- **Launch line:** plain `codex`, with no model or effort flag (DEC-139). The initial model and
  effort came from the private home's `config.toml` (`model = "stand-in-model"`,
  `model_reasoning_effort = "low"`); the composer's model line read `stand-in-model low`.
- **Schema:** `codex app-server generate-json-schema --experimental` writes
  `v2/ThreadSettingsUpdateParams.json` for `thread/settings/update`. Besides `threadId` (the one
  required field), its properties include `model` (`string | null`, "Override the model for
  subsequent turns.") and `effort` (`ReasoningEffort | null`, a non-empty string, "Override the
  reasoning effort for subsequent turns."). Its `v2/ThreadSettingsUpdatedNotification.json`
  carries `threadId` and `threadSettings`.
- **One call on a private daemon:** in a short private `CODEX_HOME` behind `bwrap`, with a
  loopback Responses stand-in model and no login, one call over the daemon's WebSocket sent
  `{"threadId": "<thread>", "model": "second-model", "effort": "high"}` to
  `thread/settings/update`. The daemon answered `{}`. The attached TUI's model line changed to
  `second-model high · ...`, and the next turn's request to the stand-in carried
  `"model": "second-model"` and `"reasoning": {"effort": "high", "summary": "auto"}`; the first
  turn's request carried `"model": "stand-in-model"` and `"reasoning": {"effort": "low",
  "summary": "auto"}`. Both settings are therefore used by the next turn.
- **Verdict:** `told after launch` — the shared daemon's `thread/settings/update` carries both a
  model and an effort, and the next turn applies them.

## OpenCode 2.6.7

- **Session model call:** on a live session with its pane attached, `POST
  /api/session/<conversation>/model` with the nested body
  `{"model": {"id": "second", "providerID": "proof", "variant": "high"}}` answered `204` with no
  body. `GET /api/session/<conversation>` then showed `model: {"id": "second", "providerID":
  "proof", "variant": "high"}`. The flat body `{"id": "proof", "providerID": "proof", "variant":
  "low"}` was refused with `400`: the route requires the `model` envelope (the SDK `switchModel`
  shape), not the flat triple in the research summary.
- **On the screen:** with the pane attached, its composer line changed from
  `Build · Proof Proof` to `Build · Second Proof · high` — the model's display name and provider
  name, then the variant when one is set.
- **Next turn:** the request to the loopback model server before the call carried
  `"model": "proof"` and no reasoning field; after the call it carried `"model": "second"` and
  `"reasoning_effort": "high"` (the variant's `{"reasoningEffort": "high"}` setting in
  `opencode.json`). The pane did not need a restart.
- **Verdict:** `told after launch` — the session model route changes the attached session's model
  and variant, the screen shows them, and the next model call uses them.

## Antigravity 1.6.4 (`agy`)

- **Launch words:** `--model` and `--effort` sit beside the session-only `--settings` argument
  and `--no-server`; `--no-server --log-file /dev/null --settings '<json>' --model
  gemini-4-hydrogen --effort low` started in `Gemini Hydrogen (Low)`. `--settings` is never
  saved: `/home/user/.gemini/antigravity-cli/settings.json` and
  `/home/user/.gemini/config/config.json` hashes were unchanged before and after.
- **Accepted model and effort values:** `agy models` lists `gemini-helium-{high,xhigh,medium,low}`
  and `gemini-4-hydrogen-{high,xhigh,medium,low}`. `--model` accepts the family alias
  `gemini-4-hydrogen` (without `--effort` it drew `Gemini Hydrogen (Medium)`) and a full id such
  as `gemini-4-hydrogen-high`. `--effort` accepts `none`, `low`, `medium`, `high`, `xhigh`, `max`
  at the flag; for the `gemini-4-hydrogen` family the available levels were `low`, `medium`,
  `high`, `xhigh`: `--effort xhigh` drew `Gemini Hydrogen (XHigh)`, while `--effort none` and
  `--effort max` warned `gemini-4-hydrogen has no "<level>" effort (available: low, medium, high,
  xhigh). Using "Gemini Helium (High)" instead.` and fell back. A family alias with `--effort
  high` or `--effort low` drew `Gemini Hydrogen (High)` or `Gemini Hydrogen (Low)`. A full id
  with a conflicting `--effort low` drew `--model gemini-4-hydrogen-high conflicts with
  --effort=low. Using "Gemini Helium (High)" instead.`
- **On the screen:** the startup header's model line showed `Gemini Hydrogen (Low)` and the last
  row showed `? for shortcuts ... Gemini Hydrogen · low`; the default is `Gemini Helium (High)` /
  `? for shortcuts ... Gemini Helium · high`. After the short turn the transcript showed the
  prompt and reply, the context mark changed from `ctx 0%` to `ctx 5%`, and the last row kept
  `Gemini Hydrogen · low`.
- **Wrong values:**
  - An unknown model, `--model bogus-model`, showed on the startup screen
    `⚠ Warning` / `model bogus-model is not recognized as a known model or custom model in
    settings. Using "Gemini Helium (High)" instead.` and started there.
  - An invalid effort, `--effort bogus`, showed `⚠ Warning` / `invalid --effort "bogus" (valid:
    none, low, medium, high, xhigh, max). Using "Gemini Helium (High)" instead.` and started
    there.
  - `--model bogus-model --effort high` showed `--effort is not supported for model
    "bogus-model". Using "Gemini Helium (High)" instead.` and started there.
- **One short turn (OD-23):** on `Gemini Hydrogen · low`, sent `Reply with only the single word
  ok`; the pane showed the prompt and `ok` after about 4.5 s (`ctx 0%` -> `ctx 5%`). The turn ran
  with `--no-server`; no shared daemon was started and no `agy` process was left by the drill.
  Settings hashes were unchanged after the turn too.

Quota before: `agy --no-server --log-file /dev/null usage --json` — Gemini Models /
gemini-weekly `remaining_fraction` 0.00802799966186285 (0.80% left; shown as 1%), reset
2026-12-30T20:28:14Z.

Quota after: the same command after the one short turn — Gemini Models / gemini-weekly
`remaining_fraction` 0 (0% left, "You have hit your weekly limit"), reset 2026-12-30T20:28:14Z.

Not measured: a real provider refusing an unknown model after launch for Claude, Codex,
OpenCode, Grok or Pi; Claude's effort icons for medium and xhigh; Pi's `thinkingLevelMap` for
`xhigh`/`max`; Grok with a logged-in home and an unknown model; Codex and OpenCode unknown
model/variant values and their behaviour after a refusal; Antigravity a model other than
`gemini-4-hydrogen`/`gemini-helium` (including a custom model declared in settings), other
render sizes, or any further turn before the weekly quota resets on 2026-12-30T20:28:14Z; and no
engine's resume or reopen path was measured here (later Sub-plan 5 tasks).

`python3 scripts/dev/reap_drill_leftovers.py --check` printed `nothing to reap` after the
measurements.
