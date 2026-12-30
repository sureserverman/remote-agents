# When a stage gate fails

One round, then cut back or ask. The rules are in `../SKILL.md` § Fixing; this is their order at a gate.

1. **Sort the findings.** A failed check, a Critical or an Important problem in the project is in the
   round. Everything else is noted in the report. A check, test or script of your own that is wrong
   is corrected once or dropped; it does not use the round.
2. **Reserve the round**: `plan-state.py begin-round` (`execution-state-contract.md`).
3. **For each finding, find the cause first**, then fix that bug and run it through the task's
   Red-Green loop. Note the commit you started from: it is what you go back to.
4. **Look at what the fix broke.** Something that worked and now does not → take the fix out whole,
   back to that commit, and try one different, smaller fix. That breaks something too → take it out
   as well, stop, and tell the owner what does not work.
5. **Re-verify narrowly** (`stage-gate.md` § A review fix does not re-earn the full pass). Only a
   Critical fix sends the reviewer back, over the fix diff alone. Then `complete-round`.
6. **Something is still wrong → cut back.** Take the promise back to the case that works, remove the
   code that served the rest, and say in the gate report what is no longer covered. The gate passes on
   what is left.
7. **Ask instead of cutting** when the cut would drop an Outcome or leave something Critical. Record
   it with `set-blocker`, say plainly what does not work, and recommend one option. The owner decides
   between cutting, re-planning, another round, and shipping with it named.

**There is no second round on the run's own say-so.** A second round mostly repairs the first one's
repair. An owner who asks for one live gets it (`plan-state.py authorize`, quoting them).

**A failure on a device, a live service or a real session** is reproduced on the host first, from what
the failed run left behind: a live re-run costs minutes and confirms a fix, it does not find one.

## The read-only budget projection

```
python3 <planning-plugin>/skills/executing-plans/scripts/plan-progress.py --budget-check
```

Run it from the repo root and read what it printed, not only its exit status: `budget_exhausted:` →
no further round; `state_error:` → the state file is unreadable, which says nothing about the budget;
exit 0 with nothing on stderr → a round is left. Anything else, `can't open file` included, is a
mistyped command: fix it and run it again.
