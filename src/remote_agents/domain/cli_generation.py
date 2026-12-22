"""Whether a session's pane was verified to run the program its profile declares.

A vendor can repoint an alias under a live pane, as `cursor-agent update --channel` did, so a
profile id alone does not say what a pane runs or which keys it takes. A vertical whose alias
can move declares the program its panes are read for (`ProviderDescriptor.program`). A pane
keeps the program it started with, so the answer is per session, read from the live process and
kept (`session_cli_generations`, migration 29).

**No answer is an answer.** A session with no verified reading is *unverified*, never assumed:
a command meant for one program could reach another, so it is shown as such, gets no keys, and
is left for manual attach (DEC-177).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import NewType

#: The program a pane was verified to run, as stored (`session_cli_generations.generation`) and
#: as shown in place of the profile id. Its value is declared by the profile's vertical
#: (`ProviderDescriptor.program`), never named here.
CliGeneration = NewType("CliGeneration", str)


class GenerationSource(StrEnum):
    """When the reading was taken: right after launch, or for a live pane after a restart."""

    LAUNCH = "launch"
    RECOVERED = "recovered"


UNVERIFIED_LABEL = "unverified"


def _frozen(mapping: Mapping) -> Mapping:
    return MappingProxyType(dict(mapping))


@dataclass(frozen=True, slots=True)
class ProgramTable:
    """Which program each profile's panes must be verified to run, folded from the verticals.

    Built by `adapters.agents.registry.program_table` and handed down by composition, like
    `generation_of`. A profile absent from it is read by its id alone. Plain strings, because
    `domain.models` carries `CliGeneration` and cannot import the ports layer.
    """

    programs: Mapping[str, str] = field(default_factory=dict)
    #: What a profile's launch adds to its environment for the program it declares.
    environments: Mapping[str, Mapping[str, str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "programs", _frozen(self.programs))
        object.__setattr__(
            self,
            "environments",
            _frozen({key: _frozen(value) for key, value in self.environments.items()}),
        )

    def verifies(self, profile_id: str) -> bool:
        """Whether the profile's panes get keys only once their program was read."""
        return str(profile_id) in self.programs

    def knows(self, profile_id: str, generation: str | None) -> bool:
        """Whether `generation` is the program the profile declares."""
        return generation is not None and generation == self.programs.get(str(profile_id))

    def controls_key(self, profile_id: str, generation: str | None) -> str | None:
        """Whose declared controls a pane is read and typed into with, or None for none at all.

        A profile that declares no program is its own key. One that does is its own key only on
        a pane verified to run it; any other pane has no key, so nothing is typed into it.
        """
        profile = str(profile_id)
        if self.verifies(profile) and not self.knows(profile, generation):
            return None
        return profile

    def generation_label(self, profile_id: str, generation: str | None) -> str | None:
        """What both surfaces append to the agent's name, or None when nothing is: a profile
        read by its id, or a verified pane, whose identity already names its program."""
        if not self.verifies(profile_id) or generation is not None:
            return None
        return UNVERIFIED_LABEL

    def launch_token(self, profile_id: str) -> str:
        """What a launch list shows for a profile: the program it declares, or its id."""
        return self.programs.get(str(profile_id), str(profile_id))

    def launch_environment(self, profile_id: str) -> Mapping[str, str]:
        """The fixed variables a launch of the profile adds for the program it declares."""
        return self.environments.get(str(profile_id), _frozen({}))


class ProgramsUndeclared(RuntimeError):
    """A reader asked for the program table before any composition root declared it."""


_DECLARED: list[ProgramTable | None] = [None]


def declare_programs(table: ProgramTable) -> None:
    """Record the process's program table, for the readers that are handed nothing else: the
    session views, the launch lists, the session store and a terminal composed without one.
    Every composition root declares the registry's table before any of them reads."""
    _DECLARED[0] = table


def declared_programs() -> ProgramTable:
    """The table a composition declared. Raises until one has: an empty table would verify no
    profile, and a pane running something else would be typed into (BL-151). A missing
    declaration fails loudly instead."""
    table = _DECLARED[0]
    if table is None:
        raise ProgramsUndeclared("no composition root has declared the program table")
    return table


def agent_token(generation: CliGeneration | None) -> str | None:
    """The agent token a verified pane shows in place of its profile id: the program's name.
    None keeps the stored one. Only a profile that declares a program is ever bound."""
    return None if generation is None else str(generation)


def controls_key(profile_id: str, generation: CliGeneration | None) -> str | None:
    """`ProgramTable.controls_key`, over the declared table."""
    return declared_programs().controls_key(profile_id, generation)


def generation_label(profile_id: str, generation: CliGeneration | None) -> str | None:
    """`ProgramTable.generation_label`, over the declared table."""
    return declared_programs().generation_label(profile_id, generation)


def launch_token(profile_id: str) -> str:
    """`ProgramTable.launch_token`, over the declared table."""
    return declared_programs().launch_token(profile_id)
