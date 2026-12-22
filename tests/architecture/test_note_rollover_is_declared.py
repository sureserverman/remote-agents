"""Which providers may roll over with a note is each vertical's declared fact (DEC-122).

Claude, Codex and Grok (`cursor-agent`) were each measured writing a note where asked and
carrying on from one; OpenCode has not been and declares `False`, so neither surface offers the
action on its sessions. Grok's flag is read against its own record's verdict.
"""

from __future__ import annotations

import dataclasses
import re
import typing
from pathlib import Path

_GROK_RECORD = (
    Path(__file__).resolve().parents[2] / "docs" / "acceptance-2026-12-21-grok-note-rollover.md"
)


def test_only_the_measured_agents_declare_the_note_rollover() -> None:
    from remote_agents.adapters.agents.registry import provider_descriptors

    declared = {str(d.profile_id): d.note_rollover for d in provider_descriptors()}
    assert declared == {"claude": True, "codex": True, "opencode": False, "cursor-agent": True}


def test_grok_declares_what_its_record_says() -> None:
    from remote_agents.adapters.agents.registry import provider_descriptors

    (verdict,) = re.findall(
        r"^Verdict: note is (followed|not followed)$",
        _GROK_RECORD.read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    (grok,) = (d for d in provider_descriptors() if str(d.profile_id) == "cursor-agent")
    assert grok.note_rollover is (verdict == "followed")


def test_the_note_rollover_flag_is_a_plain_bool_defaulting_to_off() -> None:
    """A flag, not a capability: `False` is the declared answer, and there is no `None`."""
    from remote_agents.ports.provider_descriptor import ProviderDescriptor, capability_fields

    hints = typing.get_type_hints(ProviderDescriptor)
    assert hints["note_rollover"] is bool
    assert ProviderDescriptor.__dataclass_fields__["note_rollover"].default is False
    assert "note_rollover" not in capability_fields()
    assert dataclasses.is_dataclass(ProviderDescriptor)


def test_the_composition_offers_the_note_rollover_on_the_declared_profiles() -> None:
    from remote_agents.adapters.agents.registry import profiles_that_roll_over_with_a_note
    from remote_agents.domain.models import ProfileId

    assert profiles_that_roll_over_with_a_note() == {
        ProfileId("claude"),
        ProfileId("codex"),
        ProfileId("cursor-agent"),
    }
