#!/usr/bin/env python3
"""The verdict of the compaction-card case in scripts/probes/opencode-live-probe.py. No model.

The case holds only when every automatic compaction the session went on from is followed by one
run card, which names the run's task and comes before the session's next answer, and context-usage.py read its limit from that compaction. Without a
compaction nothing was shown, which is an error (2) and not a failure (1). The reviewer case's
verdict is tested in hosts/opencode/tests/test-opencode-reviewer-permissions.py.
"""
import importlib.util
import os
import sys

PROBES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "probes")
sys.path.insert(0, PROBES)
spec = importlib.util.spec_from_file_location("live", os.path.join(PROBES, "opencode-live-probe.py"))
live = importlib.util.module_from_spec(spec)
spec.loader.exec_module(live)

failed = 0


def check(name, ok):
    global failed
    failed += not ok
    print(("PASS" if ok else "FAIL"), name)


said = ("assistant", {})
auto = ("compaction", {"status": "completed", "reason": "auto"})
card = ("synthetic", {"text": f"{live.FIRST_LINE}\nTask 1.1: {live.RUN_TASK}"})
OBSERVED = "verdict=continue limit=900 limit_source=observed"


def judge(seen, usage=OBSERVED):
    rc, lines = live.judge_card(seen, usage)
    return rc, "\n".join(lines)


rc, text = judge([said, auto, card, said])
check("card before the next answer: holds", rc == 0)
check("it prints the three facts", all(x in text for x in (
    "compaction: auto (1 in all)", "card: present after the compaction", "limit_source=observed")))
kept = ("synthetic", {"text": "go on", "metadata": {"source": "plan-continue"}})
for name, seen in (("a second compaction with its card", [auto, card, said, auto, card, said]),
                   ("a compaction the session ended with", [auto, card, said, auto])):
    check(f"{name}: holds", judge(seen)[0] == 0)
for name, seen, usage, want, line in (
    ("a later compaction without a card", [auto, card, said, auto, said], OBSERVED, 1, "MISSING after compaction 2"),
    ("the card twice", [auto, card, card, said], OBSERVED, 1, "card: TWICE after compaction 1"),
    ("a later card late", [auto, card, said, auto, said, card, said], OBSERVED, 1, "LATE after compaction 2"),
    ("the switched-off idle hook continued it", [auto, card, said, kept, said], OBSERVED, 1, "off: 1 time(s)"),
    ("no card", [said, auto, said], OBSERVED, 1, "card: MISSING"),
    ("a card from before the compaction only", [card, said, auto, said], OBSERVED, 1, "card: MISSING"),
    ("card after the next answer", [said, auto, said, card, said], OBSERVED, 1, "card: LATE"),
    ("card never read", [said, auto, card], OBSERVED, 1, "card: never read"),
    ("another run's card", [auto, ("synthetic", {"text": live.FIRST_LINE}), said], OBSERVED, 1, "does not name"),
    ("another added message", [auto, ("synthetic", {"text": "hello"}), said], OBSERVED, 1, "card: MISSING"),
    ("a compaction the user asked for", [("compaction", {"status": "completed", "reason": "manual"}), card, said],
     OBSERVED, 1, "compaction: manual"),
    ("the limit was computed, not observed", [auto, card, said], "limit_source=config", 1, "limit_source=config"),
    ("no verdict was printed", [auto, card, said], "", 1, "limit_source=none"),
    ("no compaction", [said, card, said], OBSERVED, 2, "nothing was shown"),
    ("a compaction that did not finish", [("compaction", {"status": "running", "reason": "auto"}), card, said],
     OBSERVED, 2, "nothing was shown"),
):
    rc, text = judge(seen, usage)
    check(f"{name}: exit {want}", rc == want and line in text)

print(f"\n{failed} check(s) failed" if failed else "\nall checks passed")
sys.exit(1 if failed else 0)
