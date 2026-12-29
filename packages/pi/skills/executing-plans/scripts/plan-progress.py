#!/usr/bin/env python3
"""plan-progress — statusline progress bar for executing-plans.

Reads the Claude Code statusline JSON on stdin, walks up from cwd to find
.claude/plan-progress.json (maintained by the executing-plans skill at each
execution transition), parses the referenced plan file with the authoritative
plan-parser regexes from the plugin's lib/plan_parser.py (one contract,
one implementation), and prints a filled progress bar over the plan's Status
fields plus the current stage / task / phase.

It prints SEVERAL lines, not one, and the state file is not the only
source. How many: up to MAX_BARS (3) non-master plans, PLUS
every in-flight master plan for the project — masters are exempt from the cap,
so the line count has no fixed ceiling and "three" is wrong.
The GROUP containing the plan a session is executing
leads -- which is that plan itself, unless it is a sub-plan, in which case its
master prints above it and the phase indicator sits on the indented child.
Below come other in-flight plans for the same project, discovered in its
records home. A consequence worth stating plainly:
a project with in-flight plans renders
bars even when NO execution is running there and no state file exists at all.
What it prints is "this project has unfinished plans", not only "this session
is executing one".

Prints NOTHING when there is nothing to say — no state file AND no discoverable
in-flight plan. Degradation is GRANULAR rather than all-or-nothing: one
unreadable plan costs its own line and leaves its siblings standing, and a
records home that has gone away costs the discovered bars but not the pinned one.
Safe to chain after any existing statusline command; a broken environment costs
lines, never noise.
"""
import datetime
import hashlib
import importlib.util
import io
import json
import os
import re
import select
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

# Reuse the authoritative plan-parser pieces from the plugin's lib/ (loaded by
# file path, so this module's sys.path is untouched). The plan-status contract
# (what `[ ]` / `[x]` / `[~]` mean) is defined and argued once, at
# lib/plan_parser.py's STATUS_RE — read it there before changing anything here. This module classifies via pu.status_state() and
# never tests the captured character directly: a partial task counts toward
# the bar's denominator but never fills it.
_LIB = Path(__file__).resolve().parents[3] / "lib"
_PARSER = _LIB / "plan_parser.py"
_spec = importlib.util.spec_from_file_location("staged_planning_plan_parser", _PARSER)
pu = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pu)

# What "closed out" means, shared with plan-state.py and the continue hook.
_CLOSEOUT = Path(__file__).resolve().with_name("closeout_state.py")
_spec = importlib.util.spec_from_file_location("closeout_state", _CLOSEOUT)
co = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(co)

BAR_WIDTH = 20
STALE_AFTER_H = 12  # a state file this old is probably a crashed session

# Palette: every colour clears WCAG 3:1 -- the bar for non-text UI elements, which
# is what a status-line glyph is -- against BOTH a white and a black terminal
# background. A palette tuned for a dark terminal only measures 1.66:1 (YELLOW)
# and 2.72:1 (PURPLE) on white, so the preflight flag and the remediation
# counter are effectively invisible there -- and the remediation
# counter is precisely the signal that exists to make a quietly-looping gate
# visible.
#
# Clearing a bar against both grounds confines a colour to a narrow luminance
# band, because contrast on white wants it dark and contrast on black wants it
# light. These were chosen by holding each role's hue, requiring it stay
# recognisably that hue (HSV saturation >= 70%, value >= 55% -- a status line
# codes by colour, so a colour that reads as mud has lost its job), and then
# maximising the worst of the two contrasts. All five land at 4.38:1 or better
# on both, which also clears the stricter 4.5:1 text bar in four of five cases.
# test-plan-progress.py recomputes these from the escape codes and fails below
# 3:1, so the property is pinned rather than merely documented.
GREEN = "\033[38;2;0;140;47m"      # 4.38:1 white / 4.79:1 black
RED = "\033[38;2;219;54;48m"       # 4.58:1 white / 4.58:1 black
YELLOW = "\033[38;2;148;112;6m"    # 4.59:1 white / 4.58:1 black
CYAN = "\033[38;2;22;129;145m"     # 4.58:1 white / 4.58:1 black
PURPLE = "\033[38;2;162;62;250m"   # 4.56:1 white / 4.61:1 black
DIM = "\033[2m"
RESET = "\033[0m"


def fill_colour():
    """The colour of a bar's filled cells: `bar-colour.txt` beside this script, else GREEN.

    A host's build ships that file, one `#rrggbb`, so a person with several windows open
    can tell the hosts apart. It colours the filled cells only: every other colour here
    carries a meaning and is the same on every host. A file that is missing, unreadable
    or anything but one `#rrggbb` leaves the green. Each host's colour is held to the
    3:1 above by test-cross-host-progress.py.
    """
    try:
        text = Path(__file__).resolve().with_name("bar-colour.txt").read_text(encoding="ascii")
    except (OSError, ValueError):
        return GREEN
    m = re.fullmatch(r"#([0-9a-fA-F]{2})([0-9a-fA-F]{2})([0-9a-fA-F]{2})", text.strip())
    return "\033[38;2;{};{};{}m".format(*(int(v, 16) for v in m.groups())) if m else GREEN


FILL = fill_colour()


# pathlib raises ValueError -- NOT OSError -- for a path containing a NUL byte
# ("embedded null byte"). Every guard in this file that means "this path is
# unusable, degrade" therefore has to name both, and a bare `except OSError` is
# a hole wherever the path came from text rather than from a directory listing.
# Three sources feed such paths: the `cwd` in the statusline's stdin JSON, the
# `plan` field of the state file, and the `Master:` / `- **Plan:**` links read
# out of plan PROSE. One NUL in a sub-plan's backlink would blank the whole
# status line, pinned bar included, on every redraw.
#
# WHICH calls raise is not uniform, and guessing it wrong opens the hole. Measured on CPython 3.12: `stat()`, `resolve()` and `read_text()`
# RAISE, while `is_file()`, `is_dir()` and `exists()` SWALLOW it internally
# (pathlib classes a NUL path as non-encodable and returns False). The guards
# below therefore load-bear on the first group and are belt-and-braces on the
# second; test-plan-progress.py pins both halves, so a future pathlib that
# changes either one fails loudly rather than silently reopening this.
BAD_PATH = (OSError, ValueError)


def find_state(start):
    try:
        d = Path(start).resolve()
    except BAD_PATH:
        return None
    for p in [d, *d.parents]:
        try:
            f = p / ".claude" / "plan-progress.json"
            if f.is_file():
                return f
        except BAD_PATH:
            continue
    return None


# --- records discovery ------------------------------------------------------
# Everything below returns None rather than raising or printing: this code runs on
# EVERY statusline redraw, in every project, on machines this repo does not control,
# where the only acceptable failure is a missing bar.

def repo_root_of(state_file):
    """The repo root implied by a state file at <root>/.claude/plan-progress.json."""
    return state_file.parent.parent


# A configured resolver runs on every redraw, so this caller caps it far below the
# contract's 10 s: a slow or hung resolver costs one redraw this long, then no bars.
RESOLVER_TIMEOUT_S = 2.0


def _records_home():
    """lib/records_home.py loaded by file path, or None if it cannot be loaded."""
    try:
        spec = importlib.util.spec_from_file_location("staged_planning_records_home",
                                                      _LIB / "records_home.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.TIMEOUT = RESOLVER_TIMEOUT_S
        return mod
    except Exception:
        return None


def records_plans_dir(repo_root):
    """The `plans/` directory of this repo's records home, or None.

    One resolver call, for `repo_root`. The library asks the resolver about a linked
    worktree's main worktree (a managed home is shared), and on exit 3 keeps
    `<repo_root>/docs`, so a linked worktree keeps its own in-tree records.

    The records home comes from lib/records_home.py, read-only: exit 0 is a configured
    resolver's home, exit 3 is the repo default `<repo>/docs`. Exit 2 (a resolver that
    is configured but cannot reach its storage) is None — no bars — never the repo
    default: bars built from in-tree plans while the configured store is unreachable
    would be a false picture, and absent bars are honest.
    """
    # `repo_root` reaches here from the statusline's stdin `cwd` when no state file
    # exists, so it is untrusted text; guarded here rather than left to render()'s
    # outer try, because the corpus sweep calls this function raw on purpose.
    try:
        repo_root = Path(repo_root).resolve()
    except BAD_PATH:
        return None
    rh = _records_home()
    if rh is None:
        return None
    try:
        code, home, _ = rh.resolve(str(repo_root))
    except Exception:
        return None
    if code not in (0, 3) or not home:
        return None
    plans = Path(home) / "plans"
    try:
        return plans if plans.is_dir() else None
    except BAD_PATH:
        # an unreadable or unmounted path raises rather than returning False
        return None


def parse_plan(text, path=None):
    """(done, total, stage_count) via the lib/plan_parser.py Status contract.

    A `[~]` partial task counts toward `total` but never toward `done`, so the
    bar shows the plan as less finished rather than shorter — classification
    goes through pu.status_state(), never `!= " "` (which would fill the bar
    for an in-flight task).
    """
    if pu.is_master_plan(text, path):
        return parse_master(text)
    stages = set()
    done = total = 0
    in_task = False
    for line in text.splitlines():
        sh = pu.STAGEHDR_RE.match(line)
        if sh:
            stages.add(int(sh.group(1)))
        if pu.TASK_RE.match(line):
            in_task = True
        sm = pu.STATUS_RE.match(line)
        if sm and in_task:
            total += 1
            done += pu.status_state(sm.group(1)) == "done"
            in_task = False
    return done, total, len(stages)


def parse_master(text):
    """(done, total, stage_count) for a MASTER plan, from its sub-plan register.

    A master has no `### Task N.N` headings, so the ordinary counter reads every
    master as 0/0 — indistinguishable from a plan nobody has started, so no
    master could ever classify as in flight.

    Its progress is its register: one `### Sub-plan N:` entry per sub-plan, each
    with a `- **Status:**` the master's own close-out flips. stage_count is 0 —
    a master has sub-plans, not stages, so `S2/4` would be a category error.
    Sub-plan registers also carry `**Gate:**` blocks of `- [ ]` checkboxes;
    those are not Status lines and STATUS_RE does not match them.
    """
    done = total = 0
    in_entry = False
    for line in text.splitlines():
        if pu.SUBPLAN_RE.match(line):
            in_entry = True
            continue
        sm = pu.STATUS_RE.match(line)
        if sm and in_entry:
            total += 1
            done += pu.status_state(sm.group(1)) == "done"
            in_entry = False        # one Status per entry; consume it
    return done, total, 0


def plan_is_eligible(text, path=None):
    """Whether a plan counts as 'in flight' and so earns a bar.

    Eligible = STARTED but not CLOSED OUT:
      started    -> at least one Status classified `done` or `partial`
      closed out -> a **Completed:** or **Abandoned:** line

    A MASTER plan is exempt from the `started` half: it is
    visible whenever it is not closed out. A master with no
    sub-plan yet begun is still work the project has committed to, and its bar
    reads 0/N rather than being invisible. "Not closed out" means NEITHER
    **Completed:** NOR **Abandoned:** -- abandonment is the other terminal
    marker, and suppressing on it is the plan-status contract's existing rule,
    so the exemption widens what counts as started and nothing else.

    Classification goes through pu.status_state(), never a test on the captured
    character: `!= " "` reads `[~]` as done, so a blocked task would count as
    finished. Whether it is closed out comes from closeout_state.py, so this file
    restates no part of the plan-status contract.

    Deliberately NOT eligible: an all-`[ ]` non-master plan (authored, never
    started -- a bar reading 0/13 is noise), a plan with no Status fields at all
    (the checkbox-era legacy and *-design.md documents), and anything closed out.
    """
    started = False
    in_entry = False
    # A master's progress lives in its `### Sub-plan N:` register, not in Task
    # headings it does not have. Counting only TASK_RE would make no master
    # eligible -- every one would read as "authored, never started".
    is_master = pu.is_master_plan(text, path)
    opener = pu.SUBPLAN_RE if is_master else pu.TASK_RE
    for line in text.splitlines():
        if opener.match(line):
            in_entry = True
            continue
        sm = pu.STATUS_RE.match(line)
        if sm and in_entry:
            in_entry = False
            if pu.status_state(sm.group(1)) in ("done", "partial"):
                started = True
    if not started and not is_master:
        return False
    return not plan_closed_out(text, path)


MAX_BARS = 3

# The date stamp a plan filename opens with (2026-08-06-<slug>-plan.md).
# Recency comes from THIS, never from the file's modification time:
# a plan directory that was copied or migrated gives every plan the same
# modification time, so that timestamp measures a copy operation rather than
# when the work happened.
# (test-plan-progress.py pins this two ways: case_ordering_ignores_mtime reads the
# source of date_stamp/_rank and asserts neither names a stat field, and the
# ordering test utimes the oldest plan to 2038 and asserts the order does not
# move. The check is scoped to those two functions: a grep of the whole file for
# the field name would ban mtime for cache invalidation too — a different and
# necessary use — and match explanatory comments like this one.)
DATE_STAMP_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")


def date_stamp(path):
    """The filename's leading date stamp, or "" when it has none.

    "" sorts last under reverse=True, so an unstamped plan ranks below every
    stamped one instead of crashing the sort or jumping to the front.
    """
    m = DATE_STAMP_RE.match(path.name)
    return m.group(1) if m else ""


def _same_file(a, b):
    try:
        return Path(a).resolve() == Path(b).resolve()
    except BAD_PATH:
        return False


def _rank(path):
    # name as tiebreaker so same-day plans have a stable, reproducible order
    return (date_stamp(path), path.name)


CACHE_NAME = "plan-progress-cache.json"
CACHE_VERSION = 3   # v3: the cache carries a `masters` list


def rule_signature():
    """A fingerprint of the CODE that produced a cache's verdicts, or None.

    scan_signature() below fingerprints the plans DIRECTORY, so the cache
    correctly rebuilds whenever a plan file changes. That does not fingerprint the
    ELIGIBILITY RULE, and that is an independent axis: when `plan_is_eligible`
    itself changes, every cache on disk keeps serving verdicts computed by the
    OLD rule against a directory whose signature is still perfectly valid — and
    keeps doing so forever, because nothing in the key can ever notice. Only an
    unrelated edit to some plan file breaks the spell.

    Not something a test catches: a change to the rule
    leaves existing caches serving the old verdicts, so a feature can ship and
    never fire — and any other output that depends on the verdict, like the tree
    glyphs that render master bars, stays stale with it.

    Deliberately a digest of the three whole source files rather than of the
    rule's individual functions and regexes. Eligibility depends on
    plan_is_eligible, TASK_RE, SUBPLAN_RE, STATUS_RE, COMPLETED_RE,
    ABANDONED_RE, status_state and is_master_plan; enumerating those here would
    create exactly the lockstep site that drifts, which is the bug class this
    key exists to close. Over-invalidating on a comment edit costs one ~12 ms
    rescan, once.

    CONTENT, not (mtime, size): a deployment that preserves timestamps across a
    real edit —
    `rsync -a`, some Docker COPY layers, a same-second checkout — leaves
    (mtime, size) identical while the rule underneath has changed, which is
    precisely the silent-stale failure this function exists to prevent, sneaking
    back in through the key itself. Measured: 0.048 ms against a 33 ms redraw.
    """
    out = []
    for f in (Path(__file__), _PARSER, _CLOSEOUT):
        try:
            out.append(hashlib.sha256(Path(f).read_bytes()).hexdigest())
        except BAD_PATH:
            return None     # rule unknown -> decline the cache, never trust a stale one
    return out

# Instrumentation for the cache test. Counting actual plan-file READS is the
# only honest way to assert "the cache was used": a timing assertion passes on
# a fast machine whether or not the cache works, which is the test-that-cannot-
# fail shape.
PLAN_READS = 0


# READ CAPS. Measured 2026-10-29 on real records homes: the largest plan
# 128 KB, the most plans in one directory 127, the largest scan cache 12 KB, the
# largest legacy state file 49 KB. Each cap sits far above that, so it bounds a
# planted or runaway file and never skips a real one. The caps are module globals so
# the suite can lower them.
PLAN_READ_CAP = pu.PLAN_READ_CAP    # bytes read from one plan file
CACHE_READ_CAP = 512 << 10          # bytes read from the scan cache
STATE_READ_CAP = 512 << 10          # bytes read from a legacy state file
SCAN_FILE_CAP = 500                 # plan files one cold scan reads


def _read_capped(path, cap, encoding=None, errors=None):
    """lib/plan_parser.py's read_capped(): a regular file of at most `cap` bytes,
    opened without blocking, decoded as read_text() decodes it; OSError otherwise.
    One reader for every plan read, including the sub-plan links
    closeout_state.py follows."""
    return pu.read_capped(path, cap, encoding=encoding, errors=errors)


def _read_plan(path):
    global PLAN_READS
    PLAN_READS += 1
    return _read_capped(path, PLAN_READ_CAP, errors="ignore")


def scan_signature(plans_dir):
    """A fingerprint of the plans directory, or None if it cannot be read.

    Per-file (name, modification time, size) — NOT the directory's own
    timestamp. Verified on this platform:
    a directory's timestamp moves when an entry is added, removed or renamed,
    and does NOT move when a file's CONTENT changes. A cache keyed on it would
    therefore go stale on exactly the edit that matters most here — a Status
    flip during execution — so the bar would show yesterday's eligibility for
    the entire run the bar exists to narrate.

    Size alone does not rescue it either: `- **Status:** [ ]` and
    `- **Status:** [x]` are the same number of bytes.

    Cheap by design: a stat per file, no reads. The reads are what this caches.

    ACCEPTED RESIDUAL RISK, named because rule_signature() below rejects the
    identical shortcut and silence here would read as oversight. (name, mtime,
    size) misses a content change that preserves the timestamp -- `rsync -a`, a
    restored backup, some Docker COPY layers -- exactly as it does for the rule.
    To reproduce: flip `[ ]` to `[x]` (same byte length), restore the
    mtime, and the cache serves the stale verdict forever with zero reads.
    Not fixed the same way, deliberately: rule_signature hashes TWO files, while
    this covers every plan in the directory (~50), and hashing them means
    READING them all -- which is the precise cost this cache exists to avoid.
    Content-addressing here would leave the cache saving only the parse, turning
    a 4x saving into nearly none. The trade is a real edit going unseen only
    when a tool deliberately preserves timestamps; ordinary edits, including the
    Status flips this bar narrates, always move mtime.
    """
    try:
        out = []
        for f in sorted(Path(plans_dir).glob("*.md")):
            st = f.stat()
            out.append([f.name, st.st_mtime_ns, st.st_size])
        return out
    except BAD_PATH:
        return None


def _safe_cache_name(name):
    """Whether a filename read back from the cache may be joined to plans_dir.

    The cache is trusted to skip the reads, so nothing downstream re-validates
    what it names. `Path(plans_dir) / "/etc/passwd"` DISCARDS plans_dir and
    yields /etc/passwd, and "../../x" is preserved literally — so a planted
    cache entry becomes an arbitrary file read whose name is then displayed in
    the user's terminal chrome. Bare filenames only (CWE-22).
    """
    return (isinstance(name, str)
            and name not in ("", ".", "..")
            and not os.path.isabs(name)
            and os.sep not in name
            and (os.altsep is None or os.altsep not in name))


def _is_file(path):
    """`path.is_file()` that cannot raise.

    pathlib swallows only ENOENT / ENOTDIR / EBADF / ELOOP; **EACCES is not in
    that set**, so `is_file()` on a path inside an unreadable directory raises
    PermissionError. Same platform detail as records_plans_dir's `is_dir()`
    guard above, and the pinned plan is the common case, so an unguarded call
    would raise on every redraw whose plans directory has become unreadable.
    """
    try:
        return path.is_file()
    except BAD_PATH:
        return False


def _read_cache(cache_file):
    if cache_file is None:
        return None
    try:
        data = json.loads(_read_capped(cache_file, CACHE_READ_CAP, encoding="utf-8"))
    except Exception:
        # Missing, truncated, corrupt, not JSON, wrong encoding — every one of
        # them means "rebuild", never "raise". A cache that can break the
        # statusline is worse than no cache.
        return None
    return data if isinstance(data, dict) else None


# Set to a list in the forked reader (see _bounded): _write_cache then records its
# arguments there instead of writing, and the reader writes them only after its answer
# went into the pipe and the pipe closed. A reader the parent gave up on -- one that
# unsticks minutes later -- gets EPIPE on that answer, so it can never write the cache.
_DEFERRED_CACHE_WRITES = None


def _write_cache(cache_file, plans_dir, signature, names, rule, masters=()):
    if cache_file is None or rule is None:
        return              # an unkeyed cache is worse than none — see rule_signature()
    if _DEFERRED_CACHE_WRITES is not None:
        _DEFERRED_CACHE_WRITES.append(
            [str(cache_file), str(plans_dir), signature, names, rule, list(masters)])
        return
    try:
        p = Path(cache_file)
        p.parent.mkdir(parents=True, exist_ok=True)
        # A temp file of its own, never a fixed `<name>.tmp`: two sessions in one
        # repo redraw at once, and with a shared name one writer's replace finds
        # the file already moved (its write is lost) or moves a file the other
        # is still writing into.
        fd, tmp = tempfile.mkstemp(prefix=p.name + ".", suffix=".tmp", dir=p.parent)
    except BAD_PATH:
        return  # an unwritable cache is a missed optimisation, not a failure
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "version": CACHE_VERSION,
                "rule": rule,
                "plans_dir": str(plans_dir),
                "signature": signature,
                "eligible": names,
                # Masterhood is cached beside eligibility because the cap needs
                # it and only the FILENAME half of it can be recovered from
                # a name: `# Master Plan:` in the first heading is equally valid, so
                # recomputing on a cache hit would mean reading every plan file --
                # the exact cost this cache exists to avoid.
                "masters": list(masters),
            }))
        os.replace(tmp, p)
    except BAD_PATH:
        try:
            os.unlink(tmp)      # a failed write leaves no temp file behind
        except OSError:
            pass


def discover_plans(plans_dir, pinned=None, cache_file=None):
    """The plans to render, newest first by filename date stamp.

    `pinned` is the plan the state file names. It is included UNCONDITIONALLY
    when it exists — not merely bumped up the ranking — because it is the plan
    actually being executed. A plan can legitimately be mid-execution and
    ineligible: one at 0/13 has been started by a human but carries no `[x]`
    yet, and the bar shows it. Eligibility governs which OTHER plans earn a bar, not
    whether the executing one does.

    MAX_BARS bounds NON-MASTER plans only; eligible masters are added on top of
    that budget rather than competing for its slots. The cap selects by date
    stamp and knows nothing of the master->sub-plan association that
    group_plans() then renders, so under one shared budget a 4th eligible plan
    newer than a master would evict the MASTER — and, because `-master-plan.md`
    sorts below `-sub-NN-` within a shared date stamp, the parent would be
    dropped FIRST, leaving its children flat and glyphless: a tree with no root.
    Exempting masters dissolves the question "which plan gets dropped to make
    room for a master?" rather than answering it.

    THE NUMBER OF MASTERS IS UNBOUNDED BY THIS CODE, and that is a deliberate
    consequence of the exemption rather than an oversight. A project renders
    `3 + (its open masters)` bars. Any figure observed for it is an OBSERVED
    MAXIMUM on one set of plans at one moment — not a bound anything enforces,
    and not a number a future maintainer may rely on.

    If the count ever does read as too many, the lever is a SEPARATE cap on
    masters, never a shared one — the point of the exemption is that a master
    must not lose its slot to its own children.
    """
    pinned_r = None
    if pinned is not None:
        try:
            pinned_r = Path(pinned).resolve()
        except BAD_PATH:
            pinned_r = None

    eligible = []       # eligible non-masters — these compete for MAX_BARS
    masters = []        # eligible masters — exempt from the cap
    pinned_is_master = False
    if plans_dir is not None:
        plans_dir = Path(plans_dir)
        sig = scan_signature(plans_dir)
        rule = rule_signature()
        cached = _read_cache(cache_file) if (sig is not None and rule is not None) else None
        if (cached is not None
                # `version` is checked, so a future format change
                # invalidates rather than misreads.
                and cached.get("version") == CACHE_VERSION
                and cached.get("rule") == rule
                and cached.get("plans_dir") == str(plans_dir)
                and cached.get("signature") == sig
                and isinstance(cached.get("eligible"), list)
                and isinstance(cached.get("masters"), list)):
            cached_masters = {n for n in cached["masters"] if _safe_cache_name(n)}
            # dict.fromkeys, not the raw list: _write_cache builds its names
            # from a directory glob and so can never emit a duplicate, but a
            # TAMPERED cache can — and that is the threat model _safe_cache_name
            # already exists for. A repeated name would otherwise spend two of
            # the three non-master slots on one plan and make group_plans()
            # render the same master's group twice. Not a traversal; a way to
            # spend the bar budget on nothing.
            for name in dict.fromkeys(cached["eligible"]):
                if _safe_cache_name(name):
                    (masters if name in cached_masters else eligible).append(
                        plans_dir / name)
        elif sig is not None:
            # Newest first by name (a plan's name starts with its date), so a
            # directory over SCAN_FILE_CAP loses its oldest plans, never the ones
            # in flight. The stat of every file in scan_signature() is not capped:
            # it is bounded by the forked reader's deadline (_bounded) instead.
            for f in sorted(plans_dir.glob("*.md"), reverse=True)[:SCAN_FILE_CAP]:
                try:
                    text = _read_plan(f)
                    if plan_is_eligible(text, f):
                        (masters if pu.is_master_plan(text, f) else eligible).append(f)
                except BAD_PATH:
                    continue  # deleted or unreadable mid-scan — never raise
            _write_cache(cache_file, plans_dir, sig,
                         [f.name for f in eligible + masters], rule,
                         [f.name for f in masters])

        # The pinned plan is added below on its own terms, so it must not also
        # arrive through either list.
        if pinned_r is not None:
            eligible = [f for f in eligible if not _same_file(f, pinned_r)]
            before = len(masters)
            masters = [f for f in masters if not _same_file(f, pinned_r)]
            pinned_is_master = len(masters) < before

    eligible.sort(key=_rank, reverse=True)
    masters.sort(key=_rank, reverse=True)

    chosen = []
    capped = 0          # how many of the MAX_BARS non-master slots are taken
    if pinned_r is not None and _is_file(pinned_r):
        chosen.append(pinned_r)
        # A pinned MASTER does not spend a capped slot, for the same reason no
        # other master does. When the pinned plan is a master that is itself
        # closed out it is absent from `masters` and so counted here — which is
        # the conservative direction: it costs one non-master bar, never a
        # master's slot.
        if not pinned_is_master:
            capped += 1
    for f in eligible:
        if capped >= MAX_BARS:
            break
        chosen.append(f)
        capped += 1
    chosen.extend(masters)
    chosen.sort(key=_rank, reverse=True)
    return chosen


# Tree glyphs for a master's sub-plans. Box-drawing rather than ASCII `|-`
# because every other glyph in this file is already non-ASCII (█ ░ ⚙ ▶ ◆ ⚑),
# so a terminal that mangles these was already mangling the bar itself.
TREE_MID = "├─ "
TREE_LAST = "└─ "


def _plan_text(path):
    """A plan's text, or "" — grouping must never cost a bar."""
    try:
        return _read_plan(path)
    except BAD_PATH:
        return ""


def master_of(text, path):
    """The path this sub-plan's `Master:` backlink names, or None."""
    m = pu.MASTER_BACKLINK_RE.search(text)
    if not m:
        return None
    target = pu.link_target(m.group(1))
    return path.parent / target if target else None


def subplans_of(text, path):
    """Every path this master's register `- **Plan:**` lines name, in order.

    Order is load-bearing: it is the register's dependency order, which is what
    a reader expects children to be listed in, and it is the only ordering that
    survives a sub-plan whose filename date stamp does not match its number.
    """
    out = []
    for m in pu.SUBPLAN_LINK_RE.finditer(text):
        target = pu.link_target(m.group(1))
        if target:
            out.append(path.parent / target)
    return out


def group_plans(paths, pinned=None):
    """[(path, prefix)] — each master immediately above its own sub-plans.

    Presentation only. This reorders and prefixes what discovery already chose;
    it never adds a plan and never drops one, so the cap and the eligibility
    filter keep their meaning. A sub-plan
    whose master is not among the chosen plans therefore renders
    top level, no glyph — which is the COMMON case, since a master earns
    its own bar on its own eligibility and often has none.

    `pinned` keeps the plan this session is executing at the top. It is the plan's GROUP that is hoisted, not the
    plan: when the pinned plan is a sub-plan, its master has to stay above it or
    the tree glyphs point at nothing.
    """
    # Path keys throughout: discover_plans() already deduplicates by _same_file,
    # so no two entries here name one file under two spellings.
    texts = {p: _plan_text(p) for p in paths}
    masters = [p for p in paths if pu.is_master_plan(texts[p], p)]

    # Union of the two links, not either alone: the backlink is missing from
    # some sub-plans and the register entry from others, and a sub-plan is a
    # sub-plan if EITHER side says so.
    register = {m: subplans_of(texts[m], m) for m in masters}
    parent_of = {}
    for p in paths:
        if p in masters:
            continue
        back = master_of(texts[p], p)
        for m in masters:
            if ((back is not None and _same_file(back, m))
                    or any(_same_file(c, p) for c in register[m])):
                parent_of[p] = m
                break

    def child_order(master, kid):
        # Register position first; a child linked only by its backlink has none
        # and falls back to filename order. The two never compare against each
        # other, so the mixed key types below never meet.
        for i, c in enumerate(register[master]):
            if _same_file(c, kid):
                return (0, i)
        return (1, _rank(kid))

    groups = []
    for m in masters:
        kids = [p for p in paths if parent_of.get(p) == m]
        kids.sort(key=lambda k: child_order(m, k))
        groups.append([m] + kids)
    for p in paths:
        if p not in masters and p not in parent_of:
            groups.append([p])

    # A group ranks by its NEWEST member, so grouping never pushes a recent
    # sub-plan below an older unrelated plan just because its master is old.
    def group_rank(g):
        holds_pinned = pinned is not None and any(_same_file(x, pinned) for x in g)
        return (holds_pinned, max(_rank(x) for x in g))

    groups.sort(key=group_rank, reverse=True)

    # The text is handed on rather than dropped: these files were just read to
    # work out the structure, and render_*() would otherwise read them again.
    out = []
    for g in groups:
        out.append((g[0], "", plan_name(g[0]), texts[g[0]]))
        for i, kid in enumerate(g[1:]):
            glyph = TREE_LAST if i == len(g) - 2 else TREE_MID
            out.append((kid, f"{DIM}{glyph}{RESET}", relative_name(kid, g[0]), texts[kid]))
    return out


# Width. Bars only read as a stack if they start at the same column,
# and plan names run to 90 characters (a date stamp, a topic, then a
# `sub-NN-<slug>` tail), which alone would push a bar off any terminal.
NAME_WIDTH = 46     # visible chars for the name column, tree prefix included
                    # Measured in CHARACTERS, which is correct for the
                    # date-stamped ASCII plan filenames and is the assumption
                    # this column's alignment rests on -- see clip()'s note on CJK.
NOTE_WIDTH = 44     # visible chars for free-text task_desc / blocked note
ELLIPSIS = "…"

# Visible width is NOT len(): every line here carries SGR escapes, and a colour
# change is zero columns wide. Aligning on len() lines up the escape bytes
# instead of the glyphs, so a coloured line and an uncoloured one drift apart by
# exactly the length of their colour codes -- which is why the pinned bar (CYAN)
# and a discovered bar (DIM) are the pair that exposes it.
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def visible_len(s):
    return len(ANSI_RE.sub("", s))


# Control characters are STRIPPED before anything is measured or cut, and ESC is
# the one that matters. Everything this renderer emits goes straight to a
# terminal, and three of its inputs are text somebody else wrote: a plan's
# FILENAME, and the state file's `task_desc` and `note`. A literal ESC in any of
# them is at best a colour nobody authorised; at worst clip() cuts through the
# middle of the CSI sequence and emits an UNTERMINATED one, which then consumes
# the bytes that follow as its own parameters -- including this file's RESET,
# leaving the user's terminal recoloured after the status line ends (CWE-150).
# For example: clip("\x1b[35mHELLO", 3) -> "\x1b[…".
#
# Stripping rather than escaping, because there is no legitimate control
# character in a plan name or a one-line task description, and a status line has
# no way to display one usefully.
# C1 (U+0080-U+009F) as well: U+009B is a one-byte CSI to a terminal in 8-bit mode.
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


# Invisible format characters (Cf: bidi overrides that reorder what follows,
# zero-width marks) and lone surrogates (Cs) are dropped too: the classes
# plan_continue_classify.py's clean() drops, and the band's own scrub.
HIDDEN_CATEGORIES = ("Cf", "Cs")


def plain(s):
    """`s` with control and hidden characters removed. Not optional — see CONTROL_RE."""
    if not isinstance(s, str):
        return ""
    s = CONTROL_RE.sub("", s)
    if s.isascii():
        return s
    return "".join(c for c in s if unicodedata.category(c) not in HIDDEN_CATEGORIES)


SGR_RE = re.compile(r"\x1b\[([0-9;]*)m")


def rgb_hex(values):
    """`#rrggbb` for three SGR parameters, or None unless each is 0..255 in ASCII digits.

    Length is checked before int(): an SGR parameter is unbounded, and int() of a
    string over 4300 digits raises ValueError (Python 3.11+)."""
    if len(values) != 3 or not all(v.isascii() and v.isdigit() and len(v) <= 3 and int(v) <= 255
                                   for v in values):
        return None
    return "#" + "".join(f"{int(v):02x}" for v in values)


def sgr_hex(code):
    """`#rrggbb` for one of this file's `38;2;r;g;b` colour constants."""
    m = SGR_RE.fullmatch(code)
    parts = m.group(1).split(";") if m else []
    hexed = rgb_hex(parts[2:]) if parts[:2] == ["38", "2"] else None
    if hexed is None:
        raise ValueError(f"not a 24-bit colour: {code!r}")
    return hexed


def palette():
    """The five role colours as hex, read from the constants the text uses."""
    return {"green": sgr_hex(GREEN), "red": sgr_hex(RED), "yellow": sgr_hex(YELLOW),
            "cyan": sgr_hex(CYAN), "purple": sgr_hex(PURPLE)}


def line_spans(raw):
    """`raw` split at its own SGR codes into `[{text, color, dim}]`, spaces kept.

    `38;2;r;g;b` sets `color` to `#rrggbb`, `2` sets `dim`, `0` (or an empty code)
    clears both. Each span's text goes through plain(), so text from the plan or
    the state file reaches a span with no control or hidden character. Colours
    come from the escape codes themselves, so a front end drawing the spans
    cannot drift from the status line. Given a whole line, the texts join to the
    line as a terminal shows it: the tree glyph, the padded name, the bar, the
    counts and what follows, in the status line's own columns.
    """
    spans, color, dim, pos = [], None, False, 0

    def take(seg):
        text = plain(seg)
        if text:
            spans.append({"text": text, "color": color, "dim": dim})

    for m in SGR_RE.finditer(raw):
        take(raw[pos:m.start()])
        pos = m.end()
        params = m.group(1).split(";") if m.group(1) else ["0"]
        i = 0
        while i < len(params):
            p = params[i]
            if p in ("", "0"):
                color, dim = None, False
            elif p == "2":
                dim = True
            elif p == "22":
                dim = False
            elif p == "39":
                color = None
            elif p == "38":
                # Only `38;2;r;g;b` is a colour here; any other 38 form ends the
                # code, so its parameters are never read as dim or reset.
                if i + 4 < len(params) and params[i + 1] == "2":
                    color = rgb_hex(params[i + 2:i + 5])
                    i += 4
                else:
                    break
            i += 1
    take(raw[pos:])
    return spans


def tail_parts(raw):
    """(`tail`, `tail_spans`) for the part of a line after its bar.

    `tail` is the text plain and stripped. `tail_spans` is line_spans() of the
    same text, stripped at both ends, so the span texts join to `tail`.
    """
    spans = line_spans(raw)
    # The same .strip() as `tail`, applied at the ends of the span list.
    while spans and not spans[0]["text"].lstrip():
        spans.pop(0)
    if spans:
        spans[0]["text"] = spans[0]["text"].lstrip()
    while spans and not spans[-1]["text"].rstrip():
        spans.pop()
    if spans:
        spans[-1]["text"] = spans[-1]["text"].rstrip()
    return "".join(sp["text"] for sp in spans), spans


def plan_id(path):
    """A short stable id for a plan: the first 8 hex of the sha1 of its resolved path."""
    try:
        key = str(Path(path).resolve())
    except (*BAD_PATH, RuntimeError):   # RuntimeError: a symlink loop, Python <= 3.12
        key = str(path)
    return hashlib.sha1(key.encode("utf-8", "surrogatepass")).hexdigest()[:8]


def clip(s, width):
    """`s` cut to `width` VISIBLE columns, ending in … when anything was lost.

    Takes PLAIN text only — pass it through plain() first if it came from a
    filename or the state file. It counts columns with len(), so an escape
    sequence would be measured as its bytes and could be cut in half; plain()
    is what makes that unreachable rather than merely discouraged. Escape
    safety rests on that precondition, not on this function.

    Width is measured in CHARACTERS, which is correct for the aligned column
    (date-stamped ASCII filenames by plan convention) and WRONG for CJK text,
    where each glyph occupies two terminal columns. The error is OVERSHOOT, not
    undershoot: a 44-character CJK clip measures roughly 88 columns, about
    double the intended budget, not "a little short". It still never MISALIGNS anything, because notes are
    clipped and never padded against a sibling; it just overruns. Accepted for
    now: these fields are written in English, and a column-aware width belongs
    with the whole-line bound, not here.
    """
    if width <= 0:
        return ""
    if len(s) <= width:
        return s
    # No `if width > 1 else ELLIPSIS` branch: at width 1 this is s[:0] + ELLIPSIS,
    # which already IS ELLIPSIS. Such a guard would be dead code: deleting it
    # changes nothing. One expression, no precedence question.
    return s[: width - 1] + ELLIPSIS


def plan_name(path):
    """The display name: the filename minus its plan suffix."""
    name = plain(Path(path).name)
    for suffix in ("-light-plan.md", "-plan.md", ".md"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def relative_name(child, master):
    """A sub-plan's name with the prefix it shares with its master removed.

    A tree already says who the parent is, so repeating the parent's name on
    every child spends the column on the one thing the indent has established
    and truncates away the one thing it has not.

    The consequence without it: names are clipped from the TAIL, but a
    sub-plan's distinguishing part -- `sub-NN-<slug>` -- IS the tail, while the
    shared date stamp and topic eat the column ahead of it, so every child of
    one master can render the byte-identical string `<date>-<shared topic>…`.
    Different plans, different bars, nothing to tell them apart. The relationship read; the
    identity did not.

    Matched on whole `-`-separated TOKENS, never on raw characters, and only
    when at least four of them agree. Both halves of that rule matter: a
    character-wise common prefix of `2026-08-01-alpha-master` and
    `2026-08-02-alpha-sub-01-foundation` is `2026-08-0`, which would cut the
    child down to `02-alpha-sub-01-foundation` — a fragment of the DATE
    promoted to the front of the name, reading as a plan called "02-alpha…".

    Four tokens means the whole date stamp (`2026`, `08`, `04`) plus at least
    one shared topic word, i.e. evidence of a genuinely shared subject rather
    than two plans that merely share a day. A child whose name diverges from its
    master's earlier than that keeps its full name: there is nothing redundant
    to remove, and the indent already says whose child it is.
    """
    c, p = plan_name(child), plan_name(master)
    ct, pt = c.split("-"), p.split("-")
    shared = 0
    for a, b in zip(ct, pt):
        if a != b:
            break
        shared += 1
    if shared >= 4 and len(ct) > shared:
        return "-".join(ct[shared:])
    return c


def name_column(labels, prefixes):
    """The shared visible width the name column should take.

    The widest label that fits, so a single bar is padded to its own width and
    therefore not padded at all -- which is what keeps the one-plan golden
    byte-identical while three plans align. The tree prefix counts toward the
    width, so a child's name gets less room and its bar still lands on the same
    column as its master's. Measures the LABEL that will be displayed, not the
    filename: a child shows its name relative to its master, and measuring the
    full filename here would reserve a column nothing ever fills.
    """
    widest = 0
    for label, prefix in zip(labels, prefixes):
        widest = max(widest, visible_len(prefix) + len(label))
    return min(widest, NAME_WIDTH)


def bar(done, total):
    filled = round(BAR_WIDTH * done / total) if total else 0
    return (
        f"{DIM}▐{RESET}{FILL}{'█' * filled}{RESET}"
        f"{DIM}{'░' * (BAR_WIDTH - filled)}▌{RESET}"
    )


# The state file has TWO dialects.
# references/progress-state-file.md specifies `phase` as one of six keywords,
# `stage` as an integer and `task` as "N.M". Writers also put prose
# into those same keys and the integers in `stage_index`/`stage_total`
# beside them -- a file can carry, e.g. (invented):
#   "phase": "STOPPED — Stage 2 re-gate FAILED; awaiting user direction"
#   "stage_index": 2, "stage_total": 2   (and no `stage` or `task` at all)
# Neither side is simply wrong: the richer file is more useful to a human
# reading it, so the renderer does not demand that writers comply. It
# reads the ints when they are there, interpolates `stage`/`task` only when they
# are the shape the schema promises, and otherwise says NOTHING -- a status line
# has one line's worth of room, so a paragraph pasted into it is worse than a
# missing field.
KNOWN_PHASES = ("preflight", "task", "gate", "closeout", "blocked", "handoff")
TASK_ID_RE = re.compile(r"^\d+\.\d+$")


def _int(v):
    """`v` when it is a real int, else None.

    `type(v) is int`, not isinstance: bool subclasses int, so a stray
    `"stage_index": true` would otherwise render as stage 1. Same discipline
    the remediation_round field already uses below.
    """
    return v if type(v) is int else None


def _stage_int(v):
    """A POSITIVE int, else None.

    Stages are 1-indexed everywhere in the format (`## Stage 1 — …`), so 0 and
    negatives are malformed rather than edge cases, and both degrade to "no
    stage position" instead of rendering `S0/3` or `S-1/3`. Stated as its own
    predicate because the precedence below then has no falsy-but-valid value
    left to trip over: an `_int(a) or _int(b)` form would silently let `stage`
    win over an explicit `stage_index: 0`.
    """
    n = _int(v)
    return n if n is not None and n > 0 else None


def stage_position(state, stage_count):
    """(index, total) for the `S2/4` part, or None when the file does not say.

    Among VALID values, `stage_index`/`stage_total` win over `stage` — a file
    carrying both is one where `stage` holds prose. `stage_total` in turn wins
    over the count parsed from the plan: a sub-plan mid-master knows its own
    stage total, and a master's parsed count is 0 by design.
    """
    idx, total = stage_pair(state, stage_count)
    return (idx, total) if idx is not None and total is not None else None


def stage_pair(state, stage_count):
    """(index, total), each None when unknown — stage_position()'s two halves.

    Split out so `--json` can report a stage whose total is unknown (and vice
    versa) while the text keeps printing `S2/4` only when it has both.
    """
    idx = _stage_int(state.get("stage_index"))
    if idx is None:
        idx = _stage_int(state.get("stage"))
    total = _stage_int(state.get("stage_total"))
    if total is None:
        total = _stage_int(stage_count)
    return idx, total


def blocker_note(state):
    if state.get('schema_version')==2 and isinstance(state.get('blocker'),dict):
        blocker=state['blocker']
        if state.get('phase')=='handoff':
            return blocker.get('reason') or ''
        return (blocker.get('prevented_operation') or '')+'; dependency: '+(blocker.get('dependency') or '')
    return state.get('note') or state.get('task_desc') or ''


def label_state(state, text):
    """`state` as the bar labels it: the task the label names, from the plan when the
    run state names none.

    Measured live on OpenCode 2.5.1 (2026-12-15): a model ticked every task on time
    but called `transition` for some tasks only, so the state's task stayed empty
    (phase `preflight`) or on a task the plan had already ticked, and the label froze.
    Then the label names the plan's first open task, with its title. A state naming
    an open task, a task the plan lacks (status_lag's `not in plan`), a prose `task`,
    or a `task_desc` with no task, is returned unchanged, as is every phase other
    than `task` and `preflight`. `preflight` falls back only once a task is ticked,
    and is then drawn as the task: a run whose state still says preflight while the
    plan ticks tasks is past it, and `⚑ preflight` beside a moving count misleads.
    Only the drawn phase changes; the `--json` `phase` stays the recorded one.
    """
    phase = state.get("phase", "task")
    if phase not in ("task", "preflight"):
        return state
    order = []
    for line in text.splitlines():
        tm = pu.TASK_RE.match(line)
        if tm:
            order.append([tm.group(1), tm.group(2).strip(), None])
        elif order and order[-1][2] is None:
            sm = pu.STATUS_RE.match(line)
            if sm:
                order[-1][2] = pu.status_state(sm.group(1))
    if not order:
        return state
    cur = state.get("task")
    cur = cur.strip() if isinstance(cur, str) else ""
    desc = state.get("task_desc")
    named = bool(cur) or (isinstance(desc, str) and bool(desc.strip()))
    done = {n for n, _, st in order if st == "done"}
    if phase == "preflight":
        if named or not done:
            return state
    elif named and not (TASK_ID_RE.match(cur) and cur in done):
        return state
    nxt = next(((n, title) for n, title, st in order if st != "done"), None)
    shown = dict(state, phase="task")
    shown["task"], shown["task_desc"] = nxt if nxt else (None, None)
    return shown


def phase_part(state):
    phase = state.get("phase", "task")
    if phase not in KNOWN_PHASES:
        # A prose phase would otherwise fall through every branch into the task
        # case and render a bare "▶ " with nothing after it.
        # An unrecognised phase means the file is telling us something this bar
        # has no room for, so it says nothing at all.
        return ""
    stage = _stage_int(state.get("stage_index"))
    if stage is None:
        stage = _stage_int(state.get("stage"))
    if phase == "preflight":
        return f"{YELLOW}⚑ preflight{RESET}"
    if phase == "gate":
        # `S{stage}` only when there IS one; otherwise it would render "SNone gate"
        # for a gate whose stage the file did not record.
        part = (f"{PURPLE}◆ S{stage} gate{RESET}" if stage is not None
                else f"{PURPLE}◆ gate{RESET}")
        # Only present when a gate is being re-run after a failure; a gate on its
        # first round renders with no round counter.
        rem = remediation(state)
        if rem is not None:
            rnd, total = rem
            colour = RED if rnd >= total else YELLOW
            part += f" {colour}↻{rnd}/{total}{RESET}"
        return part
    if phase == "closeout":
        return f"{GREEN}✔ close-out{RESET}"
    if phase == "blocked":
        note = blocker_note(state)
        note = clip(plain(note), NOTE_WIDTH)
        return f"{RED}✘ blocked{RESET}" + (f" {DIM}{note}{RESET}" if note else "")
    if phase == "handoff":
        # A deliberate stop at a gate on a context-usage.py `handoff` verdict, not
        # a failure -- hence YELLOW, not blocked's RED. `reason` is that script's
        # `reason:` text verbatim, bounded exactly like the blocked note.
        reason = clip(plain(blocker_note(state) if state.get('schema_version')==2 else state.get("reason") or ""), NOTE_WIDTH)
        return f"{YELLOW}⏸ HANDOFF{RESET}" + (f" {DIM}{reason}{RESET}" if reason else "")
    task = state.get("task")
    desc = state.get("task_desc")
    desc = clip(plain(desc), NOTE_WIDTH)
    if isinstance(task, str) and TASK_ID_RE.match(task):
        label = f"T{task} "
    else:
        # Everything that is not a schema-shaped "N.M" loses only the LABEL.
        # A value such as `"task": "close-out: example review passes still
        # running"` (invented) is one a run can write; interpolated raw it
        # puts a sentence where `T3.1` belongs and pushes every other bar off the
        # line, so it is dropped. But `task_desc` is free text BY SCHEMA and is
        # not implicated by a malformed sibling field — returning "" here would
        # discard a perfectly good desc and contradict the `task is None` case two
        # lines up, where the same desc is kept. One rule: a bad `task` costs the
        # `T…` label, nothing else.
        label = ""
    if not label and not desc:
        return ""       # nothing to say -- the bare glyph was noise, not data
    # The separator between label and desc belongs BETWEEN them, not welded to
    # the label: with no desc a welded separator leaves a trailing space inside
    # the phase part, which shows once a marker follows it ("T1.3  ⚠").
    sep = " " if (label and desc) else ""
    return f"{GREEN}▶ {label.rstrip()}{sep}{RESET}{desc}"


def remediation(state):
    """(round, budget) when a remediation round is recorded, else None."""
    rnd = state.get("remediation_round")
    # `type(... ) is int`, not isinstance: bool subclasses int, so a malformed
    # `"remediation_round": true` would otherwise render as round 1.
    if type(rnd) is not int or rnd <= 0:
        return None
    budget = state.get("remediation_budget")
    # The fallback duplicates the default stated in ../SKILL.md ("Remediation
    # budget — default 1 round per gate"); test-gate-remediation-contract.py
    # asserts the two stay equal, so change both or neither.
    total = budget if type(budget) is int and budget > 0 else DEFAULT_REMEDIATION_BUDGET
    return rnd, total


def staleness(state):
    hours = stale_hours(state)
    return f" {DIM}(stale {hours}h){RESET}" if hours is not None else ""


def stale_hours(state):
    """Whole hours since `updated` when that is STALE_AFTER_H or more, else None."""
    upd = state.get("updated")
    if not upd:
        return None
    try:
        ts = datetime.datetime.fromisoformat(upd.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        return None
    # AttributeError covers a non-string `updated` (a number, a list) reaching
    # .replace(); the parse guard is total, so no junk in this optional field
    # can cost the bar.
    #
    # A date-only `updated` ("2026-08-29") parses fine but lands OFFSET-NAIVE,
    # and subtracting it from an aware now() raises TypeError -- which the
    # ValueError guard above does not catch. That exception would reach render()'s
    # per-line `except Exception: continue`, so one out-of-contract field would
    # silently delete the PINNED bar while every other plan's bar (which never
    # calls this function) kept rendering: a master bar visible with the
    # sub-plan actually being executed missing.
    # Assume UTC, which is what the field is documented to carry.
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=datetime.timezone.utc)
    age = datetime.datetime.now(datetime.timezone.utc) - ts
    hours = age.total_seconds() / 3600
    if hours >= STALE_AFTER_H:
        return int(hours)
    return None


LAG_TOLERANCE = 1   # tasks; one is a task in flight, two is a stall
# ../SKILL.md § Step 3.5 states this number in prose; the contract suite asserts
# the two are equal. ONE copy in this file — the renderer's fallback and
# --budget-check's ceiling are the same rule, and two literals would let the bar
# and the stop disagree about when a budget is spent.
DEFAULT_REMEDIATION_BUDGET = 1
# `Dispatch: YES|NO` is the task field; `Parallel:` is its old spelling, which
# existing plans keep forever, so both are read.
DISPATCH_YES_RE = re.compile(r"^\s*-\s*\*\*(?:Dispatch|Parallel):\*\*\s*YES\b", re.I)


def status_lag(state, text, plan_path):
    """` ⚠ status lag N` when the plan file trails the live run, else "".

    `Status` flips can stop mid-plan: tasks keep completing and the markers
    stop moving. The RULE is not what is missing (Step 3.3 rule 5 says flip it
    in the same change as the work); the SIGNAL is. Everything else that could
    notice fires after the fact: a later
    plan-status sweep classifies finished-but-unmarked plans, and a
    flip audit catches the bulk catch-up flip a stall eventually produces. Both
    report damage already in the file.

    Both artifacts are already maintained at every transition. This function
    only notices that they disagree, and says so while the run is still going.

    LAG counts the SEQUENTIAL tasks between the last marker that moved (`[x]` or
    `[~]`) and the task the state file names, plus the current one. `Dispatch:
    YES` siblings (old spelling `Parallel: YES`, still accepted) are excluded:
    they are dispatched together and do not finish in document order, so an
    unmarked one is concurrency the plan asked for.

    NOT extended to master plans, deliberately. The state-file contract
    (`../references/progress-state-file.md`) says a master's state file always
    points at the SUB-PLAN currently executing, so a master's own register is
    never the file this function reads. Branching on is_master_plan() would
    need a test for a state shape the contract says cannot occur — green, and
    measuring nothing. A master register that stops
    being flipped is still undetected here; that is a real residual, recorded
    rather than papered over, and it needs a different mechanism because the
    register flip happens at a sub-plan close-out, outside any task transition. Silent when the state names no task, when the task is not found in the
    plan, or when nothing is flipped yet and the run is still in the first
    couple of tasks.
    """
    lag, missing = lag_of(state, text)
    if missing:
        return f" {RED}⚠ not in plan{RESET}"
    if lag is None:
        return ""
    return f" {YELLOW}⚠ status lag {lag}{RESET}"


def lag_of(state, text):
    """(lag, not_in_plan) — status_lag()'s finding as data, for both outputs.

    lag is the task count when it exceeds LAG_TOLERANCE, else None;
    not_in_plan is True when the state names a task the plan does not have.
    """
    cur = state.get("task")
    if not isinstance(cur, str) or not cur.strip():
        return None, False
    cur = cur.strip()
    # A `task` that is not schema-shaped is phase_part()'s problem, not a lag
    # signal: it already drops the label for exactly these values. Reporting
    # them here would paste a prose `task` back into the bar.
    if not TASK_ID_RE.match(cur):
        return None, False
    order, last_marked = [], -1
    for line in text.splitlines():
        tm = pu.TASK_RE.match(line)
        if tm:
            order.append({"num": tm.group(1), "state": None, "parallel": False})
            continue
        if not order:
            continue
        sm = pu.STATUS_RE.match(line)
        if sm and order[-1]["state"] is None:
            order[-1]["state"] = pu.status_state(sm.group(1))
        elif DISPATCH_YES_RE.match(line):
            order[-1]["parallel"] = True
    # Measured from the last marker that MOVED, not the last `[x]`. The lag is
    # about markers that stop moving, and `[~]` is a marker that moved — warning
    # on a correctly in-flight task would be a false positive against the very
    # state the contract defines to express it.
    for i, t in enumerate(order):
        if t["state"] in ("done", "partial"):
            last_marked = i
    if not order:
        # No heading this parser recognises — `#### Task N.M`, an em-dash form,
        # a suffixed id. Such headings exist in real plans, and some plans
        # have nothing but. The state file is not diverging from those plans;
        # THIS parser cannot read them, and saying "not in plan" about a task
        # sitting in the file the user is looking at is a warning that teaches
        # the reader to distrust the next one.
        return None, False
    try:
        cur_i = [t["num"] for t in order].index(cur)
    except ValueError:
        # NOT folded into the silent cases. The state naming a task the plan no
        # longer has is a WORSE divergence than an ordinary lag — the plan was
        # edited under a run whose markers had already stopped — and silence
        # would make it indistinguishable from nothing to report.
        return None, True
    # `Dispatch: YES` siblings (or the old `Parallel: YES`) are dispatched
    # together and do not finish in document order, so an unmarked one between
    # the last marker and the current task is the format's own first-class
    # concurrency, not a stall. Counting it
    # would make the warning fire on sanctioned behaviour — and a signal that cries
    # wolf on the thing the plan told it to expect is worse than the silence it
    # replaces, because it teaches the reader to ignore it.
    gap = [t for t in order[last_marked + 1:cur_i] if not t["parallel"]]
    lag = len(gap) + 1
    if lag <= LAG_TOLERANCE:
        return None, False
    return lag, False


def pinned_plan_path(state, state_file):
    """The absolute path of the plan a state file names.

    A relative `plan` is anchored to the REPO ROOT (.claude's parent), never to
    the process cwd — the statusline runs from wherever the user happens to be.
    This is a shared helper rather than inline code because two places must
    agree: if render() re-parsed `state["plan"]` itself and kept it relative,
    both discover_plans()'s exclusion and render()'s own post-filter would
    resolve it against the OS cwd. The pinned plan would then fail to match
    itself and render twice — once with its phase part, once as a discovered
    stranger — whenever a relative `plan` points inside the discovered plans
    directory, which is exactly the shape of the `docs/plans` fallback. It would
    also burn a MAX_BARS slot that a genuinely different plan should have.
    """
    plan = Path(state["plan"])
    if not plan.is_absolute():
        plan = state_file.parent.parent / plan
    return plan


def _bar_line(name, done, total, colour, width):
    """`⚙ <name padded> <bar> <done>/<total> (<pct>%)` — the shared opening.

    Shared because render_pinned() and render_other() both open with it,
    differing only in the colour and in the tail one of them appends. Two
    copies would have to be edited in lockstep — the lockstep-drift shape
    rule_signature()'s own docstring names as the class it exists to prevent,
    one layer up. Two callers, one definition.

    `width > 0`, NOT `if width:` — a tree-prefixed child gets
    `width - visible_len(prefix)`, which is NEGATIVE when the caller fell back
    to width=0, and a negative width is truthy. clip() then returns "" and
    ljust() does nothing, so the line would render a complete, correctly-numbered
    bar with an EMPTY NAME: a wrong bar rather than a missing one, which is the
    single outcome render() says it exists to avoid.

    THIS guard is the load-bearing one, and the suite pins it directly (revert
    it to `if width:` and the -3/-1 cases fail). render()'s call site also
    clamps, which is redundant given this line -- verified by mutation, removing
    the clamp fails nothing -- and is kept only so the negative case is visible
    where it arises rather than only where it is absorbed.
    """
    if width > 0:
        name = clip(name, width).ljust(width)
    out = f"{colour}⚙ {name}{RESET} "
    if total:
        pct = done * 100 // total
        out += f"{bar(done, total)} {done}/{total} {DIM}({pct}%){RESET}"
    return out


def blocked_gate_marker(text, plan_path=None):
    """` ⊘ GATE BLOCKED` when any stage-gate check in the plan is `[~]`, else "".

    A property of the PLAN, not of the phase, so it renders whether or not this
    session is the one executing — a plan whose gate could not be run is blocked
    for whoever looks at it next, and the bar is often the only place anyone
    looks. Appended rather than woven into the counts: the task counts are about
    tasks and stay honest; without this a plan reads as finished because
    nothing on the line speaks for the gate.

    What counts as such a box is closeout_state.py's rule, as for the closing line.

    NAMED `GATE BLOCKED`, not `BLOCKED`, because phase_part() already renders
    `✘ blocked <note>` in the same colour on the same line for a different
    subject — an execution this session has STOPPED, versus a gate check that
    could not be proven, possibly in an earlier session. Both can appear at
    once. gate_item_state() argues for not sharing vocabulary with
    status_state()'s `partial`; the same care is owed to this file's own
    vocabulary one screen away.
    """
    return f" {RED}⊘ GATE BLOCKED{RESET}" if co.unrun_boxes(text, plan_path) else ""


STAGE_DEPS_RE = re.compile(r"^\*\*Depends on:\*\*\s*(.*)$")
_VD = None


def _stage_refs(value):
    """validate-dispatch.py's `stage_refs()`, loaded on first use.

    One parser for a stage's `Depends on:` value, not two: real plans write
    `Stages 1–3`, `Stages 2 and 3`, parentheticals and a `**Blocks:**` on the
    same line, and that function already reads all of them. Loaded lazily so a
    redraw with no stage in the state file never pays for it.
    """
    global _VD
    if _VD is None:
        path = Path(__file__).resolve().parents[2] / "planning-projects" / "scripts" / "validate-dispatch.py"
        spec = importlib.util.spec_from_file_location("validate_dispatch", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _VD = mod
    return _VD.stage_refs(value)


def unpassed_dependencies(text, stage):
    """[(stage number, the line that holds it, or "")] of each stage `stage` depends on whose
    gate has not passed.

    Without it a stage can close before the gate it depends on although it
    reads `Depends on: Stage 3 gate`: if nothing parses a stage-level
    `**Depends on:**`, the field is decoration.

    The dependency line is the one between `## Stage N` and its first `###`
    heading — a task's `- **Depends on:**` is a list item and never matches.
    A gate passes only when it has at least one check and every check is
    `[x]`, or a `[~]` marked `*(person-check: <who does what>)*`: that one waits
    for a person, and `finish` refuses the plan until it is done or accepted. An
    open `[ ]` and any other `[~]` fail the gate, and a dependency with no gate
    checks at all is unproven, not passed.
    """
    deps, held = set(), {}          # held: {stage: its first box that has not passed, or None}
    cur, in_head, gate = None, False, None
    for number, line in enumerate(text.splitlines(), 1):
        m = pu.STAGEHDR_RE.match(line)
        if m and not line.startswith("###"):
            cur, in_head, gate = int(m.group(1)), True, None
            continue
        if line.startswith("#"):
            in_head = False
            g = pu.GATEHDR_RE.match(line)
            gate = int(g.group(1)) if g else None
            continue
        if in_head and cur == stage:
            d = STAGE_DEPS_RE.match(line.strip())
            if d:
                deps.update(_stage_refs(d.group(1)))
        if gate is not None and (state := co.box_state(line)):
            held.setdefault(gate, None)
            if state != "done" and not held[gate] and not co.waits_for_a_person(line):
                held[gate] = f"line {number}: {line.strip()[:120]}"
    deps.discard(stage)
    return [(n, held.get(n, "it has no checks")) for n in sorted(deps) if held.get(n, "it has no checks")]


def stage_order_marker(state, text):
    """` ⊘ STAGE ORDER` when the state file's stage depends on an unpassed gate.

    Blank if the parser cannot load: a redraw must never fail, and
    `--stage-order-check` — the gate — exits 2 on the same failure.
    """
    return f" {RED}⊘ STAGE ORDER{RESET}" if stage_order_broken(state, text) else ""


def stage_order_broken(state, text):
    """Whether stage_order_marker() shows — the state's stage depends on a gate
    that has not passed. False wherever the marker is blank."""
    stage = state.get("stage")
    if not isinstance(stage, int) or isinstance(stage, bool):
        return False
    try:
        bad = unpassed_dependencies(text, stage)
    except Exception:
        return False
    return bool(bad)


def render_pinned(state_file, state=None, width=0, label=None, text=None):
    """The one line for the plan the state file names.

    Kept as its own function, taking the state file rather than a plan path,
    because its output is pinned byte-for-byte by a golden of the one-plan
    output. render() below composes it with the rest.

    `text` lets the caller pass the plan's contents it has already read.
    group_plans() reads every chosen plan to work out the master/child
    structure, so without it each chosen file (up to MAX_BARS non-masters plus every open master) would be read TWICE per
    redraw — passing it is free, and it closes a (tiny) window where the
    two reads could disagree about the same file.

    The line itself is built by pinned_row(), which also returns the same
    figures as data for `--json`.
    """
    return pinned_row(state_file, state, width=width, label=label, text=text)["line"]


def run_recovered(state):
    """True when the run was rebuilt after its snapshot was lost: `recovery` names
    history (receipts, verifications, …) that no recovery can bring back."""
    rec = state.get("recovery") if isinstance(state, dict) else None
    missing = rec.get("missing_history") if isinstance(rec, dict) else None
    return isinstance(missing, list) and bool(missing)


def _group_fields(name, plan, done, total, role, gate_mark):
    """A `--json` group, every phase-part field null until a pinned row fills it."""
    return {"name": name, "plan": str(plan), "id": plan_id(plan),
            "done": done, "total": total, "role": role, "depth": 0, "gate_blocked": bool(gate_mark),
            "stage": None, "stage_count": None, "task": None, "phase": None,
            "stale_hours": None, "remediation_round": None,
            "remediation_budget": None, "blocked_note": None,
            "status_lag": None, "task_not_in_plan": None, "stage_order": None,
            "gate_id": None, "recovered": False}


def execution_module():
    spec = importlib.util.spec_from_file_location('execution_state',
              Path(__file__).resolve().with_name('plan_state.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def projection_state(state_file):
    """Legacy display is compatible; owned/versioned display must validate."""
    module = execution_module()
    try:
        owner = module.owner_of(repo_root_of(state_file))
    except Exception:
        owner = None  # compatible legacy display outside a registered Git run
    owned = False
    if owner is not None:
        try:
            owned = module.read_pointer(owner) is not None
        except Exception as exc:
            # A finished run on another branch is no run here (`show` says so).
            if module.result(repo_root_of(state_file), 'show', {})['status'] == 'no_active_plan':
                return None
            raise ValueError('state_error: invalid execution discovery metadata') from exc
    if owned:
        return owned_projection(module, state_file)
    # No run pointer: keep the legacy renderer's silence for unusable legacy
    # files. A parsed version marker still requires the shared owned reader.
    state = json.loads(pu.read_capped(state_file, STATE_READ_CAP))
    if isinstance(state, dict) and 'schema_version' in state:
        return owned_projection(module, state_file)
    return state


def owned_projection(module, state_file):
    """The shared reader's state, None when it reports no active plan, else an error."""
    outcome = module.result(repo_root_of(state_file), 'show', {})
    if outcome['status'] == 'no_active_plan':
        return None
    if outcome['status'] != 'ok':
        raise ValueError('state_error: ' + outcome.get('message', outcome['status']))
    return outcome['state']


# The hooks' run reader, at <plugin root>/hooks/ (owner-decision.py loads it the same way).
_CLASSIFY = Path(__file__).resolve().parents[3] / "hooks" / "plan_continue_classify.py"


_CLASSIFY_MODULE = None


def classify_module():
    """hooks/plan_continue_classify.py, loaded once per process."""
    global _CLASSIFY_MODULE
    if _CLASSIFY_MODULE is None:
        spec = importlib.util.spec_from_file_location("plan_continue_classify", _CLASSIFY)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _CLASSIFY_MODULE = module
    return _CLASSIFY_MODULE


def plan_closed_out(text, path=None):
    """plan_is_eligible()'s close-out rule alone: closeout_state.py's `abandoned` or
    `completed`. A `[~]` gate box nobody accepted keeps a plan in flight."""
    return co.closeout_state(text, path) in ("abandoned", "completed")


def run_finished(state, root, plan_path):
    """True when a state file's run is over, so it pins nothing.

    Over is either the hooks' own rule (a `complete` owned run whose plan has no open
    task) or a plan closed out while the state is not in `closeout`: close-out writes
    the **Completed:** line before `finish`, and that run is still live."""
    try:
        if classify_module().finished(state, root):
            return True
    except Exception:
        pass    # no hooks reader: the plan's own close-out line still decides
    if state.get("phase") == "closeout" and stale_hours(state) is None:
        return False    # a stale closeout over a closed-out plan is a leftover
    try:
        return plan_closed_out(_read_plan(plan_path), plan_path)
    except Exception:
        return False    # an unreadable plan is not shown finished


def fresh_runs_elsewhere(root):
    """[(state file, state)] for each fresh run in the repo's OTHER worktrees.

    Read with the hooks' other_runs(), then held to the display's own
    rule: a finished run (run_finished) or a stale one (not updated for STALE_AFTER_H)
    does not compete. A worktree that is gone or unreadable holds nothing."""
    runs, _ = classify_module().other_runs(root)
    fresh = []
    for wt, state in runs:
        state_file = Path(wt) / ".claude" / "plan-progress.json"
        try:
            plan = pinned_plan_path(state, state_file)
            if stale_hours(state) is None and not run_finished(state, Path(wt), plan):
                fresh.append((state_file, state))
        except Exception:
            continue
    return fresh


def missing_projection_error(cwd):
    """A run pointer survives snapshot loss; no Git run remains ordinary idle."""
    try:
        probe = subprocess.run(['git', '-C', str(cwd), 'rev-parse', '--show-toplevel'],
                               capture_output=True, text=True, timeout=10)
        if probe.returncode == 0:
            outcome = execution_module().result(probe.stdout.strip(), 'show', {})
            if outcome['status'] == 'state_error':
                return 'state_error: ' + outcome.get('message', 'invalid execution snapshot')
    except Exception:
        pass
    return None


def pinned_row(state_file, state=None, width=0, label=None, text=None):
    """{"line", "fields", "text", "path"} for the pinned plan.

    `line` is render_pinned()'s line and `fields` its `--json` group. Both come
    from one read of the plan, and done/total/stage count from one
    parse_plan() call. The markers then re-scan that same text, once each, and
    each JSON marker field comes from the same helper as its text marker.
    """
    if state is None:
        state = projection_state(state_file)
    plan = pinned_plan_path(state, state_file)
    if text is None:
        # Capped like every plan read, but not counted in PLAN_READS: that counter
        # measures the discovery scan the cache exists to save.
        text = _read_capped(plan, PLAN_READ_CAP, errors="ignore")
    done, total, stage_count = parse_plan(text, plan)
    name = label if label is not None else plan_name(plan)
    gate_mark = blocked_gate_marker(text, plan)
    bar_line = _bar_line(name, done, total, CYAN, width)
    out = bar_line + gate_mark

    # Built as a list so the ` · ` separator is emitted only when something
    # actually follows it. Appended unconditionally before a possibly-empty
    # phase, it would leave a dangling "(100%) · " for a file this renderer
    # cannot read.
    tail = []
    pos = stage_position(state, stage_count)
    if pos:
        tail.append(f"S{pos[0]}/{pos[1]}")
    shown = label_state(state, text)
    part = phase_part(shown)
    if part:
        tail.append(part)
    if state.get('schema_version')==2 and state.get('qualification') in ('no_go','blocked'):
        tail.append('qualification '+state['qualification'])
    recovered = run_recovered(state)
    if recovered:
        tail.append('⚠ recovered')
    if tail:
        if total:
            out += f" {DIM}·{RESET} "
        out += " ".join(tail)
    out += status_lag(state, text, plan)
    out += stage_order_marker(state, text)
    out += staleness(state)

    fields = _group_fields(name, plan, done, total, "pinned", gate_mark)
    # Everything the line shows after its bar, as plain text: a front end that
    # draws its own bar (the Claude Code band) shows this verbatim rather than
    # re-deriving the phase part and markers.
    fields["tail"], fields["tail_spans"] = tail_parts(out[len(bar_line):])
    fields["stage"], fields["stage_count"] = stage_pair(state, stage_count)
    task = shown.get("task")
    fields["task"] = task if isinstance(task, str) and TASK_ID_RE.match(task) else None
    phase = state.get("phase", "task")
    fields["phase"] = phase if isinstance(phase, str) and phase in KNOWN_PHASES else None
    fields["stale_hours"] = stale_hours(state)
    # The RECORDED round, whatever the phase -- what --budget-check reads. The
    # text shows it inside the gate phase only.
    rem = remediation(state)
    if rem is not None:
        fields["remediation_round"], fields["remediation_budget"] = rem
    # The run's last gate, kept after the run leaves it: pair it with `phase` to tell
    # an open gate's round from one a later stage carries.
    gate = state.get("gate")
    gid = gate.get("id") if isinstance(gate, dict) else None
    fields["gate_id"] = gid if isinstance(gid, str) and gid else None
    fields["recovered"] = recovered
    if fields["phase"] == "blocked":
        # Unclipped: the text cuts it to NOTE_WIDTH, the JSON has no column.
        fields["blocked_note"] = plain(blocker_note(state)) or None
    fields["status_lag"], fields["task_not_in_plan"] = lag_of(state, text)
    # true exactly when the text shows ` ⊘ STAGE ORDER`; never null on a pinned
    # group, always null on the others (they have no state to read a stage from).
    fields["stage_order"] = stage_order_broken(state, text)
    return {"line": out, "fields": fields, "text": text, "path": plan}


def render_other(plan_path, width=0, label=None, text=None):
    """A bar line for a discovered plan that is NOT the one being executed.

    No phase part and no staleness marker: those describe an execution this
    session is driving, and nothing is driving these. Here that distinction
    falls out of not having a state to read.
    """
    return other_row(plan_path, width=width, label=label, text=text)["line"]


def other_row(plan_path, width=0, label=None, text=None):
    """{"line", "fields", "text", "path"} for a discovered plan — see render_other()."""
    if text is None:
        text = _read_plan(plan_path)
    done, total, _ = parse_plan(text, plan_path)
    name = label if label is not None else plan_name(plan_path)
    gate_mark = blocked_gate_marker(text, plan_path)
    role = "master" if pu.is_master_plan(text, plan_path) else "other"
    fields = _group_fields(name, plan_path, done, total, role, gate_mark)
    # Every task done and no close-out line: the plan reads 100% yet is not closed.
    pending = (f" {DIM}◌ close-out pending{RESET}"
               if total > 0 and done == total and not gate_mark else "")
    fields["tail"], fields["tail_spans"] = tail_parts(gate_mark + pending)
    return {"line": _bar_line(name, done, total, DIM, width) + gate_mark + pending,
            "fields": fields, "text": text, "path": plan_path}


STAGE_NAME_RE = re.compile(r"^##\s+Stage\s+\d+\s*(?:[:—–-]\s*)?(.*?)\s*$", re.I)


def plan_detail(text, path):
    """The pinned plan's stages, each with its gate tally and its tasks.

    Same contract readers as the bar: pu.STAGEHDR_RE / TASK_RE / STATUS_RE /
    GATEHDR_RE / GATE_ITEM_RE, and a task's `status` is pu.status_state()'s
    word for its first Status line (`done`, `partial`, `open`), or null when it
    has none the contract recognises. Tasks above the first `## Stage` heading
    (a light plan has none) go in a stage whose number and name are null.
    """
    stages, by_num, gates = [], {}, {}
    cur, task, gate = None, None, None
    for line in text.splitlines():
        sh = pu.STAGEHDR_RE.match(line)
        if sh:
            num = int(sh.group(1))
            task, gate = None, None
            # A heading repeating a stage number (`## Stage 1 Gate Report`, a
            # re-run's) is that stage's, as parse_plan() counts stages as a set.
            if num in by_num:
                cur = by_num[num]
                continue
            nm = STAGE_NAME_RE.match(line)
            cur = {"number": num, "name": plain(nm.group(1) if nm else "") or None,
                   "gate_checked": 0, "gate_total": 0, "tasks": []}
            stages.append(cur)
            by_num[num] = cur
            continue
        if line.startswith("#"):
            gate = None
            g = pu.GATEHDR_RE.match(line)
            if g:
                gate = int(g.group(1))
                gates.setdefault(gate, [])
                task = None
                continue
        tm = pu.TASK_RE.match(line)
        if tm:
            if cur is None:
                cur = {"number": None, "name": None,
                       "gate_checked": 0, "gate_total": 0, "tasks": []}
                stages.append(cur)
            task = {"id": tm.group(1), "title": plain(tm.group(2)).strip(), "status": None}
            cur["tasks"].append(task)
            continue
        if line.startswith("#"):
            task = None
            continue
        if gate is not None:
            item = pu.GATE_ITEM_RE.match(line)
            if item:
                gates[gate].append(pu.gate_item_state(item.group(1)))
            continue
        sm = pu.STATUS_RE.match(line)
        if sm and task is not None and task["status"] is None:
            task["status"] = pu.status_state(sm.group(1))
    for num, items in gates.items():
        if num in by_num:
            by_num[num]["gate_checked"] = sum(s == "done" for s in items)
            by_num[num]["gate_total"] = len(items)
    detail = {"plan": str(path), "name": plan_name(path), "stages": stages}
    if pu.is_master_plan(text, path):
        detail["subplans"] = master_register(text, path)
    return detail


def master_register(text, path):
    """Every `### Sub-plan N:` entry of a master, in register order.

    Discovery shows only the sub-plans in flight, so a pane drawing a master
    from the groups alone never shows a finished or unstarted one. This reads the
    register itself: each entry's number, title and register `status`, and —
    from the plan its `- **Plan:**` link names — that plan's path, `id`, display
    `name` and its own `done`/`total`. An entry whose plan cannot be read keeps
    its place with `plan`, `id`, `done` and `total` null, and its `name` from the
    link's filename (its title when it has no link). `number` is null for a
    heading number too long to be one.
    """
    entries, cur = [], None
    for line in text.splitlines():
        sm = pu.SUBPLAN_RE.match(line)
        if sm:
            # A heading's number is author text: one too long for int() costs
            # the entry its number, never the whole breakdown.
            digits = sm.group(1)
            cur = {"number": int(digits) if len(digits) <= 9 else None,
                   "title": plain(sm.group(2)).strip(),
                   "status": None, "link": None}
            entries.append(cur)
            continue
        if cur is None:
            continue
        if line.startswith("## "):
            cur = None
            continue
        st = pu.STATUS_RE.match(line)
        if st and cur["status"] is None:
            cur["status"] = pu.status_state(st.group(1))
        lk = pu.SUBPLAN_LINK_RE.match(line)
        if lk and cur["link"] is None:
            cur["link"] = pu.link_target(lk.group(1))
    out = []
    for e in entries:
        sub = path.parent / e["link"] if e["link"] else None
        row = {"number": e["number"], "title": e["title"], "status": e["status"],
               "plan": None, "name": relative_name(sub, path) if sub else e["title"],
               "id": None, "done": None, "total": None}
        if sub is not None and _is_file(sub):
            sub_text = _plan_text(sub)
            try:
                resolved = str(sub.resolve())
            except (*BAD_PATH, RuntimeError):   # RuntimeError: a symlink loop, Python <= 3.12
                resolved = None
            if sub_text and resolved is not None:
                done, total, _ = parse_plan(sub_text, sub)
                row.update(plan=resolved, id=plan_id(sub), done=done, total=total)
        out.append(row)
    return out


def current_run(cwd):
    """The run the display marks as current from `cwd`, as a dict:
    `state_file`, `state` and `pinned` (all None when no run is current), `own_root`
    (this worktree's root, or `cwd` with no state file), `own_state_file` (the file
    find_state() found, whatever it holds) and `state_error`.

    Order: this worktree's fresh run, else the one fresh run among the other
    worktrees (two or more mark none current), else this worktree's stale run.
    A finished run (run_finished) and an unreadable state are no run. A failure in
    the cross-worktree read costs that pin only. context-usage.py's sidecar_root()
    calls this too, so the sidecar sits with the run the display pins."""
    state_file = own_state_file = find_state(cwd)
    state = pinned = None
    state_error = None
    if state_file is None:
        # find_state cannot discover a deleted owned snapshot. The common-dir
        # run pointer distinguishes that interruption from an idle repository.
        state_error = missing_projection_error(cwd)
    if state_file is not None:
        try:
            # ONE read, one anchoring. Re-reading to recompute `pinned` would
            # race executing-plans' overwrite-not-patch state writes: a rewrite
            # landing between the two reads would make the second one fail and
            # silently disable dedup for that redraw.
            state = projection_state(state_file)
            pinned = None if state is None else pinned_plan_path(state, state_file)
            if state is not None and run_finished(state, repo_root_of(state_file), pinned):
                # The file stays where it is; its plan gets a row only if
                # discovery finds it in flight.
                state = pinned = None
        except Exception as exc:
            if 'state_error:' in str(exc):
                state_error = str(exc)
            state = pinned = None   # an unreadable state file pins nothing

    own_root = repo_root_of(state_file) if state_file is not None else Path(cwd)
    if state is None or stale_hours(state) is not None:
        try:
            elsewhere = fresh_runs_elsewhere(own_root)
            if len(elsewhere) == 1:
                state_file, state = elsewhere[0]
                pinned = pinned_plan_path(state, state_file)
            elif elsewhere:
                state = pinned = None
        except Exception:
            pass
    if state is None:
        state_file = None
    return {"state_file": state_file, "state": state, "pinned": pinned,
            "own_root": own_root, "own_state_file": own_state_file,
            "state_error": state_error}


def build_model(cwd, with_detail=False):
    """THE model: {"groups": [row, ...], "detail": dict|None, "details": dict}.

    Both outputs are read off it -- render() takes each row's `line`,
    `--json` takes each row's `fields` -- so the text bars and the JSON groups
    come from one discovery, one grouping and one read per plan, and cannot
    disagree about which plans there are or what they count.

    `detail` is the pinned plan's stage/task breakdown. It is built only when
    `with_detail` asks for it, so a statusline redraw never pays for a scan
    it would throw away. It is None otherwise, and None when no pinned bar
    rendered. `details` is the same breakdown for every row, keyed by its `id`,
    built from the text each row already read (no extra file read); a row whose
    breakdown cannot be built maps to None. Also only under `with_detail`.

    Every step degrades to "fewer rows", never to an exception -- see render().
    """
    run = current_run(cwd)
    if run["state_error"]:
        print(run["state_error"], file=sys.stderr)
    state_file, state, pinned = run["state_file"], run["state"], run["pinned"]
    state_error, own_root = run["state_error"], run["own_root"]

    chosen = []
    try:
        # lib/records_home.py asks about a linked worktree's main worktree, so a managed
        # home is shared, while in-tree records (exit 3) stay this checkout's own docs/.
        plans_dir = records_plans_dir(own_root)
        if plans_dir is not None:
            cache = own_root / ".claude" / CACHE_NAME
            chosen = discover_plans(plans_dir, pinned=pinned, cache_file=cache)
    except Exception:
        chosen = []                 # discovery is additive: never costs the pinned bar

    # A run pinned from another worktree with in-tree records: this checkout's own copy
    # of its plan (same path under each worktree) is the same plan, so it draws once.
    try:
        if pinned is not None and state_file is not None:
            run_root = repo_root_of(state_file).resolve()
            if run_root != Path(own_root).resolve():
                rel = Path(pinned).resolve().relative_to(run_root)
                twin = Path(own_root).resolve() / rel
                chosen = [p for p in chosen if not _same_file(p, twin)]
    except (ValueError, *BAD_PATH):
        pass    # the plan is not inside the run's worktree: no in-tree twin to drop

    # Discovery normally returns the pinned plan itself, but it returns nothing
    # at all when the records home has no plans directory, that directory is
    # unreadable, or the scan raised. The plan this session is executing has to
    # render in every one of those cases -- it is the bar that matters most.
    if pinned is not None and _is_file(pinned) and not any(
            _same_file(p, pinned) for p in chosen):
        chosen.insert(0, pinned)

    # A sub-plan can run in another repo while its master stays in the first repo's
    # records home, which discovery here never scans. Its `Master:` backlink still
    # names it, so an open master is drawn above it from there.
    try:
        if pinned is not None and any(_same_file(p, pinned) for p in chosen):
            master = master_of(_plan_text(pinned), pinned)
            if (master is not None and _is_file(master)
                    and not any(_same_file(p, master) for p in chosen)
                    and plan_is_eligible(_plan_text(master), master)):
                chosen.append(master)
    except Exception:
        pass    # the master row is extra; it never costs the pinned bar

    # BAD_PATH above fixes the root cause; this bounds the blast radius of the
    # NEXT one. group_plans() is the only step between having the plans and
    # printing them, so anything it raises costs every bar at once — including
    # the pinned bar the whole function above works to preserve. Grouping is
    # decoration; losing it must cost the glyphs, never the lines.
    try:
        grouped = group_plans(chosen, pinned=pinned)
    except Exception:
        grouped = [(p, "", plan_name(p), None) for p in chosen]

    # ONE width for every line, computed from the paths before anything is
    # rendered -- so a child's bar lands on the same column as its master's.
    # Cheap: plan_name() reads the filename, never the file.
    try:
        width = name_column([lab for _, _, lab, _ in grouped],
                            [pre for _, pre, _, _ in grouped])
    except Exception:
        width = 0       # unaligned bars beat no bars -- see group_plans() above

    rows, detail, details = [], None, {}
    for path, prefix, label, text in grouped:
        # `width - visible_len(prefix)` goes NEGATIVE when the width fallback
        # above fired. _bar_line() is what actually handles that (and is what
        # the suite pins); this clamp is redundant, kept so the negative case is
        # named where it arises instead of only where it is absorbed.
        avail = max(0, width - visible_len(prefix))
        # Per line, not per block: an unreadable plan costs its own bar and
        # leaves its siblings standing.
        try:
            if state is not None and pinned is not None and _same_file(path, pinned):
                row = pinned_row(state_file, state, width=avail, label=label, text=text)
                try:
                    if with_detail:
                        detail = plan_detail(row["text"], row["path"])
                except Exception:
                    detail = None   # the breakdown is extra; it never costs the bar
            else:
                row = other_row(path, width=avail, label=label, text=text)
        except Exception:
            continue
        row["line"] = prefix + row["line"]
        # The whole line as spans: a front end that cannot print the text's colour
        # codes draws these, and so shows the status line's own columns and glyphs.
        row["fields"]["line_spans"] = line_spans(row["line"])
        if prefix:
            row["fields"]["depth"] = 1
            if row["fields"]["role"] == "other":
                row["fields"]["role"] = "child"
        if with_detail:
            try:
                # The pinned row's breakdown is `detail`, already built: one parse per plan.
                pinned_row_here = row["fields"]["role"] == "pinned"
                details[row["fields"]["id"]] = (
                    detail if pinned_row_here else plan_detail(row["text"], row["path"]))
            except Exception:
                details[row["fields"]["id"]] = None   # extra; never costs the bar
        rows.append(row)
    model = {"groups": rows, "detail": detail, "details": details}
    if state_error:
        model.update(state_status='state_error', state_message=state_error.splitlines()[0])
    return model


def render(cwd):
    """Every line the status line should carry, in order — possibly none.

    The pinned plan (the one the state file names) keeps render_pinned()'s exact
    byte-for-byte output, and its group leads. Other in-flight plans for the
    same project follow, each master immediately above its own sub-plans.
    It returns a LIST rather than a string: main() prints each element on its own line, so a second bar costs a line rather
    than a rewrite.

    Every step degrades to "fewer lines", never to an exception — this is still
    the statusline. Note which corpus lane proves what: lane A (`python3
    plan-progress.py`) comes through main() into here and so exercises the
    guards in build_model(); lane B deliberately BYPASSES this function to call
    the discovery surface raw, precisely so those guards cannot mask a function
    that fails to degrade on its own. Reading lane B as evidence about this
    function's exception safety gets it exactly backwards.
    """
    return [row["line"] for row in build_model(cwd)["groups"]]


def render_json(cwd):
    """The `--json` document for `cwd`: build_model() with the lines left out.

    `groups[]` is one object per text line, in the same order. Its `role` is
    `pinned` (the state file's plan), else `master` (a master plan), else
    `child` (a sub-plan under its master's bar), else `other`; `depth` is 1
    under a tree glyph. The phase-part fields are null except on the pinned
    group. `stage_order` is a boolean: true exactly when the text shows
    ` ⊘ STAGE ORDER`. `status_lag` is the lagging task count or null, and
    `task_not_in_plan` is the text's ` ⚠ not in plan`. `tail` is the line's
    own text after its bar, plain (no SGR, no control characters): a front end
    that draws its own bar shows it verbatim instead of re-deriving the phase
    part and markers. `tail_spans` is that text split at the line's own colour
    codes, `[{text, color, dim}]` (see tail_parts()), and `id` is a short stable
    id for the plan (plan_id()). `line_spans` is the whole text line split the
    same way, spaces kept (see line_spans()): a front end that draws it shows the
    status line itself.

    The document also carries `palette`, the five role colours as hex, and
    `details`, every group's stage/task breakdown keyed by its `id`. `detail`
    stays the pinned plan's.
    """
    model = build_model(cwd, with_detail=True)
    output = {"groups": [row["fields"] for row in model["groups"]],
                       "detail": model["detail"], "details": model["details"],
                       "palette": palette()}
    for key in ('state_status', 'state_message'):
        if key in model:
            output[key] = model[key]
    return json.dumps(output, ensure_ascii=False)


def budget_check(cwd):
    """Read-only compatibility wrapper; plan-state owns reservation/accounting.

    Legacy positive counters are ambiguous, so require evidenced migration rather
    than diagnosing them as exhausted. Idle legacy projections stay readable.
    """
    sf = find_state(cwd)
    try:
        if sf is not None:
            state = projection_state(sf)
            if state is not None and not isinstance(state, dict):
                raise ValueError('state is not an object')
            if state is not None and 'schema_version' not in state:
                rnd = state.get('remediation_round')
                if rnd is None and 'remediation_round' not in state:
                    return 0  # labeled legacy compatibility, not mutation authority
                print('state_error: legacy round requires evidenced migration', file=sys.stderr)
                return 3
        module = execution_module()
        if sf is None:
            probe = subprocess.run(['git', '-C', str(cwd), 'rev-parse', '--show-toplevel'],
                                   capture_output=True, text=True, timeout=10)
            if probe.returncode != 0:
                return 0  # no_active_plan outside a Git run
        outcome = module.budget_result(cwd)
        if outcome['status'] not in ('ok', 'no_active_plan'):
            print(outcome['status'] + ': ' + outcome.get('message', ''), file=sys.stderr)
        return module.EXITS[outcome['status']]
    except Exception as exc:
        print('state_error: cannot read execution state (' + type(exc).__name__ + ')', file=sys.stderr)
        return 3


# The call each hand-parsed argument failure ends with, so a wrong call is answered
# with one that works (the same `example:` line the argparse scripts print).
STAGE_ORDER_EXAMPLE = "python3 <planning-plugin>/skills/executing-plans/scripts/plan-progress.py --stage-order-check --stage 1 --plan <plan>"
JSON_EXAMPLE = "echo '{\"cwd\": \"<repo>\"}' | python3 <planning-plugin>/skills/executing-plans/scripts/plan-progress.py --json"


def stage_order_check(cwd, args=()):
    """Exit status for `--stage-order-check [--stage N] [--plan <path>]`: 0 when the
    stage may open, 2 when a stage it depends on has a gate that has not passed (unpassed_dependencies()),
    or a sub-plan it depends on has a check in the master's register that has not passed (closeout_state.held_by_master()).

    Run at stage open, before the stage's first task — and so BEFORE the state file
    moves to it. `--stage N` names the stage being opened; without it the check reads
    the file's `stage`, which at that moment is the stage already running (so the check
    would pass a Stage 4 opened over an open Stage 3 gate). `--plan` names the plan when there is no state file to read it from.

    Without `--stage`, silent 0 where no stage is open — no state file, or no `stage`.
    With `--stage`, the caller asked about a specific stage, so a plan that cannot be
    found or read exits 2: an unreadable plan cannot prove the order holds.
    """
    args = list(args)

    def opt(name):
        if name not in args:
            return None
        i = args.index(name)
        return args[i + 1] if i + 1 < len(args) else ""

    stage_arg, plan_arg = opt("--stage"), opt("--plan")
    state, sf = {}, find_state(cwd)
    if sf is None:
        error = missing_projection_error(cwd)
        if error:
            print(error, file=sys.stderr)
            return 3
    if sf is not None:
        try:
            state = projection_state(sf)
        except (OSError, ValueError) as e:
            print(f"FAIL: cannot read {sf}: {e}", file=sys.stderr)
            return 3 if 'state_error:' in str(e) else 2
        if not isinstance(state, dict):
            state = {}
    if stage_arg is not None:
        try:
            stage = int(stage_arg)
        except ValueError:
            print(f"FAIL: --stage takes a stage number (got {stage_arg!r})", file=sys.stderr)
            print(f"example: {STAGE_ORDER_EXAMPLE}", file=sys.stderr)
            return 2
    else:
        stage = state.get("stage")
        if not isinstance(stage, int) or isinstance(stage, bool):
            return 0
    if plan_arg:
        plan = Path(plan_arg)
    elif state.get("plan") and sf is not None:
        plan = pinned_plan_path(state, sf)
    elif stage_arg is not None:
        print("FAIL: no plan to read — pass --plan or write the state file first",
              file=sys.stderr)
        print(f"example: {STAGE_ORDER_EXAMPLE}", file=sys.stderr)
        return 2
    else:
        return 0
    try:
        text = plan.read_text(errors="ignore")
    except BAD_PATH as e:
        print(f"FAIL: cannot read plan {plan}: {e}", file=sys.stderr)
        return 2
    bad = unpassed_dependencies(text, stage)
    for n, line in bad:
        print(f"FAIL: Stage {stage} depends on Stage {n}, whose gate is not passed: a check in it is not `[x]`. One that "
              "only a person can do is `[~]`, with *(person-check: <who does what>)* at its line's end\n"
              f"  {line}", file=sys.stderr)
    held = co.held_by_master(text, plan)
    for n, number, _state, line in held:
        print(f"FAIL: this sub-plan depends on Sub-plan {n}, and a check of its gate in the master has not passed\n"
              f"  master line {number}: {line}", file=sys.stderr)
    return 2 if bad or held else 0


# THE RECORDS-HOME READS RUN IN A FORKED CHILD, and the parent waits at most
# CHILD_DEADLINE_S for its answer. On a dead network mount stat(2) sleeps
# uninterruptibly (state D): no signal ends that sleep, a stuck thread holds up
# process exit (exit_group waits for every thread), and timeout(1) cannot kill
# it either -- so neither an alarm nor a joined thread frees the caller. Only a
# process that never made the syscall can walk away from it. Its callers allow
# 5 s (the chain's BAR_TIMEOUT, the band's timeoutMs, the OpenCode slot's
# RENDER_TIMEOUT_MS) or 4 s (the Codex provider's RENDER_TIMEOUT, inside Codex's
# 5 s per read); this leaves room for interpreter start-up inside that.
CHILD_DEADLINE_S = 3.0
# Below this much time left once the reader lock is won, no reader is forked: it could
# not answer before the deadline, so the fork would cost a process and buy no bar.
READER_FLOOR_S = 0.5
# The parent's read size on the answer pipe; correctness does not depend on it.
ANSWER_CHUNK = 65536
# Where /dev/fd cannot be listed, the child closes inherited fds below this one.
FD_CLOSE_CEILING = 256


def _test_stall():
    """Test seam: PLAN_PROGRESS_TEST_STALL_S (seconds) makes the reads sleep that
    long before the first one, standing in for a dead mount. Inert when unset."""
    raw = os.environ.get("PLAN_PROGRESS_TEST_STALL_S")
    if not raw:
        return
    try:
        seconds = float(raw)
    except ValueError:
        return
    if seconds > 0:
        time.sleep(seconds)


def _text_answer(cwd):
    """(stdout lines, exit status) for the status-line path."""
    _test_stall()
    try:
        return render(cwd), 0
    except Exception:
        return [], 0        # what the bottom-of-file handler made of it in-process


def _json_answer(cwd):
    """(stdout lines, exit status) for `--json`."""
    _test_stall()
    try:
        return [render_json(cwd)], 0
    except Exception as e:
        print(f"FAIL: --json crashed: {e!r}", file=sys.stderr)
        return [], 2


def _emit(answer):
    """Print an answer exactly as the in-process code printed it; return its status.

    The child's own stdout/stderr text comes first, then the lines one print()
    at a time (so an unencodable line costs what it always cost).
    """
    sys.stderr.write(answer["err"])
    sys.stdout.write(answer["out"])
    for line in answer["lines"]:
        print(line)
    sys.stdout.flush()
    sys.stderr.flush()
    return answer["status"]


# ONE READER PER CWD. A reader stuck on a dead mount stays stuck until the mount
# recovers, and the status line redraws every few seconds: without a bound, each
# redraw would leave one more stuck process behind. The reader holds an flock on a
# per-user, per-cwd file in the system temp directory (never on the records home,
# which may be the dead mount) for as long as it lives. A redraw waits for that lock
# inside its own CHILD_DEADLINE_S: a healthy reader -- the status line and the band
# redrawing on the same event -- lets go within milliseconds and both draw; a stuck
# one outlasts the wait, and the redraw forks nothing and draws no bar. The bound is
# per cwd, not per mount. The zero-byte lock files are left in place, one per user
# and cwd. Where no lock can be had (no fcntl, an unwritable temp directory, a file
# another user owns), redraws fork as before, unbounded.
try:
    import fcntl
except ImportError:         # not on this platform: no lock, no bound
    fcntl = None
# How often a redraw retries a held reader lock while its deadline lasts.
LOCK_POLL_S = 0.02
# The longest a reader lives. A stall SIGALRM can interrupt (a FIFO, a hung network
# call) ends here and frees the lock; a read in uninterruptible sleep on a dead
# mount does not, and is what the lock is for.
READER_LIFETIME_S = 60


def _reader_lock_path(cwd, tmpdir=None):
    """The lock file for cwd's reader, in `tmpdir` (default: the system temp dir).
    abspath, never resolve(): the name must not cost a stat of a path that may be on
    the dead mount."""
    key = os.path.abspath(str(cwd)).encode("utf-8", "surrogatepass")
    name = "plan-progress-reader-%d-%s.lock" % (os.getuid(), hashlib.sha256(key).hexdigest()[:16])
    return os.path.join(tmpdir or tempfile.gettempdir(), name)


def _reader_lock(cwd, deadline):
    """An fd holding cwd's reader lock; "busy" if another reader still held it at
    `deadline`; None when no lock can be had. Never raises: everything before the
    fork runs outside the child's crash handling."""
    if fcntl is None:
        return None
    try:
        fd = os.open(_reader_lock_path(cwd),
                     os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
                     | getattr(os, "O_NONBLOCK", 0), 0o600)
    except Exception:
        return None
    try:
        st = os.fstat(fd)
        if st.st_uid != os.getuid() or not stat.S_ISREG(st.st_mode):
            os.close(fd)        # another user's file must not be able to hold our bars
            return None
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    return "busy"
                time.sleep(LOCK_POLL_S)
    except Exception:
        os.close(fd)
        return None


def _bounded(compute, cwd):
    """compute(cwd)'s answer, read in a forked child; None if it did not come in time,
    if an earlier reader of this cwd was still stuck, or if less than READER_FLOOR_S was
    left once the lock was won (then no child is forked).

    The answer is {"lines", "status", "out", "err"}. Where there is no
    fork, compute runs here, unbounded, exactly as before. One deadline covers the
    wait for the lock and the wait for the answer.
    """
    if not hasattr(os, "fork"):
        lines, status = compute(cwd)
        return {"lines": lines, "status": status, "out": "", "err": ""}
    deadline = time.monotonic() + CHILD_DEADLINE_S
    lock = _reader_lock(cwd, deadline)
    if lock == "busy":
        return None
    if deadline - time.monotonic() < READER_FLOOR_S:
        if lock is not None:
            os.close(lock)
        return None     # too late to wait for an answer: fork nothing, draw no bar
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        r, w = os.pipe()
        pid = os.fork()
    except OSError:
        # Out of processes or fds. Reading here could be the stall itself.
        if lock is not None:
            os.close(lock)
        return None
    if pid == 0:
        _child(compute, cwd, r, w, lock)    # never returns
    os.close(w)
    if lock is not None:
        os.close(lock)      # the child's inherited fd keeps the lock until it exits
    chunks = []
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([r], [], [], left)[0]:
                return None             # gave up: the child is left to its syscall
            chunk = os.read(r, ANSWER_CHUNK)
            if not chunk:
                break
            chunks.append(chunk)
    finally:
        os.close(r)
        try:
            os.waitpid(pid, os.WNOHANG)     # reap if done; never wait for it
        except OSError:
            pass
    try:
        answer = json.loads(b"".join(chunks))
        return answer if isinstance(answer, dict) else None
    except ValueError:
        return None                     # the child died mid-answer


def _child(compute, cwd, r, w, lock=None):
    """The forked reader: compute, send the answer over `w`, write the cache, os._exit.

    Fds 0-2 go to /dev/null and every other inherited fd is closed BEFORE any
    read. A caller reading our stdout to EOF (the chain's `$(...)`) would
    otherwise wait for this child too, stalled or not, which is the whole wait
    the fork exists to avoid. Text that would have gone to stdout/stderr is
    captured and sent with the answer for the parent to print.

    The cache lives in <repo>/.claude, which the reads never touched, so its write can
    stall where they did not. It runs here, after `w` closes: the parent has its answer
    and exits, and the caller (which waits for that exit) is free. This process still
    holds the lock and its lifetime, so a stuck write counts as the one stuck reader.
    """
    global _DEFERRED_CACHE_WRITES
    try:
        os.close(r)
        null = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(null, fd)
        try:
            inherited = [int(n) for n in os.listdir("/dev/fd")]
        except (OSError, ValueError):
            inherited = range(3, FD_CLOSE_CEILING)
        for fd in inherited:
            if fd > 2 and fd not in (w, lock):
                try:
                    os.close(fd)
                except OSError:
                    pass
        if hasattr(signal, "alarm"):
            # The default action ends the process, and with it the lock.
            signal.signal(signal.SIGALRM, signal.SIG_DFL)
            signal.alarm(READER_LIFETIME_S)
        sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
        _DEFERRED_CACHE_WRITES = []
        try:
            lines, status = compute(cwd)
        except Exception:
            lines, status = [], 0
        answer = json.dumps({"lines": lines, "status": status,
                             "out": sys.stdout.getvalue(), "err": sys.stderr.getvalue()}).encode()
        view = memoryview(answer)
        while view:
            view = view[os.write(w, view):]
        os.close(w)
        writes, _DEFERRED_CACHE_WRITES = _DEFERRED_CACHE_WRITES, None
        for args in writes:
            _write_cache(*args)
    except BaseException:
        pass                # a parent that gave up closed the pipe: BrokenPipeError
    finally:
        os._exit(0)


def main():
    if "--budget-check" in sys.argv[1:]:
        sys.exit(budget_check(os.getcwd()))
    if "--stage-order-check" in sys.argv[1:]:
        try:
            status = stage_order_check(os.getcwd(), sys.argv[1:])
        except Exception as e:
            print(f"FAIL: --stage-order-check crashed: {e!r}", file=sys.stderr)
            status = 2
        sys.exit(status)
    if "--json" in sys.argv[1:]:
        # Its own handler, not the bottom-of-file one that exits 0: a crash
        # outside build_model() -- unreadable stdin, a stdin that is not a JSON
        # object -- is a FAIL line and exit 2 rather than a silent 0. It does
        # NOT make an empty `groups` proof that nothing is in flight:
        # build_model() degrades like the text bars do, so a broken records
        # home, an unreadable state file or a plan that cannot be read costs rows
        # silently and can leave `{"groups": [], "detail": null}`.
        extra = [a for a in sys.argv[1:] if a != "--json"]
        if extra:
            print(f"FAIL: --json takes no other arguments (got {' '.join(extra)})",
                  file=sys.stderr)
            print(f"example: {JSON_EXAMPLE}", file=sys.stderr)
            sys.exit(2)
        try:
            raw = sys.stdin.read()
            data = json.loads(raw) if raw.strip() else {}
            cwd = data.get("cwd") or (data.get("workspace") or {}).get("current_dir") or "."
        except Exception as e:
            print(f"FAIL: --json crashed: {e!r}", file=sys.stderr)
            sys.exit(2)
        answer = _bounded(_json_answer, cwd)
        if answer is None:
            # Not exit 0: the band keeps its last model on any failure, and a
            # document that never arrived must not read as one that did.
            print(f"FAIL: --json: the records home did not answer within "
                  f"{CHILD_DEADLINE_S:g} s, or an earlier reader of it is still waiting",
                  file=sys.stderr)
            sys.exit(2)
        sys.exit(_emit(answer))
    raw = sys.stdin.read()
    data = json.loads(raw) if raw.strip() else {}
    cwd = data.get("cwd") or (data.get("workspace") or {}).get("current_dir") or "."
    answer = _bounded(_text_answer, cwd)
    if answer is not None:      # no answer in time: no bars, exit 0 -- this is the statusline
        _emit(answer)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # A statusline must never print a traceback — blank line beats noise.
        # SystemExit is not an Exception, so --budget-check's status survives
        # this handler; that is load-bearing, not incidental.
        sys.exit(0)
