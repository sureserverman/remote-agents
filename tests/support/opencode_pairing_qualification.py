"""Test-only OD-11 qualification path; never imported by production composition.

Production `OpenCodePairing` keeps `REMOTE_EXPOSURE_QUALIFIED = False` and the product stays
host-only with internet exposure withheld. The separately authorized OD-11 drill constructs
this subclass only after its disposable-host attestation, independent client and revocation
prerequisites have all passed. Unit tests drive this path with doubles before any live run.
"""

from __future__ import annotations

from remote_agents.adapters.agents.opencode.pairing import OpenCodePairing


class QualificationOpenCodePairing(OpenCodePairing):
    """The only adapter that may issue a remote link for the authorized OD-11 drill."""

    def _remote_exposure_allowed(self) -> bool:
        return True
