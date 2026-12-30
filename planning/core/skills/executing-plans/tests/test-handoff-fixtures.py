#!/usr/bin/env python3
"""The writer against the shared envelope fixtures in planning/contracts/handoff/.

The real CLI writes every event at every version in scratch repos, and each body must be
the fixture's, times aside. The writer must refuse exactly the rejected bodies that name it,
and its failure codes must be the listed ones. The fixtures it ran go to
.consumed-writer.json there, which `check.py --consumers` reads. The remote-agents reader
runs the same files in tests/contract/test_handoff_fixtures.py.

The fixtures are not shipped, so this suite runs from the repository only.
"""
import importlib.util
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve()
SCRIPTS = HERE.parents[1] / "scripts"
CONTRACT = HERE.parents[4] / "contracts" / "handoff"
sys.path.insert(0, str(SCRIPTS))
import handoff_v2
import plan_state


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


FIXTURES = _load("handoff_fixtures", CONTRACT / "check.py")
WIRE = _load("handoff_envelope", SCRIPTS / "handoff-envelope.py")
NAMES = FIXTURES.load("names.json")
RAN = set()

OPEN = ("# Project Plan: synthetic\n## Stage 1: Work\n### Task 1.1: Work\n- **Status:** [ ]\n"
        "### Stage 1 Gate\n- [ ] synthetic check\n")
DONE = OPEN.replace("[ ]", "[x]") + "**Completed:** 2026-01-01 — synthetic\n"


class Scratch:
    """A git repo with a plan, and the writer's CLI run in it."""

    def __init__(self, case, plan=OPEN):
        tmp = tempfile.TemporaryDirectory(prefix="handoff-fixtures-")
        case.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name))
        subprocess.run(["git", "-c", "init.templateDir=", "init", "-q", "-b", "feature",
                        str(self.root)], check=True)
        self.plan = self.root / "work-plan.md"
        self.plan.write_text(plan, encoding="utf-8")
        self.channel = self.root / NAMES["folder"]
        self.revision = 0

    def state(self, operation, payload):
        done = plan_state.execute(self.root, operation, payload, self.revision,
                                  f"fixture-{self.revision}")
        self.revision = done["revision"]

    def hold(self, handoff_id):
        """An owned run held for this handoff, as version 2 requires before `ready`."""
        self.state("init", {"plan": str(self.plan), "source": "Fixture owner",
                            "scope": "Synthetic fixture", "stage": 1, "task": "1.1"})
        self.blocker("handoff", handoff_id=handoff_id, reason="synthetic measurement")

    def blocker(self, disposition, **extra):
        self.state("set-blocker", dict(
            {"disposition": disposition, "prevented_operation": "synthetic work",
             "evidence": "synthetic", "dependency": "synthetic", "remaining_work": []}, **extra))

    def cli(self, command, *argv, session="session-one"):
        env = {k: v for k, v in os.environ.items() if not k.startswith("PLANNING_")}
        env["PLANNING_SUPERVISOR_ID_CMD"] = shlex.join(
            [sys.executable, "-c", f"print({session!r})"])
        env["PLANNING_HANDOFF_VERSIONS"] = "1,2"
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "handoff-envelope.py"), command,
             "--root", str(self.root), *argv],
            cwd=self.root, env=env, capture_output=True, text=True, timeout=60)

    def put(self, name, raw):
        self.channel.mkdir(parents=True, exist_ok=True)
        path = self.channel / FIXTURES.file_name(name)
        path.write_bytes(raw)
        return path


class Fixtures(unittest.TestCase):
    maxDiff = None

    def test_the_set_is_whole(self):
        self.assertEqual(FIXTURES.problems(), [])

    def wrote(self, scratch, name, command, *argv, ready=None):
        """Run the command as the fixture's session; its envelope must be the fixture."""
        expected = FIXTURES.fill(FIXTURES.load(name), scratch.root, scratch.plan)
        if ready is not None:       # the digest covers the time this run's ready was written
            expected["ready_sha256"] = FIXTURES.hashlib.sha256(
                FIXTURES.canonical(ready)).hexdigest()
        result = scratch.cli(command, *argv, session=expected["managed_session_id"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        path = scratch.channel / FIXTURES.file_name(name)
        self.assertTrue(path.is_file(), f"{name}: the writer did not write {path.name}")
        body = json.loads(path.read_text(encoding="utf-8"))
        self.assertRegex(body["timestamp"], r"\A\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\Z")
        self.assertEqual(dict(body, timestamp=expected["timestamp"]), expected, name)
        self.assertEqual(FIXTURES.canonical(dict(body, timestamp=expected["timestamp"])),
                         FIXTURES.canonical(expected), name)
        RAN.add(name)
        return body

    def ready(self, scratch, version):
        name = f"valid/ready-{version}.json"
        handoff_id = FIXTURES.load(name)["handoff_id"]
        same = ("--handoff-id", handoff_id, "--plan", str(scratch.plan))
        if version == 2:
            scratch.hold(handoff_id)
        block = scratch.cli("checkpoint", *same, "--next", "Task 1.1", "--reason", "synthetic")
        self.assertEqual(block.returncode, 0, block.stdout + block.stderr)
        following = ("--next", "Task 1.1") if version == 2 else ()
        return self.wrote(scratch, name, "ready", *same, *following), same

    def test_ready_and_accept_write_the_fixtures(self):
        for version in (1, 2):
            with self.subTest(version=version):
                scratch = Scratch(self)
                body, same = self.ready(scratch, version)
                if version == 2:
                    scratch.blocker("working")
                self.wrote(scratch, f"valid/accepted-{version}.json", "accept", *same,
                           ready=body if version == 2 else None)
                claim = NAMES["claim"].replace("{ID}", same[1])
                self.assertTrue((scratch.channel / claim).is_file(), claim)
                ignore = scratch.channel / NAMES["gitignore"]["name"]
                self.assertEqual(ignore.read_text(encoding="utf-8"), NAMES["gitignore"]["body"])

    def test_fail_writes_the_fixtures(self):
        first = FIXTURES.load("valid/failed-1.json")
        self.wrote(Scratch(self), "valid/failed-1.json", "fail",
                   "--handoff-id", first["handoff_id"], "--code", first["failure_code"])
        scratch = Scratch(self)
        body, same = self.ready(scratch, 2)
        second = FIXTURES.load("valid/failed-2.json")
        self.wrote(scratch, "valid/failed-2.json", "fail", *same,
                   "--code", second["failure_code"], ready=body)

    def test_finished_answers_the_request_with_the_fixture(self):
        scratch = Scratch(self, DONE)
        scratch.put("requests/request-2.json",
                    FIXTURES.canonical(FIXTURES.load("requests/request-2.json")))
        scratch.state("init", {"plan": str(scratch.plan), "source": "Fixture owner",
                               "scope": "Synthetic fixture"})
        scratch.state("finish", {"evidence": "synthetic close-out"})
        self.wrote(scratch, "valid/finished-2.json", "finished", "--plan", str(scratch.plan))

    def test_each_request_is_one_for_the_session_it_names(self):
        for name in FIXTURES.names("requests"):
            with self.subTest(name=name):
                scratch = Scratch(self)
                scratch.put(name, FIXTURES.canonical(FIXTURES.load(name)))
                self.assertEqual(scratch.cli("request-pending").returncode, 0)
                self.assertEqual(scratch.cli("request-pending", session="other").returncode, 1)
                RAN.add(name)

    def reads(self, scratch, name, raw):
        """Whether the writer takes this file: by its own command where one reads the kind,
        by the function every command reads through for an outcome."""
        path = scratch.put(name, raw)
        try:
            kind = path.name.split(".")[1]
            if path.name == NAMES["files"]["request"]:
                return scratch.cli("request-pending").returncode == 0
            if kind == "ready":
                result = scratch.cli("verify", "--handoff-id", path.name.split(".")[0],
                                     "--plan", str(scratch.root / "absent-plan.md"))
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                return result.stdout.strip() != "no-ready"
            return WIRE.read_handoff_file(str(scratch.root), path.name) is not None
        finally:
            path.unlink()

    def test_the_writer_refuses_exactly_the_bodies_that_name_it(self):
        scratch = Scratch(self)
        for name in FIXTURES.names("valid") + FIXTURES.names("requests"):
            with self.subTest(name=name):
                body = FIXTURES.fill(FIXTURES.load(name), scratch.root, scratch.plan)
                self.assertTrue(self.reads(scratch, name, FIXTURES.canonical(body)))
        for name in FIXTURES.names("rejected"):
            with self.subTest(name=name):
                fixture = FIXTURES.fill(FIXTURES.load(name), scratch.root, scratch.plan)
                read = self.reads(scratch, name, FIXTURES.content(fixture))
                self.assertEqual(not read, "writer" in fixture["refused_by"], fixture["reason"])
                RAN.add(name)

    def test_the_failure_codes_are_the_listed_ones(self):
        codes = set(WIRE.FAILURE_CODES) | set(handoff_v2.ERRORS)
        self.assertEqual(sorted(codes), FIXTURES.load("failure-codes.json"))
        # A version-2 outcome is read back by its own list of codes, so each is tried there too.
        scratch = Scratch(self)
        name = "valid/failed-2.json"
        body = FIXTURES.fill(FIXTURES.load(name), scratch.root, scratch.plan)
        for code in FIXTURES.load("failure-codes.json"):
            with self.subTest(code=code):
                raw = FIXTURES.canonical(dict(body, failure_code=code))
                self.assertTrue(self.reads(scratch, name, raw))
        RAN.add("failure-codes.json")

    def test_the_names_and_the_limit_are_the_listed_ones(self):
        self.assertEqual(WIRE.PROTOCOL, NAMES["protocol"])
        self.assertEqual(f"{WIRE.CLAUDE_DIR}/{WIRE.HANDOFF_DIR}", NAMES["folder"])
        self.assertEqual(WIRE.REQUEST, NAMES["files"]["request"])
        self.assertEqual(WIRE.MAX_READ_BYTES, NAMES["max_bytes"])
        self.assertEqual({suffix: event for event, suffix in WIRE.EVENTS.values()},
                         {k: v for k, v in NAMES["events"].items() if k != "finished"})
        RAN.add("names.json")


if __name__ == "__main__":
    FIXTURES.forget("writer")
    passed = unittest.main(exit=False).result.wasSuccessful()
    if passed:
        FIXTURES.record("writer", sorted(RAN))
    sys.exit(0 if passed else 1)
