#!/usr/bin/env python3
"""Report the current OpenCode session's context size from its session store.

Why this exists: a plan executor deciding whether to hand off to a fresh session
needs a measured reason, not a feeling that "the context is getting long". OpenCode
records every model call's token accounting in its session store, so the context size
at the latest call is a number the executor can read rather than guess. The stop rules
this number feeds are session-handoff.md's.

OPENCODE FORK. The core reads a Claude Code transcript and resolves the window from a
model table. OpenCode keeps neither: it writes sessions, messages and message parts to
a SQLite store, and its models cache records each model's context window. So this fork
replaces the session reader, the stage-boundary reader and the window resolution, and
drops what only a Claude Code session feeds: the model table, the configured-model
lookup, and the live-window sidecar the Claude Code planning mod writes (with its
`--write-sidecar` writer). Every rule, the commit-subject reader and the disjointness
test are the core's; the request root differs only in having no displayed-run pin: the owner's rollover request and the next sub-plan in
another repository are read through the shipped `handoff-envelope.py` and
`handoff_destination.py`, imported from this folder as the core does.

What it reads, from `$XDG_DATA_HOME/opencode/opencode.db` (default
`~/.local/share/opencode/opencode.db`), opened read-only (`mode=ro`); the store runs in
WAL mode, so SQLite may create its `-shm`/`-wal` side files, as OpenCode itself does.
These are OpenCode 2's tables; a store holding only version 1's (`session`, `message`,
`part`) is verdict `unknown`, and the reason says so:

    session  `--session ID` if given; else the newest top-level `session_v2` row (no
             `parent_id`: a subagent's session shares its parent's directory) whose
             `directory` is this cwd, by `time_updated`. OpenCode puts no session id
             in a tool shell's environment, so two sessions open in one directory can
             measure the wrong one: the reason names the session read; re-run with
             `--session` when it is not yours.
    now      the LAST `session_message` of type `assistant` with token usage:
             `tokens.input + tokens.cache.read + tokens.cache.write`. The session row's
             token columns are running totals, not context. A message whose sum is 0 is
             skipped: an errored or unfinished call records none.
    window   `limit.context` for that message's `model.providerID`/`model.id`, from the
             first source that has it, in the order OpenCode applies them: `--window N`;
             `provider.<id>.models.<id>.limit.context` in the session folder's
             config files (`compact at`, below); the store's model catalog (the `kv` row
             `models-dev:v<N>:catalog`, whose `base` is base64 of gzipped JSON: a list of
             providers, each `{info: {id}, models: [{id, limit}]}`), which is where
             OpenCode 2 keeps it: 2.5.1 wrote it as v7 and 2.6.4 writes v9, in the same
             shape, so every such row is read, highest N first; then the version 1 models cache
             `$XDG_CACHE_HOME/opencode/models.json` (default `~/.cache/opencode/`). A
             model none of them lists is verdict `unknown` unless `--limit` is given.
    limit    what every percentage is taken of, the tokens at which the host compacts.
             The first that answers, named in `limit_source`:
               flag                `--limit N`
               no-auto-compaction  the window: `compaction.auto` is false
               observed            the context just before this session's latest automatic
                                   compaction, on the model in use now. One more than 20%
                                   under or 10% over the computed point is not taken:
                                   OpenCode can also compact an idle session early, and
                                   the settings may have changed since.
               config              the window less `compaction.buffer`, a token count or a
                                   share such as "20%"
               model-default       the window less 15%, and never less than 16,000 tokens
                                   once the window is 32,000 or more: OpenCode 2.6.4's own
                                   rule (seven sessions compacted at 887K to 891K of
                                   1,048,576)
             A model with a `limit.input` under its context compacts by that number.
    compact at  the config files are OpenCode's: `opencode.json` and `.jsonc` in its config
             folder (`$OPENCODE_CONFIG_DIR`, else `$XDG_CONFIG_HOME/opencode`), in the
             session's folder and each one above it, in their `.opencode/`, and
             `$OPENCODE_CONFIG`. For each setting the last of these that has it wins. A
             setting from a system folder, a remote config or `$OPENCODE_CONFIG_CONTENT`
             is not seen: pass `--limit`.
    compact  a message of type `compaction` with status `completed` resets the
             stage-cost baseline, so no cost spans one. Its own tokens are the
             summarising call's, so it is a marker, never `now` or a baseline.
    boundary a `session_part` of the session with `type: "tool"`, `name: "shell"` and
             `state.status: "completed"`, whose `state.input.command` runs a `git
             commit` with `Stage N green` in its SUBJECT; its cost is taken at the
             context of the message that issued it. A part still running, or one in
             state `error`, is not a boundary: its commit did not run or did not succeed.

`--transcript PATH` is kept as an alias that takes a store path, so a test needs no
`HOME`. The store's schema is OpenCode's internal one, not a published interface; a row
this fork does not recognise is skipped, and a session with no usage is `unknown`.

Verdicts: `handoff` above the numbers in verdict(), else `continue`; `unknown` for anything the
script cannot prove. An owner's rollover request — the supervisor's request file,
naming the id the supervisor's identity command gives this session, read only by handoff-envelope.py's
reader (no second parser) — is `handoff` whatever else holds (rule requested); the
executor runs this script only at a gate, so the request still lands at one. The
request is looked up at the git top level, else the state root, else cwd — the one
handoff root the handoff protocol names, where the supervisor writes it. A reader that
cannot load says so on stderr and changes no verdict. Every verdict carries a `reason`
naming the rule and numbers.
An `unknown` verdict never stops a run: exit 0. Exit 2 only on bad CLI usage.

Stdlib only.
"""
import argparse
import base64
import gzip
import importlib.util
import json
import os
import pathlib
import re
import sqlite3
import subprocess
import sys
import urllib.parse

# The two numbers of the context rule, each a percent of `limit`: hand off when the context
# alone is above HANDOFF_PCT, or when it plus the last stage's cost is above FIT_PCT.
# 60: a long OpenCode run stopped writing its commit trailers from about 650K tokens of a
# 1,048,576 window, 73% of the default limit, and 60% ends a session before that. 90: a stage may use what is left, but not run into the compaction.
HANDOFF_PCT = 60.0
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

# A stage boundary is the executed command that runs `git ... commit` in command
# position (line start, or after ; & | or a paren) with `Stage N green` in the message's
# SUBJECT. Both halves are load-bearing, measured: a `git log --grep "Stage 1 green"`
# commits nothing; a command that writes test source containing the commit string puts
# `git` inside a quoted literal; a gate-fix commit may mention the phrase in its body.
GIT_COMMIT = re.compile(r"(?:^|[;&|(])[ \t]*(?P<git>git)\b[^;&|]*?(?<=\s)commit(?=\s|$)(?P<rest>.*)")
HEREDOC = re.compile(r"""<<(-?)[ \t]*['"]?(\w+)['"]?""")
MSG_ARG = re.compile(r"""(?<!\S)(?:-[A-Za-z]*m|--message)(?:[ \t]+|=)?(?P<q>["']?)"""
                     r"""(?P<pf>\$\((?:printf[ \t]*["'])?)?(?P<s>.*)""")
STAGE_GREEN = re.compile(r"\bStage (\d+) green\b")
# `-F <file>` / `--file <file>` / `--file=<file>`; `-F -` reads a heredoc instead.
FILE_ARG = re.compile(r"""(?<!\S)(?:-[A-Za-z]*F|--file)(?:[ \t]+|=)(?P<f>[^\s;&|]+)""")
# The file a heredoc line writes: `cat > f <<EOF`, `cat <<EOF > f`, `tee f <<EOF`.
REDIRECT = re.compile(r"""(?:>{1,2}|\btee[ \t]+)[ \t]*(?P<f>[^\s;&|<>]+)""")


def _unquote(word):
    return word[1:-1] if len(word) > 1 and word[0] == word[-1] and word[0] in "'\"" else word



def _scan_quotes(text, state):
    """Return the shell quote state after `text`, starting from `state` (None, "'" or '"').

    Enough of the shell's rules to tell a command from a string: single quotes take
    everything literally, a backslash escapes outside them, an apostrophe inside double
    quotes is just a character, and an unquoted `#` at a word start begins a comment.
    """
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if state == "'":
            if c == "'":
                state = None
        elif c == "\\":
            i += 1
        elif state == '"':
            if c == '"':
                state = None
        elif c in "'\"":
            state = c
        elif c == "#" and (i == 0 or text[i - 1] in " \t;&|("):
            break
        i += 1
    return state



def commit_subject(cmd):
    """Yield the subject line of every `git commit` the command runs.

    Line by line: a heredoc body is skipped whole (it is data — Python source, a message),
    except that a commit's own heredoc yields its first line as the subject; a `git` token
    inside a quote still open at that point — on its line or carried from an earlier one —
    is a string, not a command. `git commit -F <file>` takes the first line of a heredoc
    the same command wrote to that file, matched by the target's text (`$S/m.txt` names
    the same file in both places). A message file written any other way is not read, so
    such a commit is not a boundary.
    """
    lines = cmd.split("\n")
    i = 0
    carry = None            # quote state carried in from the previous line
    written = {}            # heredoc target text -> its body's first line
    while i < len(lines):
        line = lines[i]
        for m in GIT_COMMIT.finditer(line):
            if _scan_quotes(line[:m.start("git")], carry) is not None:
                continue
            rest = m.group("rest")
            f = FILE_ARG.search(rest)
            if f and _unquote(f.group("f")) != "-":
                if _unquote(f.group("f")) in written:
                    yield written[_unquote(f.group("f"))]
            elif HEREDOC.search(rest):
                if i + 1 < len(lines):
                    yield lines[i + 1]
            else:
                a = MSG_ARG.search(rest)
                if a:
                    subject = a.group("s")
                    if a.group("q") and not a.group("pf"):
                        subject = re.split(r'(?<!\\)' + a.group("q"), subject, 1)[0]
                    yield subject.split("\\n", 1)[0]
        h = HEREDOC.search(line)
        carry = _scan_quotes(line, carry)
        i += 1
        if h:
            tag, dash = h.group(2), h.group(1)
            target = REDIRECT.search(line)
            if target and i < len(lines):
                written[_unquote(target.group("f"))] = lines[i]
            while i < len(lines) and (lines[i].lstrip("\t") if dash else lines[i]) != tag:
                i += 1
            i += 1



def _json(text):
    """A row's `data` column as a dict, or None when it is not a JSON object."""
    try:
        v = json.loads(text)
    except (TypeError, ValueError, RecursionError):
        return None
    return v if isinstance(v, dict) else None


def stage_committed(part):
    """Return the stage number a `part` row's executed command commits as green, or None.

    Only a `shell` tool part in state `completed` counts: the command RAN and exited.
    A part still `pending`/`running` has not run yet; one in `error` made no commit to
    count.
    """
    if part.get("type") != "tool" or part.get("name") != "shell":
        return None
    state = part.get("state")
    if not isinstance(state, dict) or state.get("status") != "completed":
        return None
    inp = state.get("input")
    cmd = inp.get("command") if isinstance(inp, dict) else None
    if not isinstance(cmd, str):
        return None
    for subject in commit_subject(cmd):
        m = STAGE_GREEN.search(subject)
        if m:
            return int(m.group(1))
    return None


def _usage(msg):
    """input + cache.read + cache.write of an assistant message, or 0."""
    tokens = msg.get("tokens")
    if not isinstance(tokens, dict):
        return 0
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    try:
        return int(tokens.get("input") or 0) + int(cache.get("read") or 0) + int(cache.get("write") or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


V2_TABLES = ("session_v2", "session_message", "session_part")


def _connect(db):
    """(connection, None), or (None, why) when the store cannot be read as version 2."""
    try:
        uri = "file:" + urllib.parse.quote(os.path.abspath(db)) + "?mode=ro"
        con = sqlite3.connect(uri, uri=True)
        have = {r[0] for r in con.execute("select name from sqlite_master where type = 'table'")}
    except sqlite3.Error:
        return None, f"store {db} cannot be opened read-only"
    missing = [t for t in V2_TABLES if t not in have]
    if missing:
        con.close()
        old = " (it holds OpenCode version 1's session table: this reader needs version 2)" \
            if "session" in have else ""
        return None, f"store {db} has no {', '.join(missing)} table{old}"
    return con, None


def default_db(env, home):
    return os.path.join(env.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share"),
                        "opencode", "opencode.db")


def default_models(env, home):
    return os.path.join(env.get("XDG_CACHE_HOME") or os.path.join(home, ".cache"),
                        "opencode", "models.json")


def locate_session(con, session, cwd):
    """Return (session id or None, reason when None)."""
    if session:
        row = con.execute("select id from session_v2 where id = ?", (session,)).fetchone()
        return (row[0], None) if row else (None, f"no session {session} in the store")

    def real(path):
        try:
            return os.path.realpath(path)
        except (OSError, ValueError):
            return path

    here = real(cwd)
    rows = con.execute("select id, directory from session_v2 where parent_id is null "
                       "order by time_updated desc, id desc").fetchall()
    for sid, directory in rows:
        if isinstance(directory, str) and real(directory) == here:
            return sid, None
    return None, f"no --session and no top-level session in the store records directory {cwd}"


def measure(con, sid):
    """Read one session's messages and parts. Returns a dict, or None on a store error.

    Keys: now (int or None), model (str or None), provider (str or None), rows (int),
    stage_costs (list), compactions (int), compacted_at ((provider, model), tokens) or None:
    the context of the last message before the latest automatic compaction.

    A stage's cost is the context at its `Stage N green` command minus the baseline:
    the previous green command, or the first counted message of the session. A completed
    compaction resets the baseline to the first counted message after it, so no delta
    ever spans a compaction.
    """
    now = model = provider = None
    compacted_at = None
    rows = compactions = 0
    baseline = None
    after_compaction = False
    stage_costs = []
    try:
        msgs = con.execute("select id, type, data from session_message where session_id = ? "
                           "order by seq, time_created, id", (sid,)).fetchall()
        parts = {}
        for mid, data in con.execute("select message_id, data from session_part where session_id = ? "
                                     "order by message_id, ordinal", (sid,)):
            parts.setdefault(mid, []).append(data)
    except sqlite3.Error:
        return None
    for mid, kind, data in msgs:
        msg = _json(data)
        if msg is None:
            continue
        if kind == "compaction":
            if msg.get("status") == "completed":
                compactions += 1
                if msg.get("reason") == "auto" and now is not None:
                    compacted_at = ((provider, model), now)
                baseline, after_compaction = None, True
            continue
        if kind != "assistant":
            continue
        ctx = _usage(msg)
        if ctx > 0:
            now, rows = ctx, rows + 1
            ref = msg.get("model") if isinstance(msg.get("model"), dict) else {}
            if isinstance(ref.get("id"), str):
                model = ref["id"]
                provider = ref.get("providerID") if isinstance(ref.get("providerID"), str) else None
            if baseline is None:
                baseline = ctx
        for pdata in parts.get(mid, ()):
            part = _json(pdata)
            stage = stage_committed(part) if part else None
            if stage is not None and now is not None and baseline is not None:
                stage_costs.append({"stage": stage, "cost": now - baseline, "from": baseline,
                                    "at": now, "after_compaction": after_compaction})
                baseline, after_compaction = now, False
    return {"now": now, "model": model, "provider": provider, "rows": rows,
            "stage_costs": stage_costs, "compactions": compactions,
            "compacted_at": compacted_at}


# OpenCode renumbers the catalog's key as its format version moves (v7 on 2.5.1, v9 on
# 2.6.4; the rows hold the same shape). A key pinned to one number read nothing after the
# next release, and every verdict was `unknown`, so the rows are matched by pattern.
CATALOG_KEY_LIKE = "models-dev:v%:catalog"
CATALOG_KEY_RE = re.compile(r"^models-dev:v(\d+):catalog$")


def _positive(v):
    try:
        v = int(v)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if v > 0 else None


def config_window(path, provider, model):
    """(context, input) of `provider.<provider>.models.<model>.limit` in an opencode.json
    (`providers` in version 2's shape); None for a number it does not have."""
    data = read_config(path)
    for key in ("providers", "provider"):
        try:
            limit = data[key][provider]["models"][model]["limit"]
            return _positive(limit.get("context")), _positive(limit.get("input"))
        except (KeyError, TypeError, AttributeError):
            continue
    return None, None


def read_config(path):
    """An opencode.json or .jsonc as a dict, comments and trailing commas allowed as
    OpenCode allows them; {} when it cannot be read."""
    try:
        with open(path, encoding="utf-8-sig") as fh:
            text = fh.read()
        string = r'("(?:\\.|[^"\\])*")'
        text = re.sub(string + r"|//[^\n]*|/\*.*?\*/", lambda m: m.group(1) or " ", text, flags=re.S)
        data = json.loads(re.sub(string + r"|,(?=\s*[}\]])", lambda m: m.group(1) or "", text))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def config_files(folder, env, home):
    """Every config file OpenCode may read for a session in `folder`, the one that wins first."""
    names = ("opencode.jsonc", "opencode.json")
    ups = []
    while folder:
        ups.append(folder)
        folder = os.path.dirname(folder) if os.path.dirname(folder) != folder else None
    mine = env.get("OPENCODE_CONFIG_DIR") or os.path.join(
        env.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "opencode")
    files = [env["OPENCODE_CONFIG"]] if env.get("OPENCODE_CONFIG") else []
    for where in [os.path.join(d, ".opencode") for d in ups] + ups + [mine]:
        files += [os.path.join(where, n) for n in names]
    return files


def compaction_setting(paths, key):
    """The first `compaction.<key>` that is set, or None."""
    for path in paths:
        part = read_config(path).get("compaction")
        if isinstance(part, dict) and part.get(key) is not None:
            return part[key]
    return None


def compacts_at(size, buffer):
    """The tokens at which OpenCode 2.6.4 compacts a model of `size`, as it computes them."""
    keep = None
    if isinstance(buffer, str):
        m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*%\s*", buffer)
        keep = int(size * min(float(m.group(1)), 100) / 100 + 0.5) if m else None
    elif isinstance(buffer, (int, float)) and not isinstance(buffer, bool) \
            and 0 <= buffer < size:
        keep = int(buffer)
    if keep is not None and keep < size:
        return size - keep, "config"
    return size - max(int(size * 0.15), 16000 if size >= 32000 else 0), "model-default"


def _catalog_row_window(value, provider, model):
    """(context, input) for provider/model in one catalog row's value; None for a missing one."""
    try:
        base = json.loads(gzip.decompress(base64.b64decode(json.loads(value)["base"])))
        for entry in base:
            if (entry.get("info") or {}).get("id") != provider:
                continue
            for m in entry.get("models") or []:
                if m.get("id") == model:
                    limit = m.get("limit") or {}
                    return _positive(limit.get("context")), _positive(limit.get("input"))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, EOFError):
        return None, None
    return None, None


def catalog_window(con, provider, model):
    """(context, input) for provider/model in the store's model catalog, or (None, None).

    Every `models-dev:v<N>:catalog` row is tried, highest N first: the running OpenCode
    writes the highest, and a row an older version left behind still answers for a model
    the newer one does not list. A row that does not parse is skipped, not fatal."""
    try:
        rows = con.execute("select key, value from kv where key like ?", (CATALOG_KEY_LIKE,)).fetchall()
    except sqlite3.Error:
        return None, None
    versioned = []
    for key, value in rows:
        m = CATALOG_KEY_RE.match(key) if isinstance(key, str) else None
        if m:
            versioned.append((int(m.group(1)), value))
    for _, value in sorted(versioned, key=lambda kv: kv[0], reverse=True):
        found = _catalog_row_window(value, provider, model)
        if found[0] is not None:
            return found
    return None, None


def session_dir(con, sid):
    try:
        row = con.execute("select directory from session_v2 where id = ?", (sid,)).fetchone()
    except sqlite3.Error:
        return None
    return row[0] if row and isinstance(row[0], str) else None


def state_plan(cwd):
    """The plan the run state names, for --plan's default: the nearest directory at or
    above cwd holding .claude/plan-progress.json (plan-progress.py's rule); a relative
    path is taken from that directory. None when there is none or it names no plan."""
    try:
        start = os.path.realpath(cwd)
    except (OSError, ValueError):
        return None
    d = start
    while True:
        path = os.path.join(d, ".claude", "plan-progress.json")
        if os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    plan = json.load(fh).get("plan")
            except (OSError, ValueError, AttributeError):
                return None
            if not isinstance(plan, str) or not plan:
                return None
            return plan if os.path.isabs(plan) else os.path.join(d, plan)
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def state_root(cwd):
    """The nearest directory at or above cwd holding .claude/plan-progress.json, or None."""
    try:
        d = os.path.realpath(cwd)
    except (OSError, ValueError):
        return None
    while True:
        if os.path.isfile(os.path.join(d, ".claude", "plan-progress.json")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            return None
        d = parent


def request_root(cwd):
    """The handoff root a rollover request lives under: the git top level — the same
    `<repo root>` session-handoff.md writes envelopes under — else the state root, else
    cwd. The core's rule without its displayed-run pin: OpenCode has no planning mod to
    pin a run, so the state root is the nearest .claude/plan-progress.json."""
    try:
        r = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
                           capture_output=True, text=True, timeout=30)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return state_root(cwd) or cwd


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


def model_window(path, provider, model):
    """(context, input) for provider/model in the models cache, or (None, None)."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        limit = data[provider]["models"][model]["limit"]
        return _positive(limit["context"]), _positive(limit.get("input"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None, None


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
    nums = (f"now={result['now']} of limit={result['limit']} ({result['limit_source']}; "
            f"window {result['window']}, {result['window_source']}) is {pct}%")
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



def build(args, env, cwd, home):
    res = {"now": None, "window": None, "window_source": None,
           "limit": None, "limit_source": None, "pct": None,
           "stage_costs": [], "last_stage_cost": None, "projected_pct": None,
           "model": None, "transcript": None, "session": None, "compactions": None,
           "disjoint": None, "_sub_plan_boundary": args.sub_plan_boundary,
           "_requested": owner_requested(env, cwd),
           "_other_root": None, "_other_root_why": None,
           "_closeout_owed": closeout_owed(args, cwd)}
    if not res["_closeout_owed"]:
        res["_other_root"], res["_other_root_why"] = other_root(args, env, cwd)
    db = args.transcript or default_db(env, home)
    res["transcript"] = db
    if not os.path.isfile(db):
        res["_unknown"] = f"no OpenCode store at {db}"
        return res
    con, why = _connect(db)
    if con is None:
        res["_unknown"] = why
        return res
    folder, cat = None, (None, None)
    try:
        sid, why = locate_session(con, args.session, cwd)
        res["session"] = sid
        if sid is None:
            res["_unknown"] = why
            return res
        m = measure(con, sid)
        if m is not None and m["now"] is not None:
            folder = session_dir(con, sid)
            cat = catalog_window(con, m["provider"], m["model"])
    except sqlite3.Error as e:
        res["_unknown"] = f"store {db} cannot be read: {e}"
        return res
    finally:
        con.close()
    if m is None:
        res["_unknown"] = f"store {db} cannot be read"
        return res
    if m["now"] is None:
        res["_unknown"] = f"session {sid} has no assistant message with usage"
        return res
    res["now"] = m["now"]
    res["model"] = f"{m['provider']}/{m['model']}" if m["provider"] else m["model"]
    res["stage_costs"], res["compactions"] = m["stage_costs"], m["compactions"]
    if m["stage_costs"]:
        res["last_stage_cost"] = m["stage_costs"][-1]["cost"]
    models = args.models or default_models(env, home)
    configs = config_files(folder, env, home)
    window = source = None
    # OpenCode merges a model's `limit` key by key, so an input limit may come from elsewhere.
    limits = [config_window(path, m["provider"], m["model"]) for path in configs]
    if args.window:
        window, source = args.window, f"session {sid}, --window"
    for path, (context, _) in zip(configs, limits):
        if window is None:
            window = context
            source = f"session {sid}, {res['model']} limit.context in {path}"
    if window is None and cat[0] is not None:
        window, source = cat[0], f"session {sid}, {res['model']} limit.context in {db} catalog"
    cached = model_window(models, m["provider"], m["model"])
    if window is None:
        window = cached[0]
        source = f"session {sid}, {res['model']} limit.context in {models}"
    res["window_source"] = source
    most = next((most for _, most in limits + [cat, cached] if most is not None), None)
    seen = m["compacted_at"]
    limit, res["limit_source"] = resolve_limit(
        args.limit, window, most, seen[1] if seen and seen[0] == (m["provider"], m["model"]) else None,
        compaction_setting(configs, "auto"),
        next((b for b in (compaction_setting(configs, k) for k in ("buffer", "reserved")) if b is not None), None))
    if limit is None:
        res["_unknown"] = (f"session {sid}: {res['model']} has no limit.context in "
                           f"any opencode.json, the store's catalog or {models}, "
                           f"and no --window or --limit was given; now={m['now']}")
        return res
    res["window"], res["limit"] = window, limit
    res["pct"] = round(m["now"] / limit * 100, 1)
    if res["last_stage_cost"] is not None:
        res["projected_pct"] = round(res["pct"] + res["last_stage_cost"] / limit * 100, 1)
    plan = args.plan or state_plan(cwd)
    if plan:
        done = [c["stage"] for c in m["stage_costs"]]
        nxt = args.next_stage or (done[-1] + 1 if done else None)
        if nxt is None:
            res["disjoint"], res["_disjoint_why"] = "unknown", "no stage committed green yet"
        else:
            res["disjoint"], res["_disjoint_why"] = disjointness(plan, nxt, done)
    return res


def resolve_limit(limit_arg, window, most=None, observed=None, auto=None, buffer=None):
    """Return (limit, limit_source): the tokens at which this host compacts, which every
    percentage is taken of. `most` is the model's `limit.input`; `observed` the context at
    this session's latest automatic compaction; `auto` and `buffer` the config's settings."""
    if limit_arg:
        return limit_arg, "flag"
    if not window:
        return None, None
    if auto is False:
        return window, "no-auto-compaction"
    limit, source = compacts_at(min(window, most or window), buffer)
    if observed and 0.8 * limit <= observed <= min(window, 1.1 * limit):
        return observed, "observed"
    return limit, source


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
    ap.add_argument("--session", help="OpenCode session id (default: newest top-level for cwd)")
    ap.add_argument("--transcript", help="opencode.db path (default: the XDG data dir's)")
    ap.add_argument("--models", help="models.json path (default: the XDG cache dir's)")
    ap.add_argument("--window", type=positive_int, help="context window in tokens (wins)")
    ap.add_argument("--limit", type=positive_int,
                    help="tokens at which this host compacts, which the percentages are "
                         "taken of (wins; default: read from the session, "
                         "the config, or the model's default)")
    ap.add_argument("--format", choices=("text", "json"), default="text")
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
