#!/usr/bin/env python3
"""statusline-install-grok — wire the plan progress bar into Grok's status row.

Grok draws one optional row under the prompt from `[ui.status_line]` in its own
config.toml; a `command` row runs a program with the session JSON on stdin and shows
what it prints. The bar is that program: statusline-chain.sh, which runs a base row
first and prints the bar on the next line while a plan is executing. A plugin cannot
set the row (only the user's own config can), so this script edits the one table.

CLI:
    statusline-install-grok.py               install or repair the row (default)
    statusline-install-grok.py --install     same, explicit
    statusline-install-grok.py --status      report what the row runs now
    statusline-install-grok.py --remove      put back the row that was there before
    statusline-install-grok.py --force       (with --install) replace a builtin row,
                                             or a command row that draws the bar itself

The config is $GROK_HOME/config.toml, else ~/.grok/config.toml; a symlink is followed.
Only the `[ui.status_line]` table's `type` and `command` lines change, plus a
`refresh_interval` of 5 s when the table sets none (Grok otherwise redraws the row only
on its own session's events, so an idle session's bar would not follow a plan another
agent advances). Every other key,
comment and blank line in the file stays byte for byte. What the table held before is
saved beside the config (planning-statusline-saved.json) so --remove can restore it.

What the existing row decides:
    none, or type disabled    a command row running the chain is written
    a command row of ours     repaired in place
    another command row       kept as the base: its command line is saved to
                              planning-statusline-base.sh and the chain runs it first
    a builtin row             refused (exit 1) unless --force replaces it
"""
import argparse
import importlib.util
import json
import os
import re
import shlex
import sys
import tempfile
from pathlib import Path

try:
    import tomllib
except ImportError:  # Python < 3.11: read the table by its text alone
    tomllib = None

HERE = Path(__file__).resolve().parent
CHAIN = HERE / "statusline-chain.sh"
CHAIN_REL = "skills/executing-plans/scripts/statusline-chain.sh"
SAVED_NAME = "planning-statusline-saved.json"
BASE_NAME = "planning-statusline-base.sh"
HEADER_RE = re.compile(r"^\s*\[\s*ui\s*\.\s*status_line\s*\]\s*(#.*)?$")
TABLE_RE = re.compile(r"^\s*\[")
KEY_RE = {k: re.compile(r"^\s*%s\s*=" % k) for k in ("type", "command", "refresh_interval")}
# Grok re-runs a command row only when its own session changes; this timer lets an idle
# session's bar follow a plan another agent advances. Each run takes about 0.3 s.
REFRESH_S = 5
DISABLED = {"disabled", "off", "none", "hidden"}


def die(msg, code=2):
    print(f"statusline-install-grok: {msg}", file=sys.stderr)
    sys.exit(code)


def grok_home():
    return Path(os.environ.get("GROK_HOME") or Path.home() / ".grok")


def config_path():
    """The file to edit: the symlink's target when config.toml is one."""
    p = grok_home() / "config.toml"
    return Path(os.path.realpath(p)) if p.is_symlink() else p


TOML_ESCAPES = {"\\": "\\\\", '"': '\\"', "\b": "\\b", "\t": "\\t", "\n": "\\n",
                "\f": "\\f", "\r": "\\r"}


def toml_str(s):
    """A TOML basic string. TOML allows no control character in one, and the command
    borrowed from statusline-install.py holds a tab and a newline."""
    return '"' + "".join(TOML_ESCAPES.get(c) or (f"\\u{ord(c):04X}" if ord(c) < 0x20
                                              or ord(c) == 0x7F else c) for c in s) + '"'


def resolve_command():
    """The command Grok runs, and how it finds the chain script.

    Installed into Grok (`grok plugin install`), the plugin sits at
    $GROK_HOME/installed-plugins/<name>-<hash>, a path with no version in it; another
    install lands beside it rather than replacing it. So the command picks, each time
    the row is drawn, the copy whose plugin.json carries the highest version, sorted
    field by field (no `sort -V`, which macOS's sort lacks). The Grok build keeps its
    manifest in .grok-plugin/, a Claude build in .claude-plugin/; the first found counts. Run from a Claude plugin
    cache, it reuses statusline-install.py's render-time resolution; from a checkout, the
    literal path.
    """
    parts = CHAIN.parts
    if "installed-plugins" in parts:
        d = Path(*parts[:parts.index("installed-plugins") + 1])
        script = (
            "d=%s; s=%s; "
            'p=$(for f in "$d"/*/"$s"; do [ -f "$f" ] || continue; r=${f%%/"$s"}; '
            "v=$(sed -n 's/.*\"version\"[[:space:]]*:[[:space:]]*\"\\([^\"]*\\)\".*/\\1/p' "
            '"$r/.grok-plugin/plugin.json" "$r/.claude-plugin/plugin.json" 2>/dev/null | head -1); '
            'printf "%%s\\t%%s\\n" "${v:-0}" "$f"; '
            "done | sort -t. -k1,1n -k2,2n -k3,3n | tail -1 | cut -f2-); "
            '[ -n "$p" ] && exec bash "$p"'
        ) % (shlex.quote(str(d)), shlex.quote(CHAIN_REL))
        return f"sh -c {shlex.quote(script)}"
    spec = importlib.util.spec_from_file_location("statusline_install", HERE / "statusline-install.py")
    if spec and spec.loader and (HERE / "statusline-install.py").is_file():
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.resolve_command(str(CHAIN))[0]
    return f"bash {shlex.quote(str(CHAIN))}"


def one_line_command(text):
    """`text` with a multi-line command of ours in the row's table put on one line.

    `grok plugin install` rewrites config.toml, and a command holding a newline (the row
    3.x wrote, and any row run from a Claude plugin cache) comes back as a multi-line
    string. Only our own is joined: read_row refuses another one. Needs tomllib.
    """
    lines = text.splitlines(keepends=True)
    start = next((i for i, l in enumerate(lines) if HEADER_RE.match(l)), None)
    if tomllib is None or start is None:
        return text
    try:
        row = (tomllib.loads(text).get("ui") or {}).get("status_line") or {}
    except tomllib.TOMLDecodeError:
        return text
    if not is_ours(row):
        return text
    for i in range(start + 1, len(lines)):
        if TABLE_RE.match(lines[i]):
            break
        if not KEY_RE["command"].match(lines[i]):
            continue
        rest = lines[i].split("=", 1)[1].strip()
        quote = rest[:3]
        if quote not in ('"""', "'''"):
            break
        last = i if quote in rest[3:] else next(
            (j for j in range(i + 1, len(lines)) if quote in lines[j]), None)
        if last is None:
            break
        new = "".join(lines[:i] + [f"command = {toml_str(row['command'])}\n"] + lines[last + 1:])
        try:  # an escaped quote inside the string would end it early: then leave it alone
            same = tomllib.loads(new) == tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            same = False
        return new if same else text
    return text


def read_row(text):
    """(start, end, row) for the [ui.status_line] table: line indexes and its values.

    start is None when there is no such table. A row Grok would read from another
    shape (an inline table, dotted keys under [ui]) is refused rather than guessed at.
    """
    lines = text.splitlines(keepends=True)
    start = next((i for i, l in enumerate(lines) if HEADER_RE.match(l)), None)
    row = {}
    if tomllib is not None:
        try:
            doc = tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            die(f"{config_path()} is not valid TOML ({e}); nothing was changed")
        row = (doc.get("ui") or {}).get("status_line") or {}
        if row and start is None:
            die("the status row is not written as a [ui.status_line] table; "
                "edit it by hand, nothing was changed")
    if start is None:
        return None, None, {}
    end = next((i for i in range(start + 1, len(lines)) if TABLE_RE.match(lines[i])), len(lines))
    if tomllib is None:
        for l in lines[start + 1:end]:
            for k, rx in KEY_RE.items():
                if rx.match(l):
                    v = l.split("=", 1)[1].strip()
                    row[k] = v[1:-1] if v[:1] in "\"'" else v
    for l in lines[start + 1:end]:
        if KEY_RE["command"].match(l) and ("'''" in l or '"""' in l):
            die("the row's command is a multi-line string; edit it by hand, nothing was changed")
    return start, end, row


def is_ours(row):
    return "statusline-chain.sh" in str(row.get("command", ""))


def toml_value(v):
    return str(v) if isinstance(v, int) else toml_str(v)


def set_keys(lines, start, end, values):
    """Replace or add the keys in `values` inside the table, leaving every other line."""
    out = list(lines)
    for key in reversed(list(values)):
        new = f"{key} = {toml_value(values[key])}\n"
        idx = next((i for i in range(start + 1, end) if KEY_RE[key].match(out[i])), None)
        if idx is None:
            out.insert(start + 1, new)
            end += 1
        else:
            out[idx] = new
    return out


def write_atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config.toml.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def cmd_status():
    path = config_path()
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    _s, _e, row = read_row(one_line_command(text))
    kind = row.get("type", "disabled") if row else "absent"
    print(f"config: {path}")
    print(f"row: {kind}" + (f" -> {row.get('command')}" if row.get("command") else ""))
    print("wired to the plan bar: " + ("yes" if is_ours(row) else "no"))
    saved = grok_home() / SAVED_NAME
    if saved.exists():
        print(f"earlier row saved for --remove: {saved}")
    return 0


def cmd_install(force):
    path = config_path()
    existed = path.exists()
    original = path.read_text(encoding="utf-8") if existed else ""
    text = one_line_command(original)
    start, end, row = read_row(text)
    kind = str(row.get("type", "disabled")).lower() if row else "absent"
    command = resolve_command()
    ours = is_ours(row)
    home = grok_home()
    saved = home / SAVED_NAME
    base = home / BASE_NAME
    prefix, note = "", ""
    home.mkdir(parents=True, exist_ok=True)  # before Grok's first run there is none yet

    if ours:
        # A repair keeps the base an earlier install chained.
        m = re.match(r"^PLAN_STATUSLINE_BASE=('[^']*'|\S+)\s+", str(row.get("command", "")))
        if m:
            prefix = m.group(0)
    elif kind == "builtin" and not force:
        die("the status row is Grok's builtin one, and a command row would replace it; "
            "re-run with --force to replace it (--remove puts it back)", 1)
    elif kind == "command":
        current = str(row.get("command", ""))
        if "plan-progress.py" in current and not force:
            die(f"the current command row already runs plan-progress.py ({current}); "
                "chaining it would draw the bar twice. Re-run with --force to replace it", 1)
        if "plan-progress.py" not in current:
            base.write_text("#!/bin/bash\n# The Grok status row statusline-install-grok.py "
                            "found and kept as the base.\n" + current + "\n", encoding="utf-8")
            base.chmod(0o700)
            prefix = f"PLAN_STATUSLINE_BASE={shlex.quote(str(base))} "
            note = f"Kept your command row as the base: {current}"
    elif kind not in DISABLED and kind not in ("absent", "builtin"):
        die(f"the status row has a type this script does not know ({kind}); nothing was changed")

    values = {"type": "command", "command": prefix + command}
    if "refresh_interval" not in row:
        values["refresh_interval"] = REFRESH_S
    lines = text.splitlines(keepends=True)
    added = {"newline": False, "blank": False}
    if start is None:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
            added["newline"] = True
        if lines and lines[-1].strip():
            lines.append("\n")
            added["blank"] = True
        lines += ["[ui.status_line]\n"] + [f"{k} = {toml_value(v)}\n" for k, v in values.items()]
    else:
        lines = set_keys(lines, start, end, values)
    new = "".join(lines)
    if new == original:
        print(f"Grok status row already wired; nothing to do.\n  {values['command']}")
        return 0
    if not ours:
        # What --remove needs to undo exactly this install: the table as it was (or
        # none), and what was added around a new table.
        section = "".join(text.splitlines(keepends=True)[start:end]) if start is not None else None
        saved.write_text(json.dumps({"config": str(path), "existed": existed,
                                     "section": section, "added": added}, indent=2) + "\n",
                         encoding="utf-8")
    if tomllib is not None:
        try:
            row = tomllib.loads(new)["ui"]["status_line"]
        except (tomllib.TOMLDecodeError, KeyError, TypeError) as e:
            die(f"the edited file would not be valid TOML ({e}); nothing was changed")
        if any(row.get(k) != v for k, v in values.items()):
            die("the edited file would not read back the row as written; nothing was changed")
    write_atomic(path, new)
    if note:
        print(note)
    print(f"{'Repaired' if ours else 'Installed'} the Grok status row -> {values['command']} in {path}")
    print("Grok reads [ui.status_line] at startup: restart it to see the row.")
    return 0


def cmd_remove():
    path = config_path()
    text = one_line_command(path.read_text(encoding="utf-8") if path.exists() else "")
    start, end, row = read_row(text)
    if not is_ours(row):
        print("The Grok status row is not wired to the plan bar; nothing to do.")
        return 0
    home = grok_home()
    saved_path = home / SAVED_NAME
    rec = {}
    if saved_path.exists():
        try:
            rec = json.loads(saved_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            die(f"{saved_path} is unreadable; nothing was changed")
    section = rec.get("section")
    added = rec.get("added") or {}
    lines = text.splitlines(keepends=True)
    head = lines[:start]
    if not section and end == len(lines):
        # A table this script appended: take back the blank line and the newline it
        # added before it, and the file itself if it made it.
        if added.get("blank") and head and head[-1] == "\n":
            head = head[:-1]
        if added.get("newline") and head and head[-1].endswith("\n"):
            head[-1] = head[-1][:-1]
    new = "".join(head + ([section] if section else []) + lines[end:])
    if rec and rec.get("existed") is False and not new.strip():
        path.unlink()
    else:
        write_atomic(path, new)
    for f in (saved_path, home / BASE_NAME):
        if f.exists():
            f.unlink()
    print(f"Removed the plan bar from the Grok status row in {path}"
          + ("; the earlier row is back." if section else "."))
    return 0


class ExampleParser(argparse.ArgumentParser):
    """An argument error ends with `example: <a call this parser accepts>`."""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: error: {message}\nexample: python3 "
                     "<planning-plugin>/skills/executing-plans/scripts/statusline-install-grok.py --status\n")


def main():
    ap = ExampleParser(description=__doc__.split("\n\n")[0])
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--install", action="store_true")
    g.add_argument("--status", action="store_true")
    g.add_argument("--remove", action="store_true")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    if a.force and (a.status or a.remove):
        ap.error("--force goes with --install only")
    if a.status:
        return cmd_status()
    if a.remove:
        return cmd_remove()
    return cmd_install(a.force)


if __name__ == "__main__":
    sys.exit(main())
