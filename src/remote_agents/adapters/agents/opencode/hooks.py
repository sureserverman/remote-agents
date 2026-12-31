"""OpenCode's activity configuration: which file, which entry, which events.

The other providers name a settings file and a list of hook *event names*, and the shared
machinery writes one command group per event. OpenCode has no such mechanism: a third
party runs code inside OpenCode's process by naming an ES module in the config's top-level
`plugin` array, and that module subscribes to the event stream itself. So this provider's
declaration carries a `_PluginEntry` as well, and the machinery in
`adapters.agents.hook_settings` asks it which shape to write -- shared machinery asked rather
than copied, and the whole vertical behind one descriptor (DEC-070); what an installer owes a
retired event is DEC-051. The first draft of this line cited DEC-067, which is about whether a
provider *field* may be admitted and has nothing to say about settings-file shapes; a gate
evaluator caught it. The decision this file's existence rests on is DEC-076.

`INSTALLED_EVENTS` is therefore documentation of what the generated plugin subscribes to rather
than a set of keys anything writes. It is still the honest place for the list, and the
licence's `reports` claims only the kinds those events can carry.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType

from remote_agents.adapters.agents.hook_settings import _HookProvider, _PluginEntry
from remote_agents.adapters.agents.opencode.plugin import (
    LEGACY_PLUGIN_PATH,
    PLUGIN_MARKER,
    PLUGIN_RELATIVE_PATH,
    plugin_source,
)
from remote_agents.domain.models import SessionId
from remote_agents.domain.profiles import opencode_session_id
from remote_agents.ports.agent_activity import (
    ActivityKind,
    ActivitySource,
    BackgroundWork,
    background_work,
)
from remote_agents.ports.provider_descriptor import (
    EventLicence,
    HookIdentity,
    HookLicence,
    TurnEdge,
)

INSTALLED_EVENTS = (
    "session.idle",
    "session.execution.started",
    "session.execution.succeeded",
    "session.execution.interrupted",
    "session.execution.failed",
    "permission.asked",
    "form.created",
    "session.model.selected",
    "remote-agents.work.ended",
)
"""The records the generated plugin writes, by the event each is named for.

These are the wire names either handler acts on. v1 delivers two of them (`session.idle`,
`permission.asked`); v2 adds the turn edges, the two ways a turn ends without finishing, and the
form ask, all measured on 2.5.1 (`docs/acceptance-2026-12-14-opencode-events.md`), and the change
of a session's model (BL-200). `remote-agents.work.ended` is the one name OpenCode does not publish:
the plugin's own, for a paused session whose work ended with no turn after it. The two events that
the plugin only follows, `session.text.ended` and `experimental.job.updated`, write no record.

The licence below keys on normalized names, and the provider-contract test pins the mapping between
the two vocabularies, so a subscription that stops delivering fails there rather than going quiet.
`permission.replied` fired too and is deliberately absent: nothing here needs to know how the
owner answered, and the answer travels back through OpenCode's own surface rather than this pipe.
"""

RETIRED_EVENTS: tuple[str, ...] = ()
"""Declared empty from this provider's first commit rather than added when it first matters.

DEC-051. `_without_our_groups` sweeps what this installer owns *now or ever did*, so an event
dropped from `INSTALLED_EVENTS` with nowhere to go stops being inspected and is stranded on
every host that already installed it. The tuple existing from the start is what makes the first
removal a one-line edit instead of a discovery.

It is also the narrower claim for this provider than for the other two: OpenCode's events are
not keys in the operator's file at all -- one plugin entry covers both -- so retiring an event
here changes only what the generated plugin subscribes to. The declaration is kept anyway,
because the day this provider grows a second entry is not the day to remember the rule.
"""

PROVIDER = _HookProvider(
    "opencode",
    Path(".config/opencode/opencode.json"),
    INSTALLED_EVENTS,
    RETIRED_EVENTS,
    plugin=_PluginEntry(
        key="plugin",
        native_key="plugins",
        relative_path=PLUGIN_RELATIVE_PATH,
        marker=PLUGIN_MARKER,
        render=plugin_source,
        legacy_relative_path=LEGACY_PLUGIN_PATH,
    ),
)

#: What an OpenCode payload may contribute as DETAIL, and since when.
#:
#: The legacy idle event carries no final text. In v2 the plugin bounds the last text
#: event of the current root and passes it only with successful completion.
#: **An ask now carries the command, by the owner's decision of 2026-12-13.** DEC-076 refused
#: `patterns` and `metadata.command` -- the literal command -- for an OpenCode permission ask,
#: and the owner has since ruled that an OpenCode ask shows what is being approved, as Claude's
#: and Codex's do (OD-3 in the 2026-12-13 parity plan). The field is `resources[0]`, which the
#: measurement found on every v2 ask (`docs/acceptance-2026-12-14-opencode-events.md`), and it
#: is delivered as `detail`, the same bounded line Claude and Codex put a command in.
#: `save`, `source` and the request id stay out: the first is a glob over commands, the second
#: is internal addressing, and nothing here answers an ask.
#:
#: **A form ask carries its question**, from the first field's description and otherwise its
#: title. Its options are a menu and stay out, exactly as an `AskUserQuestion`'s options do for
#: Claude.
#:
#: What an OpenCode payload may contribute as an ASK CLASS. `permission.asked` only, and
#: `permission` only -- the one field the 2026-09-06 measurement licensed. `form.created` carries
#: no class: the table's classes are tools, and a form is not one.
#:
#: Read through `_plain_token` exactly as Codex's `tool_name` is, and for the same measured
#: reason: one sample, one value (`bash`, `shell`), so the value space is unverified and a token
#: carrying a space, a slash or a quote is not a tool class this project recognises.
#:
#: The narrowing here duplicates the plugin's own, deliberately. That code lives in the operator's
#: configuration directory where a hand-edit is possible, and the spool reads a file a different
#: process wrote; a boundary that trusts what it is handed because something upstream was careful
#: is not a boundary.


def _on_shared_server(activity_directory: Path, session_id: str) -> bool:
    """Whether the session has a place on the shared service, readable or not."""
    # Imported here: every OpenCode hook loads this module, and only `session-id` asks this.
    from remote_agents.adapters.agents.opencode.shared import binding_path

    try:
        session = SessionId.parse(session_id)
    except ValueError:
        return False
    return os.path.lexists(binding_path(activity_directory.parent, session))


def _paused_on_jobs(document: Mapping[str, object]) -> BackgroundWork | None:
    """The jobs that still run when a turn succeeds, as the plugin counted them, or None for a
    finish (docs/acceptance-paused-turns-opencode.md).

    OpenCode wakes the session by itself when one ends, so the woken turn's end is the finish.
    Counts that are absent, malformed or all zero are an end: a pause with nothing behind it would
    never finish.
    """
    if document.get("hook_event_name") != "session.execution.succeeded":
        return None
    work = background_work(document.get("background"))
    return work if work is not None and work.total > 0 else None


HOOK_LICENCE = HookLicence(
    events=MappingProxyType(
        {
            # The turn's two edges. `started` begins the marker and writes no record; the three
            # endings end it, and only a completion is announced. An interrupted or failed turn
            # is not "finished": nothing is queued into it, and a failed one is announced only
            # where it ends a pause. v1's
            # `session.idle` is the same ending on the older generation's name for it, and both
            # completions name the conversation a restart resumes.
            "session.execution.started": EventLicence(turn=TurnEdge.STARTS),
            "session.execution.succeeded": EventLicence(
                kind=ActivityKind.COMPLETED,
                turn=TurnEdge.ENDS,
                # The plugin supplies only the successful turn's bounded final text.
                detail_fields=("detail",),
            ),
            "session.execution.interrupted": EventLicence(
                kind=ActivityKind.INTERRUPTED, turn=TurnEdge.ENDS
            ),
            "session.execution.failed": EventLicence(
                turn=TurnEdge.ENDS, kind_when_paused=ActivityKind.INTERRUPTED
            ),
            "session.idle": EventLicence(kind=ActivityKind.COMPLETED, turn=TurnEdge.ENDS),
            "permission.asked": EventLicence(
                kind=ActivityKind.NEEDS_ANSWER,
                ask_fields=("permission",),
                detail_fields=("detail",),
            ),
            "form.created": EventLicence(
                kind=ActivityKind.NEEDS_ANSWER,
                detail_fields=("detail",),
            ),
            # The plugin writes the detail from the two models' names and nothing else.
            "session.model.selected": EventLicence(
                kind=ActivityKind.MODEL_CHANGED,
                detail_fields=("detail",),
            ),
            # The last job ended and no turn followed, as after a quiet cancel.
            "remote-agents.work.ended": EventLicence(kind=ActivityKind.COMPLETED, ends_pause=True),
        }
    ),
    # Both completions name OpenCode's own session, the conversation a restart resumes; the
    # plugin sends nothing for a sub-agent's session (`plugin.py`). The marker has already been
    # ended by the time this records, so a finishing turn leaves its own conversation behind
    # for the restart pass.
    # The start is here as well as both completions: a turn lost before it finishes still has
    # to leave the conversation a restart resumes, and OpenCode marks its first turn's start.
    conversation_events=(
        "session.execution.started",
        "session.idle",
        "session.execution.succeeded",
    ),
    source=ActivitySource.HOOK_EXCLUSIVE,
    # The same limit reasoning as Codex's, for the same reason: nothing in this stream tells a
    # rate limit from an ordinary finish, so neither limit kind is claimed.
    reports=frozenset(
        {
            ActivityKind.COMPLETED,
            ActivityKind.PAUSED,
            ActivityKind.INTERRUPTED,
            ActivityKind.NEEDS_ANSWER,
            ActivityKind.MODEL_CHANGED,
        }
    ),
    paused=_paused_on_jobs,
    identity=HookIdentity.PAYLOAD_CONVERSATION,
    conversation_root=opencode_session_id,
    conversation_variable="REMOTE_AGENTS_OPENCODE_SESSION",
    shell_variable="OPENCODE_SESSION_ID",
    on_shared_server=_on_shared_server,
    # v1's `session.idle` keeps its pane environment; v2 turn events name the root conversation.
    identity_events=(
        "session.execution.started",
        "session.execution.succeeded",
        "session.execution.interrupted",
        "session.execution.failed",
        "permission.asked",
        "form.created",
        "session.model.selected",
        "remote-agents.work.ended",
    ),
    # One server loads the plugin several times, and every copy delivers every v2 event.
    once_per_event_field="event_id",
    # v1 `session.idle` and v1 `permission.asked` (no payload session_id) are legacy pane events.
    pane_events=("session.idle", "permission.asked"),
)
"""What OpenCode's activity plugin may record (BL-050); the descriptor's `activity` is this
value. The event names are dotted, which is why a licence lists events as exact names rather
than reading them through the spool's plain-token guard."""
