"""Which program a `cursor-agent` session actually runs: legacy Cursor, or Grok Build.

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

from enum import StrEnum


class CliGeneration(StrEnum):
    """The program a pane was verified to run. The values are the stored wire strings."""

    CURSOR = "cursor"
    GROK = "grok"


class GenerationSource(StrEnum):
    """When the reading was taken: right after launch, or for a live pane after a restart."""

    LAUNCH = "launch"
    RECOVERED = "recovered"


#: The profiles whose alias the channel switch can repoint. Only these are ever read. Plain
#: strings, because `domain.models` carries this module's type and cannot be imported here.
GENERATIONAL_PROFILES = frozenset({"cursor-agent"})

GENERATION_LABELS = {CliGeneration.CURSOR: "Cursor", CliGeneration.GROK: "Grok"}
UNVERIFIED_LABEL = "unverified"

#: The agent token a session's identity shows for the program its pane was verified to run,
#: in place of the `cursor-agent` profile id (owner's ruling, 2026-12-11: name it Grok). Display
#: only: the profile id and every stored key stay `cursor-agent`.
GENERATION_AGENT_TOKENS = {CliGeneration.CURSOR: "cursor", CliGeneration.GROK: "grok"}

#: What a launch list calls a profile whose alias the switch repointed: the program a new
#: launch runs today. A launched pane is still read and named per session.
PROFILE_LAUNCH_TOKENS = {"cursor-agent": "grok"}


def agent_token(profile_id: str, generation: CliGeneration | None) -> str | None:
    """The agent token a verified `cursor-agent` session shows, or None to keep the stored one."""
    if str(profile_id) not in GENERATIONAL_PROFILES or generation is None:
        return None
    return GENERATION_AGENT_TOKENS[generation]


def launch_token(profile_id: str) -> str:
    """What a launch list shows for a profile: its id, or the program its alias now runs."""
    return PROFILE_LAUNCH_TOKENS.get(str(profile_id), str(profile_id))


def generation_label(profile_id: str, generation: CliGeneration | None) -> str | None:
    """What both surfaces append to the agent's name, or None when nothing is: a profile with
    one program, or a verified one, whose identity already names its program (`agent_token`)."""
    if str(profile_id) not in GENERATIONAL_PROFILES or generation is not None:
        return None
    return UNVERIFIED_LABEL


def controls_key(profile_id: str, generation: CliGeneration | None) -> str | None:
    """Which declared controls a pane is read and typed into with, or None for none at all.

    A profile with one program is its own key. `cursor-agent` is keyed by what its pane was
    verified to run: legacy Cursor keeps the profile's key, Grok Build reads `cursor-agent@grok`,
    and an unverified pane has no key, so nothing is typed into it.
    """
    if str(profile_id) not in GENERATIONAL_PROFILES:
        return str(profile_id)
    if generation is None:
        return None
    if generation is CliGeneration.CURSOR:
        return str(profile_id)
    return f"{profile_id}@{generation.value}"


def controls_keys(profile_id: str) -> tuple[str, ...]:
    """Every key a profile's panes may be read with -- for a look at a pane whose program is not
    known yet, such as a launch that has not been bound. Reading only, never typing."""
    if str(profile_id) not in GENERATIONAL_PROFILES:
        return (str(profile_id),)
    return tuple(
        key for generation in CliGeneration if (key := controls_key(profile_id, generation))
    )
