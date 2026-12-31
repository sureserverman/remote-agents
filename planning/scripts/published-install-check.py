#!/usr/bin/env python3
"""Install the published plugin the way its README says, and check what the host lists.

host-install-check.py installs from a checkout's files. This one runs a host's own install
command against a git address, in a scratch HOME, and compares the plugin version and the
skills the host then lists with the source at that ref. No model turn runs, no login is
copied, and the invoking user's config for that host is fingerprinted before and after.

  --host HOST     claude, codex, grok, opencode, antigravity or pi
  --source URL    the git address to install from; by default GitHub's. Another one, such as
                  file:///path/to/checkout, is put behind the GitHub address by the scratch
                  HOME's .gitconfig, so the host runs the same command
  --ref REF       a tag or branch. Without it the commands run as the README has them: the
                  default branch, and for Pi and OpenCode the tag of this tree's VERSION
  --keep          leave the scratch HOME in place and print its path

Antigravity installs from a clone, so its case clones first. Grok names a marketplace after
its repo, not after the name in the marketplace file, so its plugin id differs.

Exit 0 when the host lists the plugin as the source has it, 1 when it does not, 2 on a usage
error or a source that cannot be read.
"""
import argparse
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import types
from pathlib import Path

sys.dont_write_bytecode = True
REPO = Path(__file__).resolve().parents[1]
SLUG = "sureserverman/remote-agents"
GITHUB = f"https://github.com/{SLUG}.git"
ID = "planning@staged-planning"
GROK_ID = "planning@" + SLUG.split("/")[1]
HOSTS = ("claude", "codex", "grok", "opencode", "antigravity", "pi")
# Each host's built package, relative to the git root.
BUILT = {"claude": "planning/plugins/claude/planning", "codex": "planning/plugins/codex/planning",
         "grok": "planning/plugins/grok/planning", "opencode": "planning/packages/opencode",
         "antigravity": "planning/plugins/antigravity/planning", "pi": "planning/packages/pi"}
TIMEOUT = 180


class Failed(Exception):
    """The host refused the install, or lists something else than the source holds."""


def commands(host, ref=None, clone="<clone>"):
    """The host's install commands: as the README has them, or pinned to `ref`."""
    tag = ref or "v" + (REPO / "VERSION").read_text(encoding="utf-8").strip()
    return {
        "claude": [["claude", "plugin", "marketplace", "add", SLUG + (f"@{ref}" if ref else "")],
                   ["claude", "plugin", "install", ID]],
        "codex": [["codex", "plugin", "marketplace", "add", SLUG, *(["--ref", ref] if ref else [])],
                  ["codex", "plugin", "add", ID]],
        "grok": [["grok", "plugin", "marketplace", "add", SLUG,
                  *(["--git-ref", ref] if ref else [])],
                 ["grok", "plugin", "install", GROK_ID, "--trust"]],
        "opencode": [["opencode", "plugin", "add",
                      f"github:{SLUG}#{tag}::path:{BUILT['opencode']}"]],
        "antigravity": [["agy", "plugin", "install", f"{clone}/{BUILT['antigravity']}"]],
        "pi": [["pi", "install", f"git:github.com/{SLUG}@{tag}"]],
    }[host]


def qualify(host):
    """hosts/<host>/qualify/qualify.py, for the calls that read a host's own lists."""
    folder = REPO / "hosts" / host / "qualify"
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
    spec = importlib.util.spec_from_file_location(f"qualify_{host}", folder / "qualify.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def host_env(home):
    """The environment of every host call: the scratch HOME, and nothing of the caller's but
    PATH and the locale. The folder above that HOME is the run's own."""
    keep = {k: os.environ[k] for k in ("PATH", "LANG", "LC_ALL") if k in os.environ}
    tmp = Path(home).parent / "tmp"
    tmp.mkdir(exist_ok=True)
    return {**keep, "HOME": str(home), "TERM": "dumb", "TMPDIR": str(tmp),
            "GIT_TERMINAL_PROMPT": "0", "PI_OFFLINE": "1",
            # The name kill_grok_home finds a scratch home's processes by.
            "GROK_HOME": str(Path(home) / ".grok")}


def redirect(home, source):
    """Send the GitHub address to `source`, for every git the host starts."""
    if source == GITHUB:
        return
    base = GITHUB.removesuffix(".git")
    urls = (GITHUB, base, f"git@github.com:{SLUG}.git", f"ssh://git@github.com/{SLUG}.git",
            f"ssh://git@github.com/{SLUG}")
    (Path(home) / ".gitconfig").write_text(
        f'[url "{source}"]\n' + "".join(f"\tinsteadOf = {u}\n" for u in urls), encoding="utf-8")


def run(cmd, home, cwd=None):
    """The output of one call; what it leaves running in its session ends with it."""
    proc = subprocess.Popen(cmd, cwd=cwd or home, env=host_env(home), text=True,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, start_new_session=True)
    try:
        out, _ = proc.communicate(timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        out = f"no answer in {TIMEOUT} s"
        proc.returncode = proc.returncode or 1
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        proc.wait()
    if proc.returncode:
        raise Failed(f"`{' '.join(cmd)}` exit {proc.returncode}: {out.strip()[-600:]}")
    return out


def loads(text, what):
    try:
        return json.loads(text)
    except ValueError:
        raise Failed(f"{what} printed no JSON: {text.strip()[:300]}") from None


def one(rows, what):
    if len(rows) != 1:
        raise Failed(f"{what} lists the plugin {len(rows)} times")
    return rows[0]


def package_version(folder):
    path = Path(folder) / "package.json"
    return loads(path.read_text(encoding="utf-8"), path)["version"] if path.is_file() else None


def listed(host, home):
    """(version, skill names) of the planning plugin, as the host reports them. `home` is a
    scratch HOME: on Grok this ends every process that runs under it."""
    home = Path(home)
    if host == "claude":
        rows = loads(run(["claude", "plugin", "list", "--json"], home), "claude plugin list")
        row = one([p for p in rows if p["id"] == ID], "claude plugin list")
        m = re.search(r"^\s*Skills \(\d+\)\s+(.*)$",
                      run(["claude", "plugin", "details", ID], home), re.M)
        return row["version"], set(m.group(1).split(", ")) if m else set()
    if host == "codex":
        rows = loads(run(["codex", "plugin", "list", "--json"], home), "codex plugin list")
        row = one([p for p in rows["installed"] if p["pluginId"] == ID], "codex plugin list")
        native = qualify("codex").native
        env = {**host_env(home), "CODEX_HOME": str(home / ".codex")}
        skills, _ = native.discovery("codex", env, home, home.parent / "codex-app-server.log")
        return row["version"], {s["name"].split(":", 1)[-1] for s in skills
                                if s.get("pluginId") == ID and s.get("enabled")}
    if host == "grok":
        try:
            rows = loads(run(["grok", "plugin", "list", "--json"], home), "grok plugin list")
            row = one([p for p in rows if p["name"] == "planning"], "grok plugin list")
            data = loads(run(["grok", "inspect", "--json"], home), "grok inspect")
        finally:
            qualify("grok").kill_grok_home(str(home / ".grok"))
        return row["version"], {s["name"] for s in data.get("skills") or []
                                if (s.get("source") or {}).get("plugin_name") == "planning"}
    if host == "opencode":
        oc = qualify("opencode")
        work = home.parent / "listing"
        work.mkdir(exist_ok=True)

        def ours(got):
            """Each planning skill's file: the package holds it at skills/<name>/SKILL.md."""
            files = [Path(s.get("path") or "/") for s in got["skill"] if isinstance(s, dict)]
            return [p for p in files if len(p.parents) > 2 and p.parent.parent.name == "skills"
                    and (p.parents[2] / "agent-plugin.json").is_file()]
        got = oc.Run.lists(types.SimpleNamespace(work=work, env=host_env(home),
                                                 args=types.SimpleNamespace(bin="opencode")),
                           work, lambda g: bool(ours(g)))
        if got is None:
            raise Failed("opencode serve never answered")
        files = ours(got)
        roots = {p.parents[2] for p in files}
        if len(roots) != 1:
            raise Failed(f"opencode lists planning skills from {len(roots)} packages")
        return package_version(roots.pop()), {p.parent.name for p in files}
    if host == "antigravity":
        rows = loads(run(["agy", "plugin", "list", "--json"], home), "agy plugin list")
        row = one([p for p in rows if p.get("name") == "planning"], "agy plugin list")
        return row["version"], set(row.get("skills") or [])
    pi = qualify("pi")
    _, records = pi.rpc("pi", home, home / ".pi" / "agent", home,
                        [{"id": "c1", "type": "get_commands"}])
    names = pi.command_names(records) or []
    packages = loads((home / ".pi/agent/settings.json").read_text(encoding="utf-8"),
                     "settings.json")["packages"]
    source = one([p for p in packages if p.startswith("git:")], "settings.json")
    clone = home / ".pi/agent/git" / source.removeprefix("git:").rsplit("@", 1)[0]
    return package_version(clone), {n.removeprefix("skill:") for n in names
                                    if n.startswith("skill:")}


def files_digest(base, names):
    return {n: (base / n).read_bytes() if (base / n).is_file() else None for n in names}


def owner_config(host):
    """What the invoking user's own config for the host holds now."""
    home = Path.home()
    if host == "claude":
        base = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")
        return files_digest(base, ("settings.json", "plugins/known_marketplaces.json",
                                   "plugins/installed_plugins.json"))
    if host == "codex":
        return files_digest(Path(os.environ.get("CODEX_HOME") or home / ".codex"),
                            ("config.toml",))
    mod = qualify(host)
    return mod.owner_fingerprint(mod.owner_grok_home(home) if host == "grok" else home)


def expected(host, source, ref, scratch):
    """(version, skill names, clone) of the source at `ref`."""
    clone = scratch / "source"
    pinned = ref or (commands(host)[0][-1].split("#")[1].split("::")[0] if host == "opencode"
                     else commands(host)[0][-1].rsplit("@", 1)[1] if host == "pi" else None)
    cmd = ["git", "-c", "advice.detachedHead=false", "-c", "core.hooksPath=/dev/null", "clone",
           "-q", "--depth", "1", *(["--branch", pinned] if pinned else []), source, str(clone)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT,
                       env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    if r.returncode:
        print(f"published-install-check: cannot read {source} at {pinned or 'its default branch'}:"
              f" {r.stderr.strip()[-300:]}", file=sys.stderr)
        raise SystemExit(2)
    version = clone / "planning/VERSION"
    skills = {p.parent.name for p in (clone / BUILT[host]).glob("skills/*/SKILL.md")}
    return version.read_text(encoding="utf-8").strip() if version.is_file() else None, skills, clone


def verify(host, home, version, skills):
    """What the host lists, against what the source holds."""
    if not skills:
        raise Failed("the source holds no planning package for this host at that ref")
    have_version, have = listed(host, home)
    if have_version != version:
        raise Failed(f"the host lists version {have_version}, the source is {version}")
    if skills - have:
        raise Failed("the host does not list: " + ", ".join(sorted(skills - have)))
    return len(skills)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--host", required=True, choices=HOSTS)
    ap.add_argument("--source", default=GITHUB)
    ap.add_argument("--ref")
    ap.add_argument("--keep", action="store_true")
    args = ap.parse_args(argv)

    def stop(signum, _frame):
        raise SystemExit(128 + signum)
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, stop)
    binary = commands(args.host)[0][0]
    if shutil.which(binary) is None:
        print(f"published-install-check: {binary} is not on PATH", file=sys.stderr)
        return 2
    scratch = Path(tempfile.mkdtemp(prefix="published-install-"))
    home = scratch / "home"
    home.mkdir()
    before = owner_config(args.host)
    problem = None
    try:
        version, skills, clone = expected(args.host, args.source, args.ref, scratch)
        redirect(home, args.source)
        for cmd in commands(args.host, args.ref, clone):
            print("$ " + " ".join(cmd), flush=True)
            run(cmd, home)
        n = verify(args.host, home, version, skills)
    except Failed as exc:
        problem = str(exc)
    finally:
        if args.host == "grok":
            qualify("grok").kill_grok_home(str(home / ".grok"))
        if args.keep:
            print(f"published-install-check: scratch kept at {scratch}", file=sys.stderr)
        else:
            shutil.rmtree(scratch, ignore_errors=True)
    if owner_config(args.host) != before:
        problem = f"{problem + '; ' if problem else ''}the invoking user's own config changed"
    if problem:
        print(f"FAIL {args.host}: {problem}")
        return 1
    print(f"ok   {args.host}: planning {version} from {args.source}, all {n} skills listed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
