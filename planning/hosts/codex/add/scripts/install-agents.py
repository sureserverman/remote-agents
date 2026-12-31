#!/usr/bin/env python3
"""Install this plugin's agent roles into a Codex home; never overwrite a person's edit.

A Codex plugin cannot ship agent roles: Codex reads them from $CODEX_HOME/agents/*.toml
($CODEX_HOME unset means ~/.codex). So the roles ship as templates in this plugin's
agents/ and this script copies them there, on request. Each role is named
`planning:<agent>` and stored as `planning-<agent>.toml`, so it cannot collide with a role
of the user's own.

Codex retires models, and no name it lists is without a version. So a template's model
stands for its tier (`gpt-6.1-terra` for terra), and the installed copy names the newest
model of that tier in $CODEX_HOME/models_cache.json, the list Codex keeps: one it shows
and does not ask to upgrade. With a list that has no such model, the role gets no `model`
line and runs on the model of the session that spawns it. With no list to read, a role
installed before keeps the model it has, unless the template's is newer, or keeps having
none; a new one gets the template's. A comment above the `model` line, or in its place,
says this script chose it.

Every role gets one status:
  present      the installed file is this template, on the model described above
  missing      no file there
  outdated     this plugin's file, from an earlier release or on another model than the one
               described above
  stale-model  this plugin's file, with today's text, on a model Codex is retiring, hides or
               no longer lists; the report gives Codex's own words on it
  differs      anything else: the user's edit. It is never replaced
  refused      the path is not a regular file (a symlink, a directory, a FIFO)

A file is this plugin's, so replaceable, in two cases only. It is, byte for byte, one a
release shipped, or its tree held (agents/shipped.sha256). Or it carries this script's
comment, the comment's mark still fits the model under it (the comment for a role without a
model has no mark), and the rest is this template's text or a release's. So a user who sets
another model in an installed role, of the same tier too, has made it theirs.

  (default)   report each role's status, model, sha256 and destination
  --install   install every missing role and replace every outdated and stale-model one; each
              is written to a temporary file and moved into place, so a role is either
              whole or as it was

Exit 3 when any role differs or is refused, or when --install leaves a role anything but
present; 2 on a usage error or a broken template set; else 0 (a report listing missing,
outdated or stale-model roles is a successful report). Needs Python 3.11 or later (tomllib).
"""
import argparse
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

if sys.version_info < (3, 11):
    sys.exit("install-agents.py needs Python 3.11 or later (it reads TOML with tomllib)")
import tomllib  # noqa: E402

ROLES = ("architecture-researcher", "code-reviewer",
         "design-handoff-reproducer", "goal-evaluator")
KEYS = ("description", "developer_instructions", "model", "model_reasoning_effort")
SLUG = re.compile(r"gpt-(\d+(?:\.\d+)*)-([a-z]+)")     # version, tier
# What this script writes for a template's model line: a comment and the model, or the comment
# alone. The mark is a hash of the model's name, not the name: a person who replaces the name
# everywhere in the file changes the line and not the mark, so chosen() no longer matches.
SIGNED = "# This plugin's install-agents.py set this model (mark {}). Set another model and this " \
         "role is yours: it is never replaced.\nmodel = \"{}\"\n"
UNSET = "# no {} model was listed, so this role runs on the session's model\n"
PIN = re.compile(rb'^model = "(?P<model>[^"\n]*)"\n', re.M)
CHOSEN = re.compile("^(?:{}|{})".format(
    re.escape(SIGNED).replace(r"\{\}", "(?P<mark>[0-9a-f]{12})", 1).replace(r"\{\}", r'(?P<model>[^"\n]*)'),
    re.escape(UNSET).replace(r"\{\}", "(?P<tier>[a-z]+)")).encode(), re.M)


def mark(model):
    return hashlib.sha256(model).hexdigest()[:12]


def chosen(found):
    """The match of what this script wrote for the model line, or None when a person has since
    changed the model."""
    m = CHOSEN.search(found)
    return m if m and (m["mark"] is None or m["mark"].decode() == mark(m["model"])) else None


def version(slug):
    return tuple(map(int, SLUG.fullmatch(slug).group(1).split(".")))


def same_tier(slug, pinned):
    a, b = SLUG.fullmatch(slug), SLUG.fullmatch(pinned)
    return bool(a and b and a.group(2) == b.group(2))


def digests(data):
    """(the sha256 of a template, the sha256 of it with its model line left out)."""
    return hashlib.sha256(data).hexdigest(), hashlib.sha256(PIN.sub(b"", data, count=1)).hexdigest()


def model_list(home):
    """{slug: entry} from the model list Codex keeps, or None when there is none to read."""
    try:
        rows = json.loads((home / "models_cache.json").read_text("utf-8"))["models"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(rows, list):
        return None
    return {m["slug"]: m for m in rows if isinstance(m, dict) and isinstance(m.get("slug"), str)} or None


def resolve(models, pinned):
    """The model a role is written with: the newest usable one of the pinned model's tier,
    None when the list has none, the pinned name when there is no list or no tier in it."""
    if models is None or not SLUG.fullmatch(pinned):
        return pinned
    usable = [slug for slug, entry in models.items() if same_tier(slug, pinned)
              and entry.get("visibility") == "list" and not entry.get("upgrade")]
    return max(usable, key=version, default=None)


def render(data, model):
    """The template's bytes with its `model` line signed and naming `model`, or without it."""
    tier = SLUG.fullmatch(PIN.search(data)["model"].decode()).group(2)
    line = (SIGNED.format(mark(model.encode()), model) if model else UNSET.format(tier)).encode()
    return PIN.sub(lambda _: line, data, count=1)


def read_role(target):
    """(status, bytes, mode) of what is at a role's path, read without following a link or
    blocking: the status is "missing", "refused" or None for a file that was read."""
    try:
        if stat.S_ISLNK(os.lstat(target).st_mode):      # for a system without O_NOFOLLOW
            return "refused", b"", None
        fd = os.open(target, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return "missing", b"", None
    except OSError:
        return "refused", b"", None
    st = os.fstat(fd)
    if not stat.S_ISREG(st.st_mode):
        os.close(fd)
        return "refused", b"", None
    with os.fdopen(fd, "rb") as fh:
        return None, fh.read(), stat.S_IMODE(st.st_mode)


def judge(found, template, pinned, released, models):
    """(status, model, why) for a role file's bytes. `released`: the digests() of this role in
    every release. `model`: what the role should name; for a user's file, what it names."""
    signed, line = chosen(found), PIN.search(found)
    named = line["model"].decode("utf-8", "replace") if line else None
    text = hashlib.sha256(CHOSEN.sub(b"", found, count=1)).hexdigest() if signed else digests(found)[1]
    now = digests(template)
    if not (text in {t for _, t in released} | {now[1]} if signed
            else digests(found)[0] in {f for f, _ in released} | {now[0]}):
        return "differs", named, None
    model = resolve(models, pinned)
    if models is None and not named:
        model = None                                # no list to say the tier is back
    elif models is None and named and same_tier(named, pinned):
        model = max(pinned, named, key=version)     # nor that the newer model is gone
    if found == render(template, model):
        return "present", model, None
    entry = (models or {}).get(named) or {}
    if named and models is not None and text == now[1] \
            and (entry.get("upgrade") or entry.get("visibility") != "list"):
        upgrade = entry.get("upgrade") if isinstance(entry.get("upgrade"), dict) else {}
        said = str(upgrade.get("migration_markdown") or "").strip().split("\n")[0]
        said = "".join(c for c in said if c.isprintable())[:200]
        return "stale-model", model, said or f"Codex no longer lists {named}"
    return "outdated", model, None


def write_role(dest, target, data, mode=None, was=None):
    """Write `data` at `target` whole or not at all. With no `was`, never replace an existing
    name; else replace the file, keeping its mode, unless a last look finds it changed."""
    fd, tmp = tempfile.mkstemp(dir=dest, prefix=".install-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        if was is None:
            os.link(tmp, target)
        elif read_role(target)[1] == was:
            os.replace(tmp, target)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


def released_roles(source):
    """{file name: {digests() of it in a release}} from agents/shipped.sha256."""
    known = {}
    for row in (source / "shipped.sha256").read_text("utf-8").splitlines():
        if row and not row.startswith("#"):
            whole, text, name = row.split("  ")
            known.setdefault(name, set()).add((whole, text))
    return known


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--codex-home", type=Path,
                    default=Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"))
    ap.add_argument("--install", action="store_true", help="install the missing roles, and replace this plugin's own old ones")
    ap.add_argument("--json", action="store_true", help="report as JSON")
    args = ap.parse_args()
    source = Path(__file__).resolve().parents[1] / "agents"
    files = {f"planning-{r}.toml": r for r in ROLES}
    if not source.is_dir() or {p.name for p in source.glob("*.toml")} != set(files):
        ap.error(f"{source} must hold exactly the role templates {', '.join(sorted(files))}")
    templates, models = {}, model_list(args.codex_home)
    for name, role in files.items():
        path = source / name
        try:
            if path.is_symlink():
                raise ValueError("a symlink")
            data = path.read_bytes()
            doc = tomllib.loads(data.decode("utf-8"))
        except (OSError, ValueError) as e:
            ap.error(f"unreadable role template {name}: {e}")
        if doc.get("name") != f"planning:{role}" or not all(
                isinstance(doc.get(k), str) and doc[k] for k in KEYS):
            ap.error(f"role template {name} must be named planning:{role} and set {', '.join(KEYS)}")
        pin = PIN.search(data)
        if not pin or not SLUG.fullmatch(doc["model"]) or tomllib.loads(render(data, None).decode("utf-8")) != {
                k: v for k, v in doc.items() if k != "model"}:
            ap.error(f'role template {name} must set its model on a line of its own: model = "gpt-<version>-<tier>"')
        templates[name] = (data, doc)
    try:
        released = released_roles(source)
    except (OSError, ValueError) as e:
        ap.error(f"unreadable list of released roles {source / 'shipped.sha256'}: {e}")
    dest = args.codex_home / "agents"
    # Only the paths this script writes through are checked: a Codex home that is itself a
    # link to elsewhere (a dotfiles checkout) is the user's own layout, not an attack.
    if dest.is_symlink() or (dest.exists() and not dest.is_dir()):
        ap.error(f"refusing a role destination that is not a plain directory: {dest}")
    records, bad = [], 0
    for name in sorted(files):
        data, doc = templates[name]
        target = dest / name

        def look():
            gone, found, mode = read_role(target)
            if gone:
                return gone, resolve(models, doc["model"]), None, found, mode
            return *judge(found, data, doc["model"], released.get(name, set()), models), found, mode

        st, model, why, found, mode = look()
        done = None
        if args.install and st in ("missing", "outdated", "stale-model"):
            was = st
            try:
                dest.mkdir(parents=True, exist_ok=True)
                write_role(dest, target, render(data, model), mode, None if st == "missing" else found)
            except FileExistsError:
                pass  # another writer got there first; report what is there now
            except OSError as e:
                done = f"not written: {e.strerror}"
            st, model, why, found, mode = look()
            if st == "present":
                done = f"written (was {was})"
        bad += st in ("differs", "refused")
        tier = SLUG.fullmatch(doc["model"]).group(2)
        said = f"model={model}" if model else f"no {tier} model in the list: runs on the session's model"
        if st in ("missing", "outdated", "stale-model") and model:
            said = f"would be written on {said}"
        if st in ("differs", "refused"):
            said = f"not replaced; it names {model}" if model else "not replaced"
        elif models is None:
            said += "; Codex's model list could not be read, so whether a newer model exists is not known: start Codex once, then run this again"
        said = "; ".join(filter(None, (done, said, why)))
        records.append({"model_note": said, "name": doc["name"], "file": name, "status": st,
                        "sha256": hashlib.sha256(found if found else render(data, model)).hexdigest(), "destination": str(target),
                        "model": model, "model_reasoning_effort": doc["model_reasoning_effort"]})
    if args.json:
        print(json.dumps({"roles": records}, indent=2, sort_keys=True))
    else:
        for r in records:
            print(f"{r['name']}: {r['status']}; {r['model_note']}; sha256={r['sha256']}; destination={r['destination']}")
    if bad:
        print(f"install-agents: {bad} role(s) differ or are not files; they were left as they "
              "are (remove one by hand to reinstall it)", file=sys.stderr)
        return 3
    return 0 if all(r["status"] == "present" for r in records) or not args.install else 3


if __name__ == "__main__":
    sys.exit(main())
