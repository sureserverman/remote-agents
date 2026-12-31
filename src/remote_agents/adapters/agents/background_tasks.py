"""Counting the work an agent's turn left running, from the list its hook sends."""

from __future__ import annotations

from collections.abc import Mapping

from remote_agents.ports.agent_activity import BackgroundWork


def counted_tasks(tasks: object) -> BackgroundWork | None:
    """The three counts of a list whose entries name their kind in `type`; None for no list, or an
    empty one: nothing runs, or the agent cannot say.

    `shell` and `subagent` are counted by name and every other entry as other work. The rest of an
    entry, a command among it, is not read.
    """
    if not isinstance(tasks, list) or not tasks:
        return None
    kinds = [task.get("type") if isinstance(task, Mapping) else None for task in tasks]
    shells, helpers = kinds.count("shell"), kinds.count("subagent")
    return BackgroundWork(shells, helpers, len(kinds) - shells - helpers)
