#!/usr/bin/env python3
"""scripts/switch-install-address.sh, on each host that is installed here.

Every host runs in its own scratch HOME, whose .gitconfig sends both GitHub addresses to
scratch repos: the old one holds the last commit of the plugin's own repo, which is in this
repo's history, and the new one holds HEAD. Each HOME starts on the old address, goes to the
new one and back. No model turn runs, no login is copied, and the invoking user's own host
configs are compared before and after. What two hosts in one HOME do to each other is tested with
stand-ins (fixtures/standin-host.py), so those cases run where no host is installed.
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
OLD, NEW = (f"sureserverman/{repo}" for repo in ("staged-planning", "remote-agents"))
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
    # A tag from before the plugin was here, and a repo that never held it.
    empty = git("-C", root / "new", "commit-tree", "-m", "empty",
                "4b825dc642cb6eb9a060e54bf8d69288fbee4904")
    git("-C", root / "new", "tag", "v0.1.0", empty)
    git("init", "-q", "--template=", "-b", "main", root / "without")
    git("-C", root / "without", "commit", "-q", "--allow-empty", "-m", "nothing here")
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


def switch(home, *args, prefix=(), path=None, alone=False):
    """Run the script; `path` goes before the PATH, or with `alone` replaces the hosts on it."""
    env = pub.host_env(home)
    if alone:
        env["PATH"] = os.pathsep.join([str(path), "/usr/bin", "/bin"])
    elif path:
        env["PATH"] = f"{path}{os.pathsep}{env['PATH']}"
    r = subprocess.run([*prefix, "bash", str(SWITCH), "--home", str(home), *args],
                       env=env, cwd=home, capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, timeout=300, start_new_session=True)
    return r.returncode, r.stdout + r.stderr


def config_text(host, home):
    return {rel: (home / rel).read_text(encoding="utf-8") for rel in CONFIGS[host]
            if (home / rel).is_file()}


def interrupted(host, root, home):
    """The new address answers, and the host then fails to install from it."""
    out = []
    broken = root / host / "bin"
    broken.mkdir()
    fails = {"claude": "marketplace add sureserverman/remote-agents",
             "codex": "marketplace add sureserverman/remote-agents",
             "grok": "install planning@sureserverman/remote-agents"}[host]
    stub = broken / BINARY[host]
    stub.write_text(f'#!/bin/sh\ncase "$*" in *"{fails}"*) echo no network; exit 1 ;; esac\n'
                    f'exec "{shutil.which(BINARY[host])}" "$@"\n')
    stub.chmod(0o755)
    rc, text = switch(home, "--host", host, "--to", "new", "--apply", path=broken)
    now = "".join(config_text(host, home).values())
    version, skills = pub.listed(host, home)
    out.append((f"{host}: a move that fails half way puts the old address back",
                rc == 1 and OLD in now and version == "6.2.0" and skills, (rc, text, now)))
    # Putting it back fails as well: the command it prints is for this HOME and this release.
    any_install = {"grok": "install planning@"}.get(host, "marketplace add")
    stub.write_text(stub.read_text().replace(fails, any_install))
    tag = "v" + (SCRIPTS.parent / "VERSION").read_text(encoding="utf-8").strip()
    rc, text = switch(home, "--host", host, "--to", "new", "--ref", tag, "--apply", path=broken)
    out.append((f"{host}: when that fails too, the command to finish names the home and the tag",
                rc == 1 and f"--host {host} --to new --home {home} --ref {tag} --apply" in text,
                (rc, text)))
    rc, text = switch(home, "--to", "new", "--apply", "--host", host)
    now = "".join(config_text(host, home).values())
    out.append((f"{host}: naming a host that lost the plugin installs it",
                rc == 0 and NEW in now and pub.listed(host, home)[1], (rc, text, now)))
    rc, text = switch(home, "--to", "old", "--apply", "--host", host)
    out.append((f"{host}: and it goes back from there", rc == 0, text))
    # Killed half way, as by a closed terminal or a time limit: nothing of the script runs on.
    stub.write_text(f'#!/bin/sh\ncase "$*" in *"{fails}"*) kill -KILL 0 ;; esac\n'
                    f'exec "{shutil.which(BINARY[host])}" "$@"\n')
    rc, text = switch(home, "--host", host, "--to", "new", "--apply", path=broken)
    out.append((f"{host}: the kill came half way", rc == -9, (rc, text)))
    rc, text = switch(home, "--host", host)
    out.append((f"{host}: after a kill half way the report says so",
                rc == 1 and "stopped half way" in text, (rc, text)))
    rc, text = switch(home, "--to", "new", "--apply")
    now = "".join(config_text(host, home).values())
    version, skills = pub.listed(host, home)
    out.append((f"{host}: the same command without --host then finishes the move",
                rc == 0 and NEW in now and OLD not in now and "v" + version == tag and skills,
                (rc, text, now)))
    rc, text = switch(home, "--host", host, "--to", "old", "--apply")
    out.append((f"{host}: and nothing is left to finish",
                rc == 0 and switch(home, "--host", host)[0] == 0, text))
    return out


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
        if host in ("claude", "codex", "grok"):
            out += interrupted(host, root, home)
        rc, text = switch(home, "--host", host)
        lines = [ln for ln in text.splitlines() if "6.2.0" in ln]
        out.append((f"{host}: the bare report is one line with the version",
                    rc == 0 and len(lines) == 1 and lines[0].split()[0] == host, text))
    except (pub.Failed, subprocess.SubprocessError, OSError) as exc:
        out.append((f"{host}: the case ran", False, repr(exc)))
    finally:
        if shutil.which("grok"):  # a run without --host asks Grok in every HOME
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
        redirect(home, (repos[0], root / "without"))
        rc, text = switch(home, "--host", "codex", "--to", "new", "--apply")
        check("so is an address that answers and does not hold the plugin",
              rc == 1 and config_text("codex", home) == before, (rc, text))
        # The host this runs under goes last: a stand-in parent whose name is a host's. Pi
        # comes after a real Claude, Codex, Grok or OpenCode above this test.
        parent = root / "none" / "pi"
        parent.write_text('#!/bin/sh\n"$@"\nexit $?\n')
        parent.chmod(0o755)
        rc, text = switch(home, prefix=[str(parent)])
        order = [ln.split()[0] for ln in text.splitlines() if ln.split()
                 and ln.split()[0] in pub.HOSTS]
        check("the host the script runs under comes last",
              len(order) == len(pub.HOSTS) and order[-1] == "pi", (order, text))


def left_alone(root, repos):
    """[(name, ok, detail)]: what the script must not move, or must not call done."""
    out = []

    def home_of(name):
        home = root / name / "home"
        home.mkdir(parents=True)
        redirect(home, repos)
        return home

    def refused(name, host, home, *args):
        before = config_text(host, home)
        rc, text = switch(home, "--host", host, "--to", "new", "--apply", *args)
        out.append((name, rc == 1 and config_text(host, home) == before, (rc, text)))
    if shutil.which("grok"):
        home = home_of("foreign-grok")
        other = root / "foreign-grok" / "planning"
        for rel, text in ((".grok-plugin/plugin.json", '{"name": "planning", "version": "0.0.9"}'),
                          ("skills/mine/SKILL.md", "---\nname: mine\ndescription: d\n---\nx\n")):
            (other / rel).parent.mkdir(parents=True, exist_ok=True)
            (other / rel).write_text(text, encoding="utf-8")
        pub.run(["grok", "plugin", "install", str(other), "--trust"], home)
        refused("grok: another plugin named planning is left alone", "grok", home)
        pub.qualify("grok").kill_grok_home(str(home / ".grok"))
    if shutil.which("agy"):
        home = home_of("foreign-agy")
        other = root / "foreign-agy" / "planning"
        shutil.copytree(repos[0] / "plugins/antigravity/planning", other)
        doc = json.loads((other / "plugin.json").read_text())
        (other / "plugin.json").write_text(json.dumps(
            {**doc, "version": "0.0.9", "repository": "https://example.invalid/other"}))
        pub.run(["agy", "plugin", "install", str(other)], home)
        refused("antigravity: another plugin named planning is left alone", "antigravity", home)
        rows = json.loads(pub.run(["agy", "plugin", "list", "--json"], home))
        out.append(("antigravity: and it is still the one installed",
                    [r["version"] for r in rows if r["name"] == "planning"] == ["0.0.9"], rows))
    if shutil.which("claude"):
        home = home_of("disabled-claude")
        for cmd in (*SEED["claude"], ["claude", "plugin", "disable", pub.ID]):
            pub.run(cmd, home)
        refused("claude: a disabled plugin is not silently turned on", "claude", home)
    if shutil.which("opencode"):
        home = home_of("unread-opencode")
        conf = home / CONFIGS["opencode"][0]
        conf.parent.mkdir(parents=True)
        conf.write_text(f'{{"plugins": ["github:{OLD}#v6.2.0::path:packages/opencode"], oops')
        rc, text = switch(home, "--host", "opencode")
        out.append(("opencode: a config that cannot be read is said so, not called empty",
                    rc == 1 and "could not be read" in text, (rc, text)))
    if shutil.which("pi"):
        home = home_of("early-pi")
        for cmd in SEED["pi"]:
            pub.run(cmd, home)
        refused("pi: a tag from before the plugin was here is refused", "pi", home,
                "--ref", "v0.1.0")
    return out


def together(root, repos):
    """[(name, ok, detail)]: Claude, Codex and Grok in one HOME, each a stand-in."""
    out = []
    bin_dir = root / "standins"
    bin_dir.mkdir()
    for host in ("claude", "codex", "grok"):
        shutil.copy(SCRIPTS / "tests/fixtures/standin-host.py", bin_dir / host)
        (bin_dir / host).chmod(0o755)
    for tool in ("python3", "git"):
        (bin_dir / tool).symlink_to(shutil.which(tool))
    versions = {OLD: "6.2.0", NEW: (repos[1] / "planning/VERSION").read_text().strip()}

    def home_of(name, *seeds, at=OLD):
        home = root / name / "home"
        home.mkdir(parents=True)
        redirect(home, repos)
        (home / "versions.json").write_text(json.dumps(versions))
        for line in seeds:
            pub.run([str(bin_dir / line.split()[0]), "plugin",
                     *line.replace("<at>", at).split()[1:]], home)
        return home

    def has(home):
        """{host: (version, address)} as the script's own bare report gives it."""
        rows = [ln.split() for ln in switch(home, path=bin_dir, alone=True)[1].splitlines()]
        return {r[0]: (r[2], r[3]) for r in rows if len(r) == 4 and r[1] == "planning"}

    claude = ("claude marketplace add <at>", "claude install planning@staged-planning")
    codex = ("codex marketplace add <at>", "codex add planning@staged-planning")
    shared = ("grok install planning@staged-planning --trust",)  # through Claude's marketplace
    own = ("grok marketplace add <at>", *shared)
    for to, at, slug in (("new", OLD, NEW), ("old", NEW, OLD)):
        want = (versions[slug], slug)
        mine = own if to == "new" else (own[0], "grok install planning@remote-agents --trust")
        for kind, seeds in (("one marketplace", (*claude, *shared)),
                            ("a marketplace each", (*mine, *claude))):
            for order in (("grok", "claude"), ("claude", "grok")):
                name = f"{order[0]} first, {kind}, --to {to}"
                home = home_of(name.replace(" ", "-"), *seeds, at=at)
                ran = [switch(home, "--host", h, "--to", to, "--apply", path=bin_dir, alone=True)
                       for h in order]
                now = has(home)
                out.append((f"{name}: both hosts are on the version that address holds",
                            [r[0] for r in ran] == [0, 0]
                            and now == {"claude": want, "grok": want}, (now, ran)))
        home = home_of(f"all-{to}", *claude, *codex, *shared, at=at)
        rc, text = switch(home, "--to", to, "--apply", path=bin_dir, alone=True)
        now = has(home)
        out.append((f"three hosts in one run, --to {to}",
                    rc == 0 and now == dict.fromkeys(("claude", "codex", "grok"), want),
                    (rc, now, text)))
    # What the script left before: Claude at the new address, on the old version.
    home = home_of("left-behind", *claude)
    save = home / ".claude/plugins/known_marketplaces.json"
    save.write_text(save.read_text().replace(OLD, NEW))
    rc, text = switch(home, "--host", "claude", "--to", "new", path=bin_dir, alone=True)
    out.append(("the right address with an old version is not called done",
                rc == 0 and "already there" not in text and "  $ " in text, (rc, text)))
    rc, text = switch(home, "--host", "claude", "--to", "new", "--apply", path=bin_dir, alone=True)
    out.append(("and running it again brings the version",
                rc == 0 and has(home)["claude"] == (versions[NEW], NEW), (rc, text)))
    rc, text = switch(home, "--host", "claude", "--to", "new", "--apply", path=bin_dir, alone=True)
    out.append(("and after that it is already there", rc == 0 and "already there" in text, text))
    # A host that is at the address and one release behind: nothing is removed to bring it there.
    for host, seeds in (("claude", claude), ("codex", codex),
                        ("grok", (own[0], "grok install planning@remote-agents --trust"))):
        home = home_of(f"behind-{host}", at=NEW)
        (home / "versions.json").write_text(json.dumps({**versions, NEW: "7.0.0"}))
        for line in seeds:
            pub.run([str(bin_dir / host), "plugin", *line.replace("<at>", NEW).split()[1:]], home)
        (home / "versions.json").write_text(json.dumps(versions))
        rc, text = switch(home, "--host", host, "--to", "new", "--apply", path=bin_dir, alone=True)
        out.append((f"{host}: one release behind at the right address, it is brought up to date",
                    rc == 0 and has(home)[host] == (versions[NEW], NEW), (rc, text)))
        out.append((f"{host}: and nothing is removed on the way",
                    not any(w in text for w in (" remove ", " uninstall ")), text))
    # Grok's copy of an address it already reads from Claude Code may be older than the address.
    home = home_of("old-copy", *claude, *shared)
    (home / ".grok/copies.json").write_text(json.dumps({OLD: "6.2.0", NEW: "7.0.0"}))
    ran = [switch(home, "--host", h, "--to", "new", "--apply", path=bin_dir, alone=True)
           for h in ("claude", "grok")]
    out.append(("grok: an old copy of the new address is fetched again before the install",
                ran[1][0] == 0 and has(home)["grok"] == (versions[NEW], NEW), ran))
    for host, seeds in (("claude", claude), ("codex", codex), ("grok", own)):
        home = home_of(f"stuck-{host}", *seeds)
        (home / f"stuck-{host}").touch()
        if host == "claude":  # its marketplace is gone and its plugin is not, as Grok left it
            (home / ".claude/plugins/known_marketplaces.json").write_text("{}")
        rc, text = switch(home, "--host", host, "--to", "new", "--apply", path=bin_dir, alone=True)
        out.append((f"{host}: a host that keeps its old version makes the script fail and is named",
                    rc == 1 and f"{host} is not on planning {versions[NEW]}" in text, (rc, text)))
    return out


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
        with concurrent.futures.ThreadPoolExecutor(len(here) + 3) as pool:
            cases = [pool.submit(case, h, root, repos) for h in here]
            cases += [pool.submit(left_alone, root, repos), pool.submit(together, root, repos)]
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
