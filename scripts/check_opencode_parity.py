#!/usr/bin/env python3
"""Validate OpenCode parity release receipts against the fixed release inventory.

The inventory below is deliberately owned by the checker and not imported from the drill or
receipt generator: adding a receipt must never be able to add a required case. A verdict is
green only when every required case/surface pair is covered by a non-duplicate, redacted,
qualified receipt for the requested revision (or by an explicitly-labelled earlier external
observation whose relevant implementation digests are unchanged).

Usage:
  python scripts/check_opencode_parity.py --evidence proof/opencode-parity --revision <sha>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

SCHEMA = 1
EXPECTED_CLI_VERSION = "opencode v2.5.1"

#: Files whose bytes define whether an earlier external observation still applies. Version-only
#: changes keep these equal; a behavioural change invalidates the earlier receipt.
RELEVANT_IMPLEMENTATION_PATHS: tuple[str, ...] = (
    "src/remote_agents/agent_event.py",
    "src/remote_agents/bootstrap.py",
    "src/remote_agents/adapters/agents/hook_identity.py",
    "src/remote_agents/adapters/agents/opencode/downgrade.py",
    "src/remote_agents/adapters/telegram/service.py",
    "src/remote_agents/adapters/telegram/launch_resume.py",
    "src/remote_agents/adapters/tui/screens/confirm.py",
    "src/remote_agents/adapters/tui/app.py",
    "src/remote_agents/adapters/tui/screens/form.py",
    "src/remote_agents/application/ask_text.py",
    "src/remote_agents/application/backend.py",
    "src/remote_agents/composition/service.py",
    "src/remote_agents/composition/telegram.py",
    "src/remote_agents/composition/tui.py",
    "src/remote_agents/ports/agent_control.py",
    "src/remote_agents/adapters/tmux/gateway.py",
    "src/remote_agents/adapters/tmux/codec.py",
    "src/remote_agents/application/limit_lifts.py",
    "src/remote_agents/application/limit_stops.py",
    "src/remote_agents/application/limit_resume.py",
    "src/remote_agents/adapters/agents/opencode/__init__.py",
    "src/remote_agents/adapters/agents/opencode/api.py",
    "src/remote_agents/adapters/agents/opencode/compact.py",
    "src/remote_agents/adapters/agents/opencode/containment.py",
    "src/remote_agents/adapters/agents/opencode/control.py",
    "src/remote_agents/adapters/agents/opencode/engines.py",
    "src/remote_agents/adapters/agents/opencode/hooks.py",
    "src/remote_agents/adapters/agents/opencode/key_store.py",
    "src/remote_agents/adapters/agents/opencode/last_answer.py",
    "src/remote_agents/adapters/agents/opencode/limits_source.py",
    "src/remote_agents/adapters/agents/opencode/message_route.py",
    "src/remote_agents/adapters/agents/opencode/pairing.py",
    "src/remote_agents/adapters/agents/opencode/permissions.py",
    "src/remote_agents/adapters/agents/opencode/plugin.py",
    "src/remote_agents/adapters/agents/opencode/server.py",
    "src/remote_agents/adapters/agents/opencode/sessions.py",
    "src/remote_agents/adapters/agents/opencode/shared.py",
    "src/remote_agents/adapters/agents/opencode/usage.py",
    "src/remote_agents/adapters/agents/registry.py",
    "src/remote_agents/adapters/agents/activity_spool.py",
    "src/remote_agents/adapters/agents/turn_markers.py",
    "src/remote_agents/adapters/tmux/profiles.py",
    "src/remote_agents/adapters/tmux/runtime.py",
    "src/remote_agents/adapters/telegram/sessions.py",
    "src/remote_agents/adapters/telegram/settings.py",
    "src/remote_agents/adapters/tui/screens/sessions.py",
    "src/remote_agents/adapters/tui/screens/settings.py",
    "src/remote_agents/application/host_remote_control.py",
    "src/remote_agents/application/interrupted_resume.py",
    "src/remote_agents/application/provider_settings.py",
    "src/remote_agents/application/pane_reconnect.py",
    "src/remote_agents/application/prompt_relay.py",
    "src/remote_agents/application/services.py",
    "src/remote_agents/application/session_actions.py",
    "src/remote_agents/application/session_folders.py",
    "src/remote_agents/application/session_form.py",
    "src/remote_agents/application/session_queue.py",
    "src/remote_agents/application/session_views.py",
    "src/remote_agents/composition/backend.py",
    "src/remote_agents/config.py",
    "src/remote_agents/ports/agent_server.py",
    "src/remote_agents/ports/terminal.py",
    "src/remote_agents/ports/host_pairing.py",
)

LOCAL = ("live_local",)
EXTERNAL = ("live_external", "external_observation")
REPLAY = ("replay", "live_local")
COMPAT = ("live_local", "fixture")
HOST = ("host",)
BOTH = ("telegram", "console")


@dataclass(frozen=True)
class CaseRequirement:
    family: str
    surfaces: tuple[str, ...]
    allowed_classes: tuple[str, ...]
    facts: Mapping[str, Any]
    controls: tuple[str, ...] = ("positive", "negative")
    floor: str = ""


def _case(
    family: str,
    case: str,
    surfaces: tuple[str, ...],
    classes: tuple[str, ...],
    facts: Mapping[str, Any],
    *,
    controls: tuple[str, ...] = ("positive", "negative"),
    floor: str = "",
) -> tuple[str, CaseRequirement]:
    return case, CaseRequirement(family, surfaces, classes, dict(facts), controls, floor)


RELEASE_INVENTORY: dict[str, CaseRequirement] = dict(
    (
        # Lifecycle — real local processes plus fault injection
        _case(
            "Lifecycle",
            "lifecycle.fresh_origin",
            HOST,
            LOCAL,
            {
                "root_count": 1,
                "plugin_installed": True,
                "owned_server_ready": True,
                "verified_cleanup": True,
            },
            floor="Real local processes plus fault injection",
        ),
        _case(
            "Lifecycle",
            "lifecycle.resumed_origin",
            HOST,
            LOCAL,
            {
                "new_managed_uuid": True,
                "conversation_root_preserved": True,
                "plugin_installed": True,
            },
            floor="Real local processes plus fault injection",
        ),
        _case(
            "Lifecycle",
            "lifecycle.two_concurrent_roots",
            HOST,
            LOCAL,
            {
                "root_count": 2,
                "independent_tmux_sockets": True,
                "cross_root_effect": False,
            },
            floor="Real local processes plus fault injection",
        ),
        _case(
            "Lifecycle",
            "lifecycle.orphan_sweep",
            HOST,
            LOCAL,
            {
                "idle_orphan_stopped": True,
                "busy_orphan_left_running": True,
                "unknown_work_held": True,
            },
            floor="Real local processes plus fault injection",
        ),
        _case(
            "Lifecycle",
            "lifecycle.interrupted_start",
            HOST,
            LOCAL,
            {
                "failed_start_reaped": True,
                "no_child_or_credential_left": True,
                "unverified_record_held": True,
            },
            floor="Real local processes plus fault injection",
        ),
        _case(
            "Lifecycle",
            "lifecycle.pid_reuse_and_inventory_failure",
            HOST,
            LOCAL,
            {
                "reused_pid_not_signalled": True,
                "changing_process_not_killed": True,
                "inventory_failure_no_sweep": True,
            },
            floor="Real local processes plus fault injection",
        ),
        _case(
            "Lifecycle",
            "lifecycle.fallback_and_verified_cleanup",
            HOST,
            LOCAL,
            {
                "standalone_fallback": True,
                "owned_unverified_held": True,
                "verified_cleanup": True,
            },
            floor="Real local processes plus fault injection",
        ),
        # Recovery — real isolated tmux and provider, durable restart checks
        _case(
            "Recovery",
            "recovery.first_turn_loss",
            HOST,
            LOCAL,
            {"first_turn_mark_written": True, "resumed_once": True, "nudged_once": True},
            floor="Real isolated tmux and provider, durable restart checks",
        ),
        _case(
            "Recovery",
            "recovery.later_turn_survives",
            HOST,
            LOCAL,
            {
                "surviving_work_left_alone": True,
                "not_nudged": True,
                "pending_ask_survives": True,
            },
            floor="Real isolated tmux and provider, durable restart checks",
        ),
        _case(
            "Recovery",
            "recovery.busy_survivor",
            HOST,
            LOCAL,
            {"busy_left_alone": True, "unknown_work_held": True},
            floor="Real isolated tmux and provider, durable restart checks",
        ),
        _case(
            "Recovery",
            "recovery.draft_loss_documented",
            HOST,
            LOCAL,
            {
                "draft_observed_before_loss": True,
                "draft_preserved": False,
                "prompt_text_stored": False,
                "loss_documented": True,
            },
            floor="Real isolated tmux and provider, durable restart checks",
        ),
        _case(
            "Recovery",
            "recovery.lost_server_restart_twice",
            HOST,
            LOCAL,
            {
                "restart_twice_no_duplicate": True,
                "ask_answered_once": True,
                "ownership_transferred": True,
            },
            floor="Real isolated tmux and provider, durable restart checks",
        ),
        _case(
            "Recovery",
            "recovery.changed_worktree_hold",
            HOST,
            LOCAL,
            {
                "changed_worktree_held": True,
                "removed_worktree_held": True,
                "wrong_folder_held": True,
            },
            floor="Real isolated tmux and provider, durable restart checks",
        ),
        _case(
            "Recovery",
            "recovery.exact_response_after_resume",
            HOST,
            LOCAL,
            {
                "response_under_successor": True,
                "exact_root_preserved": True,
            },
            floor="Real isolated tmux and provider, durable restart checks",
        ),
        # Events — measured wire fixtures and end-to-end local event delivery
        _case(
            "Events",
            "events.completion_final_words",
            BOTH,
            LOCAL,
            {"final_words_exact": True, "bounded": True, "wire_fixture_pinned": True},
            floor="Measured wire fixtures and end-to-end local event delivery",
        ),
        _case(
            "Events",
            "events.completion_blank",
            BOTH,
            LOCAL,
            {"blank_no_quote": True, "wire_fixture_pinned": True},
            floor="Measured wire fixtures and end-to-end local event delivery",
        ),
        _case(
            "Events",
            "events.terminal_failure_unclaimed",
            BOTH,
            LOCAL,
            {
                "failed_ends_marker": True,
                "no_failure_notice": True,
                "retry_not_failure": True,
            },
            floor="Measured wire fixtures and end-to-end local event delivery",
        ),
        _case(
            "Events",
            "events.interruption",
            BOTH,
            LOCAL,
            {
                "interrupted_notice": True,
                "not_completion": True,
                "queued_not_released": True,
            },
            floor="Measured wire fixtures and end-to-end local event delivery",
        ),
        _case(
            "Events",
            "events.permission_ask",
            BOTH,
            LOCAL,
            {"command_detail_present": True, "bounded": True},
            floor="Measured wire fixtures and end-to-end local event delivery",
        ),
        _case(
            "Events",
            "events.form_ask",
            BOTH,
            LOCAL,
            {"question_detail_present": True, "bounded": True},
            floor="Measured wire fixtures and end-to-end local event delivery",
        ),
        _case(
            "Events",
            "events.limit_and_quoted_text",
            BOTH,
            LOCAL,
            {
                "no_limit_claim": True,
                "quoted_limit_no_stop": True,
                "near_full_no_stop": True,
            },
            floor="Measured wire fixtures and end-to-end local event delivery",
        ),
        _case(
            "Events",
            "events.duplicate_nested_suppression",
            BOTH,
            LOCAL,
            {
                "duplicate_suppressed": True,
                "nested_not_marked": True,
                "subagent_dropped": True,
                "unmanaged_silent": True,
            },
            floor="Measured wire fixtures and end-to-end local event delivery",
        ),
        # Actions — both surface contracts and real API receipts for supported mutations
        _case(
            "Actions",
            "actions.permission_once",
            BOTH,
            LOCAL,
            {"decision_once": True, "stale_zero_write": True, "full_review": True},
            floor="Both surface contracts and real API receipts",
        ),
        _case(
            "Actions",
            "actions.permission_always",
            BOTH,
            LOCAL,
            {"decision_always": True, "save_pattern_shown": True},
            floor="Both surface contracts and real API receipts",
        ),
        _case(
            "Actions",
            "actions.permission_reject",
            BOTH,
            LOCAL,
            {"decision_reject": True, "zero_side_effect": True},
            floor="Both surface contracts and real API receipts",
        ),
        _case(
            "Actions",
            "actions.stale_replacement",
            BOTH,
            LOCAL,
            {
                "stale_refusal": True,
                "replacement_untouched": True,
                "zero_write": True,
            },
            floor="Both surface contracts and real API receipts",
        ),
        _case(
            "Actions",
            "actions.incomplete_or_oversized_command",
            BOTH,
            LOCAL,
            {"pane_only": True, "no_buttons": True},
            floor="Both surface contracts and real API receipts",
        ),
        _case(
            "Actions",
            "actions.form_paging",
            BOTH,
            LOCAL,
            {"all_fields_reachable": True, "back_submits_nothing": True},
            floor="Both surface contracts and real API receipts",
        ),
        _case(
            "Actions",
            "actions.form_multi_select_pane_only",
            BOTH,
            LOCAL,
            {"pane_only": True, "no_keyed_guess": True},
            floor="Both surface contracts and real API receipts",
        ),
        _case(
            "Actions",
            "actions.form_custom_entry",
            BOTH,
            LOCAL,
            {"typed_answer_bound": True, "max_1000": True},
            floor="Both surface contracts and real API receipts",
        ),
        _case(
            "Actions",
            "actions.form_dismiss",
            BOTH,
            LOCAL,
            {"dismiss_settles_nothing": True, "replacement_untouched": True},
            floor="Both surface contracts and real API receipts",
        ),
        _case(
            "Actions",
            "actions.interrupt_vs_stop",
            BOTH,
            LOCAL,
            {
                "interrupt_keeps_session": True,
                "verified_turn_binding": True,
                "stale_interrupt_refused": True,
            },
            floor="Both surface contracts and real API receipts",
        ),
        _case(
            "Actions",
            "actions.inspect",
            BOTH,
            LOCAL,
            {"inspect_escaped": True},
            floor="Both surface contracts and real API receipts",
        ),
        _case(
            "Actions",
            "actions.rename",
            BOTH,
            LOCAL,
            {"rename_once": True},
            floor="Both surface contracts and real API receipts",
        ),
        _case(
            "Actions",
            "actions.copy_attach",
            BOTH,
            LOCAL,
            {"copy_attach_trusted_only": True},
            floor="Both surface contracts and real API receipts",
        ),
        _case(
            "Actions",
            "actions.relay",
            BOTH,
            LOCAL,
            {"relay_once": True, "draft_guard": True, "dialog_guard": True},
            floor="Both surface contracts and real API receipts",
        ),
        # Queue and commands
        _case(
            "Queue and commands",
            "queue.local_cancel_and_replace",
            BOTH,
            LOCAL,
            {"local_cancel": True, "newest_wins": True},
            floor="Controlled model and live pane plus negative cases",
        ),
        _case(
            "Queue and commands",
            "queue.provider_cancel_uncertain",
            BOTH,
            LOCAL,
            {
                "uncertain_not_cancelled": True,
                "matched_item_only": True,
                "no_prompt_duplication": True,
            },
            floor="Controlled model and live pane plus negative cases",
        ),
        _case(
            "Queue and commands",
            "queue.provider_replace_withheld",
            BOTH,
            LOCAL,
            {
                "withheld_before_delete": True,
                "text_kept_both_surfaces": True,
                "steer_never_replaced": True,
            },
            floor="Controlled model and live pane plus negative cases",
        ),
        _case(
            "Queue and commands",
            "queue.delivery_race",
            BOTH,
            LOCAL,
            {
                "old_item_delivered_only": True,
                "synthetic_replacement_never_reached_model": True,
            },
            floor="Controlled model and live pane plus negative cases",
        ),
        _case(
            "Queue and commands",
            "queue.partial_failure",
            BOTH,
            LOCAL,
            {"removed_not_replaced_reported": True, "text_kept": True},
            floor="Controlled model and live pane plus negative cases",
        ),
        _case(
            "Queue and commands",
            "queue.preserved_draft",
            BOTH,
            LOCAL,
            {"draft_preserved_on_refusal": True, "slash_refused_on_replacement": True},
            floor="Controlled model and live pane plus negative cases",
        ),
        _case(
            "Queue and commands",
            "queue.command_refusal_exception",
            BOTH,
            LOCAL,
            {
                "measured": True,
                "no_surface_routes_command": True,
                "positive_covered": False,
                "refusal_exception": True,
                "negative_controls_pass": True,
            },
            floor="Controlled model and live pane plus negative cases",
        ),
        # Host — isolated second client, OD-11 external test, both contracts, security sign-off
        _case(
            "Host",
            "host.state_matrix",
            BOTH,
            LOCAL,
            {
                "states_distinct": True,
                "unreadable_not_off": True,
                "foreign_listener_detected": True,
                "broken_route_detected": True,
            },
            floor="Isolated second client, OD-11 external test, both contracts, security sign-off",
        ),
        _case(
            "Host",
            "host.confirmed_toggles",
            BOTH,
            LOCAL,
            {
                "confirm_each_action": True,
                "cancel_no_mutation": True,
                "stale_state_rejected": True,
            },
            floor="Isolated second client, OD-11 external test, both contracts, security sign-off",
        ),
        _case(
            "Host",
            "host.protected_one_time_link",
            BOTH,
            LOCAL,
            {
                "link_once_protected": True,
                "link_expires_five_minutes": True,
                "secret_not_persisted_or_logged": True,
            },
            floor="Isolated second client, OD-11 external test, both contracts, security sign-off",
        ),
        _case(
            "Host",
            "host.disabled_and_foreign",
            BOTH,
            LOCAL,
            {
                "disabled_start_refused": True,
                "foreign_listener_not_trusted": True,
            },
            floor="Isolated second client, OD-11 external test, both contracts, security sign-off",
        ),
        _case(
            "Host",
            "host.verified_route_and_scope",
            BOTH,
            LOCAL,
            {
                "managed_session_on_shared_service_controlled": True,
                "session_on_private_server_not_controlled": True,
                "remote_exposure_withheld": True,
            },
            floor="Isolated second client, OD-11 external test, both contracts, security sign-off",
        ),
        _case(
            "Host",
            "host.cancellation",
            BOTH,
            LOCAL,
            {"cancel_no_claim": True, "cancel_no_mutation": True},
            floor="Isolated second client, OD-11 external test, both contracts, security sign-off",
        ),
        _case(
            "Host",
            "host.revoke_and_route_disable",
            BOTH,
            LOCAL,
            {
                "route_disable_distinct": True,
                "client_revoke_rotates": True,
                "old_credential_rejected": True,
                "stop_not_revoke": True,
            },
            floor="Isolated second client, OD-11 external test, both contracts, security sign-off",
        ),
        _case(
            "Host",
            "host.managed_root_negative_scope",
            BOTH,
            LOCAL,
            {
                "reconstructed_read_only": True,
                "owned_ask_not_settled_by_shared": True,
                "shared_prompt_not_bridged": True,
            },
            floor="Isolated second client, OD-11 external test, both contracts, security sign-off",
        ),
        _case(
            "Host",
            "host.managed_root_round_trip",
            BOTH,
            EXTERNAL,
            {
                "successful_action_before_restart": True,
                "continuation_in_original_managed_root": True,
                "successful_action_after_restart": True,
                "no_second_engine": True,
            },
            floor=(
                "Isolated second client, OD-11 external test, both contracts, security sign-off; "
                "a negative capability observation cannot satisfy managed-phone control"
            ),
        ),
        _case(
            "Host",
            "host.no_effects_unrelated_sessions",
            BOTH,
            LOCAL,
            {"unrelated_unaffected": True, "per_session_isolation": True},
            floor="Isolated second client, OD-11 external test, both contracts, security sign-off",
        ),
        _case(
            "Host",
            "host.od11_external_receipt_and_signoff",
            BOTH,
            EXTERNAL,
            {
                "external_reachability": True,
                "failed_reconnect_after_revocation": True,
                "od11_receipt": True,
                "revocation_receipt": True,
                "security_review_critical_zero": True,
            },
            floor="Isolated second client, OD-11 external test, both contracts, security sign-off",
        ),
        # Limits — authorized redacted metered evidence plus replay and real pane delivery
        _case(
            "Limits",
            "limits.off_makes_no_request",
            BOTH,
            LOCAL,
            {
                "off_default": True,
                "zero_account_requests": True,
                "row_off_in_settings": True,
            },
            floor="Authorized redacted metered evidence plus replay and real pane delivery",
        ),
        _case(
            "Limits",
            "limits.null_and_failure",
            BOTH,
            LOCAL,
            {
                "null_no_reading_sign_in": True,
                "failure_unreadable": True,
                "no_invented_reset": True,
            },
            floor="Authorized redacted metered evidence plus replay and real pane delivery",
        ),
        _case(
            "Limits",
            "limits.metered_reading",
            BOTH,
            EXTERNAL,
            {
                "authorized_measured_sample": True,
                "redacted": True,
                "source_stamped": True,
                "windows_rendered_both": True,
                "not_simulated": True,
            },
            floor="Authorized redacted metered evidence plus replay and real pane delivery",
        ),
        _case(
            "Limits",
            "limits.stop_and_reset",
            BOTH,
            EXTERNAL,
            {
                "stop_from_measured_evidence": True,
                "reset_rendered": True,
                "no_inferred_from_quotes": True,
            },
            floor="Authorized redacted metered evidence plus replay and real pane delivery",
        ),
        _case(
            "Limits",
            "limits.early_lift_once",
            BOTH,
            REPLAY,
            {
                "time_controlled_replay": True,
                "one_nudge": True,
                "restart_no_duplicate": True,
                "draft_busy_untouched": True,
                "simulated_qualifies_measured": False,
            },
            floor="Authorized redacted metered evidence plus replay and real pane delivery",
        ),
        # Compatibility — version-specific fixtures, available real clients, clean build
        _case(
            "Compatibility",
            "compatibility.v1_and_v2_lifecycle",
            HOST,
            COMPAT,
            {
                "v1_argv_preserved": True,
                "v1_catalogue_no_standalone": True,
                "v1_plugin_current": True,
                "v1_teardown": True,
                "v2_standalone_catalogue": True,
            },
            floor="Version-specific fixtures, available real clients and clean build results",
        ),
        _case(
            "Compatibility",
            "compatibility.other_providers",
            HOST,
            COMPAT,
            {"other_providers_unchanged": True},
            floor="Version-specific fixtures, available real clients and clean build results",
        ),
        _case(
            "Compatibility",
            "compatibility.plugin_upgrade_and_rollback",
            HOST,
            COMPAT,
            {
                "old_plugin_upgrades": True,
                "current_plugin_installs": True,
                "foreign_preserved": True,
                "rollback_plugin_reinstalled": True,
            },
            floor="Version-specific fixtures, available real clients and clean build results",
        ),
        _case(
            "Compatibility",
            "compatibility.version_mirrors",
            HOST,
            COMPAT,
            {"five_mirrors_agree": True, "tag_not_moved": True},
            floor="Version-specific fixtures, available real clients and clean build results",
        ),
        _case(
            "Compatibility",
            "compatibility.locked_ci_and_complete_suite",
            HOST,
            COMPAT,
            {
                "uv_lock_check": True,
                "uv_sync_locked": True,
                "ruff_clean": True,
                "full_suite_passed": True,
                "skips_reported": True,
            },
            floor="Version-specific fixtures, available real clients and clean build results",
        ),
    )
)

_REQUIRED_TOP_LEVEL = {
    "schema",
    "case",
    "surface",
    "source_commit",
    "cli_version",
    "evidence_class",
    "observed_result",
    "facts",
    "controls",
}
_ALLOWED_TOP_LEVEL = _REQUIRED_TOP_LEVEL | {"earlier_evidence", "implementation_digests"}
_SHA = re.compile(r"^[0-9a-f]{7,40}$")
_FORBIDDEN_KEYS = {
    "password",
    "passwords",
    "token",
    "tokens",
    "secret",
    "secrets",
    "credential",
    "credentials",
    "url",
    "urls",
    "link",
    "links",
    "transcript",
    "transcripts",
    "command",
    "commands",
    "prompt",
    "prompts",
    "argv",
    "stdin",
    "stdout",
    "stderr",
    "raw",
    "body",
    "headers",
    "authorization",
    "auth",
    "api_key",
    "apikey",
    "command_text",
    "prompt_text",
    "link_url",
}
_URL = re.compile(r"(?i)\b(?:https?|wss?|ftp)://")
_CONNECT_LINK = re.compile(r"/auth/connect/", re.IGNORECASE)
_SECRET_WORD = re.compile(
    r"(?i)(?:opencode_password|authorization:|bearer\s+\S+|api[_-]?key\s*[=:]"
    r"|password\s*[=:]|secret\s*[=:]|token\s*[=:])"
)
_RAW_COMMAND = re.compile(r"(?i)(?:^|\s)(?:echo|cat|rm|mv|cp|curl|wget|bash|sh|python3?|node)\s+\S")
_SHELL_META = re.compile(r"[;&|`$]|\$\(")
_SIMULATED_CLASSES = frozenset({"simulated", "synthetic", "contract_only", "invented"})


@dataclass
class Report:
    revision: str
    required: int = 0
    covered: int = 0
    failures: list[dict[str, str]] = field(default_factory=list)
    uncovered: list[dict[str, str]] = field(default_factory=list)
    earlier_evidence: list[dict[str, str]] = field(default_factory=list)
    qualified_cases: list[dict[str, Any]] = field(default_factory=list)

    @property
    def verdict(self) -> str:
        return "green" if not self.failures and not self.uncovered else "red"

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema": SCHEMA,
            "revision": self.revision,
            "verdict": self.verdict,
            "required": self.required,
            "covered": self.covered,
            "families": sorted({spec.family for spec in RELEASE_INVENTORY.values()}),
            "failures": self.failures,
            "uncovered": self.uncovered,
            "earlier_evidence": self.earlier_evidence,
            "qualified": self.qualified_cases,
        }


def _fail(report: Report, case: str, surface: str, reason: str) -> None:
    report.failures.append({"case": case, "surface": surface, "reason": reason})


def _redaction_issue(value: object, path: str = "") -> str | None:
    if isinstance(value, Mapping):
        for key, child in value.items():
            key_text = str(key)
            if key_text.lower() in _FORBIDDEN_KEYS:
                return f"forbidden_key:{path}{key_text}"
            issue = _redaction_issue(child, f"{path}{key_text}.")
            if issue:
                return issue
        return None
    if isinstance(value, list):
        for index, child in enumerate(value):
            issue = _redaction_issue(child, f"{path}{index}.")
            if issue:
                return issue
        return None
    if isinstance(value, str):
        if _URL.search(value):
            return f"url:{path}"
        if _CONNECT_LINK.search(value):
            return f"connect_link:{path}"
        if _SECRET_WORD.search(value):
            return f"secret:{path}"
        if "\n" in value or "\r" in value:
            return f"transcript:{path}"
        if _RAW_COMMAND.search(value):
            return f"raw_command:{path}"
        if _SHELL_META.search(value):
            return f"shell_text:{path}"
    return None


@lru_cache(maxsize=64)
def _digests_cached(repo_root: str, commit: str) -> dict[str, str]:
    """Hash every relevant path from one existing Git commit; never from the worktree."""
    digests: dict[str, str] = {}
    for relative in RELEVANT_IMPLEMENTATION_PATHS:
        try:
            result = subprocess.run(
                ["git", "-C", repo_root, "show", f"{commit}:{relative}"],
                capture_output=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise LookupError(f"missing_implementation_file:{relative}") from error
        if result.returncode != 0:
            raise LookupError(f"missing_implementation_file:{relative}")
        digests[relative] = hashlib.sha256(result.stdout).hexdigest()
    return digests


def _digests_at(repo_root: Path, commit: str) -> dict[str, str]:
    return dict(_digests_cached(str(repo_root), commit))


@lru_cache(maxsize=256)
def _resolve_commit_cached(repo_root: str, revision: str) -> str | None:
    try:
        result = subprocess.run(
            [
                "git",
                "-C",
                repo_root,
                "rev-parse",
                "--verify",
                "--quiet",
                f"{revision}^{{commit}}",
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    commit = result.stdout.strip()
    return commit if re.fullmatch(r"[0-9a-f]{40}", commit) else None


def _resolve_commit(repo_root: Path, revision: object) -> str | None:
    if not isinstance(revision, str) or not _SHA.fullmatch(revision):
        return None
    return _resolve_commit_cached(str(repo_root), revision)


def _is_ancestor(repo_root: Path, earlier: str, later: str) -> bool:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), "merge-base", "--is-ancestor", earlier, later],
            capture_output=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def implementation_digests(
    repo_root: Path | None = None, revision: str | None = None
) -> dict[str, str]:
    """Public helper for receipt generation and tests; requires an existing Git commit."""
    root = repo_root or Path(__file__).resolve().parents[1]
    target = revision or "HEAD"
    commit = _resolve_commit(root, target)
    if commit is None:
        raise ValueError(f"not a Git commit: {target}")
    return _digests_at(root, commit)


def _valid_digest_map(value: object) -> bool:
    if not isinstance(value, dict) or set(value) != set(RELEVANT_IMPLEMENTATION_PATHS):
        return False
    return all(
        isinstance(item, str) and re.fullmatch(r"[0-9a-f]{64}", item) is not None
        for item in value.values()
    )


def _expected_keys(requirement: CaseRequirement) -> set[str]:
    return set(requirement.facts)


def _validate_receipt(
    receipt: object,
    *,
    requirement: CaseRequirement | None,
    case: str,
    surface: str,
    revision: str,
    target_digests: Mapping[str, str],
    repo_root: Path,
    report: Report,
) -> tuple[bool, bool]:
    """Return (valid_for_coverage, is_earlier_evidence)."""
    if not isinstance(receipt, dict):
        _fail(report, case, surface, "invented:receipt_not_object")
        return False, False
    keys = set(receipt)
    if not _REQUIRED_TOP_LEVEL.issubset(keys):
        _fail(report, case, surface, "missing_fields")
        return False, False
    if not keys.issubset(_ALLOWED_TOP_LEVEL):
        _fail(report, case, surface, "invented_fields")
        return False, False
    if receipt.get("schema") != SCHEMA:
        _fail(report, case, surface, "schema_mismatch")
        return False, False
    if requirement is None:
        _fail(report, case, surface, "invented_case")
        return False, False
    if receipt.get("case") != case:
        _fail(report, case, surface, "case_mismatch")
        return False, False
    if receipt.get("surface") != surface or surface not in requirement.surfaces:
        _fail(report, case, surface, "invented_surface")
        return False, False
    if receipt.get("cli_version") != EXPECTED_CLI_VERSION:
        _fail(report, case, surface, "version_mismatch")
        return False, False

    # Every value is scanned, including commit ids and digests: those must pass their own
    # strict shape checks below, and a URL or secret hidden in them is still a leak.
    issue = _redaction_issue(receipt)
    if issue is not None:
        _fail(report, case, surface, f"redaction_failure:{issue}")
        return False, False

    source_commit = receipt.get("source_commit")
    source_full = _resolve_commit(repo_root, source_commit)
    if source_full is None:
        reason = (
            "invalid_source_commit"
            if not isinstance(source_commit, str) or not _SHA.fullmatch(source_commit)
            else "unknown_source_commit"
        )
        _fail(report, case, surface, reason)
        return False, False
    evidence_class = receipt.get("evidence_class")
    earlier = False
    supplied = "implementation_digests" in receipt
    source_digests: dict[str, str] | None = None
    if supplied:
        raw_digests = receipt.get("implementation_digests")
        if not _valid_digest_map(raw_digests):
            _fail(report, case, surface, "invalid_digest")
            return False, False
        try:
            source_digests = _digests_at(repo_root, source_full)
        except LookupError:
            _fail(report, case, surface, "missing_implementation_file")
            return False, False
        if dict(raw_digests) != source_digests:  # type: ignore[arg-type]
            _fail(report, case, surface, "digest_mismatch")
            return False, False
    if source_full != revision:
        earlier_flag = receipt.get("earlier_evidence") is True
        if (
            not earlier_flag
            or evidence_class != "external_observation"
            or evidence_class not in requirement.allowed_classes
        ):
            _fail(report, case, surface, "unrelated_revision")
            return False, False
        if not _is_ancestor(repo_root, source_full, revision):
            _fail(report, case, surface, "revision_not_ancestor")
            return False, False
        if not supplied:
            _fail(report, case, surface, "missing_implementation_digests")
            return False, False
        if source_digests != dict(target_digests):
            _fail(report, case, surface, "earlier_evidence_digests_changed")
            return False, False
        earlier = True
    elif "earlier_evidence" in receipt and receipt.get("earlier_evidence") is not False:
        _fail(report, case, surface, "earlier_evidence_not_earlier")
        return False, False
    elif supplied and source_digests != dict(target_digests):
        _fail(report, case, surface, "digest_mismatch")
        return False, False

    if not isinstance(evidence_class, str) or evidence_class not in requirement.allowed_classes:
        if evidence_class in _SIMULATED_CLASSES and receipt.get("observed_result") == "passed":
            _fail(report, case, surface, "simulated_as_live")
        else:
            _fail(report, case, surface, "evidence_class_not_allowed")
        return False, False

    observed = receipt.get("observed_result")
    if observed == "skipped":
        _fail(report, case, surface, "skipped")
        return False, False
    if observed != "passed":
        _fail(report, case, surface, "not_qualified")
        return False, False

    facts = receipt.get("facts")
    if not isinstance(facts, dict):
        _fail(report, case, surface, "invalid_facts")
        return False, False
    expected_facts = dict(requirement.facts)
    if set(facts) != _expected_keys(requirement):
        missing = sorted(_expected_keys(requirement) - set(facts))
        extra = sorted(set(facts) - _expected_keys(requirement))
        reason = "invented_fact" if extra else f"missing_fact:{missing[0]}"
        _fail(report, case, surface, reason)
        return False, False
    for name, expected in expected_facts.items():
        actual = facts.get(name)
        if type(actual) is not type(expected) or actual != expected:
            _fail(report, case, surface, f"fact_mismatch:{name}")
            return False, False

    controls = receipt.get("controls")
    if not isinstance(controls, dict) or set(controls) != set(requirement.controls):
        _fail(report, case, surface, "missing_control")
        return False, False
    for control in requirement.controls:
        if controls.get(control) == "skipped":
            _fail(report, case, surface, f"skipped_control:{control}")
            return False, False
        if controls.get(control) != "passed":
            _fail(report, case, surface, f"control_not_passed:{control}")
            return False, False
    return True, earlier


def check_evidence(
    evidence_dir: Path | str,
    revision: str,
    *,
    repo_root: Path | None = None,
) -> Report:
    root = Path(repo_root) if repo_root is not None else Path(__file__).resolve().parents[1]
    evidence = Path(evidence_dir)
    report = Report(revision=str(revision))
    for case, requirement in RELEASE_INVENTORY.items():
        report.required += len(requirement.surfaces)
    if not isinstance(revision, str) or not _SHA.fullmatch(revision):
        _fail(report, "*", "*", "invalid_revision")
        for case, requirement in RELEASE_INVENTORY.items():
            for surface in requirement.surfaces:
                report.uncovered.append({"case": case, "surface": surface})
        return report

    target_commit = _resolve_commit(root, revision)
    if target_commit is None:
        _fail(report, "*", "*", "unknown_revision")
        for case, requirement in RELEASE_INVENTORY.items():
            for surface in requirement.surfaces:
                report.uncovered.append({"case": case, "surface": surface})
        return report
    try:
        expected_digests = _digests_at(root, target_commit)
    except LookupError as error:
        _fail(report, "*", "*", str(error))
        for case, requirement in RELEASE_INVENTORY.items():
            for surface in requirement.surfaces:
                report.uncovered.append({"case": case, "surface": surface})
        return report
    if not evidence.is_dir():
        _fail(report, "*", "*", "no_evidence")
        for case, requirement in RELEASE_INVENTORY.items():
            for surface in requirement.surfaces:
                report.uncovered.append({"case": case, "surface": surface})
        return report

    paths = sorted(path for path in evidence.rglob("*.json") if path.is_file())
    if not paths:
        _fail(report, "*", "*", "no_evidence")
        for case, requirement in RELEASE_INVENTORY.items():
            for surface in requirement.surfaces:
                report.uncovered.append({"case": case, "surface": surface})
        return report

    qualified: set[tuple[str, str]] = set()
    seen_pairs: set[tuple[str, str]] = set()
    for path in paths:
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            _fail(report, "*", "*", f"malformed:{path.name}")
            continue
        if not isinstance(document, dict):
            _fail(report, "*", "*", f"malformed:{path.name}")
            continue
        raw_case = document.get("case")
        raw_surface = document.get("surface")
        case = raw_case if isinstance(raw_case, str) else "*"
        surface = raw_surface if isinstance(raw_surface, str) else "*"
        pair = (case, surface)
        if pair in seen_pairs:
            _fail(report, case, surface, "duplicate")
            continue
        seen_pairs.add(pair)

        requirement = RELEASE_INVENTORY.get(case)
        valid, earlier = _validate_receipt(
            document,
            requirement=requirement,
            case=case,
            surface=surface,
            revision=target_commit,
            target_digests=expected_digests,
            repo_root=root,
            report=report,
        )
        if not valid:
            continue
        assert requirement is not None
        if surface not in requirement.surfaces:
            _fail(report, case, surface, "invented_surface")
            continue
        qualified.add(pair)
        report.covered += 1
        report.qualified_cases.append(
            {
                "case": case,
                "surface": surface,
                "family": requirement.family,
                "evidence_class": document["evidence_class"],
                "source_commit": document["source_commit"],
                "earlier": earlier,
            }
        )
        if earlier:
            report.earlier_evidence.append(
                {
                    "case": case,
                    "surface": surface,
                    "source_commit": document["source_commit"],
                    "label": "earlier external evidence; relevant implementation digests unchanged",
                }
            )

    for case, requirement in RELEASE_INVENTORY.items():
        for surface in requirement.surfaces:
            if (case, surface) not in qualified:
                report.uncovered.append({"case": case, "surface": surface})
    report.failures.sort(key=lambda row: (row["case"], row["surface"], row["reason"]))
    report.uncovered.sort(key=lambda row: (row["case"], row["surface"]))
    report.qualified_cases.sort(key=lambda row: (row["case"], row["surface"]))
    report.earlier_evidence.sort(key=lambda row: (row["case"], row["surface"]))
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--repo-root", type=Path, default=None)
    arguments = parser.parse_args(argv)
    report = check_evidence(arguments.evidence, arguments.revision, repo_root=arguments.repo_root)
    print(json.dumps(report.as_dict(), indent=2, sort_keys=True))
    return 0 if report.verdict == "green" else 1


if __name__ == "__main__":
    sys.exit(main())
