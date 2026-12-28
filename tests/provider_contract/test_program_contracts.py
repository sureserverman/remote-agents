"""A profile that declares its program must be readable as it, and only as it (DEC-177).

`program` is how shared code learns that a profile's alias can be repointed under a live pane, so
the terminal types only into a pane whose process was read to be that program. A declaration with
no composer, or one whose version line matches anything, would leave its panes untyped or
unguarded. So each declared program is held here to what those readers need from it.
"""

from __future__ import annotations

import re

from kit import drive_or_skip

from remote_agents.adapters.agents.registry import profile_composers, program_table
from remote_agents.domain.cli_generation import UNVERIFIED_LABEL


def test_program_contract(descriptor) -> None:
    """A name that is not `unverified`, a composer to type with, and a version line that tells."""
    program = drive_or_skip(descriptor, "program")
    assert program.name.strip() and program.name != UNVERIFIED_LABEL
    assert program.label.strip()
    assert re.match(program.version_line, "") is None
    assert re.match(program.version_line, "some other program 1.2.3") is None
    key = str(descriptor.profile_id)
    table = program_table()
    assert table.controls_key(key, program.name) == key
    assert table.controls_key(key, None) is None
    assert profile_composers()[key].composer is descriptor.composer is not None
