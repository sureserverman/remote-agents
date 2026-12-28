# Acceptance: model and effort launch defaults (2026-12-28)

Backlog-sweep Sub-plan 5, Task 1.1. Real Claude Code 2.1.358, Grok Build 2.0.25
(`cursor-agent`) and Pi 1.12.0, each in a throwaway `HOME` with a loopback stand-in model, no
login and no account quota. Every pane ran on a private tmux server opened with
`scripts/dev/drill_tmux.sh` and its own `TMUX_TMPDIR`; the owner's own settings files were not
read or written. No real turn was needed: the stand-in showed every case below, so master OD-22's
short real turn was not used.

Verdict (Claude): told at launch
Verdict (Grok): told at launch
Verdict (Pi): told at launch

| Agent | Launch words | Effort levels the program accepts | Unknown model | Unknown level |
|---|---|---|---|---|
| Claude | `--model`, `--effort` | `low`, `medium`, `high`, `xhigh`, `max`; default `high` | warning on the startup screen, starts with the name | warning on stderr, falls back to default `high` |
| Grok | `-m`/`--model`, `--reasoning-effort` (alias `--effort`) | canonical `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`; a model accepts only the levels its `reasoning_efforts` menu declares (a model with none ignores the flag with a warning) | not matched to the configured model; with no login opens sign-in / exits 1, no fallback to the configured default | refused at start, exit 1, naming the model's allowed levels |
| Pi | `--model` (`provider/id`, optional `:thinking` suffix), `--thinking` | `off`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`; default `medium` | bare `bogus`: refused at start, exit 1; `provider/bogus`: warning and starts with the custom id | warning on stderr, falls back to default `medium` |

## Claude Code 2.1.358

- **Launch words:** `--model <model>` and `--effort <level>`.
- **Effort levels:** `low`, `medium`, `high`, `xhigh`, `max` (the help text and the invalid-value
  warning both list them). With no `--effort` the session runs at the default `high`.
- **On the screen:** the startup header names the chosen model and, when `--effort` was given,
  the effort: `standin-model with high effort · API Usage Billing`. The bottom-right hint shows
  the level too: `● high · /effort`; `--effort low` drew `○ low · /effort` and `--effort max` drew
  `◈ max · /effort`. With no `--effort` the header is `standin-model · API Usage Billing` and the
  hint still shows `● high · /effort`. The icon for the remaining levels was not captured.
- **Unknown model:** `--model bogus-model` does not refuse at start. The header shows
  `bogus-model with high effort · API Usage Billing` and the startup screen carries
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
- **Unknown model:** `--model bogus` is not matched to the configured model. With no login in the
  throwaway home the TUI opens the sign-in screen (`A browser window will open for
  authentication.` / `Waiting for login to complete…`); headless exits 1 with `Error: Not signed
  in.` It does not silently fall back to the configured initial model. A logged-in home was not
  measured.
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
  - A provider-qualified `--model stand-in/bogus-model` starts with the startup warning
    `Warning: Model "bogus-model" not found for provider "stand-in". Using custom model id.` and
    the footer shows the custom id (`bogus-model • high`).
- **Unknown level:** `--thinking bogus` prints on stderr `Warning: Invalid thinking level
  "bogus". Valid values: off, minimal, low, medium, high, xhigh, max` and starts at the default
  `medium` (footer `stand-in-model • medium`). The warning is not drawn on the idle TUI after
  startup: the fallback is silent on the screen.

Not measured yet (listed in `Not measured` below as the record is completed): a real provider
refusing an unknown model after launch; Claude's remaining effort icons; Pi's `thinkingLevelMap`
for `xhigh`/`max`; Grok with a logged-in home and an unknown model; every other agent's fields
will be appended by Tasks 1.2 and 1.3.

`python3 scripts/dev/reap_drill_leftovers.py --check` printed `nothing to reap` after the
measurement.
