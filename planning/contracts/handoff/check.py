#!/usr/bin/env python3
"""Check the handoff fixtures against themselves, or check that both sides ran them all.

    check.py               every event and version has a valid body, every rejected body
                           differs from a valid one in the one field it names, every rule
                           has a rejected body, no failure code is listed twice
    check.py --consumers   the writer's test and the reader's test each passed over the whole
                           set, with the fixtures and that side's code as they stand now

The tests of both sides import this file for `load`, `fill`, `forget` and `record`. It is not shipped.
README.md says what each folder holds. Stdlib only.
"""
import argparse
import copy
import hashlib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
_SKILL = "planning/core/skills/executing-plans"
#: Each side's code and its test. A record of a run holds only while these stay as they were.
SIDES = {
    "writer": [f"{_SKILL}/scripts/{n}.py" for n in
               ("handoff-envelope", "handoff_v2", "handoff_finished", "handoff_destination")]
    + [f"{_SKILL}/tests/test-handoff-fixtures.py"],
    "reader": ["src/remote_agents/adapters/workflow/handoff_envelopes.py",
               "src/remote_agents/ports/handoff_envelopes.py",
               "src/remote_agents/ports/session_identity.py",
               "tests/contract/test_handoff_fixtures.py"]}
VALID = {f"{event}-{version}" for event in ("ready", "accepted", "failed") for version in (1, 2)}
VALID.add("finished-2")
REQUESTS = {"request-1", "request-2"}
#: What references/handoff-protocol.md tells every reader to refuse: here both sides must.
PROTOCOL_RULES = {"protocol-id", "version-unknown", "version-type", "handoff-id-pattern",
                  "handoff-id-name", "session-id", "event-name", "not-json", "too-large"}
RULES = PROTOCOL_RULES | {
    "extra-key", "missing-key", "duplicate-key", "timestamp-format", "timestamp-date",
    "plan-relative", "plan-null", "plan-control", "plan-bidi", "failure-code",
    "source-root", "source-plan-relative", "source-plan-canonical", "destination-keys",
    "destination-plan", "locator", "branch-empty", "branch-bidi", "master-plan-relative",
    "destination-extra-key", "destination-root-relative", "selection", "selection-boundary",
    "selection-number", "predecessor-ready", "predecessor-outcome", "predecessor-id", "ready-sha256",
    "finished-version", "finished-outcome", "finished-request-id", "finished-before-request",
    "requested-at", "request-id"}
REJECTED_KEYS = {"rule", "reason", "base", "field", "refused_by"}
ID = re.compile(r"h-[0-9a-f]{20}")


def load(name):
    """The parsed fixture `name`, a path under this folder."""
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def names(folder):
    return sorted(f"{folder}/{p.name}" for p in (HERE / folder).glob("*.json"))


def fixtures():
    """Every fixture a side has to run, as {name: SHA256 of the file}."""
    listed = names("valid") + names("requests") + names("rejected")
    listed += [n for n in ("failure-codes.json", "names.json") if (HERE / n).is_file()]
    return {n: hashlib.sha256((HERE / n).read_bytes()).hexdigest() for n in listed}


def canonical(body):
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def fill(value, root, plan):
    """`value` with {ROOT}, {PLAN} and {READY_SHA256} replaced, at any depth. A path goes into
    a rejected fixture's `raw` text as JSON writes it."""
    if isinstance(value, dict):
        if "raw" in value:
            quoted = [json.dumps(str(p))[1:-1] for p in (root, plan)]
            return dict(value, raw=fill(value["raw"], *quoted))
        return {k: fill(v, root, plan) for k, v in value.items()}
    if isinstance(value, list):
        return [fill(v, root, plan) for v in value]
    if not isinstance(value, str):
        return value
    if value == "{READY_SHA256}":
        return hashlib.sha256(canonical(fill(load("valid/ready-2.json"), root, plan))).hexdigest()
    return value.replace("{ROOT}", str(root)).replace("{PLAN}", str(plan))


def content(rejected):
    """The bytes a filled rejected fixture puts in its file."""
    return (rejected["raw"] if "raw" in rejected else json.dumps(rejected["body"])).encode("utf-8")


def file_name(name, handoff_id=None):
    """The file a fixture is written to under the channel. A rejected one takes its base's."""
    if name.startswith("rejected/"):
        name = load(name)["base"]
    kind = Path(name).stem.rsplit("-", 1)[0]
    pattern = load("names.json")["files"][kind]
    return pattern.replace("{ID}", handoff_id or load(name).get("handoff_id", ""))


def sources(side):
    """The SHA256 of each file of `side`, None for one that is gone."""
    found = {n: REPO / n for n in SIDES[side]}
    return {n: hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
            for n, p in found.items()}


def _record_path(side):
    return HERE / f".consumed-{side}.json"


def forget(side):
    """Drop the last run's record: call it before the test runs, so a failure leaves none."""
    _record_path(side).unlink(missing_ok=True)


def record(side, ran):
    """Say that `side`'s test passed over these fixtures, a list of names, for --consumers."""
    whole = fixtures()
    body = {"fixtures": {n: whole[n] for n in ran}, "sources": sources(side)}
    _record_path(side).write_text(json.dumps(body, indent=1, sort_keys=True) + "\n",
                                  encoding="utf-8")


def _without(body, field):
    """`body` without the dotted `field`, so two bodies can be compared but for it."""
    body = copy.deepcopy(body)
    *parents, last = field.split(".")
    inner = body
    for key in parents:
        inner = inner[key]
    inner.pop(last, None)
    return body


def _rejected_problems(name, codes):
    fixture = load(name)
    missing = REJECTED_KEYS - set(fixture)
    if missing or ("body" in fixture) == ("raw" in fixture):
        return [f"{name}: needs {sorted(REJECTED_KEYS)} and one of body or raw"]
    found = []
    rule, base = fixture["rule"], fixture["base"]
    if not (isinstance(fixture["reason"], str) and fixture["reason"].strip()):
        found.append(f"{name}: names no reason")
    if rule not in RULES:
        found.append(f"{name}: unknown rule {rule!r}")
    if base not in names("valid") + names("requests"):
        return found + [f"{name}: base {base!r} is not a valid fixture"]
    if Path(name).stem != f"{Path(base).stem}-{rule}":
        found.append(f"{name}: should be named {Path(base).stem}-{rule}.json")
    refused_by = fixture["refused_by"]
    if refused_by not in (["reader"], ["reader", "writer"]):
        found.append(f"{name}: refused_by is the reader, or the reader and the writer")
    if rule in PROTOCOL_RULES and "writer" not in refused_by:
        found.append(f"{name}: the protocol has every reader refuse this one")
    original = load(base)
    if "raw" in fixture:
        try:
            same = json.loads(fixture["raw"]) == original
        except ValueError:
            same = rule == "not-json"
        if not same:
            found.append(f"{name}: the raw text says something else than {base}")
        return found
    body, field = fixture["body"], fixture["field"]
    if canonical(body) == canonical(original):   # `==` reads true as 1
        found.append(f"{name}: is the same as {base}")
    elif canonical(_without(body, field)) != canonical(_without(original, field)):
        found.append(f"{name}: differs from {base} in more than {field}")
    if rule == "failure-code" and body.get("failure_code") in codes:
        found.append(f"{name}: {body['failure_code']} is a listed code")
    return found


def problems():
    """Everything wrong with the set, one line each; empty when it is whole."""
    found = []
    for folder, wanted in (("valid", VALID), ("requests", REQUESTS)):
        have = {Path(n).stem for n in names(folder)}
        found += [f"{folder}/{n}.json is missing" for n in sorted(wanted - have)]
        found += [f"{folder}/{n}.json is not in the protocol" for n in sorted(have - wanted)]
    for name in ("failure-codes.json", "names.json"):
        if not (HERE / name).is_file():
            found.append(f"{name} is missing")
    rules = {load(n).get("rule") for n in names("rejected")}
    found += [f"no rejected body for the rule {r}" for r in sorted(RULES - rules)]
    if found:
        return found
    codes, spelled = load("failure-codes.json"), load("names.json")
    if len(codes) != len(set(codes)):
        found.append("failure-codes.json lists a code twice")
    if codes != sorted(codes):
        found.append("failure-codes.json is not sorted")
    for name in names("valid") + names("requests"):
        kind, version = Path(name).stem.rsplit("-", 1)
        body = load(name)
        if body["protocol"] != spelled["protocol"] or body["version"] != int(version):
            found.append(f"{name}: wrong protocol or version")
        if kind != "request" and body["event"] != spelled["events"][kind]:
            found.append(f"{name}: wrong event")
        if any(not ID.fullmatch(body[k]) for k in ("handoff_id", "request_id") if k in body):
            found.append(f"{name}: an id is not h- and 20 hex digits")
        if kind == "failed" and body["failure_code"] not in codes:
            found.append(f"{name}: its failure code is not listed")
    for name in names("rejected"):
        found += _rejected_problems(name, codes)
    return found


def consumer_problems():
    """What a side's test did not run, or ran before the fixture changed."""
    found, whole = [], fixtures()
    for side in SIDES:
        path = _record_path(side)
        if not path.is_file():
            found.append(f"the {side}'s test has not passed: {path.name} is missing")
            continue
        last = json.loads(path.read_text(encoding="utf-8"))
        ran = last["fixtures"]
        found += [f"{n} changed after the {side}'s test ran" for n, digest in
                  sources(side).items() if last["sources"].get(n) != digest]
        for name in sorted(set(whole) | set(ran)):
            if name not in ran:
                found.append(f"the {side}'s test did not run {name}")
            elif name not in whole:
                found.append(f"the {side}'s test ran {name}, which is gone")
            elif ran[name] != whole[name]:
                found.append(f"{name} changed after the {side}'s test ran it")
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--consumers", action="store_true",
                        help="check that both sides' tests ran every fixture")
    args = parser.parse_args(argv)
    found = problems() + (consumer_problems() if args.consumers else [])
    for line in found:
        print(line)
    if not found:
        print(f"{len(fixtures())} handoff fixtures"
              + (", all run by the writer's test and the reader's test" if args.consumers else " agree"))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
