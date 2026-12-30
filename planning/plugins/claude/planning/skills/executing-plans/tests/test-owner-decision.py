#!/usr/bin/env python3
"""Fixture suite for owner-decision.py — run directly:

    python3 core/skills/executing-plans/tests/test-owner-decision.py

WHAT THIS SUITE IS REALLY GUARDING. An executor that reads `applies to:` itself stretches
an entry to the case in front of it: an entry for "the Stage 2 close-out" was applied to a
one-stage plan's merge in 3 of 3 runs, twice after the prose said not to. The script is
the only reader now, and its first version kept the words it knew and skipped the rest, so
"anything except close-out", "close-out *(Stage 2 only)*" and a one-word command all
passed. So the reader denies by default, and the last part of this suite asserts that as a
property over a battery of entries: whatever `check` passes, `match` lists at its own
place; whatever `check` flags, `match` refuses at every case. Each case runs the CLI the
way the executor does and reads its exit code and output.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "scripts" / "owner-decision.py"

passed = failed = 0


def ok(msg):
    global passed
    passed += 1
    print(f"  ok    {msg}")


def bad(msg, detail=""):
    global failed
    failed += 1
    print(f"  FAIL  {msg}")
    if detail:
        print("        | " + str(detail)[:600].replace("\n", "\n        | "))


def expect(cond, msg, detail=""):
    (ok if cond else (lambda m: bad(m, detail)))(msg)


TMP = Path(tempfile.mkdtemp(prefix="owner-decision-test-"))


def plan(name, stages, entries, head="# Light Plan: calc", extra=""):
    """A synthetic plan: `stages` is {stage number: [task ids]}; `entries` are the
    lines of `## Owner decisions`, or None for a plan without the section."""
    lines = [head, "Date: 2026-10-26", extra, ""]
    if entries is not None:
        lines += ["## Owner decisions", ""] + entries + [""]
    for s, tasks in stages.items():
        lines += [f"## Stage {s}: s{s}", "", "**Goal:** g", ""]
        for t in tasks:
            lines += [f"### Task {t}: t", "- **Status:** [ ]", "- **Test:** `true`", ""]
        lines += [f"### Stage {s} Gate", "- [ ] `true`", ""]
    p = TMP / name
    p.write_text("\n".join(lines))
    return p


PLAN_STATE = HERE.parent / "scripts" / "plan-state.py"
# No GIT_* variable from a caller (a hook, a rebase) may point a case at another repo.
ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def run(*args, cwd=None):
    # Outside any git repo by default: the script reads the run state of the repo it runs
    # in, and these cases must not read whichever repo the suite was started from.
    r = subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                       capture_output=True, text=True, cwd=cwd or TMP, env=ENV)
    return r.returncode, r.stdout + r.stderr


def repo(name):
    d = TMP / name
    d.mkdir()
    # --template=: a global git template may install hooks; the fixture repo carries none.
    subprocess.run(["git", "init", "-q", "-b", "main", "--template=", str(d)], check=True, env=ENV)
    return d


def state_op(root, op, payload, rev, n):
    r = subprocess.run([sys.executable, str(PLAN_STATE), op, "--repo", str(root),
                        "--expected-revision", str(rev), "--operation-id", f"op-{n}"],
                       input=json.dumps(payload), capture_output=True, text=True, env=ENV)
    if r.returncode != 0:
        raise RuntimeError(f"plan-state.py {op}: {r.stdout}{r.stderr}")


def run_at(root, plan_rel, *steps):
    """init a run of `plan_rel` in `root`, then apply each (operation, payload) step."""
    state_op(root, "init", {"plan": plan_rel, "source": "test", "scope": "plan"}, 0, 0)
    for n, (op, payload) in enumerate(steps, 1):
        state_op(root, op, payload, n, n)


def listed(out):
    return [l.split()[1] for l in out.splitlines() if l.startswith("applies ")]


Q = 'owner, 2026-10-26: "yes"'
MERGE = "merge feat/x into main, then delete it"

try:
    # --- match: places ------------------------------------------------------------

    # Catches: the B1 case — a stage the plan does not have, read as "this plan's close-out".
    one = plan("one-light-plan.md", {1: ["1.1", "1.2"]}, [
        f"- **OD-1** — {MERGE} — {Q} — applies to: the Stage 2 close-out merge offer only",
        f"- **OD-2** — {MERGE} — {Q} — applies to: close-out",
    ])
    rc, out = run("match", "--plan", one, "--at", "closeout")
    expect(rc == 0 and listed(out) == ["OD-2"], "a close-out entry is listed at close-out; the B1 one is not", out)
    expect("OD-1" in out and "no Stage 2" in out, "the B1 refusal names the missing stage", out)

    rc, out = run("match", "--plan", one, "--at", "closeout", "--json")
    try:
        j = json.loads(out)
        expect([e["id"] for e in j["applies"]] == ["OD-2"]
               and [e["id"] for e in j["refused"]] == ["OD-1"], "--json carries the same verdict", j)
    except ValueError:
        bad("--json prints JSON", out)

    two = plan("two-plan.md", {1: ["1.1", "1.2"], 2: ["2.1"]}, [
        f"- **OD-1** — run the migration — {Q} — applies to: Stage 2 (`./migrate up`)",
        f"- **OD-2** — skip the review — {Q} — applies to: Task 1.3",
        f"- **OD-3** — use branch feat/x — {Q} — applies to: Preflight",
        f"- **OD-4** — run it — {Q} — applies to: Stage 02",
    ])
    rc, out = run("match", "--plan", two, "--at", "stage", "--stage", "1")
    expect(rc == 1 and listed(out) == [], "at Stage 1, entries naming Stage 2 do not apply", out)
    rc, out = run("match", "--plan", two, "--at", "stage", "--stage", "2", "--command", "./migrate up")
    expect(rc == 0 and listed(out) == ["OD-1"], "at Stage 2 with its command, only the entry naming it applies", out)
    rc, out = run("match", "--plan", two, "--at", "stage", "--stage", "2")
    expect(rc == 0 and listed(out) == ["OD-4"], "at Stage 2 with no command, the stage entry applies (Stage 02 is 2)", out)
    rc, out = run("match", "--plan", two, "--at", "closeout")
    expect(rc == 1, "a stage entry does not apply at close-out", out)
    rc, out = run("match", "--plan", two, "--at", "stage", "--stage", "1", "--task", "1.2")
    expect("OD-2" not in listed(out) and "Task 1.3" in out, "an entry naming Task 1.3 does not apply at Task 1.2", out)
    rc, out = run("match", "--plan", two, "--at", "preflight")
    expect(rc == 0 and listed(out) == ["OD-3"], "a Preflight entry applies at Preflight only", out)
    rc, out = run("match", "--plan", two, "--at", "stage", "--stage", "2")
    expect("OD-1" not in listed(out) and "--command" in out, "an entry naming a command needs --command", out)

    # --- match: commands ------------------------------------------------------------

    cmd = plan("cmd-plan.md", {1: ["1.1"]}, [
        f"- **OD-1** — force-push — {Q} — applies to: close-out (`git push --force origin x`)",
        f"- **OD-2** — merge — {Q} — applies to: close-out",
        f"- **OD-3** — deploy — {Q} — applies to: close-out (`./deploy`)",
        f"- **OD-4** — merge and delete — {Q} — applies to: close-out (`git merge x`, `git branch -d x`)",
    ])
    rc, out = run("match", "--plan", cmd, "--at", "closeout", "--command", "git branch -D x")
    expect("OD-1" not in listed(out), "an entry naming another command does not apply", out)
    rc, out = run("match", "--plan", cmd, "--at", "closeout", "--command", "git branch -D x", "--require-command")
    expect(rc == 1 and listed(out) == [], "--require-command refuses an entry naming no command", out)
    # Catches close-out demo Material 1: a destructive command checked without the flag
    # applied an entry naming no command.
    rc, out = run("match", "--plan", cmd, "--at", "closeout", "--command", "git branch -D x")
    expect(rc == 1 and listed(out) == [] and "names no command" in out,
           "--command alone refuses an entry naming no command", out)
    rc, out = run("match", "--plan", cmd, "--at", "closeout")
    expect(listed(out) == ["OD-2"], "with no --command, an entry naming no command still applies", out)
    rc, out = run("match", "--plan", cmd, "--at", "closeout", "--command", " git push --force origin x ", "--require-command")
    expect(rc == 0 and listed(out) == ["OD-1"], "the exact command (outer spaces aside) applies", out)
    rc, out = run("match", "--plan", cmd, "--at", "closeout", "--command", "git  push --force origin x", "--require-command")
    expect(listed(out) == [], "commands match as exact text: an inner double space is another command", out)
    # Catches C1: a one-word code span read as no command, so any command passed.
    rc, out = run("match", "--plan", cmd, "--at", "closeout", "--command", "rm -rf /")
    expect("OD-3" not in listed(out), "a one-word command span is a command: another command does not match it", out)
    rc, out = run("match", "--plan", cmd, "--at", "closeout", "--command", "./deploy", "--require-command")
    expect(listed(out) == ["OD-3"], "a one-word command matches itself", out)
    rc, out = run("match", "--plan", cmd, "--at", "closeout", "--command", "git branch -d x", "--require-command")
    expect(listed(out) == ["OD-4"], "an entry naming several commands covers each of them", out)

    # --- match: deny by default -----------------------------------------------------

    deny = plan("deny-plan.md", {1: ["1.1"], 2: ["2.1"]}, [
        f"- **OD-1** — merge — {Q} — applies to: anything except close-out",
        f"- **OD-2** — merge — {Q} — applies to: never at close-out",
        f"- **OD-3** — run — {Q} — applies to: not Stage 2",
        f"- **OD-4** — merge — {Q} — applies to: close-out *(Stage 2 only)*",
        f"- **OD-5** — merge — {Q} — applies to: close-out",
        "only if Stage 2 is the last stage",
        f"- **OD-6** — merge — {Q} — applies to: Preflight or close-out",
        f"- **OD-7** — merge — {Q} — applies to: the Stage 2 close-out",
        f"- **OD-8** — the author thinks so *(owner, 2026-10-26: \"x\")* — applies to: close-out",
    ])
    for at, extra in (("closeout", []), ("preflight", []), ("stage", ["--stage", "2"]), ("stage", ["--stage", "1"])):
        rc, out = run("match", "--plan", deny, "--at", at, *extra)
        expect(rc == 1 and listed(out) == [], f"negation, a note, a lazy continuation, 'or', two positions and a quote in a note all refuse (at {at} {' '.join(extra)})", out)
    rc, out = run("match", "--plan", deny, "--at", "closeout")
    expect("cannot place: 'anything', 'except'" in out, "C4: the refusal names the unread words", out)
    expect("OD-5" in out and "section holds a line that is not an entry" in out.split("OD-5")[1].split("\n")[0],
           "C2: a line under an entry is not part of it; it voids the section", out)
    expect("more than one position" in out, "I3: Stage N and close-out never combine", out)
    expect("outside a note" in out, "I5: owner's words inside a note do not count", out)

    # Catches round 2's repeat of C2: text Markdown attaches to an entry, after it,
    # that the reader never read — so the entry must be refused, never listed.
    after = plan("after-plan.md", {1: ["1.1"], 2: ["2.1"]}, [
        f"- **OD-1** — merge — {Q} — applies to: close-out",
        "  - only when Stage 2 was skipped",
        f"- **OD-2** — merge — {Q} — applies to: close-out",
        "1. except Stage 2",
        f"- **OD-3** — merge — {Q} — applies to: close-out",
        "",
        "  Only if the plan has two stages.",
        f"- **OD-4** — merge — {Q} — applies to: close-out",
        "  ```",
        "  only Stage 2",
        "  ```",
        f"- **OD-5** — merge — {Q} — applies to: Stage 2 only — applies to: Stage 1",
        f"- **OD-6** — merge *(ask at execution)* — {Q} — applies to: close-out",
        f"- **OD-7** — merge — owner, 2026-10-26 (agent inferred): \"yes\" — applies to: close-out",
        f"- **OD-8** — merge *(unterminated {Q} — applies to: close-out",
        f"- **OD-9** — merge — {Q} — applies to: Stage 2 *(applies to: close-out)*",
    ])
    for at, extra in (("closeout", []), ("stage", ["--stage", "1"]), ("stage", ["--stage", "2"])):
        rc, out = run("match", "--plan", after, "--at", at, *extra)
        expect(rc == 1 and listed(out) == [], f"text after an entry, two markers, a declined note, a loose owner line and an unterminated note all refuse (at {at} {' '.join(extra)})", out)
    rc, out = run("match", "--plan", after, "--at", "closeout")
    expect(out.count("section holds a line that is not an entry") >= 4, "every entry in a section with a stray line says so", out)
    expect("more than one `applies to:`" in out, "two markers refuse", out)
    rc, out = run("check", after)
    flagged = {l.split(": ")[1] for l in out.splitlines() if ": OD-" in l}
    expect(rc == 1 and {f"OD-{k}" for k in (1, 2, 3, 4, 5, 7, 8, 9)} <= flagged,
           "check flags every one of them", out)

    quoted = plan("quoted-plan.md", {1: ["1.1"]}, [
        f"- **OD-1** — remove it — {Q} — applies to: close-out (`rm -rf \"my  dir\"`)",
    ])
    rc, out = run("match", "--plan", quoted, "--at", "closeout", "--command", 'rm -rf "my dir"', "--require-command")
    expect(listed(out) == [], "spaces inside a quoted argument count: another directory does not match", out)
    rc, out = run("match", "--plan", quoted, "--at", "closeout", "--command", 'rm -rf "my  dir"', "--require-command")
    expect(listed(out) == ["OD-1"], "the same text matches", out)
    rc, out = run("match", "--plan", quoted, "--at", "closeout", "--command", 'rm  -rf "my  dir"', "--require-command")
    expect(listed(out) == [], "other spacing is other text", out)

    # Catches round 3's findings: what the shell does is the command, quoting included;
    # and nothing in the section but entry lines, blank lines and the `none` line is read.
    exact = plan("exact-plan.md", {1: ["1.1"]}, [
        f"- **OD-1** — remove the file named star — {Q} — applies to: close-out (`rm -rf '*'`)",
        f"- **OD-2** — merge — {Q} — applies to: close-out (`git merge feat/x`)",
    ])
    rc, out = run("match", "--plan", exact, "--at", "closeout", "--command", "rm -rf *", "--require-command")
    expect(listed(out) == [], "C1: a quoted glob is not an unquoted one", out)
    rc, out = run("match", "--plan", exact, "--at", "closeout", "--command", "git merge --no-edit feat/x", "--require-command")
    expect(listed(out) == [], "M1: a command with another flag is another command", out)
    for name, lines in (
        ("i1", [f"- **OD-1** — merge — {Q} — applies to: close-out", "- none of the above apply after Stage 2"]),
        ("i2a", [f"- **OD-1** — run — {Q} — applies to: Preflight", "### Withdrawn", f"- **OD-2** — merge — {Q} — applies to: close-out"]),
        ("i2b", ["Entries below apply only to Stage 2.", "", f"- **OD-1** — merge — {Q} — applies to: close-out"]),
        ("i3a", ["<!-- withdrawn: -->", f"- **OD-1** — merge — {Q} — applies to: close-out"]),
        ("i3b", [f"- **OD-1** — merge <!-- {Q} --> — applies to: close-out"]),
        ("s2", [f"    - **OD-1** — merge — {Q} — applies to: close-out"]),
        ("twosec", [f"- **OD-1** — merge — {Q} — applies to: close-out", "", "## Owner decisions", "", f"- **OD-2** — merge — {Q} — applies to: close-out"]),
    ):
        pl = plan(f"{name}-plan.md", {1: ["1.1"], 2: ["2.1"]}, lines)
        rc, out = run("match", "--plan", pl, "--at", "closeout")
        expect(rc == 1 and listed(out) == [], f"nothing applies when the section holds more than entries ({name})", out)
        rc, out = run("check", pl)
        expect(rc == 1, f"check reports it ({name})", out)
    nested = TMP / "nested-plan.md"
    nested.write_text("\n".join(["# Light Plan: n", "", "````", "```", "## Owner decisions", "",
        f"- **OD-1** — merge — {Q} — applies to: close-out", "```", "````", "", "## Stage 1: s", ""]))
    rc, out = run("match", "--plan", nested, "--at", "closeout")
    expect(rc == 1 and listed(out) == [], "S1: a section inside a nested fence is not a section", out)

    # Catches round 4's findings: what the script reads must be what a reader sees, so
    # entry lines are plain printable text, lines split only where Markdown splits them,
    # and raw HTML or a comment anywhere up to the section's end voids it.
    E = f"- **OD-1** — merge — {Q} — applies to: close-out (`git merge x`)"
    raw = {
        "n1": f"## Owner decisions\n\n{E}\n##\u00a0but only when CI is green\n",
        "n2": f"## Owner decisions\n\n{E}\u2028## except never on main\n",
        "n2ff": f"## Owner decisions\n\n{E}\x0c## except never on main\n",
        "n3": f"## Owner decisions\n\n- **OD-1** — push — {Q} — applies to: close-out (`git merge x``--force`)\n",
        "n4s": f"## Owner decisions\n\n- **OD-1** — ~~merge~~ ~~{Q}~~ — applies to: close-out (`git merge x`)\n",
        "n4h": f"## Owner decisions\n\n- **OD-1** — merge <s>{Q}</s> — applies to: close-out (`git merge x`)\n",
        "n4o": f"## Owner decisions\n\n- **OD-1** — merge %%{Q}%% — applies to: close-out (`git merge x`)\n",
        "n5": f"## Owner decisions\n\n- **OD-1** — merge — {Q} — applies to: close-out (`git merge x\u202e`)\n",
        "n5z": f"## Owner decisions\n\n- **OD-1** — merge — {Q} — applies to: close-out (`git\u200b merge x`)\n",
        "n6": f"<!--\n## Owner decisions\n\n{E}\n\n## Stage 0: hidden\n-->\n",
        "n6pre": f"<pre>\n## Owner decisions\n\n{E}\n",
        "n6obs": f"%%\n## Owner decisions\n\n{E}\n\n## Stage 0: hidden\n%%\n",
        "nonemix": f"## Owner decisions\n\n- none — the catalog triggered no question (swept 2026-10-26)\n{E}\n",
        "askws": f"## Owner decisions\n\n- **OD-1** — merge — ask  at execution — applies to: close-out (`git merge x`)\n",
    }
    for name, sec in raw.items():
        pl = TMP / f"{name}-plan.md"
        pl.write_text(f"# Light Plan: x\n\n{sec}\n## Stage 1: s\n\n### Task 1.1: t\n- **Status:** [ ]\n")
        rc, out = run("match", "--plan", pl, "--at", "closeout", "--command", "git merge x", "--require-command")
        expect(rc == 1 and listed(out) == [], f"what renders differently from what is read refuses ({name})", out)
        if name not in ("n6", "n6pre", "n6obs", "askws"):  # askws is a valid declined entry
            rc, out = run("check", pl)
            expect(rc == 1, f"check reports it ({name})", out)
    sub_np = plan("subnp-plan.md", {1: ["1.1"]}, [f"- **OD-1** — merge — {Q} — applies to: Sub-plan 3 close-out"])
    rc, out = run("match", "--plan", sub_np, "--at", "closeout")
    expect("outside a master's section" in out, "a Sub-plan entry outside a master says so, not 'names no place'", out)

    # Catches round 4's review Importants: the fence scanner must agree with a renderer,
    # or a section a reader sees as code is read as live.
    P1 = '- **OD-1** — d — owner, 2026-10-26: "go" — applies to: Preflight'
    fences = {
        "fence-nbsp": f"# Light Plan: x\n\n## Stage 1: s\n\n```\nx\n```\u00a0\n## Owner decisions\n\n{P1}\n",
        "fence-inline": f"# Light Plan: x\n\n```x``` inline at line start\n\n## Stage 1: s\n\n```\n## Owner decisions\n\n{P1}\n\n## Stage 9: example\n```\n",
        "math": f"# Light Plan: x\n\n$$\n## Owner decisions\n\n{P1}\n\n## Stage 1: s\n",
    }
    for name, body in fences.items():
        pl = TMP / f"{name}-plan.md"
        pl.write_text(body)
        rc, out = run("match", "--plan", pl, "--at", "preflight")
        expect(rc == 1 and listed(out) == [], f"a section a reader sees as code or math is not read ({name})", out)
    real = TMP / "real-fence-plan.md"
    real.write_text(f"# Light Plan: x\n\n```bash\necho hi\n```  \n\n## Owner decisions\n\n{P1}\n\n## Stage 1: s\n")
    rc, out = run("match", "--plan", real, "--at", "preflight")
    expect(rc == 0 and listed(out) == ["OD-1"], "a real fence closed with trailing spaces still closes", out)
    empty = TMP / "empty-plan.md"
    empty.write_text("# Light Plan: x\n\n## Owner decisions\n\n\n## Stage 1: s\n")
    rc, out = run("check", empty)
    expect(rc == 1 and "empty" in out, "S4: check reports an empty section", out)

    # Catches round 4's Important: check on a sub-plan reads the section match inherits.
    vmaster = TMP / "2026-10-26-v-master-plan.md"
    vmaster.write_text("\n".join([
        "# Master Plan: v", "", "## Owner decisions", "",
        f"- **OD-1** — merge — {Q} — applies to: Sub-plan 1 close-out", "a stray line", "",
        "## Sub-plans", "", "### Sub-plan 1: a", "- **Status:** [ ]", "- **Plan:** ./2026-10-26-v-sub-01-a-plan.md", ""]))
    vsub = plan("2026-10-26-v-sub-01-a-plan.md", {1: ["1.1"]}, ["- none — the catalog triggered no question (swept 2026-10-26)"],
                head="# Project Plan: a", extra="Master: ./2026-10-26-v-master-plan.md")
    rc, out = run("match", "--plan", vsub, "--at", "closeout")
    expect(rc == 1 and listed(out) == [], "a voided master section gives a sub-plan nothing", out)
    rc, out = run("check", vsub)
    expect(rc == 1 and "2026-10-26-v-master-plan.md" in out, "check on the sub-plan reports its master's voided section", out)

    # S1: a Master: link a comment hides is not followed.
    hmaster = TMP / "2026-10-26-h-master-plan.md"
    hmaster.write_text("\n".join([
        "# Master Plan: h", "", "## Owner decisions", "",
        f"- **OD-1** — merge — {Q} — applies to: Sub-plan 1 close-out", "",
        "## Sub-plans", "", "### Sub-plan 1: a", "- **Status:** [ ]", "- **Plan:** ./2026-10-26-h-sub-01-a-plan.md", ""]))
    hsub = TMP / "2026-10-26-h-sub-01-a-plan.md"
    hsub.write_text("# Project Plan: a\n<!--\nMaster: ./2026-10-26-h-master-plan.md\n-->\n\n## Stage 1: s\n")
    rc, out = run("match", "--plan", hsub, "--at", "closeout")
    expect(rc == 1 and listed(out) == [], "S1: a hidden Master: link inherits nothing", out)

    # --- match: what is not an answer ---------------------------------------------

    na = plan("na-plan.md", {1: ["1.1"]}, [
        "- **OD-1** — the merge — ask at execution — applies to: close-out",
        "- **OD-2** — the merge — the author thinks so — applies to: close-out",
        f"- **OD-3** — the merge — {Q} — applies to: the merge",
        f"- **OD-4** — the merge — {Q}",
    ])
    rc, out = run("match", "--plan", na, "--at", "closeout")
    expect(rc == 1 and listed(out) == [], "ask-at-execution, unquoted, unplaceable and applies-less entries are refused", out)
    expect("ask at execution" in out and "owner's words" in out and "cannot place: 'merge'" in out
           and "no `applies to:`" in out, "each refusal says why", out)

    none = plan("none-plan.md", {1: ["1.1"]}, None)
    rc, out = run("match", "--plan", none, "--at", "closeout")
    expect(rc == 1 and listed(out) == [], "a plan with no section lists nothing and exits 1", out)

    rc, out = run("match", "--plan", TMP / "missing-plan.md", "--at", "closeout")
    expect(rc == 2 and "cannot read" in out, "an unreadable plan exits 2 with the reason", out)
    rc, out = run("match", "--plan", one, "--at", "somewhere")
    expect(rc == 2, "an unknown --at exits 2", out)
    rc, out = run("match", "--plan", one, "--at", "stage")
    expect(rc == 2, "--at stage without --stage is a usage error (exit 2), not an ask", out)

    fenced = plan("fence-plan.md", {1: ["1.1"]}, [
        "```", f"- **OD-1** — merge — {Q} — applies to: close-out", "```",
    ], extra="```\n## Stage 2: in a fence\n```")
    rc, out = run("match", "--plan", fenced, "--at", "closeout")
    expect(rc == 1 and listed(out) == [], "an entry inside a code fence is not an entry", out)

    # --- match: a sub-plan reads its master ---------------------------------------

    master = TMP / "2026-10-26-m-master-plan.md"
    master.write_text("\n".join([
        "# Master Plan: m", "Date: 2026-10-26", "",
        "## Owner decisions", "",
        f"- **OD-1** — merge at the end — {Q} — applies to: Sub-plan 3 close-out",
        f"- **OD-2** — branch feat/m — {Q} — applies to: Sub-plan 2 Preflight",
        f"- **OD-3** — bump the version — {Q} — applies to: close-out",
        f"- **OD-4** — run it — {Q} — applies to: Sub-plan 9 Preflight",
        f"- **OD-5** — commit the probe — {Q} — applies to: Sub-plan 2 and Sub-plan 3 at Preflight",
        "", "## Sub-plans", "",
        "### Sub-plan 1: a", "- **Status:** [x]", "- **Plan:** ./2026-10-26-m-sub-01-a-plan.md", "",
        "### Sub-plan 2: b", "- **Status:** [ ]", "- **Plan:** ./2026-10-26-m-sub-02-b-plan.md", "",
        "### Sub-plan 3: c", "- **Status:** [ ]", "- **Plan:** ./2026-10-26-m-sub-03-c-plan.md", "",
    ]))
    sub2 = plan("2026-10-26-m-sub-02-b-plan.md", {1: ["1.1"]}, [
        f"- **OD-1** — merge — {Q} — applies to: Sub-plan 2 close-out",
    ], head="# Project Plan: b", extra="Master: ./2026-10-26-m-master-plan.md")
    rc, out = run("match", "--plan", sub2, "--at", "closeout")
    expect(rc == 1 and "Sub-plan 3" in out, "a master entry for Sub-plan 3 does not apply to sub-plan 2", out)
    expect("a master entry that names no Sub-plan" in out, "a master entry naming no Sub-plan does not apply to a sub-plan", out)
    expect("outside a master's section" in out, "a sub-plan's own entry naming a Sub-plan is refused", out)
    rc, out = run("match", "--plan", sub2, "--at", "preflight")
    expect(rc == 0 and listed(out) == ["OD-2"], "a master entry for Sub-plan 2 Preflight applies to it", out)
    expect("names more than one Sub-plan; one entry covers one" in out,
           "a master entry naming two Sub-plans is refused as covering more than one, at the sub-plan", out)
    rc, out = run("match", "--plan", master, "--at", "closeout")
    expect(rc == 1 and listed(out) == [], "run on the master itself, its entries bind sub-plans, not the master", out)

    # --- match: the case comes from the run state ----------------------------------

    # Catches the what-if match: an executor at Task 1.2 ran `match --task 1.1` and got
    # `applies OD-2`. While a run of this plan is in flight, the case is where the run is.
    T12 = [f"- **OD-1** — run it — {Q} — applies to: Task 1.2"]
    T12_ARGS = ("--at", "stage", "--stage", "1")
    live = repo("live-repo")
    lplan = plan("live-repo/run-plan.md", {1: ["1.1", "1.2"]}, T12)
    run_at(live, "run-plan.md", ("transition", {"phase": "task", "stage": 1, "task": "1.2"}))
    rc, out = run("match", "--plan", lplan, *T12_ARGS, "--task", "1.1", cwd=live)
    expect(rc == 1 and listed(out) == [] and "1.1" in out and "1.2" in out and "disagrees" in out,
           "at Task 1.2, a --task 1.1 what-if is refused, naming both tasks", out)
    rc, out = run("match", "--plan", lplan, *T12_ARGS, "--task", "1.2", cwd=live)
    expect(rc == 0 and listed(out) == ["OD-1"], "at Task 1.2, --task 1.2 lists the entry", out)
    rc, out = run("match", "--plan", "run-plan.md", "--at", "stage", cwd=live)
    expect(rc == 0 and listed(out) == ["OD-1"], "the state supplies the stage and task the arguments omit", out)
    rc, out = run("match", "--plan", lplan, "--at", "closeout", cwd=live)
    expect(rc == 1 and "closeout" in out and "disagrees" in out, "an --at the state disagrees with is refused", out)
    rc, out = run("match", "--plan", lplan, "--at", "stage", "--stage", "2", "--task", "1.2", cwd=live)
    expect(rc == 1 and "--stage 2" in out and "stage 1" in out, "a --stage the state disagrees with is refused", out)
    sub = live / "sub"
    sub.mkdir()
    rc, out = run("match", "--plan", lplan, *T12_ARGS, "--task", "1.1", cwd=sub)
    expect(rc == 1 and "disagrees" in out, "a subdirectory of the repo reads the same run state", out)

    gate = repo("gate-repo")
    gplan = plan("gate-repo/run-plan.md", {1: ["1.1", "1.2"]}, T12)
    run_at(gate, "run-plan.md", ("transition", {"phase": "task", "stage": 1, "task": "1.2"}),
           ("transition", {"phase": "gate", "stage": 1}))
    rc, out = run("match", "--plan", gplan, *T12_ARGS, "--task", "1.2", cwd=gate)
    expect(rc == 1 and listed(out) == [] and "disagrees" in out,
           "at a stage gate, the last task the state names is no task", out)

    blocked = repo("blocked-repo")
    bplan = plan("blocked-repo/run-plan.md", {1: ["1.1", "1.2"]}, T12)
    run_at(blocked, "run-plan.md", ("transition", {"phase": "task", "stage": 1, "task": "1.2"}),
           ("set-blocker", {"disposition": "waiting_external", "prevented_operation": "x",
                            "evidence": "e", "dependency": "d", "remaining_work": []}))
    rc, out = run("match", "--plan", bplan, *T12_ARGS, "--task", "1.2", cwd=blocked)
    expect(rc == 1 and listed(out) == [] and "phase 'blocked'" in out,
           "a blocked run is at no case match can judge, and says its phase", out)

    # Catches: an ask as a stage opens refused because the state still sat at the last
    # gate. The run opens a stage with a transition that names no task.
    T2 = [f"- **OD-1** — run it — {Q} — applies to: Stage 2"]
    sopen = repo("stage-open-repo")
    soplan = plan("stage-open-repo/run-plan.md", {1: ["1.1"], 2: ["2.1"]}, T2)
    run_at(sopen, "run-plan.md", ("transition", {"phase": "task", "stage": 1, "task": "1.1"}),
           ("transition", {"phase": "gate", "stage": 1}))
    rc, out = run("match", "--plan", soplan, "--at", "stage", "--stage", "2", cwd=sopen)
    expect(rc == 1 and "disagrees" in out, "at Stage 1's gate, a Stage 2 ask waits for the run to open Stage 2", out)
    state_op(sopen, "transition", {"phase": "task", "stage": 2}, 3, 3)
    rc, out = run("match", "--plan", soplan, "--at", "stage", "--stage", "2", cwd=sopen)
    expect(rc == 0 and listed(out) == ["OD-1"], "once the run opens Stage 2, a Stage 2 entry applies", out)
    # Catches: the opening transition keeps the last stage's task, read as the task the run is at.
    rc, out = run("match", "--plan", soplan, "--at", "stage", "--stage", "2", "--task", "2.1", cwd=sopen)
    expect(rc == 1 and "no task: stage 2" in out and "1.1" not in out.split("disagrees")[-1],
           "a stage just opened is at no task, not at the last stage's task", out)

    # Catches: a what-if from another worktree of the repo, which does not hold the run
    # state, falling back to the arguments. The run of this plan decides, wherever it is.
    def worktree_pair(name):
        main = repo(name)
        subprocess.run(["git", "-C", str(main), "-c", "user.name=t", "-c", "user.email=t@example.com",
                        "commit", "-q", "--allow-empty", "-m", "base"], check=True, env=ENV)
        linked = TMP / f"{name}-linked"
        subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", "-b", f"{name}-side",
                        str(linked)], check=True, env=ENV)
        return main, linked

    wmain, wlinked = worktree_pair("wt-main-run")
    wplan = plan("wt-main-run/run-plan.md", {1: ["1.1", "1.2"]}, T12)
    run_at(wmain, "run-plan.md", ("transition", {"phase": "task", "stage": 1, "task": "1.2"}))
    rc, out = run("match", "--plan", wplan, *T12_ARGS, "--task", "1.1", cwd=wlinked)
    expect(rc == 1 and "disagrees" in out,
           "from a linked worktree, the main worktree's run of this plan decides the case", out)
    wmain, wlinked = worktree_pair("wt-linked-run")
    wplan = plan("wt-linked-run/run-plan.md", {1: ["1.1", "1.2"]}, T12)
    run_at(wlinked, str(wplan), ("transition", {"phase": "task", "stage": 1, "task": "1.2"}))
    rc, out = run("match", "--plan", wplan, *T12_ARGS, "--task", "1.1", cwd=wmain)
    expect(rc == 1 and "disagrees" in out,
           "from the main worktree, a linked worktree's run of this plan decides the case", out)
    wmain, wlinked = worktree_pair("wt-two-runs")
    wplan = plan("wt-two-runs/run-plan.md", {1: ["1.1", "1.2"]}, T12)
    third = TMP / "wt-two-runs-third"
    subprocess.run(["git", "-C", str(wmain), "worktree", "add", "-q", "-b", "third", str(third)],
                   check=True, env=ENV)
    run_at(wmain, str(wplan), ("transition", {"phase": "task", "stage": 1, "task": "1.2"}))
    run_at(wlinked, str(wplan), ("transition", {"phase": "task", "stage": 1, "task": "1.1"}))
    rc, out = run("match", "--plan", wplan, *T12_ARGS, "--task", "1.2", cwd=third)
    expect(rc == 2 and listed(out) == [] and "2 worktrees" in out,
           "two runs of this plan in other worktrees: no case, ask the owner", out)
    rc, out = run("match", "--plan", wplan, *T12_ARGS, "--task", "1.2", cwd=wmain)
    expect(rc == 0 and listed(out) == ["OD-1"], "a worktree's own run of the plan decides first", out)

    # Catches: another worktree's run found only by that worktree's absolute plan path. Each
    # worktree holds its own copy of a tracked plan, named relative to the worktree.
    rmain = repo("wt-rel")
    plan("wt-rel/run-plan.md", {1: ["1.1", "1.2"]}, T12)
    subprocess.run(["git", "-C", str(rmain), "add", "run-plan.md"], check=True, env=ENV)
    subprocess.run(["git", "-C", str(rmain), "-c", "user.name=t", "-c", "user.email=t@example.com",
                    "commit", "-q", "-m", "plan"], check=True, env=ENV)
    rlinked = TMP / "wt-rel-linked"
    subprocess.run(["git", "-C", str(rmain), "worktree", "add", "-q", "-b", "wt-rel-side",
                    str(rlinked)], check=True, env=ENV)
    run_at(rmain, "run-plan.md", ("transition", {"phase": "task", "stage": 1, "task": "1.2"}))
    rc, out = run("match", "--plan", "run-plan.md", *T12_ARGS, "--task", "1.1", cwd=rlinked)
    expect(rc == 1 and "disagrees" in out,
           "from a linked worktree, its own copy of the plan finds the main worktree's run", out)
    rc, out = run("match", "--plan", "run-plan.md", "--at", "closeout", cwd=rlinked)
    expect(rc == 1 and "disagrees" in out, "a close-out ask from the linked copy is judged at the run's task", out)

    bare = repo("bare-repo")
    nplan = plan("bare-repo/run-plan.md", {1: ["1.1", "1.2"]}, T12)
    rc, out = run("match", "--plan", nplan, *T12_ARGS, "--task", "1.1", cwd=bare)
    expect(rc == 1 and listed(out) == [] and "disagrees" not in out, "with no run state, --task 1.1 is judged as given", out)
    rc, out = run("match", "--plan", nplan, *T12_ARGS, "--task", "1.2", cwd=bare)
    expect(rc == 0 and listed(out) == ["OD-1"], "with no run state, the arguments decide", out)

    other = repo("other-repo")
    oplan = plan("other-repo/run-plan.md", {1: ["1.1", "1.2"]}, T12)
    plan("other-repo/other-plan.md", {1: ["1.1", "1.2"]}, T12)
    run_at(other, "other-plan.md", ("transition", {"phase": "task", "stage": 1, "task": "1.1"}))
    rc, out = run("match", "--plan", oplan, *T12_ARGS, "--task", "1.2", cwd=other)
    expect(rc == 0 and listed(out) == ["OD-1"], "a run state for another plan leaves the arguments to decide", out)

    done = repo("done-repo")
    dplan = plan("done-repo/run-plan.md", {1: ["1.1", "1.2"]}, T12)
    dplan.write_text(dplan.read_text().replace("**Status:** [ ]", "**Status:** [x]") + "\n**Completed:** 2026-12-01 — done\n")
    run_at(done, "run-plan.md", ("transition", {"phase": "task", "stage": 1, "task": "1.1"}),
           ("finish", {"evidence": "Completed"}))
    rc, out = run("match", "--plan", dplan, *T12_ARGS, "--task", "1.2", cwd=done)
    expect(rc == 0 and listed(out) == ["OD-1"], "a finished run leaves the arguments to decide", out)

    junk = repo("junk-repo")
    jplan = plan("junk-repo/run-plan.md", {1: ["1.1", "1.2"]}, T12)
    (junk / ".claude").mkdir()
    (junk / ".claude" / "plan-progress.json").write_text("{not json")
    rc, out = run("match", "--plan", jplan, *T12_ARGS, "--task", "1.2", cwd=junk)
    expect(rc == 2 and listed(out) == [] and "plan-progress.json" in out,
           "an unreadable state file refuses (exit 2), naming it", out)
    bent = repo("bent-repo")
    tplan = plan("bent-repo/run-plan.md", {1: ["1.1", "1.2"]}, T12)
    run_at(bent, "run-plan.md", ("transition", {"phase": "task", "stage": 1, "task": "1.1"}))
    sf = bent / ".claude" / "plan-progress.json"
    sf.write_text(sf.read_text().replace('"task": "1.1"', '"task": "1.2"'))
    rc, out = run("match", "--plan", tplan, *T12_ARGS, "--task", "1.2", cwd=bent)
    expect(rc == 2 and listed(out) == [] and "plan-progress.json" in out,
           "a snapshot that fails its integrity check refuses (exit 2), naming it", out)

    # --- check ----------------------------------------------------------------------

    rc, out = run("check", two)
    expect(rc == 1 and "two-plan.md:" in out and "Task 1.3" in out, "check reports a task the plan lacks, with its line", out)
    rc, out = run("check", one)
    expect(rc == 1 and "Stage 2" in out, "check reports the B1 entry", out)
    rc, out = run("check", master)
    expect(rc == 1 and "no Sub-plan 9" in out and "names no Sub-plan" in out,
           "check on a master reports a sub-plan its register lacks and an entry naming none", out)
    # Catches the backlog-sweep master's OD-13: check passed an entry naming four
    # Sub-plans, which match then refused at every one of them.
    expect("OD-5" in out and "names more than one Sub-plan; one entry covers one" in out,
           "check on a master refuses an entry naming two Sub-plans, as match would", out)
    stray = plan("stray-plan.md", {1: ["1.1"]}, [
        "- OD-1 — merge — " + Q + " — applies to: close-out",
        "- none — the catalog triggered no question (swept 2026-10-26)",
    ])
    rc, out = run("check", stray)
    expect(rc == 1 and out.count("not an entry line") == 1 and "stray-plan.md:7:" in out,
           "check reports a line that is not an entry; the `none` line is fine", out)
    good = plan("good-plan.md", {1: ["1.1", "1.2"]}, [
        f"- **OD-1** — {MERGE} — {Q} — applies to: close-out (`git merge feat/x`)",
        "- **OD-2** — the remote — ask at execution — applies to: Preflight",
        f"- **OD-3** — run it *(note: Stage 9 mentioned only here)* — {Q} — applies to: Task 1.2",
        f"- **OD-4** — run it — {Q} — applies to: Stage 1 and Task 1.1",
    ])
    rc, out = run("check", good)
    expect(rc == 0, "check passes valid entries; a note before `applies to:` is fine", out)
    rc, out = run("check", none)
    expect(rc == 1 and "no `## Owner decisions` section" in out,
           "check reports a plan with no section: nobody-looked reads differently from nothing-to-ask", out)
    nonep = plan("nonep-plan.md", {1: ["1.1"]}, ["- none — the catalog triggered no question (swept 2026-10-26)"])
    rc, out = run("check", nonep)
    expect(rc == 0, "check passes the `none` line", out)

    # Catches the 2026-11-13 audit's refusals (remote-agents OD-10 'gate', cli-runner
    # OD-20 'master'): check names the entry, its line and the word when the entry is
    # written, not match at the moment the answer is needed.
    worded = plan("worded-plan.md", {1: ["1.1"]}, [
        f"- **OD-1** — merge — {Q} — applies to: the Stage 1 gate",
        f"- **OD-2** — merge — {Q} — applies to: the master close-out",
        f"- **OD-3** — run it — {Q} — applies to: Stage 1 (` `)",
    ])
    rc, out = run("check", worded)
    expect(rc == 1 and "worded-plan.md:7: OD-1:" in out and "cannot place: 'gate'" in out,
           "check reports 'applies to: the Stage 1 gate' with its line and the word", out)
    expect("worded-plan.md:8: OD-2:" in out and "cannot place: 'master'" in out,
           "check reports 'the master close-out' with its line and the word", out)
    expect("worded-plan.md:9: OD-3:" in out and "empty code span" in out,
           "check reports a code span that holds no command", out)

    # --- standing rules: Rule <kind> ------------------------------------------------

    # Catches the stop the 2026-11-17 measurement counted most: a run asking at an event
    # the owner already answered, because an entry could name only one position.
    KINDS = ("unshown-outcome", "wrong-check", "person-check")
    rules = plan("rules-plan.md", {1: ["1.1"], 2: ["2.1"]}, [
        f"- **OD-1** — list it and merge — {Q} — applies to: Rule unshown-outcome",
        f"- **OD-2** — one more round — {Q} — applies to: Rule person-check",
        f"- **OD-3** — {MERGE} — {Q} — applies to: close-out (`git merge feat/x`)",
    ])

    # Claim 1: a standing answer never confirms a command.
    rc, out = run("match", "--plan", rules, "--at", "closeout", "--command", "git merge feat/x")
    expect(rc == 0 and listed(out) == ["OD-3"], "a case with --command lists the command's entry, no Rule entry", out)
    expect("OD-1" in out and "never confirms a command" in out,
           "a Rule entry is refused at a --command case because it never confirms a command", out)
    rc, out = run("match", "--plan", rules, "--at", "closeout", "--require-command")
    expect(rc == 1 and listed(out) == [] and out.count("never confirms a command") == 2,
           "a case with --require-command lists no Rule entry", out)
    for flag in (["--command", "git merge feat/x"], ["--require-command"]):
        rc, out = run("match", "--plan", rules, "--rule", "person-check", *flag)
        expect(rc == 2 and listed(out) == [] and "--rule" in out and "example:" in out,
               f"--rule with {flag[0]} is a usage error (exit 2)", out)

    # Claim 2: --rule lists the entry wherever the run is, and needs no --at.
    rc, out = run("match", "--plan", rules, "--rule", "unshown-outcome")
    expect(rc == 0 and listed(out) == ["OD-1"], "match --rule lists the kind's entry with no --at and no run", out)
    expect("OD-2" in out and "Rule person-check" in out, "an entry for another kind is refused, naming its kind", out)
    expect("OD-3" in out and "not a standing rule" in out, "a position entry is refused at a --rule case", out)
    rc, out = run("match", "--plan", rules, "--at", "stage", "--stage", "1")
    expect(rc == 1 and listed(out) == [] and "pass --rule" in out,
           "a position case without --rule lists no Rule entry", out)
    steps = [("preflight", []),
             ("task", [("transition", {"phase": "task", "stage": 2, "task": "2.1"})]),
             ("gate", [("transition", {"phase": "task", "stage": 2, "task": "2.1"}),
                       ("transition", {"phase": "gate", "stage": 2})]),
             ("close-out", [("transition", {"phase": "closeout"})])]
    for n, (where, st) in enumerate(steps):
        rrepo = repo(f"rule-repo-{n}")
        rplan = plan(f"rule-repo-{n}/rules-plan.md", {1: ["1.1"], 2: ["2.1"]},
                     [f"- **OD-1** — list it and merge — {Q} — applies to: Rule unshown-outcome"])
        run_at(rrepo, "rules-plan.md", *st)
        rc, out = run("match", "--plan", rplan, "--rule", "unshown-outcome", cwd=rrepo)
        expect(rc == 0 and listed(out) == ["OD-1"], f"match --rule lists the entry with the run at {where}", out)

    # Claim 3: check refuses a Rule it cannot read, with the line.
    wrong = plan("wrong-rules-plan.md", {1: ["1.1"]}, [
        f"- **OD-1** — go on — {Q} — applies to: Rule late-merge",
        f"- **OD-2** — go on — {Q} — applies to: Rule person-check at Stage 1",
        f"- **OD-3** — go on — {Q} — applies to: Rule wrong-check (`git merge feat/x`)",
        f"- **OD-4** — go on — {Q} — applies to: Rule person-check and Rule wrong-check",
        f"- **OD-5** — go on — {Q} — applies to: Rule unshown-outcome",
        f"- **OD-6** — stop — {Q} — applies to: Rule unshown-outcome",
    ])
    rc, out = run("check", wrong)
    expect(rc == 1 and "wrong-rules-plan.md:7: OD-1:" in out and "late-merge" in out
           and all(k in out.split("wrong-rules-plan.md:7:")[1].splitlines()[0] for k in KINDS),
           "check refuses an unknown kind with its line and names the three kinds", out)
    expect("wrong-rules-plan.md:8: OD-2:" in out and "beside" in out.split("wrong-rules-plan.md:8:")[1].splitlines()[0],
           "check refuses a Rule beside a Stage, with its line", out)
    expect("wrong-rules-plan.md:9: OD-3:" in out and "beside" in out.split("wrong-rules-plan.md:9:")[1].splitlines()[0],
           "check refuses a Rule beside a command, with its line", out)
    expect("wrong-rules-plan.md:10: OD-4:" in out and "more than one" in out.split("wrong-rules-plan.md:10:")[1].splitlines()[0],
           "check refuses an entry naming two kinds", out)
    expect("wrong-rules-plan.md:11: OD-5:" in out and "wrong-rules-plan.md:12: OD-6:" in out
           and "two entries for Rule unshown-outcome" in out,
           "check refuses two answered entries for one kind in one section, each with its line", out)
    rc, out = run("match", "--plan", wrong, "--rule", "unshown-outcome")
    expect(rc == 1 and listed(out) == [], "match lists neither of two answered entries for one kind", out)
    twice = plan("twice-rules-plan.md", {1: ["1.1"]}, [
        f"- **OD-1** — go on — {Q} — applies to: Rule unshown-outcome",
        "- **OD-2** — stop — ask at execution — applies to: Rule unshown-outcome",
    ])
    rc, out = run("match", "--plan", twice, "--rule", "unshown-outcome")
    expect(rc == 1 and listed(out) == [] and "neither answers" in out,
           "an answer beside an `ask at execution` entry for one kind answers nothing: the run asks", out)
    rc, out = run("check", twice)
    expect(rc == 1 and "twice-rules-plan.md:7: OD-1:" in out and "neither answers" in out,
           "check reports an answer beside an `ask at execution` entry for one kind", out)

    # Claim 4: a master's Rule entry binds every sub-plan; a sub-plan's own replaces it.
    rmaster = TMP / "2026-11-17-r-master-plan.md"
    rmaster.write_text("\n".join([
        "# Master Plan: r", "Date: 2026-11-17", "",
        "## Owner decisions", "",
        f"- **OD-1** — one more round — {Q} — applies to: Rule person-check",
        f"- **OD-2** — file it — {Q} — applies to: Rule wrong-check",
        f"- **OD-3** — list it — {Q} — applies to: Rule unshown-outcome",
        f"- **OD-4** — hold the merge — {Q} — applies to: Rule unshown-outcome in Sub-plan 2",
        "", "## Sub-plans", "",
        "### Sub-plan 1: a", "- **Status:** [ ]", "- **Plan:** ./2026-11-17-r-sub-01-a-plan.md", "",
        "### Sub-plan 2: b", "- **Status:** [ ]", "- **Plan:** ./2026-11-17-r-sub-02-b-plan.md", "",
    ]))
    rsub1 = plan("2026-11-17-r-sub-01-a-plan.md", {1: ["1.1"]}, [
        f"- **OD-1** — stop — {Q} — applies to: Rule wrong-check",
    ], head="# Project Plan: a", extra="Master: ./2026-11-17-r-master-plan.md")
    rsub2 = plan("2026-11-17-r-sub-02-b-plan.md", {1: ["1.1"]}, ["- none — the catalog triggered no question (swept 2026-11-17)"],
                 head="# Project Plan: b", extra="Master: ./2026-11-17-r-master-plan.md")
    for sp in (rsub1, rsub2):
        rc, out = run("match", "--plan", sp, "--rule", "person-check")
        expect(rc == 0 and listed(out) == ["OD-1"] and "r-master-plan.md" in out.split("applies OD-1")[1].splitlines()[0],
               f"a master Rule entry naming no Sub-plan is listed for {sp.name}", out)
    rc, out = run("match", "--plan", rsub1, "--rule", "wrong-check")
    expect(rc == 0 and listed(out) == ["OD-1"] and "a-plan.md:" in out.split("applies OD-1")[1].splitlines()[0]
           and "replaced" in out, "a sub-plan's own Rule entry replaces the master's for that kind", out)
    rc, out = run("match", "--plan", rsub2, "--rule", "wrong-check")
    expect(rc == 0 and listed(out) == ["OD-2"], "the master's entry still binds a sub-plan with no own entry", out)
    rc, out = run("match", "--plan", rsub2, "--rule", "unshown-outcome")
    expect(rc == 0 and listed(out) == ["OD-4"], "a master Rule entry naming the sub-plan replaces the general one", out)
    rc, out = run("match", "--plan", rsub1, "--rule", "unshown-outcome")
    expect(rc == 0 and listed(out) == ["OD-3"], "a master Rule entry naming another sub-plan does not bind this one", out)
    rc, out = run("check", rmaster)
    expect(rc == 0 and "note: no entry" not in out,
           "check passes a master's Rule entries with and without a Sub-plan", out)
    rc, out = run("check", rsub1)
    expect(rc == 0 and "note: no entry" not in out,
           "check counts the kinds a sub-plan inherits from its master", out)

    # Catches the Tier-1 review's Critical: a master entry for the sub-plan that declines
    # (`ask at execution`), or two answers for it, let the general answer through. A
    # named entry replaces the general one whatever it says, so the run asks.
    nmaster = TMP / "2026-11-17-n-master-plan.md"
    nmaster.write_text("\n".join([
        "# Master Plan: n", "Date: 2026-11-17", "",
        "## Owner decisions", "",
        f"- **OD-1** — one more round — {Q} — applies to: Rule person-check",
        "- **OD-2** — ask — ask at execution — applies to: Rule person-check, Sub-plan 2",
        f"- **OD-3** — file it — {Q} — applies to: Rule wrong-check",
        f"- **OD-4** — fix it — {Q} — applies to: Rule wrong-check in Sub-plan 2",
        f"- **OD-5** — file it — {Q} — applies to: Rule wrong-check in Sub-plan 2",
        f"- **OD-6** — list it — {Q} — applies to: Rule unshown-outcome in Sub-plan 2",
        "", "## Sub-plans", "",
        "### Sub-plan 1: a", "- **Status:** [ ]", "- **Plan:** ./2026-11-17-n-sub-01-a-plan.md", "",
        "### Sub-plan 2: b", "- **Status:** [ ]", "- **Plan:** ./2026-11-17-n-sub-02-b-plan.md", "",
    ]))
    nsub1 = plan("2026-11-17-n-sub-01-a-plan.md", {1: ["1.1"]}, ["- none — the catalog triggered no question (swept 2026-11-17)"],
                 head="# Project Plan: a", extra="Master: ./2026-11-17-n-master-plan.md")
    nsub2 = plan("2026-11-17-n-sub-02-b-plan.md", {1: ["1.1"]}, ["- none — the catalog triggered no question (swept 2026-11-17)"],
                 head="# Project Plan: b", extra="Master: ./2026-11-17-n-master-plan.md")
    rc, out = run("match", "--plan", nsub2, "--rule", "person-check")
    expect(rc == 1 and listed(out) == [] and "replaced by the master's OD-2" in out,
           "a master entry declining for the sub-plan replaces the general answer: the run asks", out)
    rc, out = run("match", "--plan", nsub1, "--rule", "person-check")
    expect(rc == 0 and listed(out) == ["OD-1"], "the general answer still binds the other sub-plan", out)
    rc, out = run("match", "--plan", nsub2, "--rule", "wrong-check")
    expect(rc == 1 and listed(out) == [] and "replaced by the master's OD-4" in out,
           "two answers for the sub-plan answer nothing and still replace the general one", out)
    rc, out = run("check", nmaster)
    expect(rc == 1 and "OD-4" in out and "OD-5" in out and "note: no entry for Rule unshown-outcome" in out and out.count("note:") == 1,
           "check on a master notes a kind answered only for one sub-plan", out)
    # Catches the re-review's Important: a decline naming two sub-plans let the general
    # answer through for each of them.
    mmaster = TMP / "2026-11-17-mm-master-plan.md"
    mmaster.write_text("\n".join([
        "# Master Plan: mm", "Date: 2026-11-17", "",
        "## Owner decisions", "",
        f"- **OD-1** — one more round — {Q} — applies to: Rule person-check",
        "- **OD-2** — ask — ask at execution — applies to: Rule person-check, Sub-plan 1, Sub-plan 2",
        f"- **OD-3** — file it — {Q} — applies to: Rule wrong-check",
        "- **OD-4** — ask — ask at execution — applies to: Rule wrong-check",
        "", "## Sub-plans", "",
        "### Sub-plan 1: a", "- **Status:** [ ]", "- **Plan:** ./2026-11-17-mm-sub-01-a-plan.md", "",
        "### Sub-plan 2: b", "- **Status:** [ ]", "- **Plan:** ./2026-11-17-mm-sub-02-b-plan.md", "",
    ]))
    for n in (1, 2):
        sp = plan(f"2026-11-17-mm-sub-0{n}-{'ab'[n - 1]}-plan.md", {1: ["1.1"]},
                  ["- none — the catalog triggered no question (swept 2026-11-17)"],
                  head="# Project Plan: x", extra="Master: ./2026-11-17-mm-master-plan.md")
        rc, out = run("match", "--plan", sp, "--rule", "person-check")
        expect(rc == 1 and listed(out) == [] and "replaced by the master's OD-2" in out,
               f"a decline naming Sub-plans 1 and 2 replaces the general answer for sub-plan {n}", out)
        rc, out = run("match", "--plan", sp, "--rule", "wrong-check")
        expect(rc == 1 and listed(out) == [] and "neither answers" in out,
               f"a general answer beside a general decline answers nothing for sub-plan {n}", out)
    # Catches the second re-review's Important, and the class behind all three review
    # rounds: one entry decides a kind for a sub-plan, or the run asks. A named answer
    # beside a decline naming that Sub-plan among others, or an entry naming two Rules,
    # leaves the run asking, and check reports the answer it would refuse.
    omaster = TMP / "2026-11-17-o-master-plan.md"
    omaster.write_text("\n".join([
        "# Master Plan: o", "Date: 2026-11-17", "",
        "## Owner decisions", "",
        f"- **OD-1** — one more round — {Q} — applies to: Rule person-check, Sub-plan 1",
        "- **OD-2** — ask — ask at execution — applies to: Rule person-check, Sub-plan 1, Sub-plan 2",
        f"- **OD-3** — file it — {Q} — applies to: Rule wrong-check",
        f"- **OD-4** — fix it — {Q} — applies to: Rule wrong-check, Rule unshown-outcome, Sub-plan 2",
        "", "## Sub-plans", "",
        "### Sub-plan 1: a", "- **Status:** [ ]", "- **Plan:** ./2026-11-17-o-sub-01-a-plan.md", "",
        "### Sub-plan 2: b", "- **Status:** [ ]", "- **Plan:** ./2026-11-17-o-sub-02-b-plan.md", "",
    ]))
    osubs = [plan(f"2026-11-17-o-sub-0{n}-{'ab'[n - 1]}-plan.md", {1: ["1.1"]},
                  ["- none — the catalog triggered no question (swept 2026-11-17)"],
                  head="# Project Plan: x", extra="Master: ./2026-11-17-o-master-plan.md") for n in (1, 2)]
    rc, out = run("match", "--plan", osubs[0], "--rule", "person-check")
    expect(rc == 1 and listed(out) == [] and "neither answers" in out,
           "a named answer beside a decline naming the same Sub-plan among others answers nothing", out)
    rc, out = run("check", omaster)
    expect(rc == 1 and "OD-1:" in out and "neither answers" in out,
           "check on the master reports the named answer a wider decline overlaps", out)
    rc, out = run("match", "--plan", osubs[1], "--rule", "wrong-check")
    expect(rc == 1 and listed(out) == [] and "replaced by the master's OD-4" in out,
           "an entry naming two Rules and the Sub-plan still replaces the general answer: the run asks", out)
    rc, out = run("match", "--plan", osubs[0], "--rule", "wrong-check")
    expect(rc == 0 and listed(out) == ["OD-3"], "the general answer binds the sub-plan the refused entry does not name", out)
    rc, out = run("match", "--plan", HERE / "fixtures" / "standing-rules-plan.md",
                  "--rule", "person-check", "--at", "stage")
    expect(rc == 0 and len(listed(out)) == 1, "--rule with --at stage and no --stage still reads the rule", out)

    # Claim 5: a plan with no Rule entry asks as before.
    rc, out = run("match", "--plan", good, "--rule", "person-check")
    expect(rc == 1 and listed(out) == [] and "ask the owner" in out, "match --rule on a plan with no Rule entry exits 1", out)
    rc, out = run("check", good)
    expect(rc == 0 and all(f"note: no entry for Rule {k}" in out for k in KINDS) and out.count("note:") == 3,
           "check on a plan with no Rule entry prints three notes and keeps exit 0", out)
    rc, out = run("check", none)
    expect(rc == 1 and out.count("note: no entry for Rule") == 3,
           "check on a plan with no section prints the three notes and keeps exit 1", out)
    rc, out = run("check", rules)
    expect(rc == 0 and out.count("note: no entry for Rule") == 1 and "Rule wrong-check" in out,
           "check notes only the kinds the plan leaves out", out)

    # person_check: what close-out does about a check only a person can do.
    said = f"- **OD-1** — list it and close over it — {Q} — applies to: Rule person-check"
    pc = plan("person-plan.md", {1: ["1.1"]}, [said])
    rc, out = run("match", "--plan", pc, "--rule", "person-check")
    expect(rc == 0 and listed(out) == ["OD-1"], "person_check: the one entry of the kind is the answer", out)
    rc, out = run("match", "--plan", good, "--rule", "person-check")
    expect(rc == 1 and listed(out) == [], "person_check: with no entry the run asks", out)
    rc, out = run("check", good)
    expect("note: no entry for Rule person-check" in out, "person_check: check notes that the kind is unanswered", out)
    pc2 = plan("person-twice-plan.md", {1: ["1.1"]}, [said, said.replace("OD-1", "OD-2").replace("close over it", "wait")])
    rc, out = run("match", "--plan", pc2, "--rule", "person-check")
    expect(rc == 1 and listed(out) == [], "person_check: two entries of the kind answer nothing", out)
    rc, out = run("match", "--plan", pc, "--rule", "person-checks")
    expect(rc == 2 and "example:" in out, "person_check: a kind outside the three is refused", out)

    # Two kinds older plans carry: they read cleanly, nobody asks for them, and they answer nothing.
    old = plan("retired-plan.md", {1: ["1.1"]}, [
        f"- **OD-1** — one more round — {Q} — applies to: Rule spent-rounds",
        f"- **OD-2** — fix it — {Q} — applies to: Rule outside-defect"])
    rc, out = run("check", old)
    expect(rc == 0 and out.count("note: no entry for Rule") == 3, "check passes a plan with retired kinds", out)
    for k in ("spent-rounds", "outside-defect"):
        rc, out = run("match", "--plan", old, "--rule", k)
        expect(rc == 2 and listed(out) == [], f"an old {k} answer is never listed", out)

    # The shipped fixture the stage gates read.
    fixture = HERE / "fixtures" / "standing-rules-plan.md"
    rc, out = run("check", fixture)
    expect(rc == 0 and "note:" not in out, "the standing-rules fixture passes check with no note", out)
    for k in KINDS:
        rc, out = run("match", "--plan", fixture, "--rule", k)
        expect(rc == 0 and len(listed(out)) == 1, f"the fixture lists one entry for Rule {k}", out)
    rc, out = run("match", "--plan", fixture, "--rule", "no-such-kind")
    expect(rc == 2 and "example:" in out, "--rule takes only the three kinds", out)

    # --- the property: check and match agree ----------------------------------------

    # Catches I4 and every false accept the battery holds: an entry check calls clean
    # must be listed at its own place, and one check flags must refuse everywhere.
    battery = [deny, na, cmd, two, good, one, after, quoted, exact, worded, rules, wrong, twice]
    cases = [["--at", "preflight"], ["--at", "closeout"]] + [["--at", "stage", "--stage", s] for s in "12"] \
        + [["--at", "stage", "--stage", t.split(".")[0], "--task", t] for t in ("1.1", "1.2", "1.3", "2.1")] \
        + [["--rule", k] for k in KINDS]
    cmds = [[], ["--command", "git merge feat/x"], ["--command", "./migrate up"], ["--command", "./deploy"],
            ["--command", "git push --force origin x"], ["--command", "git branch -d x"],
            ["--command", 'rm -rf "my  dir"'], ["--command", "rm -rf '*'"], ["--command", "git merge feat/x"]]
    disagree = []
    for p in battery:
        _, cout = run("check", p)
        flagged = {l.split(": ")[1] for l in cout.splitlines() if l.startswith(p.name + ":") and ": OD-" in l}
        ids = {l.split("**")[1] for l in p.read_text().splitlines() if l.startswith("- **OD-")}
        declined = {i for i in ids if f"**{i}** — " in p.read_text() and
                    "ask at execution" in [l for l in p.read_text().splitlines() if f"**{i}**" in l][0]}
        hits = {}
        for c in cases:
            for k in cmds:
                _, out = run("match", "--plan", p, *c, *k)
                for i in listed(out):
                    hits.setdefault(i, []).append(" ".join(c + k))
        for i in sorted(ids):
            if i in flagged and i in hits:
                disagree.append(f"{p.name} {i}: check flags it but match lists it at {hits[i][0]}")
            if i not in flagged and i not in declined and i not in hits:
                disagree.append(f"{p.name} {i}: check passes it but match lists it nowhere")
    expect(not disagree, "check and match agree on every entry of the battery", "\n".join(disagree))
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print(f"\npassed {passed}, failed {failed}")
sys.exit(1 if failed else 0)
