"""An agent's own plan as an account, and what a surface is handed for each (DEC-200)."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta

import pytest

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.application.limit_accounts import (
    KeysHeld,
    LimitAccountSetting,
    agent_account,
    key_line,
)
from remote_agents.domain.models import ProfileId
from remote_agents.ports.agent_usage import (
    AgentLimits,
    LimitsAbsence,
    LimitsNote,
    ResetGrant,
    ResetInventory,
    UsagePart,
    UsageWindow,
)
from remote_agents.ports.limit_account import AccountId, KeyFileFault, RowLayout

_NOW = datetime(2026, 12, 26, 12, tzinfo=UTC)
_POOLED = UsageWindow(
    "month",
    50.0,
    _NOW + timedelta(days=9),
    parts=(UsagePart("own", 40.0, "Cursor"), UsagePart("other", 71.0)),
    starts_at=_NOW - timedelta(days=20),
)
_BANKED = ResetInventory(_NOW, "app server", 1, (ResetGrant("weekly", 1, None, False),), True)


@pytest.mark.parametrize(
    "reading",
    [
        AgentLimits(
            ProfileId("example"),
            (UsageWindow("5h", 12.0, _NOW), _POOLED),
            observed_at=_NOW,
            stale_source="a file",
            inventory=_BANKED,
            reports_reset_inventory=True,
            setting="usage-api",
            live=True,
        ),
        AgentLimits(
            ProfileId("example"),
            absence=LimitsAbsence.UNREADABLE,
            note=LimitsNote.SIGN_IN,
            login="example login",
            qualified=False,
        ),
    ],
)
def test_an_agents_reading_is_carried_over_whole(reading: AgentLimits) -> None:
    answer = agent_account(reading)

    assert answer.account == AccountId("example")
    assert answer.figures == ()
    for field in dataclasses.fields(AgentLimits):
        if field.name != "profile_id":
            assert getattr(answer, field.name) == getattr(reading, field.name), field.name


def test_every_agent_declares_how_its_row_is_laid_out() -> None:
    layouts = {str(d.profile_id): d.limits_layout for d in provider_descriptors()}

    assert layouts.pop("cursor-agent") is RowLayout.CELLS
    assert layouts.pop("pi") is None, "Pi publishes no account limits, so it is no account"
    assert set(layouts.values()) == {RowLayout.WINDOWS}


def test_an_account_is_paired_with_its_switch_or_with_none() -> None:
    spec = next(d.limits_source for d in provider_descriptors() if d.limits_source is not None)
    port = object()
    account = AccountId("example")

    plain = LimitAccountSetting(account, "Example", RowLayout.WINDOWS)
    assert (plain.spec, plain.port) == (None, None)
    paired = LimitAccountSetting(account, "Example", RowLayout.WINDOWS, spec, port)  # type: ignore[arg-type]
    assert (paired.spec, paired.port) == (spec, port)
    for half in ({"spec": spec}, {"port": port}):
        with pytest.raises(ValueError):
            LimitAccountSetting(account, "Example", RowLayout.WINDOWS, **half)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("held", "said"),
    [
        (KeysHeld(("Pi's key",)), "uses Pi's key"),
        (KeysHeld(("Pi's key", "own key")), "uses Pi's key"),
        (KeysHeld(("own key",)), "uses own key"),
        (KeysHeld(), "no key found"),
        (KeysHeld((), KeyFileFault.LINK), "no key found; the key file is a link"),
        (
            KeysHeld(("Pi's key",), KeyFileFault.SHARED),
            "uses Pi's key; the key file is open to other users",
        ),
    ],
)
def test_doctor_names_the_place_the_key_is_read_from(held: KeysHeld, said: str) -> None:
    assert key_line(held) == said


def test_an_account_takes_keys_whole_or_not_at_all() -> None:
    """The place to enter a key, the names of the places and the asking come together."""
    account = AccountId("example")
    whole = {"keys": object(), "key_labels": ("own key",), "keys_held": object()}

    setting = LimitAccountSetting(account, "Example", RowLayout.WINDOWS, **whole)  # type: ignore[arg-type]
    assert setting.key_labels == ("own key",)
    for missing in whole:
        part = {name: value for name, value in whole.items() if name != missing}
        with pytest.raises(ValueError):
            LimitAccountSetting(account, "Example", RowLayout.WINDOWS, **part)  # type: ignore[arg-type]
