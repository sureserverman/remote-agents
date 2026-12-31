"""The per-session "a turn started" markers, as small files in the activity spool (DEC-104).

Written by the agent hook (`activity_spool`), read and ended by the service under a pane's key
lock. A marker is a file named after the session under `<activity directory>/turns/`, and its
modification time is when the turn started. It holds little: the id the starting
agent gave its own session, from its hook payload -- an identifier, never anything typed. That
owner is what keeps an agent started inside a managed pane, which inherits the pane's session
id, from ending its parent's turn with its own `Stop`: a hook's end removes the marker only
when it comes from the owner, or when no owner is recorded. For an agent whose licence says
`keeps_its_terminal`, the number of the terminal session its hook ran in stands beside the id, and
its next conversation takes the marker over. The service's end, on a screen that
shows the turn over, is unconditional. The drain globs `*.json` at the top of the
spool, so this subdirectory is never read as a record. Antigravity and Grok are the two
measured licenses that set it (docs/acceptance-agy-hooks.md,
docs/acceptance-hook-terminal-sessions.md).

The hook side inherits the spool's rules, for the spool's reasons (see `activity_spool`'s
docstring): the name comes from the environment, so it is accepted only as a session id; the
directory is opened through `open_private_directory`, which refuses a link left where it
belongs; a marker is opened with `O_NOFOLLOW`, so a link planted at its name is refused rather
than written through; and nothing here raises -- every `OSError` answers "no marker". A lost
marker costs the relay the protection it adds and nothing more: without one it reads the screen
alone, which is its behaviour before this existed.

Beside the markers, `FileConversationMarks` keeps each session's own conversation under
`<activity directory>/conversations/`, written by the hook at a turn's start when its agent
owns the marker, and read by the resume after a restart. Its one known blind spot: an
interrupted turn fires no `Stop`, so if the owner interrupts, `/clear`s and submits before the
service has ended the stale marker on the screen's evidence, the new conversation's agent does
not own the turn and the mark keeps the previous conversation. No hook payload tells that
submit from a nested agent's, which must never win. `keeps_its_terminal` closes it for an agent
that was measured to allow it (Antigravity and Grok), Claude's `/clear` `SessionStart` with
`source: clear` closes it with `fresh_conversation`, and Codex's shared daemon keeps the blind
spot. See `docs/acceptance-hook-terminal-sessions.md` and `docs/acceptance-agy-hooks.md`.

`FileFinishedTurns`, under `<activity directory>/finished/`, records which turns of a provider
that names them (Grok's `promptId`) have already ended, so each completes once.
`FileClaimedEvents`, under `<activity directory>/events/`, records which events of a provider
that names those (OpenCode's `evt_` id) have already been taken, so each counts once.
"""

from __future__ import annotations

import hashlib
import os
import stat
from datetime import UTC, datetime
from pathlib import Path

from remote_agents.ports.private_directory import open_private_directory
from remote_agents.ports.session_identity import safe_session_id

TURNS_DIRECTORY = "turns"
CONVERSATIONS_DIRECTORY = "conversations"
STARTED_DIRECTORY = "started"
FINISHED_DIRECTORY = "finished"
EVENTS_DIRECTORY = "events"
CONVERSATION_OWNERS_DIRECTORY = "owners"
STEPS_DIRECTORY = "steps"

#: How old a session's step must be for the start of a turn to end it. A step younger than this can
#: be the new turn's own: an agent's plugin writes it at once, and its hook takes a moment to start.
_OWN_STEP_SECONDS = 2.0

#: Non-blocking, both: a read-only open of a FIFO planted at a marker's name waits for a writer,
#: and a hook waiting there hangs the owner's live session. On a regular file it changes nothing.
_FLAGS = os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, "O_CLOEXEC", 0)
_CREATE = os.O_RDWR | os.O_CREAT | _FLAGS
_READ = os.O_RDONLY | _FLAGS
#: One byte past the longest id `safe_session_id` accepts, so an over-long file reads as no owner.
_OWNER_BYTES = 129
#: The same of a marker, which may hold a terminal session's number on a second line.
_MARKER_BYTES = _OWNER_BYTES + 24


class FileTurnMarkers:
    """`TurnMarkers` as one 0600 file per session in a private directory, holding at most the
    id its starting agent gave itself, and the number of the terminal session it ran in."""

    def __init__(self, activity_directory: Path) -> None:
        self._directory = activity_directory / TURNS_DIRECTORY
        self._steps = activity_directory / STEPS_DIRECTORY

    def start(
        self, session_id: str, owner: str | None = None, *, terminal: int | None = None
    ) -> None:
        name = safe_session_id(session_id)
        if name is None:
            return
        directory = open_private_directory(self._directory)
        if directory is None:
            return
        recorded = safe_session_id(owner)
        try:
            descriptor = os.open(directory / name, _CREATE, 0o600)
        except OSError:
            return
        try:
            # A marker another agent owns keeps its owner: that is a nested agent's submit,
            # landing on its parent's running turn. One in the owner's own terminal session is
            # the owner's next conversation: a nested agent has a session of its own.
            holder, ran_in = _marked(descriptor)
            follows = recorded is not None and terminal is not None and terminal == ran_in
            if holder in (None, recorded) or follows:
                said = recorded or ""
                if recorded is not None and terminal is not None:
                    said = f"{recorded}\n{terminal}"
                os.ftruncate(descriptor, 0)
                os.pwrite(descriptor, said.encode("ascii"), 0)
                # A turn cut off with a key may have ended with no hook. A message sent into a
                # running turn takes its step too: better no line until the next step than a
                # wrong one.
                self._forget_step(name, older_than=_OWN_STEP_SECONDS)
            # Refreshed, not merely created: the relay trusts a young marker over the screen,
            # and "young" is measured from the latest submit, not from the first one.
            os.utime(descriptor)
        except OSError:
            pass
        finally:
            os.close(descriptor)

    def end_if_owned_by(self, session_id: str, owner: object) -> None:
        name = safe_session_id(session_id)
        if name is None or not self._is_real_directory():
            return
        # A hook's end: only the agent that started the marker ends it, and an end that names
        # no usable agent ends none that has an owner. A marker with no owner recorded has none
        # to protect, and ends as before owners existed.
        try:
            descriptor = os.open(self._directory / name, _READ)
        except OSError:
            return
        try:
            current = _marked(descriptor)[0]
        finally:
            os.close(descriptor)
        if current is None or current == safe_session_id(owner):
            self.end(session_id)

    def end(self, session_id: str) -> None:
        name = safe_session_id(session_id)
        if name is None:
            return
        self._forget_step(name)
        if not self._is_real_directory():
            return
        try:
            # `unlink` removes a link rather than what it points at, so a planted one is only
            # ever deleted, never followed.
            os.unlink(self._directory / name)
        except OSError:
            return

    def _forget_step(self, name: str, *, older_than: float | None = None) -> None:
        """What a turn was doing goes with it (`current_steps`), whether it had a marker or not."""
        if not _is_real_directory(self._steps):
            return
        try:
            if older_than is not None:
                written = os.lstat(self._steps / name).st_mtime
                if datetime.now(UTC).timestamp() - written < older_than:
                    return
            os.unlink(self._steps / name)
        except OSError:
            return

    def owner(self, session_id: str) -> str | None:
        name = safe_session_id(session_id)
        if name is None or not self._is_real_directory():
            return None
        try:
            descriptor = os.open(self._directory / name, _READ)
        except OSError:
            return None
        try:
            return _marked(descriptor)[0]
        finally:
            os.close(descriptor)

    def ran_in(self, session_id: str) -> int | None:
        """The terminal session recorded beside the marker's owner, or None."""
        name = safe_session_id(session_id)
        if name is None or not self._is_real_directory():
            return None
        try:
            descriptor = os.open(self._directory / name, _READ)
        except OSError:
            return None
        try:
            return _marked(descriptor)[1]
        finally:
            os.close(descriptor)

    def started_at(self, session_id: str) -> datetime | None:
        name = safe_session_id(session_id)
        if name is None or not self._is_real_directory():
            return None
        try:
            status = os.lstat(self._directory / name)
        except OSError:
            return None
        if not stat.S_ISREG(status.st_mode):
            return None
        return datetime.fromtimestamp(status.st_mtime, UTC)

    def sessions(self) -> tuple[str, ...]:
        if not self._is_real_directory():
            return ()
        try:
            entries = list(os.scandir(self._directory))
        except OSError:
            return ()
        return tuple(
            entry.name
            for entry in entries
            if safe_session_id(entry.name) is not None and _is_regular(entry)
        )

    def adopt(self, source: str, target: str, *, forget_source: bool = True) -> bool:
        """Copy a live turn marker to its verified successor, preserving mtime and owner.

        The source is kept until the copy is written, durable and verified; a failed write,
        rename or verification returns False with the source untouched. With `forget_source`
        false the caller may finish other adoption steps first and then forget the source.
        """
        old = safe_session_id(source)
        new = safe_session_id(target)
        if old is None or new is None:
            return False
        if old == new:
            return True
        try:
            status = os.lstat(self._directory / old)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        if not self._is_real_directory():
            return False
        if not stat.S_ISREG(status.st_mode) or not self._is_private_owner(status):
            return False
        try:
            descriptor = os.open(self._directory / old, _READ)
        except OSError:
            return False
        try:
            owner = _marked(descriptor)[0]
            if owner is None and status.st_size:
                return False
            raw = os.pread(descriptor, _MARKER_BYTES, 0)
        except OSError:
            return False
        finally:
            os.close(descriptor)
        temporary = self._directory / f".pending-{os.urandom(6).hex()}"
        try:
            created = os.open(temporary, _CREATE | os.O_EXCL, 0o600)
        except OSError:
            return False
        try:
            try:
                os.write(created, raw)
                os.fsync(created)
                os.utime(
                    temporary,
                    ns=(status.st_atime_ns, status.st_mtime_ns),
                )
            finally:
                os.close(created)
            os.replace(temporary, self._directory / new)
        except OSError:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            return False
        try:
            copied = os.lstat(self._directory / new)
            target_descriptor = os.open(self._directory / new, _READ)
            try:
                copied_owner = _marked(target_descriptor)[0]
                copied_raw = os.pread(target_descriptor, _MARKER_BYTES, 0)
            finally:
                os.close(target_descriptor)
        except OSError:
            self._discard_copy(new, old)
            return False
        if (
            not stat.S_ISREG(copied.st_mode)
            or copied.st_mtime_ns != status.st_mtime_ns
            or copied_raw != raw
            or copied_owner != owner
        ):
            self._discard_copy(new, old)
            return False
        if not forget_source:
            return True
        return self.forget(old)

    def _is_private_owner(self, status: os.stat_result) -> bool:
        return status.st_uid == os.geteuid() and stat.S_IMODE(status.st_mode) == 0o600

    def _discard_copy(self, target: str, source: str) -> None:
        try:
            os.unlink(self._directory / target)
        except OSError:
            pass

    def forget(self, session_id: str) -> bool:
        """Remove one marker; True when it is already gone or removed, False on failure."""
        name = safe_session_id(session_id)
        if name is None:
            return False
        if not self._is_real_directory():
            return True
        try:
            os.unlink(self._directory / name)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return True

    def listable(self) -> bool:
        return _listable(self._directory)

    def _is_real_directory(self) -> bool:
        try:
            return stat.S_ISDIR(os.lstat(self._directory).st_mode)
        except OSError:
            return False


class UntrustedMark(Exception):
    """A conversation mark exists and cannot be trusted as the session's own (BL-143).

    Raised only by `FileConversationMarks.latest_strict`, for the exact identity path, which
    must fail closed rather than read a broken mark as no mark.
    """


class FileConversationMarks:
    """`ConversationMarks` as one 0600 file per session in a private directory.

    Beside the turn markers, under `<activity directory>/conversations/`, and in this module so
    the hook's path imports nothing more. A mark is written to a fresh temporary and renamed
    into place: a reader never sees a half-written id, which `safe_session_id` would accept as
    a different, shorter one. The rename replaces whatever stood at the name -- a planted link
    included -- and never writes through it. Every read goes through the turn markers' rules:
    `O_NOFOLLOW`, non-blocking, a regular file only, and an id that reads as one or nothing.
    """

    def __init__(self, activity_directory: Path) -> None:
        self._directory = activity_directory / CONVERSATIONS_DIRECTORY

    def record(self, session_id: str, conversation_id: str) -> bool:
        name = safe_session_id(session_id)
        conversation = safe_session_id(conversation_id)
        if name is None or conversation is None:
            return False
        directory = open_private_directory(self._directory)
        if directory is None:
            return False
        # Every turn's start records its conversation, and it is usually the one already
        # marked: no temporary, no fsync, no rename then (BL-138). Its time is the latest turn's,
        # because a pane can leave a conversation and come back to it.
        if _holds(directory / name, conversation):
            try:
                os.utime(directory / name, follow_symlinks=False)
            except OSError:
                pass
            return True
        temporary = directory / f".pending-{os.urandom(6).hex()}"
        try:
            descriptor = os.open(temporary, _CREATE | os.O_EXCL, 0o600)
        except OSError:
            return False
        try:
            try:
                os.write(descriptor, conversation.encode("ascii"))
                # Durable before it is visible: the mark exists for the resume after a power
                # loss, and a rename that outlives its data would leave an empty file. One
                # fsync of a few dozen bytes, on a submit only.
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            os.replace(temporary, directory / name)
        except OSError:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            return False
        return self.latest(session_id) == conversation

    def latest(self, session_id: str) -> str | None:
        name = safe_session_id(session_id)
        if name is None or not _is_real_directory(self._directory):
            return None
        try:
            descriptor = os.open(self._directory / name, _READ)
        except OSError:
            return None
        try:
            return _owner_of(descriptor)
        finally:
            os.close(descriptor)

    def latest_strict(self, session_id: str) -> str | None:
        """`latest` for the exact identity path: None only when there is no mark at all.

        A mark that exists and is not this user's private regular file holding an id -- a link,
        a directory, another owner or mode, other bytes -- raises `UntrustedMark`, as does a
        conversations directory that is not a real one. The hook path keeps `latest`.
        """
        entry = self.latest_strict_entry(session_id)
        return None if entry is None else entry[0]

    def latest_strict_entry(self, session_id: str) -> tuple[str, datetime] | None:
        """`latest_strict` with the time the mark was written, for the trust bounds.

        The time is the private file's own modification time: a mark has no clock inside it.
        """
        name = safe_session_id(session_id)
        if name is None:
            return None
        try:
            os.lstat(self._directory)
        except FileNotFoundError:
            return None
        except OSError as error:
            raise UntrustedMark(str(error)) from error
        if not _is_real_directory(self._directory):
            raise UntrustedMark("conversations is not a directory")
        try:
            descriptor = os.open(self._directory / name, _READ)
        except FileNotFoundError:
            return None
        except OSError as error:
            raise UntrustedMark(str(error)) from error
        try:
            status = os.fstat(descriptor)
            if status.st_uid != os.geteuid() or stat.S_IMODE(status.st_mode) != 0o600:
                raise UntrustedMark("mark is not this user's private file")
            owner = _owner_of(descriptor)
            try:
                written_at = datetime.fromtimestamp(status.st_mtime, UTC)
            except (OverflowError, OSError, ValueError) as error:
                raise UntrustedMark(f"mark has an unreadable write time: {error}") from error
        except OSError as error:
            raise UntrustedMark(str(error)) from error
        finally:
            os.close(descriptor)
        if owner is None:
            raise UntrustedMark("mark holds no id")
        return owner, written_at

    def adopt(self, source: str, target: str, *, forget_source: bool = True) -> bool:
        """Give the successor the conversation mark, keeping the source until verified."""
        if source == target:
            return True
        conversation = self.latest(source)
        if conversation is None:
            return True
        if not self.record(target, conversation):
            return False
        if self.latest(target) != conversation:
            return False
        if not forget_source:
            return True
        return self.forget(source)

    def sessions(self) -> tuple[str, ...]:
        if not _is_real_directory(self._directory):
            return ()
        try:
            entries = list(os.scandir(self._directory))
        except OSError:
            return ()
        _clear_abandoned(entries)
        return tuple(
            entry.name
            for entry in entries
            if safe_session_id(entry.name) is not None and _is_regular(entry)
        )

    def listable(self) -> bool:
        return _listable(self._directory)

    def forget(self, session_id: str) -> bool:
        name = safe_session_id(session_id)
        if name is None:
            return False
        if not _is_real_directory(self._directory):
            return True
        try:
            os.unlink(self._directory / name)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return True


class FileConversationOwners:
    """Which managed session currently owns a conversation's live engine, as one identifier.

    Under `<activity directory>/owners/`, keyed by the provider conversation id. Written by the
    server adapter that starts or adopts an engine, so a hook in a shared process can still
    name the newest verified owner when a resume takes over an engine the predecessor started.
    It holds one managed session id and nothing else; every read uses the marker rules
    (`O_NOFOLLOW`, non-blocking, regular private file, id shape).
    """

    def __init__(self, activity_directory: Path) -> None:
        self._directory = activity_directory / CONVERSATION_OWNERS_DIRECTORY

    def record(self, conversation_id: str, session_id: str) -> bool:
        name = safe_session_id(conversation_id)
        owner = safe_session_id(session_id)
        if name is None or owner is None:
            return False
        directory = open_private_directory(self._directory)
        if directory is None:
            return False
        if _holds(directory / name, owner):
            return True
        temporary = directory / f".pending-{os.urandom(6).hex()}"
        try:
            descriptor = os.open(temporary, _CREATE | os.O_EXCL, 0o600)
        except OSError:
            return False
        try:
            try:
                os.write(descriptor, owner.encode("ascii"))
                os.fsync(descriptor)
            finally:
                os.close(descriptor)
            os.replace(temporary, directory / name)
            return True
        except OSError:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            return False

    def owner(self, conversation_id: str) -> str | None:
        name = safe_session_id(conversation_id)
        if name is None or not _is_real_directory(self._directory):
            return None
        try:
            descriptor = os.open(self._directory / name, _READ)
        except OSError:
            return None
        try:
            status = os.fstat(descriptor)
            if status.st_uid != os.geteuid() or stat.S_IMODE(status.st_mode) != 0o600:
                return None
            return _owner_of(descriptor)
        except OSError:
            return None
        finally:
            os.close(descriptor)

    def forget(self, conversation_id: str) -> None:
        name = safe_session_id(conversation_id)
        if name is None or not _is_real_directory(self._directory):
            return
        try:
            os.unlink(self._directory / name)
        except OSError:
            return


#: A `.pending-*` temporary older than this was left by a hook killed between its create and
#: its rename; nothing still writing one is anywhere near this old.
_ABANDONED_SECONDS = 3600


def _clear_abandoned(entries: list[os.DirEntry[str]]) -> None:
    """Collect the temporaries killed hooks left behind; never raises."""
    horizon = datetime.now(UTC).timestamp() - _ABANDONED_SECONDS
    for entry in entries:
        if not entry.name.startswith(".pending-"):
            continue
        try:
            if entry.stat(follow_symlinks=False).st_mtime < horizon:
                os.unlink(entry.path)
        except OSError:
            continue


def _is_real_directory(path: Path) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def _listable(path: Path) -> bool:
    """True when `path` is absent (nothing was ever marked) or a real directory this process
    can list; False for anything else, which a reader would otherwise take for empty."""
    try:
        status = os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    if not stat.S_ISDIR(status.st_mode):
        return False
    try:
        with os.scandir(path):
            return True
    except OSError:
        return False


def _marked(descriptor: int) -> tuple[str | None, int | None]:
    """The agent id a turn's marker holds, and the terminal session beside it; never raises."""
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            return None, None
        said = os.pread(descriptor, _MARKER_BYTES, 0).decode("ascii")
    except (OSError, UnicodeDecodeError):
        return None, None
    owner, _, terminal = said.partition("\n")
    if safe_session_id(owner) is None or (terminal and not terminal.isdecimal()):
        return None, None
    return owner, int(terminal) if terminal else None


def _owner_of(descriptor: int) -> str | None:
    """The agent id a marker holds, or None when it holds none that reads as one; never raises.

    Only a regular file is read: a FIFO, directory or socket at the name is answered None
    before any read. Both opens are non-blocking, so reaching here never waited on a FIFO --
    measured on Linux and on macOS (Darwin 25.6.0, 2026-09-25).
    """
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            return None
        return safe_session_id(os.pread(descriptor, _OWNER_BYTES, 0).decode("ascii"))
    except (OSError, UnicodeDecodeError):
        return None


def _holds(path: Path, conversation: str) -> bool:
    """True only when `path` is this user's private regular file holding exactly `conversation`.

    Anything else -- absent, a link, another mode or owner, other bytes -- is rewritten.
    """
    try:
        descriptor = os.open(path, _READ)
    except OSError:
        return False
    try:
        status = os.fstat(descriptor)
        if status.st_uid != os.geteuid() or stat.S_IMODE(status.st_mode) != 0o600:
            return False
        return _owner_of(descriptor) == conversation
    except OSError:
        return False
    finally:
        os.close(descriptor)


def _is_regular(entry: os.DirEntry[str]) -> bool:
    try:
        return entry.is_file(follow_symlinks=False)
    except OSError:
        return False


#: A finished-turn entry older than this is pruned; no duplicate `Stop` arrives a week late.
_FINISHED_KEPT_SECONDS = 7 * 24 * 3600
_PRUNE_EVERY_SECONDS = 3600


class _FileClaims:
    """Which of a provider's ids have been taken, one empty 0600 file per id.

    Named after the session and a digest of the id: the provider's id is kept only as that
    digest, for a week. `first` creates that file exclusively: of several hooks taking the same
    id, exactly one is first. Every `OSError` answers "not first", so a failure costs a record,
    never a second one. Entries older than a week are pruned, at most once an hour (a `.pruned`
    stamp), so a hook does not scan the directory every time.
    """

    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def first(self, session_id: str, claimed_id: object) -> bool:
        name = safe_session_id(session_id)
        if (
            name is None
            or not isinstance(claimed_id, str)
            or not claimed_id
            or len(claimed_id) > 256
        ):
            return False
        directory = open_private_directory(self._directory)
        if directory is None:
            return False
        digest = hashlib.sha256(claimed_id.encode("utf-8", "replace")).hexdigest()[:32]
        try:
            descriptor = os.open(directory / f"{name}.{digest}", _CREATE | os.O_EXCL, 0o600)
        except OSError:
            return False
        os.close(descriptor)
        self._prune(directory)
        return True

    def _prune(self, directory: Path) -> None:
        now = datetime.now(UTC).timestamp()
        stamp = directory / ".pruned"
        try:
            if now - os.lstat(stamp).st_mtime < _PRUNE_EVERY_SECONDS:
                return
        except FileNotFoundError:
            pass
        except OSError:
            return
        try:
            descriptor = os.open(stamp, _CREATE, 0o600)
            try:
                os.utime(descriptor)
            finally:
                os.close(descriptor)
        except OSError:
            return
        cutoff = now - _FINISHED_KEPT_SECONDS
        try:
            entries = list(os.scandir(directory))
        except OSError:
            return
        for entry in entries:
            try:
                if _is_regular(entry) and entry.stat(follow_symlinks=False).st_mtime < cutoff:
                    os.unlink(entry.path)
            except OSError:
                continue


class FileFinishedTurns(_FileClaims):
    """Which turns have already ended, for Grok's `promptId` and Codex's `turn_id`; under
    `finished/`."""

    def __init__(self, activity_directory: Path) -> None:
        super().__init__(activity_directory / FINISHED_DIRECTORY)


class FileClaimedEvents(_FileClaims):
    """Which events have already been counted, for OpenCode's event id; under `events/`.

    One OpenCode server loads the plugin several times and every copy sees every event, so the
    same event arrives in several hooks at once (measured 2026-12-17: three).
    """

    def __init__(self, activity_directory: Path) -> None:
        super().__init__(activity_directory / EVENTS_DIRECTORY)


class FileStartedMarks:
    """`StartedMarks` as one empty 0600 file per session in a private directory (DEC-135).

    Under the turn markers' rules, for their reasons: the name is accepted only as a session id,
    the directory is opened through `open_private_directory`, a link planted at the name is
    refused rather than written through, and nothing here raises.
    """

    def __init__(self, activity_directory: Path) -> None:
        self._directory = activity_directory / STARTED_DIRECTORY

    def mark(self, session_id: str) -> None:
        name = safe_session_id(session_id)
        if name is None:
            return
        directory = open_private_directory(self._directory)
        if directory is None:
            return
        try:
            os.close(os.open(directory / name, _CREATE, 0o600))
        except OSError:
            return

    def exists(self, session_id: str) -> bool:
        name = safe_session_id(session_id)
        if name is None or not _is_real_directory(self._directory):
            return False
        try:
            return stat.S_ISREG(os.lstat(self._directory / name).st_mode)
        except OSError:
            return False

    def sessions(self) -> tuple[str, ...]:
        if not _is_real_directory(self._directory):
            return ()
        try:
            entries = list(os.scandir(self._directory))
        except OSError:
            return ()
        return tuple(
            entry.name
            for entry in entries
            if safe_session_id(entry.name) is not None and _is_regular(entry)
        )

    def forget(self, session_id: str) -> None:
        name = safe_session_id(session_id)
        if name is None or not _is_real_directory(self._directory):
            return
        try:
            os.unlink(self._directory / name)
        except OSError:
            return
