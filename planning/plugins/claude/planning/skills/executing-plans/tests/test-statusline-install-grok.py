#!/usr/bin/env python3
"""statusline-install-grok.py edits only Grok's [ui.status_line] table, and undoes it.

Every case runs the installer in a temporary GROK_HOME; nothing under the real home is
read or written. The written command is also run, the way Grok runs it, to show that a
chained base still prints and that the newest installed copy is the one drawn.
"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

# What this suite makes, and what the programs it starts leave in the temporary folder,
# goes in one folder that is removed at exit.
os.environ["TMPDIR"] = tempfile.tempdir = tempfile.mkdtemp()
atexit.register(shutil.rmtree, tempfile.tempdir, ignore_errors=True)

HERE = Path(__file__).resolve().parent
INSTALLER = HERE.parent / "scripts" / "statusline-install-grok.py"
RAN, FAILURES = [], []

OTHER = """# my grok config
model = "grok-4"   # keep this comment

[ui]
theme = "dark"
"""


def check(name, ok, why):
    RAN.append(name)
    if not ok:
        FAILURES.append(f"{name}: {why}")


def run(home, *args, installer=INSTALLER):
    env = dict(os.environ, GROK_HOME=str(home))
    return subprocess.run([sys.executable, str(installer), *args], env=env,
                          capture_output=True, text=True, timeout=30)


def row_command(cfg):
    import tomllib
    return tomllib.loads(cfg.read_text())["ui"]["status_line"]


def main():
    tmp = Path(tempfile.mkdtemp(prefix="grok-install-"))
    try:
        # 1. No config at all, and a disabled row: each gets a command row.
        h = tmp / "empty"
        h.mkdir()
        r = run(h, "--install")
        cfg = h / "config.toml"
        ok = r.returncode == 0 and cfg.exists()
        row = row_command(cfg) if ok else {}
        h3 = tmp / "not-yet" / "grok-home"  # before Grok's first run: no folder at all
        r3 = run(h3, "--install")
        h2 = tmp / "disabled"
        h2.mkdir()
        (h2 / "config.toml").write_text('[ui.status_line]\ntype = "disabled"\npadding = 1\n')
        r2 = run(h2, "--install")
        row2 = row_command(h2 / "config.toml") if r2.returncode == 0 else {}
        check("an empty config gets a command row",
              ok and row.get("type") == "command" and "statusline-chain.sh" in row.get("command", "")
              and row2.get("type") == "command" and row2.get("padding") == 1
              and r3.returncode == 0 and (h3 / "config.toml").is_file(),
              f"exit {r.returncode}/{r2.returncode}/{r3.returncode}, rows {row!r} {row2!r}, "
              f"{r.stderr}{r2.stderr}{r3.stderr}")

        # 1a. The row re-runs on a timer, so an idle session's bar follows a plan
        #     another agent advances; an interval the user set is kept.
        h4 = tmp / "own-interval"
        h4.mkdir()
        (h4 / "config.toml").write_text('[ui.status_line]\ntype = "disabled"\nrefresh_interval = 30\n')
        r4 = run(h4, "--install")
        row4 = row_command(h4 / "config.toml") if r4.returncode == 0 else {}
        again = run(h, "--install")
        check("the row refreshes every 5 s unless the user set an interval",
              row.get("refresh_interval") == 5 and row2.get("refresh_interval") == 5
              and row4.get("refresh_interval") == 30 and row4.get("type") == "command"
              and "nothing to do" in again.stdout,
              f"rows {row!r} {row2!r} {row4!r}, re-install {again.stdout!r} {r4.stderr}{again.stderr}")

        # 2. A command row this script did not write is kept as the base.
        h = tmp / "foreign"
        h.mkdir()
        mine = tmp / "mine.sh"
        mine.write_text("#!/bin/sh\ncat >/dev/null\necho BASE-ROW\n")
        mine.chmod(0o755)
        (h / "config.toml").write_text(f'[ui.status_line]\ntype = "command"\ncommand = "{mine}"\n')
        r = run(h, "--install")
        row = row_command(h / "config.toml") if r.returncode == 0 else {}
        out = ""
        if row:
            empty = tmp / "no-plan"
            empty.mkdir()
            out = subprocess.run(["sh", "-c", row["command"]], input='{"cwd": "%s"}' % empty,
                                 capture_output=True, text=True, cwd=empty, timeout=30).stdout
        check("a foreign command row is chained",
              r.returncode == 0 and row.get("command", "").startswith("PLAN_STATUSLINE_BASE=")
              and "statusline-chain.sh" in row["command"] and out.strip() == "BASE-ROW",
              f"exit {r.returncode}, row {row!r}, drawn {out!r}, {r.stderr}")

        # 3. A builtin row is refused, the file untouched, and --force named.
        h = tmp / "builtin"
        h.mkdir()
        before = OTHER + '\n[ui.status_line]\ntype = "builtin"\nitems = ["cwd"]\n'
        (h / "config.toml").write_text(before)
        r = run(h, "--install")
        check("a builtin row is refused without --force",
              r.returncode != 0 and "--force" in r.stderr
              and (h / "config.toml").read_text() == before,
              f"exit {r.returncode}, stderr {r.stderr!r}")

        # 4. --remove restores the earlier row: builtin (forced), foreign, and none.
        cases = {
            "builtin": (before, ["--install", "--force"]),
            "foreign": (OTHER + f'\n[ui.status_line]\ntype = "command"\ncommand = "{mine}"\n'
                        'refresh_interval = 60\n', ["--install"]),
            "none": (OTHER, ["--install"]),
        }
        bad = []
        for name, (text, args) in cases.items():
            h = tmp / f"remove-{name}"
            h.mkdir()
            (h / "config.toml").write_text(text)
            a, b = run(h, *args), run(h, "--remove")
            after = (h / "config.toml").read_text()
            if a.returncode or b.returncode or after != text or (h / "planning-statusline-saved.json").exists():
                bad.append(f"{name}: exit {a.returncode}/{b.returncode}, "
                           f"{'same' if after == text else 'differs'} {a.stderr}{b.stderr}")
        h = tmp / "remove-nofile"
        h.mkdir()
        a, b = run(h, "--install"), run(h, "--remove")
        if (h / "config.toml").exists():
            bad.append("nofile: the config this script created is still there")
        check("remove restores the earlier row", not bad, "; ".join(bad))

        # 5. Everything outside the two lines survives, comments and other tables included.
        h = tmp / "keys"
        h.mkdir()
        text = (OTHER + '\n[ui.status_line]  # mine\n# a comment in the table\ntype = "disabled"\n'
                "padding = 2\n\n[mcp]\nfoo = 1 # trailing\n")
        (h / "config.toml").write_text(text)
        r = run(h, "--install")
        after = (h / "config.toml").read_text()
        strip = lambda s: [l for l in s.splitlines(keepends=True)
                           if not l.startswith(("type = ", "command = ", "refresh_interval = "))]
        check("other keys and comments survive byte for byte",
              r.returncode == 0 and strip(after) == strip(text) and after != text,
              f"exit {r.returncode}, {r.stderr}\n--- before\n{text}--- after\n{after}")

        # 6. Installed into Grok twice, the row draws the newest copy.
        h = tmp / "versions"
        ip = h / "installed-plugins"
        for name, ver in (("planning-aaaa", "2.9.0"), ("planning-bbbb", "2.10.0")):
            sd = ip / name / "skills" / "executing-plans" / "scripts"
            sd.mkdir(parents=True)
            shutil.copy(INSTALLER, sd / INSTALLER.name)
            (sd / "statusline-chain.sh").write_text(f"#!/bin/bash\necho CHAIN-{ver}\n")
            (ip / name / ".claude-plugin").mkdir()
            (ip / name / ".claude-plugin" / "plugin.json").write_text(json.dumps({"version": ver}))
        r = run(h, "--install", installer=ip / "planning-aaaa" / "skills" / "executing-plans"
                / "scripts" / INSTALLER.name)
        row = row_command(h / "config.toml") if r.returncode == 0 else {}
        out = subprocess.run(["sh", "-c", row.get("command", "false")], input="{}",
                             capture_output=True, text=True, timeout=30).stdout.strip()
        check("the row draws the newest installed copy",
              out == "CHAIN-2.10.0", f"drew {out!r} from {row.get('command')!r} {r.stderr}")

        # 7. Run from a Claude plugin cache, the row reuses statusline-install.py's
        #    command, which holds a tab and a newline: the file must still be TOML.
        h = tmp / "claude-cache"
        cache = h / "plugins" / "cache" / "staged-planning" / "planning"
        for ver in ("2.9.0", "2.10.0"):
            sd = cache / ver / "skills" / "executing-plans" / "scripts"
            sd.mkdir(parents=True)
            shutil.copy(INSTALLER, sd / INSTALLER.name)
            shutil.copy(INSTALLER.parent / "statusline-install.py", sd / "statusline-install.py")
            (sd / "statusline-chain.sh").write_text(f"#!/bin/bash\necho CHAIN-{ver}\n")
        r = run(h, "--install", installer=cache / "2.9.0" / "skills" / "executing-plans"
                / "scripts" / INSTALLER.name)
        try:
            row = row_command(h / "config.toml") if r.returncode == 0 else {}
        except Exception as e:  # noqa: BLE001 — an unparseable file is the failure
            row = {"error": str(e)}
        out = subprocess.run(["sh", "-c", row.get("command", "false")], input="{}",
                             capture_output=True, text=True, timeout=30).stdout.strip()
        check("run from a Claude plugin cache, the file is TOML and the row draws the newest",
              out == "CHAIN-2.10.0", f"exit {r.returncode}, row {row!r}, drew {out!r} {r.stderr}")
        st = run(h, "--status")
        check("--status reads the file it just wrote",
              st.returncode == 0 and "wired to the plan bar: yes" in st.stdout,
              f"exit {st.returncode}: {st.stdout}{st.stderr}")

        # 8. The Grok build, installed twice, carries its version in .grok-plugin/
        #    plugin.json (no .claude-plugin folder): the row still draws the newest.
        #    The older copy sorts last by name, so a tie on version cannot pass.
        h = tmp / "grok-build"
        ip = h / "installed-plugins"
        for name, ver in (("planning-zzzz", "3.9.0"), ("planning-aaaa", "3.10.0")):
            sd = ip / name / "skills" / "executing-plans" / "scripts"
            sd.mkdir(parents=True)
            shutil.copy(INSTALLER, sd / INSTALLER.name)
            (sd / "statusline-chain.sh").write_text(f"#!/bin/bash\necho CHAIN-{ver}\n")
            (ip / name / ".grok-plugin").mkdir()
            (ip / name / ".grok-plugin" / "plugin.json").write_text(json.dumps({"version": ver}))
        grok_installer = ip / "planning-zzzz" / "skills" / "executing-plans" / "scripts" / INSTALLER.name
        r = run(h, "--install", installer=grok_installer)
        row = row_command(h / "config.toml") if r.returncode == 0 else {}
        out = subprocess.run(["sh", "-c", row.get("command", "false")], input="{}",
                             capture_output=True, text=True, timeout=30).stdout.strip()
        check("the Grok build's row draws its newest installed copy",
              out == "CHAIN-3.10.0", f"drew {out!r} from {row.get('command')!r} {r.stderr}")

        # 9. A row that runs the Claude copy's chain (wired from a Claude plugin cache,
        #    with a kept base) is repointed at the Grok install: one row, the base kept.
        h = tmp / "repoint"
        ip = h / "installed-plugins" / "planning-cccc"
        sd = ip / "skills" / "executing-plans" / "scripts"
        sd.mkdir(parents=True)
        shutil.copy(INSTALLER, sd / INSTALLER.name)
        (sd / "statusline-chain.sh").write_text("#!/bin/bash\necho GROK-CHAIN\n")
        (ip / ".grok-plugin").mkdir()
        (ip / ".grok-plugin" / "plugin.json").write_text(json.dumps({"version": "4.0.0"}))
        base = h / "planning-statusline-base.sh"
        base.write_text("#!/bin/bash\necho MY-BASE\n")
        claude = str(h / ".claude" / "plugins" / "cache" / "staged-planning" / "planning"
                     / "3.1.1" / "skills" / "executing-plans" / "scripts" / "statusline-chain.sh")
        (h / "config.toml").write_text(
            'model = "grok-4"\n\n[ui.status_line]\ntype = "command"\n'
            f"command = \"PLAN_STATUSLINE_BASE={base} bash {claude}\"\n"
            "refresh_interval = 5\n")
        r = run(h, "--install", installer=sd / INSTALLER.name)
        text = (h / "config.toml").read_text()
        row = row_command(h / "config.toml") if r.returncode == 0 else {}
        cmd = str(row.get("command", ""))
        check("a row on the Claude copy is repointed at the Grok install, not duplicated",
              r.returncode == 0 and text.count("[ui.status_line]") == 1
              and text.count("command = ") == 1 and ".claude/plugins" not in cmd
              and "installed-plugins" in cmd and f"PLAN_STATUSLINE_BASE={base}" in cmd,
              f"exit {r.returncode} {r.stderr}\n{text}")

        # 10. `grok plugin install` rewrites config.toml, and a row of ours whose command
        #     holds a newline (3.x wrote one) comes back as a multi-line string. It is
        #     still ours: repaired and removed like any other. Someone else's is refused.
        ours = ('sh -c "d=/x/.claude/plugins; s=skills/executing-plans/scripts/statusline-chain.sh\n'
                '[ -f $d/$s ] && exec bash $d/$s"')
        after = '\n[plugins]\nenabled = ["planning"]  # keep\n'
        for name, q in (("basic", '"' * 3), ("literal", "'" * 3)):
            h = tmp / f"multi-{name}"
            h.mkdir()
            cfg = h / "config.toml"
            before = (f'{OTHER}\n[ui.status_line]\ntype = "command"\ncommand = {q}\n{ours}\n{q}\n'
                      f'refresh_interval = 5\n{after}')
            cfg.write_text(before)
            s = run(h, "--status")
            untouched = cfg.read_text() == before
            r = run(h, "--install")
            text = cfg.read_text()
            row = row_command(cfg) if r.returncode == 0 else {}
            check(f"our row rewritten as a multi-line {name} string is repaired",
                  s.returncode == 0 and "plan bar: yes" in s.stdout and untouched
                  and r.returncode == 0 and text.count("command = ") == 1 and q not in text
                  and text.startswith(OTHER) and text.endswith("refresh_interval = 5\n" + after)
                  and "statusline-chain.sh" in str(row.get("command", ""))
                  and ".claude/plugins" not in str(row.get("command", "")),
                  f"status {s.returncode} {s.stdout}{s.stderr} exit {r.returncode} {r.stderr}\n{text}")
            cfg.write_text(before)
            r = run(h, "--remove")
            text = cfg.read_text()
            check(f"our row rewritten as a multi-line {name} string is removed",
                  r.returncode == 0 and "status_line" not in text and "statusline-chain" not in text
                  and text.startswith(OTHER) and text.endswith(after.lstrip("\n")),
                  f"exit {r.returncode} {r.stderr}\n{text}")
        h = tmp / "multi-foreign"
        h.mkdir()
        q = '"' * 3
        before = f'[ui.status_line]\ntype = "command"\ncommand = {q}\necho a\necho b{q}\n'
        (h / "config.toml").write_text(before)
        r = run(h, "--install")
        check("someone else's multi-line row is refused and left alone",
              r.returncode == 2 and "by hand" in r.stderr and (h / "config.toml").read_text() == before,
              f"exit {r.returncode} {r.stderr}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"assertions run ({len(RAN)})")
    for n in RAN:
        print(f"  - {n}")
    if FAILURES:
        print("\nFAILURES:", file=sys.stderr)
        for f in FAILURES:
            print(f"  ✗ {f}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
