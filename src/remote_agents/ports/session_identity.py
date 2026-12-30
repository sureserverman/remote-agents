"""The name a managed launch answers to, shared by the two adapters that spell it."""

from __future__ import annotations

import re

HANDOFF_VERSIONS_VARIABLE = "PLANNING_HANDOFF_VERSIONS"
SUPPORTED_HANDOFF_VERSIONS = (1, 2)
"""Receiver versions advertised at launch, persisted independently of later upgrades."""

SESSION_ID_VARIABLE = "REMOTE_AGENTS_SESSION_ID"
"""One of the identity variables a managed launch adds to the curated environment.

The command is `SUPERVISOR_ID_COMMAND_VARIABLE`, below; the launch also advertises
`HANDOFF_VERSIONS_VARIABLE` for the complete receiver protocol. This one carries the session's
id into its own launch; a handoff writer does not trust it, and asks the command instead (DEC-128).

It is a contract between two adapters that may not import each other: `adapters/tmux` writes
it into the launch environment, and `adapters/agents` reads it to decide whether a hook
firing inside some agent belongs to this service at all. It sits in `ports` rather than in
`domain` because it is exactly that — a wire detail the two ends must spell identically —
and not a rule about how a session behaves. Putting an environment-variable name in `domain`
would pass the import check while making DEC-001's point in reverse: adapter details do not
become business rules just because both adapters can reach the layer holding them.

Under DEC-006 it is launch-time context and nothing more — the store and the tmux inventory
stay authoritative on which sessions exist, exactly as they are for a stop. Nothing reads
this variable to decide whether a session is real; it decides only whether a hook that has
already fired is one this service should hear about.
"""

SUPERVISOR_ID_COMMAND_VARIABLE = "PLANNING_SUPERVISOR_ID_CMD"
"""The command variable a managed launch adds: the command a handoff writer runs to ask who it is.

The command, not this variable, names the session (DEC-128). The writer runs it, and the command
resolves the session by its provider's own rule. So an inherited copy is harmless: under a shared
daemon the pane's environment may belong to another session, but the value here is the same
command for every session and every provider (DEC-122), and it names no session itself.

The command's first word is an absolute path, so that no other install on the pane's `PATH`
answers. A pane's `PATH` can lead with an older installed `remote-agents`, and the writer splits
the value with `shlex` and runs it with no shell. The interpreter runs isolated, so a module in
the folder the writer runs it from cannot answer either.
"""

MESSAGE_INBOX_VARIABLE = "REMOTE_AGENTS_MESSAGE_INBOX"
"""The session's own folder for messages, in the pane of an agent whose vertical declares one
(`ProviderDescriptor.message_inbox`). `adapters/tmux` makes the folder and names it; the code this
project put in the agent takes the messages out of it."""

HANDOFF_ROOT_VARIABLE = "PLANNING_HANDOFF_ROOT"
"""The root a handoff writer reports, set in the environment of the command above, never a pane's.

The writer runs `SUPERVISOR_ID_COMMAND_VARIABLE`'s command with this set to the realpath of the
git top level it writes envelopes under. It is a variable, not an argument, because an older
`session-id` exits 2 on any extra argument and ignores an unknown variable. It names no session:
the command resolves the session by its own rule, and only then records this root for it.
"""


_SAFE_SESSION_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,127}")


def safe_session_id(value: object) -> str | None:
    """Accept only an opaque id, or nothing.

    This shape lives beside the variable name for the same reason the variable name lives
    here: both ends of the spool have to agree on it, and they may not import each other. The
    hook applies it because the value arrives from the environment and becomes part of a
    filename. The drain applies it because a *different process* wrote the file it is reading
    -- tolerating a foreign writer is the design, not an oversight -- so what the hook
    enforced says nothing about what comes back. A session id also reaches the owner as the
    name of the session a notification is about, and an unbounded one carrying newlines is
    the wrong thing to put in a message.

    Rejecting rather than truncating, because a truncated id would name a different session,
    or no session at all, while looking like an answer.

    An id never begins with `-`: no agent mints one, and one that did would reach
    `codex resume <id>` as a flag (BL-138).
    """
    return value if isinstance(value, str) and _SAFE_SESSION_ID.fullmatch(value) else None
