#!/usr/bin/env python3
"""The four files a host reads at the git root, above the plugin's folder.

Claude Code, Codex and Grok read a marketplace file at the top of the repo they are
given, and Pi reads the package.json there. This plugin lives in a folder of its repo, so
those files sit above it and name paths into it. A second copy inside the folder would be
one no host reads and a check could read by mistake.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib

sys.dont_write_bytecode = True
PLUGIN = os.path.realpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
TOP = os.path.realpath(subprocess.run(
    ["git", "-C", PLUGIN, "rev-parse", "--show-toplevel"],
    check=True, capture_output=True, text=True).stdout.strip())
FOLDER = os.path.relpath(PLUGIN, TOP)
MARKETS = {"claude": ".claude-plugin/marketplace.json",
           "codex": ".agents/plugins/marketplace.json",
           "grok": ".grok-plugin/marketplace.json"}
FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


def load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None


def real_files():
    with open(os.path.join(PLUGIN, "VERSION"), encoding="utf-8") as fh:
        version = fh.read().strip()
    for host, rel in MARKETS.items():
        doc = load(os.path.join(TOP, rel))
        check(f"{rel} is at the git root", doc is not None, "missing")
        check(f"{rel} has no second copy in {FOLDER}/",
              not os.path.lexists(os.path.join(PLUGIN, rel)))
        if doc is None:
            continue
        check(f"{rel} keeps the name staged-planning", doc.get("name") == "staged-planning",
              doc.get("name"))
        entries = [e for e in doc.get("plugins", []) if e.get("name") == "planning"]
        source = entries[0].get("source") if len(entries) == 1 else None
        path = source.get("path") if isinstance(source, dict) else source
        check(f"{rel} names ./{FOLDER}/plugins/{host}/planning, and it exists",
              path == f"./{FOLDER}/plugins/{host}/planning"
              and os.path.isdir(os.path.join(TOP, path)), path)
        if host == "claude":
            check(f"{rel} carries VERSION",
                  (doc["metadata"]["version"], entries[0]["version"]) == (version, version),
                  (doc["metadata"]["version"], entries[0].get("version")))
    doc = load(os.path.join(TOP, "package.json"))
    check("package.json is at the git root", doc is not None, "missing")
    check(f"package.json has no second copy in {FOLDER}/",
          not os.path.lexists(os.path.join(PLUGIN, "package.json")))
    if doc is not None:
        check("package.json keeps the name staged-planning", doc.get("name") == "staged-planning",
              doc.get("name"))
        check("package.json cannot be published to npm", doc.get("private") is True)
        named = [p for paths in doc["pi"].values() for p in paths]
        check(f"package.json names Pi's resources under ./{FOLDER}/packages/pi, and they exist",
              named and all(p.startswith(f"./{FOLDER}/packages/pi/")
                            and os.path.exists(os.path.join(TOP, p)) for p in named), named)
    with open(os.path.join(TOP, "pyproject.toml"), "rb") as fh:
        wheel = tomllib.load(fh)["tool"]["hatch"]["build"]["targets"]["wheel"]
    check("the wheel still holds src/remote_agents only",
          wheel.get("packages") == ["src/remote_agents"] and "force-include" not in wheel, wheel)


def git(repo, *args):
    subprocess.run(["git", "-C", repo, "-c", "core.hooksPath=/dev/null", "-c", "user.name=t",
                    "-c", "user.email=t@example.invalid", *args], check=True, capture_output=True)


def write(repo, rel, text):
    path = os.path.join(repo, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def stamped_above_the_folder():
    """The build of a plugin folder writes and checks the marketplace file above it."""
    with tempfile.TemporaryDirectory(prefix="root-manifests-") as tmp:
        repo = os.path.realpath(tmp)
        for name in ("build.py", "host_schema.py"):
            os.makedirs(os.path.join(repo, "plug/build"), exist_ok=True)
            shutil.copy(os.path.join(PLUGIN, "build", name), os.path.join(repo, "plug/build"))
        write(repo, "plug/core/a.md", "a\n")
        write(repo, "plug/hosts/claude/add/.claude-plugin/plugin.json", '{"name": "p"}\n')
        write(repo, "plug/VERSION", "1.2.3\n")
        write(repo, MARKETS["claude"], json.dumps(
            {"name": "m", "metadata": {"version": "0.0.1"}, "plugins": [
                {"name": "p", "source": "./plug/plugins/claude/planning", "version": "0.0.1"}]}))
        git(repo, "init", "-q", "--template=")

        def build(*args):
            r = subprocess.run([sys.executable, os.path.join(repo, "plug/build/build.py"),
                                "--host", "claude", *args], cwd=tmp, capture_output=True, text=True)
            return r.returncode, r.stdout + r.stderr

        rc, out = build()
        doc = load(os.path.join(repo, MARKETS["claude"]))
        check("the build stamps the marketplace file above its folder",
              rc == 0 and doc["metadata"]["version"] == doc["plugins"][0]["version"] == "1.2.3",
              (out, doc))
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", "built")
        for args in (("--check",), ("--check", "--committed"),
                     ("--root", os.path.join(repo, "plug"), "--check", "--committed")):
            rc, out = build(*args)
            check(f"{' '.join(a for a in args if a.startswith('--'))} passes on what it wrote",
                  rc == 0, out)
        doc["plugins"][0]["version"] = "1.2.2"
        write(repo, MARKETS["claude"], json.dumps(doc))
        rc, out = build("--check")
        check("--check catches a stale version above the folder",
              rc == 1 and "marketplace entry 'p' says '1.2.2'" in out, out)
        git(repo, "commit", "-qam", "stale")
        rc, out = build("--check", "--committed")
        check("--check --committed catches it in HEAD",
              rc == 1 and "marketplace entry 'p' says '1.2.2'" in out, out)
        doc["plugins"][0]["source"] = "./plugins/claude/planning"
        write(repo, MARKETS["claude"], json.dumps(doc))
        rc, out = build()
        check("an entry that leaves out the folder is refused",
              rc == 1 and "./plug/plugins/claude/planning" in out, out)


def main():
    real_files()
    stamped_above_the_folder()
    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
