#!/bin/bash
# Run tests/live/test_grok_migration.py inside a disposable copy of the owner's Cursor install.
#
# Usage: tests/live/grok_migration_sandbox.sh <empty scratch dir> [pytest args...]
#
# The sandbox (bwrap) sees the filesystem read-only, a private /tmp, and the scratch home
# mounted OVER the owner's home, so the real channel updater the test runs switches only the
# copy: the owner's install, aliases, ~/.cursor, ~/.grok and service are invisible to it. The
# owner's Cursor and Grok logins are bound read-only (DEC-145) and their stat is compared after.
# This repo, its interpreter and ~/.cursor/plugins/local (where cli-config's custom status line
# command lives: without it the legacy footer is blank and no composer state is recognised) are
# bound read-only at their own paths. Network is shared (the
# updater downloads the Grok build). Results: <scratch>/out/results.json.
set -euo pipefail
D=$(realpath "${1:?empty scratch dir}")
shift
REAL=$HOME
REPO=$(cd "$(dirname "$0")/../.." && pwd)
# The whole interpreter store: the venv's link goes through a version alias inside it.
PYROOT=$(dirname "$(dirname "$(dirname "$(readlink -f "$REPO/.venv/bin/python")")")")
H="$D/home"
OUT="$D/out"
[ -e "$H" ] && { echo "refusing: $H exists; give an empty scratch dir" >&2; exit 2; }
VER=$(basename "$(dirname "$(readlink -f "$REAL/.local/bin/cursor-agent")")")
case "$VER" in
  20[0-9][0-9].[0-9][0-9].[0-9][0-9]-*) ;;
  *)
    # After the cutover the alias runs Grok: the fixture starts from the newest legacy build
    # Cursor kept on disk, the one `update --channel cursor` goes back to.
    VER=$(ls "$REAL/.local/share/cursor-agent/versions" 2>/dev/null \
      | grep -E '^20[0-9]{2}\.[0-9]{2}\.[0-9]{2}-' | sort | tail -1 || true)
    [ -n "$VER" ] && [ -x "$REAL/.local/share/cursor-agent/versions/$VER/cursor-agent" ] || {
      echo "refusing: no legacy Cursor build on this host" >&2; exit 2; }
    ;;
esac

mkdir -p "$OUT" "$H/.local/share/cursor-agent/versions" "$H/.local/bin" "$H/.cursor" \
  "$H/.config/cursor" "$H/.grok" "$H${REPO#"$REAL"}" "$H${PYROOT#"$REAL"}" \
  "$H/.cursor/plugins/local"
cp -a --reflink=auto "$REAL/.local/share/cursor-agent/versions/$VER" "$H/.local/share/cursor-agent/versions/"
ln -sfn "$REAL/.local/share/cursor-agent/versions/$VER/cursor-agent" "$H/.local/bin/agent"
ln -sfn "$REAL/.local/share/cursor-agent/versions/$VER/cursor-agent" "$H/.local/bin/cursor-agent"
cp -a "$REAL/.local/bin/cursor" "$H/.local/bin/cursor"
# statusline.sh is the base of cli-config's custom status line (the chain under plugins/local).
for f in cli-config.json agent-cli-state.json grok-switch-background.json statusline.sh; do
  if [ -e "$REAL/.cursor/$f" ]; then cp -a "$REAL/.cursor/$f" "$H/.cursor/$f"; fi
done
: > "$H/.config/cursor/auth.json"
: > "$H/.grok/auth.json"
chmod 600 "$H/.config/cursor/auth.json" "$H/.grok/auth.json"
: > "$H/.ra-grok-migration-fixture"
# The CLI's own opt-out (the file `--channel cursor` writes): with Cursor's gate open, a legacy
# pane otherwise switches the copy by itself seconds after launch (measured 2026-12-08), and
# the test, not the CLI, must choose the moment. `--channel grok` ignores it and removes it.
printf '{"schema":1,"optedOutAt":"%s"}\n' "$(date -u +%Y-%m-%dT%H:%M:%S.000Z)" \
  > "$H/.cursor/grok-switch-opt-out.json"

logins() { stat -c '%i %s %Y' "$REAL/.config/cursor/auth.json" "$REAL/.grok/auth.json" | tr '\n' ' '; }
BEFORE=$(logins)
set +e
# --unshare-pid: the private tmux server daemonizes, so without its own PID namespace it outlives
# a stopped run (seen 2026-12-08); with it, everything here dies with the sandbox.
/usr/bin/bwrap --die-with-parent --unshare-pid --ro-bind / / --dev /dev --proc /proc --tmpfs /tmp \
  --bind "$H" "$REAL" --bind "$OUT" "$OUT" \
  --ro-bind "$REPO" "$REPO" --ro-bind "$PYROOT" "$PYROOT" \
  --ro-bind "$REAL/.cursor/plugins/local" "$REAL/.cursor/plugins/local" \
  --ro-bind "$REAL/.config/cursor/auth.json" "$REAL/.config/cursor/auth.json" \
  --ro-bind "$REAL/.grok/auth.json" "$REAL/.grok/auth.json" \
  --setenv HOME "$REAL" --setenv PATH "$REAL/.local/bin:/usr/bin:/bin" \
  --setenv TERM xterm-256color --setenv LANG C.UTF-8 --setenv PYTHONDONTWRITEBYTECODE 1 \
  --setenv REMOTE_AGENTS_LIVE_ACCEPTANCE 1 \
  --setenv REMOTE_AGENTS_GROK_MIGRATION_DESTINATION fixture \
  --setenv REMOTE_AGENTS_GROK_MIGRATION_RESULTS "$OUT/results.json" \
  --unsetenv XDG_RUNTIME_DIR --unsetenv DBUS_SESSION_BUS_ADDRESS --unsetenv TMUX \
  --unsetenv TMUX_PANE --unsetenv REMOTE_AGENTS_SESSION_ID \
  --chdir "$REPO" -- "$REPO/.venv/bin/python" -m pytest -q -p no:cacheprovider -s \
  tests/live/test_grok_migration.py "$@"
STATUS=$?
set -e
[ -f "$OUT/results.json" ] && cat "$OUT/results.json"
if [ "$BEFORE" = "$(logins)" ]; then
  echo "owner logins unchanged: yes"
else
  # A green matrix that touched the owner's logins is not a pass.
  echo "owner logins unchanged: NO" >&2
  exit 3
fi
exit $STATUS
