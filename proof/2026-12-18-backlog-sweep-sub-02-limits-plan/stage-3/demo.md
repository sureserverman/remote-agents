# Plan demo — 2026-12-18-backlog-sweep-sub-02-limits-plan

Environment: (see below)

Fill in Verdict and Evidence under each Outcome. Do not edit the quoted lines.

Evaluator run 2026-12-19, 07:43–08:15 UTC, worktree `cc190d73` (backlog-sweep), built with
`uv sync --locked` and run as `.venv/bin/python -m remote_agents tui` in a private tmux server
whose HOME is a disposable directory (see `# Run record`). `$H` below is that directory.
Screen text is quoted from `tmux capture-pane -p`; the limits pane is the right-hand column.

# Stage 2

## Outcome 1
> Works: the OpenCode limits row in Settings cycles `off`, `usage-api`, `ollama-cloud`, and a press changes it at once
Verdict: holds
Evidence:
- Dashboard → `F2` → Down ×5 onto `OpenCode limits · off`, whose hint reads
  `A press sets: on (reads the OpenCode service, which calls opencode.ai; unqualified, so withheld)`.
- Enter (07:44:52): status line `OpenCode limits is now on (reads the OpenCode service, which calls
  opencode.ai; unqualified, so withheld).`; row `OpenCode limits · on (…)`, hint `A press sets: Ollama
  Cloud (reads the Ollama key OpenCode stores, calls ollama.com)`; `$H/.config/remote-agents/config.toml`
  line 12 `opencode_limits_source = "usage-api"`.
- Enter (07:44:56): `OpenCode limits is now Ollama Cloud (reads the Ollama key OpenCode stores, calls
  ollama.com).`, hint `A press sets: off`; file `opencode_limits_source = "ollama-cloud"`.
- Enter (07:45:02): `OpenCode limits is now off.`; file `opencode_limits_source = "off"`.
- Each press changed the row, the status line and the file within 0.8 s (the capture delay). The
  three values are the config's words. The row's words are `off`, `on (…)` and `Ollama Cloud (…)`.

## Outcome 2
> Works: with `ollama-cloud` chosen, OpenCode's row shows the plan's used share and its reset, and the opened row says `via Ollama API`
Verdict: holds (shown with a synthetic ollama.com answer. The owner's key and account were not used, per the run's limits.)
Evidence:
- Setup: a fake key in `$H/.local/share/opencode/auth.json` (mode 600). A local HTTPS proxy
  (`scripts/fake_ollama_proxy.py`, port 18445) answered `CONNECT ollama.com:443` itself, using a
  throwaway CA. It served Ollama's documented legacy body (`session.remaining_percent 75`, resets
  in 3 h; `weekly.remaining_percent 40`, resets in 3 d). The dashboard ran as `env
  https_proxy=http://127.0.0.1:18445 SSL_CERT_FILE=<throwaway ca.pem> strace -f -e trace=connect …
  python -m remote_agents tui`. The product itself was not changed. strace: all 8 connects in that run
  went to 127.0.0.1:18445, none to ollama.com.
- Proxy log: `08:01:55 'CONNECT ollama.com:443 HTTP/1.1' -> TLS ok; request 'GET /api/balance
  HTTP/1.1'; auth scheme Bearer; answered 200 (legacy)`.
- Limits pane at 08:02: `opencode   ██░░░░░░  25%   2h  █████┃░░  60%   2d  ▲ 3 over`.
  25% = 100 − 75 and 60% = 100 − 40. The `2h` and `2d` countdowns match the 2 h 59 m and 2 d 23 h left.
- Tab ×2 onto the pane, Down ×3, Enter: `week    60% used · 57% of the week gone · 3 points over
  even spend` / `read    16s ago · via Ollama API`.
- Monthly body (08:03:14, opened): `month ███┃░░░░  28%  ↻ 19d` / `read    17s ago · via Ollama API`.

## Outcome 3
> Works: a plan with session and weekly limits fills the `5h` and `week` columns; a plan with a monthly allowance draws one `month` bar
Verdict: holds (synthetic answers, same setup as Outcome 2. Whether other accounts really answer the monthly shape is still an unchecked premise.)
Evidence:
- Legacy body, wide table at 160x48: `5h ↻ week ↻ vs pace` header, and
  `opencode   ██░░░░░░  25%   2h  █████┃░░  60%   2d  ▲ 3 over`. The 5h figure is under `5h`
  and the week figure under `week`, aligned with claude's `███░░░░░  28%   2h  ███┃█░░░  61%   3d`.
- Monthly body (`balance_usd 72.5`, `allowance_usd 100`, period 10 days ago to 20 days ahead), served
  08:02:55. The pane switched to stacked rows and OpenCode drew one bar:
  `opencode` / `  month ███┃░░░░  28%  ↻ 19d`. 27.5% used rounds to 28%. There is no 5h or week bar.

## Outcome 4
> Works on the bot: the same row and the same Settings choice
Verdict: not shown here
Evidence: needs: the owner's phone on the upgraded service


## Outcome 5
> OpenCode holds no Ollama Cloud key → the row asks for a sign-in, and nothing is sent
Verdict: holds
Evidence:
- `$H/.local/share` did not exist (`ls: cannot access …/home/.local/share`). Ollama Cloud was chosen
  in Settings at 07:45:11, then Esc.
- Limits pane: `opencode                                 sign in to opencode`.
- The dashboard ran under `strace -f -tt -e trace=connect -o strace-run1.log` from 07:44:25 to
  07:58 with `ollama-cloud` chosen and no key. The log has 35 lines and `grep -c connect` = 0.
  There was no DNS lookup and no TCP connect of any kind, only child exits and SIGWINCH.

## Outcome 6
> ollama.com refuses the key (`401`) → the row asks to `sign in to opencode`; any other refusal or error, or no answer in 5 seconds → the row reads as unreadable; either way the next try is a minute later
Verdict: holds
Evidence:
- **Real ollama.com, fake key** `ra-demo-not-a-key` (strace-run4, no proxy). strace:
  `08:13:17.645770 connect(7, {… sin_port=htons(443), sin_addr=inet_addr("34.36.133.15")} …)`.
  At 08:13:25 the row read `opencode  sign in to opencode`. The next try was
  `08:14:17.838335 connect(… htons(443) … "34.36.133.15")`, 60 s later. F10 was sent at
  08:14:18, so no third try was possible. These were 2 requests to ollama.com, the whole run's budget.
- **No answer** (strace-run2): `https_proxy` pointed at a local listener that accepts and never
  answers. Its log: `07:59:05 accepted; first line: b'CONNECT ollama.com:443 …'; answering nothing`.
  The row was blank at 07:59:08 and read `opencode  unreadable` at 07:59:10, 5 s later. The next try
  was `08:00:10 accepted …`, 65 s after the first and 60 s after the timeout. Nothing was forwarded.
- **Another refusal** (synthetic upstream, strace-run3): `08:05:55 … answered 503 (503)` gave
  `opencode   unreadable`. A synthetic 401 (`08:03:55 … answered 401`) gave `opencode   sign in
  to opencode`.
- Spacing note: after a near-instant synthetic 401 or 503 the next try came 120 s later, three
  times running (08:03:55 → 08:05:55 → 08:07:55 → 08:09:55 → 08:11:55). After a 200 it came 60 s
  later (08:01:55 → 08:02:55 → 08:03:55). The real ollama.com refusal above was retried after 60 s.
  This is listed below as Minor finding m1.

# Stage 3

## Outcome 7
> Works: an opened row read seconds ago says `read 40s ago`, not `0m ago`
Verdict: holds
Evidence:
- Synthetic Claude reading in the disposable home:
  `env -i HOME=$H … python -m remote_agents install-agent-hooks --provider claude`, then
  `… python -m remote_agents statusline < statusline.json` (5h 28%, week 61%), fed at 07:48:00.6.
  The claude row was opened (Tab to Limits, Enter).
- Sampled every 5 s: `07:48:25 read 24s ago · via status line`, `07:48:40 read 39s ago`,
  `07:48:45 read 44s ago`, … `07:49:00 read 59s ago`, `07:49:05 read 1m ago`. The age counts up
  while the row stays open.
- Second build home (h3), Codex rollout line appended 07:54:23, codex row open:
  `07:55:03 read 40s ago · via rollout file`, `07:55:18 read 55s ago`, `07:55:23 read 1m ago`.
  At 08:03:14 an OpenCode row opened in Outcome 2 read `17s ago · via Ollama API`.

## Outcome 8
> Works: on a narrow terminal, pressing `h` updates the Remote Control words in the header at once
Verdict: holds
Evidence:
- `tmux resize-window -x 40 -y 24`. The header read `   claude Claude's default · codex` /
  ` unreachable`.
- `h` (07:49:30) opened Settings with `Codex Remote Control · unreachable` highlighted. Then Up,
  then Enter: `Claude Remote Control is now on.`. Esc, and the capture 0.27 s later (07:49:46.999)
  read ` No ses…  claude on · codex unreachable`. The counts are cut with `…`, and the words changed
  without waiting for a poll.
- Again at 07:50:03: `Claude Remote Control is now off.` → 0.25 s later
  ` No se…  claude off · codex unreachable`.
- Repeated in home h3 from Sessions focus (07:57:24 and 07:58:00) with the same result.
- The Codex row was not pressed. Codex Remote Control is out of bounds for this run, and no codex
  binary was on PATH here.
- Contrast: in v0.85.1 (git archive, `uv sync --locked --no-dev`), `h` at 40x24 from Sessions
  focus crashed the dashboard: `NoActiveWorker: push_screen must be run from a worker when
  wait_for_dismiss is True`.

## Outcome 9
> Works: a very wide, short dashboard keeps the wide table
Verdict: holds
Evidence:
- Same synthetic readings (claude and codex) in two homes, v0.85.1 on `ra-demo-s3v` and the
  worktree on `ra-demo-s3w`, resized together.
- 260x22 and 260x24. The worktree drew the wide table, `5h ↻ week ↻ vs pace` / `claude
  ███░░░░░  28%   3h  ███████┃██░░░░░░  61%   3d  ▲ 18 over` / `codex   ████████  96%   1h
  ███████░░░░┃░░░░  40%   1d  ▼ 31 under` / opencode / cursor-agent / banked lines.
  v0.85.1 went to one line per agent at the same sizes (`claude    wk ███┃█░░░ 61% 3d ▲18`).
- 260x20 and 260x21: both builds go to one line per agent. The region is too short for the
  table, which is the intended fallback.

## Outcome 10
> Works: the one-line-per-agent layout reads the same on both surfaces as in v0.85.1
Verdict: not shown here (console half holds; the bot half needs the owner's phone on the upgraded service, or a bot token this run may not use)
Evidence:
- Console: the limits box was cut out of each capture and compared between v0.85.1 and the worktree,
  same readings, same sizes. It was byte-identical at 260x20, 260x21, 200x18, 160x20, 120x18,
  80x24, 60x30 and 40x24. Example at 260x20, both builds:
  `claude    wk ███┃█░░░ 61% 3d ▲18` / `codex     5h ████████ 96% 1h` /
  `opencode  off in Settings` / `cursor-…  off in Settings`.
  At 80x24: `claude   wk ███┃█░░░ 61% ▲18` / `codex    5h ████████ 96%` / `openco…  off in Settings`.
  At 40x24: `claude  ███…` / `codex   ███…` / `openc…  off…` / `curso…  off…`.
  At 100x16 the lines drawn are identical. v0.85.1 shows one row fewer because its status area is a
  row taller. 260x22 and 260x24 differ by design (Outcome 9).
- Bot: `python -m remote_agents telegram-ui-audit` in the disposable home exits 1 with
  `ConfigError: Telegram environment file is missing`. The bot cannot be rendered without
  Telegram credentials, which this run may not use.

# Findings

No Blocking finding. Outcomes 1–3 and 5–9 hold. Outcome 4 is not shown here, and neither is the
bot half of Outcome 10.

- **m1 (Minor).** After a near-instant refusal the next try is two minutes away, not one. This was
  against the local synthetic upstream, three of three times (401 and 503). A 200 was retried after
  60 s. A 5 s timeout was retried after 65 s. The real ollama.com 401 was retried after 60 s. On a
  fast refusal, the 60 s floor and the dashboard's 60 s refresh seem to miss each other by a hair.
  After the owner signs in, recovery can take up to two minutes.
- **m2 (Minor, may predate this plan).** F5 does not re-read the limits pane. A new Claude
  reading (hop installed, F5 at 07:45:56) and a new Codex rollout line (F5 at 08:09:13, week
  40%→45%) appeared only at the next minute refresh. The README says F5 "re-reads whatever the
  screen you are on shows".
- **m3 (Minor, outside this plan).** `telegram-ui-audit` with no `telegram.env` prints a full
  Python traceback, not a one-line message.
- Observation: OpenCode's row cannot be opened while it reads `sign in to opencode` or
  `unreadable`. The cursor moves only between claude and codex. With a reading it opens. Codex opens
  even at `no reading yet`.
- Observation: the monthly bar draws the pace tick `┃` but the name line has no pace words.
  Claude's name line has `▲ 18 over`. The README promises pace words for weekly and daily windows
  only, so this may be intended.
- Observation, outside this plan: the same `projects: []` registry file reads `The project registry
  is not valid…` on the branch and `No project matches that filter.` on v0.85.1.

# Run record

- Disposable homes (mode 700), all under `/tmp/claude-1000/s/958172892276/scratchpad/rademo/`:
  `home` (worktree, Outcomes 1–9), `h2` (v0.85.1), `h3` (worktree, compared with h2).
- Private tmux sockets: `ra-demo-s3` (HOME=…/rademo/home), `ra-demo-s3v` (HOME=…/rademo/h2),
  `ra-demo-s3w` (HOME=…/rademo/h3). Each was started under `env -i HOME=<home>
  PATH=/usr/bin:/bin:<venv>/bin LANG=C.UTF-8 TERM=xterm-256color tmux -L <socket> -f /dev/null
  new-session …`. `show-environment -g HOME` printed the disposable path before launch. Each was
  ended with `tmux -L <socket> kill-session -t demo`, after which `tmux -L <socket> ls` printed
  `no server running`.
- Builds: worktree `.venv` (`uv sync --locked`, reports 0.85.1, not yet bumped). v0.85.1 from
  `git archive v0.85.1` into `rademo/v0851`, `uv sync --locked --no-dev`.
- No agent binary (`codex`, `claude`, `opencode`, `cursor-agent`, `grok`) was on the panes' PATH.
  No `serve`, no bot token, no Codex Remote Control change, no Codex daemon.
- Real files, sha256, before (07:43Z) and after (08:14:44Z), identical:
  `4be2de2dc1175c7641224313d63faecc3bfc2f1d95990b64cdd70716dbfcc4b2  ~/.local/share/opencode/auth.json`
  `55c8526198f9f25d70d3816bd0e5d76ab080ca0bf28976e3e7948e95f8cd6543  ~/.config/remote-agents/config.toml`
- Requests to ollama.com: **2** (08:13:17 and 08:14:17, strace-run4, fake key, both answered as a
  sign-in). The silent listener (18443) and the synthetic upstream (18445) forwarded nothing. The
  curl self-check of 18445 went only to that local proxy.
- Fake key `$H/.local/share/opencode/auth.json` (`{"ollama-cloud":{"type":"api","key":"ra-demo-not-a-key"}}`,
  mode 600): written 07:59, deleted 08:14.
- Synthetic readings: a Claude status-line JSON via `remote-agents statusline`, a Codex rollout under
  `<home>/.codex/sessions/2026/12/19/`, and Ollama balance bodies (legacy, monthly, 401, 503) from
  the local synthetic upstream with a throwaway CA (`rademo/pki`, 2-day validity).
- Background work: the silent listener and the synthetic upstream were stopped by their own PIDs
  (`kill -0` then failed and no port 18443/18445 listened). One timed watch ran with
  `run_in_background` and finished (exit 0). A scan of `/proc/*/environ` found no process with a
  disposable HOME left running.
