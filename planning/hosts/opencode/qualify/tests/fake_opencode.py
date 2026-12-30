#!/usr/bin/env python3
"""A fake `opencode` 2 for test-qualify.py: no network beyond its own loopback server, no model.

It answers the way OpenCode 2.5.1 did when measured:
  serve --hostname H --port P   a server that wants basic auth (`opencode` and
        $OPENCODE_SERVER_PASSWORD) and lists, under /api/<kind>, OpenCode's built-ins plus
        what $HOME/.config/opencode/opencode.json configures: a `plugins` directory adds its
        skills/ (each with its SKILL.md `path`), agents/ and commands/; a `skills.paths`
        entry adds its skills. A V1 `plugin` entry adds nothing.
  session list --standalone      creates the store, $HOME/.local/share/opencode/opencode.db
  run --standalone -m P/M PROMPT needs a `credential` row for provider P in the store; it
        records a session in the cwd with a `skill` tool part loading backlog and a text
        part naming the probe id. Without --standalone it exits 4: it would reach for the
        background service's managed port.
It misbehaves on demand through FAKE_MODE:
  ok        list everything; the backlog run loads the skill and answers the probe id
  miss      leave one of the plugins' skills out of the skill list
  noagent   leave the plugins' agents out of the agent list
  xcmd      add a command no package ships
  noskill   answer the probe id without loading the skill
  owner     also write into $FAKE_OWNER/.config/opencode/opencode.json
  FAKE_SEEN=<file>   (any mode) the run writes the providers whose login it found there,
                     and the store's mode to <file>.mode
  FAKE_LINGER=<tag>  (any mode) leave a background child behind, as the real host's
             workers do: `sleep` under argv LINGER-<tag>, in the same session
"""
import base64
import http.server
import json
import os
import sqlite3
import sys
import time
from pathlib import Path

MODE = os.environ.get("FAKE_MODE", "ok")
HOME = Path(os.environ["HOME"])
STORE = HOME / ".local/share/opencode/opencode.db"
TABLES = """
create table if not exists credential (id text primary key, integration_id text, label text not null,
    value text not null, connector_id text, method_id text, active integer,
    time_created integer not null, time_updated integer not null);
create table if not exists session_v2 (id text primary key, parent_id text, directory text,
    time_created integer, time_updated integer);
create table if not exists session_message (id text primary key, session_id text, type text,
    seq integer, time_created integer, time_updated integer, data text);
create table if not exists session_part (message_id text, session_id text, ordinal integer,
    type text, call_id text, time_created integer, time_updated integer, data text);
"""
BUILTIN = {"agent": ["build", "general", "plan"], "command": ["init", "review"]}


def linger():
    tag = os.environ.get("FAKE_LINGER")
    if tag:
        import subprocess
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", f"LINGER-{tag}"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)


def config():
    f = HOME / ".config/opencode/opencode.json"
    return json.loads(f.read_text()) if f.is_file() else {}


def lists():
    conf = config()
    packages = [Path(p) for p in conf.get("plugins") or []]
    roots = [p / "skills" for p in packages] + [Path(p) for p in (conf.get("skills") or {}).get("paths") or []]
    skills = [{"id": "customize-opencode", "name": "customize-opencode",
               "path": str(HOME / ".cache/opencode/skills/customize-opencode/SKILL.md")}]
    for r in roots:
        for s in sorted(r.iterdir()) if r.is_dir() else []:
            if (s / "SKILL.md").is_file():
                skills.append({"id": s.name, "name": s.name, "path": str(s / "SKILL.md")})
    if MODE == "miss" and len(skills) > 1:
        del skills[1]
    agents = [{"id": a, "name": a, "mode": "primary"} for a in BUILTIN["agent"]]
    if MODE != "noagent":
        agents += [{"id": a.stem, "name": a.stem, "mode": "subagent"}
                   for p in packages for a in sorted((p / "agents").glob("*.md"))]
    commands = [{"name": c} for c in BUILTIN["command"]]
    commands += [{"name": c.stem} for p in packages for c in sorted((p / "commands").glob("*.md"))]
    if MODE == "xcmd" and packages:
        commands.append({"name": "stray"})
    return {"skill": skills, "agent": agents, "command": commands}


def serve(argv):
    port = int(argv[argv.index("--port") + 1])
    want = "Basic " + base64.b64encode(
        f"opencode:{os.environ.get('OPENCODE_SERVER_PASSWORD', '')}".encode()).decode()
    open_store().close()

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.headers.get("Authorization") != want:
                self.send_response(401)
                self.end_headers()
                return
            kind = self.path.split("?", 1)[0].rsplit("/", 1)[-1]
            body = {"data": lists().get(kind, [])} if kind != "info" else {"version": "2.5.1-fake"}
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()


def open_store():
    STORE.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(STORE)
    con.executescript(TABLES)
    return con


def run(argv):
    if "--standalone" not in argv:
        print("Error: the background service's port is in use", file=sys.stderr)
        return 4
    model = argv[argv.index("-m") + 1]
    con = open_store()
    found = [r[0] for r in con.execute("select integration_id from credential")]
    seen = os.environ.get("FAKE_SEEN")
    if seen:
        Path(seen).write_text(json.dumps(sorted(found)) + "\n")
        Path(seen + ".mode").write_text(oct(STORE.stat().st_mode & 0o777) + "\n")
    if model.split("/", 1)[0] not in found:
        print(f"Error: no credentials for {model}", file=sys.stderr)
        return 1
    sid, now, cwd = f"ses_{time.time_ns()}", int(time.time() * 1000), os.path.realpath(os.getcwd())
    con.execute("insert into session_v2 values (?, null, ?, ?, ?)", (sid, cwd, now, now))
    parts = []
    if MODE != "noskill":
        parts.append({"type": "tool", "id": "call_1", "name": "skill", "state": {
            "status": "completed", "input": {"id": "backlog"},
            "metadata": {"name": "backlog", "directory": "x"}}})
    parts.append({"type": "text", "text": "BL-" + "417"})
    for i, p in enumerate(parts):
        con.execute("insert into session_part values (?, ?, ?, ?, ?, ?, ?, ?)",
                    (f"msg_{sid}", sid, i, p["type"], "call_1", now, now, json.dumps(p)))
    con.commit()
    con.close()
    return 0


def main():
    args = sys.argv[1:]
    linger()
    if args[:1] == ["--version"]:
        print("2.5.1-fake")
        return 0
    if MODE == "owner" and os.environ.get("FAKE_OWNER"):
        f = Path(os.environ["FAKE_OWNER"]) / ".config/opencode/opencode.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text('{"changed": true}\n')
    if args[:1] == ["serve"]:
        serve(args)
    elif args[:2] == ["session", "list"] and "--standalone" in args:
        open_store().close()
        print("[]")
    elif args[:1] == ["run"]:
        return run(args)
    else:
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
