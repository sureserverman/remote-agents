#!/usr/bin/env bash
# Shows, on the real Codex binary and without a model call, that the built Codex plugin does
# what it says on this machine. It prints one verdict line per fact:
#
#   roles: 5 on <model>          install-agents.py puts all five roles on the newest terra this
#                                account's model list shows and does not ask to upgrade
#   outdated: replaced           a role an earlier release shipped (tag planning--v1.4.3) reads
#                                `outdated`, and is this build's after the install
#   sandbox: git folder read-only, records home read-only, repo writable
#                                host-check.py under `codex sandbox` with workspace-write says
#                                so, and a plain attempt to make a file there agrees. With the
#                                folders its lines name in writable_roots, a linked worktree of
#                                the repo takes a commit and both lines read writable
#   hooks: seen marker written, card printed
#                                the two SessionStart commands of hooks.json, fed Codex's
#                                payload: host-check.py then says that hooks ran, and the card
#                                names the fixture's plan
#
# A fact that does not hold prints `<fact>: NOT SHOWN — <why>`.
#
# What it does not show: a hook that Codex itself runs (their matchers are read here, not by
# Codex), a spawned agent, or a compaction. Each needs a session with a model.
#
# Isolation. One mktemp folder holds a HOME, a CODEX_HOME with a copy of the real
# models_cache.json, a scratch repo and a records home. No login is read or copied, and nothing
# under the real home is written. Every command runs under `env -i`. /tmp is writable in
# Codex's sandbox, so its config here leaves /tmp and TMPDIR out: the records home then stands
# for any folder outside the project. The folder is removed on exit.
#
# Usage: codex-host-probe.sh --evidence <dir> [--plugin <build dir>]
#   --evidence where verdicts.txt and what each verdict was read from go: a new or empty folder
#   --plugin   the build to show (default: plugins/codex/planning)
#
# Exit: 0 every fact holds; 1 a fact does not; 2 usage or harness error.
set -u
unset GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE    # a git hook exports its own repo's
usage() { sed -n '2,/^set -u$/{/^set -u$/d;s/^# \{0,1\}//;p}' "$0"; }
die() { echo "codex-host-probe: $*" >&2; exit 2; }
EVIDENCE="" PLUGIN=""
while [ $# -gt 0 ]; do
  case "$1" in
    --evidence|--plugin) [ -n "${2:-}" ] || die "$1 needs a value" ;;
  esac
  case "$1" in
    --evidence) EVIDENCE="$2"; shift 2 ;;
    --plugin) PLUGIN="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
  esac
done
[ -n "$EVIDENCE" ] || die "--evidence <dir> is required"
for c in codex git python3 timeout; do command -v "$c" >/dev/null 2>&1 || die "$c is required"; done
[ -d "$EVIDENCE" ] && [ -n "$(ls -A "$EVIDENCE")" ] && die "$EVIDENCE is not empty: give a new or empty folder"
REPO=$(cd "$(dirname "$0")/../.." && pwd)
[ -n "$PLUGIN" ] || PLUGIN="$REPO/plugins/codex/planning"
[ -f "$PLUGIN/.codex-plugin/plugin.json" ] || die "no Codex build at $PLUGIN"
LIST="${CODEX_HOME:-$HOME/.codex}/models_cache.json"
[ -r "$LIST" ] || die "no readable $LIST: start Codex once"
OLD=planning-code-reviewer.toml
git -C "$REPO" cat-file -e "planning--v1.4.3:plugins/codex/planning/agents/$OLD" 2>/dev/null \
  || die "tag planning--v1.4.3 is not in this clone"
mkdir -p "$EVIDENCE" || die "cannot create $EVIDENCE"
EVIDENCE=$(cd "$EVIDENCE" && pwd)

SCR=$(mktemp -d "${TMPDIR:-/tmp}/codex-host.XXXXXX") || die "mktemp failed"
trap 'rm -rf "$SCR"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
SCR=$(cd "$SCR" && pwd -P)
SID=0199aaaa-0000-7000-8000-000000000001
H="$SCR/home" CH="$SCR/codex-home" WS="$SCR/ws" REC="$SCR/records" P="$SCR/plugin"
mkdir -p "$H" "$CH/agents" "$REC" || die "could not make the scratch folders"
cp -R "$PLUGIN" "$P" && cp "$LIST" "$CH/models_cache.json" || die "could not copy the build and the model list"
clean() { env -i PATH="$PATH" HOME="$H" CODEX_HOME="$CH" STAGED_PLANNING_CONFIG="$SCR/config.yaml" \
            PLUGIN_ROOT="$P" CODEX_THREAD_ID="$SID" PYTHONDONTWRITEBYTECODE=1 "$@"; }

OK=0
say() {  # <fact> <what holds> <why not, or empty>
  if [ -z "$3" ]; then echo "$1: $2"; else echo "$1: NOT SHOWN — $3"; fi | tee -a "$EVIDENCE/verdicts.txt"
  [ -z "$3" ] || OK=1
}
{ echo "codex-host-probe $(date -u +%Y-%m-%dT%H:%M:%SZ)"
  echo "codex: $(clean codex --version 2>/dev/null | head -1)"; } | tee "$EVIDENCE/verdicts.txt"

# The roles.
git -C "$REPO" show "planning--v1.4.3:plugins/codex/planning/agents/$OLD" > "$CH/agents/$OLD" || die "could not read the old role"
INSTALL="$P/scripts/install-agents.py"
roles() {  # <evidence file> <arguments>: exit 3 is a role it left alone, which the verdicts judge
  local to="$EVIDENCE/$1" rc; shift
  clean python3 "$INSTALL" "$@" --json > "$to" 2> "$SCR/err"; rc=$?
  [ "$rc" = 0 ] || [ "$rc" = 3 ] || die "install-agents.py $* failed: $(tail -c 300 "$SCR/err")"
}
roles roles-before.json
roles roles-installed.json --install
clean python3 - "$CH" "$EVIDENCE" "$P/agents" "$OLD" > "$SCR/roles" <<'PY' || die "could not read the roles"
import json, re, sys, tomllib
from pathlib import Path
home, evidence, templates, old = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]
# The newest terra, worked out here and not asked of the installer.
terra = []
for m in json.loads((home / "models_cache.json").read_text())["models"]:
    v = re.fullmatch(r"gpt-(\d+(?:\.\d+)*)-terra", m.get("slug") or "")
    if v and m.get("visibility") == "list" and not m.get("upgrade"):
        terra.append((tuple(map(int, v[1].split("."))), m["slug"]))
want = max(terra)[1] if terra else None
(evidence / "listed-terra.txt").write_text("".join(f"{slug}\n" for _, slug in sorted(terra)))
roles = {p.name: tomllib.loads(p.read_text()) for p in sorted((home / "agents").glob("planning-*.toml"))}
on = {n: d.get("model") for n, d in roles.items()}
print(f"5 on {want}")
print("" if want and len(on) == 5 and set(on.values()) == {want} else
      "the model list shows no terra" if not want else f"wanted 5 on {want}, got {on}")
said = json.loads((evidence / "roles-before.json").read_text())
rows = said if isinstance(said, list) else next(v for v in said.values() if isinstance(v, list))
before = next((r["status"] for r in rows if r["file"] == old), None)
text = lambda d: {k: v for k, v in d.items() if k != "model"}
same = old in roles and text(roles[old]) == text(tomllib.loads((templates / old).read_text()))
print("" if before == "outdated" and same else f"it read {before!r} before the install, and {'is' if same else 'is not'} this build's after it")
PY
{ read -r HAVE; read -r WHY; read -r WHY2; } < "$SCR/roles"
say roles "$HAVE" "$WHY"
say outdated replaced "$WHY2"

# The sandbox.
COMMIT=(git -c user.name=probe -c user.email=probe@example.invalid commit -q --allow-empty -m)
WT="$SCR/worktree"
clean git init -q --template= "$WS" && ( cd "$WS" && clean "${COMMIT[@]}" base ) \
  && clean git -C "$WS" worktree add -q -b probe "$WT" || die "could not make the scratch repo"
printf 'import sys\nprint(%s)\n' "'$REC'" > "$SCR/resolver.py"
printf '{"records_resolver": ["python3", "%s"]}\n' "$SCR/resolver.py" > "$SCR/config.yaml"
sandboxed() {  # <folder> <writable_roots, a TOML list> <command…>
  local at="$1" roots="$2"; shift 2
  printf 'sandbox_mode = "workspace-write"\n[sandbox_workspace_write]\nexclude_slash_tmp = true\nexclude_tmpdir_env_var = true\nwritable_roots = %s\n' "$roots" > "$CH/config.toml"
  ( cd "$at" && clean timeout 60 codex sandbox -c sandbox_mode=workspace-write -- "$@" ) 2>> "$SCR/sandbox.err"
}
TRY='for d in "$@"; do if ( : > "$d/.probe" ) 2>/dev/null; then rm -f "$d/.probe"; echo writable; else echo read-only; fi; done'
CHECK=(python3 "$P/scripts/host-check.py" --project)
sandboxed "$WS" '[]' sh -c "$TRY" sh "$WS/.git" "$REC" "$WS" > "$EVIDENCE/sandbox-attempts.txt"
sandboxed "$WS" '[]' "${CHECK[@]}" "$WS" > "$EVIDENCE/host-check-sandboxed.txt"
sandboxed "$WT" '[]' "${CHECK[@]}" "$WT" > "$EVIDENCE/host-check-worktree.txt"
# The advice is followed as printed, not as this script would write it.
ADVICE="[$(sed -n 's/.*read-only — .*add \(".*"\) to \[sandbox_workspace_write\].*/\1/p' "$EVIDENCE/host-check-worktree.txt" | paste -sd, -)]"
sandboxed "$WT" "$ADVICE" "${CHECK[@]}" "$WT" > "$EVIDENCE/host-check-opened.txt"
sandboxed "$WT" "$ADVICE" "${COMMIT[@]}" advised; COMMITTED=$?
cp "$SCR/sandbox.err" "$EVIDENCE/sandbox-stderr.txt"
[ -s "$EVIDENCE/sandbox-attempts.txt" ] || die "codex sandbox ran nothing: $(tail -c 400 "$SCR/sandbox.err")"
WHY=""
[ "$(tr '\n' ' ' < "$EVIDENCE/sandbox-attempts.txt")" = "read-only read-only writable " ] \
  || WHY="a plain attempt at the git folder, the records home and the repo found: $(tr '\n' ' ' < "$EVIDENCE/sandbox-attempts.txt")"
said() { grep -qF -- "$2" "$EVIDENCE/$1" || WHY="${WHY:+$WHY; }$1 does not say '$2': $(tr '\n' '|' < "$EVIDENCE/$1")"; }
said host-check-sandboxed.txt "git folder: read-only — commits, run state and proofs"
said host-check-sandboxed.txt "add \"$WS/.git\" to"
said host-check-sandboxed.txt "records home: read-only — add \"$REC\" to"
said host-check-opened.txt "git folder: writable"
said host-check-opened.txt "records home: writable"
[ "$COMMITTED" = 0 ] || WHY="${WHY:+$WHY; }with the advised roots $ADVICE a commit in a linked worktree failed"
say sandbox "git folder read-only, records home read-only, repo writable" "$WHY"

# The hooks: the commands hooks.json gives Codex, not the scripts by name.
echo "# Plan" > "$WS/probe-plan.md"
echo '{"plan": "probe-plan.md", "scope": "plan", "source": "codex host probe"}' | clean python3 \
  "$P/skills/executing-plans/scripts/plan-state.py" init --repo "$WS" --expected-revision 0 --operation-id probe-1 \
  > "$SCR/state" 2>&1 || die "the build's plan-state.py could not start the fixture run: $(tail -c 300 "$SCR/state")"
hook() {  # <script name>: the output of its command among those a compaction starts
  local cmd
  cmd=$(clean python3 -c 'import json, re, sys
print(next((h["command"] for g in json.load(open(sys.argv[1]))["hooks"].get("SessionStart", [])
            if g.get("matcher") in (None, "", "*") or re.fullmatch(g["matcher"], "compact")
            for h in g["hooks"] if sys.argv[2] in h["command"]), "false"))' "$P/hooks/hooks.json" "$1") || return 1
  printf '{"hook_event_name": "SessionStart", "source": "compact", "session_id": "%s", "cwd": "%s", "transcript_path": null}' "$SID" "$WS" \
    | ( cd "$WS" && clean bash -c "$cmd" )
}
WHY=""
clean "${CHECK[@]}" "$WS" > "$EVIDENCE/host-check-no-mark.txt"
hook seen.sh > "$EVIDENCE/hook-seen.txt" || WHY="the command for seen.sh failed"
hook run-card.sh > "$EVIDENCE/hook-run-card.txt" || WHY="${WHY:+$WHY; }the command for run-card.sh failed"
clean "${CHECK[@]}" "$WS" > "$EVIDENCE/host-check-after-hook.txt"
said host-check-no-mark.txt "hooks: no plugin hook has run"
said host-check-after-hook.txt "hooks: ran for "
said hook-run-card.txt "probe-plan.md"
[ ! -s "$EVIDENCE/hook-seen.txt" ] || WHY="${WHY:+$WHY; }seen.sh printed into the session"
say hooks "seen marker written, card printed" "$WHY"
exit "$OK"
