#!/usr/bin/env python3
"""Measure the Pi package loader and extension protocol without a login or model.

  python3 scripts/probes/pi-probe.py --case loader [--json]
  python3 scripts/probes/pi-probe.py --case live [--source packages/pi] [--json]
  python3 scripts/probes/pi-probe.py --case live --trace <trace.json> [--source packages/pi]
  python3 scripts/probes/pi-probe.py --case pane [--source packages/pi]

And the live case validates a recorded two-stage qualification trace before any paid
call, and reports a bounded preflight for the signed-in live exercise.

The pane case drives /plan-view of the built package, and the [ Plan ] button on its bar
with mouse clicks, in Pi's default screen, in tmux at 140 and at 90 columns, with a plan in
flight; and in regular mode, which has no button. It exits 0 when every check held, 1 when one
failed, and 3 with NOT CHECKED when pi or tmux is not installed.

The loader case builds miniature Pi packages in a throwaway HOME and records what
`pi 1.11.0` actually resolves:
  - a local package in agent settings loads its explicit `pi` manifest: skills
    listed as `skill:<name>`, extension commands listed with their source paths, and
    extension-registered tools visible from `pi.getAllTools()` at session_start;
  - RPC commands are correlated by request ID;
  - project packages in `.pi/settings.json` load only with `--approve` (not with
    `--no-approve`), and a package resource filter disables one skill while keeping
    the rest;
  - two packages shipping the same skill name collide: the first wins, the loser is
    reported in the interactive startup warnings (not in RPC `get_commands`);
  - `/reload` in an interactive session re-runs the extension factory once, emits
    session_start reason "reload", and keeps one registration of each command;
  - a broken extension is reported by `pi list` while the package still shows, and
    RPC startup fails with the extension error instead of silently omitting it;
  - the installed read tool truncates at 51200 bytes or 2000 lines with the sentinel
    past the limit dropped, while explicit `/skill:<name>` expansion carries a body past
    51200 bytes in full;
  - an unavailable binary, timeout, empty response and wrong source are refusals.

Only redacted component lists, size boundaries and diagnostics are printed. Scratch
paths are replaced by <home> and no credential is read.
"""
import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.dont_write_bytecode = True

SENTINEL_WITHIN = "FINAL-INSTRUCTION-WITHIN"
SENTINEL_PAST = "FINAL-INSTRUCTION-PAST"
TAIL_SENTINEL = "BIG-TAIL-SENTINEL"
SKILL_CMD = "skill" + ":"
SKILL_ONE = SKILL_CMD + "one"
SKILL_TWO = SKILL_CMD + "two"


class ProbeError(Exception):
    """A measured refusal; exit 1 and never a traceback."""


def base_env(home, agent_dir=None, extra=None):
    env = {"HOME": str(home), "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
           "TERM": "dumb", "LANG": os.environ.get("LANG", "C.UTF-8"),
           "LC_ALL": os.environ.get("LC_ALL", "C.UTF-8"),
           "PI_OFFLINE": "1",
           "TMPDIR": str(Path(home) / "tmp")}
    os.makedirs(env["TMPDIR"], exist_ok=True)
    if agent_dir is not None:
        env["PI_CODING_AGENT_DIR"] = str(agent_dir)
    if extra:
        env.update(extra)
    return env


def run(bin_path, args, home, timeout, cwd=None, input_text=None, agent_dir=None,
        expect=True, check=True):
    try:
        r = subprocess.run([str(bin_path), *args], cwd=str(cwd or home),
                           env=base_env(home, agent_dir), input=input_text,
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ProbeError(f"timeout after {timeout}s running `{Path(bin_path).name} "
                         f"{' '.join(args[:2])}`")
    except OSError as e:
        raise ProbeError(f"cannot run `{bin_path}`: {e}")
    if check and r.returncode != 0:
        detail = (r.stderr or r.stdout).strip().splitlines()
        raise ProbeError(f"`{Path(bin_path).name} {' '.join(args[:2])}` exited "
                         f"{r.returncode}" + (f": {detail[-1][:300]}" if detail else ""))
    if expect and not r.stdout.strip():
        raise ProbeError(f"empty response from `{Path(bin_path).name} "
                         f"{' '.join(args[:2])}`")
    return r


def rpc(bin_path, home, agent_dir, project, commands, timeout, extra_args=()):
    """Run an offline RPC session, sending JSONL commands and returning responses."""
    payload = "".join(json.dumps(c) + "\n" for c in commands)
    args = ["--offline", "--no-mcp", "--mode", "rpc", "--no-session", *extra_args]
    r = run(bin_path, args, home, timeout, cwd=project, input_text=payload,
            agent_dir=agent_dir, expect=False, check=False)
    responses, events = {}, []
    for line in r.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if rec.get("type") == "response" and "id" in rec:
            responses[rec["id"]] = rec
        else:
            events.append(rec)
    return r, responses, events


def write_agent(agent_dir, settings):
    agent_dir.mkdir(parents=True, exist_ok=True)
    (agent_dir / "settings.json").write_text(json.dumps(settings), encoding="utf-8")


def skill_text(name, description, body):
    return f"---\nname: {name}\ndescription: {description}\n---\n{body}\n"


def make_package(root, name, skills, extension=None):
    root.mkdir(parents=True, exist_ok=True)
    for sname, (desc, body) in skills.items():
        d = root / "skills" / sname
        d.mkdir(parents=True, exist_ok=True)
        (d / "SKILL.md").write_text(skill_text(sname, desc, body), encoding="utf-8")
    manifest = {"name": name, "version": "1.0.0", "keywords": ["pi-package"],
                "pi": {"skills": ["./skills"]}}
    if extension is not None:
        d = root / "ext"
        d.mkdir(parents=True, exist_ok=True)
        (d / "index.ts").write_text(extension, encoding="utf-8")
        manifest["pi"]["extensions"] = ["./ext/index.ts"]
    (root / "package.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root


def registering_extension(log_path, command="probe-hello", tool="probe_tool"):
    return f"""import type {{ ExtensionAPI }} from "@earendil-works/pi-coding-agent";
import {{ Type }} from "typebox";
import fs from "node:fs";
const LOG = {json.dumps(str(log_path))};
export default function (pi: ExtensionAPI) {{
  pi.registerCommand({json.dumps(command)}, {{
    description: "probe extension command",
    handler: async () => {{}},
  }});
  pi.registerTool({{
    name: {json.dumps(tool)},
    label: "Probe Tool",
    description: "probe tool",
    parameters: Type.Object({{}}),
    async execute() {{ return {{ content: [], details: {{}} }}; }},
  }});
  pi.on("session_start", async (event) => {{
    fs.writeFileSync(LOG, JSON.stringify({{
      reason: event.reason,
      tools: pi.getAllTools().map((t: any) => t.name).sort(),
      commands: pi.getCommands().map((c: any) => c.name).sort(),
    }}));
  }});
}}
"""


def aborting_extension(log_path):
    return f"""import type {{ ExtensionAPI }} from "@earendil-works/pi-coding-agent";
import fs from "node:fs";
const LOG = {json.dumps(str(log_path))};
export default function (pi: ExtensionAPI) {{
  pi.on("before_agent_start", async (event, ctx) => {{
    const prompt = event.prompt ?? "";
    fs.writeFileSync(LOG, JSON.stringify({{
      messageType: event.messageType,
      length: prompt.length,
      hasTail: prompt.includes({json.dumps(TAIL_SENTINEL)}),
      hasExtra: prompt.includes("EXTRA-ARG"),
      hasSkillTag: prompt.includes("<skill"),
    }}));
    ctx.abort();
  }});
}}
"""


def command_summary(responses, cid="c1"):
    rec = responses.get(cid)
    if not isinstance(rec, dict) or not rec.get("success"):
        return None
    data = rec.get("data")
    return data.get("commands") if isinstance(data, dict) else None


def names(commands, source=None):
    out = []
    for c in commands or []:
        if source is None or c.get("source") == source:
            out.append(c.get("name"))
    return sorted(x for x in out if isinstance(x, str))


def package_extension_names(commands):
    out = []
    for c in commands or []:
        if c.get("source") != "extension":
            continue
        info = c.get("sourceInfo") or {}
        if info.get("origin") == "package":
            out.append(c.get("name"))
    return sorted(x for x in out if isinstance(x, str))


def skill_sources(commands):
    out = {}
    for c in commands or []:
        if c.get("source") == "skill":
            info = c.get("sourceInfo") or {}
            out[c.get("name")] = {"path": info.get("path"), "source": info.get("source")}
    return out


def command_sources(commands):
    out = {}
    for c in commands or []:
        if c.get("source") != "extension":
            continue
        info = c.get("sourceInfo") or {}
        if info.get("origin") != "package":
            continue
        out[c.get("name")] = {"path": info.get("path"), "source": info.get("source")}
    return out


def tmux_available():
    return bool(shutil.which("tmux"))


def tmux_start(session, home, agent_dir, project, bin_path, wait_text, timeout):
    kick = Path(home) / f"{session}.sh"
    kick.write_text(
        "#!/bin/sh\n"
        f"cd {shlex.quote(str(project))} || exit 1\n"
        f"export HOME={shlex.quote(str(home))}\n"
        f"export PI_CODING_AGENT_DIR={shlex.quote(str(agent_dir))}\n"
        f"export TMPDIR={shlex.quote(str(Path(home) / 'tmp'))}\n"
        "export PI_OFFLINE=1 TERM=xterm-256color\n"
        f"exec {shlex.quote(str(bin_path))} --offline --no-mcp --tui-mode regular\n",
        encoding="utf-8")
    kick.chmod(0o755)
    if subprocess.run(["tmux", "kill-session", "-t", session],
                      capture_output=True).returncode == 0:
        pass
    r = subprocess.run(["tmux", "new-session", "-d", "-s", session, "-x", "140",
                        "-y", "40", str(kick)], capture_output=True, text=True)
    if r.returncode != 0:
        raise ProbeError(f"tmux could not start a session: {r.stderr.strip()[:200]}")
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        cap = subprocess.run(["tmux", "capture-pane", "-p", "-t", session],
                             capture_output=True, text=True)
        last = cap.stdout
        if wait_text and wait_text in last:
            return last
        time.sleep(0.2)
    return last


def tmux_send(session, text):
    subprocess.run(["tmux", "send-keys", "-t", session, text, "Enter"], check=True)


def tmux_stop(session):
    subprocess.run(["tmux", "send-keys", "-t", session, "C-c"], capture_output=True)
    time.sleep(0.3)
    subprocess.run(["tmux", "kill-session", "-t", session], capture_output=True)


def parse_commands(commands, label):
    if not isinstance(commands, list):
        raise ProbeError(f"{label}: get_commands returned no commands list")
    return commands


def find_pi_package(bin_path):
    p = Path(bin_path)
    try:
        p = p.resolve()
    except OSError:
        pass
    for parent in [p, *p.parents]:
        manifest = parent / "package.json"
        if manifest.is_file():
            try:
                doc = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if doc.get("name") == "@earendil-works/pi-coding-agent":
                return parent
    raise ProbeError(f"cannot locate the installed Pi package from {bin_path}")


def measure_read_limits(bin_path, home, timeout):
    pkg = find_pi_package(bin_path)
    index = pkg / "dist" / "index.js"
    node = shutil.which("node")
    if not index.is_file() or not node:
        result = {"error": "installed node_modules package or node is unavailable"}
        if not index.is_file():
            result["detail"] = "dist/index.js not found"
        else:
            result["detail"] = "node not on PATH"
        return result
    script = r"""
const mod = await import(process.argv[2]);
const maxB = mod.DEFAULT_MAX_BYTES, maxL = mod.DEFAULT_MAX_LINES;
const check = (content, sentinel) => {
  const r = mod.truncateHead(content);
  return { truncated: r.truncated, by: r.truncatedBy,
           loaded: r.content.includes(sentinel) };
};
const lineB = (n, sentinel) => {
  const lines = Array.from({ length: n - 1 }, () => "x");
  lines.push(sentinel);
  return lines.join("\n") + "\n";
};
const byteB = (count, sentinel) => ("x".repeat(99) + "\n").repeat(count) + sentinel + "\n";
const out = {
  max_bytes: maxB, max_lines: maxL,
  bytes_within: check(byteB(Math.floor((maxB - 200) / 100), "S1"), "S1"),
  bytes_past: check(byteB(Math.floor((maxB + 2000) / 100), "S2"), "S2"),
  lines_within: check(lineB(maxL - 1, "L1"), "L1"),
  lines_past: check(lineB(maxL + 1, "L2"), "L2"),
};
console.log(JSON.stringify(out));
"""
    try:
        r = subprocess.run([node, "--input-type=module", "-", str(index)],
                           input=script, capture_output=True, text=True, timeout=timeout,
                           env=base_env(home))
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"error": f"read-limit measurement failed: {type(e).__name__}"}
    if r.returncode != 0:
        return {"error": "read-limit measurement exited non-zero",
                "detail": (r.stderr or "").strip()[-200:]}
    try:
        return json.loads(r.stdout)
    except ValueError:
        return {"error": "read-limit measurement did not print JSON"}


def sanitize(out, home):
    text = json.dumps(out, sort_keys=True)
    text = text.replace(str(home), "<home>")
    cleaned = json.loads(text)
    cleaned["redacted"] = str(home) not in json.dumps(cleaned)
    return cleaned


def probe_loader(bin_path, timeout, source, redact_home):
    home = Path(tempfile.mkdtemp(prefix="pi-probe-"))
    out = {"case": "loader", "bin": Path(bin_path).name}
    try:
        version = run(bin_path, ["--version"], home, timeout).stdout.strip()
        out["version"] = version
        os.makedirs(home / "tmp", exist_ok=True)

        if source is not None:
            src = Path(source)
            if not src.is_dir() or not (src / "package.json").is_file():
                raise ProbeError(f"wrong source: {src} is not a directory with package.json")
            try:
                manifest = json.loads((src / "package.json").read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                raise ProbeError(f"wrong source: package.json cannot be read: {e}")
            if not isinstance(manifest, dict) or not isinstance(manifest.get("name"), str):
                raise ProbeError("wrong source: package.json must be an object with a name")
            agent = home / "source-agent"
            project = home / "source-project"
            project.mkdir()
            write_agent(agent, {"defaultProjectTrust": "never", "packages": [str(src)]})
            r, resp, _ = rpc(bin_path, home, agent, project,
                             [{"id": "c1", "type": "get_commands"}], timeout)
            commands = parse_commands(command_summary(resp), "source") if r.returncode == 0 else []
            out["source"] = {"name": manifest.get("name"),
                             "skills": names(commands, "skill"),
                             "extension_commands": package_extension_names(commands),
                             "rpc_rc": r.returncode}
            return finish(out, home, redact_home)

        # 1. Local package: manifest skills + extension command and tool.
        marker = home / "marker.json"
        pkg = make_package(home / "fixtures" / "pkg-mini", "probe-mini",
                           {"one": ("first skill", "ONE-BODY")},
                           registering_extension(marker))
        agent = home / "agent-mini"
        project = home / "project-mini"
        project.mkdir()
        write_agent(agent, {"defaultProjectTrust": "never", "packages": [str(pkg)]})
        r, resp, _ = rpc(bin_path, home, agent, project,
                         [{"id": "c1", "type": "get_commands"},
                          {"id": "c2", "type": "get_state"}], timeout)
        if r.returncode != 0:
            raise ProbeError(f"local package RPC failed with exit {r.returncode}: "
                             f"{(r.stderr or r.stdout).strip()[-200:]}")
        commands = parse_commands(command_summary(resp, "c1"), "local package")
        sk = skill_sources(commands)
        cm = command_sources(commands)
        state = resp.get("c2", {}).get("data") if resp.get("c2", {}).get("success") else {}
        record = json.loads(marker.read_text(encoding="utf-8")) if marker.is_file() else {}
        out["components"] = {
            "skills": names(commands, "skill"),
            "extension_commands": package_extension_names(commands),
            "skill_paths": {k: v.get("path") for k, v in sk.items()},
            "extension_paths": {k: v.get("path") for k, v in cm.items()},
            "tools_at_session_start": record.get("tools", []),
            "commands_at_session_start": record.get("commands", []),
            "session_start_reason": record.get("reason"),
            "rpc_state_session_id": bool(state.get("sessionId")),
        }
        out["local_package"] = {
            "source_matches_local_path": all(
                v.get("source") == str(pkg) for v in cm.values()) and bool(cm),
            "skill_listed": SKILL_ONE in names(commands, "skill"),
            "extension_command_listed": "probe-hello" in package_extension_names(commands),
            "extension_tool_visible": "probe_tool" in record.get("tools", []),
            "uses_request_ids": bool(resp.get("c1", {}).get("id") == "c1"
                                     and resp.get("c2", {}).get("id") == "c2"),
            "stdout_records_by_id": sorted(resp),
        }
        out["rpc_commands"] = sorted(
            c.get("name") for c in commands if isinstance(c.get("name"), str))

        # 2. Project trust gates a project package in .pi/settings.json.
        proj2 = home / "project-trust"
        (proj2 / ".pi").mkdir(parents=True)
        pkg_trust = make_package(proj2 / "pkg", "probe-trust",
                                 {"one": ("trust skill", "TRUST-BODY")})
        (proj2 / ".pi" / "settings.json").write_text(
            json.dumps({"packages": ["../pkg"]}), encoding="utf-8")
        agent2 = home / "agent-trust"
        write_agent(agent2, {"defaultProjectTrust": "never"})
        trust = {}
        for label, flag in (("no_approve", "--no-approve"), ("approve", "--approve")):
            rr, resp2, _ = rpc(bin_path, home, agent2, proj2,
                               [{"id": "c1", "type": "get_commands"}], timeout,
                               extra_args=(flag,))
            cs = command_summary(resp2) if rr.returncode == 0 else []
            trust[label] = names(cs, "skill") if cs is not None else []
        out["trust"] = {
            "no_approve_skills": trust["no_approve"],
            "approve_skills": trust["approve"],
            "gated": trust["no_approve"] == [] and trust["approve"] == [SKILL_ONE],
        }

        # 3. Disabled resource: a package filter excluding one skill path.
        pkg_dis = make_package(
            home / "fixtures" / "pkg-filter", "probe-filter",
            {"one": ("first skill", "ONE-BODY"), "two": ("second skill", "TWO-BODY")},
            registering_extension(home / "filter-marker.json", "probe-filter"))
        agent3 = home / "agent-filter"
        project3 = home / "project-filter"
        project3.mkdir()
        write_agent(agent3, {"defaultProjectTrust": "never", "packages": [
            {"source": str(pkg_dis), "skills": ["-skills/one/SKILL.md"]}]})
        r3, resp3, _ = rpc(bin_path, home, agent3, project3,
                           [{"id": "c1", "type": "get_commands"}], timeout)
        cs3 = command_summary(resp3) if r3.returncode == 0 else []
        out["disabled"] = {
            "skills": names(cs3, "skill"),
            "extension_commands": package_extension_names(cs3),
            "disabled_absent": SKILL_ONE not in names(cs3, "skill"),
            "other_kept": SKILL_TWO in names(cs3, "skill")
                         and "probe-filter" in package_extension_names(cs3),
        }

        # 4. Collision order between two packages, plus interactive warning surface.
        pkg_a = make_package(home / "fixtures" / "pkgA", "probe-a",
                             {"one": ("from A", "A-BODY")},
                             registering_extension(home / "a-marker.json", "probe-a",
                                                   "probe_tool_a"))
        pkg_b = make_package(home / "fixtures" / "pkgB", "probe-b",
                             {"one": ("from B", "B-BODY")},
                             registering_extension(home / "b-marker.json", "probe-b",
                                                   "probe_tool_b"))
        agent4 = home / "agent-collide"
        project4 = home / "project-collide"
        project4.mkdir()
        write_agent(agent4, {"defaultProjectTrust": "never",
                             "packages": [str(pkg_a), str(pkg_b)]})
        r4, resp4, _ = rpc(bin_path, home, agent4, project4,
                           [{"id": "c1", "type": "get_commands"}], timeout)
        cs4 = command_summary(resp4) if r4.returncode == 0 else []
        collision = {"winner": None, "loser": None, "warning_visible": None,
                     "skill_commands": names(cs4, "skill"),
                     "rpc_rc": r4.returncode}
        if isinstance(cs4, list):
            for c in cs4:
                if c.get("source") == "skill" and c.get("name") == SKILL_ONE:
                    p = (c.get("sourceInfo") or {}).get("path", "")
                    if "pkgA" in p:
                        collision["winner"] = "A"
                        collision["loser"] = "B"
                    elif "pkgB" in p:
                        collision["winner"] = "B"
                        collision["loser"] = "A"
        if tmux_available():
            session = "pi-probe-" + uuid.uuid4().hex[:8]
            try:
                screen = tmux_start(session, home, agent4, project4, bin_path,
                                    "[Skill warnings]", timeout)
                collision["interactive_warning"] = (
                    '"one" collision' in screen and "pkgA" in screen
                    and "pkgB" in screen and "skipped" in screen)
                collision["warning_visible"] = collision["interactive_warning"]
            finally:
                tmux_stop(session)
        else:
            collision["unmeasured"] = "tmux unavailable; collision warning surface not captured"
        out["collision"] = collision

        # 5. Reload keeps one registration and adds a new skill on disk.
        log_reload = home / "reload-log.jsonl"
        reload_ext = f"""import type {{ ExtensionAPI }} from "@earendil-works/pi-coding-agent";
import fs from "node:fs";
let n = 0;
const LOG = {json.dumps(str(log_reload))};
export default function (pi: ExtensionAPI) {{
  n++;
  fs.appendFileSync(LOG, JSON.stringify({{ event: "factory", n }}) + "\\n");
  pi.registerCommand("probe-reload", {{
    description: "reload probe", handler: async () => {{}},
  }});
  pi.on("session_start", async (event) => {{
    fs.appendFileSync(LOG, JSON.stringify({{
      event: "session_start", reason: event.reason,
      commands: pi.getCommands().map((c: any) => c.name).sort(),
    }}) + "\\n");
  }});
}}
"""
        pkg_reload = make_package(home / "fixtures" / "pkg-reload", "probe-reload",
                                  {"one": ("startup skill", "ONE-BODY")}, reload_ext)
        agent5 = home / "agent-reload"
        project5 = home / "project-reload"
        project5.mkdir()
        write_agent(agent5, {"defaultProjectTrust": "never", "packages": [str(pkg_reload)]})
        reload_out = {"interactive": False}
        if tmux_available():
            session = "pi-probe-" + uuid.uuid4().hex[:8]
            try:
                screen0 = tmux_start(session, home, agent5, project5, bin_path,
                                     "one", timeout)
                reload_out["interactive"] = "\n[Skills]" in ("\n" + screen0) or \
                    "[Skills]" in screen0
                # Add a skill while Pi is running; reload should discover it.
                new = pkg_reload / "skills" / "two"
                new.mkdir(parents=True)
                (new / "SKILL.md").write_text(
                    skill_text("two", "added after start", "TWO-BODY"), encoding="utf-8")
                tmux_send(session, "/reload")
                deadline = time.time() + timeout
                screen1 = screen0
                while time.time() < deadline:
                    cap = subprocess.run(["tmux", "capture-pane", "-p", "-t", session],
                                         capture_output=True, text=True)
                    screen1 = cap.stdout
                    if "two" in screen1 and "Reloaded" in screen1:
                        break
                    time.sleep(0.2)
                reload_out["skill_added_after_reload_seen"] = "two" in screen1
                reload_out["reload_text_seen"] = "Reloaded" in screen1
            finally:
                tmux_stop(session)
            records = []
            if log_reload.is_file():
                for line in log_reload.read_text(encoding="utf-8").splitlines():
                    try:
                        records.append(json.loads(line))
                    except ValueError:
                        pass
            starts = [x for x in records if x.get("event") == "session_start"]
            factories = [x for x in records if x.get("event") == "factory"]
            cmd_lists = [x.get("commands") for x in starts]
            reload_out.update({
                "factory_loads": len(factories),
                "session_reasons": [x.get("reason") for x in starts],
                "commands_per_session": cmd_lists,
                "single_registration_after_reload": (
                    len(starts) >= 2
                    and all(c.count("probe-reload") == 1 for c in cmd_lists)
                    and all(len(c) == len(set(c)) for c in cmd_lists)),
            })
        else:
            reload_out["unmeasured"] = "tmux unavailable; interactive reload not captured"
        out["reload"] = reload_out

        # 6. Broken extension: pi list still shows the package; RPC fails visibly.
        pkg_bad = make_package(
            home / "fixtures" / "pkg-broken", "probe-broken",
            {"one": ("broken pkg skill", "ONE-BODY")},
            """import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
export default function (_pi: ExtensionAPI) {
  throw new Error("deliberate probe extension failure");
}
""")
        agent6 = home / "agent-broken"
        project6 = home / "project-broken"
        (project6 / ".pi").mkdir(parents=True)
        (project6 / ".pi" / "settings.json").write_text("{}", encoding="utf-8")
        write_agent(agent6, {"defaultProjectTrust": "never", "packages": [str(pkg_bad)]})
        lst = run(bin_path, ["list"], home, timeout, cwd=project6, agent_dir=agent6,
                  expect=False, check=False)
        r6, resp6, _ = rpc(bin_path, home, agent6, project6,
                           [{"id": "c1", "type": "get_commands"}], timeout)
        err_text = ((lst.stderr or "") + "\n" + (r6.stderr or ""))
        cs6 = command_summary(resp6)
        out["extension_error"] = {
            "pi_list_rc": lst.returncode,
            "pi_list_shows_package": str(pkg_bad) in (lst.stdout or ""),
            "pi_list_warns": "Failed to load extension" in (lst.stderr or ""),
            "rpc_rc": r6.returncode,
            "rpc_detected": (r6.returncode != 0
                             and "Failed to load extension" in (r6.stderr or "")),
            "rpc_loaded_skill": bool(cs6 and SKILL_ONE in names(cs6, "skill")),
            "error_names_failure": "deliberate probe extension failure" in err_text,
        }

        # 7. Read tool truncation vs explicit /skill:<name> expansion.
        out["read_limits"] = measure_read_limits(bin_path, home, timeout)
        big_body = "a" * 52000 + "\n" + TAIL_SENTINEL
        exp_log = home / "expansion-log.json"
        pkg_exp = make_package(home / "fixtures" / "pkg-expand", "probe-expand",
                               {"big": ("large body", big_body)},
                               aborting_extension(exp_log))
        agent7 = home / "agent-expand"
        project7 = home / "project-expand"
        project7.mkdir()
        write_agent(agent7, {"defaultProjectTrust": "never", "packages": [str(pkg_exp)],
                             "defaultModel": "dummy", "defaultProvider": "probe"})
        (agent7 / "models.json").write_text(json.dumps({"providers": {"probe": {
            "baseUrl": "http://127.0.0.1:18080/v1", "apiKey": "x",
            "api": "openai-completions",
            "models": [{"id": "dummy", "name": "Dummy",
                        "cost": {"input": 0, "output": 0, "cacheRead": 0,
                                 "cacheWrite": 0},
                        "contextWindow": 128000, "maxTokens": 4096}]}}}),
            encoding="utf-8")
        r7, _resp7, _ = rpc(bin_path, home, agent7, project7,
                            [{"id": "p1", "type": "prompt",
                              "message": "/" + SKILL_CMD + "big EXTRA-ARG"}], timeout,
                            extra_args=("--model", "probe/dummy"))
        expansion = {"rpc_rc": r7.returncode, "hook_ran": exp_log.is_file()}
        if exp_log.is_file():
            try:
                info = json.loads(exp_log.read_text(encoding="utf-8"))
                expansion.update({
                    "message_type": info.get("messageType"),
                    "expanded_length": info.get("length"),
                    "carries_tail_past_read_limit": info.get("hasTail"),
                    "extra_arg_present": info.get("hasExtra"),
                    "skill_tag_present": info.get("hasSkillTag"),
                })
            except ValueError:
                expansion["error"] = "extension log was not JSON"
        else:
            expansion["error"] = "before_agent_start hook did not run"
        out["expansion"] = expansion

        # 8. Interactive vs RPC surfaces measured.
        out["surfaces"] = {
            "rpc_commands_listed": out["rpc_commands"],
            "rpc_reload_listed": "reload" in out["rpc_commands"],
            "interactive_reload_supported": bool(out["reload"].get("reload_text_seen")),
            "interactive_collision_warning_visible": bool(collision.get("warning_visible")),
            "rpc_collision_warning_visible": any(
                "collision" in line for line in (r.stderr or "").splitlines()),
            "rpc_lists_skill_and_extension_commands": bool(
                SKILL_ONE in out["rpc_commands"] and "probe-hello" in out["rpc_commands"]),
        }
        out["unmeasured"] = {
            "model_behavior": "requires a signed-in provider and a bounded live run",
        }
        return finish(out, home, redact_home)
    finally:
        shutil.rmtree(home, ignore_errors=True)


def finish(out, home, redact_home):
    if redact_home:
        return sanitize(out, home)
    out["redacted"] = False
    return out


REPO_ROOT = Path(__file__).resolve().parents[2]
BUILT_DEFAULT = REPO_ROOT / "packages" / "pi"
LIVE_SCHEMA = "pi-live-trace.v1"
MANDATORY = ("planning", "pending_owner", "red", "green", "tick", "tick",
             "early_stop", "reviewer_finding", "repair", "overlap",
             "compaction", "handoff", "finish", "control")
HANDOFF_ID = re.compile(r"h-[0-9a-f]{20}$")
REVIEWER_TOOLS = ["read", "grep", "find", "ls"]


def tree_digest(root):
    import hashlib
    h = hashlib.sha256()
    for p in sorted(Path(root).rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts or p.suffix in (".pyc", ".pyo"):
            continue
        rel = p.relative_to(root).as_posix()
        h.update(rel.encode() + b"\0" + hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def validate_trace(trace, expected=None):
    """Return (ok, problems, missing) for a Pi live-qualification trace.

    Pure function: never invokes a model or a paid call.
    """
    try:
        return _validate_trace(trace, expected)
    except Exception as e:
        return False, [f"malformed trace: {type(e).__name__}: {e}"], list(MANDATORY)


def _validate_trace(trace, expected=None):
    problems, missing = [], []
    if not isinstance(trace, dict) or trace.get("schema") != LIVE_SCHEMA:
        return False, ["trace schema is not " + LIVE_SCHEMA], list(MANDATORY)
    art = trace.get("artifact") if isinstance(trace.get("artifact"), dict) else {}
    origin = trace.get("origin") if isinstance(trace.get("origin"), dict) else {}
    if not isinstance(art.get("version"), str) or not art.get("version"):
        problems.append("artifact version is missing")
    if not isinstance(art.get("sha256"), str) or len(art.get("sha256", "")) != 64:
        problems.append("artifact sha256 is missing or malformed")
    if expected:
        if art.get("version") != expected.get("version"):
            problems.append("stale origin: artifact version differs from the built/installed version")
        if art.get("sha256") != expected.get("sha256"):
            problems.append("stale origin: artifact sha256 differs from the built artifact")
        if origin.get("version") not in (None, expected.get("version")):
            problems.append("stale origin: trace origin version differs")
    if origin.get("host") != "pi":
        problems.append("origin host is not pi")
    if not isinstance(origin.get("workspace"), str) or not origin.get("workspace"):
        problems.append("origin workspace is missing")
    events = trace.get("events")
    if not isinstance(events, list) or not events:
        return False, problems + ["events list is missing or empty"], list(MANDATORY)
    by_kind = {}
    for e in events:
        if isinstance(e, dict) and isinstance(e.get("event"), str):
            by_kind.setdefault(e["event"], []).append(e)
    required = {}
    for name in MANDATORY:
        required[name] = required.get(name, 0) + 1
    duplicates = []
    for name, need in required.items():
        got = len(by_kind.get(name, []))
        if got < need:
            missing.append(name if need == 1 else f"{name} (need {need}, got {got})")
        elif got > need:
            duplicates.append(f"{name} (need {need}, got {got})")
    if missing:
        problems.append("missing mandatory event(s): " + ", ".join(sorted(set(missing))))
    if duplicates:
        problems.append("duplicate singleton event(s): " + ", ".join(sorted(duplicates)))

    def one(name):
        rows = by_kind.get(name) or []
        return rows[0] if rows and isinstance(rows[0], dict) else {}

    if by_kind.get("planning"):
        p = one("planning")
        if not (p.get("source") or p.get("plan")):
            problems.append("planning has no plan/source evidence")
        if p.get("forged") is True:
            problems.append("planning event is forged")
    if by_kind.get("pending_owner"):
        p = one("pending_owner")
        if p.get("answered") is not True or not p.get("question"):
            problems.append("pending owner question was not answered and recorded")
    red = one("red")
    green = one("green")
    if by_kind.get("red"):
        if red.get("result") != "failed" or red.get("exit") in (0, None) or not red.get("id"):
            problems.append("RED event needs a failed run with nonzero exit and an id")
        if red.get("forged") is True:
            problems.append("RED event is forged")
    if by_kind.get("green"):
        if green.get("result") != "passed" or green.get("after_red") != red.get("id"):
            problems.append("forged success: GREEN is not a passing rerun of the RED test")
        if not green.get("commit") or green.get("forged") is True:
            problems.append("forged success: GREEN lacks commit evidence")
    ticks = [e for e in by_kind.get("tick", []) if isinstance(e, dict)]
    if len(ticks) >= 2:
        for t in ticks[:2]:
            before, after = t.get("bar_before"), t.get("bar_after")
            if not isinstance(before, str) or not isinstance(after, str) or before == after:
                problems.append("unchanged bar: a tick did not change the progress row")
            if t.get("forged") is True:
                problems.append("tick event is forged")
        if not all(isinstance(t.get("task"), str) for t in ticks[:2]) or \
                not ({t.get("task") for t in ticks[:2]} >= {"1.1", "1.2"}):
            problems.append("separate task ticks 1.1 and 1.2 were not both observed")
        if ticks[0].get("bar_after") != ticks[1].get("bar_before"):
            problems.append("progress rows are not contiguous across separate ticks")
    if by_kind.get("early_stop"):
        e = one("early_stop")
        if (e.get("decision") != "continue"
                or e.get("hook") not in ("agent_before_settle", "plan-continue")
                or e.get("count") != 1):
            problems.append("early stop did not produce exactly one bounded continuation")
    if by_kind.get("reviewer_finding"):
        r = one("reviewer_finding")
        if r.get("role") != "code-reviewer" or r.get("tools") != REVIEWER_TOOLS:
            problems.append("failed reviewer: review was not isolated to read/grep/find/ls")
        if r.get("independent") is not True or r.get("failed_reviewer") is True:
            problems.append("failed reviewer: reviewer was not fresh/independent or failed")
        f = r.get("finding")
        if not isinstance(f, dict) or not (f.get("file") and f.get("defect")):
            problems.append("failed reviewer: no seeded-reviewer finding recorded")
    if by_kind.get("repair"):
        rp = one("repair")
        if not rp.get("finding_id") or rp.get("reviewer_recheck") != "passed":
            problems.append("reviewer repair was not rechecked against the finding")
    if by_kind.get("overlap"):
        o = one("overlap")
        workers = o.get("workers")
        if (not isinstance(workers, list) or not all(isinstance(w, str) for w in workers)
                or len(set(workers)) < 2):
            problems.append("leaked worker: overlap did not record two distinct workers")
        if o.get("disjoint") is not True or o.get("joined") is not True or o.get("cancelled") is not True:
            problems.append("leaked worker: workers were not disjoint, joined and cancelled")
        if o.get("leaked") is True or o.get("contains_parent_secret") is True:
            problems.append("leaked worker: worker saw parent secret or survived cleanup")
    if by_kind.get("compaction"):
        c = one("compaction")
        if not c.get("boundary") or c.get("next_request_card") is not True:
            problems.append("compaction did not deliver the card before the next request")
        if c.get("injected_twice") is True or c.get("trigger") != "automatic":
            problems.append("compaction boundary was duplicated or manual/fixture only")
    if by_kind.get("handoff"):
        h = one("handoff")
        if not isinstance(h.get("envelope"), str) or not HANDOFF_ID.match(h.get("envelope", "")):
            problems.append("handoff envelope id is missing or malformed")
        if h.get("checkpoint") is not True or h.get("verified") is not True or h.get("accepted") is not True:
            problems.append("handoff was not checkpointed, verified and accepted once")
    if by_kind.get("finish"):
        f = one("finish")
        if f.get("state") != "complete" or f.get("plan_closed") is not True:
            problems.append("finish did not end a closed plan in the complete state")
    if by_kind.get("control"):
        c = one("control")
        if c.get("extension_enabled") is not False or c.get("bar_present") is not False:
            problems.append("extension-disabled control still showed the plugin bar")
        if c.get("hook_auto_continue") is not False:
            problems.append("extension-disabled control still auto-continued")
    return (not problems), problems, sorted(set(missing))


def live_gate(trace, expected, invoke):
    """Validate before any paid call; invoke only after a clean trace."""
    ok, problems, missing = validate_trace(trace, expected)
    if not ok:
        return {"ok": False, "invoked": False, "problems": problems, "missing": missing}
    result = invoke()
    return {"ok": True, "invoked": True, "problems": [], "missing": [], "result": result}


def read_built_artifact(built):
    """Return the package.json mapping of a built Pi package, or raise ProbeError."""
    built = Path(built)
    if not built.is_dir() or not (built / "package.json").is_file():
        raise ProbeError(f"wrong source: {built} is not a directory with package.json")
    try:
        manifest = json.loads((built / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ProbeError(f"wrong source: package.json cannot be read: {e}")
    if not isinstance(manifest, dict) or not isinstance(manifest.get("version"), str):
        raise ProbeError("wrong source: package.json must be an object with a version")
    return manifest


def project_scopes_package(project, built):
    settings = Path(project) / ".pi" / "settings.json"
    if not settings.is_file():
        return False, "project has no .pi/settings.json"
    try:
        doc = json.loads(settings.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return False, f"project settings are unreadable: {e}"
    packages = doc.get("packages") if isinstance(doc, dict) else None
    if not isinstance(packages, list):
        return False, "project settings have no packages list"
    built_real = str(Path(built).resolve())
    for item in packages:
        source = item.get("source") if isinstance(item, dict) else item
        if not isinstance(source, str):
            continue
        if Path(source).is_absolute() and str(Path(source).resolve()) == built_real:
            return True, ""
        if not Path(source).is_absolute():
            cand = (Path(project) / ".pi" / source).resolve()
            if str(cand) == built_real:
                return True, ""
    return False, "project .pi/settings.json does not scope the built package"


def probe_live(bin_path, timeout, source, redact_home, project=None):
    """Bounded live-qualification preflight; never claims a paid run happened.

    The paid two-stage exercise is only authorized with an existing signed-in profile
    and a disposable project scoping this package (PI_LIVE_ALLOW=1 and PI_LIVE_PROJECT
    or --project); credentials are never read into or copied to a clean HOME. Without
    that authorization the report is honestly status "blocked" and live_exercise
    "not-run".
    """
    built = Path(source) if source else BUILT_DEFAULT
    manifest = read_built_artifact(built)
    try:
        shown_path = "<repo>/" + str(built.resolve().relative_to(REPO_ROOT.resolve()))
    except ValueError:
        shown_path = "<plugin>"
    out = {"case": "live", "schema": LIVE_SCHEMA, "attempted_live": False,
           "live_exercise": "not-run", "artifact": {
        "path": shown_path,
        "version": manifest["version"],
        "sha256": tree_digest(built)}, "checks": {}, "status": "blocked", "reasons": []}
    ver_home = Path(tempfile.mkdtemp(prefix="pi-live-"))
    try:
        try:
            version = run(bin_path, ["--version"], ver_home, timeout).stdout.strip()
            out["checks"]["bin"] = {"version": version, "ok": True}
        except ProbeError as e:
            out["checks"]["bin"] = {"ok": False, "error": str(e)}
            out["reasons"].append("pi binary unavailable")
            return finish(out, str(Path.home()), redact_home)
    finally:
        shutil.rmtree(ver_home, ignore_errors=True)
    out["checks"]["tmux"] = {"available": bool(shutil.which("tmux"))}
    if not shutil.which("tmux"):
        out["reasons"].append("tmux is unavailable for the interactive capture")
    live_project = project or os.environ.get("PI_LIVE_PROJECT")
    allowed = os.environ.get("PI_LIVE_ALLOW") == "1"
    if not live_project or not allowed:
        out["reasons"].append(
            "bounded live exercise was not run: requires PI_LIVE_ALLOW=1 and "
            "PI_LIVE_PROJECT (or --project) naming a disposable project whose "
            ".pi/settings.json scopes this package; use the existing host-managed "
            "signed-in profile and never copy auth files into a clean HOME")
    else:
        real_home = Path.home().resolve()
        proj = Path(live_project).resolve()
        agent_root = Path(os.environ.get("PI_CODING_AGENT_DIR")
                          or (real_home / ".pi" / "agent")).resolve()
        auth_marker = (agent_root / "auth.json").is_file()
        out["checks"]["existing_sign_in"] = {"profile": "<agent-dir>",
                                             "marker_present": auth_marker}
        if not proj.is_dir():
            out["reasons"].append("refused: PI_LIVE_PROJECT is not an existing disposable project directory")
        elif proj == real_home or str(proj).startswith(str(real_home) + "/"):
            out["reasons"].append("refused: PI_LIVE_PROJECT is inside the user's real home, not disposable")
        else:
            scoped, why = project_scopes_package(proj, built)
            out["checks"]["project_scope"] = {"scoped": scoped, "path": "<project>"}
            if not scoped:
                out["reasons"].append("refused: " + why)
            elif not auth_marker:
                out["reasons"].append(
                    "refused: existing host-managed sign-in marker was not found; "
                    "refusing to create or copy credentials into a clean HOME")
            elif not shutil.which("tmux"):
                out["reasons"].append("refused: tmux is required for the bounded exercise")
            else:
                out["status"] = "ready"
                out["notes"] = [
                    "paid exercise must be time-boxed to 15 minutes per host and one parent "
                    "run plus its required children and successor",
                    "scope the package to the disposable project with --approve and record "
                    "the 14 mandatory events in a trace, then validate it with --trace",
                ]
    if out["status"] != "ready" and not out["reasons"]:
        out["reasons"].append("live qualification preconditions were not met")
    return finish(out, str(Path.home()), redact_home)


PANE_STAGE = "Stage 1 (gate 0/1): Draw the pane"
PANE_BUTTON = "[ Plan ]"


def pane_screen(bed, bin_path, root, name, package, cols, rows=45, more="", args=()):
    """Pi's default screen on a fresh repo with a plan in flight, once its commands are in."""
    ws, home, agent = bed.repo(root / name, more=more), root / f"home-{name}", root / f"agent-{name}"
    write_agent(agent, {"defaultProjectTrust": "never", "packages": [str(package)]})
    env = base_env(home, agent, {"TERM": "xterm-256color", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"})
    return ws, bed.Screen(f"pi-{name}", [bin_path, "--offline", "--no-mcp", *args], ws, env, cols, rows)


def pane_beside(bed, bin_path, root, package, check):
    ws, s = pane_screen(bed, bin_path, root, "wide", package, 140)
    opened = lambda t: PANE_STAGE in t
    closed = lambda t: PANE_STAGE not in t
    try:
        if not check(s.until("Second thing", 20), "at 140 columns the widget is above the editor", s.text()):
            return
        s.slash("plan-view")
        got = s.until(opened, 8)
        if not check(got and bed.column(got, PANE_STAGE) > 70 and bed.column(got, "[done] Task 1.1: First thing") > 70,
                     "/plan-view draws the stage and its tasks at the right of the screen", s.text()):
            return
        s.type("typed while open")
        got = s.text()
        check(0 <= bed.column(got, "typed while open") < 60 and opened(got),
              "typed text is in the editor while the pane is open", got)
        bed.tick(ws)
        check(s.until("[done] Task 1.2: Second thing", 6), "the tick shows within 6 s", s.text())
        s.erase(len("typed while open"))
        s.slash("plan-view focus")
        check(s.until("q close", 5), "/plan-view focus gives the pane the keyboard", s.text())
        s.type("j")
        s.keys("Escape")
        s.until(lambda t: "q close" not in t, 5)
        s.type("back in the editor")
        got = s.text()
        check("jback" not in got and 0 <= bed.column(got, "back in the editor") < 60 and opened(got),
              "after Esc typed text is in the editor again, with the pane still shown", got)
        s.erase(len("back in the editor"))
        s.slash("plan-view")
        check(s.until(closed, 5), "a second /plan-view closes the pane", s.text())
        s.slash("plan-view focus")
        s.until("q close", 8)
        s.keys("q")
        check(s.until(closed, 5), "q in the pane closes it", s.text())
        s.slash("plan-view")
        s.until(opened, 8)
        s.slash("reload")
        check(s.until(closed, 10), "a reload closes the pane", s.text())
        time.sleep(1)
        s.slash("plan-view")
        check(s.until(opened, 8), "after a reload one /plan-view opens it again", s.text())
    finally:
        s.close()


def pane_clicks(bed, bin_path, root, package, check):
    """The bar's own button, in fullscreen mode: Pi's default."""
    _ws, s = pane_screen(bed, bin_path, root, "clicks", package, 140)
    opened, closed = (lambda t: PANE_STAGE in t), (lambda t: PANE_STAGE not in t)
    try:
        if not check(s.until("Second thing " + PANE_BUTTON, 20), "the bar's first row ends in [ Plan ]", s.text()):
            return
        s.click(PANE_BUTTON)
        got = s.until(opened, 8)
        if not check(got and bed.column(got, PANE_STAGE) > 70, "a click on [ Plan ] opens the pane at the right", s.text()):
            return
        s.type("typed after a click")
        got = s.text()
        check(0 <= bed.column(got, "typed after a click") < 60 and opened(got),
              "text typed after the click is in the editor", got)
        s.erase(len("typed after a click"))
        s.click(PANE_BUTTON)
        check(s.until(closed, 5), "a second click closes the pane", s.text())
        s.click(PANE_BUTTON)
        s.until(opened, 8)
        s.slash("plan-view")
        check(s.until(closed, 5), "/plan-view closes a pane the button opened", s.text())
        s.slash("plan-view")
        s.until(opened, 8)
        s.click(PANE_BUTTON)
        check(s.until(closed, 5), "a click closes a pane /plan-view opened", s.text())
        for what, act in (("a click on the rest of the row", lambda: s.click("Second thing")),
                          ("text selected from the row onto the button", lambda: s.drag("1/2 (50%)", PANE_BUTTON)),
                          ("a right click on the button", lambda: s.click(PANE_BUTTON, 2)),
                          ("a middle click on the button", lambda: s.click(PANE_BUTTON, 1))):
            act()
            time.sleep(1)
            if not check(closed(s.text()), what + " opens nothing", s.text()):
                s.click(PANE_BUTTON)
                time.sleep(1)
        s.click(PANE_BUTTON)
        check(s.until(PANE_STAGE, 5), "after all that a click still opens it", s.text())
    finally:
        s.close()


def pane_regular(bed, bin_path, root, package, check):
    """In regular mode the terminal owns the mouse: no button, and the command as before."""
    _ws, s = pane_screen(bed, bin_path, root, "regular", package, 140, args=("--tui-mode", "regular"))
    try:
        got = s.until("Second thing", 20)
        if not check(got and "[ Plan" not in got, "in regular mode the bar is drawn with no button", s.text()):
            return
        s.slash("plan-view")
        check(s.until(PANE_STAGE, 8), "in regular mode /plan-view opens the pane", s.text())
    finally:
        s.close()


def pane_short(bed, bin_path, root, package, check):
    """In 24 rows, with a plan longer than the pane, a six-line prompt stays clear of it."""
    ws, s = pane_screen(bed, bin_path, root, "short", package, 140, 24, bed.LONG)
    try:
        s.until("Second thing", 20)
        s.slash("plan-view")
        s.until("Plan view", 8)
        words = [f"word{n:03d}" for n in range(1, 104)]
        s.type(" ".join(words))
        got = s.text()
        check("Plan view" in got and all(w in got for w in words),
              "in 24 rows a six-line prompt is not covered by the pane", got)
    finally:
        s.close()


def pane_centred(bed, bin_path, root, package, check):
    ws, s = pane_screen(bed, bin_path, root, "narrow", package, 90)
    try:
        s.until("Second thing", 20)
        s.slash("plan-view")
        got = s.until(PANE_STAGE, 8)
        if not check(got and "Esc close" in got and bed.column(got, PANE_STAGE) < 30,
                     "at 90 columns the centred overlay opens", s.text()):
            return
        bed.tick(ws)
        check(s.until("[done] Task 1.2: Second thing", 6), "the centred overlay shows the tick within 6 s", s.text())
        s.keys("Escape")
        check(s.until(lambda t: PANE_STAGE not in t, 5), "Esc closes the centred overlay", s.text())
        s.type("typed after")
        check("typed after" in s.text(), "the editor has the keyboard back", s.text())
    finally:
        s.close()


def probe_pane(bin_path, source):
    missing = [name for name, path in (("pi", shutil.which(bin_path)), ("tmux", shutil.which("tmux"))) if not path]
    if missing:
        print(f"NOT CHECKED: {' and '.join(missing)} not installed")
        return 3
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import pane_bed as bed
    package = Path(source or BUILT_DEFAULT).resolve()
    check = bed.Checks()
    with tempfile.TemporaryDirectory(prefix="pi-pane.", ignore_cleanup_errors=True) as t:
        try:
            with ThreadPoolExecutor(5) as pool:
                for f in [pool.submit(case, bed, shutil.which(bin_path), Path(t), package, check)
                          for case in (pane_beside, pane_clicks, pane_regular, pane_centred, pane_short)]:
                    f.result()
        except bed.BedError as e:
            raise ProbeError(str(e)) from None
    print("pi-probe: pane — " + (f"{check.failed} failed" if check.failed else "every check held"))
    return 1 if check.failed else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--case", required=True, help="loader, live or pane")
    ap.add_argument("--bin", default=shutil.which("pi") or "pi")
    ap.add_argument("--timeout", type=float, default=60)
    ap.add_argument("--source", help="measure this package directory instead of fixtures")
    ap.add_argument("--trace", help="analyze a recorded live trace (JSON) without any paid call")
    ap.add_argument("--project", help="disposable project directory scoping the package for a live run")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.case not in ("loader", "live", "pane"):
        ap.error(f"unknown case {args.case!r}; choose loader, live or pane")
    if args.case == "pane":
        try:
            return probe_pane(args.bin, args.source)
        except ProbeError as e:
            print(f"pi-probe: {e}", file=sys.stderr)
            return 1
    if args.case == "live":
        if args.trace:
            try:
                trace = json.loads(Path(args.trace).read_text(encoding="utf-8"))
                built = Path(args.source) if args.source else BUILT_DEFAULT
                manifest = read_built_artifact(built)
                expected = {"version": manifest["version"],
                            "sha256": tree_digest(built)}
                ok, problems, missing = validate_trace(trace, expected)
            except (OSError, ValueError, ProbeError) as e:
                print(f"pi-probe: {e}", file=sys.stderr)
                return 1
            result = {"case": "live-trace", "ok": ok, "problems": problems, "missing": missing}
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0 if ok else 1
        try:
            result = probe_live(args.bin, args.timeout, args.source, True, args.project)
        except ProbeError as e:
            print(f"pi-probe: {e}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(result, indent=2, sort_keys=True))
        else:
            print(f"pi-probe: live {result.get('status')} — "
                  f"version={result.get('artifact', {}).get('version')} "
                  f"reasons={' | '.join(result.get('reasons', []))}")
        return 0 if result.get("status") == "passed" else 1
    try:
        result = probe_loader(args.bin, args.timeout, args.source, True)
    except ProbeError as e:
        print(f"pi-probe: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        comp = result.get("components", {})
        print(f"pi-probe: pi {result.get('version')} — "
              f"skills={comp.get('skills')} commands={comp.get('extension_commands')} "
              f"tools={len(comp.get('tools_at_session_start', []))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
