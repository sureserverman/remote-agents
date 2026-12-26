"""One provider account in Settings: its switch, where its key is looked for, and the owner's own.

An account that takes a key opens this step instead of being switched on its row, because there
is more to set than one value (ARCH-07, WF-LIM-003). It lists the places a key may be kept with
the one read now, and offers to turn the account on or off, to enter a key and to remove it.

**The key is typed here and nowhere else, and this surface cannot read one back.** It is given
`ports.limit_account.EnteredKeys`, which stores a key, drops one and says whether one is held.
The typed value is held by the field until enter, escape or the end of the step, whichever comes
first. The field draws a mask, copies nothing out, and refuses a paste of more than one line,
which Textual's own would cut at the first without a word.
"""

from __future__ import annotations

import logging

from textual import events
from textual.widgets import Input

from remote_agents.adapters.tui.model import _BACK
from remote_agents.adapters.tui.screens.base import HEADING, NEVER_EMPTY, ChoiceScreen
from remote_agents.adapters.tui.screens.settings import SettingsList
from remote_agents.application.limit_accounts import (
    ENTER_KEY,
    KEY_PLACES_TITLE,
    REMOVE_KEY,
    REPLACE_KEY,
    AccountState,
    LimitAccountSetting,
    account_state,
    ask_for_key,
    key_kept,
    key_places,
)
from remote_agents.application.provider_settings import next_choice, press_label
from remote_agents.ports.limit_account import AccountId, KeyNotAccepted, KeyNotStored

_LOG = logging.getLogger(__name__)

_SWITCH, _ENTER, _REMOVE = "switch", "enter", "remove"


class KeyInput(Input):
    """A masked field whose text goes to the step and nowhere else."""

    async def _on_paste(self, event: events.Paste) -> None:
        if len(event.text.splitlines()) > 1 or event.text.endswith(("\n", "\r")):
            event.prevent_default()
            event.stop()
            self.value = ""
            self.screen.refuse_key("it has a line break in it")

    def action_copy(self) -> None:
        """Nothing: the clipboard is the terminal's, and tmux keeps what passes through it."""

    def action_cut(self) -> None:
        """Nothing, for the same reason."""

    def forget(self) -> None:
        self.set_reactive(Input.value, "")

    def on_unmount(self) -> None:
        self.forget()


class AccountKeyScreen(ChoiceScreen):
    """The step one account's row opens."""

    empty_state = NEVER_EMPTY
    position = "ACCOUNT_KEY_STEP"
    entry_input = KeyInput
    # The second half of a double click on the row that opened the step moves the cursor only.
    choices_list = SettingsList
    # A key is typed here and committed by `submit`; leaving discards it.
    entry_is_a_commitment = True

    def __init__(self, account: AccountId) -> None:
        super().__init__()
        self.account = account
        self._drawn: AccountState | None = None

    @property
    def crumb(self) -> str:
        setting = self._setting
        return setting.spec.row if setting is not None else ""

    @property
    def work_at_risk(self) -> str:
        """Never the key: what is at risk is quoted in the warning before a quit."""
        return ""

    @property
    def _setting(self) -> LimitAccountSetting | None:
        return self.services.backend.limit_accounts.get(self.account)

    async def populate(self) -> None:
        self.hide_entry()
        await self._show()

    async def _show(self, said: str | None = None, *, rest: str | None = None) -> None:
        """Read the account and draw it. `said` is what the last press did; `rest` is the row
        the cursor goes to. Without one it goes where a repeated enter changes nothing: the
        second press of a quick pair, or a held key, reaches this step and not the row that
        opened it."""
        setting = self._setting
        try:
            if setting is None:
                raise LookupError("it is no longer there.")
            state = self._drawn = await account_state(setting)
        except Exception as error:
            self._drawn = None
            self.set_status(f"This account could not be read: {error}", severity="warning")
            self.show_choices((), trailing=((_BACK, "Back"),))
            return
        spec = setting.spec
        self.set_status(said or f"{spec.title}: {spec.labels.get(state.value, state.value)}")
        places = key_places(setting, state)
        width = max(len(label) for label, _ in places)
        rows = [
            (_SWITCH, f"Turn {press_label(spec, state.value)}"),
            (_ENTER, REPLACE_KEY if state.own else ENTER_KEY),
            *([(_REMOVE, REMOVE_KEY)] if state.own else []),
        ]
        entries = (
            (f"{HEADING}places", KEY_PLACES_TITLE),
            *((f"{HEADING}{at}", f"  {name:<{width}}  {w}") for at, (name, w) in enumerate(places)),
            *rows,
        )
        keys = [key for key, _ in entries] + [_BACK]
        self.show_choices(
            entries,
            highlight=keys.index(rest if rest in keys else _ENTER),
            trailing=((_BACK, "Back"),),
        )

    async def choose(self, key: str) -> None:
        if key == _BACK:
            await self.tui.go_back()
        elif key == _SWITCH:
            await self._turn()
        elif key == _ENTER:
            self._open_field()
        elif key == _REMOVE:
            await self._remove()

    async def _turn(self) -> None:
        """Write the value after the one this step drew, and none where another is stored since."""
        setting, drawn = self._setting, self._drawn
        if setting is None or drawn is None or self.tui.busy:
            return
        spec = setting.spec
        async with self.holding_the_guard():
            try:
                async with self.awaiting(f"Changing {spec.title}…"):
                    held = await setting.port.read()
                    if held == drawn.value:
                        intended = next_choice(spec.cycle, held)
                        await setting.port.write(intended)
                        landed = await setting.port.read()
            except Exception as error:
                _LOG.exception("%s could not be changed", spec.title)
                await self._show(rest=_BACK)
                self.announce(f"{spec.title} could not be confirmed: {error}")
                return
            if held != drawn.value:
                # The cursor leaves the row, so that a quick second enter does not press it.
                await self._show(rest=_BACK)
                self.announce(
                    f"{spec.title} was read again, and is not what this row showed. "
                    "Nothing was changed. Read the row and press again.",
                    severity="warning",
                )
                return
            word = spec.labels.get(landed, landed)
            if landed == intended:
                await self._show(f"{spec.title} is now {word}.", rest=_SWITCH)
            else:
                await self._show(rest=_SWITCH)
                self.announce(f"{spec.title} could not be changed; it is still {word}.")

    def _open_field(self) -> None:
        setting, drawn = self._setting, self._drawn
        if setting is None or drawn is None:
            return
        self.set_status(ask_for_key(setting, drawn))
        self.query_one("#filter", Input).password = True
        self.text_entry("Your key")

    def refuse_key(self, why: str) -> None:
        self.announce(f"The key was not accepted: {why}. Nothing was stored.", severity="warning")

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        await self.submit(event.value)

    async def submit(self, value: str) -> None:
        """Store the typed key. The field is emptied first, whatever comes of it."""
        setting = self._setting
        entry = self.query_one("#filter", Input)
        if not self.showing or self.tui.busy or setting is None or not entry.display:
            return
        entry.value = ""
        async with self.holding_the_guard():
            try:
                await setting.keys.set(self.account, value)
            except KeyNotAccepted as refused:
                self.refuse_key(str(refused))
                return
            except Exception as error:
                self._not_changed("stored", error)
                self.hide_entry()
                await self._show(rest=_ENTER)
                return
            self.hide_entry()
            await self._show(rest=_ENTER)
            if self._drawn is not None:
                self.set_status(key_kept(setting, self._drawn))

    async def _remove(self) -> None:
        setting = self._setting
        if setting is None or self.tui.busy:
            return
        async with self.holding_the_guard():
            try:
                await setting.keys.clear(self.account)
            except Exception as error:
                self._not_changed("removed", error)
                await self._show(rest=_BACK)
                return
            await self._show("Your own key was removed.", rest=_ENTER)

    def _not_changed(self, done: str, error: Exception) -> None:
        """Say why the file was left as it was. An error that is not the port's own is named by its
        kind alone, since its text could quote the key, and none is let out of this screen:
        Textual prints a crash with its local variables."""
        why = str(error) if isinstance(error, KeyNotStored) else type(error).__name__
        if not isinstance(error, KeyNotStored):
            _LOG.error("a key could not be %s: %s", done, why)
        self.announce(f"Your own key was not {done}: {why}.")
