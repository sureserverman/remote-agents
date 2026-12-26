"""The step an account's row opens in Settings: its switch, its key's places, the owner's key
(WF-LIM-003)."""

from __future__ import annotations

import gc
import logging
from pathlib import Path

import pytest
import settings_page
from backends import SessionUseCaseDouble, backend_for
from keyed_accounts import FakeKeys, FakeSwitch, KeyedAccount
from textual import events
from textual.widgets import Input, Static
from tui_feedback import announcements
from tui_feedback import status as status_of

from remote_agents.adapters.accounts.entered_keys import EnteredKeyFile
from remote_agents.adapters.tui.app import RemoteAgentsTui
from remote_agents.adapters.tui.context import TuiContext
from remote_agents.adapters.tui.screens.account_key import AccountKeyScreen
from remote_agents.adapters.tui.screens.settings import SettingsScreen
from remote_agents.ports.limit_account import AccountId, KeyFileFault, KeyNotStored

#: Synthetic (GDEC-SEC-001).
KEY = "key-not-real-step-000"
ROW = "settings:ollama-cloud"


class _Sessions(SessionUseCaseDouble):
    async def refresh_readiness(self) -> None: ...

    async def list_sessions(self) -> tuple[()]:
        return ()


def _app(tmp_path: Path, account: KeyedAccount) -> RemoteAgentsTui:
    backend = backend_for(
        sessions=_Sessions(), projects=object(), refresh_catalogue=lambda: (), catalogue=()
    )
    return RemoteAgentsTui(
        TuiContext(
            backend=account.on(backend),
            profiles=(),
            attach_argv=lambda _session: (),
            preferences_path=tmp_path / "preferences.json",
        )
    )


async def _settings(app: RemoteAgentsTui, pilot) -> None:  # noqa: ANN001
    await pilot.pause()
    await app.push_screen(SettingsScreen(at_row=ROW))
    await pilot.pause()


async def _open(app: RemoteAgentsTui, pilot) -> None:  # noqa: ANN001
    await _settings(app, pilot)
    await pilot.press("enter")
    await pilot.pause()
    assert isinstance(app.screen, AccountKeyScreen)


async def _press(app: RemoteAgentsTui, pilot, row: str) -> None:  # noqa: ANN001
    ids = [option.id for option in settings_page.drawn(app)]
    app.screen.query_one("#choices").highlighted = ids.index(row)
    await pilot.press("enter")
    await pilot.pause()


async def _type(app: RemoteAgentsTui, pilot, text: str) -> None:  # noqa: ANN001
    await _press(app, pilot, "enter")
    await pilot.press(*text)


def _at(choices, row: int) -> tuple[int, int]:  # noqa: ANN001
    """Where to click on a row, inside the list's border."""
    region = choices.content_region
    return (region.x - choices.region.x + 4, region.y - choices.region.y + row)


def _field(app: RemoteAgentsTui) -> Input:
    return app.screen.query_one("#filter", Input)


def _row(app: RemoteAgentsTui) -> settings_page.DrawnRow:
    return next(row for row in settings_page.rows(app) if row.id == ROW)


def _places(app: RemoteAgentsTui) -> dict[str, str]:
    return {
        row.title: row.word
        for row in settings_page.drawn(app)
        if not row.enabled and row.text.startswith("  ")
    }


@pytest.mark.parametrize(
    ("switch", "agents", "kept", "word"),
    [
        ("on", ("OpenCode's key", "Pi's key"), {}, "on · OpenCode's key"),
        ("on", ("Pi's key",), {"ollama-cloud": KEY}, "on · Pi's key"),
        ("on", (), {"ollama-cloud": KEY}, "on · own key"),
        ("on", (), {}, "on · no key"),
        ("off", ("Pi's key",), {}, "off"),
    ],
)
async def test_the_row_says_whether_it_is_on_and_whose_key_is_read(
    tmp_path: Path, switch: str, agents: tuple[str, ...], kept: dict[str, str], word: str
) -> None:
    app = _app(
        tmp_path, KeyedAccount(switch=FakeSwitch(switch), agents=agents, keys=FakeKeys(kept))
    )
    async with app.run_test() as pilot:
        await _settings(app, pilot)
        assert (_row(app).title, _row(app).word) == ("Ollama Cloud", word)
        said = str(app.screen.query_one("#strip", Static).content)
        assert "Enter opens it" in said and "Enter sets" not in said
        # What an account that is off would read and call is said before its step is opened.
        assert ("Turn on (reads your stored Ollama Cloud key, calls ollama.com)" in said) is (
            switch == "off"
        )


async def test_enter_opens_the_step_and_changes_nothing(tmp_path: Path) -> None:
    account = KeyedAccount(switch=FakeSwitch("on"))
    app = _app(tmp_path, account)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        assert account.switch.writes == []
        assert [row.text for row in settings_page.rows(app)] == [
            "Turn off",
            "Enter a key of your own",
            "Back",
        ]


@pytest.mark.parametrize("presses", (2, 6))
async def test_a_repeated_enter_on_the_row_changes_nothing(tmp_path: Path, presses: int) -> None:
    """The second press of a quick pair, and a held key, land on the step that the first opened."""
    file = EnteredKeyFile(tmp_path / "keys" / "account-keys.json")
    await file.owner_side().set(AccountId("ollama-cloud"), KEY)
    account = KeyedAccount(keys=_Over(file))
    app = _app(tmp_path, account)
    async with app.run_test(size=(120, 40)) as pilot:
        await _settings(app, pilot)
        for _ in range(presses):
            await pilot.press("enter")
            await pilot.pause()
        assert isinstance(app.screen, AccountKeyScreen)
        assert account.switch.writes == []
        assert file.source(AccountId("ollama-cloud")).read(()) == KEY


async def test_a_double_click_on_the_row_presses_nothing_in_the_step(tmp_path: Path) -> None:
    """Textual counts a double click by where it is, so its second half reaches the step."""
    account = KeyedAccount(switch=FakeSwitch("off"), keys=FakeKeys({"ollama-cloud": KEY}))
    app = _app(tmp_path, account)
    async with app.run_test(size=(120, 40)) as pilot:
        await _open(app, pilot)
        choices = app.screen.query_one("#choices")
        drawn = [option.id for option in settings_page.drawn(app)]
        for row in ("switch", "remove"):
            choices.highlighted = drawn.index("enter")
            await pilot.click("#choices", offset=_at(choices, drawn.index(row)), times=2)
            await pilot.pause()
            assert choices.highlighted == drawn.index(row)
        assert account.switch.writes == []
        assert account.keys.kept == {"ollama-cloud": KEY}


async def test_the_step_marks_the_key_that_is_read_and_the_one_that_is_not(tmp_path: Path) -> None:
    account = KeyedAccount(
        switch=FakeSwitch("on"), agents=("Pi's key",), keys=FakeKeys({"ollama-cloud": KEY})
    )
    app = _app(tmp_path, account)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        assert _places(app) == {
            "OpenCode's key": "no key",
            "Pi's key": "read now",
            "own key": "held, not read: a place above comes first",
        }


async def test_a_key_file_that_is_not_private_is_said(tmp_path: Path) -> None:
    app = _app(tmp_path, KeyedAccount(switch=FakeSwitch("on"), fault=KeyFileFault.SHARED))
    async with app.run_test() as pilot:
        await _open(app, pilot)
        assert _places(app)["own key"] == "not read: the key file is open to other users"


async def test_a_typed_key_is_stored_and_is_on_no_widget_again(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    account = KeyedAccount(switch=FakeSwitch("on"))
    app = _app(tmp_path, account)
    with caplog.at_level(logging.DEBUG):
        async with app.run_test() as pilot:
            await _open(app, pilot)
            await _type(app, pilot, KEY)
            typed = _field(app)
            assert typed.value == KEY and typed.password
            assert KEY not in app.export_screenshot()

            await pilot.press("enter")
            await pilot.pause()

            assert account.keys.kept == {"ollama-cloud": KEY}
            assert typed.value == "" and not typed.display
            assert status_of(app) == "Your own key is stored."
            assert _places(app)["own key"] == "read now"
            shown = [str(w.render()) for w in app.screen.query(Static)] + [
                row.text for row in settings_page.drawn(app)
            ]
            assert all(KEY not in text for text in shown)
            assert KEY not in app.export_screenshot()

            await pilot.press("escape")
            await pilot.pause()
            assert _row(app).word == "on · own key"
    assert KEY not in caplog.text
    assert KEY not in " ".join(announcements(app))


async def test_a_key_behind_an_agents_is_said_to_be_so_before_and_after(tmp_path: Path) -> None:
    app = _app(tmp_path, KeyedAccount(switch=FakeSwitch("on"), agents=("OpenCode's key",)))
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await _type(app, pilot, KEY)
        assert "OpenCode's key comes first" in status_of(app)
        await pilot.press("enter")
        await pilot.pause()
        assert status_of(app) == (
            "Your own key is stored. OpenCode's key comes first, so it is not read now."
        )


async def test_escape_stores_nothing_closes_the_step_and_forgets(tmp_path: Path) -> None:
    account = KeyedAccount()
    app = _app(tmp_path, account)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await _type(app, pilot, KEY)
        typed = _field(app)
        await pilot.press("escape")
        await pilot.pause()

        assert isinstance(app.screen, SettingsScreen)
        assert account.keys.sets == 0 and account.keys.kept == {}
        assert typed.value == ""


async def test_quitting_over_a_typed_key_warns_without_quoting_it(tmp_path: Path) -> None:
    app = _app(tmp_path, KeyedAccount())
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await _type(app, pilot, KEY)
        await pilot.press("ctrl+q")
        await pilot.pause()
        said = " ".join(announcements(app))
        assert "Quitting now discards" in said and KEY not in said


async def test_the_field_copies_nothing_out(tmp_path: Path) -> None:
    app = _app(tmp_path, KeyedAccount())
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await _type(app, pilot, KEY)
        _field(app).select_all()
        _field(app).action_copy()
        _field(app).action_cut()
        await pilot.pause()
        assert app.clipboard == ""


@pytest.mark.parametrize("text", [f"{KEY}\nmore", f"{KEY}\n", f"{KEY}\r\nmore"])
async def test_a_paste_with_a_line_break_is_refused_whole(tmp_path: Path, text: str) -> None:
    account = KeyedAccount()
    app = _app(tmp_path, account)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await _press(app, pilot, "enter")
        _field(app).post_message(events.Paste(text))
        await pilot.pause()

        assert _field(app).value == "" and account.keys.sets == 0
        said = " ".join(announcements(app))
        assert "not accepted: it has a line break in it" in said and KEY not in said


async def test_a_paste_of_one_line_is_taken_once(tmp_path: Path) -> None:
    app = _app(tmp_path, KeyedAccount())
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await _press(app, pilot, "enter")
        _field(app).post_message(events.Paste(KEY))
        await pilot.pause()
        assert _field(app).value == KEY


@pytest.mark.parametrize(
    ("value", "why"),
    [
        ("", "it is empty"),
        ("k" * 513, "it is longer than 512 characters"),
        (f"{KEY}\nmore", "it has a line break in it"),
    ],
    ids=["empty", "long", "two lines"],
)
async def test_what_is_no_key_is_refused_with_a_sentence_and_the_field_stays(
    tmp_path: Path, value: str, why: str
) -> None:
    """Over the real file, whose rule this is."""
    file = EnteredKeyFile(tmp_path / "keys" / "account-keys.json")
    app = _app(tmp_path, KeyedAccount(keys=_Over(file)))
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await _press(app, pilot, "enter")
        _field(app).value = value
        await app.screen.submit(value)
        await pilot.pause()

        assert f"The key was not accepted: {why}. Nothing was stored." in announcements(app)
        assert _field(app).display and _field(app).value == ""
        assert file.mark() is None


class _Over(FakeKeys):
    """The real file's owner side, under the fake's name for what is kept."""

    def __init__(self, file: EnteredKeyFile) -> None:
        super().__init__()
        side = file.owner_side()
        self.held, self.set, self.clear = side.held, side.set, side.clear


@pytest.mark.parametrize(
    ("raises", "said"),
    [
        (KeyNotStored("the key file is a link"), "was not stored: the key file is a link."),
        (RuntimeError(KEY), "was not stored: RuntimeError."),
    ],
)
async def test_a_failed_write_says_why_and_leaves_the_row(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, raises: Exception, said: str
) -> None:
    app = _app(tmp_path, KeyedAccount(switch=FakeSwitch("on"), keys=FakeKeys(raises=raises)))
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await _type(app, pilot, KEY)
        await pilot.press("enter")
        await pilot.pause()

        assert any(said in each for each in announcements(app))
        assert KEY not in " ".join(announcements(app)) and KEY not in caplog.text
        assert _field(app).value == ""
        await pilot.press("escape")
        await pilot.pause()
        assert _row(app).word == "on · no key"


async def test_removing_the_key_asks_nothing_and_says_so(tmp_path: Path) -> None:
    account = KeyedAccount(switch=FakeSwitch("on"), keys=FakeKeys({"ollama-cloud": KEY}))
    app = _app(tmp_path, account)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        assert "Replace your own key" in [row.text for row in settings_page.rows(app)]
        await _press(app, pilot, "remove")

        assert account.keys.kept == {}
        assert status_of(app) == "Your own key was removed."
        assert "remove" not in [row.id for row in settings_page.rows(app)]


async def test_a_key_that_cannot_be_removed_is_said_to_be_there(tmp_path: Path) -> None:
    keys = FakeKeys({"ollama-cloud": KEY}, raises=KeyNotStored("the key file cannot be read"))
    app = _app(tmp_path, KeyedAccount(keys=keys))
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await _press(app, pilot, "remove")
        assert "Your own key was not removed: the key file cannot be read." in announcements(app)
        assert "remove" in [row.id for row in settings_page.rows(app)]


async def test_the_switch_is_turned_on_and_off_from_the_step(tmp_path: Path) -> None:
    account = KeyedAccount()
    app = _app(tmp_path, account)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        turn = next(row.text for row in settings_page.rows(app) if row.id == "switch")
        assert turn == "Turn on (reads your stored Ollama Cloud key, calls ollama.com)"
        await _press(app, pilot, "switch")
        assert account.switch.writes == ["on"] and "is now on" in status_of(app)
        await _press(app, pilot, "switch")
        assert account.switch.writes == ["on", "off"] and "is now off" in status_of(app)


async def test_a_switch_another_surface_moved_is_drawn_again_and_not_written(
    tmp_path: Path,
) -> None:
    account = KeyedAccount()
    app = _app(tmp_path, account)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        account.switch.value = "on"
        await _press(app, pilot, "switch")

        assert account.switch.writes == []
        assert any("Nothing was changed" in each for each in announcements(app))
        assert "Turn off" in [row.text for row in settings_page.rows(app)]
        # A second quick enter is not taken for a press on the row that was drawn anew.
        assert app.screen.query_one("#choices").highlighted_option.id not in {"switch"}


async def test_a_refused_switch_write_reads_as_a_refusal(tmp_path: Path) -> None:
    account = KeyedAccount(switch=FakeSwitch(refuse=True))
    app = _app(tmp_path, account)
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await _press(app, pilot, "switch")
        assert any("could not be changed; it is still off" in e for e in announcements(app))


async def test_no_object_of_the_surface_holds_the_key_once_the_step_is_closed(
    tmp_path: Path,
) -> None:
    app = _app(tmp_path, KeyedAccount(keys=_Counting()))
    async with app.run_test() as pilot:
        await _open(app, pilot)
        await _type(app, pilot, KEY)
        await pilot.press("enter")
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        gc.collect()
        holding = [
            type(each).__name__
            for each in gc.get_objects()
            if str(type(each).__module__).startswith(("remote_agents.", "textual.widgets"))
            and any(value == KEY for value in getattr(each, "__dict__", {}).values())
        ]
        assert holding == []


class _Counting(FakeKeys):
    """Keeps no key, so that one found is one the surface kept."""

    async def set(self, account, key: str) -> None:  # noqa: ANN001
        self.sets += 1
