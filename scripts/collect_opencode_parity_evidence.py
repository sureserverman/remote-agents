#!/usr/bin/env python3
"""Collect sanitized OpenCode parity receipts from real local observations.

A receipt is written only after the tests naming that case passed without a skip. The live
disposable drill writes its own receipts first; this collector runs the remaining live checks,
the local contract/integration observations, and finally the locked build and full suite for
the Compatibility family. External evidence (OD-11 internet pairing, the positive managed-phone
round trip, OD-10 metered reading and a measured limit stop) is never generated here.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "support"))
sys.path.insert(0, str(ROOT / "scripts"))

from check_opencode_parity import RELEASE_INVENTORY  # noqa: E402
from opencode_parity import EvidenceWriter, current_revision, measured_controls  # noqa: E402

PARITY_DRILL = (
    "tests/live/test_opencode_parity.py::"
    "test_disposable_local_model_drill_records_observed_receipts"
)

FIRST_LOSS = (
    "tests/live/test_opencode_restart_pass_ownership.py::test_loss_of_first_turn_and_busy_probe"
)
SESSION_CONTROLS = (
    "tests/live/test_opencode_restart_pass_ownership.py::test_session_controls_and_early_lift"
)
QUEUE_PROBE = "tests/live/test_opencode_frontends.py::test_live_queue_refusals"
JOURNEY_TELEGRAM = "tests/live/test_opencode_shared_service.py::test_the_journey_from_telegram"
JOURNEY_CONSOLE = "tests/live/test_opencode_shared_service.py::test_the_journey_from_the_console"
LIVE_TESTS = (
    QUEUE_PROBE,
    SESSION_CONTROLS,
    FIRST_LOSS,
    "tests/live/test_opencode_lifecycle.py::test_real_start_sweep_and_teardown",
    "tests/live/test_opencode_frontends.py::test_live_frontend_decisions",
    "tests/live/test_opencode_restart_pass_ownership.py::test_real_restart_pass_keeps_owner_markers_interrupt_and_completion",
    "tests/live/test_opencode_queue_race.py::test_a_delivery_racing_replacement_never_receives_the_synthetic_prompt",
    "tests/live/test_opencode_v2.py::test_managed_v2_approval_completion_catalogue_resume_and_usage",
    "tests/live/test_opencode_pairing_scope.py::test_host_pairing_controls_no_session_on_a_private_server",
    "tests/live/test_opencode_pairing_scope.py::test_revocation_procedure_works_in_isolation",
    JOURNEY_TELEGRAM,
    JOURNEY_CONSOLE,
)

SERVER = "tests/unit/adapters/agents/opencode/test_server.py"
TEARDOWN = "tests/unit/adapters/tmux/test_server_teardown.py"
ASK = "tests/unit/adapters/telegram/test_session_ask_action.py"
TUI_FORM = "tests/unit/adapters/tui/test_tui_session_form.py"
QUEUE = "tests/unit/application/test_session_queue.py"
QUEUE_SURFACES = "tests/frontend_contract/test_queue_surfaces.py"
FORM_SURFACES = "tests/frontend_contract/test_form_answer_surfaces.py"
PAIRING_SURFACES = "tests/frontend_contract/test_opencode_pairing_surfaces.py"
TG_QUEUE = "tests/unit/adapters/telegram/test_session_queue_action.py"
TUI_QUEUE = "tests/unit/adapters/tui/test_tui_session_queue.py"
TG_PAIR = "tests/unit/adapters/telegram/test_pair_command.py"
TUI_PAIR = "tests/unit/adapters/tui/test_tui_host_remote_control.py"
HOST_SERVICE = "tests/unit/application/test_host_remote_control_service.py"
OPENCODE_PAIRING = "tests/unit/adapters/agents/opencode/test_pairing.py"
STAGE4 = (
    "tests/e2e/test_stage4_pairing_journey.py::"
    "test_one_status_confirm_redeem_and_revoke_journey_through_both_surfaces"
)
TG_E2E = "tests/e2e/test_telegram_fake_backend.py"
TG_RESTART_E2E = "tests/e2e/test_terminal_restart_resume.py"
RESUME_PASS = "tests/integration/test_interrupted_resume_pass.py"
USAGE_LIMITS = "tests/unit/adapters/agents/opencode/test_usage_limits.py"
LIMIT_PARITY = "tests/frontend_contract/test_limits_parity.py"

# Named nodes are prerequisites only. A live case also needs the measurement emitted
# by its own probe, and a fixture requires the explicit checks below.
CASE_TESTS: dict[str, dict[str, tuple[str, ...]]] = {
    "lifecycle.orphan_sweep": {
        "host": (
            f"{SERVER}::test_a_sweep_stops_an_old_record_whose_session_is_not_live",
            f"{SERVER}::test_a_sweep_with_no_inventory_does_nothing",
            f"{SERVER}::test_a_sweep_does_not_stop_a_session_with_work_running",
            f"{SERVER}::test_a_sweep_holds_when_it_cannot_learn_whether_work_runs",
            f"{SERVER}::test_a_sweep_still_stops_a_provably_idle_orphan",
        )
    },
    "lifecycle.interrupted_start": {
        "host": (
            f"{SERVER}::test_a_server_that_exits_before_answering_leaves_no_record",
            f"{SERVER}::test_a_server_that_never_answers_is_terminated_and_leaves_nothing",
            f"{SERVER}::test_a_server_that_will_not_die_keeps_its_record",
            f"{SERVER}::test_a_credential_never_prints_through_the_record",
        )
    },
    "lifecycle.pid_reuse_and_inventory_failure": {
        "host": (
            f"{SERVER}::test_a_process_that_changes_between_term_and_kill_is_not_killed",
            f"{SERVER}::test_a_recycled_pid_is_never_signalled_or_replaced",
            f"{SERVER}::test_a_sweep_with_no_inventory_does_nothing",
        )
    },
    "lifecycle.fallback_and_verified_cleanup": {
        "host": (
            f"{TEARDOWN}::test_the_registry_offers_a_server_only_for_the_generation_it_serves",
            f"{TEARDOWN}::test_an_owned_server_hold_never_falls_back_to_an_unmanaged_launch",
            f"{TEARDOWN}::test_cleanup_stops_the_server_that_session_was_launched_onto",
            f"{TEARDOWN}::test_force_stop_stops_the_server_too",
        )
    },
    "recovery.first_turn_loss": {
        "host": (
            FIRST_LOSS,
            f"{TG_RESTART_E2E}::test_a_killed_server_resumes_each_session_once_and_nudges_the_mid_turn_one",
            f"{RESUME_PASS}::test_nudge_a_marked_session_gets_exactly_one_send",
            "tests/unit/application/test_interrupted_resume.py::test_a_session_lost_with_an_absent_server_resumes_in_its_marked_conversation",
        )
    },
    "recovery.later_turn_survives": {
        "host": (
            "tests/live/test_opencode_restart_pass_ownership.py::test_real_restart_pass_keeps_owner_markers_interrupt_and_completion",
            f"{TG_RESTART_E2E}::test_a_second_project_keeps_its_surviving_work_while_the_first_is_resumed",
            "tests/unit/application/test_interrupted_resume.py::test_a_turn_that_survived_in_the_agents_server_is_not_nudged",
        )
    },
    "recovery.busy_survivor": {
        "host": (
            FIRST_LOSS,
            f"{TG_RESTART_E2E}::test_a_second_project_keeps_its_surviving_work_while_the_first_is_resumed",
            "tests/unit/application/test_interrupted_resume.py::test_a_turn_that_survived_in_the_agents_server_is_not_nudged",
            "tests/unit/application/test_interrupted_resume.py::test_an_unknown_work_answer_holds_instead_of_nudging",
        )
    },
    "recovery.lost_server_restart_twice": {
        "host": (
            "tests/live/test_opencode_restart_pass_ownership.py::test_real_restart_pass_keeps_owner_markers_interrupt_and_completion",
            f"{RESUME_PASS}::test_a_second_pass_over_the_same_snapshot_launches_nothing",
        )
    },
    "recovery.changed_worktree_hold": {
        "host": (
            "tests/live/test_opencode_restart_pass_ownership.py::test_real_restart_pass_keeps_owner_markers_interrupt_and_completion",
            f"{SERVER}::test_same_name_replacement_folder_cannot_adopt_a_running_root",
            f"{RESUME_PASS}::test_a_worktree_record_resumes_in_its_worktree",
            f"{RESUME_PASS}::test_a_removed_worktree_is_skipped_and_never_the_main_checkout",
            f"{SERVER}::test_a_resume_in_another_folder_holds_instead_of_adopting_or_spawning",
        )
    },
    "events.interruption": {
        "telegram": (
            SESSION_CONTROLS,
            "tests/unit/adapters/telegram/test_notifications.py::test_every_kind_says_something_distinct",
        ),
        "console": (
            SESSION_CONTROLS,
            "tests/unit/adapters/tui/test_tui_session_interrupt.py::test_pressing_interrupt_asks_once_and_announces_the_shared_sentence",
        ),
    },
    "events.terminal_failure_unclaimed": {
        "telegram": (
            "tests/provider_contract/per_provider/test_opencode_plugin.py::test_v2_delivers_each_licensed_event_with_its_id_and_its_conversation",
            "tests/provider_contract/per_provider/test_opencode_plugin.py::test_v2_spawns_nothing_for_a_conversation_that_is_not_managed",
            "tests/provider_contract/per_provider/test_opencode_activity_spool.py::test_a_start_and_a_failure_move_the_marker_and_write_no_record",
            "tests/provider_contract/per_provider/test_event_meanings.py::test_opencode_and_cursor_events_mean_what_the_drain_said_they_meant",
            "tests/unit/adapters/agents/opencode/test_limit_evidence.py::test_opencode_claims_no_inferred_limit_stop_and_has_no_measured_limit_screen",
            "tests/unit/adapters/telegram/test_notifications.py::test_every_kind_says_something_distinct",
        ),
        "console": (
            "tests/provider_contract/per_provider/test_opencode_plugin.py::test_v2_delivers_each_licensed_event_with_its_id_and_its_conversation",
            "tests/provider_contract/per_provider/test_opencode_plugin.py::test_v2_spawns_nothing_for_a_conversation_that_is_not_managed",
            "tests/provider_contract/per_provider/test_opencode_activity_spool.py::test_a_start_and_a_failure_move_the_marker_and_write_no_record",
            "tests/provider_contract/per_provider/test_event_meanings.py::test_opencode_and_cursor_events_mean_what_the_drain_said_they_meant",
            "tests/unit/adapters/agents/opencode/test_limit_evidence.py::test_opencode_claims_no_inferred_limit_stop_and_has_no_measured_limit_screen",
        ),
    },
    "events.duplicate_nested_suppression": {
        "telegram": (
            "tests/provider_contract/per_provider/test_opencode_plugin.py::test_a_child_sessions_idle_delivers_nothing",
            "tests/provider_contract/per_provider/test_opencode_plugin.py::test_the_parents_idle_after_its_childs_is_still_delivered",
            "tests/provider_contract/per_provider/test_opencode_plugin.py::test_v2_delivers_each_licensed_event_with_its_id_and_its_conversation",
            "tests/provider_contract/per_provider/test_opencode_plugin.py::test_v2_spawns_nothing_for_a_conversation_that_is_not_managed",
            "tests/unit/adapters/agents/test_activity_spool.py::test_an_unmanaged_or_malformed_session_starts_no_marker",
            "tests/unit/application/test_notification_policy.py::test_the_same_kind_said_twice_is_one_sentence_carrying_the_newer_words",
            "tests/live/test_opencode_v2.py::test_managed_v2_approval_completion_catalogue_resume_and_usage",
            "tests/unit/adapters/telegram/test_notifications.py::test_a_later_report_of_the_same_kind_never_reaches_the_owner_s_phone_again",
        ),
        "console": (
            "tests/provider_contract/per_provider/test_opencode_plugin.py::test_a_child_sessions_idle_delivers_nothing",
            "tests/provider_contract/per_provider/test_opencode_plugin.py::test_the_parents_idle_after_its_childs_is_still_delivered",
            "tests/provider_contract/per_provider/test_opencode_plugin.py::test_v2_delivers_each_licensed_event_with_its_id_and_its_conversation",
            "tests/provider_contract/per_provider/test_opencode_plugin.py::test_v2_spawns_nothing_for_a_conversation_that_is_not_managed",
            "tests/unit/adapters/agents/test_activity_spool.py::test_an_unmanaged_or_malformed_session_starts_no_marker",
            "tests/unit/application/test_notification_policy.py::test_the_same_kind_said_twice_is_one_sentence_carrying_the_newer_words",
            "tests/live/test_opencode_v2.py::test_managed_v2_approval_completion_catalogue_resume_and_usage",
        ),
    },
    "actions.stale_replacement": {
        "telegram": (
            f"{ASK}::test_a_replaced_request_is_never_answered_by_the_old_buttons",
            f"{ASK}::test_a_question_whose_wording_changed_is_not_answered_by_old_buttons",
        ),
        "console": (f"{TUI_FORM}::test_a_form_that_changed_under_the_screen_settles_nothing",),
    },
    "actions.incomplete_or_oversized_command": {
        "telegram": (f"{ASK}::test_a_request_that_cannot_be_shown_whole_offers_no_answer",),
        "console": (
            f"{TUI_FORM}::test_a_form_this_project_cannot_fill_is_a_pane_fact_not_a_button",
        ),
    },
    "actions.form_paging": {
        "telegram": (
            f"{ASK}::test_a_fifth_option_opens_the_paged_flow_rather_than_hiding_it",
            f"{ASK}::test_a_form_with_more_options_than_a_page_pages_to_the_last_one",
            f"{ASK}::test_back_on_the_review_does_not_submit",
        ),
        "console": (
            f"{TUI_FORM}::test_each_field_is_answered_then_reviewed_then_submitted_together",
            f"{TUI_FORM}::test_back_from_the_review_returns_to_the_last_field_and_sends_nothing",
            f"{FORM_SURFACES}::test_both_surfaces_send_the_same_keyed_answer",
        ),
    },
    "actions.form_multi_select_pane_only": {
        "telegram": (f"{ASK}::test_a_field_that_needs_typing_is_answered_in_the_pane",),
        "console": (
            f"{TUI_FORM}::test_a_form_this_project_cannot_fill_is_a_pane_fact_not_a_button",
        ),
    },
    "actions.form_custom_entry": {
        "telegram": (
            f"{ASK}::test_a_custom_field_opens_the_form_rather_than_settling_inline",
            f"{ASK}::test_a_typed_answer_is_reviewed_then_sent_by_its_field_key",
            f"{ASK}::test_an_oversized_typed_answer_is_refused_and_nothing_is_sent",
        ),
        "console": (
            f"{TUI_FORM}::test_the_first_field_shows_its_options_and_the_typed_route",
            f"{TUI_FORM}::test_a_typed_answer_is_bound_to_the_field_that_asked_for_it",
            f"{TUI_FORM}::test_an_oversized_typed_answer_is_refused_and_nothing_is_sent",
        ),
    },
    "actions.form_dismiss": {
        "telegram": (
            f"{ASK}::test_dismissing_settles_the_form_without_an_answer",
            f"{ASK}::test_a_question_whose_wording_changed_is_not_answered_by_old_buttons",
        ),
        "console": (
            f"{TUI_FORM}::test_dismissing_settles_the_form_once_without_an_answer",
            f"{TUI_FORM}::test_a_form_that_changed_under_the_screen_settles_nothing",
        ),
    },
    "actions.interrupt_vs_stop": {
        "telegram": (
            SESSION_CONTROLS,
            "tests/unit/adapters/telegram/test_session_interrupt_action.py::test_a_verified_running_turn_offers_interrupt_before_the_stops",
            "tests/unit/adapters/telegram/test_session_interrupt_action.py::test_a_press_interrupts_once_and_says_what_the_provider_confirmed",
            "tests/unit/adapters/telegram/test_session_interrupt_action.py::test_a_second_press_cannot_interrupt_again_after_the_turn_ends",
        ),
        "console": (
            SESSION_CONTROLS,
            "tests/unit/adapters/tui/test_tui_session_interrupt.py::test_a_verified_running_turn_lists_interrupt_before_the_stops",
            "tests/unit/adapters/tui/test_tui_session_interrupt.py::test_pressing_interrupt_asks_once_and_announces_the_shared_sentence",
            "tests/unit/adapters/tui/test_tui_session_interrupt.py::test_an_unconfirmed_interrupt_says_so_and_stops_nothing",
            "tests/contract/test_session_actions_parity.py::test_both_surfaces_offer_interrupt_only_for_a_verified_running_turn",
        ),
    },
    "actions.inspect": {
        "telegram": (
            SESSION_CONTROLS,
            f"{TG_E2E}::test_fake_journey_contract_covers_commands_recovery_and_oversized_inspection",
            f"{TG_E2E}::test_inspect_document_is_its_own_message_and_goes_when_the_session_does",
            "tests/unit/adapters/telegram/test_inspection.py::test_clean_bounded_text_is_returned_inline_with_redaction_notice",
        ),
        "console": (
            SESSION_CONTROLS,
            "tests/unit/adapters/tui/test_tui_inspect.py::test_inspect_renders_the_captured_output",
            "tests/unit/adapters/tui/test_tui_inspect.py::test_ansi_escapes_are_stripped_by_the_shared_sanitizer",
            "tests/unit/adapters/tui/test_tui_inspect.py::test_configured_redactions_are_applied",
        ),
    },
    "actions.rename": {
        "telegram": (
            SESSION_CONTROLS,
            f"{TG_E2E}::test_rename_applies_the_new_name_and_redraws_the_detail",
        ),
        "console": (
            SESSION_CONTROLS,
            "tests/unit/adapters/tui/test_tui_rename.py::test_submitting_a_name_renames_the_session_and_comes_back_naming_it",
            "tests/unit/adapters/tui/test_tui_rename.py::test_a_repeated_enter_renames_once_and_does_not_pop_twice",
        ),
    },
    "actions.copy_attach": {
        "telegram": (
            SESSION_CONTROLS,
            f"{TG_E2E}::test_pressing_copy_attach_asks_the_use_case_once",
        ),
        "console": (
            SESSION_CONTROLS,
            "tests/unit/adapters/tui/test_tui_copy_attach.py::test_the_attach_command_is_rendered_byte_for_byte",
            "tests/unit/adapters/tui/test_tui_copy_attach.py::test_the_command_actually_reaches_the_clipboard",
            "tests/unit/adapters/tui/test_tui_copy_attach.py::test_an_unavailable_attach_copies_nothing",
        ),
    },
    "actions.relay": {
        "telegram": (
            SESSION_CONTROLS,
            "tests/unit/adapters/telegram/test_prompt_relay_flow.py::test_the_reply_reaches_the_relay_and_the_box_is_removed",
            "tests/unit/adapters/telegram/test_prompt_relay_flow.py::test_a_second_message_replacing_the_waiting_one_says_so",
            "tests/unit/adapters/telegram/test_prompt_relay_flow.py::test_a_delivered_waiting_message_is_announced",
            f"{TG_E2E}::test_relay_queue_then_finished_sends",
            "tests/unit/application/test_prompt_relay.py::test_an_idle_session_is_sent_to_and_nothing_is_queued",
            "tests/unit/application/test_prompt_relay.py::test_a_second_message_replaces_the_waiting_one_and_says_so",
        ),
        "console": (
            SESSION_CONTROLS,
            "tests/unit/adapters/tmux/test_send_prompt.py::test_a_dialog_that_appears_after_the_paste_gets_no_enter",
            "tests/unit/adapters/tmux/test_send_prompt.py::test_a_capture_that_does_not_show_the_draft_gets_no_enter",
            "tests/unit/adapters/tmux/test_send_prompt.py::test_a_slash_command_whose_menu_cannot_be_read_gets_no_enter",
            "tests/unit/application/test_prompt_relay.py::test_an_idle_session_is_sent_to_and_nothing_is_queued",
        ),
    },
    "queue.local_cancel_and_replace": {
        "telegram": (
            SESSION_CONTROLS,
            "tests/unit/application/test_prompt_relay.py::test_a_second_message_replaces_the_waiting_one_and_says_so",
            "tests/unit/application/test_prompt_relay.py::test_cancel_removes_the_waiting_message",
            "tests/unit/application/test_prompt_relay.py::test_a_sent_message_drops_an_older_waiting_one",
            "tests/unit/adapters/telegram/test_prompt_relay_flow.py::test_a_queued_reply_carries_a_cancel_that_works",
            "tests/unit/adapters/telegram/test_prompt_relay_flow.py::test_a_second_message_replacing_the_waiting_one_says_so",
        ),
        "console": (
            SESSION_CONTROLS,
            "tests/unit/application/test_prompt_relay.py::test_a_second_message_replaces_the_waiting_one_and_says_so",
            "tests/unit/application/test_prompt_relay.py::test_cancel_removes_the_waiting_message",
            "tests/unit/application/test_prompt_relay.py::test_a_sent_message_drops_an_older_waiting_one",
        ),
    },
    "queue.delivery_race": {
        "telegram": (
            "tests/live/test_opencode_queue_race.py::test_a_delivery_racing_replacement_never_receives_the_synthetic_prompt",
            f"{QUEUE}::test_an_item_delivered_between_the_render_and_the_press_is_not_deleted",
            f"{TG_QUEUE}::test_an_uncertain_replacement_keeps_the_text_and_claims_nothing_replaced",
        ),
        "console": (
            "tests/live/test_opencode_queue_race.py::test_a_delivery_racing_replacement_never_receives_the_synthetic_prompt",
            f"{QUEUE}::test_an_item_delivered_between_the_render_and_the_press_is_not_deleted",
            f"{TUI_QUEUE}::test_an_uncertain_replacement_keeps_text_and_does_not_claim_replaced",
            f"{QUEUE_SURFACES}::test_both_surfaces_bind_the_item_they_showed",
        ),
    },
    "queue.provider_replace_withheld": {
        "telegram": (
            QUEUE_PROBE,
            f"{TG_QUEUE}::test_an_uncertain_replacement_keeps_the_text_and_claims_nothing_replaced",
            f"{TG_QUEUE}::test_a_steer_message_offers_no_replace_button",
        ),
        "console": (
            QUEUE_PROBE,
            f"{TUI_QUEUE}::test_an_uncertain_replacement_keeps_text_and_does_not_claim_replaced",
            f"{TUI_QUEUE}::test_only_a_queued_item_offers_replacement",
        ),
    },
    "queue.provider_cancel_uncertain": {
        "telegram": (
            QUEUE_PROBE,
            f"{TG_QUEUE}::test_an_uncertain_cancel_never_claims_cancelled_or_unsent",
        ),
        "console": (
            QUEUE_PROBE,
            f"{TUI_QUEUE}::test_an_uncertain_cancel_is_warned_and_never_claims_cancelled",
        ),
    },
    "queue.preserved_draft": {
        "telegram": (
            QUEUE_PROBE,
            f"{TG_QUEUE}::test_a_replacement_is_not_offered_while_a_turn_is_running",
            f"{QUEUE}::test_a_slash_line_is_refused_on_the_provider_route_that_bypasses_the_paste_guard",
        ),
        "console": (
            QUEUE_PROBE,
            f"{TUI_QUEUE}::test_a_replacement_is_not_offered_while_a_turn_is_running",
            f"{QUEUE}::test_a_slash_line_is_refused_on_the_provider_route_that_bypasses_the_paste_guard",
        ),
    },
    "queue.partial_failure": {
        "telegram": (
            QUEUE_PROBE,
            f"{QUEUE}::test_a_removal_then_a_refused_enqueue_reports_both_halves",
            f"{TG_QUEUE}::test_a_partial_replacement_keeps_the_owners_text_in_the_chat",
        ),
        "console": (
            QUEUE_PROBE,
            f"{QUEUE}::test_a_removal_then_a_refused_enqueue_reports_both_halves",
            f"{TUI_QUEUE}::test_a_partial_replacement_keeps_the_text_in_front_of_the_owner",
        ),
    },
    "queue.command_refusal_exception": {
        "telegram": (
            QUEUE_PROBE,
            f"{QUEUE}::test_a_slash_line_is_refused_on_the_provider_route_that_bypasses_the_paste_guard",
            f"{QUEUE}::test_a_slash_that_is_not_at_the_start_is_ordinary_text",
            "tests/contract/test_opencode_control_docs.py::test_documented_safe_refusal_paths_and_never_run_commands_are_pinned",
        ),
        "console": (
            QUEUE_PROBE,
            f"{QUEUE}::test_a_slash_line_is_refused_on_the_provider_route_that_bypasses_the_paste_guard",
            f"{QUEUE}::test_a_slash_that_is_not_at_the_start_is_ordinary_text",
            "tests/contract/test_opencode_control_docs.py::test_documented_safe_refusal_paths_and_never_run_commands_are_pinned",
        ),
    },
    "host.state_matrix": {
        "telegram": (
            "tests/live/test_opencode_pairing_scope.py::test_revocation_procedure_works_in_isolation",
            f"{OPENCODE_PAIRING}::test_reads_identity_configuration_availability_and_route_independently",
            f"{OPENCODE_PAIRING}::test_a_remote_object_alone_proves_no_route",
            f"{OPENCODE_PAIRING}::test_absent_malformed_foreign_and_unreadable_are_distinct",
            f"{OPENCODE_PAIRING}::test_a_stopped_service_is_stopped_when_nothing_listens",
        ),
        "console": (
            "tests/live/test_opencode_pairing_scope.py::test_revocation_procedure_works_in_isolation",
            f"{OPENCODE_PAIRING}::test_reads_identity_configuration_availability_and_route_independently",
            f"{OPENCODE_PAIRING}::test_a_remote_object_alone_proves_no_route",
            f"{OPENCODE_PAIRING}::test_absent_malformed_foreign_and_unreadable_are_distinct",
            f"{OPENCODE_PAIRING}::test_a_stopped_service_is_stopped_when_nothing_listens",
        ),
    },
    "host.confirmed_toggles": {
        "telegram": (
            "tests/live/test_opencode_pairing_scope.py::test_revocation_procedure_works_in_isolation",
            f"{HOST_SERVICE}::test_pairing_proposals_are_read_only_and_name_their_impact",
            f"{HOST_SERVICE}::test_a_stale_proposal_never_mutates_or_reports_success",
            f"{HOST_SERVICE}::test_every_remote_exposure_needs_a_fresh_confirmed_decision",
            STAGE4,
        ),
        "console": (
            "tests/live/test_opencode_pairing_scope.py::test_revocation_procedure_works_in_isolation",
            f"{HOST_SERVICE}::test_pairing_proposals_are_read_only_and_name_their_impact",
            f"{HOST_SERVICE}::test_a_stale_proposal_never_mutates_or_reports_success",
            f"{HOST_SERVICE}::test_every_remote_exposure_needs_a_fresh_confirmed_decision",
            STAGE4,
        ),
    },
    "host.protected_one_time_link": {
        "telegram": (
            "tests/live/test_opencode_pairing_scope.py::test_host_pairing_controls_no_session_on_a_private_server",
            f"{OPENCODE_PAIRING}::test_the_link_is_taken_by_its_route_never_repr_logged_or_stored",
            f"{TG_PAIR}::test_a_local_link_is_sent_once_protected_and_labelled_local_only",
            "tests/security/test_pairing_code_is_never_persisted_or_logged.py::test_the_default_pair_screen_withholds_remote_exposure_and_keeps_local_link_secret",
            "tests/security/test_pairing_code_is_never_persisted_or_logged.py::test_the_opencode_remote_confirmation_and_link_are_never_logged",
        ),
        "console": (
            "tests/live/test_opencode_pairing_scope.py::test_host_pairing_controls_no_session_on_a_private_server",
            f"{OPENCODE_PAIRING}::test_the_link_is_taken_by_its_route_never_repr_logged_or_stored",
            "tests/security/test_pairing_code_is_never_persisted_or_logged.py::test_the_opencode_link_modal_is_ephemeral_unbaselined_and_clears_the_link",
            "tests/security/test_pairing_code_is_never_persisted_or_logged.py::test_the_default_pair_screen_withholds_remote_exposure_and_keeps_local_link_secret",
            "tests/security/test_pairing_code_is_never_persisted_or_logged.py::test_the_opencode_remote_confirmation_and_link_are_never_logged",
        ),
    },
    "host.disabled_and_foreign": {
        "telegram": (
            "tests/live/test_opencode_pairing_scope.py::test_revocation_procedure_works_in_isolation",
            f"{OPENCODE_PAIRING}::test_absent_malformed_foreign_and_unreadable_are_distinct",
            f"{OPENCODE_PAIRING}::test_enable_refuses_disabled_or_unreadable_configuration_without_provider_call",
            f"{HOST_SERVICE}::test_disabled_malformed_foreign_broken_route_and_unverified_cleanup_refuse",
            f"{TG_PAIR}::test_a_disabled_host_does_not_offer_start_or_any_pairing",
            f"{TG_PAIR}::test_foreign_listener_and_broken_route_are_distinguished_and_block_pairing",
        ),
        "console": (
            "tests/live/test_opencode_pairing_scope.py::test_revocation_procedure_works_in_isolation",
            f"{OPENCODE_PAIRING}::test_absent_malformed_foreign_and_unreadable_are_distinct",
            f"{OPENCODE_PAIRING}::test_enable_refuses_disabled_or_unreadable_configuration_without_provider_call",
            f"{HOST_SERVICE}::test_disabled_malformed_foreign_broken_route_and_unverified_cleanup_refuse",
            f"{TUI_PAIR}::test_an_inaccessible_reading_offers_no_action_and_explains_itself",
        ),
    },
    "host.verified_route_and_scope": {
        "telegram": (
            JOURNEY_TELEGRAM,
            f"{OPENCODE_PAIRING}::test_remote_pair_is_held_until_od_11_qualifies_exposure",
            f"{OPENCODE_PAIRING}::test_qualification_subclass_is_the_only_path_that_issues_a_remote_link",
            f"{HOST_SERVICE}::test_remote_exposure_is_held_while_local_revocation_and_route_controls_remain",
            f"{PAIRING_SURFACES}::test_remote_exposure_is_withheld_while_local_pairing_and_revocation_remain",
        ),
        "console": (
            JOURNEY_CONSOLE,
            f"{OPENCODE_PAIRING}::test_remote_pair_is_held_until_od_11_qualifies_exposure",
            f"{OPENCODE_PAIRING}::test_qualification_subclass_is_the_only_path_that_issues_a_remote_link",
            f"{HOST_SERVICE}::test_remote_exposure_is_held_while_local_revocation_and_route_controls_remain",
            f"{PAIRING_SURFACES}::test_remote_exposure_is_withheld_while_local_pairing_and_revocation_remain",
        ),
    },
    "host.cancellation": {
        "telegram": (
            "tests/live/test_opencode_pairing_scope.py::test_revocation_procedure_works_in_isolation",
            f"{HOST_SERVICE}::test_cancel_invokes_no_mutation_claim_or_reread",
            f"{TG_PAIR}::test_a_stale_confirmation_never_runs_even_when_the_action_remains_allowed",
            STAGE4,
        ),
        "console": (
            "tests/live/test_opencode_pairing_scope.py::test_revocation_procedure_works_in_isolation",
            f"{HOST_SERVICE}::test_cancel_invokes_no_mutation_claim_or_reread",
            f"{TUI_PAIR}::test_cancelling_the_opencode_action_chooser_mutates_nothing",
            STAGE4,
        ),
    },
    "host.revoke_and_route_disable": {
        "telegram": (
            "tests/live/test_opencode_pairing_scope.py::test_revocation_procedure_works_in_isolation",
            f"{OPENCODE_PAIRING}::test_route_disablement_and_client_revocation_are_distinct_and_verified",
            f"{HOST_SERVICE}::test_route_disablement_and_client_revocation_have_distinct_outcomes",
            STAGE4,
        ),
        "console": (
            "tests/live/test_opencode_pairing_scope.py::test_revocation_procedure_works_in_isolation",
            f"{OPENCODE_PAIRING}::test_route_disablement_and_client_revocation_are_distinct_and_verified",
            f"{HOST_SERVICE}::test_route_disablement_and_client_revocation_have_distinct_outcomes",
            STAGE4,
        ),
    },
    "host.managed_root_negative_scope": {
        "telegram": (
            "tests/live/test_opencode_pairing_scope.py::test_host_pairing_controls_no_session_on_a_private_server",
            f"{PAIRING_SURFACES}::test_both_surfaces_show_the_same_status_reachability_scope_and_actions",
        ),
        "console": (
            "tests/live/test_opencode_pairing_scope.py::test_host_pairing_controls_no_session_on_a_private_server",
            f"{PAIRING_SURFACES}::test_both_surfaces_show_the_same_status_reachability_scope_and_actions",
        ),
    },
    "host.no_effects_unrelated_sessions": {
        "telegram": (
            "tests/live/test_opencode_pairing_scope.py::test_host_pairing_controls_no_session_on_a_private_server",
            f"{PAIRING_SURFACES}::test_both_surfaces_show_the_same_status_reachability_scope_and_actions",
        ),
        "console": (
            "tests/live/test_opencode_pairing_scope.py::test_host_pairing_controls_no_session_on_a_private_server",
            f"{PAIRING_SURFACES}::test_both_surfaces_show_the_same_status_reachability_scope_and_actions",
        ),
    },
    "limits.off_makes_no_request": {
        "telegram": (
            "tests/live/test_opencode_pairing_scope.py::test_revocation_procedure_works_in_isolation",
            f"{USAGE_LIMITS}::test_off_makes_zero_account_calls_and_still_delegates_session_reads",
            f"{USAGE_LIMITS}::test_every_value_but_the_one_literal_is_off",
            "tests/unit/test_config.py::test_opencode_limits_source_defaults_to_off",
            f"{LIMIT_PARITY}::test_limits_parity_every_fact_is_on_each_surface",
            "tests/contract/adapters/telegram/test_settings_actions.py::test_opencode_limits_asks_before_turning_on_and_reads_usage_api_back",
        ),
        "console": (
            "tests/live/test_opencode_pairing_scope.py::test_revocation_procedure_works_in_isolation",
            f"{USAGE_LIMITS}::test_off_makes_zero_account_calls_and_still_delegates_session_reads",
            f"{USAGE_LIMITS}::test_every_value_but_the_one_literal_is_off",
            "tests/unit/test_config.py::test_opencode_limits_source_defaults_to_off",
            f"{LIMIT_PARITY}::test_limits_parity_every_fact_is_on_each_surface",
            "tests/unit/adapters/tui/test_settings_screen.py::test_turning_opencode_limits_off_asks_nothing",
        ),
    },
    "limits.null_and_failure": {
        "telegram": (
            "tests/live/test_opencode_pairing_scope.py::test_revocation_procedure_works_in_isolation",
            f"{USAGE_LIMITS}::test_null_data_is_not_signed_in_and_is_not_an_invented_window",
            f"{USAGE_LIMITS}::test_unknown_or_partial_payloads_are_unreadable_and_invent_nothing",
            f"{USAGE_LIMITS}::test_timeout_denied_and_service_faults_are_unreadable",
            f"{USAGE_LIMITS}::test_a_lapsed_meter_is_dropped_and_all_lapsed_is_no_reading",
            f"{LIMIT_PARITY}::test_limits_parity_every_fact_is_on_each_surface",
            f"{LIMIT_PARITY}::test_the_bot_names_the_source_that_could_not_be_read",
        ),
        "console": (
            "tests/live/test_opencode_pairing_scope.py::test_revocation_procedure_works_in_isolation",
            f"{USAGE_LIMITS}::test_null_data_is_not_signed_in_and_is_not_an_invented_window",
            f"{USAGE_LIMITS}::test_unknown_or_partial_payloads_are_unreadable_and_invent_nothing",
            f"{USAGE_LIMITS}::test_timeout_denied_and_service_faults_are_unreadable",
            f"{USAGE_LIMITS}::test_a_lapsed_meter_is_dropped_and_all_lapsed_is_no_reading",
            f"{LIMIT_PARITY}::test_limits_parity_every_fact_is_on_each_surface",
        ),
    },
    "compatibility.v1_and_v2_lifecycle": {
        "host": (
            "tests/unit/adapters/agents/opencode/test_catalogue_runner.py::test_v1_keeps_its_argv_and_an_unknown_generation_does_not_gain_the_flag",
            "tests/contract/adapters/agents/test_opencode_sessions.py::test_v2_listing_queries_each_project_in_its_own_directory",
            "tests/integration/test_agent_hook_install.py::test_opencode_0_81_2_upgrade_verifies_notifications_idempotence_and_real_rollback",
            "tests/unit/adapters/agents/opencode/test_opencode_install.py::test_a_plugin_this_build_installed_reads_current",
            "tests/unit/adapters/agents/opencode/test_opencode_install.py::test_the_plugin_v0_70_installed_reads_out_of_date",
            f"{TEARDOWN}::test_the_registry_offers_a_server_only_for_the_generation_it_serves",
            f"{TEARDOWN}::test_cleanup_stops_the_server_that_session_was_launched_onto",
            "tests/unit/adapters/tmux/test_profiles.py::test_an_opencode_resume_names_the_conversation_it_reopens",
        )
    },
    "compatibility.other_providers": {
        "host": (
            "tests/provider_contract/per_provider/test_opencode_activity_spool.py::test_claude_and_codex_parsing_are_untouched_by_the_opencode_branch",
            "tests/unit/adapters/agents/test_runtime_fold.py::test_a_provider_with_no_runtime_contributes_nothing",
            "tests/integration/test_cli_generation_wiring.py::test_other_agents_draw_exactly_as_before",
            "tests/integration/test_agent_hook_install.py::test_claude_installs_the_permission_request_event",
            "tests/unit/adapters/agents/opencode/test_opencode_install.py::test_the_other_providers_are_untouched_by_the_xdg_branch",
        )
    },
    "compatibility.plugin_upgrade_and_rollback": {
        "host": (
            "tests/integration/test_agent_hook_install.py::test_opencode_0_81_2_upgrade_verifies_notifications_idempotence_and_real_rollback",
            "tests/unit/adapters/agents/opencode/test_opencode_install.py::test_upgrade_from_single_file_keeps_other_plugins_and_collects_legacy_module",
            "tests/unit/adapters/agents/opencode/test_opencode_install.py::test_v2_native_config_preserves_unrelated_entries_in_both_arrays",
            "tests/unit/adapters/agents/opencode/test_opencode_install.py::test_a_foreign_file_still_refuses_and_the_message_names_it",
        )
    },
    "compatibility.version_mirrors": {
        "host": (
            "tests/contract/bootstrap/test_install_script.py::test_the_release_version_agrees_across_all_mirrors",
            "tests/unit/test_package.py::test_the_package_version_matches_the_one_the_project_is_built_with",
        )
    },
    "compatibility.locked_ci_and_complete_suite": {
        "host": (
            "tests/unit/test_package.py::test_the_distribution_declares_the_metadata_a_registry_needs",
            "tests/contract/bootstrap/test_install_script.py::test_the_release_version_agrees_across_all_mirrors",
        )
    },
}


def _is_live_node(node: str) -> bool:
    return node.startswith("tests/live/")


def _receipt_path(directory: Path, case: str, surface: str) -> Path:
    safe_case = "".join(ch if ch.isalnum() or ch in "_.-" else "_" for ch in case)
    safe_surface = "".join(ch if ch.isalnum() or ch in "_.-" else "_" for ch in surface)
    return directory / f"{safe_case}.{safe_surface}.json"


Observations = dict[str, dict[str, dict[str, object]]]


def _observations(suite: ET.Element, nodes: Sequence[str]) -> Observations:
    """Bind each result to the collected node, including parameterized test runs."""
    observed: Observations = {}
    for test in suite.iter("testcase"):
        module = test.attrib["classname"].replace(".", "/")
        name = test.attrib["name"].partition("[")[0]
        node = f"{module}.py::{name}"
        properties = observed.setdefault(node, {})
        for item in test.findall("./properties/property"):
            case = item.attrib["name"]
            if case not in RELEASE_INVENTORY:
                continue
            if case in properties:
                raise SystemExit(f"duplicate measurement: {node} {case}")
            record = json.loads(item.attrib["value"])
            if (
                not isinstance(record, dict)
                or record.get("facts") != RELEASE_INVENTORY[case].facts
                or record.get("controls") != {"positive": "passed", "negative": "passed"}
            ):
                raise SystemExit(f"incomplete or failed measurement: {node} {case}")
            properties[case] = record
    for node in nodes:
        if node not in observed:
            raise SystemExit(f"missing test result: {node}")
    return observed


def _run_pytest(nodes: Sequence[str], *, env: Mapping[str, str], label: str) -> Observations:
    if not nodes:
        return {}
    with tempfile.TemporaryDirectory() as scratch:
        report = Path(scratch) / "report.xml"
        command = [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-q",
            "--tb=short",
            f"--junitxml={report}",
            *nodes,
        ]
        completed = subprocess.run(
            command,
            cwd=ROOT,
            env=dict(env),
            capture_output=True,
            text=True,
            timeout=900,
            check=False,
        )
        if completed.returncode != 0:
            raise SystemExit(
                f"{label} failed (exit {completed.returncode}):\n"
                + completed.stdout[-8000:]
                + completed.stderr[-4000:]
            )
        if not report.is_file():
            raise SystemExit(f"{label} produced no JUnit report")
        root = ET.parse(report).getroot()
        suite = root.find("testsuite") if root.tag == "testsuites" else root
        if suite is None:
            raise SystemExit(f"{label} produced an empty JUnit report")
        tests = int(suite.attrib.get("tests", "0"))
        failures = int(suite.attrib.get("failures", "0"))
        errors = int(suite.attrib.get("errors", "0"))
        skipped = int(suite.attrib.get("skipped", "0"))
        if tests == 0 or failures or errors or skipped:
            raise SystemExit(
                f"{label} did not pass cleanly: tests={tests} failures={failures} "
                f"errors={errors} skipped={skipped}"
            )
        print(f"{label}: {tests} passed, 0 skipped")
        return _observations(suite, nodes)


def _normal_environment() -> dict[str, str]:
    env = dict(os.environ)
    for key in (
        "REMOTE_AGENTS_LIVE_ACCEPTANCE",
        "RA_OPENCODE_PARITY_EVIDENCE",
        "RA_OC_DISPOSABLE_INTERNET_TEST",
    ):
        env.pop(key, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    staged = Path("/home/user/dev/ai-tools/staged-planning")
    if staged.is_dir():
        env["RA_STAGED_PLANNING"] = str(staged)
    return env


def _live_environment(evidence: Path) -> dict[str, str]:
    env = _normal_environment()
    env["REMOTE_AGENTS_LIVE_ACCEPTANCE"] = "1"
    env["RA_OPENCODE_PARITY_EVIDENCE"] = str(evidence)
    return env


def _build_checks(env: Mapping[str, str]) -> dict[str, object]:
    commands = (
        ("uv_lock_check", ["uv", "lock", "--check"]),
        ("uv_sync_locked", ["uv", "sync", "--locked"]),
        ("ruff_clean", ["uv", "run", "--locked", "ruff", "check", "."]),
        ("ruff_format", ["uv", "run", "--locked", "ruff", "format", "--check", "."]),
    )
    results = {}
    for label, command in commands:
        completed = subprocess.run(
            command,
            cwd=ROOT,
            env=dict(env),
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        if completed.returncode != 0:
            raise SystemExit(
                f"{label} failed:\n{completed.stdout[-4000:]}\n{completed.stderr[-4000:]}"
            )
        results[label] = completed.returncode == 0
        print(f"{label}: passed")
    suite = subprocess.run(
        [
            "uv",
            "run",
            "--locked",
            "pytest",
            "--cache-clear",
            "-q",
            "-n",
            "4",
            "--timeout=300",
            "tests",
        ],
        cwd=ROOT,
        env=dict(env),
        capture_output=True,
        text=True,
        timeout=3600,
        check=False,
    )
    if suite.returncode != 0:
        raise SystemExit("full suite failed:\n" + suite.stdout[-32_000:] + suite.stderr[-4000:])
    combined = suite.stdout + suite.stderr
    if "skipped" not in combined or "passed" not in combined:
        raise SystemExit("full suite summary did not report both passed and skipped counts")
    print("full_suite:", suite.stdout.strip().splitlines()[-1])
    return {
        "uv_lock_check": results["uv_lock_check"],
        "uv_sync_locked": results["uv_sync_locked"],
        "ruff_clean": results["ruff_clean"] and results["ruff_format"],
        "full_suite_passed": suite.returncode == 0,
        "skips_reported": "skipped" in combined,
    }


def _verified_revision(requested: str | None) -> str:
    head = current_revision(ROOT)
    if requested is not None and requested != head:
        raise SystemExit("the requested revision is not the checked-out commit")
    status = subprocess.check_output(
        ["git", "status", "--porcelain", "--untracked-files=all"], cwd=ROOT, text=True
    )
    if status.strip():
        raise SystemExit("collect release evidence from a clean checkout")
    return head


def _tags() -> bytes:
    return subprocess.check_output(["git", "for-each-ref", "refs/tags"], cwd=ROOT)


def _measurement(
    case: str, nodes: Sequence[str], observed: Observations
) -> dict[str, object] | None:
    # No filename or inventory entry constitutes a measurement. Only accept the
    # producing node in the presence of its independently selected surface checks.
    if not nodes or any(node not in observed for node in nodes):
        return None
    producer = nodes[0]
    if not _is_live_node(producer) and case != "compatibility.plugin_upgrade_and_rollback":
        return None
    if _is_live_node(producer) and not any(not _is_live_node(node) for node in nodes):
        return None
    return observed[producer].get(case)


def _fixture_results(observed: Observations, tags: bytes) -> dict[str, dict[str, object]]:
    """These fixture facts are the assertions of individual named checks."""

    def passed(filename: str, function: str) -> bool:
        return f"{filename}::{function}" in observed

    catalogue = "tests/unit/adapters/agents/opencode/test_catalogue_runner.py"
    install = "tests/unit/adapters/agents/opencode/test_opencode_install.py"
    v1 = passed(
        catalogue, "test_v1_keeps_its_argv_and_an_unknown_generation_does_not_gain_the_flag"
    )
    other = CASE_TESTS["compatibility.other_providers"]["host"]
    return {
        "compatibility.v1_and_v2_lifecycle": {
            "v1_argv_preserved": v1
            and passed(
                "tests/unit/adapters/tmux/test_profiles.py",
                "test_an_opencode_resume_names_the_conversation_it_reopens",
            ),
            "v1_catalogue_no_standalone": v1,
            "v1_plugin_current": passed(
                install, "test_a_plugin_this_build_installed_reads_current"
            ),
            "v1_teardown": passed(
                TEARDOWN, "test_the_registry_offers_a_server_only_for_the_generation_it_serves"
            )
            and passed(TEARDOWN, "test_cleanup_stops_the_server_that_session_was_launched_onto"),
            "v2_standalone_catalogue": passed(
                "tests/contract/adapters/agents/test_opencode_sessions.py",
                "test_v2_listing_queries_each_project_in_its_own_directory",
            ),
        },
        "compatibility.other_providers": {
            "other_providers_unchanged": bool(other) and all(node in observed for node in other)
        },
        "compatibility.version_mirrors": {
            "five_mirrors_agree": passed(
                "tests/contract/bootstrap/test_install_script.py",
                "test_the_release_version_agrees_across_all_mirrors",
            ),
            "tag_not_moved": bool(tags) and tags == _tags(),
        },
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--revision", default=None)
    parser.add_argument(
        "--skip-full-suite",
        action="store_true",
        help="development only: leave the Compatibility build receipt unwritten",
    )
    args = parser.parse_args(argv)
    revision = _verified_revision(args.revision)
    tags = _tags()
    evidence = args.evidence.resolve()
    if evidence.exists() and any(evidence.glob("*.json")):
        raise SystemExit("--evidence must name a fresh directory")
    evidence.mkdir(parents=True, exist_ok=True)
    # A failed run never publishes the first drill's partial results.
    with tempfile.TemporaryDirectory() as scratch:
        staging = Path(scratch)
        _collect(staging, revision, tags, args.skip_full_suite)
        _verified_revision(revision)
        for result in staging.iterdir():
            with (evidence / result.name).open("xb") as destination:
                destination.write(result.read_bytes())
    return 0


def _collect(evidence: Path, revision: str, tags: bytes, skip_full_suite: bool) -> None:
    # 1. The disposable live drill writes its own receipts after verified cleanup.
    _run_pytest(
        [PARITY_DRILL],
        env=_live_environment(evidence),
        label="live parity drill",
    )

    normal_env = _normal_environment()
    live_env = _live_environment(evidence)

    # 2. Collect the remaining local observations, grouped by environment.
    live_nodes = tuple(dict.fromkeys(node for node in LIVE_TESTS))
    observed = _run_pytest(live_nodes, env=live_env, label="remaining live checks")
    normal_nodes = tuple(
        dict.fromkeys(
            node
            for surfaces in CASE_TESTS.values()
            for nodes in surfaces.values()
            for node in nodes
            if not _is_live_node(node)
        )
    )
    negative_checks = {
        "compatibility.v1_and_v2_lifecycle": (
            "tests/unit/adapters/agents/opencode/test_opencode_install.py::"
            "test_the_plugin_v0_70_installed_reads_out_of_date"
        ),
        "compatibility.other_providers": (
            "tests/unit/adapters/agents/test_runtime_fold.py::"
            "test_a_provider_with_no_runtime_contributes_nothing"
        ),
        "compatibility.version_mirrors": (
            "tests/contract/bootstrap/test_install_script.py::"
            "test_a_version_that_is_not_tag_shaped_is_refused_before_anything_is_installed"
        ),
        "compatibility.locked_ci_and_complete_suite": (
            "tests/contract/test_opencode_parity_evidence.py::test_skipped_receipt_is_red"
        ),
    }
    normal_nodes = tuple(dict.fromkeys((*normal_nodes, *negative_checks.values())))
    observed.update(
        _run_pytest(
            normal_nodes, env=normal_env, label="local contract and integration observations"
        )
    )

    # 3. The locked build and full suite are the Compatibility observation.
    build_output: dict[str, object] | None = None
    if not skip_full_suite:
        build_output = _build_checks(normal_env)

    writer = EvidenceWriter(evidence, revision=_verified_revision(revision))
    fixtures = _fixture_results(observed, tags)
    if build_output is not None:
        fixtures["compatibility.locked_ci_and_complete_suite"] = build_output
    for case, surfaces in CASE_TESTS.items():
        requirement = RELEASE_INVENTORY[case]
        for surface, nodes in surfaces.items():
            if surface not in requirement.surfaces:
                raise SystemExit(f"unexpected surface: {case}/{surface}")
            if _receipt_path(evidence, case, surface).exists():
                continue
            if case in fixtures:
                facts = fixtures[case]
                controls = measured_controls(
                    positive=nodes[0] in observed and all(facts.values()),
                    negative=negative_checks[case] in observed,
                )
            else:
                measurement = _measurement(case, nodes, observed)
                if measurement is None:
                    continue
                facts = measurement["facts"]
                controls = measurement["controls"]
            if facts != requirement.facts or not all(node in observed for node in nodes):
                raise SystemExit(f"incomplete facts or checks: {case}/{surface}")
            writer.write(
                case,
                surface,
                facts,
                controls=controls,
                evidence_class="fixture" if requirement.family == "Compatibility" else "live_local",
            )

    pairs = {
        (case, surface)
        for case, requirement in RELEASE_INVENTORY.items()
        for surface in requirement.surfaces
    }
    qualified = {
        (case, surface)
        for case, surface in pairs
        if _receipt_path(evidence, case, surface).exists()
    }
    report = {
        "evidence": "local",
        "revision": writer.revision,
        "written": len(qualified),
        "qualified_pairs": sorted(qualified),
        "unqualified_pairs": sorted(pairs - qualified),
        "full_suite_observed": build_output is not None,
    }
    (evidence / "collection-report.txt").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {key: value for key, value in report.items() if not key.endswith("_pairs")}, indent=2
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
