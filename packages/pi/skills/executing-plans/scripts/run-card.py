#!/usr/bin/env python3
"""Print the run card: where the plan run in flight is, and the calls it needs next.

    python3 run-card.py [--root DIR] [--max-chars N] [--session-transcript FILE]

WHY. A compaction drops the script calls and the skill section a run was working from.
Measured over 13 Claude Code and 11 OpenCode runs (2026-12-09 to 2026-12-21): after one, a
run re-read references and script help or source to learn the same calls again, and one run
sent three stage gates out with no review. This prints them back in one short text.

THE RUN is the one plan-progress.py marks as current from DIR (default: the working
folder): this worktree's run, else the one fresh run among the repo's other worktrees. A
run whose state has not moved for hours (plan-progress.py's STALE_AFTER_H) is left out: it
was probably abandoned, and its calls would change it. So is a state file from before runs
had an owner, whose text nothing vouches for.

WHOSE SESSION. The card's calls change the run, so a hook must not hand it to a session that
is doing something else in the same repo. With --session-transcript, FILE is the session's
transcript, and each write of plan-state.py leaves its receipt there. So of the runs in the
repo's worktrees the card is for the one with the latest receipt in FILE. When FILE holds
none, or cannot be read, only the run in DIR's own worktree is printed.

THE CARD holds the plan, the run id, branch and root, the stage, task and phase, the tasks
done, the gate and its fix rounds, the section of this build's SKILL.md to read next, the
calls that phase uses, and how many owner decisions there are and where. Each call is the
script's own `example:` line, asked of the script itself, with this build's paths and the
run's values put in. Only a plan-state.py payload is built here, for the step its label
names. What is left in <angle brackets> is for the reader to fill. At close-out, a sub-plan's
card also says what its master is owed after `finish`, as `plan-state.py finish` does.

AFTER `finish` the run in DIR's own worktree still gets a short card while its master has work
left: what that is, and the reference that says how. Its own calls are over, so it lists none.
A finished run in another worktree gets none.

LENGTH. At most N characters (default 2400). A call is printed whole or not at all: the
last calls of the phase go first, and the card names what it left out.

IT NEVER WRITES, and with no run to describe or a state it cannot read it prints nothing
and exits 0. Exit 2 only on a wrong argument.

Stdlib only.
"""
import argparse
import concurrent.futures
import importlib.util
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent / "SKILL.md"
FIRST_LINE = "PLAN RUN IN FLIGHT — read this after a compaction"
FINISHED_LINE = "PLAN RUN FINISHED, ITS MASTER PLAN IS NOT — read this after a compaction"
MAX_CHARS = 2400
DESC_CHARS = 120
EXAMPLE_TIMEOUT_S = 4

# phase -> the SKILL.md heading to read next, by its fixed start.
SECTIONS = {"preflight": "## Phase 2", "task": "### Step 3.3", "gate": "### Step 3.5",
            "closeout": "## Phase Close-out", "handoff": "## Context resets",
            "blocked": "## Stop conditions"}

STATE = "plan-state.py"
GATE_ID = re.compile(r"(?<![a-z])s(?:tage)?-?(\d+)(?:-gate)?$", re.I)


class Call:
    """One call of a phase: its label, its script, the arguments that make the script print
    its example, and for plan-state.py the payload."""

    def __init__(self, label, script, args, payload=None):
        self.label, self.script, self.args, self.payload = label, script, args, payload


def gate_of(state, stage):
    """(the recorded gate's id, whether it is this stage's: True, False, or None for an id
    that does not say). The state keeps the last gate named, so at a stage's gate it can
    still be the stage before's. An open round's gate is the current one whatever its id."""
    gate = state.get("gate")
    gid = gate.get("id") if isinstance(gate, dict) else None
    if not isinstance(gid, str):
        return None, False
    m = GATE_ID.search(gid)
    return gid, True if rounds_of(state)["active"] else int(m.group(1)) == stage if m else None


def rounds_of(state):
    rounds = state.get("rounds") if isinstance(state.get("rounds"), dict) else {}
    done, budget = rounds.get("completed"), rounds.get("budget")
    return {"done": done if type(done) is int else 0,
            "budget": budget if type(budget) is int else 0, "active": bool(rounds.get("active"))}


def calls_of(phase, state, stages):
    """The phase's calls, most needed first. stages: the plan's stage numbers, or None."""
    stage = state["stage"]
    context = Call("After a gate's commit, in a call of its own", "context-usage.py", ["--no-such-option"])
    if phase in ("blocked", "handoff"):
        return [Call("The recorded stop", STATE, ["show", "--help"])]
    (gid, mine), rounds = gate_of(state, stage), rounds_of(state)
    if rounds["active"]:
        checks = state["gate"].get("checks") or []
        return [
            Call("After the fix's commit, bind the gate to it", STATE, ["transition", "--help"],
                 {"phase": "gate", "stage": stage,
                  "gate": {"id": gid, "repair_revision": "<commit>", "checks": checks}}),
            Call("Then record what the checks gave", STATE, ["record-verification", "--help"],
                 {"gate_id": gid, "repair_revision": "<commit>",
                  "evidence": "<what ran, and its result>",
                  "checks": {str(c): "<passed or failed>" for c in checks}}),
            Call("Then close the round", STATE, ["complete-round", "--help"], {"gate_id": gid}),
            context]
    if phase == "preflight":
        return [Call("ONLY after every Preflight check has passed: Stage 1 opens", STATE,
                     ["transition", "--help"],
                     {"phase": "task", "stage": 1})]
    if phase == "task":
        return [Call("A task of this stage starts", STATE, ["transition", "--help"],
                     {"phase": "task", "stage": stage, "task": "<N.M>", "task_desc": "<title>"}), context]
    if phase == "closeout":
        return [Call("The last step", STATE, ["finish", "--help"])]
    out = []
    if mine is False:
        gid, mine = f"stage-{stage}", True
        out.append(Call("Name this stage's gate", STATE, ["transition", "--help"],
                        {"phase": "gate", "stage": stage,
                         "gate": {"id": gid, "repair_revision": "<commit>", "checks": ["<check>"]}}))
        rounds = {"done": 0, "budget": 1}
    if mine and rounds["done"] < rounds["budget"]:
        out.append(Call("Only if the gate failed: a fix round starts", STATE, ["begin-round", "--help"],
                        {"gate_id": gid}))
    if stages is None:
        return out + [context]
    after = [n for n in stages if n > stage]
    if after:
        opens = Call("Once the gate is green and committed: the next stage opens", STATE,
                     ["transition", "--help"], {"phase": "task", "stage": min(after)})
        return out + [context, opens]
    return out + [context]


def load(name):
    """A sibling script as a module."""
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def example_of(script, args):
    """The `example:` line `script` prints for `args`, or None."""
    try:
        r = subprocess.run([sys.executable, "-B", str(HERE / script), *args],
                           stdin=subprocess.DEVNULL, capture_output=True, text=True,
                           timeout=EXAMPLE_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return None
    found = [ln for ln in (r.stdout + "\n" + r.stderr).splitlines() if ln.startswith("example: ")]
    return found[-1][len("example: "):] if found else None


def filled(example, call, state, plan, root):
    """An example with this build's paths and the run's values in place of its placeholders."""
    if call.payload is not None:
        example = ("echo " + shlex.quote(json.dumps(call.payload)) + example[example.index(" | "):])
    example = example.replace(f"<planning-plugin>/skills/executing-plans/scripts/{call.script}",
                              shlex.quote(str(HERE / call.script)))
    example = re.sub(r"--expected-revision \d+", f"--expected-revision {state['revision']}", example)
    example = example.replace("--task 1.1", "--task <N.M>")
    example = example.replace("--stage 1", f"--stage {state['stage']}")
    return example.replace("<repo>", shlex.quote(root)).replace("<plan>", shlex.quote(plan))


def call_rows(rows, state, plan, root):
    """[(label, call line, or None when the script gave no example)], in order."""
    asks = {(c.script, *c.args) for c in rows}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(asks)) as pool:
        got = dict(zip(asks, pool.map(lambda a: example_of(a[0], list(a[1:])), asks)))
    out = []
    for c in rows:
        example = got[(c.script, *c.args)]
        out.append((c.label, filled(example, c, state, plan, root) if example else None))
    return out


def section_line(phase):
    """`Read <SKILL.md> § <heading> (line N) …`, or None when the heading is not there."""
    try:
        lines = SKILL.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for n, line in enumerate(lines, 1):
        if line.startswith(SECTIONS[phase]):
            return f"FIRST read {SKILL} § {line.lstrip('# ')} (line {n})."
    return None


def decisions_line(text, plan):
    """How many owner decisions the plan and its master hold, and where."""
    try:
        od = load("owner-decision")
        found = [(len(od.entries(text)[1]), plan)]
        inherited = od.master_entries(text, Path(plan))
        if inherited:
            found.append((len(inherited), str(inherited[0][0])))
    except Exception:
        return None
    held = [f"{n} in {path}" for n, path in found if n]
    if not held:
        return "Owner decisions: 0."
    return f"Owner decisions: {', '.join(held)} § Owner decisions. Read them before asking the owner."


def after_finish_line(pp, plan):
    """What the run's end leaves to do in the plan's master, or None: no master, or a fault."""
    try:
        text = load("closeout_state").after_finish(plan)
    except Exception:
        return None
    return "After `finish`: " + pp.plain(text) + "." if text else None


def finished_run(pp, cwd):
    """(state file, state) of this worktree's finished run when its master still has work left,
    else None: also for a stale one, and for any fault."""
    try:
        state_file = pp.find_state(cwd)
        state = pp.projection_state(state_file) if state_file else None
        if state and state.get("schema_version") == 2 and isinstance(state.get("run_id"), str) \
                and state.get("disposition") == "complete" and pp.stale_hours(state) is None \
                and after_finish_line(pp, pp.pinned_plan_path(state, state_file)):
            return state_file, state
    except Exception:
        pass
    return None


def run_of_session(pp, cwd, transcript, over=None):
    """current_run(), but the run the session drives when its transcript says which. over: the
    finished run it may also have driven, as finished_run() gives it."""
    run = pp.current_run(cwd)
    own = run["state_file"] is not None and run["state_file"] == run["own_state_file"]
    runs = [(run["state_file"], run["state"])] if own and not run["state_error"] else []
    try:
        runs += pp.fresh_runs_elsewhere(run["own_root"])
    except Exception:
        pass                    # the other worktrees cannot be read: this one's run is left
    try:
        found = pp.classify_module().driven_run(transcript, [r for r in runs if in_flight(pp, r[1])] + ([over] if over else []))
    except Exception:
        found = None            # no hooks reader
    if found:
        return dict(run, state_file=found[0], state=found[1], state_error=None,
                    pinned=pp.pinned_plan_path(found[1], found[0]))
    return run if own else dict(run, state=None)


def in_flight(pp, state):
    return state.get("schema_version") == 2 and isinstance(state.get("run_id"), str) \
        and state.get("disposition") != "complete" and pp.stale_hours(state) is None


def finished_card(pp, state_file, state, max_chars):
    """The card of a run that is over while its master is not, or "" when it does not fit."""
    root, plan = str(state_file.parent.parent), str(pp.pinned_plan_path(state, state_file))
    if any(pp.plain(p) != p for p in (root, plan)):
        return ""
    lines = [FINISHED_LINE, f"Plan: {plan}",
             f"Run: {pp.clip(pp.plain(state['run_id']), DESC_CHARS)}, finished, root {root}",
             after_finish_line(pp, plan), f"FIRST read {HERE.parent / 'references' / 'master-plans.md'}, the step named above."]
    try:
        lines.append(decisions_line(pp._read_plan(Path(plan)), plan))
    except (OSError, ValueError):
        pass
    text = "\n".join(ln for ln in lines if ln)
    return text if len(text) <= max_chars else ""


def card(cwd, max_chars, transcript=None):
    """The card's text, or "" when there is no run to describe. transcript: the session's, or
    None when a person asks for the card."""
    pp = load("plan-progress")
    over = finished_run(pp, cwd)
    run = pp.current_run(cwd) if transcript is None else run_of_session(pp, cwd, transcript, over)
    state = run["state"]
    if over and (state is None or state is over[1]):
        return finished_card(pp, *over, max_chars)
    if state is None or run["state_error"] or not in_flight(pp, state):
        return ""
    root, plan = str(run["state_file"].parent.parent), str(run["pinned"])
    if any(pp.plain(p) != p for p in (root, plan)):
        return ""               # a path that cannot be shown as it is cannot be called either
    try:
        text = pp._read_plan(Path(plan))    # a regular file, capped, opened without blocking
    except (OSError, ValueError):
        text = None
    phase = state.get("phase")
    phase = phase if phase in SECTIONS else "task"
    state = dict(state, stage=state["stage"] if type(state.get("stage")) is int else 0)
    if not (isinstance(state.get("task"), str) and pp.TASK_ID_RE.match(state["task"])):
        state["task"] = None

    def short(value):
        return pp.clip(pp.plain(str(value or "")), DESC_CHARS)

    at = [f"Stage {state['stage']}"] if phase != "preflight" else []
    if state["task"]:
        desc = short(state.get("task_desc"))
        at.append(f"Task {state['task']}" + (f" ({desc})" if desc else ""))
    at.append(f"phase {phase}")
    if text is None:
        stages = None
        at.append("the plan could not be read")
    else:
        lines = [line for _, line in load("owner-decision").outside_fences(text)]
        stages = [int(m.group(1)) for m in map(pp.pu.STAGEHDR_RE.match, lines) if m]
        done, total, _ = pp.parse_plan(text, Path(plan))
        at.append(f"{done}/{total} tasks done")
    head = [FIRST_LINE, f"Plan: {plan}",
            f"Run: {short(state.get('run_id'))}, branch {short(state['owner'].get('branch'))}, root {root}",
            "At: " + ", ".join(at)]
    (gid, mine), rounds = gate_of(state, state["stage"]), rounds_of(state)
    if phase == "gate" and mine is None:
        head.append(f"Gate: the last one named is {short(gid)}, whose id does not say its stage. Before "
                    "a fix round, read the state with `show` and name this stage's gate if it is another's.")
    elif gid and mine and (phase == "gate" or rounds["active"]):
        head.append(f"Gate: {short(gid)}, {rounds['done']} of {rounds['budget']} fix rounds used"
                    + (", one open" if rounds["active"] else "") + ".")
    if phase in ("blocked", "handoff"):
        head.append("Stopped on purpose: " + short(pp.blocker_note(state)))
    head += [ln for ln in [section_line(phase)] if ln]
    tail = [ln for ln in [after_finish_line(pp, plan) if phase == "closeout" else None,
                          decisions_line(text, plan) if text is not None else None] if ln]
    intro = ("Calls, each for the step it names. <id> is new per call, --expected-revision is the "
             "last receipt's; fill what is in <>:")

    rows = call_rows(calls_of(phase, state, stages), state, plan, root)
    for keep in range(len(rows), -1, -1):
        shown = [(label, line) for label, line in rows[:keep] if line]
        out = [label for label, line in rows if (label, line) not in shown]
        lines = head + ([intro] if shown else [])
        for label, line in shown:
            lines += [f"{label}:", line]
        if out:
            lines.append(f"Left out: {'; '.join(out)}. The scripts are in "
                         f"{'the same folder' if shown else HERE}; a wrong argument prints the call.")
        lines += tail
        if len("\n".join(lines)) <= max_chars:
            break
    while len("\n".join(lines)) > max_chars and len(lines) > 1:
        lines.pop()
    return "\n".join(lines)[:max_chars]


def positive_int(text):
    try:
        n = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {text!r}")
    if n <= 0:
        raise argparse.ArgumentTypeError(f"must be > 0: {n}")
    return n


class ExampleParser(argparse.ArgumentParser):
    """An argument error ends with `example: <a call this parser accepts>`."""

    def __init__(self, *args, example=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.example = example

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: error: {message}\nexample: {self.example}\n")


def main(argv=None):
    ap = ExampleParser(prog="run-card", description=__doc__.splitlines()[0], example=(
        'python3 <planning-plugin>/skills/executing-plans/scripts/run-card.py --root <repo>'))
    ap.add_argument("--root", default=".", help="the folder to look from (default: this one)")
    ap.add_argument("--max-chars", type=positive_int, default=MAX_CHARS,
                    help=f"the card's longest length (default {MAX_CHARS})")
    ap.add_argument("--session-transcript", metavar="FILE",
                    help="print the run this session's transcript shows it drives, else only this worktree's own")
    args = ap.parse_args(argv)
    try:
        text = card(args.root, args.max_chars, args.session_transcript)
    except Exception:
        text = ""               # no card is better than a traceback in a hook's output
    if text:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
