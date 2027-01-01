#!/usr/bin/env python3
"""Every host that ships the handoff ships core's state and handoff code byte for byte.

The builds are derived from each `hosts/<host>/host.yaml` through the build's own
validated schema (`build/host_schema.py`), not a list kept in this test: a new host
joins the check with its `host.yaml` and its `out:` path. The six required names are
asserted independently, and a host or output path that is missing, malformed or
outside the repository's toplevel fails.

For every host:
  * the execution-state and handoff writers and companions (`plan-state.py`,
    `plan_state.py`, `plan-progress.py`, `closeout_state.py`, `run-card.py`,
    `owner-decision.py`, `handoff-envelope.py`, `handoff_v2.py`,
    `handoff_destination.py`, `handoff_finished.py`) must be byte-identical to core.
  * every other core script under `skills/executing-plans/scripts/` and the core lib
    modules is either shipped byte-identical to core, transformed by a declared
    `rewrites:` rule in the host's `host.yaml` (the rule must reproduce it), excluded
    by `host.yaml`, or a recorded fork in `overrides.lock` whose `base_sha256` matches
    the core file and whose `host_fact` names the host fact that forces it.
  * the built output ships `references/handoff-protocol.md`, the contract that
    `session-handoff.md` links to.
  * rule 1 of the five stop rules says that a request in chat counts too, in core, in
    every override of `session-handoff.md` and in every build (BL-SP-090).
"""
import hashlib
import importlib.util
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = "skills/executing-plans/scripts"
CORE_LIBS = ("plan_parser.py", "records_home.py", "staleness.py")
REQUIRED_HOSTS = ("claude", "codex", "grok", "opencode", "antigravity", "pi")
WRITERS_AND_COMPANIONS = (
    "plan-state.py", "plan_state.py", "plan-progress.py", "closeout_state.py",
    "run-card.py", "owner-decision.py",
    "handoff-envelope.py", "handoff_v2.py", "handoff_destination.py",
    "handoff_finished.py",
)
HANDOFF = "skills/executing-plans/references/session-handoff.md"
CHAT = ("**A request the owner makes in chat counts too**: at the next stage gate take the "
        "handoff path with this same reason, whatever `context-usage.py` answers, and do not look for "
        "a request file.")
FAILURES = []


def check(cond, msg):
    print(f"  {'ok' if cond else 'FAIL'}: {msg}")
    if not cond:
        FAILURES.append(msg)
    return cond


def host_schema():
    path = REPO / "build" / "host_schema.py"
    spec = importlib.util.spec_from_file_location("cross_host_build_schema", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def derive_builds():
    """{host: output/config} from validated hosts/<host>/host.yaml files, plus problems."""
    schema = host_schema()
    builds, problems = {}, []
    top = REPO.resolve()
    for path in sorted((REPO / "hosts").glob("*/host.yaml")):
        host = path.parent.name
        try:
            cfg = schema.load_host(path, host)
        except Exception as exc:
            problems.append(f"hosts/{host}/host.yaml is not a valid host: {exc}")
            continue
        out = cfg["out"]
        rel = Path(out)
        if not out or rel.is_absolute() or ".." in rel.parts or ".git" in rel.parts:
            problems.append(f"hosts/{host}/host.yaml: out {out!r} is not a safe relative path")
            continue
        lexical = os.path.normpath(os.path.join(str(REPO), out))
        if not os.path.lexists(lexical):
            problems.append(f"host {host}: output {out!r} does not exist (missing build)")
            continue
        resolved = os.path.realpath(lexical)
        if resolved != lexical:
            problems.append(f"host {host}: output {out!r} goes through a symlink")
            continue
        if not os.path.isdir(resolved):
            problems.append(f"host {host}: output {out!r} is not a directory")
            continue
        if top not in Path(resolved).parents:
            problems.append(f"host {host}: output {out!r} is outside the repository toplevel")
            continue
        builds[host] = {"dir": Path(resolved), "out": out, "cfg": cfg,
                        "exclude": [schema.glob_re(g) for g in cfg["exclude"]]}
    for i, a in enumerate(sorted(builds)):
        for b in sorted(builds)[i + 1:]:
            pa, pb = str(builds[a]["dir"]), str(builds[b]["dir"])
            if pa == pb or pa.startswith(pb + os.sep) or pb.startswith(pa + os.sep):
                problems.append(f"hosts {a} and {b} outputs overlap: {pa!r}, {pb!r}")
    names, required = set(builds), set(REQUIRED_HOSTS)
    for missing in sorted(required - names):
        problems.append(f"required host {missing!r} has no build under hosts/{missing}/host.yaml")
    for extra in sorted(names - required):
        problems.append(f"host {extra!r} is not one of the six required host names {list(REQUIRED_HOSTS)}")
    return builds, problems


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_lock(host):
    """{core-relpath: entry} from hosts/<host>/overrides.lock, or {}."""
    path = REPO / "hosts" / host / "overrides.lock"
    if not path.is_file():
        return {}
    schema = host_schema()
    doc = schema.load_yaml(path)
    if doc is None:
        return {}
    if not isinstance(doc, dict):
        raise ValueError(f"{path} must be a mapping")
    return {rel: entry for rel, entry in doc.items() if isinstance(entry, dict)}


def excluded(cfg, core_rel):
    return any(pattern.match(core_rel) for pattern in cfg["exclude"])


def rewritten(cfg, core_rel, text):
    """core text after the host.yaml rewrites whose glob matches core_rel."""
    for rule in cfg["rewrites"]:
        if rule["match"].match(core_rel):
            text = rule["pattern"].sub(rule["replace"], text)
    return text


def rule_one(path):
    """Rule 1 of § The five stop rules in one line, or empty."""
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    rules = text.partition("\n## The five stop rules\n")[2].partition("\n## ")[0]
    return " ".join(rules.partition("\n1. ")[2].partition("\n2. ")[0].split())


def main():
    builds, problems = derive_builds()
    check(not problems,
          "hosts are derived from validated host.yaml output paths, all six present"
          + (f" ({problems})" if problems else ""))
    check(set(builds) == set(REQUIRED_HOSTS) and len(builds) == 6,
          f"the six required host names are present independently: {list(REQUIRED_HOSTS)}")

    core_scripts = sorted(p.name for p in (REPO / "core" / SCRIPTS).iterdir()
                          if p.is_file() and p.name != "__pycache__")
    core_libs = [name for name in CORE_LIBS if (REPO / "core" / "lib" / name).is_file()]
    check(len(core_scripts) >= 10 and len(core_libs) == len(CORE_LIBS),
          f"core ships the scripts ({len(core_scripts)}) and libs ({len(core_libs)}) this check compares")

    overrides = sorted((REPO / "hosts").glob(f"*/overrides/{HANDOFF}"))
    check(len(overrides) == 5, f"five hosts override session-handoff.md ({len(overrides)})")
    for path in (REPO / "core" / HANDOFF, *overrides,
                 *(builds[host]["dir"] / HANDOFF for host in sorted(builds))):
        check(CHAT in rule_one(path),
              f"{path.relative_to(REPO)}: stop rule 1 takes a request made in chat")

    for host in sorted(REQUIRED_HOSTS):
        if host not in builds:
            continue
        cfg = builds[host]
        build = cfg["dir"]
        print(host)
        try:
            lock = load_lock(host)
        except Exception as exc:
            check(False, f"{host}: overrides.lock cannot be read: {exc}")
            continue
        for names, core_dir, rel_prefix in (
                (core_scripts, REPO / "core" / SCRIPTS, SCRIPTS),
                (core_libs, REPO / "core" / "lib", "lib")):
            for name in names:
                core_rel = f"{rel_prefix}/{name}"
                core_file = core_dir / name
                built_file = build / core_rel
                writer = name in WRITERS_AND_COMPANIONS
                if not built_file.is_file():
                    ok = excluded(cfg, core_rel) and not writer
                    check(ok, f"{host}: ships {core_rel} (or excludes it in host.yaml"
                              + ("; a writer/companion may not be dropped)" if writer else ")"))
                    continue
                core_bytes = core_file.read_bytes()
                built_bytes = built_file.read_bytes()
                if built_bytes == core_bytes:
                    check(True, f"{host} ships core's {name} unchanged")
                    continue
                if writer:
                    check(False, f"{host} ships core's {name} unchanged (writer/companion drifted)")
                    continue
                try:
                    expected = rewritten(cfg["cfg"], core_rel,
                                         core_bytes.decode("utf-8")).encode("utf-8")
                except Exception:
                    expected = core_bytes
                if expected != core_bytes and built_bytes == expected:
                    check(True, f"{host} ships core's {name} with its declared host.yaml rewrite")
                    continue
                entry = lock.get(core_rel)
                base = entry.get("base_sha256") if entry else None
                if base == hashlib.sha256(core_bytes).hexdigest() \
                        and isinstance(entry.get("host_fact"), str) and entry["host_fact"].strip():
                    check(True, f"{host} ships core's {name} as a current locked fork")
                else:
                    check(False, f"{host} ships core's {name} unchanged, rewritten by a declared rule, "
                                 f"or a current locked fork (unexplained difference)")
        check((build / "references" / "handoff-protocol.md").is_file(),
              f"{host} ships references/handoff-protocol.md")

    if FAILURES:
        print(f"\n{len(FAILURES)} failure(s)", file=sys.stderr)
        for failure in FAILURES:
            print(f"  ✗ {failure}", file=sys.stderr)
        return 1
    print("\nall checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
