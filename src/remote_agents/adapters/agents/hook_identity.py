"""Which managed session a hook event belongs to, when the hook does not run in the pane (DEC-126).

A Claude hook runs as a child of the agent in the managed pane, so the session variable the pane
was launched with names its session. A Codex hook does not: Codex runs every turn in one
app-server daemon per `CODEX_HOME`, the pane is only a client of it, and the daemon spawns the
hook. The daemon carries the environment of whichever pane started it -- measured on 2026-10-13,
when the `~/.codex` daemon an obsidian-wiki pane had started on 10-08 was still filing an
engineering-skills session's asks under the obsidian-wiki session four days after it ended.

So for such a provider the service writes a **roster** of its live managed sessions, and the
hook names its session from what the payload says instead: the provider's own thread id and the
folder the turn runs in. The rule, in order:

1. a thread the pane of a live session has said it shows (`thread_binding`) is that session's;
   one that no pane shows is nobody's, and a sub-agent's is its parent's;
2. otherwise a thread id equal to a session's `resume_source_id` is that session's, folder or not
   -- a resumed conversation began before its session did, so only the exact id can claim it --
   until its pane has said it shows another;
3. otherwise, among the sessions working in the payload's folder whose `created_at` is no later
   than the thread's own creation time, the latest -- a session's thread is minted at its launch,
   after its record, so of the sessions sharing a folder it is the newest one older than it;
4. otherwise, when exactly one session works in that folder, that one -- a thread the time rule
   cannot place (an older thread reopened inside the pane, an id with no time in it) still has
   only one session it can belong to;
5. otherwise nobody's, and the hook writes nothing.

The thread's creation time is read from the id itself: Codex mints version-7 UUIDs (RFC 9562),
whose first 48 bits are the Unix time in milliseconds. An id of any other shape has no time.

**What rules 3 and 4 cannot tell apart.** Nothing in a payload ties a thread to the pane that
opened it, so the folder and the time are evidence, not proof. Until the service has asked the
panes (`application.thread_rebinding`), a few seconds after a thread appears or as long as a pane
is busy:

- a Codex the owner starts by hand in a folder where a managed Codex session is live shares the
  daemon, and its threads are filed under that session;
- with two managed sessions in one folder, a thread the older one opens after the newer one
  started (a `/new`, a reviewer or subagent thread) is filed under the newer one, and one the
  time rule cannot place is filed under neither.

So a mark filed here says only that a pane may have moved. No control addresses one.

Each is narrower than what it replaced: every Codex event on the host filed under whichever pane
happened to start the daemon (DEC-126 records the trade).

Nothing here names a provider (DEC-122): which hooks get a roster is each vertical's licence's
answer, read by the service, and the hook only asks whether a roster for its own hook name
exists. Stdlib only, because the hook imports this on every turn of every session on the host.

The payload's folder is compared here and never written anywhere (DEC-013 clause 2).
"""

from __future__ import annotations

import fcntl
import json
import os
import stat
import tempfile
from collections.abc import Iterable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from remote_agents.ports.private_directory import open_private_directory
from remote_agents.ports.session_identity import safe_session_id

if TYPE_CHECKING:
    # Annotations only: the hook imports this module on every turn, and the port is the
    # service's side of it.
    from remote_agents.ports.hook_roster import RosterSession

#: Beside the turn markers' directory, never among the records: the drain reads only the spool's
#: top-level `*.json`, and a roster there would be read as a record.
ROSTER_DIRECTORY = "identity"

#: The roster's own bound. A host runs a handful of sessions; a file this size is not a roster.
_MAXIMUM_ROSTER_BYTES = 262_144

_HEX = frozenset("0123456789abcdef")


@dataclass(frozen=True, slots=True)
class RosterEntry:
    """One live managed session (`notifiable`) a payload-identified hook may belong to."""

    session_id: str
    workspace: str
    """The folder the session's agent works in, as `os.path.realpath` answers it."""
    created_at: datetime
    resume_source_id: str | None = None
    """The provider conversation this session resumed, when it resumed one."""
    conversation_id: str | None = None
    """The provider conversation this session owns, including a fresh derived root."""


@contextmanager
def publishing_rosters(activity_directory: Path, *, retiring: bool = False):
    """The installed publisher holds a shared lease for its entire lifetime.

    A downgrade needs exclusive access even between two writes of the empty roster.
    Lock the spool, since each published file is replaced atomically.
    """
    fd = os.open(activity_directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        mode = fcntl.LOCK_EX if retiring else fcntl.LOCK_SH
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def roster_path(activity_directory: Path, hook_name: str) -> Path:
    """Where the roster for one hook name lives under the spool."""
    return activity_directory / ROSTER_DIRECTORY / f"{hook_name}.json"


def thread_created_at(thread_id: object) -> datetime | None:
    """The creation time a version-7 UUID carries, or None for any other value."""
    if not isinstance(thread_id, str) or len(thread_id) != 36:
        return None
    if [len(part) for part in thread_id.split("-")] != [8, 4, 4, 4, 12]:
        return None
    digits = thread_id.replace("-", "").lower()
    if not set(digits) <= _HEX or digits[12] != "7" or digits[16] not in "89ab":
        return None
    return datetime.fromtimestamp(int(digits[:12], 16) / 1000, UTC)


def _resolve_conversation(
    conversation: object, entries: tuple[RosterEntry, ...], activity_directory: Path | None
) -> str | None:
    """Resolve an exact payload conversation to its verified current live owner.

    The roster may list more than one live alias after adoption; the private conversation-owner
    binding is authoritative then. Without a binding, one exact roster entry is enough; two or
    more exact entries are ambiguous and refuse rather than guessing by age.
    """
    conversation_id = safe_session_id(conversation)
    if conversation_id is None:
        return None
    exact = [entry for entry in entries if entry.conversation_id == conversation_id]
    if not exact:
        return None
    owner = None
    if activity_directory is not None:
        from remote_agents.adapters.agents.turn_markers import FileConversationOwners

        owner = FileConversationOwners(activity_directory).owner(conversation_id)
    if owner is not None:
        return owner if any(entry.session_id == owner for entry in exact) else None
    return exact[0].session_id if len(exact) == 1 else None


@dataclass(frozen=True, slots=True)
class _Said:
    """What the binding store knows of a thread: its live session, its parent, the live session
    whose pane left it, or none of them, for one that no pane has shown."""

    session_id: str | None = None
    parent: str | None = None
    left_by: str | None = None


def _said_by_a_pane(
    thread_id: str, entries: tuple[RosterEntry, ...], activity_directory: Path | None
) -> _Said | None:
    """None when nothing is known, or the store cannot be trusted: a hook then places by folder."""
    if activity_directory is None:
        return None
    from remote_agents.adapters.agents.thread_binding import (
        UntrustedBinding,
        aside,
        bound_session,
        left_by,
    )
    from remote_agents.ports.thread_binding import FOREIGN

    live = {entry.session_id for entry in entries}
    try:
        owner = bound_session(activity_directory, thread_id)
        if owner in live:
            return _Said(session_id=owner)
        why = aside(activity_directory, thread_id)
        if why is None:
            left = left_by(activity_directory, thread_id)
            return _Said(left_by=left) if left in live else None
        if why == FOREIGN:
            return _Said()
        owner = bound_session(activity_directory, why)
        return _Said(session_id=owner if owner in live else None, parent=why)
    except (OSError, UntrustedBinding):
        return None


def _resumed(
    thread_id: str, entries: tuple[RosterEntry, ...], activity_directory: Path | None
) -> list[RosterEntry]:
    """The sessions launched on this conversation whose pane has not said it shows another."""
    found = [entry for entry in entries if entry.resume_source_id == thread_id]
    if not found or activity_directory is None:
        return found
    from remote_agents.adapters.agents.thread_binding import FileThreadBindings

    bindings = FileThreadBindings(activity_directory)
    proven = {entry.session_id: bindings.proven(entry.session_id) for entry in found}
    return [
        entry
        for entry in found
        if (said := proven[entry.session_id]) is None or said.thread == thread_id
    ]


def resolve(
    thread_id: object,
    cwd: object,
    roster: Iterable[RosterEntry],
    *,
    require_exact: bool = False,
    conversation_only: bool = False,
    activity_directory: Path | None = None,
) -> str | None:
    """Resolve hook evidence, or an exact binding when a tool shell can change folders.

    A hook takes what a pane has said, then the folder/time bootstrap. A handoff must instead
    name exactly one live roster entry, by its recorded resume id or by a thread its pane named
    (`thread_binding`). Two entries claiming the thread refuse. A binding to a session off the
    roster claims nothing, so a later session can resume that thread. An untrusted binding store
    refuses every thread, a resumed one too: nothing it holds can be ruled out as a second claim.
    A mark or a running turn that the pane has not answered for (`speaks_against`) can invalidate
    a binding, but cannot establish one: their own hook attribution uses the same folder/time
    heuristic. Fresh conversations without a binding refuse, including their first cross-repo
    call. A report of the destination is never identity evidence.

    `conversation_only` refuses every fallback and requires an exact current conversation
    owner, for v2 payload events and their tool shells across adoption.
    """
    if safe_session_id(thread_id) is None:
        return None
    entries = tuple(roster)
    if conversation_only:
        return _resolve_conversation(thread_id, entries, activity_directory)
    if require_exact:
        from remote_agents.adapters.agents.thread_binding import (
            UntrustedBinding,
            bound_session,
            speaks_against,
        )
        from remote_agents.adapters.agents.turn_markers import (
            FileConversationMarks,
            FileTurnMarkers,
            UntrustedMark,
        )

        try:
            bound = (
                None if activity_directory is None else bound_session(activity_directory, thread_id)
            )
        except UntrustedBinding:
            return None
        claimants = {entry.session_id for entry in _resumed(thread_id, entries, activity_directory)}
        if any(entry.session_id == bound for entry in entries):
            claimants.add(bound)
        if len(claimants) != 1:
            return None
        session_id = next(iter(claimants))
        turns = None if activity_directory is None else FileTurnMarkers(activity_directory)
        marks = None if activity_directory is None else FileConversationMarks(activity_directory)
        try:
            current = None if marks is None else marks.latest_strict_entry(session_id)
        except UntrustedMark:
            # A mark that cannot be read is not "no mark": it might name another thread.
            return None
        owner = None if turns is None else turns.owner(session_id)
        # Marks are vetoes only; they cannot select one of two recorded owners. An ended
        # turn's retained conversation can still agree with the persisted launch binding.
        try:
            for named, written_at in (current or (None, None), (owner, None)):
                if named is not None and speaks_against(
                    activity_directory, session_id, thread_id, named, written_at
                ):
                    return None
        except (OSError, UntrustedBinding):
            return None
        return session_id
    conversations = [entry for entry in entries if entry.conversation_id == thread_id]
    if conversations:
        return _resolve_conversation(thread_id, entries, activity_directory)
    said = _said_by_a_pane(thread_id, entries, activity_directory)
    if said is not None and said.session_id is not None:
        return said.session_id
    resumed = _resumed(thread_id, entries, activity_directory)
    if resumed:
        return resumed[0].session_id if len(resumed) == 1 else None
    if said is not None and said.left_by is not None:
        return said.left_by
    if said is not None:
        if said.parent is None:
            return None
        return resolve(said.parent, cwd, entries, activity_directory=activity_directory)
    # Absolute only: `realpath` would resolve a relative folder against the hook's own.
    if not isinstance(cwd, str) or not os.path.isabs(cwd):
        return None
    try:
        workspace = os.path.realpath(cwd)
    except (OSError, ValueError):
        return None
    here = [entry for entry in entries if entry.workspace == workspace]
    minted = thread_created_at(thread_id)
    older = [entry for entry in here if minted is not None and entry.created_at <= minted]
    if older:
        return max(older, key=lambda entry: entry.created_at).session_id
    if len(here) == 1:
        return here[0].session_id
    return None


def note_unplaced(
    activity_directory: Path, thread_id: object, cwd: object, roster: Iterable[RosterEntry]
) -> None:
    """Keep a sign of a thread `resolve` could place in no one session of its folder.

    One older than every session there, so one of their panes may have reopened it. The service
    asks them; nothing is filed meanwhile.
    """
    if safe_session_id(thread_id) is None or not isinstance(cwd, str) or not os.path.isabs(cwd):
        return
    from remote_agents.adapters.agents.thread_binding import UntrustedBinding, add_sign

    entries = tuple(roster)
    try:
        workspace = os.path.realpath(cwd)
        here = [entry for entry in entries if entry.workspace == workspace]
        if here and _said_by_a_pane(thread_id, entries, activity_directory) is None:
            add_sign(activity_directory, thread_id, here[0].session_id)
    except (OSError, ValueError, UntrustedBinding):
        return


class _Untrusted:
    """What `inspect_roster` answers for a roster file that is there and cannot be trusted."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "UNTRUSTED"


UNTRUSTED = _Untrusted()


def read_roster(path: Path) -> tuple[RosterEntry, ...] | None:
    """The roster at `path`: None when there is none, `()` when it cannot be trusted.

    The two answers mean different things to the hook. None means the service never wrote one,
    so the hook keeps the environment rule it had. An empty tuple means the service has spoken
    and names nobody -- which is also the answer for a file that is not the service's: a
    symlink, a pipe or anything else that is not a regular file, a file others may read or
    write, one owned by someone else, or one that does not parse. Failing closed costs a
    notification; failing open is the incident this module exists to end.
    """
    found = inspect_roster(path)
    return () if found is UNTRUSTED else found


def inspect_roster(path: Path) -> tuple[RosterEntry, ...] | _Untrusted | None:
    """The roster at `path`, keeping apart what `read_roster` folds together.

    None when there is none; `UNTRUSTED` for a file that is there and cannot be trusted, on
    every ground `read_roster` names; otherwise its entries, `()` when the service listed no
    session. The hook needs only "names nobody" for the last two. `remote-agents session-id`
    needs them apart: beside an untrusted roster it cannot tell a daemon shell from any other,
    beside an empty one it can (DEC-128).
    """
    try:
        # Non-blocking, because opening a pipe for reading waits for a writer, and this runs in
        # every Codex turn; the regular-file check below then refuses it.
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        return UNTRUSTED
    try:
        status = os.fstat(descriptor)
        if (
            not stat.S_ISREG(status.st_mode)
            or status.st_mode & 0o077
            or status.st_uid != os.geteuid()
        ):
            return UNTRUSTED
        raw = os.read(descriptor, _MAXIMUM_ROSTER_BYTES + 1)
    except OSError:
        return UNTRUSTED
    finally:
        os.close(descriptor)
    if len(raw) > _MAXIMUM_ROSTER_BYTES:
        return UNTRUSTED
    try:
        document = json.loads(raw)
    except (UnicodeDecodeError, ValueError, RecursionError):
        # Nesting past the parser's depth raises `RecursionError`, not `ValueError`.
        return UNTRUSTED
    sessions = document.get("sessions") if isinstance(document, dict) else None
    if not isinstance(sessions, list):
        return UNTRUSTED
    entries = []
    for item in sessions:
        entry = _entry(item)
        if entry is None:
            # One bad entry makes the whole file untrustworthy: a partial roster would let the
            # time rule hand a thread to the wrong session in the same folder.
            return UNTRUSTED
        entries.append(entry)
    return tuple(entries)


def _entry(item: object) -> RosterEntry | None:
    if not isinstance(item, dict):
        return None
    session_id = safe_session_id(item.get("session_id"))
    workspace = item.get("workspace")
    resumed = item.get("resume_source_id")
    conversation = item.get("conversation_id")
    created = item.get("created_at")
    if session_id is None or not isinstance(workspace, str) or not workspace:
        return None
    if resumed is not None and not isinstance(resumed, str):
        return None
    if conversation is not None and not isinstance(conversation, str):
        return None
    try:
        created_at = datetime.fromisoformat(created) if isinstance(created, str) else None
    except ValueError:
        return None
    if created_at is None or created_at.tzinfo is None:
        return None
    return RosterEntry(session_id, workspace, created_at, resumed, conversation)


def write_roster(path: Path, entries: Iterable[RosterEntry]) -> None:
    """Replace the roster at `path` atomically, owner-only, creating its directory owner-only.

    Through `open_private_directory`, never a plain `mkdir(parents=True)`: that would make a
    missing spool directory with the umask's mode, and refuse nothing standing in for it as a
    link -- the spool directory this roster sits under is the one every hook writes into.
    """
    if open_private_directory(path.parent) is None:
        raise OSError(f"refusing to write a roster through a link or a shared directory: {path}")
    document = {
        "sessions": [
            {
                "session_id": entry.session_id,
                "workspace": entry.workspace,
                "created_at": entry.created_at.isoformat(),
                "resume_source_id": entry.resume_source_id,
                "conversation_id": entry.conversation_id,
            }
            for entry in entries
        ]
    }
    encoded = json.dumps(document).encode("utf-8")
    if len(encoded) > _MAXIMUM_ROSTER_BYTES:
        # Every hook would read it as naming nobody, silencing the provider; say so here instead.
        raise ValueError(f"a roster of {len(encoded)} bytes is past what a hook will read")
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".roster-", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


class FileHookRoster:
    """The service's side: write each hook's roster under the spool, folders made real (DEC-126)."""

    def __init__(self, activity_directory: Path) -> None:
        self._activity_directory = activity_directory

    def write(self, hook_name: str, sessions: Sequence[RosterSession]) -> None:
        """Replace `hook_name`'s roster with `sessions`, each folder as `realpath` answers it."""
        write_roster(
            roster_path(self._activity_directory, hook_name),
            (
                RosterEntry(
                    session.session_id,
                    os.path.realpath(session.workspace),
                    session.created_at,
                    session.resume_source_id,
                    session.conversation_id,
                )
                for session in sessions
            ),
        )
