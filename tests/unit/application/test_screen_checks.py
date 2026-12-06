"""The service pass that checks each new agent version's screens and tells the owner once.

A check is keyed by (agent, agent version, remote-agents version): an unseen key runs one
check, a seen one runs none. A FAIL is told once; a later PASS for the same agent resolves it.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import pytest

from remote_agents.application.screen_checks import (
    InstalledAgent,
    ScreenCheckAlert,
    ScreenCheckPass,
    screen_check_notice,
)
from remote_agents.domain.models import ProfileId
from remote_agents.ports.provider_descriptor import ComposerScreen, ProviderDescriptor
from remote_agents.ports.screen_check import (
    ScreenCheck,
    ScreenCheckOutcome,
    ScreenCheckRecord,
    ScreenCheckResult,
)

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
_COMPOSER = ComposerScreen(composer=r"^> (?P<draft>.*)\Z")


def _descriptor(profile: str, name: str, recipe: ScreenCheck | None = ScreenCheck()):
    return ProviderDescriptor(
        ProfileId(profile), glyph="x", name=name, composer=_COMPOSER, screen_check=recipe
    )


DESCRIPTORS = (
    _descriptor("codex", "Codex"),
    _descriptor("claude", "Claude"),
    _descriptor("cursor-agent", "Cursor Agent", None),
)


class Ledger:
    def __init__(self) -> None:
        self.records: dict[str, ScreenCheckRecord] = {}

    def read(self) -> Mapping[str, ScreenCheckRecord]:
        return dict(self.records)

    def write(self, record: ScreenCheckRecord) -> None:
        self.records[record.profile] = record


class Checker:
    def __init__(self, results: dict[str, ScreenCheckResult | Exception | list]) -> None:
        self.results = results
        self.calls: list[tuple[str, str]] = []
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True

    def check(self, descriptor, executable, version):
        self.calls.append((str(descriptor.profile_id), version))
        result = self.results.get(
            str(descriptor.profile_id), ScreenCheckResult(ScreenCheckOutcome.PASS)
        )
        if isinstance(result, list):
            result = result.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


class Rig:
    def __init__(self, checker: Checker, versions: dict[str, str], own: str = "0.77.0") -> None:
        self.checker = checker
        self.ledger = Ledger()
        self.versions = versions
        self.own = own
        self.alerts: list[ScreenCheckAlert] = []
        self.resolved: list[str] = []

    def installed(self) -> dict[str, InstalledAgent]:
        return {
            profile: InstalledAgent(Path(f"/bin/{profile}"), version)
            for profile, version in self.versions.items()
        }

    async def notify(self, alert: ScreenCheckAlert) -> None:
        self.alerts.append(alert)

    async def resolve(self, profile: str) -> None:
        self.resolved.append(profile)

    async def run(self) -> None:
        await self.build().run_once()

    def build(self) -> ScreenCheckPass:
        return ScreenCheckPass(
            descriptors=DESCRIPTORS,
            installed=self.installed,
            checker=self.checker,
            ledger=self.ledger,
            own_version=self.own,
            notify=self.notify,
            resolve=self.resolve,
            now=lambda: NOW,
        )


_FAIL = ScreenCheckResult(
    ScreenCheckOutcome.FAIL, "never showed an empty composer within 60 s", "idle", Path("/c")
)


async def test_a_new_agent_version_is_checked_once() -> None:
    rig = Rig(Checker({}), {"codex": "0.174.0", "claude": "2.1.337"})
    await rig.run()
    assert rig.checker.calls == [("codex", "0.174.0"), ("claude", "2.1.337")]
    record = rig.ledger.records["codex"]
    assert (record.agent_version, record.remote_agents_version) == ("0.174.0", "0.77.0")
    assert record.outcome is ScreenCheckOutcome.PASS and record.checked_at == NOW
    await rig.run()
    assert len(rig.checker.calls) == 2, "the same key must not be checked again"
    rig.versions["codex"] = "0.175.0"
    await rig.run()
    assert rig.checker.calls[2:] == [("codex", "0.175.0")]


async def test_a_remote_agents_version_change_checks_again() -> None:
    rig = Rig(Checker({}), {"codex": "0.174.0"})
    await rig.run()
    rig.own = "0.77.1"
    await rig.run()
    assert rig.checker.calls == [("codex", "0.174.0"), ("codex", "0.174.0")]


async def test_a_failure_is_confirmed_once_then_offered_each_pass_until_resolved() -> None:
    """Checked twice before it is news; then offered to the notifier on every pass (which tells
    once, so a notice a restart lost is still sent) without running the agent again."""
    checker = Checker({"codex": _FAIL})
    rig = Rig(checker, {"codex": "0.175.0"})
    await rig.run()
    assert checker.calls == [("codex", "0.175.0")] * 2, "a FAIL is confirmed by one re-run"
    alert = ScreenCheckAlert("codex", "Codex", "0.175.0", "0.77.0", Path("/c"))
    assert rig.alerts == [alert]
    assert rig.resolved == []
    await rig.run()
    assert len(checker.calls) == 2, "a confirmed FAIL is not checked again for the same key"
    assert rig.alerts == [alert, alert]
    checker.results.pop("codex")
    rig.own = "0.77.1"
    await rig.run()
    assert rig.resolved == ["codex"]
    assert len(rig.alerts) == 2


async def test_a_failure_the_re_run_does_not_confirm_is_not_news() -> None:
    passed = ScreenCheckResult(ScreenCheckOutcome.PASS)
    rig = Rig(Checker({"codex": [_FAIL, passed]}), {"codex": "0.175.0"})
    await rig.run()
    assert rig.alerts == []
    assert rig.ledger.records["codex"].outcome is ScreenCheckOutcome.PASS


async def test_not_checked_is_recorded_without_a_notice_and_tried_again() -> None:
    result = ScreenCheckResult(ScreenCheckOutcome.NOT_CHECKED, "tmux new-session failed")
    checker = Checker({"codex": result})
    rig = Rig(checker, {"codex": "1"})
    await rig.run()
    assert rig.ledger.records["codex"].outcome is ScreenCheckOutcome.NOT_CHECKED
    assert rig.alerts == [] and rig.resolved == []
    checker.results.pop("codex")
    await rig.run()
    assert len(checker.calls) == 2, "nothing was learned, so the next pass checks again"
    assert rig.ledger.records["codex"].outcome is ScreenCheckOutcome.PASS


def test_a_stop_cancels_the_running_check() -> None:
    rig = Rig(Checker({}), {})
    rig.build().cancel()
    assert rig.checker.cancelled


async def test_a_check_that_raises_is_logged_and_the_next_agent_still_checked(caplog) -> None:
    rig = Rig(Checker({"codex": RuntimeError("tmux vanished")}), {"codex": "1", "claude": "2"})
    await rig.run()
    assert rig.checker.calls == [("codex", "1"), ("claude", "2")]
    assert "codex" not in rig.ledger.records, "an errored check is tried again next pass"
    assert "claude" in rig.ledger.records
    assert "tmux vanished" in caplog.text


async def test_cursor_is_never_checked_and_an_uninstalled_agent_is_skipped() -> None:
    rig = Rig(Checker({}), {"cursor-agent": "2026.12.04"})
    await rig.run()
    assert rig.checker.calls == []
    assert rig.ledger.records == {}


@pytest.mark.parametrize("captures", [Path("/s/codex-0.175.0"), None])
def test_the_notice_names_the_agent_its_version_and_where_the_screens_are(captures) -> None:
    text = screen_check_notice(ScreenCheckAlert("codex", "Codex", "0.175.0", "0.77.0", captures))
    assert text.startswith("⚠ Codex 0.175.0 changed its screen.")
    assert "remote-agents 0.77.0 can't read it" in text
    assert "messages to Codex sessions will be refused until remote-agents is updated" in text
    assert ("Screens saved in /s/codex-0.175.0." in text) is (captures is not None)
