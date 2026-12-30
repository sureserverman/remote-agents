"""Live: a file edit, wider permissions and a question of Codex's own, answered from outside.

Opt-in (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`). The installed Codex on its shared daemon in a private
home, with a stand-in model that calls the tools which make Codex ask: no login, no quota. Each
answer goes through the service's own `SessionService`, by the calls the bot makes or the
console's. The rig is `test_codex_message_route.py`'s.

A closed question is told by what comes after it: Codex runs the tool or does not, the model gets
its result, and the pane draws the next answer.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import sys
import threading
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(_ROOT), str(_ROOT / "tests" / "support"), str(_ROOT / "tests" / "live")]

from test_codex_message_route import (  # noqa: E402 - found beside this file
    _Handler,
    _Model,
    _served,
    _until,
    run_drill,
)

#: The model's tools for the last two are not offered in every mode, or are off, as Codex comes.
_TOOLS_ON = """[features]
request_permissions_tool = true
default_mode_request_user_input = true
"""


def test_each_kind_of_question_is_answered_through_the_service(tmp_path: Path) -> None:
    facts = run_drill(Path(__file__), tmp_path)

    allowed, denied = facts["an edit allowed"], facts["an edit denied"]
    replaces = "New file, replaces the one there (+1 -0): .git/"
    assert allowed["shown"] == f"{replaces}allowed.txt"
    assert denied["shown"] == f"{replaces}denied.txt"
    assert allowed["the_file"] == "one line\n" and denied["the_file"] == "it was here\n"
    for name in ("access allowed", "access denied"):
        words = facts[name]["shown"].splitlines()
        assert words[:2] == ["Reason: Need a folder", "Use the network"]
        assert words[2].startswith("OUTSIDE THE PROJECT - Write: ")
        assert words[-1].endswith("Allowed until this turn ends.")
    assert '"enabled":true' in facts["access allowed"]["the_model_got"]
    assert '"enabled":true' not in facts["access denied"]["the_model_got"]

    answered = json.loads(facts["a question answered"]["the_model_got"])["answers"]
    assert answered == {
        "colour": {"answers": ["Blue"]},
        "size": {"answers": ["None of the above", "user_note: in between"]},
    }
    assert facts["a question answered"]["shown"] == ["Which colour?", "Which size?"]
    assert json.loads(facts["a question dismissed"]["the_model_got"]) == {"answers": {}}

    late = facts["answered in the pane first"]
    assert late["said"] == "gone" and late["the_model_got"].count("Red") == 1
    for name, fact in facts.items():
        assert fact["taken"] is (name != "answered in the pane first"), name
        assert fact["the_pane_went_on"] and not fact["still_asks"], name


# --- run by the drill ------------------------------------------------------------------------

_QUESTIONS = [
    {
        "id": "colour",
        "header": "Colour",
        "question": "Which colour?",
        "options": [
            {"label": "Red", "description": "Warm"},
            {"label": "Blue", "description": "Cold"},
        ],
    },
    {
        "id": "size",
        "header": "Size",
        "question": "Which size?",
        "options": [
            {"label": "Small", "description": "Little"},
            {"label": "Large", "description": "Big"},
        ],
    },
]


def _edit(name: str) -> dict[str, Any]:
    patch = f"*** Begin Patch\n*** Add File: .git/{name}\n+one line\n*** End Patch\n"
    return _call("exec_command", cmd=f"apply_patch <<'EOF'\n{patch}EOF")


def _call(tool: str, namespace: str | None = None, **arguments: object) -> dict[str, Any]:
    call = {"type": "function_call", "name": tool, "arguments": json.dumps(arguments)}
    return call if namespace is None else call | {"namespace": namespace}


class _Asks(_Handler):
    """Answers a message in `calls` with that tool call, and the call's result as any message."""

    calls: dict[str, dict[str, Any]] = {}
    results: dict[str, str] = {}

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's spelling
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        items = json.loads(raw).get("input", [])
        last = max((n for n, item in enumerate(items) if item.get("role") == "user"), default=0)
        words = json.dumps(items[last]) if items else ""
        mark = next((each for each in self.calls if each in words), None)
        got = [str(item["output"]) for item in items[last + 1 :] if "output" in item]
        if mark is None or got:
            if mark is not None:
                self.results[mark] = got[-1]
            self.rfile = io.BytesIO(raw)
            super().do_POST()
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        call = {"id": "fc_1", "call_id": f"call_{mark}", "status": "completed"} | self.calls[mark]
        response = {"id": "resp_1", "object": "response", "created_at": 1, "model": "stand-in"}
        usage = {"input_tokens": 10, "output_tokens": 1, "total_tokens": 11}
        with contextlib.suppress(OSError):
            self._say("response.created", response=response | {"status": "in_progress"})
            self._say("response.output_item.done", output_index=0, item=call)
            done = response | {"status": "completed", "output": [call], "usage": usage}
            self._say("response.completed", response=done)


async def _drill(model: _Model) -> dict[str, Any]:
    from test_codex_present_conversation import _capture, _tmux

    from remote_agents.application.ask_answers import AskOutcome, shown_whole
    from remote_agents.ports.agent_control import PermissionAnswer

    facts: dict[str, Any] = {}
    async with _served(model, _TOOLS_ON) as service:
        sessions, session, pane = service.backend.sessions, service.session, service.pane
        outside = str(Path.home() / "elsewhere")

        async def asked(mark: str, call: dict[str, Any]) -> Any:
            _Asks.calls[mark] = call

            async def waits() -> Any:
                reading = await sessions.waiting_ask(session)
                return reading.pending or reading.question

            await service.relay.submit(session, f"{mark} hello")
            return await _until(f"{mark} is asked", waits)

        async def after(mark: str, shown: object, taken: bool, **more: object) -> dict[str, Any]:
            async def drawn() -> bool:
                return f"ANSWER {mark}" in _capture(pane)

            with contextlib.suppress(AssertionError):
                await _until("the turn goes on", drawn)
            left = await sessions.waiting_ask(session)
            title = _tmux("display-message", "-p", "-t", pane, "#{pane_title}").stdout
            return {
                "shown": shown,
                "taken": taken,
                "the_pane_went_on": await drawn(),
                "still_asks": bool(left.pending or left.question) or "Action Required" in title,
                "the_model_got": _Asks.results.get(mark, ""),
            } | more

        def access() -> dict[str, Any]:
            wanted = {"network": {"enabled": True}, "file_system": {"write": [outside]}}
            return _call(
                "request_permissions", "permissions", permissions=wanted, reason="Need a folder"
            )

        def questions() -> dict[str, Any]:
            return _call("request_user_input", "message_user", questions=_QUESTIONS)

        # The bot's calls for what is allowed, and the console's for what is denied.
        for kind, call in (("an edit", None), ("access", access())):
            for allow in (True, False):
                name = f"{kind} {'allowed' if allow else 'denied'}"
                mark = f"MARK_{name.replace(' ', '_').upper()}"
                file = "allowed.txt" if allow else "denied.txt"
                there = service.workspace / ".git" / file
                there.write_text("it was here\n", encoding="utf-8")
                ask = await asked(mark, call or _edit(file))
                shown = shown_whole(ask)
                if allow:
                    outcome = await sessions.answer_ask(session, ask, PermissionAnswer.ONCE)
                    taken = outcome is AskOutcome.ANSWERED
                else:
                    ask = await sessions.pending_permission(session)
                    taken = await sessions.answer_permission(
                        session, ask.request_id, PermissionAnswer.REJECT, expected=ask
                    )
                facts[name] = await after(mark, shown, taken)
                facts[name]["the_file"] = there.read_text(encoding="utf-8")

        form = await asked("MARK_ANSWERED", questions())
        said = {"colour": "Blue", "size": "in between"}
        taken = await sessions.answer_form(session, form.form_id, said, expected=form)
        shown = [field.description for field in form.fields]
        facts["a question answered"] = await after("MARK_ANSWERED", shown, taken)

        form = await asked("MARK_DISMISSED", questions())
        taken = await sessions.cancel_form(session, form.form_id, expected=form)
        facts["a question dismissed"] = await after("MARK_DISMISSED", None, taken)

        form = await asked("MARK_BY_HAND", questions())
        for key in ("1", "1", "Enter"):
            _tmux("send-keys", "-t", pane, key)
            await asyncio.sleep(0.5)

        async def closed() -> bool:
            return await sessions.pending_form(session) is None

        await _until("the pane's own answer closes it", closed)
        outcome = await sessions._asking.answer_form(session, form, said)
        taken = outcome is AskOutcome.ANSWERED
        facts["answered in the pane first"] = await after(
            "MARK_BY_HAND", None, taken, said=outcome.value
        )
    return facts


def _main() -> None:
    model = _Model()
    model.RequestHandlerClass = _Asks
    threading.Thread(target=model.serve_forever, daemon=True).start()
    try:
        facts = asyncio.run(asyncio.wait_for(_drill(model), 270))
    finally:
        model.shutdown()
        model.server_close()
    Path(sys.argv[-1]).write_text(json.dumps(facts), encoding="utf-8")


if __name__ == "__main__":
    _main()
