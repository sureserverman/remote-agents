#!/usr/bin/env python3
"""Synthetic supervisor session-id command for scripts/tests/test-host-interchange.py.

The test sets PLANNING_SUPERVISOR_ID_CMD to `python3 supervisor.py <session-id>`.
It prints that one session id line (the real protocol: the command prints the
managed session id and takes no arguments; the id is carried in this command's
own argv) and, when SYNTH_SUPERVISOR_PIDLOG is set, appends its pid so the test
can confirm no worker it spawned is left running.
"""
import os
import sys


def main(argv):
    if len(argv) != 2 or not argv[1]:
        print("supervisor fixture: expected one session id", file=sys.stderr)
        return 2
    log = os.environ.get("SYNTH_SUPERVISOR_PIDLOG")
    if log:
        try:
            with open(log, "a", encoding="utf-8") as fh:
                fh.write(f"{os.getpid()} {argv[1]}\n")
        except OSError:
            pass
    print(argv[1])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
