#!/bin/bash
# Task 5.1 rehearsal: the real channel updater, both directions, on a disposable copy.
#
# Usage: rehearse_switch.sh <scratch dir>   (outside the sandbox; drives everything)
#
# The sandbox (bwrap) sees the whole filesystem read-only, a private /tmp, and the scratch
# home mounted OVER /home/user, so every absolute path the CLI uses lands in the copy and the
# owner's install, aliases, ~/.cursor and ~/.grok are invisible. The owner's two logins are
# bound read-only (DEC-145); their stat is compared before and after. Network is shared: the
# updater fetches the Grok build. No prompt is sent. Prints names, versions, hashes, counts.
set -euo pipefail
D=$(realpath "${1:?scratch dir}")
H="$D/home"
OUT="$D/out"
REAL=/home/user
SOCK="remote-agents-test-drill-$(head -c4 /dev/urandom | od -An -tx1 | tr -d ' \n')"
VER=2026.12.04-3564be9
mkdir -p "$OUT" "$H/.local/share/cursor-agent/versions" "$H/.local/bin" "$H/.cursor/chats" \
  "$H/.config/cursor" "$H/.grok" "$H/ws-legacy" "$H/ws-grok"
cp -a --reflink=auto "$REAL/.local/share/cursor-agent/versions/$VER" "$H/.local/share/cursor-agent/versions/"
ln -sfn "$REAL/.local/share/cursor-agent/versions/$VER/cursor-agent" "$H/.local/bin/agent"
ln -sfn "$REAL/.local/share/cursor-agent/versions/$VER/cursor-agent" "$H/.local/bin/cursor-agent"
cp -a "$REAL/.local/bin/cursor" "$H/.local/bin/cursor"
for f in cli-config.json hooks.json agent-cli-state.json grok-switch-background.json argv.json; do
  [ -e "$REAL/.cursor/$f" ] && cp -a "$REAL/.cursor/$f" "$H/.cursor/$f"
done
# Three chat folders stand for the history; only their names, sizes and hashes are printed.
chats=("$REAL"/.cursor/chats/*)
for c in "${chats[@]:0:3}"; do cp -a "$c" "$H/.cursor/chats/"; done
: > "$H/.config/cursor/auth.json"
: > "$H/.grok/auth.json"
chmod 600 "$H/.config/cursor/auth.json" "$H/.grok/auth.json"
# Cursor's switch gate is open (2026-12-08): without the CLI's own opt-out the legacy pane
# switches the copy by itself before the first snapshot. `--channel grok` removes it.
printf '{"schema":1,"optedOutAt":"%s"}\n' "$(date -u +%Y-%m-%dT%H:%M:%S.000Z)" \
  > "$H/.cursor/grok-switch-opt-out.json"

owner_logins() { stat -c '%i %s %Y' "$REAL/.config/cursor/auth.json" "$REAL/.grok/auth.json" | tr '\n' ' '; }
BEFORE=$(owner_logins)

cat > "$OUT/inside.sh" <<'INSIDE'
#!/bin/bash
# Runs inside the sandbox: one snapshot of the four commands and the user state.
set -u
label=$1
log=$2
{
  echo "== $label"
  for a in agent grok cursor-agent; do
    p=$(command -v "$a" || true)
    if [ -n "$p" ]; then
      v=$(timeout 20 "$p" --version 2>/dev/null | head -1)
      echo "$a -> $(readlink -f "$p" | sed "s#^$HOME#~#") | $v"
    else
      echo "$a -> none"
    fi
  done
  echo "cursor agent -> $(timeout 20 cursor agent --version 2>/dev/null | head -1)"
  echo "hooks.json sha256: $(sha256sum ~/.cursor/hooks.json 2>/dev/null | cut -c1-16)"
  echo "cli-config.json keys: $(python3 -c 'import json,sys;print(sorted(json.load(open(sys.argv[1]))))' ~/.cursor/cli-config.json 2>/dev/null | cut -c1-200)"
  echo "chats manifest: $(cd ~/.cursor/chats && find . -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | cut -c1-16) ($(find ~/.cursor/chats -type f | wc -l) files)"
  echo "opt-out file: $([ -e ~/.cursor/grok-switch-opt-out.json ] && echo present || echo absent)"
  echo "switch record files: $(ls ~/.cursor | grep -i 'grok\|switch' | tr '\n' ' ')"
  echo "~/.grok entries: $(ls -A ~/.grok | tr '\n' ' ')"
  echo "~/.grok/hooks: $(ls -A ~/.grok/hooks 2>/dev/null | tr '\n' ' ')"
  echo "versions: $(ls ~/.local/share/cursor-agent/versions | tr '\n' ' ')"
} >> "$log" 2>&1
INSIDE
chmod +x "$OUT/inside.sh"

jail() {
  /usr/bin/bwrap --die-with-parent --ro-bind / / --dev /dev --proc /proc --tmpfs /tmp \
    --bind "$H" /home/user --bind "$OUT" "$OUT" \
    --ro-bind "$REAL/.config/cursor/auth.json" /home/user/.config/cursor/auth.json \
    --ro-bind "$REAL/.grok/auth.json" /home/user/.grok/auth.json \
    --setenv HOME /home/user --setenv PATH /home/user/.local/bin:/usr/bin:/bin \
    --setenv TERM xterm-256color --setenv LANG C.UTF-8 --unsetenv XDG_RUNTIME_DIR \
    --unsetenv DBUS_SESSION_BUS_ADDRESS --chdir "$1" -- "${@:2}"
}
tm() { tmux -L "$SOCK" "$@"; }
pane_run() {  # pane, folder, command...
  local name=$1 dir=$2; shift 2
  tm new-session -d -s "$name" -x 120 -y 35 \
    "$(printf '%q ' /usr/bin/bwrap --die-with-parent --ro-bind / / --dev /dev --proc /proc --tmpfs /tmp \
      --bind "$H" /home/user --bind "$OUT" "$OUT" \
      --ro-bind "$REAL/.config/cursor/auth.json" /home/user/.config/cursor/auth.json \
      --ro-bind "$REAL/.grok/auth.json" /home/user/.grok/auth.json \
      --setenv HOME /home/user --setenv PATH /home/user/.local/bin:/usr/bin:/bin \
      --setenv TERM xterm-256color --setenv LANG C.UTF-8 --unsetenv XDG_RUNTIME_DIR \
      --unsetenv DBUS_SESSION_BUS_ADDRESS --chdir "$dir" -- "$@")"
}
wait_exit() {  # session, seconds
  local s=$1 n=$2
  for _ in $(seq "$n"); do tm has-session -t "=$s" 2>/dev/null || return 0; sleep 1; done
  return 1
}
cleanup() { tm kill-server 2>/dev/null || true; }
trap cleanup EXIT

jail /home/user /bin/bash "$OUT/inside.sh" "before switch" "$OUT/rehearsal.log"

# A legacy session started before the switch must survive it.
pane_run legacy /home/user/ws-legacy /home/user/.local/bin/cursor-agent
sleep 8
LEGACY_PID=$(tm list-panes -t =legacy -F '#{pane_pid}')
echo "legacy pane started: pid $LEGACY_PID" >> "$OUT/rehearsal.log"

# Forward: on a TTY, as an operator would type it, kept open on exit for the transcript words.
pane_run fwd /home/user /bin/bash -c 'cursor-agent update --channel grok; echo "EXIT=$?"; sleep 600'
for _ in $(seq 300); do tm capture-pane -p -t =fwd: | grep -q 'EXIT=' && break; sleep 1; done
tm capture-pane -p -t =fwd: -S -60 | grep -v '^\s*$' | sed -E 's/[[:alnum:]._%+-]+@[[:alnum:].-]+/<email>/g; s/^/  fwd| /' >> "$OUT/rehearsal.log" || true
tm kill-session -t =fwd
jail /home/user /bin/bash "$OUT/inside.sh" "after --channel grok" "$OUT/rehearsal.log"
{
  echo "legacy pane alive after switch: $(tm has-session -t =legacy 2>/dev/null && echo yes || echo no)"
  echo "programs running from the copy: $(for e in /proc/[0-9]*/exe; do readlink -f "$e" 2>/dev/null; done | grep -F "$H/" | sed "s#^$H#~#" | sort | uniq -c | tr '\n' ';')"
} >> "$OUT/rehearsal.log"

# A new session after the switch: which program does `cursor-agent` start now?
pane_run newer /home/user/ws-grok /home/user/.local/bin/cursor-agent
sleep 10
tm capture-pane -p -t =newer: | grep -o -m3 'Grok\|grok [0-9.]*\|Do you trust[^?]*\|Sign in\|❯' | sed 's/^/  new pane screen word: /' >> "$OUT/rehearsal.log" || true
tm kill-session -t =newer

# Back: the documented inverse.
pane_run back /home/user /bin/bash -c 'cursor-agent update --channel cursor; echo "EXIT=$?"; sleep 600'
for _ in $(seq 300); do tm capture-pane -p -t =back: | grep -q 'EXIT=' && break; sleep 1; done
tm capture-pane -p -t =back: -S -60 | grep -v '^\s*$' | sed -E 's/[[:alnum:]._%+-]+@[[:alnum:].-]+/<email>/g; s/^/  back| /' >> "$OUT/rehearsal.log" || true
tm kill-session -t =back
jail /home/user /bin/bash "$OUT/inside.sh" "after --channel cursor" "$OUT/rehearsal.log"
echo "legacy pane alive after switch back: $(tm has-session -t =legacy 2>/dev/null && echo yes || echo no)" >> "$OUT/rehearsal.log"
tm kill-session -t =legacy 2>/dev/null || true

AFTER=$(owner_logins)
echo "owner logins unchanged: $([ "$BEFORE" = "$AFTER" ] && echo yes || echo NO)" >> "$OUT/rehearsal.log"
cat "$OUT/rehearsal.log"
