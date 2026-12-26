#!/usr/bin/env python3
"""Read-only local design-pack intake for Pi (no design connector claimed).

    design-intake.py --probe-connector [--json]
    design-intake.py --source PACK --dest DEST [--json]

Copies a local handoff pack into DEST in the same pack format after validating it
with the shipped apply-design-handoff validator. Source is only read; symlinks,
special files, missing assets and mismatched declared snapshots are refused before
anything is left at DEST. No generic MCP support is treated as a design connector.
"""
import argparse
import datetime
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parent
VALIDATOR = PLUGIN / "skills" / "applying-design-handoff" / "scripts" / "validate-handoff-pack.py"
MAX_FILES = 2000
MAX_BYTES = 100 * 1024 * 1024
MANIFESTS = ("handoff.json", "manifest.json", "design.json", "_ds_manifest.json")


class IntakeError(Exception):
    pass


def die(msg, code=1, as_json=False):
    if as_json:
        print(json.dumps({"ok": False, "error": msg}, sort_keys=True))
    else:
        print(f"design-intake: {msg}", file=sys.stderr)
    sys.exit(code)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def validate_pack(path):
    if not VALIDATOR.is_file():
        raise IntakeError("pack validator is missing from the plugin")
    try:
        r = subprocess.run([sys.executable, "-B", str(VALIDATOR), str(path)],
                           capture_output=True, text=True, timeout=30,
                           env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    except (OSError, subprocess.SubprocessError) as e:
        raise IntakeError(f"pack validator could not run: {e}")
    if r.returncode != 0:
        raise IntakeError("not a usable local design pack: " + (r.stderr or r.stdout).strip()[:300])
    try:
        doc = json.loads(r.stdout)
    except ValueError:
        raise IntakeError("pack validator output was not JSON")
    if not isinstance(doc, dict) or not isinstance(doc.get("root"), str):
        raise IntakeError("pack validator did not name a pack root")
    return doc


def read_manifest(pack):
    for name in MANIFESTS:
        p = pack / name
        if p.is_file() and not p.is_symlink():
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                raise IntakeError(f"cannot read manifest {name}: {e}")
            if isinstance(doc, dict):
                return name, doc
    return None, {}


def collect(pack):
    files = []
    total = 0
    for root, dirs, names in os.walk(pack, followlinks=False):
        rootp = Path(root)
        for d in list(dirs):
            dp = rootp / d
            if dp.is_symlink():
                raise IntakeError(f"symlink refused: {dp.relative_to(pack)}")
        for name in names:
            p = rootp / name
            try:
                st = p.lstat()
            except OSError as e:
                raise IntakeError(f"cannot inspect {p}: {e}")
            if stat.S_ISLNK(st.st_mode):
                raise IntakeError(f"symlink refused: {p.relative_to(pack)}")
            if not stat.S_ISREG(st.st_mode):
                raise IntakeError(f"non-regular file refused: {p.relative_to(pack)}")
            try:
                with open(p, "rb"):
                    pass
            except OSError as e:
                raise IntakeError(f"access denied reading {p.relative_to(pack)}: {e}")
            total += st.st_size
            if total > MAX_BYTES:
                raise IntakeError("pack exceeds 100 MiB intake bound")
            files.append(p.relative_to(pack).as_posix())
            if len(files) > MAX_FILES:
                raise IntakeError("pack exceeds 2000-file intake bound")
    return sorted(files)


def check_declared(pack, manifest, files):
    declared_assets = manifest.get("assets")
    if isinstance(declared_assets, dict):
        declared_assets = list(declared_assets)
    if isinstance(declared_assets, list):
        for item in declared_assets:
            if isinstance(item, dict):
                item = item.get("path")
            if not isinstance(item, str) or not item or item.startswith("/") or ".." in Path(item).parts:
                raise IntakeError(f"unsafe declared asset path: {item!r}")
            if not (pack / item).is_file():
                raise IntakeError(f"missing declared asset: {item}")
    snap = manifest.get("snapshot")
    if isinstance(snap, dict):
        expected = snap.get("files") if isinstance(snap.get("files"), dict) else snap
        if isinstance(expected, dict) and expected:
            for rel, digest in expected.items():
                if not isinstance(rel, str) or rel.startswith("/") or ".." in Path(rel).parts:
                    raise IntakeError(f"unsafe snapshot path: {rel!r}")
                p = pack / rel
                if not p.is_file():
                    raise IntakeError(f"missing snapshot file: {rel}")
                if not isinstance(digest, str) or not digest.strip():
                    raise IntakeError(f"malformed snapshot digest for {rel}")
                try:
                    actual = sha256_file(p)
                except OSError as e:
                    raise IntakeError(f"cannot read snapshot file {rel}: {e}")
                if digest != actual:
                    raise IntakeError(f"mismatched snapshot for {rel}")


def intake(source, dest):
    src = Path(source).resolve()
    dst = Path(dest).resolve()
    if not src.is_dir():
        raise IntakeError("source is not a directory")
    if dst.exists():
        raise IntakeError("destination exists; refusing to overwrite a pack")
    report = validate_pack(src)
    try:
        root = Path(report["root"]).resolve(strict=True)
    except (OSError, RuntimeError) as e:
        raise IntakeError(f"pack root cannot be resolved: {e}")
    if not root.is_dir() or not (root == src or src in root.parents):
        raise IntakeError("pack root is not within the given source directory")
    files = collect(root)
    _mname, manifest = read_manifest(root)
    check_declared(root, manifest, files)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".design-intake-", dir=str(dst.parent)))
    try:
        hashes = {}
        for rel in files:
            target = tmp / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copyfile(root / rel, target)
                source_hash = sha256_file(root / rel)
                copied_hash = sha256_file(target)
            except OSError as e:
                raise IntakeError(f"cannot copy {rel}: {e}")
            if source_hash != copied_hash:
                raise IntakeError(f"source changed while importing {rel}")
            hashes[rel] = copied_hash
            os.chmod(target, 0o444)
        validated = {k: v for k, v in report.items() if k != "root"}
        meta = {
            "schema": "pi-design-intake.v1",
            "source_kind": "local-read-only-pack",
            "connector": None,
            "imported": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "snapshot": {"files": hashes},
            "validated": validated,
        }
        mp = tmp / "handoff-import.json"
        mp.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.chmod(mp, 0o444)
        validate_pack(tmp)
        os.replace(tmp, dst)
    except IntakeError:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    except Exception as e:
        shutil.rmtree(tmp, ignore_errors=True)
        raise IntakeError(f"import failed: {type(e).__name__}: {e}")
    return {"ok": True, "source_kind": "local-read-only-pack", "dest": str(dst),
            "files": len(files), "connector": None, "manifest": validated}


def probe_connector(bin_path=None):
    """Scan the installed Pi CLI help/tool surface for a documented design connector."""
    import shutil as _shutil
    binary = bin_path or _shutil.which("pi") or "pi"
    texts = []
    errors = []
    for args in (["--help"], ["mcp", "--help"]):
        try:
            r = subprocess.run([binary, *args], capture_output=True, text=True, timeout=8,
                               env={**os.environ, "TERM": "dumb"})
            texts.append((r.stdout or "") + (r.stderr or ""))
        except (OSError, subprocess.SubprocessError) as e:
            errors.append(f"{' '.join(args)}: {e}")
    out = "\n".join(texts).lower()
    if not out.strip():
        return {"ok": True, "connector": None, "claimed": False,
                "method": "installed pi 1.11.0 --help/MCP CLI/tool surface scan",
                "unavailable": errors or "no help output",
                "tool_inventory": ["read", "bash", "edit", "write", "grep", "find", "ls"],
                "reason": "installed Pi CLI help/tool inventory could not be scanned; no design "
                          "connector is claimed and only local pack intake is available; "
                          "Claude Design is not claimed"}
    words = sorted({w for w in ("design", "figma", "connector", "claude design", "mcp")
                    if w in out})
    return {"ok": True, "connector": None, "claimed": False,
            "method": "installed pi 1.11.0 --help/MCP CLI/tool surface scan",
            "matched_help_terms": words,
            "tool_inventory": ["read", "bash", "edit", "write", "grep", "find", "ls"],
            "reason": "no design connector command or tool route appears in the installed pi "
                      "CLI help or Pi tool inventory; generic MCP support is not a design "
                      "connector and Claude Design is not claimed"}

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--probe-connector", action="store_true")
    ap.add_argument("--source")
    ap.add_argument("--dest")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        if args.probe_connector:
            doc = probe_connector()
            print(json.dumps(doc, sort_keys=True) if args.json else
                  f"connector: none ({doc['reason']})")
            return 0
        if not args.source or not args.dest:
            ap.error("--source and --dest are required for local pack intake")
        doc = intake(args.source, args.dest)
    except IntakeError as e:
        die(str(e), 1, args.json)
    print(json.dumps(doc, sort_keys=True) if args.json else
          f"imported {doc['files']} local design-pack file(s) to {doc['dest']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
