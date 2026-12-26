"""closeout_state.py — whether a plan is closed out, and how: one definition for this plugin's
readers (`plan-state.py finish`, the turn-end hook, the progress bar, the register check, the handoff
checks and the plan migrator). plan_parser.py's own patterns are looser; other plugins use those.

closeout_state() gives one of four words:

    abandoned           an `**Abandoned:** <why>` line stands, whatever else does
    completed           a `**Completed:** <date> — …` line stands, and every stage-gate box ran or
                        its block is accepted by a `**Blocked-accepted:** <date> — <why>` line
    blocked-unaccepted  a `**Completed:**` line stands over a `[~]` gate box, or a sub-plan that
                        cannot be read, and nobody accepted it
    open                neither line stands

A line stands when a reader of the plan sees it as the plan's own: written `**Completed:**` (or
the documented heading `## Completed:`), at column 0, outside a code block and a comment, with
text after its colon. A block or comment nobody closed hides what follows, as it does on the
page. `Completed: tasks 1.1 and 1.2` without the stars is a progress note, not a closing line.

A box is a stage-gate box unless it stands where the format puts other boxes: under a `## Preflight`
or `## Deferred` heading, alone or with "checks", "items" or "list", or with words after a colon, a
dash or a bracket (`### Deferred device checks` is no such heading), a `### Task N.M:` or a master's `### Sub-plan N:`, down to the next heading of that level; a task also ends at a `---` line and at its first heading or bold label that names a gate.
The plan's title is none of these. So a gate counts whatever its heading says and however it is
underlined. Any list marker makes a box. `[~]` is blocked, a remark after the `~` included (`[~ N/A]`),
`[x]` is done, and every other one is open, however long its text; a path or a number after the
`~` (`[~/a/path]`, `[~5 min]`) makes it no `[~]`.

For a master, a `[~]` counts from its own gates, its Sub-plan entries' `**Gate:**` checks
included, and from the sub-plans it links, except from one that is abandoned or whose own block
is accepted. A sub-plan nobody could read (no link, a dead one, no permission,
over the size limit) blocks the same way: what was not read was not proven. Not seen here: a
gate's check filed under such a Preflight or Deferred heading (`### Deferred: device checks`), one among a
task's steps, one in a `>` quote, a check written as prose with no box, a gate box left `[ ]`
(the gate report names it), and whether what a line says is true.

Stdlib only.
"""
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "staged_planning_plan_parser", Path(__file__).resolve().parents[3] / "lib" / "plan_parser.py")
_pp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_pp)


_re = _pp.re
COMPLETED = _re.compile(r"^(?:(?:##\s+)?\*\*Completed:\*\*|##\s+Completed:)\s*(.+)$")
MARKERS = {"abandoned": _pp.ABANDONED_RE, "completed": COMPLETED, "accepted": _pp.BLOCKED_ACCEPTED_RE}
HEADING = _re.compile(r"^ {0,3}(#{1,6})\s+(.*)$")
UNDERLINE = _re.compile(r"^ {0,3}(=+|-+)\s*$")
NOT_TEXT = _re.compile(r"^\s*(?:$|[-*+>|#]|\d+[.)]\s)")      # a line that underlining makes no heading
ELSEWHERE = _re.compile(r"[\s*_\d.)]*(?:(Preflight|Deferred)(?:\s+(?:checks?|items?|list|checklist))?[\s*_#]*(?:$|[:(—–-])|(Task)\b)", _re.I)
A_TASK = _re.compile(r"[\s*_\d.)]*Task\s+[\w.]+\s*(?:\([^)]*\)\s*)?[:—–-]", _re.I)
ENTRY = _re.compile(r"[\s*_]*(Sub-?plan\s+(?:\d+|[A-Z])\b(?=[\s*_#]*(?:$|[:(—–-])).{0,40})", _re.I)
NAMES_A_GATE = _re.compile(r"\bgates?\b", _re.I)
IS_A_GATE = _re.compile(r"[\s*_]*(?:(?:Stage|Final|Master)\b.*)?\bgate\b(?!-)", _re.I)
BOLD_GATE = _re.compile(r"^\s*(?:[-*+]\s+)?\*\*[^*]*\bgate\b[^*]*\*\*", _re.I)
BOX = _re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(?:\*\*[^*]+\*\*:?\s*)?\[(\s*~\s*\]|[^\[\]]*\](?!\())")
LINK = _re.compile(r"\]\(\s*<?([^)\s>]+)")
BLOCKED = _re.compile(r"\[\s*~(?!\s*\d|\.|\w*/(?!A\b))", _re.I)
# The note by which a `[~]` gate box waits for a person (stage-gate.md § A gate line is a claim
# about this gate): the last thing on the box's own line, outside code, with who does what in it.
PERSON_CHECK = _re.compile(r"\(person-check:(?!\s*<)(?=.*\w)(?:[^()]|\([^()]*\))+\)[\s*_.]*$", _re.I)
COMMENT = _re.compile(r"<!--.*?-->")
SUB_PLAN_HEADING = _re.compile(r"^#{2,4}\s+Sub-?plan\s+0*(\d\w*)", _re.I)
PLAN_FIELD = _re.compile(r"^\s*[-*+]\s*\*\*Plan(?::\*\*|\*\*\s*:)\s*(.+?)\s*$")
DEPENDS_ON = _re.compile(r"^\s*[-*+]\s*\*\*Depends on:\*\*\s*(.+)$", _re.I)
SUB_PLAN_REFS = _re.compile(r"\bSub-?plans?\s+(\d+(?:(?:\s*(?:,|and|&)\s*)+\d+)*)", _re.I)
MASTER_DEPTH = 3


def _live(text):
    return _pp.live_lines(text, unclosed_hides=True)


def stands(marker, text):
    """Whether the plan has that marker: "completed", "abandoned" or "accepted"."""
    return _stands(marker, _live(text))


def _stands(marker, live):
    """Whether one of these lines is that marker, with text of its own after the colon."""
    return any(m.group(1).strip("* \t") and not m.group(1).startswith("YYYY") for m in map(MARKERS[marker].match, live) if m)


def _headings(live):
    """{line index: (level, title)}, of `#` headings and underlined ones."""
    out = {}
    for i, line in enumerate(live):
        if h := HEADING.match(line):
            out[i] = (len(h[1]), h[2])
        elif i and (u := UNDERLINE.match(line)) and not NOT_TEXT.match(live[i - 1]):
            out[i - 1] = (1 if u[1][0] == "=" else 2, live[i - 1])
    return out


def box_state(line):
    """"done", "blocked" or "open" for a line that is a checkbox, else None."""
    if _pp.STATUS_RE.match(line) or not (m := BOX.match(line)):
        return None
    return "blocked" if BLOCKED.match("[" + m[1]) else _pp.gate_item_state(m[1][:-1])


def waits_for_a_person(line):
    """Whether a gate box is a `[~]` marked `*(person-check: <who does what>)*`: the run goes on
    past it. It is still a check that did not run: close-out asks for it."""
    return box_state(line) == "blocked" and bool(PERSON_CHECK.search(COMMENT.sub("", line)))


def gate_boxes(text, path=None, register=False):
    """[(line number, "done" | "blocked" | "open", the line)] of the plan's own stage-gate boxes;
    with `register`, also the boxes under a master's `### Sub-plan N:` headings."""
    live, master = _live(text), _pp.is_master_plan(text, path)
    headings, out, level, kind = _headings(live), [], None, ""       # level: of the heading whose boxes are not a gate's
    for i, line in enumerate(live):
        if i in headings:
            depth, title = headings[i]
            if level and (depth <= level or kind == "task" and NAMES_A_GATE.search(title)
                          or kind != "sub-plan" and IS_A_GATE.match(title)):
                level = None
            if level or depth == 1:
                continue
            if m := ELSEWHERE.match(title):
                if not m[2] or A_TASK.match(title) or not NAMES_A_GATE.search(title):
                    level, kind = depth, "task" if m[2] else "list"
            elif master and not register and ENTRY.match(title):
                level, kind = depth, "sub-plan"
            continue
        if level and kind == "task" and (BOLD_GATE.match(line) or _pp.GATE_BOLD.match(line) or _pp.HR.match(line) and i - 1 not in headings):
            level = None
        if not level and (state := box_state(line)):
            out.append((i + 1, state, line.strip()[:120]))
    return out


def linked_file(raw):
    """The file a `- **Plan:**` line names, without a link's title or anchor, or None."""
    link = LINK.search(raw)
    return (link[1] if link else _pp.link_target(raw) or "").split("#")[0] or None


def _sub_plans(text, path):
    """[(name, its text or None, why it was not read)] of each sub-plan a master lists."""
    out, entry, level, linked = [], None, 0, True
    for line in _live(text) + ["# The end"]:
        if h := HEADING.match(line):
            m = ENTRY.match(h[2]) if len(h[1]) > 1 else None
            if m or len(h[1]) <= level:
                if not linked:
                    out.append((entry, None, "it links no plan file"))
                entry, level, linked = (m[1], len(h[1]), False) if m else (None, 0, True)
        elif m := PLAN_FIELD.match(line):
            target = linked_file(m[1]) or ""
            if not entry and not target.endswith(".md"):
                continue                    # "- **Plan:** revert the merge" under a heading of its own
            linked = True
            try:
                at = Path(path).parent / target
                out.append((at.name, read_plan(at, "ignore"), at))
            except (OSError, ValueError) as error:
                out.append((Path(target).name or m[1][:60], None, getattr(error, "strerror", None) or str(error)))
    return out or [("its register", None, "it lists no `### Sub-plan N:` entry")]


def _reads_sub_plans(text, path, depth):
    return path is not None and depth < MASTER_DEPTH and _pp.is_master_plan(text, path)


def unrun_boxes(text, path=None, depth=0):
    """[(sub-plan's file name or None, line number, the line)] of each `[~]` gate box nobody
    accepted: the plan's own, a master's Sub-plan entries included, else those of the sub-plans a
    master links."""
    master = _reads_sub_plans(text, path, depth)
    if not master and not BLOCKED.search(text):     # nearly every plan: the bar reads them all
        return []
    if _stands("accepted", _live(text)):
        return []
    own = [(None, n, line) for n, state, line in gate_boxes(text, path, register=master) if state == "blocked"]
    if own or not master:
        return own
    return [(name or sub_name, n, line) for sub_name, body, sub in _sub_plans(text, path)
            if body is not None and not _stands("abandoned", _live(body))
            for name, n, line in unrun_boxes(body, sub, depth + 1)]


def holds_the_run(text):
    """Whether one of the plan's own `[~]` gate boxes stops its run: each does, but one that waits
    for a person."""
    lines = _live(text)
    return bool(BLOCKED.search(text)) and any(
        state == "blocked" and not waits_for_a_person(lines[n - 1]) for n, state, _ in gate_boxes(text))


def _numbers(text):
    """The sub-plan numbers a `**Depends on:**` line names."""
    return {int(x) for ref in SUB_PLAN_REFS.findall(text) for x in _re.findall(r"\d+", ref)}


def held_by_master(text, path):
    """[(sub-plan number, line number, state, the line)] of each check in this sub-plan's master
    that has not passed and that its own entry waits for: a `[ ]` or a `[~]` in the `**Gate:**`
    of an entry it depends on. Not a person's check, a `[~]` the master accepts, or an entry whose
    sub-plan was abandoned. Empty when it has no master, or the master cannot be read."""
    head = text.split("\n## ", 1)[0]
    if path is None or not (link := _pp.MASTER_BACKLINK_RE.search(head)):
        return []
    here = Path(path).resolve()
    try:
        at = here.parent / (_pp.link_target(link[1]) or "")
        master = read_plan(at)
        live = _live(master)
        accepted, boxes = _stands("accepted", live), {n: state for n, state, _ in gate_boxes(master, at, register=True)}
        entry, needs, held, files, gate = None, {}, {}, {}, False
        for n, line in enumerate(live, 1):
            if h := HEADING.match(line):
                m = _pp.SUBPLAN_RE.match(line)
                entry, gate = int(m[1]) if m else entry if len(h[1]) > 3 else None, False
            elif entry is None:
                continue
            elif line.startswith("**"):         # `**Gate:**`, or the handoff note that ends its list
                gate = line.startswith("**Gate")
            elif m := DEPENDS_ON.match(line):
                needs[entry] = _numbers(m[1])
            elif m := PLAN_FIELD.match(line):
                files[entry] = (at.parent / (linked_file(m[1]) or "")).resolve()
            elif gate and (boxes.get(n) == "open" or boxes.get(n) == "blocked" and not accepted and not waits_for_a_person(line)):
                held.setdefault(entry, []).append((n, boxes[n], line.strip()[:120]))
    except (OSError, ValueError):
        return []
    mine = {n for n, file in files.items() if file == here}
    return [(dep, *box) for dep in sorted({d for n in mine for d in needs.get(n, ())} & held.keys())
            if not _abandoned(files.get(dep)) for box in held[dep]]


def _abandoned(path):
    """Whether there is a plan there and it says it was abandoned."""
    try:
        return path is not None and _stands("abandoned", _live(read_plan(path)))
    except (OSError, ValueError):
        return False


def unplaced(lines):
    """The headings written for a sub-plan that no reader of a register places: `### Sub-plan 2b: B`.
    A `### Sub-plan 1 handoff` is not one: Sub-plan 1 has its entry."""
    known = {m[1] for m in map(_pp.SUBPLAN_RE.match, lines) if m}
    return [line.strip() for line in lines if not _pp.SUBPLAN_RE.match(line)
            and (m := SUB_PLAN_HEADING.match(line)) and m[1] not in known]


def register(path):
    """(master, entries) for a plan: the master it is, or the one its header links, and that
    master's sub-plans, [{"n", "file", "needs", "closed"}]. A sub-plan is closed when its entry is
    `[x]`, or its file is closed out: `finish` runs before the entry is ticked. An `[x]` counts as
    it stands; master-plans.md step 5 checks it. (None, []) for a plan with no master; entries is
    None when the master, or the file of an unticked entry, cannot be read, the master does not
    list the plan, or a sub-plan stands under a heading nothing places (unplaced())."""
    path = Path(path).resolve()
    text = read_plan(path)
    master = path
    if not _pp.is_master_plan(text, path):
        if not (link := _pp.MASTER_BACKLINK_RE.search(text.split("\n## ", 1)[0])):
            return None, []
        master = (path.parent / (_pp.link_target(link[1]) or "")).resolve()
    try:
        entries, entry = [], None
        lines = _live(read_plan(master))
        if unplaced(lines):
            return master, None
        for line in lines:
            if h := HEADING.match(line):
                if m := _pp.SUBPLAN_RE.match(line):
                    entries.append(entry := {"n": int(m[1]), "file": None, "needs": set(), "closed": False})
                elif len(h[1]) <= 3:
                    entry = None
            elif entry is None:
                continue
            elif m := _pp.STATUS_RE.match(line):
                entry["closed"] = _pp.status_state(m[1]) == "done"
            elif m := DEPENDS_ON.match(line):
                entry["needs"] = _numbers(m[1])
            elif (m := PLAN_FIELD.match(line)) and (target := linked_file(m[1])):
                entry["file"] = (master.parent / target).resolve()
        if path != master and path not in [e["file"] for e in entries]:
            return master, None
        for e in entries:
            if not e["closed"]:
                e["closed"] = closeout_state(read_plan(e["file"] or ""), e["file"]) in ("completed", "abandoned")
        return master, entries or None
    except (OSError, ValueError):
        return master, None


def master_owed(path):
    """The master whose close-out is owed, or None: each of its sub-plans is closed (register()),
    and neither a `**Completed:**` nor an `**Abandoned:**` line stands in it."""
    try:
        master, entries = register(path)
        live = _live(read_plan(master)) if entries and all(e["closed"] for e in entries) else None
    except (OSError, ValueError):
        return None
    return None if live is None or _stands("completed", live) or _stands("abandoned", live) else master


def after_finish(path):
    """What is left to do once the run on this plan has ended, as text; "" for a plan with no
    master, a master itself, or a master that is over."""
    path = Path(path).resolve()
    master, entries = register(path)
    if master in (None, path):
        return ""
    if entries is None:
        return f"the register of {master} could not be read, or does not list this plan: read it for what comes next (master-plans.md step 3)"
    mine = [e for e in entries if e["file"] == path]
    closed = {e["n"] for e in entries if e["closed"]} | {e["n"] for e in mine}
    left = [e for e in entries if e["n"] not in closed]
    if not left and (_stands("completed", live := _live(read_plan(master))) or _stands("abandoned", live)):
        return ""
    ready = [e for e in left if e["needs"] <= closed]
    then = ("no sub-plan is left, so the master's own close-out: master-plans.md step 5" if not left else
            "the sub-plan boundary (master-plans.md step 2), next: " + ", ".join(
                f"Sub-plan {e['n']} ({e['file'].name if e['file'] else 'it links no plan file'})" for e in ready) if ready else
            "no sub-plan left can start: the ones it needs are still open")
    return (f"in {master}, tick Sub-plan {mine[0]['n']}'s entry and run its **Gate:** checks "
            f"(master-plans.md step 3); then {then}")


def unread_sub_plans(text, path=None, depth=0):
    """[(sub-plan, why)] of each one a master lists that nobody could read and nobody accepted."""
    if not _reads_sub_plans(text, path, depth) or _stands("accepted", _live(text)):
        return []
    out = []
    for name, body, at in _sub_plans(text, path):
        if body is None:
            out.append((name, at))
        elif not _stands("abandoned", _live(body)):
            out += unread_sub_plans(body, at, depth + 1)
    return out


def closeout_state(text, path=None):
    """`path` is the plan's own, needed to find the sub-plans of a master."""
    live = _live(text)
    if _stands("abandoned", live):
        return "abandoned"
    if not _stands("completed", live):
        return "open"
    return "blocked-unaccepted" if unrun_boxes(text, path) or unread_sub_plans(text, path) else "completed"


MARKER = _pp.re.compile(r"^\s*\**(?:Completed|Abandoned|Blocked-accepted)\b[^:]{0,40}:", _pp.re.I)


def read_plan(path, errors="replace"):
    """A plan's text, from a regular file within the size every reader takes. FileNotFoundError
    when it is gone, another OSError when it is there and cannot be read."""
    return _pp.read_capped(path, _pp.PLAN_READ_CAP, encoding="utf-8", errors=errors)


def not_standing(text):
    """[(line number, why, the line)] for each line that looks like a marker and is not read as one."""
    out = []
    for n, (raw, live) in enumerate(zip(text.splitlines(), _live(text)), 1):
        if not MARKER.match(raw) or any(_stands(marker, [live]) for marker in MARKERS):
            continue
        why = ("inside a code block or a comment, or one opened above it was never closed" if not live.strip() else
               "it does not start at the line's first character" if raw[0].isspace() else
               "nothing stands after its colon" if not live.split(":", 1)[-1].strip("* \t") else
               "it is not written `**Completed:**`, `**Abandoned:**` or `**Blocked-accepted:**`")
        out.append((n, why, raw.strip()[:120]))
    return out


def only_the_line_is_left(text, path=None):
    """What a plan lacks when all its work is done: "a line" when only the closing line is
    missing, "two lines" when a `[~]` gate box also waits for its `**Blocked-accepted:**`; None
    when it is closed or anything else is left. Done: at least one task, every task `[x]`, no
    stage-gate box open. A task with no status line that is read as one is not done. Only a
    `### Task N.M:` heading is counted as a task: one headed `### Task 2:` is not seen here."""
    tasks, ticked, waiting = 0, 0, False        # waiting: a task heading whose status has not come yet
    for line in _live(text):
        if line.startswith("#"):
            waiting = bool(_pp.TASK_RE.match(line))
            tasks += waiting
        elif waiting and (m := _pp.STATUS_RE.match(line)):
            waiting = False
            ticked += _pp.status_state(m.group(1)) == "done"
    if not 0 < tasks == ticked or any(state == "open" for _, state, _ in gate_boxes(text, path)) \
            or closeout_state(text, path) != "open":
        return None
    return "two lines" if unrun_boxes(text, path) or unread_sub_plans(text, path) else "a line"


def owed(text, path, today):
    """What a plan that is not closed out lacks and what to write, as text; None when it is."""
    state = closeout_state(text, path)
    if state in ("completed", "abandoned"):
        return None
    near = [f"  line {n} does not count: {why}: {line}" for n, why, line in not_standing(text)[:5]]
    if state == "open":
        return "\n".join([
            f"{path} has no closing line, so nobody reading it can see that the work is over", *near,
            "write one line, at the start of a line and outside any code block. When the work is done (close-out.md step 5):",
            f"**Completed:** {today} — commits: <list>",
            "when it was dropped:",
            f"**Abandoned:** {today} — <why>"])
    boxes = unrun_boxes(text, path)
    held = [f"  {name + ' ' if name else ''}line {n}: {line}" for name, n, line in boxes[:5]]
    held += [f"  … and {len(boxes) - 5} more"] if len(boxes) > 5 else []
    held += [f"  {name} cannot be read, so its gates are not known to have run: {why}"
             for name, why in unread_sub_plans(text, path)[:5]]
    return "\n".join([
        f"{path} says **Completed:** over a check that never ran:", *held, *near,
        "run it and tick its box, or close over it knowingly with one line at the start of a line "
        "(close-out.md § Closing a plan whose gate could not be run):",
        f"**Blocked-accepted:** {today} — <which check, and why it is accepted unrun>"])
