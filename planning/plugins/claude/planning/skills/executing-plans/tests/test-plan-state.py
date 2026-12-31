#!/usr/bin/env python3
"""Protocol corpus and subprocess acceptance. Run bare for all implemented groups."""
import argparse
import itertools
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
import unittest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / 'scripts' / 'plan-state.py'
GROUPS = ('contract', 'storage', 'finish', 'rounds', 'dispositions', 'strategy')


class Contract(unittest.TestCase):
    def test_contract_names_every_operation(self):
        contract = (HERE.parent / 'references/execution-state-contract.md').read_text()
        for operation in ('init', 'show', 'transition', 'begin-round', 'record-verification',
                          'complete-round', 'authorize', 'set-blocker', 'strategy-review',
                          'migrate', 'finish'):
            self.assertIn(operation, contract)


HID = 'h-' + '0123456789abcdef0123'


def handoff_id_cases(Case):
    class HandoffId(Case):
        """A measured handoff records the id handoff-envelope.py minted; a supervisor
        reads it from the snapshot, so a malformed one, or one on any other blocker, is
        refused, and a handoff without one stays valid."""

        def handoff(self, status='ok', **extra):
            return self.call('set-blocker', {'disposition': 'handoff', 'prevented_operation': 'next stage',
                'evidence': 'context-usage.py verdict', 'dependency': 'fresh session',
                'remaining_work': [], 'reason': 'rule context: 60% > 50%', **extra}, status=status)

        def test_handoff_state_carries_handoff_id(self):
            self.init(); self.gate(); self.handoff(handoff_id=HID)
            shown = self.state()
            self.assertEqual((shown['phase'], shown['blocker']['handoff_id']), ('handoff', HID))

        def test_handoff_id_is_refused_malformed_or_off_handoff(self):
            self.init(); self.gate()
            self.handoff(handoff_id='h-123', status='state_error')
            self.call('set-blocker', {'disposition': 'waiting_external', 'prevented_operation': 'live claim',
                'dependency': 'fixture service', 'evidence': 'original missing fixture',
                'remaining_work': [], 'handoff_id': HID}, status='state_error')

        def test_handoff_without_id_stays_valid(self):
            self.init(); self.gate(); self.handoff()
            self.assertNotIn('handoff_id', self.state()['blocker'])

        def test_contract_names_the_field(self):
            contract = (HERE.parent / 'references/execution-state-contract.md').read_text()
            self.assertIn('handoff_id', contract)
    return HandoffId


PROGRESS = HERE.parent / 'scripts' / 'plan-progress.py'
STAGE_PLAN = ('# Plan: fixture\n\n## Stage 1: first\n\n'
              + ''.join(f'### Task 1.{n}: step {n}\n- **Status:** [x]\n\n' for n in range(1, 5))
              + '## Stage 2: second\n\n### Task 2.1: next step\n- **Status:** [ ]\n')

CLOSED = '\n**Completed:** 2026-12-01 — commits: abc1234\n'    # what `finish` asks of a plan




def stage_open_cases(Case):
    class StageOpen(Case):
        """A stage opens with a transition naming no task. The bar must then
        show the stage alone, not the last stage's task."""

        def test_stage_open_clears_previous_task(self):
            plan = self.repo/'fixture-plan.md'
            plan.write_text(STAGE_PLAN)
            self.call('init', {'plan': str(plan), 'scope': 'fixture',
                               'source': 'owner: execute the fixture plan'})
            self.call('transition', {'phase': 'task', 'stage': 1, 'task': '1.4',
                                     'task_desc': 'step 4'})
            self.call('transition', {'phase': 'task', 'stage': 2})
            shown = self.state()
            self.assertEqual((shown['task'], shown['task_desc']), ('', ''))
            # A desc unlike the plan's title for 2.1, so the bar can tell a stale state
            # task from the plan's next open task, which it names once the state has none.
            self.call('transition', {'phase': 'task', 'stage': 2, 'task': '2.1',
                                     'task_desc': 'stale words'})
            self.assertEqual(self.state()['task'], '2.1')
            self.call('transition', {'phase': 'task', 'stage': 2})
            env = {**os.environ, 'STAGED_PLANNING_CONFIG': str(self.repo/'no-config.yaml')}
            # Its own stdin: the renderer reads stdin to EOF, and an inherited one (a
            # harness's open socket) never ends, so the call would wait out its timeout.
            out = subprocess.run([sys.executable, str(PROGRESS)], cwd=self.repo, env=env,
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                 timeout=20).stdout
            self.assertIn('S2/2', out)
            self.assertNotIn('T1.4', out)
            self.assertNotIn('stale words', out)
            self.assertIn('T2.1 \x1b[0mnext step', out)

        def test_gate_transition_keeps_the_task(self):
            # The status-lag marker reads the task at the gate, where unticked markers matter.
            self.init()
            self.call('transition', {'phase': 'task', 'stage': 1, 'task': '1.4',
                                     'task_desc': 'step 4'})
            self.call('transition', {'phase': 'gate', 'stage': 1})
            shown = self.state()
            self.assertEqual((shown['task'], shown['task_desc']), ('1.4', 'step 4'))
    return StageOpen


FINISHED_PLAN = ('# Project Plan: Fixture\n\n## Stage 1: Work\n\n'
                 '### Task 1.1: Repair\n- **Status:** [x]\n')


GATE = '\n### Stage 1 Gate\n\n- [x] `true`\n- [{}] `the board answers`\n\n---\n\n'


def closing_line_cases(Case):
    class ClosingLine(Case):
        """`finish` ends a run only when its plan says that the work is over."""
        DONE, DROPPED = '**Completed:** 2026-12-01 — commits: abc1234\n', '**Abandoned:** 2026-12-01 — superseded\n'
        OPEN = FINISHED_PLAN + GATE.format('x')
        PLANS = {'completed': [OPEN + DONE, FINISHED_PLAN + GATE.format('~') + DONE + '**Blocked-accepted:** 2026-12-01 — no board\n'],
                 'abandoned': [OPEN + DROPPED, FINISHED_PLAN + GATE.format('~') + DROPPED],
                 'completed over an unaccepted [~]': [FINISHED_PLAN + GATE.format('~') + DONE],
                 'no closing line': [OPEN, FINISHED_PLAN + GATE.format('~'), OPEN + '```\n' + DONE + '```\n',
                                     OPEN + '  ' + DONE, OPEN + '**Completed:**\n\nThe next paragraph.\n', ''],
                 'gone': [None], 'there, not readable': ['a folder', 'a pipe', 'too large']}
        SAYS = {'completed over an unaccepted [~]': ('line 11: - [~] `the board answers`', '**Blocked-accepted:** '),
                'no closing line': ('**Completed:** ', '**Abandoned:** ', 'close-out.md step 5'),
                'there, not readable': ('cannot be read',)}

        def lay(self, plan, text):
            """The plan file as `text` has it, or in the state that `text` names."""
            if text is None:
                return
            if text == 'a folder':
                plan.mkdir()
            elif text == 'a pipe':
                os.mkfifo(plan)
            else:
                plan.write_text('x' * ((1 << 20) + 1) if text == 'too large' else text)

        def test_every_case_ends_the_run_or_is_refused_by_the_rule(self):
            ran = 0
            for (kind, texts), phase in itertools.product(self.PLANS.items(), ('closeout', 'task', 'gate')):
                for n, text in enumerate(texts):
                    with self.subTest(plan=kind, form=n, phase=phase):
                        Case.setUp(self)
                        plan = self.repo/'fixture-plan.md'
                        self.init()
                        self.call('transition', {'phase': phase})
                        self.lay(plan, text)
                        before = self.state()
                        got = self.call('finish', {'evidence': 'done'}, status='conflict' if kind in self.SAYS else 'ok')
                        ran += 1
                        if kind in self.SAYS:
                            for words in (*self.SAYS[kind], str(plan)):
                                self.assertIn(words, got['message'])
                            self.assertEqual(self.state(), before, 'a refusal changes nothing')
                        else:
                            self.assertEqual(self.state()['disposition'], 'complete')
                            self.assertEqual('closing line was not checked' in got.get('note', ''), kind == 'gone', got)
            self.assertEqual(ran, 3 * 15)

        def test_person_check(self):
            """A check that waits for a person is still one that did not run: it takes the owner's word."""
            for note, box in itertools.product(('looks *(person-check: the owner looks)*', 'looks *(person-check: )*',
                                                '`(person-check: the owner looks)` looks', 'looks'), ('x', ' ', '~')):
                with self.subTest(note=note, box=box):
                    Case.setUp(self)
                    plan = self.repo/'fixture-plan.md'
                    text = FINISHED_PLAN + GATE.format('x').replace('- [x] `the board answers`', f'- [{box}] {note}') + self.DONE
                    plan.write_text(text)
                    self.init()
                    got = self.call('finish', {'evidence': 'done'}, status='conflict' if box == '~' else 'ok')
                    if box == '~':
                        self.assertIn('**Blocked-accepted:**', got['message'])
                        plan.write_text(text + '**Blocked-accepted:** 2026-12-01 — the owner looks next week\n')
                        self.call('finish', {'evidence': 'done'})

        def test_the_line_the_refusal_prints_is_one_that_ends_the_run(self):
            """What it says to write, written where it says, is enough: for each of the three lines."""
            for text, mark in ((self.OPEN, '**Completed:**'), (self.OPEN, '**Abandoned:**'),
                               (FINISHED_PLAN + GATE.format('~') + self.DONE, '**Blocked-accepted:**')):
                with self.subTest(mark=mark):
                    Case.setUp(self)
                    plan = self.repo/'fixture-plan.md'
                    plan.write_text(text)
                    self.init()
                    said = self.call('finish', {'evidence': 'done'}, status='conflict')['message']
                    line = next(l for l in said.splitlines() if l.startswith(mark))
                    plan.write_text(text + line + '\n')
                    self.call('finish', {'evidence': 'done'})

        def test_a_line_that_does_not_count_is_named_with_its_reason(self):
            for wrong, why in (('```\n' + self.DONE + '```\n', 'code block'), ('<!--\n' + self.DONE + '-->\n', 'comment'),
                               ('   ' + self.DONE, 'first character'), ('**Completed:**\n', 'nothing stands'),
                               ('**Completed (2026-12-01):** all of it\n', 'not written')):
                with self.subTest(why=why):
                    Case.setUp(self)
                    text = self.OPEN + wrong
                    (self.repo/'fixture-plan.md').write_text(text)
                    self.init()
                    said = self.call('finish', {'evidence': 'done'}, status='conflict')['message']
                    at = next(n for n, l in enumerate(text.splitlines(), 1) if 'Completed' in l)
                    self.assertIn(why, next(l for l in said.splitlines() if l.startswith(f'  line {at} ')))

        def test_a_finished_run_stands_when_its_line_is_taken_out_later(self):
            plan = self.repo/'fixture-plan.md'
            plan.write_text(self.OPEN + self.DONE)
            self.init()
            receipt = self.call('finish', {'evidence': 'done'}, op_id='last')
            plan.write_text(self.OPEN)
            self.assertEqual(self.call('finish', {'evidence': 'done'}, expected=1, op_id='last'), receipt)
    return ClosingLine


def finished_run_cases(Case):
    class FinishedRun(Case):
        """A finished run blocks nothing: `init` archives it and starts the next run, on
        its branch or another, and a reader on another branch sees no run. An unfinished
        run still refuses `init`, naming its plan and branch."""

        def finished(self):
            (self.repo/'fixture-plan.md').write_text(FINISHED_PLAN + CLOSED)
            self.init()
            old = self.state()['run_id']
            self.call('finish', {'evidence': 'fixture close-out complete'})
            return old

        def pointer(self):
            runs = list((self.repo/'.git/plan-state-runs').glob('*.json'))
            self.assertEqual(len(runs), 1)
            return json.loads(runs[0].read_text())

        def archived(self, run_id):
            path = self.repo/'.claude/plan-state-archive'/(run_id+'.json')
            self.assertTrue(path.is_file(), path)
            return json.loads(path.read_text())

        def readers(self):
            env = {**os.environ, 'STAGED_PLANNING_CONFIG': str(self.repo/'no-config.yaml')}
            out = []
            for args in (('--json',), ()):
                out.append(subprocess.run([sys.executable, str(PROGRESS), *args], cwd=self.repo,
                    env=env, input=json.dumps({'cwd': str(self.repo)}), capture_output=True,
                    text=True, timeout=20))
            classify = SCRIPT.parents[3]/'hooks'/'plan_continue_classify.py'
            out.append(subprocess.run([sys.executable, str(classify), '--inputs'], cwd=self.repo,
                input=json.dumps({'cwd': str(self.repo)}), capture_output=True, text=True,
                timeout=20))
            return out

        def test_init_after_finish_archives_on_the_same_branch(self):
            old = self.finished()
            self.rev = 0
            new = self.init()
            self.assertNotEqual(new['run_id'], old)
            self.assertEqual(self.archived(old)['disposition'], 'complete')
            shown = self.state()
            self.assertEqual((shown['run_id'], shown['revision'], shown['disposition']),
                             (new['run_id'], 1, 'working'))
            self.assertEqual(self.pointer()['run_id'], new['run_id'])

        def test_init_after_finish_archives_on_another_branch(self):
            old = self.finished()
            self.git('switch', '-qc', 'next-plan')
            self.call('show', status='no_active_plan')
            self.rev = 0
            new = self.init()
            self.assertNotEqual(self.archived(old)['owner']['branch'], 'next-plan')
            shown = self.state()
            self.assertEqual((shown['run_id'], shown['owner']['branch']), (new['run_id'], 'next-plan'))
            self.assertEqual(self.pointer()['owner']['branch'], 'next-plan')

        def test_init_retry_after_an_interrupted_archive(self):
            # Archived and the old pointer removed, but the new snapshot never written.
            old = self.finished()
            self.git('switch', '-qc', 'next-plan')
            for p in (self.repo/'.git/plan-state-runs').glob('*.json'):
                p.unlink()
            self.call('show', status='no_active_plan')
            self.rev = 0
            new = self.init()
            self.assertEqual(self.archived(old)['run_id'], old)
            self.assertEqual(self.pointer()['run_id'], new['run_id'])

        def test_init_over_an_unfinished_run_conflicts_naming_plan_and_branch(self):
            self.init()
            branch = self.git('symbolic-ref', '--short', 'HEAD')
            snapshot = (self.repo/'.claude/plan-progress.json').read_bytes()
            for expected in (0, self.rev):
                refused = self.call('init', {'plan': 'second-plan.md', 'scope': 'fixture',
                                    'source': 'owner'}, expected=expected, status='conflict')
                self.assertIn('fixture-plan.md', refused['message'])
                self.assertIn(branch, refused['message'])
            self.git('switch', '-qc', 'other')
            self.call('show', status='conflict')
            refused = self.call('init', {'plan': 'second-plan.md', 'scope': 'fixture',
                                'source': 'owner'}, expected=0, status='conflict')
            self.assertIn('fixture-plan.md', refused['message'])
            self.assertIn(branch, refused['message'])
            self.assertEqual((self.repo/'.claude/plan-progress.json').read_bytes(), snapshot)
            self.assertFalse((self.repo/'.claude/plan-state-archive').exists())

        def test_reader_on_another_branch_than_a_finished_run_shows_no_run(self):
            self.finished()
            self.git('switch', '-qc', 'next-plan')
            progress_json, progress_line, classify = self.readers()
            for result in (progress_json, progress_line, classify):
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn('state_error', result.stdout + result.stderr)
            self.assertNotIn('state_status', json.loads(progress_json.stdout))
            self.assertFalse(any(g.get('role') == 'pinned'
                                 for g in json.loads(progress_json.stdout)['groups']))
            # The hooks see it as the finished run it is, so they stand aside as they do
            # on its own branch; only the display shows no run.
            self.assertEqual(json.loads(classify.stdout)['state']['disposition'], 'complete')

        def test_hooks_stand_aside_for_a_finished_run_on_another_branch_or_detached(self):
            self.finished()
            for move in (('switch', '-qc', 'next-plan'), ('checkout', '-q', '--detach')):
                self.git(*move)
                self.call('show', status='no_active_plan')
                classify = self.readers()[2]
                self.assertEqual(json.loads(classify.stdout)['state']['disposition'], 'complete')

        def test_replayed_init_after_finish_returns_its_original_receipt(self):
            (self.repo/'fixture-plan.md').write_text(FINISHED_PLAN + CLOSED)
            data = {'plan': 'fixture-plan.md', 'scope': 'fixture', 'source': 'owner: execute'}
            first = self.call('init', data, op_id='first-init')
            self.call('finish', {'evidence': 'fixture close-out complete'})
            replay = self.call('init', data, expected=0, op_id='first-init')
            self.assertEqual(replay, first)
            self.assertEqual(self.state()['disposition'], 'complete')
            self.assertFalse((self.repo/'.claude/plan-state-archive').exists())
            self.call('init', {**data, 'plan': 'other'}, expected=0, op_id='first-init',
                      status='conflict')

        def test_contract_names_the_archive(self):
            contract = (HERE.parent/'references/execution-state-contract.md').read_text()
            self.assertIn('.claude/plan-state-archive/', contract)
    return FinishedRun


NO_DOCUMENT = ('show', 'release')
TAKES_DOCUMENT = ('init', 'transition', 'begin-round', 'record-verification', 'complete-round',
                  'authorize', 'set-blocker', 'strategy-review', 'migrate', 'finish', 'recover',
                  'resolve-recovery')


def stdin_cases(Case):
    class Stdin(Case):
        """Only an operation with a document waits on stdin: a caller whose stdin is an open
        socket must not hang `show`. Every other operation still reads what it is sent, so a
        missing document is refused by the same checks as an empty one."""

        def git(self, *args):
            # The fixture repo Case.setUp creates: no template, so no hooks of this machine's.
            return super().git(*(('init', '-q', '--template=') if args == ('init', '-q') else args))

        def command(self, operation):
            self.seq += 1
            return [sys.executable, str(SCRIPT), operation, '--repo', str(self.repo),
                    '--expected-revision', str(self.rev), '--operation-id', 'stdin-'+str(self.seq)]

        def open_silent(self, operation):
            """Start the operation on a pipe whose write end stays open and unwritten."""
            read_end, write_end = os.pipe()
            self.open_ends.add(write_end)
            p = subprocess.Popen(self.command(operation), stdin=read_end, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
            os.close(read_end)
            self.addCleanup(p.stdout.close)
            self.addCleanup(p.stderr.close)
            # Cleanups run last first: kill the child, then reap it.
            self.addCleanup(p.wait)
            self.addCleanup(p.kill)
            return p, write_end

        def setUp(self):
            super().setUp()
            self.open_ends = set()
            self.addCleanup(lambda: [os.close(end) for end in self.open_ends])

        def silent(self, operation):
            p, _ = self.open_silent(operation)
            try:
                out, _ = p.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                self.fail(operation+' did not return within 2 s with stdin an open silent pipe')
            return p.returncode, json.loads(out)

        def sent(self, operation, data):
            p = subprocess.run(self.command(operation), input=data, capture_output=True,
                               text=True, timeout=10)
            self.assertNotIn('Traceback', p.stderr)
            return p.returncode, json.loads(p.stdout)

        def snapshot(self):
            return (self.repo/'.claude/plan-progress.json').read_bytes()

        def test_the_two_lists_are_every_operation(self):
            usage = subprocess.run([sys.executable, str(SCRIPT), '--help'], capture_output=True,
                                   text=True, check=True).stdout
            self.assertEqual(set(re.search(r'{([^}]+)}', usage).group(1).split(',')),
                             set(NO_DOCUMENT) | set(TAKES_DOCUMENT))

        def test_no_document_operation_returns_on_a_silent_pipe(self):
            for operation in NO_DOCUMENT:
                with self.subTest(operation=operation):
                    code, value = self.silent(operation)
                    self.assertEqual((code, value['status']), (0, 'no_active_plan'))
            self.init()
            code, value = self.silent('show')
            self.assertEqual((code, value['status'], value['state']['revision']), (0, 'ok', 1))
            code, value = self.silent('release')    # a run at work: refused, and it returns
            self.assertEqual((code, value['status']), (4, 'conflict'))

        def test_document_operation_reads_what_it_is_sent(self):
            # Unparseable input is refused before any operation runs, so only a read reports it.
            self.init(); before = self.snapshot()
            for operation in TAKES_DOCUMENT:
                with self.subTest(operation=operation):
                    self.assertEqual(self.sent(operation, '{not json'),
                                     (3, {'status': 'state_error', 'message': 'invalid JSON payload; in your text write a double quote '
                                          'as \\" and a backslash as \\\\, and in an echo \'...\' call an apostrophe as \\u0027'}))
            self.assertEqual(self.snapshot(), before)

        def test_document_operation_without_one_is_refused(self):
            self.init(); self.gate(); before = self.snapshot()
            for operation in TAKES_DOCUMENT:
                with self.subTest(operation=operation):
                    code, value = self.sent(operation, '')
                    self.assertIn(value['status'], ('state_error', 'conflict'), value)
                    self.assertIn(operation, value['message'], value)
                    self.assertNotEqual(code, 0)
            self.assertEqual(self.snapshot(), before)

        def test_closed_or_blank_stdin_is_refused_naming_the_operation(self):
            self.init(); self.gate(); before = self.snapshot()
            for operation in TAKES_DOCUMENT:
                with self.subTest(operation=operation):
                    p = subprocess.run(self.command(operation), stdin=None, capture_output=True, text=True,
                                       timeout=10, preexec_fn=lambda: os.close(0))
                    self.assertNotIn('Traceback', p.stderr)
                    value = json.loads(p.stdout)
                    self.assertIn(operation, value['message'], value)
                    self.assertNotEqual(p.returncode, 0)
                    code, value = self.sent(operation, ' \n')
                    self.assertIn(operation, value['message'], value)
                    self.assertNotEqual(code, 0)
            self.assertEqual(self.snapshot(), before)

        def test_a_call_refused_whatever_its_document_does_not_wait_for_one(self):
            self.init()
            read_end, write_end = os.pipe()
            self.open_ends.add(write_end)
            p = subprocess.Popen([sys.executable, str(SCRIPT), 'transition', '--repo', str(self.repo)],
                                 stdin=read_end, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            os.close(read_end)
            out, _ = p.communicate(timeout=5)
            self.assertEqual(json.loads(out)['status'], 'state_error')
            self.git('checkout', '-q', '--detach')
            code, value = self.silent('transition')
            self.assertEqual(value['status'], 'state_error', value)
            self.assertIn('detached', value['message'])

        def test_stdin_that_cannot_be_read_is_refused_naming_the_operation(self):
            self.init(); self.gate(); before = self.snapshot()
            read_end, write_end = os.pipe()
            os.set_blocking(read_end, False)
            self.open_ends.add(write_end)
            for name, stdin in (('write-only', subprocess.DEVNULL), ('non-blocking', read_end)):
                for operation in TAKES_DOCUMENT:
                    with self.subTest(shape=name, operation=operation):
                        if name == 'write-only':
                            write_only = os.open(os.devnull, os.O_WRONLY)
                            self.addCleanup(os.close, write_only)
                            stdin = write_only
                        p = subprocess.run(self.command(operation), stdin=stdin, capture_output=True,
                                           text=True, timeout=10)
                        self.assertNotIn('Traceback', p.stderr)
                        self.assertIn(operation, json.loads(p.stdout)['message'])
                        self.assertNotEqual(p.returncode, 0)
            os.close(read_end)
            self.assertEqual(self.snapshot(), before)

        def test_corrupt_state_is_refused_before_stdin_is_read(self):
            self.init()
            for damaged in ('{corrupt', '[]', '42', '"x"', '{}', '{"plan":"x"}'):
                with self.subTest(snapshot=damaged):
                    (self.repo/'.claude/plan-progress.json').write_text(damaged)
                    code, value = self.silent('transition')
                    self.assertEqual(value['status'], 'state_error', value)
                    self.assertNotEqual(code, 0)

        def test_strategy_review_waits_for_its_document(self):
            # An empty payload is its read-only re-entry, so it must wait to see the payload.
            self.init(); before = self.snapshot()
            p, write_end = self.open_silent('strategy-review')
            time.sleep(0.5)
            self.assertIsNone(p.poll(), 'strategy-review returned before its document arrived')
            os.write(write_end, b'{}')
            os.close(write_end); self.open_ends.discard(write_end)
            out, _ = p.communicate(timeout=10)
            self.assertEqual((p.returncode, json.loads(out)['status']), (4, 'conflict'))
            self.assertEqual(self.snapshot(), before)
    return Stdin


DOCUMENT_OPS = ('init', 'transition', 'begin-round', 'record-verification', 'complete-round',
                'authorize', 'set-blocker', 'strategy-review', 'migrate', 'finish', 'recover',
                'resolve-recovery')


def help_cases(Case):
    class Help(Case):
        """An executor learns a call from the script it called: `<op> --help` prints the
        payload's fields and a call that works, and a refusal names what to change."""

        def help(self, *args):
            p = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True,
                               text=True, timeout=10, stdin=subprocess.DEVNULL)
            self.assertEqual(p.returncode, 0, p.stderr)
            return p.stdout

        def example(self, op):
            line = [l for l in self.help(op, '--help').splitlines() if l.startswith('example: ')]
            self.assertEqual(len(line), 1, op)
            m = re.match(r"example: echo '(.*)' \| python3 \S+plan-state\.py " + re.escape(op)
                         + r" --repo <repo> --expected-revision (\d+) --operation-id <id>$", line[0])
            self.assertIsNotNone(m, line[0])
            # The line is copied into a shell: it must split, and echo must get the JSON whole.
            words = shlex.split(line[0][len('example: '):])
            self.assertEqual(words[:2], ['echo', m.group(1)], line[0])
            return json.loads(m.group(1))

        def run_example(self, op, expected=None):
            self.seq += 1
            p = subprocess.run([sys.executable, str(SCRIPT), op, '--repo', str(self.repo),
                                '--expected-revision', str(self.rev if expected is None else expected),
                                '--operation-id', 'ex-'+str(self.seq)],
                               input=re.sub(r'<([^<>]*)>', r'\1', json.dumps(self.example(op))), capture_output=True,
                               text=True, timeout=10)
            self.assertNotIn('Traceback', p.stderr)
            value = json.loads(p.stdout)
            if value['status'] == 'ok':
                self.rev = value['revision']
            return value

        def test_each_help_names_its_required_fields(self):
            """each operation's --help names its required fields and one complete call"""
            sys.path.insert(0, str(SCRIPT.parent))
            from plan_state import PAYLOAD_FIELDS
            self.assertEqual(set(PAYLOAD_FIELDS), set(DOCUMENT_OPS) | set(NO_DOCUMENT))
            listing = self.help('--help')
            for op in DOCUMENT_OPS:
                with self.subTest(op=op):
                    required, optional = PAYLOAD_FIELDS[op]
                    out = self.help(op, '--help')
                    req = [l for l in out.splitlines() if l.startswith('required fields:')]
                    opt = [l for l in out.splitlines() if l.startswith('optional fields:')]
                    self.assertEqual(len(req), 1, out)
                    self.assertEqual([f.strip() for f in req[0].split(':', 1)[1].split(',') if f.strip()]
                                     if required else [], list(required))
                    for f in optional:
                        self.assertIn(f, opt[0])
                    self.assertIn('example: ', out)
                    self.assertIn(op, listing)
                    for f in required:
                        self.assertIn(f, listing)

        def test_each_example_is_accepted(self):
            """each example is accepted for its payload, run at the point it belongs"""
            # The payload is what is checked. The printed --expected-revision is a placeholder
            # (it is the last receipt's in a real run), so each call uses this run's revision.
            # recover and resolve-recovery cannot be accepted in a scratch run (their evidence
            # names real files and an owner review): they are checked to pass the field check.
            self.assertEqual(self.run_example('init', 0)['status'], 'ok')
            self.assertEqual(self.run_example('transition')['status'], 'ok')
            self.call('transition', {'phase': 'gate', 'gate': {'id': 'stage-1',
                      'repair_revision': 'commit', 'checks': ['check']}})
            self.assertEqual(self.run_example('authorize')['status'], 'ok')
            for op in ('begin-round', 'record-verification', 'complete-round', 'strategy-review'):
                with self.subTest(op=op):
                    self.assertEqual(self.run_example(op)['status'], 'ok')
            value = self.run_example('resolve-recovery')
            self.assertNotIn('payload fields', value.get('message', ''))
            self.assertEqual(self.run_example('set-blocker')['status'], 'ok')
            self.assertEqual(self.run_example('finish')['status'], 'ok', 'finish after a blocker')

        def test_each_example_is_accepted_finish_and_recovery(self):
            """each example is accepted for its payload: finish, migrate and recover"""
            self.init()
            self.assertEqual(self.run_example('finish')['status'], 'ok')
            other = Path(self.temp.name)/'legacy'
            other.mkdir()
            subprocess.run(['git', 'init', '-q', str(other)], check=True)
            # The same .gitignore setUp writes, so a template pre-commit hook has nothing to add.
            (other/'.gitignore').write_text((self.repo/'.gitignore').read_text())
            subprocess.run(['git', '-C', str(other), 'add', '.gitignore'], check=True)
            subprocess.run(['git', '-C', str(other), '-c', 'user.name=F', '-c',
                            'user.email=f@example.invalid', 'commit', '-qm', 'f'], check=True)
            (other/'.claude').mkdir()
            (other/'.claude/plan-progress.json').write_text(json.dumps({'plan': 'p.md', 'phase': 'task'}))
            self.repo, self.rev = other, 0
            self.assertEqual(self.run_example('migrate', 0)['status'], 'ok')
            (other/'.claude/plan-progress.json').unlink()
            value = self.run_example('recover', 0)
            self.assertNotEqual(value['status'], 'ok')
            self.assertNotIn('payload fields', value['message'])

        def test_help_reads_the_operation_not_an_option_value(self):
            """--help prints the positional operation's fields, not an option value's"""
            out = self.help('--operation-id', 'finish', 'set-blocker', '--help')
            self.assertIn('required fields: disposition', out)

        def test_stale_refusal_names_the_current_revision(self):
            """a stale refusal names the current revision"""
            self.init()
            self.call('transition', {'phase': 'task', 'stage': 1})
            value = self.call('transition', {'phase': 'task', 'stage': 1}, expected=1, status='conflict')
            self.assertIn('expected revision is stale: the current revision is 2', value['message'])

        def test_field_refusal_names_the_field(self):
            """a field refusal names the field and ends with an example call"""
            self.init()
            self.seq += 1
            p = subprocess.run([sys.executable, str(SCRIPT), 'transition', '--repo', str(self.repo),
                                '--expected-revision', '1', '--operation-id', 'f-1'],
                               input=json.dumps({'stage': 1, 'tsk': '1.1'}), capture_output=True,
                               text=True, timeout=10)
            value = json.loads(p.stdout)
            self.assertEqual((p.returncode, value['status']), (3, 'state_error'))
            self.assertIn('missing payload fields: phase; unknown: tsk', value['message'])
            self.assertTrue(p.stderr.strip().splitlines()[-1].startswith('example: echo '), p.stderr)
            value = self.call('set-blocker', {'disposition': 'waiting_external',
                              'prevented_operation': 'x', 'evidence': 'y', 'remaining_work': []},
                              status='state_error')
            self.assertIn('missing payload fields: dependency', value['message'])
            value = self.call('authorize', {'source': 'owner', 'scope': 'fixture', 'ceiling': 3},
                              status='state_error')
            self.assertIn('unknown payload fields: ceiling', value['message'])

        def test_verification_refusal_names_the_check(self):
            """a verification refusal names each check it lacks, adds or misreads"""
            self.init(); self.gate()
            self.call('begin-round', {'gate_id': 'stage-1'})
            value = self.call('record-verification', {'gate_id': 'stage-1', 'repair_revision': 'sha-1',
                              'evidence': 'ran', 'checks': {'task-test': 'ok', 'lint': 'passed'}},
                              status='state_error')
            for part in ('missing declared checks: review', 'undeclared checks: lint',
                         'task-test'):
                self.assertIn(part, value['message'])
    return Help


def suite(group):
    if group == 'contract':
        return unittest.defaultTestLoader.loadTestsFromTestCase(Contract)
    # A missing behavioral implementation is never a green empty selection.
    from workflow_state_cases import Case, Storage, Rounds, ProjectionReaders, Dispositions, Strategy
    if group == 'storage':
        return unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(c)
                                  for c in (Storage, ProjectionReaders, stdin_cases(Case),
                                            stage_open_cases(Case), finished_run_cases(Case),
                                            help_cases(Case)))
    if group == 'finish':
        return unittest.defaultTestLoader.loadTestsFromTestCase(closing_line_cases(Case))
    if group == 'dispositions':
        return unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(c)
                                  for c in (Dispositions, handoff_id_cases(Case)))
    return unittest.defaultTestLoader.loadTestsFromTestCase(
        {'storage': Storage, 'rounds': Rounds, 'strategy': Strategy}[group])


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--group', choices=GROUPS)
    p.add_argument('--manifest', type=Path)
    args = p.parse_args()
    if args.manifest:
        supplied = json.loads(args.manifest.read_text())
        if supplied.get('schema_version') != 2:
            p.error('unsupported manifest')
    tests = unittest.TestSuite(suite(g) for g in ([args.group] if args.group else GROUPS))
    if tests.countTestCases() == 0:
        p.error('empty group')
    sys.exit(not unittest.TextTestRunner(verbosity=2).run(tests).wasSuccessful())
