"""No `Backend` field is named for a provider (ARCH-10).

A capability one provider has is declared on that provider's descriptor and reaches the
surfaces through a field keyed by profile or account (`remote_control_defaults`,
`limit_accounts`), so
adding a provider adds entries, never fields. A field named for one provider is the shape this
replaced: `claude_remote_control_default` and three `*_limits_source` ports, each needing a
frontend edit to draw.

The names are read from the registry, not listed here: each descriptor's profile id and its
hook-provider name, matched as whole words of the field name (`cursor-agent` as
`cursor_agent`), so a fifth provider's name is checked the day it registers.
"""

from __future__ import annotations

from dataclasses import fields, replace

from remote_agents.adapters.agents.registry import provider_descriptors
from remote_agents.application.backend import Backend
from remote_agents.domain.models import ProfileId


def _provider_names(descriptors) -> set[tuple[str, ...]]:
    """Each declared profile id and hook name, as the word sequence a field name would hold."""
    names: set[tuple[str, ...]] = set()
    for descriptor in descriptors:
        for name in (str(descriptor.profile_id), descriptor.hooks):
            if name:
                names.add(tuple(name.replace("-", "_").split("_")))
    return names


def _named_for_a_provider(field_names, names: set[tuple[str, ...]]) -> list[str]:
    """The field names holding one of `names` as consecutive whole words."""
    found = []
    for field_name in field_names:
        words = field_name.split("_")
        if any(
            tuple(words[start : start + len(name)]) == name
            for name in names
            for start in range(len(words) - len(name) + 1)
        ):
            found.append(field_name)
    return found


def test_no_backend_field_is_named_for_a_provider() -> None:
    names = _provider_names(provider_descriptors())
    assert {("claude",), ("codex",), ("opencode",), ("cursor", "agent"), ("grok",)} <= names

    named = _named_for_a_provider((field.name for field in fields(Backend)), names)

    assert named == [], (
        f"{named} name a provider. Declare the capability on the provider's descriptor and "
        "carry it in a field keyed by profile id, as `remote_control_defaults` is (ARCH-10)."
    )


def test_a_fifth_provider_s_name_is_checked_the_day_it_registers() -> None:
    """Red if the names were a list in this file: a provider the test never heard of, once in
    the registry, makes a field named for it fail."""
    fifth = replace(provider_descriptors()[0], profile_id=ProfileId("example-agent"), hooks="ex")
    names = _provider_names((*provider_descriptors(), fifth))

    assert _named_for_a_provider(
        ["example_agent_limits_source", "ex_hooks", "limit_accounts", "next_example"], names
    ) == ["example_agent_limits_source", "ex_hooks"]


def test_a_provider_name_inside_another_word_is_not_a_match() -> None:
    """Whole words only: `codexes` or `declaude` names no provider."""
    names = _provider_names(provider_descriptors())

    assert _named_for_a_provider(["codexes_seen", "declaude", "max_label_length"], names) == []


def test_the_named_switches_words_module_is_gone_and_nothing_imports_it() -> None:
    """Each vertical declares its own words now; the shared table they replaced is removed."""
    import importlib.util
    from pathlib import Path

    assert importlib.util.find_spec("remote_agents.application.limits_source") is None
    root = Path(__file__).resolve().parents[2]
    importers = [
        str(path.relative_to(root))
        for folder in ("src", "tests", "scripts")
        for path in (root / folder).rglob("*.py")
        if "application.limits_source" in path.read_text(encoding="utf-8")
        and path.name != Path(__file__).name
    ]
    assert importers == []
