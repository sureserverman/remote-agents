#!/usr/bin/env python3
"""Instruction-reachability suite for the built Antigravity plugin.

    python3 hosts/antigravity/tests/test-skills.py

Checks the generated tree (plugins/antigravity/planning), not the sources:
  - all 11 skill names load with frontmatter matching their folder, the three agents
    ship, and `agy plugin validate --strict --json` accepts the build with no
    error or body-truncation warning;
  - every built SKILL.md fits the measured 24000-byte loader limit; the two split
    trunks name their split references, each part's closing tail sits within the
    loaded byte prefix, and every mandatory core section heading survives across the
    trunk and its references;
  - internal script and reference targets named by shipped instructions exist, and
    the known illustrative example links are the only forward references;
  - every skill carries the ask_question wait rule: ask with `ask_question`, wait for
    the answer, persist a pending question and stop safely in print mode, and never
    treat a timeout or cancellation as consent;
  - the local design example pack validates reproducibly (same output twice, and a
    missing pack fails), and plan-migrate snapshot + verify passes on a migrated plan.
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
OUT = REPO / "plugins" / "antigravity" / "planning"
AGY = shutil.which("agy")
LIMIT = 24000
SKILLS = ("applying-design-handoff", "architecting-projects", "backlog", "brainstorming",
          "decisions", "executing-plans", "honest-gates", "migrating-plans",
          "planning-projects", "project-maturity", "workflow-spec")
SPLITS = {
    "executing-plans": ("references/stage-execution.md",),
    "planning-projects": ("references/planning-phases.md", "references/gate-and-dispatch.md"),
}
EXAMPLE_LINKS = {
    "skills/workflow-spec/SKILL.md": {"skills/workflow-spec/auth.md"},
    "skills/planning-projects/references/plan-parser.md": {
        "skills/planning-projects/references/name.md"},
}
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
    """(targets, missing): internal plugin file paths a built markdown file names."""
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
        # A path without the plugin-root prefix may live at the plugin root or against
        # the file's own directory; accept either existing location.
        cands = [raw, os.path.normpath(str(base / raw))]
        out.add(next((c for c in cands if (OUT / c).exists()), raw))
    for m in re.finditer(r"`((?:\.\./)+[A-Za-z0-9_./-]+\.(?:py|sh|md))`", text):
        raw = os.path.normpath(str(base / m.group(1)))
        if not raw.startswith(".."):
            out.add(raw if raw.split("/")[0] in ("skills", "lib", "hooks", "references")
                    else raw)
    return {r for r in out if r and r.split("/")[0] in ("skills", "lib", "hooks", "references", "scripts")}


def main():
    check("built Antigravity output exists", OUT.is_dir(), str(OUT))
    if not OUT.is_dir():
        return 1
    check("all 11 skill names ship", sorted(
        p.parent.name for p in (OUT / "skills").glob("*/SKILL.md")) == sorted(SKILLS))
    for s in SKILLS:
        fm = frontmatter((OUT / "skills" / s / "SKILL.md").read_text())
        check(f"skill {s}: frontmatter name matches its folder and description is present",
              fm.get("name") == s and isinstance(fm.get("description"), str) and fm["description"])

    # Actual loader: strict validation reports no errors or body-size warnings.
    if AGY:
        r = subprocess.run([AGY, "plugin", "validate", str(OUT), "--strict", "--json"],
                           capture_output=True, text=True, timeout=60)
        try:
            report = json.loads(r.stdout)
        except ValueError:
            report = {}
        bad = [f for f in report.get("findings", [])
               if f.get("severity") in ("error", "warning")]
        check("agy plugin validate --strict --json accepts the generated tree",
              r.returncode == 0 and not bad, (r.stderr + str(bad))[:500])
        check("validator counted 11 skills and 5 agents",
              report.get("components", {}).get("skills") == 11
              and report.get("components", {}).get("agents") == 5,
              repr(report.get("components")))
    else:
        print("SKIP  agy is not installed — strict loader validation not run here")

    # Byte budget and split-part tails (what the loader actually sees).
    for s in SKILLS:
        p = OUT / "skills" / s / "SKILL.md"
        text = p.read_text()
        size = len(text.encode())
        check(f"skill {s}: body fits the 24000-byte loader limit", size <= LIMIT, f"{size} B")
        tail = text.rstrip().splitlines()[-1] if text.strip() else ""
        off = len(text[:text.rstrip().rfind(tail)].encode()) if tail else -1
        check(f"skill {s}: closing tail line sits inside the loaded prefix",
              bool(tail) and off < LIMIT, f"tail offset {off}")
        if s in SPLITS:
            for ref in SPLITS[s]:
                check(f"skill {s}: trunk links required reference {ref}",
                      ref in text, "missing link")
                rp = OUT / "skills" / s / ref
                check(f"skill {s}: split reference {ref} ships", rp.is_file())
                if rp.is_file():
                    rt = rp.read_text()
                    rb = rt.encode()
                    last = rt.rstrip().splitlines()[-1] if rt.strip() else ""
                    tail_off = len(rt[:rt.rstrip().rfind(last)].encode()) if last else -1
                    check(f"skill {s}: reference {ref} fits the loader size and its tail "
                          "sits inside the loaded prefix",
                          len(rb) <= LIMIT and bool(last) and tail_off < LIMIT,
                          f"{len(rb)} B, tail offset {tail_off}")

    # Mandatory sections from core survive across each split's parts.
    for s, refs in SPLITS.items():
        core = (REPO / "core" / "skills" / s / "SKILL.md").read_text()
        parts = [OUT / "skills" / s / "SKILL.md"] + [OUT / "skills" / s / r for r in refs]
        got = set().union(*(headings(p.read_text()) for p in parts if p.is_file()))
        missing = sorted(headings(core) - got)
        check(f"{s}: every core H2/H3 section survives across trunk and split references",
              not missing, repr(missing))
        flat = norm(" ".join(p.read_text() for p in parts if p.is_file()))
        must = {
            "executing-plans": ["Owner decisions", "Stop conditions", "Stage gate", "review",
                                "demo", "handoff", "master", "Phase Close-out"],
            "planning-projects": ["Owner decisions", "Checklist — Before Presenting the Plan",
                                  "Phase 2 — Stage Breakdown", "dry-run.md", "dispatch"],
        }[s]
        check(f"{s}: mandatory semantics survive the split",
              all(m in flat for m in must), [m for m in must if m not in flat])

    # Script and reference targets reachable from the generated tree.
    missing = []
    for p in sorted(OUT.rglob("*.md")):
        rel = p.relative_to(OUT).as_posix()
        text = p.read_text()
        for target in sorted(resolve_targets(rel, text)):
            if target in EXAMPLE_LINKS.get(rel, set()) or "/tests/" in f"/{target}" \
                    or target == "scripts/run-tests.sh":
                continue  # tests and the repo-level runner are outside the plugin build
            if not (OUT / target).exists():
                missing.append(f"{rel}: {target}")
    check("every shipped script and reference target exists", not missing,
          "; ".join(missing[:8]))

    # Question waits and negative contract examples in every skill trunk.
    for s in SKILLS:
        raw = (OUT / "skills" / s / "SKILL.md").read_text()
        text = norm(re.sub(r"(?m)^>[ \t]?", "", raw))
        ok = ("`ask_question`" in text and "wait for the answer" in text
              and "persist the pending question and stop safely" in text
              and "A timeout or cancellation is never consent." in text
              and "AskUserQuestion" not in text)
        check(f"skill {s}: names ask_question, waits, persists a print-mode question, "
              "and refuses timeout/cancel as consent", ok)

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
        r = subprocess.run([sys.executable, "-B", str(validator), t],
                           capture_output=True, text=True, timeout=60)
        check("an empty design pack is refused (no silent empty import)",
              r.returncode != 0 and "no recognizable" in (r.stdout + r.stderr).lower(),
              (r.stdout + r.stderr)[:300])

    # Migration snapshot + verify: done work kept, format met.
    migrate = OUT / "skills" / "migrating-plans" / "scripts" / "plan-migrate.py"
    with tempfile.TemporaryDirectory() as t:
        plan = Path(t) / "2026-01-01-old-plan.md"
        plan.write_text("# Project Plan: Old\nDate: 2026-01-01\n\n## Stage 1: Work\n"
                        "### Task 1.1: Do it\n- **Status:** [x]\n- **Test:** `true`\n")
        snap = subprocess.run([sys.executable, "-B", str(migrate), "snapshot", str(plan)],
                              capture_output=True, text=True, timeout=60)
        plan.write_text(plan.read_text().replace(
            "Date: 2026-01-01\n", "Date: 2026-01-01\n**Migrated:** 2026-12-26\n"))
        ver = subprocess.run([sys.executable, "-B", str(migrate), "verify", "--before",
                              str(Path(t) / ".pre-migrate" / "2026-01-01-old-plan.md.orig"),
                              str(plan)], capture_output=True, text=True, timeout=60)
        check("plan-migrate snapshot and verify pass on a migrated plan",
              snap.returncode == 0 and ver.returncode == 0 and "verified" in ver.stdout,
              (snap.stderr + ver.stdout + ver.stderr)[:400])

    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
