"""An explicit choice, shared by Settings and a running session's detail."""

from collections.abc import Awaitable, Callable, Sequence

from remote_agents.adapters.tui.model import _BACK
from remote_agents.adapters.tui.screens.base import NEVER_EMPTY, ChoiceScreen
from remote_agents.application.permission_presets import (
    PERMISSION_CHOICES,
    PERMISSION_EFFECT,
    PERMISSION_TITLE,
    PermissionChoice,
)
from remote_agents.domain.profiles import PermissionPreset


class PermissionsScreen(ChoiceScreen):
    empty_state = NEVER_EMPTY
    position = "PERMISSIONS"
    crumb = PERMISSION_TITLE

    def __init__(
        self,
        current: PermissionPreset | None,
        save: Callable[[PermissionPreset | None], Awaitable[None]],
        *,
        choices: Sequence[PermissionChoice] = PERMISSION_CHOICES,
        status: str | None = None,
        title: str | None = None,
        lacks: str | None = None,
    ) -> None:
        """`choices` narrows the set: a running session's live change offers the choices its
        agent declares. `status` and `title` then say what this pick changes; `lacks` what is
        not offered."""
        super().__init__()
        self.current = current
        self.save = save
        self.choices = tuple(choices)
        self._status = status
        self._lacks = lacks
        if title is not None:
            self.crumb = title

    async def populate(self) -> None:
        self.hide_entry()
        said = self._status if self._status is not None else PERMISSION_EFFECT
        self.set_status(said if self._lacks is None else f"{said} {self._lacks}")
        entries: list[tuple[str, str]] = []
        for choice in self.choices:
            note = f" · {choice.note}" if choice.note else ""
            entries.append((choice.value.value, f"{choice.label}{note} · {choice.description}"))
        selected = self.current.value if self.current is not None else None
        self.show_choices(
            tuple(entries),
            highlight=next(
                (i for i, (key, _) in enumerate(entries) if key == selected), len(entries)
            ),
            trailing=((_BACK, "Cancel"),),
        )

    async def choose(self, key: str) -> None:
        if key == _BACK:
            await self.tui.go_back()
            return
        try:
            value = PermissionPreset(key)
        except ValueError:
            value = PermissionPreset.PROVIDER_DEFAULT  # refused just below
        if value not in {choice.value for choice in self.choices}:
            self.announce("That permission choice is no longer available.")
            return
        async with self.holding_the_guard():
            try:
                await self.save(value)
            except Exception as error:
                self.announce(f"Could not save launch permissions: {error}")
                return
        await self.tui.go_back()
