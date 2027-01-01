#!/bin/bash
# Move an installed planning plugin between its old and its new GitHub address.
#
# The plugin used to have a repo of its own, staged-planning. Since 7.0.0 it is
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
# The target is fetched, and must hold the plugin, before anything is removed. Claude Code and
# Codex refuse a second source under the same marketplace name, so there the old one goes
# first; if the host then fails to install, the old address is put back. Grok also reads Claude
# Code's marketplaces, so only a source in Grok's own config is removed there. A host at the
# address asked for with another version than that address holds is updated there. A host the plugin is
# not installed on is left alone, unless --host names it: then it is installed. Moved by hand
# only: a plugin that is disabled or not installed for the user, and another plugin of the
# same name. Codex may ask you to review the plugin's hooks again.
#
# Stopped half way, a host can be left with no plugin. Run the same command again: a file named
# moving-<host> in ~/.config/staged-planning says which hosts to finish.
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
        -h|--help) awk 'NR > 1 { if (!/^#/) exit; sub(/^# ?/, ""); print }' "$0"; exit 0 ;;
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

WORK="$(mktemp -d)" || exit 1
trap 'rm -rf "$WORK"' EXIT

# Where a host is to be sent: the repo, the plugin's folder in it, and the repo it is to leave.
# WANT is the version Claude Code, Codex and Grok must end on; `fetched` reads it from the source.
WANT=""
aim() {
    if [ "$1" = old ]; then
        SLUG="sureserverman/staged-planning" SUB="" OTHER="sureserverman/remote-agents"
    else
        SLUG="sureserverman/remote-agents" SUB="planning/" OTHER="sureserverman/staged-planning"
    fi
}
aim "${TO:-new}"
REF_GIVEN="$REF"
if [ -z "$REF" ]; then
    if [ "$TO" = old ]; then REF=v6.2.0; else REF="v$(cat "$HERE/../VERSION")"; fi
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

# Line 1: "<version>|<address> <address>..." for a host the plugin is on, else empty.
# Line 2: why this script must not move it, else empty.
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
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        sys.exit(f"{path}: {exc}")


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
hold = ""
if host == "claude":
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(HOME, ".claude")
    src = (load(os.path.join(base, "plugins/known_marketplaces.json"))
           .get("staged-planning") or {}).get("source") or {}
    rows = [p for p in plugins() if p.get("id") == "planning@staged-planning"]
    found = [(p.get("version"), slug(src.get("repo") or src.get("url") or src.get("path")))
             for p in rows]
    if any(p.get("scope") != "user" for p in rows) or len(rows) > 1:
        hold = "it is installed for a project, not only for the user"
    elif any(p.get("enabled") is False for p in rows):
        hold = "it is disabled, and a new install would enable it"
elif host == "codex":
    # Without --marketplace a signed-in Codex also asks a remote catalogue, and can hang on it.
    rows = [p for p in plugins("--marketplace", "staged-planning").get("installed", [])
            if p.get("pluginId") == "planning@staged-planning"]
    found = [(p.get("version"), slug((p.get("marketplaceSource") or {}).get("source")))
             for p in rows]
    if any(p.get("enabled") is False for p in rows):
        hold = "it is disabled, and a new install would enable it"
elif host == "grok":
    base = os.environ.get("GROK_HOME") or os.path.join(HOME, ".grok")
    repos = load(os.path.join(base, "installed-plugins/registry.json")).get("repos") or {}
    for p in plugins():
        if p.get("name") == "planning":
            market = (repos.get(p.get("repo_key")) or {}).get("marketplace") or {}
            address = slug(market.get("source_url_or_path") or p.get("source"))
            if OURS.fullmatch(address):
                found.append((p.get("version"), address))
            else:
                hold = f"another plugin named planning is installed, from {address}"
elif host == "opencode":
    conf = os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config")
    cache = os.environ.get("XDG_CACHE_HOME") or os.path.join(HOME, ".cache")
    entries = [e if isinstance(e, str) else (e or [""])[0] if isinstance(e, list) else ""
               for name in ("opencode.json", "opencode.jsonc")
               for e in load(os.path.join(conf, "opencode", name)).get("plugins") or []]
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
    for p in plugins():
        if p.get("name") == "planning":
            made = load(os.path.join(p.get("path") or "/", "plugin.json")).get("repository") or ""
            if OURS.search(made):
                found.append((p.get("version"), "a-copy-with-no-address"))
            else:
                hold = f"another plugin named planning is installed, from {made or 'nowhere it says'}"
print("+".join(sorted({str(v) for v, _ in found})) + "|" + " ".join(a for _, a in found)
      if found else "")
print(hold)
PY
}
read_state() {  # sets NOW and HOLD
    local both
    both="$(state "$1"; echo "rc=$?")"
    [ "${both##*rc=}" = 0 ] || return 1
    NOW="$(printf '%s\n' "$both" | sed -n 1p)"
    HOLD="$(printf '%s\n' "$both" | sed -n 2p)"
}

# Copy each config file of a host beside itself, as <name>.before-<to>-<time>.
backup() {
    at_home bash -s -- "$1" ".before-$TO-$(date +%Y%m%d%H%M%S)" <<'SH'
case "$1" in
    claude) base="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
            files="settings.json plugins/known_marketplaces.json plugins/installed_plugins.json" ;;
    codex) base="${CODEX_HOME:-$HOME/.codex}" files="config.toml" ;;
    grok) base="${GROK_HOME:-$HOME/.grok}" files="config.toml installed-plugins/registry.json" ;;
    opencode) base="${XDG_CONFIG_HOME:-$HOME/.config}/opencode" files="opencode.json opencode.jsonc" ;;
    pi) base="${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}" files="settings.json" ;;
    antigravity) base="$HOME/.gemini/config" files="import_manifest.json" ;;
esac
for f in $files; do
    [ ! -f "$base/$f" ] || cp -p "$base/$f" "$base/$f$2" || exit 1
done
SH
}

# moving set|clear|is HOST: the file that says a move of this host began and has not ended.
moving() {
    at_home bash -s -- "$1" "$2" <<'SH'
file="${XDG_CONFIG_HOME:-$HOME/.config}/staged-planning/moving-$2"
case "$1" in
    set) mkdir -p "${file%/*}" && : > "$file" ;;
    clear) rm -f "$file" ;;
    is) [ -e "$file" ] ;;
esac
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

# Fetch what the host will be sent to, once, and see that it holds this host's plugin. Sets
# SOURCE, and WANT for the hosts that take the version the default branch holds.
fetched() {
    local ref="" dir need f made=""
    case "$1" in opencode|pi|antigravity) ref="$REF" ;; esac
    dir="$WORK/source-${ref:-default}"
    if [ ! -d "$dir" ]; then
        at_home env GIT_TERMINAL_PROMPT=0 git -c advice.detachedHead=false -c core.hooksPath=/dev/null \
            clone -q --depth 1 ${ref:+--branch "$ref"} "https://github.com/$SLUG.git" "$dir" >/dev/null 2>&1 || {
            rm -rf "$dir"
            echo "  https://github.com/$SLUG.git does not answer, or has no ${ref:-branch}: nothing was changed"
            return 1
        }
    fi
    case "$1" in
        claude) need=".claude-plugin/marketplace.json" ;;
        codex) need=".agents/plugins/marketplace.json" ;;
        grok) need=".grok-plugin/marketplace.json" ;;
        opencode) need="${SUB}packages/opencode/package.json" ;;
        pi) need="package.json ${SUB}packages/pi/skills" ;;
        antigravity) need="${SUB}plugins/antigravity/planning/plugin.json" ;;
    esac
    case "$1" in claude|codex|grok)
        made="${SUB}plugins/$1/planning/.$1-plugin/plugin.json"
        need="$need ${SUB}plugins/$1/planning/skills $made" ;;
    esac
    for f in $need; do
        [ -e "$dir/$f" ] && continue
        echo "  $SLUG at ${ref:-its default branch} does not hold the plugin (no $f): nothing was changed"
        return 1
    done
    SOURCE="$dir"
    [ -n "$made" ] || return 0
    WANT="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["version"])' \
        "$dir/$made" 2>/dev/null)" && [ -n "$WANT" ] && return 0
    echo "  $SLUG does not say which version of the plugin it holds ($made): nothing was changed"
    return 1
}

# Does the host's list `<host> plugin <words...> --json` hold this pattern? The list is read to
# its end first: `grep -q` stops at a match, and a host still writing would then count as failed.
lists() {
    local pattern="$1" said
    shift
    said="$(at_home "$@" --json </dev/null 2>/dev/null)"
    printf '%s\n' "$said" | grep -E "$pattern" >/dev/null
}

# Is a marketplace of this name registered with Claude Code or Codex?
market() { lists "\"name\": *\"$2\"" "$1" plugin marketplace list; }

# Does Grok list this repo as a marketplace, its own or one it reads from Claude Code? It refuses
# to add an address it lists.
grok_knows() {
    lists "\"[a-zA-Z]+\": *\"[^\"]*[/:]$1(\.git)?\"" grok plugin marketplace list
}

# The addresses of this repo in Grok's own config. `grok plugin marketplace remove` of one that
# only Claude Code has would delete it from Claude Code's files and leave its plugin behind.
grok_own() {
    at_home bash -s -- "$1" <<'SH'
config="${GROK_HOME:-$HOME/.grok}/config.toml"
[ ! -f "$config" ] || awk -v repo="$1" '
    /^[[:space:]]*\[/ { on = /^[[:space:]]*\[\[marketplace\.sources\]\]/ }
    on && /^[[:space:]]*git[[:space:]]*=/ {
        sub(/^[^=]*=[[:space:]]*["\047]/, ""); sub(/["\047].*$/, "")
        bare = $0; sub(/\.git$/, "", bare)
        if (bare ~ ("[/:]" repo "$")) print
    }' "$config"
SH
}

grok_lists() {  # does `grok plugin list` still name the plugin?
    lists '"name": *"planning"' grok plugin list
}

# The host's own commands. $2 is every address `state` said it has stored.
move() {
    local want entry n
    case "$1" in
        claude|codex)
            # On Codex the plugin itself is not removed: that keeps the owner's trust in its hooks.
            if market "$1" staged-planning; then
                step "$1" plugin marketplace remove staged-planning || return 1
            fi
            step "$1" plugin marketplace add "$SLUG" || return 1
            if [ "$1" = codex ]; then step codex plugin add "$ID"; return; fi
            step claude plugin install "$ID" || return 1
            # An install keeps the version of a plugin that is there already. `settled` judges the
            # result, so an update that fails on a plugin that is right is no failed move.
            step claude plugin update "$ID" || true ;;
        grok)
            # Grok names a marketplace after its repo, so both can be registered at once: the
            # new one is there before the old plugin goes. <owner>/<repo> names one source even
            # where Claude Code's marketplace has the same short name.
            # An `add` fetches it; for an address it knows, Grok installs from the copy it has.
            if grok_knows "$SLUG"; then
                step grok plugin marketplace update "$SLUG" || return 1
            else
                step grok plugin marketplace add "$SLUG" || return 1
            fi
            if [ -n "$2" ]; then step grok plugin uninstall planning || return 1; fi
            n=0
            while [ "$APPLY" = 1 ] && [ "$n" -lt 5 ] && grok_lists; do
                step grok plugin uninstall planning || return 1
                n=$((n+1))
            done
            step grok plugin install "planning@$SLUG" --trust || return 1
            for entry in $(grok_own "$OTHER"); do
                step grok plugin marketplace remove "$entry" || return 1
            done ;;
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
            step agy plugin install "$SOURCE/${SUB}plugins/antigravity/planning" ;;
    esac
}

# For a host at the right address and on another version: nothing is removed.
update() {
    case "$1" in
        claude) step claude plugin marketplace update staged-planning \
            && step claude plugin update "$ID" ;;
        codex) step codex plugin marketplace upgrade staged-planning \
            && step codex plugin add "$ID" ;;
        grok) step grok plugin marketplace update "$SLUG" && step grok plugin update planning ;;
    esac
}

# Is NOW the one address asked for, at the release asked for? For Claude Code, Codex and Grok the
# release is WANT, and an empty WANT asks for the address alone.
settled() {
    local version="${NOW%%|*}" address="${NOW#*|}"
    case "$version" in ""|None) return 1 ;; esac
    case "$1" in
        opencode) [ "$address" = "github:$SLUG#$REF::path:${SUB}packages/opencode" ] || return 1 ;;
        pi) [ "$address" = "git:github.com/$SLUG@$REF" ] || return 1 ;;
        antigravity) ;;
        *) [ "$address" = "$SLUG" ] && [ "$version" = "${WANT:-$version}" ]; return ;;
    esac
    case "$REF" in v[0-9]*.[0-9]*.[0-9]*) [ "v$version" = "$REF" ] ;; esac
}

# After a failed move: a host that lost the plugin gets its old address back.
put_back() {
    local host="$1" was="$2" side n WANT=""
    if read_state "$host" && [ "$NOW" = "$was" ]; then
        echo "  the host is as it was"
        [ "$half" = 1 ] || moving clear "$host"
        return
    fi
    case "$host:${was#*|}" in
        claude:sureserverman/*|codex:sureserverman/*|grok:sureserverman/*)
            case "$was" in *staged-planning*) side=old ;; *) side=new ;; esac
            echo "  putting the old address back:"
            aim "$side"
            move "$host" "${NOW#*|}" && read_state "$host" && settled "$host" \
                && echo "  the host is back on $SLUG"
            n=$?
            aim "$TO"
            if [ "$n" = 0 ]; then moving clear "$host"; return; fi ;;
    esac
    echo "  the host is not as it was. To finish by hand:"
    printf '    bash %q --host %s --to %s' "$0" "$host" "$TO"
    [ -z "$HOME_DIR" ] || printf ' --home %q' "$HOME_DIR"
    [ -z "$REF_GIVEN" ] || printf ' --ref %q' "$REF"
    echo " --apply"
    echo "  its config from before is beside it, as <name>.before-$TO-<time>"
}

report() { printf '%-12s planning %-8s %s\n' "$1" "${NOW%%|*}" "${NOW#*|}"; }

one_host() {
    local host="$1" was half=0 how=move WANT=""
    if ! command -v "$(binary "$host")" >/dev/null 2>&1; then
        printf '%-12s not on this machine\n' "$host"; return 0
    fi
    read_state "$host" || { printf '%-12s could not be read\n' "$host"; return 1; }
    was="$NOW"
    if [ -n "$NOW" ]; then report "$host"; else printf '%-12s does not have the plugin\n' "$host"; fi
    if moving is "$host"; then half=1; echo "  a move of it was stopped half way"; fi
    if [ -z "$TO" ]; then
        [ "$half" = 1 ] || return 0
        echo "  to finish it, use --to new --apply or --to old --apply"
        return 1
    fi
    if [ -n "$HOLD" ]; then echo "  not moved: $HOLD"; return 1; fi
    if [ -z "$NOW" ] && [ -z "$ONLY" ] && [ "$half" = 0 ]; then return 0; fi
    # Antigravity stores no address, so its version cannot say which repo it came from.
    if [ "$half" = 0 ] && [ "$host" != antigravity ] && settled "$host"; then
        case "$host" in claude|codex|grok) fetched "$host" || return 1 ;; esac
        if settled "$host"; then echo "  already there"; return 0; fi
        echo "  at the right address, which holds $WANT"
        how=update
    fi
    SOURCE="<clone of $SLUG at $REF>"
    if [ "$APPLY" = 0 ]; then "$how" "$host" "${NOW#*|}"; return; fi
    fetched "$host" || return 1
    backup "$host" || { echo "  its config could not be copied: nothing was changed"; return 1; }
    moving set "$host" || { echo "  ~/.config/staged-planning cannot be written: nothing was changed"; return 1; }
    if ! "$how" "$host" "${NOW#*|}"; then put_back "$host" "$was"; return 1; fi
    read_state "$host" || { echo "  moved, and could not be read again"; return 1; }
    [ -n "$NOW" ] || { echo "  the host no longer lists the plugin"; put_back "$host" "$was"; return 1; }
    printf '  now: '; report "$host"
    settled "$host" || {
        echo "  that is not what was asked for: $host is not on planning ${WANT:-$REF} from $SLUG"
        return 1
    }
    moving clear "$host"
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
