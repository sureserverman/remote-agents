#!/usr/bin/env bash
# Build the OpenCode npm package from committed sources into a new folder and print the
# commands that publish it. It publishes nothing itself.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

dirty="$(git status --porcelain -- core hosts/opencode build VERSION LICENSE)"
if [ -n "$dirty" ]; then
  printf 'pack-opencode: commit these first:\n%s\n' "$dirty" >&2
  exit 1
fi
out="$(mktemp -d "${TMPDIR:-/tmp}/opencode-staged-planning.XXXXXX")"
python3 build/build.py --host opencode --out "$out"
(cd "$out" && npm pack --dry-run)
printf '\nTo publish it:\n  cd %s\n  npm login\n  npm publish\n' "$out"
