# OpenCode host pairing: what it reaches (measured scope verdict)

> **Superseded in part on 2026-12-17.** New managed sessions now run on the shared service, so a
> paired client controls them. The rows below about a private server still hold. See
> [the new record](acceptance-2026-12-17-opencode-shared-service.md).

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

## Provider behavior after enabling remote access, and revocation

Measured in the same isolated network namespace and private HOME on `opencode v2.5.1`
(disposable state only; no owner credentials, route or machine-wide service):

| Operation | Provider command | Observed effect | What it is not |
|---|---|---|---|
| Route disablement | `opencode service set remote false` | Removes the `remote` key from `$XDG_CONFIG_HOME/opencode/service.json` (also when the service was running); the next start has no route to expose. The adapter restarts a serving service so a live tunnel is dropped too, then re-reads `route == none`. | Does not stop the service, rotate the password or settle existing grants by itself. |
| Client revocation | `opencode service unset password`, then `opencode service restart` (or next `service start`) | The provider writes a new random 43-character password to `service.json`. The previously granted token answers **401**, the old password answers **401**, the new password answers **200**. The adapter compares old and new before reporting success. | Does not remove the stored remote route (do both for external cleanup). `service set password <value>` would pass a secret in argv, so the adapter uses unset + restart instead. |
| Stopping the process | `opencode service stop` | The listener stops; the stored route and password remain unchanged. After a later start, a previously granted token still answers **200** (measured earlier: token survived a service restart; its stateless lifetime is about 400 days). | **Not revocation.** Stopping is not enough to revoke a paired client or disable the route. |

Other provider facts the adapter relies on:

- `opencode service start` starts the background service even when `service.json` carries
  `"disabled": true`; the adapter refuses Start while the configuration is disabled and
  never mutates that setting. A disabled service also refuses `opencode pair` until the
  operator unsets it.
- A foreign process listening on port 49374 makes `service status` print `stopped` and
  `service start` return without a verified service. The adapter checks the listener and the
  recorded identity (`$XDG_STATE_HOME/opencode/service.json`, verified by
  `GET /api/info` matching pid and version) and reports `foreign_listener`, never `serving`
  or a successful start.
- `service.json` and the state record are read with bounded size; every provider command
  receives an allowlisted environment (no owner session identity, token or unrelated
  variables) and its output is capped and never logged.
- Before minting a remote link the adapter requires fresh `confirmed=True` on that call, a
  verified serving identity, a non-broken route, and `cleanup_ready()` (writable config/state
  paths and an executable invocation available). No credential is returned when any is
  missing or when the re-read after the provider command does not show a valid configured
  route and verified service.

`tests/live/test_opencode_pairing_scope.py` pins these observations inside bubblewrap, and
`tests/unit/adapters/agents/opencode/test_pairing.py` plus the host-pairing service tests pin
the decisions, readback checks, serialization and fresh-confirmation rules without a service.

## Exposure held in the product (review repair)

The later review at `765e50a9` found that `PAIR_REMOTE` was still offered and authorized in the
product while OD-11 was unqualified. `REMOTE_EXPOSURE_QUALIFIED = False` now gates the shared
action list, the service refusal (`EXPOSURE_HELD`) and the adapter's `pair(remote=True)`;
local pairing, stop, route disablement and client revocation remain available. The settings
row and confirmation keep the withheld wording; the joined Stage 4 journey asserts remote is
absent on both surfaces while local pairing and revocation work. This is a separate hold from
the Stage 4 observation that pairing controls the shared service, not a running managed engine;
managed phone parity remains held, and the OD-11 external receipt remains open. The OD-11 live
probe was also tightened: it passes the one-use link only on stdin (never argv), requires
distinct evidence of a controlled action in the intended session, old-link refusal and
already-redeemed-client rejection while the service is reachable, independent route shutdown,
and treats timeouts or malformed client output as inconclusive.
