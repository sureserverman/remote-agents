#!/usr/bin/env python3
"""Contract suite: every host's executing-plans trunk shows the calls it mandates.

    python3 core/skills/executing-plans/tests/test-script-call-contract.py

A call described in prose gets guessed, and guessed again after every handoff. So each built
trunk shows `plan-state.py` `init`, a task `transition` and `finish` with their payloads, and
each is parsed by the script that ships beside that trunk, then run in order in a scratch repo.
`<N>`, the last receipt's revision, is filled with 1 before parsing. The trunk also shows the
`owner-decision.py --rule` call and tells the run to `check` an owner decision it writes, and a
build that ships scripts/host-check.py shows that call.
"""
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
spec = importlib.util.spec_from_file_location("usage_examples", HERE / "test-usage-examples.py")
UE = importlib.util.module_from_spec(spec)
spec.loader.exec_module(UE)

TRUNKS = {build: build / "skills/executing-plans/SKILL.md" for build in UE.BUILDS}
PREFIX = "python3 <planning-plugin>/skills/executing-plans/scripts/"
CALL = re.compile(r"(?:echo '[^'\n]*' \| )?" + re.escape(PREFIX) +
                  r"plan-state\.py (?=[a-z])[^`\n]*--repo[^`\n]*")
CHECK_RULE = re.compile(
    r"mid-run answer into `## Owner decisions`, run\s+"
    r"`python3 <planning-plugin>/skills/executing-plans/scripts/owner-decision\.py check <plan>`"
    r"\s+and fix the entry until it exits 0")
# The standing-rule call: § Stop conditions shows it literally, `<kind>` typed by the run.
RULE_CALL = re.compile(re.escape(PREFIX) + r"owner-decision\.py match --plan <plan> --rule <kind>")
HOST_CHECK = re.compile(r"python3 <planning-plugin>/scripts/host-check\.py[^`\n]*")
KINDS_RE = re.compile(r"(?m)^KINDS = \(([^)]*)\)")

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
        print("        | " + str(detail)[:900].replace("\n", "\n        | "))


def parsed(build, script, call):
    """(namespace dict, None) when the script's own parser accepts the call, else (None, why)."""
    rel = f"skills/executing-plans/scripts/{script}.py"
    stdin, words, why = UE.call_of(call, rel)
    if why:
        return None, why
    if stdin is not None:
        try:
            json.loads(stdin)
        except ValueError as e:
            return None, f"its stdin payload is not JSON ({e}): {stdin}"
    words = ["1" if w == "<N>" else w for w in words]
    r = UE.wrapped("parse", build / rel, words)
    if r.returncode != 0 or not r.stdout.startswith("PARSED "):
        return None, f"refused by {script}.py: {r.stderr.strip()[-300:]}"
    return json.loads(r.stdout[len("PARSED "):]), None


def run_state_calls(build, seen):
    """init, the task transition and finish, as the trunk shows them, run in order."""
    script = build / "skills/executing-plans/scripts/plan-state.py"
    rel = "skills/executing-plans/scripts/plan-state.py"
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp)
        UE.git_repo(repo)
        plan = repo / "fixture-plan.md"
        plan.write_text(UE.PLAN_FIXTURE)
        revision = 0
        for op in ("init", "transition", "finish"):
            stdin, words, _ = UE.call_of(seen[("plan-state", op)], rel)
            fill = {"<plan>": str(plan), "<repo>": str(repo), "<id>": f"contract-{op}",
                    "<N>": str(revision)}
            words = [fill.get(w, w) for w in words]
            stdin = stdin.replace("<plan>", str(plan))
            stdin = re.sub(r"<([^<>]*)>", r"\1", stdin)     # an unfilled field is refused
            r = subprocess.run([sys.executable, str(script), *words], input=stdin,
                               capture_output=True, text=True, timeout=60)
            try:
                receipt = json.loads(r.stdout)
            except ValueError:
                receipt = {}
            if r.returncode != 0 or receipt.get("status") != "ok":
                return False, f"`{op}` as the trunk shows it fails when run: {r.stdout}{r.stderr}"
            revision = receipt["revision"]
            if op == "transition":      # close-out writes the closing line before its last call
                plan.write_text(plan.read_text() + "\n**Completed:** 2026-12-01 \u2014 commits: abc1234\n")
    return True, "init, the task transition and finish, as shown, run in order"


def main():
    for build, trunk in TRUNKS.items():
        label = str(trunk.relative_to(REPO))
        if not trunk.is_file():
            bad(f"{label}: missing")
            continue
        text = trunk.read_text()
        calls = [m.group(0).rstrip() for m in CALL.finditer(text)]
        seen = {}
        for call in calls:
            script = "plan-state"
            ns, why = parsed(build, script, call)
            if why:
                bad(f"{label}: a call the trunk shows is refused: {call}", why)
                continue
            key = ns.get("operation")
            seen.setdefault((script, key), call)
        want = [("plan-state", "init"), ("plan-state", "transition"), ("plan-state", "finish")]
        for script, op in want:
            if (script, op) in seen:
                ok(f"{label}: shows a `{script}.py {op}` call its script accepts")
            else:
                bad(f"{label}: shows no `{script}.py {op}` call with --repo",
                    "\n".join(calls) or "(no calls found)")
        transition = seen.get(("plan-state", "transition"), "")
        if transition and '"task":' not in transition:
            bad(f"{label}: its transition call is not a task transition", transition)
        if all(("plan-state", op) in seen for op in ("init", "transition", "finish")):
            good, msg = run_state_calls(build, seen)
            (ok if good else bad)(f"{label}: {msg}")
        # Catches a trunk that names the standing rules in prose and leaves the run to
        # guess the call, or shows one the script refuses (each kind filled in turn).
        stops = " ".join(text.split("## Stop conditions", 1)[-1].split("\n## ", 1)[0].split())
        rule = RULE_CALL.search(stops)
        script = build / "skills/executing-plans/scripts/owner-decision.py"
        km = KINDS_RE.search(script.read_text()) if script.is_file() else None
        kinds = re.findall(r'"([^"]+)"', km.group(1)) if km else []
        if not rule:
            bad(f"{label}: § Stop conditions shows no `owner-decision.py match --plan <plan> --rule <kind>` call")
        elif len(kinds) != 3:
            bad(f"{label}: the owner-decision.py beside it declares {len(kinds)} kinds", kinds)
        else:
            refused = []
            for kind in kinds:
                words = UE.call_of(rule.group(0).replace("<kind>", kind), "skills/executing-plans/scripts/owner-decision.py")[1]
                r = UE.wrapped("parse", script, words)
                if r.returncode != 0 or not r.stdout.startswith("PARSED "):
                    refused.append(f"{kind}: {r.stderr.strip()[-200:]}")
            if refused:
                bad(f"{label}: owner-decision.py refuses the trunk's --rule call", "\n".join(refused))
            else:
                ok(f"{label}: § Stop conditions shows the --rule call, accepted for each of the three kinds")
        host_check = build / "scripts/host-check.py"
        if "host-check.py" in text and not host_check.is_file():
            bad(f"{label}: it runs scripts/host-check.py, and the build does not ship it")
        elif host_check.is_file():
            shown = HOST_CHECK.search(text)
            words = shown.group(0).split()[2:] if shown else []
            r = UE.wrapped("parse", host_check, words) if shown else None
            if not shown:
                bad(f"{label}: ships scripts/host-check.py, and shows no call of it")
            elif r.returncode != 0 or not r.stdout.startswith("PARSED "):
                bad(f"{label}: host-check.py refuses the call it shows: {shown.group(0)}", r.stderr)
            else:
                ok(f"{label}: shows a `host-check.py` call its script accepts")
        if CHECK_RULE.search(" ".join(text.split())):
            ok(f"{label}: tells the run to check an owner decision it writes")
        else:
            bad(f"{label}: does not tell the run to run `owner-decision.py check <plan>` "
                "after writing an owner's mid-run answer")
    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed or not passed else 0


if __name__ == "__main__":
    sys.exit(main())
