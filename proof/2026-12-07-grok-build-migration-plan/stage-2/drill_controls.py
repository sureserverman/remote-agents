"""Stage 2 gate drill: each pane's controls, through the production terminal composition.

Run with HOME, TMUX_TMPDIR and RA_DRILL_SOCKET naming the disposable drill. Prints pane ids,
stored generations, both surfaces' identity text, and each control's outcome with whether the
pane's screen changed. Sends nothing to a legacy pane's stop: its login prompt takes any key.
"""

import asyncio
import os
import sys
from pathlib import Path

from remote_agents.adapters.sqlite.cli_generations import SQLiteCliGenerations
from remote_agents.adapters.sqlite.database import open_database
from remote_agents.adapters.sqlite.session_store import SQLiteSessionStore
from remote_agents.adapters.telegram.service import session_row_parts
from remote_agents.application.session_folders import SessionFolders
from remote_agents.application.session_views import session_row
from remote_agents.composition.backend import generation_binder
from remote_agents.composition.tui import _local_runtime
from remote_agents.config import load_config
from remote_agents.production import ProductionPaths


async def main(mode: str) -> None:
    paths = ProductionPaths.for_home(Path(os.environ["HOME"]))
    config = load_config(paths.config_path)
    connection = open_database(config.database_path)
    store = SQLiteSessionStore(connection)
    project = Path(os.environ["HOME"]) / "dev" / "infra" / "grokdrill"
    projects = {r.project_id: project for r in await store.list()}
    runtime = _local_runtime(
        config,
        paths,
        projects,
        folder_for=SessionFolders(projects, None).folder_for,
        socket_name=os.environ["RA_DRILL_SOCKET"],
        generation_of=SQLiteCliGenerations(connection).generation_of,
    )
    terminal = runtime.terminal
    gateway = runtime.gateway
    inventory = await gateway.inventory()
    observations = [o for r in await store.list() if (o := await terminal.inspect(r.session_id))]
    if mode == "recover":
        await generation_binder(connection, terminal).recover(observations)
    for record in await store.list():
        pane = next(p for p in inventory.managed if p.session_id == record.session_id)
        print(
            f"{record.session_id} pane={pane.pane_id} pid={pane.process_id} "
            f"stored={record.cli_generation and record.cli_generation.value}"
        )
        print(f"  console row : {session_row(record)}")
        print(f"  telegram row: {session_row_parts(record).identity}")
        print(f"  attach      : {await terminal.copy_attach(record.session_id)}")
    if mode != "controls":
        return
    for record in await store.list():
        generation = record.cli_generation and record.cli_generation.value
        sid = record.session_id
        before = await gateway.capture(sid)
        prompt = await terminal.send_prompt(sid, "stage-2 drill marker, do not act")
        trust = await terminal.answer_trust(sid)
        stop = None
        if generation == "grok":
            stop = await terminal.graceful_stop(sid, record.profile_id)
        await asyncio.sleep(1.0)
        after = await gateway.capture(sid)
        print(
            f"{generation}: prompt={prompt.outcome.value}/{prompt.reason and prompt.reason.value} "
            f"trust_pressed={trust.pressed} stop={stop and stop.detail} "
            f"screen_unchanged={before == after}"
        )


asyncio.run(main(sys.argv[1]))
