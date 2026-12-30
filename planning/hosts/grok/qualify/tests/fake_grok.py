#!/usr/bin/env python3
"""A fake `grok` for test-qualify.py: no network, no model.

It answers the two calls qualify.py makes, in the shapes grok 2.0.15 gave
scripts/probes/grok-probe.sh:
  grok plugin install <dir> --trust   copies <dir> to $GROK_HOME/installed-plugins/
                                      <folder>-<hash> and prints
                                      `Installed 1 plugin(s) from <dir>: <folder>`
  grok inspect --json                 lists what is installed: skills (skill folders and
                                      commands), agents as <plugin>:<name> beside the
                                      built-in ones, hooks by their hooks.json, plugins
It misbehaves on demand through FAKE_MODE:
  ok          as above
  miss        leave one skill out of the list
  extra       list a skill the build never emitted
  nocmd       leave the commands out
  noagent     leave the plugin's agents out
  nohooks     list no hooks
  failinstall exit 1 on the install
  owner       also write into $FAKE_OWNER/.grok/config.toml
  badjson     print no JSON from inspect
  FAKE_LINGER=<tag>  (any mode) leave a background child behind, as Grok's service does:
             `sleep` under argv LINGER-<tag>, in the same session, or in a session of its
             own with FAKE_SETSID=1
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

MODE = os.environ.get("FAKE_MODE", "ok")


def linger():
    tag = os.environ.get("FAKE_LINGER")
    if tag:
        subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", f"LINGER-{tag}"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL,
                         start_new_session=os.environ.get("FAKE_SETSID") == "1")


def installed():
    d = Path(os.environ["GROK_HOME"]) / "installed-plugins"
    return sorted(p for p in d.iterdir() if p.is_dir()) if d.is_dir() else []


def install(src):
    if MODE == "failinstall":
        print("error: could not install")
        return 1
    src = Path(src).resolve()
    tag = hashlib.sha256(str(src).encode()).hexdigest()[:8]
    dest = Path(os.environ["GROK_HOME"]) / "installed-plugins" / f"{src.name}-{tag}"
    shutil.copytree(src, dest)
    print(f"Installed 1 plugin(s) from {src}: {src.name}")
    return 0


def inspect():
    if MODE == "badjson":
        print("no json here")
        return 0
    skills, agents, hooks, plugins = [], [
        {"name": n, "source": {"type": "builtin"}} for n in ("general-purpose", "explore", "plan")
    ], [], []
    for p in installed():
        name = p.name.rsplit("-", 1)[0]
        src = {"type": "plugin", "plugin_name": name, "path": str(p)}
        names = sorted(s.name for s in (p / "skills").iterdir() if (s / "SKILL.md").is_file())
        if MODE == "miss" and names:
            names = names[1:]
        if MODE == "extra":
            names.append("not-emitted")
        if MODE != "nocmd" and (p / "commands").is_dir():
            names += sorted(c.stem for c in (p / "commands").glob("*.md"))
        skills += [{"name": n, "source": src, "userInvocable": True} for n in names]
        if MODE != "noagent" and (p / "agents").is_dir():
            agents += [{"name": f"{name}:{a.stem}", "source": src}
                       for a in sorted((p / "agents").glob("*.md"))]
        if MODE != "nohooks" and (p / "hooks" / "hooks.json").is_file():
            hooks.append({"event": "(plugin)", "hookType": "file",
                          "target": str(p / "hooks" / "hooks.json"), "source": src})
        plugins.append({"name": name, "path": str(p), "enabled": True, "trusted": True})
    print(json.dumps({"grokVersion": "2.0.15", "skills": skills, "agents": agents,
                      "hooks": hooks, "plugins": plugins}))
    return 0


def main(argv):
    linger()
    if MODE == "owner":
        cfg = Path(os.environ["FAKE_OWNER"]) / ".grok" / "config.toml"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        with open(cfg, "a") as fh:
            fh.write("# touched\n")
    if argv[:2] == ["plugin", "install"] and len(argv) >= 3:
        return install(argv[2])
    if argv[:2] == ["inspect", "--json"]:
        return inspect()
    print(f"fake grok: unexpected call {argv}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
