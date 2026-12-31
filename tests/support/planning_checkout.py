"""Where the planning plugin's sources and built packages are: this repo's own `planning/`.

The handoff writer the tests run for real is built and committed there, so it is on every
machine that has the tests, and none of them skips for want of it.
"""

from __future__ import annotations

from pathlib import Path

PLANNING = Path(__file__).resolve().parents[2] / "planning"
