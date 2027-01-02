"""One host-side review and fix round. Fake Docker, model streams and bench.py."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from infra.planner import runner
from infra.reviewer import calls, packet, repro, review, review_steps as steps
from infra.tests import test_fix_planner, test_planner_runner as fake
from infra.tests.reviewer import fixture
from infra.tests.test_reviewer_runner import FAKES, IMAGE, answered, step


class ReviewStepsTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.first, self.fix, self.last = (self.work / name for name in ('first', 'fix', 'last'))
        self.options = dict(image=IMAGE, login_volume='test-home')
        self.spec, self.plan, self.repo, _ = fixture.write_inputs(self.work)
        (self.repo / 'go.mod').write_bytes((fake.ROOT / 'benchmark/stockroom/go.mod').read_bytes())
        runner.git(self.repo, 'init', '-q', '--object-format=sha1', '-b', 'main')
        self.base = self.commit()
        plan = dict(json.loads(self.plan.read_bytes()), base_commit=self.base)
        self.plan.write_text(json.dumps(plan))
        fixture.write_tree(self.repo, {k: v for k, v in fixture.CANDIDATE_FILES.items() if k != 'go.mod'})
        self.bundle, self.fix_bundle = self.work / 'original.bundle', self.work / 'fix.bundle'
        self.objects = {}
        self.original = self.commit(self.bundle)
        self.enterContext(mock.patch.object(steps.lineage.publisher, 'sandbox', self.sandbox))
        self.enterContext(mock.patch.dict(os.environ, PATH=f'{FAKES}:{os.environ["PATH"]}',
                                          REVIEWER_FAKE_DIR=str(self.work)))
        self.enterContext(mock.patch.object(runner, 'run_container', self.planner))
        self.modes = {self.original: 'differ'}
        self.bench = self.enterContext(mock.patch.object(repro, 'bench_command', side_effect=self.command))

    def commit(self, bundle=None):
        runner.git(self.repo, 'add', '-A')
        runner.git(self.repo, '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'test')
        head = runner.git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        if bundle:
            runner.git(self.repo, 'bundle', 'create', str(bundle), 'HEAD')
            objects = runner.git(self.repo, 'rev-list', '--objects', '--no-object-names', head)
            self.objects[bundle.read_bytes()] = runner.git(self.repo, 'cat-file', '--batch', stdin=objects)
        return head

    def sandbox(self, files, image, script, gate):
        self.assertEqual(gate, 'bundle')
        return 0, self.objects[files['input.bundle']], b''

    def command(self, bundle, base, candidate):
        self.assertEqual((bundle, base), (self.bundle, self.base) if candidate == self.original
                         else (self.fix_bundle, self.seed))
        return [sys.executable, str(FAKES / 'fake-sandbox'), self.modes.get(candidate, 'match')]

    def planner(self, command, name, stdout, stderr, timeout):
        data = {runner.PROFILE: fake.profile_text('auto-pilot-v1'), '--version': b'fake-cli'}.get(command[-1])
        stdout.write_bytes(data or fake.stream(json.dumps(test_fix_planner.ready()), model='Auto'))
        stderr.write_bytes(b'')
        return 0

    def start(self, *answers):
        (self.work / 'scenario.json').write_text(json.dumps(answers))
        return steps.review(self.bundle, self.base, self.original, self.spec, self.plan, self.first,
                            run='run-first', **self.options)

    def plan_fix(self):
        return steps.plan_fix(self.first, self.bundle, self.spec, self.fix, **self.options)

    def prepare_fix(self, recheck, *, large=False):
        reported = fixture.finding(repro=fixture.REPRO)
        self.assertEqual(self.start(answered(reported), recheck)['outcome'], 'fix_needed')
        result = self.plan_fix()
        self.assertEqual(result['outcome'], 'ready', result)
        self.seed = result['seed']
        self.repo = self.work / 'repair'
        # Import a trusted, synthetic seed, never a worker's bundle.
        runner.git(self.work, 'init', '-q', '--object-format=sha1', str(self.repo))
        runner.git(self.repo, 'bundle', 'unbundle', str(self.fix / 'seed.bundle'))
        runner.git(self.repo, 'checkout', '-q', self.seed)
        fixture.write_tree(self.repo, {'internal/ledger/fix_test.go': 'package ledger\n'})
        self.commit()
        text = fixture.HOLD_CANDIDATE.replace('<=', '<') + ('// ' + 'x' * 55000 if large else '')
        fixture.write_tree(self.repo, {'internal/ledger/hold.go': text})
        self.candidate = self.commit(self.fix_bundle)

    def recheck(self):
        return steps.recheck(self.first, self.fix, self.bundle, self.spec, self.fix_bundle, self.candidate,
                             self.last, run='run-fix', **self.options)

    def test_clean_binds_whole_packet_and_excludes_planner_notes(self):
        self.assertEqual(self.start(answered(fixture.finding(severity='P2')))['outcome'], 'clean')
        receipt = json.loads((self.first / 'outcome.json').read_bytes())
        self.assertEqual(receipt['counts'], dict(fixed=0, declined=0, advisory=1))
        self.assertEqual((receipt['packets_expected'], receipt['packets'][0]['name']), (1, 'whole'))
        self.assertEqual(receipt['packets'][0]['findings_sha256'],
                         calls.digest((self.first / 'whole/findings.json').read_bytes()))
        self.assertNotIn('TRAP-TEXT', (self.work / 'prompt-1.txt').read_text())

    def split(self):
        for path in ('internal/ledger/hold.go', 'internal/render/render.go'):
            with (self.repo / path).open('a') as f:
                f.write('// ' + 'x' * 30000)
        self.original = self.commit(self.bundle)

    def test_split_requires_every_packet_even_if_first_clean(self):
        self.split()
        actual = self.start(answered(requirements=['R1', 'R2']), dict(step(), stderr='quota exceeded', exit=1))
        self.assertEqual((actual['outcome'], actual['reason']), ('no_result', 'provider_error'))
        receipt = json.loads((self.first / 'outcome.json').read_bytes())
        self.assertEqual(receipt['packets_expected'], 2)
        self.assertNotEqual(receipt['outcome'], 'clean')

    def test_split_refusal_stops_before_a_later_provider_failure(self):
        for answer, outcome in [(answered(status='cannot_review', status_reason='Not enough context', coverage=[]),
                                 'cannot_review'), (answered(fixture.finding(), requirements=['R1', 'R2']), 'needs_person')]:
            with self.subTest(outcome):
                self.setUp()
                self.split()
                result = self.start(answer, dict(step(), stderr='quota exceeded', exit=1))
                self.assertEqual(result['outcome'], outcome)
                self.assertFalse((self.work / 'prompt-2.txt').exists())

    def test_unresolved_requirement_blocks_fix_even_in_saved_first_review(self):
        coverage = fixture.answer()['coverage']
        coverage[0]['result'] = 'not_met'
        result = self.start(answered(fixture.finding(repro=fixture.REPRO), coverage=coverage))
        self.assertEqual((result['outcome'], result['reason']), ('cannot_review', 'unresolved_requirement'))
        path = self.first / 'outcome.json'
        path.write_text(json.dumps(dict(json.loads(path.read_bytes()), outcome='fix_needed')))
        with mock.patch.object(steps.fix_planner, 'plan') as plan:
            self.assertEqual(self.plan_fix()['reason'], 'invalid_review')
            plan.assert_not_called()

    def test_missing_bead_cannot_shrink_the_expected_set(self):
        build = packet.build

        def partial(*paths):
            only, = build(*paths)
            return [dict(only, bead='B1')]

        with mock.patch.object(packet, 'build', partial):
            result = self.start(answered())
        self.assertEqual((result['outcome'], result['reason']), ('no_result', 'missing_packet'))
        self.assertFalse((self.work / 'prompt-1.txt').exists())

    def test_declined_review_is_a_result_but_is_not_clean(self):
        result = self.start(answered(status='cannot_review', status_reason='Not enough context', coverage=[]))
        self.assertEqual((result['outcome'], result['reason']), ('cannot_review', 'reviewer_declined'))
        self.assertEqual(json.loads((self.first / 'outcome.json').read_bytes())['reason'], result['reason'])

    def test_unusable_answer_is_not_a_provider_error(self):
        result = self.start(step('invalid'), step('invalid'))
        self.assertEqual((result['outcome'], result['reason']), ('review_failed', 'invalid_output'))

    def test_mismatched_or_partial_review_cannot_pass(self):
        run = review.review

        def swap(args, output, record):
            run(args, output, record)
            record.update(changes)

        for changes in [dict(packet_sha256='0' * 64), dict(coverage=[]), dict(verdict='request_changes')]:
            with self.subTest(changes), mock.patch.object(review, 'review', swap):
                self.setUp()
                self.assertEqual(self.start(answered())['outcome'], 'no_result')

    def test_no_command_or_build_blocks_even_beside_a_fixable_request(self):
        for mode, reason in [('differ', 'no_command'), ('no_build', 'no_build')]:
            with self.subTest(mode):
                self.setUp()
                self.modes[self.original] = mode
                items = [fixture.finding(repro=fixture.REPRO, severity='P2' if mode == 'no_build' else 'P1')]
                if mode == 'differ':
                    items.append(fixture.finding(id='F2'))
                result = self.start(answered(*items))
                self.assertEqual((result['outcome'], result['reason']), ('needs_person', reason))
                with mock.patch.object(steps.fix_planner, 'plan') as plan:
                    self.assertNotEqual(self.plan_fix()['outcome'], 'ready')
                    plan.assert_not_called()

    def test_haiku_reviews_plans_fix_and_rechecks_without_cursor_or_tools(self):
        self.options.update(model=runner.HAIKU_MODEL, login_volume=None)
        reported = fixture.finding(repro=fixture.REPRO)
        answers = iter([fixture.answer(reported), test_fix_planner.ready(), fixture.answer()])
        roles = []

        def claude(command, name, stdout, stderr, timeout, **kwargs):
            stderr.write_bytes(b'')
            if command[-1] == runner.PROFILE:
                stdout.write_bytes(fake.profile_text('haiku-pilot-v1'))
            elif command[-1] == '--version':
                self.assertIn(runner.CLAUDE, command)
                stdout.write_bytes(b'fake-cli')
            else:
                self.assertIn(runner.CLAUDE, command)
                self.assertEqual(command[command.index('--model') + 1], 'claude-haiku-5-5')
                self.assertEqual(command[command.index('--tools') + 1], 'Read,Grep,Glob' if '/planner/checkout' in command else '')
                self.assertIn('CLAUDE_CODE_OAUTH_TOKEN', command)
                self.assertIn('--read-only', command)
                self.assertNotIn('type=volume', ' '.join(command))
                roles.append(name.split('-')[1])
                stdout.write_bytes(fake.claude_stream(json.dumps(next(answers))))
            return 0

        with mock.patch.object(runner, 'run_container', claude):
            self.prepare_fix(answered())
            result = self.recheck()
        self.assertEqual(result['outcome'], 'fixed', result)
        self.assertEqual(roles, ['review', 'planner', 'review'])
        for path in (self.first / 'whole', self.fix, self.last / 'whole'):
            self.assertEqual(json.loads((path / 'call-1.start.json').read_bytes())['model'], runner.HAIKU_MODEL)
        versions = [json.loads(line) for line in (self.work / 'calls.jsonl').read_text().splitlines()]
        self.assertEqual(sum(runner.CLAUDE in call and call[-1] == '--version' for call in versions), 2)

    def test_haiku_tool_use_and_model_timeout_are_final_review_refusals(self):
        self.options.update(model=runner.HAIKU_MODEL, login_volume=None)
        for case in ('tool_call', 'offered_tool', 'timeout'):
            def claude(command, name, stdout, stderr, timeout, **kwargs):
                if case == 'timeout':
                    raise runner.Refused('timeout', 'model timed out')
                data = fake.claude_stream(json.dumps(fixture.answer()))
                if case == 'tool_call':
                    data = b'{"type":"tool_use"}\n' + data
                else:
                    data = data.replace(b'"tools": []', b'"tools": ["Bash"]')
                stdout.write_bytes(data)
                stderr.write_bytes(b'')
                return 0

            self.first = self.work / case
            with self.subTest(case=case), mock.patch.object(runner, 'run_container', claude):
                result = self.start()
                reason = 'timeout' if case == 'timeout' else 'tool_used'
                self.assertEqual((result['outcome'], result['reason']), ('review_failed', reason))
                self.assertTrue((self.first / 'whole/call-1.end.json').exists())

    def test_haiku_model_usage_counts_are_not_provider_errors(self):
        text = json.dumps(fixture.answer())
        data = fake.claude_stream(text, modelUsage={runner.HAIKU_MODEL: dict(outputTokens=429)})
        self.assertEqual(review.claude_answer(data, b'', 0, review.is_review_text, {}), text)

    def test_haiku_cannot_accept_clean_text_from_a_wrong_model_or_error_result(self):
        self.options.update(model=runner.HAIKU_MODEL, login_volume=None)
        for changes, reason in [(dict(assistant='other'), 'model_mismatch'), (dict(is_error=True), 'provider_error')]:
            def claude(command, name, stdout, stderr, timeout, **kwargs):
                stdout.write_bytes(fake.claude_stream(json.dumps(fixture.answer()), **changes))
                stderr.write_bytes(b'')
                return 0

            self.first = self.work / reason
            with self.subTest(reason=reason), mock.patch.object(runner, 'run_container', claude):
                result = self.start()
                self.assertEqual((result['outcome'], result['reason']), ('no_result', reason))

    def test_recheck_uses_original_spec_and_counts_only_accepted_fixes(self):
        self.prepare_fix(answered())
        result = self.recheck()
        self.assertEqual(result['outcome'], 'fixed', result)
        self.assertEqual([call.args[-1] for call in self.bench.call_args_list],
                         [self.original, self.original, self.candidate, self.candidate])
        receipt = json.loads((self.last / 'outcome.json').read_bytes())
        self.assertEqual(receipt['counts'], dict(fixed=1, declined=0, advisory=0))
        self.assertEqual(receipt['candidate'], self.original)
        self.assertEqual(receipt['fix']['candidate'], self.candidate)
        self.assertEqual(receipt['fix']['recheck'][0]['verdict'], 'no_changes_requested')
        self.assertEqual(receipt['fix']['spec_sha256'], calls.digest((self.fix / 'spec.md').read_bytes()))
        self.assertNotIn('**R3.', (self.fix / 'spec.md').read_text())
        self.assertIn('**R3.', (self.work / 'prompt-2.txt').read_text())

    def test_failed_repro_or_oversized_packet_skips_recheck(self):
        for mode, outcome in [('differ', 'returned_to_planner'), ('no_build', 'returned_to_planner'),
                              ('silent', 'no_result'), ('match', 'recheck_failed')]:
            with self.subTest(mode):
                self.setUp()
                self.prepare_fix(answered(), large=mode == 'match')
                self.modes[self.candidate] = mode
                self.assertEqual(self.recheck()['outcome'], outcome)
                self.assertFalse((self.work / 'prompt-2.txt').exists())

    def test_changed_triage_cannot_skip_a_repro(self):
        self.prepare_fix(answered())
        (self.fix / 'triage.json').write_text('{}')
        self.assertEqual(self.recheck()['reason'], 'fix_plan_mismatch')
        self.assertFalse((self.work / 'prompt-2.txt').exists())

    def test_split_recheck_is_refused_before_any_model_call(self):
        self.prepare_fix(answered())
        with mock.patch.object(packet, 'build', return_value=[dict(bead='B1'), dict(bead='B2')]):
            result = self.recheck()
        self.assertEqual((result['outcome'], result['reason']), ('recheck_failed', 'packet_too_large'))
        self.assertFalse((self.work / 'prompt-2.txt').exists())

    def test_new_request_without_a_command_blocks_recheck(self):
        self.prepare_fix(answered(fixture.finding(evidence=dict(source='spec', file='spec.md', quote='A hold'))))
        result = self.recheck()
        self.assertEqual(result['outcome'], 'returned_to_planner', result)
