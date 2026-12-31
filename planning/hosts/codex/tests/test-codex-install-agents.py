#!/usr/bin/env python3
"""install-agents.py, from the Codex build, against scratch Codex homes.

  report      a fresh home reports every role `missing` and exits 0, writing nothing
  install     --install writes every role as its template, and a comment signing the model it
              chose; a re-run reports `present`
  differs     a role the user edited is reported `differs`, never replaced, while a
              missing one beside it is still installed; exit 3
  refused     a directory or a FIFO at a role's path is reported `refused`, with no
              traceback and no hang; a symlinked agents dir is refused outright
  linked home a Codex home that is itself a symlink (a dotfiles layout) installs
  json        --json lists every role with its status
  tier        each role is written on the newest listed model of its template's tier, by
              version number; a hidden or retiring model is passed over; with no readable
              list the template's own name stands; with no model of the tier the role has no
              `model` line and the report says it runs on the session's model
  outdated    a role an earlier release installed, or one this script put on an older model of
              the tier, is reported `outdated` and replaced by --install
  stale-model a current role whose model is retiring, hidden or gone from the list is
              reported so, with the retirement text, and replaced
  a person's  one changed line, another model (of the same tier too), or a removed `model`
  edit        line reads `differs`, and --install leaves the file's bytes alone
  no write    a folder that cannot be written is reported role by role, with exit 3
  released    every template a release tag holds is in shipped.sha256
"""
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
ROLES = ["architecture-researcher", "code-reviewer",
         "design-handoff-reproducer", "goal-evaluator"]
FAILS = []


def check(ok, msg):
    print(f"{'ok  ' if ok else 'FAIL'} {msg}")
    if not ok:
        FAILS.append(msg)


tmp = tempfile.mkdtemp(prefix="codex-install-test-")
try:
    out = os.path.join(tmp, "out")
    subprocess.run([sys.executable, os.path.join(REPO, "build", "build.py"), "--host", "codex",
                    "--no-lock-check", "--out", out], cwd=REPO, check=True, capture_output=True)
    script = os.path.join(out, "scripts", "install-agents.py")

    def run(home, *args):
        r = subprocess.run([sys.executable, script, "--codex-home", home, *args],
                           capture_output=True, text=True, timeout=20)
        return r.returncode, r.stdout + r.stderr

    def statuses(home):
        r = subprocess.run([sys.executable, script, "--codex-home", home, "--json"],
                           capture_output=True, text=True, timeout=20)
        return {x["name"]: x["status"] for x in json.loads(r.stdout)["roles"]}

    home = os.path.join(tmp, "h1")
    rc, o = run(home)
    check(rc == 0 and o.count(": missing;") == 4 and not os.path.exists(home),
          f"a fresh home reports four roles missing and writes nothing ({rc})")
    check(o.count("would be written on model=") == 4 and o.count("model list could not be read") == 4 and "start Codex once" in o,
          f"the report names a model not yet written as such, and says that no list was read ({o[:300]})")
    rc, o = run(home, "--install")
    check(o.count("model list could not be read") == 4 and "would be" not in o, f"so does the install ({o[:300]})")
    agents = os.path.join(home, "agents")
    same = all(re.sub("^# This plugin's install-agents.py set this model .*\n", "", open(os.path.join(agents, f"planning-{r}.toml")).read(), count=1, flags=re.M)
               == open(os.path.join(out, "agents", f"planning-{r}.toml")).read()
               for r in ROLES)
    check(rc == 0 and same, f"--install writes every role as its template, signed ({rc})")
    check(set(statuses(home).values()) == {"present"}, "a re-run reports every role present")

    with open(os.path.join(agents, "planning-code-reviewer.toml"), "a") as fh:
        fh.write("# my edit\n")
    os.remove(os.path.join(agents, "planning-design-handoff-reproducer.toml"))
    rc, o = run(home, "--install")
    st = statuses(home)
    check(rc == 3 and st["planning:code-reviewer"] == "differs"
          and st["planning:design-handoff-reproducer"] == "present"
          and open(os.path.join(agents, "planning-code-reviewer.toml")).read().endswith("# my edit\n"),
          f"an edited role is kept and reported, a missing one still installed ({rc})")

    home2 = os.path.join(tmp, "h2")
    os.makedirs(os.path.join(home2, "agents", "planning-goal-evaluator.toml"))
    os.mkfifo(os.path.join(home2, "agents", "planning-design-handoff-reproducer.toml"))
    os.symlink(os.path.join(agents, "planning-architecture-researcher.toml"),
               os.path.join(home2, "agents", "planning-architecture-researcher.toml"))
    rc, o = run(home2, "--install")
    st = statuses(home2)
    check(rc == 3 and "Traceback" not in o and st["planning:goal-evaluator"] == "refused"
          and st["planning:design-handoff-reproducer"] == st["planning:architecture-researcher"] == "refused" and st["planning:code-reviewer"] == "present",
          f"a directory, a FIFO and a link are refused, with no traceback or hang ({rc})")

    home3 = os.path.join(tmp, "h3")
    os.makedirs(home3)
    os.symlink(os.path.join(tmp, "elsewhere"), os.path.join(home3, "agents"))
    rc, o = run(home3, "--install")
    check(rc == 2 and not os.path.exists(os.path.join(tmp, "elsewhere")),
          f"a symlinked agents dir is refused, writing nothing through it ({rc})")

    real = os.path.join(tmp, "dotfiles-codex")
    os.makedirs(real)
    os.symlink(real, os.path.join(tmp, "linked-home"))
    rc, o = run(os.path.join(tmp, "linked-home"), "--install")
    check(rc == 0 and len(os.listdir(os.path.join(real, "agents"))) == 4,
          f"a Codex home that is itself a symlink installs ({rc})")

    def model(slug, visibility="list", upgrade=None):
        """One entry of models_cache.json, in the fields the installer reads."""
        return {"slug": slug, "visibility": visibility, "upgrade": upgrade, "context_window": 272000}

    RETIRING = {"model": "gpt-6.1-terra", "retirement_at": "2026-12-23T20:00:00Z",
                "migration_markdown": "GPT-5.3 Terra retires on December 23, 2026.\n\nSwitch to GPT-6.1 Terra."}

    def home_with(name, models):
        """A scratch Codex home whose model list holds `models`; a string is the file's text."""
        h = os.path.join(tmp, name)
        os.makedirs(h)
        with open(os.path.join(h, "models_cache.json"), "w") as fh:
            fh.write(models if isinstance(models, str) else json.dumps({"client_version": "0.179.0", "models": models}))
        return h

    def installed(home):
        """The `model` of every installed role, None for a role without the line."""
        found = set()
        for r in ROLES:
            with open(os.path.join(home, "agents", f"planning-{r}.toml"), "rb") as fh:
                doc = tomllib.load(fh)
            check(doc["model_reasoning_effort"] == "medium" and doc["developer_instructions"].strip() != "",
                  f"{os.path.basename(home)}: {r} keeps its effort and instructions")
            found.add(doc.get("model"))
        return found

    base = [model("gpt-6.1-terra"), model("gpt-9-sol"), model("gpt-reserve", "hide"), model("codex-auto-review", "hide")]
    for name, models, want in (
        ("newest", [*base, model("gpt-7.2-terra")], "gpt-7.2-terra"),
        ("retiring", [*base, model("gpt-7.2-terra", upgrade=RETIRING)], "gpt-6.1-terra"),
        ("hidden", [*base, model("gpt-7.2-terra", "hide")], "gpt-6.1-terra"),
        ("numbers", [*base, model("gpt-10-terra"), model("gpt-9.5-terra")], "gpt-10-terra"),
        ("minor", [model("gpt-7-terra"), model("gpt-7.1-terra"), model("gpt-7.0-terra")], "gpt-7.1-terra"),
        ("othertier", [*base, model("gpt-8-terra-mini"), model("gpt-8-terran")], "gpt-6.1-terra"),
        ("badjson", "{", "gpt-6.1-terra"),
        ("badshape", '{"models": {"gpt-7.2-terra": {}}}', "gpt-6.1-terra"),
        ("emptylist", [], "gpt-6.1-terra"),
        ("oddrows", [None, 7, {"slug": None}, {"visibility": "list"}, *base], "gpt-6.1-terra"),
    ):
        h = home_with(name, models)
        rc, o = run(h, "--install")
        check(rc == 0 and "Traceback" not in o and installed(h) == {want}, f"{name}: every role runs on {want} ({rc})")
        rc, o = run(h)
        check(rc == 0 and o.count(": present;") == 4 and o.count(f"model={want};") == 4
              and ("could not be read" in o) == (name in ("badjson", "badshape", "emptylist")),
              f"{name}: a re-run reports four roles present on {want} ({rc})")

    h = home_with("notier", [model("gpt-9-sol"), model("gpt-5.3-terra", "hide", RETIRING)])
    rc, o = run(h, "--install")
    check(rc == 0 and installed(h) == {None} and o.count("no terra model in the list: runs on the session's model") == 4,
          f"notier: every role is written without a model, and the report says so ({rc}) {o[:300]}")
    check(set(statuses(h).values()) == {"present"}, "notier: a re-run reports every role present")

    NAME = "planning-code-reviewer.toml"
    HERE = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(HERE, "fixtures", "planning-code-reviewer.planning--v1.4.3.toml")) as fh:
        EARLIER = fh.read()             # that release's file, its `model` line left out
    with open(os.path.join(out, "agents", NAME)) as fh:
        CURRENT = fh.read().replace('model = "gpt-6.1-terra"\n', "")

    def on(body, slug):
        """A role file: `body` with a model line where the templates have it."""
        return body.replace("model_reasoning_effort", f'model = "{slug}"\nmodel_reasoning_effort', 1)

    def planted(name, text, models):
        """Plant `text` as the reviewer; (status, report) before --install, then what it did."""
        h = home_with(name, models) if models is not None else os.path.join(tmp, name)
        os.makedirs(os.path.join(h, "agents"))
        path = os.path.join(h, "agents", NAME)
        with open(path, "w") as fh:
            fh.write(text)
        os.chmod(path, 0o640)
        before = statuses(h)["planning:code-reviewer"]
        report = run(h)
        rc, _ = run(h, "--install")
        with open(path) as fh:
            return before, report, rc, fh.read(), oct(os.stat(path).st_mode & 0o777), sorted(os.listdir(os.path.join(h, "agents")))

    with open(os.path.join(REPO, "scripts", "codex-models-sample.json")) as fh:
        SAMPLE = json.load(fh)["models"]            # a real list, with the model 34 releases named
    PINNED = next(m["slug"] for m in SAMPLE if m["slug"].endswith("-terra") and m["upgrade"])

    def signed(body, slug):
        """A role as --install leaves it: the comment carries a mark of the model it set."""
        return on(body, slug).replace("model = ", f"# This plugin's install-agents.py set this model (mark {hashlib.sha256(slug.encode()).hexdigest()[:12]}). "
                                      "Set another model and this role is yours: it is never replaced.\nmodel = ", 1)
    check(EARLIER != CURRENT and "gpt-" not in EARLIER, "the earlier release's reviewer has other text than today's")
    now = [*base, model("gpt-5.3-terra", "hide", dict(RETIRING, migration_markdown="GPT-5.3 Terra retires on December 23, 2026.\n\nSwitch."))]
    newer = [*base, model("gpt-7.2-terra")]
    ours = "# no terra model was listed, so this role runs on the session's model\n"
    comment = CURRENT.replace("model_reasoning_effort", ours + "model_reasoning_effort", 1)
    for name, text, models, want, newest in (
        ("earlier", on(EARLIER, PINNED), SAMPLE, "outdated", "gpt-6.1-terra"),
        ("unsigned", on(CURRENT, "gpt-6.1-terra"), SAMPLE, "outdated", "gpt-6.1-terra"),
        ("earliersigned", signed(EARLIER, "gpt-6.1-terra"), base, "outdated", "gpt-6.1-terra"),
        ("oldertier", signed(CURRENT, "gpt-6.1-terra"), newer, "outdated", "gpt-7.2-terra"),
        ("retiringnow", signed(CURRENT, "gpt-5.3-terra"), now, "stale-model", "gpt-6.1-terra"),
        ("gone", signed(CURRENT, "gpt-5.2-terra"), now, "stale-model", "gpt-6.1-terra"),
        ("hiddennow", signed(CURRENT, "gpt-7.2-terra"), [*base, model("gpt-7.2-terra", "hide")], "stale-model", "gpt-6.1-terra"),
        ("ourscomment", comment, base, "outdated", "gpt-6.1-terra"),
        ("nolistold", signed(CURRENT, "gpt-5.3-terra"), None, "outdated", "gpt-6.1-terra"),
        ("nolistearlier", signed(EARLIER, "gpt-7.2-terra"), None, "outdated", "gpt-7.2-terra"),
    ):
        before, (rrc, report), rc, after, mode, names = planted(name, text, models)
        check(before == want and rrc == 0, f"{name}: reads {want}, and a report exits 0 ({before}, {rrc})")
        check(rc == 0 and after == signed(CURRENT, newest), f"{name}: --install writes today's role on {newest} ({rc})")
        check(mode == "0o640" and len(names) == 4, f"{name}: the file keeps its mode, and nothing is left beside it ({mode} {names})")
        if name == "retiringnow":
            check("GPT-5.3 Terra retires on December 23, 2026." in report and "Switch" not in report,
                  f"retiringnow: the report gives the retirement text's first line {report[:400]}")
    for name, text, models in (
        ("editedline", on(EARLIER, PINNED).replace("Review-only agent", "My review agent", 1), SAMPLE),
        ("editedsigned", signed(CURRENT, "gpt-5.3-terra").replace("Review-only agent", "My review agent", 1), now),
        ("editedeffort", signed(CURRENT, "gpt-6.1-terra").replace('effort = "medium"', 'effort = "high"'), now),
        ("sametier", signed(CURRENT, "gpt-7.2-terra").replace('model = "gpt-7.2-terra"', 'model = "gpt-6.1-terra"'), newer),
        ("replaceall", signed(CURRENT, "gpt-6.1-terra").replace("gpt-6.1-terra", "gpt-9-sol"), base),
        ("replaceallsametier", signed(CURRENT, "gpt-7.2-terra").replace("gpt-7.2-terra", "gpt-6.1-terra"), newer),
        ("replaceallnolist", signed(CURRENT, "gpt-6.1-terra").replace("gpt-6.1-terra", "gpt-9-sol"), None),
        ("sametierunsigned", on(EARLIER, "gpt-6.1-terra"), newer),
        ("previewmodel", on(CURRENT, "gpt-8-terra"), newer),
        ("overcomment", comment.replace(ours, ours + 'model = "gpt-6.1-terra"\n'), base),
        ("othertiermodel", on(CURRENT, "gpt-9-sol"), now),
        ("provider", on(CURRENT, "my-local-model"), now),
        ("nomodel", CURRENT, now),
        ("signonly", signed(CURRENT, "gpt-6.1-terra").replace('model = "gpt-6.1-terra"\n', ""), now),
        ("twomodels", on(signed(CURRENT, "gpt-5.3-terra"), "gpt-5.3-terra"), now),
    ):
        before, _, rc, after, mode, names = planted(name, text, models)
        check(before == "differs" and rc == 3 and after == text and mode == "0o640",
              f"{name}: a person's edit reads differs, and --install leaves it ({before}, {rc})")
    for name, text in (("newerkept", signed(CURRENT, "gpt-7.2-terra")), ("commentkept", comment)):
        before, _, rc, after, _, _ = planted(name, text, None)
        check(before == "present" and rc == 0 and after == text,
              f"{name}: with no list, what an earlier list decided is kept ({before}, {rc})")

    earliercomment = on(EARLIER, PINNED).replace(f'model = "{PINNED}"\n', ours)
    before, _, rc, after, _, _ = planted("commentupdated", earliercomment, None)
    check(before == "outdated" and rc == 0 and after == comment,
          f"commentupdated: with no list, a role without a model gets today's text and still no model ({before}, {rc})")

    h = home_with("said", SAMPLE)
    os.makedirs(os.path.join(h, "agents"))
    with open(os.path.join(h, "agents", NAME), "w") as fh:
        fh.write(on(EARLIER, PINNED))
    rc, o = run(h, "--install")
    check(rc == 0 and o.count("(was outdated)") == 1 and o.count("(was missing)") == 3, f"--install says which roles it replaced {o[:300]}")
    os.remove(os.path.join(h, "agents", "planning-goal-evaluator.toml"))
    os.chmod(os.path.join(h, "agents"), 0o500)
    rc, o = run(h, "--install")
    os.chmod(os.path.join(h, "agents"), 0o700)
    check(rc == 3 and "Traceback" not in o and "planning:goal-evaluator: missing; not written: " in o and o.count(": present;") == 3,
          f"a folder that cannot be written is reported, with exit 3 ({rc} {o[:300]})")

    spec = importlib.util.spec_from_file_location("install_agents", script)
    installer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(installer)
    race = os.path.join(tmp, "race")
    os.makedirs(race)
    with open(os.path.join(race, NAME), "w") as fh:
        fh.write("edited since it was read")
    installer.write_role(race, os.path.join(race, NAME), b"new", 0o600, b"as it was read")
    with open(os.path.join(race, NAME)) as fh:
        check(fh.read() == "edited since it was read" and os.listdir(race) == [NAME],
              "a role edited after it was read is not replaced, and no temporary file is left")

    shipped_roles = os.path.join(REPO, "scripts", "codex-shipped-roles.py")
    r = subprocess.run([sys.executable, shipped_roles, "--check"], capture_output=True, text=True, cwd=REPO)
    check(r.returncode == 0, f"every released template is listed ({r.stdout[-300:]}{r.stderr[-300:]})")
    tags = os.path.join(tmp, "tags")            # a repo with two releases, as the script reads one
    rel, listed = "plugins/codex/planning/agents", "hosts/codex/add/agents/shipped.sha256"
    os.makedirs(os.path.join(tags, rel)); os.makedirs(os.path.dirname(os.path.join(tags, listed)))
    git = ["git", "-C", tags, "-c", "user.name=t", "-c", "user.email=t@example.com"]
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run([*git, "init", "-q", "--template=", "-b", "main"], check=True, env=env)

    def ship(*args):
        r = subprocess.run([sys.executable, shipped_roles, "--root", tags, *args], capture_output=True, text=True, env=env)
        return r.returncode, r.stdout + r.stderr
    for text, tag in ((on(EARLIER, "gpt-5.3-terra"), "planning--v1.0.0"), (on(CURRENT, "gpt-5.3-terra"), "planning--v1.1.0")):
        with open(os.path.join(tags, rel, NAME), "w") as fh:
            fh.write(text)
        subprocess.run([*git, "add", "-A"], check=True, env=env)
        subprocess.run([*git, "commit", "-qm", tag], check=True, env=env)
        if tag.endswith("1.1.0"):
            rc, o = ship("--write")
            check(rc == 2 and "tag" in o, f"--write refuses a repo with no release tags ({rc} {o[:200]})")
            subprocess.run([*git, "tag", "planning--v1.0.0", "HEAD~1"], check=True, env=env)
            subprocess.run([*git, "tag", tag], check=True, env=env)
    rc, o = ship("--write")
    with open(os.path.join(tags, listed)) as fh:
        rows = [ln for ln in fh.read().splitlines() if not ln.startswith("#")]
    check(rc == 0 and len(rows) == 2 and ship("--check")[0] == 0, f"--write lists both releases' templates once each ({rc} {rows})")
    with open(os.path.join(tags, listed), "w") as fh:
        fh.write(rows[0] + "\n")
    rc, o = ship("--check")
    check(rc == 1 and "planning--v" in o, f"--check names the release whose template is not listed ({rc} {o[:200]})")
    ship("--write")
    draft = os.path.join(os.path.dirname(os.path.join(tags, listed)), NAME)
    with open(draft, "w") as fh:
        fh.write(CURRENT.replace("Review-only agent", "A template not listed yet", 1))
    rc, o = ship("--check")
    os.remove(draft)
    check(rc == 1 and "the tree" in o, f"--check names the tree's own template when it is not listed ({rc} {o[:200]})")
    # The plugin's folder is now below the git root, and its releases were cut when it was the root.
    below = os.path.join(tags, "planning", os.path.dirname(listed))
    os.makedirs(below)
    with open(os.path.join(below, "shipped.sha256"), "w") as fh:
        fh.write(rows[0] + "\n")
    r = subprocess.run([sys.executable, shipped_roles, "--root", os.path.join(tags, "planning"), "--check"],
                       capture_output=True, text=True, env=env)
    shutil.rmtree(os.path.join(tags, "planning"))
    check(r.returncode == 1 and "UNLISTED" in r.stdout and "planning--v" in r.stdout,
          f"--check reads the old releases from a folder below the git root ({r.returncode} {r.stdout[:200]}{r.stderr[:200]})")
    subprocess.run([*git, "tag", "-d", "planning--v1.0.0"], check=True, env=env, capture_output=True)
    rc, o = ship("--write")
    with open(os.path.join(tags, listed)) as fh:
        check(rc == 0 and sorted(ln for ln in fh.read().splitlines() if not ln.startswith("#")) == sorted(rows),
              f"--write in a clone without an old tag keeps that release's row ({rc})")
    subprocess.run([*git, "tag", "-d", "planning--v1.1.0"], check=True, env=env, capture_output=True)
    rc, o = ship("--check")
    check("NOT CHECKED" in o, f"a clone without release tags says what was not checked ({rc} {o[:200]})")
finally:
    shutil.rmtree(tmp)

print(f"\n{'FAIL' if FAILS else 'OK'}: {len(FAILS)} failure(s)")
sys.exit(1 if FAILS else 0)
