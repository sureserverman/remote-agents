"""The settings a provider's vertical declares, as `Backend` carries them to both surfaces.

ARCH-10. A provider declares its Settings rows on its descriptor (`LimitsSourceSpec`,
`RemoteControlDefaultSpec`); the composition root pairs each declaration with its live port;
`Backend.limits_sources` and `Backend.remote_control_defaults` carry the pairs, keyed by profile
id in registry order. A surface loops over them and draws one row each, in its own layout
(DEC-043), so a provider that declares a switch gets its row on both surfaces with no frontend
edit.

The two functions are what a row decides -- what one press advances to, and the label of that
value -- and they return values, never a sentence: the words are the spec's labels, and how a
surface sets them out is its own.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from remote_agents.domain.models import ProfileId
from remote_agents.ports.limits_source import LimitsSourcePort
from remote_agents.ports.provider_descriptor import LimitsSourceSpec, RemoteControlDefaultSpec
from remote_agents.ports.remote_control_default import RemoteControlDefaultPort


@dataclass(frozen=True, slots=True)
class LimitsSourceSetting:
    """One provider's limits switch: what its vertical declared, and the port over its value."""

    profile_id: ProfileId
    spec: LimitsSourceSpec
    port: LimitsSourcePort


@dataclass(frozen=True, slots=True)
class RemoteControlDefaultSetting:
    """One provider's stored Remote Control default: what its vertical declared, and the port."""

    profile_id: ProfileId
    spec: RemoteControlDefaultSpec
    port: RemoteControlDefaultPort

    @property
    def title(self) -> str:
        return self.spec.title


def next_choice(cycle: Sequence[str], current: str) -> str:
    """What one press advances to from `current`.

    Total, and answering a value outside the cycle with the cycle's first value rather than
    raising or keeping it -- the same answer the config reader gives that value, since every
    declared cycle starts at its default (`test_limits_source_contract` pins it), so a file
    written by a later version cannot make a press the one place an unknown value survives.
    Never answers `current` for a value in a cycle of two or more: a press that redrew an
    identical row would read to the owner as a control that does not work.
    """
    index = cycle.index(current) if current in cycle else -1
    return cycle[(index + 1) % len(cycle)]


def press_label(spec: LimitsSourceSpec, current: str) -> str:
    """The label of the value one press on a row reading `current` writes.

    Both surfaces draw it beside the row, before the press. No switch asks first (DEC-169), and
    a value that reads a login or calls out says so only in its own label -- so a row drawing
    just the value it holds would show that label only after the press that turned it on.
    """
    target = next_choice(spec.cycle, current)
    return spec.labels.get(target, target)
