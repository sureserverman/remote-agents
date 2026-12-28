"""One agent's default model, typed on a one-field screen.

The value is typed here and committed by `submit`; leaving with Back discards it and leaves the
stored model unchanged. An empty entry means "the agent's own", the same stored word as the
Settings row offers; a name that breaks the one model-name rule is refused on this screen with
that rule's own sentence.
"""

from __future__ import annotations

from textual.widgets import Input

from remote_agents.adapters.tui.screens.base import NEVER_EMPTY, ChoiceScreen
from remote_agents.application.model_defaults import MODEL_OWN_WORD, ModelDefaultStaleError
from remote_agents.domain.model_defaults import OWN_DEFAULT, ModelDefaultError
from remote_agents.domain.models import ProfileId


class ModelNameScreen(ChoiceScreen):
    """The one field a model row opens."""

    empty_state = NEVER_EMPTY
    position = "MODEL_NAME"
    filter_placeholder = "Model name"
    # Typed here and committed by `submit`; leaving discards it.
    entry_is_a_commitment = True

    def __init__(self, profile_id: ProfileId, shown: str | None) -> None:
        super().__init__()
        self.profile_id = profile_id
        self._shown = shown

    @property
    def crumb(self) -> str:
        settings = self.services.backend.model_defaults
        return settings.model_row(self.profile_id) if settings is not None else "Model"

    async def populate(self) -> None:
        settings = self.services.backend.model_defaults
        title = settings.model_row(self.profile_id) if settings is not None else "Model"
        current = settings.model_word(self._shown) if settings is not None else MODEL_OWN_WORD
        self.set_status(
            f"{title}: now {current}. Enter a model name, or leave it empty for {MODEL_OWN_WORD}."
        )
        self.text_entry("Model name")

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        await self.submit(event.value)

    async def submit(self, value: str) -> None:
        if not self.showing or self.tui.busy:
            return
        settings = self.services.backend.model_defaults
        if settings is None:
            self.set_status("Model and effort are unavailable on this host.", severity="warning")
            return
        chosen = None if value in ("", OWN_DEFAULT) else value
        async with self.holding_the_guard():
            try:
                async with self.awaiting(f"Saving {settings.model_row(self.profile_id)}…"):
                    await settings.set_model(self.profile_id, chosen, shown=self._shown)
            except ModelDefaultError as error:
                self.set_status(str(error), severity="warning")
                return
            except ModelDefaultStaleError as error:
                await self.tui.go_back()
                self.app.screen.announce(str(error), severity="warning")
                return
            except ValueError as error:
                self.set_status(str(error), severity="warning")
                return
        if not self.showing:
            return
        await self.tui.go_back()
