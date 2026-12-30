#!/usr/bin/env python3
"""Every program that reads a plan agrees on which of its lines are live.

    python3 core/skills/executing-plans/tests/test-live-lines.py

A line in a closed code fence is an example. A program that only counts lines opening with
three marks loses its place at a `~~~` block holding one, at a longer fence, or at a line that
starts with inline code, and then hides every line after it. So each trap below stands before a
live item, and each reader must see that item and nothing inside the trap. The last check is the
class: a script that tracks a fence by itself is named, so a new one cannot bring the fault back.
"""
import importlib.util
import re
import sys
from datetime import date
from pathlib import Path

CORE = Path(__file__).resolve().parents[3]
failures = []


def check(cond, msg):
    print(f"  {'ok' if cond else 'FAIL'}: {msg}")
    if not cond:
        failures.append(msg)


def load(rel):
    path = CORE / rel
    sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location(re.sub(r"\W", "_", path.stem), path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


X, S = "skills/executing-plans/scripts/", "skills/"
pp = load("lib/plan_parser.py")
envelope, dest = load(X + "handoff-envelope.py"), load(X + "handoff_destination.py")
dispatch, migrate = load(S + "planning-projects/scripts/validate-dispatch.py"), load(S + "migrating-plans/scripts/plan-migrate.py")
maturity = load(S + "project-maturity/scripts/maturity-get.py")
closeout = load(X + "closeout_state.py")

print("the rule, on the lines alone")
# name: (lines, what is live, what is live where an unclosed one hides the rest; None = the same)
RULE = {
    "a fence": (["```", "a", "```", "b"], ["", "", "", "b"], None),
    "another mark inside": (["~~~", "```", "~~~", "b"], ["", "", "", "b"], None),
    "a shorter fence inside": (["````", "```", "````", "b"], ["", "", "", "b"], None),
    "a longer line closes": (["```", "a", "`````", "b"], ["", "", "", "b"], None),
    "a mark with words after it does not close": (["```", "``` x", "```", "b"], ["", "", "", "b"], None),
    "inline code at a line start": (["```run``` x", "b"], ["```run``` x", "b"], None),
    "a tilde fence's words may hold a backtick": (["~~~ a`b", "x", "~~~", "b"], ["", "", "", "b"], None),
    "a fence opened on a bullet": (["- ```sh", "  a", "  ```", "b"], ["", "", "", "b"], None),
    "an unclosed fence": (["a", "```", "b"], ["a", "```", "b"], ["a", "", ""]),
    "a comment": (["<!--", "a", "", "-->", "b"], ["", "", "", "", "b"], None),
    "a comment inside a line": (["x <!-- y --> z"], ["x  z"], None),
    "two comments in a line": (["x <!-- y --> z <!-- w -->"], ["x  z "], None),
    "a comment over a wrapped line": (["x <!-- y", "z --> w"], ["x ", " w"], None),
    "a comment mark in a code span": (["`<!--` a", "b -->"], ["`<!--` a", "b -->"], None),
    "a comment mark in prose stops at the paragraph": (["x <!-- y", "", "z -->"], ["x <!-- y", "", "z -->"], None),
    "a comment mark in prose stops at the bullet": (["- x <!-- y", "- z -->"], ["- x <!-- y", "- z -->"], None),
    "an unclosed comment": (["<!-- a", "b"], ["<!-- a", "b"], ["", ""]),
    "a fence inside a comment": (["<!--", "```", "-->", "b"], ["", "", "", "b"], None),
    "a comment mark inside a fence": (["```", "<!--", "```", "b"], ["", "", "", "b"], None),
}
live = getattr(pp, "live_lines", None)
check(live is not None, "lib/plan_parser.py has live_lines")
for name, (lines, shown, hidden) in RULE.items():
    if live:
        got = live("\n".join(lines)), live("\n".join(lines), unclosed_hides=True)
        check(got == (shown, hidden or shown), f"{name} ({got})")
if live:
    check(live("<!--\na\n-->", comments=False) == ["<!--", "a", "-->"], "comments=False leaves comments in")

for lines in (["a", ""], ["", ""], [], ["```", "", "```", ""]):
    check(len(envelope._fenced(lines)) == len(lines), f"handoff-envelope keeps every line of {lines}")

print("every reader, behind every trap")
TRAPS = {
    "a plain fence": "```\n{}\n```\n",
    "a tilde fence holding a backtick mark": "~~~\n```\n{}\n~~~\n",
    "a long fence holding a short mark": "````\n```\n{}\n````\n",
    "a line starting with inline code": "```run``` is the call\n",
    "a fence opened on a bullet": "- ```sh\n  {}\n  ```\n",
    "a fence whose inner mark carries words": "```\n``` sh\n{}\n```\n",
}
FAKE = "### Task 9.9: an example"
TASK = "### Task 1.2: live\n- **Status:** [ ]\n- **Dispatch:** YES\n"
PLAN = "# Project Plan: x\n\n## Stage 1: one\n\n### Task 1.1: first\n- **Status:** [ ]\n\n{}\n" + TASK
HANDOFF = "**RESUME HERE (2026-12-23):**\nhandoff_id: {}\n"
READERS = {
    "validate-dispatch": lambda t: re.findall(r"(?m)^### Task (\S+):", "\n".join(dispatch._unfenced(PLAN.format(t)))),
    "handoff_destination": lambda t: re.findall(r"(?m)^### Task (\S+):", "\n".join(dest.visible_lines(PLAN.format(t)))),
    "plan-migrate": lambda t: [x["id"] for s in migrate.structure(PLAN.format(t))["stages"] for x in s["tasks"]],
}
for trap, text in TRAPS.items():
    for name, read in READERS.items():
        try:
            got = read(text.format(FAKE))
        except Exception as e:  # noqa: BLE001 — a reader that dies is a failure with its reason
            got = repr(e)
        check(got == ["1.1", "1.2"], f"{name}, {trap}: Tasks 1.1 and 1.2 and no example ({got})")
    last = envelope.last_block(HANDOFF.format("h-old") + "\n" + text.format("x") + "\n" + HANDOFF.format("h-new"))
    check(last is not None and "handoff_id: h-new" in last, f"handoff-envelope, {trap}: the last block is the live one ({last})")
    axes = maturity.parse(text.format("## Security") + "\n## Testing\n- [x] claim: a 2026-12-01\n", date(2026, 12, 23))[0]
    seen = [a for a, v in axes.items() if v["seen"]]
    check(seen == ["testing"], f"maturity-get, {trap}: only the live section is seen ({seen})")
    example = text.format("- **Status:** [x] an example")
    codes = [c for c, *_ in pp.contract_warnings("# Plan: x\n\n" + example + "\n- **Status:** [!]\n")]
    said = closeout.closeout_state("# Plan: x\n\n" + text.format("**Completed:** 2026-12-01 — x") + "\n**Abandoned:** 2026-12-01 — y\n")
    check(said == "abandoned", f"closeout_state, {trap}: the live line decides ({said})")
    said = closeout.closeout_state("# Plan: x\n\n" + text.format("**Abandoned:** 2026-12-01 — y") + "\n")
    check(said == "open", f"closeout_state, {trap}: an example closes nothing ({said})")
    want = (["MARKER-IN-FENCE"] if "{}" in text else []) + ["STATUS-OUT-OF-CONTRACT"]
    check(codes == want, f"contract_warnings, {trap}: {want} ({codes})")

print("the class")
OWN = {"lib/plan_parser.py",                              # the rule
       X + "owner-decision.py",                           # the same rule over its own line splitter, which refuses other breaks
       X + "handoff-envelope.py",                         # refuses a note that opens a fence, no state kept
       S + "planning-projects/scripts/validate-gate-checks.py"}  # a mark ends a wrapped check, no state kept
found = {str(p.relative_to(CORE)) for p in CORE.rglob("*.py")
         if not {"tests", "test-fixtures", "__pycache__"} & set(p.parts)
         and any(re.search(r"```|~~~|`\{3|~\{3", line) and re.search(r"re\.|startswith|\bin \(|==", line)
                 for line in p.read_text(encoding="utf-8").splitlines())}
check(found == OWN, f"no script tracks a fence by itself ({sorted(found ^ OWN)})")

if failures:
    print(f"\nFAILED — {len(failures)} check(s)")
    sys.exit(1)
print("\nOK — one rule says which lines are live")
