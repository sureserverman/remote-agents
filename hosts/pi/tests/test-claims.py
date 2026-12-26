#!/usr/bin/env python3
"""Capability-claim and local design-intake suite for Pi.

    python3 hosts/pi/tests/test-claims.py
"""
import copy
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve()
REPO = next(d for d in HERE.parents if (d / "build" / "build.py").is_file())
OUT = REPO / "packages" / "pi"
INTAKE = OUT / "scripts" / "design-intake.py"
QUALIFY = REPO / "hosts" / "pi" / "qualify" / "qualify.py"
FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run(args, **kw):
    return subprocess.run([sys.executable, "-B", *map(str, args)], capture_output=True,
                          text=True, timeout=60, **kw)


def make_pack(root, missing_asset=False, bad_snapshot=False):
    root.mkdir(parents=True)
    (root / "tokens.json").write_text(json.dumps({"color": {"fg": "#111111"}}))
    comp = root / "components"
    comp.mkdir()
    (comp / "button.json").write_text(json.dumps({"name": "button"}))
    screens = root / "screens"
    screens.mkdir()
    (screens / "home.json").write_text(json.dumps({"name": "home"}))
    digest = hashlib.sha256((comp / "button.json").read_bytes()).hexdigest()
    if bad_snapshot:
        digest = "0" * 64
    manifest = {
        "name": "demo-pack",
        "assets": ["components/button.json"] + (["assets/missing.png"] if missing_asset else []),
        "snapshot": {"files": {"components/button.json": digest}},
    }
    (root / "handoff.json").write_text(json.dumps(manifest))
    return root


def main():
    for p in (INTAKE, QUALIFY, OUT / "README.md"):
        check(f"{p.name} exists", p.is_file(), str(p))
    if FAILS:
        return 1

    # 1. Claim rows: real rows pass; mutations fail for the right reason.
    q = load(QUALIFY, "pi_qualify")
    import yaml
    host = yaml.safe_load((REPO / "hosts" / "pi" / "host.yaml").read_text())
    features = yaml.safe_load((REPO / "hosts" / "features.yaml").read_text())
    ids = [f["id"] for f in features["features"]]
    rows = host["features"]
    check("all 13 feature rows are present and valid with probe coverage",
          len(rows) == 13 and not q.validate_claim_rows(rows, ids, OUT, REPO),
          q.validate_claim_rows(rows, ids, OUT, REPO))
    omitted = [r for r in copy.deepcopy(rows) if r["id"] != "statusline"]
    check("an omitted feature id fails", any("do not match" in p
          for p in q.validate_claim_rows(omitted, ids, OUT, REPO)))
    dup = copy.deepcopy(rows) + [copy.deepcopy(rows[0])]
    check("a duplicated feature id fails",
          any("duplicate" in p for p in q.validate_claim_rows(dup, ids, OUT, REPO)))
    dead_probes = dict(q.FEATURE_PROBES)
    dead_probes["statusline"] = ["hosts/pi/tests/test-missing.py"]
    check("a dead probe/entry point fails",
          any("probe file is missing" in p
              for p in q.validate_claim_rows(rows, ids, OUT, REPO, probes=dead_probes)))
    loss = copy.deepcopy(rows)
    absent = next(r for r in loss if r["id"] == "design-sync")
    absent["status"] = "absent"
    absent["note"] = "panel omitted"
    check("an absent feature without a qualified loss note fails",
          any("qualified loss" in p for p in q.validate_claim_rows(loss, ids, OUT, REPO)))
    claim = copy.deepcopy(rows)
    next(r for r in claim if r["id"] == "statusline")["note"] = (
        "live-verified everywhere; probe: test-view.py")
    check("an unsupported live claim fails",
          any("unsupported live claim" in p for p in q.validate_claim_rows(claim, ids, OUT, REPO)))
    near = copy.deepcopy(rows)
    next(r for r in near if r["id"] == "review-dispatch")["note"] = (
        "provisional: live model dispatch verified working on pi 1.11.0; probe: test-dispatch.py")
    check("a near-synonym live assertion still fails",
          any("unsupported live claim" in p for p in q.validate_claim_rows(near, ids, OUT, REPO)))
    deadnote = copy.deepcopy(rows)
    next(r for r in deadnote if r["id"] == "statusline")["note"] = (
        "offline provisional; probe: test-view.py,test-missing.py")
    check("a dead probe filename in the note fails",
          any("dead probe referenced in note" in p
              for p in q.validate_claim_rows(deadnote, ids, OUT, REPO)))
    unqualified = copy.deepcopy(rows)
    next(r for r in unqualified if r["id"] == "design-sync")["note"] = (
        "works fully; probe: test-claims.py")
    check("live-unverified features without a qualifier fail",
          any("qualified/provisional" in p
              for p in q.validate_claim_rows(unqualified, ids, OUT, REPO)))

    # 2. Docs cover setup, removal, trust, model, continuation, usage, UI limits, recovery, design.
    readme = (OUT / "README.md").read_text(encoding="utf-8")
    required_docs = ["Install", "Remove", "Trust", "Model selection",
                     "Continuation opt-in", "Usage availability", "UI limits",
                     "Recovery", "Local design packs", "design-intake.py",
                     "/backlog", "/decisions", "/project-maturity"]
    check("README documents setup, removal, trust, model, continuation, usage, UI, recovery and design",
          all(x in readme for x in required_docs),
          [x for x in required_docs if x not in readme])
    check("README never claims Claude Design access from generic MCP support",
          "Claude Design access is not claimed" in readme
          and "not a design connector" in readme)
    check("qualify docs-claim scan accepts the README and rejects a live assertion",
          q.validate_docs_claims(OUT) == []
          and q.BANNED_CLAIMS.search("provisional: live model dispatch verified working") is not None)
    with tempfile.TemporaryDirectory() as t:
        bad_built = Path(t)
        (bad_built / "README.md").write_text(
            "Claude Design is supported through generic MCP connectors\n"
            "provisional: live model dispatch verified working\n")
        probs = q.validate_docs_claims(bad_built)
        check("qualify docs-claim scan rejects contradictory and live-claim README text",
              any("Claude Design" in p for p in probs)
              and any("unsupported live" in p for p in probs), probs)

    # 3. Local design-pack intake.
    with tempfile.TemporaryDirectory() as t:
        t = Path(t)
        good = make_pack(t / "pack")
        dest = t / "imported"
        r = run([INTAKE, "--source", good, "--dest", dest, "--json"])
        doc = json.loads(r.stdout) if r.stdout.strip() else {}
        check("a complete local pack imports into the same pack format",
              r.returncode == 0 and doc.get("ok") is True and dest.is_dir()
              and (dest / "tokens.json").is_file()
              and (dest / "components" / "button.json").is_file()
              and (dest / "handoff-import.json").is_file(), (r.stdout, r.stderr))
        meta = json.loads((dest / "handoff-import.json").read_text()) if dest.exists() else {}
        check("imported metadata records snapshot hashes and no connector claim",
              meta.get("connector") is None and meta.get("source_kind") == "local-read-only-pack"
              and meta.get("schema") == "pi-design-intake.v1"
              and meta.get("snapshot", {}).get("files", {}).get("components/button.json")
              and os.stat(dest / "components" / "button.json").st_mode & 0o777 == 0o444, meta)
        check("the imported pack still validates",
              run([OUT / "skills" / "applying-design-handoff" / "scripts" / "validate-handoff-pack.py",
                   dest]).returncode == 0)
        check("the source pack was not modified",
              (good / "tokens.json").is_file() and (good / "handoff.json").is_file())
        check("import metadata contains no absolute source path",
              "/tmp" not in json.dumps(meta) and str(good) not in json.dumps(meta), meta)
        # Nested documented layout: pack under handoff/ under a parent directory.
        parent = t / "parent"
        nested = parent / "handoff"
        make_pack(nested)
        (parent / "outside.txt").write_text("not part of the pack")
        nested_dest = t / "nested-import"
        r = run([INTAKE, "--source", parent, "--dest", nested_dest, "--json"])
        check("a nested handoff/ pack imports only its own root files",
              r.returncode == 0 and (nested_dest / "tokens.json").is_file()
              and not (nested_dest / "outside.txt").exists(), (r.stdout, r.stderr))
        bad_nested_parent = t / "bad-parent"
        make_pack(bad_nested_parent / "handoff", missing_asset=True)
        r = run([INTAKE, "--source", bad_nested_parent,
                 "--dest", t / "bad-nested-dest", "--json"])
        check("a nested pack still enforces missing assets and snapshot checks",
              r.returncode != 0 and not (t / "bad-nested-dest").exists()
              and "missing declared asset" in r.stdout, r.stdout)
        malformed = make_pack(t / "malformed-snap")
        mdoc = json.loads((malformed / "handoff.json").read_text())
        mdoc["snapshot"]["files"]["components/button.json"] = None
        (malformed / "handoff.json").write_text(json.dumps(mdoc))
        r = run([INTAKE, "--source", malformed, "--dest", t / "malformed-dest", "--json"])
        check("a non-string snapshot digest is rejected",
              r.returncode != 0 and not (t / "malformed-dest").exists()
              and "malformed snapshot digest" in r.stdout, r.stdout)

        missing_dest = t / "missing-dest"
        r = run([INTAKE, "--source", make_pack(t / "missing", missing_asset=True),
                 "--dest", missing_dest, "--json"])
        check("a missing declared asset is refused with no partial destination",
              r.returncode != 0 and not missing_dest.exists()
              and "missing declared asset" in r.stdout, r.stdout)

        bad_dest = t / "bad-snap-dest"
        r = run([INTAKE, "--source", make_pack(t / "bad-snap", bad_snapshot=True),
                 "--dest", bad_dest, "--json"])
        check("a mismatched snapshot is refused with no partial destination",
              r.returncode != 0 and not bad_dest.exists()
              and "mismatched snapshot" in r.stdout, r.stdout)

        link_dest = t / "link-dest"
        link_pack = make_pack(t / "link-pack")
        (link_pack / "tokens.json").unlink()
        (link_pack / "tokens.json").symlink_to(link_pack / "handoff.json")
        r = run([INTAKE, "--source", link_pack, "--dest", link_dest, "--json"])
        check("a symlinked asset is refused with no partial destination",
              r.returncode != 0 and not link_dest.exists() and "symlink" in r.stdout, r.stdout)

        if os.geteuid() != 0:
            denied_pack = make_pack(t / "denied")
            denied_dest = t / "denied-dest"
            secret = denied_pack / "screens" / "home.json"
            secret.chmod(0)
            try:
                r = run([INTAKE, "--source", denied_pack, "--dest", denied_dest, "--json"])
            finally:
                secret.chmod(0o644)
            check("denied access is refused with no partial destination",
                  r.returncode != 0 and not denied_dest.exists()
                  and "access denied" in r.stdout, r.stdout)
            denied_dir_pack = make_pack(t / "denied-dir")
            denied_dir_dest = t / "denied-dir-dest"
            subdir = denied_dir_pack / "components"
            subdir.chmod(0)
            try:
                r = run([INTAKE, "--source", denied_dir_pack, "--dest",
                         denied_dir_dest, "--json"])
            finally:
                subdir.chmod(0o755)
            check("an unreadable pack directory is refused with no partial destination",
                  r.returncode != 0 and not denied_dir_dest.exists()
                  and "access denied" in (r.stdout + r.stderr), (r.stdout, r.stderr))

        r = run([INTAKE, "--probe-connector", "--json"])
        conn = json.loads(r.stdout) if r.stdout.strip() else {}
        check("connector probe scans the host surface and does not claim Claude Design",
              r.returncode == 0 and conn.get("connector") is None
              and conn.get("claimed") is False
              and "configured MCP server surface scan" in conn.get("method", "")
              and "tool_inventory" in conn and conn.get("tool_inventory") is None
              and isinstance(conn.get("configured_mcp_servers"), list)
              and "Claude Design is not claimed" in conn.get("reason", ""), conn)
        with tempfile.TemporaryDirectory() as t2:
            t2 = Path(t2)
            agent_dir = t2 / "agent"
            agent_dir.mkdir()
            (agent_dir / "mcp.json").write_text(json.dumps({
                "mcpServers": {"figma-design": {"url": "https://example.invalid"}}}))
            env = {**os.environ, "PI_CODING_AGENT_DIR": str(agent_dir)}
            r = run([INTAKE, "--probe-connector", "--json"], env=env)
            cand = json.loads(r.stdout) if r.stdout.strip() else {}
            check("connector probe reports configured design-named MCP servers without claiming",
                  r.returncode == 0 and "figma-design" in cand.get("design_named_servers", [])
                  and cand.get("connector") is None and cand.get("claimed") is False
                  and "not claimed" in cand.get("reason", ""), cand)

    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
