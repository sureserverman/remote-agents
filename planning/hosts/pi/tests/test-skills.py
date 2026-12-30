#!/usr/bin/env python3
"""Instruction-reachability suite for the built Pi package.

    python3 hosts/pi/tests/test-skills.py

Checks the generated tree (packages/pi), not the sources:
  - all 11 skill names load with frontmatter matching their folder, the extension entry
    is present, and installed Pi 1.11.0 lists every skill command plus planning-diagnose;
  - the measured read limits are 51200 bytes and 2000 lines, explicit `/skill:<name>`
    expansion carries a body past the read limit in full, every built SKILL.md fits both
    limits, and each closing tail line sits inside the loaded prefix;
  - every core H2/H3 heading survives in the built tree, with owner decisions, task
    ticks, proof, review, demo, handoff and master close-out semantics retained;
  - every shipped script and reference target named by instructions exists (only the
    known illustrative example links are exempt);
  - every skill carries the owner-question wait rule: ask with the shipped `ask_owner`
    tool, wait for the answer, persist the pending question in non-interactive runs, and
    never treat timeout or cancellation as consent; the installed extension lists that
    tool in `/planning-diagnose`;
  - other hosts' tool names, Claude-only paths and unprefixed `/planning:` ids do not
    leak into the shipped instructions; the stack-routing table names the shipped roles;
  - the local design example pack validates reproducibly (including from a path with a
    space) and a missing pack fails; plan-migrate snapshot + verify passes.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve()
REPO = next(d for d in HERE.parents if (d / "build" / "build.py").is_file())
OUT = REPO / "packages" / "pi"
PROBE = REPO / "scripts" / "probes" / "pi-probe.py"
LIMIT_BYTES = 51200
LIMIT_LINES = 2000
SKILL_CMD = "skill" + ":"
SKILLS = ("applying-design-handoff", "architecting-projects", "backlog", "brainstorming",
          "decisions", "executing-plans", "honest-gates", "migrating-plans",
          "planning-projects", "project-maturity", "workflow-spec")
AGENTS = ("architecture-researcher", "code-reviewer", "design-handoff-reproducer",
          "goal-evaluator", "general-worker")
EXAMPLE_LINKS = {
    "skills/workflow-spec/SKILL.md": {"skills/workflow-spec/auth.md"},
    "skills/planning-projects/references/plan-parser.md": {
        "skills/planning-projects/references/name.md"},
}
FORBIDDEN = (
    "AskUserQuestion", "ask_question", "run_command", "read_file", "write_file",
    "edit_file", "send_message", "invoke_subagent", "manage_subagents", "TodoWrite",
    "TaskStop", "WebSearch", "WebFetch", "search_web", "subagent_type", "planning:",
    "/planning:", "CLAUDE_", "~/.claude", "Bash", "core/skills/",
    "ctx.ui.select", "ctx.ui.input", "host's question tool",
)
FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


def frontmatter(text):
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---", 4)
    return yaml.safe_load(text[4:end]) if end > 0 else {}


def headings(text):
    return {l.strip() for l in text.splitlines() if re.match(r"^#{2,3} ", l)}


def norm(text):
    return " ".join(text.split())


def resolve_targets(rel, text):
    base = Path(rel).parent
    out = set()
    for m in re.finditer(r"<planning-plugin>/((?:skills|lib|hooks|references|scripts)/[A-Za-z0-9_./-]+)",
                         text):
        out.add(m.group(1))
    for m in re.finditer(r"\]\(([^)\s#]+)(?:#[^)]*)?\)", text):
        raw = m.group(1)
        if raw.startswith(("http:", "https:", "mailto:", "#")):
            continue
        if raw.endswith((".py", ".sh", ".md")):
            out.add(os.path.normpath(str(base / raw)))
    for m in re.finditer(r"`((?:skills|lib|hooks|references|scripts)/[A-Za-z0-9_./-]+\.(?:py|sh|md))`",
                         text):
        raw = m.group(1)
        cands = [raw, os.path.normpath(str(base / raw))]
        out.add(next((c for c in cands if (OUT / c).exists()), raw))
    for m in re.finditer(r"`((?:\.\./)+[A-Za-z0-9_./-]+\.(?:py|sh|md))`", text):
        raw = os.path.normpath(str(base / m.group(1)))
        if not raw.startswith(".."):
            out.add(raw)
    return {r for r in out if r and r.split("/")[0] in
            ("skills", "lib", "hooks", "references", "scripts")}


def loader_commands():
    """(commands, diagnostic text) reported by installed Pi, or None if pi is absent."""
    pi = shutil.which("pi")
    if not pi:
        return None
    with tempfile.TemporaryDirectory() as t:
        home = Path(t) / "home"
        (home / "tmp").mkdir(parents=True)
        agent = Path(t) / "agent"
        agent.mkdir()
        project = Path(t) / "project"
        project.mkdir()
        (agent / "settings.json").write_text(json.dumps({
            "defaultProjectTrust": "never", "packages": [str(OUT)]}), encoding="utf-8")
        env = {"HOME": str(home), "PI_CODING_AGENT_DIR": str(agent),
               "TMPDIR": str(home / "tmp"), "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
               "TERM": "dumb", "PI_OFFLINE": "1",
               "LANG": os.environ.get("LANG", "C.UTF-8")}
        payload = (json.dumps({"id": "c1", "type": "get_commands"}) + "\n"
                   + json.dumps({"id": "p1", "type": "prompt",
                                 "message": "/planning-diagnose"}) + "\n")
        r = subprocess.run([pi, "--offline", "--no-mcp", "--mode", "rpc", "--no-session"],
                           cwd=project, env=env, input=payload,
                           capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            return ("error", r.stderr[-400:])
        names, diag = [], ""
        for line in r.stdout.splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("type") == "response" and rec.get("id") == "c1" \
                    and rec.get("success") and isinstance(rec.get("data"), dict):
                names = [c.get("name") for c in rec["data"].get("commands", [])]
            if rec.get("type") == "extension_ui_request" \
                    and isinstance(rec.get("message"), str):
                diag += rec["message"] + "\n"
        return names, diag


def main():
    check("built Pi output exists", OUT.is_dir(), str(OUT))
    if not OUT.is_dir():
        return 1
    check("all 11 skill names ship", sorted(
        p.parent.name for p in (OUT / "skills").glob("*/SKILL.md")) == sorted(SKILLS))
    for s in SKILLS:
        fm = frontmatter((OUT / "skills" / s / "SKILL.md").read_text())
        check(f"skill {s}: frontmatter name matches its folder and description is present",
              fm.get("name") == s and isinstance(fm.get("description"), str) and fm["description"])

    host_yaml = yaml.safe_load((REPO / "hosts" / "pi" / "host.yaml").read_text())
    check("host.yaml registers the measured load budgets 51200 bytes / 2000 lines",
          host_yaml.get("skill_load_max_bytes") == LIMIT_BYTES
          and host_yaml.get("skill_load_max_lines") == LIMIT_LINES,
          f"{host_yaml.get('skill_load_max_bytes')} / {host_yaml.get('skill_load_max_lines')}")

    loaded = loader_commands()
    if loaded is None:
        print("SKIP  pi is not installed — real loader command check skipped")
    elif isinstance(loaded, tuple) and len(loaded) == 2 and loaded[0] == "error":
        check("installed pi lists commands from the built package", False, loaded[1])
    else:
        commands, diag = loaded
        expected = {SKILL_CMD + s for s in SKILLS} | {"planning-diagnose"}
        check("installed pi lists all 11 skill commands and planning-diagnose",
              expected <= set(commands or []), f"missing {sorted(expected - set(commands or []))}")
        check("planning-diagnose reports ask_owner and planning_dispatch registered in the extension",
              "ask_owner" in diag and "planning_dispatch" in diag
              and "tools:" in diag and "helpers: reachable" in diag,
              diag[-300:] or "no extension_ui_request notify received")

    # Real limits: read truncation and explicit /skill:<name> expansion via the probe.
    if shutil.which("pi"):
        r = subprocess.run([sys.executable, "-B", str(PROBE), "--case", "loader", "--json"],
                           capture_output=True, text=True, timeout=180)
        try:
            probe = json.loads(r.stdout)
        except ValueError:
            probe = {}
        lim = probe.get("read_limits", {})
        check("probe measures installed read limits as 51200 bytes and 2000 lines",
              r.returncode == 0 and lim.get("max_bytes") == LIMIT_BYTES
              and lim.get("max_lines") == LIMIT_LINES, repr(lim))
        check("read sentinel loads within each limit and is dropped past it",
              lim.get("bytes_within", {}).get("loaded") is True
              and lim.get("bytes_past", {}).get("loaded") is False
              and lim.get("lines_within", {}).get("loaded") is True
              and lim.get("lines_past", {}).get("loaded") is False, repr(lim))
        exp = probe.get("expansion", {})
        check("explicit /skill:<name> expansion carries a body past 51200 bytes in full",
              exp.get("hook_ran") is True
              and exp.get("carries_tail_past_read_limit") is True
              and exp.get("extra_arg_present") is True
              and exp.get("expanded_length", 0) > LIMIT_BYTES, repr(exp))
    else:
        print("SKIP  pi is not installed — read-limit and expansion probe skipped")

    # Byte/line budgets and closing tails for every built skill.
    for s in SKILLS:
        p = OUT / "skills" / s / "SKILL.md"
        text = p.read_text()
        data = text.encode()
        lines = text.splitlines()
        check(f"skill {s}: body fits the 51200-byte read limit", len(data) <= LIMIT_BYTES,
              f"{len(data)} B")
        check(f"skill {s}: body fits the 2000-line read limit", len(lines) <= LIMIT_LINES,
              f"{len(lines)} lines")
        tail = lines[-1] if lines and text.strip() else ""
        off = len(text[:text.rstrip().rfind(tail)].encode()) if tail else -1
        line_off = len(text.rstrip().rsplit("\n", 1)[0].splitlines()) if tail else -1
        check(f"skill {s}: closing tail sits inside both loaded prefixes",
              bool(tail) and off < LIMIT_BYTES and line_off < LIMIT_LINES,
              f"line offset {line_off}, byte offset {off}")

    # Every core heading survives in the generated tree (host-only heading qualifiers
    # such as "Delegation (Claude Code only)" map to the host-neutral heading).
    missing_headings = []
    for s in SKILLS:
        core = (REPO / "core" / "skills" / s / "SKILL.md").read_text()
        got = headings((OUT / "skills" / s / "SKILL.md").read_text())
        want = {h.replace(" (Claude Code only)", "").replace(" (delegate by stack)", "") for h in headings(core)}
        lost = sorted(want - got)
        if lost:
            missing_headings.append(f"{s}: {lost}")
    check("every core H2/H3 heading survives in the built skills",
          not missing_headings, "; ".join(missing_headings[:4]))
    h1_problems = []
    for s in SKILLS:
        core = (REPO / "core" / "skills" / s / "SKILL.md").read_text()
        got = (OUT / "skills" / s / "SKILL.md").read_text()
        core_h1 = [l.strip() for l in core.splitlines() if l.startswith("# ")]
        got_lines = got.splitlines()
        for h in core_h1:
            if h not in got_lines:
                h1_problems.append(f"{s}: {h}")
    check("every core H1 heading survives as its own line in the built skills",
          not h1_problems, repr(h1_problems))

    all_text = norm(" ".join(p.read_text() for p in sorted(OUT.rglob("*.md"))
                             if p.name != "README.md"))
    for phrase in ("Owner decisions", "Stop conditions", "Stage gate", "Phase Close-out",
                   "Proof:", "review", "demo", "handoff", "master close-out",
                   "Status: [x]", "Red-Green"):
        check(f"built instructions retain {phrase!r} semantics", phrase in all_text)

    # Host-specific references retain the mandatory sections.
    required_sections = {
        "skills/executing-plans/references/session-handoff.md":
            ["The five stop rules", "The bounds", "On `continue`", "On `handoff`"],
        "skills/executing-plans/references/progress-state-file.md":
            ["Markers the bar can append", "When to call each operation"],
        "skills/executing-plans/references/stack-routing.md":
            ["Decision rule", "Routing table", "Keeping this table honest"],
    }
    for rel, headings_wanted in required_sections.items():
        got = norm((OUT / rel).read_text())
        miss = [h for h in headings_wanted if h not in got]
        check(f"{rel}: mandatory sections survive the host override", not miss, repr(miss))

    # Script and reference targets reachable from the generated tree.
    missing = []
    for p in sorted(OUT.rglob("*.md")):
        rel = p.relative_to(OUT).as_posix()
        if rel == "README.md":
            continue
        for target in sorted(resolve_targets(rel, p.read_text())):
            if target in EXAMPLE_LINKS.get(rel, set()) or "/tests/" in f"/{target}" \
                    or target == "scripts/run-tests.sh":
                continue
            if not (OUT / target).exists():
                missing.append(f"{rel}: {target}")
    check("every shipped script and reference target exists", not missing,
          "; ".join(missing[:8]))

    # Question waits and negative contract examples in every skill trunk.
    for s in SKILLS:
        raw = (OUT / "skills" / s / "SKILL.md").read_text()
        text = norm(re.sub(r"(?m)^>[ \t]?", "", raw))
        ok = ("ask_owner" in text
              and "wait for the answer" in text
              and "persist the pending question and stop safely" in text
              and "A timeout or cancellation is never consent." in text
              and "AskUserQuestion" not in text
              and "ctx.ui.select" not in text and "ctx.ui.input" not in text
              and "host's question tool" not in text)
        check(f"skill {s}: asks with the shipped ask_owner tool, waits, persists a "
              "pending question, and refuses timeout/cancel as consent", ok)

    # Host/tool sweep: no other host's tools, roots or namespaced ids leak in.
    leaks = []
    for p in sorted(OUT.rglob("*.md")):
        rel = p.relative_to(OUT).as_posix()
        if rel == "README.md":
            continue
        text = p.read_text()
        for term in FORBIDDEN:
            if term in text:
                leaks.append(f"{rel}: {term}")
    check("no foreign tool names, Claude paths or /planning: ids appear in built instructions",
          not leaks, "; ".join(leaks[:8]))

    routing = (OUT / "skills" / "executing-plans" / "references" / "stack-routing.md").read_text()
    check("stack routing names all five shipped roles and no missing role",
          all(a in routing for a in AGENTS)
          and "general-purpose" not in routing and "Explore" not in routing
          and "planning:" not in routing)

    # Local design pack assets and reproducible validation, plus missing pack refusal.
    pack = OUT / "skills" / "applying-design-handoff" / "references" / "example-pack"
    validator = OUT / "skills" / "applying-design-handoff" / "scripts" / "validate-handoff-pack.py"
    check("example design pack and its asset files ship",
          (pack / "handoff" / "handoff.json").is_file()
          and (pack / "handoff" / "tokens.json").is_file()
          and any((pack / "handoff" / "components").glob("*.json"))
          and any((pack / "handoff" / "screens").glob("*.json"))
          and (pack / "handoff" / "assets" / "logo.svg").is_file())
    outputs = []
    for _ in range(2):
        r = subprocess.run([sys.executable, "-B", str(validator), str(pack)],
                           capture_output=True, text=True, timeout=60)
        outputs.append((r.returncode, r.stdout, r.stderr))
    check("local design pack validates with the shipped linter",
          outputs[0][0] == 0 and "sections" in outputs[0][1], outputs[0][2][:300])
    check("design pack validation output is reproducible", outputs[0] == outputs[1])
    with tempfile.TemporaryDirectory() as t:
        spaced = Path(t) / "pack with space"
        shutil.copytree(pack, spaced)
        r = subprocess.run([sys.executable, "-B", str(validator), str(spaced)],
                           capture_output=True, text=True, timeout=60)
        check("design pack validates from a path with spaces", r.returncode == 0,
              (r.stdout + r.stderr)[:300])
        empty = Path(t) / "empty pack"
        empty.mkdir()
        r = subprocess.run([sys.executable, "-B", str(validator), str(empty)],
                           capture_output=True, text=True, timeout=60)
        check("an empty design pack is refused (no silent empty import)",
              r.returncode != 0 and "no recognizable" in (r.stdout + r.stderr).lower(),
              (r.stdout + r.stderr)[:300])

    # Migration snapshot + verify: done work kept, format met.
    migrate = OUT / "skills" / "migrating-plans" / "scripts" / "plan-migrate.py"
    with tempfile.TemporaryDirectory() as t:
        spaced = Path(t) / "plan dir with space"
        spaced.mkdir()
        plan = spaced / "2026-01-01-old-plan.md"
        plan.write_text("# Project Plan: Old\nDate: 2026-01-01\n\n## Stage 1: Work\n"
                        "### Task 1.1: Do it\n- **Status:** [x]\n- **Test:** `true`\n")
        snap = subprocess.run([sys.executable, "-B", str(migrate), "snapshot", str(plan)],
                              capture_output=True, text=True, timeout=60)
        plan.write_text(plan.read_text().replace(
            "Date: 2026-01-01\n", "Date: 2026-01-01\n**Migrated:** 2026-12-26\n"))
        ver = subprocess.run([sys.executable, "-B", str(migrate), "verify", "--before",
                              str(spaced / ".pre-migrate" / "2026-01-01-old-plan.md.orig"),
                              str(plan)], capture_output=True, text=True, timeout=60)
        check("plan-migrate snapshot and verify pass on a migrated plan in a spaced path",
              snap.returncode == 0 and ver.returncode == 0 and "verified" in ver.stdout,
              (snap.stderr + ver.stdout + ver.stderr)[:400])

    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
