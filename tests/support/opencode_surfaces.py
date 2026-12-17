"""The owner's two surfaces over one composed service, for the live OpenCode drills.

`Phone` is the production Telegram composition with an in-memory chat for its transport.
`Console` is the real `remote-agents tui` process in a terminal of its own. Both offer the same
few acts, so one drill can be run from either, and both read only what the owner would see.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import sys
import time
from collections.abc import Callable
from html import unescape
from pathlib import Path
from typing import Any

from fake_telegram import FakeChat
from opencode_shared import LabFailure, SharedServiceLab, wait_until

_LINK = re.compile(r"https?://\S+/auth/connect/[A-Za-z0-9._-]+")


class Phone:
    """The bot, driven by commands, button presses and typed text."""

    def __init__(self, bot: Any) -> None:
        self._bot = bot
        self._chat = FakeChat()

    def _board(self) -> Any:
        return self._chat.messages[self._bot.view.anchor()]

    def _text(self) -> str:
        return unescape(re.sub(r"<[^>]+>", "", self._board().text))

    async def _press(self, label: str) -> str:
        buttons = [b for row in self._board().reply_markup.inline_keyboard for b in row]
        for button in buttons:
            if label in button.text:
                await self._bot.callback(self._chat.press(button.callback_data), None)
                return self._text()
        labels = [button.text for button in buttons]
        raise LabFailure(f"the bot draws no {label!r} among {labels} under:\n{self._text()}")

    async def _open(self, session: str) -> None:
        await self._bot.sessions_command(self._chat.message_update("/sessions"), None)
        # The list names the session beside its number, and the buttons carry the number.
        row = re.search(rf"{re.escape(session)} (#\d+)\b", self._text())
        if row is None:
            raise LabFailure(f"the bot lists no {session!r}:\n{self._text()}")
        await self._press(f"{row.group(1)} ")

    async def send(self, session: str, text: str) -> None:
        """Send one message, again while the bot answers that it was not sent.

        A pane that is coming back from a service restart is not typed into, and the bot says so.
        """
        for _ in range(15):
            await self._open(session)
            await self._press("Send message")
            before = set(self._chat.messages)
            await self._bot.text(self._chat.message_update(text), None)
            said = [m.text for key, m in self._chat.messages.items() if key not in before]
            if not any("Not sent" in each for each in (*said, self._text())):
                return
            await asyncio.sleep(1)
        raise LabFailure(f"the bot never sent {text!r}:\n{self.shows()}")

    def shows(self) -> str:
        """What the owner is looking at, for a failure worth reading."""
        return "\n".join(self._chat.transcript()[-3:])

    async def approve(self, session: str) -> None:
        await self._open(session)
        await self._press("Allow once")
        if "The request changed since this was shown" in self.shows():
            raise LabFailure(f"the bot answered an old request:\n{self.shows()}")

    async def _pairing(self, action: str) -> str:
        await self._bot.pair_command(self._chat.message_update("/pair"), None)
        return await self._press(action)

    async def link(self) -> tuple[str, str]:
        """What the bot says a link grants, and the link it then sends."""
        question = await self._pairing("Mint local-only link")
        before = set(self._chat.messages)
        await self._press("Mint local-only link")
        sent = [m for key, m in self._chat.messages.items() if key not in before]
        for message in sent:
            if (found := _LINK.search(unescape(message.text))) is not None:
                if not message.protect_content:
                    raise LabFailure("the bot sent a link that can be forwarded")
                return question, found.group(0)
        raise LabFailure("the bot sent no link")

    async def revoke(self) -> tuple[str, str]:
        """What the bot asks before it revokes the clients, and what it says afterwards."""
        question = await self._pairing("Revoke paired clients")
        return question, await self._press("Revoke paired clients")

    async def stop_service(self) -> str:
        return await self._pairing("Stop shared service")

    async def offers(self) -> str:
        """Every pairing action the bot offers now."""
        await self._bot.pair_command(self._chat.message_update("/pair"), None)
        return " ".join(b.text for row in self._board().reply_markup.inline_keyboard for b in row)


class Console:
    """The local terminal surface, driven by its keys and read from its screen."""

    def __init__(self, lab: SharedServiceLab, config: Path, environment: dict[str, str]) -> None:
        self._lab = lab
        # The folder above, because a socket path may hold only 107 bytes.
        self._socket = lab.root.parent / "console.sock"
        self._environment = environment
        self._command = (
            *("env", "-u", "TMUX", "-u", "TMUX_PANE"),
            *(sys.executable, "-m", "remote_agents", "tui", "--config", str(config)),
        )

    def _tmux(self, *arguments: str) -> str:
        return subprocess.run(
            ["tmux", "-S", str(self._socket), *arguments],
            cwd=self._lab.root,
            env=self._environment,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        ).stdout

    def _screen(self) -> str:
        """The screen as one line, so a sentence that wraps is still found."""
        drawn = re.sub(r"[│▌▊▎╭╮╰╯─▔▁]", " ", self._tmux("capture-pane", "-p"))
        return " ".join(drawn.split())

    def _until(self, condition: Callable[[str], Any], why: str, timeout: float = 30) -> str:
        if not wait_until(lambda: condition(self._screen()), timeout=timeout):
            raise LabFailure(f"the console never {why}:\n{self._tmux('capture-pane', '-p')}")
        return self._screen()

    def _start(self) -> None:
        self._tmux("kill-session")
        self._tmux("new-session", "-d", "-x", "150", "-y", "60", *self._command)
        self._until(lambda text: "Sessions" in text and "running" in text, "drew its dashboard")

    def _selected(self, label: str) -> bool:
        """Whether the row under the cursor, which is the bold one, is the one with this label."""
        for line in self._tmux("capture-pane", "-pe").splitlines():
            before, found, _ = re.sub(r"\x1b\[(?!0?m|1m)[0-9;]*m", "", line).partition(label)
            if found and before.rfind("\x1b[1m") > max(
                before.rfind("\x1b[0m"), before.rfind("\x1b[m")
            ):
                return True
        return False

    def _choose(self, label: str) -> None:
        self._until(lambda text: label in text, f"drew a row {label!r}")
        for _ in range(30):
            if wait_until(lambda: self._selected(label), timeout=0.6, step=0.1):
                self._tmux("send-keys", "Enter")
                return
            self._tmux("send-keys", "Down")
        raise LabFailure(f"the console's cursor never reached {label!r}")

    def _open_pane(self, session: str) -> None:
        """From the list into the session's own pane, the way the owner answers it there."""
        self._start()
        self._tmux("send-keys", "Tab")
        self._choose(session)
        self._until(
            lambda text: "Ask anything" in text or "Build ·" in text or "Allow once" in text,
            f"opened the pane of {session}",
        )

    async def send(self, session: str, text: str) -> None:
        await asyncio.to_thread(self._open_pane, session)
        self._tmux("send-keys", "-l", text)
        await asyncio.to_thread(self._until, lambda drawn: text in drawn, "took the typed text")
        self._tmux("send-keys", "Enter")

    async def approve(self, session: str) -> None:
        await asyncio.to_thread(self._open_pane, session)
        await asyncio.to_thread(self._until, lambda text: "Allow once" in text, "drew the request")
        self._tmux("send-keys", "Enter")

    def _actions(self) -> str:
        self._start()
        self._tmux("send-keys", ",")
        self._choose("OpenCode Remote Control")
        return self._until(lambda text: "Choose an action" in text, "offered the pairing actions")

    async def offers(self) -> str:
        """Every pairing action the console offers now."""
        return (await asyncio.to_thread(self._actions)).partition("Choose an action")[2]

    def _pairing(self, action: str, then: Callable[[str], Any]) -> str:
        self._actions()
        self._choose(action)
        return self._until(then, f"answered {action!r}")

    async def link(self) -> tuple[str, str]:
        label = "Mint local-only link"
        question = await asyncio.to_thread(
            self._pairing, label, lambda text: "Mint a pairing link?" in text
        )
        await asyncio.to_thread(self._choose, label)
        shown = await asyncio.to_thread(self._until, _LINK.search, "showed the link", 60)
        found = _LINK.search(shown)
        self._tmux("send-keys", "Escape")
        if found is None:
            raise LabFailure("the link left the screen before it was read")
        return question, found.group(0)

    async def revoke(self) -> tuple[str, str]:
        label = "Revoke paired clients"
        question = await asyncio.to_thread(
            self._pairing, label, lambda text: "Choose an action" not in text and label in text
        )
        await asyncio.to_thread(self._choose, label)
        # The status line is drawn again, as a sentence, once the change is confirmed.
        said = await asyncio.to_thread(
            self._until, lambda text: "local only." in text, "confirmed the revocation", 60
        )
        return question, said

    async def stop_service(self) -> str:
        return await asyncio.to_thread(
            self._pairing,
            "Stop shared service",
            lambda text: "Choose an action" not in text and "Stop it first" in text,
        )

    def shows(self) -> str:
        return self._tmux("capture-pane", "-p")

    def close(self) -> None:
        self._tmux("kill-session")


async def eventually(condition: Callable[[], Any], why: str, timeout: float = 30) -> Any:
    """The first truthy answer of a coroutine function, or a failure that says what never was."""
    deadline = time.monotonic() + timeout
    while not (value := await condition()):
        if time.monotonic() > deadline:
            raise LabFailure(f"never {why}")
        await asyncio.sleep(0.2)
    return value
