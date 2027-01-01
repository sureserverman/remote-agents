"""One launch's nonce, spent once by the shell the service typed it into, binds a thread.

A fresh conversation has no resume id, and nothing in a hook payload ties a thread to the pane that
opened it. So the service mints a nonce for each launch, keeps only its hash, and types one command
carrying it into its own pane. That command's shell knows its thread, so spending the nonce records
which thread is the session's:

    <activity directory>/thread-binding/pending/<session>   nonce hash and bounded retry state
    <activity directory>/thread-binding/pending/.claimed-*  a recoverable in-flight attempt
    <activity directory>/thread-binding/threads/<thread>    the session that thread belongs to
    <activity directory>/thread-binding/asked/<session>     threads its pane was asked about since
    <activity directory>/thread-binding/aside/<thread>      a thread that is no pane's now: why
    <activity directory>/thread-binding/signs/<thread>      a live session beside which a hook
                                                            named it, until the panes answered
    <activity directory>/thread-binding/.lock               private writer transaction lock

This guards against misattribution, not a hostile agent. An agent running as the same user can read
this directory and its own pane. What it rules out is a thread being filed under a session because
of a shared folder, a shared daemon or an inherited variable (DEC-128).

A pane can open another conversation. The service then asks it again: a fresh nonce for a session
that keeps its thread until the answer moves it. An older build reads the same files, and never
looks at the last three directories.

Nothing here names a provider (DEC-122). Ids hold no secrets and folders never appear here
(DEC-013 clause 2). Stdlib only, for the same reason as `hook_identity`.
"""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import os
import secrets
import stat
import tempfile
import threading
import time
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from remote_agents.ports.private_directory import open_private_directory
from remote_agents.ports.session_identity import safe_session_id
from remote_agents.ports.thread_binding import (
    FOREIGN,
    LATE,
    TWICE,
    PendingBinding,
    ProvenThread,
)

BINDING_DIRECTORY = "thread-binding"
_PENDING = "pending"
_THREADS = "threads"
_ASKED = "asked"
_ASIDE = "aside"
_SIGNS = "signs"
#: In `aside`, before the session whose pane showed the thread and left it. Never "foreign".
_LEFT_BY = "left:"

#: Work files start with this, and no id does (`safe_session_id`), so they never read as records.
_WORK_PREFIX = "."
_CLAIMED_PREFIX = ".claimed-"
#: Old work files may be pruned; a live session's recoverable claim survives this age.
_ABANDONED_SECONDS = 60.0
_MAXIMUM_FILE_BYTES = 256
#: A pane is asked about a handful of threads; only the newest are kept.
_MAXIMUM_ASKED = 200
_MAXIMUM_ASKED_BYTES = 32_768
#: How long a thread stays set aside. Forgotten later, it costs one more question.
_ASIDE_SECONDS = 30 * 24 * 3600.0
_LOCK = ".lock"
_PROCESS_LOCK = threading.RLock()
_TRANSACTION_FDS: dict[tuple[int, int], int] = {}

#: What a pending file can hold besides a nonce's hash. Neither is hexadecimal, so neither ever
#: matches a nonce, and `_RETRY_MARK` before a hash says that hash is the launch's second try.
_WANTED = "wanted"
_GAVE_UP = "gave-up"
_RETRY_MARK = "r"


class UntrustedBinding(Exception):
    """The binding files are there and cannot be trusted. Callers refuse, never guess."""


@contextmanager
def _transaction(pending: Path) -> Iterator[None]:
    """Serialize store mutations, including replacement versus an in-flight publisher.

    The process lock is reentrant for same-thread callers. The OS releases the private
    flock on process exit; every session in this store shares that transaction.
    """
    with _PROCESS_LOCK:
        descriptor = None
        try:
            descriptor = os.open(
                pending.parent / _LOCK,
                os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                0o600,
            )
            status = os.fstat(descriptor)
            if (
                not stat.S_ISREG(status.st_mode)
                or status.st_uid != os.geteuid()
                or stat.S_IMODE(status.st_mode) != 0o600
                or status.st_nlink != 1
            ):
                raise UntrustedBinding("the binding transaction lock is not private")
            identity = (status.st_dev, status.st_ino)
            if identity in _TRANSACTION_FDS:
                os.close(descriptor)
                descriptor = None
                yield
                return
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            _TRANSACTION_FDS[identity] = descriptor
            try:
                yield
            finally:
                del _TRANSACTION_FDS[identity]
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        except OSError as error:
            raise UntrustedBinding("the binding transaction lock cannot be trusted") from error
        finally:
            if descriptor is not None:
                os.close(descriptor)


def _claimed_record(pending: Path, session: str) -> str | None:
    """Recover one exact attempt; multiple claims never choose by scan order or age."""
    prefix = f"{_CLAIMED_PREFIX}{session}-"
    claims = list(pending.glob(prefix + "*"))
    if not claims:
        return None
    if len(claims) != 1:
        raise UntrustedBinding("more than one binding claim names this session")
    claim = claims[0]
    suffix = claim.name[len(prefix) :]
    recorded = _read_private(claim)
    hashed = "" if recorded is None else recorded.removeprefix(_RETRY_MARK)
    if (
        len(suffix) != 16
        or any(c not in "0123456789abcdef" for c in suffix)
        or len(hashed) != 64
        or any(c not in "0123456789abcdef" for c in hashed)
    ):
        raise UntrustedBinding("a binding claim is malformed")
    return recorded


def _claim_mark(thread: str) -> str:
    """The end of a claim's name: it says which thread the claim was about to publish.

    The session keeps its earlier thread until then, so a published file alone would not say
    whether a crashed shell got as far as its own.
    """
    return hashlib.sha256(thread.encode()).hexdigest()[:16]


def _claim_was_published(activity_directory: Path, session: str) -> bool:
    threads = _directory(activity_directory, _THREADS, create=False)
    if threads is None:
        return False
    matches = []
    with os.scandir(threads) as entries:
        for entry in entries:
            if entry.name.startswith(_WORK_PREFIX):
                continue
            if _read_private(Path(entry.path)) == session:
                if safe_session_id(entry.name) is None:
                    raise UntrustedBinding("a published binding names no thread")
                matches.append(entry.name)
    if len(matches) > 1:
        raise UntrustedBinding("more than one published thread names this session")
    claims = threads.parent / _PENDING
    return any(
        (claims / f"{_CLAIMED_PREFIX}{session}-{_claim_mark(thread)}").exists()
        for thread in matches
    )


def _retire_claims(pending: Path, session: str) -> None:
    # Called after this transaction publishes a new canonical pending record or verifies a commit.
    _claimed_record(pending, session)
    for claim in pending.glob(f"{_CLAIMED_PREFIX}{session}-*"):
        _unlink(claim)


def request_binding(activity_directory: Path, session_id: str) -> None:
    """Say this launch wants a binding, before its pane starts.

    Only a session that asked is ever typed into, so a session already running when this version
    is installed never gets a line it did not expect. A launch in any process can ask; only the
    service types.
    """
    if safe_session_id(session_id) is None:
        raise ValueError("not a session id")
    pending = _directory(activity_directory, _PENDING, create=True)
    if pending is None:
        raise UntrustedBinding("cannot make the binding directory")
    with _transaction(pending):
        _claimed_record(pending, session_id)
        # A new launch's conversation is not the old one, even before it binds.
        threads = _directory(activity_directory, _THREADS, create=False)
        if threads is not None:
            _forget_threads_of(threads, session_id)
        asked = _directory(activity_directory, _ASKED, create=False)
        if asked is not None:
            _unlink(asked / session_id)
        _record_pending(activity_directory, session_id, _WANTED)


def ask_again(activity_directory: Path, session_id: str) -> None:
    """Say this session's pane is owed the question, keeping the thread it has until it answers."""
    _record_pending(activity_directory, session_id, _WANTED)


def withdraw(activity_directory: Path, session_id: str) -> None:
    """The question is no longer needed, and no line was typed for it."""
    pending = _directory(activity_directory, _PENDING, create=False)
    if pending is None or safe_session_id(session_id) is None:
        return
    with _transaction(pending):
        if _read_private(pending / session_id) == _WANTED:
            _unlink(pending / session_id)


def proven_thread(activity_directory: Path, session_id: str) -> ProvenThread | None:
    """The thread this session's pane last proved, and since when. None without a binding."""
    threads = _directory(activity_directory, _THREADS, create=False)
    if threads is None:
        return None
    for name in _threads_of(threads, session_id):
        since = _written_at(threads / name)
        if since is not None:
            return ProvenThread(name, since)
    return None


def asked_about(
    activity_directory: Path, session_id: str
) -> tuple[frozenset[str], datetime] | None:
    """The threads this session's pane was asked about, and when last. None: never since launch."""
    asked = _directory(activity_directory, _ASKED, create=False)
    if asked is None or safe_session_id(session_id) is None:
        return None
    recorded = _read_private(asked / session_id, _MAXIMUM_ASKED_BYTES)
    at = _written_at(asked / session_id)
    return None if recorded is None or at is None else (frozenset(recorded.split()), at)


def record_asked(
    activity_directory: Path, session_id: str, threads: Collection[str], *, late: bool = False
) -> None:
    """Remember, before a line is typed, which threads it asks about.

    A `late` question leaves room for one more about the same thread, and never for a third.
    """
    if safe_session_id(session_id) is None:
        raise ValueError("not a session id")
    asked = _directory(activity_directory, _ASKED, create=True)
    if asked is None:
        raise UntrustedBinding("cannot make the binding directory")
    with _transaction(asked):
        recorded = (_read_private(asked / session_id, _MAXIMUM_ASKED_BYTES) or "").split()
        kept = [
            name for name in recorded if name.removesuffix(TWICE).removesuffix(LATE) not in threads
        ]
        added = []
        for name in sorted(threads):
            if name + LATE in recorded:
                added += [name, name + TWICE]
            else:
                added.append(name + LATE if late else name)
        _replace(asked / session_id, "\n".join([*kept, *added][-_MAXIMUM_ASKED:]))


def restore_asked(
    activity_directory: Path, session_id: str, earlier: tuple[frozenset[str], datetime] | None
) -> None:
    """Nothing was typed after all: put back what `asked_about` had said."""
    asked = _directory(activity_directory, _ASKED, create=False)
    if asked is None:
        return
    with _transaction(asked):
        if earlier is None:
            _unlink(asked / session_id)
            return
        _replace(asked / session_id, "\n".join(sorted(earlier[0])), at=earlier[1])


def set_aside(activity_directory: Path, thread_id: str, parent: str | None = None) -> None:
    """Record that `thread_id` is no pane's own: a sub-agent's of `parent`, or a foreign one."""
    if safe_session_id(thread_id) is None or (parent and safe_session_id(parent) is None):
        raise ValueError("not a thread id")
    aside = _directory(activity_directory, _ASIDE, create=True)
    if aside is None:
        raise UntrustedBinding("cannot make the binding directory")
    with _transaction(aside):
        _replace(aside / thread_id, parent or FOREIGN)


def aside(activity_directory: Path, thread_id: object) -> str | None:
    """`FOREIGN`, the parent of a sub-agent's thread, or None for a thread not set aside."""
    why = _why_aside(activity_directory, thread_id)
    return None if why is None or why.startswith(_LEFT_BY) else why


def left_by(activity_directory: Path, thread_id: object) -> str | None:
    """The session whose pane last showed `thread_id` and has left it."""
    why = _why_aside(activity_directory, thread_id)
    return why.removeprefix(_LEFT_BY) if why is not None and why.startswith(_LEFT_BY) else None


def _why_aside(activity_directory: Path, thread_id: object) -> str | None:
    thread = safe_session_id(thread_id)
    directory = _directory(activity_directory, _ASIDE, create=False)
    return None if thread is None or directory is None else _read_private(directory / thread)


def add_sign(activity_directory: Path, thread_id: str, session_id: str) -> None:
    """A hook named `thread_id` beside `session_id`, and the panes there have yet to answer.

    Each hook renews it: a pane that answered since the last one may have opened the thread again.
    """
    if safe_session_id(thread_id) is None or safe_session_id(session_id) is None:
        raise ValueError("not an id")
    signs = _directory(activity_directory, _SIGNS, create=True)
    if signs is None:
        raise UntrustedBinding("cannot make the binding directory")
    with _transaction(signs):
        _replace(signs / thread_id, session_id)


def drop_sign(activity_directory: Path, thread_id: str) -> None:
    signs = _directory(activity_directory, _SIGNS, create=False)
    if signs is not None and safe_session_id(thread_id) is not None:
        with _transaction(signs):
            _unlink(signs / thread_id)


def signs_beside(activity_directory: Path, sessions: Collection[str]) -> dict[str, datetime]:
    """The threads with a sign beside one of `sessions`, and when it was seen."""
    signs = _directory(activity_directory, _SIGNS, create=False)
    if signs is None:
        return {}
    found = {}
    for session in sessions:
        for name in _threads_of(signs, session):
            if (at := _written_at(signs / name)) is not None:
                found[name] = at
    return found


def speaks_against(
    activity_directory: Path,
    session_id: str,
    thread: str | None,
    named: str,
    written_at: datetime | None,
) -> bool:
    """Whether a hook naming `named` for this session says its pane may have left `thread`.

    Hooks place a thread by folder and time, so a mark can name one that is not this pane's. It
    says nothing when that thread is another session's or no pane's, or when the pane has
    answered since it was written or was asked about that very thread.
    """
    if named == thread or aside(activity_directory, named) is not None:
        return False
    if bound_session(activity_directory, named) not in (None, session_id):
        return False
    asked = asked_about(activity_directory, session_id)
    proven = proven_thread(activity_directory, session_id)
    answered = [at for at in (asked and asked[1], proven and proven.since) if at is not None]
    if written_at is not None and answered and written_at < max(answered):
        return False
    return not (
        asked is not None
        and named in asked[0]
        and pending_state(activity_directory, session_id) is PendingBinding.NONE
    )


def release_nonce(activity_directory: Path, session_id: str, *, retry: bool = False) -> None:
    """Nothing was typed with the nonce just minted: put the record back where that try found it.

    A first try goes back to wanted. A retry goes back to tried, the state the restart found:
    the earlier run's line may have landed, but this run's did not. Its nonce is dead either way,
    as a new mint would make it.
    """
    _record_pending(
        activity_directory, session_id, _hash(secrets.token_hex(32)) if retry else _WANTED
    )


def give_up(activity_directory: Path, session_id: str) -> None:
    """Record that this session's binding did not come, so no restart tries or tells again."""
    _record_pending(activity_directory, session_id, _GAVE_UP)


def pending_state(activity_directory: Path, session_id: str) -> PendingBinding:
    """Where this session's binding stands. Raises `UntrustedBinding` as `bound_session` does."""
    if safe_session_id(session_id) is None:
        return PendingBinding.NONE
    pending = _directory(activity_directory, _PENDING, create=False)
    if pending is None:
        return PendingBinding.NONE
    with _transaction(pending):
        try:
            claimed = _claimed_record(pending, session_id)
            recorded = _read_private(pending / session_id)
            if recorded is None:
                recorded = claimed
                if recorded is not None and _claim_was_published(activity_directory, session_id):
                    # Publication committed even if a roster/mark currently vetoes names().
                    # That veto must never turn a successful bind into another typed attempt.
                    _retire_claims(pending, session_id)
                    return PendingBinding.NONE
        except OSError as error:
            raise UntrustedBinding(str(error)) from error
        if recorded is None:
            return PendingBinding.NONE
        if recorded == _WANTED:
            return PendingBinding.WANTED
        if recorded == _GAVE_UP:
            return PendingBinding.GAVE_UP
        return PendingBinding.RETRIED if recorded.startswith(_RETRY_MARK) else PendingBinding.TRIED


def thread_of(activity_directory: Path, session_id: str) -> str | None:
    """The thread bound to `session_id`, None when it has none. Creates nothing."""
    threads = _directory(activity_directory, _THREADS, create=False)
    if threads is None:
        return None
    with os.scandir(threads) as entries:
        for entry in list(entries):
            if entry.name.startswith(_WORK_PREFIX):
                continue
            if _read_private(Path(entry.path)) == session_id:
                return entry.name
    return None


def mint_nonce(activity_directory: Path, session_id: str, *, retry: bool = False) -> str:
    """A fresh nonce for `session_id`, replacing any earlier one. Only its hash is kept.

    The thread bound so far stays bound until the answer is published: asking is not evidence
    that the pane moved.

    Hexadecimal, never URL-safe base64: that alphabet can begin with `-`, which reads as a flag
    on the command line the nonce is typed into.
    """
    if safe_session_id(session_id) is None:
        raise ValueError("not a session id")
    # Both made here, by the one process that mints: `open_private_directory` fails when another
    # process creates the same level first, and two shells binding at once must not see that.
    pending = _directory(activity_directory, _PENDING, create=True)
    threads = _directory(activity_directory, _THREADS, create=True)
    if pending is None or threads is None:
        raise UntrustedBinding("cannot make the binding directory")
    with _transaction(pending):
        _claimed_record(pending, session_id)
        nonce = secrets.token_hex(32)
        temporary = _written(pending, (_RETRY_MARK if retry else "") + _hash(nonce))
        try:
            os.replace(temporary, pending / session_id)
        except BaseException:
            _unlink(temporary)
            raise
        _retire_claims(pending, session_id)
        return nonce


def consume_nonce(
    activity_directory: Path, session_id: object, nonce: object, thread_id: object
) -> str | None:
    """Bind `thread_id` to `session_id`. None on success, otherwise why not, naming no secret.

    The pending file is claimed by rename before the thread is written, so of two shells holding
    one nonce exactly one proceeds. A wrong nonce spends nothing. The claim remains until
    publication: a crashed shell leaves the attempt's original retry state for the service.
    From the thread already bound, the answer is that the pane still shows this conversation.
    """
    session = safe_session_id(session_id)
    thread = safe_session_id(thread_id)
    if session is None:
        return "not a session id"
    if thread is None:
        return "this shell's thread is not an id"
    if not isinstance(nonce, str) or not nonce:
        return "no nonce given"
    try:
        pending = _directory(activity_directory, _PENDING, create=False)
        if pending is None:
            return "no nonce is waiting for this session"
        with _transaction(pending):
            _claimed_record(pending, session)
            recorded = _read_private(pending / session)
            if recorded is None:
                return "no nonce is waiting for this session"
            if not _holds(recorded, nonce):
                return "the nonce does not match"
            threads = _directory(activity_directory, _THREADS, create=True)
            if threads is None:
                return "the binding directory cannot be trusted"
            # Before the claim, so a refused bind leaves the session's nonce for its own thread.
            if _read_private(threads / thread) not in (None, session):
                return "this thread is already bound"
            claimed = pending / f"{_CLAIMED_PREFIX}{session}-{_claim_mark(thread)}"
            try:
                os.rename(pending / session, claimed)
            except FileNotFoundError:
                return "no nonce is waiting for this session"
            # A new nonce can replace the old between the comparison and the claim. Compare what was
            # claimed, and give back what this shell had no right to take.
            if not _holds(_read_private(claimed) or "", nonce):
                _give_back(claimed, pending / session)
                return "the nonce does not match"
            moved = [name for name in _threads_of(threads, session) if name != thread]
            # Before the move, so no crash leaves a thread that nothing says a pane has shown.
            for name in moved:
                _leave(activity_directory, session, name)
            why = _publish(threads, thread, session)
            if why is None:
                _follow(activity_directory, session, thread)
                _unlink(claimed)
            return why
    except (OSError, UntrustedBinding):
        return "the binding directory cannot be trusted"


def bound_session(activity_directory: Path, thread_id: object) -> str | None:
    """The session `thread_id` is bound to, None when it has none. Creates nothing.

    Raises `UntrustedBinding` for a file or directory that is there and cannot be trusted.
    """
    thread = safe_session_id(thread_id)
    if thread is None:
        return None
    threads = _directory(activity_directory, _THREADS, create=False)
    if threads is None:
        return None
    try:
        recorded = _read_private(threads / thread)
    except OSError as error:
        raise UntrustedBinding(str(error)) from error
    if recorded is None:
        return None
    session = safe_session_id(recorded)
    if session is None:
        raise UntrustedBinding("a thread file names no session")
    return session


def prune(activity_directory: Path, live_sessions: Collection[str]) -> None:
    """Forget what belongs to sessions off the roster. Links are removed, never followed.

    A thread bound to an ended session must not outlive it: a later session may resume that thread
    by its resume id, and another pane may open it, so it counts as left. An untrusted directory
    is left alone, for the refusals to report.
    """
    try:
        for name, belongs in (
            (_PENDING, _pending_is_live),
            (_THREADS, _thread_is_live),
            (_ASKED, _pending_is_live),
            (_ASIDE, _aside_is_recent),
            (_SIGNS, _thread_is_live),
        ):
            directory = _directory(activity_directory, name, create=False)
            if directory is None:
                continue
            pending = _directory(activity_directory, _PENDING, create=False)
            if pending is None:
                continue
            with _transaction(pending):
                with os.scandir(directory) as entries:
                    for entry in list(entries):
                        if entry.name.startswith(_WORK_PREFIX):
                            if name == _PENDING:
                                owner = next(
                                    (
                                        session
                                        for session in live_sessions
                                        if entry.name.startswith(f"{_CLAIMED_PREFIX}{session}-")
                                    ),
                                    None,
                                )
                                if owner is not None:
                                    _claimed_record(directory, owner)
                                    if _read_private(directory / owner) is None:
                                        continue
                            if time.time() - entry.stat(follow_symlinks=False).st_mtime > (
                                _ABANDONED_SECONDS
                            ):
                                _unlink(Path(entry.path))
                        elif not belongs(entry, live_sessions):
                            if name == _THREADS:
                                _leave_ended(activity_directory, Path(entry.path))
                            _unlink(Path(entry.path))
    except (OSError, UntrustedBinding):
        return


def _leave_ended(activity_directory: Path, published: Path) -> None:
    try:
        session = safe_session_id(_read_private(published))
    except (OSError, UntrustedBinding):
        return
    if session is not None and safe_session_id(published.name) is not None:
        _leave(activity_directory, session, published.name)


def _pending_is_live(entry: os.DirEntry[str], live_sessions: Collection[str]) -> bool:
    # A young file is kept whoever it names: the live list may have been read just before the
    # launch that wrote it saved its record, and losing it would leave that session unbound.
    return entry.name in live_sessions or (
        time.time() - entry.stat(follow_symlinks=False).st_mtime <= _ABANDONED_SECONDS
    )


def _thread_is_live(entry: os.DirEntry[str], live_sessions: Collection[str]) -> bool:
    try:
        return _read_private(Path(entry.path)) in live_sessions
    except (OSError, UntrustedBinding):
        return False


def _aside_is_recent(entry: os.DirEntry[str], live_sessions: Collection[str]) -> bool:
    return time.time() - entry.stat(follow_symlinks=False).st_mtime <= _ASIDE_SECONDS


def _record_pending(activity_directory: Path, session_id: str, content: str) -> None:
    if safe_session_id(session_id) is None:
        raise ValueError("not a session id")
    pending = _directory(activity_directory, _PENDING, create=True)
    if pending is None:
        raise UntrustedBinding("cannot make the binding directory")
    with _transaction(pending):
        _claimed_record(pending, session_id)
        temporary = _written(pending, content)
        try:
            os.replace(temporary, pending / session_id)
        except BaseException:
            _unlink(temporary)
            raise

        _retire_claims(pending, session_id)


def _holds(recorded: str, nonce: str) -> bool:
    return hmac.compare_digest(recorded.removeprefix(_RETRY_MARK), _hash(nonce))


def _hash(nonce: str) -> str:
    return hashlib.sha256(nonce.encode("utf-8", "surrogateescape")).hexdigest()


def _directory(activity_directory: Path, name: str, *, create: bool) -> Path | None:
    """`thread-binding/<name>`, with every level checked: None when absent and not to be made.

    All of them, not only the one asked for: one opened-up level makes the whole store a refusal.
    `open_private_directory` tightens a leaf it finds, so checking first is what keeps that a
    refusal instead of a quiet repair.
    """
    root = activity_directory / BINDING_DIRECTORY
    leaf = root / name
    missing = False
    for directory in dict.fromkeys((root, root / _PENDING, root / _THREADS, leaf)):
        try:
            status = os.lstat(directory)
        except FileNotFoundError:
            missing = missing or directory in (root, leaf)
            continue
        except OSError as error:
            raise UntrustedBinding("the binding directory cannot be read") from error
        if (
            not stat.S_ISDIR(status.st_mode)
            or status.st_mode & 0o077
            or status.st_uid != os.geteuid()
        ):
            raise UntrustedBinding("the binding directory is not private")
    if not missing:
        return leaf
    if not create:
        return None
    if open_private_directory(leaf) is None:
        raise UntrustedBinding("cannot make the binding directory")
    return leaf


def _written_at(path: Path) -> datetime | None:
    try:
        return datetime.fromtimestamp(os.lstat(path).st_mtime, UTC)
    except (OSError, OverflowError, ValueError):
        return None


def _replace(path: Path, content: str, at: datetime | None = None) -> None:
    """Put `content` at `path` whole, dated `at` when what it says is that old."""
    temporary = _written(path.parent, content)
    try:
        if at is not None:
            os.utime(temporary, (at.timestamp(),) * 2)
        os.replace(temporary, path)
    except BaseException:
        _unlink(temporary)
        raise


def _read_private(path: Path, maximum: int = _MAXIMUM_FILE_BYTES) -> str | None:
    """The file's text, None when absent. Raises `UntrustedBinding` for anything not private."""
    try:
        # Non-blocking, because opening a pipe for reading waits for a writer.
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise UntrustedBinding("a binding file cannot be opened") from error
    try:
        status = os.fstat(descriptor)
        if (
            not stat.S_ISREG(status.st_mode)
            or status.st_mode & 0o077
            or status.st_uid != os.geteuid()
        ):
            raise UntrustedBinding("a binding file is not private")
        raw = os.read(descriptor, maximum + 1)
    finally:
        os.close(descriptor)
    if len(raw) > maximum:
        raise UntrustedBinding("a binding file is too long")
    try:
        return raw.decode("ascii")
    except UnicodeDecodeError as error:
        raise UntrustedBinding("a binding file is not text") from error


def _written(directory: Path, content: str) -> Path:
    """A durable owner-only work file in `directory`. `mkstemp` makes it 0600."""
    descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=f"{_WORK_PREFIX}tmp-")
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        _unlink(Path(temporary))
        raise
    return Path(temporary)


def _leave(activity_directory: Path, session: str, thread: str) -> None:
    """Remember that this session's pane showed `thread`: it may be opened again, there or in
    another pane, and that is a new question to each."""
    asked = _directory(activity_directory, _ASKED, create=False)
    if asked is not None:
        with os.scandir(asked) as entries:
            names = [entry.name for entry in entries if not entry.name.startswith(_WORK_PREFIX)]
        for name in names:
            try:
                earlier = asked_about(activity_directory, name)
            except UntrustedBinding:
                # Another session's file must not stop this pane's proof.
                continue
            about = {thread, thread + LATE, thread + TWICE}
            if earlier is not None and earlier[0] & about:
                kept = earlier[0] - about
                restore_asked(activity_directory, name, (kept, earlier[1]))
    aside_directory = _directory(activity_directory, _ASIDE, create=True)
    if aside_directory is not None:
        _replace(aside_directory / thread, _LEFT_BY + session)


def _follow(activity_directory: Path, session: str, thread: str) -> None:
    """Bring the session's mark into line with the answer. Never undoes it.

    One that names another thread is older than the answer or was filed by folder and time.
    """
    from remote_agents.adapters.agents.turn_markers import FileConversationMarks

    try:
        marks = FileConversationMarks(activity_directory)
        if marks.latest(session) not in (None, thread):
            marks.record(session, thread)
    except (OSError, UntrustedBinding):
        return


def _publish(threads: Path, thread: str, session: str) -> str | None:
    """Make `thread` the session's one bound thread, in a single step when it had another.

    The file is moved, not written beside the old one, so a crash leaves one binding: never two,
    and never none. Called under the transaction, with `thread` free or this session's.
    """
    earlier = [name for name in _threads_of(threads, session) if name != thread]
    if _read_private(threads / thread) == session:
        for name in earlier:
            _unlink(threads / name)
        return None
    if earlier:
        for name in earlier[1:]:
            _unlink(threads / name)
        os.utime(threads / earlier[0])
        os.replace(threads / earlier[0], threads / thread)
        return None
    return _link_new(threads, thread, session)


def _link_new(threads: Path, thread: str, session: str) -> str | None:
    """Publish the whole file under the thread's name, or refuse if the name is taken."""
    temporary = _written(threads, session)
    try:
        os.link(temporary, threads / thread)
    except FileExistsError:
        return "this thread is already bound"
    finally:
        _unlink(temporary)
    return None


def _give_back(claimed: Path, pending: Path) -> None:
    """Restore a claimed file, unless a still newer nonce has taken its place."""
    try:
        os.link(claimed, pending)
    except OSError:
        pass
    _unlink(claimed)


def _threads_of(threads: Path, session: str) -> list[str]:
    """The threads whose files name `session`; one that cannot be trusted names nobody."""
    named = []
    with os.scandir(threads) as entries:
        for entry in entries:
            if entry.name.startswith(_WORK_PREFIX):
                continue
            try:
                if _read_private(Path(entry.path)) == session:
                    named.append(entry.name)
            except (OSError, UntrustedBinding):
                continue
    return named


def _forget_threads_of(threads: Path, session: str) -> None:
    """An earlier launch's threads must stop naming this session."""
    for name in _threads_of(threads, session):
        _unlink(threads / name)


def _unlink(path: Path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


class FileThreadBindings:
    """The service's side of the store. Files that cannot be trusted read as no binding."""

    def __init__(self, activity_directory: Path) -> None:
        self._activity_directory = activity_directory

    def request(self, session_id: str) -> None:
        request_binding(self._activity_directory, session_id)

    def state(self, session_id: str) -> PendingBinding:
        try:
            return pending_state(self._activity_directory, session_id)
        except (OSError, UntrustedBinding):
            return PendingBinding.UNTRUSTED

    def mint(self, session_id: str, *, retry: bool = False) -> str:
        return mint_nonce(self._activity_directory, session_id, retry=retry)

    def release(self, session_id: str, *, retry: bool = False) -> None:
        release_nonce(self._activity_directory, session_id, retry=retry)

    def give_up(self, session_id: str) -> None:
        give_up(self._activity_directory, session_id)

    def ask_again(self, session_id: str) -> None:
        ask_again(self._activity_directory, session_id)

    def withdraw(self, session_id: str) -> None:
        withdraw(self._activity_directory, session_id)

    def proven(self, session_id: str) -> ProvenThread | None:
        try:
            return proven_thread(self._activity_directory, session_id)
        except (OSError, UntrustedBinding):
            return None

    def owner(self, thread_id: str) -> str | None:
        return bound_session(self._activity_directory, thread_id)

    def asked(self, session_id: str) -> tuple[frozenset[str], datetime] | None:
        return asked_about(self._activity_directory, session_id)

    def record_asked(
        self, session_id: str, threads: Collection[str], *, late: bool = False
    ) -> None:
        record_asked(self._activity_directory, session_id, threads, late=late)

    def restore_asked(
        self, session_id: str, earlier: tuple[frozenset[str], datetime] | None
    ) -> None:
        restore_asked(self._activity_directory, session_id, earlier)

    def aside(self, thread_id: str) -> str | None:
        return aside(self._activity_directory, thread_id)

    def left_by(self, thread_id: str) -> str | None:
        return left_by(self._activity_directory, thread_id)

    def signs(self, sessions: Collection[str]) -> dict[str, datetime]:
        return signs_beside(self._activity_directory, sessions)

    def sign(self, thread_id: str, session_id: str) -> None:
        add_sign(self._activity_directory, thread_id, session_id)

    def drop_sign(self, thread_id: str) -> None:
        drop_sign(self._activity_directory, thread_id)

    def set_aside(
        self, thread_id: str, parent: str | None = None, *, sessions: Collection[str] = ()
    ) -> None:
        """`sessions` are those a hook may have filed the thread's turn under. A foreign thread's
        end is filed under nobody, so a turn it left open there would never close."""
        from remote_agents.adapters.agents.turn_markers import FileTurnMarkers

        set_aside(self._activity_directory, thread_id, parent)
        if parent is None:
            for session in sessions:
                FileTurnMarkers(self._activity_directory).end_if_owned_by(session, thread_id)

    def marked_elsewhere(
        self, session_id: str, thread_id: str | None, *, filed_under: str | None = None
    ) -> str | None:
        """The thread a hook marked for this session that its pane has not answered for.

        `filed_under` reads another session's mark: folder and time can file this pane's there."""
        from remote_agents.adapters.agents.turn_markers import FileConversationMarks, UntrustedMark

        try:
            marked = FileConversationMarks(self._activity_directory).latest_strict_entry(
                filed_under or session_id
            )
        except UntrustedMark:
            return None
        if marked is None or not speaks_against(
            self._activity_directory, session_id, thread_id, *marked
        ):
            return None
        return marked[0]

    def prune(self, live_sessions: Collection[str]) -> None:
        prune(self._activity_directory, live_sessions)

    def names(self, session_id: str, hook_name: str) -> bool:
        """Whether `session-id`, in this session's bound thread, would print this session.

        A thread file alone is not that answer: the session's own mark can still veto it, and the
        roster must list it. So this asks the rule the verb asks.
        """
        from remote_agents.adapters.agents.hook_identity import (
            UNTRUSTED,
            inspect_roster,
            resolve,
            roster_path,
        )

        try:
            thread = thread_of(self._activity_directory, session_id)
            roster = inspect_roster(roster_path(self._activity_directory, hook_name))
        except (OSError, UntrustedBinding):
            return False
        if thread is None or roster is None or roster is UNTRUSTED:
            return False
        return (
            resolve(
                thread,
                None,
                roster,
                require_exact=True,
                activity_directory=self._activity_directory,
            )
            == session_id
        )
