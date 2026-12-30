#!/usr/bin/env python3
"""Fixture suite for `handoff-envelope.py checkpoint` — run directly (CI convention):
    python3 core/skills/executing-plans/tests/test-handoff-checkpoint.py

Why this exists: on 2026-12-19 a session wrote its RESUME HERE block by hand, mid-file,
while an older block stayed last in the plan; the successor's `verify` reads the last
block, so it refused the handoff `id-mismatch`. `checkpoint` is the one writer of the
block. This suite holds it to the reader's rules: after it runs, the plan's last block is
the one it wrote, naming the handoff id, the root's realpath and the root's branch, one
field per line; every older block heading is demoted to `**Earlier RESUME HERE (`; a
fenced example is left alone; `verify` agrees; a second run changes nothing; and a call
that would write a block the successor refuses (a done task, a master plan, notes that
smuggle a field) writes nothing.

Stdlib only.
"""
import atexit
import importlib.util
import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

# What this suite makes, and what the programs it starts leave in the temporary folder,
# goes in one folder that is removed at exit.
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp()
atexit.register(shutil.rmtree, tempfile.tempdir, ignore_errors=True)

HERE = os.path.dirname(os.path.abspath(__file__))
# --scripts DIR runs the same cases against another scripts folder, such as a host's built
# package (packages/opencode/skills/executing-plans/scripts).
_SCRIPTS = os.path.join(os.path.dirname(HERE), "scripts")
for _i, _a in enumerate(sys.argv[1:], 1):
    if _a == "--scripts" and _i + 1 < len(sys.argv):
        _SCRIPTS = sys.argv[_i + 1]
    elif _a.startswith("--script"):
        # --scripts last, --scripts=DIR or a misspelling must never fall back to core's
        # folder: the gate that names a built package would pass without testing it.
        sys.exit(f"usage: {os.path.basename(__file__)} [--roundtrip] [--scripts DIR] "
                 f"(got {_a!r} with no folder after it)")
SCRIPT = os.path.join(os.path.abspath(_SCRIPTS), "handoff-envelope.py")
print(f"scripts: {os.path.dirname(SCRIPT)}")
ENV_VAR = "PLANNING_SUPERVISOR_ID_CMD"
SID = "sup-session_01"
HID = "h-" + "c" * 20
OLD_MID = "h-" + "a" * 20
OLD_LAST = "h-" + "b" * 20
FAILURES = []


def check(cond, msg):
    print(f"  {'ok' if cond else 'FAIL'}: {msg}")
    if not cond:
        FAILURES.append(msg)


def load():
    sys.path.insert(0, os.path.dirname(SCRIPT))
    spec = importlib.util.spec_from_file_location("handoff_envelope", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def env_for(sid=None, versions=None):
    env = {k: v for k, v in os.environ.items()
           if k not in (ENV_VAR, "PLANNING_HANDOFF_VERSIONS")}
    if sid is not None:
        env[ENV_VAR] = shlex.join([sys.executable, "-c", f"print({sid!r})"])
    if versions is not None:
        env["PLANNING_HANDOFF_VERSIONS"] = versions
    return env


def run(args, cwd, stdin="", sid=None, versions=None):
    r = subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True,
                       input=stdin, cwd=cwd, env=env_for(sid, versions), timeout=60)
    return r.returncode, r.stdout.strip(), r.stderr.strip()


def git_repo(parent, name, branch):
    d = pathlib.Path(parent) / name
    d.mkdir()
    subprocess.run(["git", "init", "-q", str(d)], check=True)
    subprocess.run(["git", "-C", str(d), "checkout", "-q", "-b", branch], check=True)
    return str(d)


PLAN = """# Project Plan: Fixture
Date: 2026-12-19

## Research Summary
An example block, quoted in a fence, is never a block:

```
**RESUME HERE (2026-01-01):**
handoff_id: h-0123456789abcdef0123
```

## Stage 1: Work
### Task 1.1: First
- **Status:** [x]
- **Test:** `true`

### Task 1.2: Second
- **Status:** [ ]
- **Test:** `true`

**Stage 1 handoff:** written by hand, mid-file, as on 2026-12-19
**RESUME HERE (2026-12-19):**
handoff_id: {mid}
cwd: {root}
branch: feat

## Stage 2: More
### Task 2.1: Third
- **Status:** [ ]
- **Test:** `true`

**RESUME HERE (2026-12-18):**
handoff_id: {last}
cwd: /somewhere/else
branch: old
"""

MASTER = """# Master Plan: Fixture
Date: 2026-12-19

## Sub-plans

### Sub-plan 1: One
- **Status:** [ ]
- **Plan:** ./sub-01-plan.md
- **Depends on:** none
- **Blocks:** none

**Gate:**
- [ ] `true`
"""


TWO_MASTER = """# Master Plan: Boundary
Date: 2026-12-19

## Sub-plans

### Sub-plan 1: One
- **Status:** [x]
- **Plan:** ./sub-01-plan.md
- **Depends on:** none
- **Blocks:** Sub-plan 2

**Gate:**
- [x] `true`

### Sub-plan 2: Two
- **Status:** [ ]
- **Plan:** ./sub-02-plan.md
- **Depends on:** Sub-plan 1
- **Blocks:** none

**Gate:**
- [ ] `true`
"""

DONE_SUB = """# Project Plan: One
Date: 2026-12-19
Master: ./master-plan.md

## Stage 1: Work
### Task 1.1: First
- **Status:** [x]
- **Test:** `true`

### Stage 1 Gate
- [x] `true`

**Completed:** 2026-12-19 — commits: abc1234
"""

OPEN_SUB = (DONE_SUB.replace("# Project Plan: One", "# Project Plan: Two").replace("[x]", "[ ]")
            .replace("\n**Completed:** 2026-12-19 — commits: abc1234\n", ""))

def headings(text):
    """(live, demoted, fenced) counts of block headings at column 0."""
    live = demoted = fenced_n = 0
    fenced = False
    for line in text.splitlines():
        if re.match(r"^\s{0,3}(```|~~~)", line):
            fenced = not fenced
            continue
        if line.startswith("**RESUME HERE ("):
            if fenced:
                fenced_n += 1
            else:
                live += 1
        elif line.startswith("**Earlier RESUME HERE (") and not fenced:
            demoted += 1
    return live, demoted, fenced_n


def checkpoint_args(root, plan, locator="Task 1.2", hid=HID):
    return ["checkpoint", "--root", root, "--handoff-id", hid, "--plan", plan,
            "--reason", "reason: requested — the owner asked for a fresh session",
            "--next", locator, "--title", "Second", "--notes", "-"]


def main_cases(mod):
    tmp = tempfile.mkdtemp()
    root = git_repo(tmp, "repo", "feat")
    records = pathlib.Path(tmp) / "records"
    records.mkdir()
    plan = records / "plan.md"
    plan.write_text(PLAN.format(mid=OLD_MID, last=OLD_LAST, root=root))
    notes = "`dispatch: 0 of 2`  `review: none`  `residuals: none`\n**Decisions in force:** DEC-1\n"

    print("checkpoint writes the last block and demotes older ones")
    rc, out, err = run(checkpoint_args(root, str(plan)), cwd=root, stdin=notes)
    check(rc == 0, f"checkpoint exits 0 (rc={rc}, out={out!r}, err={err!r})")
    text = plan.read_text()
    live, demoted, fenced_n = headings(text)
    check(live == 1, f"exactly one live block heading (found {live})")
    check(demoted == 2, f"both older headings demoted to **Earlier RESUME HERE ( (found {demoted})")
    check(fenced_n == 1, "the fenced example is left as it was")
    lines = mod.last_block(text)
    check(lines is not None and mod.block_field(lines, "handoff_id") == HID,
          "the last block names the new handoff id")
    tail = text.rstrip("\n").splitlines()[-len(lines):] if lines else []
    check(lines is not None and tail == lines and lines[0].startswith("**RESUME HERE ("),
          "the block is the end of the file, not inserted mid-file")
    want = {"handoff_id": HID, "cwd": os.path.realpath(root), "branch": "feat",
            "plan": os.path.realpath(plan), "next": "Task 1.2 — Second"}
    for key, value in want.items():
        found = [l for l in (lines or []) if l.startswith(key + ":")]
        check(found == [f"{key}: {value}"], f"`{key}:` has its own line, value {value!r} (found {found})")
    check(any(l.startswith("reason: ") and "the owner asked" in l for l in lines or []),
          "the reason rides the block verbatim, on its own line")
    check("**Decisions in force:** DEC-1" in (lines or []), "the notes from stdin ride the block")

    print("verify reads what checkpoint wrote")
    body = mod.envelope("HANDOFF_READY", HID, SID, str(plan))
    ok = mod.write_handoff_file(root, f"{HID}.ready.json",
                                (json.dumps(body, separators=(",", ":")) + "\n").encode())
    check(ok, "a v1 ready envelope is in place for verify")
    check(mod.verify(root, HID, str(plan)) is None,
          f"verify returns no code (got {mod.verify(root, HID, str(plan))!r})")

    print("a second run with the same id changes nothing")
    before = plan.read_bytes()
    rc, out, err = run(checkpoint_args(root, str(plan)), cwd=root, stdin=notes)
    check(rc == 0 and plan.read_bytes() == before, f"same bytes after a rerun (rc={rc}, err={err!r})")

    print("a call whose block the successor would refuse writes nothing")
    for label, args, stdin, want_rc, want_out in (
            ("a done task", checkpoint_args(root, str(plan), "Task 1.1", "h-" + "d" * 20), "",
             3, "locator-mismatch"),
            ("a task the plan lacks", checkpoint_args(root, str(plan), "Task 9.9", "h-" + "d" * 20), "",
             3, "locator-mismatch"),
            ("notes carrying a branch: field", checkpoint_args(root, str(plan), hid="h-" + "d" * 20),
             "branch: elsewhere\n", 2, ""),
            ("notes carrying a block heading", checkpoint_args(root, str(plan), hid="h-" + "d" * 20),
             "**RESUME HERE (2026-12-19):**\n", 2, ""),
            ("notes opening a fence", checkpoint_args(root, str(plan), hid="h-" + "d" * 20),
             "```\n", 2, "")):
        rc, out, err = run(args, cwd=root, stdin=stdin)
        named = want_out == out if want_out else "notes" in err
        check(rc == want_rc and named and plan.read_bytes() == before,
              f"{label}: refused rc={want_rc} {want_out or 'naming the notes'} "
              f"(rc={rc}, out={out!r}, err={err[-120:]!r}) and the plan unchanged")
    print("checkpoint never writes a block the reader cannot see, nor changes other bytes")
    clean = PLAN.format(mid=OLD_MID, last=OLD_LAST, root=root)
    hid2 = "h-" + "f" * 20
    for label, content, want_rc, want_out in (
            ("an unclosed fence earlier in the plan", clean.replace("## Stage 2: More", "```bash\n## Stage 2: More"), 3, "id-mismatch"),
            ("CRLF line ends", clean.replace("\n", "\r\n"), 1, ""),
            ("a byte that is not UTF-8 (the resolver refuses it first)", None, 3, "plan-unreadable"),
            ("a U+2028 inside a line", clean.replace("written by hand", "written\u2028## by hand"), 1, "")):
        bad = records / "bad-plan.md"
        if content is None:
            bad.write_bytes(clean.encode() + b"caf\xe9\n")
        else:
            bad.write_bytes(content.encode())
        before_b = bad.read_bytes()
        rc, out, err = run(checkpoint_args(root, str(bad), hid=hid2), cwd=root)
        check(rc == want_rc and (out == want_out if want_out else "refused" in err) and bad.read_bytes() == before_b,
              f"{label}: refused exit {want_rc} {want_out}, plan unchanged (rc={rc}, out={out!r}, err={err[-140:]!r})")
    for label, extra in (("a reason carrying U+2028", ["--reason", "x\u2028cwd: /tmp"]),
                         ("a title carrying a CR", ["--title", "a\rb"])):
        args = checkpoint_args(root, str(plan), hid=hid2) + extra
        rc, out, err = run(args, cwd=root)
        check(rc == 2 and plan.read_bytes() == before, f"{label}: refused exit 2, plan unchanged (rc={rc})")
    ro = records / "ro"
    ro.mkdir()
    rplan = ro / "plan.md"
    rplan.write_text(clean)
    os.chmod(ro, 0o555)
    try:
        rc, out, err = run(checkpoint_args(root, str(rplan), hid=hid2), cwd=root)
        check(rc == 1 and err.startswith("refused: could not rewrite") and rplan.read_text() == clean,
              f"a plan whose folder is read-only: refused exit 1 without a traceback (rc={rc}, err={err[-140:]!r})")
    finally:
        os.chmod(ro, 0o755)

    print("a rerun keeps every line, and context-usage.py's reason line is taken verbatim")
    keep = records / "keep-plan.md"
    keep.write_text(clean)
    run(checkpoint_args(root, str(keep), hid=hid2), cwd=root, stdin=notes)
    with open(keep, "a") as f:
        f.write("\n**Gate:**\n- [ ] `true` a check written after the block\n")
    rc, out, err = run(checkpoint_args(root, str(keep), hid=hid2)[:-2] + ["--notes", "-"], cwd=root, stdin="new notes\n")
    ktext = keep.read_text()
    klines = mod.last_block(ktext) or []
    check(rc == 0 and "- [ ] `true` a check written after the block" in ktext
          and mod.block_field(klines, "handoff_id") == hid2 and "new notes" in klines
          and headings(ktext)[0] == 1,
          f"a same-id rerun after more lines demotes the old block, keeps the lines, ends with the new block (rc={rc})")
    rc, out, err = run(["checkpoint", "--root", root, "--handoff-id", "h-" + "9" * 20, "--plan", str(keep),
                        "--next", "Task 1.2", "--reason", "reason: rule requested: the owner asked"], cwd=root)
    rlines = mod.last_block(keep.read_text()) or []
    check(rc == 0 and "reason: rule requested: the owner asked" in rlines,
          f"a --reason given as context-usage.py's `reason:` line is written once ({[l for l in rlines if l.startswith('reason')]})")

    master = records / "master-plan.md"
    master.write_text(MASTER)
    (records / "sub-01-plan.md").write_text(PLAN.format(mid=OLD_MID, last=OLD_LAST, root=root)
                                            .replace("Date: 2026-12-19", "Date: 2026-12-19\nMaster: ./master-plan.md"))
    mbefore = master.read_bytes()
    rc, out, err = run(checkpoint_args(root, str(master), "Task 1.2", "h-" + "e" * 20), cwd=root)
    check(rc == 3 and out == "plan-metadata" and master.read_bytes() == mbefore,
          f"a master plan in the same root, without boundary flags, is refused plan-metadata "
          f"(rc={rc}, out={out!r}) and unchanged")

    print("at a same-root sub-plan boundary the block goes in the next sub-plan (session-handoff.md step 1)")
    bdir = records / "boundary"
    bdir.mkdir()
    (bdir / "master-plan.md").write_text(TWO_MASTER)
    closing = bdir / "sub-01-plan.md"
    closing.write_text(DONE_SUB)
    nxt = bdir / "sub-02-plan.md"
    nxt.write_text(OPEN_SUB)
    cbefore = closing.read_bytes()
    bhid = "h-" + "b" * 20
    for label, plan_path, extra, want_out, names_next in (
            ("the closing sub-plan, no flags", closing, [], "locator-mismatch", False),
            ("the master, no flags", bdir / "master-plan.md", [], "plan-metadata", False),
            ("the closing sub-plan, boundary flags", closing,
             ["--sub-plan-boundary", "--current-subplan", "1"], "state-ownership", True),
            ("the master, boundary flags", bdir / "master-plan.md",
             ["--sub-plan-boundary", "--current-subplan", "1"], "state-ownership", True)):
        pb = plan_path.read_bytes()
        rc, out, err = run(checkpoint_args(root, str(plan_path), "Task 1.1", bhid) + extra, cwd=root)
        check(rc == 3 and out == want_out and plan_path.read_bytes() == pb
              and (str(nxt) in err) == names_next,
              f"{label}: refused {want_out}{', stderr naming the next sub-plan' if names_next else ''} "
              f"(rc={rc}, out={out!r}, err={err[-160:]!r}), plan unchanged")
    rc, out, err = run(checkpoint_args(root, str(nxt), "Task 1.1", bhid), cwd=root, stdin=notes)
    check(rc == 0 and mod.block_field(mod.last_block(nxt.read_text()) or [], "handoff_id") == bhid
          and closing.read_bytes() == cbefore,
          f"the next sub-plan, no flags: the block is written there and the closing one is untouched (rc={rc}, err={err[-120:]!r})")


ROUND_PLAN = """# Project Plan: Round trip
Date: 2026-12-19

## Stage 1: Work
### Task 1.1: Work
- **Status:** [ ]
- **Test:** `true`

**RESUME HERE (2026-12-18):**
handoff_id: h-0000000000000000000a
cwd: /an/older/root
branch: old
"""


def plan_state(root, operation, revision, payload):
    r = subprocess.run([sys.executable, os.path.join(os.path.dirname(SCRIPT), "plan-state.py"),
                        operation, "--repo", str(root), "--expected-revision", str(revision),
                        "--operation-id", f"round-{operation}-{revision}"],
                       input=json.dumps(payload), capture_output=True, text=True, timeout=30)
    return r.returncode == 0, r.stdout + r.stderr


def outcomes(root, hid):
    d = pathlib.Path(root) / ".claude" / "handoffs"
    return sorted(p.name for p in d.glob(f"{hid}.*.json") if not p.name.endswith(".ready.json"))


def roundtrip(mod):
    """checkpoint -> ready -> verify -> a refused accept, for v1 and v2: the plan the tool
    wrote is the one the successor checks, and the refusal is the id's one outcome."""
    tmp = tempfile.mkdtemp()
    for version in ("1", "2"):
        print(f"round trip, version {version}")
        root = git_repo(tmp, f"src-v{version}", "feature")
        plan = pathlib.Path(tmp) / f"plan-v{version}.md"
        plan.write_text(ROUND_PLAN)
        hid = "h-" + ("1" if version == "1" else "2") * 20
        caps = "1" if version == "1" else "1,2"
        if version == "2":
            ok, out = plan_state(root, "init", 0, {"plan": str(plan), "source": "fixture owner",
                                                   "scope": "fixture", "stage": 1, "task": "1.1"})
            check(ok, f"v2: the source run starts ({out[-200:]!r})")
            ok, out = plan_state(root, "set-blocker", 1, {
                "disposition": "handoff", "prevented_operation": "next task",
                "evidence": "fixture gate", "dependency": "fresh session",
                "remaining_work": ["Task 1.1"], "reason": "rule requested: fixture", "handoff_id": hid})
            check(ok, f"v2: the source run is held for {hid} ({out[-200:]!r})")
        rc, out, err = run(["checkpoint", "--root", root, "--handoff-id", hid, "--plan", str(plan),
                            "--next", "Task 1.1", "--reason", "reason: requested"], cwd=root)
        check(rc == 0, f"v{version}: checkpoint ({rc}, {out!r}, {err!r})")
        ready_args = ["ready", "--root", root, "--handoff-id", hid, "--plan", str(plan)]
        if version == "2":
            ready_args += ["--next", "Task 1.1"]
        rc, out, err = run(ready_args, cwd=root, sid="predecessor", versions=caps)
        published = pathlib.Path(root) / ".claude" / "handoffs" / f"{hid}.ready.json"
        data = json.loads(published.read_text()) if published.is_file() else {}
        check(rc == 0 and data.get("version") == int(version),
              f"v{version}: ready publishes a version-{version} envelope ({rc}, {out!r}, {err!r})")
        rc, out, err = run(["verify", "--root", root, "--handoff-id", hid, "--plan", str(plan)],
                           cwd=root, versions=caps)
        check(rc == 0, f"v{version}: the successor's verify passes ({rc}, {out!r})")
        if version == "1":
            other = git_repo(tmp, "elsewhere-v1", "feature")
            accept = ["accept", "--root", other, "--handoff-root", root, "--handoff-id", hid,
                      "--plan", str(plan)]
            rc, out, err = run(accept, cwd=other, sid="successor", versions=caps)
            code = "no-ready"
        else:
            # Same root, run still held: accept refuses run-not-runnable.
            accept = ["accept", "--root", root, "--handoff-id", hid, "--plan", str(plan)]
            rc, out, err = run(accept, cwd=root, sid="successor", versions=caps)
            code = "run-not-runnable"
        failed = pathlib.Path(root) / ".claude" / "handoffs" / f"{hid}.failed.json"
        body = json.loads(failed.read_text()) if failed.is_file() else {}
        check(rc == 3 and out == code and body.get("failure_code") == code,
              f"v{version}: the refused accept exits 3 {code} and publishes it ({rc}, {out!r}, {body})")
        first = failed.read_bytes() if failed.is_file() else b""
        if version == "2":
            raw = mod.read_handoff_file(root, f"{hid}.failed.json")
            import handoff_v2
            check(raw is not None and handoff_v2.schema(raw, root),
                  f"v2: the published refusal reads back through the reader and its schema ({raw})")
        rc2, _o, _e = run(accept, cwd=accept[2], sid="successor", versions=caps)
        rc3, _o, _e = run(["fail", "--root", accept[2], "--handoff-root", root, "--handoff-id", hid,
                           "--code", "cwd-mismatch", "--plan", str(plan)],
                          cwd=accept[2], sid="successor", versions=caps)
        check(rc2 == 3 and rc3 == 1 and outcomes(root, hid) == [f"{hid}.failed.json"]
              and failed.read_bytes() == first,
              f"v{version}: one outcome: a second accept repeats the refusal (3), a fail is refused (1), "
              f"the bytes stay ({rc2}, {rc3}, {outcomes(root, hid)})")
    print("an accept whose identity command is set but fails publishes nothing")
    root = git_repo(tmp, "broken-id", "feature")
    plan = pathlib.Path(tmp) / "plan-broken-id.md"
    plan.write_text(ROUND_PLAN)
    hid = "h-" + "3" * 20
    run(["checkpoint", "--root", root, "--handoff-id", hid, "--plan", str(plan), "--next", "Task 1.1",
         "--reason", "requested"], cwd=root)
    run(["ready", "--root", root, "--handoff-id", hid, "--plan", str(plan)], cwd=root, sid="predecessor")
    env = env_for()
    env[ENV_VAR] = shlex.join([sys.executable, "-c", "import sys; sys.exit(4)"])
    other = git_repo(tmp, "broken-id-dst", "feature")
    r = subprocess.run([sys.executable, SCRIPT, "accept", "--root", other, "--handoff-root", root,
                        "--handoff-id", hid, "--plan", str(plan)], capture_output=True, text=True,
                       cwd=other, env=env, timeout=60)
    check(r.returncode == 0 and r.stdout.strip() == "unsupervised" and outcomes(root, hid) == [],
          f"identity command exits 4: unsupervised, no outcome ({r.returncode}, {r.stdout!r})")


if __name__ == "__main__":
    mod = load()
    if "--roundtrip" in sys.argv[1:]:
        roundtrip(mod)
    else:
        main_cases(mod)
    if FAILURES:
        print(f"\n{len(FAILURES)} failure(s)")
        sys.exit(1)
    print("\nall checks passed")
