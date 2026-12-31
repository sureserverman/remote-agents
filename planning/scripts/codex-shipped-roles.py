#!/usr/bin/env python3
"""Every Codex role template a release shipped is listed, so its installer knows its own.

install-agents.py replaces a role file only when it is one this plugin shipped. The releases
are the `planning--v*` tags, up to 6.2.0, and this repo's `vX.Y.Z` tags from v7.0.0 on. A user's
machine has none of them. So their hashes ship with the templates, in agents/shipped.sha256: one
line per role and content, with the sha256 of the whole file, then of its text with the `model`
line left out (the installer's digests()).

  --check   (default) exit 1 naming each template, of a release here or of the tree, that is
            not listed, with the first release that has it. It can read only the tags this
            clone has; with none it says NOT CHECKED.
  --write   add what every tag here and the tree hold. A row is never dropped, so a clone
            that lacks some tags loses nothing. The tree's own templates are in the list, so
            tagging a release leaves nothing to add. Exit 2 without release tags.
"""
import argparse
import importlib.util
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
BUILT = "plugins/codex/planning/agents"         # where a planning--v* tag holds the templates
MERGED = "planning/" + BUILT                    # and where a vX.Y.Z tag does, from v7.0.0 on
SOURCE = "hosts/codex/add/agents"
HEAD = """# Every Codex role template a release shipped, or the tree held when this was written: the
# sha256 of the file, then of its text without the `model` line. install-agents.py replaces only a role it finds here. Written by
# scripts/codex-shipped-roles.py --write; do not edit.
"""


def digests():
    spec = importlib.util.spec_from_file_location("install_agents", HERE / "hosts/codex/add/scripts/install-agents.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.digests


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True).stdout


def releases(root):
    """[(tag, its templates' folder)], oldest first. The service's own v0.x tags hold none."""
    tags = git(root, "tag", "-l", "planning--v*", "v*", "--sort=v:refname").decode().split()
    merged = [t for t in tags if (m := re.fullmatch(r"v(\d+)\.\d+\.\d+", t)) and int(m[1]) >= 7]
    return [(t, BUILT) for t in tags if t.startswith("planning--v")] + [(t, MERGED) for t in merged]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--root", type=Path, default=HERE)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="the default")
    mode.add_argument("--write", action="store_true")
    args = ap.parse_args()
    digest, listing = digests(), args.root / SOURCE / "shipped.sha256"
    tags, empty = releases(args.root), []
    found = {}                                  # (file hash, text hash, name) -> first seen in
    for tag, folder in tags:
        names = git(args.root, "ls-tree", "--full-tree", "--name-only", tag, folder + "/").decode().splitlines()
        shipped = [path for path in names if path.endswith(".toml")]
        for path in shipped:
            found.setdefault((*digest(git(args.root, "show", f"{tag}:{path}")), path.rsplit("/", 1)[1]), tag)
        if folder == MERGED and not shipped:
            empty.append(tag)
    for tag in empty:
        print(f"codex-shipped-roles: {tag} holds no template in {MERGED}", file=sys.stderr)
    if empty:
        return 1
    for path in sorted((args.root / SOURCE).glob("*.toml")):
        found.setdefault((*digest(path.read_bytes()), path.name), f"the tree's {SOURCE}")
    rows = listing.read_text().splitlines() if listing.is_file() else []
    listed = {tuple(r.split("  ")) for r in rows if r and not r.startswith("#")}
    if args.write:
        if not tags:
            print("codex-shipped-roles: no planning--v* tag here, and none from v7.0.0 on; nothing written", file=sys.stderr)
            return 2
        merged = sorted(listed | set(found), key=lambda k: (k[2], k))
        listing.write_text(HEAD + "".join("  ".join(k) + "\n" for k in merged))
        print(f"codex-shipped-roles: {len(merged)} row(s), {len(merged) - len(listed)} new, from {len(tags)} release(s) and the tree")
        return 0
    lost = [(where, k[2]) for k, where in found.items() if k not in listed]
    for where, name in lost:
        print(f"{listing.name}: UNLISTED {name} as {where} has it; run codex-shipped-roles.py --write")
    if not tags:
        print("codex-shipped-roles: NOT CHECKED: the released templates (no planning--v* tag in this clone, and none from v7.0.0 on)")
    print(f"codex-shipped-roles: {len(found) - len(lost)} of {len(found)} template(s) listed, {len(tags)} release(s) read")
    return 1 if lost else 0


if __name__ == "__main__":
    sys.exit(main())
