"""The console's Settings page as its owner reads it: headings, one-line rows and the strip.

A row is found by its id. Its short title is not unique, since "Claude" is a row under two
headings, so the tests name a setting by its full title and `row_id` says which row that is.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from textual.widgets import OptionList, Static

from remote_agents.adapters.tui.preferences import PROJECT_ORDER_TITLE, THEME_TITLE
from remote_agents.adapters.tui.screens import settings as screen
from remote_agents.adapters.tui.screens.dashboard import host_settings_row
from remote_agents.application.early_reset_setting import EARLY_RESET_TITLE
from remote_agents.application.host_remote_control import OPENCODE_PAIRING_TITLE
from remote_agents.application.limit_accounts import switched_accounts
from remote_agents.application.restart_resume_setting import RESTART_RESUME_TITLE
from remote_agents.application.resume_setting import RESUME_TITLE
from remote_agents.application.rollover_setting import ROLLOVER_TITLE


@dataclass(frozen=True)
class DrawnRow:
    """One option of the list: a heading where `enabled` is false."""

    id: str
    text: str
    enabled: bool

    @property
    def title(self) -> str:
        return re.split(r"\s{2,}", self.text.strip())[0]

    @property
    def word(self) -> str:
        return re.split(r"\s{2,}", self.text.strip())[-1]


def drawn(app) -> list[DrawnRow]:  # noqa: ANN001
    choices = app.screen.query_one("#choices", OptionList)
    options = (choices.get_option_at_index(i) for i in range(choices.option_count))
    return [DrawnRow(str(o.id), str(o.prompt), not o.disabled) for o in options]


def rows(app) -> list[DrawnRow]:  # noqa: ANN001
    """Every row that can be pressed, in order."""
    return [row for row in drawn(app) if row.enabled]


def sections(app) -> list[tuple[str, list[DrawnRow]]]:  # noqa: ANN001
    """Each heading with the rows under it."""
    found: list[tuple[str, list[DrawnRow]]] = []
    for row in drawn(app):
        if row.enabled:
            found[-1][1].append(row)
        else:
            found.append((row.title, []))
    return found


def row_id(app, title: str) -> str:  # noqa: ANN001
    """The id of the row about the setting called `title` in full."""
    return _ids(app).get(title, "")


def full_title(app, wanted: str) -> str:  # noqa: ANN001
    """What the setting whose row is `wanted` is called in full."""
    return next(title for title, row in _ids(app).items() if row == wanted)


def _ids(app) -> dict[str, str]:  # noqa: ANN001
    backend = app.screen.services.backend
    presets = backend.permission_presets
    ids = {
        OPENCODE_PAIRING_TITLE: "settings:opencode-remote-control",
        RESUME_TITLE: "settings:resume-after-limit",
        EARLY_RESET_TITLE: "settings:early-reset-notice",
        ROLLOVER_TITLE: "settings:auto-rollover",
        RESTART_RESUME_TITLE: "settings:resume-interrupted",
        THEME_TITLE: "settings:theme",
        PROJECT_ORDER_TITLE: "settings:project-order",
        **{s.title: screen.remote_default_row(s) for s in backend.remote_control_defaults.values()},
        **{s.spec.title: host_settings_row(p) for p, s in backend.host_remote_controls.items()},
        **{
            s.spec.requests_title: screen.phones_row(p)
            for p, s in backend.host_remote_controls.items()
            if s.spec.requests is not None
        },
        **{s.spec.title: screen.limits_row(s) for s in switched_accounts(backend.limit_accounts)},
    }
    if presets is not None:
        agents = (*presets.profiles, *presets.unoffered)
        ids |= {presets.title(agent): screen.permissions_row(agent) for agent in agents}
    models = backend.model_defaults
    if models is not None:
        for profile_id in models.profiles:
            ids[models.model_row(profile_id)] = screen.model_row(profile_id)
            ids[models.effort_row(profile_id)] = screen.effort_row(profile_id)
        for profile_id in models.unoffered:
            ids[models.title(profile_id)] = screen.model_row(profile_id)
    return ids


def is_drawn(app, title: str) -> bool:  # noqa: ANN001
    return row_id(app, title) in {row.id for row in rows(app)}


def row(app, title: str) -> DrawnRow:  # noqa: ANN001
    wanted = row_id(app, title)
    matching = [row for row in rows(app) if row.id == wanted]
    assert len(matching) == 1, f"expected exactly one {title} row, drew {rows(app)}"
    return matching[0]


def reading(app, title: str) -> str:  # noqa: ANN001
    """What the row says, under the setting's full title: `Claude Remote Control · on`."""
    return f"{title} · {row(app, title).word}"


def highlighted(app) -> str | None:  # noqa: ANN001
    """The id of the row the cursor is on."""
    choices = app.screen.query_one("#choices", OptionList)
    at = choices.highlighted
    return None if at is None else str(choices.get_option_at_index(at).id)


async def move_to(app, pilot, title: str) -> None:  # noqa: ANN001
    """Walk the cursor onto the row, as the owner does."""
    wanted = row_id(app, title)
    order = [row.id for row in rows(app)]
    while (at := highlighted(app)) != wanted:
        await pilot.press("down" if order.index(at) < order.index(wanted) else "up")
        await pilot.pause()


async def press(app, pilot, title: str) -> None:  # noqa: ANN001
    await move_to(app, pilot, title)
    await pilot.press("enter")
    await pilot.pause()


def strip_lines(app) -> list[str]:  # noqa: ANN001
    """The lines under the list, which are about the row the cursor is on."""
    return str(app.screen.query_one("#strip", Static).render()).splitlines()


def strip(app) -> str:  # noqa: ANN001
    """The same as one text, however it was wrapped."""
    return " ".join(" ".join(strip_lines(app)).split())


def told(app, title: str) -> str:  # noqa: ANN001
    """All the owner reads of the row the cursor is on: the reading, then the strip."""
    assert highlighted(app) == row_id(app, title), "the strip is about another row"
    whole = strip(app).replace(f"{title}: ", f"{title} · ", 1)
    return f"{reading(app, title)}\n{whole}"


async def read(app, pilot, title: str) -> str:  # noqa: ANN001
    """Rest the cursor on the row and read what is told of it."""
    choices = app.screen.query_one("#choices", OptionList)
    choices.highlighted = choices.get_option_index(row_id(app, title))
    await pilot.pause()
    return told(app, title)
