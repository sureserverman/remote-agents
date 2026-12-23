"""The stand-in model answers as the API Pi speaks, and Pi's throwaway folder points at it."""

from __future__ import annotations

import json
import stat
import time
import urllib.request

import pi_stand_in
import pytest
from pi_stand_in import (
    ANSWER,
    COMMAND,
    RUN_A_COMMAND,
    TAKE_YOUR_TIME,
    pi_agent_folder,
    stand_in_model,
)


def _ask(address: str, *messages: dict) -> list[dict]:
    """The chunks one streamed completion holds, and that it ends as the API says."""
    body = {"model": "stand-in", "stream": True, "messages": list(messages)}
    request = urllib.request.Request(
        f"{address}/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=20) as answer:
        assert answer.headers["Content-Type"] == "text/event-stream"
        lines = [line for line in answer.read().decode().split("\n\n") if line]
    assert lines.pop() == "data: [DONE]"
    return [json.loads(line.removeprefix("data: ")) for line in lines]


def _said(chunks: list[dict]) -> str:
    return "".join(chunk["choices"][0]["delta"].get("content") or "" for chunk in chunks)


def _ending(chunks: list[dict]) -> str:
    return chunks[-1]["choices"][0]["finish_reason"]


def _user(text: object) -> dict:
    return {"role": "user", "content": text}


def test_any_prompt_gets_the_plain_answer_and_a_token_count() -> None:
    with stand_in_model() as model:
        chunks = _ask(model.address, _user("hello"))
    assert (_said(chunks), _ending(chunks)) == (ANSWER, "stop")
    assert chunks[-1]["usage"]["total_tokens"] > 0
    assert model.prompts == ["hello"]


def test_a_prompt_in_parts_is_read_whole() -> None:
    with stand_in_model() as model:
        _ask(
            model.address, _user([{"type": "text", "text": "one"}, {"type": "text", "text": "two"}])
        )
    assert model.prompts == ["one two"]


def test_a_command_is_asked_for_once_and_then_answered() -> None:
    prompt = _user(RUN_A_COMMAND)
    with stand_in_model() as model:
        asked = _ask(model.address, prompt)
        (call,) = asked[0]["choices"][0]["delta"]["tool_calls"]
        result = {"role": "tool", "tool_call_id": call["id"], "content": "done"}
        answered = _ask(model.address, prompt, {"role": "assistant"}, result)
        again = _ask(model.address, prompt, {"role": "assistant"}, result, prompt)
    assert _ending(asked) == "tool_calls"
    assert call["function"]["name"] == "bash"
    assert json.loads(call["function"]["arguments"]) == {"command": COMMAND}
    assert (_said(answered), _ending(answered)) == (ANSWER, "stop")
    assert _ending(again) == "tool_calls", "an earlier turn's result answers no later prompt"


def test_the_slow_answer_streams_for_its_whole_time(monkeypatch) -> None:
    monkeypatch.setattr(pi_stand_in, "SLOW_SECONDS", 1.0)
    with stand_in_model() as model:
        began = time.monotonic()
        chunks = _ask(model.address, _user(TAKE_YOUR_TIME))
    assert time.monotonic() - began >= 1.0
    assert len(chunks) > 5 and _said(chunks).endswith(ANSWER)


def test_two_models_run_beside_each_other_and_end() -> None:
    with stand_in_model() as one, stand_in_model() as other:
        assert one.address != other.address
        _ask(one.address, _user("hello"))
        assert other.prompts == []
    with pytest.raises(OSError):
        _ask(one.address, _user("hello"))


def test_the_agent_folder_names_the_model_and_nothing_of_the_owners(tmp_path) -> None:
    address = "http://127.0.0.1:9/v1"
    environment = pi_agent_folder(tmp_path / "pi", address)
    folder = tmp_path / "pi"
    assert environment == {"PI_CODING_AGENT_DIR": str(folder), "PI_OFFLINE": "1"}
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert sorted(path.name for path in folder.iterdir()) == ["models.json", "settings.json"]
    (name, provider) = next(
        iter(json.loads((folder / "models.json").read_text())["providers"].items())
    )
    assert (provider["baseUrl"], provider["api"]) == (address, "openai-completions")
    settings = json.loads((folder / "settings.json").read_text())
    assert settings["defaultProvider"] == name
    assert settings["defaultModel"] == provider["models"][0]["id"]
