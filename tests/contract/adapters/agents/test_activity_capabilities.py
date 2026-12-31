"""The provider-level activity contract the notification pipeline may rely on."""

from remote_agents.adapters.agents.registry import (
    activity_source_of,
    ask_cards,
    profile_reported_kinds,
    profiles_watched_by_title,
    reported_kinds_of,
)
from remote_agents.ports.agent_activity import ActivityKind, ActivitySource


def test_claude_is_hook_exclusive() -> None:
    assert activity_source_of("claude") is ActivitySource.HOOK_EXCLUSIVE


def test_the_retired_second_claude_spelling_is_unobserved_rather_than_hook_exclusive() -> None:
    """A retired id claims no capability, and this is the safe direction to fall.

    `claude-remote` was hook-exclusive while it existed, being the same binary with the same
    hooks. Retired, it declares nothing — and `UNOBSERVED` is the right answer rather than an
    unlucky default: a *stored* session can still name it (migration 13 rewrites the records,
    but an old pane mark or log line can carry it), and treating such a session as
    hook-exclusive would mean the pipeline waited for hook reports about an agent no launch
    can produce, instead of falling back to observing the pane.
    """
    assert activity_source_of("claude-remote") is ActivitySource.UNOBSERVED
    assert reported_kinds_of("claude-remote") == set()


def test_codex_is_hybrid_until_its_hook_reports() -> None:
    assert activity_source_of("codex") is ActivitySource.HYBRID
    assert reported_kinds_of("codex") == {
        ActivityKind.COMPLETED,
        ActivityKind.PAUSED,
        ActivityKind.NEEDS_ANSWER,
    }
    assert ActivityKind.LIMIT_REACHED not in reported_kinds_of("codex")
    assert ActivityKind.OUTPUT_LIMIT not in reported_kinds_of("codex")


def test_opencode_reports_through_its_own_plugin() -> None:
    """Hook-exclusive since 2026-09-06, and the two kinds its measured events can carry.

    This assertion used to read `UNOBSERVED`, with a docstring accepting that as the honest
    state after the pane-digest watch was retired. The acceptance was honest and the reasoning
    was incomplete: nothing observed OpenCode because nobody had measured what OpenCode
    publishes, not because it publishes nothing. `docs/acceptance-2026-09-06-opencode-activity.md`
    measured it, and a generated plugin now reports `session.idle` and `permission.asked`.

    Neither limit kind is claimed. That part of the old reasoning survives unchanged: OpenCode
    has no `StopFailure` equivalent, and a rate limit is not something to guess from a pane.
    """
    assert activity_source_of("opencode") is ActivitySource.HOOK_EXCLUSIVE
    assert reported_kinds_of("opencode") == {
        ActivityKind.COMPLETED,
        ActivityKind.PAUSED,
        ActivityKind.INTERRUPTED,
        ActivityKind.NEEDS_ANSWER,
        ActivityKind.MODEL_CHANGED,
    }
    assert ActivityKind.LIMIT_REACHED not in reported_kinds_of("opencode")
    assert ActivityKind.OUTPUT_LIMIT not in reported_kinds_of("opencode")


def test_grok_reports_a_finished_turn_a_cancelled_one_and_an_ask() -> None:
    """Observed by nothing from 2026-08-30, when the pane-digest watch retired, until 2026-10-09.

    That state was accepted on the footing OpenCode's had until somebody measured: nobody had
    looked. Then somebody did (`docs/acceptance-2026-10-08-cursor-user-stop-hook.md`): the
    user-level `stop` hook fires once per finished turn, so Cursor is hook-exclusive like
    OpenCode. Grok Build took the alias over on 2026-12-09, and since 2026-12-22 its permission
    prompts and its cancelled turns are reported too. It claims no limit kind: its limit stop is
    unmeasured (BL-112).
    """
    assert activity_source_of("cursor-agent") is ActivitySource.HOOK_EXCLUSIVE
    assert reported_kinds_of("cursor-agent") == frozenset(
        {
            ActivityKind.COMPLETED,
            ActivityKind.PAUSED,
            ActivityKind.INTERRUPTED,
            ActivityKind.NEEDS_ANSWER,
        }
    )


def test_the_title_watch_is_handed_exactly_the_hybrid_profiles() -> None:
    """What composition gives `CodexApprovalWatcher`: Codex and Antigravity, and no profile that
    reports alone.

    The watcher used to ask the port's table itself; since BL-050 it is handed this set, so a
    fold that lost Codex would silence its native approvals and one that gained a hook-exclusive
    profile would cost a tmux round trip per pass for a marker that profile never draws.
    """
    assert set(profiles_watched_by_title()) == {"codex", "agy"}
    assert set(ask_cards()) == {"agy"}, "Codex's pane is never read for an ask (DEC-063)"


def test_the_limit_watch_is_handed_each_profile_s_own_reported_kinds() -> None:
    """What composition gives `LimitScreenWatcher`, pinned as values, not against itself.

    Claude's kinds are the ones that matter most here: `LIMIT_REACHED` among them is what
    keeps the watch off Claude's pane, whose hook reports its own limit stops. Codex and Cursor
    claim no limit kind, so their limit is read off the pane.
    """
    assert profile_reported_kinds() == {
        "claude": frozenset(
            {
                ActivityKind.COMPLETED,
                ActivityKind.PAUSED,
                ActivityKind.INTERRUPTED,
                ActivityKind.LIMIT_REACHED,
                ActivityKind.OUTPUT_LIMIT,
                ActivityKind.NEEDS_ANSWER,
            }
        ),
        "codex": frozenset(
            {ActivityKind.COMPLETED, ActivityKind.PAUSED, ActivityKind.NEEDS_ANSWER}
        ),
        "opencode": frozenset(
            {
                ActivityKind.COMPLETED,
                ActivityKind.PAUSED,
                ActivityKind.INTERRUPTED,
                ActivityKind.NEEDS_ANSWER,
                ActivityKind.MODEL_CHANGED,
            }
        ),
        "cursor-agent": frozenset(
            {
                ActivityKind.COMPLETED,
                ActivityKind.PAUSED,
                ActivityKind.INTERRUPTED,
                ActivityKind.NEEDS_ANSWER,
            }
        ),
        "pi": frozenset({ActivityKind.COMPLETED, ActivityKind.INTERRUPTED}),
        # Its question is seen on the pane, and no hook tells of it.
        "agy": frozenset({ActivityKind.COMPLETED, ActivityKind.PAUSED, ActivityKind.INTERRUPTED}),
    }
