"""The fourth settings shape: one top-level entry with our name, in a file that is the owner's.

Every other entry of the file is somebody else's. Ours is recognised by its name and by holding
nothing but handlers that run our command, as this or another release may have written them: a
missing event or another time limit reads as an older one, and is replaced. An owner who switched
it off, gave it a matcher or put a handler of their own in it has made it theirs, and it is refused.

Unlike a settings file of the other shapes, this one holds nothing but hooks. So a file that would
be left empty was made by the install, and removal deletes it.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from shlex import split
from typing import Any

from remote_agents.adapters.agents.hook_settings import (
    HookInstallError,
    _detected_style,
    _HookProvider,
    _NamedEntry,
    _read_settings,
    _refuse_a_folder_we_cannot_use,
    _refuse_another_users,
    _refuse_if_changed_since_it_was_read,
    _runs_our_command,
    _write_atomically,
    read_hook_document,
)
from remote_agents.ports.hook_review import HookState

_LARGEST = 1024 * 1024
#: A piece of a shell word: quoted, escaped or plain.
_PIECE = re.compile(r"""'[^']*'|"(?:\\.|[^"\\])*"|\\.|[^\s;&|<>()'"\\]""", re.DOTALL)
#: A `#` opens a comment where a word could begin; inside one it is only a letter of it. What a
#: redirect points at is no word of the command.
_PARTS = re.compile(
    rf"#[^\n]*|\d*[<>]+[&|]?[ \t]*(?:{_PIECE.pattern})*"
    rf"|(?P<word>(?:{_PIECE.pattern})+)|(?P<end>[;&|()\n])|(?P<open>['\"\\])",
    re.DOTALL,
)
_SHELLS = frozenset({"sh", "bash", "dash", "zsh", "ksh"})
_MODULE = {"-mremote_agents": ("-m", "remote_agents")}
#: Programs whose arguments are text: our command among them is named and not run. Any other program
#: that is given our command is taken to run it, as `nohup` does.
_SAY = frozenset({"echo", "printf", "grep", "true", "false", ":", "test", "[", "cat", "logger"})


def install_named_entry(path: Path, provider: _HookProvider, command: str) -> tuple[bool, str]:
    """Write our entry, in place of an older one of ours; whether that changed the file."""
    path, shape = path.absolute(), _shape(provider)
    _refuse_what_is_not_the_owners(path, writing=True)
    settings = _read_settings(path, None)
    document = settings.document
    if settings.content is not None and not document:
        raise HookInstallError(
            f"{path} holds an empty object, and a removal could not tell it from a file this "
            "installer made; it has been left untouched. Delete it and run this again."
        )
    _refuse_an_entry_that_is_not_ours(path, document, provider)
    installed = {**document, shape.key: _entry(command, provider)}
    content = settings.style.render(installed)
    note = _runs_beside(document, provider)
    if note:
        note = f". Note: {note} runs this command too, so each event is now reported twice"
    if content == settings.content:
        return False, f"agent hooks already current in {path}{note}"
    if settings.content is not None and shape.key not in document:
        restored = _detected_style(path, installed, content).render(document)
        if restored != settings.content:
            raise HookInstallError(
                f"{path} has been left untouched, because removing this entry again could not "
                "put the file back exactly as it is now"
            )
    _refuse_if_changed_since_it_was_read(path, settings.content)
    _write_atomically(path, content, settings.mode, follow_symlink=False)
    return True, f'installed the {provider.name} entry "{shape.key}" in {path}{note}'


def remove_named_entry(path: Path, provider: _HookProvider) -> tuple[bool, str]:
    """Take our entry out, and the file with it when it held nothing else."""
    path, shape = path.absolute(), _shape(provider)
    _refuse_what_is_not_the_owners(path, writing=True)
    if not path.exists():
        return False, f"no settings file at {path}"
    document = read_hook_document(path, None)
    _refuse_an_entry_that_is_not_ours(path, document, provider)
    note = _runs_beside(document, provider)
    if note:
        note = f". Note: {note} runs this command too, and was left as it is"
    if shape.key not in document:
        return False, f"no agent hooks in {path}{note}"
    settings = _read_settings(path, None)
    _refuse_an_entry_that_is_not_ours(path, settings.document, provider)
    left = {name: entry for name, entry in settings.document.items() if name != shape.key}
    _refuse_if_changed_since_it_was_read(path, settings.content)
    if left:
        _write_atomically(path, settings.style.render(left), settings.mode, follow_symlink=False)
        return True, f"removed agent hooks from {path}{note}"
    try:
        path.unlink()
    except OSError as error:
        raise HookInstallError(f"cannot delete {path}: {error}") from error
    return True, f"removed {path}, which held only this project's hooks"


def named_entry_state(path: Path, provider: _HookProvider, command: str) -> HookState:
    """`command` is what this build would write."""
    path, shape = path.absolute(), _shape(provider)
    _refuse_what_is_not_the_owners(path, writing=False)
    if not path.exists():
        return HookState.MISSING
    document = read_hook_document(path, None)
    if shape.key in document and not _is_ours(document[shape.key], provider):
        return HookState.EDITED
    if _runs_beside(document, provider):
        return HookState.EDITED
    if shape.key not in document:
        return HookState.MISSING
    runnable = os.access(split(command)[0], os.X_OK)
    current = runnable and document[shape.key] == _entry(command, provider)
    return HookState.INSTALLED if current else HookState.STALE


def runs_nothing_of_ours(path: Path, provider: _HookProvider) -> bool:
    """Whether no event can reach us through this file: no handler in it runs our command, or it is
    not JSON, and then the agent runs none of it. Raises for a file that cannot be read."""
    path = path.absolute()
    _refuse_what_is_not_the_owners(path, writing=False)
    if not path.exists():
        return True
    try:
        path.read_bytes()
    except OSError as error:
        raise HookInstallError(f"cannot read {path}: {error}") from error
    try:
        document = read_hook_document(path, None)
    except HookInstallError:
        return True
    ours = document.get(_shape(provider).key)
    switched_off = isinstance(ours, dict) and ours.get("enabled") is False
    if not switched_off and any(_runs_ours(command, provider.name) for command in _commands(ours)):
        return False
    return not _runs_beside(document, provider)


def _shape(provider: _HookProvider) -> _NamedEntry:
    assert provider.named_entry is not None
    return provider.named_entry


def _entry(command: str, provider: _HookProvider) -> dict[str, Any]:
    timeouts = dict(provider.timeouts)
    entry: dict[str, Any] = {}
    for event in provider.installed_events:
        handler: dict[str, Any] = {"type": "command", "command": command}
        if event in timeouts:
            handler["timeout"] = timeouts[event]
        matched = event in _shape(provider).matched_events
        entry[event] = [{"matcher": "", "hooks": [handler]} if matched else handler]
    return entry


def _is_ours(entry: object, provider: _HookProvider) -> bool:
    """Whether this or an older release wrote it: every handler ours, and no field beside them."""
    if not isinstance(entry, dict) or not entry:
        return False
    for listed in entry.values():
        if not isinstance(listed, list) or not listed:
            return False
        for item in listed:
            handlers = [item]
            if isinstance(item, dict) and "hooks" in item:
                if set(item) != {"matcher", "hooks"} or item["matcher"] != "":
                    return False
                handlers = item["hooks"]
            if not isinstance(handlers, list) or not handlers:
                return False
            if not all(_is_our_handler(handler, provider) for handler in handlers):
                return False
    return True


def _is_our_handler(handler: object, provider: _HookProvider) -> bool:
    return (
        isinstance(handler, dict)
        and {"type", "command"} <= set(handler) <= {"type", "command", "timeout"}
        and handler["type"] == "command"
        and type(handler.get("timeout", 0)) is int
        and isinstance(handler["command"], str)
        and _runs_our_command(handler["command"], provider)
    )


def _refuse_an_entry_that_is_not_ours(
    path: Path, document: Mapping[str, Any], provider: _HookProvider
) -> None:
    key = _shape(provider).key
    if key in document and not _is_ours(document[key], provider):
        raise HookInstallError(
            f'the "{key}" entry in {path} holds something this installer did not write; it has '
            "been left untouched. Take it out by hand and run this again."
        )


def _runs_beside(document: Mapping[str, Any], provider: _HookProvider) -> str:
    """The other entries that run our command, by name. One switched off runs nothing."""
    return ", ".join(
        f'"{name}"'
        for name, entry in document.items()
        if name != _shape(provider).key
        and not (isinstance(entry, dict) and entry.get("enabled") is False)
        and any(_runs_ours(command, provider.name) for command in _commands(entry))
    )


def _runs_ours(line: str, agent: str) -> bool:
    """Whether this command line runs the spool command for this agent, however an owner spelled
    it. Quoted text, a comment, or a run for another agent does not."""
    return any(_runs_it(words, agent) for words in _commands_on(line) if words)


def _commands_on(line: str) -> list[list[str]]:
    """The commands on a shell line, each as its words. `shlex` takes a quote in a comment for one
    that opens, and a quoted `#` for a comment."""
    commands: list[list[str]] = [[]]
    for part in _PARTS.finditer(line):
        if part["open"]:
            # A quote that never closes: the shell runs nothing of this command.
            commands.pop()
            break
        if part["end"]:
            commands.append([])
        elif part["word"] and part["word"] != "\\\n":
            commands[-1].append(_PIECE.sub(_unquoted, part["word"]))
    return commands


def _unquoted(piece: re.Match[str]) -> str:
    text = piece[0]
    if text[0] == "'":
        return text[1:-1]
    if text[0] == '"':
        return re.sub(r'\\([$`"\\\n])', lambda found: found[1].strip("\n"), text[1:-1])
    return text[1:].strip("\n") if text[0] == "\\" else text


def _runs_it(words: list[str], agent: str) -> bool:
    while words and re.match(r"\w+=", words[0]):
        words = words[1:]
    words = [part for word in words for part in _MODULE.get(word, (word,))]
    names = ["" if re.match(r"\w+=", word) else Path(word).name for word in words]
    if not names or names[0] in _SAY:
        return False
    for at, name in enumerate(names):
        if name in _SHELLS:
            scripts = zip(words[at + 1 :], words[at + 2 :], strict=False)
            return any(
                re.fullmatch(r"-\w*c", flag) and _runs_ours(said, agent) for flag, said in scripts
            )
        by_module = words[at : at + 2] == ["-m", "remote_agents"]
        if by_module or name == "remote-agents":
            rest = words[at + 1 + by_module :]
            pairs = zip(rest, rest[1:], strict=False)
            named = f"--provider={agent}" in rest or ("--provider", agent) in pairs
            return rest[:1] == ["agent-event"] and named
    return False


def _commands(held: object) -> Iterator[str]:
    """Every handler's command under one entry, whatever shape and depth the owner gave it."""
    waiting = [held]
    while waiting:
        held = waiting.pop()
        if isinstance(held, dict):
            if isinstance(held.get("command"), str):
                yield held["command"]
            waiting.extend(held.values())
        elif isinstance(held, list):
            waiting.extend(held)


def _refuse_what_is_not_the_owners(path: Path, *, writing: bool) -> None:
    """Refuse a link, another user's file or folder, and anything that is no plain file.

    Every session on the host runs what this file names. A link higher up (a symlinked home) is
    the host's.
    """
    folder, above = path.parent, path.parent.parent
    for part in (above, folder, path):
        if part.is_symlink():
            raise HookInstallError(f"refusing a symlink at {part}, on the way to the hooks")
    for part in (above, folder, path):
        try:
            found = part.stat()
        except FileNotFoundError:
            return
        except OSError as error:
            raise HookInstallError(f"cannot read {part}: {error.strerror}") from error
        _refuse_another_users(part, found)
    if not path.is_file() or path.stat().st_size > _LARGEST:
        raise HookInstallError(f"expected a regular hook file of at most 1 MiB at {path}")
    if writing:
        _refuse_a_folder_we_cannot_use(folder)
