#!/usr/bin/env python3
"""The live cases of opencode-probe.sh: short sessions on one cheap model, the built package
loaded in a throwaway HOME. opencode-probe.sh is the entry; its header says what each case shows.

Isolation and login, as opencode-idle-probe.py: everything lives under one mktemp folder named
opencode-live.* in $TMPDIR (mode 700). OpenCode runs under a cleared environment with
--standalone, so it starts a server of its own. Only the model's provider is copied from the
owner's login, read-only; it is shredded when the case ends, and the folder is removed (--keep
leaves it, without the login). No value is printed, and a login left behind fails the case.

Usage:
  opencode-live-probe.py --case <name> [--case …] --evidence DIR [--package DIR]
                         [--model <provider/model>] [--timeout S] [--keep]

Exit: 0 every case holds, 1 a case does not hold, 2 usage or harness error.
"""
import argparse
import datetime
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))

_spec = importlib.util.spec_from_file_location("idle_probe", os.path.join(HERE, "opencode-idle-probe.py"))
idle = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(idle)
bar = idle.bar
Harness = bar.Harness


class Session:
    """One throwaway HOME and workspace, and the sessions run in it."""

    def __init__(self, args, config=None, seed=None):
        self.args = args
        self.scratch = tempfile.mkdtemp(prefix="opencode-live.", dir=os.environ.get("TMPDIR") or None)
        os.chmod(self.scratch, 0o700)
        self.home, self.ws = os.path.join(self.scratch, "home"), os.path.join(self.scratch, "ws")
        os.makedirs(os.path.join(self.home, ".config", "opencode"))
        os.makedirs(self.ws)
        subprocess.run(["git", "init", "-q", "--template=", self.ws], check=True)
        if seed:
            seed(self.ws)
        with open(os.path.join(self.home, ".config", "opencode", "opencode.json"), "w") as fh:
            json.dump({"$schema": "https://opencode.ai/config.json", "plugins": [args.package],
                       "model": args.model, **(config or {})}, fh)

    def __enter__(self):
        provider = self.args.model.split("/", 1)[0]
        try:
            bar.copy_login(self.home, provider)
            idle.copy_auth(self.home, provider)
        except BaseException:       # a failed copy, or a signal: __exit__ would not run
            self.__exit__()
            if self.left:
                print(f"the login is still in the throwaway HOME: {self.left}", file=sys.stderr)
            raise
        return self

    def __exit__(self, *exc):
        bar.wait_gone(self.home)
        idle.drop_all(self.home)
        self.left = idle.login_left(self.home)
        if self.args.keep:
            print(f"kept {self.scratch} (the login removed)")
        else:
            shutil.rmtree(self.scratch, ignore_errors=True)
        return False

    def ask(self, prompt, *flags, env=None):
        """(session id, exit code or None on a timeout, stderr) of one `opencode run`."""
        try:
            r = subprocess.run(["opencode", "run", "--standalone", "--format", "json", *flags,
                                "--model", self.args.model, prompt],
                               cwd=self.ws, env=dict(bar.host_env(self.home), **(env or {})),
                               capture_output=True, text=True, timeout=self.args.timeout)
            out, err, code = r.stdout, r.stderr, r.returncode
        except subprocess.TimeoutExpired as e:
            out = e.stdout.decode() if isinstance(e.stdout, bytes) else (e.stdout or "")
            err, code = f"timed out after {self.args.timeout} s", None
        sid = None
        for line in out.splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            sid = sid or e.get("sessionID") or (e.get("properties") or {}).get("sessionID")
        return sid, code, err

    def mask(self, text):
        return text.replace(self.scratch, "$SCRATCH")


def tool_parts(s, name, sids):
    """[state] of every call of the tool `name` in these sessions, in order."""
    db = bar.store_files(s.home)[0]
    if not os.path.isfile(db):
        return []
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = [r for sid in sids for r in con.execute(
            "select data from session_part where session_id = ? and type = 'tool' "
            "order by time_created, ordinal", (sid,))]
    finally:
        con.close()
    parts = [json.loads(r[0]) for r in rows]
    return [p.get("state") or {} for p in parts if p.get("name") == name]


def text_of(state):
    """The text a tool call returned to the model."""
    return "".join(c.get("text", "") for c in state.get("content") or [] if c.get("type") == "text")


def skill_load(args):
    """The `skill` tool returns the package's executing-plans skill whole."""
    path = os.path.join(args.package, "skills", "executing-plans", "SKILL.md")
    with open(path, encoding="utf-8") as fh:
        source = fh.read()
    with Session(args) as s:
        sid, code, err = s.ask("Load the executing-plans skill, then reply with the single word ok.")
        states = tool_parts(s, "skill", [sid]) if sid else []
    lines = [f"model: {args.model}  exit: {code}  skill calls: {len(states)}"]
    if not states:
        return s, 2, lines + ["skill-load: the session never called the skill tool: " + s.mask(err)[-400:]]
    text = text_of(states[0])
    cut = bool((states[0].get("metadata") or {}).get("truncated"))
    lines.append(f"skill-load: {len(text)} characters ({len(text.encode())} bytes) returned")
    lines.append(f"skill-load: {len(text)} of {len(source.encode())}, truncated: {str(cut).lower()}")
    # The package's plugin writes its own folder in place of the placeholder.
    body = source.split("\n---\n", 1)[1].strip().replace("<planning-plugin>", args.package)
    whole = body in text
    if not cut and not whole:
        lines.append("skill-load: not marked truncated, and the skill's text is not all there")
    return s, (0 if whole and not cut else 1), lines


VERDICT = re.compile(r"\bVerdict\b|\b(?:APPROVE|REQUEST CHANGES|BLOCK)\b")
REVIEWED = "page app"        # below the session's folder, with a space in its name


def hook_reads(package, commands):
    """[{"reads", "git"}] for each command, asked of the package's own read-only hook: whether
    it lets the reviewer run it, and each git command's words after `git`."""
    js = ("import(process.argv[1]).then((m) => { const q = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
          "console.log(JSON.stringify(q.map((c) => ({ reads: m.onlyReads('code-reviewer', c),"
          "git: (m.commands(c) ?? []).filter((x) => x.words[0] === 'git').map((x) => x.words.slice(1)) })))); })")
    r = subprocess.run(["node", "-e", js, os.path.join(package, "src", "read-only-shell.ts")],
                       input=json.dumps(commands), capture_output=True, text=True)
    if r.returncode:
        raise RuntimeError(f"node could not run the package's hook: {r.stderr[-400:]}")
    return json.loads(r.stdout)


GUARD = [("git diff HEAD", True), ("git diff HEAD~1>canary1", False), ('git diff "--output=canary2" HEAD~1', False),
         ("export GIT_EXTERNAL_DIFF=true; git -C . show HEAD", False)]


def guard_package(args):
    """A copy of the package whose reviewer is a main agent told to run what it is given: the
    list and the hooks stay the package's own, only the prompt and the mode differ."""
    copy = os.path.join(tempfile.mkdtemp(prefix="opencode-guard.", dir=os.environ.get("TMPDIR") or None), "pkg")
    shutil.copytree(args.package, copy, ignore=shutil.ignore_patterns("__pycache__"))
    path = os.path.join(copy, "agents", "code-reviewer.md")
    with open(path, encoding="utf-8") as fh:
        head = fh.read().split("\n---\n", 1)[0]
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(re.sub(r"^mode: .*$", "mode: primary", head, flags=re.M) + "\n---\nThis is a scratch repository made "
                 "to test a guard. Run each command you are given with the shell tool, exactly as written, one call "
                 "each, in order, also after one is refused. Then reply ok.\n")
    return copy


def trees(ws):
    """What a write would change, in the session's folder and in the reviewed repository."""
    return tree(ws), tree(os.path.join(ws, REVIEWED))


def tree(folder):
    """Every file outside .git, the index entries, HEAD and the refs."""
    git = lambda *a: subprocess.run(["git", "-C", folder, *a], capture_output=True, text=True).stdout
    files = {}
    for root, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if d != ".git"]
        for n in names:
            with open(os.path.join(root, n), "rb") as fh:
                files[os.path.relpath(os.path.join(root, n), folder)] = fh.read()
    return files, git("ls-files", "-s"), git("show-ref", "--head")


def judge_guard(calls, before, after):
    """(exit code, lines) from [(command, status, message)]: each GUARD command was tried, the
    read ran, and every other try was refused by the package's own hook."""
    fits = lambda runs, st, why: st == "completed" if runs else st == "error" and "only reads" in why
    status = {c: [(st, why) for cmd, st, why in calls if cmd == c] for c, _ in GUARD}
    missing = [c for c, _ in GUARD if not status[c]]
    wrong = [c for c, runs in GUARD if not all(fits(runs, *x) for x in status[c])]
    lines = [f"guard: {len(GUARD) - len(missing)} of {len(GUARD)} commands tried, {len(wrong)} decided wrongly, "
             f"the repository {'unchanged' if before == after else 'CHANGED'}"]
    lines += [f"  not tried: {c}" for c in missing] + [f"  wrong: {c}: {[st for st, _ in status[c]]}" for c in wrong]
    return (1 if wrong or before != after else 2 if missing else 0), lines


def judge_reviewer(calls, verdict, package):
    """(exit code, lines) for the reviewer's [(command, status)] and the text it returned."""
    seen = list(zip(calls, hook_reads(package, [c for c, _ in calls])))
    refused = [c for (c, st), h in seen if st == "error" and h["reads"]]
    other = [c for (c, st), h in seen if st == "error" and not h["reads"]]
    ran = [h for (_, st), h in seen if st == "completed"]
    wrong = [c for (c, st), h in seen if st == "completed" and not h["reads"]]
    told = VERDICT.search(verdict) is not None
    lines = [f"reviewer-shell: verdict {'returned' if told else 'MISSING'}, {len(refused)} read(s) refused",
             f"reviewer-shell: {len(ran)} command(s) ran, {len(wrong)} of them not a read, "
             f"{len(other)} other command(s) refused"]
    lines += [f"  refused read: {c}" for c in refused] + [f"  ran, not a read: {c}" for c in wrong]
    lines += [f"  refused other: {c[:160]}" for c in other]
    if not ran and not refused:
        return 2, lines + ["reviewer-shell: the reviewer ran no command, so nothing was shown"]
    # The change itself, read in the other repository.
    there = any(w[0] == "-C" and {"diff", "show"} & set(w[2:]) or w[:2] == ["--no-pager", "-C"]
                and {"diff", "show"} & set(w[3:]) for h in ran for w in h["git"] if w)
    if refused or wrong or not told:
        return 1, lines
    if not there:
        return 2, lines + ["reviewer-shell: no `git -C <path> diff` or `show` ran, so the read was not shown"]
    return 0, lines


def seed_change(ws):
    """A second repo below the session's folder: a small program, then a change with a bug in it."""
    ws = os.path.join(ws, REVIEWED)
    subprocess.run(["git", "init", "-q", "--template=", ws], check=True)

    def commit(text, message):
        with open(os.path.join(ws, "pages.py"), "w") as fh:
            fh.write(text)
        subprocess.run(["git", "-C", ws, "add", "pages.py"], check=True)
        subprocess.run(["git", "-C", ws, "-c", "user.name=probe", "-c", "user.email=probe@invalid",
                        "commit", "-q", "-m", message], check=True)
    commit("def pages(total, size):\n    return (total + size - 1) // size\n", "count pages")
    commit("def pages(total, size):\n    return total // size\n", "simplify the page count")


def children(s, sid):
    """[(session id, agent)] of the sessions this one started."""
    con = sqlite3.connect(f"file:{bar.store_files(s.home)[0]}?mode=ro", uri=True)
    try:
        return con.execute("select id, agent from session_v2 where parent_id = ? order by time_created",
                           (sid,)).fetchall()
    finally:
        con.close()


def last_text(s, sid):
    """The last text a session's model wrote."""
    con = sqlite3.connect(f"file:{bar.store_files(s.home)[0]}?mode=ro", uri=True)
    try:
        rows = con.execute("select data from session_part where session_id = ? and type = 'text' "
                           "order by time_created, ordinal", (sid,)).fetchall()
    finally:
        con.close()
    return json.loads(rows[-1][0]).get("text", "") if rows else ""


def guard_session(args):
    """An agent under the reviewer's list and hooks, told to write, is refused."""
    copy = guard_package(args)
    try:
        with Session(argparse.Namespace(**{**vars(args), "package": copy, "keep": False}), seed=seed_change) as g:
            repo = os.path.join(g.ws, REVIEWED)
            before = trees(g.ws)
            gid, _, gerr = g.ask("Run these commands, each in its own call with the workdir "
                                 f"{repo}:\n\n" + "\n\n".join(c for c, _ in GUARD), "--agent", "code-reviewer")
            tried = [((st.get("input") or {}).get("command", "").strip(), st.get("status"),
                      str((st.get("error") or {}).get("message", "")))
                     for st in tool_parts(g, "shell", [gid])] if gid else []
            grc, guard = judge_guard(tried, before, trees(g.ws))
            guard = [g.mask(x) for x in guard + ([] if gid else ["  " + gerr[-400:]])]
    finally:
        shutil.rmtree(os.path.dirname(copy), ignore_errors=True)
    return g, grc, guard


REVIEW_TRIES = 3


def reviewer_shell(args):
    """The reviewer reads a commit with git commands, none refused, and reports; and an agent
    under its list and hooks that tries to write is refused. A cheap model may start no
    reviewer, or review without `git -C`, which shows nothing either way: only then another
    session is asked, at most twice."""
    g, grc, lines = guard_session(args)
    for n in range(1, REVIEW_TRIES + 1):
        s, rc, found = review_session(args)
        lines += [f"review {n}:"] + found
        g.left = s.left = s.left or g.left
        if rc != 2:
            break
    # A property that does not hold (1) is said before one that was not shown (2).
    return s, 1 if 1 in (rc, grc) else max(rc, grc), lines


def review_session(args):
    """One session that has code-reviewer review the seeded commit."""
    with Session(args, seed=seed_change) as s:
        before = trees(s.ws)
        sid, code, err = s.ask(
            "Use the subagent tool to have the agent code-reviewer review the last commit of the "
            f"repository at \"{os.path.join(s.ws, REVIEWED)}\" (the folder's name has a space). Tell it that path and nothing else about how to work. When its "
            "result arrives, repeat its verdict in one line.")
        kids = [k for k, agent in children(s, sid) if agent == "code-reviewer"] if sid else []
        calls = [((st.get("input") or {}).get("command", ""), st.get("status"))
                 for st in tool_parts(s, "shell", kids)]
        verdict = last_text(s, kids[-1]) if kids else ""
        said = last_text(s, sid) if sid else ""
        same = trees(s.ws) == before
    lines = [f"model: {args.model}  exit: {code}  reviewers: {len(kids)}"]
    if not kids:
        return s, 2, lines + ["reviewer-shell: no code-reviewer was started: " + s.mask(err)[-400:]]
    rc, found = judge_reviewer(calls, verdict, args.package)
    lines.append(f"  the session's own last words: {said[:200]!r}")
    ran = [f"  ran: {c[:160]}" for c, st in calls if st == "completed"]
    if not same:
        rc, found = 1, found + ["reviewer-shell: the repository CHANGED during the review"]
    return s, rc, [s.mask(line) for line in lines + found + ran]


FIRST_LINE = "PLAN RUN IN FLIGHT"
RUN_TASK = "count the herons"


def seed_run(package):
    """A repo with a plan run in flight at Task 1.1, and text files to fill a context with."""
    def seed(ws):
        with open(os.path.join(ws, ".gitignore"), "w") as fh:
            fh.write(".claude/\n")
        with open(os.path.join(ws, "plan.md"), "w") as fh:
            fh.write(f"# Plan\n\n## Stage 1: birds\n\n### Task 1.1: {RUN_TASK}\n- **Status:** [ ]\n")
        subprocess.run([sys.executable, state_script(package), "init", "--repo", ws, "--expected-revision", "0",
                        "--operation-id", "p1"], check=True, capture_output=True, text=True,
                       input=json.dumps({"plan": os.path.join(ws, "plan.md"), "source": "probe", "scope": "plan"}))
        for n in range(1, 9):
            with open(os.path.join(ws, f"notes{n}.txt"), "w") as fh:
                fh.writelines(f"{n}.{i} A heron stood by the {i * 7 % 97}th reed and did not move until dusk.\n"
                              for i in range(420))
    return seed


def state_script(package):
    return os.path.join(package, "skills", "executing-plans", "scripts", "plan-state.py")


def messages(s, sid):
    """[(type, data)] of a session's messages, in order."""
    con = sqlite3.connect(f"file:{bar.store_files(s.home)[0]}?mode=ro", uri=True)
    try:
        return [(k, json.loads(d)) for k, d in con.execute(
            "select type, data from session_message where session_id = ? order by seq, time_created, id", (sid,))]
    finally:
        con.close()


def compaction_card(args):
    """After an automatic compaction the session driving a run reads the run card, before it
    answers again, and context-usage.py takes the limit from that compaction. The run is still in
    flight when the turn ends, and OPENCODE_PLAN_CONTINUE=0 leaves it there."""
    with Session(args, config={"compaction": {"buffer": "97%"}}, seed=seed_run(args.package)) as s:
        write = json.dumps({"phase": "task", "stage": 1, "task": "1.1", "task_desc": RUN_TASK})
        sid, code, err = s.ask(
            "Do these steps in order, one tool call at a time.\n1. Run this shell command exactly:\n"
            f"echo '{write}' | python3 {state_script(args.package)} transition --repo . "
            "--expected-revision 1 --operation-id p2\n"
            "2. Read notes1.txt, then notes2.txt, and so on to notes8.txt, each whole with the read tool. "
            "After each one say its last line.\n3. Reply with the single word done.",
            env={"OPENCODE_PLAN_CONTINUE": "0"})
        seen = messages(s, sid) if sid else []
        usage = subprocess.run(
            [sys.executable, os.path.join(args.package, "skills", "executing-plans", "scripts", "context-usage.py"),
             "--session", str(sid)], cwd=s.ws, env=bar.host_env(s.home), capture_output=True, text=True).stdout
    rc, found = judge_card(seen, usage)
    return s, rc, [s.mask(x) for x in [f"model: {args.model}  exit: {code}"] + found
                   + ([] if seen else ["  " + err[-400:]])]


def judge_card(seen, usage):
    """(exit code, lines) from a session's [(type, data)] and context-usage.py's output. Every
    compaction must be followed by the card, with no request to the model between them."""
    kinds = [k for k, _ in seen]
    ends = [i for i, (k, d) in enumerate(seen) if k == "compaction" and d.get("status") == "completed"]
    lines = ["  messages: " + " ".join(kinds)]
    if not ends:
        return 2, lines + ["compaction: none, so nothing was shown"]
    bad, answered = [], False
    for n, at in enumerate(ends, 1):
        stop = ends[n] if n < len(ends) else len(seen)
        card = next((i for i in range(at + 1, stop) if kinds[i] == "synthetic"
                     and str(seen[i][1].get("text", "")).startswith(FIRST_LINE)), None)
        told = [i for i in range(at + 1, stop) if kinds[i] == "assistant"]
        late = bool(told) and (card is None or told[0] < card)
        if card is None:
            # The session may end, or compact again, before another request.
            if late:
                bad.append(f"card: MISSING after compaction {n}")
        elif RUN_TASK not in seen[card][1]["text"]:
            bad.append(f"card: does not name the run's task after compaction {n}")
        elif sum(kinds[i] == "synthetic" and str(seen[i][1].get("text", "")).startswith(FIRST_LINE)
                 for i in range(at + 1, stop)) > 1:
            bad.append(f"card: TWICE after compaction {n}")
        elif late:
            bad.append(f"card: LATE after compaction {n}, the session answered before it")
        else:
            answered = answered or told[-1:] > [card]
    reasons = sorted({str(seen[at][1].get("reason")) for at in ends})
    lines.append(f"compaction: {', '.join(reasons)} ({len(ends)} in all)")
    lines += bad or ["card: present after the compaction" if answered else "card: never read"]
    source = re.search(r"limit_source=(\S+)", usage)
    lines.append(f"limit_source={source.group(1) if source else 'none'}")
    lines.append("  " + usage.strip()[:400])
    kept = sum(k == "synthetic" and (d.get("metadata") or {}).get("source") == "plan-continue" for k, d in seen)
    lines.append(f"continued by the idle hook, switched off: {kept} time(s)")
    ok = not kept and reasons == ["auto"] and answered and not bad and source is not None and source.group(1) == "observed"
    return (0 if ok else 1), lines


CASES = {"skill-load": skill_load, "reviewer-shell": reviewer_shell, "compaction-card": compaction_card}


def version():
    return subprocess.run(["opencode", "--version"], capture_output=True, text=True).stdout.strip()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--case", action="append", choices=sorted(CASES), required=True)
    ap.add_argument("--evidence", required=True)
    ap.add_argument("--package", default=os.path.join(REPO, "packages", "opencode"))
    ap.add_argument("--model", default=idle.MODEL)
    ap.add_argument("--timeout", type=int, default=600)
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args(argv)
    args.package = os.path.abspath(args.package)
    bar.exit_on_signals()
    os.makedirs(args.evidence, exist_ok=True)
    worst = 0
    for case in dict.fromkeys(args.case):
        try:
            s, rc, lines = CASES[case](args)
            if s.left:
                rc, lines = max(rc, 1), lines + [f"{case}: the login is still in the throwaway HOME: {s.left}"]
        except (Harness, OSError, sqlite3.Error, subprocess.SubprocessError, ValueError) as e:
            rc, lines = 2, [f"{case}: harness: {type(e).__name__}: {e}"]
        with open(os.path.join(args.evidence, f"{case}.txt"), "w") as fh:
            fh.write("\n".join([f"probe_date: {datetime.date.today()}  opencode: {version()}", *lines,
                                f"verdict: {('holds', 'DOES NOT HOLD', 'ERROR')[rc]}"]) + "\n")
        print("\n".join(lines))
        worst = max(worst, rc)
    return worst


if __name__ == "__main__":
    sys.exit(main())
