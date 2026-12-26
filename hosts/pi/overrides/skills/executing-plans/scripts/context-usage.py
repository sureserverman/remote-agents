#!/usr/bin/env python3
"""Report the Pi run's context size from its bound extension telemetry sample.

Pi's extension captures `ctx.getContextUsage()` with the active session, branch and
provider/model, resolves the effective compaction settings (model override, ordinary
setting, default; disabled compaction stops the trigger) and writes a bounded, atomic,
private sample to <root>/.claude/plan-context.json. It also records the observed
`tokensBefore` of a successful `session_compact` and compares it with the configured
window - reserveTokens threshold. This fork reads that sample; a rounded percentage or
a guessed number is never used. A sample counts only when:
  - it names one active top-level session (session_id and active_session agree) and
    carries an exact integer tokens/window pair with a model and a usage source;
  - its project/worktree, branch, run_id and revision match the current owned run
    state, whose receipts include a successful transition for that run id;
  - it is fresh (under 2 minutes old, at most 60 s in the future); disabled, null or
    invalidated samples are refused;
  - `--model` or PI_MODEL/PI_PLAN_SESSION_ID, when given, matches its model/session.

The entry's `limit` is the effective compaction trigger (window - reserveTokens) when
auto-compaction is enabled; `--limit N` wins as `flag`, then an exact sample `limit`
(`sample`), then the window (`window`). `--window N` wins over the sample's window.
Every verdict, threshold (HANDOFF_PCT=80, FIT_PCT=90, FIRST_STAGE_CEILING_PCT=80,
FLOOR_PCT=25), close-out priority, current-stage projection, disjointness rule and
supervisor rollover rule is core's; all percentages are of the limit. Anything
missing, stale, foreign, disabled, wrong-model or malformed is `unknown` (never a
guessed measurement), exit 0; exit 2 only on bad CLI usage. Stdlib only.
"""
import argparse
import datetime
import importlib.util
import json
import os
import pathlib
import re
import stat
import subprocess
import sys

# The store the extension telemetry adapter writes.
STORE = "plan-context.json"
SCHEMA = "pi-plan-context.v1"
BINDINGS = "plan-session-bindings.json"
BINDING_SCHEMA = "pi-session-bindings.v1"
MAX_STORE_BYTES = 64 * 1024
MAX_BINDING_BYTES = 64 * 1024
MAX_STATE_BYTES = 8 * 1024 * 1024
STORE_MAX_AGE_S = 2 * 60
STORE_FUTURE_S = 60
MAX_BINDING_AGE_S = 12 * 3600
MAX_SESSIONS = 8
MAX_GREENS = 64
# Commits scanned between two readings; past this many only the tip is read.
MAX_SCAN = 200
# Core's gate-commit subject (`Stage N green`): a master's sub-plans may
# prefix it `Sub-plan K`.
GREEN_SUBJECT = re.compile(r"^(?:Sub-plan\s+(\d+)\s+)?Stage\s+(\d+)\s+green\b", re.I)
_PROGRESS = pathlib.Path(__file__).resolve().with_name("plan-progress.py")

# The two numbers of the context rule, each a percent of `limit`: hand off when the context
# alone is above HANDOFF_PCT, or when it plus the last stage's cost is above FIT_PCT.
HANDOFF_PCT = 80.0
FIT_PCT = 90.0
# A session's first stage has no cost to project, so it runs on up to this much of `limit`.
FIRST_STAGE_CEILING_PCT = 80.0

# Floor under the dead-weight and sub-plan-boundary rules: below it a fresh session buys
# too little to be worth the handoff.
FLOOR_PCT = 25.0

STAGE_HEAD = re.compile(r"^## Stage (\d+)\b", re.M)

FIELD = re.compile(r"^\s*- \*\*(Scope|Test):\*\*(.*)$", re.M)

# A path token: something with a slash, or a name with a file extension.
PATH_TOKEN = re.compile(r"[\w.\-]*[A-Za-z_][\w\-]*\.[A-Za-z][A-Za-z0-9]{0,6}\b|[\w.\-]+/[\w.\-/]+")



def _open_dir_chain(root):
    """fds for root and root/.claude (O_NOFOLLOW), or raise."""
    fds = [os.open(root, os.O_RDONLY | os.O_DIRECTORY)]
    try:
        fds.append(os.open(".claude", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                           dir_fd=fds[0]))
    except Exception:
        os.close(fds[0])
        raise
    return fds


def read_store(root):
    """The parsed <root>/.claude/plan-context.json, or None for any failure: a
    regular file owned by this user, at most 64 KiB, reached with no link followed."""
    fds = []
    try:
        fds = _open_dir_chain(root)
        fds.append(os.open(STORE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fds[1]))
        st = os.fstat(fds[-1])
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
                or st.st_size > MAX_STORE_BYTES):
            return None
        fh = os.fdopen(fds[-1], "r", encoding="utf-8", errors="replace")
        fds.pop()
        with fh:
            data = json.loads(fh.read(MAX_STORE_BYTES + 1))
    except Exception:
        return None
    finally:
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass
    if not isinstance(data, dict) or not isinstance(data.get("sessions"), dict):
        return None
    return data


def write_store(root, data):
    """Write the store with a fresh O_EXCL temporary and a rename, so a link planted at
    the name is replaced, never written through. Returns whether it was written."""
    body = json.dumps(data, separators=(",", ":")) + "\n"
    if len(body) > MAX_STORE_BYTES:
        return False
    fds, tmp = [], f".{STORE}.{os.getpid()}.tmp"
    try:
        fds = _open_dir_chain(root)
        if os.fstat(fds[1]).st_uid != os.getuid():
            return False
        _sweep_tmp(fds[1])
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                     dir_fd=fds[1])
        try:
            os.write(fd, body.encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(tmp, STORE, src_dir_fd=fds[1], dst_dir_fd=fds[1])
        tmp = None
        return True
    except Exception:
        return False
    finally:
        if tmp is not None and len(fds) == 2:
            try:
                os.unlink(tmp, dir_fd=fds[1])
            except OSError:
                pass
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass


def _sweep_tmp(dir_fd):
    """Remove temporaries over a minute old that a killed writer left (the row bounds the
    write with `timeout`, whose SIGTERM can land between the open and the rename)."""
    try:
        names = os.listdir(dir_fd)
    except OSError:
        return
    now = datetime.datetime.now().timestamp()
    for n in names:
        if n.startswith(f".{STORE}.") and n.endswith(".tmp"):
            try:
                st = os.stat(n, dir_fd=dir_fd, follow_symlinks=False)
                if stat.S_ISREG(st.st_mode) and now - st.st_mtime > 60:
                    os.unlink(n, dir_fd=dir_fd)
            except OSError:
                pass


def _iso(ts):
    # Microseconds: two sessions redraw within the same second, and `changed` decides
    # which of them is working. Fixed width, so the strings sort as the times do.
    return ts.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse(ts):
    if not isinstance(ts, str):
        return None
    try:
        t = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else None


def head_of(root):
    """HEAD's sha at root, or None."""
    try:
        r = subprocess.run(["git", "-C", str(root), "rev-parse", "--verify", "-q", "HEAD"],
                           capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def greens_between(root, old, new):
    """(sub-plan or None, stage) of each `[Sub-plan K ]Stage N green` commit HEAD moved
    past, oldest first.

    From old to new when old is an ancestor of new (commits, a fast-forward); otherwise
    (no old head, a switch, an amend) only new's own subject. A subject counts by its
    first line, as core counts the commit message's subject."""
    def git(*a):
        try:
            return subprocess.run(["git", "-C", str(root), *a], capture_output=True,
                                  text=True, timeout=3)
        except (OSError, subprocess.SubprocessError):
            return None
    subjects = None
    if old:
        anc = git("merge-base", "--is-ancestor", old, new)
        if anc is not None and anc.returncode == 0:
            r = git("log", "--reverse", f"--max-count={MAX_SCAN}", "--format=%s", f"{old}..{new}")
            if r is not None and r.returncode == 0:
                subjects = r.stdout.splitlines()
    if subjects is None:
        r = git("log", "-1", "--format=%s", new)
        subjects = r.stdout.splitlines()[:1] if r is not None and r.returncode == 0 else []
    return [(int(m.group(1)) if m.group(1) else None, int(m.group(2)))
            for m in map(GREEN_SUBJECT.match, subjects) if m]


def add_greens(greens, found, tokens, base, compacted):
    """greens with the found ones appended. A green repeating the one before it (an amend,
    a re-commit) is not counted again; the same stage number after another stage is, since
    each sub-plan of a master starts again at Stage 1. When two greens fall between the
    same readings, the context of both lands on the newer, which errs toward a handoff;
    the older has no figure."""
    out = list(greens)
    new = []
    for sp, n in found:
        last = out[-1] if out else None
        if isinstance(last, dict) and (last.get("sub_plan"), last.get("stage")) == (sp, n):
            continue
        g = {"sub_plan": sp, "stage": n, "cost": None, "from": base, "at": tokens,
             "after_compaction": False}
        out.append(g)
        new.append(g)
    if new:
        new[-1]["cost"], new[-1]["after_compaction"] = tokens - base, bool(compacted)
    return out, bool(new)


def _read_state_json(path):
    try:
        with open(path, "rb") as fh:
            raw = fh.read(MAX_STATE_BYTES + 1)
        if len(raw) > MAX_STATE_BYTES:
            return None
        return json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        return None


def run_state(root):
    """The current run state at root when it is owned by this exact worktree/branch and
    carries a successful transition receipt for its run id; else None."""
    state = _read_state_json(os.path.join(root, ".claude", "plan-progress.json"))
    if state is None:
        return None
    if not isinstance(state, dict):
        return None
    owner = state.get("owner") if isinstance(state.get("owner"), dict) else {}
    run_id, revision = state.get("run_id"), state.get("revision")
    if not isinstance(run_id, str) or not run_id or type(revision) is not int or revision < 0:
        return None
    if not isinstance(owner.get("root"), str) or not isinstance(owner.get("branch"), str):
        return None
    try:
        if os.path.realpath(owner["root"]) != os.path.realpath(root):
            return None
    except OSError:
        return None
    receipts = state.get("receipts")
    if not isinstance(receipts, dict) or not any(
            isinstance(r, dict) and isinstance(r.get("receipt"), dict)
            and r["receipt"].get("status") == "ok" and r["receipt"].get("run_id") == run_id
            for r in receipts.values()):
        return None
    return {"run_id": run_id, "revision": revision, "branch": owner["branch"],
            "root": os.path.realpath(root)}


def _read_json_rel(root, name, limit=MAX_STORE_BYTES):
    """Read one bounded regular JSON file under <root>/.claude without following a
    link at .claude or the file. Returns None on any failure."""
    fds = []
    try:
        fds = _open_dir_chain(root)
        fds.append(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                           dir_fd=fds[1]))
        st = os.fstat(fds[-1])
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
                or st.st_size > limit):
            return None
        fh = os.fdopen(fds[-1], "r", encoding="utf-8", errors="replace")
        fds.pop()
        with fh:
            return json.loads(fh.read(limit + 1))
    except Exception:
        return None
    finally:
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass


def bindings_root(root):
    """{session_id: entry} from the bindings file, or None when absent/invalid."""
    doc = _read_json_rel(root, BINDINGS, MAX_BINDING_BYTES)
    if not isinstance(doc, dict) or doc.get("schema") != BINDING_SCHEMA \
            or not isinstance(doc.get("bindings"), dict):
        return None
    return doc["bindings"]


def binding_ok(root, state, session_id):
    """True only when exactly one fresh binding for this exact run/worktree/branch
    names `session_id`; two matching sessions are ambiguous and refused."""
    bindings = bindings_root(root)
    if bindings is None:
        return False
    owner = state.get("owner") if isinstance(state.get("owner"), dict) else {}
    state_branch = owner.get("branch") or state.get("branch")
    state_root = owner.get("root") or state.get("root") or root
    try:
        root_real = os.path.realpath(root)
        owner_root = os.path.realpath(state_root)
    except OSError:
        return False
    if root_real != owner_root:
        return False
    valid = []
    for sid, e in bindings.items():
        if not isinstance(e, dict) or e.get("session_id") != sid:
            continue
        if e.get("run_id") != state.get("run_id") or e.get("branch") != state_branch:
            continue
        try:
            if os.path.realpath(e.get("project_root") or "") != root_real:
                continue
        except OSError:
            continue
        ts = _parse(e.get("updated"))
        if ts is None:
            continue
        age = (datetime.datetime.now(datetime.timezone.utc) - ts).total_seconds()
        if age < -STORE_FUTURE_S or age > MAX_BINDING_AGE_S:
            continue
        valid.append(sid)
    return valid == [session_id]


def pick(store, root, env, model_arg=None, now=None):
    """(session_id, entry, None) for the active top-level session bound to the exact
    run and worktree, else (None, None, why)."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if not isinstance(store, dict) or store.get("schema") != SCHEMA:
        return None, None, "no valid Pi extension telemetry sample"
    if store.get("disabled") is True:
        return None, None, "Pi telemetry is disabled"
    try:
        if os.path.realpath(store.get("project_root") or "") != os.path.realpath(root):
            return None, None, "the telemetry sample belongs to another project/worktree"
    except OSError:
        return None, None, "the sample project root cannot be resolved"
    state = run_state(root)
    if state is None:
        return None, None, "no valid owned run state at this worktree (successful transition needed)"
    sessions = store.get("sessions") if isinstance(store.get("sessions"), dict) else None
    if sessions is None:
        return None, None, "no valid Pi extension telemetry sample"
    active = store.get("active_session")
    if isinstance(active, str) and active:
        if active not in sessions:
            return None, None, f"the active Pi session {active} has no telemetry sample"
        candidates = {active: sessions.get(active)}
    else:
        candidates = sessions
    env_session = env.get("PI_PLAN_SESSION_ID") or env.get("PI_SESSION_ID")
    expected_model = model_arg or env.get("PI_MODEL") or env.get("PI_PROVIDER_MODEL")
    reasons = []
    valid = []
    for sid, e in candidates.items():
        if not isinstance(e, dict):
            reasons.append(("invalid", "malformed session entry"))
            continue
        if e.get("enabled") is False or e.get("disabled") is True:
            reasons.append(("disabled", f"session {sid}: telemetry sample disabled"))
            continue
        if type(e.get("tokens")) is not int or e["tokens"] < 0 \
                or type(e.get("window")) is not int or e["window"] <= 0:
            reasons.append(("invalid", f"session {sid}: tokens/window missing, null or not exact integers"))
            continue
        if e.get("session_id") != sid \
                or e.get("root_session_id") not in (None, sid):
            reasons.append(("foreign", f"session {sid}: not a top-level session"))
            continue
        if not binding_ok(root, state, sid):
            reasons.append(("foreign", f"session {sid}: no successful state transition observed in this session (unbound or ambiguous)"))
            continue
        if env_session and sid != env_session:
            reasons.append(("foreign", f"session {sid}: different session is driving this run"))
            continue
        if e.get("run_id") != state["run_id"]:
            reasons.append(("foreign", f"session {sid}: sample belongs to run {e.get('run_id')!r}, not {state['run_id']!r}"))
            continue
        try:
            if os.path.realpath(e.get("project_root") or "") != os.path.realpath(root):
                reasons.append(("foreign", f"session {sid}: sample belongs to another worktree"))
                continue
        except OSError:
            reasons.append(("invalid", f"session {sid}: project path cannot be resolved"))
            continue
        if e.get("branch") != state["branch"]:
            reasons.append(("foreign", f"session {sid}: sample is from branch {e.get('branch')!r}, not {state['branch']!r}"))
            continue
        if e.get("revision") != state["revision"]:
            reasons.append(("stale", f"session {sid}: sample revision {e.get('revision')!r} != run revision {state['revision']}"))
            continue
        t = _parse(e.get("updated"))
        if t is None:
            reasons.append(("invalid", f"session {sid}: updated timestamp is missing or malformed"))
            continue
        age = (now - t).total_seconds()
        if age < -STORE_FUTURE_S:
            reasons.append(("stale", f"session {sid}: reading timestamp is in the future"))
            continue
        if age >= STORE_MAX_AGE_S:
            reasons.append(("stale", f"session {sid}: reading is {int(age // 60)} min old, past the 2 min limit"))
            continue
        if not isinstance(e.get("model"), str) or not e["model"].strip():
            reasons.append(("invalid", f"session {sid}: model is missing"))
            continue
        if e.get("usage_source") not in ("actual", "estimated"):
            reasons.append(("invalid", f"session {sid}: usage source is missing or not actual/estimated"))
            continue
        if expected_model and e["model"] != expected_model:
            reasons.append(("model", f"session {sid}: sample model {e['model']!r} != current {expected_model!r}"))
            continue
        valid.append((sid, e, age))
    if valid:
        sid, e, _ = max(valid, key=lambda x: (str(x[1].get("changed")), str(x[1].get("updated"))))
        return sid, e, None
    for kind in ("disabled", "model", "stale", "foreign", "invalid"):
        for k, why in reasons:
            if k == kind:
                return None, None, why
    return None, None, "no active top-level telemetry sample bound to this run"


def displayed_run_root(cwd):
    """The worktree root of the run plan-progress.py marks as current from cwd, or None.

    current_run() takes this worktree's fresh run, else the one fresh run among the
    other worktrees (read with the hooks' other_runs), else this worktree's stale run,
    and skips a finished run. Using it here keeps the sidecar with the run
    the planning mod pins, which is the run its writer reports on."""
    try:
        spec = importlib.util.spec_from_file_location("staged_planning_plan_progress",
                                                      _PROGRESS)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        state_file = mod.current_run(cwd)["state_file"]
    except Exception:
        return None
    return str(pathlib.Path(state_file).parent.parent) if state_file is not None else None


def sidecar_root(cwd, require_state=False):
    """Where the sidecar lives: the worktree of the run the display marks as current
    (displayed_run_root); else the nearest directory at or above cwd holding
    .claude/plan-progress.json, found as plan-progress.py's find_state() finds it;
    else cwd, or None with `require_state`. The executor may run this script from
    below the repo root, and the writer (--write-sidecar) uses this same function,
    so the two cannot disagree about where the file is."""
    pinned = displayed_run_root(cwd)
    if pinned is not None:
        return pinned
    try:
        start = pathlib.Path(cwd).resolve()
        for d in (start, *start.parents):
            if (d / ".claude" / "plan-progress.json").is_file():
                return str(d)
    except (OSError, ValueError):
        pass
    return None if require_state else cwd


def state_plan(cwd):
    """The plan the run state names, for --plan's default: the state file is found as
    sidecar_root(require_state=True) finds it; a relative path is taken from its root.
    None when there is no state, it cannot be read, or it names no plan."""
    root = sidecar_root(cwd, require_state=True)
    if root is None:
        return None
    try:
        doc = _read_state_json(os.path.join(root, ".claude", "plan-progress.json"))
        plan = doc.get("plan") if isinstance(doc, dict) else None
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(plan, str) or not plan:
        return None
    return plan if os.path.isabs(plan) else os.path.join(root, plan)


def request_root(cwd):
    """The handoff root (the handoff protocol's) a rollover request lives under: the git top level —
    the same `<repo root>` session-handoff.md writes envelopes under — else the state
    root, else cwd."""
    try:
        r = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
                           capture_output=True, text=True, timeout=30)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return sidecar_root(cwd, require_state=True) or cwd


def owner_requested(env, cwd):
    """True when the supervisor's rollover request names this session. The reader is
    handoff-envelope.py's, imported rather than copied. A malformed or absent request
    is False. A reader that cannot be loaded is also False, but said on stderr: a
    silently dead reader would drop every owner request with nothing to show for it."""
    here = pathlib.Path(__file__).resolve().parent
    prior = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        spec = importlib.util.spec_from_file_location("handoff_envelope",
                                                      here / "handoff-envelope.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        reader, id_cmd_var = mod.request_pending, mod.ID_CMD_VAR
    except Exception as e:  # noqa: BLE001 — reported, then the measured rules decide
        print(f"context-usage: cannot load handoff-envelope.py ({type(e).__name__}: {e}); "
              "an owner rollover request cannot be read", file=sys.stderr)
        return False
    finally:
        sys.dont_write_bytecode = prior
    if not (env.get(id_cmd_var) or "").strip():
        return False                 # unsupervised: no request can name this session
    return bool(reader(request_root(cwd), env))


def stage_paths(plan_text):
    """Map stage number -> (set of path basenames, has_scope) from Scope:/Test: lines."""
    heads = list(STAGE_HEAD.finditer(plan_text))
    out = {}
    for i, h in enumerate(heads):
        body = plan_text[h.end():heads[i + 1].start() if i + 1 < len(heads) else len(plan_text)]
        paths, has_scope = set(), False
        for f in FIELD.finditer(body):
            has_scope = has_scope or f.group(1) == "Scope"
            for tok in PATH_TOKEN.findall(f.group(2)):
                name = os.path.basename(tok.rstrip("/.,;:"))
                if name:
                    paths.add(name)
        out[int(h.group(1))] = (paths, has_scope)
    return out


def disjointness(plan_path, next_stage, done):
    """Return (True | False | "unknown", why) — is next_stage disjoint from every done stage?

    Paths are compared by basename, so a file named once in full and once bare still
    overlaps; a stage without any Scope: field cannot be judged and yields "unknown".
    Known false overlap: a prose abbreviation shaped like name.ext ("e.g.", "Node.js")
    recurring in two stages' fields counts as a shared path — it errs toward continue.
    """
    try:
        with open(plan_path, encoding="utf-8", errors="replace") as fh:
            stages = stage_paths(fh.read())
    except (OSError, ValueError):
        return "unknown", f"plan {plan_path} cannot be read"
    done = sorted(set(done) - {next_stage})
    if not done:
        return "unknown", "no other stage was committed green in this session"
    if next_stage not in stages:
        return "unknown", f"plan has no Stage {next_stage}"
    for n in [next_stage] + done:
        if n not in stages or not stages[n][1]:
            return "unknown", f"Stage {n} has no Scope: field"
    shared = set()
    for n in done:
        shared |= stages[next_stage][0] & stages[n][0]
    if shared:
        return False, f"Stage {next_stage} shares {', '.join(sorted(shared))} with this session's stages"
    return True, (f"Stage {next_stage} shares no Scope:/Test: path with stage(s) "
                  f"{', '.join(map(str, done))} done this session")


def verdict(result):
    """Return (verdict, reason) for a result dict built by main().

    Rules, in order — each reason names its rule and the numbers:
      master close-out   at a boundary with no sub-plan left and the master open -> continue
      requested          owner's rollover request for this session -> handoff
      other repository   next sub-plan runs elsewhere and a v2 reader is advertised -> handoff
      sub-plan boundary  handoff unless pct < 25
      first stage        no stage committed green this session -> continue up to
                         FIRST_STAGE_CEILING_PCT, handoff above it
      context            pct > HANDOFF_PCT, or pct + last_stage_cost_pct > FIT_PCT -> handoff
      dead weight        next stage disjoint from this session's stages and pct > 25 -> handoff
    Every percentage is of `limit`. Anything unproven is `unknown`, which never stops a run.
    """
    if result.get("_closeout_owed"):
        return "continue", ("rule sub-plan boundary: no sub-plan left; master close-out owed "
                            "(master-plans.md step 5)"
                            + ("; the rollover the owner asked for is not carried out: no sub-plan "
                               "is left to hold a handoff" if result.get("_requested") else ""))
    if result.get("_requested"):
        return "handoff", "rule requested: owner asked for a rollover"
    if result.get("_other_root"):
        return "handoff", (f"rule sub-plan boundary: the next sub-plan runs in another "
                           f"repository, {result['_other_root']}")
    if result.get("_unknown"):
        return "unknown", result["_unknown"]
    pct, proj = result["pct"], result["projected_pct"]
    if result["limit_source"] == "window":
        nums = (f"now={result['now']} of window={result['window']} "
                f"({result['window_source']}) is {pct}%")
    else:
        # The window beside it, except where the flag set the limit by hand.
        window = (f"; window={result['window']}, {result['window_source']}"
                  if result["window"] and result["limit_source"] != "flag" else "")
        nums = (f"now={result['now']} of limit={result['limit']} "
                f"({result['limit_source']}{window}) is {pct}%")
    if result.get("_sub_plan_boundary"):
        if pct < FLOOR_PCT:
            return "continue", f"rule sub-plan boundary: {nums} < {FLOOR_PCT:g}% floor"
        return "handoff", f"rule sub-plan boundary: {nums} >= {FLOOR_PCT:g}% floor"
    if result["last_stage_cost"] is None:
        if pct > FIRST_STAGE_CEILING_PCT:
            return "handoff", (f"rule first stage ceiling: no Stage N green commit in this "
                               f"session, but {nums} > {FIRST_STAGE_CEILING_PCT:g}%")
        return "continue", (f"rule first stage: no Stage N green commit in this session, so its "
                            f"first stage runs up to {FIRST_STAGE_CEILING_PCT:g}%; {nums}")
    if pct > HANDOFF_PCT:
        return "handoff", f"rule context: {nums} > {HANDOFF_PCT:g}%"
    if proj > FIT_PCT:
        return "handoff", (f"rule context: {nums} + last_stage_cost={result['last_stage_cost']} "
                           f"projects {proj}% > {FIT_PCT:g}%")
    dj = result.get("disjoint")
    if dj is True and pct > FLOOR_PCT:
        return "handoff", (f"rule dead weight: {result['_disjoint_why']}, and {nums} "
                           f"> {FLOOR_PCT:g}% floor")
    tail = f"; disjoint={dj} ({result['_disjoint_why']})" if dj is not None else ""
    return "continue", (f"rule context: {nums}, projected {proj}% <= {FIT_PCT:g}%{tail}")


def closeout_owed(args, cwd):
    """Whether this is a sub-plan boundary with no sub-plan left and the master still open, by
    closeout_state.py's rule. --plan, else the plan the run state names. False when that cannot
    be told, said on stderr when the rule cannot be loaded: the other rules decide then."""
    plan = args.sub_plan_boundary and (args.plan or state_plan(cwd))
    if not plan:
        return False
    prior = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        spec = importlib.util.spec_from_file_location(
            "closeout_state", pathlib.Path(__file__).resolve().parent / "closeout_state.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.master_owed(plan) is not None
    except Exception as e:  # noqa: BLE001 — reported, then the other rules decide
        print(f"context-usage: cannot tell whether the master's close-out is owed "
              f"({type(e).__name__}: {e})", file=sys.stderr)
        return False
    finally:
        sys.dont_write_bytecode = prior


def other_root(args, env, cwd):
    """(root, why) for a sub-plan boundary: where the next sub-plan runs when that is another
    repository a reader can carry it to, and why that could not be decided, if so. A helper
    that cannot be loaded is said on stderr, then the measured rules decide."""
    if not args.sub_plan_boundary:
        return None, None
    if not args.plan:
        if "2" in env.get("PLANNING_HANDOFF_VERSIONS", "1").split(","):
            return None, "no --plan"
        return None, None
    here = str(pathlib.Path(__file__).resolve().parent)
    prior = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        spec = importlib.util.spec_from_file_location(
            "handoff_destination", os.path.join(here, "handoff_destination.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.other_root(args.plan, cwd, env)
    except Exception as e:  # noqa: BLE001 — reported, then the measured rules decide
        print(f"context-usage: cannot check the next sub-plan's repository "
              f"({type(e).__name__}: {e})", file=sys.stderr)
        return None, type(e).__name__
    finally:
        sys.dont_write_bytecode = prior


def build(args, env, cwd, home):
    res = {"now": None, "window": None, "window_source": None,
           "limit": None, "limit_source": None, "pct": None,
           "stage_costs": [], "last_stage_cost": None, "projected_pct": None,
           "session": None, "store": None, "compactions": None, "disjoint": None,
           "usage_source": None,
           "_sub_plan_boundary": args.sub_plan_boundary,
           "_requested": owner_requested(env, cwd),
           "_other_root": None, "_other_root_why": None,
           "_closeout_owed": closeout_owed(args, cwd)}
    if not res["_closeout_owed"]:
        res["_other_root"], res["_other_root_why"] = other_root(args, env, cwd)
    root = sidecar_root(cwd)
    path = os.path.join(root, ".claude", STORE)
    res["store"] = path
    store = read_store(root)
    if store is None:
        res["_unknown"] = (f"no valid Pi telemetry sample at {path}; "
                           "the extension writes it after a turn with context usage")
        return res
    sid, e, why = pick(store, root, env, getattr(args, "model", None))
    if e is None:
        res["_unknown"] = why
        return res
    res["session"], res["now"] = sid, e["tokens"]
    res["usage_source"] = e.get("usage_source")
    greens = [g for g in (e.get("greens") or []) if isinstance(g, dict)
              and type(g.get("stage")) is int]
    sha, seen_head = head_of(root), e.get("head")
    if sha and seen_head and sha != seen_head:
        base = e.get("base") if type(e.get("base")) is int else e["tokens"]
        greens, new = add_greens(greens, greens_between(root, seen_head, sha), e["tokens"],
                                 base, e.get("compacted"))
        if new:
            greens[-1]["unrecorded"] = True
    res["stage_costs"] = greens
    res["compactions"] = sum(1 for g in greens if g.get("after_compaction"))
    if greens and type(greens[-1].get("cost")) is int:
        res["last_stage_cost"] = greens[-1]["cost"]
    if args.window:
        window, res["window_source"] = args.window, "--window"
    else:
        window, res["window_source"] = e["window"], f"Pi telemetry, session {sid}"
    entry_limit = e.get("limit") if type(e.get("limit")) is int and 0 < e["limit"] <= window else None
    limit, res["limit_source"] = resolve_limit(args.limit, window, entry_limit)
    if limit is None:
        res["_unknown"] = "no positive context window/limit in the Pi telemetry sample"
        return res
    res["window"], res["limit"] = window, limit
    res["pct"] = round(e["tokens"] / limit * 100, 1)
    if greens and res["last_stage_cost"] is None:
        res["_unknown"] = (f"Stage {greens[-1]['stage']} green has no measured cost")
        return res
    if res["last_stage_cost"] is not None:
        res["projected_pct"] = round(res["pct"] + res["last_stage_cost"] / limit * 100, 1)
    plan = args.plan or state_plan(cwd)
    if plan:
        done = [c["stage"] for c in greens]
        nxt = args.next_stage or (done[-1] + 1 if done else None)
        if nxt is None:
            res["disjoint"], res["_disjoint_why"] = "unknown", "no stage committed green yet"
        else:
            res["disjoint"], res["_disjoint_why"] = disjointness(plan, nxt, done)
    return res

def resolve_limit(limit_arg, window, entry_limit=None):
    """Return (limit, limit_source): --limit wins (flag), then an exact measured sample
    limit (sample), then the window (window). A rounded percentage is never used."""
    if limit_arg:
        return limit_arg, "flag"
    if entry_limit:
        return entry_limit, "sample"
    return (window, "window") if window else (None, None)


def positive_int(text):
    try:
        n = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {text!r}")
    if n <= 0:
        raise argparse.ArgumentTypeError(f"must be > 0: {n}")
    return n


def fmt(v):
    return "null" if v is None else str(v)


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
    ap = ExampleParser(prog="context-usage",
                       example='python3 <planning-plugin>/skills/executing-plans/scripts/context-usage.py --plan <plan>')
    ap.add_argument("--window", type=positive_int, help="context window in tokens (wins)")
    ap.add_argument("--limit", type=positive_int,
                    help="tokens at which this host compacts, which the percentages are "
                         "taken of (wins; default: the window)")
    ap.add_argument("--format", choices=("text", "json"), default="text")
    ap.add_argument("--model", help="expected current model; a sample from another model is unknown")
    ap.add_argument("--plan", help="plan file, to judge the next stage's disjointness "
                    "(default: the plan the run state names)")
    ap.add_argument("--next-stage", type=positive_int,
                    help="stage about to open (default: last stage green here + 1)")
    ap.add_argument("--sub-plan-boundary", action="store_true",
                    help="a master plan's sub-plan just closed: handoff unless pct < 25, "
                         "or always when --plan's next sub-plan runs in another repository")
    args = ap.parse_args(argv)

    res = build(args, os.environ, os.getcwd(), os.path.expanduser("~"))
    res["verdict"], res["reason"] = verdict(res)
    if res["_other_root_why"] and res["verdict"] != "handoff":
        res["reason"] += (f"; the next sub-plan's repository was not checked "
                          f"({res['_other_root_why']}), so another repository may be next")
    for k in [k for k in res if k.startswith("_")]:
        res.pop(k)

    if args.format == "json":
        print(json.dumps(res))
    else:
        print(f"context-usage: verdict={res['verdict']} now={fmt(res['now'])} "
              f"window={fmt(res['window'])} limit={fmt(res['limit'])} "
              f"limit_source={fmt(res['limit_source'])} pct={fmt(res['pct'])} "
              f"projected_pct={fmt(res['projected_pct'])} disjoint={fmt(res['disjoint'])} "
              f"reason: {res['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
