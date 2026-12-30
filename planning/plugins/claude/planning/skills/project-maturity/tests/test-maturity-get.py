#!/usr/bin/env python3
"""Fixture tests for `scripts/maturity-get.py`, the script `project-maturity get` runs.

Every expectation below comes from the rules in SKILL.md § `get` and the tick-state
syntax in `references/maturity-axes.md`, never from what the script prints:

  - an item's `state` is auto | claim | na | unticked | stale-detector; `stale` is true
    for a claim more than 90 days old;
  - `ticked` counts auto + claim lines; `total` counts the lines present minus `[N/A]`;
  - `axis_ship_ready` is true iff every counted line is ticked (or the axis is empty or
    N/A-only) and the axis meets its minimum (`minimum_met`, with `missing` and
    `na_not_accepted`), per maturity-axes.md's key table; `stale_count` counts
    `[STALE-90D]` markers;
  - `ship_ready` is true iff every axis is ship-ready, no `[?] stale-detector` marker
    is anywhere in the file, and `errors` is empty;
  - a missing MATURITY.md exits 2 naming its path;
  - a malformed line (a bare `[N/A]`, an `[x]` without `auto:`/`claim:`, a claim whose
    date is not a date) or a missing axis section is reported under `errors`, never
    classified; its axis is not ship-ready.

The MATURITY.md fixtures are synthetic and written into a temp dir per case. The
staged-planning config is pointed at an empty temp dir, so the records home is always
`<project>/docs`. No pytest dependency — plain assertions, non-zero exit on any failure.

Run locally:  python3 core/skills/project-maturity/tests/test-maturity-get.py
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "scripts" / "maturity-get.py"
TODAY = "2026-10-29"
RECENT = "2026-09-01"     # 58 days before TODAY
DAY_90 = "2026-07-31"     # exactly 90 days: not stale
DAY_91 = "2026-07-30"     # 91 days: stale
OLD = "2026-01-02"        # 300 days
AXES = ["documentation", "security", "packaging", "ui_ux", "i18n", "testing"]

HEAD = """# Project Maturity: proj

This file tracks publishing-readiness across six axes. Each sub-item
carries one of three tick states:

- `[x] auto:<evidence>`     — auto-detected by `project-maturity audit`
- `[x] claim:<YYYY-MM-DD>`  — manually asserted by the maintainer
- `[N/A] <reason>`          — does not apply to this project

---
"""

NOTES = """
---

## Notes

- [ ] a bullet in Notes is not an axis item
"""

# All six axes, mixed states. Expected values follow the § get rules by hand.
SIX_AXES = HEAD + f"""
## Documentation

- [x] auto:repo:README.md
- [x] auto:repo:LICENSE

## Security

- [x] claim:{RECENT}

## Packaging

<!-- audit will ADD a line per detected packaging target.
- [ ] claim:planned-2026-01-01 inside a comment is not an item -->
- [N/A] not-distributed

## UI/UX

- [ ] App icon present
- [STALE-90D] [x] claim:{OLD}
- [N/A] headless-cli

## i18n

<!-- audit will add a line if a non-default locale is detected. -->

## Testing & CI

- [x] auto:repo:tests/
- [x] auto:repo:.github/workflows/ci.yml
""" + NOTES

SIX_AXES_EXPECTED = {
    "documentation": {"ticked": 2, "total": 2, "axis_ship_ready": True, "stale_count": 0,
                      "states": ["auto", "auto"]},
    # A claim that names no item does not meet Security's minimum (security-audit).
    "security": {"ticked": 1, "total": 1, "axis_ship_ready": False, "stale_count": 0,
                 "states": ["claim"]},
    "packaging": {"ticked": 0, "total": 0, "axis_ship_ready": True, "stale_count": 0,
                  "states": ["na"]},
    "ui_ux": {"ticked": 1, "total": 2, "axis_ship_ready": False, "stale_count": 1,
              "states": ["unticked", "claim", "na"]},
    # An empty i18n axis meets no minimum: it needs a locale or an accepted [N/A].
    "i18n": {"ticked": 0, "total": 0, "axis_ship_ready": False, "stale_count": 0,
             "states": []},
    "testing": {"ticked": 2, "total": 2, "axis_ship_ready": True, "stale_count": 0,
                "states": ["auto", "auto"]},
}

ALL_READY = HEAD + f"""
## Documentation

- [x] auto:repo:README.md
- [x] claim:{DAY_90} LICENSE

## Security

- [N/A] no-attack-surface

## Packaging

- [x] auto:repo:.claude-plugin/plugin.json

## UI/UX

- [N/A] ai-tool

## i18n

- [N/A] ai-tool

## Testing & CI

- [x] auto:repo:tests/
- [x] claim:{DAY_91} CI configured
""" + NOTES

# The same file with a stale-detector line in one axis.
STALE_DETECTOR_IN_AXIS = ALL_READY.replace(
    "- [x] auto:repo:.claude-plugin/plugin.json",
    "- [x] auto:repo:.claude-plugin/plugin.json\n"
    "- [?] stale-detector — chrome/manifest.json: invalid JSON")

# Every axis ready, but a stale-detector marker sits outside the axes.
STALE_DETECTOR_IN_NOTES = ALL_READY + "\n[?] stale-detector previously had: repo:icon.png\n"

MALFORMED = HEAD + """
## Documentation

- [x] auto:repo:README.md
- [x] auto:repo:LICENSE

## Security

- [x] security audit clean

## Packaging

- [N/A]

## UI/UX

- [x] claim:2026-13-45

## Testing & CI

- [x] auto:repo:tests/
- [x] auto:repo:.github/workflows/ci.yml
""" + NOTES


def isolated_env(tmp: str) -> dict:
    """The environment with the staged-planning config pointed at an empty place,
    so the records home is always <project>/docs."""
    env = {k: v for k, v in os.environ.items() if k != "STAGED_PLANNING_CONFIG"}
    env["XDG_CONFIG_HOME"] = str(Path(tmp) / "xdg")
    return env


def run(maturity: str | None, *extra: str):
    """Write `maturity` (None = no file) to <tmp>/proj/docs/MATURITY.md, run the script,
    and return (exit code, stdout, stderr, the MATURITY.md path)."""
    with tempfile.TemporaryDirectory() as tmp:
        proj = Path(tmp) / "proj"
        (proj / "docs").mkdir(parents=True)
        md = proj / "docs" / "MATURITY.md"
        if maturity is not None:
            md.write_text(maturity, encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), str(proj), "--today", TODAY, *extra],
            capture_output=True, text=True, env=isolated_env(tmp))
        return proc.returncode, proc.stdout, proc.stderr, str(md.resolve())


def run_json(label: str, maturity: str, failures: list):
    code, out, err, _ = run(maturity)
    if code != 0:
        failures.append(f"{label}: exited {code}, expected 0\n{err}")
        return None
    try:
        return json.loads(out)
    except ValueError as e:
        failures.append(f"{label}: stdout is not JSON ({e}): {out[:300]!r}")
        return None


def check_six_axes(failures: list) -> None:
    label = "six axes"
    out = run_json(label, SIX_AXES, failures)
    if out is None:
        return
    if out.get("project") != "proj":
        failures.append(f"{label}: project {out.get('project')!r}, expected 'proj'")
    if sorted(out.get("axes", {})) != sorted(AXES):
        failures.append(f"{label}: axes {sorted(out.get('axes', {}))}, expected {sorted(AXES)}")
        return
    for axis, want in SIX_AXES_EXPECTED.items():
        got = out["axes"][axis]
        for key in ("ticked", "total", "axis_ship_ready", "stale_count"):
            if got.get(key) != want[key]:
                failures.append(f"{label}: {axis}.{key} = {got.get(key)!r}, expected {want[key]!r}")
        states = [i.get("state") for i in got.get("items", [])]
        if states != want["states"]:
            failures.append(f"{label}: {axis} states {states}, expected {want['states']}")
    if out.get("ship_ready") is not False:
        failures.append(f"{label}: ship_ready {out.get('ship_ready')!r}, expected False")
    if out.get("errors"):
        failures.append(f"{label}: errors {out['errors']}, expected none")

    # Item fields: label, evidence, stale.
    ui = out["axes"]["ui_ux"]["items"]
    want_items = [
        {"label": "App icon present", "state": "unticked", "evidence": None, "stale": False},
        {"state": "claim", "evidence": OLD, "stale": True},
        {"state": "na", "evidence": "headless-cli", "stale": False},
    ]
    for got, want in zip(ui, want_items):
        for key, val in want.items():
            if got.get(key) != val:
                failures.append(f"{label}: ui_ux item {got} has {key}={got.get(key)!r}, expected {val!r}")
    doc = out["axes"]["documentation"]["items"]
    if [i.get("evidence") for i in doc] != ["repo:README.md", "repo:LICENSE"]:
        failures.append(f"{label}: documentation evidence {[i.get('evidence') for i in doc]}")
    sec = out["axes"]["security"]["items"]
    if sec and (sec[0].get("evidence") != RECENT or sec[0].get("stale") is not False):
        failures.append(f"{label}: security claim {sec[0]}, expected evidence {RECENT}, stale False")


def check_ready_and_stale_detector(failures: list) -> None:
    out = run_json("all ready", ALL_READY, failures)
    if out is not None:
        if out.get("ship_ready") is not True:
            failures.append(f"all ready: ship_ready {out.get('ship_ready')!r}, expected True")
        for axis in AXES:
            if out["axes"][axis].get("axis_ship_ready") is not True:
                failures.append(f"all ready: {axis} not ship-ready: {out['axes'][axis]}")
        doc = out["axes"]["documentation"]["items"]
        if [i.get("stale") for i in doc] != [False, False]:
            failures.append(f"all ready: a claim exactly 90 days old is stale: {doc}")
        tst = out["axes"]["testing"]["items"]
        if [i.get("stale") for i in tst] != [False, True]:
            failures.append(f"all ready: a claim 91 days old is not stale: {tst}")
        if out["axes"]["testing"].get("stale_count") != 0:
            failures.append("all ready: stale_count counts [STALE-90D] markers, and there are none")

    out = run_json("stale-detector in an axis", STALE_DETECTOR_IN_AXIS, failures)
    if out is not None:
        pk = out["axes"]["packaging"]
        if [i.get("state") for i in pk["items"]] != ["auto", "stale-detector"]:
            failures.append(f"stale-detector in an axis: packaging states {pk['items']}")
        if (pk.get("ticked"), pk.get("total"), pk.get("axis_ship_ready")) != (1, 2, False):
            failures.append(f"stale-detector in an axis: packaging {pk}")
        if out.get("ship_ready") is not False:
            failures.append("stale-detector in an axis: ship_ready is not False")

    out = run_json("stale-detector in Notes", STALE_DETECTOR_IN_NOTES, failures)
    if out is not None:
        if not all(out["axes"][a].get("axis_ship_ready") for a in AXES):
            failures.append("stale-detector in Notes: an axis changed; the marker is outside them")
        if out.get("ship_ready") is not False:
            failures.append("stale-detector in Notes: a marker anywhere in the file must block ship_ready")


def check_missing(failures: list) -> None:
    label = "missing MATURITY.md"
    code, out, err, md = run(None)
    if code != 2:
        failures.append(f"{label}: exited {code}, expected 2")
    if md not in out and md not in err:
        failures.append(f"{label}: the path {md} is not named\nstdout: {out}\nstderr: {err}")
    try:
        body = json.loads(out)
    except ValueError:
        failures.append(f"{label}: stdout is not JSON: {out!r}")
        return
    if body != {"error": "no-maturity-md", "path": md}:
        failures.append(f"{label}: stdout {body}, expected the no-maturity-md object")


def check_malformed(failures: list) -> None:
    label = "malformed"
    out = run_json(label, MALFORMED, failures)
    if out is None:
        return
    errs = out.get("errors") or []
    by_axis: dict = {}
    for e in errs:
        by_axis.setdefault(e.get("axis"), []).append(e)
    # One reported error per malformed axis: [x] without a prefix, a bare [N/A], a claim
    # date that is not a date, and the missing i18n section.
    for axis in ("security", "packaging", "ui_ux", "i18n"):
        if len(by_axis.get(axis, [])) != 1:
            failures.append(f"{label}: {axis} errors {by_axis.get(axis)}, expected exactly 1")
        if out["axes"].get(axis, {}).get("axis_ship_ready") is not False:
            failures.append(f"{label}: {axis} is ship-ready, but it was not readable")
        # A malformed line is reported, not classified into an item.
        if out["axes"].get(axis, {}).get("items"):
            failures.append(f"{label}: {axis} classified a malformed line: {out['axes'][axis]['items']}")
    for e in by_axis.get("security", []) + by_axis.get("packaging", []) + by_axis.get("ui_ux", []):
        if not isinstance(e.get("line"), int) or not e.get("error"):
            failures.append(f"{label}: error {e} lacks a line number or a reason")
    want_text = {"security": "[x] security audit clean", "packaging": "[N/A]",
                 "ui_ux": "[x] claim:2026-13-45"}
    for axis, text in want_text.items():
        if not any(text in (e.get("text") or "") for e in by_axis.get(axis, [])):
            failures.append(f"{label}: no {axis} error quoting {text!r}: {by_axis.get(axis)}")
    if set(by_axis) - {"security", "packaging", "ui_ux", "i18n"}:
        failures.append(f"{label}: errors on readable axes: {errs}")
    for axis in ("documentation", "testing"):
        if out["axes"][axis].get("axis_ship_ready") is not True:
            failures.append(f"{label}: well-formed {axis} lost its ship-readiness")
    if out.get("ship_ready") is not False:
        failures.append(f"{label}: ship_ready {out.get('ship_ready')!r}, expected False")


def check_yaml(failures: list) -> None:
    code, out, err, _ = run(ALL_READY, "--format", "yaml")
    if code != 0:
        failures.append(f"yaml: exited {code}\n{err}")
    elif "ship_ready: true" not in out or out.lstrip().startswith("{"):
        failures.append(f"yaml: not block YAML with ship_ready: true:\n{out[:400]}")


REFERENCE = HERE.parent / "references" / "maturity-axes.md"
DETECTORS = HERE.parent / "scripts" / "audit-detectors.py"
KEY_HEADING = "### How `get` recognises an item"
ANY_TICKED = "any ticked line"


def key_table(text: str) -> list:
    """The rows of maturity-axes.md's key table, as lists of cell texts."""
    start = text.find(KEY_HEADING)
    if start == -1:
        return []
    rows = []
    for line in text[start:].splitlines()[1:]:
        if line.startswith("#"):
            break
        if line.startswith("|") and not set(line) <= set("|-: "):
            rows.append([c.strip() for c in line.strip().strip("|").split("|")])
    return rows[1:]  # drop the header row


def minimums_case(failures: list, name: str, body: str, want_ready: bool,
                  axis: str, want_met: bool, want_missing=(), want_na=()) -> None:
    out = run_json(name, HEAD + body + NOTES, failures)
    if out is None:
        return
    ax = out["axes"].get(axis, {})
    got = (out.get("ship_ready"), ax.get("minimum_met"), ax.get("missing"),
           ax.get("na_not_accepted"))
    want = (want_ready, want_met, list(want_missing), list(want_na))
    if got != want:
        failures.append(f"{name}: (ship_ready, {axis}.minimum_met, missing, na_not_accepted) "
                        f"= {got}, expected {want}")
    else:
        print(f"ok   {name}")


# Every minimum met, each key named the way real files name it.
MEETS_ALL = """
## Documentation

- [x] auto:repo:README.md
- [x] auto:repo:LICENSE

## Security

- [x] auto:repo:sec-audit-report-20260526-2040.md

## Packaging

- [x] auto:repo:.claude-plugin/marketplace.json

## UI/UX

- [x] auto:repo:app/src/main/res/mipmap-anydpi-v26/ic_launcher.xml

## i18n

- [N/A] english-only-by-design

## Testing & CI

- [x] auto:repo:app/src/test
- [x] auto:repo:.github/workflows/ci.yml
"""


def check_minimums(failures: list) -> None:
    minimums_case(failures, "a file meeting every minimum is ship-ready", MEETS_ALL,
                  True, "documentation", True)
    minimums_case(failures, "missing LICENSE makes Documentation short",
                  MEETS_ALL.replace("- [x] auto:repo:LICENSE\n", ""),
                  False, "documentation", False, ["LICENSE"])
    minimums_case(failures, "an unaccepted N/A reason is short",
                  MEETS_ALL.replace("- [x] auto:repo:sec-audit-report-20260526-2040.md",
                                    "- [N/A] internal-only"),
                  False, "security", False, ["security-audit"], ["internal-only"])
    minimums_case(failures, "an accepted N/A reason meets the axis",
                  MEETS_ALL.replace("- [x] auto:repo:sec-audit-report-20260526-2040.md",
                                    "- [N/A] no-attack-surface"),
                  True, "security", True)
    # A word inside another word names nothing: "latest" is not "test".
    minimums_case(failures, "a key matches only as a whole word",
                  MEETS_ALL.replace("- [x] auto:repo:app/src/test", "- [x] claim:2026-10-01 latest build"),
                  False, "testing", False, ["test suite"])


def check_minimum_forms(failures: list) -> None:
    minimums_case(failures, "a bare auto:repo:LICENSE line meets the LICENSE minimum",
                  MEETS_ALL.replace("- [x] auto:repo:README.md\n- [x] auto:repo:LICENSE\n",
                                    "- [x] claim:2026-10-01 README at the root\n"
                                    "- [x] auto:repo:LICENSE\n"),
                  True, "documentation", True)
    minimums_case(failures, "the legacy sec-audit claim meets Security",
                  MEETS_ALL.replace("- [x] auto:repo:sec-audit-report-20260526-2040.md",
                                    "- [x] claim:2026-10-01 sec-audit clean (sec-audit-20260905-1313.md)"),
                  True, "security", True)
    minimums_case(failures, "ai-tool meets UI/UX",
                  MEETS_ALL.replace("- [x] auto:repo:app/src/main/res/mipmap-anydpi-v26/ic_launcher.xml",
                                    "- [N/A] ai-tool"),
                  True, "ui_ux", True)
    minimums_case(failures, "library-no-ui meets UI/UX, as its N/A guidance says",
                  MEETS_ALL.replace("- [x] auto:repo:app/src/main/res/mipmap-anydpi-v26/ic_launcher.xml",
                                    "- [N/A] library-no-ui"),
                  True, "ui_ux", True)


# Each evidence form audit-detectors.py writes, as (axis, key, files to create, file text).
DETECTOR_FORMS = [
    ("documentation", "README", {"README.md": ""}), ("documentation", "README", {"readme.rst": ""}),
    ("documentation", "README", {"ReadMe.md": ""}), ("documentation", "README", {"READMEs.md": ""}),
    ("documentation", "LICENSE", {"LICENSE": ""}), ("documentation", "LICENSE", {"LICENSE.txt": ""}),
    ("security", "security-audit", {"security-audit-report-20261201-1200.md": "FINDINGS"}),
    ("security", "security-audit", {"security-report-20261201-1200.md": "FINDINGS"}),
    ("security", "security-audit", {"app-security-report-20261201-1200.md": "FINDINGS"}),
    # A prefix the config names (invented; it names no real tool).
    ("security", "security-audit", {"acme-scan-20261201-1200.md": "FINDINGS"}),
    ("ui_ux", "icon", {"icon.png": ""}), ("ui_ux", "icon", {"app-icon.svg": ""}),
    ("ui_ux", "icon", {"app/src/main/res/mipmap-hdpi/ic_launcher.png": ""}),
    ("ui_ux", "icon", {"ext/icons/icon48.png": "", "ext/manifest.json": "{}"}),
    ("testing", "test suite", {"tests/a.py": ""}), ("testing", "test suite", {"test/a.py": ""}),
    ("testing", "test suite", {"spec/a.rb": ""}), ("testing", "test suite", {"src/test/a.kt": ""}),
    ("testing", "test suite", {"Cargo.toml": "[[test]]\n", "src/lib.rs": ""}),
    ("testing", "test suite", {"app/src/main/FooTest.kt": ""}),
    ("testing", "test suite", {"pkg/x_test.go": ""}), ("testing", "test suite", {"web/a.test.ts": ""}),
    ("testing", "test suite", {"lib/b_test.py": ""}),
    ("testing", "CI", {".github/workflows/release.yml": ""}),
    ("testing", "CI", {".gitlab-ci.yml": ""}), ("testing", "CI", {".circleci/config.yml": ""}),
]


def check_detector_forms(failures: list) -> None:
    """Every line `audit` writes names the key it was written for, so a file the audit
    filled is never read as short of a minimum."""
    name = "every detector evidence form names its key"
    saved = {k: os.environ.get(k) for k in ("STAGED_PLANNING_CONFIG", "XDG_CONFIG_HOME")}
    with tempfile.TemporaryDirectory() as tmp:
      try:
        os.environ.pop("STAGED_PLANNING_CONFIG", None)
        os.environ["XDG_CONFIG_HOME"] = str(Path(tmp) / "xdg")
        conf = Path(tmp) / "xdg" / "staged-planning" / "config.yaml"
        conf.parent.mkdir(parents=True)
        conf.write_text("security_report_prefixes: [acme-scan-]\n")
        load = lambda n, f: (lambda s: (s.loader.exec_module(m := importlib.util.module_from_spec(s)), m)[1])(
            importlib.util.spec_from_file_location(n, f))
        det, get = load("audit_detectors", DETECTORS), load("maturity_get_forms", SCRIPT)
        problems = []
        for i, (axis, key, files) in enumerate(DETECTOR_FORMS):
            root = Path(tmp) / f"p{i}"
            for rel, body in files.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(body.replace("FINDINGS", "**Findings:** 0 CRITICAL, 0 HIGH\n"))
            fired, _, errs = getattr(det, f"detect_{axis}")(root)
            ev = [f["evidence"] for f in fired if f["item"] == key]
            if not ev:
                problems.append(f"{files}: the detector fired no {key!r} ({fired}, {errs})")
                continue
            line = f"auto:repo:{ev[0]}"
            item = {"label": line, "state": "auto", "evidence": f"repo:{ev[0]}", "stale": False}
            met, missing, _ = get.minimum(axis, [item])
            if key in missing:
                problems.append(f"{line!r} does not name {key!r} "
                                f"(words {dict(get.MINIMUMS[axis][0])[key]})")
      finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    if problems:
        failures.append(f"{name}: " + "; ".join(problems))
    else:
        print(f"ok   {name} ({len(DETECTOR_FORMS)} forms)")


def check_key_table(failures: list) -> None:
    """Every minimum is keyed by a name the detectors emit, so `get` and `audit`
    agree on what an item is called."""
    name = "the reference's key table names a detector item for every minimum"
    emitted = set(re.findall(r'"item":\s*"([^"]+)"', DETECTORS.read_text(encoding="utf-8")))
    rows = key_table(REFERENCE.read_text(encoding="utf-8"))
    problems = []
    if not rows:
        problems.append(f"no table under {KEY_HEADING!r} in maturity-axes.md")
    axes_seen = set()
    for row in rows:
        if len(row) < 4:
            problems.append(f"row {row} has fewer than 4 cells")
            continue
        axes_seen.add(row[0].lower())
        keys = re.findall(r"`([^`]+)`", row[1])
        if row[1].lower() != ANY_TICKED and not keys:
            problems.append(f"row {row[0]}: key cell {row[1]!r} names no item")
        for k in keys:
            if k not in emitted:
                problems.append(f"row {row[0]}: key {k!r} is not an item audit-detectors.py emits")
    want = {"documentation", "security", "packaging", "ui/ux", "i18n", "testing"}
    if rows and axes_seen != want:
        problems.append(f"axes keyed {sorted(axes_seen)}, expected {sorted(want)}")
    # The script's constants mirror the table, so the two cannot drift apart.
    spec = importlib.util.spec_from_file_location("maturity_get", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    table = {}
    for row in rows:
        if len(row) < 4:
            continue
        axis = {"ui/ux": "ui_ux"}.get(row[0].lower(), row[0].lower())
        key = (re.findall(r"`([^`]+)`", row[1]) or [ANY_TICKED])[0]
        words = tuple(w.strip() for w in row[2].split(",") if w.strip() not in ("", "—"))
        reasons = tuple(w.strip() for w in row[3].split(",") if w.strip() not in ("", "—"))
        table.setdefault(axis, ([], set()))[0].append((key, words))
        table[axis][1].add(reasons)
    # Every row of an axis states the same reasons: the axis is met by any of them.
    script = {a: (list(keys), {tuple(reasons)}) for a, (keys, reasons) in
              getattr(mod, "MINIMUMS", {}).items()}
    if table != script:
        problems.append(f"maturity-get.py MINIMUMS {script} differ from the table {table}")
    if problems:
        failures.append(f"{name}: " + "; ".join(problems))
    else:
        print(f"ok   {name}")


def main() -> int:
    if not SCRIPT.exists():
        print(f"FAIL: script not found at {SCRIPT}", file=sys.stderr)
        return 2
    failures: list = []
    checks = [check_six_axes, check_ready_and_stale_detector, check_missing,
              check_malformed, check_yaml, check_key_table, check_minimums,
              check_minimum_forms, check_detector_forms]
    for check in checks:
        check(failures)
    if failures:
        print("FAILURES:")
        for f in failures:
            print(f"  - {f}")
        return 1
    print(f"OK — {len(checks)} checks passed (six axes, ready + stale-detector, "
          f"missing file, malformed, yaml, key table, minimums, minimum forms, "
          f"detector forms)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
