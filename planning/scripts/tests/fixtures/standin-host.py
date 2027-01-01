#!/usr/bin/env python3
"""A stand-in for `claude`, `codex` or `grok plugin ...`, by the name it is started under.

It keeps what the real programs were measured to do in one HOME on 2027-01-01 (Claude Code
2.1.303, Grok Build), and no more:
  * `claude plugin marketplace remove` uninstalls the marketplace's plugin; `claude plugin install`
    of a plugin that is installed keeps its version; `claude plugin update` brings it to the
    marketplace's;
  * an install takes the version the host's copy of a source held when it was last fetched: by an
    `add`, or by `marketplace update` (`upgrade` on Codex);
  * Grok lists Claude's marketplaces as its own, one row for an address both have; it refuses to
    add an address it lists; removing one that only Claude has deletes it from Claude's files and
    leaves Claude's plugin; a name two sources share is refused, and <owner>/<repo> is not.
~/versions.json says which plugin version each address holds. ~/stuck-<host> makes that host keep
the version it has, whatever it is told.
"""
import json
import os
import re
import sys
import time
from pathlib import Path

HOST = Path(sys.argv[0]).name
HOME = Path(os.environ["HOME"])
NAME, ID = "staged-planning", "planning@staged-planning"
CLAUDE = HOME / ".claude/plugins/known_marketplaces.json"
STORE = HOME / f".{HOST}" / "standin.json"
COPIES = HOME / f".{HOST}" / "copies.json"
CONFIG = HOME / ".grok/config.toml"
REGISTRY = HOME / ".grok/installed-plugins/registry.json"


def load(path):
    return json.loads(path.read_text()) if path.is_file() else {}


def save(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2))


def say(text):
    """Print a list, and a last line a moment later: a reader that is gone by then breaks the pipe."""
    print(text, flush=True)
    time.sleep(0.05)
    print(flush=True)


def refuse(why):
    sys.exit(f"{HOST}: {why}")


def url(slug):
    return f"https://github.com/{slug}.git"


def slug_of(address):
    return re.sub(r"^https://github\.com/|\.git$", "", address)


def fetch(slug):
    save(COPIES, {**load(COPIES), slug: load(HOME / "versions.json")[slug]})


def held(slug, have):
    """The version an install from `slug` leaves."""
    if (HOME / f"stuck-{HOST}").exists() and have:
        return have
    if slug not in load(COPIES):
        fetch(slug)
    return load(COPIES)[slug]


def claude(args):
    markets, mine = load(CLAUDE), load(STORE)
    at = (markets.get(NAME) or {}).get("source", {}).get("repo")
    match args:
        case ["marketplace", "list", "--json"]:
            say(json.dumps([{"name": n} for n in markets], indent=2))
        case ["marketplace", "add", slug]:
            markets[NAME] = {"source": {"source": "github", "repo": slug}}
            fetch(slug)
        case ["marketplace", "update", name] if name in markets:
            fetch(at)
        case ["marketplace", "remove", name]:
            markets.pop(name, None) or refuse(f"no marketplace {name}")
            mine = {}
        case ["install", plugin] if plugin == ID and at:
            mine = mine or {"version": held(at, None)}
        case ["update", plugin] if plugin == ID and at and mine:
            mine = {"version": held(at, mine["version"])}
        case ["list", "--json"]:
            say(json.dumps([{"id": ID, "scope": "user", "enabled": True, **mine}] if mine else []))
        case _:
            refuse(f"cannot do {args}")
    save(CLAUDE, markets)
    save(STORE, mine)


def codex(args):
    mine = load(STORE)
    at = mine.get("market")
    match args:
        case ["marketplace", "list", "--json"]:
            say(json.dumps([{"name": NAME}] if at else [], indent=2))
        case ["marketplace", "add", slug]:
            mine["market"] = slug
            fetch(slug)
        case ["marketplace", "upgrade", _] if at:
            fetch(at)
        case ["marketplace", "remove", _] if at:
            del mine["market"]
        case ["add", plugin] if plugin == ID and at:
            mine["version"] = held(at, mine.get("version"))
        case ["list", "--marketplace", _, "--json"]:
            say(json.dumps({"installed": [
                {"pluginId": ID, "version": mine["version"], "enabled": True,
                 "marketplaceSource": {"source": url(at) if at else None}}]
                if "version" in mine else []}))
        case _:
            refuse(f"cannot do {args}")
    save(STORE, mine)


def grok(args):
    text = CONFIG.read_text() if CONFIG.is_file() else ""
    own = [slug_of(u) for u in re.findall(r'^git = "(.*)"$', text, re.M)]
    theirs = [m["source"]["repo"] for m in load(CLAUDE).values()]
    rows = [(s.split("/")[1], s) for s in own] + [(NAME, s) for s in theirs if s not in own]
    repos = load(REGISTRY).get("repos", {})

    def named(word):
        return [s for n, s in rows if word in (n, s, url(s))]

    match args:
        case ["marketplace", "list"]:
            say("\n".join(f"{n}  local   {url(s)}" for n, s in rows))
        case ["marketplace", "list", "--json"]:
            say(json.dumps([{"name": n, "gitUrl": url(s)} for n, s in rows], indent=2))
        case ["marketplace", "add", slug]:
            slug in dict(rows).values() and refuse(f"source already configured: {url(slug)}")
            own.append(slug)
            fetch(slug)
        case ["marketplace", "update", word]:
            [fetch(s) for s in named(word)] or refuse(f"no marketplace {word}")
        case ["marketplace", "remove", word]:
            found = named(word)
            len(found) == 1 or refuse(f"{len(found)} marketplaces match {word}")
            if found[0] in own:
                own.remove(found[0])
            else:
                save(CLAUDE, {})
        case ["install", plugin, "--trust"]:
            found = named(plugin.removeprefix("planning@"))
            len(found) == 1 or refuse(f"{len(found)} sources match {plugin}")
            had = load(STORE).get("version")
            version = held(found[0], had)
            repos = {"k": {"version": version, "marketplace": {"source_url_or_path": url(found[0])}}}
            save(STORE, {"version": version})
        case ["update", "planning"] if repos:
            for row in repos.values():
                at = slug_of(row["marketplace"]["source_url_or_path"])
                row["version"] = held(at, row["version"])
                save(STORE, {"version": row["version"]})
        case ["uninstall", "planning"]:
            repos or refuse("not found")
            repos = {}
        case ["list", "--json"]:
            say(json.dumps([{"name": "planning", "repo_key": k, "version": r["version"]}
                              for k, r in repos.items()], indent=2))
        case _:
            refuse(f"cannot do {args}")
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text("".join(f'[[marketplace.sources]]\nname = "{s.split("/")[1]}"\n'
                              f'git = "{url(s)}"\n\n' for s in own))
    save(REGISTRY, {"repos": repos})


if sys.argv[1:2] != ["plugin"]:
    refuse(f"cannot do {sys.argv[1:]}")
{"claude": claude, "codex": codex, "grok": grok}[HOST](sys.argv[2:])
