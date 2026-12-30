#!/bin/bash
# Move an installed planning plugin between its old and its new GitHub address.
#
# The plugin used to have a repo of its own, sureserverman/staged-planning. Since 7.0.0 it is
# the planning/ folder of sureserverman/remote-agents. A host keeps the address it installed
# from, so each one has to be told. This runs each host's own commands to do that; it edits
# no host's file.
#
#   switch-install-address.sh                    what each host has now, one line a host
#   switch-install-address.sh --to new           also the commands that would move it
#   switch-install-address.sh --to new --apply   run them
#   switch-install-address.sh --to old --apply   put it back
#
#   --host NAME   one host: claude, codex, grok, opencode, pi or antigravity (default: all
#                 six, with the one this script runs under last, since its own plugin folder
#                 may go away)
#   --home DIR    work on the hosts of another HOME
#   --ref TAG     the release Pi, OpenCode and Antigravity install, which name one: by default
#                 this tree's version for the new address and v6.2.0 for the old one
#
# With --apply, each config file is first copied beside itself as <name>.before-<to>-<time>.
# The target is asked for before anything is removed. Claude Code and Codex refuse a second
# source under the same marketplace name, so there the old one is removed first: if the next
# step then fails, the commands that are left are the ones printed. A host the plugin is not
# installed on is left alone. Codex may ask you to review the plugin's hooks again.
#
# Exit 0 when every host is where it should be, 1 when one is not, 2 on a usage error.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ALL="claude codex grok opencode pi antigravity"
ID="planning@staged-planning"
TO="" APPLY=0 ONLY="" HOME_DIR="" REF=""

usage() { echo "switch-install-address: $1" >&2; exit 2; }
while [ "$#" -gt 0 ]; do
    case "$1" in
        --to|--host|--home|--ref) [ "$#" -ge 2 ] || usage "$1 needs a value" ;;
    esac
    case "$1" in
        --to) TO="$2"; shift 2 ;;
        --host) ONLY="$2"; shift 2 ;;
        --home) HOME_DIR="$2"; shift 2 ;;
        --ref) REF="$2"; shift 2 ;;
        --apply) APPLY=1; shift ;;
        -h|--help) sed -n '2,29p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) usage "unknown argument: $1" ;;
    esac
done
case "$TO" in new|old|"") ;; *) usage "--to is new or old" ;; esac
[ "$APPLY" = 0 ] || [ -n "$TO" ] || usage "--apply needs --to new or --to old"
if [ -n "$ONLY" ]; then
    case " $ALL " in *" $ONLY "*) ;; *) usage "--host is one of: $ALL" ;; esac
fi
if [ -n "$HOME_DIR" ]; then
    HOME_DIR="$(cd "$HOME_DIR" 2>/dev/null && pwd)" || usage "--home is not a folder"
fi

if [ "$TO" = old ]; then
    SLUG="sureserverman/staged-planning"; SUB=""; REF="${REF:-v6.2.0}"; GROK_MARKET="staged-planning"
else
    SLUG="sureserverman/remote-agents"; SUB="planning/"; GROK_MARKET="remote-agents"
    REF="${REF:-v$(cat "$HERE/../VERSION")}"
fi

# Run a command on the hosts of --home, or of this environment when it was not given.
at_home() {
    if [ -n "$HOME_DIR" ]; then
        env -u CLAUDE_CONFIG_DIR -u CODEX_HOME -u GROK_HOME -u PI_CODING_AGENT_DIR \
            -u XDG_CONFIG_HOME -u XDG_CACHE_HOME -u XDG_DATA_HOME -u XDG_STATE_HOME \
            HOME="$HOME_DIR" "$@"
    else
        "$@"
    fi
}

binary() { if [ "$1" = antigravity ]; then echo agy; else echo "$1"; fi; }

# "<version>|<address> <address>..." for a host the plugin is on; nothing for one it is not on.
state() {
    at_home python3 - "$1" "$(binary "$1")" <<'PY'
import glob, json, os, re, subprocess, sys

host, binary = sys.argv[1:]
HOME = os.path.expanduser("~")
OURS = re.compile(r"sureserverman/(?:staged-planning|remote-agents)(?![\w-])")


def load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def plugins(*limit):
    try:
        r = subprocess.run([binary, "plugin", "list", *limit, "--json"], capture_output=True,
                           text=True, stdin=subprocess.DEVNULL, timeout=60)
    except subprocess.TimeoutExpired:
        sys.exit(f"`{binary} plugin list --json` did not answer in 60 s")
    try:
        return json.loads(r.stdout)
    except ValueError:
        sys.exit(f"`{binary} plugin list --json` exit {r.returncode}: {(r.stderr or r.stdout)[-300:]}")


def slug(address):
    return re.sub(r"^https://github\.com/|\.git$", "", address or "?")


found = []  # (version, address)
if host == "claude":
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(HOME, ".claude")
    src = (load(os.path.join(base, "plugins/known_marketplaces.json"))
           .get("staged-planning") or {}).get("source") or {}
    found = [(p.get("version"), slug(src.get("repo") or src.get("url") or src.get("path")))
             for p in plugins() if p.get("id") == "planning@staged-planning"]
elif host == "codex":
    # Without --marketplace a signed-in Codex also asks a remote catalogue, and can hang on it.
    found = [(p.get("version"), slug((p.get("marketplaceSource") or {}).get("source")))
             for p in plugins("--marketplace", "staged-planning").get("installed", []) if p.get("pluginId") == "planning@staged-planning"]
elif host == "grok":
    base = os.environ.get("GROK_HOME") or os.path.join(HOME, ".grok")
    repos = load(os.path.join(base, "installed-plugins/registry.json")).get("repos") or {}
    for p in plugins():
        if p.get("name") == "planning":
            market = (repos.get(p.get("repo_key")) or {}).get("marketplace") or {}
            found.append((p.get("version"), slug(market.get("source_url_or_path") or p.get("source"))))
elif host == "opencode":
    conf = os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config")
    cache = os.environ.get("XDG_CACHE_HOME") or os.path.join(HOME, ".cache")
    entries = [e if isinstance(e, str) else (e or [""])[0] if isinstance(e, list) else ""
               for e in load(os.path.join(conf, "opencode/opencode.json")).get("plugins") or []]
    for entry in entries:
        if OURS.search(entry) and "packages/opencode" in entry:
            copies = [os.path.dirname(p) for p in glob.glob(os.path.join(
                cache, "opencode/npm/*/*/package.json"))
                if entry in (load(p).get("dependencies") or {}).values()]
            newest = max(copies, key=os.path.getmtime, default="")
            pkg = load(os.path.join(newest, "node_modules/opencode-staged-planning/package.json"))
            found.append((pkg.get("version"), entry))
elif host == "pi":
    base = os.environ.get("PI_CODING_AGENT_DIR") or os.path.join(HOME, ".pi/agent")
    for entry in load(os.path.join(base, "settings.json")).get("packages") or []:
        entry = entry if isinstance(entry, str) else (entry or {}).get("source") or ""
        m = OURS.search(entry)
        if m:
            clone = os.path.join(base, "git/github.com", m.group(0))
            found.append((load(os.path.join(clone, "package.json")).get("version"), entry))
elif host == "antigravity":
    found = [(p.get("version"), "a-copy-with-no-address") for p in plugins()
             if p.get("name") == "planning"]
if found:
    print("+".join(sorted({str(v) for v, _ in found})) + "|" + " ".join(a for _, a in found))
PY
}

# Copy each config file of a host beside itself, as <name>.before-<to>-<time>.
backup() {
    at_home bash -s -- "$1" ".before-$TO-$(date +%Y%m%d%H%M%S)" <<'SH'
case "$1" in
    claude) base="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
            files="settings.json plugins/known_marketplaces.json plugins/installed_plugins.json" ;;
    codex) base="${CODEX_HOME:-$HOME/.codex}" files="config.toml" ;;
    grok) base="${GROK_HOME:-$HOME/.grok}" files="config.toml installed-plugins/registry.json" ;;
    opencode) base="${XDG_CONFIG_HOME:-$HOME/.config}/opencode" files="opencode.json" ;;
    pi) base="${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}" files="settings.json" ;;
    antigravity) base="$HOME/.gemini/config" files="import_manifest.json" ;;
esac
for f in $files; do
    [ ! -f "$base/$f" ] || cp -p "$base/$f" "$base/$f$2" || exit 1
done
SH
}

# Print a host command and, with --apply, run it. Its output is shown only when it fails.
step() {
    local out
    echo "  \$ $*"
    [ "$APPLY" = 1 ] || return 0
    out="$(at_home "$@" </dev/null 2>&1)" && return 0
    echo "  failed:"
    printf '%s\n' "$out" | tail -n 8 | sed 's/^/    /'
    return 1
}

# The address answers, and holds the release a host will ask it for.
reachable() {
    local ref=HEAD
    case "$1" in opencode|pi|antigravity) ref="$REF" ;; esac
    at_home env GIT_TERMINAL_PROMPT=0 git ls-remote --exit-code "https://github.com/$SLUG.git" "$ref" \
        >/dev/null 2>&1 && return 0
    echo "  https://github.com/$SLUG.git does not answer, or has no $ref: nothing was changed"
    return 1
}

grok_lists() {  # does `grok plugin list` still name the plugin?
    at_home grok plugin list --json </dev/null 2>/dev/null | grep -q '"name": *"planning"'
}

grok_markets() { at_home grok plugin marketplace list </dev/null 2>/dev/null | awk '{print $1}'; }

# The host's own commands. $2 is what `state` said it has stored.
move() {
    local want entry other clone n
    case "$1" in
        claude)
            step claude plugin marketplace remove staged-planning \
                && step claude plugin marketplace add "$SLUG" \
                && step claude plugin install "$ID" ;;
        codex)
            # The plugin itself is not removed: Codex keeps the owner's trust in its hooks.
            step codex plugin marketplace remove staged-planning \
                && step codex plugin marketplace add "$SLUG" \
                && step codex plugin add "$ID" ;;
        grok)
            # Grok names a marketplace after its repo, so both can be registered at once.
            other=staged-planning; [ "$TO" = old ] && other=remote-agents
            step grok plugin uninstall planning || return 1
            n=0
            while [ "$APPLY" = 1 ] && [ "$n" -lt 5 ] && grok_lists; do
                step grok plugin uninstall planning || return 1
                n=$((n+1))
            done
            if grok_markets | grep -qx "$other"; then
                step grok plugin marketplace remove "$other" || return 1
            fi
            if ! grok_markets | grep -qx "$GROK_MARKET"; then
                step grok plugin marketplace add "$SLUG" || return 1
            fi
            step grok plugin install "planning@$GROK_MARKET" --trust ;;
        opencode)
            want="github:$SLUG#$REF::path:${SUB}packages/opencode"
            case " $2 " in *" $want "*) ;; *) step opencode plugin add "$want" || return 1 ;; esac
            for entry in $2; do
                [ "$entry" = "$want" ] || step opencode plugin remove "$entry" || return 1
            done ;;
        pi)
            want="git:github.com/$SLUG"
            step pi install "$want@$REF" || return 1
            for entry in $2; do
                [ "${entry%@*}" = "$want" ] || step pi remove "${entry%@*}" || return 1
            done ;;
        antigravity)
            # Antigravity copies a folder and keeps no address: install over the copy it has.
            if [ "$APPLY" = 1 ]; then clone="$(mktemp -d)"; else clone="<clone>"; fi
            step git -c advice.detachedHead=false clone -q --depth 1 --branch "$REF" \
                "https://github.com/$SLUG.git" "$clone" \
                && step agy plugin install "$clone/${SUB}plugins/antigravity/planning"
            n=$?
            [ "$APPLY" = 0 ] || rm -rf "$clone"
            return "$n" ;;
    esac
}

# Is what `state` said the one address asked for?
settled() {
    case "$1" in
        antigravity) [ "v${2%%|*}" = "$REF" ] ;;
        opencode) [ "${2#*|}" = "github:$SLUG#$REF::path:${SUB}packages/opencode" ] ;;
        pi) [ "${2#*|}" = "git:github.com/$SLUG@$REF" ] ;;
        *) [ "${2#*|}" = "$SLUG" ] ;;
    esac
}

report() { printf '%-12s planning %-8s %s\n' "$1" "${2%%|*}" "${2#*|}"; }

one_host() {
    local host="$1" now
    if ! command -v "$(binary "$host")" >/dev/null 2>&1; then
        printf '%-12s not on this machine\n' "$host"; return 0
    fi
    now="$(state "$host")" || { printf '%-12s could not be read\n' "$host"; return 1; }
    if [ -z "$now" ]; then
        printf '%-12s does not have the plugin\n' "$host"; return 0
    fi
    report "$host" "$now"
    [ -n "$TO" ] || return 0
    # Antigravity stores no address, so its version cannot say which repo it came from.
    if [ "$host" != antigravity ] && settled "$host" "$now"; then echo "  already there"; return 0; fi
    if [ "$APPLY" = 1 ]; then
        reachable "$host" || return 1
        backup "$host" || { echo "  its config could not be copied: nothing was changed"; return 1; }
    fi
    move "$host" "${now#*|}" || return 1
    [ "$APPLY" = 1 ] || return 0
    now="$(state "$host")" || return 1
    [ -n "$now" ] || { echo "  the host no longer lists the plugin"; return 1; }
    printf '  now: '; report "$host" "$now"
    settled "$host" "$now" || { echo "  that is not the address asked for"; return 1; }
}

# The hosts this script runs under: any ancestor process with a host program's name.
running_under() {
    local pid=$$ name words
    while pid="$(ps -o ppid= -p "$pid" 2>/dev/null | tr -d ' ')" && [ -n "$pid" ] && [ "$pid" -gt 1 ]; do
        # The program, and for a script its interpreter's first argument.
        words="$(ps -o args= -p "$pid" 2>/dev/null | awk '{print $1; print $2}')"
        for name in $words; do
            case "$(basename -- "$name")" in
                claude|codex|grok|opencode|pi) basename -- "$name" ;;
                opencode.exe) echo opencode ;;
                agy) echo antigravity ;;
            esac
        done
    done
}

HOSTS="$ONLY"
if [ -z "$HOSTS" ]; then
    last="$(running_under | tr '\n' ' ')"
    for h in $ALL; do case " $last " in *" $h "*) ;; *) HOSTS="$HOSTS $h" ;; esac; done
    for h in $ALL; do case " $last " in *" $h "*) HOSTS="$HOSTS $h" ;; esac; done
fi
rc=0
for h in $HOSTS; do one_host "$h" || rc=1; done
exit "$rc"
