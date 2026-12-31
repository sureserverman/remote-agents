#!/usr/bin/env bash
# scripts/pack-opencode.sh: a clean tree packs, uncommitted sources are refused, and the
# script never publishes. Runs on a copy of this tree, with a stub npm that logs its calls.
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT
fail=0
check() { if [ "$2" = 0 ]; then echo "  ok    $1"; else echo "  FAIL  $1"; fail=1; fi; }

mkdir "$W/repo" "$W/tmp" "$W/bin"
(cd "$REPO" && git ls-files -z --cached --others --exclude-standard -- core hosts build VERSION LICENSE scripts/pack-opencode.sh \
  | tar --null -T - -cf - --ignore-failed-read) | tar -xf - -C "$W/repo"
cp "$REPO/.gitignore" "$W/repo/"
g() { git -C "$W/repo" -c user.name=t -c user.email=t@example.invalid "$@"; }
g init -q && g add -A && g commit -qm tree
printf '#!/bin/sh\necho "$@" >> "%s"\n' "$W/npm.log" > "$W/bin/npm"; chmod +x "$W/bin/npm"
pack() { TMPDIR="$W/tmp" PATH="$W/bin:$PATH" bash "$W/repo/scripts/pack-opencode.sh" 2>&1; }

out="$(pack)"; rc=$?
[ $rc = 0 ]; check "a clean tree packs (exit $rc)" $?
dir="$(printf '%s\n' "$out" | sed -n 's/^  cd //p')"
[ -f "$dir/package.json" ] && [ -f "$dir/src/index.ts" ]; check "it names the folder it built" $?
printf '%s\n' "$out" | grep -q '^  npm publish$'; check "it prints the publish command" $?
[ "$(cat "$W/npm.log")" = "pack --dry-run" ]; check "the only npm command it runs is a dry run" $?
[ -z "$(find "$dir" -name '*.pyc')" ]; check "the folder holds no .pyc" $?

echo x >> "$W/repo/hosts/opencode/overrides/README.md"
out="$(pack)"; rc=$?
[ $rc = 1 ] && printf '%s\n' "$out" | grep -q 'hosts/opencode/overrides/README.md'
check "an uncommitted source is refused by name" $?
exit $fail
