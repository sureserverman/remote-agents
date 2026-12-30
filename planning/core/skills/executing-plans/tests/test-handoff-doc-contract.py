#!/usr/bin/env python3
"""Contract: the handoff procedure's text agrees with the v2 envelope reader.

Checked on every copy of session-handoff.md:

1. "## On `handoff`" writes the block with `handoff-envelope.py checkpoint`, passing
   the id, the plan, the next locator and the reason. The tool puts each field at a
   line start, last in the file, and demotes older blocks; a hand-written block
   could share a line or sit mid-file, and the successor's verify reads the wrong one.
2. "## Adopting a handoff", where a copy carries it, resumes the owned run before it
   runs `accept`. handoff_v2.outcome requires a destination-owned working run before
   it claims the id, so an accept placed before the resume is refused
   (run-not-runnable); a version-1 accept does not read the run, so the order is the
   doc's to keep.

And on every doc that mentions the block (core, hosts, packages, docs):

3. No hand-written block: no `**RESUME HERE (` template line, and no instruction
   to append or write a RESUME HERE block by hand.
4. Every copy of session-handoff.md that holds "## On `handoff`" runs `checkpoint`.
5. One placement rule: no doc puts the block in the master file (MASTER_PLACE, read on
   whitespace-folded text), every copy of master-plans.md and session-handoff.md carries
   the same sentence for a same-root sub-plan boundary (PLACEMENT), and every
   session-handoff.md copy the one for another root (OTHER_ROOT).
6. Nothing is left running: every close-out.md, task-execution.md and session-handoff.md
   copy, and every doc that names the block's `running:` line, says to stop every
   background shell, monitor and agent, whether or not its result was used, in one
   passage; and no doc keeps the exception that let unused work run on (it raised
   Claude's exit dialog at the predecessor's /exit, and the supervisor's stop never
   answered it).
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
CHECKPOINT_FLAGS = ('--handoff-id', '--plan', '--next', '--reason')
# The block placed in the master: under its register entry (the 2026-12-19 wording, built
# from parts so this file is not a hit for the plan's grep of it), or "the block goes in
# the master". Matched on whitespace-folded text, so a line wrap cannot hide it.
MASTER_PLACE = re.compile(r'(?:under|beneath|below|into|in)\s+the\s+(?:master(?:\'s)?\s+)?'
                          r'register' + r'\s+entry'
                          r'|block\s+(?:goes|is\s+written|sits|belongs)\s+(?:in|into|under)\s+the\s+master\b')
OTHER_ROOT = 'In another root the block goes in the closing sub-plan'
STOP_ALL = 'whether or not its result was used'
RUN_ON = re.compile(r'stop each whose result was used|name each one still running|one still running is named|Exit 1 → name each one in the report')
RESUME_HELD = ("If it prints `resume-held`, there is no envelope and this root's held run names the id: the lines "
               "after it are the block's fields, and step 2's checks have passed. Take the plan from the `plan:` "
               "line and go on at step 3.")
# Step 5's two closing lines: what `ready` printed decides, and nothing says who resumes.
CLOSING = ('Handoff <id> is published: <the path ready printed>.',
           'Handoff <id> is not published: <what ready printed>. To go on, type in a fresh session: '
           'execute the plan <absolute plan path>')
PLACEMENT = 'At a sub-plan boundary in this same root, the block goes in the next sub-plan'
TEMPLATE_LINE = re.compile(r'^\s*(?:\*\*)?RESUME HERE \(', re.M)
# An instruction to make the block by hand: a verb, up to four words, then the block. Only
# a clause that forbids it ("never write it by hand") is let through.
HAND_WRITE = re.compile(r"\b(?:[Aa]ppend|[Ww]rite|[Aa]dd|[Pp]aste|[Pp]ut|[Ii]nsert|[Cc]opy|[Ee]dit|[Ff]ill)\b"
                        r"(?:\s+[\w'`]+){0,4}?\s+`?RESUME HERE`?\s+(?:block|section|heading)")
FORBIDS = re.compile(r'\bnever\b[^.;:]*$')
passed = failed = 0


def check(name, cond, detail=''):
    global passed, failed
    if cond:
        passed += 1
        print(f'ok   {name}')
    else:
        failed += 1
        print(f'FAIL {name}{": " + detail if detail else ""}')


def section(text, heading_prefix):
    start = text.find(heading_prefix)
    if start < 0:
        return None
    end = text.find('\n## ', start + 1)
    return text[start:] if end < 0 else text[start:end]


copies = [ROOT / 'core/skills/executing-plans/references/session-handoff.md']
copies += sorted(ROOT.glob('hosts/*/overrides/skills/executing-plans/references/session-handoff.md'))
carrying = [p for p in copies if '## Adopting a handoff (`--adopt-handoff' in p.read_text()]
check('the core copy carries the adoption procedure', carrying[:1] == copies[:1])
for path in copies:
    check(f'{path.relative_to(ROOT)}: carries the adoption procedure (every host ships the handoff)',
          path in carrying)
# session-handoff.md sends a final-boundary request to close-out.md's `finished` command, and
# a cross-root boundary to its hold-and-ready: each host's close-out copy must carry both.
closeouts = [ROOT / 'core/skills/executing-plans/references/close-out.md']
closeouts += sorted(ROOT.glob('hosts/*/overrides/skills/executing-plans/references/close-out.md'))
for path in closeouts:
    flat = ' '.join(path.read_text().split())
    check(f'{path.relative_to(ROOT)}: carries the finished command after completion',
          '## Answering a pending request after completion' in path.read_text()
          and 'handoff-envelope.py finished' in flat)
    check(f'{path.relative_to(ROOT)}: holds a fresh run and publishes ready at a boundary',
          'publish `ready`' in flat and 'no supervisor reads' not in flat)
opencode = ROOT / 'hosts/opencode/overrides/skills/executing-plans/references/session-handoff.md'
check('the OpenCode copy names the skill as OpenCode invokes it',
      'run `executing-plans` with `--adopt-handoff <id>`' in ' '.join(opencode.read_text().split()))

for path in copies:
    rel = path.relative_to(ROOT)
    text = path.read_text()
    on_handoff = section(text, '## On `handoff`') or ''
    cmd = re.search(r'handoff-envelope\.py checkpoint\b(.*?)```', on_handoff, re.S)
    check(f'{rel}: On handoff writes the block with checkpoint', cmd is not None)
    for flag in CHECKPOINT_FLAGS:
        check(f'{rel}: the checkpoint command passes {flag}', bool(cmd) and flag in cmd.group(1))
    check(f'{rel}: names the closing sub-plan for another root',
          OTHER_ROOT in ' '.join(text.split()))

BUILT = [ROOT / 'plugins' / h / 'planning/skills/executing-plans/references/session-handoff.md'
         for h in ('claude', 'codex', 'grok', 'antigravity')]
BUILT.append(ROOT / 'packages/opencode/skills/executing-plans/references/session-handoff.md')
BUILT.append(ROOT / 'packages/pi/skills/executing-plans/references/session-handoff.md')
for path in BUILT:
    rel = path.relative_to(ROOT)
    on = section(path.read_text(), '## On `handoff`') or ''
    step5 = ' '.join(on[on.find('\n5. '):on.find('**From step 3 on')].split())
    for line in CLOSING:
        check(f'{rel}: step 5 gives the closing line "{line[:34]}…"', line in step5, step5[:300])
    check(f'{rel}: step 5 claims nothing about a supervisor',
          bool(step5) and not re.search(r'picked (?:it |the handoff )?up|no supervisor', step5, re.I), step5[:300])

for path in carrying:
    rel = path.relative_to(ROOT)
    text = path.read_text()
    adopt = section(text, '## Adopting a handoff (`--adopt-handoff') or ''
    resume = adopt.find('plan-state.py set-blocker')
    accept = adopt.find('handoff-envelope.py accept')
    step1 = ' '.join(adopt[adopt.find('1. **Find the plan.**'):adopt.find('2. **Verify.**')].split())
    check(f'{rel}: step 1 says what resume-held means', RESUME_HELD in step1, step1[-300:])
    check(f'{rel}: adoption resumes the run (set-blocker) before accept',
          0 <= resume < accept, f'set-blocker at {resume}, accept at {accept}')

mentions = sorted(p for d in ('core', 'hosts', 'packages', 'docs')
                  for p in (ROOT / d).rglob('*.md') if 'RESUME HERE' in p.read_text())
check('the sweep finds the docs that mention the block', len(mentions) >= 10, f'{len(mentions)} found')
for path in mentions:
    rel = path.relative_to(ROOT)
    text = path.read_text()
    tpl = TEMPLATE_LINE.findall(text)
    check(f'{rel}: no hand-written RESUME HERE template', not tpl, f'{len(tpl)} template line(s)')
    flat = ' '.join(text.split())
    hand = [m.group(0) for m in HAND_WRITE.finditer(flat)
            if not FORBIDS.search(flat[max(0, m.start() - 120):m.start()])]
    check(f'{rel}: no instruction to write the block by hand', not hand, repr(hand[:2]))
    if path.name == 'session-handoff.md' and '## On `handoff`' in text:
        check(f'{rel}: On handoff runs checkpoint', 'handoff-envelope.py checkpoint' in text)

for d in ('core', 'hosts', 'packages', 'docs'):
    for path in sorted((ROOT / d).rglob('*.md')):
        hit = MASTER_PLACE.search(' '.join(path.read_text().split()))
        check(f'{path.relative_to(ROOT)}: no block placed in the master file',
              hit is None, hit.group(0) if hit else '')

placed = sorted(p for d in ('core', 'hosts', 'packages') for p in (ROOT / d).rglob('*.md')
                if p.name in ('master-plans.md', 'session-handoff.md')
                and 'skills/executing-plans/references' in str(p))
check('the placement sweep finds master-plans.md and session-handoff.md copies',
      {p.name for p in placed} == {'master-plans.md', 'session-handoff.md'})
for path in placed:
    flat = ' '.join(path.read_text().split())
    check(f'{path.relative_to(ROOT)}: names the next sub-plan for a same-root boundary', PLACEMENT in flat)

every_md = sorted(p for d in ('core', 'hosts', 'packages') for p in (ROOT / d).rglob('*.md'))
STOP_NAMES = ('close-out.md', 'task-execution.md', 'session-handoff.md')
stop_docs = [p for p in every_md if '`running:`' in p.read_text()
             or (p.name in STOP_NAMES and 'skills/executing-plans/references' in str(p))]
check('the sweep finds every close-out, task-execution and session-handoff copy',
      {p.name for p in stop_docs} >= set(STOP_NAMES) and len(stop_docs) >= 9, f'{len(stop_docs)} found')


def stops_all(flat):
    """STOP_ALL with shell, monitor and agent in the 300 characters before it."""
    for m in re.finditer(re.escape(STOP_ALL), flat):
        before = flat[max(0, m.start() - 300):m.start()]
        if all(w in before for w in ('shell', 'monitor', 'agent')):
            return True
    return False


for path in stop_docs:
    flat = ' '.join(path.read_text().split())
    check(f'{path.relative_to(ROOT)}: stops every background task whether or not its result was used',
          stops_all(flat))
for path in every_md:
    flat = ' '.join(path.read_text().split())
    hit = RUN_ON.search(flat)
    check(f'{path.relative_to(ROOT)}: no exception that lets background work run on',
          hit is None, hit.group(0) if hit else '')

print(f'\n{passed} passed, {failed} failed')
sys.exit(1 if failed else 0)
