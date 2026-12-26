"""The provider accounts, in the order their rows are drawn (DEC-200).

The one module that imports an account's package (DEC-070), and only the composition reads it:
an account is handed its key sources there. A new account is its package and one line here.
"""

from __future__ import annotations

from remote_agents.adapters.accounts import ollama_cloud, opencode_go, openrouter
from remote_agents.ports.limit_account import AccountDescriptor


def account_descriptors() -> tuple[AccountDescriptor, ...]:
    return (ollama_cloud.descriptor(), opencode_go.descriptor(), openrouter.descriptor())
