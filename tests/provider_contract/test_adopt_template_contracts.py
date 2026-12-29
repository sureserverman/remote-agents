"""An `adopt_template` is what a rollover types into its successor, so it must be typeable there.

The rollover pass formats the successor's own provider's template with the handoff id and sends
it through the guarded send (DEC-099, DEC-115). A template that send would refuse fails every
rollover of that provider at the last step, after a successor was launched for nothing -- the
case a `/` command typed into Codex, which declares no command menu, would be. So each declared
template is held here to the send's own pre-paste rules against its own provider's composer.

And the rollable set is exactly the set of profiles that declare one, in both directions: a
rollable profile with no template has nothing to type, and a template on a profile left out of
the set is a provider that was ported and then never rolled over.
"""

from __future__ import annotations

import re
from pathlib import Path
from string import Formatter

import pytest
from kit import drive_or_skip

from remote_agents.adapters.agents.registry import (
    adopt_templates,
    profiles_that_roll_over,
    provider_descriptors,
)
from remote_agents.domain.models import ProfileId
from remote_agents.ports.prompt_rules import pre_paste_refusal, prompt_text

_HANDOFF = "h-0123456789abcdef0123"
_ROOT = Path(__file__).resolve().parents[2]


def _record_adoption_text(record: str) -> str:
    """The `Adoption text:` line a measured record declares, exactly."""
    for line in (_ROOT / "docs" / record).read_text(encoding="utf-8").splitlines():
        if line.startswith("Adoption text: "):
            return line.removeprefix("Adoption text: ")
    raise AssertionError(f"{record} carries no Adoption text: line")


def _record_verdict(record: str) -> str:
    """The one `Verdict: adopts|does not adopt` line a measured record declares."""
    found = re.findall(
        r"^Verdict: (adopts|does not adopt)$",
        (_ROOT / "docs" / record).read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    assert len(found) == 1, f"{record} carries {len(found)} Verdict lines"
    return found[0]


def test_adopt_template_contract(descriptor) -> None:
    """One field, the handoff id, and a single line the provider's own composer accepts."""
    template = drive_or_skip(descriptor, "adopt_template")
    fields = [
        (name, spec, conversion)
        for _, name, spec, conversion in Formatter().parse(template)
        if name is not None
    ]
    assert fields == [("handoff_id", "", None)], (
        f"{descriptor.profile_id}'s adopt template names {fields}; it may name the handoff id "
        "once, bare, and nothing else: an envelope supplies only that, and a conversion or a "
        "format spec would type something other than the id"
    )
    text = template.format(handoff_id=_HANDOFF)
    assert "\n" not in text
    assert prompt_text(text) == text, "the send would alter the template before pasting it"
    assert pre_paste_refusal(text, descriptor.composer) is None, (
        f"{descriptor.profile_id}'s guarded send refuses its own adopt template: "
        f"{pre_paste_refusal(text, descriptor.composer)}"
    )


def test_the_rollover_set_is_exactly_the_profiles_with_an_adopt_template() -> None:
    """A smoke check, not evidence: the set is built from the same map today. It guards a later
    change that derives either side some other way."""
    declared = {d.profile_id for d in provider_descriptors() if d.adopt_template is not None}
    assert profiles_that_roll_over() == declared
    assert set(adopt_templates()) == declared


def test_claude_codex_opencode_grok_pi_and_agy_roll_over_with_their_adopt_templates() -> None:
    """The exact text, spelled once here: every other test reads it from the descriptors, so
    this is where a wrong vertical string is caught. OpenCode names the skill in plain text:
    its composer has no command menu, and it invokes a skill by name. Grok takes Claude Code's
    spelling, measured adopting on Grok 2.0.25 (`docs/acceptance-2026-12-18-grok-rollover.md`).
    Pi takes its own `/skill:` invocation, measured adopting on Pi 1.12.0
    (`docs/acceptance-pi-plan-rollover.md`). Antigravity takes its `/` skill command, measured
    adopting on 1.6.4 (`docs/acceptance-agy-plan-rollover.md`)."""
    assert profiles_that_roll_over() == {
        ProfileId("claude"),
        ProfileId("codex"),
        ProfileId("opencode"),
        ProfileId("cursor-agent"),
        ProfileId("pi"),
        ProfileId("agy"),
    }
    assert adopt_templates() == {
        ProfileId("claude"): "/planning:executing-plans --adopt-handoff {handoff_id}",
        ProfileId("codex"): "$planning:executing-plans --adopt-handoff {handoff_id}",
        ProfileId("opencode"): "run the executing-plans skill with --adopt-handoff {handoff_id}",
        ProfileId("cursor-agent"): "/planning:executing-plans --adopt-handoff {handoff_id}",
        ProfileId("pi"): "/skill:executing-plans --adopt-handoff {handoff_id}",
        ProfileId("agy"): "/executing-plans --adopt-handoff {handoff_id}",
    }


def test_pi_adopt_template_is_the_one_its_record_measured() -> None:
    """Pi's descriptor spells the exact line `docs/acceptance-pi-plan-rollover.md` adopted."""
    assert adopt_templates()[ProfileId("pi")] == _record_adoption_text(
        "acceptance-pi-plan-rollover.md"
    )


def test_agy_adopt_template_is_the_one_its_record_measured() -> None:
    """Antigravity spells the exact line `docs/acceptance-agy-plan-rollover.md` adopted."""
    assert adopt_templates()[ProfileId("agy")] == _record_adoption_text(
        "acceptance-agy-plan-rollover.md"
    )


@pytest.mark.parametrize(
    ("profile", "record"),
    [
        ("pi", "acceptance-pi-plan-rollover.md"),
        ("agy", "acceptance-agy-plan-rollover.md"),
    ],
)
def test_each_new_agent_rolls_over_exactly_when_its_record_says_adopts(
    profile: str, record: str
) -> None:
    """The record's verdict, not only its text line, decides whether the profile rolls over."""
    assert (ProfileId(profile) in profiles_that_roll_over()) is (
        _record_verdict(record) == "adopts"
    )
