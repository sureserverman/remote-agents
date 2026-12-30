"""The handoff envelope's shared fixtures, `planning/contracts/handoff/`, for this repo's tests.

The planning plugin's writer runs the same files in its own `test-handoff-fixtures.py`. The
loader is the folder's `check.py`, so both sides fill the placeholders in the same way.
"""

from __future__ import annotations

import importlib.util

from planning_checkout import PLANNING

_SPEC = importlib.util.spec_from_file_location(
    "handoff_fixture_set", PLANNING / "contracts" / "handoff" / "check.py"
)
assert _SPEC is not None and _SPEC.loader is not None
FIXTURES = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(FIXTURES)
