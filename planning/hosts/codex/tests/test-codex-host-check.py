#!/usr/bin/env python3
"""The Codex host check, from the Codex build: what the sandbox refuses, and whether hooks run.

  git folder    read-only when a file cannot be made in the repo's git folder, or in the one a
                linked worktree uses, and names each folder that is closed, since Codex opens a
                worktree's own folder only when it is listed too; a folder that is no repo is
                said so, and any other failure of git is given in git's words
  records home  read-only names the folder inside the `writable_roots` advice, as a TOML
                string; a home not made yet is judged by the folder it would be made in, and the
                advice says to make it first; spaces in a path stay as they are
  a closed project  is said first, with both causes: Codex was started elsewhere, or its sandbox
                is read-only
  hooks         the marker seen.sh writes for this session and version; none, another session's,
                one of another version and a damaged one all read as not run
  always        three lines, exit 0, and no file left behind

A folder is made read-only by its mode and judged by a real create, as this user. Nothing here
reads or writes the real home: HOME, XDG_CACHE_HOME and the config are scratch ones.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
FAILS = []


def check(ok, msg):
    print(f"{'ok  ' if ok else 'FAIL'} {msg}")
    if not ok:
        FAILS.append(msg)


if os.geteuid() == 0:
    print("NOT RUN: root ignores a folder's mode, so no folder here would be read-only")
    sys.exit(1)
tmp = tempfile.mkdtemp(prefix="codex-host-check-")
closed = []
try:
    out = os.path.join(tmp, "out")
    subprocess.run([sys.executable, os.path.join(REPO, "build", "build.py"), "--host", "codex",
                    "--no-lock-check", "--out", out], cwd=REPO, check=True, capture_output=True)
    with open(os.path.join(REPO, "VERSION")) as fh:
        version = fh.read().strip()
    home, cache = os.path.join(tmp, "home"), os.path.join(tmp, "cache")
    os.makedirs(home)
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(HOME=home, XDG_CACHE_HOME=cache, XDG_CONFIG_HOME=os.path.join(home, ".config"), PLUGIN_ROOT=out)
    env.pop("STAGED_PLANNING_CONFIG", None)
    SID, OTHER = "0199aaaa-0000-7000-8000-000000000001", "0199aaaa-0000-7000-8000-000000000002"
    env["CODEX_THREAD_ID"] = SID

    def lines(project, **more):
        r = subprocess.run([sys.executable, os.path.join(out, "scripts", "host-check.py"), "--project", project],
                           capture_output=True, text=True, env={**env, **more}, cwd=tmp)
        got = r.stdout.splitlines()
        check(r.returncode == 0 and len(got) == 3 and not r.stderr and got[0].startswith("git folder: ")
              and got[1].startswith("records home: ") and got[2].startswith("hooks: "),
              f"three lines and exit 0 ({r.returncode}, {got}, {r.stderr[-300:]!r})")
        return (got + ["", "", ""])[:3]

    def shut(path):
        os.chmod(path, 0o555)
        closed.append(path)

    def files(path):
        return sorted(os.path.join(d, n) for d, _, ns in os.walk(path) for n in ns)

    name = lambda path: json.dumps(path, ensure_ascii=False)
    git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a],
                                    check=True, capture_output=True, env=env)
    repo = os.path.join(tmp, "repo")
    git("init", "-q", "--template=", repo)
    git("-C", repo, "commit", "-q", "--allow-empty", "-m", "base")
    tree = os.path.join(tmp, "tree")
    git("-C", repo, "worktree", "add", "-q", "-b", "tree", tree)
    before = files(repo)
    g, r, h = lines(repo)
    check(g == "git folder: writable" and r == "records home: writable", f"an open repo: both writable ({g} | {r})")
    check(files(repo) == before and not os.path.exists(os.path.join(out, "lib", "__pycache__")),
          "and no file is left behind, in the repo or in the plugin")
    check(f"no plugin hook has run for {version}" in h and "/hooks" in h, f"no marker: no hook has run ({h})")
    plain = os.path.join(tmp, "plain")
    os.makedirs(plain)
    check(lines(plain)[0].startswith("git folder: none"), "a folder in no repository is said so")
    broken = os.path.join(tmp, "broken")
    os.makedirs(broken)
    with open(os.path.join(broken, ".git"), "w") as fh:
        fh.write("not a git file\n")
    g = lines(broken)[0]
    check(g.startswith("git folder: not checked") and "invalid gitfile" in g, f"another failure of git is told in its words ({g})")

    common, own = os.path.realpath(os.path.join(repo, ".git")), os.path.realpath(os.path.join(repo, ".git", "worktrees", "tree"))
    shut(own)
    g = lines(tree)[0]
    check(g.startswith("git folder: read-only") and "approval" in g and f"add {json.dumps(own)} to" in g,
          f"a linked worktree whose git folder is closed ({g})")
    check(lines(repo)[0] == "git folder: writable", "which does not close the main one")
    shut(os.path.join(repo, ".git"))
    g = lines(repo)[0]
    check(g.startswith("git folder: read-only") and "commits, run state and proofs" in g
          and f"add {json.dumps(common)} to" in g and "writable_roots" in g, f"a closed .git is named ({g})")
    g = lines(tree)[0]
    check(json.dumps(common) in g and json.dumps(own) in g, f"a worktree names both, its own and the shared one ({g})")
    sub = os.path.join(tmp, "sub")
    git("init", "-q", "--template=", "--separate-git-dir", os.path.join(tmp, "elsewhere"), sub)
    shut(os.path.join(tmp, "elsewhere"))
    g = lines(sub)[0]
    check(json.dumps(os.path.realpath(os.path.join(tmp, "elsewhere"))) in g, f"a git folder kept elsewhere is named, not <repo>/.git ({g})")

    notes = os.path.join(tmp, 'a "notes"  \u00a0two')
    records = os.path.join(notes, "records")
    os.makedirs(records)
    resolver, config = os.path.join(tmp, "resolver.py"), os.path.join(tmp, "config.yaml")
    with open(config, "w") as fh:
        json.dump({"records_resolver": [sys.executable, resolver]}, fh)

    def resolves_to(text, code=0):
        with open(resolver, "w") as fh:
            fh.write(f"import sys\nprint({text!r})\nsys.exit({code})\n")
        return lines(repo, STAGED_PLANNING_CONFIG=config)[1]
    check(resolves_to(records) == "records home: writable", "a records home elsewhere, open")
    shut(records)
    r = resolves_to(records)
    check(r.startswith("records home: read-only") and f"add {name(records)} to" in r
          and "writable_roots" in r and "config.toml" in r, f"a closed one is named in the advice ({r})")
    shut(notes)
    r = resolves_to(os.path.join(notes, "new", "home"))
    check(r.startswith("records home: read-only") and f'create {name(os.path.join(notes, "new", "home"))}' in r,
          f"one not made yet is to be made first: Codex skips a root that is not there ({r})")
    r = resolves_to("nothing", 1)
    check(r.startswith("records home: not found"), f"a resolver that fails is said so ({r})")

    shut(plain)
    g, r, _ = lines(plain)
    check("so is the project" in r and "start Codex in" in r and name(plain) in r and "workspace-write" in r
          and "this sandbox is read-only" not in r, f"a closed project: started elsewhere, or a read-only sandbox ({r})")
    far = os.path.join(tmp, "far")
    os.makedirs(far)
    with open(resolver, "w") as fh:
        fh.write(f"print({far!r})\n")
    alone = os.path.join(tmp, "alone")
    git("init", "-q", "--template=", alone)
    shut(alone)
    g, r, _ = lines(alone, STAGED_PLANNING_CONFIG=config)
    check(r == "records home: writable" and "the project is not" in g and f"start Codex in {name(alone)}" in g,
          f"a closed project with an open git folder is not passed over ({g})")
    shut(far)
    r = lines(alone, STAGED_PLANNING_CONFIG=config)[1]
    check(f"add {name(far)} to" in r and "start Codex in" not in r,
          f"a records home elsewhere is named also when the project is closed ({r})")
    g, r, _ = lines(os.path.join(tmp, "no-such-folder"))
    check(g.startswith("git folder: not checked") and r.startswith("records home: not checked") and "no-such-folder" in r,
          f"a project folder that is not there is said so ({g} | {r})")
    moved = os.path.join(tmp, "moved")
    git("init", "-q", "--template=", moved)
    git("-C", moved, "commit", "-q", "--allow-empty", "-m", "base")
    git("-C", moved, "worktree", "add", "-q", "-b", "left", os.path.join(tmp, "left"))
    os.rename(moved, moved + "-away")
    g = lines(os.path.join(tmp, "left"))[0]
    # git's own words follow: 2.43 names the main repo that is gone, a later one this worktree.
    check(g.startswith("git folder: not checked") and re.search(r"/(moved|left)/\.git", g), f"a worktree whose main repo moved is not called no repo ({g})")
    os.makedirs(os.path.join(tmp, "free"))
    g = lines(os.path.join(tmp, "free"), GIT_DIR=os.path.join(moved + "-away", ".git"))[0]
    check(g.startswith("git folder: none"), f"GIT_DIR in the environment does not name another repo ({g})")

    marker = os.path.join(cache, "staged-planning", "codex-hooks-seen", SID)
    with open(os.path.join(out, "hooks", "hooks.json")) as fh:
        entries = [h["command"] for m in json.load(fh)["hooks"].get("SessionStart", [])
                   if m.get("matcher") in (None, "", "*") for h in m["hooks"]]
    check(len(entries) == 1 and "seen.sh" in entries[0], f"seen.sh runs on SessionStart for every source ({entries})")

    start = lambda sid: json.dumps({"hook_event_name": "SessionStart", "source": "startup", "session_id": sid})

    def seen(raw=start(SID), **more):
        r = subprocess.run(["bash", "-c", entries[0] if entries else "false"], input=raw, capture_output=True, text=True,
                           env={**env, **more}, cwd=tmp)
        return r.returncode, r.stdout, r.stderr
    seen(start(OTHER))
    check("no plugin hook has run" in lines(repo)[2], "another session's mark, of this version, says nothing of this one")
    check(seen() == (0, "", ""), "the hook prints nothing into the session and exits 0")
    check(lines(repo, CODEX_THREAD_ID=OTHER)[2].startswith("hooks: ran"), "two sessions each keep their own mark")
    h = lines(repo, CODEX_THREAD_ID="")[2]
    check(h.startswith("hooks: not checked"), f"outside a Codex session it is not checked ({h})")
    h = lines(repo)[2]
    check(h.startswith(f"hooks: ran for {version} at 20"), f"then the check names the version and the time ({h})")
    for text, what in ((json.dumps({"version": "0.0.1", "at": "2026-01-01T00:00:00Z"}), "of another version"),
                       ("{", "that is damaged"), ('["x"]', "of another shape"), (json.dumps({"version": version, "at": 3}), "with no time")):
        os.makedirs(os.path.dirname(marker), exist_ok=True)
        with open(marker, "w") as fh:
            fh.write(text)
        check("no plugin hook has run" in lines(repo)[2], f"a marker {what} reads as not run")
    seen()
    marks = os.path.dirname(marker)
    old = os.path.join(marks, OTHER)
    os.utime(old, (1, 1))
    with open(os.path.join(marks, "keep"), "w") as fh:
        fh.write("not a mark")
    os.utime(os.path.join(marks, "keep"), (1, 1))
    for raw in ("not json", "[]", start("../../escape"), start(3), start(None)):
        check(seen(raw) == (0, "", ""), f"a payload with no session id is left alone ({raw[:60]})")
    seen()
    check(sorted(os.listdir(marks)) == [SID, "keep"], f"old marks go, and nothing else does ({sorted(os.listdir(marks))})")
    blocked = os.path.join(tmp, "blocked")
    os.makedirs(blocked)
    shut(blocked)
    check(seen(XDG_CACHE_HOME=blocked) == (0, "", ""), "a cache it cannot write does not fail the session")
    fallback = {k: v for k, v in env.items() if k != "XDG_CACHE_HOME"}
    subprocess.run(["bash", "-c", entries[0] if entries else "false"], input=start(SID), text=True, env=fallback, capture_output=True)
    check(os.path.isfile(os.path.join(home, ".cache", "staged-planning", "codex-hooks-seen", SID)),
          "with no XDG_CACHE_HOME the marker is under ~/.cache")
finally:
    for path in reversed(closed):
        os.chmod(path, 0o755)
    shutil.rmtree(tmp)

print(f"\n{'FAIL' if FAILS else 'OK'}: {len(FAILS)} failure(s)")
sys.exit(1 if FAILS else 0)
