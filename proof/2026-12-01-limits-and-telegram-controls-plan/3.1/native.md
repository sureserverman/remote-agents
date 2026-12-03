# Codex startup hook review

Verified on Codex CLI 0.173.0 with a separate short Codex home, project and private tmux socket per run. The native isolation harness mounted the login read-only. Each hook was an inert command in the fixture. Each run retired its own socket and home.

| Observation | Native result |
| --- | --- |
| Change the single pending hook from `/usr/bin/true` to `/bin/true` while the native menu stays open | The provider key and menu count stayed the same. The daemon's `hooks/list` changed its hash from `5bcf5439…` to `82903ea5…`. The native Trust all choice persisted the **first** hash in `config.toml` under `hooks.state.<key>.trusted_hash`. The daemon then reported the second hook as modified. |
| Read the daemon's loaded threads before answering | Empty. The new thread appeared after the answer. A thread-scoped query cannot recover the startup popup's frozen snapshot at this point. |
| Select native Trust all on a fresh one-hook home | The provider reported trusted and stored the hash under the hook's source key in that home. The process remained live. The SessionStart marker was absent at the five-second readback. |
| Select native Continue without trusting on another one-hook home | The provider still reported untrusted. No trust hash or SessionStart marker appeared. The process remained live. |
| Send both requests through the implemented adapter on a third fixture (3 December) | The affirmative request returned `identity_unavailable`, leaving the menu up. The decline returned `declined`. The composer was visible, the pane remained live, and the provider still reported untrusted. |

The startup screen supplies a count and three choices. A fresh daemon query identifies configuration changes, but cannot establish what the already-open menu will trust. The implementation therefore uses the plan's affirmative refusal on this version. Native approval was qualified directly in the fixture. Remote affirmative execution remains unqualified.
