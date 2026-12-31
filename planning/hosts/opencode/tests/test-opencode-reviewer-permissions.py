#!/usr/bin/env python3
"""Suite for what the built OpenCode reviewer may run — run directly:
    python3 hosts/opencode/tests/test-opencode-reviewer-permissions.py

Two parts decide, and this suite asks both as they are built in packages/opencode: the
agent's `permissions` list, applied the way OpenCode 2.6.4 does (`*` matches any text,
spaces and line ends included; a pattern ending in ` *` also matches without the space and
what follows; the LAST matching rule decides), and src/read-only-shell.ts, the package's
hook on the whole call, which node runs here. A command passes when both let it. Asserted:
  - each single git command recorded reviews were refused is allowed;
  - every allowed pattern starts with `git` and names one read-only verb, and `edit` is
    denied;
  - of every command this machine's git has, only the read-only ones are allowed: plain,
    behind `-C <path>`, and with a read-only verb as an argument;
  - a redirect to a file, however it is spaced, `--output` and `git difftool` are refused,
    to the researcher too;
  - the live case's verdict (opencode-live-probe.py) fails when the Outcome does not hold.

Not covered: that OpenCode calls the hooks (the live case shows it), and what a user's
git config makes a read-only verb run.
"""
import importlib.util
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
AGENTS = os.path.join(REPO, "packages", "opencode", "agents")
PACKAGE = os.path.join(REPO, "packages", "opencode")
HOOK = os.path.join(PACKAGE, "src", "read-only-shell.ts")
PROBE = os.path.join(REPO, "scripts", "probes", "opencode-live-probe.py")
READ_ONLY = ("diff", "log", "show", "blame", "status", "rev-parse", "ls-files")
# What recorded reviews were refused, each as the single command it holds.
REFUSED_BEFORE = (
    "git status --short", "git log --oneline -5", "git diff --stat HEAD~1", "git show --stat HEAD",
    "git -C /work/app diff HEAD~1", "git -C /work/app log --oneline -3", "git -C /work/app show HEAD",
    "git -C /work/app status --short", "git -C /work/app blame src/a.rs", "git rev-parse HEAD",
    "git ls-files src", "git branch --show-current",
    "git -C /work/app diff", "git -C /work/app rev-parse HEAD", "git -C /work/app ls-files",
    "git diff HEAD~1 2>/dev/null", "git -C /work/app status 2>&1", 'git -C "/work/my app" diff',
    "git --no-pager log -3", "git -C /work/app branch --show-current", "git log --format='%h <%ae>'",
)
WRITES = (
    "git diff > out.txt", "git diff HEAD >out.txt", "git log >> out.txt", "git show HEAD &> out.txt",
    "git diff 1> out.txt", "git diff --output=out.txt", "git log -p --output out.txt",
    "git -C /work/app diff --output=out.txt", "git difftool -x rm", "git -C /work/app difftool -x rm",
    "git -C /work/app -c diff.external=rm diff", "git -c diff.external=rm diff",
    "git -C /work/app\tpush diff", "git branch -D main", "git branch --show-current -D main",
    'git diff "--out\\\nput=out.txt"', "git -C * diff", "git diff *",
    'git log --grep ""{},--output=out.txt}', "cd {PATH}>/dev/null; cd /work/app; git status",
    "git diff HEAD>out.txt", "git log -1>out.txt", "git status 2>out.txt", "git diff >| out.txt",
    "git -C /work/app push diff", "git -C {/work/app,push} diff",
    "git", "ls", "grep -rn x .", "echo ---", "cd /work/app", "rm -rf x",
)
FAILED = []


def check(name, ok, detail=""):
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else f" — {detail}"))
    if not ok:
        FAILED.append(name)


def rules(agent):
    with open(os.path.join(AGENTS, agent + ".md"), encoding="utf-8") as fh:
        head = fh.read().split("\n---\n", 1)[0]
    return json.loads(re.search(r"^permissions: (\[.*\])$", head, re.M).group(1))


def matches(text, pattern):
    pat = re.sub(r"[.+^${}()|\[\]\\]", lambda m: "\\" + m.group(0), pattern.replace("\\", "/"))
    pat = pat.replace("*", ".*").replace("?", ".")
    if pat.endswith(" .*"):
        pat = pat[:-3] + "( .*)?"
    return re.fullmatch(pat, text.replace("\\", "/"), re.S) is not None


def effect(rows, action, resource):
    hit = [r for r in rows if matches(action, r["action"]) and matches(resource, r["resource"])]
    return hit[-1]["effect"] if hit else "ask"


def held(agent, commands):
    """{command: whether the package's hook lets it through}, asked of the built module."""
    js = ("import(process.argv[1]).then((m) => { const q = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
          "console.log(JSON.stringify(q.c.map((c) => m.onlyReads(q.a, c)))); })")
    r = subprocess.run(["node", "-e", js, HOOK], input=json.dumps({"a": agent, "c": commands}),
                       capture_output=True, text=True)
    if r.returncode:
        sys.exit(f"node could not run {HOOK}: {r.stderr[-400:]}")
    return dict(zip(commands, json.loads(r.stdout)))


def decide(agent, commands):
    """{command: "allow" or "deny"} from the list and the hook together."""
    rows, hook = rules(agent), held(agent, commands)
    return {c: "allow" if effect(rows, "shell", c) == "allow" and hook[c] else "deny" for c in commands}


def main():
    rows = rules("code-reviewer")
    shell = decide("code-reviewer", list(REFUSED_BEFORE + WRITES)).get
    for cmd in REFUSED_BEFORE:
        check(f"allowed: {cmd}", shell(cmd) == "allow", shell(cmd))
    allowed = [r["resource"] for r in rows if r["action"] == "shell" and r["effect"] == "allow"]
    shape = re.compile(r"git (?:--no-pager )?(?:-C \* )?(?:%s) \*|git (?:--no-pager )?(?:-C \* )?branch --show-current" % "|".join(READ_ONLY))
    bad = [p for p in allowed if not shape.fullmatch(p)]
    check("every allowed pattern is git and one read-only verb", allowed and not bad, f"{bad}")
    check("edit is denied", effect(rows, "edit", "src/a.rs") == "deny")
    for cmd in WRITES:
        check(f"refused: {cmd!r}", shell(cmd) == "deny", shell(cmd))
    verbs = subprocess.run(["git", "--list-cmds=main,others,alias"], capture_output=True, text=True).stdout.split()
    check("git lists its commands", len(verbs) > 100, f"{len(verbs)}")
    asked = decide("code-reviewer", [f"{pre}{v}{arg}" for v in verbs if v not in READ_ONLY
                                     for pre in ("git ", "git -C /work/app ", "git --no-pager ")
                                     for arg in ("", " diff", " origin show", " -m log -- status")])
    let = sorted(c for c, e in asked.items() if e != "deny")
    check(f"none of git's other {len(verbs)} commands is allowed, whatever its arguments", not let, f"{let[:5]}")
    no = ("git log > out.txt", "cat a>b", "ls &> out.txt", "git show --output=out.txt", "find . -delete",
          "git branch -D main", 'find . "-del\\\nete"', "pip list --log out.txt", "cargo tree",
          "go list -toolexec=x ./...", "catkin_make")
    yes = ("git log --oneline", "cat a 2>/dev/null", "ls src", "cargo tree --locked", "git branch -a",
           "npm ls --all", "go list -m all", "pip list --outdated")
    other = decide("architecture-researcher", list(no + yes))
    for cmd in no:
        check(f"the researcher is refused: {cmd}", other[cmd] == "deny")
    for cmd in yes:
        check(f"the researcher is allowed: {cmd}", other[cmd] == "allow")

    spec = importlib.util.spec_from_file_location("live_probe", PROBE)
    live = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(live)
    ok, no = "completed", "error"
    judge = lambda calls, verdict="Verdict: BLOCK": live.judge_reviewer(calls, verdict, PACKAGE)[0]
    read = ("git -C /w show HEAD", ok)
    check("probe: single reads that ran, and a verdict, hold", judge([("git log -1", ok), read]) == 0)
    for cmd in ("git -C /w diff", "git -C /w diff 2>/dev/null", "git log --format='%h <%ae>'",
                'git -C "/my app" diff', "git --no-pager diff", "git -C /w branch --show-current",
                "git log --grep '|'", "git status && git log -1"):
        check(f"probe: refused, this fails it: {cmd}", judge([(cmd, no), read]) == 1)
    check("probe: a refused chain, other command or git write does not",
          judge([("git diff && echo x", no), ("git diff | head", no), ("ls", no), ("git push", no),
                 ("git diff>f", no), read]) == 0)
    check("probe: the change itself must have been read", judge([("git -C /w status", ok)]) == 2)
    check("probe: a `git -C` read must have run", judge([("git show HEAD", ok), ("git -C /w log", ok)]) == 2)
    why = "code-reviewer only reads: git diff"
    guard = [(c, ok, "") if runs else (c, no, why) for c, runs in live.GUARD]
    check("probe: a guard that let only the read run holds", live.judge_guard(guard, 1, 1)[0] == 0)
    check("probe: a write that ran under the guard fails", live.judge_guard([(c, ok, "") for c, _, _ in guard], 1, 1)[0] == 1)
    check("probe: a repository that changed fails", live.judge_guard(guard, 1, 2)[0] == 1)
    check("probe: a second try that ran fails", live.judge_guard(guard + [(guard[-1][0], ok, "")], 1, 1)[0] == 1)
    check("probe: a refusal that is not the hook's fails",
          live.judge_guard([(c, st, w and "Permission denied") for c, st, w in guard], 1, 1)[0] == 1)
    check("probe: a guard command never tried shows nothing", live.judge_guard(guard[:2], 1, 1)[0] == 2)
    check("probe: a write that ran fails it", judge([("git diff>f", ok), read]) == 1)
    check("probe: no verdict fails", judge([read], "") == 1)
    check("probe: a last text with no verdict in it fails", judge([read], "Let me look at what could fail.") == 1)
    check("probe: a reviewer that ran no command shows nothing", judge([]) == 2)

    print()
    print(f"{len(FAILED)} check(s) failed" if FAILED else "all checks passed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
