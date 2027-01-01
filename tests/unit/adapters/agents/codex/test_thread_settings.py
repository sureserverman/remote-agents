"""Codex's preset table, and the descriptor that publishes it (Task 1.2)."""

from __future__ import annotations

from types import MappingProxyType

import pytest

from remote_agents.adapters.agents.codex.thread_settings import (
    CODEX_THREAD_SETTINGS,
    CodexThreadPermissions,
)
from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.domain.profiles import PermissionPreset

#: The exact params each preset sends. Pinned in full: this is a security policy, and the
#: approve-for-me row is the Codex CLI's own expansion of its flag (codex-rs/cli/src/main.rs).
#: The sandbox goes by its name, as Codex's own pane sends it: after a `sandboxPolicy` the pane
#: refuses `/fork` and `/side` (BL-223, `docs/acceptance-codex-message-route.md`).
EXPECTED = {
    PermissionPreset.APPROVE_FOR_ME: {
        "approvalPolicy": "on-request",
        "approvalsReviewer": "auto_review",
        "permissions": ":workspace",
    },
    PermissionPreset.ASK: {
        "approvalPolicy": "on-request",
        "approvalsReviewer": "user",
        "permissions": ":workspace",
    },
    PermissionPreset.FULL_ACCESS: {
        "approvalPolicy": "never",
        "permissions": ":danger-full-access",
    },
}


def _plain(value):
    if isinstance(value, MappingProxyType | dict):
        return {key: _plain(item) for key, item in value.items()}
    return value


def test_the_table_sets_exactly_the_pinned_params_per_preset() -> None:
    assert {preset: _plain(params) for preset, params in CODEX_THREAD_SETTINGS.items()} == EXPECTED


def test_the_table_has_no_row_for_the_provider_default() -> None:
    assert PermissionPreset.PROVIDER_DEFAULT not in CODEX_THREAD_SETTINGS


def test_the_table_cannot_be_edited_at_runtime() -> None:
    with pytest.raises(TypeError):
        CODEX_THREAD_SETTINGS[PermissionPreset.ASK] = {}  # type: ignore[index]
    with pytest.raises(TypeError):
        CODEX_THREAD_SETTINGS[PermissionPreset.ASK]["approvalPolicy"] = "never"  # type: ignore[index]


def test_the_table_is_published_only_by_the_codex_descriptor() -> None:
    declared = {
        str(descriptor.profile_id): descriptor.thread_permissions
        for descriptor in provider_descriptors()
    }
    assert isinstance(declared.pop("codex"), CodexThreadPermissions)
    assert set(declared.values()) == {None}


# --- The daemon client (Task 1.3) -------------------------------------------------------------
#
# Against `codex_daemon`: a real WebSocket server on a real unix socket.

import asyncio  # noqa: E402
import json  # noqa: E402
import struct  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

from codex_daemon import (  # noqa: E402
    THREAD,
    FakeDaemon,
    FakeRunner,
    _client,
    _cooperative,
    _frame,
    _version,
)

from remote_agents.adapters.agents.codex.remote_control import CommandResult  # noqa: E402
from remote_agents.ports.thread_permissions import ThreadPermissionsError  # noqa: E402

POISON = "/home/operator/.codex/auth.json token=sk-abcdef0123456789"


async def test_apply_initializes_with_experimental_api_then_updates_the_thread() -> None:
    async with FakeDaemon(_cooperative) as daemon:
        client, runner = _client(daemon.path)
        await client.apply(THREAD, PermissionPreset.APPROVE_FOR_ME)
        await asyncio.wait_for(daemon.closed.wait(), 2)
    assert runner.calls == [("codex", "app-server", "daemon", "version")]
    methods = [message["method"] for message in daemon.received]
    assert methods == ["initialize", "initialized", "thread/settings/update"]
    assert daemon.received[0]["params"]["capabilities"] == {"experimentalApi": True}
    assert daemon.received[2]["params"] == {
        "threadId": THREAD,
        **EXPECTED[PermissionPreset.APPROVE_FOR_ME],
    }
    assert daemon.unmasked is False


@pytest.mark.parametrize("preset", [PermissionPreset.ASK, PermissionPreset.FULL_ACCESS])
async def test_apply_sends_each_presets_pinned_params(preset) -> None:
    async with FakeDaemon(_cooperative) as daemon:
        client, _ = _client(daemon.path)
        await client.apply(THREAD, preset)
    assert daemon.received[-1]["params"] == {"threadId": THREAD, **EXPECTED[preset]}


async def test_a_long_frame_from_the_client_uses_the_16_bit_length() -> None:
    long_thread = "t" * 200
    async with FakeDaemon(_cooperative) as daemon:
        client, _ = _client(daemon.path)
        await client.apply(long_thread, PermissionPreset.ASK)
    assert daemon.received[-1]["params"]["threadId"] == long_thread


async def test_the_provider_default_makes_no_call_and_no_connection() -> None:
    async with FakeDaemon(_cooperative) as daemon:
        client, runner = _client(daemon.path)
        await client.apply(THREAD, PermissionPreset.PROVIDER_DEFAULT)
    assert runner.calls == [] and daemon.connections == 0


async def test_apply_model_sends_model_and_effort_once() -> None:
    async with FakeDaemon(_cooperative) as daemon:
        client, _ = _client(daemon.path)
        await client.apply_model(THREAD, "second-model", "high")
    assert daemon.received[-1]["method"] == "thread/settings/update"
    assert daemon.received[-1]["params"] == {
        "threadId": THREAD,
        "model": "second-model",
        "effort": "high",
    }


async def test_apply_model_without_an_effort_sends_only_the_model() -> None:
    async with FakeDaemon(_cooperative) as daemon:
        client, _ = _client(daemon.path)
        await client.apply_model(THREAD, "second-model")
    assert daemon.received[-1]["params"] == {"threadId": THREAD, "model": "second-model"}


async def test_no_daemon_running_is_named_and_starts_nothing() -> None:
    runner = FakeRunner(
        CommandResult(1, "", "Error: connect app-server-control.sock: No such file or directory")
    )
    with pytest.raises(ThreadPermissionsError) as raised:
        await CodexThreadPermissions(runner=runner).apply(THREAD, PermissionPreset.ASK)
    assert raised.value.reason == "no Codex daemon"
    assert runner.calls == [("codex", "app-server", "daemon", "version")]


async def test_an_unreadable_version_reading_never_echoes_it() -> None:
    runner = FakeRunner(CommandResult(0, POISON, POISON))
    with pytest.raises(ThreadPermissionsError) as raised:
        await CodexThreadPermissions(runner=runner).apply(THREAD, PermissionPreset.ASK)
    assert "sk-abcdef" not in raised.value.reason and "auth.json" not in raised.value.reason
    assert "sk-abcdef" not in repr(raised.value)


async def test_an_unloaded_thread_is_named_by_the_callers_own_id() -> None:
    def refuse(message):
        if message.get("method") == "thread/settings/update":
            error = {"code": -32600, "message": f"thread not found: {THREAD}"}
            return ({"id": message["id"], "error": error},)
        return _cooperative(message)

    async with FakeDaemon(refuse) as daemon:
        client, _ = _client(daemon.path)
        with pytest.raises(ThreadPermissionsError) as raised:
            await client.apply(THREAD, PermissionPreset.ASK)
    assert THREAD in raised.value.reason and "not loaded" in raised.value.reason
    # Said as a fact the caller can act on: the thread may simply not be loaded yet.
    assert raised.value.not_loaded is True


async def test_only_a_missing_thread_is_marked_not_loaded() -> None:
    """Every other refusal, and every transport failure, is a failure: waiting does not fix a
    method this Codex lacks, a refused parameter or a daemon that is not there."""

    def refuse(message):
        if message.get("method") == "thread/settings/update":
            error = {"code": -32602, "message": "invalid params: unknown field"}
            return ({"id": message["id"], "error": error},)
        return _cooperative(message)

    async with FakeDaemon(refuse) as daemon:
        client, _ = _client(daemon.path)
        with pytest.raises(ThreadPermissionsError) as raised:
            await client.apply(THREAD, PermissionPreset.ASK)
    assert raised.value.not_loaded is False

    gone = CodexThreadPermissions(runner=FakeRunner(CommandResult(1, "", "")), timeout=1.0)
    with pytest.raises(ThreadPermissionsError) as raised:
        await gone.apply(THREAD, PermissionPreset.ASK)
    assert raised.value.not_loaded is False
    assert ThreadPermissionsError("timed out").not_loaded is False


async def test_an_unknown_method_says_this_codex_does_not_offer_it_and_echoes_nothing() -> None:
    def refuse(message):
        if message.get("method") == "thread/settings/update":
            text = "Invalid request: unknown variant `thread/settings/update`, " + POISON * 100
            return ({"id": message["id"], "error": {"code": -32600, "message": text}},)
        return _cooperative(message)

    async with FakeDaemon(refuse) as daemon:
        client, _ = _client(daemon.path)
        with pytest.raises(ThreadPermissionsError) as raised:
            await client.apply(THREAD, PermissionPreset.ASK)
    reason = raised.value.reason
    assert "does not offer" in reason and len(reason) <= 160
    assert "sk-abcdef" not in reason and "auth.json" not in reason


async def test_any_other_refusal_carries_only_its_code() -> None:
    def refuse(message):
        if message.get("method") == "thread/settings/update":
            return ({"id": message["id"], "error": {"code": -32602, "message": POISON}},)
        return _cooperative(message)

    async with FakeDaemon(refuse) as daemon:
        client, _ = _client(daemon.path)
        with pytest.raises(ThreadPermissionsError) as raised:
            await client.apply(THREAD, PermissionPreset.ASK)
    assert "-32602" in raised.value.reason and "sk-abcdef" not in raised.value.reason


async def test_a_daemon_that_never_answers_times_out_within_the_bound_and_is_hung_up_on() -> None:
    async with FakeDaemon(lambda message: ()) as daemon:
        client, _ = _client(daemon.path, timeout=0.5)
        started = time.monotonic()
        with pytest.raises(ThreadPermissionsError) as raised:
            await client.apply(THREAD, PermissionPreset.ASK)
        assert time.monotonic() - started < 2.0
        await asyncio.wait_for(daemon.closed.wait(), 2)
    assert raised.value.reason == "timed out"


async def test_a_daemon_that_hangs_up_is_named() -> None:
    async with FakeDaemon(lambda message: ("close",)) as daemon:
        client, _ = _client(daemon.path)
        with pytest.raises(ThreadPermissionsError) as raised:
            await client.apply(THREAD, PermissionPreset.ASK)
    assert raised.value.reason == "the Codex daemon closed the connection"


async def test_a_socket_that_is_gone_is_named() -> None:
    client, _ = _client(Path("/tmp/ra-ws-missing/s.sock"))
    with pytest.raises(ThreadPermissionsError) as raised:
        await client.apply(THREAD, PermissionPreset.ASK)
    assert raised.value.reason == "no Codex daemon"


def _hook(key: str, status: str) -> dict[str, object]:
    digest = "sha256:" + "a" * 64
    return {"key": key, "trustStatus": status, "enabled": True, "currentHash": digest}


@pytest.mark.parametrize(
    ("statuses", "waiting"),
    [(("untrusted", "modified", "trusted"), 2), (("trusted",), 0), ((), 0)],
)
async def test_the_hooks_a_session_would_ask_about_are_counted(statuses, waiting) -> None:
    folder = Path("/workspace")
    hooks = [_hook(f"h{at}", status) for at, status in enumerate(statuses)]

    def answer(message):
        if message.get("method") != "hooks/list":
            return _cooperative(message)
        entry = {"cwd": str(folder), "errors": [], "warnings": [], "hooks": hooks}
        return ({"id": message["id"], "result": {"data": [entry]}},)

    async with FakeDaemon(answer) as daemon:
        client, _ = _client(daemon.path)
        assert await client.hooks_waiting(folder) == waiting
    assert daemon.received[-1]["params"] == {"cwds": [str(folder)]}


async def test_a_daemon_that_does_not_say_which_hooks_wait_is_no_count() -> None:
    def refuse(message):
        if message.get("method") != "hooks/list":
            return _cooperative(message)
        return ({"id": message["id"], "error": {"code": -32600, "message": POISON}},)

    def silent(message):
        return () if message.get("method") == "hooks/list" else _cooperative(message)

    for answer in (refuse, silent):
        async with FakeDaemon(answer) as daemon:
            client, _ = _client(daemon.path, timeout=0.3)
            assert await client.hooks_waiting(Path("/workspace")) is None
    none = CodexThreadPermissions(runner=FakeRunner(CommandResult(1, "", "")), timeout=1.0)
    assert await none.hooks_waiting(Path("/workspace")) is None


async def test_a_probe_the_caller_gave_up_on_leaves_no_child(tmp_path) -> None:
    from remote_agents.adapters.agents.codex.remote_control import AsyncCommandRunner

    pid = tmp_path / "pid"
    script = f"echo $$ > {pid}; exec sleep 30"
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.5):
            await AsyncCommandRunner().run(("sh", "-c", script), timeout=30)
    assert not Path(f"/proc/{pid.read_text().strip()}").exists()


def test_the_client_adds_no_dependency() -> None:
    pyproject = (Path(__file__).parents[5] / "pyproject.toml").read_text()
    for library in ("websocket", "aiohttp", "wsproto"):
        assert library not in pyproject


# --- Framing and reply rules the client claims (Stage 1 remediation round 1) -----------------


def _on_update(*replies):
    """Answer `initialize` normally, and the settings update with `replies`."""

    def answer(message):
        if message.get("method") == "thread/settings/update":
            if len(replies) == 1 and callable(replies[0]):
                return replies[0](message["id"])
            return replies
        return _cooperative(message)

    return answer


async def _apply_against(daemon_answer, *, timeout: float = 5.0, **daemon) -> FakeDaemon:
    async with FakeDaemon(daemon_answer, **daemon) as fake:
        client, _ = _client(fake.path, timeout=timeout)
        await client.apply(THREAD, PermissionPreset.ASK)
    return fake


async def _refused(daemon_answer, *, timeout: float = 5.0, **daemon) -> str:
    with pytest.raises(ThreadPermissionsError) as raised:
        await _apply_against(daemon_answer, timeout=timeout, **daemon)
    return raised.value.reason


async def test_a_wrong_websocket_accept_is_refused() -> None:
    reason = await _refused(_cooperative, accept=b"bm90LXRoZS1yaWdodC1hY2NlcHQ=")
    assert reason == "the Codex daemon socket did not speak WebSocket"


async def test_a_reply_that_is_not_101_is_refused() -> None:
    reason = await _refused(_cooperative, status=b"200")
    assert reason == "the Codex daemon socket did not speak WebSocket"


async def test_a_ping_is_answered_with_a_pong_and_the_reply_still_counts() -> None:
    def answer(message):
        if message.get("method") == "thread/settings/update":
            return (_frame(b"hi", opcode=9), {"id": message["id"], "result": {}})
        return _cooperative(message)

    fake = await _apply_against(answer)
    assert 0xA in fake.opcodes


async def test_a_reply_split_into_fragments_with_a_ping_between_is_reassembled() -> None:
    def answer(message):
        if message.get("method") != "thread/settings/update":
            return _cooperative(message)
        body = json.dumps({"id": message["id"], "result": {"padding": "y" * 300}}).encode()
        half = len(body) // 2
        first = bytes([0x01, 126]) + struct.pack(">H", half) + body[:half]
        last = bytes([0x80, 126]) + struct.pack(">H", len(body) - half) + body[half:]
        return (first, _frame(b"", opcode=9), last)

    fake = await _apply_against(answer)
    assert 0xA in fake.opcodes


async def test_an_oversized_declared_length_is_refused_before_anything_is_read() -> None:
    started = time.monotonic()
    reason = await _refused(_on_update(bytes([0x81, 127]) + struct.pack(">Q", 1 << 40)))
    assert reason == "the Codex daemon closed the connection"
    assert time.monotonic() - started < 2.0


async def test_a_binary_frame_is_refused() -> None:
    assert await _refused(_on_update(_frame(b"{}", opcode=2))) == (
        "the Codex daemon closed the connection"
    )


async def test_a_client_payload_past_65535_bytes_uses_the_64_bit_length() -> None:
    huge = "t" * 70_000
    async with FakeDaemon(_cooperative) as daemon:
        client, _ = _client(daemon.path)
        await client.apply(huge, PermissionPreset.ASK)
    assert daemon.received[-1]["params"]["threadId"] == huge


async def test_a_daemon_request_reusing_the_id_is_not_taken_for_success() -> None:
    def replies(request_id):
        request = {"id": request_id, "method": "item/approval/request", "params": {}}
        error = {"code": -32600, "message": "refused"}
        return (request, {"id": request_id, "error": error})

    reason = await _refused(_on_update(replies))
    assert (
        reason == f"the Codex daemon refused thread/settings/update for thread {THREAD} "
        "(error -32600): Codex said “refused”"
    )


async def test_a_boolean_id_is_not_taken_for_a_reply() -> None:
    """`True == 1` in Python, so a `true` id must not answer request 1 (`initialize`)."""

    def answer(message):
        if message.get("method") == "initialize":
            refusal = {"id": True, "error": {"code": 1, "message": "x"}}
            return (refusal, {"id": message["id"], "result": {}})
        return _cooperative(message)

    await _apply_against(answer)  # succeeds: the `true` id was not taken for the reply


async def test_a_reply_holding_both_result_and_error_is_unexpected() -> None:
    def replies(request_id):
        return ({"id": request_id, "result": {}, "error": {"code": 1, "message": "x"}},)

    assert await _refused(_on_update(replies)) == "unexpected reply from the Codex daemon"


async def test_a_reply_with_neither_result_nor_error_is_unexpected() -> None:
    reason = await _refused(_on_update(lambda request_id: ({"id": request_id},)))
    assert reason == "unexpected reply from the Codex daemon"


async def test_a_reply_nested_past_the_parser_is_contained() -> None:
    nested = _frame(b"[" * 200_000 + b"]" * 200_000)
    assert await _refused(_on_update(nested)) == "unexpected reply from the Codex daemon"


async def test_a_refused_parameter_names_the_thread_and_never_a_secret() -> None:
    error = {"code": -32602, "message": POISON}
    reason = await _refused(_on_update(lambda request_id: ({"id": request_id, "error": error},)))
    assert THREAD in reason and "-32602" in reason
    assert "sk-abcdef" not in reason and "auth.json" not in reason and "/home" not in reason


async def test_a_refusal_carries_a_cleaned_excerpt_of_what_codex_said() -> None:
    """Owner, 2026-11-12 (OD-9): "Show a cleaned excerpt"."""
    said = (
        "Invalid params: unknown field `approvalsReviewr` in thread/settings/update "
        "(see /home/operator/.codex/config.toml)\nsecond line"
    )
    error = {"code": -32602, "message": said}
    reason = await _refused(_on_update(lambda request_id: ({"id": request_id, "error": error},)))
    assert "Codex said “Invalid params: unknown field `approvalsReviewr`" in reason
    for secret in ("/home", "config.toml", "operator", "second line"):
        assert secret not in reason


#: What the reviewers and the demo evaluator got past earlier cleaners (2026-11-12), and the
#: piece of each that must not come back out.
LEAKS = {
    "zero-width split token": ("bad AAAAAAAAAA\u200bAAAAAAAAAA value", "AAAAAAAAAA"),
    "zero-width split keyword": ("bad tok\u200ben=abc value", "abc"),
    "token next to non-ASCII": ("bad AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAé value", "AAAAAAAAAA"),
    "19 capitals": ("bad ABCDEFGHIJKLMNOPQRS value", "ABCDEFGHIJ"),
    "letters-only camel token": ("bad aBcDeFgHiJkLmN value", "aBcDeF"),
    "base64": ("bad abcdefghij+klmnopqrst/uvwxyz0123== value", "abcdefghij"),
    "compound key": ("bad access_token=abc value", "abc"),
    "environment key": ("OPENAI_API_KEY=abc", "abc"),
    "authorization header": ("Invalid params: Authorization: Basic dXNlcjpwYXNz", "dXNlcjpwYXNz"),
    "json key": ('bad "token":"abc123"', "abc123"),
    "quoted value": ('password = "hunter2 correct horse"', "correct horse"),
    "bare credential word": ("invalid token abc123", "abc123"),
    "session token": ("Invalid params: session token sk-live-SECRET123", "SECRET123"),
    "secret word": ("Invalid params: secret hunter2hunter2 used", "hunter2"),
    "pairing code": ("code 4F7K-92QX expired", "4F7K"),
    "six digits": ("enter 482913 on your phone", "482913"),
    "relative path": ("bad src/remote_agents/secrets/id_rsa here", "id_rsa"),
    "home path": ("see ~alice/.ssh/id_rsa", "alice"),
    "windows path": ("at C:\\Users\\alice\\proj ok", "alice"),
    "path with a space": ("/Users/jo smith/proj/x", "smith"),
    "mac path with a space": ("/Users/owner/Library/Application Support/codex/x.db", "x.db"),
    "fullwidth keyword": ("ｔｏｋｅｎ=abc", "abc"),
    "cyrillic keyword": ("tоken=abc", "abc"),
    "ansi codes": ("\x1b[31m red\x1b[0m", "[31m"),
    "url credentials": ("https://user:pass@host/x", "user:pass"),
    "jwt": ("got eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2ln", "eyJ"),
    "hex key": ("bad 0123456789abcdef0123456789abcdef0123 value", "0123456789"),
    "long line": ("x" * 1000, "x" * 30),
    "non-ASCII digits": ("enter \u0664\u0668\u0662\u0669\u0661 now", "\u0664\u0668"),
    "fullwidth keyword, spaced value": ("ｔｏｋｅｎ hunterpass", "hunterpass"),
    "passphrase": ("the passphrase is correct horse battery", "horse"),
    "hyphenated passphrase": ("correct-horse-battery-staple", "horse"),
    "six digits in two numbers": ("expected 482 913 here", "913"),
    "pin in two numbers": ("pin 1234 5678", "5678"),
    "card in three numbers": ("card 12345 67890 11111", "67890"),
    "lowercase pairing code": ("expected abcd-efgh got wxyz-qrst", "efgh"),
    "spelled-out letters": ("a b c d e f g h", "c d"),
    "acronym pairs": ("got ABCD EFGH", "EFGH"),
    "mnemonic": ("mnemonic abandon ability able about", "abandon"),
    "otp": ("otp 123 456", "456"),
    "split keyword": ("tok en: hunter two", "hunter"),
    "split password": ("pa ss word is hunter two", "hunter"),
    "backticked home path": ("refused for `home/alice/work`", "alice"),
    "backticked host": ("host `alice.example.com` refused", "alice"),
    "short pin": ("your pin is 482", "482"),
    "short otp": ("otp 482", "482"),
    "three non-ASCII digits": ("enter \u0664\u0668\u0662 now", "\u0664\u0668\u0662"),
    "backticked base64": ("bad `dXNlcjpwYXNz` value", "dXNlcjpwYXNz"),
    "backticked hex": ("bad `deadbeefcafebabe` value", "deadbeefcafebabe"),
}


@pytest.mark.parametrize("said, secret", LEAKS.values(), ids=LEAKS.keys())
def test_the_excerpt_never_carries_a_secret(said, secret) -> None:
    from remote_agents.adapters.agents.codex.thread_settings import _refusal

    reason = _refusal({"code": -32602, "message": said}, "thread/settings/update", "T1")
    assert secret not in reason
    assert len(reason) < 260


#: What the owner's daemon actually sends (0.167.2, 2026-11-12), and what must stay readable.
READABLE = {
    "invalid thread id": (
        "invalid thread id: invalid character: expected an optional prefix of `urn:uuid:` "
        "followed by [0-9a-fA-F-], found `n` at line 1",
        "invalid thread id: invalid character: expected an optional prefix of",
    ),
    "method not found": (
        "Method not found: thread/settings/update",
        "Method not found: thread/settings/update",
    ),
    "unknown field": (
        "Invalid params: unknown field `approvalsReviewr`, expected one of `threadId`, `model`",
        "unknown field `approvalsReviewr`, expected one of `threadId`, `model`",
    ),
    "unknown method": (
        "Invalid request: unknown variant `thread/settings/update`, expected one of "
        "`initialize`, `thread/start`",
        "unknown variant `thread/settings/update`",
    ),
}


@pytest.mark.parametrize("said, kept", READABLE.values(), ids=READABLE.keys())
def test_the_excerpt_keeps_what_codex_actually_says(said, kept) -> None:
    from remote_agents.adapters.agents.codex.thread_settings import _refusal

    assert kept in _refusal({"code": -32600, "message": said}, "thread/settings/update", "T1")


def test_an_unknown_method_names_the_thread_code_and_excerpt() -> None:
    from remote_agents.adapters.agents.codex.thread_settings import _refusal

    said = READABLE["unknown method"][0]
    reason = _refusal({"code": -32600, "message": said}, "thread/settings/update", "T1")
    assert reason.startswith("this Codex does not offer thread/settings/update for thread T1")
    assert "(error -32600): Codex said “Invalid request: unknown variant" in reason


def test_a_credential_word_drops_the_whole_excerpt() -> None:
    from remote_agents.adapters.agents.codex.thread_settings import _refusal

    reason = _refusal({"code": 1, "message": "token expired"}, "thread/settings/update", "T1")
    assert reason == "the Codex daemon refused thread/settings/update for thread T1 (error 1)"


def _raw(first: int, second: int, payload: bytes = b"") -> bytes:
    return bytes([first, second]) + payload


@pytest.mark.parametrize(
    "frames",
    [
        pytest.param((_raw(0x80, 2, b"{}"),), id="continuation-with-nothing-to-continue"),
        pytest.param((_raw(0x01, 2, b'{"'), _raw(0x81, 2, b"{}")), id="text-frame-mid-message"),
        pytest.param((_raw(0xC1, 2, b"{}"),), id="reserved-bit-set"),
        pytest.param((_raw(0x89, 126) + struct.pack(">H", 200) + b"p" * 200,), id="oversized-ping"),
        pytest.param((_raw(0x09, 1, b"p"),), id="fragmented-ping"),
        pytest.param((_raw(0x83, 2, b"{}"),), id="reserved-data-opcode"),
    ],
)
async def test_every_framing_violation_ends_the_connection(frames) -> None:
    assert await _refused(_on_update(*frames)) == "the Codex daemon closed the connection"


async def test_a_socket_owned_by_another_user_is_never_spoken_to(monkeypatch) -> None:
    import os

    async with FakeDaemon(_cooperative) as daemon:
        monkeypatch.setattr(os, "getuid", lambda: os.stat(daemon.path).st_uid + 1)
        client, _ = _client(daemon.path)
        with pytest.raises(ThreadPermissionsError) as raised:
            await client.apply(THREAD, PermissionPreset.ASK)
    assert raised.value.reason == "the Codex daemon socket is not this user's"
    assert daemon.connections == 0


@pytest.mark.parametrize(
    ("said", "expected"),
    [
        ({"originator": "codex-tui", "parentThreadId": None}, (None, True)),
        ({"originator": "codex-tui", "parentThreadId": "T0"}, ("T0", True)),
        # The daemon gives every thread the name of the client that reached it first, so a pane's
        # own can carry the service's or the phone's (measured 2026-12-29).
        ({"originator": "remote-agents", "threadSource": "user"}, (None, True)),
        ({"originator": "codex_chatgpt_android_remote", "threadSource": "user"}, (None, True)),
        # What Codex opens after a first turn, to write the conversation's title.
        (
            {"originator": "remote-agents", "ephemeral": True, "threadSource": "thread_title"},
            (None, False),
        ),
        ({"originator": "codex-tui", "threadSource": "tui_side_chat"}, (None, True)),
    ],
)
async def test_a_thread_says_its_folder_its_parent_and_where_it_was_opened(
    said, expected, tmp_path
) -> None:
    def answer(message):
        if message.get("method") != "thread/read":
            return _cooperative(message)
        thread = {"id": THREAD, "cwd": str(tmp_path), **said}
        return ({"id": message["id"], "result": {"thread": thread}},)

    async with FakeDaemon(answer) as daemon:
        client, _ = _client(daemon.path)
        about = await client.thread_about(THREAD)
    assert about.folder == tmp_path.resolve()
    assert (about.parent, about.in_a_terminal) == expected


@pytest.mark.parametrize(
    "thread", [None, {}, {"cwd": "relative"}, {"cwd": "/x", "parentThreadId": 1}]
)
async def test_a_thread_that_reads_strangely_is_refused(thread) -> None:
    def answer(message):
        if message.get("method") != "thread/read":
            return _cooperative(message)
        return ({"id": message["id"], "result": {"thread": thread}},)

    async with FakeDaemon(answer) as daemon:
        client, _ = _client(daemon.path)
        with pytest.raises(ThreadPermissionsError) as raised:
            await client.thread_about(THREAD)
    assert raised.value.reason == "unexpected reply from the Codex daemon"


async def test_a_repeated_cursor_ends_the_paging() -> None:
    def answer(message):
        if message.get("method") != "thread/loaded/list":
            return _cooperative(message)
        return ({"id": message["id"], "result": {"data": ["a"], "nextCursor": "same"}},)

    async with FakeDaemon(answer) as daemon:
        client, _ = _client(daemon.path)
        with pytest.raises(ThreadPermissionsError) as raised:
            await client.loaded_threads()
    assert raised.value.reason == "unexpected reply from the Codex daemon"
    assert daemon.connections == 2


# --- Sub-plan 5 Task 3.3: the source's handoff folder, granted as the owner ruled (BL-144) ---

_GRANT = Path("/home/owner/dev/orchard/.claude/handoffs")


@pytest.mark.parametrize("preset", [PermissionPreset.APPROVE_FOR_ME, PermissionPreset.ASK])
async def test_a_workspace_write_preset_carries_exactly_the_granted_folder(preset) -> None:
    async with FakeDaemon(_cooperative) as daemon:
        client, _ = _client(daemon.path)
        await client.apply(THREAD, preset, writable_roots=(_GRANT,))
    params = daemon.received[-1]["params"]
    assert params["sandboxPolicy"] == {"type": "workspaceWrite", "writableRoots": [str(_GRANT)]}
    # Everything else is the preset's pinned row. Codex refuses the two sandbox forms together,
    # and a name cannot carry a folder.
    assert {k: v for k, v in params.items() if k != "sandboxPolicy"} == {
        "threadId": THREAD,
        **{k: v for k, v in EXPECTED[preset].items() if k != "permissions"},
    }


@pytest.mark.parametrize("preset", [PermissionPreset.APPROVE_FOR_ME, PermissionPreset.ASK])
async def test_no_grant_sends_the_pinned_row_with_no_writable_roots(preset) -> None:
    async with FakeDaemon(_cooperative) as daemon:
        client, _ = _client(daemon.path)
        await client.apply(THREAD, preset, writable_roots=())
    assert daemon.received[-1]["params"] == {"threadId": THREAD, **EXPECTED[preset]}
    assert "sandboxPolicy" not in daemon.received[-1]["params"]


async def test_full_access_is_never_given_a_writable_root() -> None:
    async with FakeDaemon(_cooperative) as daemon:
        client, _ = _client(daemon.path)
        await client.apply(THREAD, PermissionPreset.FULL_ACCESS, writable_roots=(_GRANT,))
    assert daemon.received[-1]["params"] == {
        "threadId": THREAD,
        **EXPECTED[PermissionPreset.FULL_ACCESS],
    }


async def test_the_provider_default_is_still_no_call_with_a_grant() -> None:
    runner = FakeRunner(_version(Path("/nonexistent/socket")))
    client = CodexThreadPermissions(runner=runner)
    await client.apply(THREAD, PermissionPreset.PROVIDER_DEFAULT, writable_roots=(_GRANT,))
    assert runner.calls == []


@pytest.mark.parametrize(
    "root",
    [
        Path("relative/.claude/handoffs"),
        Path("/home/owner/dev/orchard"),
        Path("/a/\n/.claude/handoffs"),
    ],
)
async def test_only_an_absolute_handoff_folder_may_be_granted(root: Path) -> None:
    runner = FakeRunner(_version(Path("/nonexistent/socket")))
    client = CodexThreadPermissions(runner=runner)
    with pytest.raises(ThreadPermissionsError):
        await client.apply(THREAD, PermissionPreset.ASK, writable_roots=(root,))
    assert runner.calls == [], "refused before any daemon is reached"


@pytest.mark.parametrize(
    "roots",
    [
        (Path("/a/../.claude/handoffs"),),
        (Path("/a/​/.claude/handoffs"),),
        (_GRANT, Path("/home/owner/dev/other/.claude/handoffs")),
    ],
)
async def test_a_climbing_hidden_or_second_root_is_refused(roots) -> None:
    runner = FakeRunner(_version(Path("/nonexistent/socket")))
    client = CodexThreadPermissions(runner=runner)
    with pytest.raises(ThreadPermissionsError):
        await client.apply(THREAD, PermissionPreset.APPROVE_FOR_ME, writable_roots=roots)
    assert runner.calls == []
