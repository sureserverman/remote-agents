#!/usr/bin/env python3
"""Which plugin ids each host loads, checked against what must and must not be there.

    host-status.py --host <claude|codex|grok|opencode|antigravity|pi> | --all
                   --expect <id> [--expect <id>]... [--forbid <id>,<id>...]

An id is `<plugin>@<marketplace>`. Each host is read where it keeps its plugins, with its
home taken from the environment (HOME, CLAUDE_CONFIG_DIR, CODEX_HOME, GROK_HOME,
XDG_CONFIG_HOME, PI_CODING_AGENT_DIR), so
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
  pi        trusted project `.pi/settings.json` and agent-directory `settings.json`
            `packages` entries (agent dir from PI_CODING_AGENT_DIR or ~/.pi/agent),
            local paths resolved relative to the settings file that names them, deduped
            by resolved path, each by the `agent-plugin.json` of its package path, else
            `<package.json name>@local`; explicit empty per-resource filters disable a
            package, `autoload: false` alone does not, and no extension code is executed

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

HOSTS = ("claude", "codex", "grok", "opencode", "antigravity", "pi")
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


def _opencode_git_package(spec):
    """The folder OpenCode 2 installed the Git specifier `spec` into, the newest when it has several."""
    cache = Path(os.environ.get("XDG_CACHE_HOME") or _home() / ".cache") / "opencode" / "npm"
    for manifest in sorted(cache.glob("git-*/*/package.json"), key=lambda p: p.parent.name, reverse=True):
        try:
            deps = json.loads(manifest.read_text(encoding="utf-8")).get("dependencies") or {}
        except (OSError, ValueError, AttributeError):
            continue
        for name, wanted in deps.items():
            if wanted == spec:
                return manifest.parent / "node_modules" / name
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
        elif isinstance(entry, str) and entry.startswith(("github:", "git+", "git:")):
            roots.append(_opencode_git_package(entry))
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


PI_ORIGINS = {}
_NPM_SOURCE = re.compile(
    r"^npm:(@[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*|[a-z0-9][a-z0-9._-]*)"
    r"(?:@[A-Za-z0-9._^~<>=*+|: -]+)?$")


# host and path of a Git source, without its scheme, user, `.git` and `@ref`.
_GIT_SOURCE = re.compile(
    r"^(?:git:|(?=https?://|ssh://|git://))(?:[a-z+]+://)?(?:[^@/]+@)?([^/:@]+)(?::\d+(?=/))?[/:]"
    r"([^@]+?)(?:\.git)?/?(?:@.+)?$")


def _pi_identity(pkg):
    """The id a Pi package declares: at its root, or beside the extension its manifest names."""
    ident = _declared(pkg)
    if ident:
        return ident
    try:
        entries = json.loads((Path(pkg) / "package.json").read_text(encoding="utf-8"))["pi"]["extensions"]
        roots = [_package_root((Path(pkg) / x).parent) for x in entries]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return next((i for i in (_declared(r) for r in roots if r) if i), None)


def _pi_package_path(source, base_dir, agent_dir):
    """The directory a Pi package source loads from, or None for a Git source not cloned yet."""
    if source.startswith("npm:"):
        m = _NPM_SOURCE.match(source)
        if not m:
            raise Unreadable(f"invalid npm package source {source!r}")
        return (Path(agent_dir) / "npm" / "node_modules" / m.group(1))
    m = _GIT_SOURCE.match(source)
    if m:
        # Pi clones it under the scope's own folder and fetches a missing clone at its next start.
        clone = Path(base_dir) / "git" / m.group(1) / m.group(2)
        return clone if clone.is_dir() else None
    p = Path(os.path.expanduser(source))
    if not p.is_absolute():
        p = Path(base_dir) / p
    return p


def _pi_resources_disabled(pkg_dir, opts):
    """True when explicit empty filters disable every resource type the package ships."""
    try:
        manifest = json.loads((Path(pkg_dir) / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = {}
    pi = manifest.get("pi") if isinstance(manifest, dict) else {}
    pi = pi if isinstance(pi, dict) else {}
    kinds = [k for k in ("skills", "extensions", "prompts", "themes")
             if isinstance(pi.get(k), list) and pi.get(k)]
    if not kinds:
        if (Path(pkg_dir) / "skills").is_dir():
            kinds.append("skills")
        if (Path(pkg_dir) / "extensions").is_dir() or (Path(pkg_dir) / "src" / "index.ts").is_file():
            kinds.append("extensions")
    if not kinds:
        return False
    for kind in kinds:
        val = opts.get(kind)
        if not (isinstance(val, list) and len(val) == 0):
            return False
    return True


def _pi_project_trusted(agent_dir, cwd, global_doc):
    """Whether Pi would load project settings/resources for cwd, from trust.json and
    the agent defaultProjectTrust; passive, no prompt is answered or extension loaded."""
    trust_path = Path(agent_dir) / "trust.json"
    if trust_path.is_file():
        try:
            data = json.loads(trust_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise Unreadable(f"{trust_path}: {e}")
        if not isinstance(data, dict) or any(
                v is not None and not isinstance(v, bool) for v in data.values()):
            raise Unreadable(f"{trust_path}: not a trust map of path to true/false/null")
        cur = Path(cwd).resolve()
        while True:
            for key, value in data.items():
                try:
                    if Path(key).resolve() == cur:
                        if value is True:
                            return True
                        if value is False:
                            return False
                except OSError:
                    continue
            if cur.parent == cur:
                break
            cur = cur.parent
    default = global_doc.get("defaultProjectTrust")
    return default == "always"


def _pi_read_settings(path):
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise Unreadable(f"{path}: {e}")
    if not isinstance(doc, dict):
        raise Unreadable(f"{path}: not a JSON object")
    packages = doc.get("packages", [])
    if not isinstance(packages, list):
        raise Unreadable(f"{path}: packages is not a list")
    return doc, packages


def pi():
    agent_dir = Path(os.environ.get("PI_CODING_AGENT_DIR")
                     or (_home() / ".pi" / "agent")).expanduser()
    agent_dir = agent_dir.resolve() if agent_dir.exists() else agent_dir
    cfg = agent_dir / "settings.json"
    global_doc, global_packages = _pi_read_settings(cfg) if cfg.is_file() else ({}, [])
    sources = [(agent_dir, global_packages, cfg)]
    project_dir = Path.cwd().resolve()
    project_settings = project_dir / ".pi" / "settings.json"
    if project_settings.is_file() and _pi_project_trusted(agent_dir, project_dir, global_doc):
        _pdoc, project_packages = _pi_read_settings(project_settings)
        # Project local paths resolve from the project .pi directory.
        sources.append((project_dir / ".pi", project_packages, project_settings))

    by_path = {}
    for base_dir, packages, settings_file in sources:
        for entry in packages:
            if isinstance(entry, str):
                source, opts = entry, {}
            elif isinstance(entry, dict) and isinstance(entry.get("source"), str):
                source, opts = entry["source"], dict(entry)
            else:
                raise Unreadable(f"{settings_file}: a packages entry is neither a source string nor an object")
            pkg = _pi_package_path(source, base_dir, agent_dir)
            if pkg is None:
                continue
            if pkg.is_file():
                continue  # a local extension file, not a package identity
            if not pkg.is_dir() or not os.access(pkg, os.R_OK | os.X_OK):
                raise Unreadable(f"{settings_file}: package path is unreadable: {pkg}")
            key = pkg.resolve()
            if key in by_path:
                by_path[key].update(opts)
                by_path[key]["source"] = source
            else:
                by_path[key] = opts

    out = []
    for pkg, opts in by_path.items():
        opts = dict(opts)
        if _pi_resources_disabled(pkg, opts):
            continue
        ident = _pi_identity(pkg)
        if ident is None:
            try:
                name = json.loads((pkg / "package.json").read_text(encoding="utf-8")).get("name")
            except (OSError, ValueError, AttributeError) as e:
                raise Unreadable(f"{pkg}: package.json is unreadable: {e}")
            if not isinstance(name, str) or not name:
                raise Unreadable(f"{pkg}: package.json declares no package name")
            ident = f"{name}@local"
        out.append(ident)
        origins = PI_ORIGINS.setdefault(ident, [])
        if str(pkg) not in origins:
            origins.append(str(pkg))
    return out

READERS = {"claude": claude, "codex": codex, "grok": grok,
           "opencode": opencode, "antigravity": antigravity, "pi": pi}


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
                elif host == "pi":
                    where = ": " + ", ".join(PI_ORIGINS.get(ident, []))
                problems.append(f"{host}: {ident} loads {copies} copies (duplicate install){where}")
            others = [i for i in loaded if i.split("@")[0] == name and i != ident]
            if ident in loaded and others:
                where = ""
                if host == "antigravity":
                    where = " (" + ", ".join(
                        p for i in [ident, *others]
                        for p in ANTIGRAVITY_ORIGINS.get(i, [])) + ")"
                elif host == "pi":
                    where = " (" + ", ".join(
                        p for i in [ident, *others]
                        for p in PI_ORIGINS.get(i, [])) + ")"
                problems.append(f"{host}: {ident} loads beside {', '.join(others)}{where}")
        problems += [f"{host}: {f} present" for f in forbid if f in loaded]
    for p in problems:
        print(f"  {p}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
