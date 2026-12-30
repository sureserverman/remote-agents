#!/usr/bin/env python3
"""Every shipped agent carries a deliberate `model:` and `effort:` pin.

An invariant that exists only as a one-shot gate command in a plan decays the
moment one more agent is added, with no signal, so it is a validator here, as
this repo's other invariants are.

What it checks, and why each one:

  MISSING-EFFORT  an agent with no `effort:`. It then inherits the session level,
                  so a dispatch's cost is whatever the operator happened to be
                  running at — the unpredictability a pin removes.
  MISSING-MODEL   an agent with no `model:`. Same argument, the other knob.
  BAD-VALUE       a value outside the documented vocabulary. The field takes
                  `low | medium | high | xhigh | max`; a typo silently falls back
                  to inherited rather than erroring, so this cannot be left to the
                  loader.
  HIGH-PIN        `high`, `xhigh` or `max`. NOT a syntax error — a POLICY finding,
                  and the distinction is the point. The rule is that
                  dispatch-heavy verification is already tier-gated by the review
                  tier and "an agent that needs more than `medium` is a signal to revisit
                  its scope". A future author who genuinely needs `xhigh` should
                  reach a check that says so and can be argued with, rather than a
                  regex that cannot express the value at all — a sweep such as
                  `^effort: *\\(low\\|medium\\|high\\)$` fails a correct `xhigh`
                  pin as though it were malformed.

  HOST-PIN        a `model:` or `effort:` in an agent of a host whose agent files take
                  neither field (OpenCode: the session's model, by agent file;
                  Grok: an unpinned agent runs on its
                  parent's model, grok-probe.sh). There the rule is the inverse: no
                  pin, because a pin is either ignored or names a model the host lacks.
                  The built Grok and OpenCode agents are read as well as the sources:
                  Grok's agents are core's with the pins taken away by a host.yaml
                  rewrite, so only the build shows a pin the rewrite missed.

Codex's roles are TOML (hosts/codex/add/agents/*.toml: `model`, `model_reasoning_effort`),
held to the same rules. Their model is `gpt-<version>-<tier>`, the tier being one that
codex-models-sample.json, beside this script, lists; install-agents.py puts the newest model of
that tier in the installed copy. One rule is theirs alone:

  RETIRED-PIN     a template on a model the sample list marks as retiring or hides. The
                  template's own name is what a user with no model list gets.

Read-only. Exit 0 when every agent is pinned within policy, 1 otherwise.
"""
import argparse
import json
import os
import re
import sys
import tomllib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _layout import GENERATED  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The documented vocabulary (code.claude.com/docs/en/sub-agents.md § Supported
# frontmatter fields). Kept whole rather than trimmed to what policy allows, so
# BAD-VALUE and HIGH-PIN stay distinguishable.
VALID_EFFORT = ("low", "medium", "high", "xhigh", "max")
POLICY_MAX = ("low", "medium")
VALID_MODEL = ("haiku", "sonnet", "opus", "fable", "inherit")

EFFORT_RE = re.compile(r"^effort:[ \t]*(\S+)[ \t]*$", re.M)
CODEX_ROLES = os.path.join("hosts", "codex", "add", "agents")
CODEX_MODELS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "codex-models-sample.json")
CODEX_SLUG = re.compile(r"gpt-\d+(?:\.\d+)*-([a-z]+)")
MODEL_RE = re.compile(r"^model:[ \t]*(\S+)[ \t]*$", re.M)


def agent_files(root):
    """Every shipped agent: `*/agents/*.md` and Codex's `*.toml` role templates, excluding
    READMEs and test data.

    The same population a gate sweep over `*/agents/*.md` reads, so the
    validator and such a gate cannot disagree about what "all of them" means.
    """
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames
                       if d not in (".git", "node_modules", "tests", "fixtures",
                                    "test-fixtures", "__pycache__")
                       # Generated copies: their agents are swept at the source.
                       and not (dirpath == root and d in GENERATED)
                       # A plan-run worktree (<repo>/.claude/worktrees/<topic>) is a
                       # second copy of the tree, swept in its own checkout.
                       and not (d == "worktrees" and os.path.basename(dirpath) == ".claude")]
        if os.path.basename(dirpath) != "agents":
            continue
        for name in sorted(filenames):
            rel = os.path.relpath(os.path.join(dirpath, name), root)
            if name.endswith(".md") and name != "README.md" \
                    or name.endswith(".toml") and os.path.dirname(rel) == CODEX_ROLES:
                out.append(rel)
    return sorted(out)


def frontmatter(text):
    """The YAML frontmatter block, or "" when the file has none."""
    if not text.startswith("---\n"):
        return ""
    end = text.find("\n---", 4)
    return text[4:end] if end != -1 else ""


# Hosts whose agent files take no model or effort field.
UNPINNED_HOSTS = ("grok", "opencode", "antigravity", "pi")
# Where each of them ships its built agents (read with the HOST-PIN rule only).
BUILT_AGENTS = {"grok": "plugins/grok/planning/agents",
                "opencode": "packages/opencode/agents",
                "antigravity": "plugins/antigravity/planning/agents",
                "pi": "packages/pi/agents"}
_BUILT_DISPLAY = {"grok": "Grok", "opencode": "OpenCode", "antigravity": "Antigravity",
                  "pi": "Pi"}


def check_effort(rel, effort, field):
    """The problems of one agent's effort pin, None when the field is absent."""
    if effort is None:
        return [f"{rel}: MISSING-EFFORT — no `{field}` pin, so the dispatch "
                "costs whatever the session happens to be set to"]
    if effort not in VALID_EFFORT:
        return [f"{rel}: BAD-VALUE — effort {effort!r} is not one of "
                f"{VALID_EFFORT}; a typo falls back to inherited silently"]
    if effort not in POLICY_MAX:
        return [f"{rel}: HIGH-PIN — effort {effort!r} exceeds the marketplace policy "
                f"ceiling {POLICY_MAX}. Dispatch-heavy verification is tier-gated by "
                "the review tier, and an agent needing more than `medium` is a signal to revisit "
                "its scope. If the pin is right, raise POLICY_MAX here with the reason."]
    return []


def check_codex_role(root, rel):
    try:
        with open(os.path.join(root, rel), "rb") as fh:
            doc = tomllib.load(fh)
    except ValueError as e:
        return [f"{rel}: NO-FRONTMATTER — not readable as TOML, so it cannot carry a pin ({e})"]
    with open(CODEX_MODELS, encoding="utf-8") as fh:
        listed = {m["slug"]: m for m in json.load(fh)["models"]}
    tiers = sorted({m.group(1) for m in map(CODEX_SLUG.fullmatch, listed) if m})
    problems, model = [], doc.get("model")
    tier = CODEX_SLUG.fullmatch(model) if isinstance(model, str) else None
    entry = listed.get(model) if tier else None
    if model is None:
        problems.append(f"{rel}: MISSING-MODEL — no `model` pin, so the model is "
                        "whatever the session runs")
    elif not tier or tier.group(1) not in tiers:
        problems.append(f"{rel}: BAD-VALUE — model {model!r} is not gpt-<version>-<tier> "
                        f"with a tier Codex lists ({', '.join(tiers)})")
    elif entry and (entry["upgrade"] or entry["visibility"] != "list"):
        said = " ".join(((entry["upgrade"] or {}).get("migration_markdown") or "Codex hides it").split())
        use = (entry["upgrade"] or {}).get("model") or "a listed model of the tier"
        problems.append(f"{rel}: RETIRED-PIN — {model}: {said} Use {use}")
    return problems + check_effort(rel, doc.get("model_reasoning_effort"), "model_reasoning_effort")


def check_file(root, rel):
    if rel.endswith(".toml"):
        return check_codex_role(root, rel)
    problems = []
    with open(os.path.join(root, rel), encoding="utf-8") as fh:
        fm = frontmatter(fh.read())
    if not fm:
        return [f"{rel}: NO-FRONTMATTER — cannot carry a pin"]
    parts = rel.split(os.sep)
    if len(parts) > 2 and parts[0] == "hosts" and parts[1] in UNPINNED_HOSTS:
        if MODEL_RE.search(fm) or EFFORT_RE.search(fm):
            problems.append(f"{rel}: HOST-PIN — {parts[1]} agent files take no `model:` or "
                            "`effort:`; remove the pin")
        return problems

    m = MODEL_RE.search(fm)
    if not m:
        problems.append(f"{rel}: MISSING-MODEL — no `model:` pin, so the model is "
                        "whatever the session inherits")
    elif m.group(1) not in VALID_MODEL and not m.group(1).startswith("claude-"):
        problems.append(f"{rel}: BAD-VALUE — model {m.group(1)!r} is not one of "
                        f"{VALID_MODEL} or a full model id")

    e = EFFORT_RE.search(fm)
    return problems + check_effort(rel, e and e.group(1), "effort:")


def built_agent_files(root):
    """{rel: host} for each built agent of an unpinned host, where its build exists."""
    out = {}
    for host, rel_dir in sorted(BUILT_AGENTS.items()):
        d = os.path.join(root, rel_dir)
        if os.path.isdir(d):
            for name in sorted(os.listdir(d)):
                if name.endswith(".md") and name != "README.md":
                    out[os.path.join(rel_dir, name)] = host
    return out


def check_built(root, rel, host):
    with open(os.path.join(root, rel), encoding="utf-8") as fh:
        fm = frontmatter(fh.read())
    if MODEL_RE.search(fm) or EFFORT_RE.search(fm):
        return [f"{rel}: HOST-PIN — the built {host} agent carries a `model:` or `effort:`; "
                "the host layer that takes the pin away missed it"]
    return []


def sweep(root):
    """(source agents, built agents, problems)."""
    files = agent_files(root)
    built = built_agent_files(root)
    problems = []
    for rel in files:
        problems += check_file(root, rel)
    for rel, host in built.items():
        problems += check_built(root, rel, host)
    return files, sorted(built), problems


def main(argv=None):
    ap = argparse.ArgumentParser(prog="check-agent-pins")
    ap.add_argument("--root", default=REPO_ROOT)
    args = ap.parse_args(argv)

    files, built, problems = sweep(args.root)

    # honest-gates: name the population swept, so a run that found no agents at all
    # cannot read as a pass over all of them.
    print(f"{len(files)} agent(s) swept, and {len(built)} built "
          f"{'/'.join(_BUILT_DISPLAY[h] for h in BUILT_AGENTS)} agent(s); "
          f"{len(problems)} problem(s).")
    for p in problems:
        print(f"  {p}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
