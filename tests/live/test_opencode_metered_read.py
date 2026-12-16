"""OD-10: one read-only OpenCode account-limits probe through the existing provider.

This live check runs only when both `REMOTE_AGENTS_LIVE_ACCEPTANCE=1` and
`RA_OC_READ_METERED_LIMITS=1` are set. It is deliberately separate from the product route: it
calls `OpenCodeAccountLimitsReader.probe()`, which reads the already running shared OpenCode
service's documented read-only limits route with the service's local password but never marks
the shape qualified or live. The product `limits()` route keeps answering `UNQUALIFIED`
without making a request. The probe never starts that service, changes settings, copies
credentials, requests a login, or spends quota. The provider login stays inside OpenCode.

If the service, its account scope or a metered shape is unavailable, the probe stops with
`BLOCKED` and records no claimed sample. Set `RA_OC_METERED_RECEIPT` to write the sanitized
receipt (labels, percents, reset instants, source and `qualified: false`; no workspace or budget
identifiers, links or credentials).
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path

import pytest

from remote_agents.adapters.agents.opencode.usage import OpenCodeAccountLimitsReader
from remote_agents.ports.agent_usage import LimitsAbsence, LimitsNote

pytestmark = pytest.mark.live_acceptance

LIVE_FLAG = "REMOTE_AGENTS_LIVE_ACCEPTANCE"
READ_FLAG = "RA_OC_READ_METERED_LIMITS"
RECEIPT_VARIABLE = "RA_OC_METERED_RECEIPT"


def _unavailable_reason(answer) -> str:  # noqa: ANN001 - a port value in a live probe
    if answer.note is LimitsNote.SIGN_IN:
        return "existing provider is not signed in to a Console workspace"
    if answer.absence is LimitsAbsence.NO_READING:
        return "no running shared OpenCode service answer was available"
    if answer.absence is LimitsAbsence.UNREADABLE:
        return "the local service route refused or returned an unqualified shape"
    return "the existing provider returned no metered limits"


def _sanitized_receipt(answer) -> dict[str, object]:  # noqa: ANN001
    windows = []
    budget_count = 0
    for window in answer.windows:
        if window.label in {"rolling", "weekly", "monthly"}:
            label = window.label
        else:
            budget_count += 1
            label = f"budget-{budget_count}"
        windows.append(
            {
                "label": label,
                "used_percent": window.used_percent,
                "resets_at": window.resets_at.isoformat() if window.resets_at is not None else None,
            }
        )
    return {
        "source": answer.stale_source,
        "live": answer.live,
        "qualified": answer.qualified,
        "observed_at": answer.observed_at.isoformat() if answer.observed_at else None,
        "account_scope": "OpenCode Console workspace",
        "windows": windows,
    }


def test_opencode_metered_read_round_trips_a_sanitized_receipt(
    caplog: pytest.LogCaptureFixture,
) -> None:
    if os.environ.get(LIVE_FLAG) != "1" or os.environ.get(READ_FLAG) != "1":
        pytest.skip("OpenCode metered read is a separate OD-10 opt-in probe")
    reader = OpenCodeAccountLimitsReader(home=Path.home())
    with caplog.at_level(logging.DEBUG):
        answer = reader.probe()
    if not answer.windows:
        pytest.skip(f"BLOCKED: {_unavailable_reason(answer)}")
    # The probe records the shape only: an unqualified sample is never live and the product
    # route still withholds it until a separate authorized change qualifies the shape.
    assert answer.live is False
    assert answer.qualified is False
    assert reader.limits().absence is LimitsAbsence.UNQUALIFIED
    assert answer.stale_source == "OpenCode API"
    assert answer.observed_at is not None
    assert answer.observed_at.tzinfo is not None
    assert abs((datetime.now(UTC) - answer.observed_at).total_seconds()) < 120
    for window in answer.windows:
        assert window.label.strip()
        assert 0 <= window.used_percent <= 100
        if window.resets_at is not None:
            assert window.resets_at > answer.observed_at
    receipt = _sanitized_receipt(answer)
    assert receipt["windows"]
    receipt_text = json.dumps(receipt, sort_keys=True)
    assert "workspace-" not in receipt_text and "budget-synthetic" not in receipt_text
    assert "password" not in receipt_text.lower() and "token" not in receipt_text.lower()
    assert "Authorization" not in caplog.text and "Basic " not in caplog.text
    target = os.environ.get(RECEIPT_VARIABLE, "").strip()
    if target:
        path = Path(target)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
