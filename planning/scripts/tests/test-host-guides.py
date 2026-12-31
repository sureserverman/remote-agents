#!/usr/bin/env python3
"""Doc-guide suite: user workflows, host setup guides and the local design fixture.

Checks the user-facing guides added with the Antigravity and Pi hosts:
  - the workflow-spec draft has all nine user flows, each with an outcome, a
    negative case and a pending-observation stamp;
  - every documented Markdown link, <planning-plugin>/... path, python3 script
    flag, repo path and environment variable resolves to a file or source symbol
    in the built hosts;
  - the shared local design fixture validates and imports through both built
    hosts' design-intake scripts;
  - stale paths and unsupported positive claims fail (mutation cases).

Run: python3 scripts/tests/test-host-guides.py
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve()
REPO = next(d for d in HERE.parents if (d / "build" / "build.py").is_file())

WORKFLOWS_DIR = REPO / "docs" / "workflows"
WORKFLOW_FILE = WORKFLOWS_DIR / "host-workflows.md"
INDEX_FILE = WORKFLOWS_DIR / "README.md"
CONFIG_FILE = REPO / "docs" / "configuration.md"
ROOT_README = REPO / "README.md"
HOST_READMES = {
    "antigravity": REPO / "hosts" / "antigravity" / "overrides" / "README.md",
    "pi": REPO / "hosts" / "pi" / "overrides" / "README.md",
}
FIXTURE = WORKFLOWS_DIR / "fixtures" / "local-design-pack"

FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


def built_outputs():
    """[(host, path)] from hosts/*/host.yaml out: declarations."""
    found = []
    for path in sorted((REPO / "hosts").glob("*/host.yaml")):
        m = re.search(r"^out:\s*['\"]?([^'\"\s#]+)", path.read_text(encoding="utf-8"), re.M)
        if m:
            found.append((path.parent.name, REPO / m.group(1)))
    return found


OUTPUTS = built_outputs()
REQUIRED_FLOWS = [
    ("installing", r"install"),
    ("planning", r"plan(?:ning)?"),
    ("owner questions", r"owner question|owner decision|ask_owner|ask_question"),
    ("executing", r"execut"),
    ("progress", r"progress|statusline|widget"),
    ("reviewing", r"review|evaluat"),
    ("recovering", r"recover|compaction"),
    ("migrating", r"migrat"),
    ("removal", r"remov|uninstall|disable"),
]
REQUIRED_FIELDS = ("Entry", "Outcome", "Negative case", "Steps", "Postconditions",
                   "Last verified")
BANNED_CLAIMS = re.compile(
    r"\b(live[- ]?(?:verified|confirmed|proven|certified|validated)"
    r"|(?:verified|confirmed|proven|certified|validated)\s+live"
    r"|works\s+live"
    r"|live\b[^.;]{0,60}\b(?:verified|confirmed|proven|certified|validated|working|works|passed))\b",
    re.I)


# ---- validators shared by the real checks and mutation cases ----

def parse_workflows(text):
    """([blocks], problems) for a workflow markdown document."""
    problems = []
    heads = list(re.finditer(r"^## (WF-[A-Z]+-\d{3}) — (.+)$", text, re.M))
    if len(heads) != len(set(h.group(1) for h in heads)):
        problems.append("duplicate workflow id")
    blocks = []
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        body = text[m.end():end]
        block = {"id": m.group(1), "title": m.group(2), "body": body}
        for field in REQUIRED_FIELDS:
            mm = re.search(rf"^- \*\*{re.escape(field)}:\*\*(.*)$", body, re.M)
            if not mm:
                problems.append(f"{m.group(1)}: missing {field}")
                continue
            parts = [mm.group(1).strip()]
            for line in body[mm.end():].splitlines():
                if re.match(r"^- \*\*", line) or line.startswith("## "):
                    break
                if line.strip():
                    parts.append(line.strip())
            value = " ".join(p for p in parts if p)
            if not value:
                problems.append(f"{m.group(1)}: empty {field}")
            if field == "Last verified":
                if "draft" not in value.lower():
                    problems.append(f"{m.group(1)}: Last verified is not marked draft")
                if "pending observation" not in value.lower():
                    problems.append(f"{m.group(1)}: not marked pending observation")
        blocks.append(block)
    return blocks, problems


def check_flow_coverage(blocks):
    problems = []
    if len(blocks) != len(REQUIRED_FLOWS):
        problems.append(f"expected {len(REQUIRED_FLOWS)} workflow blocks, got {len(blocks)}")
    hay = [(b["title"] + "\n" + b["body"]).lower() for b in blocks]
    for name, pattern in REQUIRED_FLOWS:
        rx = re.compile(pattern, re.I)
        if not any(rx.search(text) for text in hay):
            problems.append(f"workflow coverage missing: {name}")
    return problems


def check_markdown_links(text, doc_path, root):
    problems = []
    for m in re.finditer(r"\[[^\]]+\]\(([^)\s]+)\)", text):
        target = m.group(1)
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        target = target.split("#", 1)[0]
        if not target or target.startswith("/"):
            continue
        candidate = (Path(doc_path).parent / target).resolve()
        if not candidate.exists():
            problems.append(f"{Path(doc_path).name}: stale link {target}")
    return problems


def plugin_path_problem(root, rel, outputs):
    candidates = [root / out / rel for _host, out in outputs]
    if not any(p.exists() for p in candidates):
        return f"documented plugin path does not resolve: <planning-plugin>/{rel}"
    return None


def check_plugin_paths(text, outputs, only_host=None):
    problems = []
    active = [(only_host, p) for h, p in outputs if h == only_host] if only_host else outputs
    for m in re.finditer(r"(?:<planning-plugin>|<plugin>)/([A-Za-z0-9_./-]+)", text):
        rel = m.group(1).rstrip(".,;:")
        prob = plugin_path_problem(REPO, rel, active)
        if prob:
            problems.append(prob)
    return problems


def check_python_commands(text, outputs, only_host=None):
    """Each `python3 <planning-plugin>/x.py --flag ...` resolves script and flags."""
    problems = []
    active = [(only_host, p) for h, p in outputs if h == only_host] if only_host else outputs
    for m in re.finditer(r"python3\s+(?:<planning-plugin>|<plugin>)/([A-Za-z0-9_./-]+\.py)([^`\n]*)",
                         text):
        rel, tail = m.group(1), m.group(2)
        candidates = [p / rel for _h, p in active if (p / rel).is_file()]
        if not candidates:
            problems.append(f"documented command does not resolve: {rel}")
            continue
        src = candidates[0].read_text(encoding="utf-8", errors="replace")
        for flag in re.findall(r"(?<![\w-])--[a-zA-Z][a-zA-Z0-9-]*", tail):
            if flag not in src:
                problems.append(f"{rel}: documented flag not found: {flag}")
    for m in re.finditer(r"bash\s+(?:<planning-plugin>|<plugin>)/([A-Za-z0-9_./-]+\.sh)", text):
        rel = m.group(1)
        if not any((p / rel).is_file() for _h, p in active):
            problems.append(f"documented shell command does not resolve: {rel}")
    return problems


def check_repo_paths(text, root):
    problems = []
    pattern = re.compile(r"`((?:docs|scripts|hosts|core|plugins|packages|build)/[A-Za-z0-9_./-]+)`")
    for m in pattern.finditer(text):
        token = m.group(1).rstrip("/")
        if not (root / token).exists():
            problems.append(f"stale repo path: {token}")
    return problems


def check_host_relative_paths(text, host, outputs):
    """Paths such as `scripts/statusline.py` in a host README live in that build."""
    problems = []
    out = dict(outputs).get(host)
    if out is None:
        return [f"{host}: no built output"]
    for m in re.finditer(r"`((?:scripts|skills|lib|hooks|references|agents)/[A-Za-z0-9_./-]+)`", text):
        token = m.group(1).rstrip("/")
        if not (out / token).exists():
            problems.append(f"{host} README: stale built path: {token}")
    return problems


def check_env_and_settings(text, root):
    problems = []
    sources = []
    for base in ("core", "hosts", "scripts"):
        for p in (root / base).rglob("*"):
            if p.is_file() and p.suffix in (".py", ".ts", ".sh", ".md", ".json", ".yaml"):
                if "tests" in p.parts or "fixtures" in p.parts:
                    continue
                try:
                    sources.append(p.read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    pass
    blob = "\n".join(sources)
    for name in sorted(set(re.findall(r"\$([A-Z][A-Z0-9_]{2,})", text))):
        if name == "HOME" or name == "XDG_CONFIG_HOME":
            continue
        if name not in blob:
            problems.append(f"documented environment variable not found in sources: ${name}")
    settings = {
        "records_resolver": "core/lib/records_home.py",
        "statusLine": "hosts/antigravity/add/scripts/statusline-install.py",
        "stack_with_default": "hosts/antigravity/add/scripts/statusline-install.py",
        "external_directory": "hosts/opencode/add/src/index.ts",
    }
    for key, src in settings.items():
        if f"`{key}`" in text or f'"{key}"' in text:
            if not (root / src).is_file() or key not in (root / src).read_text(errors="replace"):
                problems.append(f"documented setting does not resolve: {key}")
    return problems


def check_claims(text):
    problems = []
    normalized = re.sub(r"\s+", " ", text)
    if BANNED_CLAIMS.search(text):
        problems.append("unsupported live claim")
    if "Claude Design" in text and not re.search(r"\bnot\s+claimed\b", normalized):
        problems.append("unsupported Claude Design claim")
    if re.search(r"generic MCP[^.\n]*design connector", text, re.I) and \
            not re.search(r"\bnot\s+a\s+design\s+connector\b", normalized, re.I):
        problems.append("generic MCP treated as a design connector")
    return problems


def main():
    # ---- workflow-spec draft ----
    check("docs/workflows index exists", INDEX_FILE.is_file(), str(INDEX_FILE))
    check("docs/workflows capture file exists", WORKFLOW_FILE.is_file(), str(WORKFLOW_FILE))
    wf_text = WORKFLOW_FILE.read_text(encoding="utf-8") if WORKFLOW_FILE.is_file() else ""
    blocks, wf_probs = parse_workflows(wf_text)
    check("workflow draft has nine well-formed blocks with outcome, negative case and pending observation",
          not wf_probs and len(blocks) == 9, wf_probs)
    check("workflow draft covers installing, planning, owner questions, executing, progress, reviewing, recovering, migrating and removal",
          not check_flow_coverage(blocks), check_flow_coverage(blocks))

    # ---- guides: links, paths, commands, flags, env/settings ----
    guide_texts = {
        "docs/workflows/README.md": INDEX_FILE,
        "docs/workflows/host-workflows.md": WORKFLOW_FILE,
        "docs/configuration.md": CONFIG_FILE,
        "README.md": ROOT_README,
        "hosts/antigravity/overrides/README.md": HOST_READMES["antigravity"],
        "hosts/pi/overrides/README.md": HOST_READMES["pi"],
    }
    for label, path in guide_texts.items():
        check(f"{label} exists", path.is_file(), str(path))
    link_problems = []
    path_problems = []
    command_problems = []
    env_problems = []
    claim_problems = []
    for label, path in guide_texts.items():
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        link_problems += check_markdown_links(text, path, REPO)
        host = None
        for h, p in HOST_READMES.items():
            if p == path:
                host = h
        path_problems += check_plugin_paths(text, OUTPUTS, only_host=host)
        command_problems += check_python_commands(text, OUTPUTS, only_host=host)
        if host:
            path_problems += check_host_relative_paths(text, host, OUTPUTS)
        else:
            path_problems += check_repo_paths(text, REPO)
        env_problems += check_env_and_settings(text, REPO)
        claim_problems += check_claims(text)
    check("every Markdown link in the guides resolves", not link_problems, link_problems)
    check("every documented path resolves to a built file", not path_problems, path_problems)
    check("every documented command and flag resolves in a built script",
          not command_problems, command_problems)
    check("every documented environment variable and setting resolves in sources",
          not env_problems, env_problems)
    check("guides make no unsupported positive claim", not claim_problems, claim_problems)

    # ---- host READMEs and their generated copies ----
    for host, src in HOST_READMES.items():
        out = dict(OUTPUTS).get(host)
        built = out / "README.md" if out else None
        check(f"{host}: built README matches its source override",
              src.is_file() and built is not None and built.is_file()
              and built.read_bytes() == src.read_bytes(), str(built))
        if src.is_file():
            text = src.read_text(encoding="utf-8")
            check(f"{host}: guide documents shortest install path and removal",
                  re.search(r"install", text, re.I) is not None
                  and re.search(r"uninstall|remove", text, re.I) is not None,
                  "missing install/removal path")
            check(f"{host}: guide mentions the shared local design fixture and connector probe",
                  "docs/workflows/fixtures/local-design-pack" in text
                  and "--probe-connector" in text, "missing fixture or --probe-connector")

    # ---- shared local design fixture ----
    check("shared local design fixture exists", FIXTURE.is_dir()
          and (FIXTURE / "handoff.json").is_file()
          and (FIXTURE / "tokens.json").is_file(), str(FIXTURE))
    if FIXTURE.is_dir():
        validator = REPO / "core/skills/applying-design-handoff/scripts/validate-handoff-pack.py"
        r = subprocess.run([sys.executable, str(validator), str(FIXTURE)],
                           capture_output=True, text=True, timeout=30)
        check("shared local design fixture validates", r.returncode == 0, r.stderr.strip())
        with tempfile.TemporaryDirectory() as td:
            for host, out in OUTPUTS:
                if host not in ("antigravity", "pi"):
                    continue
                intake = out / "scripts" / "design-intake.py"
                dest = Path(td) / host
                r = subprocess.run([sys.executable, str(intake), "--source", str(FIXTURE),
                                    "--dest", str(dest), "--json"],
                                   capture_output=True, text=True, timeout=60)
                doc = json.loads(r.stdout) if r.stdout.strip() else {}
                check(f"{host}: shared local fixture imports read-only with no connector claim",
                      r.returncode == 0 and doc.get("ok") is True
                      and doc.get("connector") is None
                      and (dest / "handoff-import.json").is_file(), (r.stdout, r.stderr))
                r = subprocess.run([sys.executable, str(intake), "--probe-connector", "--json"],
                                   capture_output=True, text=True, timeout=30)
                doc = json.loads(r.stdout) if r.stdout.strip() else {}
                check(f"{host}: connector probe reports without assuming a connector",
                      r.returncode == 0 and doc.get("claimed") is False
                      and "connector" in doc, doc)

    # ---- mutation cases: the validators catch stale paths and false claims ----
    bad_path_cases = []
    bad_path_cases += check_plugin_paths(
        "run `python3 <planning-plugin>/scripts/missing-script.py --json`", OUTPUTS)
    bad_path_cases += check_python_commands(
        "run `python3 <planning-plugin>/scripts/plan-progress.py --not-a-flag`", OUTPUTS)
    bad_path_cases += check_repo_paths("see `docs/workflows/missing.md`", REPO)
    with tempfile.TemporaryDirectory() as td:
        doc = Path(td) / "guide.md"
        bad_path_cases += check_markdown_links("[missing](missing.md)", doc, REPO)
    check("stale documented paths and flags fail", bool(bad_path_cases), bad_path_cases)

    bad_wf, bad_wf_probs = parse_workflows(
        "## WF-HOST-001 — Installing\n\n- **Entry:** x\n- **Steps:** step\n"
        "- **Postconditions:** ok\n- **Last verified:** 2026-12-26\n")
    check("a workflow missing outcome, negative case and pending observation fails",
          bool(bad_wf_probs), bad_wf_probs)
    bad_cov = check_flow_coverage(bad_wf)
    check("a workflow set missing required flows fails", bool(bad_cov), bad_cov)

    claim_cases = []
    claim_cases += check_claims("live-verified on every host")
    claim_cases += check_claims("Claude Design access is supported")
    claim_cases += check_claims("generic MCP is a design connector")
    check("unsupported live and design claims fail", len(claim_cases) >= 3, claim_cases)

    if FAILS:
        print(f"\n{len(FAILS)} failure(s)")
        return 1
    print("\nOK — host guides, workflow draft, design fixture and mutation checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
