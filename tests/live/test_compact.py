"""Live: one press on Compact compacts the conversation the pane shows, and no other.

Opt-in only (`REMOTE_AGENTS_LIVE_ACCEPTANCE=1`). The installed OpenCode and Codex, each in the
throwaway home of its own message-route drill, against a stand-in model. The press is
`SessionService.compact` of the composed service. A second conversation runs in the same folder
all the while. Nothing here reaches a provider.

What the calls do beyond this is in `docs/acceptance-compact.md`. This file is also the drill
itself, for a run in a sandbox: `shared`, `private` or `codex`, then the file that receives the
facts.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
import threading
import time
from functools import partial
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.live_acceptance


@pytest.mark.parametrize("kind", ["shared", "private"])
def test_opencode_compacts_the_conversation_the_pane_shows(kind: str, tmp_path: Path) -> None:
    from opencode_shared import run_isolated

    from .test_opencode_message_route import unavailable

    if reason := unavailable():
        pytest.skip(reason)
    facts = run_isolated(Path(__file__).resolve(), kind, tmp_path, timeout=150)
    print(json.dumps(facts, indent=1))
    assert facts["while_it_works"] == {"answer": ["busy", None], "summaries": 0}
    assert facts["idle"] == {"answer": ["started", None], "drawn": True, "summaries": 1}
    # The model reads the summary in place of what was said, in this conversation alone.
    assert facts["the_model_read_next"] == {"summary": True, "MARKER_FIRST": False}
    assert facts["the_other_one_read_next"] == {"summary": False, "MARKER_OTHER": True}
    outcome, reason = facts["after_new"]["answer"]
    assert outcome == "unavailable" and reason
    assert facts["after_new"]["summaries"] == 1


def test_codex_compacts_the_conversation_the_pane_shows(tmp_path: Path) -> None:
    from .test_codex_message_route import run_drill

    facts = run_drill(Path(__file__).resolve(), tmp_path, "codex")
    assert facts["while_it_works"] == {"answer": ["busy", None], "answered": True, "compacted": 0}
    assert facts["idle"] == {"answer": ["started", None], "drawn": True, "compacted": 1}
    assert facts["it_goes_on"] is True
    outcome, reason = facts["after_new"]["answer"]
    assert outcome == "unavailable" and reason
    assert facts["after_new"]["compacted"] == 1
    # Once the pane has said what it shows now, the press goes there.
    assert facts["proven_again"] == {"answer": ["started", None], "compacted": 1, "the_old_one": 1}
    assert facts["the_other_one"] == {"loaded": 1, "compacted": 0}


# ------------------------------------------------------------------------- the drill


async def _press(backend: Any, session: Any) -> list[str | None]:
    result = await backend.sessions.compact(session)
    return [result.outcome.value, result.reason]


def _opencode_model(lab_model: type) -> type:
    """The lab's loopback model, but it answers with text alone, or with a summary if asked."""

    class Model(lab_model):
        asked: list[list[str]] = []
        """What each turn's request held, oldest message first."""
        summaries = 0
        titles = 0

        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's spelling
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            texts = [self._text(each) for each in request.get("messages", [])]
            last = texts[-1] if texts else ""
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            if last.startswith(("You MUST summarize", "Update the existing")):
                Model.summaries += 1
                time.sleep(2)
                heads = [line for line in last.splitlines() if line.strip().startswith("## ")]
                self._say("\n\n".join(f"{head.strip()}\n- KEPT" for head in heads))
            elif not request.get("tools"):
                # Two conversations of one name cannot be told apart by the pane's title.
                Model.titles += 1
                self._say(f"fixture title {Model.titles}")
            else:
                Model.asked.append(texts)
                if last.startswith("MARKER_SLOW"):
                    time.sleep(5)
                self._say(f"answer {last.split()[0]}")

        @staticmethod
        def _text(message: dict[str, Any]) -> str:
            content = message.get("content")
            if isinstance(content, str):
                return content
            return " ".join(part.get("text", "") for part in content or ())

        def _say(self, text: str) -> None:
            usage = {"prompt_tokens": 80, "completion_tokens": 7, "total_tokens": 87}
            for delta, reason in (({"role": "assistant", "content": text}, None), ({}, "stop")):
                choice = {"index": 0, "delta": delta, "finish_reason": reason}
                chunk = {"id": "c", "object": "chat.completion.chunk", "created": 1}
                chunk |= {"model": "drill", "choices": [choice]}
                chunk |= {"usage": usage} if reason else {}
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")

    return Model


async def _opencode(kind: str, root: Path) -> str:
    import opencode_shared
    from test_opencode_message_route import relayed
    from test_opencode_restart_pass_ownership import OPENCODE, _running, _wait_composer
    from test_opencode_shared_service import _soon

    from remote_agents.application.commands import LaunchCommand

    model = opencode_shared._Model = _opencode_model(opencode_shared._Model)
    async with relayed(kind, root) as up:
        backend, terminal = up.rig.backend, up.rig.terminal
        use, session = backend.sessions, up.launched.record.session_id

        async def shows(words: str, where: Any = session) -> bool:
            return words in await terminal.capture(where)

        async def idle(where: Any) -> bool:
            return await use.working(where) is False

        async def says(where: Any, text: str) -> None:
            mark = text.split()[0]
            await terminal.send_prompt(where, text)
            assert await _soon(partial(shows, f"answer {mark}", where)), f"{mark} has no answer"
            assert await _soon(partial(idle, where)), f"the turn of {mark} never ended"

        async def keys(*arguments: str) -> None:
            inventory = await terminal._gateway.inventory()
            (pane,) = (each.pane_id for each in inventory.managed if each.session_id == session)
            command = ("tmux", "-L", "remote-agents", "send-keys", "-t", pane, *arguments)
            subprocess.run(command, check=True, timeout=10)

        def read_next(mark: str, old: str) -> dict[str, bool]:
            (held,) = (each for each in model.asked if each[-1].startswith(mark))
            whole = "\n".join(held)
            return {"summary": "KEPT" in whole, old: old in whole}

        facts: dict[str, Any] = {}
        await says(session, "MARKER_FIRST hello " + "padding " * 900)
        beside = await use.launch(LaunchCommand(up.rig.project_id, OPENCODE, "beside", "beside"))
        other = beside.record.session_id
        await _running(up.rig, other)
        await _wait_composer(up.rig, other)
        await says(other, "MARKER_OTHER hello " + "padding " * 900)

        await terminal.send_prompt(session, "MARKER_SLOW hello")

        async def works() -> bool:
            return await use.working(session) is True

        assert await _soon(works), "the slow turn never ran"
        answer = await _press(backend, session)
        assert await _soon(partial(shows, "answer MARKER_SLOW")), "the slow turn was not finished"
        assert await _soon(partial(idle, session))
        await asyncio.sleep(1)
        facts["while_it_works"] = {"answer": answer, "summaries": model.summaries}

        answer = await _press(backend, session)
        drawn = bool(await _soon(partial(shows, "KEPT")))
        assert await _soon(partial(idle, session))
        facts["idle"] = {"answer": answer, "drawn": drawn, "summaries": model.summaries}
        await says(session, "MARKER_NEXT hello")
        await says(other, "MARKER_BESIDE hello")
        facts["the_model_read_next"] = read_next("MARKER_NEXT", "MARKER_FIRST")
        facts["the_other_one_read_next"] = read_next("MARKER_BESIDE", "MARKER_OTHER")

        await keys("-l", "/new")
        await asyncio.sleep(1)
        await keys("Enter")
        assert await _soon(partial(shows, "Ask anything")), "/new opened no empty conversation"
        await asyncio.sleep(1)
        answer = await _press(backend, session)
        await asyncio.sleep(3)
        facts["after_new"] = {"answer": answer, "summaries": model.summaries}
        return up.lab.receipt(facts)


async def _codex() -> str:
    import test_codex_message_route as rig
    from test_codex_present_conversation import _capture, _new_conversation, _open_pane, _prompt

    from remote_agents.composition import service
    from remote_agents.domain.models import ProfileId

    asks_the_pane = asyncio.Event()
    asks_the_pane.set()
    build = service.build_conversation_prover

    def held_back(*arguments: Any, **named: Any) -> Any:
        prover = build(*arguments, **named)
        run_once = prover.run_once

        async def once() -> None:
            if asks_the_pane.is_set():
                await run_once()

        prover.run_once = once
        return prover

    service.build_conversation_prover = held_back

    class Weighed(rig._Handler):
        """Says how much it read, as a model does: the pane shows no context without it."""

        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's spelling
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            self.read, self.rfile = len(raw) // 4, io.BytesIO(raw)
            super().do_POST()

        def _say(self, kind: str, **fields: Any) -> None:
            if "usage" in fields.get("response", {}):
                usage = {"input_tokens": self.read, "output_tokens": 1}
                usage["total_tokens"] = self.read + 1
                fields["response"] = fields["response"] | {"usage": usage}
            super()._say(kind, **fields)

    model = rig._Model()
    model.RequestHandlerClass = Weighed
    threading.Thread(target=model.serve_forever, daemon=True).start()
    facts: dict[str, Any] = {}
    try:
        async with rig._served(model) as up:
            session, pane, daemon = up.session, up.pane, up.daemon
            # The composed use case, reaching the private daemon in place of this host's.
            up.backend.sessions._compacts[ProfileId("codex")]._daemon = daemon

            async def shows(words: str, where: str = pane) -> bool:
                return words in _capture(where)

            async def rests(thread: str = up.thread) -> bool:
                return await daemon.running_turn(thread) is None

            async def compacted(thread: str) -> int:
                asked = {"threadId": thread, "limit": 50, "itemsView": "full"}
                async with daemon.connected(thread) as line:
                    turns = (await line.call("thread/turns/list", asked))["data"]
                items = [item["type"] for turn in turns for item in turn["items"]]
                assert items, "the conversation holds nothing"
                return items.count("contextCompaction")

            async def by_hands(thread: str) -> bool:
                """Codex keeps threads of its own loaded too."""
                asked = {"threadId": thread, "includeTurns": False}
                async with daemon.connected(thread) as line:
                    held = (await line.call("thread/read", asked))["thread"]
                return held["preview"].startswith("BY_HAND")

            async def says(text: str) -> None:
                await up.relay.submit(session, text)
                mark = text.split()[0]
                await rig._until(f"{mark} is answered", partial(shows, f"ANSWER {mark}"))
                await rig._until("the turn ends", rests)

            await says("MARK_FIRST hello " + "padding " * 1200)
            by_hand = await asyncio.to_thread(_open_pane, up.workspace, up.codex)
            await asyncio.to_thread(_prompt, by_hand, "BY_HAND hello")
            await rig._until("the other answers", partial(shows, "ANSWER BY_HAND", by_hand))
            await asyncio.sleep(5)  # the prover looks at the daemon again, and may ask the pane

            await up.relay.submit(session, "MARK_SLOW hello")
            await rig._until("the slow turn runs", partial(daemon.running_turn, up.thread))
            answer = await _press(up.backend, session)
            await rig._until("the slow turn ends", rests)
            await asyncio.sleep(1)
            facts["while_it_works"] = {
                "answer": answer,
                "answered": await shows("ANSWER MARK_SLOW"),
                "compacted": await compacted(up.thread),
            }

            answer = await _press(up.backend, session)
            drawn = bool(await rig._until("it says so", partial(shows, "Context compacted")))
            await rig._until("the compaction ends", rests)
            facts["idle"] = {
                "answer": answer,
                "drawn": drawn,
                "compacted": await compacted(up.thread),
            }
            await says("MARK_NEXT hello")
            facts["it_goes_on"] = True

            others = [each for each in await daemon.loaded_threads() if await by_hands(each)]
            asks_the_pane.clear()
            await asyncio.to_thread(_new_conversation, pane)
            answer = await _press(up.backend, session)
            await asyncio.sleep(3)
            facts["after_new"] = {"answer": answer, "compacted": await compacted(up.thread)}

            asks_the_pane.set()
            shown = up.backend.sessions._compacts[ProfileId("codex")]._present_conversation

            async def proven() -> str | None:
                thread = await shown(session)
                return thread if thread != up.thread else None

            fresh = await rig._until("the pane has said what it shows now", proven)
            await up.relay.submit(session, "MARK_FRESH hello")
            await rig._until("it is answered", partial(shows, "ANSWER MARK_FRESH"))
            await rig._until("the turn ends", partial(rests, fresh))
            answer = await _press(up.backend, session)
            await rig._until("it says so", partial(shows, "Context compacted"))
            await rig._until("the compaction ends", partial(rests, fresh))
            facts["proven_again"] = {
                "answer": answer,
                "compacted": await compacted(fresh),
                "the_old_one": await compacted(up.thread),
            }
            facts["the_other_one"] = {
                "loaded": len(others),
                "compacted": sum([await compacted(each) for each in others]),
            }
    finally:
        model.shutdown()
        model.server_close()
    return json.dumps(facts)


def _main(agent: str, receipt: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root), str(root / "tests" / "support"), str(root / "tests" / "live")]
    drill = _codex() if agent == "codex" else _opencode(agent, Path(os.environ["HOME"]))
    receipt.write_text(asyncio.run(drill), encoding="utf-8")


if __name__ == "__main__":
    _main(sys.argv[1], Path(sys.argv[2]))
