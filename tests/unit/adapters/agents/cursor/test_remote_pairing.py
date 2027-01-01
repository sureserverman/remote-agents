"""Approving and refusing a phone that asks to pair, through Grok's own panel (BL-173).

Recorded on Grok Build 2.0.31 (`docs/acceptance-grok-pairing.md`). Each key goes only onto a panel
that was just read to show the same phone with the same code, selected, with that key offered.
"""

from __future__ import annotations

import asyncio

import pytest
from grok_phone_panel import Phone, PhonePane

from remote_agents.adapters.agents.cursor import remote_control as remote_control_module
from remote_agents.adapters.agents.cursor.remote_control import (
    GrokRemoteControl,
    host_remote_control,
)
from remote_agents.adapters.agents.cursor.remote_pairing import GrokPairingRequests

ONE, TWO = "ABCD-1234", "WXYZ-9876"


async def _no_wait(_seconds: float) -> None:
    await asyncio.sleep(0)


def _requests(pane: PhonePane, **kwargs) -> GrokPairingRequests:
    return GrokPairingRequests(GrokRemoteControl(pane, sleep=_no_wait, **kwargs))


@pytest.fixture(autouse=True)
def _short_waits(monkeypatch) -> None:
    monkeypatch.setattr(remote_control_module, "PANEL_LOAD_SECONDS", 0.2)


async def test_the_phones_that_ask_are_listed_and_the_panel_is_closed() -> None:
    pane = PhonePane(Phone("One", ONE), Phone("Mine", "", paired=True), Phone("Two", TWO))
    look = await _requests(pane).waiting()

    assert [(r.device, r.code) for r in look.requests] == [("One", ONE), ("Two", TWO)]
    assert look.problem is None and not pane.opened
    assert pane.keys == ["/remote", "Enter", "Escape"]
    assert ONE not in f"{look!r} {look} {look.requests[0]}"
    assert all(ONE not in r.key and r.key.isascii() for r in look.requests)


async def test_no_phone_that_asks_is_an_empty_list_and_an_unread_panel_is_not() -> None:
    look = await _requests(PhonePane(Phone("Mine", "", paired=True))).waiting()
    assert look.requests == () and look.problem is None

    pane = PhonePane()
    pane.opened = True  # the owner has the panel open there
    look = await _requests(pane).waiting()
    assert look.requests == () and "already open" in (look.problem or "")
    assert pane.keys == []


async def test_a_row_that_is_not_known_is_told_and_a_name_is_shown_without_controls() -> None:
    class _Changed(PhonePane):
        def shown(self) -> str:
            return super().shown().replace("One asking", "One waits!")

    look = await _requests(_Changed(Phone("One", ONE))).waiting()
    assert look.requests == () and "own panel" in (look.problem or "")

    look = await _requests(PhonePane(Phone("a\u202eb", ONE))).waiting()
    assert [r.device for r in look.requests] == ["ab"]


@pytest.mark.parametrize("at", (0, 1))
async def test_approve_and_refuse_reach_the_phone_that_was_shown(at) -> None:
    pane = PhonePane(Phone("One", ONE), Phone("Two", TWO))
    requests = _requests(pane)
    shown = (await requests.waiting()).requests
    pane.keys.clear()

    answer = await requests.approve(shown[at].key)
    assert answer.done and answer.why is None and answer.device == shown[at].device
    assert [phone.paired for phone in pane.phones] == [at == 0, at == 1]
    assert pane.keys == ["/remote", "Enter", *["Down"] * (3 + at), "Enter", "Escape"]

    answer = await requests.refuse(shown[1 - at].key)
    assert answer.done and len(pane.phones) == 1 and pane.phones[0].paired
    assert pane.astray == [] and not pane.opened


@pytest.mark.parametrize("press", ("approve", "refuse"))
@pytest.mark.parametrize(
    "now",
    ([], [Phone("One", TWO)], [Phone("Other", ONE)], [Phone("One", ONE), Phone("One", ONE)]),
    ids=("gone", "another-code", "another-name", "twice"),
)
async def test_a_phone_that_is_not_the_one_shown_gets_no_key(press, now) -> None:
    pane = PhonePane(Phone("One", ONE))
    requests = _requests(pane)
    (shown,) = (await requests.waiting()).requests
    pane.phones, pane.keys = list(now), []

    answer = await getattr(requests, press)(shown.key)
    assert not answer.done and "Nothing was pressed" in (answer.why or "")
    assert pane.keys == ["/remote", "Enter", "Escape"]
    assert ONE not in (answer.why or "") and TWO not in (answer.why or "")


@pytest.mark.parametrize("press,key", (("approve", "Enter"), ("refuse", "x")))
async def test_a_panel_that_changes_right_before_the_key_gets_none(press, key) -> None:
    """Another phone slid onto the row between the look and the key."""
    pane = PhonePane(Phone("One", ONE))
    requests = _requests(pane)
    (shown,) = (await requests.waiting()).requests

    def slide(pane, pressed) -> None:
        if pressed == key and pane.opened:
            pane.phones = [Phone("Thief", TWO)]

    pane.before_key = slide
    answer = await getattr(requests, press)(shown.key)
    assert not answer.done and "Nothing was pressed" in (answer.why or "")
    assert pane.phones == [Phone("Thief", TWO)] and pane.astray == []


async def test_a_request_is_answered_once_and_an_unknown_one_opens_nothing() -> None:
    pane = PhonePane(Phone("One", ONE))
    requests = _requests(pane)
    (shown,) = (await requests.waiting()).requests
    assert (await requests.refuse(shown.key)).done
    pane.keys.clear()
    for key in (shown.key, "never-shown"):
        answer = await requests.approve(key)
        assert not answer.done and "look again" in (answer.why or "").lower()
    assert pane.keys == []


@pytest.mark.parametrize("press", ("approve", "refuse"))
async def test_an_answer_that_is_not_read_back_is_not_told_as_done(press) -> None:
    class _Silent(PhonePane):
        async def press_when(self, session, key, allowed) -> bool:
            if key in {"Enter", "x"} and allowed(self.shown()):
                self.keys.append(key)
                return True
            return await super().press_when(session, key, allowed)

    pane = _Silent(Phone("One", ONE))
    requests = _requests(pane)
    (shown,) = (await requests.waiting()).requests
    answer = await getattr(requests, press)(shown.key)
    assert not answer.done and "Check Grok's panel" in (answer.why or "")
    assert "Nothing was pressed" not in (answer.why or "")


@pytest.mark.parametrize("after", ("another code", "an unknown row"))
async def test_a_refused_phone_that_still_stands_there_is_not_told_as_refused(after) -> None:
    class _Stays(PhonePane):
        changed = False

        async def press_when(self, session, key, allowed) -> bool:
            if key == "x" and allowed(self.shown()):
                self.changed = True
                self.phones[0].code = TWO
                return True
            return await super().press_when(session, key, allowed)

        def shown(self) -> str:
            unknown = self.changed and after == "an unknown row"
            return super().shown().replace("One asking", "One waits!" if unknown else "One asking")

    requests = _requests(_Stays(Phone("One", ONE)))
    (shown,) = (await requests.waiting()).requests
    answer = await requests.refuse(shown.key)
    assert not answer.done and "Check Grok's panel" in (answer.why or "")


@pytest.mark.parametrize("sent", (True, False))
async def test_a_key_that_may_not_have_been_sent_is_told_as_unconfirmed(sent) -> None:
    class _Breaks(PhonePane):
        async def press_when(self, session, key, allowed) -> bool:
            if key == "Enter" and allowed(self.shown()):
                if sent:
                    raise RuntimeError(f"tmux went away with {ONE}")
                return False
            return await super().press_when(session, key, allowed)

    requests = _requests(_Breaks(Phone("One", ONE)))
    (shown,) = (await requests.waiting()).requests
    answer = await requests.approve(shown.key)
    assert not answer.done and "Check Grok's panel" in (answer.why or "")
    assert ONE not in (answer.why or "")


async def test_grok_declares_its_requests_over_the_control_the_pane_is_bound_to() -> None:
    spec = host_remote_control()
    pane = PhonePane(Phone("One", ONE))
    spec.control._sleep = _no_wait
    spec.control.bind_pane(pane)
    assert spec.requests is not None and not spec.pairs
    assert [r.device for r in (await spec.requests.waiting()).requests] == ["One"]
