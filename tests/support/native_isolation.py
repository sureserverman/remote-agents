"""Read-only credential mounts for explicitly authorized disposable native drills.

The parent never opens credential contents. Only confined children can read the
mount; the host placeholder is empty. This helper neither selects a provider nor
copies the owner's configuration, plugin trust, hooks or model preferences.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
from pathlib import Path


def daemon_lock_mount(home: Path) -> tuple[str, ...]:
    """Shadow Codex's hard-coded lock directory only in this child's mount namespace."""
    target = Path("/tmp") / f"codex-daemon-{os.getuid()}"
    try:
        target_info = target.lstat()
    except FileNotFoundError:
        # Keep the host read-only; a missing native runtime prerequisite is not
        # permission to create an outside directory on behalf of the operator.
        return ()
    info = home.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or home != home.resolve()
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
        or not stat.S_ISDIR(target_info.st_mode)
        or target_info.st_uid != os.getuid()
        or target != target.resolve()
    ):
        raise RuntimeError("BLOCKED: native daemon lock mounts require exact owned directories")
    private = home / ".native-daemon-locks"
    private.mkdir(mode=0o700, exist_ok=True)
    info = private.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or private != private.resolve()
        or info.st_uid != os.getuid()
        or info.st_mode & 0o077
    ):
        raise RuntimeError("BLOCKED: native daemon lock source is not private")
    return ("--bind", str(private), str(target))


def confined_command(
    executable: Path,
    *,
    home: Path,
    writable: tuple[Path, ...],
    credentials: tuple[tuple[Path, Path], ...],
    codex_home: Path | None = None,
) -> tuple[str, ...]:
    bwrap = shutil.which("bwrap")
    if bwrap is None:
        raise RuntimeError("BLOCKED: read-only credential isolation requires Linux bwrap")
    directories = tuple(dict.fromkeys((home, *writable, *((codex_home,) if codex_home else ()))))
    for directory in directories:
        details = directory.lstat()
        if (
            not stat.S_ISDIR(details.st_mode)
            or directory != directory.resolve()
            or details.st_uid != os.getuid()
        ):
            raise RuntimeError("BLOCKED: native writable roots must be exact owned directories")
    mounts: list[str] = []
    for source, target in credentials:
        details = source.lstat()
        if not stat.S_ISREG(details.st_mode) or details.st_uid != os.getuid():
            raise RuntimeError("BLOCKED: credential source must be an owned regular file")
        # Resolved: a login reached through a link into a writable root would stay writable
        # through that root's own bind, whatever the read-only mount over its target says.
        if any(source.resolve().is_relative_to(directory) for directory in directories):
            raise RuntimeError(
                "BLOCKED: credential source cannot be within a writable fixture root"
            )
        if not any(target.is_relative_to(directory) for directory in directories):
            raise RuntimeError("BLOCKED: credential mount target must belong to the fixture")
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if target.parent != target.parent.resolve():
            raise RuntimeError("BLOCKED: credential target must not traverse a symlink")
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(descriptor)
        mounts += ["--ro-bind", str(source), str(target)]
    command = [bwrap, "--unshare-pid", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
    for directory in directories:
        command += ["--bind", str(directory), str(directory)]
    command += [*mounts, "--setenv", "HOME", str(home)]
    for variable, name in (("TMPDIR", ".native-tmp"), ("XDG_RUNTIME_DIR", ".native-runtime")):
        directory = home / name
        directory.mkdir(mode=0o700, exist_ok=True)
        details = directory.lstat()
        if (
            not stat.S_ISDIR(details.st_mode)
            or directory != directory.resolve()
            or details.st_uid != os.getuid()
            or details.st_mode & 0o077
        ):
            raise RuntimeError("BLOCKED: native scratch must be an exact private owned directory")
        command += ["--setenv", variable, str(directory)]
    if codex_home is not None:
        command += [*daemon_lock_mount(codex_home), "--setenv", "CODEX_HOME", str(codex_home)]
    return (*command, "--die-with-parent", "--", str(executable))


def sharing_daemon(command: tuple[str, ...]) -> tuple[str, ...]:
    """The same confinement, without the PID namespace that would hide a daemon from the next pane.

    Each pane in its own namespace cannot see the pid its predecessor's daemon recorded, so it may
    start another. A drill about the shared daemon has to run the way the owner's panes do.
    """
    return tuple(part for part in command if part != "--unshare-pid")


def owner_codex_login() -> Path:
    """The login `codex_command` binds into a drill, which is the file a drill must watch."""
    return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "auth.json"


def codex_command(
    executable: Path,
    root: Path,
    codex_home: Path,
    *writable: Path,
    operator_home: Path | None = None,
) -> tuple[str, ...]:
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    home = operator_home or root / "native-home"
    home.mkdir(mode=0o700, exist_ok=True)
    source = owner_codex_login()
    command = confined_command(
        executable,
        home=home,
        writable=(root, *writable),
        credentials=((source, codex_home / "auth.json"),),
        codex_home=codex_home,
    )
    # Codex 0.180.0's Linux sandbox builds synthetic mount targets under the hard-coded
    # /tmp/codex-bwrap-synthetic-mount-targets-<uid> and also creates its hidden mount-point
    # directories under /tmp; the outer bwrap left /tmp read-only, so the sandbox failed with
    # `error building bubblewrap command: Read-only file system`. A private, writable tmpfs
    # at /tmp gives it those paths without exposing the host's /tmp; the fixture binds below
    # are mounted after it, so they land inside the tmpfs.
    return (*command[:5], "--tmpfs", "/tmp", *command[5:])


def owner_opencode_login() -> Path:
    """The login `opencode_command` binds into a drill, which is the file a drill must watch."""
    return Path.home() / ".local" / "share" / "opencode" / "auth.json"


def opencode_command(
    executable: Path, root: Path, data_home: Path, *writable: Path
) -> tuple[str, ...]:
    """OpenCode in a disposable data home that holds the owner's login read-only (BL-135).

    OpenCode reads `$XDG_DATA_HOME/opencode/auth.json`. Inside the confinement that variable
    names `data_home`, whose `auth.json` is an empty placeholder with the owner's file bound
    read-only over it, so a token refresh cannot replace or rewrite the owner's login.
    """
    source = owner_opencode_login()
    owner_data, fixture, data = (path.resolve() for path in (source.parent.parent, root, data_home))
    if (
        source.resolve().is_relative_to(fixture)
        or not data.is_relative_to(fixture)
        or data.is_relative_to(owner_data)
    ):
        # Refused before anything is made: the owner's own folders get no fixture directories.
        raise RuntimeError(
            "BLOCKED: OpenCode's data home must be inside the fixture root, and not the owner's"
        )
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    home = root / "native-home"
    home.mkdir(mode=0o700, exist_ok=True)
    (data_home / "opencode").mkdir(mode=0o700, parents=True, exist_ok=True)
    command = confined_command(
        executable,
        home=home,
        writable=(root, *writable),
        credentials=((source, data_home / "opencode" / "auth.json"),),
    )
    *confinement, last, separator, program = command
    return (*confinement, "--setenv", "XDG_DATA_HOME", str(data_home), last, separator, program)


def copy_opencode_login(data_home: Path, provider: str) -> Path:
    """One provider's entry of the owner's OpenCode login, copied into a disposable data home.

    For a drill whose OpenCode cannot run inside `confined_command`: the supervisor starts its
    own `opencode serve` and checks that the process it launched answers `/api/info` with its
    own pid, which a bwrap PID namespace, or the bwrap parent in front of the server, can never
    do. The owner allowed a copy for the live OpenCode rollover (rollover-root-causes Sub-plan 5
    OD-3: "yes, copy"): read-only from the owner's file, one provider only, mode 600, never
    logged, and removed by `drop_opencode_login` however the drill ends. Measured on 2.6.4
    (2026-12-20): `auth.json` alone carries a provider's login into a fresh data home.

    Never a link (BL-135): a token refresh writes the copy, and the owner's file is not touched.
    """
    source = owner_opencode_login()
    owner_data, data = source.parent.parent.resolve(), data_home.resolve()
    if data.is_relative_to(owner_data) or owner_data.is_relative_to(data):
        raise RuntimeError("BLOCKED: OpenCode's data home must not be the owner's")
    details = source.lstat()
    if not stat.S_ISREG(details.st_mode) or details.st_uid != os.getuid():
        raise RuntimeError("BLOCKED: the OpenCode login must be an owned regular file")
    entry = json.loads(source.read_text(encoding="utf-8")).get(provider)
    if entry is None:
        raise RuntimeError(f"BLOCKED: OpenCode has no login for {provider}")
    target = data / "opencode" / "auth.json"
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump({provider: entry}, handle)
    except BaseException:
        target.unlink(missing_ok=True)  # never a partial login left in a retained tmp_path
        raise
    return target


def drop_opencode_login(copy: Path) -> None:
    """Remove a `copy_opencode_login` copy, and fail when it is still there."""
    copy.unlink(missing_ok=True)
    if copy.exists() or copy.is_symlink():
        raise RuntimeError(f"the copied OpenCode login is still at {copy}")


def claude_first_run_approved() -> bool:
    """The owner's approval to pass Claude's first run in a disposable home, never a default."""
    return os.environ.get("REMOTE_AGENTS_LIVE_CLAUDE_FIRST_RUN") == "owner-approved"


def claude_command(executable: Path, root: Path, *writable: Path) -> tuple[str, ...]:
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if claude_first_run_approved():
        # In this disposable home only. Left unset, a drill stays BLOCKED at the theme screen.
        (root / ".claude.json").write_text(
            # The outside-read notice shows once; the owner's own home has already passed it.
            json.dumps(
                {
                    "hasCompletedOnboarding": True,
                    "hasSeenAutoModeOutsideReadPrompt": True,
                    "theme": "dark",
                }
            )
        )
    source = Path.home() / ".claude/.credentials.json"
    command = confined_command(
        executable,
        home=root,
        writable=writable,
        credentials=((source, root / ".claude/.credentials.json"),),
    )
    vault = root / "fixture-vault"
    (vault / "Portfolio").mkdir(parents=True)
    (root / ".claude/portfolio-config.yaml").write_text(
        f"version: 1\nvault_dir: {json.dumps(str(vault))}\n"
    )
    (root / ".claude/projects-registry.yaml").write_text("version: 1\nprojects: []\n")
    return command


def live_requested(config) -> bool:
    from _pytest.mark.expression import Expression

    expression = Expression.compile(config.option.markexpr or "")
    return os.environ.get("REMOTE_AGENTS_LIVE_ACCEPTANCE") == "1" or (
        expression.evaluate(lambda name, **_: name == "live_acceptance")
        and not expression.evaluate(lambda _name, **_: False)
    )
