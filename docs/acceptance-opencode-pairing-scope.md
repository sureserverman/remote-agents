# OpenCode host pairing: what it reaches (measured scope verdict)

Date: 2026-12-16
Task: 2026-12-15 repair plan, Task 4.1. Honors DEC-126, DEC-145. Implements ARCH-04.
Measured build: `opencode v2.5.1`, Linux x86-64, tmux 3.4, local loopback model, private HOME.

## How this was measured

`tests/live/test_opencode_pairing_scope.py` runs its probe inside an isolated network
namespace (`bwrap --unshare-net --unshare-pid`) with a private HOME, two managed roots (each on
the per-session server this service owns, launched through `build_launch_profile`), one
shared-service-owned pane, the machine-wide background service and a second HTTP client holding
the token redeemed from `opencode pair`. It checks port 49374 is free before starting and fails
closed when bubblewrap or the version is unavailable. It contacts no owner service and records
only redacted booleans and counts; a guard refuses to write a summary containing any password,
link or token.

Command (live opt-in, passes):

```text
REMOTE_AGENTS_LIVE_ACCEPTANCE=1 uv run --locked pytest -q tests/live/test_opencode_pairing_scope.py
```

Normal suite (skips): `uv run --locked pytest -q tests/live/test_opencode_pairing_scope.py`.

## Explicit route verdicts

| Route | Verdict | What was observed |
|---|---|---|
| Host pairing link → session owned by the **shared service** | **supported** | Pair code redeems once (a second redemption answers 401); its token authenticates the shared service (200) and is refused by an owned server (401). A shared-service pane raised a pending ask; the token listed it, answered it once (204) and the original pane showed the continuation. The same happened on a second turn after `opencode service restart`. |
| Host pairing link → managed root on an **owned per-session server** | **host-only** | The shared service lists both managed roots' stored history and reconstructs their `active` entries and pending asks from the shared data directory, both before and after a shared-service restart. The listed request id is **not** the owned server's request id. Replying with the owned request id through the shared service answers **404**; the owned ask remains. Replying with the shared service's reconstructed id answers **204** and clears only the reconstructed copy — the owned server still holds the live ask and the original pane still shows it, so that 204 is a false success, not control. |
| Pending input through the **shared service** to an owned conversation | **not bridged** | A shared prompt to an idle owned conversation returns the created item (`delivery: steer`) and starts a turn in the shared process (`MARKER_CONTROLB` reached the model with an ask). The original owned pane showed neither the marker nor the ask; the owned server's permission API stayed empty. Answering the shared ask ran the shared turn, but the original pane never showed the continuation and still showed its own previous turn. |
| Owned root → shared control | **read-only reconstruction** | History, active entries and pending asks are listed from shared storage; no answer sent through the shared service settles the owned live root. |
| Direct provider pairing on the **owned server** (`POST /api/pair` → `/auth/connect/<code>`) | **supported-local-only** | The owned server's own pairing route returned 200 and its token redeemed (200), authenticated that owned server (200), was refused by the shared service (401), answered that root's live ask (204) and the original pane continued. Its `/api/info` URLs are loopback-only; host pairing does not bridge to it and no provider tunnel is exposed for it. |
| **Managed phone parity** | **held** | There is no provider-supported path from host pairing to an owned per-session server. This is a recorded negative capability, not parity: it requires a reviewed architecture change. Do not move all sessions onto the shared daemon, forward a raw server password, start a public listener on the owner host, share session ownership by default, or break plugin attribution. |

## Before and after restart

Observations of the owned roots were identical before and after `opencode service restart`:
history listed (`2` roots), active entries listed for both roots, pending asks listed for both
roots (reconstructed), reply with the owned request id answered 404, and both owned asks
remained pending. The owned roots' own panes were unaffected across the restart and continued
when answered through their owned servers (204; `MARKER_OWN*0` appeared in the original pane).
The other root's ask remained pending while the first was answered, so per-session isolation is
preserved.

## Granted access versus link redemption

- The pairing **code** is single-use and short-lived: redeeming it twice answers 401, and the
  used link stays 401 after the service restart.
- The **granted session token** is stateless and survives the service restart (200 before and
  after; the service pid changed). Its first token segment decodes to a lifetime of about
  **400 days** from issue. Stopping or restarting the service does not revoke it; revocation
  needs a provider-supported credential change or revocation path (Task 4.2/4.3).

## Plugin attribution

The generated plugin was installed in the disposable HOME. Both owned roots' spooled events
carried their managed session ids, and every spooled event belonged to one of those two managed
roots. The shared service ran without a managed session identity, so its turns produced no
managed attribution. Keeping owned per-session servers preserves attribution; running managed
sessions on the shared service would not.

## What stays open (not claimed here)

- A physical phone demo (OD-3) and any external reachability test. The internet-exposing route
  is allowed only on a disposable isolated host under OD-11 in Task 4.3; no owner credentials,
  live bot, public listener or machine-wide service change was used here.
- A provider-supported authenticated bridge from host pairing to an owned server. This note
  establishes that the provider does not have one on 2.5.1; managed-phone parity stays held
  until a reviewed architecture decision changes the scope or the provider adds a route.
