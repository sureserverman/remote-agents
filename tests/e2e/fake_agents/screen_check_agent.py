"""A harmless agent for the screen check: `readable` draws a composer, `unknown` a layout no
pattern reads, `noshell` a composer with no shell mode, `exit` leaves at once. It never runs what
it is given; an `Enter` ends it with an error, because the check must never press one. It marks
the home it was given (`$HOME/.screen-check-fake`), so a test can tell which home that was."""

import os
import sys
import time
import tty


def paint(text):
    os.write(1, ("\033[2J\033[H" + text.replace("\n", "\r\n")).encode())


def main():
    mode = sys.argv[1]
    if mode == "exit":
        print("fake agent: refusing to start", flush=True)
        # Lives past tmux's setup, as a real agent refusing a key does: a pane that dies later
        # has its screen scrolled for the "Pane is dead" notice, the case the check must survive.
        time.sleep(0.3)
        return
    with open(os.path.join(os.environ["HOME"], ".screen-check-fake"), "w") as mark:
        mark.write(mode)
    tty.setraw(0)
    draft = ""
    while True:
        if mode == "unknown":
            paint("FAKE AGENT 9.9\n\nA layout nothing reads.\n" + draft)
        elif draft.startswith("!") and mode != "noshell":
            paint("transcript\n\n! " + draft[1:] + "\n-- shell --")
        else:
            paint("transcript\n\n> " + (draft or "Type here") + "\n-- fake agent --")
        key = os.read(0, 1)
        if not key:
            break
        if key in (b"\r", b"\n"):
            paint("ENTER WAS PRESSED")
            time.sleep(30)
            raise SystemExit("the screen check pressed Enter")
        if key.isascii() and key >= b" ":
            draft += key.decode()


if __name__ == "__main__":
    main()
