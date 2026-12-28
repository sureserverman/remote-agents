# The macOS release job ran into its 30-minute limit

Date: 2026-12-22. Runs read: the `suites (macos-latest)` jobs of tags v0.81.0 to v0.88.1.

Cause: 42 test servers each waited about 35 seconds for a host name lookup on GitHub's macOS
runner. This is inferred from the logs below, not measured on a runner. Python's `HTTPServer`
asks for the name of the address it binds.
`tests/unit/adapters/agents/opencode/test_shared.py`, new in v0.84.0, starts such a server in
nearly every test and waits for it without a limit. So nothing failed, and no single test came
near the 300-second limit: one worker was simply busy for 25 minutes.

Evidence: the job logs. Every run is at normal speed up to about 94 %, then prints nothing for 12
to 14 minutes while the other workers have run out of tests, then finishes the rest of the slow
worker's block. v0.88.0:

```text
20:20:35  ........................................................................ [ 94%]
20:33:48  ........................................................................ [ 94%]
20:33:54  ........................................................................ [ 95%]
20:37:50  ##[error]The operation was canceled.
```

| Tag | macOS job | Longest silence | Silence ends after |
|---|---|---|---|
| v0.81.0, v0.81.1, v0.81.2 | passed, 11.4 to 11.6 min | none | |
| v0.84.0 | cancelled | 13.6 min | 25.39 min |
| v0.84.1 | cancelled | 14.2 min | 25.42 min |
| v0.87.0 | cancelled | 13.6 min | 25.40 min |
| v0.88.0 | cancelled | 13.2 min | 25.37 min |
| v0.88.1 | cancelled | 11.7 min | 26.02 min |

- The test file makes 42 server starts at v0.84.0, v0.84.1, v0.87.0 and v0.88.0, counted
  by running it at each.
- The same end to within three seconds, in four separate runs, is a fixed wait repeated a
  fixed number of times. A slow machine or a growing suite does not do that.
- v0.88.1 was still running when the cause was named. It added two such servers in a neighbouring
  test file, and its silence ended 38 seconds later than before. One more wait fits that; both on
  the same worker would have been about 70.
- A related fault of these images is on record: a reverse lookup of the runner's own host name
  fails ([runner-images 8649](https://github.com/actions/runner-images/issues/8649)).

v0.85.0, v0.85.1 and v0.86.0 were cancelled the same way; their logs were not read.

**Not measured:** the lookup itself, on a runner. The logs show only dots, and the owner's own Mac
answers it in 0.02 s. The macOS job of the next tag is the test of this record: it should take
about as long as v0.81.2's.

**v0.89.0 did not answer it.** Its macOS job (run 51043680794) was cancelled twice on 2026-12-22
after 15 minutes in the queue, before any step ran: "The job was not acquired by Runner of type
hosted even after multiple attempts", with a notice about macOS arm64 capacity. That is GitHub's
queue, not this fault and not our 30-minute limit. The fix stays unmeasured on a runner until a
macOS job of v0.89.0 or later runs its tests.

**The third attempt answered it (2026-12-22).** The job ran its tests in 13.5 minutes, close to
v0.81.2's 11.6, with no long silence. The cause above holds.

It ended red all the same, on faults the 30-minute stop had hidden: 5 failed, 4 errors, 13087
passed. All are in tests or in a development script, none in what is installed.

| What failed on macOS | Why | Now |
|---|---|---|
| 4 teardowns in `test_context_window.py` | macOS refuses to shut down a listening socket | a last connection ends the wait |
| `test_hooks.py`, an unknown provider | argparse there quotes the choices | quotes are left out of the comparison |
| `test_drill_helper.py`, the interrupt | bash 3.2 cannot undo an ignored signal with `trap` | `drill_tmux.sh` undoes it through `perl` |
| `test_screen_check.py`, a reused pid | `ps` gives start times in whole seconds | the test waits longer than one |
| `test_socket_cleanup_runs_once.py` | it replaced the `ps` call its own subject makes there | the owner is asked before |
| `test_tui_host_remote_control.py`, starting the shared service | its wait ended before the dialog was drawn | it waits for the drawn dialog |

The first five rows were seen fixed on the owner's Mac (macOS 27.2.1). The last one was a
300-second time limit. A console test that fails with a dialog open could not close its app, so it
hung and its own message was lost. `tests/unit/adapters/tui/conftest.py` answers the dialog first
now, so the next failure is shown. What failed there first was unknown until v0.92.0, below: the
file passed on the owner's Mac, also with 24 workers.

**v0.90.0 has no macOS result yet.** Its job (run 51090170273) was cancelled three times on
2026-12-22, each after 15 minutes in the queue and before any step ran, for the same lack of a
runner as v0.89.0's first two. Lint and Linux passed.

**v0.91.0 has none either.** Its job (run 51150227104) was cancelled the same day after 15 minutes
in the queue, with no runner. Lint and Linux passed.

**v0.92.0 ran, and named the last fault (2026-12-23).** Its job (run 51264236996) took 12 minutes:
13842 passed, 1 failed. The one is the unknown row above, and its message was kept this time: `No
nodes match '#status' on OpenCodePairingActionModal()`. The test's wait ended once the dialog was on
the screen stack, before its widgets existed. The waits in that file now ask that it is mounted. The
fault was the test's, not the console's.

The same run's Linux job failed on another test's timing: a feed row's age went from `0s` to `1s`
between two paintings. The same commit had passed on `main` 15 minutes earlier.

## What was changed

The test servers bind without the lookup (`tests/support/loopback_http.py`), and
`tests/architecture/test_test_servers_skip_the_name_lookup.py` keeps it that way for every test CI
runs. The workflow was not changed: its limit was right to stop these runs.

## BL-196: the drill helper's timeout on the Mac (2026-12-26)

`tests/contract/test_drill_helper.py::test_a_command_that_ignores_the_stop_is_ended_all_the_same`
allowed 10 s while the helper's own worst case for a command that ignores TERM is 5 s for the
command plus the same grace for each pane program. The test now allows 20 s, like its two
siblings, and `drill_tmux.sh` still ends the command when a stop lands before its pid is known.

Repeated on the drill Mac over SSH, 20 times under `-n 4` load, on 2026-12-26:

| Host | Shell | Repeats | Result | Each run |
|---|---|---|---|---|
| macOS 27.3.0 arm64, drill host `192.168.0.149` | GNU bash 3.2.57(1)-release | 20, `uv run --locked pytest -q -n 4 --durations=0 ... -k ignores_the_stop` | 20 passed in 30.10 s | 5.86 s to 6.23 s |

No service was started and no bot token was used. The early-stop test
(`test_a_stop_before_the_commands_id_is_known_still_ends_it`) is covered on Linux by the helper's
own contract suite.
