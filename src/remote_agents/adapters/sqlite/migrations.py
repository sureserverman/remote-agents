"""Monotonic SQLite schema migrations for safe local metadata."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Iterator

MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        1,
        """
        CREATE TABLE sessions (
            session_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            profile_id TEXT NOT NULL,
            display_identity TEXT NOT NULL,
            state TEXT NOT NULL,
            created_at TEXT NOT NULL,
            terminal_reason TEXT
        );
        CREATE TABLE session_events (
            event_id INTEGER PRIMARY KEY,
            session_id TEXT NOT NULL REFERENCES sessions(session_id),
            event_type TEXT NOT NULL,
            created_at TEXT NOT NULL,
            idempotency_key TEXT UNIQUE,
            error_code TEXT
        );
        """,
    ),
    (
        2,
        """
        CREATE TABLE idempotency_claims (
            key TEXT PRIMARY KEY,
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        3,
        """
        ALTER TABLE sessions ADD COLUMN resume_profile_id TEXT;
        ALTER TABLE sessions ADD COLUMN resume_source_id TEXT;
        CREATE UNIQUE INDEX sessions_resume_identity
        ON sessions(resume_profile_id, resume_source_id)
        WHERE resume_profile_id IS NOT NULL AND resume_source_id IS NOT NULL;
        """,
    ),
    (
        4,
        "",
    ),
    # Callback tokens carry no expiry column: a token is valid for as long as the message it
    # was drawn on, so (chat_id, message_id) scopes validity instead of a clock, and retention
    # is bounded by message life and by size rather than by a timed sweep.
    (
        5,
        """
        CREATE TABLE callback_states (
            token TEXT PRIMARY KEY,
            action TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            owner_id INTEGER NOT NULL,
            chat_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            mutation INTEGER NOT NULL,
            claimed INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE INDEX callback_states_message ON callback_states(chat_id, message_id);
        CREATE TABLE chat_views (
            chat_id INTEGER PRIMARY KEY,
            message_id INTEGER NOT NULL,
            updated_at TEXT NOT NULL
        );
        """,
    ),
    # No DEFAULT, deliberately: every row that predates this column reads NULL and so takes
    # the conservative branch. Provenance cannot be back-derived (DEC-020) -- once a pane has
    # been adopted a record exists, so the next reconciliation pass matches it by id and never
    # sees an unknown pane again -- and backfilling 'adopted' would hand a destructive action
    # to rows on the strength of a guess about how they got there.
    (
        6,
        "ALTER TABLE sessions ADD COLUMN orphan_provenance TEXT;",
    ),
    # Nullable, and deliberately not backfilled -- for DEC-020's reason one column over. An
    # unmigrated row and a session nobody has toggled are both genuinely *unknown*, and the
    # surfaces treat unknown by offering both Remote Control actions, which is exactly what
    # they did before this column existed. Backfilling either value would hand a surface an
    # action to hide on the strength of a guess about a pane it never observed.
    (
        7,
        "ALTER TABLE sessions ADD COLUMN remote_control_state TEXT;",
    ),
    # A conversation's resume identity is exclusive while its session can still be live, and
    # released once it cannot. Before this, the index held for the row's whole existence and
    # nothing deletes a session row -- so one resume bound a conversation to one session
    # forever, and after that session ended the tool could never resume it again. Removing
    # the bot's resume confirmation is what made a mis-tap enough to trigger it, which is how
    # it was found.
    #
    # `state <> 'ended'` rather than a list, because ENDED is exactly
    # `state_machine.TERMINAL_STATES` -- the states the transition matrix offers no way out
    # of. A row leaves the index when it reaches ENDED and the next resume may bind, while
    # two live panes on one conversation stay impossible, which is what the index was for.
    #
    # The ended row keeps its `resume_profile_id`/`resume_source_id`: history is what answers
    # *what was resumed*, and a partial index releases exclusivity without erasing it.
    (
        8,
        """
        DROP INDEX IF EXISTS sessions_resume_identity;
        CREATE UNIQUE INDEX sessions_resume_identity
        ON sessions(resume_profile_id, resume_source_id)
        WHERE resume_profile_id IS NOT NULL
          AND resume_source_id IS NOT NULL
          AND state <> 'ended';
        """,
    ),
    # Observations, never delivery state: the Telegram notifier's queue and rate windows stay
    # in memory by decision (DEC-026) — this table is the local feed's durable source. Its
    # *standing messages* were on that list and are not any more; migration 10 gives them a
    # table, for a reason DEC-026 did not weigh and this comment must not keep denying.
    # Append-only; INTEGER PRIMARY KEY is the read order, because
    # insertion order is the one clock every writer shares.
    #
    # **Invariant: rows are never deleted.** Without AUTOINCREMENT, sqlite reuses the max
    # rowid after a delete, and a reused id would silently misorder the newest-first read.
    # A future retention sweep must therefore not land against this schema — revisit this
    # migration (a table rebuild to AUTOINCREMENT) before any delete path ships. Stated
    # here rather than fixed with AUTOINCREMENT because v9 is already applied on a live
    # database, and editing an applied migration's SQL forks the schema history.
    (
        9,
        """
        CREATE TABLE agent_activity (
            activity_id INTEGER PRIMARY KEY,
            session_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            detail TEXT,
            confidence TEXT NOT NULL,
            observed_at TEXT NOT NULL
        );
        """,
    ),
    # Which message a session's notification *is*, so a restart amends the one in the chat
    # instead of sending a second beside it. Not the durable queue DEC-026 declined: nothing
    # here is drained, and a row is not news waiting to be delivered — it names a message the
    # owner is already looking at. The queue and the rate windows are still in memory.
    #
    # Keyed on (chat_id, session_id) because "one notification per session" is the invariant
    # being stored, and a primary key is the only place to state it that a second writer
    # cannot get between. Rows are deleted, unlike `agent_activity`: one goes when the owner
    # presses the message's button, and one goes when the session stops being notifiable —
    # which is what makes a finished session's alert leave the chat rather than sit there
    # offering to open something that has ended.
    #
    # `activities` is the rendered story as JSON, so an amendment after a restart still says
    # "finished, then asked a question" rather than only the newest line. Denormalised on
    # purpose: `agent_activity` is the feed's append-only record of what was *observed*, and
    # joining the two would make the message's text depend on a retention sweep that table's
    # own invariant contemplates.
    (
        10,
        """
        CREATE TABLE standing_notifications (
            chat_id INTEGER NOT NULL,
            session_id TEXT NOT NULL,
            message_id INTEGER NOT NULL,
            token TEXT NOT NULL,
            activities TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (chat_id, session_id)
        );
        """,
    ),
    (
        11,
        """
        ALTER TABLE agent_activity ADD COLUMN ask TEXT;
        """,
    ),
    # One standing trust question per session, so a restart does not ask it twice.
    #
    # **Keyed on the session alone, unlike `standing_notifications` above**, and the difference
    # is what the two messages are about. An activity notification is about a chat's view of a
    # session, so the same session can legitimately stand in more than one; the trust question
    # is about the *session*, which has exactly one answer whoever is looking. A second row
    # would be a second copy of a question that can only be answered once.
    #
    # `settled` rather than deleting the row: the amendment (DEC-034) edits the message in
    # place, so the row has to outlive the answer in order to name the message being amended.
    # A deleted row and an unsettled one are the same absence, and the pass would send again.
    (
        12,
        """
        CREATE TABLE trust_notifications (
            session_id TEXT PRIMARY KEY,
            chat_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            settled INTEGER NOT NULL DEFAULT 0
        );
        """,
    ),
    # The retired `claude-remote` profile becomes the `claude` it always was.
    #
    # The two ids named the same executable -- `claude` and `claude --remote-control
    # {managed_name}` -- so this renames a launch flag that had been modelled as a second
    # agent. Stage 4 makes the flag a property of the launch, which leaves every stored row
    # pointing at a profile id nothing curates any more: `closed_profiles()` would not return
    # it, so a surface rendering one of these rows has no label for it and `ProfileUsageReaders`
    # has no reader.
    #
    # **Both columns, and only those two.** `profile_id` is what the session was launched as;
    # `resume_profile_id` is what a *resumed* session's provider conversation belongs to, and a
    # rewrite of one is invisible to a reader of the other. Every other column is left exactly
    # as it stands -- `display_identity` included, deliberately: it carries the agent label the
    # session was created under, which is history and not this migration's to edit. A session
    # whose list row still reads `claude-remote` is telling the truth about what started it.
    #
    # The WHERE clauses are what keep it to those rows. An UPDATE without them would rewrite
    # every session's profile to `claude`, turning codex sessions into Claude ones, and the
    # profile columns alone cannot show that -- which is why the test compares every column of
    # every row before and after.
    #
    # **The first statement exists because the rename can violate a unique index**, and the
    # first form of this migration did. `sessions_resume_identity` is UNIQUE on
    # `(resume_profile_id, resume_source_id)` for every non-ended row. While both ids existed,
    # resuming one Claude conversation under each produced `('claude', X)` and
    # `('claude-remote', X)` -- two distinct keys, accepted by the index, and not serialised
    # against each other because `SessionService._resume_locked` locks per *(profile,
    # conversation)*. Renaming makes both `('claude', X)`: `IntegrityError`, the whole
    # migration rolled back, the schema left at 12. `open_database` migrates on every start,
    # so that host's service would fail to start and keep failing.
    #
    # The tie-break keeps both sessions. The row under the **retired** id gives up its resume
    # *binding* -- not its row, not its state -- so the id that still exists keeps the
    # conversation and nothing is deleted. It is also what the index has always meant (two
    # live panes on one conversation are impossible), applied to data the old model admitted
    # only because it counted the two ids as different agents.
    #
    # Scoped to non-ended rows on both sides, because ended rows are outside the partial index
    # and so cannot collide -- they keep the conversation they record having resumed.
    #
    # Safe to re-run, safe on a database that never held the retired id, and safe to arrive
    # late: every statement is a no-op once applied, and `open_database` takes its
    # pre-migration backup before any of it runs (`docs/database-recovery.md`).
    (
        13,
        """
        UPDATE sessions SET resume_profile_id = NULL, resume_source_id = NULL
        WHERE resume_profile_id = 'claude-remote'
          AND state <> 'ended'
          AND resume_source_id IN (
              SELECT resume_source_id FROM sessions
              WHERE resume_profile_id = 'claude' AND state <> 'ended'
          );
        UPDATE sessions SET profile_id = 'claude' WHERE profile_id = 'claude-remote';
        UPDATE sessions SET resume_profile_id = 'claude' WHERE resume_profile_id = 'claude-remote';
        """,
    ),
    (
        14,
        """
        DROP TABLE IF EXISTS callback_states;
        DROP TABLE IF EXISTS chat_views;
        DROP TABLE IF EXISTS standing_notifications;
        DROP TABLE IF EXISTS trust_notifications;
        DROP TABLE IF EXISTS handoff_intents;
        """,
    ),
    # A limit stop's window and reset instant, so the bot can retire its line when the limit
    # lifts and the service can resume the session after it. Provider figures -- a label and an
    # instant -- and never agent words, so DEC-013/037's retention question is not reopened.
    # Nullable and never backfilled: nothing measured the window of a stop recorded before this.
    (
        15,
        """
        ALTER TABLE agent_activity ADD COLUMN limit_window TEXT;
        ALTER TABLE agent_activity ADD COLUMN limit_resets_at TEXT;
        """,
    ),
    # What became of each limit stop (lifted, and from Stage 3 resumed or not), so the service
    # acts on a lift once and a restart does not act on it again. Keyed on the stop itself --
    # its session and the stamp `agent_activity` stored for it -- because a stop is one row
    # there and has no id of its own that survives the activity store's read. Holds no agent
    # words. The index makes "each running session's newest observation" a seek per session
    # rather than a scan of the whole append-only table every thirty seconds.
    (
        16,
        """
        CREATE TABLE limit_stop_outcomes (
            session_id TEXT NOT NULL,
            stopped_at TEXT NOT NULL,
            outcome TEXT NOT NULL,
            decided_at TEXT NOT NULL,
            PRIMARY KEY (session_id, stopped_at)
        );
        CREATE INDEX agent_activity_by_session ON agent_activity(session_id, activity_id);
        """,
    ),
    # Scheduled sessions: owner records about sessions to start, so they live in the domain
    # store and a change wakes the store watcher on both surfaces (DEC-090). `when` is kept as
    # local wall-clock fields (a one-shot's date and time, or weekdays and a time) and never as
    # an instant, so a DST change cannot move a schedule; `next_fire_at` is the one instant, in
    # fixed-width UTC text so `due` compares it as text. Additive: a build without this table
    # never reads it and still starts on a migrated store (`apply_migrations` skips what it has
    # already passed), but its `doctor` reports the store not ready at a version it does not
    # know, and `restore_database` will not restore backwards over the newer schema -- going
    # back to its pre-migration backup drops every schedule. The build that adds this
    # migration restores that one-behind backup by migrating it forward (BL-129), so the
    # schedules are lost there too but the store comes back; later builds refuse it as two
    # or more behind. The CHECK admits exactly the two
    # shapes `when` has, so no row can be one `_when` cannot read.
    (
        17,
        """
        CREATE TABLE schedules (
            schedule_id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            profile_id TEXT NOT NULL,
            prompt TEXT NOT NULL,
            once_at TEXT,
            repeat_days TEXT,
            repeat_time TEXT,
            paused INTEGER NOT NULL DEFAULT 0,
            next_fire_at TEXT,
            last_fire_at TEXT,
            last_session_id TEXT,
            created_at TEXT NOT NULL,
            CHECK (
                (once_at IS NOT NULL AND repeat_days IS NULL AND repeat_time IS NULL)
                OR (once_at IS NULL AND repeat_days IS NOT NULL AND repeat_days <> ''
                    AND repeat_time IS NOT NULL)
            )
        );
        CREATE INDEX schedules_due ON schedules(paused, next_fire_at);
        """,
    ),
    (
        18,
        # Workflow rollover (DEC-115). Its own tables, never fields on `sessions`: lineage is
        # derived from COMPLETED rows. The partial index is "at most one open rollover per
        # predecessor"; its literals are the domain's TERMINAL values, pinned by a test. The
        # CHECKs are the invariants a stop relies on -- a successor that is not the predecessor,
        # recorded from ADOPTING on -- and SQLite cannot add a CHECK later without a rebuild.
        """
        CREATE TABLE rollovers (
            rollover_id TEXT PRIMARY KEY,
            handoff_id TEXT UNIQUE,
            predecessor_session_id TEXT NOT NULL,
            successor_session_id TEXT,
            project_id TEXT NOT NULL,
            profile_id TEXT NOT NULL,
            reason TEXT NOT NULL,
            plan TEXT,
            state TEXT NOT NULL,
            failure_code TEXT,
            failure_detail TEXT,
            requested_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK (state IN ('requested', 'handoff_ready', 'successor_starting', 'adopting',
                'successor_accepted', 'predecessor_stopping', 'completed', 'failed',
                'stop_failed', 'cancelled')),
            CHECK (successor_session_id IS NULL
                OR successor_session_id <> predecessor_session_id),
            CHECK (successor_session_id IS NOT NULL OR state NOT IN ('adopting',
                'successor_accepted', 'predecessor_stopping', 'completed', 'stop_failed'))
        );
        CREATE UNIQUE INDEX rollovers_one_open ON rollovers(predecessor_session_id)
            WHERE state NOT IN ('completed', 'failed', 'stop_failed', 'cancelled');
        CREATE INDEX rollovers_successor ON rollovers(successor_session_id);
        CREATE TABLE rollover_events (
            event_id INTEGER PRIMARY KEY,
            rollover_id TEXT NOT NULL REFERENCES rollovers(rollover_id),
            from_state TEXT,
            to_state TEXT NOT NULL,
            failure_code TEXT,
            detail TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TRIGGER rollover_events_no_update BEFORE UPDATE ON rollover_events
        BEGIN
            SELECT RAISE(ABORT, 'rollover_events is append-only');
        END;
        CREATE TRIGGER rollover_events_no_delete BEFORE DELETE ON rollover_events
        BEGIN
            SELECT RAISE(ABORT, 'rollover_events is append-only');
        END;
        """,
    ),
    (
        19,
        # Session worktrees (BL-116). Their own tables, never fields on `sessions` (DEC-115's
        # reason: a session row is rebuilt by position). Keyed by path, because a resume and a
        # rollover successor are new sessions reusing one folder; `session_worktrees` binds
        # each of them to it. `copied` is JSON {relative path: sha256}. `removing_at` is the
        # cleanup pass's claim: set in one statement only while no live session is bound, and
        # a bind refuses a claimed folder, so a resume and a removal cannot both win.
        """
        CREATE TABLE worktrees (
            path TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            branch TEXT NOT NULL,
            base_branch TEXT,
            base_commit TEXT NOT NULL,
            copied TEXT NOT NULL,
            created_at TEXT NOT NULL,
            removing_at TEXT,
            removed_at TEXT
        );
        CREATE TABLE session_worktrees (
            session_id TEXT PRIMARY KEY REFERENCES sessions(session_id),
            worktree_path TEXT NOT NULL REFERENCES worktrees(path)
        );
        CREATE INDEX session_worktrees_by_path ON session_worktrees(worktree_path);
        """,
    ),
    (
        20,
        # What became of each session a restart interrupted (DEC-127). `resuming` is written
        # before the launch and replaced by `resumed:<id>` or `skipped:<reason>`; a decided row
        # is never acted on again, so a restart never resumes a session twice (DEC-114). Its
        # own table, never a field on `sessions` (DEC-115's reason: a row rebuilt by position).
        """
        CREATE TABLE interrupted_resumes (
            session_id TEXT PRIMARY KEY,
            outcome TEXT NOT NULL,
            decided_at TEXT NOT NULL
        );
        """,
    ),
    (
        21,
        # A session started in a folder outside its project (DEC-131): a rollover successor of
        # a session whose handoff writer reported another git top level. Its own table, never a
        # field on `sessions` (DEC-115's reason: a row rebuilt by position). Written before the
        # pane starts (DEC-004), and only for a folder the one acceptance rule passes. An older
        # build has no reader for the table, so after a rollback a folder-bound session would
        # start in its project folder. `restore_database` refuses to put an older backup over a
        # newer live store.
        """
        CREATE TABLE session_folders (
            session_id TEXT PRIMARY KEY REFERENCES sessions(session_id),
            folder TEXT NOT NULL
        );
        """,
    ),
    (
        22,
        # Additive snapshots: old session rows remain legacy/unknown, never backfilled.
        """
        CREATE TABLE session_permissions (
            session_id TEXT PRIMARY KEY REFERENCES sessions(session_id),
            preset TEXT NOT NULL CHECK (preset IN
                ('approve_for_me', 'ask', 'full_access', 'provider_default')),
            conversation_id TEXT
        );
        CREATE INDEX session_permissions_conversation ON session_permissions(conversation_id);
        CREATE TRIGGER session_permission_snapshot_immutable
        BEFORE UPDATE OF preset ON session_permissions
        BEGIN SELECT RAISE(ABORT, 'launch permission snapshot is immutable'); END;
        """,
    ),
    (
        23,
        # Freeze the envelope channel and destination independently of later root reports.
        # Legacy rows remain unset until the application can reconstruct one unique binding.
        """
        ALTER TABLE rollovers ADD COLUMN source_root TEXT;
        ALTER TABLE rollovers ADD COLUMN target_json TEXT;
        CREATE TRIGGER rollover_source_immutable
        BEFORE UPDATE OF source_root ON rollovers
        WHEN OLD.source_root IS NOT NULL AND NEW.source_root IS NOT OLD.source_root
        BEGIN SELECT RAISE(ABORT, 'rollover source is immutable'); END;
        CREATE TRIGGER rollover_target_immutable
        BEFORE UPDATE OF target_json ON rollovers
        WHEN OLD.target_json IS NOT NULL AND NEW.target_json IS NOT OLD.target_json
        BEGIN SELECT RAISE(ABORT, 'rollover target is immutable'); END;
        """,
    ),
    (
        24,
        # Preserve parent/history with foreign keys enabled. Old launches have no capability
        # row and stay v1; only launches advertising the complete v2 receiver get v2 requests.
        """
        CREATE TABLE rollovers_next (
            rollover_id TEXT PRIMARY KEY,
            handoff_id TEXT UNIQUE,
            predecessor_session_id TEXT NOT NULL,
            successor_session_id TEXT,
            project_id TEXT NOT NULL,
            profile_id TEXT NOT NULL,
            reason TEXT NOT NULL,
            plan TEXT,
            state TEXT NOT NULL,
            failure_code TEXT,
            failure_detail TEXT,
            requested_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            source_root TEXT,
            target_json TEXT,
            CHECK (state IN ('requested', 'handoff_ready', 'successor_starting', 'adopting',
                'successor_accepted', 'predecessor_stopping', 'completed', 'failed',
                'stop_failed', 'cancelled', 'workflow_finished')),
            CHECK (successor_session_id IS NULL
                OR successor_session_id <> predecessor_session_id),
            CHECK (successor_session_id IS NOT NULL OR state NOT IN ('adopting',
                'successor_accepted', 'predecessor_stopping', 'completed', 'stop_failed'))
        );
        CREATE TABLE rollover_events_next (
            event_id INTEGER PRIMARY KEY,
            rollover_id TEXT NOT NULL REFERENCES rollovers_next(rollover_id),
            from_state TEXT,
            to_state TEXT NOT NULL,
            failure_code TEXT,
            detail TEXT,
            created_at TEXT NOT NULL
        );
        INSERT INTO rollovers_next(rowid, rollover_id, handoff_id, predecessor_session_id,
            successor_session_id, project_id, profile_id, reason, plan, state, failure_code,
            failure_detail, requested_at, updated_at, source_root, target_json)
        SELECT rowid, * FROM rollovers;
        INSERT INTO rollover_events_next SELECT * FROM rollover_events;
        DROP TABLE rollover_events;
        DROP TABLE rollovers;
        ALTER TABLE rollovers_next RENAME TO rollovers;
        ALTER TABLE rollover_events_next RENAME TO rollover_events;
        CREATE UNIQUE INDEX rollovers_one_open ON rollovers(predecessor_session_id)
            WHERE state NOT IN ('completed', 'failed', 'stop_failed', 'cancelled',
                'workflow_finished');
        CREATE INDEX rollovers_successor ON rollovers(successor_session_id);
        CREATE TRIGGER rollover_events_no_update BEFORE UPDATE ON rollover_events
        BEGIN
            SELECT RAISE(ABORT, 'rollover_events is append-only');
        END;
        CREATE TRIGGER rollover_events_no_delete BEFORE DELETE ON rollover_events
        BEGIN
            SELECT RAISE(ABORT, 'rollover_events is append-only');
        END;
        CREATE TRIGGER rollover_source_immutable
        BEFORE UPDATE OF source_root ON rollovers
        WHEN OLD.source_root IS NOT NULL AND NEW.source_root IS NOT OLD.source_root
        BEGIN SELECT RAISE(ABORT, 'rollover source is immutable'); END;
        CREATE TRIGGER rollover_target_immutable
        BEFORE UPDATE OF target_json ON rollovers
        WHEN OLD.target_json IS NOT NULL AND NEW.target_json IS NOT OLD.target_json
        BEGIN SELECT RAISE(ABORT, 'rollover target is immutable'); END;

        CREATE TABLE session_handoff_capabilities (
            session_id TEXT PRIMARY KEY REFERENCES sessions(session_id),
            versions TEXT NOT NULL CHECK(versions IN ('1', '1,2'))
        );
        CREATE TRIGGER session_handoff_capabilities_immutable
        BEFORE UPDATE ON session_handoff_capabilities
        BEGIN SELECT RAISE(ABORT, 'launch handoff capabilities are immutable'); END;
        """,
    ),
    (
        25,
        """
        CREATE TABLE session_project_roots (
            session_id TEXT PRIMARY KEY REFERENCES sessions(session_id),
            project_root TEXT NOT NULL
        );
        CREATE TRIGGER session_project_roots_immutable
        BEFORE UPDATE ON session_project_roots
        BEGIN SELECT RAISE(ABORT, 'session project root is immutable'); END;
        """,
    ),
    (
        26,
        # What the service still owes a session on the shared daemon: the preset it asked for,
        # the one the daemon last confirmed, which daemon confirmed it, and a failure's reason.
        # Additive and never backfilled: a session with no row was launched with flags by an
        # older build, and nothing applies a preset to it.
        """
        CREATE TABLE session_permission_state (
            session_id TEXT PRIMARY KEY REFERENCES sessions(session_id),
            requested TEXT NOT NULL CHECK (requested IN
                ('approve_for_me', 'ask', 'full_access', 'provider_default')),
            applied TEXT CHECK (applied IS NULL OR applied IN
                ('approve_for_me', 'ask', 'full_access', 'provider_default')),
            daemon TEXT,
            failure TEXT,
            updated_at TEXT NOT NULL
        );
        """,
    ),
    (
        27,
        # What opened a rollover: a plan's handoff (`workflow`) or the owner's plan-less press
        # (`note`). Every row before this one is a workflow rollover, so the default backfills
        # it, and older code that never names the column keeps reading and writing (OD-6).
        """
        ALTER TABLE rollovers ADD COLUMN kind TEXT NOT NULL DEFAULT 'workflow'
            CHECK (kind IN ('workflow', 'note'));
        """,
    ),
    (
        28,
        """
        CREATE TABLE fresh_replacements (
            successor TEXT PRIMARY KEY REFERENCES sessions(session_id),
            source TEXT NOT NULL REFERENCES sessions(session_id),
            folder TEXT NOT NULL, permissions TEXT
        );
        """,
    ),
    (
        29,
        # Which program a `cursor-agent` session was verified to run (`domain/cli_generation.py`);
        # `cursor` is the older program, written before 0.89.0 and unverified since. Its own
        # table, never a field on `sessions` (DEC-115's reason: a row rebuilt by position).
        # Immutable, because a pane cannot change its program. Additive and never backfilled: a
        # session with no row is unverified until its live pane is read. An older build never
        # names the table and still reads every session.
        """
        CREATE TABLE session_cli_generations (
            session_id TEXT PRIMARY KEY REFERENCES sessions(session_id),
            generation TEXT NOT NULL CHECK (generation IN ('cursor', 'grok')),
            source TEXT NOT NULL CHECK (source IN ('launch', 'recovered'))
        );
        CREATE TRIGGER session_cli_generations_immutable
        BEFORE UPDATE ON session_cli_generations
        BEGIN SELECT RAISE(ABORT, 'a session cli generation is immutable'); END;
        """,
    ),
    (
        30,
        # Whether a thread-filed hook record's thread was the session's own (BL-169): 1 exact,
        # 0 filed by the folder-and-time fallback, NULL for an agent not filed by thread and for
        # every row written before 0.100.0 (no claim; counts as before). Nullable on purpose: an
        # older build inserts without naming the column and still works. Rolling back below
        # 0.100.0 drops the column and sets the version back (docs/database-recovery.md).
        """
        ALTER TABLE agent_activity ADD COLUMN exact INTEGER
            CHECK (exact IS NULL OR exact IN (0, 1));
        """,
    ),
    (
        31,
        # Whether the session's stored default model is decided: given, refused, or none owed
        # (absent or `own`). Every row that predates the column is marked decided, so an older
        # session does not start on a model chosen in Settings after it launched. A new row
        # defaults to 0 until the permission pass decides it. An older build ignores the column;
        # rolling back below 0.103.0 drops it.
        """
        ALTER TABLE session_permission_state ADD COLUMN model_decided INTEGER NOT NULL DEFAULT 0
            CHECK (model_decided IN (0, 1));
        UPDATE session_permission_state SET model_decided = 1;
        """,
    ),
    (
        32,
        # What of a session's own work still ran when a turn paused: three counts as JSON, NULL
        # for every other kind, for an agent that cannot count, and for every row written before
        # 7.2.0. An older build ignores the column and skips the `paused` rows themselves;
        # rolling back below 7.2.0 drops it (docs/database-recovery.md).
        "ALTER TABLE agent_activity ADD COLUMN background TEXT;",
    ),
)
"""Migration 14 takes the surface's bookkeeping out of the watched store.

**It drops those tables with whatever is in them**, so a store that still keeps rows there must
not reach it. Until 0.89.0 the rows were copied into `ui.sqlite3` first; the 0.80.0 floor removed
that copy, and `database.open_domain_database` refuses such a store instead. On every store this
version opens, the tables are either already gone or created empty by migrations 1-13 a moment
earlier.

`handoff_intents` is here as residue rather than as a move: no code reads it and the operator's
store holds no rows in it. Its history is worth stating precisely, because `MIGRATIONS` no longer
tells it: the table was created by a migration added in `7ad145aa`, and when the feature was
retired in `0d908d9c` that `CREATE TABLE` was **deleted from the already-numbered migration**
rather than dropped by a new one. So a reader bisecting schema history through this list will
not find where the table came from, while every store migrated before 2026-08-04 still has it.
That edit is the practice migration 9's comment forbids, and it is recorded here rather than
corrected because correcting it now would fork the history a second time. `DROP TABLE IF EXISTS`
is what makes migration 14 safe either way. It is not in `UI_TABLES` and is not recreated
anywhere.

`idempotency_claims` is deliberately absent. `session_store.py` writes it, and
`docs/architecture.md` guarantees duplicate-command protection is durable across processes; in
the UI store the bot's claims would sit in a file the console panes never open.

`IF EXISTS` because a database created after this lands never had them -- migrations are
contiguous and historical ones are not edited, so 1-13 still create these tables and this takes
them straight back out. Wasteful on a fresh file, and the only shape that keeps the history
honest.
"""

#: The tables a surface writes about itself, which no other process reads.
#:
#: They live in their own database because `StoreWatch` fingerprints a *file*, and a signal
#: that fires when the bot mints a keyboard cannot also mean "a session changed". One open
#: sessions page redrawing, minting and republishing its own change is what flood-banned the
#: bot for six hours on 2026-09-13.
#:
#: Every table the UI store holds, read by the wiring and migration checks.
UI_TABLES: tuple[str, ...] = (
    # The first four were in the domain store until 0.42.0; migration 14 drops them there.
    "callback_states",
    "chat_views",
    "standing_notifications",
    "trust_notifications",
    # The prompt relay's queue (DEC-099), UI migration 2: born here, never moved. The bot writes
    # it and its own service pass reads it; nothing else does.
    "queued_prompts",
    # The notifications that delete themselves, UI migration 3: born here, never moved. The two
    # notifiers that send them share the one store.
    "expiring_notices",
)
"""Two candidates were removed from this set during Stage 1, each for its own reason, and both
are recorded because the plan named six.

`idempotency_claims` stays in the **domain** store. It is written by `session_store.py`, not by
any surface, and `docs/architecture.md` states that duplicate-command protection "is durable
across processes, because every launch claims an idempotency key with a unique insert". Moving
it would put the bot's claims in a file the console panes do not open, silently breaking that
guarantee for every writer but one.

`handoff_intents` is deliberately NOT here. A sweep of all six candidates for live code
references found it alone at zero, with zero rows in the operator's store: the feature was
retired in `0d908d9c refactor: retire external local session handoff` and the table outlived
it. It is residue, not bookkeeping, so it is dropped by migration 14 rather than rehoused."""

#: The UI store's own migration list, versioned independently of `MIGRATIONS`.
#:
#: A shared counter would have the next domain migration claim to have run against a file it
#: never opened. The DDL is copied from the live store rather than retyped, so a moved row
#: lands in a column definition identical to the one it left.
UI_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        1,
        """
        CREATE TABLE callback_states (
            token TEXT PRIMARY KEY,
            action TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            owner_id INTEGER NOT NULL,
            chat_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            mutation INTEGER NOT NULL,
            claimed INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );
        CREATE INDEX callback_states_message ON callback_states(chat_id, message_id);
        CREATE TABLE chat_views (
            chat_id INTEGER PRIMARY KEY,
            message_id INTEGER NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE standing_notifications (
            chat_id INTEGER NOT NULL,
            session_id TEXT NOT NULL,
            message_id INTEGER NOT NULL,
            token TEXT NOT NULL,
            activities TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (chat_id, session_id)
        );
        CREATE TABLE trust_notifications (
            session_id TEXT PRIMARY KEY,
            chat_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            settled INTEGER NOT NULL DEFAULT 0
        );
        """,
    ),
    (
        2,
        # The prompt relay's queue (DEC-099): at most one waiting message per session, the
        # newest. Here and not in the domain store for DEC-090's reason -- it is the bot's own
        # bookkeeping, and a write to the watched file would redraw the bot on its own change.
        """
        CREATE TABLE queued_prompts (
            session_id TEXT PRIMARY KEY,
            text TEXT NOT NULL,
            queued_at TEXT NOT NULL,
            claimed_at TEXT
        );
        """,
    ),
    (
        3,
        # Notifications that remove themselves: an early limits reset and a failed rollover.
        # Their message ids outlive a restart here, so a restart cannot strand one in the chat.
        """
        CREATE TABLE expiring_notices (
            chat_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            subject TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            PRIMARY KEY (chat_id, message_id)
        );
        """,
    ),
    (
        4,
        """
        CREATE TABLE retired_messages (
            chat_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            kind TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            due REAL NOT NULL DEFAULT 0,
            PRIMARY KEY (chat_id, message_id)
        );
        CREATE TRIGGER retire_previous_menu AFTER UPDATE OF message_id ON chat_views
        WHEN OLD.message_id != NEW.message_id
        BEGIN
            INSERT OR IGNORE INTO retired_messages(chat_id, message_id, kind)
            VALUES (OLD.chat_id, OLD.message_id, 'menu');
        END;
        CREATE TRIGGER retire_previous_notice AFTER UPDATE OF message_id ON standing_notifications
        WHEN OLD.message_id != NEW.message_id
        BEGIN
            INSERT OR IGNORE INTO retired_messages(chat_id, message_id, kind)
            VALUES (OLD.chat_id, OLD.message_id, 'notice');
        END;
        """,
    ),
    (
        5,
        "CREATE TABLE navigation_carriers (chat_id INTEGER PRIMARY KEY, "
        "message_id INTEGER NOT NULL);",
    ),
    (
        6,
        """
        CREATE TABLE guided_entries (
            owner INTEGER NOT NULL, chat INTEGER NOT NULL, action TEXT NOT NULL,
            entity TEXT NOT NULL, input_id INTEGER NOT NULL, suspended INTEGER NOT NULL,
            schedule TEXT, PRIMARY KEY (owner,chat)
        );
    """,
    ),
)


def current_version(connection: sqlite3.Connection) -> int:
    """Return zero for an uninitialized database or its recorded schema version."""
    exists = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'"
    ).fetchone()
    if not exists:
        return 0
    row = connection.execute("SELECT version FROM schema_version").fetchone()
    # The table is committed before its one row, so a setup stopped between them has none.
    return 0 if row is None else int(row[0])


def apply_migrations(
    connection: sqlite3.Connection, migrations: Iterable[tuple[int, str]] = MIGRATIONS
) -> None:
    """Apply each next migration atomically and record only monotonic versions.

    A store at version 0 is set up in one transaction, not one per migration: a setup that stops
    partway leaves version 0, never a version an old release would have left
    (`database.FIRST_SPLIT_VERSION`).
    """
    connection.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
    if connection.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 0:
        connection.execute("INSERT INTO schema_version(version) VALUES (0)")
    connection.commit()
    version = current_version(connection)
    first_setup = version == 0
    try:
        for target, sql in migrations:
            if target <= version:
                continue
            if target != version + 1:
                raise ValueError("migrations must be contiguous and monotonic")
            if not connection.in_transaction:
                connection.execute("BEGIN")
            for statement in _statements(sql):
                connection.execute(statement)
            connection.execute("UPDATE schema_version SET version = ?", (target,))
            if not first_setup:
                connection.commit()
            version = target
        connection.commit()
    except Exception:
        connection.rollback()
        raise


def _statements(sql: str) -> Iterator[str]:
    """Split a migration into whole statements. A bare split on `;` would cut a trigger body
    (`BEGIN ...; END`) in two, so pieces are joined until SQLite calls the text complete."""
    pending = ""
    for piece in sql.split(";"):
        pending += piece + ";"
        if sqlite3.complete_statement(pending):
            if pending.strip(" \t\n;"):
                yield pending.strip()
            pending = ""
    if pending.strip(" \t\n;"):
        raise ValueError("a migration ends inside an incomplete statement")
