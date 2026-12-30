#!/bin/bash
# statusline-chain — wraps a base statusline with the executing-plans plan
# progress bar. The Grok fork: it also keeps the session's context reading.
#
# Why the fork: on Grok the context a session occupies reaches only a status-line
# command row (`context_window.context_tokens` of `.context_window_size`, with the
# `session_id`, on stdin; measured by scripts/probes/grok-probe.sh, grok 2.0.15). So the
# row hands the same stdin to `context-usage.py --write-statusline`, which records it
# beside the run state for the gate's context check. It runs first, so a slow base row
# cannot cost the reading; it writes nothing without a plan in flight and prints nothing.
#
# Grok kills a row's run after 10 seconds and shows `[status line: timed out]`
# (user-guide 25-status-line.md), so the Grok bounds sum under it: the write 2 s, the
# base 4 s, the bar 3 s. There is no default base: the installer names one with
# PLAN_STATUSLINE_BASE when it kept the row that was there before.
#
# Why: users already have a statusline command configured; this shim leaves
# it untouched and appends the plan-progress bar (present only while a plan is
# executing) on the NEXT line — not "line 2", since a base statusline may
# itself emit several lines (Claude Code's own bundled one embeds a newline in
# its "Update available" notice). Both consumers read the SAME stdin bytes
# (Claude Code's statusline JSON), captured once here so neither one starves
# the other.
#
# Accepted limitation: command substitution strips trailing newlines, so a base
# that deliberately ends in a blank line for spacing loses it. Preserving it
# would need a sentinel-and-strip dance; the spacing is not worth that.
HERE=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
STDIN_JSON="$(cat)"

# A statusline is redrawn constantly, so a subprocess that blocks (a dead
# network mount, a stuck filesystem call, an infinite loop) would freeze the
# redraw indefinitely — worse than a missing line, and with nothing to explain
# it. Bound every subprocess.
#
# On Grok the bounds are tight, not generous: Grok itself kills the whole run at
# 10 seconds, so a base allowed longer would take the bar and the reading with it.
# A base that needs more time sets PLAN_STATUSLINE_BASE_TIMEOUT and gives up the bar.
#
# `timeout` is GNU coreutils and absent from a stock macOS, a platform this repo
# supports; fall back to gtimeout, then to running unbounded rather than losing
# the statusline entirely. Unquoted on purpose: empty must expand to no words.
WRITE_TIMEOUT="${PLAN_STATUSLINE_WRITE_TIMEOUT:-2}"
BASE_TIMEOUT="${PLAN_STATUSLINE_BASE_TIMEOUT:-4}"
BAR_TIMEOUT="${PLAN_STATUSLINE_BAR_TIMEOUT:-3}"
if command -v timeout >/dev/null 2>&1; then
  TO_CMD=timeout
elif command -v gtimeout >/dev/null 2>&1; then
  TO_CMD=gtimeout
else
  TO_CMD=""
fi
if [ -n "$TO_CMD" ]; then
  TO_WRITE="$TO_CMD $WRITE_TIMEOUT"
  TO_BASE="$TO_CMD $BASE_TIMEOUT"
  TO_BAR="$TO_CMD $BAR_TIMEOUT"
else
  TO_WRITE=""
  TO_BASE=""
  TO_BAR=""
fi

printf '%s' "$STDIN_JSON" | $TO_WRITE python3 "$HERE/context-usage.py" --write-statusline >/dev/null 2>&1

BASE="${PLAN_STATUSLINE_BASE:-}"
BASE_OUT=""
if [ -n "$BASE" ] && [ -f "$BASE" ] && [ -r "$BASE" ]; then
  BASE_OUT="$(printf '%s' "$STDIN_JSON" | $TO_BASE bash "$BASE" 2>/dev/null)"
fi
printf '%s' "$BASE_OUT"

PLAN_OUT="$(printf '%s' "$STDIN_JSON" | $TO_BAR python3 "$HERE/plan-progress.py" 2>/dev/null)"
if [ -n "$PLAN_OUT" ]; then
  [ -n "$BASE_OUT" ] && printf '\n'
  printf '%s' "$PLAN_OUT"
fi

exit 0
