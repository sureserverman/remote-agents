#!/usr/bin/env python3
"""Install, preview, inspect or remove the Antigravity plan statusLine.

Edits only the `statusLine` key in ~/.gemini/antigravity-cli/settings.json (or the
path given by --settings / $ANTIGRAVITY_SETTINGS), preserving every other value. A
custom statusLine is refused unless --chain is given; then it is kept as the chain's
base and restored on remove. Writes are atomic and fail safely on malformed,
unreadable, oversized or symlinked-loop settings.
"""
import argparse
import json
import os
import shlex
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
RENDERER = HERE / "statusline.py"
MAX_SETTINGS = 1024 * 1024
SCHEMA = "antigravity-planning-statusline.v1"
STATE_NAME = "planning-statusline-state.json"


def default_settings():
    env = os.environ.get("ANTIGRAVITY_SETTINGS")
    if env:
        return Path(env)
    return Path.home() / ".gemini" / "antigravity-cli" / "settings.json"


def die(message, code=2, as_json=False, extra=None):
    if as_json:
        doc = {"ok": False, "error": message}
        if extra:
            doc.update(extra)
        print(json.dumps(doc, sort_keys=True))
    else:
        print(f"statusline-install: {message}", file=sys.stderr)
    sys.exit(code)


def read_settings(path, as_json=False):
    """(target_path, data, existed). target follows a regular symlink; loops fail."""
    target = path
    if path.is_symlink():
        try:
            target = path.resolve(strict=True)
        except (OSError, RuntimeError) as e:
            die(f"settings symlink cannot be resolved: {e}", 3, as_json)
    if not target.exists():
        return target, {}, False
    try:
        st = target.stat()
    except OSError as e:
        die(f"cannot read settings: {e}", 3, as_json)
    if not target.is_file():
        die("settings path is not a regular file", 3, as_json)
    if st.st_size > MAX_SETTINGS:
        die("settings file is larger than 1 MiB", 3, as_json)
    try:
        raw = target.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as e:
        die(f"cannot read settings: {e}", 3, as_json)
    if not raw.strip():
        return target, {}, True
    try:
        data = json.loads(raw)
    except ValueError as e:
        die(f"settings is not valid JSON: {e}", 3, as_json)
    if not isinstance(data, dict):
        die("settings JSON is not an object", 3, as_json)
    return target, data, True


def state_path(settings_target):
    return settings_target.parent / STATE_NAME


def read_state(settings_target):
    p = state_path(settings_target)
    if not p.is_file() or p.is_symlink() or p.stat().st_size > 128 * 1024:
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        return None
    return doc


def desired_entry(base=""):
    cmd = f"python3 {shlex.quote(str(RENDERER))}"
    if base:
        cmd += f" --base {shlex.quote(base)}"
    return {"type": "command", "command": cmd, "stack_with_default": True}


def contains_our_renderer(entry):
    if not isinstance(entry, dict):
        return False
    command = entry.get("command")
    return isinstance(command, str) and str(RENDERER) in command and "statusline.py" in command


def base_from_entry(entry):
    if not isinstance(entry, dict):
        return ""
    command = entry.get("command")
    if not isinstance(command, str):
        return ""
    try:
        tokens = shlex.split(command)
    except ValueError:
        return ""
    for i, token in enumerate(tokens):
        if token == "--base" and i + 1 < len(tokens):
            return tokens[i + 1]
    return ""


def atomic_write(path, doc, mode=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    body = (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp",
                               dir=str(path.parent))
    try:
        os.fchmod(fd, mode if mode is not None else 0o600)
        os.write(fd, body)
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(tmp, path)
        tmp = None
    finally:
        if fd >= 0:
            os.close(fd)
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def plan_change(path, chain=False, as_json=False):
    target, data, existed = read_settings(path, as_json)
    if not RENDERER.is_file():
        return {"ok": False, "error": "renderer statusline.py is missing"}, target
    state = read_state(target)
    current = data.get("statusLine")
    installed = state.get("installed") if isinstance(state, dict) else None
    previous = state.get("previous") if isinstance(state, dict) else None
    base = ""
    action = "install"
    if current is None:
        entry = desired_entry()
        action = "install"
    elif installed is not None and current == installed:
        base = base_from_entry(current)
        entry = desired_entry(base)
        action = "update" if entry != current else "unchanged"
    elif contains_our_renderer(current):
        base = base_from_entry(current)
        entry = desired_entry(base)
        action = "update" if entry != current else "unchanged"
    else:
        if not chain:
            return {"ok": False, "action": "conflict",
                    "error": "existing statusLine differs; re-run with --chain to keep it as the base",
                    "current": current}, target
        if not isinstance(current, dict) or current.get("type") not in (None, "command"):
            return {"ok": False, "action": "conflict",
                    "error": "existing statusLine is not a command entry; refusing to replace it",
                    "current": current}, target
        command = current.get("command")
        if not isinstance(command, str) or not command.strip():
            return {"ok": False, "action": "conflict",
                    "error": "existing statusLine has no command string; refusing to replace it",
                    "current": current}, target
        if "plan-progress.py" in command or "statusline.py" in command:
            return {"ok": False, "action": "conflict",
                    "error": "existing statusLine already prints plan progress; refusing a duplicate bar",
                    "current": current}, target
        base = command
        entry = desired_entry(base)
        previous = current
        action = "chain"
    return {"ok": True, "action": action, "target": str(target), "existed": existed,
            "current": current, "desired": entry, "base": base, "previous": previous,
            "state": state}, target


def is_exact_ours(entry):
    if not isinstance(entry, dict) or entry.get("type") != "command":
        return False
    if not isinstance(entry.get("command"), str):
        return False
    return entry == desired_entry(base_from_entry(entry))


def apply_install(path, chain=False, json_out=False):
    plan, target = plan_change(path, chain, json_out)
    if not plan.get("ok"):
        die(plan.get("error", "refused"), 2, json_out, plan)
    action = plan["action"]
    if action == "unchanged":
        if json_out:
            print(json.dumps({"ok": True, "action": action, "target": str(target)}, sort_keys=True))
        else:
            print(f"statusline already installed in {target}")
        return
    _, data, _ = read_settings(path, json_out)
    if data.get("statusLine") != plan.get("current"):
        die("settings changed while planning; no change written", 2, json_out)
    old_mode = None
    try:
        old_mode = target.stat().st_mode & 0o777
    except OSError:
        pass
    sp = state_path(target)
    old_state_bytes = None
    if sp.is_file() and not sp.is_symlink():
        try:
            old_state_bytes = sp.read_bytes()
        except OSError:
            old_state_bytes = None
    state = {"schema": SCHEMA, "installed": plan["desired"],
             "previous": plan.get("previous") if action == "chain" else
                         (plan["state"] or {}).get("previous")}
    try:
        atomic_write(sp, state, 0o600)
    except OSError as e:
        die(f"cannot write statusline state; settings unchanged: {e}", 3, json_out)
    data["statusLine"] = plan["desired"]
    try:
        atomic_write(target, data, old_mode)
    except OSError as e:
        try:
            if old_state_bytes is not None:
                tmp = Path(str(sp) + ".restore")
                tmp.write_bytes(old_state_bytes)
                os.replace(tmp, sp)
            elif sp.exists():
                sp.unlink()
        except OSError:
            pass
        die(f"cannot write settings; previous state restored: {e}", 3, json_out)
    if json_out:
        print(json.dumps({"ok": True, "action": action, "target": str(target),
                          "statusLine": plan["desired"]}, sort_keys=True))
    else:
        print(f"statusLine {action}: {target}")


def remove(path, json_out=False):
    target, data, existed = read_settings(path, json_out)
    if not existed:
        if json_out:
            print(json.dumps({"ok": True, "action": "absent", "target": str(target)}, sort_keys=True))
        else:
            print(f"no settings file at {target}")
        return
    state = read_state(target)
    current = data.get("statusLine")
    installed = state.get("installed") if isinstance(state, dict) else None
    ours = (installed is not None and current == installed) or \
        (state is None and is_exact_ours(current))
    if current is None:
        action, changed = "absent", False
    elif ours:
        previous = state.get("previous") if isinstance(state, dict) else None
        if previous is None and is_exact_ours(current):
            base = base_from_entry(current)
            if base:
                previous = {"type": "command", "command": base}
        if previous is not None:
            data["statusLine"] = previous
            action = "restored"
        else:
            data.pop("statusLine", None)
            action = "removed"
        old_mode = None
        try:
            old_mode = target.stat().st_mode & 0o777
        except OSError:
            pass
        atomic_write(target, data, old_mode)
        changed = True
    else:
        action, changed = "kept-edited", False
    sp = state_path(target)
    if sp.exists() and not sp.is_symlink():
        try:
            sp.unlink()
        except OSError:
            pass
    if json_out:
        print(json.dumps({"ok": True, "action": action, "changed": changed,
                          "target": str(target)}, sort_keys=True))
    else:
        print(f"statusLine {action}: {target}")


def status(path, json_out=False):
    target, data, existed = read_settings(path, json_out)
    state = read_state(target) if existed else None
    current = data.get("statusLine") if existed else None
    installed = state.get("installed") if isinstance(state, dict) else None
    ours = bool(installed is not None and current == installed) or contains_our_renderer(current)
    doc = {"ok": True, "target": str(target), "existed": existed,
           "installed": ours, "statusLine": current, "state": state}
    if json_out:
        print(json.dumps(doc, sort_keys=True))
    else:
        print(f"target: {target}")
        print(f"installed: {'yes' if ours else 'no'}")
        print(f"statusLine: {json.dumps(current, sort_keys=True) if current is not None else 'none'}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--install", action="store_true")
    mode.add_argument("--status", action="store_true")
    mode.add_argument("--remove", action="store_true")
    mode.add_argument("--preview", action="store_true")
    ap.add_argument("--chain", action="store_true",
                    help="keep an existing custom statusLine as the chain's base")
    ap.add_argument("--settings", help="settings.json path (default ~/.gemini/antigravity-cli/settings.json)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    path = Path(args.settings) if args.settings else default_settings()
    if args.status:
        status(path, args.json)
    elif args.remove:
        remove(path, args.json)
    elif args.preview:
        plan, _ = plan_change(path, args.chain, args.json)
        if args.json:
            print(json.dumps(plan, sort_keys=True))
        else:
            print(f"action: {plan.get('action')}")
            print(f"target: {plan.get('target')}")
            print(f"desired: {json.dumps(plan.get('desired'), sort_keys=True)}")
            if not plan.get("ok"):
                print(f"error: {plan.get('error')}")
        sys.exit(0 if plan.get("ok") else 2)
    else:
        apply_install(path, args.chain, args.json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
