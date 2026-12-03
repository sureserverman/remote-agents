"""Harmless interactive fixture for the managed Codex startup review and idle composer."""

import os
import sys
import tty
from pathlib import Path


def paint(text):
    os.write(1, ("\033[2J\033[H" + text.replace("\n", "\r\n")).encode())


def review(menu):
    cursor = 1
    while True:
        rows = menu.replace("› 1.", "  1.").splitlines()
        for index, line in enumerate(rows):
            if line.startswith(f"  {cursor}."):
                rows[index] = "\033[1;7m› " + line[2:] + "\033[0m"
        paint("\n".join(rows))
        key = os.read(0, 1)
        if key == b"\x1b":
            movement = os.read(0, 2)
            if movement == b"[B":
                cursor = min(3, cursor + 1)
            elif movement == b"[A":
                cursor = max(1, cursor - 1)
        elif key == b"\r" and cursor == 3:
            return
        else:
            raise SystemExit("unexpected key on the hook review")


def main():
    tty.setraw(0)
    if Path(sys.argv[1]).exists():
        review(Path(sys.argv[2]).read_text().rstrip())
    draft = ""
    while True:
        paint(
            "READY\n\n› "
            + (draft or "Ask Codex to do anything")
            + "\n  fake-model default · "
            + Path.cwd().name
            + ("\n  ← for agents · ? for shortcuts" if not draft else "")
        )
        key = os.read(0, 1)
        if not key:
            break
        if key in (b"\r", b"\n"):
            if draft == "/exit":
                return
            raise SystemExit("unexpected conversational input")
        if key.isascii() and key >= b" ":
            draft += key.decode()


if __name__ == "__main__":
    main()
