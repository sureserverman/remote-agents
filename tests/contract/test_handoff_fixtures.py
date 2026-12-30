"""The envelope reader against the shared fixtures in `planning/contracts/handoff/`.

Every valid body is read, typed as written, and every rejected one is refused. A rejected
fixture differs from a body the reader takes in the one field it names (`check.py` holds the
set to that), so a refusal here is for the reason it gives. The planning plugin's writer runs
the same files in `test-handoff-fixtures.py`, and `check.py --consumers` compares what the two
ran. One test runs the whole set, so that what it records is one run of all of it, whichever
worker it lands on.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from handoff_fixtures import FIXTURES

from remote_agents.adapters.workflow import handoff_envelopes as adapter
from remote_agents.adapters.workflow.handoff_envelopes import FileHandoffEnvelopes
from remote_agents.ports.handoff_envelopes import (
    DESTINATION_FAILURE_CODES,
    HandoffDestination,
    HandoffEnvelope,
    HandoffEvent,
    HandoffRequest,
)

NAMES = FIXTURES.load("names.json")


def _put(root: Path, name: str, raw: bytes) -> Path:
    directory = root / NAMES["folder"]
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / FIXTURES.file_name(name)
    path.write_bytes(raw)
    return path


def _read(root: Path, name: str, raw: bytes) -> HandoffEnvelope | HandoffRequest | None:
    """What the reader makes of `raw` under the fixture's file name, alone in the folder."""
    path = _put(root, name, raw)
    try:
        if path.name == NAMES["files"]["request"]:
            return FileHandoffEnvelopes().request_details(root)
        events = FileHandoffEnvelopes().events(root)
        assert len(events) <= 1, events
        return events[0] if events else None
    finally:
        path.unlink()


def _time(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _typed(body: dict) -> HandoffEnvelope | HandoffRequest:
    """The value the port promises for a valid body, field by field."""
    if "event" not in body:
        return HandoffRequest(
            managed_session_id=body["managed_session_id"],
            requested_at=_time(body["requested_at"]),
            version=body["version"],
            request_id=body.get("request_id"),
        )
    routed = "destination" in body
    return HandoffEnvelope(
        event=HandoffEvent(body["event"]),
        handoff_id=body["handoff_id"],
        managed_session_id=body["managed_session_id"],
        timestamp=_time(body["timestamp"]),
        plan=body["plan"],
        failure_code=body.get("failure_code"),
        version=body["version"],
        source_root=Path(body["source_root"]) if "source_root" in body else None,
        source_plan=body.get("source_plan"),
        predecessor_session_id=body.get("predecessor_session_id"),
        destination=HandoffDestination(
            **body["destination"] | {"root": Path(body["destination"]["root"])}
        )
        if routed
        else None,
        selection=tuple(body["selection"][k] for k in ("boundary", "subplan", "current_subplan"))
        if routed
        else None,
        ready_sha256=body.get("ready_sha256"),
        content_sha256=FIXTURES.hashlib.sha256(FIXTURES.canonical(body)).hexdigest()
        if routed
        else None,
        request_id=body.get("request_id"),
        requested_at=_time(body["requested_at"]) if "requested_at" in body else None,
    )


def test_the_reader_takes_every_valid_fixture_and_refuses_every_rejected_one(
    tmp_path: Path,
) -> None:
    assert FIXTURES.problems() == []
    root = tmp_path.resolve()
    plan = root / "work-plan.md"
    whole = FIXTURES.fixtures()
    ran, wrong = [], []

    for name in FIXTURES.names("valid") + FIXTURES.names("requests"):
        body = FIXTURES.fill(FIXTURES.load(name), root, plan)
        read = _read(root, name, FIXTURES.canonical(body))
        if read != _typed(body):
            wrong.append(f"{name}: read as {read}")
        ran.append(name)
    for name in FIXTURES.names("rejected"):
        fixture = FIXTURES.fill(FIXTURES.load(name), root, plan)
        if _read(root, name, FIXTURES.content(fixture)) is not None:
            wrong.append(f"{name}: read, though {fixture['reason']}")
        ran.append(name)
    if FIXTURES.load("failure-codes.json") != sorted(DESTINATION_FAILURE_CODES):
        wrong.append("failure-codes.json: the port's closed set is another one")
    ran.append("failure-codes.json")
    if _spelled() != {k: v for k, v in NAMES.items() if k not in ("files", "claim")}:
        wrong.append("names.json: the reader spells a name or the limit another way")
    ran.append("names.json")

    assert wrong == []
    FIXTURES.record("reader", {name: whole[name] for name in ran})


def _spelled() -> dict:
    """The reader's own names, in the shape of `names.json`. `files` is what `_put` wrote under
    for every fixture above; the claim is the writer's alone."""
    return {
        "protocol": adapter.PROTOCOL,
        "folder": f"{adapter.CLAUDE_DIRECTORY}/{adapter.HANDOFF_DIRECTORY}",
        "max_bytes": adapter.MAX_BYTES,
        "events": {k: v.value for k, v in adapter._EVENT_BY_SUFFIX.items()},
        "gitignore": {"name": adapter.GITIGNORE, "body": adapter.GITIGNORE_BODY.decode()},
    }


def test_the_request_this_side_writes_is_the_fixture(tmp_path: Path) -> None:
    """The one file that flows the other way: the plugin's test reads the same two bodies."""
    for name in FIXTURES.names("requests"):
        body = FIXTURES.load(name)
        assert FileHandoffEnvelopes().write_request(
            tmp_path,
            body["managed_session_id"],
            request_id=body.get("request_id"),
            requested_at=_time(body["requested_at"]),
        )
        written = (tmp_path / NAMES["folder"] / NAMES["files"]["request"]).read_bytes()
        assert FIXTURES.canonical(FIXTURES.json.loads(written)) == FIXTURES.canonical(body), name
