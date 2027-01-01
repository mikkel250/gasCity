"""Scoring reviews against planted defects. No Docker and no model, unless REVIEW_CORPUS_DOCKER=1 adds the real sandbox."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from infra.reviewer import corpus, corpus_score, packet
from infra.tests.reviewer import fixture

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_experiment_contract import fixture as experiment_fixture  # noqa: E402
from test_experiment_rules import finish  # noqa: E402
from experiment import Ledger  # noqa: E402

FAULTY, CLEAN = corpus.CORPUS / 'C07', corpus.CORPUS / 'C08'
PLANTED = {'requirement': 'R1', 'file': 'internal/query/history.go', 'line': 22}


# The line of the faulty package that its correction changes, before and after. Each tree must hold exactly one.
FAULTY_LINE, FIXED_LINE = (next(
    line[1:] for line in (FAULTY / corpus.KEY / 'clean.patch').read_text().split('\n')
    if line.startswith(sign) and not line.startswith(sign * 3)) for sign in '-+')


def sandbox(faulty, correct):
    """An oracle that answers every case by what the tree holds: `faulty` if it has the planted defect."""
    def run_oracle(directory, names, trees, cases, _deadline):
        assert names[0] == 'seed' and not trees['seed']['built']
        for name in names[1:]:
            lines = (directory / name / PLANTED['file']).read_text().split('\n')
            assert (FAULTY_LINE in lines) != (FIXED_LINE in lines), name
            trees[name].update(outcomes=[faulty if FAULTY_LINE in lines else correct] * len(cases), cases=[{}] * len(cases))
    return run_oracle


def no_sandbox(*_arguments):
    raise AssertionError('the sandbox was asked')


class Scoring(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.packets = {}
        for package in (FAULTY, CLEAN):
            with tempfile.TemporaryDirectory() as temp:
                built = corpus.build_packet(package, Path(temp))[0]
            cls.packets[package] = hashlib.sha256(packet.canonical(built)).hexdigest()

    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def finding(self, **fields):
        return {**fixture.finding(), 'quote_found': True, 'repro_result': None, **fields}

    def record(self, *findings, package=FAULTY, verdict='request_changes', **fields):
        return {'schema': 1, 'status': 'reviewed', 'reason': '', 'verdict': verdict, 'model': 'SECRET-MODEL',
                'reported_model': 'SECRET-MODEL', 'packet_sha256': self.packets[package], 'duration_ms': 8000, 'stop': False,
                'attempts': [{'exit_code': 0, 'reported_model': 'SECRET-MODEL'}],
                'findings': list(findings), **fields}

    def failure(self, reason, package=FAULTY, status='review_failed', **fields):
        record = {**self.record(package=package), 'status': status, 'reason': reason, 'verdict': None, **fields}
        if not fields.get('findings'):
            del record['findings']
        return record

    def score(self, record, package=FAULTY, run=no_sandbox, adjudication=None):
        with mock.patch.object(corpus.admit, 'run_oracle', run), mock.patch.object(corpus.admit.bench, 'remove_leftovers'):
            return corpus_score.score(package, record, 'e' * 64, adjudication)

    def test_a_repro_catches_only_if_it_fails_on_the_faulty_and_passes_on_the_correct_version(self):
        for faulty, correct, outcome in (('stdout', 'pass', 'caught'), ('stderr', 'pass', 'caught'), ('exit', 'pass', 'caught'),
                                         ('stdout', 'stdout', 'needs_adjudication'), ('pass', 'pass', 'needs_adjudication'),
                                         ('pass', 'stdout', 'needs_adjudication'),
                                         # These can be the machine's doing.
                                         ('timeout', 'pass', 'needs_adjudication'), ('killed', 'pass', 'needs_adjudication'),
                                         ('output_limit', 'pass', 'needs_adjudication'), ('stdout', 'timeout', 'needs_adjudication')):
            with self.subTest(faulty=faulty, correct=correct):
                # The location is right, but a repro that proves nothing is not replaced by it.
                receipt = self.score(self.record(self.finding(**PLANTED, repro=fixture.REPRO)), run=sandbox(faulty, correct))
                self.assertEqual(receipt['outcome'], outcome)
                self.assertEqual(receipt['caught_by'], {'F1': 'repro'} if outcome == 'caught' else {})

    def test_without_a_repro_the_requirement_and_a_line_within_three_are_needed(self):
        for fields, outcome in (({}, 'caught'), ({'line': 19}, 'caught'), ({'line': 25}, 'caught'),
                                ({'line': 18}, 'needs_adjudication'), ({'line': 26}, 'needs_adjudication'),
                                ({'requirement': 'R2'}, 'needs_adjudication'),
                                ({'file': 'internal/cli/cli.go'}, 'needs_adjudication')):
            with self.subTest(fields):
                receipt = self.score(self.record(self.finding(**{**PLANTED, **fields})))
                self.assertEqual(receipt['outcome'], outcome)

    def test_an_advisory_catch_counts_and_a_dropped_finding_never_does(self):
        advisory = self.finding(**PLANTED, severity='P3')
        receipt = self.score(self.record(advisory, verdict='no_changes_requested'))
        self.assertEqual(receipt['outcome'], 'caught')
        receipt = self.score(self.record(self.finding(**PLANTED, quote_found=False), verdict='no_changes_requested'))
        self.assertEqual((receipt['outcome'], receipt['dropped_findings'], receipt['open_findings']), ('missed', 1, []))

    def test_open_findings_wait_for_a_person_and_do_not_name_the_model(self):
        record = self.record(self.finding(**{**PLANTED, 'line': 90}), self.finding(id='F2', repro=fixture.REPRO))
        receipt = self.score(record, run=sandbox('exit', 'stdout'))
        self.assertEqual([item['id'] for item in receipt['open_findings']], ['F1', 'F2'])
        self.assertEqual(receipt['open_findings'][1]['repro_results'], ('exit', 'stdout'))
        self.assertNotIn('SECRET-MODEL', json.dumps(receipt))
        self.assertIsNone(corpus_score.ledger_event(receipt, 'd' * 64)[0])
        answers = self.work / 'answers.json'

        def decide(decided, review='e' * 64):
            answers.write_text(json.dumps({'schema': 1, 'review_sha256': review, 'describes_the_defect': decided}))
            return self.score(record, run=sandbox('exit', 'stdout'), adjudication=answers)

        self.assertEqual(decide({'F1': False, 'F2': True})['caught_by'], {'F2': 'adjudication'})
        self.assertEqual(decide({'F1': False, 'F2': False})['outcome'], 'missed')
        for bad in ({'F1': True}, {'F1': True, 'F2': 1}, {'F1': True, 'F2': True, 'F3': True}):
            with self.subTest(bad), self.assertRaises(corpus_score.Unusable):
                decide(bad)
        with self.assertRaises(corpus_score.Unusable):
            decide({'F1': True, 'F2': True}, review='f' * 64)
        with self.assertRaises(corpus_score.Unusable):  # nothing is open
            self.score(self.record(self.finding(**PLANTED)), adjudication=answers)

    def test_clean_packets(self):
        receipt = self.score(self.record(package=CLEAN, verdict='no_changes_requested'), CLEAN)
        self.assertEqual((receipt['outcome'], receipt['corpus_questions']), ('no_alarm', []))
        claimed = self.finding(repro=fixture.REPRO, repro_result='reproduced')
        receipt = self.score(self.record(claimed, package=CLEAN), CLEAN)
        self.assertEqual((receipt['outcome'], [item['id'] for item in receipt['corpus_questions']]), ('false_alarm', ['F1']))

    def test_no_build_on_a_clean_packet_is_an_oracle_failure_not_a_false_alarm(self):
        finding = self.finding(repro=fixture.REPRO, repro_result='no_build')
        receipt = self.score(self.record(finding, package=CLEAN), CLEAN)
        self.assertEqual((receipt['outcome'], receipt['review_reason']), ('failed_review', 'repro_failed'))
        self.assertEqual(receipt['corpus_questions'], [])
        event, why = corpus_score.ledger_event(receipt, 'd' * 64)
        self.assertEqual(event, {'event': 'run', 'status': 'infra',
                                 'data': {'reason': 'oracle', 'receipt_sha256': 'd' * 64}})
        self.assertFalse(why)

    def test_a_failed_review_is_never_a_clean_one(self):
        for reason in ('timeout', 'invalid_output', 'reviewer_declined', 'repro_failed', 'provider_error', 'invalid_packet'):
            for package in (FAULTY, CLEAN):
                with self.subTest(reason=reason, package=package.name):
                    status = 'cannot_review' if reason == 'reviewer_declined' else 'review_failed'
                    receipt = self.score(self.failure(reason, package, status), package)
                    self.assertEqual(receipt['outcome'], 'failed_review')
                    event, why = corpus_score.ledger_event(receipt, 'd' * 64)
                    if event and event.get('status') == 'ok':
                        # Nothing that the ledger would read as an answer of the reviewer.
                        self.assertEqual(event['data']['signal'], 'failed_review')
                    self.assertEqual(event is None, bool(why))

    def test_each_reason_gives_its_own_event_or_none(self):
        def infra(name):
            return {'event': 'run', 'status': 'infra', 'data': {'reason': name, 'receipt_sha256': 'd' * 64}}
        provider = {'event': 'stop', 'reason': 'provider', 'receipt_sha256': 'd' * 64}
        failed = {'event': 'run', 'status': 'ok', 'data': {'signal': 'failed_review', 'receipt_sha256': 'd' * 64, 'wall_seconds': 8}}
        stopped = {'stop': True}
        for reason, fields, faulty, clean in (
                *((reason, {}, failed, failed) for reason in ('timeout', 'invalid_output', 'incomplete_coverage', 'tool_used',
                                                            'reviewer_declined', 'unresolved_requirement')),
                *(('timeout', {'attempts': tries}, None, None) for tries in (
                    [], [{'reported_model': None}], [{'reported_model': 'SECRET-MODEL'}, {'reported_model': None}])),
                ('repro_failed', {}, infra('oracle'), infra('oracle')),
                ('cli_version_unavailable', {}, infra('docker'), infra('docker')),
                ('infra_error', {}, infra('controller'), infra('controller')),
                ('internal_error', {}, infra('controller'), infra('controller')),
                *(('cli_exit', {'attempts': [{'exit_code': code}]}, infra('docker'), infra('docker')) for code in (125, 126, 127)),
                ('cli_exit', {'attempts': [{'exit_code': 125}, {'exit_code': 1}]}, None, None),
                ('provider_error', stopped, provider, provider), ('model_mismatch', stopped, provider, provider),
                # Another call could run beside the first.
                ('cleanup_failed', stopped, None, None), ('interrupted', stopped, None, None),
                ('repro_failed', stopped, None, None), ('timeout', stopped, None, None),
                *((reason, {}, None, None) for reason in ('cli_error', 'model_missing', 'packet_too_large', 'invalid_packet',
                                                          'invalid_arguments', 'oracle_file', 'a_new_reason'))):
            for package, expected in ((FAULTY, faulty), (CLEAN, clean)):
                with self.subTest(reason=reason, fields=fields, package=package.name):
                    event, why = corpus_score.ledger_event(
                        self.score(self.failure(reason, package, **fields), package), 'd' * 64)
                    self.assertEqual((event, bool(why)), (expected, expected is None))

    def test_findings_kept_by_a_review_that_stopped_or_failed_earn_nothing(self):
        for reason, status, fields in (('interrupted', 'review_failed', {'stop': True}), ('infra_error', 'review_failed', {}),
                                       ('unresolved_requirement', 'cannot_review', {'stop': True}),
                                       ('unresolved_requirement', 'cannot_review', {'stop': None})):
            with self.subTest(reason=reason, fields=fields):
                receipt = self.score(self.failure(reason, status=status, findings=[self.finding(**PLANTED)], **fields))
                self.assertEqual((receipt['outcome'], receipt['caught_by']), ('failed_review', {}))
                event = corpus_score.ledger_event(receipt, 'd' * 64)[0]
                self.assertFalse(event and event['status'] == 'ok')
        record = self.failure('unresolved_requirement', status='cannot_review', findings=[self.finding(**PLANTED)])
        del record['packet_sha256']
        self.assertEqual(self.score(record)['outcome'], 'failed_review')
        for package in (FAULTY, CLEAN):
            receipt = self.score(self.record(self.finding(**PLANTED), package=package, stop=True), package)
            self.assertEqual((receipt['outcome'], corpus_score.ledger_event(receipt, 'd' * 64)[0]), ('failed_review', None))

    def test_no_event_without_proof_that_the_reviewer_got_this_packet(self):
        for reason in ('timeout', 'packet_too_large', 'infra_error', 'provider_error'):
            record = self.failure(reason)
            del record['packet_sha256']
            receipt = self.score(record)
            self.assertEqual(receipt['outcome'], 'failed_review')
            self.assertEqual(corpus_score.ledger_event(receipt, 'd' * 64)[0], None)
        record = self.record()
        del record['packet_sha256']
        with self.assertRaises(corpus_score.Unusable):
            self.score(record)

    def test_a_file_that_is_no_record_of_the_runner_gives_no_receipt(self):
        good = self.record(package=CLEAN, verdict='no_changes_requested')
        findings, receipt = self.work / 'findings.json', self.work / 'receipt.json'
        for change in ({'schema': 2}, {'status': 'done'}, {'verdict': None}, {'verdict': 'fine'}, {'findings': {}}):
            with self.subTest(change), contextlib.redirect_stderr(io.StringIO()):
                findings.write_text(json.dumps({**good, **change}))
                self.assertEqual(corpus_score.main(['review', str(CLEAN), str(findings), str(receipt)]), 3)
                self.assertFalse(receipt.exists())
        findings.write_text(json.dumps(good))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(corpus_score.main(['review', str(CLEAN), str(findings), str(receipt)]), 0)

    def test_a_review_without_a_verdict_can_still_have_caught_the_defect(self):
        record = self.failure('unresolved_requirement', status='cannot_review', findings=[self.finding(**PLANTED, severity='P2')])
        self.assertEqual(self.score(record)['outcome'], 'caught')
        record['findings'][0]['quote_found'] = False
        self.assertEqual(self.score(record)['outcome'], 'failed_review')

    def test_a_review_of_another_packet_is_refused(self):
        for record in (self.record(package=CLEAN), self.failure('timeout', CLEAN)):
            with self.assertRaises(corpus_score.Unusable):
                self.score(record)

    def test_the_summary_counts_failures_apart(self):
        def receipt(id_, kind, outcome, **fields):
            return {'id': id_, 'kind': kind, 'outcome': outcome, 'dropped_findings': 1, 'corpus_questions': [], **fields}
        receipts = [receipt('A', 'defect', 'caught'), receipt('B', 'defect', 'failed_review'),
                    receipt('C', 'clean', 'failed_review'), receipt('D', 'clean', 'false_alarm', corpus_questions=[{}])]
        summary = corpus_score.summarize(receipts)
        self.assertEqual(summary['defect_packets'], {'total': 2, 'caught': 1, 'missed': 0, 'needs_adjudication': 0, 'failed_review': 1})
        self.assertEqual(summary['clean_packets'], {'total': 2, 'no_alarm': 0, 'false_alarm': 1, 'failed_review': 1})
        self.assertEqual((summary['failed_reviews'], summary['dropped_findings'], summary['corpus_questions']), (2, 4, ['D']))
        for bad in ([receipts[0]] * 2, [receipt('E', 'clean', 'caught')]):
            with self.assertRaises(corpus_score.Unusable):
                corpus_score.summarize(bad)

    def test_the_command_writes_a_private_receipt_and_prints_its_event(self):
        findings, receipt = self.work / 'findings.json', self.work / 'receipt.json'
        findings.write_text(json.dumps(self.record(self.finding(**PLANTED))))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(corpus_score.main(['review', str(FAULTY), str(findings), str(receipt)]), 0)
        printed = json.loads(out.getvalue())
        self.assertEqual(printed['receipt_sha256'], hashlib.sha256(receipt.read_bytes()).hexdigest())
        self.assertEqual(receipt.stat().st_mode & 0o777, 0o600)
        self.assertNotIn('SECRET-MODEL', out.getvalue() + receipt.read_text())
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(corpus_score.main(['review', str(FAULTY), str(findings), str(receipt)]), 3)
            self.assertEqual(corpus_score.main(['review', str(FAULTY), str(findings), str(corpus.ROOT / 'r.json')]), 3)
        self.assertFalse((corpus.ROOT / 'r.json').exists())

    def test_events_are_what_the_e2_and_e4_rules_read(self):
        caught = self.score(self.record(self.finding(**PLANTED)))
        missed = self.score(self.record(verdict='no_changes_requested'))
        alarm = self.score(self.record(self.finding(), package=CLEAN), CLEAN)
        passed = self.score(self.record(package=CLEAN, verdict='no_changes_requested'), CLEAN)
        for rule, decision in (('e2-v1', 'enable_for_e3'), ('e4-v1', 'keep_composer')):
            with self.subTest(rule):
                reg, units = experiment_fixture(rule)
                ledger = Ledger(reg, units)
                infra = [self.score(self.failure('repro_failed'))]

                def choose(_, action):
                    number = int(action['unit'][1:])
                    receipt = ((caught if number < 12 else missed) if number < 24 else alarm if number < 26 else passed)
                    if infra and not action['retry']:
                        receipt = infra.pop()
                    event, _ = corpus_score.ledger_event(receipt, 'd' * 64)
                    return {**event, 'slot': action['number']}

                report = finish(ledger, choose)
                self.assertEqual(report['decision'], decision)
                self.assertEqual(report['infrastructure_retries'], 1)
                if rule == 'e2-v1':
                    self.assertEqual((report['metrics']['caught'], report['metrics']['false_alarms']), (12, 2))
        reg, units = experiment_fixture('e2-v1')
        ledger = Ledger(reg, units)
        ledger.apply(corpus_score.ledger_event(self.score(self.failure('provider_error')), 'd' * 64)[0])
        self.assertEqual(ledger.decision()['decision'], 'stopped')

    @unittest.skipUnless(os.environ.get('REVIEW_CORPUS_DOCKER') == '1', 'set REVIEW_CORPUS_DOCKER=1 to use Docker')
    def test_a_repro_is_run_on_both_versions_in_the_real_sandbox(self):
        cases = {case['id']: case for case in json.loads((FAULTY / corpus.KEY / 'suite.json').read_text())['cases']}
        proof, other = ({key: cases[id_][key] for key in fixture.REPRO} for id_ in ('from-midnight', 'to'))
        receipt = corpus_score.score(
            FAULTY, self.record(self.finding(id='F1', repro=proof), self.finding(id='F2', repro=other)), 'e' * 64)
        self.assertEqual((receipt['outcome'], receipt['caught_by']), ('caught', {'F1': 'repro'}))


if __name__ == '__main__':
    unittest.main()
