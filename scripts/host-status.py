#!/usr/bin/env python3
"""Which plugin ids each host loads, checked against what must and must not be there.

    host-status.py --host <claude|codex|grok|opencode|antigravity> | --all
                   --expect <id> [--expect <id>]... [--forbid <id>,<id>...]

An id is `<plugin>@<marketplace>`. Each host is read where it keeps its plugins, with its
home taken from the environment (HOME, CLAUDE_CONFIG_DIR, CODEX_HOME, GROK_HOME,
XDG_CONFIG_HOME), so
the same code reads a throwaway home and a real one:

  claude    `claude plugin list --json`, the enabled entries
  codex     `codex plugin list`, the rows installed and enabled
  grok      `grok inspect --json`, the enabled, trusted plugins (Grok's own installs, and what it
            loads from other agents' folders under HOME), each by the id its
            `agent-plugin.json` declares, else by the marketplace `grok plugin list --json`
            gives it
  opencode  each `opencode.json` `plugins` entry (OpenCode 2: a package directory, or an
            npm name), each version 1 `plugin` entry and each `skills.paths` entry, by the
            `agent-plugin.json` of the package it names
  antigravity `agy plugin list --json` enabled entries, each by the `agent-plugin.json` of
            its installed path, else `<name>@local`; disabled entries do not load

Claude Code and Codex record the marketplace a plugin came from, and Grok does for a
marketplace install. OpenCode and a local Grok install do not, and a name plus a
repository URL cannot recover it (a marketplace may be published from a repository of
another name), so a package for them declares its own id. A copy that declares none is
`<name>@local`: on Grok a local install's name, on OpenCode a loose copy in the config's
`skills/` of a skill a declared package ships.

An `--expect` id fails when it is missing, and when a second copy of the same plugin name
loads beside it: two copies of one plugin is the state a cutover must not leave. A
`--forbid` id fails when present. Exit 0 when every check holds, 1 when one fails, 2 on
usage or when a host cannot be read (a host CLI that will not run is never a pass).
"""
import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

HOSTS = ("claude", "codex", "grok", "opencode", "antigravity")
IDENT = "agent-plugin.json"


class Unreadable(Exception):
    """The host's state could not be read: exit 2."""


def _home():
    return Path(os.environ.get("HOME") or Path.home())


def _cli(argv, cwd=None):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=60,
                           stdin=subprocess.DEVNULL, cwd=cwd)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Unreadable(f"`{' '.join(argv)}` cannot run: {e}")
    if r.returncode != 0:
        raise Unreadable(f"`{' '.join(argv)}` exited {r.returncode}: "
                         f"{(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout


def _declared(root):
    """The id `root/agent-plugin.json` declares, or None."""
    try:
        ident = json.loads((Path(root) / IDENT).read_text(encoding="utf-8")).get("id")
    except (OSError, ValueError, AttributeError):
        return None
    return ident if isinstance(ident, str) and "@" in ident else None


def claude():
    try:
        rows = json.loads(_cli(["claude", "plugin", "list", "--json"]))
    except ValueError as e:
        raise Unreadable(f"`claude plugin list --json` is not JSON: {e}")
    if not isinstance(rows, list):
        raise Unreadable("`claude plugin list --json` did not print a list")
    return [r["id"] for r in rows if isinstance(r, dict) and r.get("enabled") is True
            and isinstance(r.get("id"), str)]


def codex():
    out = []
    for line in _cli(["codex", "plugin", "list"]).splitlines():
        m = re.match(r"^(\S+@\S+)\s+(.+?)\s{2,}", line)
        if m and "installed" in m.group(2) and "enabled" in m.group(2) \
                and "not installed" not in m.group(2):
            out.append(m.group(1))
    return out


def grok():
    # Run from HOME, so no project's own .grok/plugins joins the list.
    home = _home()
    cwd = str(home) if home.is_dir() else None
    try:
        d = json.loads(_cli(["grok", "inspect", "--json"], cwd=cwd))
    except ValueError as e:
        raise Unreadable(f"`grok inspect --json` is not JSON: {e}")
    if not isinstance(d, dict) or not isinstance(d.get("plugins", []), list):
        raise Unreadable("`grok inspect --json` did not print an object with a plugins list")
    # An enabled plugin that is not trusted loads nothing (Grok's guide, 09-plugins.md).
    on = [p for p in d.get("plugins") or [] if isinstance(p, dict) and p.get("enabled") is True
          and p.get("trusted") is not False and isinstance(p.get("name"), str)]
    market = {}
    if any(_declared(p.get("path") or "") is None for p in on):
        try:
            rows = json.loads(_cli(["grok", "plugin", "list", "--json"], cwd=cwd))
        except ValueError as e:
            raise Unreadable(f"`grok plugin list --json` is not JSON: {e}")
        if not isinstance(rows, list):
            raise Unreadable("`grok plugin list --json` did not print a list")
        market = {r.get("path"): r.get("marketplace") for r in rows if isinstance(r, dict)}
    out = []
    for p in on:
        m = market.get(p.get("path"))
        out.append(_declared(p.get("path") or "")
                   or f"{p['name']}@{m if isinstance(m, str) and m else 'local'}")
    return out


def _package_root(path):
    """The nearest directory at or above `path` holding a package's id or manifest."""
    p = Path(path)
    for d in [p] + list(p.parents):
        if (d / IDENT).is_file() or (d / "package.json").is_file():
            return d
    return None


def opencode():
    base = Path(os.environ.get("XDG_CONFIG_HOME") or _home() / ".config") / "opencode"
    cfg_file = base / "opencode.json"
    if not cfg_file.is_file():
        return []
    try:
        cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Unreadable(f"{cfg_file}: {e}")
    if not isinstance(cfg, dict):
        raise Unreadable(f"{cfg_file}: not a JSON object")
    roots = []
    for entry in cfg.get("plugins") or []:
        if isinstance(entry, str) and entry.startswith("file://"):
            roots.append(_package_root(unquote(urlparse(entry).path)))
        elif isinstance(entry, str) and entry.startswith(("/", "~")):
            roots.append(_package_root(Path(os.path.expanduser(entry))))
        elif isinstance(entry, str) and not entry.startswith(("http:", "https:")):
            roots.append(_package_root(base / "node_modules" / entry))
    for entry in cfg.get("plugin") or []:
        if isinstance(entry, str) and entry.startswith("file://"):
            roots.append(_package_root(unquote(urlparse(entry).path)))
        elif isinstance(entry, str) and not entry.startswith(("http:", "https:")):
            roots.append(_package_root(base / "node_modules" / entry))
    paths = (cfg.get("skills") or {}).get("paths") if isinstance(cfg.get("skills"), dict) else []
    for entry in paths or []:
        if isinstance(entry, str):
            roots.append(_package_root(Path(os.path.expanduser(entry)).parent))
    out, shipped = [], {}
    for root in roots:
        ident = _declared(root) if root else None
        if ident:
            out.append(ident)
            skills = root / "skills"
            names = {s.name for s in skills.iterdir()} if skills.is_dir() else set()
            shipped.setdefault(ident.split("@")[0], set()).update(names)
    loose = base / "skills"
    present = {s.name for s in loose.iterdir()} if loose.is_dir() else set()
    for name, names in shipped.items():
        if present & names:
            out.append(f"{name}@local")
    return out


ANTIGRAVITY_ORIGINS = {}


def antigravity():
    try:
        rows = json.loads(_cli(["agy", "plugin", "list", "--json"]))
    except ValueError as e:
        raise Unreadable(f"`agy plugin list --json` is not JSON: {e}")
    if not isinstance(rows, list):
        raise Unreadable("`agy plugin list --json` did not print a list")
    out = []
    for entry in rows:
        if not isinstance(entry, dict):
            raise Unreadable("`agy plugin list --json` printed a non-object row")
        if entry.get("enabled") is not True:
            if entry.get("enabled") is not False:
                raise Unreadable("an agy plugin row has no boolean enabled field")
            continue
        name, path = entry.get("name"), entry.get("path")
        if not isinstance(name, str) or not name or not isinstance(path, str) or not path:
            raise Unreadable("an enabled agy plugin row has no name or path")
        if not os.path.isdir(path):
            raise Unreadable(f"an enabled agy plugin path is unreadable: {path}")
        ident_path = os.path.join(path, IDENT)
        if os.path.isfile(ident_path):
            try:
                with open(ident_path, encoding="utf-8") as fh:
                    ident = json.load(fh).get("id")
            except (OSError, ValueError, AttributeError) as e:
                raise Unreadable(f"{ident_path} is unreadable: {e}")
            if not isinstance(ident, str) or "@" not in ident:
                raise Unreadable(f"{ident_path} declares no valid plugin id")
        else:
            manifest_path = os.path.join(path, "plugin.json")
            try:
                with open(manifest_path, encoding="utf-8") as fh:
                    manifest_name = json.load(fh).get("name")
            except (OSError, ValueError, AttributeError) as e:
                raise Unreadable(f"{manifest_path} is unreadable: {e}")
            if not isinstance(manifest_name, str) or not manifest_name:
                raise Unreadable(f"{manifest_path} declares no plugin name")
            ident = f"{manifest_name}@local"
        out.append(ident)
        ANTIGRAVITY_ORIGINS.setdefault(ident, []).append(path)
    return out


READERS = {"claude": claude, "codex": codex, "grok": grok,
           "opencode": opencode, "antigravity": antigravity}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="host-status", description=__doc__.split("\n")[0])
    which = ap.add_mutually_exclusive_group(required=True)
    which.add_argument("--host")
    which.add_argument("--all", action="store_true")
    ap.add_argument("--expect", action="append", default=[], metavar="ID")
    ap.add_argument("--forbid", default="", metavar="ID,ID")
    args = ap.parse_args(argv)
    if args.host and args.host not in HOSTS:
        ap.error(f"--host must be one of {', '.join(HOSTS)}")
    forbid = [f for f in args.forbid.split(",") if f]
    problems = []
    for host in HOSTS if args.all else [args.host]:
        try:
            loaded = READERS[host]()
        except Unreadable as e:
            print(f"host-status: {host}: {e}", file=sys.stderr)
            return 2
        print(f"{host}: {', '.join(loaded) or '(nothing)'}")
        for ident in args.expect:
            name = ident.split("@")[0]
            if ident not in loaded:
                problems.append(f"{host}: {ident} missing")
            copies = loaded.count(ident)
            if copies > 1:
                where = ""
                if host == "antigravity":
                    where = ": " + ", ".join(ANTIGRAVITY_ORIGINS.get(ident, []))
                problems.append(f"{host}: {ident} loads {copies} copies (duplicate install){where}")
            others = [i for i in loaded if i.split("@")[0] == name and i != ident]
            if ident in loaded and others:
                where = ""
                if host == "antigravity":
                    where = " (" + ", ".join(
                        p for i in [ident, *others]
                        for p in ANTIGRAVITY_ORIGINS.get(i, [])) + ")"
                problems.append(f"{host}: {ident} loads beside {', '.join(others)}{where}")
        problems += [f"{host}: {f} present" for f in forbid if f in loaded]
    for p in problems:
        print(f"  {p}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
