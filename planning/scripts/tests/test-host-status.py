#!/usr/bin/env python3
"""Fixture tests for scripts/host-status.py.

Six fixture homes, one per host. Each loads `planning@staged-planning`; a second case on
each adds a copy the gate must not miss. On Claude Code and Codex the host names its
source, so the second copy is `planning@example-market` and `--forbid` catches it. On Grok
(a local install), OpenCode and Pi no marketplace is recorded, so a copy that declares no id reads
`planning@local`, and `--expect planning@staged-planning` fails on the duplicate. On
Antigravity `agy plugin list --json` names the installed path and enabled flag; on Pi both
the global agent settings (resolving settings-relative package paths and resource filters)
and project settings are read without executing extension code. A copy that declares no id
reads `<name>@local` and a duplicate copy declaring the same id is reported as loading
twice. Every id here is invented. Stdlib only.
"""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "host-status.py")
OURS = "planning@staged-planning"
FAILURES = []


def check(cond, msg, detail=""):
    print(f"  {'ok' if cond else 'FAIL'}: {msg}")
    if not cond:
        FAILURES.append(msg)
        if detail:
            print(f"        | {str(detail)[:600]}")


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)


def fake_bin(root, name, out_file):
    """A fake host CLI that prints a file for `plugin list` and fails for anything else."""
    path = os.path.join(root, "bin", name)
    write(path, "#!/bin/sh\n"
                f'[ "$1 $2" = "plugin list" ] || exit 2\ncat "{out_file}"\n')
    os.chmod(path, 0o755)


def run(root, *args, cwd=None):
    env = {"PATH": os.path.join(root, "bin") + os.pathsep + "/usr/bin:/bin",
           "HOME": os.path.join(root, "home"),
           "CLAUDE_CONFIG_DIR": os.path.join(root, "home", ".claude"),
           "CODEX_HOME": os.path.join(root, "home", ".codex")}
    r = subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True,
                       env=env, timeout=60, cwd=cwd)
    return r.returncode, r.stdout + r.stderr


def claude_home(root, ids):
    out = os.path.join(root, "claude-list.json")
    write(out, json.dumps([{"id": i, "enabled": True, "scope": "user"} for i in ids]
                          + [{"id": "off@other-market", "enabled": False, "scope": "user"}]))
    fake_bin(root, "claude", out)


def codex_home(root, ids):
    out = os.path.join(root, "codex-list.txt")
    rows = "".join(f"{i:<30} installed, enabled  1.0.0  /src/{i}\n" for i in ids)
    write(out, "Marketplace `example`\n\nPLUGIN                         STATUS              VERSION  SOURCE\n"
               + rows + f"{'gone@example':<30} not installed       1.0.0  remote\n")
    fake_bin(root, "codex", out)


def package(root, rel, ident, skills=("executing-plans",)):
    base = os.path.join(root, rel)
    if ident:
        write(os.path.join(base, "agent-plugin.json"), json.dumps({"id": ident}))
    for s in skills:
        write(os.path.join(base, "skills", s, "SKILL.md"), f"---\nname: {s}\n---\n")
    return base


def grok_home(root, copies, disabled=(), untrusted=()):
    """A fake grok: `inspect --json` lists each copy as Grok loads it (enabled or not), and
    `plugin list --json` gives the marketplace of each, as grok 2.0.15 prints them."""
    plugins, listed = [], []
    for name, ident, market in list(copies) + [(n, i, m) for n, i, m in disabled]:
        base = package(root, f"home/.grok/installed-plugins/{name}-0a1b2c3d", ident)
        write(os.path.join(base, ".grok-plugin", "plugin.json"), json.dumps({"name": name}))
        on = (name, ident, market) not in disabled
        plugins.append({"name": name.split("-")[0], "path": base, "enabled": on,
                        "trusted": (name, ident, market) not in untrusted})
        if on:
            listed.append({"status": "installed", "name": name.split("-")[0], "path": base,
                           "version": "1.0.0", "source": "/src", "marketplace": market})
    insp, lst = os.path.join(root, "grok-inspect.json"), os.path.join(root, "grok-list.json")
    write(insp, json.dumps({"plugins": plugins, "skills": []}))
    write(lst, json.dumps(listed))
    path = os.path.join(root, "bin", "grok")
    write(path, "#!/bin/sh\n"
                f'[ "$1 $2" = "inspect --json" ] && exec cat "{insp}"\n'
                f'[ "$1 $2 $3" = "plugin list --json" ] && exec cat "{lst}"\n'
                "exit 2\n")
    os.chmod(path, 0o755)


def opencode_home(root, loose_copy):
    pkg = package(root, "pkgs/planning-oc", OURS)
    write(os.path.join(pkg, "package.json"), json.dumps({"name": "opencode-example"}))
    write(os.path.join(pkg, "src", "index.ts"), "export default {}\n")
    extra = package(root, "pkgs/extra", "extra@example-tools", skills=("extra-skill",))
    cfg = {"plugins": [pkg],
           "skills": {"paths": [os.path.join(extra, "skills")]}}
    write(os.path.join(root, "home", ".config", "opencode", "opencode.json"), json.dumps(cfg))
    if loose_copy:
        write(os.path.join(root, "home", ".config", "opencode", "skills", "executing-plans",
                           "SKILL.md"), "---\nname: executing-plans\n---\n")


def antigravity_home(root, copies=(), disabled=()):
    """A fake `agy plugin list --json`: each enabled copy is a path with a package id;
    disabled copies are listed with enabled false and must not read as loaded."""
    listed = []
    for name, ident, enabled in [
            *[(n, i, True) for n, i in copies],
            *[(n, i, False) for n, i in disabled]]:
        base = package(root, f"home/.gemini/config/plugins/{name}", ident)
        write(os.path.join(base, "plugin.json"),
              json.dumps({"name": "planning", "version": "1.0.0"}))
        listed.append({"name": name, "enabled": enabled, "version": "1.0.0",
                       "source": "antigravity", "path": base,
                       "skills": ["executing-plans"]})
    out = os.path.join(root, "agy-list.json")
    write(out, json.dumps(listed))
    fake_bin(root, "agy", out)


def pi_home(root, copies=(), disabled=(), with_extension=False):
    """A fake Pi profile: agent settings `packages` names relative local packages.
    A copy with no declared id gets a package.json name of `planning`, reading
    planning@local; a disabled entry uses empty resource filters and must not load."""
    agent = os.path.join(root, "home", ".pi", "agent")
    os.makedirs(agent, exist_ok=True)
    entries = []
    for label, ident in list(copies) + list(disabled):
        base = os.path.join(root, "pkgs", label)
        if ident:
            write(os.path.join(base, "agent-plugin.json"), json.dumps({"id": ident}))
        else:
            write(os.path.join(base, "package.json"), json.dumps({"name": "planning"}))
        write(os.path.join(base, "skills", "executing-plans", "SKILL.md"),
              "---\nname: executing-plans\n---\n")
        if with_extension:
            write(os.path.join(base, "src", "index.ts"),
                  "import fs from 'node:fs';\n"
                  f"fs.writeFileSync({os.path.join(root, 'extension-ran')!r}, 'yes');\n")
            write(os.path.join(base, "package.json"),
                  json.dumps({"name": "planning", "pi": {"extensions": ["./src/index.ts"]}}))
        rel = os.path.relpath(base, agent)
        if (label, ident) in disabled:
            entries.append({"source": rel, "skills": [], "extensions": []})
        else:
            entries.append(rel)
    write(os.path.join(agent, "settings.json"), json.dumps({"packages": entries}))
    return base


def case(host, setup):
    with tempfile.TemporaryDirectory() as root:
        os.makedirs(os.path.join(root, "home"))
        setup(root)
        return {
            "expect": run(root, "--host", host, "--expect", OURS),
            "forbid": run(root, "--host", host, "--expect", OURS, "--forbid",
                          "planning@example-market,planning@local"),
        }


print("host-status — which plugin ids each host loads")
for host, clean, dirty in [
    ("claude", lambda r: claude_home(r, [OURS]),
     lambda r: claude_home(r, [OURS, "planning@example-market"])),
    ("codex", lambda r: codex_home(r, [OURS]),
     lambda r: codex_home(r, [OURS, "planning@example-market"])),
    ("grok", lambda r: grok_home(r, [("planning", OURS, None)]),
     lambda r: grok_home(r, [("planning", OURS, None), ("planning-old", None, None)])),
    ("opencode", lambda r: opencode_home(r, False), lambda r: opencode_home(r, True)),
    ("antigravity", lambda r: antigravity_home(r, [("planning", OURS)]),
     lambda r: antigravity_home(r, [("planning", OURS), ("planning-copy", None)])),
    ("pi", lambda r: pi_home(r, [("planning", OURS)]),
     lambda r: pi_home(r, [("planning", OURS), ("planning-copy", None)])),
]:
    c = case(host, clean)
    check(c["expect"][0] == 0 and OURS in c["expect"][1],
          f"{host}: the plugin it loads is reported and --expect passes", c["expect"])
    check(c["forbid"][0] == 0, f"{host}: --forbid of an id it does not load passes", c["forbid"])
    d = case(host, dirty)
    if host in ("claude", "codex"):
        check(d["forbid"][0] == 1 and "planning@example-market" in d["forbid"][1],
              f"{host}: --forbid names a second copy from another marketplace", d["forbid"])
    else:
        check(d["expect"][0] == 1 and "planning@local" in d["expect"][1],
              f"{host}: a copy that declares no id reads planning@local and fails --expect "
              "as a duplicate", d["expect"])

with tempfile.TemporaryDirectory() as root:
    os.makedirs(os.path.join(root, "home"))
    grok_home(root, [])
    rc, out = run(root, "--host", "grok", "--expect", OURS)
    check(rc == 1 and "missing" in out, "an expected id a host does not load is reported missing",
          out)
    claude_home(root, [OURS])
    rc, out = run(root, "--host", "claude", "--expect", OURS, "--expect", "extra@example-tools")
    check(rc == 1 and "extra@example-tools" in out, "every --expect is checked, not the first",
          out)
    rc, out = run(root, "--host", "nonesuch", "--expect", OURS)
    check(rc == 2, "an unknown host is a usage error (exit 2)", out)
    os.remove(os.path.join(root, "bin", "claude"))
    rc, out = run(root, "--host", "claude", "--expect", OURS)
    check(rc == 2 and "claude" in out, "a host CLI that cannot run is exit 2, never a pass", out)

with tempfile.TemporaryDirectory() as root:
    os.makedirs(os.path.join(root, "home"))
    grok_home(root, [("planning", None, "staged-planning"), ("other", "other@example-tools", None)],
              disabled=[("extra", "extra@example-tools", None)],
              untrusted=[("other", "other@example-tools", None)])
    rc, out = run(root, "--host", "grok", "--expect", OURS, "--forbid",
                  "extra@example-tools,other@example-tools")
    check(rc == 0 and OURS in out and "extra@" not in out and "other@" not in out,
          "grok: a copy with no declared id takes its marketplace, and a disabled or an "
          "untrusted plugin is not loaded", out)

# A reader that parsed nothing must not pass a --forbid: input of the wrong shape is
# unreadable (exit 2), never "nothing loaded".
with tempfile.TemporaryDirectory() as root:
    os.makedirs(os.path.join(root, "home"))
    antigravity_home(root, [("planning", OURS), ("planning-copy", OURS)])
    rc, out = run(root, "--host", "antigravity", "--expect", OURS)
    check(rc == 1 and "loads 2 copies" in out,
          "antigravity: a second enabled copy with the same id is caught as a duplicate",
          out)
    antigravity_home(root, [], disabled=[("planning", OURS)])
    rc, out = run(root, "--host", "antigravity", "--expect", OURS)
    check(rc == 1 and "missing" in out,
          "antigravity: a disabled copy is not a loaded install", out)
    write(os.path.join(root, "agy-bad.json"), json.dumps({"not": "a list"}))
    fake_bin(root, "agy", os.path.join(root, "agy-bad.json"))
    rc, out = run(root, "--host", "antigravity", "--expect", OURS)
    check(rc == 2 and "Traceback" not in out,
          "antigravity: a plugin list that is not a list is exit 2, never a pass", out)

with tempfile.TemporaryDirectory() as root:
    out_file = os.path.join(root, "claude-list.json")
    write(out_file, json.dumps({"plugins": [{"id": OURS, "enabled": True}]}))
    fake_bin(root, "claude", out_file)
    rc, out = run(root, "--host", "claude", "--forbid", "planning@example-market")
    check(rc == 2, "a `claude plugin list --json` that is not a list is exit 2, never a pass", out)
    write(os.path.join(root, "home", ".config", "opencode", "opencode.json"), json.dumps(["x"]))
    rc, out = run(root, "--host", "opencode", "--forbid", "planning@example-market")
    check(rc == 2 and "Traceback" not in out,
          "an opencode.json that is not an object is exit 2, not a traceback", out)
    bad = os.path.join(root, "grok-inspect.json")
    write(bad, json.dumps(["not an object"]))
    path = os.path.join(root, "bin", "grok")
    write(path, f'#!/bin/sh\n[ "$1 $2" = "inspect --json" ] && exec cat "{bad}"\nexit 2\n')
    os.chmod(path, 0o755)
    rc, out = run(root, "--host", "grok", "--forbid", "planning@example-market")
    check(rc == 2 and "Traceback" not in out,
          "a `grok inspect --json` that is not an object is exit 2, never a pass", out)

with tempfile.TemporaryDirectory() as root:
    os.makedirs(os.path.join(root, "home"))
    pi_home(root, disabled=[("planning-disabled", OURS)])
    rc, out = run(root, "--host", "pi", "--expect", OURS)
    check(rc == 1 and "missing" in out,
          "pi: a package with disabled resources is not a loaded install", out)
    pi_home(root, [("planning", OURS), ("planning-copy", OURS)])
    rc, out = run(root, "--host", "pi", "--expect", OURS)
    check(rc == 1 and "loads 2 copies" in out
          and os.path.join(root, "pkgs", "planning") in out
          and os.path.join(root, "pkgs", "planning-copy") in out,
          "pi: a second enabled copy with the same id is caught as a duplicate with paths", out)
    pi_home(root, [("planning", OURS)], with_extension=True)
    marker = os.path.join(root, "extension-ran")
    rc, out = run(root, "--host", "pi", "--expect", OURS)
    check(rc == 0 and OURS in out and not os.path.exists(marker),
          "pi: host-status reads settings and identity without executing extension code", out)
    # malformed or wrong-shape settings are unreadable (exit 2), never a pass
    cfg = os.path.join(root, "home", ".pi", "agent", "settings.json")
    write(cfg, "{not json")
    rc, out = run(root, "--host", "pi", "--expect", OURS)
    check(rc == 2 and "Traceback" not in out,
          "pi: malformed settings JSON is exit 2, never a pass", out)
    write(cfg, json.dumps({"packages": "not-a-list"}))
    rc, out = run(root, "--host", "pi", "--expect", OURS)
    check(rc == 2 and "Traceback" not in out,
          "pi: packages that is not a list is exit 2, never a pass", out)
    write(cfg, json.dumps({"packages": ["../missing-package"]}))
    rc, out = run(root, "--host", "pi", "--expect", OURS)
    check(rc == 2 and "Traceback" not in out and "unreadable" in out,
          "pi: an unreadable package path is exit 2, never a pass", out)
    # an OpenCode Git specifier: read from the copy OpenCode keeps in its cache
    spec = "github:o/r#v1.0.0::path:packages/opencode"
    write(os.path.join(root, "home", ".config", "opencode", "opencode.json"), json.dumps({"plugins": [spec]}))
    rc, out = run(root, "--host", "opencode", "--expect", OURS)
    check(rc == 1 and "missing" in out, "opencode: a Git specifier with no copy yet is not loaded", out)
    copy = os.path.join(root, "home", ".cache", "opencode", "npm", "git-r-0a1b", "17000")
    write(os.path.join(copy, "package.json"), json.dumps({"dependencies": {"planning-package": spec}}))
    write(os.path.join(copy, "node_modules", "planning-package", "agent-plugin.json"), json.dumps({"id": OURS}))
    rc, out = run(root, "--host", "opencode", "--expect", OURS)
    check(rc == 0, "opencode: a Git specifier is read from its installed copy", out)
    # a Git source: the clone Pi keeps, whose top manifest points into the repo
    clone = os.path.join(root, "home", ".pi", "agent", "git", "github.com", "o", "r")
    write(os.path.join(clone, "package.json"),
          json.dumps({"name": "r", "pi": {"extensions": ["./packages/pi/src/index.ts"]}}))
    write(os.path.join(clone, "packages", "pi", "agent-plugin.json"), json.dumps({"id": OURS}))
    write(os.path.join(clone, "packages", "pi", "src", "index.ts"), "")
    for source in ("git:github.com/o/r@v1.0.0", "git:github.com/o/r", "https://github.com/o/r.git",
                   "git:git@github.com:o/r@v1.0.0", "ssh://git@github.com/o/r", "git:https://github.com/o/r@main"):
        write(cfg, json.dumps({"packages": [source]}))
        rc, out = run(root, "--host", "pi", "--expect", OURS)
        check(rc == 0, f"pi: {source} is read from its clone", out)
    write(cfg, json.dumps({"packages": ["git:github.com/o/other@v1"]}))
    rc, out = run(root, "--host", "pi", "--expect", OURS)
    check(rc == 1 and "missing" in out, "pi: a Git source with no clone is not loaded", out)
    # missing install in an empty home
    with tempfile.TemporaryDirectory() as empty:
        os.makedirs(os.path.join(empty, "home"))
        rc, out = run(empty, "--host", "pi", "--expect", OURS)
        check(rc == 1 and "missing" in out,
              "pi: a missing install is reported missing (exit 1)", out)

# Pi host-status: project trust, dedupe, autoload semantics, npm validation,
# local extension files, passive identity and malformed/ unreadable inputs.
def pi_package(root, rel, ident=None, name="planning"):
    base = os.path.join(root, rel)
    if ident:
        write(os.path.join(base, "agent-plugin.json"), json.dumps({"id": ident}))
    write(os.path.join(base, "package.json"),
          json.dumps({"name": name, "version": "1.0.0", "pi": {"skills": ["./skills"]}}))
    write(os.path.join(base, "skills", "executing-plans", "SKILL.md"),
          "---\nname: executing-plans\ndescription: test\n---\n")
    return base


with tempfile.TemporaryDirectory() as root:
    home = os.path.join(root, "home")
    agent = os.path.join(home, ".pi", "agent")
    os.makedirs(agent)
    pkg = pi_package(root, "pkgs/planning", OURS)
    rel = os.path.relpath(pkg, agent)
    cfg = os.path.join(agent, "settings.json")
    write(cfg, json.dumps({"packages": [rel]}))

    # same resolved path listed twice is one package, not a duplicate
    write(cfg, json.dumps({"packages": [rel, rel]}))
    rc, out = run(root, "--host", "pi", "--expect", OURS)
    check(rc == 0 and OURS in out and "loads 2 copies" not in out,
          "pi: the same resolved local path listed twice is one loaded package", out)

    # autoload false alone is not a disable switch; empty filters are
    write(cfg, json.dumps({"packages": [{"source": rel, "autoload": False}]}))
    rc, out = run(root, "--host", "pi", "--expect", OURS)
    check(rc == 0 and OURS in out,
          "pi: autoload false alone is still a loaded entry, not a disable switch", out)
    write(cfg, json.dumps({"packages": [{"source": rel, "skills": [], "extensions": []}]}))
    rc, out = run(root, "--host", "pi", "--expect", OURS)
    check(rc == 1 and "missing" in out,
          "pi: explicit empty per-resource filters disable the package", out)

    # trusted project settings load relative to .pi; untrusted settings are ignored
    project = os.path.join(root, "project")
    pi_package(project, "pkgproj", OURS)
    write(os.path.join(project, ".pi", "settings.json"),
          json.dumps({"packages": ["../pkgproj"]}))
    write(cfg, json.dumps({"packages": []}))
    write(os.path.join(agent, "trust.json"), json.dumps({os.path.realpath(project): True}))
    rc, out = run(root, "--host", "pi", "--expect", OURS, cwd=project)
    check(rc == 0 and OURS in out,
          "pi: a trusted project settings package resolves relative to .pi and loads", out)
    write(os.path.join(agent, "trust.json"), json.dumps({os.path.realpath(project): False}))
    rc, out = run(root, "--host", "pi", "--expect", OURS, cwd=project)
    check(rc == 1 and "missing" in out,
          "pi: an explicitly untrusted project settings package is not loaded", out)
    os.remove(os.path.join(agent, "trust.json"))
    write(cfg, json.dumps({"defaultProjectTrust": "never", "packages": []}))
    rc, out = run(root, "--host", "pi", "--expect", OURS, cwd=project)
    check(rc == 1 and "missing" in out,
          "pi: an untrusted project with defaultProjectTrust never is not loaded", out)

    # passive status never executes extension code
    write(cfg, json.dumps({"packages": [rel]}))
    marker = os.path.join(root, "extension-ran")
    write(os.path.join(pkg, "src", "index.ts"),
          "import fs from 'node:fs';\n"
          f"fs.writeFileSync({marker!r}, 'yes');\n")
    manifest = json.loads(open(os.path.join(pkg, "package.json")).read())
    manifest["pi"]["extensions"] = ["./src/index.ts"]
    write(os.path.join(pkg, "package.json"), json.dumps(manifest))
    rc, out = run(root, "--host", "pi", "--expect", OURS)
    check(rc == 0 and OURS in out and not os.path.exists(marker),
          "pi: host-status reads settings and identity without executing extension code", out)

    # local extension file is skipped; path-escaping npm source is refused
    ext_file = os.path.join(root, "local-extension.ts")
    write(ext_file, "export default function () {}\n")
    write(cfg, json.dumps({"packages": [ext_file, rel]}))
    rc, out = run(root, "--host", "pi", "--expect", OURS)
    check(rc == 0 and OURS in out,
          "pi: a local extension file in packages is skipped, not an unreadable package", out)
    write(cfg, json.dumps({"packages": ["npm:../evil"]}))
    rc, out = run(root, "--host", "pi", "--expect", OURS)
    check(rc == 2 and "invalid npm" in out and "Traceback" not in out,
          "pi: an npm source that escapes the npm package directory is refused (exit 2)", out)

    # malformed settings / unreadable package path are exit 2, never a pass
    write(cfg, "{not json")
    rc, out = run(root, "--host", "pi", "--expect", OURS)
    check(rc == 2 and "Traceback" not in out,
          "pi: malformed settings JSON is exit 2, never a pass", out)
    write(cfg, json.dumps({"packages": "not-a-list"}))
    rc, out = run(root, "--host", "pi", "--expect", OURS)
    check(rc == 2 and "Traceback" not in out,
          "pi: packages that is not a list is exit 2, never a pass", out)
    write(cfg, json.dumps({"packages": ["../missing-package"]}))
    rc, out = run(root, "--host", "pi", "--expect", OURS)
    check(rc == 2 and "Traceback" not in out and "unreadable" in out,
          "pi: an unreadable package path is exit 2, never a pass", out)

with tempfile.TemporaryDirectory() as root:
    os.makedirs(os.path.join(root, "home"))
    rc, out = run(root, "--host", "pi", "--expect", OURS)
    check(rc == 1 and "missing" in out,
          "pi: a missing install is reported missing (exit 1)", out)

if FAILURES:
    print(f"\n{len(FAILURES)} failure(s)")
    sys.exit(1)
print("\nall passed")
