#!/usr/bin/env python3
"""The Grok qualify.py and its host-install-check.py branch, against a fake grok
(no network, no model, no login).

  run      a synthetic plugin plus a second one pass every case
  mutants  each misbehaviour of the fake fails the case named for it, and the run: a skill
           left out of or added to the list, the commands left out, the agents left out,
           no hooks, a failed install, a write into the owner's Grok config, no JSON
  linger   a background child the fake leaves is killed when its call ends
  inputs   exit 2 for: a scratch home that is the owner's, a dir that is not a built Grok
           plugin, a folder whose name is not the plugin name, evidence inside a plugin
           dir or the git checkout holding one
  check    host-install-check.py --host grok runs the fake over the real build in a
           scratch home it deletes
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
QUALIFY = HERE.parent / "qualify.py"
FAKE = HERE / "fake_grok.py"
REPO = HERE.parents[3]
CHECK = REPO / "scripts/host-install-check.py"
FAILS = []


def check(ok, msg):
    print(f"{'ok  ' if ok else 'FAIL'} {msg}")
    if not ok:
        FAILS.append(msg)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def plugin(root, skills, agents=(), commands=(), hooks=True):
    write(root / ".grok-plugin/plugin.json", json.dumps({"name": root.name}) + "\n")
    for s in skills:
        write(root / f"skills/{s}/SKILL.md", f"---\nname: {s}\ndescription: x\n---\n")
    for a in agents:
        write(root / f"agents/{a}.md", f"---\nname: {a}\ndescription: x\n---\n")
    for c in commands:
        write(root / f"commands/{c}.md", "---\ndescription: x\n---\n")
    if hooks:
        write(root / "hooks/hooks.json", '{"hooks": {}}\n')
    return root


def fake_bin(root, mode, owner, linger="", setsid=False):
    """qualify.py passes no FAKE_* through, so the mode is baked into the wrapper."""
    path = root / f"bin-{mode}{linger}{'-s' if setsid else ''}/grok"
    write(path, f"#!/bin/sh\nFAKE_MODE={mode} FAKE_OWNER={owner} FAKE_LINGER={linger} "
                f"FAKE_SETSID={'1' if setsid else '0'} "
                f"exec {sys.executable} {FAKE} \"$@\"\n")
    path.chmod(0o755)
    return path


def env_without_grok_home():
    e = dict(os.environ)
    e.pop("GROK_HOME", None)
    return e


def qualify(work, tag, plugins, mode="ok", extra=(), linger="", setsid=False):
    owner = work / "owner"
    owner.mkdir(exist_ok=True)
    args = [sys.executable, str(QUALIFY), "--run", "--home", str(work / f"h-{tag}"),
            "--workdir", str(work / f"w-{tag}"), "--owner-home", str(owner),
            "--bin", str(fake_bin(work, mode, owner, linger, setsid))]
    for d, n in plugins:
        args += ["--plugin", str(d), n]
    return subprocess.run(args + list(extra), capture_output=True, text=True, timeout=120,
                          env=env_without_grok_home())


def main():
    with tempfile.TemporaryDirectory() as t:
        work = Path(t)
        p1 = plugin(work / "a" / "planning", ["backlog", "brainstorming"], ["code-reviewer"],
                    ["statusline"])
        p2 = plugin(work / "b" / "other", ["other-skill"], ["helper"], hooks=False)
        pl = [(p1, "planning"), (p2, "other")]

        print("run")
        got = qualify(work, "ok", pl, extra=["--evidence", str(work / "ev")])
        check(got.returncode == 0, f"two plugins pass every case (rc={got.returncode})\n{got.stdout}{got.stderr}")
        res = json.loads((work / "ev/results.json").read_text()) if (work / "ev/results.json").is_file() else {}
        check(sorted(c["case"] for c in res.get("cases", [])) == sorted(
            ["install", "skill-discovery", "command-discovery", "agent-discovery", "hooks",
             "owner-home-untouched"]) and (work / "ev/inspect.json").is_file(),
              f"the evidence holds every case and the inspect list ({res.get('cases')})")
        check(not list((work / "h-ok").rglob("auth.json")), "no login file is in the scratch home")

        print("mutants")
        for mode, case, why in (("miss", "skill-discovery", "emitted, not listed: "),
                                ("extra", "skill-discovery", "listed, not emitted: not-emitted"),
                                ("nocmd", "command-discovery", "statusline"),
                                ("noagent", "agent-discovery", "planning:code-reviewer"),
                                ("nohooks", "hooks", "hooks/hooks.json is not listed"),
                                ("failinstall", "install", "exit 1"),
                                ("owner", "owner-home-untouched", "changed"),
                                ("badjson", "skill-discovery", "gave no JSON")):
            got = qualify(work, mode, pl, mode)
            line = next((l for l in got.stdout.splitlines() if l.startswith(f"FAIL {case}")), "")
            check(got.returncode == 1 and why in line,
                  f"{mode}: fails {case} naming '{why}' (rc={got.returncode}) {line!r}")
        noag = plugin(work / "c" / "noag", ["backlog"])
        got = qualify(work, "noag", [(noag, "noag")])
        line = next((l for l in got.stdout.splitlines() if l.startswith("FAIL agent-discovery")), "")
        check(got.returncode == 1 and "nothing to compare" in line,
              f"a build with no agents fails agent-discovery, nothing to compare {line!r}")

        print("linger")
        tag = f"g{os.getpid()}"
        qualify(work, "linger", pl, linger=tag)
        got = subprocess.run(["pgrep", "-f", f"LINGER-{tag}"], capture_output=True, text=True)
        check(got.stdout.strip() == "",
              f"a background child the host leaves is killed when its call ends: {got.stdout.split()}")
        subprocess.run(["pkill", "-f", f"LINGER-{tag}"])
        tag = f"gs{os.getpid()}"
        qualify(work, "lingers", pl, linger=tag, setsid=True)
        got = subprocess.run(["pgrep", "-f", f"LINGER-{tag}"], capture_output=True, text=True)
        check(got.stdout.strip() == "",
              f"a child that left the call's session, under the scratch GROK_HOME, is killed: {got.stdout.split()}")
        subprocess.run(["pkill", "-f", f"LINGER-{tag}"])

        print("inputs")
        owner = work / "owner"
        got = subprocess.run([sys.executable, str(QUALIFY), "--run", "--home", str(owner),
                              "--workdir", str(work / "wx"), "--owner-home", str(owner),
                              "--plugin", str(p1), "planning",
                              "--bin", str(fake_bin(work, "ok", owner))],
                             capture_output=True, text=True, timeout=60)
        check(got.returncode == 2, f"the owner's own home exits 2 (rc={got.returncode})")
        bare = work / "bare"
        bare.mkdir()
        got = qualify(work, "bare", [(bare, "bare")])
        check(got.returncode == 2, f"a dir that is not a built Grok plugin exits 2 (rc={got.returncode})")
        got = qualify(work, "name", [(p1, "other-name")])
        check(got.returncode == 2 and "names a local install after its folder" in got.stderr,
              f"a folder not named as the plugin exits 2 (rc={got.returncode}) {got.stderr.strip()!r}")
        got = qualify(work, "ev2", pl, extra=["--evidence", str(p1 / "evidence")])
        check(got.returncode == 2, f"evidence inside a plugin dir exits 2 (rc={got.returncode})")
        repo = work / "checkout"
        sub = plugin(repo / "ports" / "planning", ["backlog"], ["code-reviewer"])
        subprocess.run(["git", "init", "-q", "--template=", str(repo)], check=True)
        got = qualify(work, "evco", [(sub, "planning")], extra=["--evidence", str(repo / "docs" / "ev")])
        check(got.returncode == 2, f"evidence inside the git checkout holding a plugin exits 2 (rc={got.returncode})")

        print("check")
        tmp = work / "tmp"
        tmp.mkdir()
        env = dict(env_without_grok_home(), TMPDIR=str(tmp))
        got = subprocess.run([sys.executable, str(CHECK), "--host", "grok", "--isolated",
                              "--bin", str(fake_bin(work, "ok", owner))],
                             capture_output=True, text=True, env=env, timeout=300)
        check(got.returncode == 0, f"host-install-check --host grok passes the real build against the fake "
                                   f"(rc={got.returncode})\n{got.stdout[-800:]}{got.stderr[-400:]}")
        check(not any(tmp.iterdir()), "host-install-check deletes its scratch home")
    if FAILS:
        print(f"{len(FAILS)} failure(s)")
        return 1
    print("all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
