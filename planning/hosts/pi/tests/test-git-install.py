#!/usr/bin/env python3
"""Installing the Pi package from Git, as the README tells a user to:
    python3 hosts/pi/tests/test-git-install.py

`pi install git:github.com/sureserverman/remote-agents@vX.Y.Z` clones the whole repo, and
Pi reads the package.json at its top. So that file must name the built package's resources
and carry VERSION. With `pi` installed, the command itself runs in a throwaway HOME whose Git
sends the GitHub address to a scratch copy of this tree: no network, sign-in or model.
"""
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
REPO = next(d for d in Path(__file__).resolve().parents if (d / "build" / "build.py").is_file())
TOP = REPO.parent  # the git root: Pi reads the package.json there
URL = "github.com/sureserverman/remote-agents"
FAILS = []
SHIPPED = ("package.json", f"{REPO.name}/packages", f"{REPO.name}/CHANGELOG.md")


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


def manifest():
    top = json.loads((TOP / "package.json").read_text(encoding="utf-8"))
    built = json.loads((REPO / "packages/pi/package.json").read_text(encoding="utf-8"))
    version = (REPO / "VERSION").read_text(encoding="utf-8").strip()
    want = {k: [f"./{REPO.name}/packages/pi/" + p.removeprefix("./") for p in v] for k, v in built["pi"].items()}
    check("the top package.json names every resource of the built package", top.get("pi") == want, top.get("pi"))
    check("the top package.json carries VERSION", top.get("version") == version, top.get("version"))
    guides(version)
    check("the top package.json cannot be published to npm", top.get("private") is True)


def guides(version):
    """Each guide prints the commands published-install-check.py runs, letter for letter."""
    spec = importlib.util.spec_from_file_location("published", REPO / "scripts/published-install-check.py")
    published = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(published)
    config = (REPO / "docs/configuration.md").read_text(encoding="utf-8")
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    for host in published.HOSTS:
        lines = [shlex.join(c).replace("CLONE", "<clone>") for c in published.commands(host, clone="CLONE")]
        loose = [ln.replace(f"v{version}", "v<version>") for ln in lines]
        shipped = (REPO / "hosts" / host / "overrides/README.md" if host != "claude"
                   else REPO / "core/README.md").read_text(encoding="utf-8")
        own = [ln.removeprefix("claude ") if host == "claude" else ln for ln in loose]
        for name, text, want in (("README.md", readme, [ln + "\n" for ln in lines]),
                                 ("docs/configuration.md", config, [f"`{ln}`" for ln in loose]),
                                 ("its own README", shipped, [ln + "\n" for ln in own])):
            lost = [ln for ln in want if ln not in text]
            check(f"{host}: {name} has the install commands that work", not lost, lost)


def live(root):
    home, src = root / "home", root / "src"
    agent = home / ".pi" / "agent"
    agent.mkdir(parents=True)
    src.mkdir()
    listed = subprocess.run(["git", "-C", str(TOP), "ls-files", "-z", "-co", "--exclude-standard", "--", *SHIPPED],
                            capture_output=True, text=True, check=True).stdout.split("\0")
    for rel in filter(None, listed):
        if (TOP / rel).is_file():
            (src / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(TOP / rel, src / rel)
    (home / ".gitconfig").write_text(f'[url "file://{src}"]\n  insteadOf = https://{URL}\n', encoding="utf-8")
    env = {"HOME": str(home), "PATH": os.environ["PATH"], "LANG": "C.UTF-8", "TERM": "dumb",
           "TMPDIR": str(root), "PI_CODING_AGENT_DIR": str(agent),
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}

    def run(*cmd, cwd=home, stdin=""):
        r = subprocess.run(cmd, cwd=cwd, env=env, input=stdin, capture_output=True, text=True, timeout=90)
        return r.returncode, r.stdout + r.stderr

    def tag(version):
        doc = json.loads((src / "package.json").read_text())
        (src / "package.json").write_text(json.dumps({**doc, "version": version}))
        for args in (("add", "-A"), ("commit", "-qm", version), ("tag", "v" + version)):
            rc, out = run("git", *args, cwd=src)
            assert rc == 0, out

    def loaded():
        return run(sys.executable, str(REPO / "scripts/host-status.py"), "--host", "pi")[1].strip()

    run("git", "init", "-q", "-b", "main", cwd=src)
    tag("1.0.0")
    tag("1.1.0")
    clone = agent / "git" / URL
    rc, out = run("pi", "install", f"git:{URL}@v1.0.0")
    check("pi install takes the tagged version from Git", rc == 0, out)
    if rc:
        return
    at = lambda: json.loads((clone / "package.json").read_text())["version"]
    check("the install is Pi's own clone, at the tag and not the newest commit", at() == "1.0.0", at())
    p = subprocess.Popen(["pi", "--mode", "rpc", "--offline"], cwd=home, env=env, text=True,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        p.stdin.write('{"id":"1","type":"get_commands"}\n')
        p.stdin.flush()
        names = set()
        for line in p.stdout:
            doc = json.loads(line) if line.startswith("{") else {}
            if doc.get("command") == "get_commands":
                names = {c["name"] for c in doc["data"]["commands"]}
                break
    finally:
        p.kill()
        p.communicate()
    skills = {"skill:" + d.name for d in (REPO / "packages/pi/skills").iterdir() if (d / "SKILL.md").is_file()}
    check("Pi loads every skill and the extension from it", skills and skills | {"plan-view"} <= names, sorted(names))
    check("host-status names the Git install", loaded() == "pi: planning@staged-planning", loaded())
    rc, out = run("pi", "install", f"git:{URL}@v1.1.0")
    packages = json.loads((agent / "settings.json").read_text())["packages"]
    check("installing a newer tag replaces the older one",
          rc == 0 and at() == "1.1.0" and packages == [f"git:{URL}@v1.1.0"], (out, packages))
    rc, out = run("pi", "remove", f"git:{URL}")
    check("pi remove takes the entry and the clone away",
          rc == 0 and not clone.exists() and json.loads((agent / "settings.json").read_text())["packages"] == [], out)


def main():
    manifest()
    if shutil.which("pi"):
        with tempfile.TemporaryDirectory(prefix="pi-git.") as tmp:
            live(Path(tmp))
    else:
        print("NOT CHECKED: pi is not installed, so no install was run")
    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
