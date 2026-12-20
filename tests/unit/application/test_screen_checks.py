"""The service pass that checks each new agent version's screens and tells the owner once.

A check is keyed by (agent, agent version, remote-agents version): an unseen key runs one
check, a seen one runs none. A FAIL is told once; a later PASS for the same agent resolves it.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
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
    NO_COMPOSER,
    NO_RECIPE,
    NOT_ON_THIS_PLATFORM,
    STOPPED,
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
        self.clock = [NOW]

    def later(self, delta: timedelta) -> None:
        self.clock[0] += delta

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
            now=lambda: self.clock[0],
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
    alert = ScreenCheckAlert("codex", "Codex", "0.175.0", "0.77.0", Path("/c"), "idle")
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
    rig.later(timedelta(hours=6))
    await rig.run()
    assert len(checker.calls) == 2, "nothing was learned, so a later pass checks again"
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


# --- the program the alias runs today (BL-155) ---------------------------------------------

from dataclasses import replace  # noqa: E402

from remote_agents.ports.provider_descriptor import (  # noqa: E402
    DeclaredProgram,
    ProfilePrograms,
)

_SECOND_SCREENS = ProviderDescriptor(
    ProfileId("two"),
    glyph="x",
    name="Second Program",
    composer=_COMPOSER,
    screen_check=ScreenCheck(opening_keys=("Escape",)),
)
#: One alias, two programs, as the cursor vertical declares them: its own needs a login, the
#: other is checked with its own screens. Neither is named by the pass; the patterns tell.
_TWO = replace(
    _descriptor("two", "First Program", None),
    programs=ProfilePrograms(
        own="first",
        own_label="First",
        others=(DeclaredProgram("second", "Second", _SECOND_SCREENS, version_line=r"second \d"),),
        launches="second",
        own_version_line=r"\d{4}\.\d{2}\.\d{2}-[0-9a-f]+\Z",
    ),
)


class TwoProgramRig(Rig):
    def __init__(self, checker: Checker, line: str, version: str) -> None:
        super().__init__(checker, {"two": version})
        self.line = line

    def installed(self) -> dict[str, InstalledAgent]:
        return {"two": InstalledAgent(Path("/bin/two"), self.versions["two"], self.line)}

    def build(self) -> ScreenCheckPass:
        return replace_descriptors(super().build(), (_TWO,))


def replace_descriptors(built: ScreenCheckPass, descriptors) -> ScreenCheckPass:
    built._descriptors = descriptors
    return built


async def test_an_alias_running_the_other_program_is_checked_with_that_program_s_screens():
    rig = TwoProgramRig(Checker({}), "second 2.0.15 (abc) [unified]", "2.0.15")
    await rig.run()
    assert rig.checker.calls == [("two", "2.0.15")]
    record = rig.ledger.records["two"]
    assert record.outcome is ScreenCheckOutcome.PASS
    assert record.agent_name == "Second Program" and record.agent_version == "2.0.15"


async def test_a_failure_of_the_other_program_names_it_in_the_notice() -> None:
    rig = TwoProgramRig(Checker({"two": _FAIL}), "second 2.0.16 (abc)", "2.0.16")
    await rig.run()
    assert [(a.name, a.version) for a in rig.alerts] == [("Second Program", "2.0.16")]
    assert "Second Program 2.0.16" in screen_check_notice(rig.alerts[0])


async def test_the_check_reads_the_other_program_with_its_own_recipe() -> None:
    seen = []

    class Seeing(Checker):
        def check(self, descriptor, executable, version):
            seen.append((descriptor.name, descriptor.screen_check))
            return super().check(descriptor, executable, version)

    rig = TwoProgramRig(Seeing({}), "second 2.0.15", "2.0.15")
    await rig.run()
    assert seen == [("Second Program", _SECOND_SCREENS.screen_check)]


async def test_an_alias_running_its_own_program_is_not_checked_for_its_login() -> None:
    rig = TwoProgramRig(Checker({}), "2026.12.04-3564be9", "2026.12.04-3564be9")
    await rig.run()
    assert rig.checker.calls == []
    record = rig.ledger.records["two"]
    assert record.outcome is ScreenCheckOutcome.NOT_CHECKED
    assert record.reason == "needs a login"
    assert rig.alerts == []


async def test_an_alias_whose_program_cannot_be_told_is_not_checked_never_failed() -> None:
    rig = TwoProgramRig(Checker({}), "something 9.9", "9.9")
    await rig.run()
    assert rig.checker.calls == []
    record = rig.ledger.records["two"]
    assert record.outcome is ScreenCheckOutcome.NOT_CHECKED
    assert "could not be told" in record.reason
    assert rig.alerts == []


def test_doctor_names_the_program_it_checked_where_the_alias_runs_several() -> None:
    from remote_agents.application.doctor import screen_check_lines

    record = ScreenCheckRecord(
        "two", "2.0.15", "0.87.0", ScreenCheckOutcome.PASS, NOW, agent_name="Second Program"
    )
    lines = screen_check_lines({"two": record}, checkable=("two",), unchecked={})
    assert lines["two"].startswith("Second Program 2.0.15: PASS")


async def test_switching_the_alias_away_from_a_failed_program_retracts_its_notice() -> None:
    rig = TwoProgramRig(Checker({"two": _FAIL}), "second 2.0.16 (abc)", "2.0.16")
    await rig.run()
    assert len(rig.alerts) == 1 and rig.resolved == []
    rig.line, rig.versions["two"] = "2026.12.04-3564be9", "2026.12.04-3564be9"
    await rig.run()
    assert rig.resolved == ["two"]
    assert rig.ledger.records["two"].outcome is ScreenCheckOutcome.NOT_CHECKED
    await rig.run()
    assert rig.resolved == ["two"], "retracted once, not every pass"


async def test_a_program_that_cannot_be_told_after_a_failure_retracts_its_notice() -> None:
    rig = TwoProgramRig(Checker({"two": _FAIL}), "second 2.0.16 (abc)", "2.0.16")
    await rig.run()
    rig.line = "something else"
    await rig.run()
    assert rig.resolved == ["two"]


async def test_the_notice_names_the_step_that_failed() -> None:
    rig = TwoProgramRig(Checker({"two": _FAIL}), "second 2.0.16 (abc)", "2.0.16")
    await rig.run()
    (alert,) = rig.alerts
    assert alert.step == "idle"
    assert "the idle step" in screen_check_notice(alert)
    await rig.run()  # offered again from the record, with the same step
    assert rig.alerts[-1].step == "idle"


async def test_a_declaration_that_cannot_be_matched_costs_its_agent_only() -> None:
    broken = replace(
        _TWO,
        programs=replace(_TWO.programs, own_version_line="("),  # not a pattern
    )
    rig = TwoProgramRig(Checker({}), "2026.12.04-3564be9", "2026.12.04-3564be9")
    rig.build = lambda: replace_descriptors(Rig.build(rig), (broken, DESCRIPTORS[0]))
    rig.versions["codex"] = "0.174.0"
    rig.installed = lambda: {
        "two": InstalledAgent(Path("/bin/two"), "2026.12.04-3564be9", "2026.12.04-3564be9"),
        "codex": InstalledAgent(Path("/bin/codex"), "0.174.0"),
    }
    await rig.run()
    assert rig.checker.calls == [("codex", "0.174.0")]


# -- a check that cannot change is not retried; one that can waits six hours (Task 4.1) ----


@pytest.mark.parametrize("reason", [NO_RECIPE, NOT_ON_THIS_PLATFORM, NO_COMPOSER])
async def test_a_reason_that_cannot_change_is_not_checked_again_while_the_versions_hold(
    reason: str,
) -> None:
    checker = Checker({"codex": ScreenCheckResult(ScreenCheckOutcome.NOT_CHECKED, reason)})
    rig = Rig(checker, {"codex": "1"})
    await rig.run()
    assert len(checker.calls) == 1

    for _ in range(30):
        rig.later(timedelta(hours=1))
        await rig.run()

    assert len(checker.calls) == 1, "the hourly pass started an agent for an answer it knew"


@pytest.mark.parametrize("change", ["agent", "own"])
@pytest.mark.parametrize("reason", [NO_RECIPE, NOT_ON_THIS_PLATFORM, NO_COMPOSER])
async def test_a_reason_that_cannot_change_is_checked_again_when_a_version_changes(
    reason: str, change: str
) -> None:
    checker = Checker({"codex": ScreenCheckResult(ScreenCheckOutcome.NOT_CHECKED, reason)})
    rig = Rig(checker, {"codex": "1"})
    await rig.run()

    if change == "agent":
        rig.versions["codex"] = "2"
    else:
        rig.own = "0.78.0"
    await rig.run()

    assert len(checker.calls) == 2


async def test_any_other_not_checked_waits_six_hours() -> None:
    checker = Checker(
        {"codex": ScreenCheckResult(ScreenCheckOutcome.NOT_CHECKED, "tmux new-session failed")}
    )
    rig = Rig(checker, {"codex": "1"})
    await rig.run()

    for _ in range(5):
        rig.later(timedelta(hours=1))
        await rig.run()
    assert len(checker.calls) == 1, "tried again before six hours had passed"

    rig.later(timedelta(hours=1))
    await rig.run()
    assert len(checker.calls) == 2


async def test_a_check_stopped_with_the_service_is_run_again_at_the_next_start() -> None:
    checker = Checker({"codex": ScreenCheckResult(ScreenCheckOutcome.NOT_CHECKED, STOPPED)})
    rig = Rig(checker, {"codex": "1"})
    await rig.run()
    checker.results.pop("codex")

    await rig.run()

    assert len(checker.calls) == 2
    assert rig.ledger.records["codex"].outcome is ScreenCheckOutcome.PASS


async def test_a_recorded_pass_for_the_current_versions_resolves_its_notice_each_pass() -> None:
    """A restart between the passing check and its notice's removal loses the in-memory
    resolution; the recorded PASS is read again, and nothing is started for it."""
    checker = Checker({})
    rig = Rig(checker, {"codex": "1"})
    rig.ledger.write(
        ScreenCheckRecord(
            profile="codex",
            agent_version="1",
            remote_agents_version=rig.own,
            outcome=ScreenCheckOutcome.PASS,
            checked_at=NOW,
        )
    )

    await rig.run()
    await rig.run()

    assert checker.calls == []
    assert rig.resolved == ["codex", "codex"]
