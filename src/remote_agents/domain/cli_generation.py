"""Which program a session of a profile whose alias runs several actually runs.

The vendor's channel switch (`cursor-agent update --channel grok`) repoints the `cursor-agent`
alias, so one profile id now names two programs with different screens and controls. A pane
keeps the program it started with, so the answer is per session, read from the live process
and kept (`session_cli_generations`, migration 29). The profile id stays `cursor-agent` for
both: every record, setting and history keyed on it carries on unchanged.

**No answer is an answer.** A session with no verified generation is *unverified*, never
assumed to be either: it is the pane a command meant for one program could reach as the
other (Stage 2's risk), so it is shown as such and left for manual attach.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import NewType

#: The program a pane was verified to run, as stored (`session_cli_generations.generation`) and
#: as shown in place of the profile id. Its values are declared by the profile's vertical
#: (`ProviderDescriptor.programs`, BL-154), never named here.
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
    """Which programs each profile's alias may run, folded from the verticals' declarations.

    Built by `adapters.agents.registry.program_table` and handed down by composition, like
    `generation_of`. A profile absent from it runs one program: its own declarations, keyed by
    its id. A profile present runs its own program (`own`, keyed by its id) and each of
    `others`, keyed `<profile>@<program>`. Plain strings, because `domain.models` carries
    `CliGeneration` and cannot import the ports layer.
    """

    own: Mapping[str, str] = field(default_factory=dict)
    others: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    launches: Mapping[str, str] = field(default_factory=dict)
    #: What a profile's launch adds to its environment because of a program its alias may run.
    environments: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    #: Banners an other program draws where the profile's own draws its readiness marker.
    banners: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for name in ("own", "others", "launches", "banners"):
            object.__setattr__(self, name, _frozen(getattr(self, name)))
        object.__setattr__(
            self,
            "environments",
            _frozen({key: _frozen(value) for key, value in self.environments.items()}),
        )

    def names(self) -> frozenset[str]:
        """Every program any profile declares: the readings a store may believe."""
        return frozenset(
            {*self.own.values(), *(name for names in self.others.values() for name in names)}
        )

    def runs_several(self, profile_id: str) -> bool:
        """Whether the profile's alias may run more than one program."""
        return str(profile_id) in self.own

    def knows(self, profile_id: str, generation: str | None) -> bool:
        """Whether `generation` is a program the profile declares."""
        profile = str(profile_id)
        return generation is not None and (
            generation == self.own.get(profile) or generation in self.others.get(profile, ())
        )

    def controls_key(self, profile_id: str, generation: str | None) -> str | None:
        """Which declared controls a pane is read and typed into with, or None for none at all.

        A profile with one program is its own key. A profile with several is keyed by what its
        pane was verified to run: its own program keeps the profile's key, another reads
        `<profile>@<program>`, and an unverified pane, or one read as a program the profile
        does not declare, has no key, so nothing is typed into it.
        """
        profile = str(profile_id)
        if not self.runs_several(profile):
            return profile
        if not self.knows(profile, generation):
            return None
        if generation == self.own[profile]:
            return profile
        return f"{profile}@{generation}"

    def controls_keys(self, profile_id: str) -> tuple[str, ...]:
        """Every key a profile's panes may be read with -- for a look at a pane whose program is
        not known yet, such as a launch that has not been bound. Reading only, never typing."""
        profile = str(profile_id)
        return (profile, *(f"{profile}@{name}" for name in self.others.get(profile, ())))

    def generation_label(self, profile_id: str, generation: str | None) -> str | None:
        """What both surfaces append to the agent's name, or None when nothing is: a profile
        with one program, or a verified one, whose identity already names its program."""
        if not self.runs_several(profile_id) or generation is not None:
            return None
        return UNVERIFIED_LABEL

    def launch_token(self, profile_id: str) -> str:
        """What a launch list shows for a profile: its id, or the program its alias runs now."""
        return self.launches.get(str(profile_id), str(profile_id))

    def launch_environment(self, profile_id: str) -> Mapping[str, str]:
        """The fixed variables a launch of the profile adds for the programs it may run."""
        return self.environments.get(str(profile_id), _frozen({}))

    def other_banners(self, profile_id: str) -> tuple[str, ...]:
        """The readiness banners the profile's other programs draw."""
        return self.banners.get(str(profile_id), ())


class ProgramsUndeclared(RuntimeError):
    """A reader asked for the program table before any composition root declared it."""


_DECLARED: list[ProgramTable | None] = [None]


def declare_programs(table: ProgramTable) -> None:
    """Record the process's program table, for the readers that are handed nothing else: the
    session views, the launch lists, the session store and a terminal composed without one.
    Every composition root declares the registry's table before any of them reads."""
    _DECLARED[0] = table


def declared_programs() -> ProgramTable:
    """The table a composition declared. Raises until one has: an empty table would read every
    profile as one program, and a two-program pane would be typed into with the profile's own
    keys (BL-151). A missing declaration fails loudly instead."""
    table = _DECLARED[0]
    if table is None:
        raise ProgramsUndeclared("no composition root has declared the program table")
    return table


def agent_token(generation: CliGeneration | None) -> str | None:
    """The agent token a verified pane shows in place of its profile id: the program's name.
    None keeps the stored one. Only a profile with several programs is ever bound."""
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
