#!/usr/bin/env python3
"""Fixture suite for the OpenCode fork of context-usage.py — run directly:
    python3 hosts/opencode/tests/test-opencode-context-usage.py

The fork reads OpenCode 2's session store: `session_v2` (sessions), `session_message`
(each message's JSON in `data`, its kind in `type`) and `session_part` (each tool call's
JSON). Asserted on synthetic stores built here (no real store enters
the repo):
  - with no --session, the newest top-level session whose directory is the cwd is read;
    a subagent's session (parent_id set) in the same folder never is, however new;
    --session wins;
  - `now` is the last assistant message with token usage: input + cache.read +
    cache.write; a message with no tokens (an error) is skipped;
  - a finished `shell` part whose command commits `Stage N green` marks a stage
    boundary; one still running, or failed, does not; a completed compaction resets
    the baseline;
  - `limit` is the point where OpenCode compacts: --limit, a compaction this session had,
    the config's `compaction` settings, or OpenCode's own default; percentages are of it,
    and a first stage above 80% of it hands off;
  - a store holding only the version 1 tables answers `unknown`, and says why.

Stdlib only.
"""
import atexit
import base64
import gzip
import importlib.util
import json
import os
import pathlib
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile

# What this suite makes, and what the programs it starts leave in the temporary folder,
# goes in one folder that is removed at exit.
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp()
atexit.register(shutil.rmtree, tempfile.tempdir, ignore_errors=True)

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
SCRIPT = os.path.join(REPO, "hosts", "opencode", "overrides", "skills", "executing-plans",
                      "scripts", "context-usage.py")

FAILURES = []


def check(cond, msg):
    print(f"  {'ok' if cond else 'FAIL'}: {msg}")
    if not cond:
        FAILURES.append(msg)


V2 = """
create table session_v2 (id text primary key, parent_id text, directory text, time_created integer,
                         time_updated integer);
create table session_message (id text primary key, session_id text, type text, seq integer,
                              time_created integer, time_updated integer, data text);
create table session_part (message_id text, session_id text, ordinal integer, type text,
                           call_id text, time_created integer, time_updated integer, data text);
"""
V1 = """
create table session (id text primary key, parent_id text, directory text, time_updated integer);
create table message (id text primary key, session_id text, time_created integer, data text);
create table part (id text primary key, message_id text, session_id text, time_created integer, data text);
"""

MODEL = {"id": "kimi-k3", "providerID": "ollama-cloud"}


def assistant(inp, read=0, write=0, tokens=True):
    d = {"agent": "build", "model": MODEL, "content": [], "time": {"created": 1}}
    if tokens:
        d["tokens"] = {"input": inp, "output": 10, "reasoning": 0, "cache": {"read": read, "write": write}}
    else:
        d["error"] = {"type": "unknown", "message": "failed"}
    return d


def shell(command, status="completed"):
    return {"type": "tool", "id": "call", "name": "shell", "executed": status == "completed",
            "state": {"status": status, "input": {"command": command}}}


class Store:
    def __init__(self, path, schema=V2):
        self.con = sqlite3.connect(path)
        self.con.executescript(schema)
        self.t = 0

    def session(self, sid, directory, parent=None, updated=None):
        self.t += 1
        self.con.execute("insert into session_v2 values (?, ?, ?, ?, ?)",
                         (sid, parent, directory, self.t, updated if updated is not None else self.t))

    def message(self, sid, kind, data, parts=()):
        self.t += 1
        mid = f"msg_{self.t}"
        self.con.execute("insert into session_message values (?, ?, ?, ?, ?, ?, ?)",
                         (mid, sid, kind, self.t, self.t, self.t, json.dumps(data)))
        for i, p in enumerate(parts):
            self.con.execute("insert into session_part values (?, ?, ?, ?, ?, ?, ?, ?)",
                             (mid, sid, i, p.get("type", "tool"), "call", self.t, self.t, json.dumps(p)))
        return mid

    def catalog(self, provider, model, context, version=7, raw=None):
        """OpenCode 2's model catalog: the `kv` row `models-dev:v<version>:catalog` (v7 on
        2.5.1, v9 on 2.6.4), whose `base` is base64 of gzipped JSON, a list of providers
        each with a models list. `raw` stores that text as the row's value instead."""
        base = [{"info": {"id": "other"}, "models": [{"id": model, "limit": {"context": 5}}]},
                {"info": {"id": provider}, "models": [{"id": model, "limit": {"context": context,
                                                                               "output": 1}}]}]
        value = {"updatedAt": 1, "version": "2.5.1",
                 "base": base64.b64encode(gzip.compress(json.dumps(base).encode())).decode()}
        self.con.execute("create table if not exists kv (key text primary key, value text, "
                         "time_created integer, time_updated integer)")
        self.con.execute("insert into kv values (?, ?, 1, 1)",
                         (f"models-dev:v{version}:catalog", json.dumps(value) if raw is None else raw))

    def close(self):
        self.con.commit()
        self.con.close()


def shipped_scripts(tmp):
    """The fork in the folder it ships in: the built package's scripts, with this source's
    context-usage.py over the built one, so the writer it imports sits beside it."""
    package = os.path.join(REPO, "packages", "opencode")
    folder = os.path.join(tmp, "package", "skills", "executing-plans", "scripts")
    skip = shutil.ignore_patterns("__pycache__")
    shutil.copytree(os.path.join(package, "skills", "executing-plans", "scripts"), folder,
                    ignore=skip)
    # handoff_destination.py loads the package's lib/plan_parser.py, three folders up.
    shutil.copytree(os.path.join(package, "lib"), os.path.join(tmp, "package", "lib"), ignore=skip)
    shutil.copy(SCRIPT, os.path.join(folder, "context-usage.py"))
    return os.path.join(folder, "context-usage.py")


SHIPPED = None
SUPERVISOR_VARS = ("PLANNING_SUPERVISOR_ID_CMD", "PLANNING_HANDOFF_VERSIONS",
                   "PLANNING_MANAGED_SESSION_ID", "PLANNING_HANDOFF_ROOT")


def run(db, cwd, *args, **extra):
    env = {k: v for k, v in os.environ.items()
           if k not in ("OPENCODE_CONFIG", "OPENCODE_CONFIG_DIR", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", *SUPERVISOR_VARS)}
    env["HOME"] = cwd
    env.update(extra)
    r = subprocess.run([sys.executable, SHIPPED or SCRIPT, "--transcript", db, "--format",
                        "json", *args],
                       cwd=cwd, env=env, capture_output=True, text=True)
    try:
        return r.returncode, json.loads(r.stdout)
    except ValueError:
        return r.returncode, {"_raw": r.stdout + r.stderr}


def limits(tmp, work):
    """Where OpenCode compacts, and what the verdict makes of it."""
    window, n = 1048576, [0]

    def at(now=1000, config=None, cost=None, compacted=None, reason="auto", name="opencode.json",
           where=None, size=window, model=MODEL, args=(), **env):
        n[0] += 1
        folder = os.path.join(work, f"limit{n[0]}", "app")
        os.makedirs(folder)
        if config is not None:
            put = os.path.join(folder, where or ".")
            os.makedirs(put, exist_ok=True)
            with open(os.path.join(put, name), "w", encoding="utf-8") as fh:
                fh.write(config if isinstance(config, str) else json.dumps(config))
        db = os.path.join(tmp, f"limit{n[0]}.db")
        s = Store(db)
        s.session("ses_1", folder)
        if compacted:
            s.message("ses_1", "assistant", dict(assistant(compacted), model=model))
            s.message("ses_1", "compaction", {"status": "completed", "reason": reason, "summary": "s"})
        s.message("ses_1", "assistant", assistant(max(now - (cost or 0), 1)))
        if cost:
            s.message("ses_1", "assistant", assistant(now), [shell('git commit -m "Stage 1 green"')])
        s.close()
        _, out = run(db, folder, "--window", str(size), *args, **env)
        return out

    def limit(want, source, msg, **kw):
        out = at(**kw)
        got = (out.get("limit"), out.get("limit_source"))
        check(got == (want, source), f"{msg}: {want}, {source} (got {got}, {out.get('reason', out)})")

    print("the limit is where OpenCode compacts")
    limit(891290, "model-default", "no setting: 15% under the window")
    limit(24000, "model-default", "a small window keeps 16,000", size=40000)
    limit(8500, "model-default", "under 32,000 only the 15%", size=10000)
    limit(838861, "config", "buffer as a share", config={"compaction": {"buffer": "20%"}})
    limit(948576, "config", "buffer as a count", config={"compaction": {"buffer": 100000}})
    limit(948576, "config", "its older name", config={"compaction": {"reserved": 100000}})
    limit(891290, "model-default", "a buffer past the window is not applied",
          config={"compaction": {"buffer": 2000000}})
    limit(window, "no-auto-compaction", "automatic compaction off", config={"compaction": {"auto": False}})
    limit(948576, "config", "comments and a trailing comma are read", name="opencode.jsonc",
          config='{ // mine, "x"\n "u": "http://a//b", "compaction": { "buffer": 100000, /* n */ }, }')
    limit(948576, "config", "a .opencode folder's", where=".opencode", config={"compaction": {"buffer": 100000}})
    limit(948576, "config", "a folder above", where="..", config={"compaction": {"buffer": 100000}})
    limit(889000, "observed", "this session's own compaction wins", compacted=889000,
          config={"compaction": {"buffer": "20%"}})
    limit(524288, "config", "but not over a buffer set lower since", compacted=889000,
          config={"compaction": {"buffer": "50%"}})
    limit(window, "no-auto-compaction", "nor over automatic compaction turned off since", compacted=889000,
          config={"compaction": {"auto": False}})
    limit(948576, "config", "a config saved with a byte order mark is read",
          config='\ufeff{"compaction": {"buffer": 100000}}')
    limit(891290, "model-default", "an endless buffer is not applied", config='{"compaction": {"buffer": 1e999}}')
    limit(200000, "config", "a model's input limit counts beside --window",
          config={"provider": {"ollama-cloud": {"models": {"kimi-k3": {"limit": {"input": 300000}}}}},
                  "compaction": {"buffer": 100000}})
    limit(891290, "model-default", "a compaction the user asked for says nothing", compacted=889000, reason="manual")
    limit(891290, "model-default", "nor one far under the point (an idle one)", compacted=210000)
    limit(891290, "model-default", "nor one on another model", compacted=889000,
          model={"id": "other", "providerID": "ollama-cloud"})
    limit(500, "flag", "--limit wins over all", compacted=889000, args=("--limit", "500"))

    two = os.path.join(tmp, "user")
    os.makedirs(two)
    with open(os.path.join(two, "opencode.json"), "w", encoding="utf-8") as fh:
        json.dump({"compaction": {"auto": False, "buffer": 5000}}, fh)
    limit(window, "no-auto-compaction", "settings are merged one by one: the user's `auto`",
          config={"compaction": {"buffer": 100000}}, OPENCODE_CONFIG_DIR=two)
    limit(948576, "config", "the project's buffer wins over the user's",
          config={"compaction": {"auto": True, "buffer": 100000}}, OPENCODE_CONFIG_DIR=two)
    extra = os.path.join(two, "extra.json")
    with open(extra, "w", encoding="utf-8") as fh:
        json.dump({"compaction": {"buffer": 5000}}, fh)
    limit(1043576, "config", "$OPENCODE_CONFIG wins over the project's",
          config={"compaction": {"buffer": 100000}}, OPENCODE_CONFIG=extra)

    model = {"provider": {"ollama-cloud": {"models": {"kimi-k3": {"limit": {"context": 400000, "input": 272000}}}}}}
    n[0] += 1
    folder = os.path.join(work, f"limit{n[0]}")
    os.makedirs(folder)
    with open(os.path.join(folder, "opencode.json"), "w", encoding="utf-8") as fh:
        json.dump(model, fh)
    db = os.path.join(tmp, "input.db")
    s = Store(db)
    s.session("ses_1", folder)
    s.message("ses_1", "assistant", assistant(1000))
    s.close()
    _, out = run(db, folder)
    check((out.get("window"), out.get("limit")) == (400000, 231200),
          f"a model that takes less input than its context compacts by that (got {out.get('window')}, {out.get('limit')})")

    print("the two numbers: above 60% hands off, and a next stage must fit under 90%")
    out = at(now=650000, cost=1000)
    check(out.get("verdict") == "handoff" and out.get("pct") == 72.9 and "> 60%" in out.get("reason", ""),
          f"650,000 is 72.9% of the limit, handoff (got {out.get('pct')}, {out.get('verdict')}: {out.get('reason')})")
    out = at(now=342286, cost=150000)
    check(out.get("verdict") == "continue", f"342,286 with a 150,000 stage continues (got {out.get('reason')})")
    out = at(now=500000, cost=350000)
    check(out.get("verdict") == "handoff" and "> 90%" in out.get("reason", ""),
          f"500,000 with a 350,000 stage does not fit (got {out.get('reason')})")


def main():
    global SHIPPED
    tmp = tempfile.mkdtemp(prefix="oc-ctx-")
    SHIPPED = shipped_scripts(tmp)
    work = os.path.realpath(os.path.join(tmp, "work"))
    other = os.path.join(tmp, "other")
    os.makedirs(work)
    os.makedirs(other)

    print("the session read: newest top-level of the folder; a subagent's never; --session wins")
    db = os.path.join(tmp, "a.db")
    s = Store(db)
    s.session("ses_old", work, updated=10)
    s.message("ses_old", "assistant", assistant(100))
    s.session("ses_new", work, updated=20)
    s.message("ses_new", "user", {"text": "go", "time": {"created": 1}})
    s.message("ses_new", "assistant", assistant(200, read=50, write=5))
    s.session("ses_child", work, parent="ses_new", updated=99)
    s.message("ses_child", "assistant", assistant(9999))
    s.session("ses_elsewhere", other, updated=50)
    s.message("ses_elsewhere", "assistant", assistant(7777))
    s.close()
    rc, out = run(db, work, "--window", "1000")
    check(rc == 0, "exit 0")
    check(out.get("session") == "ses_new", f"the newest top-level session of the folder (got {out.get('session')})")
    check(out.get("now") == 255, f"now = input + cache.read + cache.write = 255 (got {out.get('now')})")
    check(out.get("verdict") == "continue" and out.get("pct") == 30.0, f"pct 30.0 of the 850 limit, continue (got {out.get('pct')}, {out.get('verdict')})")
    rc, out = run(db, work, "--window", "1000", "--session", "ses_old")
    check(out.get("session") == "ses_old" and out.get("now") == 100, "--session wins")

    limits(tmp, work)

    print("--limit wins; a first stage hands off above 80% of it")
    rc, out = run(db, work, "--window", "1000")
    check(out.get("limit") == 850 and out.get("limit_source") == "model-default"
          and out.get("verdict") == "continue", f"no --limit: 15% under the window (got {out.get('limit')}, {out.get('limit_source')})")
    rc, out = run(db, work, "--window", "1000", "--limit", "340")
    check(out.get("pct") == 75.0 and out.get("limit_source") == "flag" and out.get("window") == 1000
          and out.get("verdict") == "continue", f"--limit moves pct: 255 of 340 is 75% (got {out.get('pct')}, {out.get('verdict')})")
    rc, out = run(db, work, "--window", "1000", "--limit", "300")
    check(out.get("pct") == 85.0 and out.get("verdict") == "handoff"
          and "rule first stage ceiling" in out.get("reason", ""), f"a first stage at 85% hands off (got {out.get('verdict')}: {out.get('reason')})")

    costed = os.path.join(tmp, "costed.db")
    s = Store(costed)
    s.session("ses_1", work)
    s.message("ses_1", "assistant", assistant(100))
    s.message("ses_1", "assistant", assistant(150), [shell('git commit -m "Stage 1 green"')])
    s.message("ses_1", "assistant", assistant(160))
    s.close()
    rc, out = run(costed, work, "--window", "1000", "--limit", "400")
    check(out.get("last_stage_cost") == 50 and out.get("projected_pct") == 52.5
          and out.get("verdict") == "continue",
          f"the projection is of the limit too: 40% + 50 of 400 is 52.5% (got {out.get('last_stage_cost')}, "
          f"{out.get('projected_pct')}, {out.get('verdict')})")
    # The two numbers: HANDOFF_PCT rules the context now, FIT_PCT now plus the next stage.
    spec = importlib.util.spec_from_file_location("cu", SHIPPED)
    cu_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(cu_mod)
    base = {"now": 40, "window": 100, "window_source": "w", "limit": 100, "limit_source": "flag",
            "pct": 40.0, "projected_pct": 70.0, "last_stage_cost": 30}
    cu_mod.HANDOFF_PCT, cu_mod.FIT_PCT = 50.0, 90.0
    fits = cu_mod.verdict(dict(base))[0]
    cu_mod.HANDOFF_PCT = 30.0
    over = cu_mod.verdict(dict(base))[0]
    check((fits, over) == ("continue", "handoff"),
          f"the projection is held to FIT_PCT, the context to HANDOFF_PCT ({fits}, {over})")

    print("now: the last assistant message with usage; one with no tokens is skipped")
    db = os.path.join(tmp, "b.db")
    s = Store(db)
    s.session("ses_1", work)
    s.message("ses_1", "assistant", assistant(300, read=100))
    s.message("ses_1", "assistant", assistant(0, tokens=False))
    s.message("ses_1", "idle", {"outcome": "succeeded", "time": {"created": 1}})
    s.close()
    rc, out = run(db, work, "--window", "1000")
    check(out.get("now") == 400, f"the errored message is skipped (now {out.get('now')})")
    check(out.get("model") == "ollama-cloud/kimi-k3", f"the model is provider/id (got {out.get('model')})")

    print("the window comes from the models cache for that provider/model")
    models = os.path.join(tmp, "models.json")
    with open(models, "w") as fh:
        json.dump({"ollama-cloud": {"models": {"kimi-k3": {"limit": {"context": 800}}}}}, fh)
    rc, out = run(db, work, "--models", models)
    check(out.get("window") == 800 and out.get("verdict") == "continue" and out.get("pct") == 58.8,
          f"window 800 from the cache, pct 58.8 (got {out.get('window')}, {out.get('pct')})")

    print("OpenCode 2.5.1 writes no models cache: the window comes from the store's catalog")
    db = os.path.join(tmp, "cat.db")
    s = Store(db)
    s.session("ses_1", work)
    s.message("ses_1", "assistant", assistant(300, read=100))
    s.catalog("ollama-cloud", "kimi-k3", 1000)
    s.close()
    rc, out = run(db, work)
    check(out.get("window") == 1000 and out.get("pct") == 47.1 and out.get("verdict") == "continue",
          f"window 1000 from the catalog, pct 47.1 (got {out.get('window')}, {out.get('pct')}, {out.get('reason')})")
    check("catalog" in str(out.get("window_source")), f"the source names the catalog ({out.get('window_source')})")

    print("OpenCode 2.6.4 keeps the catalog under v9: the window is still read")
    db9 = os.path.join(tmp, "cat9.db")
    s = Store(db9)
    s.session("ses_1", work)
    s.message("ses_1", "assistant", assistant(300, read=100))
    s.catalog("ollama-cloud", "kimi-k3", 2000, version=9)
    s.con.execute("insert into kv values (?, ?, 1, 1)", ("models-dev:v9:catalog:meta", "{}"))
    s.close()
    rc, out = run(db9, work)
    check(out.get("window") == 2000 and out.get("pct") == 23.5 and out.get("verdict") == "continue",
          f"window 2000 from the v9 catalog, pct 23.5 (got {out.get('window')}, {out.get('pct')}, {out.get('reason')})")

    print("two catalog rows: the highest version answers, and an older one fills a gap")
    db79 = os.path.join(tmp, "cat79.db")
    s = Store(db79)
    s.session("ses_1", work)
    s.message("ses_1", "assistant", assistant(300, read=100))
    s.catalog("ollama-cloud", "kimi-k3", 1000, version=7)
    s.catalog("ollama-cloud", "kimi-k3", 4000, version=10)
    s.close()
    rc, out = run(db79, work)
    check(out.get("window") == 4000, f"v10 wins over v7, by number not by text order (got {out.get('window')})")
    dbgap = os.path.join(tmp, "catgap.db")
    s = Store(dbgap)
    s.session("ses_1", work)
    s.message("ses_1", "assistant", assistant(300, read=100))
    s.catalog("ollama-cloud", "kimi-k3", 1000, version=7)
    s.catalog("ollama-cloud", "another-model", 4000, version=9)
    s.catalog("ollama-cloud", "kimi-k3", 5, version=11, raw="not json")
    s.close()
    rc, out = run(dbgap, work)
    check(out.get("window") == 1000,
          f"a row that does not parse and one without the model are passed over (got {out.get('window')}, {out.get('reason')})")

    print("a limit.context the user sets in opencode.json wins, as OpenCode applies it")
    cfg = os.path.join(work, ".config", "opencode")
    os.makedirs(cfg)
    with open(os.path.join(cfg, "opencode.json"), "w") as fh:
        json.dump({"provider": {"ollama-cloud": {"models": {"kimi-k3": {"limit": {"context": 800}}}}}}, fh)
    rc, out = run(db, work)
    check(out.get("window") == 800 and out.get("pct") == 58.8,
          f"the user's config: window 800 (got {out.get('window')}, {out.get('window_source')})")
    with open(os.path.join(work, "opencode.json"), "w") as fh:
        json.dump({"provider": {"ollama-cloud": {"models": {"kimi-k3": {"limit": {"context": 500}}}}}}, fh)
    rc, out = run(db, work)
    check(out.get("window") == 500, f"the project's opencode.json wins over the user's (got {out.get('window')})")
    rc, out = run(db, work, "--window", "2000")
    check(out.get("window") == 2000, f"--window still wins (got {out.get('window')})")
    os.remove(os.path.join(work, "opencode.json"))
    with open(os.path.join(cfg, "opencode.json"), "w") as fh:
        fh.write("{ not json")
    rc, out = run(db, work)
    check(out.get("window") == 1000, f"an unreadable config is passed over (got {out.get('window')})")
    os.remove(os.path.join(cfg, "opencode.json"))

    print("a finished shell part committing `Stage N green` marks a boundary; others do not")
    db = os.path.join(tmp, "c.db")
    s = Store(db)
    s.session("ses_1", work)
    s.message("ses_1", "assistant", assistant(100))
    s.message("ses_1", "assistant", assistant(250), parts=[shell('git commit -q -m "Stage 1 green"')])
    s.message("ses_1", "assistant", assistant(300), parts=[shell('git commit -m "Stage 2 green"', status="running")])
    s.message("ses_1", "assistant", assistant(320), parts=[shell('git commit -m "Stage 2 green"', status="error")])
    s.message("ses_1", "assistant", assistant(330), parts=[shell('git log --grep "Stage 2 green"')])
    s.message("ses_1", "compaction", {"status": "completed", "reason": "auto", "summary": "s",
                                      "tokens": {"input": 999, "output": 1, "reasoning": 0, "cache": {"read": 0, "write": 0}},
                                      "time": {"created": 1}})
    s.message("ses_1", "assistant", assistant(50))
    s.message("ses_1", "assistant", assistant(90), parts=[shell('git add -A && git commit -m "Stage 2 green"')])
    s.close()
    rc, out = run(db, work, "--window", "1000")
    costs = out.get("stage_costs") or []
    check([c.get("stage") for c in costs] == [1, 2], f"stages 1 and 2 are boundaries, once each (got {costs})")
    check(costs[:1] and costs[0].get("cost") == 150, f"Stage 1 cost 250 - 100 = 150 (got {costs[:1]})")
    check(len(costs) > 1 and costs[1].get("cost") == 40 and costs[1].get("after_compaction") is True,
          f"Stage 2 cost 90 - 50 = 40, after the compaction (got {costs[1:]})")
    check(out.get("compactions") == 1, f"one compaction (got {out.get('compactions')})")
    check(out.get("now") == 90, f"a compaction's own tokens are never now (got {out.get('now')})")

    print("dead weight with no --plan: the run state names the plan, found at or above the folder")
    plan = os.path.join(REPO, "core", "skills", "executing-plans", "tests", "fixtures",
                        "context-usage", "plan.md")
    db = os.path.join(tmp, "dw.db")
    s = Store(db)
    s.session("ses_1", work)
    s.message("ses_1", "assistant", assistant(100))
    s.message("ses_1", "assistant", assistant(120), parts=[shell('git commit -m "Stage 1 green"')])
    s.message("ses_1", "assistant", assistant(300))
    s.close()
    rc, out = run(db, work, "--window", "1000")
    check(out.get("disjoint") is None, f"no run state: disjoint null (got {out.get('disjoint')})")
    os.makedirs(os.path.join(work, ".claude"))
    state = os.path.join(work, ".claude", "plan-progress.json")
    with open(state, "w") as fh:
        json.dump({"plan": plan}, fh)
    rc, out = run(db, work, "--window", "1000", "--next-stage", "3")
    check(out.get("disjoint") is True and out.get("verdict") == "handoff",
          f"the run state's plan: Stage 3 disjoint, pct 30 > 25, handoff "
          f"(got {out.get('disjoint')}, {out.get('reason')})")
    with open(state, "w") as fh:
        fh.write("{ not json")
    rc, out = run(db, work, "--window", "1000")
    check(rc == 0 and out.get("disjoint") is None, f"an unreadable run state: disjoint null, exit 0 (rc={rc})")
    os.remove(state)
    os.rmdir(os.path.join(work, ".claude"))

    print("a store with only the version 1 tables is unknown, and says why")
    db = os.path.join(tmp, "v1.db")
    con = sqlite3.connect(db)
    con.executescript(V1)
    con.execute("insert into session values ('ses_v1', null, ?, 1)", (work,))
    con.execute("insert into message values ('m', 'ses_v1', 1, ?)",
                (json.dumps({"role": "assistant", "tokens": {"input": 5, "cache": {"read": 0, "write": 0}}}),))
    con.commit()
    con.close()
    rc, out = run(db, work, "--window", "1000")
    check(rc == 0 and out.get("verdict") == "unknown", f"verdict unknown, exit 0 (got {rc}, {out.get('verdict')})")
    check("session_v2" in str(out.get("reason")) and "version 1" in str(out.get("reason")),
          f"the reason names the missing version 2 tables (got {out.get('reason')!r})")

    print("no session for this folder is unknown")
    os.makedirs(other + "-none")
    rc, out = run(os.path.join(tmp, "a.db"), other + "-none", "--window", "1000")
    check(out.get("verdict") == "unknown" and "directory" in str(out.get("reason")),
          f"unknown, naming the directory (got {out.get('reason')!r})")

    print("a supervisor's request.json ends the run at the next gate (core's group 17)")
    sup_sid = "12121212-3434-5656-7878-909090909090"
    sup_cmd = shlex.join([sys.executable, "-c", f"print({sup_sid!r})"])
    req_root = os.path.realpath(os.path.join(tmp, "reqwork"))
    os.makedirs(os.path.join(req_root, ".claude", "handoffs"))
    req = os.path.join(req_root, ".claude", "handoffs", "request.json")

    def write_request(managed):
        with open(req, "w", encoding="utf-8") as fh:
            json.dump({"protocol": "planning-handoff", "version": 1,
                       "managed_session_id": managed,
                       "requested_at": "2026-10-05T10:00:00Z"}, fh)

    db = os.path.join(tmp, "req.db")
    s = Store(db)
    s.session("ses_req", req_root, updated=5)
    s.message("ses_req", "assistant", assistant(1000))
    s.close()
    empty = os.path.join(tmp, "none.db")
    write_request(sup_sid)
    rc, out = run(db, req_root, "--window", "100000", PLANNING_SUPERVISOR_ID_CMD=sup_cmd)
    check(rc == 0 and out.get("verdict") == "handoff"
          and str(out.get("reason")).startswith("rule requested: owner asked for a rollover"),
          f"a request naming this session beats the first-stage rule (red if it reads continue) "
          f"({out.get('verdict')}: {out.get('reason')})")
    rc, out = run(empty, req_root, PLANNING_SUPERVISOR_ID_CMD=sup_cmd)
    check(out.get("verdict") == "handoff" and "rule requested" in str(out.get("reason")),
          f"a request beats an unknown reading ({out.get('verdict')}: {out.get('reason')})")
    write_request("00000000-0000-0000-0000-000000000000")
    rc, out = run(db, req_root, "--window", "100000", PLANNING_SUPERVISOR_ID_CMD=sup_cmd)
    check(out.get("verdict") == "continue" and "rule requested" not in str(out.get("reason")),
          f"a request naming another session is ignored ({out.get('verdict')})")
    write_request(sup_sid)
    rc, out = run(db, req_root, "--window", "100000")
    check(out.get("verdict") == "continue",
          f"with no supervisor id command no request can name this session ({out.get('verdict')})")
    deep = os.path.join(req_root, "deep", "er")
    os.makedirs(deep)
    with open(os.path.join(req_root, ".claude", "plan-progress.json"), "w") as fh:
        fh.write("{}")
    rc, out = run(empty, deep, PLANNING_SUPERVISOR_ID_CMD=sup_cmd)
    check(out.get("verdict") == "handoff",
          f"cwd below the state root still finds the request there ({out.get('verdict')})")
    os.remove(os.path.join(req_root, ".claude", "plan-progress.json"))
    # The git top level comes first: a repo subfolder with no state file above it still
    # reads the request under the repository root.
    gitroot = os.path.realpath(os.path.join(tmp, "reqgit"))
    os.makedirs(os.path.join(gitroot, ".claude", "handoffs"))
    subprocess.run(["git", "init", "-q", gitroot], check=True)
    shutil.copy(req, os.path.join(gitroot, ".claude", "handoffs", "request.json"))
    sub = os.path.join(gitroot, "src", "pkg")
    os.makedirs(sub)
    rc, out = run(empty, sub, PLANNING_SUPERVISOR_ID_CMD=sup_cmd)
    check(out.get("verdict") == "handoff" and "rule requested" in str(out.get("reason")),
          f"cwd in a repo subfolder, no state file: the request at the git top level is read "
          f"(red if the git step is dropped) ({out.get('verdict')}: {out.get('reason')})")

    print("a next sub-plan in another repository always hands off (core's group 14b)")
    cross = os.path.join(tmp, "cross")
    roots = {n: os.path.realpath(os.path.join(cross, n)) for n in ("alder", "birch")}
    for root in roots.values():
        os.makedirs(root)
        subprocess.run(["git", "init", "-q", "-b", "feature", root], check=True)
        subprocess.run(["git", "-C", root, "-c", "user.name=t", "-c", "user.email=t@t",
                        "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false",
                        "commit", "-q", "--allow-empty", "-m", "t"], check=True)
    records = pathlib.Path(cross) / "records"
    records.mkdir()

    def cross_plans(next_root):
        (records / "m-master-plan.md").write_text(
            "# Master Plan: m\n## Sub-plans\n"
            "### Sub-plan 1: A\n- **Status:** [x]\n- **Plan:** ./one-plan.md\n"
            "- **Depends on:** none\n**Gate:**\n- [x] done\n"
            "### Sub-plan 2: B\n- **Status:** [ ]\n- **Plan:** ./two-plan.md\n"
            "- **Depends on:** Sub-plan 1\n**Gate:**\n- [ ] later\n")
        (records / "one-plan.md").write_text(
            f"# Project Plan: one\nMaster: ./m-master-plan.md\nExecution root: `{roots['alder']}`\n"
            "Execution branch: `feature`\n## Stage 1: W\n### Task 1.1: W\n- **Status:** [x]\n"
            "### Stage 1 Gate\n- [x] done\n**Completed:** 2026-10-31 — done\n")
        (records / "two-plan.md").write_text(
            f"# Project Plan: two\nMaster: ./m-master-plan.md\nExecution root: `{next_root}`\n"
            "Execution branch: `feature`\n## Stage 1: W\n### Task 1.1: W\n- **Status:** [ ]\n"
            "### Stage 1 Gate\n- [ ] later\n")
        return str(records / "one-plan.md")

    db = os.path.join(tmp, "cross.db")
    s = Store(db)
    s.session("ses_cross", roots["alder"], updated=5)
    s.message("ses_cross", "assistant", assistant(10000))
    s.close()

    def at_boundary(plan, versions="1,2", extra=("--sub-plan-boundary",)):
        env = {} if versions is None else {"PLANNING_HANDOFF_VERSIONS": versions}
        return run(db, roots["alder"], "--window", "100000", *extra, "--plan", plan, **env)

    one = cross_plans(roots["birch"])
    rc, out = at_boundary(one)
    check(out.get("pct", 100) < 25 and out.get("verdict") == "handoff"
          and "rule sub-plan boundary: the next sub-plan runs in another repository"
          in str(out.get("reason")) and roots["birch"] in str(out.get("reason")),
          f"next sub-plan in another root, under 25%, v2 reader -> handoff, core's reason "
          f"(red if the floor rule decides) ({out.get('verdict')}: {out.get('reason')})")
    rc, out = at_boundary(one, versions="1")
    check(out.get("verdict") == "continue", f"no version 2 reader -> the floor rules ({out.get('verdict')})")
    rc, out = at_boundary(one, extra=())
    check("another repository" not in str(out.get("reason")),
          f"not at a sub-plan boundary -> the rule does not fire ({out.get('reason')})")
    rc, out = at_boundary(cross_plans(roots["alder"]))
    check(out.get("verdict") == "continue", f"next sub-plan in this root -> the floor rules ({out.get('verdict')})")
    rc, out = run(db, roots["alder"], "--window", "100000", "--sub-plan-boundary",
                  PLANNING_HANDOFF_VERSIONS="1,2")
    check(out.get("verdict") == "continue" and "was not checked (no --plan)" in str(out.get("reason")),
          f"a v2 reader at a boundary with no --plan says the repository was not checked "
          f"({out.get('reason')})")

    print("no sub-plan left: the master's close-out is owed (core's group 14c)")
    one = cross_plans(roots["alder"])
    rc, out = run(db, roots["alder"], "--window", "20000", "--sub-plan-boundary", "--plan", one)
    check(out.get("verdict") == "handoff", f"a sub-plan is left, over the floor -> handoff ({out.get('reason')})")
    for name, line in (("m-master-plan.md", ""), ("two-plan.md", "**Completed:** 2026-10-31 — done\n")):
        (records / name).write_text((records / name).read_text().replace("[ ]", "[x]") + line)
    rc, out = run(db, roots["alder"], "--window", "20000", "--sub-plan-boundary", "--plan", one)
    check(out.get("verdict") == "continue" and "no sub-plan left; master close-out owed" in str(out.get("reason")),
          f"no sub-plan left, over the floor -> continue, the master is owed ({out.get('reason')})")

    print("a broken writer beside the fork fails open: said on stderr, the measurement decides")
    writer = os.path.join(os.path.dirname(SHIPPED), "handoff-envelope.py")
    kept = open(writer, encoding="utf-8").read()
    with open(writer, "w", encoding="utf-8") as fh:
        fh.write("raise RuntimeError('broken on purpose')\n")
    try:
        env = {k: v for k, v in os.environ.items() if k not in SUPERVISOR_VARS}
        env.update(HOME=req_root, PLANNING_SUPERVISOR_ID_CMD=sup_cmd)
        r = subprocess.run([sys.executable, SHIPPED, "--transcript", os.path.join(tmp, "req.db"),
                            "--format", "json", "--window", "100000"],
                           cwd=req_root, env=env, capture_output=True, text=True)
        verdict = json.loads(r.stdout or "{}").get("verdict")
        check(r.returncode == 0 and verdict == "continue"
              and "cannot load handoff-envelope.py" in r.stderr,
              f"rc 0, the measured verdict, and one stderr line (red if it crashes or stays "
              f"silent) ({r.returncode}, {verdict}, {r.stderr.strip()[:120]!r})")
    finally:
        with open(writer, "w", encoding="utf-8") as fh:
            fh.write(kept)

    if FAILURES:
        print(f"\n{len(FAILURES)} FAILED")
        return 1
    print("\nall passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
