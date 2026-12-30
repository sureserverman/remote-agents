#!/usr/bin/env python3
"""Write and check the files a supervised session handoff leaves for its supervisor.

Why this exists: when a plan executor hands off to a fresh session, the supervisor
(the program that launched it) must learn that the handoff is ready, whether the
fresh session took it, and why it failed if it did not. Files under
<root>/.claude/handoffs/ are that channel. This script is the one writer and the one
reader on the planning side, so the protocol is spelled in one place.

Subcommands, each with `--root <repo>`:

    new-id           print `h-` + 20 lowercase hex chars (secrets.token_hex(10))
    checkpoint       write the plan's RESUME HERE block: last in the file, one field per
                     line, every older block heading demoted to `**Earlier RESUME HERE (`
    ready            write <id>.ready.json     (event HANDOFF_READY)
    accept           write <id>.accepted.json  (event HANDOFF_ACCEPTED)
    fail             write <id>.failed.json    (event HANDOFF_FAILED, --code required)
    plan             print the `plan` a valid <id>.ready.json names. With no such file, print
                     `resume-held` and the block's fields when this root's own run is held for
                     the id and the block is one `ready` would publish; else print the code,
                     exit 3. With --handoff-root (version 2) only the envelope answers
    verify           exit 0 when the handoff checks out, else print a failure code, exit 3
    request-pending  exit 0 when request.json asks this managed session to hand off, else 1
    finished         answer a v2 request after verified terminal workflow close-out
    release-claim    run by a person: remove .<id>.claim when it holds no outcome and none
                     exists (--id); exit 1 with the reason otherwise

Legacy protocol, version 1. Its envelopes have exactly these keys:

    {"protocol": "planning-handoff", "version": 1, "event": ...,
     "handoff_id": ..., "managed_session_id": ..., "timestamp": ..., "plan": ...}

`failed` adds `failure_code`. `plan` is an absolute path (os.path.abspath of --plan).
`fail` takes --plan as optional, so its key set stays the same: `plan` is null when
--plan is not given. `managed_session_id` is the supervisor's id for this session. `timestamp` is
ISO-8601 UTC, `YYYY-MM-DDTHH:MM:SSZ`. request.json (written by the supervisor) is
`{"protocol", "version", "managed_session_id", "requested_at"}`. The public spec is the
plugin's references/handoff-protocol.md.

Ids. A handoff id matches ^h-[0-9a-f]{20}$; a --handoff-id that does not exits 2. A
managed session id is 1-128 chars of [A-Za-z0-9_-].

Identity. The writer learns this session's id from the supervisor, by running
$PLANNING_SUPERVISOR_ID_CMD: split with shlex, run without a shell, in its own
process group, killed after 5 s. Exit 0 with exactly one line that is a valid managed
session id is the id. No environment variable is ever read as the id itself: a session
id inherited by a child or a copied shell would name the wrong session. The command runs
in the writer's own working folder and environment, plus PLANNING_HANDOFF_ROOT set to the
call's resolved root (os.path.realpath of --root), where the envelope is written or the
request read; it is never an argument, so a command that takes none still works.

Unsupervised. `ready`, `accept` and `fail` write nothing, print `unsupervised` and exit
0 when the variable is unset or blank, or the command cannot run, exits non-zero, times
out, or prints anything but one valid id line. Unset or blank is silent; a set command
that gives no id also prints one line to stderr, `PLANNING_SUPERVISOR_ID_CMD is set but
gave no session id: <cannot start|exit N|timed out|no single valid id line>`, so a
broken supervisor setup is visible. request-pending stays silent, and checks that
request.json is there and valid before it runs the command, so a gate with no request
starts no process.

One outcome per handoff. `accept` and `fail` first claim the id by linking
handoffs/.<id>.claim to a temp file holding the whole outcome, so the claim appears
complete or not at all. When it exists and holds an outcome — this id was already accepted
or failed, by this session or another — a writer asking for any other outcome prints
`refused` to stderr with that reason and exits 1. A claim holding none (empty, partial,
foreign) refuses too, naming itself and `release-claim`; an OS error refuses naming its
errno and path. So two runs given one id cannot both own the plan, and a late `fail` cannot overwrite
an `accepted`. A writer killed after claiming left its outcome in the claim. The next writer
to reach it publishes those bytes, so the reader learns the outcome, and succeeds only if it
asked for that same outcome. A claim whose envelope then
fails to write is removed again.

Root. `--root` is the handoff root the protocol names: the git top level of the project
(session-handoff.md's `<repo root>`), the same root context-usage.py reads a request at.

Writes follow context-usage.py's write_sidecar. The root opens as a directory; then
`.claude` and `handoffs` each open O_NOFOLLOW | O_DIRECTORY relative to the parent fd
(made with mkdir there first if missing) and must be owned by this user. The bytes go
to a fresh O_EXCL | O_NOFOLLOW temp file beside the target, and a rename puts it in
place, so a link planted at the name is replaced, never written through. The temp
name carries random bytes, and the bytes are written in full or the write is refused.
Every write also makes sure handoffs/.gitignore holds exactly `*`: one that is
missing, empty or different is rewritten the same temp-then-rename way, so an
interrupted first write cannot leave envelopes unignored. A refused write prints
`refused` to stderr and exits 1.

Size. An envelope the reader would refuse is never written: over MAX_READ_BYTES, the
writer prints its size and the limit to stderr and refuses before it creates anything,
so no directory, claim or file appears and the id stays free. Version 1 exits 1;
version 2 prints `oversized-envelope` and exits 3. MAX_READ_BYTES here is the one limit:
every writer names it.

Reads open each component O_NOFOLLOW (the file also O_NONBLOCK) and refuse: a link,
anything but a regular file, more than 4096 bytes, non-JSON, a protocol other than
`planning-handoff`, an unsupported version, a handoff id failing its pattern, an
invalid managed session id. A refused read counts as absent.

verify --handoff-id ID --plan PATH checks, in this order, and prints the first failure:

    no-ready         <id>.ready.json is absent or refused, is not HANDOFF_READY, or
                     names another handoff id
    plan-missing     the plan is not a readable regular file of at most 8 MiB
    id-mismatch      the plan's LAST `**RESUME HERE (` block has no `handoff_id:` line,
                     or its first one names another id
    cwd-mismatch     realpath of the block's `cwd:` value != realpath(root)
    branch-mismatch  the block's `branch:` value != `git -C <root> branch --show-current`

A block starts at a line beginning, in column 0, with `**RESUME HERE (` — the
template's heading, `**RESUME HERE (<date>):**`, with `handoff_id: <id>` on the next
line; so prose that merely mentions the block, an indented copy, and a demoted
`**Earlier RESUME HERE` are not blocks. Lines inside a code fence are never a
block start: a quoted template is an example. A block runs to the next block start,
the next markdown heading, or end of file. Within it the first `handoff_id:`, `cwd:`
and `branch:` fields are read wherever they sit on a line (an older template put `plan:`,
`cwd:` and `branch:` on one line; the v2 checkpoint reads each only at a line start), skipping the `reason:` line, which quotes a verdict
or a gate check verbatim and may contain either word; the value is the next
whitespace-free token with backticks stripped, so list markers, backticks and a
trailing `(at abc1234)` note are tolerated. A path containing spaces is not supported.

`ready` is stricter than that, on purpose: before publishing, it runs those checks and
then reads `handoff_id:`, `cwd:` and `branch:` the way `checkpoint` writes them, once
each, alone at a line start, the whole rest of the line as the value. So a list
marker, a trailing note or two fields on one line, which `verify` tolerates in an older
hand-written block, is refused at `ready` with the code naming the field: such a value
can name something other than what `verify` reads (`branch: feat (to be created)`,
2026-11-17). The fix is to write the block with `checkpoint`.

checkpoint --handoff-id ID --plan PLAN --next 'Task N.M' --reason TEXT [--title T]
[--notes -|FILE] [--sub-plan-boundary] [--subplan N] [--current-subplan N] is the one
writer of the block;
no session writes it by hand. It resolves the destination exactly as `ready --next`
does (handoff_destination.resolve_destination, with the same boundary flags), so the
block names the root, branch and plan `ready` and the successor's `verify` will compare.
It writes

    **RESUME HERE (<YYYY-MM-DD>):**
    handoff_id: ID
    reason: TEXT
    cwd: <destination root>
    branch: <destination branch>
    plan: <destination plan>
    next: Task N.M[ — T]
    <--notes, verbatim (- is stdin): the gate report's lines, Decisions in force>

as the file's last block, after every other line. Every earlier column-0 block heading
outside a fence becomes `**Earlier RESUME HERE (`, so the reader cannot pick an older
one. A block already naming ID and identical to the one it would write, at the end of the
file, is left as it is, so a second identical run leaves the same bytes; any other
earlier block, the same id's included, is demoted and the new block appended, so no
line of the plan is ever dropped. A `--reason` starting `reason:` (context-usage.py's
line, verbatim) loses that key. The result is read back with last_block before it is
written: a block an unclosed fence or a heading would hide is refused, exit 3
`id-mismatch`, and nothing is written. A plan that is not strict UTF-8 with \\n line
ends, one that would grow past 8 MiB, or one changed while checkpoint ran is refused,
exit 1, unwritten; the new file is fsynced before the rename and the folder after. The file is replaced by rename. Stdin is read only for
`--notes -`, so a caller that never closes it cannot hang the writer. Refusals write
nothing: a notes line that is a block heading, a markdown heading, a fence or one of the six
field lines exits 2 naming the notes; a destination the resolver refuses exits 3 with
its code; a destination in this same root on another plan exits 3 `state-ownership`
and names the plan the block belongs in (session-handoff.md: the next sub-plan in the
same root is where the block goes).

Importable: request_pending(root, env) -> bool, for context-usage.py to load through
importlib (the hyphenated filename prevents a plain import).

Exit codes: 0 ok; 1 refused write (an envelope, or checkpoint's plan rewrite) / no pending
request; 2 bad CLI usage; 3 verify failed, or ready, accept or checkpoint refused with a code.

Version 2 is negotiated by PLANNING_HANDOFF_VERSIONS and implemented in
handoff_v2.py with handoff_destination.py. `ready --next 'Task N.M'` resolves the
explicit destination; --sub-plan-boundary (plus --current-subplan for a master
source) selects only work whose dependencies and current-entry gates are green.
A destination in the source root must be on the plan the held run is on (state-ownership).
The ready record is immutable and bounded before publication. --handoff-root SOURCE
on plan/verify/accept/fail keeps outcomes in the source channel while the actual cwd
and ownership remain at the destination. V2 accept verifies both the checkpoint and
an already initialized/resumed destination-owned run through plan_state; no source
state or authority is copied. The public protocol specifies exact v2 schemas.

Stdlib only.
"""
import argparse
import datetime
import errno
import importlib.util
import json
import os
import re
import secrets
import select
import shlex
import signal
import stat
import subprocess
import sys
import time

# The wire id, an interface the supervisor matches on: never rename it with prose.
PROTOCOL = "planning-handoff"
VERSION = 1
ID_CMD_VAR = "PLANNING_SUPERVISOR_ID_CMD"
ROOT_VAR = "PLANNING_HANDOFF_ROOT"   # set for the id command, never read
ID_CMD_TIMEOUT_S = 5
ID_CMD_MAX_BYTES = 256          # a valid id is at most 128 chars plus its newline
CLAUDE_DIR = ".claude"
HANDOFF_DIR = "handoffs"
REQUEST = "request.json"
MAX_READ_BYTES = 4096
MAX_PLAN_BYTES = 8 * 1024 * 1024
GITIGNORE = ".gitignore"
GITIGNORE_BODY = b"*\n"
HANDOFF_ID_RE = re.compile(r"h-[0-9a-f]{20}")
SESSION_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
FAILURE_CODES = ("id-mismatch", "no-ready", "cwd-mismatch", "branch-mismatch", "plan-missing")
EVENTS = {"ready": ("HANDOFF_READY", "ready"),
          "accept": ("HANDOFF_ACCEPTED", "accepted"),
          "fail": ("HANDOFF_FAILED", "failed")}

BLOCK_START = re.compile(r"^\*\*RESUME HERE \(")
FENCE = re.compile(r"^\s{0,3}(```|~~~)")
MD_HEADING = re.compile(r"^\s{0,3}#{1,6}(\s|$)")

# Explicit path, so a stale plugin-cache copy says so before it
# writes an envelope another program parses under yesterday's protocol.
_STALE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.realpath(__file__))))), "lib", "staleness.py")


def _parser():
    """lib/plan_parser.py: the one reading of which lines are live."""
    spec = importlib.util.spec_from_file_location(
        "staged_planning_plan_parser", os.path.join(os.path.dirname(_STALE), "plan_parser.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _warn_if_stale():
    try:
        spec = importlib.util.spec_from_file_location("staleness_probe", _STALE)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.warn_if_stale(__file__)
    except Exception:  # noqa: BLE001 — a probe that cannot load must never stop the command
        pass
REASON_LINE = re.compile(r"^\s*(?:[-*]\s+)?`?reason:")
FIELD_RE = {k: re.compile(r"(?<![\w-])" + k + r":\s*`?([^\s`]+)")
            for k in ("handoff_id", "cwd", "branch")}


def valid_handoff_id(v):
    return isinstance(v, str) and HANDOFF_ID_RE.fullmatch(v) is not None


def valid_session_id(v):
    return isinstance(v, str) and SESSION_ID_RE.fullmatch(v) is not None


def new_id():
    return "h-" + secrets.token_hex(10)


def _close_all(fds):
    for fd in fds:
        try:
            os.close(fd)
        except OSError:
            pass


def read_handoff_file(root, name):
    """The parsed <root>/.claude/handoffs/<name> as a dict, or None for any refusal.

    Opened one component at a time: root, then `.claude` and `handoffs` with
    O_NOFOLLOW | O_DIRECTORY, then the file with O_NOFOLLOW | O_NONBLOCK (a FIFO
    would otherwise block the open). Checked on the open fd: a regular file of at most
    MAX_READ_BYTES. Then the protocol, the version and any id it carries.
    """
    fds = []
    try:
        fds.append(os.open(root, os.O_RDONLY | os.O_DIRECTORY))
        for d in (CLAUDE_DIR, HANDOFF_DIR):
            fds.append(os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                               dir_fd=fds[-1]))
        fds.append(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fds[-1]))
        st = os.fstat(fds[-1])
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_READ_BYTES:
            return None
        raw = os.read(fds[-1], MAX_READ_BYTES + 1)
        if len(raw) > MAX_READ_BYTES:
            return None
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        return None
    finally:
        _close_all(fds)
    if (not isinstance(data, dict) or data.get("protocol") != PROTOCOL
            or type(data.get("version")) is not int or data["version"] not in (1, 2)):
        return None
    if "handoff_id" in data and not valid_handoff_id(data["handoff_id"]):
        return None
    if not valid_session_id(data.get("managed_session_id")):
        return None
    if data['version'] == 2:
        from handoff_v2 import schema
        from handoff_finished import schema as finished_schema
        validator = finished_schema if data.get('event') in (None, 'HANDOFF_FINISHED') else schema
        if not validator(data, root):
            return None
    return data


CANNOT_START, TIMED_OUT, BAD_LINE = "cannot start", "timed out", "no single valid id line"


def identity(env, root=None):
    """(id, None) from the supervisor's identity command, or (None, why) when unsupervised.

    `why` is None when the variable is unset or blank (no supervisor: nothing to report),
    else one of CANNOT_START, `exit N`, TIMED_OUT or BAD_LINE. `env` supplies only the
    command. With `root`, the command's environment is the writer's own plus ROOT_VAR set
    to os.path.realpath(root); its argv and working folder stay as they are. Its stdout must be exactly one line holding a valid managed session id. The
    command runs in its own session, and the bound is a deadline on reading and on the
    exit, never a wait for end-of-file: a descendant that left the process group can hold
    stdout open forever, and it is not waited for.
    """
    raw = env.get(ID_CMD_VAR)
    if not isinstance(raw, str) or not raw.strip():
        return None, None
    try:
        argv = shlex.split(raw)
    except ValueError:
        return None, CANNOT_START
    if not argv:
        return None, CANNOT_START
    child_env = None if root is None else dict(os.environ, **{ROOT_VAR: os.path.realpath(root)})
    try:
        proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, start_new_session=True,
                                env=child_env)
    except (OSError, ValueError):
        return None, CANNOT_START
    deadline = time.monotonic() + ID_CMD_TIMEOUT_S
    out, ok, why = b"", False, TIMED_OUT
    try:
        fd = proc.stdout.fileno()
        while True:
            if len(out) > ID_CMD_MAX_BYTES:
                why = BAD_LINE                  # more than one id line can hold
                break
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([fd], [], [], left)[0]:
                break
            chunk = os.read(fd, ID_CMD_MAX_BYTES + 1 - len(out))
            if not chunk:
                ok = True                       # end of output, within the bound
                break
            out += chunk
        if ok:
            left = deadline - time.monotonic()
            if left <= 0:
                ok = False
            else:
                code = proc.wait(timeout=left)
                if code != 0:
                    ok, why = False, f"exit {code}"
    except subprocess.TimeoutExpired:
        ok, why = False, TIMED_OUT
    except (OSError, ValueError):
        ok, why = False, CANNOT_START
    finally:
        if proc.poll() is None or not ok:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
            try:
                proc.kill()
            except OSError:
                pass
        proc.stdout.close()
        proc.wait()
    if not ok:
        return None, why
    try:
        text = out.decode("utf-8")
    except UnicodeDecodeError:
        return None, BAD_LINE
    if text.endswith("\n"):
        text = text[:-1]
    if "\n" in text or "\r" in text or not valid_session_id(text):
        return None, BAD_LINE
    return text, None


def supervised_session_id(env, root=None):
    """This session's id from the supervisor's identity command, or None (unsupervised)."""
    return identity(env, root)[0]


def request_pending(root, env):
    """True when <root>/.claude/handoffs/request.json is valid and its
    managed_session_id equals the id the supervisor's identity command gives
    (`env` supplies the command); False otherwise, including when unsupervised.

    The request is read first, so a gate with no request (the usual case) starts no
    process; the command runs only when there is a valid request to match."""
    data = read_handoff_file(root, REQUEST)
    if data is None:
        return False
    sid = supervised_session_id(env, root)
    return sid is not None and data.get("managed_session_id") == sid


def _open_owned_dir(name, parent_fd):
    """Open `name` under parent_fd without following a link, creating it if missing;
    it must be this user's. Returns the fd or raises."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        fd = os.open(name, flags, dir_fd=parent_fd)
    except FileNotFoundError:
        try:
            os.mkdir(name, 0o700, dir_fd=parent_fd)
        except FileExistsError:
            pass
        fd = os.open(name, flags, dir_fd=parent_fd)
    if os.fstat(fd).st_uid != os.getuid():
        os.close(fd)
        raise PermissionError(f"{name} is not owned by this user")
    return fd


def _create_new(hfd, name, body):
    """An exclusive write for a filesystem without hard links. A kill can leave it partial;
    a write error removes it."""
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=hfd)
    try:
        try:
            view = memoryview(body)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
    except BaseException:
        os.unlink(name, dir_fd=hfd)
        raise


def _replace_at(hfd, name, body, exclusive=False):
    """Put `body` at `name` in the directory hfd: a fresh O_EXCL | O_NOFOLLOW temp with
    a random name, written in full, then renamed over `name`. Raises on any failure,
    after removing its temp."""
    tmp = f".{name}.{secrets.token_hex(8)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=hfd)
    try:
        try:
            view = memoryview(body)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        if exclusive:
            try:
                os.link(tmp, name, src_dir_fd=hfd, dst_dir_fd=hfd, follow_symlinks=False)
            except OSError as exc:
                if exc.errno not in (errno.EPERM, errno.ENOTSUP, errno.ENOSYS):
                    raise
                _create_new(hfd, name, body)
            os.unlink(tmp, dir_fd=hfd)
        else:
            os.replace(tmp, name, src_dir_fd=hfd, dst_dir_fd=hfd)
        os.fsync(hfd)
    except BaseException:
        try:
            os.unlink(tmp, dir_fd=hfd)
        except OSError:
            pass
        raise


def _gitignore_ok(hfd):
    try:
        fd = os.open(GITIGNORE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=hfd)
    except OSError:
        return False
    try:
        return (stat.S_ISREG(os.fstat(fd).st_mode)
                and os.read(fd, len(GITIGNORE_BODY) + 1) == GITIGNORE_BODY)
    finally:
        os.close(fd)


def _read_regular(hfd, name):
    """The bytes of `name`; empty when it is not a small regular file of ours. Raises
    FileNotFoundError when it is missing."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=hfd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_size > MAX_READ_BYTES:
            return b""
        return os.read(fd, MAX_READ_BYTES + 1)
    finally:
        os.close(fd)


def _outcome_fields(raw):
    """An envelope's fields without its timestamp, or None when it is not an envelope."""
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return {k: v for k, v in data.items() if k != "timestamp"} if isinstance(data, dict) else None


def _same_outcome(raw, body):
    fields = _outcome_fields(raw)
    return fields is not None and fields == _outcome_fields(body)


def _finish_claim(hfd, claim, body):
    """Publish the outcome a killed writer left in an existing claim. True only when the
    outcome at that name is the one this writer asked for, timestamp aside. An empty claim is
    an older writer's: it says only that the id is taken."""
    raw = _read_regular(hfd, claim)
    fields = _outcome_fields(raw)
    suffixes = {EVENTS[cmd][0]: EVENTS[cmd][1] for cmd in ("accept", "fail")}
    handoff_id = claim[1:-len(".claim")]
    if fields is None or fields.get("handoff_id") != handoff_id or fields.get("event") not in suffixes:
        return False
    target = f"{handoff_id}.{suffixes[fields['event']]}.json"
    try:
        _replace_at(hfd, target, raw, exclusive=True)
    except FileExistsError:
        pass
    return _same_outcome(raw, body) and _same_outcome(_read_regular(hfd, target), body)


OUTCOME_EXISTS = "an outcome for this id already exists"
CLAIM_UNREADABLE = "a claim for this id cannot be read"


def _refusal(exc, root, where):
    """An exception as a reason a person can act on: the OS error, its errno and the path.
    `where` is the directory the failing call was relative to, None before the root opened."""
    if isinstance(exc, OSError) and exc.errno is not None:
        name = exc.filename
        if name is None:
            path = where or os.path.abspath(root)
        elif where is None:
            path = os.path.abspath(os.fsdecode(name))
        else:
            path = os.path.join(where, os.fsdecode(name))
        return f"{exc.strerror or os.strerror(exc.errno)} (errno {exc.errno}): {path}"
    return f"{type(exc).__name__}: {exc}"


def _outcome_present(hfd, handoff_id):
    """Whether an outcome envelope exists for the id. Raises OSError when that cannot be
    told, so the refusal names the error rather than claiming an outcome."""
    for suffix in ("accepted", "failed"):
        try:
            os.stat(f"{handoff_id}.{suffix}.json", dir_fd=hfd, follow_symlinks=False)
            return True
        except FileNotFoundError:
            continue
    return False


def write_handoff_file(root, name, body, claim=None, exclusive=False, why=None):
    """Write `body` (bytes) to <root>/.claude/handoffs/<name>, first making sure
    handoffs/.gitignore is exactly `*`. With `claim`, first link that file to a temp holding
    `body`, and refuse when it exists, after publishing any outcome a killed writer left in
    it. Returns whether this writer's outcome stands; never raises. A claim goes away again
    only when no outcome reached `name`. On a refusal, the reason is appended to `why`:
    the OS error with its errno and path, OUTCOME_EXISTS, or a claim that cannot be read."""
    fds, where = [], None

    def refuse(reason):
        if why is not None:
            why.append(reason)
        return False

    try:
        if len(body) > MAX_READ_BYTES:
            return refuse(f"the envelope is {len(body)} bytes, over the {MAX_READ_BYTES}-byte limit")
        fds.append(os.open(root, os.O_RDONLY | os.O_DIRECTORY))
        where = os.path.abspath(root)
        fds.append(_open_owned_dir(CLAUDE_DIR, fds[-1]))
        where = os.path.join(where, CLAUDE_DIR)
        fds.append(_open_owned_dir(HANDOFF_DIR, fds[-1]))
        where = os.path.join(where, HANDOFF_DIR)
        if not _gitignore_ok(fds[-1]):
            _replace_at(fds[-1], GITIGNORE, GITIGNORE_BODY)
        if claim is not None:
            try:
                _replace_at(fds[-1], claim, body, exclusive=True)
            except FileExistsError:
                if _finish_claim(fds[-1], claim, body):
                    return True
                if _outcome_present(fds[-1], claim[1:-len(".claim")]):
                    return refuse(OUTCOME_EXISTS)
                return refuse(f"{CLAIM_UNREADABLE}: {os.path.join(where, claim)}")
        try:
            _replace_at(fds[-1], name, body, exclusive=exclusive or claim is not None)
        except BaseException as exc:
            if claim is None:
                if isinstance(exc, FileExistsError):   # its filename is the temp, not `name`
                    return refuse(f"it already exists: {os.path.join(where, name)}")
                raise
            try:
                stands = _read_regular(fds[-1], name)
            except FileNotFoundError:   # no outcome was written: free the id for a retry
                try:
                    os.unlink(claim, dir_fd=fds[-1])
                except OSError:
                    pass
                raise exc
            except Exception:           # cannot tell: the claim keeps the id
                raise exc
            if not isinstance(exc, Exception):
                raise
            return _same_outcome(stands, body) or refuse(OUTCOME_EXISTS)
        return True
    except Exception as exc:
        return refuse(_refusal(exc, root, where))
    finally:
        _close_all(fds)


def release_claim(root, handoff_id):
    """(exit code, message): remove <root>/.claude/handoffs/.<id>.claim when no outcome
    exists for the id and the claim holds none a writer could publish (empty, partial,
    malformed or foreign). Run only by a person, when a refusal names it; nothing calls it."""
    claim = f".{handoff_id}.claim"
    fds, where = [], None
    try:
        fds.append(os.open(root, os.O_RDONLY | os.O_DIRECTORY))
        where = os.path.abspath(root)
        for part in (CLAUDE_DIR, HANDOFF_DIR):   # never created here, unlike _open_owned_dir
            fds.append(os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fds[-1]))
            if os.fstat(fds[-1]).st_uid != os.getuid():
                return 1, f"refused: {part} under {where} is not owned by this user"
            where = os.path.join(where, part)
        hfd = fds[-1]
        path = os.path.join(where, claim)
        if _outcome_present(hfd, handoff_id):
            return 1, f"refused: an outcome exists for {handoff_id}; its claim stays: {path}"
        try:
            raw = _read_regular(hfd, claim)
        except FileNotFoundError:
            return 1, f"refused: no claim for {handoff_id}: {path}"
        except OSError as exc:
            if exc.errno != errno.ELOOP:
                raise
            raw = b""                   # a link at the claim's name holds no outcome
        fields = _outcome_fields(raw)
        events = {EVENTS[cmd][0] for cmd in ("accept", "fail")}
        if fields is not None and fields.get("handoff_id") == handoff_id and fields.get("event") in events:
            return 1, (f"refused: the claim holds an outcome; the next accept or fail "
                       f"publishes it: {path}")
        os.unlink(claim, dir_fd=hfd)
        return 0, path
    except OSError as exc:
        return 1, f"refused: {_refusal(exc, root, where)}"
    finally:
        _close_all(fds)


def envelope(event, handoff_id, session_id, plan, failure_code=None):
    body = {"protocol": PROTOCOL, "version": VERSION, "event": event,
            "handoff_id": handoff_id, "managed_session_id": session_id,
            "timestamp": datetime.datetime.now(datetime.timezone.utc)
                                          .strftime("%Y-%m-%dT%H:%M:%SZ"),
            "plan": os.path.abspath(plan) if plan is not None else None}
    if event == "HANDOFF_FAILED":
        body["failure_code"] = failure_code
    return body


def _fenced(lines):
    """For each line, whether it stands in a code fence. An unclosed fence reaches the end:
    a block after one is not trusted, and checkpoint refuses to write there."""
    live = _parser().live_lines("\n".join(lines) + "\n", comments=False, unclosed_hides=True)
    return [bool(line.strip()) and not seen for line, seen in zip(lines, live)]


def last_block(text):
    """The lines of the last RESUME HERE block in `text`, or None when there is none."""
    blocks, cur, lines = [], None, text.splitlines()
    for line, fenced in zip(lines, _fenced(lines)):
        if not fenced and BLOCK_START.match(line):
            cur = [line]
            blocks.append(cur)
        elif MD_HEADING.match(line):
            cur = None
        elif cur is not None:
            cur.append(line)
    return blocks[-1] if blocks else None


def block_field(lines, key):
    for line in lines:
        if REASON_LINE.match(line):
            continue
        m = FIELD_RE[key].search(line)
        if m:
            return m.group(1)
    return None


def current_branch(root):
    try:
        r = subprocess.run(["git", "-C", root, "branch", "--show-current"],
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def read_plan(plan):
    """The plan's text, or None unless it is a regular file of at most MAX_PLAN_BYTES.
    The path may be a link (plans may live outside the repo); O_NONBLOCK keeps a FIFO from
    blocking the open."""
    try:
        fd = os.open(plan, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_PLAN_BYTES:
            return None
        chunks, size = [], 0
        while size <= MAX_PLAN_BYTES:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        if size > MAX_PLAN_BYTES:
            return None
        return b"".join(chunks).decode("utf-8", errors="replace")
    except OSError:
        return None
    finally:
        os.close(fd)


def read_ready(root, handoff_id):
    """The valid HANDOFF_READY envelope for this id, or None."""
    ready = read_handoff_file(root, f"{handoff_id}.ready.json")
    if (ready is None or ready.get("event") != "HANDOFF_READY"
            or ready.get("handoff_id") != handoff_id):
        return None
    return ready


def verify(root, handoff_id, plan):
    """None when the handoff checks out, else the failure code."""
    if read_ready(root, handoff_id) is None:
        return "no-ready"
    return check_block(root, handoff_id, read_plan(plan))


def check_block(root, handoff_id, text):
    """verify's checks after no-ready: None when the plan text's last block agrees."""
    if text is None:
        return "plan-missing"
    lines = last_block(text)
    if lines is None or block_field(lines, "handoff_id") != handoff_id:
        return "id-mismatch"
    cwd = block_field(lines, "cwd")
    if cwd is None or os.path.realpath(os.path.expanduser(cwd)) != os.path.realpath(root):
        return "cwd-mismatch"
    branch = current_branch(root)
    if not branch or block_field(lines, "branch") != branch:
        return "branch-mismatch"
    return None


def held_plan(root, handoff_id):
    """(code, lines, note) for `plan` when there is no ready envelope: code None and the last
    block's fields when this root's run is held for this id, nobody has claimed it, and the
    block passes `ready`'s checks and names the run's own plan. The envelope may be gone or
    never written (an unsupervised handoff); the held run names the id either way."""
    hdir = os.path.join(root, CLAUDE_DIR, HANDOFF_DIR)
    if os.path.lexists(os.path.join(hdir, f"{handoff_id}.ready.json")):
        return "no-ready", [], None         # there, and not a valid envelope
    import plan_state
    shown = plan_state.result(root, "show", {})
    state = shown.get("state")
    if state is None:
        return "no-ready", [], (None if shown.get("status") == "no_active_plan" else
                                f"this root's run cannot be read: {str(shown.get('message')).splitlines()[0]}")
    if (state["disposition"] != "handoff"
            or state["blocker"].get("handoff_id") != handoff_id):
        return "no-ready", [], None
    claim = os.path.join(hdir, f".{handoff_id}.claim")
    if os.path.lexists(claim):
        return "no-ready", [], f"another session claimed handoff {handoff_id}: {claim}"
    plan = os.path.join(root, state["plan"])
    text = read_plan(plan)
    code = ready_refusal(root, handoff_id, text)
    if code is not None:
        return code, [], None
    lines = last_block(text)
    fields = {key: [line.strip() for line in lines if line.startswith(key + ":")] for key in BLOCK_FIELDS}
    named = [os.path.join(root, line[len("plan:"):].strip().strip("`")) for line in fields["plan"]]
    if [os.path.realpath(p) for p in named] != [os.path.realpath(plan)]:
        return "plan-mismatch", [], f"the held run is on {plan}; its block names {', '.join(named) or 'no plan'}"
    if any(len(found) != 1 for found in fields.values()):
        return "plan-metadata", [], "the block does not hold each field once, at a line start"
    return None, [found[0] for found in fields.values()], (
        f"no ready envelope for {handoff_id}; this root's held run names it")


def ready_refusal(root, handoff_id, text):
    """The code that keeps a v1 `ready` from publishing, or None. It runs the successor's
    own checks (check_block), then reads the three fields the way `checkpoint` writes them,
    each once, alone at a line start: a value the lenient reader would cut short, such as
    `branch: feat (to be created)`, is refused rather than published."""
    code = check_block(root, handoff_id, text)
    if code is not None:
        return code
    lines = last_block(text)

    def values(key):
        return [line[len(key) + 1:].strip().strip("`") for line in lines if line.startswith(key + ":")]

    if values("handoff_id") != [handoff_id]:
        return "id-mismatch"
    cwd = values("cwd")
    if len(cwd) != 1 or os.path.realpath(os.path.expanduser(cwd[0])) != os.path.realpath(root):
        return "cwd-mismatch"
    if values("branch") != [current_branch(root)]:
        return "branch-mismatch"
    return None


NOTE_REFUSED = re.compile(r"^\s*(?:[-*]\s+)?`?(handoff_id|reason|cwd|branch|plan|next):")
BLOCK_FIELDS = ("handoff_id", "reason", "cwd", "branch", "plan", "next")


def _block_spans(lines):
    """[(start, end)] of every block in `lines` (end exclusive), by last_block's rules."""
    spans, start = [], None
    for i, (line, fenced) in enumerate(zip(lines, _fenced(lines))):
        if not fenced and BLOCK_START.match(line):
            if start is not None:
                spans.append((start, i))
            start = i
        elif MD_HEADING.match(line) and start is not None:
            spans.append((start, i))
            start = None
    if start is not None:
        spans.append((start, len(lines)))
    return spans


def checkpoint_text(text, handoff_id, fields, notes, date):
    """The plan text with the block for `handoff_id` as its last block, older ones demoted."""
    lines = text.splitlines()
    spans = _block_spans(lines)
    body = [f"{k}: {fields[k]}" for k in BLOCK_FIELDS] + notes
    if spans:
        s, e = spans[-1]
        tail = lines[s + 1:e]
        while tail and not tail[-1].strip():
            tail.pop()
        rest = [l for l in lines[e:] if l.strip()]
        # The same block already ends the file: a rerun leaves the bytes as they are.
        if block_field(lines[s:e], "handoff_id") == handoff_id and tail == body and not rest:
            return text
    starts = {s for s, _ in spans}
    kept = ["**Earlier RESUME HERE (" + line[len("**RESUME HERE ("):] if i in starts else line
            for i, line in enumerate(lines)]
    while kept and not kept[-1].strip():
        kept.pop()
    return "\n".join(kept + ["", f"**RESUME HERE ({date}):**"] + body) + "\n"


# Characters str.splitlines() ends a line at, besides "\n": a plan carrying one would be
# rewritten with a newline in its place, so checkpoint refuses it rather than change
# bytes outside the block.
OTHER_LINE_BREAKS = "\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"


def one_line(value):
    return len(value.splitlines()) == 1 and not any(c in value for c in OTHER_LINE_BREAKS + "\n")


def read_plan_exact(plan):
    """(text, stat) of the plan as strict UTF-8 with "\n" line ends only, or (None, why)."""
    try:
        fd = os.open(plan, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as exc:
        return None, f"cannot open it ({exc.strerror})"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_PLAN_BYTES:
            return None, "it is not a regular file of at most 8 MiB"
        chunks = []
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                break
            chunks.append(chunk)
        data = b"".join(chunks)
    except OSError as exc:
        return None, f"cannot read it ({exc.strerror})"
    finally:
        os.close(fd)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None, "it is not UTF-8; rewriting it would replace bytes outside the block"
    if any(c in text for c in OTHER_LINE_BREAKS):
        return None, ("it has a line break other than \\n (a CR, form feed or U+2028); "
                      "rewriting it would change lines outside the block")
    return text, st


def write_checkpoint(args, notes_text):
    """Write the block; return (exit code, line to print, stream)."""
    from handoff_destination import DestinationError, resolve_destination
    reason = args.reason.strip()
    if reason.startswith("reason:"):        # context-usage.py prints its line with the key
        reason = reason[len("reason:"):].strip()
    if not reason or not one_line(reason):
        return 2, "refused: --reason must be one non-empty line", sys.stderr
    if args.title is not None and (not one_line(args.title) or " — " in args.title):
        return 2, "refused: --title must be one line without ' — '", sys.stderr
    if any(c in notes_text for c in OTHER_LINE_BREAKS):
        return 2, "refused: the notes may end lines only with \\n", sys.stderr
    notes = notes_text.splitlines()
    for line in notes:
        if BLOCK_START.match(line) or MD_HEADING.match(line) or FENCE.match(line) or NOTE_REFUSED.match(line):
            return 2, (f"refused: the notes may not carry a block heading, a markdown "
                       f"heading, a fence or a block field; this line: {line!r}"), sys.stderr
    root = os.path.realpath(args.root)
    plan = os.path.realpath(args.plan)
    try:
        d = resolve_destination(plan, root, args.next, boundary=args.sub_plan_boundary,
                                selection=args.subplan, current_subplan=args.current_subplan)
        if d is None:
            raise DestinationError("no-executable-work")
        if os.path.realpath(d["root"]) == root and os.path.realpath(d["plan"]) != plan:
            print(f"refused: the next work is {d['plan']} in this same root; write the block "
                  f"there, on the run held on that plan (session-handoff.md § On `handoff`, "
                  f"step 1)", file=sys.stderr)
            raise DestinationError("state-ownership")
    except DestinationError as exc:
        return 3, exc.code, sys.stdout
    text, st = read_plan_exact(plan)
    if text is None:
        return 1, f"refused: checkpoint will not rewrite {plan}: {st}", sys.stderr
    fields = {"handoff_id": args.handoff_id, "reason": reason, "cwd": d["root"],
              "branch": d["branch"], "plan": d["plan"],
              "next": args.next + (f" — {args.title}" if args.title else "")}
    new = checkpoint_text(text, args.handoff_id, fields, notes,
                          datetime.date.today().isoformat())
    # Read the result back the way the successor will: an unbalanced fence or a heading
    # inside an older block can hide the new block from last_block.
    lines = last_block(new)
    for key in ("handoff_id", "cwd", "branch", "plan", "next"):
        got = [line[len(key) + 1:].strip() for line in lines or [] if line.startswith(key + ":")]
        if got != [fields[key]]:
            print(f"refused: the reader would not see the new block's {key}: (an unclosed fence "
                  f"or a heading earlier in {plan} hides it); fix the plan and run checkpoint "
                  f"again", file=sys.stderr)
            return 3, "id-mismatch", sys.stdout
    if len(new.encode("utf-8")) > MAX_PLAN_BYTES:
        return 1, f"refused: {plan} would grow past the readers' 8 MiB limit", sys.stderr
    if new != text:
        folder = os.path.dirname(plan)
        tmp = os.path.join(folder, f".{os.path.basename(plan)}.{secrets.token_hex(6)}.tmp")
        dfd = None
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(new.encode("utf-8"))
                    f.flush()
                    os.fsync(f.fileno())
                os.chmod(tmp, stat.S_IMODE(st.st_mode))
                now = os.stat(plan)
                if (now.st_ino, now.st_size, now.st_mtime_ns) != (st.st_ino, st.st_size, st.st_mtime_ns):
                    os.unlink(tmp)
                    return 1, f"refused: {plan} changed while checkpoint ran; run it again", sys.stderr
                os.replace(tmp, plan)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            dfd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            os.fsync(dfd)
        except OSError as exc:
            return 1, f"refused: could not rewrite {plan}: {exc.strerror} ({exc.filename or folder})", sys.stderr
        finally:
            if dfd is not None:
                os.close(dfd)
    return 0, plan, sys.stdout


def publish_refusal(args, source, ready, sid, code):
    """Publish a refused `accept` as this id's one outcome, `<id>.failed.json` carrying
    the refusal's code, so the supervisor learns at once instead of waiting out its
    adoption bound (2026-12-10: `accept` exited 3 state-ownership and wrote nothing; the
    supervisor waited 30 minutes). Only an outcome `fail` itself could write is written:
    a v2 refusal goes through `fail`'s own checks (the frozen destination cwd, a session
    other than the predecessor), so a predecessor or a session elsewhere publishes
    nothing; a v1 refusal is published only by a session other than the one that wrote
    the ready envelope, run in the root it names. A code outside the reader's set
    (FAILURE_CODES + handoff_v2.ERRORS) is never written: the reader would reject the
    file and the supervisor would hang as before. Every refusal published is final for
    the id, a fixable one (an unreadable plan, a wrong checkout) included: the supervisor
    shows it at once and the owner rolls over again under a new id, which is better than
    a wait that ends in the same failure. A ready envelope that cannot be read authorises
    no write, so a refusal against one is printed, not published. The claim keeps it one
    outcome per id; a write refused for any reason (another outcome exists, a link) is
    reported on stderr and changes nothing."""
    from handoff_v2 import ERRORS
    if code not in FAILURE_CODES + ERRORS:
        return False
    import copy
    failing = copy.copy(args)
    failing.cmd, failing.code = 'fail', code
    if ready['version'] == 2:
        from handoff_v2 import outcome
        from handoff_destination import DestinationError
        try:
            body = outcome(sys.modules[__name__], failing, source, ready, sid)
        except DestinationError:
            return False
    else:
        if (sid == ready.get('managed_session_id')
                or os.path.realpath(os.getcwd()) != os.path.realpath(args.root)):
            return False
        body = envelope("HANDOFF_FAILED", args.handoff_id, sid, args.plan, code)
    name = f"{args.handoff_id}.failed.json"
    raw = (json.dumps(body, separators=(',', ':')) + "\n").encode("utf-8")
    if len(raw) > MAX_READ_BYTES:
        return False
    why = []
    if not write_handoff_file(source, name, raw, f".{args.handoff_id}.claim", why=why):
        print(f"refused: could not publish this refusal as {name}: {why[0] if why else 'unknown'}",
              file=sys.stderr)
        return False
    print(f"published {os.path.join(os.path.abspath(source), CLAUDE_DIR, HANDOFF_DIR, name)}",
          file=sys.stderr)
    return True


def handoff_id_arg(text):
    if not valid_handoff_id(text):
        raise argparse.ArgumentTypeError(f"not a handoff id (^h-[0-9a-f]{{20}}$): {text!r}")
    return text


class ExampleParser(argparse.ArgumentParser):
    """An argument error ends with `example: <a call this parser accepts>`. `check`
    (namespace -> problem or None) holds the rules argparse cannot state, such as a flag
    another flag needs, so they fail here, with the example, before the script acts."""

    def __init__(self, *args, example=None, check=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.example = example
        self.check = check

    def parse_known_args(self, args=None, namespace=None):
        namespace, extras = super().parse_known_args(args, namespace)
        problem = self.check(namespace) if self.check else None
        if problem:
            self.error(problem)
        return namespace, extras

    def error(self, message):
        self.print_usage(sys.stderr)
        tail = f"example: {self.example}\n" if self.example else ""
        self.exit(2, f"{self.prog}: error: {message}\n{tail}")


def main(argv=None):
    h = 'python3 <planning-plugin>/skills/executing-plans/scripts/handoff-envelope.py'
    hid = "--handoff-id h-0123456789abcdef0123"
    ap = ExampleParser(prog="handoff-envelope", example=f"{h} new-id --root <repo>")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("new-id", help="print a fresh handoff id",
                       example=f"{h} new-id --root <repo>")
    p.add_argument("--root", required=True)
    for cmd in ("ready", "accept"):
        p = sub.add_parser(cmd, help=f"write <id>.{EVENTS[cmd][1]}.json",
                           example=f"{h} {cmd} --root <repo> {hid} --plan <plan>")
        p.add_argument("--root", required=True)
        p.add_argument("--handoff-id", required=True, type=handoff_id_arg)
        p.add_argument("--plan", required=True)
        if cmd == 'ready':
            p.add_argument('--next', help='exact next locator, e.g. Task 1.1')
            p.add_argument('--sub-plan-boundary', action='store_true')
            p.add_argument('--subplan', type=int)
            p.add_argument('--current-subplan', type=int)
        else:
            p.add_argument('--handoff-root', help='source channel root; never changes cwd')
    p = sub.add_parser("checkpoint", help="write the plan's RESUME HERE block, last in the file",
                       example=f"echo '**Decisions in force:** none' | {h} checkpoint --root <repo> {hid} "
                               f"--plan <plan> --next 'Task 1.2' --reason '<the reason: line>' --notes -")
    p.add_argument("--root", required=True)
    p.add_argument("--handoff-id", required=True, type=handoff_id_arg)
    p.add_argument("--plan", required=True)
    p.add_argument("--next", required=True, help="exact next locator, e.g. Task 1.2")
    p.add_argument("--reason", required=True, help="context-usage.py's reason: line, verbatim")
    p.add_argument("--title", help="the next task's title, after the locator")
    p.add_argument("--notes", help="'-' reads the notes from stdin, else a file; none when omitted")
    p.add_argument('--sub-plan-boundary', action='store_true')
    p.add_argument('--subplan', type=int)
    p.add_argument('--current-subplan', type=int)
    p = sub.add_parser("fail", help="write <id>.failed.json",
                       example=f"{h} fail --root <repo> {hid} --code no-ready")
    p.add_argument("--root", required=True)
    p.add_argument("--handoff-id", required=True, type=handoff_id_arg)
    from handoff_v2 import ERRORS
    p.add_argument("--code", required=True, choices=FAILURE_CODES + ERRORS)
    p.add_argument("--plan", help="plan file (recorded as null when omitted)")
    p.add_argument('--handoff-root')
    p = sub.add_parser("plan", help="print the plan <id>.ready.json names, or resume-held; exit 3 with a code",
                       example=f"{h} plan --root <repo> {hid}")
    p.add_argument("--root", required=True)
    p.add_argument("--handoff-id", required=True, type=handoff_id_arg)
    p.add_argument('--handoff-root')
    p = sub.add_parser("verify", help="check a handoff; exit 3 with a failure code",
                       example=f"{h} verify --root <repo> {hid} --plan <plan>")
    p.add_argument("--root", required=True)
    p.add_argument("--handoff-id", required=True, type=handoff_id_arg)
    p.add_argument("--plan", required=True)
    p.add_argument('--handoff-root')
    p = sub.add_parser("finished", help="answer a v2 request after workflow close-out",
                       example=f"{h} finished --root <repo> --plan <plan>")
    p.add_argument("--root", required=True)
    p.add_argument("--plan", required=True)
    p = sub.add_parser("release-claim",
                       help="run by a person: remove a claim that holds no outcome",
                       example=f"{h} release-claim --root <repo> --id h-0123456789abcdef0123")
    p.add_argument("--root", required=True)
    p.add_argument("--id", "--handoff-id", dest="handoff_id", required=True, type=handoff_id_arg)
    p = sub.add_parser("request-pending", help="exit 0 when a handoff is requested of us",
                       example=f"{h} request-pending --root <repo>")
    p.add_argument("--root", required=True)
    _warn_if_stale()
    args = ap.parse_args(argv)
    source = getattr(args, 'handoff_root', None) or args.root

    if args.cmd == 'finished':
        from handoff_finished import finished
        from handoff_destination import DestinationError
        try:
            return finished(sys.modules[__name__], args.root, args.plan, os.environ)
        except DestinationError as exc:
            print(exc.code)
            return 3
    if args.cmd == "checkpoint":
        notes = ""
        if args.notes == "-":
            notes = sys.stdin.read()
        elif args.notes is not None:
            notes = read_plan(args.notes)
            if notes is None:
                print(f"refused: --notes {args.notes} is not a readable regular file", file=sys.stderr)
                return 2
        code, line, stream = write_checkpoint(args, notes)
        print(line, file=stream)
        return code
    if args.cmd == "new-id":
        print(new_id())
        return 0
    if args.cmd == "release-claim":
        code, message = release_claim(args.root, args.handoff_id)
        print(message, file=sys.stdout if code == 0 else sys.stderr)
        return code
    if args.cmd == "request-pending":
        return 0 if request_pending(args.root, os.environ) else 1
    if args.cmd == "plan":
        ready = read_ready(source, args.handoff_id)
        plan = ready.get("plan") if ready else None
        if not isinstance(plan, str) or not os.path.isabs(plan):
            code, lines, note = "no-ready", [], None
            if ready is None and args.handoff_root is None:
                code, lines, note = held_plan(os.path.realpath(args.root), args.handoff_id)
            if note:
                print(note, file=sys.stderr)
            print("\n".join(["resume-held", *lines]) if code is None else code)
            return 0 if code is None else 3
        print(plan)
        return 0
    if args.cmd == "verify":
        ready = read_ready(source, args.handoff_id)
        if ready and ready['version'] == 2:
            from handoff_v2 import verify as verify_v2
            from handoff_destination import DestinationError
            try:
                verify_v2(sys.modules[__name__], args.root, source, args.handoff_id, args.plan, ready)
                code = None
            except DestinationError as exc:
                code = exc.code
        elif os.path.realpath(source) != os.path.realpath(args.root):
            code = 'no-ready'
        else:
            code = verify(args.root, args.handoff_id, args.plan)
        if code is None:
            return 0
        print(code)
        return 3

    sid, why = identity(os.environ, source)
    if sid is None:
        if why is not None:
            print(f"{ID_CMD_VAR} is set but gave no session id: {why}", file=sys.stderr)
        print("unsupervised")
        return 0
    event, suffix = EVENTS[args.cmd]
    if args.cmd == 'ready' and args.next:
        from handoff_v2 import ready as ready_v2
        from handoff_destination import DestinationError
        try:
            data = ready_v2(sys.modules[__name__], args, os.environ, sid)
        except DestinationError as exc:
            print(exc.code)
            return 3
        if data is not None:
            print(os.path.join(os.path.realpath(source), CLAUDE_DIR, HANDOFF_DIR, f'{args.handoff_id}.ready.json'))
            return 0
    elif args.cmd == 'ready' and (args.sub_plan_boundary or args.subplan is not None
                                 or args.current_subplan is not None):
        print('locator-mismatch')
        return 3
    if args.cmd == 'ready':
        # A legacy invocation must not publish a known cross-root checkpoint as v1.
        text = read_plan(args.plan)
        lines = last_block(text) if text else None
        if lines:
            cwd_lines = [line[4:].strip().strip('`') for line in lines if line.startswith('cwd:')]
            checkpoint_root = cwd_lines[0] if len(cwd_lines) == 1 else block_field(lines, 'cwd')
            if checkpoint_root and os.path.realpath(checkpoint_root) != os.path.realpath(args.root):
                print('manual-continuation')
                return 3
    body = envelope(event, args.handoff_id, sid, args.plan, getattr(args, "code", None))
    if args.cmd in ('accept', 'fail'):
        ready = read_ready(source, args.handoff_id)
        if ready and ready['version'] == 2:
            from handoff_v2 import outcome
            from handoff_destination import DestinationError
            try:
                body = outcome(sys.modules[__name__], args, source, ready, sid)
            except DestinationError as exc:
                if args.cmd == 'accept':
                    publish_refusal(args, source, ready, sid, exc.code)
                print(exc.code)
                return 3
        elif os.path.realpath(source) != os.path.realpath(args.root) and args.cmd == 'accept':
            if ready:
                publish_refusal(args, source, ready, sid, 'no-ready')
            print('no-ready')
            return 3
    name = f"{args.handoff_id}.{suffix}.json"
    claim = f".{args.handoff_id}.claim" if args.cmd in ("accept", "fail") else None
    raw = (json.dumps(body, separators=(',', ':')) + "\n").encode("utf-8")
    if len(raw) > MAX_READ_BYTES:
        from handoff_v2 import size_refusal
        print(size_refusal(name, len(raw), MAX_READ_BYTES), file=sys.stderr)
        return 1
    if args.cmd == 'ready':
        # Publish only what the successor's verify will accept (R5, 2026-12-19).
        refusal = ready_refusal(args.root, args.handoff_id, read_plan(args.plan))
        if refusal is not None:
            if refusal == "cwd-mismatch" and any(c.isspace() for c in os.path.realpath(args.root)):
                print("refused: the root's path holds a space, which the version-1 reader cuts at; "
                      "this handoff needs a version-2 supervisor (ready --next)", file=sys.stderr)
            print(f"refused: the successor would fail this handoff {refusal}; write the block with "
                  f"`handoff-envelope.py checkpoint` and run ready again", file=sys.stderr)
            print(refusal)
            return 3
    why = []
    if not write_handoff_file(source, name, raw, claim, why=why):
        reason = why[0] if why else "unknown"
        print(f"refused: could not write {name} under {source}/.claude/handoffs: {reason}",
              file=sys.stderr)
        if reason == OUTCOME_EXISTS:
            print("(this handoff was already accepted or failed)", file=sys.stderr)
        elif reason.startswith(CLAIM_UNREADABLE):
            print(f"the owner may run, once its writer is gone: handoff-envelope.py release-claim"
                  f" --root {shlex.quote(source)} --id {args.handoff_id}", file=sys.stderr)
        return 1
    print(os.path.join(os.path.abspath(source), CLAUDE_DIR, HANDOFF_DIR, name))
    return 0


if __name__ == "__main__":
    sys.exit(main())
