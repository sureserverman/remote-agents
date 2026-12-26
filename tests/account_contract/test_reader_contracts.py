"""What every provider account's reader owes, whatever the provider (ARCH-10, DEC-061, DEC-110).

Passes with no account registered: each test is then one skip.
"""

from __future__ import annotations

import logging

import pytest

from account_contract.kit import KEY, HeldKey, Host, key_places, read, recorded, refusal
from remote_agents.ports.agent_usage import LimitsAbsence, LimitsNote
from remote_agents.ports.limit_account import KeyFileFault, KeyFileRefused


def test_an_account_has_a_recorded_answer(account) -> None:
    assert recorded(account), f"{account.id} has no fixture; its reader would be driven by none"


def test_an_account_is_off_until_the_owner_turns_it_on(account) -> None:
    """Its switch is kept under its own id, and a value nobody wrote asks nothing (DEC-087)."""
    assert account.switch.config_key == str(account.id)
    assert account.switch.default == account.switch.cycle[0] == "off"
    assert len(account.switch.cycle) > 1
    assert set(account.switch.labels) == set(account.switch.short) == set(account.switch.cycle)
    assert set(account.switch.report) == set(account.switch.cycle)
    assert account.entry_names


def test_a_documented_answer_is_a_reading(monkeypatch, account, reading) -> None:
    source = HeldKey()
    host = Host(reading.answers.__getitem__)

    answer = read(monkeypatch, account, host, source, at=reading.read_at)

    assert answer.account == account.id
    assert answer.absence is None
    assert answer.windows or answer.figures
    assert answer.observed_at == reading.read_at
    assert answer.stale_source
    assert answer.key_label == source.label
    assert source.asked == [account.entry_names]


def test_the_key_is_sent_in_one_header_that_no_redirect_carries(
    monkeypatch, account, reading
) -> None:
    host = Host(reading.answers.__getitem__)

    read(monkeypatch, account, host, at=reading.read_at)

    assert host.requests
    for request in host.requests:
        assert request.full_url.startswith("https://")
        assert list(key_places(request)) == ["Authorization"]


def test_a_reading_tells_its_key_from_another_and_holds_none(monkeypatch, account, reading) -> None:
    """A replaced key may be another account's, under the same label (BL-198)."""

    def answered(key: str):  # noqa: ANN202
        host = Host(reading.answers.__getitem__)
        return read(monkeypatch, account, host, HeldKey(key), at=reading.read_at)

    first, again, other = answered("key-one"), answered("key-one"), answered("key-two")

    assert first.key_mark and first.key_mark == again.key_mark != other.key_mark
    assert "key-one" not in first.key_mark
    assert first.key_mark not in repr(first)


def test_the_first_source_that_holds_a_key_is_the_one_used(monkeypatch, account, reading) -> None:
    host = Host(reading.answers.__getitem__)

    read(
        monkeypatch, account, host, HeldKey(None), HeldKey(), HeldKey("another"), at=reading.read_at
    )

    assert {request.unredirected_hdrs["Authorization"] for request in host.requests} == {
        f"Bearer {KEY}"
    }


def test_with_no_key_nothing_is_sent(monkeypatch, account, reading) -> None:
    host = Host(reading.answers.__getitem__)

    answer = read(monkeypatch, account, host, HeldKey(None), at=reading.read_at)

    assert host.requests == []
    assert (answer.absence, answer.note) == (LimitsAbsence.UNREADABLE, LimitsNote.NO_KEY)
    assert answer.key_label is None
    assert not answer.windows and not answer.figures


@pytest.mark.parametrize("fault", KeyFileFault)
def test_a_key_file_that_is_not_private_is_said_and_nothing_is_sent(
    monkeypatch, account, reading, fault
) -> None:
    class Refusing(HeldKey):
        def read(self, entry_names: tuple[str, ...]) -> str | None:
            raise KeyFileRefused(fault)

    host = Host(reading.answers.__getitem__)

    answer = read(monkeypatch, account, host, HeldKey(None), Refusing(), at=reading.read_at)

    assert host.requests == []
    assert (answer.absence, answer.key_fault) == (LimitsAbsence.UNREADABLE, fault)
    # A key in an earlier place is used, and the file is not opened.
    held = read(monkeypatch, account, host, HeldKey(), Refusing(), at=reading.read_at)
    assert held.absence is None and held.key_fault is None


def test_a_refused_key_is_said_with_where_it_came_from(monkeypatch, account, reading) -> None:
    host = Host(lambda url: refusal(url, 401))

    answer = read(monkeypatch, account, host, at=reading.read_at)

    assert (answer.note, answer.key_label) == (LimitsNote.KEY_REFUSED, HeldKey.label)


@pytest.mark.parametrize("code", [401, 403, 302, 429, 500])
def test_a_refusal_is_an_absence_and_never_raises(monkeypatch, account, reading, code) -> None:
    host = Host(lambda url: refusal(url, code, {"Location": "https://elsewhere.invalid/"}))

    answer = read(monkeypatch, account, host, at=reading.read_at)

    assert answer.absence is LimitsAbsence.UNREADABLE
    assert not answer.windows and not answer.figures
    assert all("elsewhere" not in request.full_url for request in host.requests)


@pytest.mark.parametrize(
    "spoil",
    [
        pytest.param(lambda body: body + b" " * (64 * 1024), id="oversized"),
        pytest.param(lambda body: body[: len(body) // 2], id="partial"),
        pytest.param(lambda body: b"{}", id="another shape"),
        pytest.param(lambda body: b"[" * 100_000, id="nested past reading"),
    ],
)
def test_a_body_that_is_not_the_documented_one_is_unreadable(
    monkeypatch, account, reading, spoil
) -> None:
    host = Host(lambda url: spoil(reading.answers[url]))

    answer = read(monkeypatch, account, host, at=reading.read_at)

    assert answer.absence is LimitsAbsence.UNREADABLE
    assert not answer.windows and not answer.figures


def test_nothing_a_reader_says_holds_the_key(monkeypatch, caplog, account, reading) -> None:
    faults = [
        lambda url: reading.answers[url],
        lambda url: KEY.encode(),
        lambda url: refusal(url, 429, {"Retry-After": KEY}),
        lambda url: ValueError(f"Invalid header value b'Bearer {KEY}'"),
    ]
    with caplog.at_level(logging.DEBUG):
        said = [
            repr(read(monkeypatch, account, Host(fault), at=reading.read_at)) for fault in faults
        ]

    assert all(KEY not in text for text in said)
    assert all(KEY not in record.getMessage() for record in caplog.records)
    assert all(record.exc_info is None for record in caplog.records)
