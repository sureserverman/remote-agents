#!/usr/bin/env python3
"""scripts/switch-install-address.sh, on each host that is installed here.

Every host runs in its own scratch HOME, whose .gitconfig sends both GitHub addresses to
scratch repos: the old one holds the last commit of the plugin's own repo, which is in this
repo's history, and the new one holds HEAD. Each HOME starts on the old address, goes to the
new one and back. No model turn runs, no login is copied, and the invoking user's own host
configs are compared before and after.
"""
import concurrent.futures
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
SCRIPTS = Path(__file__).resolve().parents[1]
SWITCH = SCRIPTS / "switch-install-address.sh"
TOP = SCRIPTS.parents[1]
OLD_COMMIT = "b1065ac2d3df1508f7b4d53ea937f72d1ee13632"  # staged-planning v6.2.0
OLD, NEW = "sureserverman/staged-planning", "sureserverman/remote-agents"
spec = importlib.util.spec_from_file_location("published", SCRIPTS / "published-install-check.py")
pub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pub)
BINARY = {h: pub.commands(h)[0][0] for h in pub.HOSTS}
SEED = {
    "claude": [["claude", "plugin", "marketplace", "add", OLD],
               ["claude", "plugin", "install", pub.ID]],
    "codex": [["codex", "plugin", "marketplace", "add", OLD], ["codex", "plugin", "add", pub.ID]],
    "grok": [["grok", "plugin", "marketplace", "add", OLD],
             ["grok", "plugin", "install", pub.ID, "--trust"]],
    # OpenCode keeps an older release's entry beside the newer one: both must go.
    "opencode": [["opencode", "plugin", "add", f"github:{OLD}#{tag}::path:packages/opencode"]
                 for tag in ("v6.1.0", "v6.2.0")],
    "pi": [["pi", "install", f"git:github.com/{OLD}@v6.2.0"]],
    "antigravity": [["agy", "plugin", "install", "<old>/plugins/antigravity/planning"]],
}
CONFIGS = {"claude": [".claude/settings.json", ".claude/plugins/known_marketplaces.json"],
           "codex": [".codex/config.toml"],
           "grok": [".grok/config.toml", ".grok/installed-plugins/registry.json"],
           "opencode": [".config/opencode/opencode.json"], "pi": [".pi/agent/settings.json"],
           "antigravity": [".gemini/config/import_manifest.json"]}
TRUST = ('\n[hooks.state."planning@staged-planning:hooks/hooks.json:stop:0:0"]\n'
         'trusted_hash = "sha256:0"\n')
FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"), flush=True)
    if not ok:
        FAILS.append(name)


def git(*args):
    return subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=t",
                           "-c", "user.email=t@example.invalid", *map(str, args)],
                          check=True, capture_output=True, text=True).stdout.strip()


def make_repos(root):
    """The two scratch repos, or None when this checkout does not hold the old commit."""
    if subprocess.run(["git", "-C", str(TOP), "cat-file", "-e", f"{OLD_COMMIT}~3"],
                      capture_output=True).returncode:
        return None
    version = (SCRIPTS.parent / "VERSION").read_text(encoding="utf-8").strip()
    for name, commit, tags in (("old", OLD_COMMIT, {"v6.1.0": f"{OLD_COMMIT}~3",
                                                    "v6.2.0": OLD_COMMIT}),
                               ("new", git("-C", TOP, "rev-parse", "HEAD"),
                                {f"v{version}": "HEAD"})):
        git("clone", "-q", "--no-tags", "--no-checkout", f"file://{TOP}", root / name)
        git("-C", root / name, "checkout", "-q", "-B", "main", commit)
        for tag, at in tags.items():
            git("-C", root / name, "tag", tag, at)
    return root / "old", root / "new"


def redirect(home, repos):
    text = ""
    for slug, repo in zip((OLD, NEW), repos):
        text += f'[url "file://{repo}"]\n' + "".join(
            f"\tinsteadOf = {u}\n" for u in (
                f"https://github.com/{slug}.git", f"https://github.com/{slug}",
                f"git@github.com:{slug}.git", f"ssh://git@github.com/{slug}.git",
                f"ssh://git@github.com/{slug}"))
    (home / ".gitconfig").write_text(text, encoding="utf-8")


def switch(home, *args, prefix=()):
    r = subprocess.run([*prefix, "bash", str(SWITCH), "--home", str(home), *args],
                       env=pub.host_env(home), cwd=home, capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, timeout=300)
    return r.returncode, r.stdout + r.stderr


def config_text(host, home):
    return {rel: (home / rel).read_text(encoding="utf-8") for rel in CONFIGS[host]
            if (home / rel).is_file()}


def case(host, root, repos):
    """[(name, ok, detail)] for one host."""
    out = []
    home = root / host / "home"
    home.mkdir(parents=True)
    redirect(home, repos)
    skills = {p.parent.name for p in (repos[1] / pub.BUILT[host]).glob("skills/*/SKILL.md")}
    versions = {"old": "6.2.0", "new": (repos[1] / "planning/VERSION").read_text().strip()}
    try:
        for cmd in SEED[host]:
            pub.run([a.replace("<old>", str(repos[0])) for a in cmd], home)
        if host == "codex":
            with open(home / ".codex/config.toml", "a", encoding="utf-8") as fh:
                fh.write(TRUST)
        before = config_text(host, home)
        rc, text = switch(home, "--host", host, "--to", "new")
        out.append((f"{host}: without --apply it only prints", rc == 0 and "  $ " in text
                    and config_text(host, home) == before, text))
        for to, slug, gone in (("new", NEW, OLD), ("old", OLD, NEW)):
            held = config_text(host, home)
            rc, text = switch(home, "--host", host, "--to", to, "--apply")
            now = "".join(config_text(host, home).values())
            out.append((f"{host}: --to {to} succeeds", rc == 0, text))
            if host != "antigravity":  # it stores no address
                out.append((f"{host}: --to {to} leaves only the {to} address",
                            slug in now and gone not in now, now))
            have = pub.listed(host, home)
            out.append((f"{host}: after --to {to} it lists the plugin's skills",
                        have[0] == versions[to] and skills and skills <= have[1], have))
            saved = [p for rel in CONFIGS[host] for p in (home / rel).parent.glob(
                Path(rel).name + ".before-*")]
            out.append((f"{host}: --to {to} kept a copy of each config",
                        {p.read_text(encoding="utf-8") for p in saved} >= set(held.values()),
                        saved))
        if host == "codex":
            out.append(("codex: the owner's trust in the hooks is kept",
                        TRUST.strip() in now, now))
        if host == "opencode":
            entries = json.loads((home / CONFIGS[host][0]).read_text())["plugins"]
            out.append(("opencode: the older release's entry is gone too", len(entries) == 1,
                        entries))
        rc, text = switch(home, "--host", host)
        lines = [ln for ln in text.splitlines() if "6.2.0" in ln]
        out.append((f"{host}: the bare report is one line with the version",
                    rc == 0 and len(lines) == 1 and lines[0].split()[0] == host, text))
    except (pub.Failed, subprocess.SubprocessError, OSError) as exc:
        out.append((f"{host}: the case ran", False, repr(exc)))
    finally:
        if host == "grok":
            pub.qualify("grok").kill_grok_home(str(home / ".grok"))
    return out


def refusals(root, repos):
    home = root / "none" / "home"
    home.mkdir(parents=True)
    redirect(home, (repos[0], root / "nowhere"))
    rc, text = switch(home, "--apply")
    check("--apply without --to is refused", rc == 2 and "--to" in text, (rc, text))
    rc, text = switch(home, "--host", "emacs")
    check("an unknown host is refused", rc == 2, (rc, text))
    if shutil.which("codex"):
        for cmd in SEED["codex"]:
            pub.run(cmd, home)
        before = config_text("codex", home)
        rc, text = switch(home, "--host", "codex", "--to", "new", "--apply")
        check("an address that does not answer is found out before anything is removed",
              rc == 1 and config_text("codex", home) == before, (rc, text))
        # The host this runs under goes last: a stand-in parent whose name is a host's.
        parent = root / "none" / "claude"
        parent.write_text('#!/bin/sh\n"$@"\nexit $?\n')
        parent.chmod(0o755)
        rc, text = switch(home, prefix=[str(parent)])
        order = [ln.split()[0] for ln in text.splitlines() if ln.split()
                 and ln.split()[0] in pub.HOSTS]
        check("the host the script runs under comes last",
              len(order) == len(pub.HOSTS) and order[-1] == "claude", (order, text))


def main():
    here = [h for h in pub.HOSTS if shutil.which(BINARY[h])]
    for host in sorted(set(pub.HOSTS) - set(here)):
        print(f"NOT CHECKED: {host} is not installed")
    owner = {h: pub.owner_config(h) for h in here}
    with tempfile.TemporaryDirectory(prefix="switch-address-", ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        repos = make_repos(root)
        if repos is None:
            print("NOT CHECKED: this checkout does not hold the old repo's last commit")
            return 0
        with concurrent.futures.ThreadPoolExecutor(len(here) + 1) as pool:
            cases = [pool.submit(case, h, root, repos) for h in here]
            refusals(root, repos)
            for done in cases:
                for row in done.result():
                    check(*row)
    for host in here:
        check(f"{host}: the invoking user's own config is unchanged",
              pub.owner_config(host) == owner[host])
    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
