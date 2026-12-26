#!/usr/bin/env python3
"""Fixture tests for scripts/check-agent-pins.py.

The load-bearing cases are the ones proving the sweep REJECTS. A pin check that
only ever passes certifies that every agent carries a deliberate cost pin while
a new one quietly inherits the session's, which is the decay this validator
exists to stop.

The other case worth pinning is that HIGH-PIN and BAD-VALUE stay distinguishable.
A gate regex like `^effort: *\\(low\\|medium\\|high\\)$` cannot express the valid
`xhigh`, so a correct pin fails as though it were malformed. A policy finding
must be arguable; a syntax finding must not be.

Stdlib only.
"""
import importlib.util
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "check-agent-pins.py")

spec = importlib.util.spec_from_file_location("pins", SCRIPT)
pins = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pins)

FAILURES = []


def check(ok, msg):
    print(f"  {'ok' if ok else 'FAIL'}: {msg}")
    if not ok:
        FAILURES.append(msg)


def agent(model="sonnet", effort="medium", fm=True):
    body = "\n# Agent\n\nBody text.\n"
    if not fm:
        return body
    lines = ["---", "name: a", "description: d"]
    if model:
        lines.append(f"model: {model}")
    if effort:
        lines.append(f"effort: {effort}")
    lines.append("---")
    return "\n".join(lines) + body


def write(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def run(files):
    with tempfile.TemporaryDirectory() as root:
        for rel, text in files.items():
            write(root, rel, text)
        return [p for rel in pins.agent_files(root)
                for p in pins.check_file(root, rel)]


def cases():
    check(run({"p/agents/a.md": agent()}) == [], "a fully pinned agent passes")

    p = run({"p/agents/a.md": agent(effort=None)})
    check(any("MISSING-EFFORT" in x for x in p), "an unpinned effort is caught")

    p = run({"p/agents/a.md": agent(model=None)})
    check(any("MISSING-MODEL" in x for x in p), "an unpinned model is caught")

    p = run({"p/agents/a.md": agent(effort="lo")})
    check(any("BAD-VALUE" in x for x in p),
          "a typo'd effort is BAD-VALUE, not silently inherited")

    # The distinction a plain value regex cannot make.
    p = run({"p/agents/a.md": agent(effort="xhigh")})
    check(any("HIGH-PIN" in x for x in p) and not any("BAD-VALUE" in x for x in p),
          "`xhigh` is a POLICY finding (HIGH-PIN), never a syntax one")
    check(any("revisit" in x or "POLICY_MAX" in x for x in p),
          "...and the message says how to override it deliberately")

    p = run({"p/agents/a.md": agent(effort="high")})
    check(any("HIGH-PIN" in x for x in p), "`high` exceeds the policy ceiling too")

    check(run({"p/agents/a.md": agent(model="claude-opus-4-1-20250805")}) == [],
          "a full model id is accepted, not just the short names")

    p = run({"p/agents/a.md": agent(fm=False)})
    check(any("NO-FRONTMATTER" in x for x in p), "a file with no frontmatter is caught")

    # A host whose agent files take no model or effort field gets the inverse rule.
    for h in ("grok", "opencode", "antigravity", "pi"):
        bare = "---\nname: a\ndescription: d\n---\nbody\n"
        check(run({f"hosts/{h}/overrides/agents/a.md": bare}) == [],
              f"a {h} agent with no pins passes")
        p = run({f"hosts/{h}/overrides/agents/a.md": agent()})
        check(any("HOST-PIN" in x for x in p) and not any("MISSING" in x for x in p),
              f"a {h} agent carrying a pin is HOST-PIN")

    # The built Grok and OpenCode agents are read too: their pins are taken away by a
    # rewrite (Grok) or a fork (OpenCode), so a rewrite that misses one ships a pin.
    bare = "---\nname: a\ndescription: d\n---\nbody\n"
    for rel in ("plugins/grok/planning/agents/a.md", "packages/opencode/agents/a.md",
                "plugins/antigravity/planning/agents/a.md", "packages/pi/agents/a.md"):
        with tempfile.TemporaryDirectory() as root:
            write(root, rel, agent())
            write(root, "core/agents/a.md", agent())
            _, built, probs = pins.sweep(root)
        check(built == [rel] and any("HOST-PIN" in x and rel in x for x in probs),
              f"a pin in the built {rel.split('/')[0]} agent is HOST-PIN ({built}, {probs})")
        with tempfile.TemporaryDirectory() as root:
            write(root, rel, bare)
            write(root, "core/agents/a.md", agent())
            _, built, probs = pins.sweep(root)
        check(built == [rel] and probs == [], f"a bare built agent at {rel} passes ({probs})")

    # Codex roles are TOML, and their model is a tier with a version.
    def role(model="gpt-6.1-terra", effort="medium"):
        return 'name = "planning:a"\n' + (f'model = "{model}"\n' if model else "") \
            + (f'model_reasoning_effort = "{effort}"\n' if effort else "") + "developer_instructions = 'x'\n"

    for label, text, want in (
        ("a role on a listed model", role(), None),
        ("a tier's model newer than the sample list", role("gpt-9.4-terra"), None),
        ("a role on a model Codex is retiring", role("gpt-5.6-terra"), "RETIRED-PIN"),
        ("a role on a tier Codex does not list", role("gpt-6.1-tera"), "BAD-VALUE"),
        ("a role on a name without a version", role("terra"), "BAD-VALUE"),
        ("a role with no model", role(model=None), "MISSING-MODEL"),
        ("a role with no effort", role(effort=None), "MISSING-EFFORT"),
        ("a role with a typo in its effort", role(effort="med"), "BAD-VALUE"),
        ("a role above the effort ceiling", role(effort="high"), "HIGH-PIN"),
        ("a role that is not TOML", "name = ", "NO-FRONTMATTER"),
    ):
        p = run({"hosts/codex/add/agents/a.toml": text})
        check(p == [] if want is None else len(p) == 1 and want in p[0], f"{label}: {want or 'passes'} ({p})")
    p = run({"hosts/codex/add/agents/a.toml": role("gpt-5.6-terra")})
    check("December 23, 2026" in p[0] and "gpt-6.1-terra" in p[0], f"...and it says when, and what to use ({p})")
    check(run({"hosts/codex/add/other/a.toml": "x = 1\n", "p/agents/a.toml": "x = 1\n"}) == [],
          "a TOML file that is not a Codex role is not read as one")

    # Population rules: READMEs and test data are not agents.
    with tempfile.TemporaryDirectory() as root:
        write(root, "p/agents/README.md", "# not an agent\n")
        write(root, "p/agents/tests/fixture.md", agent(effort=None))
        write(root, "p/agents/real.md", agent())
        found = pins.agent_files(root)
    check(found == ["p/agents/real.md"],
          "README.md and tests/ fixtures are excluded from the population")


def real_tree():
    check(pins.main([]) == 0, "every shipped agent is pinned within policy")
    files = pins.agent_files(pins.REPO_ROOT)
    # >= not ==: a correctly pinned new agent must not redden the suite. The
    # floor sits at or below the shipped count.
    # check-agent-pins.py carries the policy; this only guards against the sweep
    # silently finding nothing, which would let main() report a pass over zero.
    check(len(files) >= 2,
          f"the sweep sees the shipped agents and is not empty (saw {len(files)})")
    check(not any(f.replace(os.sep, "/").startswith(("plugins/", "packages/")) for f in files),
          f"the sweep reads the sources, never the generated copies ({files})")
    check(sum(f.endswith(".toml") for f in files) >= 4, f"the Codex role templates are among them ({files})")
    _, built, _ = pins.sweep(pins.REPO_ROOT)
    hosts = {b.replace(os.sep, "/").split("/")[0] + "/" + b.replace(os.sep, "/").split("/")[1]
             for b in built}
    check({"plugins/grok", "packages/opencode", "plugins/antigravity", "packages/pi"} <= hosts,
          f"the built Grok, OpenCode, Antigravity and Pi agents are read ({sorted(hosts)})")


if __name__ == "__main__":
    print("check-agent-pins fixtures:")
    cases()
    print("real tree:")
    real_tree()
    print()
    if FAILURES:
        print(f"FAIL: {len(FAILURES)} check(s) failed")
        sys.exit(1)
    print("OK")
