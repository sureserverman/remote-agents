"""The sections of Settings, and the rows each one holds, for both surfaces (ARCH-07).

The bot draws a button for each section and the console a heading, so the list, its order and
the section a row belongs to are decided here once (DEC-043). A row is named by its kind and
never by an agent (DEC-122): the declared settings of one kind come from `Backend`, in registry
order.

What a row or a heading looks like is each surface's own. The words of a declared row are its
vertical's.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from remote_agents.application.backend import Backend
from remote_agents.application.limit_accounts import switched_accounts
from remote_agents.application.model_defaults import MODEL_EFFORT_TITLE
from remote_agents.application.permission_presets import PERMISSION_TITLE


class SectionKey(StrEnum):
    """What a section is called in code. The bot's stored buttons carry these values."""

    REMOTE = "remote"
    PERMISSIONS = "permissions"
    MODEL = "model"
    LIMITS = "limits"
    RECOVERY = "recovery"
    TERMINAL = "terminal"


class SettingKind(StrEnum):
    """One kind of row. A declared kind has as many rows as agents that declare it."""

    SESSION_DEFAULT = "session-default"
    HOST_SWITCH = "host-switch"
    HOST_PAIRING = "host-pairing"
    LAUNCH_PERMISSIONS = "launch-permissions"
    MODEL = "model"
    EFFORT = "effort"
    LIMITS_SOURCE = "limits-source"
    EARLY_RESET = "early-reset"
    RESUME_AFTER_LIMIT = "resume-after-limit"
    RESUME_INTERRUPTED = "resume-interrupted"
    ROLLOVER = "rollover"
    THEME = "theme"
    PROJECT_ORDER = "project-order"


SECTION_TITLES = MappingProxyType(
    {
        SectionKey.REMOTE: "Remote Control",
        SectionKey.PERMISSIONS: PERMISSION_TITLE,
        SectionKey.MODEL: MODEL_EFFORT_TITLE,
        SectionKey.LIMITS: "Usage limits",
        SectionKey.RECOVERY: "Recovery",
        SectionKey.TERMINAL: "This terminal",
    }
)


@dataclass(frozen=True, slots=True)
class SettingsSection:
    """One section: its rows by kind, in the order they are drawn.

    `wired` says whether this host has anything to set in it. `console_only` marks the settings
    of one terminal, which the bot has none of.
    """

    key: SectionKey
    rows: tuple[SettingKind, ...]
    wired: bool
    console_only: bool = False

    @property
    def title(self) -> str:
        return SECTION_TITLES[self.key]


def settings_sections(backend: Backend) -> tuple[SettingsSection, ...]:
    """Every section, in order. What is wired is read off `backend`; no provider is asked."""
    return (
        SettingsSection(
            SectionKey.REMOTE,
            (SettingKind.SESSION_DEFAULT, SettingKind.HOST_SWITCH, SettingKind.HOST_PAIRING),
            wired=bool(backend.remote_control_defaults)
            or bool(backend.host_remote_controls)
            or backend.host_pairing is not None,
        ),
        SettingsSection(
            SectionKey.PERMISSIONS,
            (SettingKind.LAUNCH_PERMISSIONS,),
            wired=backend.permission_presets is not None,
        ),
        SettingsSection(
            SectionKey.MODEL,
            (SettingKind.MODEL, SettingKind.EFFORT),
            wired=backend.model_defaults is not None,
        ),
        SettingsSection(
            SectionKey.LIMITS,
            (SettingKind.LIMITS_SOURCE, SettingKind.EARLY_RESET),
            wired=bool(switched_accounts(backend.limit_accounts))
            or backend.early_reset_notice is not None,
        ),
        SettingsSection(
            SectionKey.RECOVERY,
            (
                SettingKind.RESUME_AFTER_LIMIT,
                SettingKind.RESUME_INTERRUPTED,
                SettingKind.ROLLOVER,
            ),
            wired=any(
                port is not None
                for port in (
                    backend.resume_after_limit,
                    backend.resume_interrupted,
                    backend.auto_rollover,
                )
            ),
        ),
        SettingsSection(
            SectionKey.TERMINAL,
            (SettingKind.THEME, SettingKind.PROJECT_ORDER),
            wired=True,
            console_only=True,
        ),
    )
