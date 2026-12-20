"""A profile that declares several programs must be readable as each of them (BL-154).

`programs` is how shared code learns that one profile id names more than one program, so the
terminal, the binder and the views can key each pane by the program it runs. A declaration the
terminal cannot read with -- a program with no composer, one that reuses the profile's own
name, or a hook no licence answers -- would leave its panes untyped or its hook refused. So each
declared program is held here to what those readers need from it.
"""

from __future__ import annotations

from kit import drive_or_skip

from remote_agents.adapters.agents.hook_licences import HOOK_NAMES, hook_licence
from remote_agents.adapters.agents.registry import profile_composers, program_table


def test_programs_contract(descriptor) -> None:
    """Each other program has a name of its own, a composer under its key, and a licensed hook."""
    programs = drive_or_skip(descriptor, "programs")
    names = [programs.own, *(program.name for program in programs.others)]
    assert len(set(names)) == len(names), f"{descriptor.profile_id} declares a name twice: {names}"
    assert programs.others, "a profile declaring `programs` runs more than its own program"
    assert programs.launches in names, "a launch runs one of the declared programs"
    composers = profile_composers()
    table = program_table()
    for program in programs.others:
        key = table.controls_key(descriptor.profile_id, program.name)
        assert key == f"{descriptor.profile_id}@{program.name}"
        assert composers[key].composer is program.screens.composer is not None
        if program.hook is not None:
            assert program.hook in HOOK_NAMES
            assert hook_licence(program.hook) is not None
