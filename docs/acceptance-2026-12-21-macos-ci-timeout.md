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

## What was changed

The test servers bind without the lookup (`tests/support/loopback_http.py`), and
`tests/architecture/test_test_servers_skip_the_name_lookup.py` keeps it that way for every test CI
runs. The workflow was not changed: its limit was right to stop these runs.
