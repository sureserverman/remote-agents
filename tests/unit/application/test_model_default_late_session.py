"""A default model for a conversation its agent has not created yet.

OpenCode creates a conversation at its first prompt (`docs/acceptance-opencode-first-prompt-
model.md`). A launch that owes a default creates it first; where that did not happen, the model
stays owed until the conversation appears, and the prompt that creates it is never held for it.
"""

from __future__ import annotations

from remote_agents.application.permission_apply import READY
from remote_agents.domain.profiles import PermissionPreset
from remote_agents.ports.model_default import ModelDefaultOutcome

from .test_permission_apply import (
    LIVE_PROVIDER,
    SESSION,
    FakeSessionDefault,
    _default,
    _live_rig,
    _record,
)

GIVEN = (SESSION, "second-model", "high")


class Conversation(FakeSessionDefault):
    """A server that has no such conversation until `created`."""

    created = False

    async def set_model_default(self, session_id, model, effort=None) -> ModelDefaultOutcome:
        if not self.created:
            self.calls.append((session_id, model, effort))
            return ModelDefaultOutcome.no_conversation_yet()
        return await super().set_model_default(session_id, model, effort)


def _rig(preset: PermissionPreset, default: FakeSessionDefault):
    rig = _live_rig(_record(profile=LIVE_PROVIDER), session_default=default)
    rig.bindings.pending(SESSION, preset)
    return rig


async def test_a_conversation_missing_for_many_passes_still_gets_the_default_model_once() -> None:
    default = Conversation()
    rig = _rig(PermissionPreset.PROVIDER_DEFAULT, default)

    for _ in range(40):
        await rig.tick()
    state = rig.bindings.states[SESSION]
    assert (state.model_decided, state.failure) == (False, None), "still owed, and not a failure"

    default.created = True
    default.calls.clear()
    for _ in range(4):
        await rig.tick()
    assert default.calls == [GIVEN]
    assert rig.bindings.states[SESSION].model_decided is True


async def test_a_first_prompt_is_not_held_for_a_conversation_only_it_can_create() -> None:
    for preset in (PermissionPreset.PROVIDER_DEFAULT, PermissionPreset.ASK):
        rig = _rig(preset, Conversation())

        assert await rig.apply_pass.wait_ready(SESSION, LIVE_PROVIDER) == READY
        assert rig.slept == []
        assert await rig.apply_pass.wait_ready(SESSION, LIVE_PROVIDER) == READY


async def test_a_prompt_is_typed_after_the_model_of_a_conversation_that_exists() -> None:
    default = Conversation()
    default.created = True
    rig = _rig(PermissionPreset.PROVIDER_DEFAULT, default)

    assert await rig.apply_pass.wait_ready(SESSION, LIVE_PROVIDER) == READY
    assert default.calls == [GIVEN]


async def test_a_service_restart_while_the_model_is_owed_still_gives_it_once() -> None:
    default = Conversation()
    before = _rig(PermissionPreset.PROVIDER_DEFAULT, default)
    await before.tick()
    await before.tick()

    after = _live_rig(
        _record(profile=LIVE_PROVIDER), session_default=default, model_defaults=_default()
    )
    after.bindings.states = before.bindings.states
    await after.tick()
    default.created = True
    default.calls.clear()
    for _ in range(3):
        await after.tick()

    assert default.calls == [GIVEN]
