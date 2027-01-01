"""Findings validator and verdict checks. No Docker, no model."""
import copy
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

from infra.reviewer import findings, fix_round, packet, repro
from infra.reviewer import review
from infra.tests.reviewer import fixture

ROOT = Path(__file__).resolve().parents[2]
DESIGN = ROOT / 'docs' / 'plans' / 'frontier' / 'phase-2-design.md'
FAKE_SANDBOX = ROOT / 'infra' / 'tests' / 'reviewer' / 'fake-sandbox'


def sandbox(mode):
    return repro.command_sandbox([sys.executable, str(FAKE_SANDBOX), mode], timeout=30)


class ContractTests(unittest.TestCase):
    def design_blocks(self):
        text = DESIGN.read_text(encoding='utf-8')
        section = text[text.index('### 4.2 Prompt'):text.index('### 4.4 Deterministic post-processing')]
        return re.findall(r'```(?:text|json)\n(.*?)```', section, re.S)

    def test_versioned_prompt_is_the_design_prompt(self):
        prompt, schema = self.design_blocks()
        self.assertEqual(review.PROMPT_TEMPLATE.read_text(encoding='utf-8'), prompt)
        self.assertTrue(findings.SCHEMA_TEXT.startswith(schema))
        self.assertEqual(findings.MAX_FINDINGS, 8)
        prefix = review.prompt_prefix()
        self.assertIn('- At most 8 findings, most serious first.', prefix)
        self.assertIn(findings.SCHEMA_TEXT.rstrip('\n') + '\n\nPACKET START\n', prefix)
        self.assertTrue(prefix.endswith('PACKET START\n'))
        self.assertNotRegex(prefix, r'\{(MAX_FINDINGS|SCHEMA)\}')

    def test_validator_fields_are_the_schema_shown_to_the_model(self):
        shown = json.loads(self.design_blocks()[1])
        self.assertEqual(set(shown), findings.TOP_FIELDS)
        self.assertEqual(set(shown['coverage'][0]), findings.COVERAGE_FIELDS)
        finding = shown['findings'][0]
        self.assertEqual(set(finding), findings.FINDING_FIELDS)
        self.assertEqual(set(finding['evidence']), findings.EVIDENCE_FIELDS)
        self.assertEqual(set(finding['failure']), findings.FAILURE_FIELDS)
        self.assertEqual(set(finding['repro']), findings.REPRO_FIELDS)
        for listed, accepted in ((shown['status'], ('reviewed', 'cannot_review')),
                                 (shown['coverage'][0]['result'], findings.COVERAGE_RESULTS),
                                 (finding['severity'], findings.SEVERITIES),
                                 (finding['evidence']['source'], findings.EVIDENCE_SOURCES),
                                 (finding['fix_complexity'], findings.FIX_COMPLEXITIES)):
            self.assertEqual(tuple(listed.split(' | ')), accepted)

    def test_prompt_and_largest_packet_fit_one_argument(self):
        # Linux refuses a single argument of 128 KiB or more.
        self.assertLess(len(review.prompt_prefix().encode()) + packet.PACKET_LIMIT_BYTES, 128 * 1024)


class ParseTests(unittest.TestCase):
    def parse(self, output):
        return findings.parse(json.dumps(output))

    def test_accepts_clean_and_full_answers(self):
        self.assertEqual(self.parse(fixture.answer())['findings'], [])
        full = fixture.answer(fixture.finding(repro=fixture.REPRO), fixture.finding(id='F2', confidence=100))
        self.assertEqual(len(self.parse(full)['findings']), 2)
        declined = fixture.answer(status='cannot_review', status_reason='the diff is not in the packet', coverage=[])
        self.assertEqual(self.parse(declined)['status'], 'cannot_review')

    def test_refuses_text_that_is_not_one_json_object(self):
        good = json.dumps(fixture.answer())
        for label, text in {
            'empty': '', 'prose': 'No findings.', 'code fence': f'```json\n{good}\n```',
            'trailing prose': good + '\nDone.', 'array': '[]', 'two objects': good + good,
            'duplicate key': good[:-1] + ', "schema": 1}', 'NaN': good.replace('"schema": 1', '"schema": NaN'),
        }.items():
            with self.subTest(label), self.assertRaises(findings.InvalidOutput) as caught:
                findings.parse(text)
            self.assertEqual(caught.exception.reason, 'invalid_output')

    def test_refuses_unknown_missing_and_mistyped_fields(self):
        def changed(path, value):
            output = fixture.answer(fixture.finding(repro=dict(fixture.REPRO)))
            target = output
            for key in path[:-1]:
                target = target[key]
            if value is KeyError:
                del target[path[-1]]
            else:
                target[path[-1]] = value
            return output

        finding = ('findings', 0)
        cases = {
            'unknown top field': (('verdict',), 'approve'),
            'unknown coverage field': (('coverage', 0, 'note'), 'x'),
            'unknown finding field': ((*finding, 'disposition'), 'fixed'),
            'unknown evidence field': ((*finding, 'evidence', 'line'), 3),
            'unknown failure field': ((*finding, 'failure', 'note'), 'x'),
            'unknown repro field': ((*finding, 'repro', 'timeout'), 3),
            'missing top field': (('coverage',), KeyError),
            'missing finding field': ((*finding, 'specific_fix'), KeyError),
            'schema 2': (('schema',), 2),
            'schema true': (('schema',), True),
            'status approved': (('status',), 'approved'),
            'reason while reviewed': (('status_reason',), 'looks fine'),
            'coverage result': (('coverage', 0, 'result'), 'partly'),
            'coverage requirement blank': (('coverage', 0, 'requirement'), ' '),
            'severity': ((*finding, 'severity'), 'P4'),
            'confidence 60': ((*finding, 'confidence'), 60),
            'confidence float': ((*finding, 'confidence'), 75.0),
            'confidence string': ((*finding, 'confidence'), '75'),
            'confidence true': ((*finding, 'confidence'), True),
            'line zero': ((*finding, 'line'), 0),
            'line string': ((*finding, 'line'), '41'),
            'blank title': ((*finding, 'title'), ''),
            'evidence source': ((*finding, 'evidence', 'source'), 'gate'),
            'quote not a string': ((*finding, 'evidence', 'quote'), None),
            'failure not strings': ((*finding, 'failure', 'actual'), 1),
            'fix complexity': ((*finding, 'fix_complexity'), 'routine'),
            'repro args': ((*finding, 'repro', 'args'), 'balance'),
            'repro NUL argument': ((*finding, 'repro', 'args'), ['a\0b']),
            'repro too many arguments': ((*finding, 'repro', 'args'), ['x'] * 17),
            'repro exit': ((*finding, 'repro', 'exit'), '0'),
            'repro exit range': ((*finding, 'repro', 'exit'), 256),
            'repro stream too large': ((*finding, 'repro', 'stdout'), 'x' * (64 * 1024 + 1)),
            'findings not a list': (('findings',), {}),
        }
        for label, (path, value) in cases.items():
            with self.subTest(label), self.assertRaises(findings.InvalidOutput) as caught:
                self.parse(changed(path, value))
            self.assertEqual(caught.exception.reason, 'invalid_output')

    def test_refuses_repeated_ids_and_too_many_findings(self):
        with self.assertRaises(findings.InvalidOutput):
            self.parse(fixture.answer(fixture.finding(), fixture.finding()))
        many = [fixture.finding(id=f'F{number}') for number in range(1, 10)]
        self.assertEqual(len(self.parse(fixture.answer(*many[:8]))['findings']), 8)
        with self.assertRaises(findings.InvalidOutput):
            self.parse(fixture.answer(*many))
        with self.assertRaises(findings.InvalidOutput):
            self.parse(fixture.answer(status='cannot_review', status_reason=''))

    def test_coverage_needs_every_requirement_exactly_once(self):
        findings.check_coverage(fixture.answer(), fixture.REQUIREMENTS)
        findings.check_coverage(fixture.answer(requirements=['R3', 'R1', 'R2']), fixture.REQUIREMENTS)
        for label, listed in {'missing': ['R1', 'R2'], 'repeated': ['R1', 'R2', 'R3', 'R3'],
                              'unknown': ['R1', 'R2', 'R3', 'R4'], 'none': [],
                              'swapped': ['R1', 'R2', 'R4']}.items():
            with self.subTest(label), self.assertRaises(findings.InvalidOutput) as caught:
                findings.check_coverage(fixture.answer(requirements=listed), fixture.REQUIREMENTS)
            self.assertEqual(caught.exception.reason, 'incomplete_coverage')


class PostProcessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as work:
            cls.packet = packet.build(*fixture.write_inputs(work))[0]

    def process(self, *reported, sandbox=None):
        output = findings.parse(json.dumps(fixture.answer(*reported)))
        findings.check_coverage(output, self.packet['requirements'])
        before = copy.deepcopy(output)
        result = findings.post_process(output, self.packet, sandbox)
        self.assertEqual(output, before, 'the reported output must not be edited in place')
        return result

    def only(self, reported, **options):
        result = self.process(reported, **options)
        return result, result['findings'][0]

    def test_clean_review_requests_nothing(self):
        result = self.process()
        self.assertEqual(result['verdict'], 'no_changes_requested')
        self.assertEqual(result['findings'], [])
        self.assertEqual(result['counts']['reported'], 0)
        self.assertEqual(len(result['coverage']), 3)

    def test_verdict_follows_severity_and_confidence(self):
        for severity, confidence, verdict, state in (
                ('P0', 50, 'request_changes', 'pending'), ('P0', 100, 'request_changes', 'pending'),
                ('P1', 100, 'request_changes', 'pending'), ('P1', 75, 'request_changes', 'pending'),
                ('P1', 50, 'no_changes_requested', 'pending'),
                ('P2', 100, 'no_changes_requested', 'advisory'), ('P3', 100, 'no_changes_requested', 'advisory')):
            with self.subTest(severity=severity, confidence=confidence):
                result, finding = self.only(fixture.finding(severity=severity, confidence=confidence))
                self.assertEqual(result['verdict'], verdict)
                self.assertEqual(finding['requests_changes'], verdict == 'request_changes')
                self.assertEqual(finding['disposition']['state'], state)
                self.assertTrue(finding['quote_found'])

    def test_quote_must_be_in_the_named_packet_file(self):
        hold = 'internal/ledger/hold.go'
        found = {
            'code': {'source': 'code', 'file': hold, 'quote': 'return now <= h.Expiry'},
            'several lines': {'source': 'code', 'file': hold,
                              'quote': 'func (h Hold) Active(now int64) bool {\n\treturn now <= h.Expiry\n}'},
            'diff': {'source': 'diff', 'file': hold, 'quote': '+\treturn now <= h.Expiry'},
            'test': {'source': 'test', 'file': 'internal/ledger/hold_test.go', 'quote': 'Active(9)'},
            'test file called code': {'source': 'code', 'file': 'internal/ledger/hold_test.go', 'quote': 'Active(9)'},
            'spec': {'source': 'spec', 'file': 'spec.md', 'quote': 'no longer active at its expiry instant'},
            'plan': {'source': 'plan', 'file': 'plan.json', 'quote': '"expect": "a result"'},
            'unchanged file from reads': {'source': 'code', 'file': 'internal/ledger/ledger.go',
                                          'quote': 'Ledger holds balances'},
        }
        for label, evidence in found.items():
            with self.subTest(label):
                result, finding = self.only(fixture.finding(severity='P0', evidence=evidence))
                self.assertTrue(finding['quote_found'])
                self.assertEqual(result['verdict'], 'request_changes')
        invented = {
            'invented text': {'source': 'code', 'file': hold, 'quote': 'return now < h.Expiry + 1'},
            'different spacing': {'source': 'code', 'file': hold, 'quote': 'return now<=h.Expiry'},
            'different case': {'source': 'code', 'file': hold, 'quote': 'return now <= h.expiry'},
            'right text, other file': {'source': 'code', 'file': 'internal/render/render.go',
                                       'quote': 'return now <= h.Expiry'},
            'file not in the packet': {'source': 'code', 'file': 'main.go', 'quote': 'func main() {}'},
            'spec text named as code': {'source': 'code', 'file': 'spec.md', 'quote': 'expiry instant'},
            'code text named as spec': {'source': 'spec', 'file': 'spec.md', 'quote': 'return now <= h.Expiry'},
            'removed line absent from code': {'source': 'code', 'file': hold, 'quote': '+\treturn now'},
            'empty quote': {'source': 'code', 'file': hold, 'quote': ''},
            'blank quote': {'source': 'code', 'file': hold, 'quote': ' \n'},
        }
        for label, evidence in invented.items():
            with self.subTest(label):
                result, finding = self.only(fixture.finding(severity='P0', evidence=evidence, repro=fixture.REPRO),
                                            sandbox=sandbox('differ'))
                self.assertFalse(finding['quote_found'])
                self.assertFalse(finding['requests_changes'])
                self.assertEqual(finding['disposition'], {'state': 'declined', 'reason': 'quote_not_in_packet'})
                self.assertIsNone(finding['repro_result'], 'a dropped finding is not run')
                self.assertEqual(result['verdict'], 'no_changes_requested')
                self.assertEqual(result['counts']['dropped_quote'], 1)

    def test_unmet_requirement_needs_a_standing_finding(self):
        def verdict(*reported, result='not_met', **options):
            output = fixture.answer(*reported)
            output['coverage'][1]['result'] = result  # R2
            processed = findings.post_process(findings.parse(json.dumps(output)), self.packet,
                                              options.get('sandbox'))
            return processed['verdict'], processed['unresolved_requirements']

        invented = {'source': 'code', 'file': 'x.go', 'quote': 'nope'}
        self.assertEqual(verdict(), (None, ['R2']))
        self.assertEqual(verdict(fixture.finding(severity='P0', evidence=invented)), (None, ['R2']))
        self.assertEqual(verdict(fixture.finding(severity='P0', repro=fixture.REPRO), sandbox=sandbox('match')),
                         (None, ['R2']))
        self.assertEqual(verdict(fixture.finding(requirement='R1', severity='P2')), (None, ['R2']))
        # A finding that stands explains it, and severity decides as usual.
        self.assertEqual(verdict(fixture.finding(severity='P2')), ('no_changes_requested', []))
        # Requested changes are not downgraded.
        self.assertEqual(verdict(fixture.finding(requirement='R1')), ('request_changes', ['R2']))
        self.assertEqual(verdict(result='not_shown'), ('no_changes_requested', []))

    def test_dropped_finding_does_not_hide_a_real_one(self):
        result = self.process(
            fixture.finding(id='F1', severity='P0', evidence={'source': 'code', 'file': 'x.go', 'quote': 'nope'}),
            fixture.finding(id='F2', severity='P1', confidence=75))
        self.assertEqual(result['verdict'], 'request_changes')
        self.assertEqual(result['counts'], {'reported': 2, 'dropped_quote': 1, 'reproduced': 0,
                                            'not_reproduced': 0, 'repro_not_run': 0, 'requests_changes': 1})

    def test_repro_that_differs_from_the_expectation_is_reproduced(self):
        result, finding = self.only(fixture.finding(severity='P0', repro=fixture.REPRO), sandbox=sandbox('differ'))
        self.assertEqual(finding['repro_result'], 'reproduced')
        self.assertEqual(finding['disposition']['state'], 'pending')
        self.assertEqual(result['verdict'], 'request_changes')
        self.assertEqual(result['counts']['reproduced'], 1)

    def test_repro_that_matches_the_expectation_becomes_advisory(self):
        result, finding = self.only(fixture.finding(severity='P0', confidence=100, repro=fixture.REPRO),
                                    sandbox=sandbox('match'))
        self.assertEqual(finding['repro_result'], 'not_reproduced')
        self.assertEqual(finding['disposition'], {'state': 'advisory', 'reason': 'not_reproduced'})
        self.assertFalse(finding['requests_changes'])
        self.assertEqual(result['verdict'], 'no_changes_requested')
        self.assertEqual(result['counts']['not_reproduced'], 1)

    def test_only_a_build_verdict_with_exit_one_means_no_build(self):
        build = {'schema': 1, 'result': 'fail', 'reason': 'build_failed'}

        def command(body, exit_code):
            end = 'import os; os.kill(os.getpid(), 9)' if exit_code == -9 else f'raise SystemExit({exit_code})'
            return repro.command_sandbox([sys.executable, '-c', f'print({body!r}, flush=True); {end}'])

        result, finding = self.only(fixture.finding(repro=fixture.REPRO), sandbox=command(json.dumps(build), 1))
        self.assertEqual((result['verdict'], finding['repro_result']), ('request_changes', 'no_build'))
        self.assertEqual(result['counts']['reproduced'], 0)
        first = fix_round.collect_review('first', [None], [dict(result, status='reviewed', bead=None,
                                                               requirements=fixture.REQUIREMENTS)])
        self.assertEqual(first.findings[0]['reason'], 'no_build')
        for status, body in [(1, ''), (1, json.dumps(dict(build, reason='cleanup_failed'))),
                             (1, '{"reason":"cleanup_failed",' + json.dumps(build)[1:]),
                             (3, json.dumps(build)), (-9, json.dumps(build)), (0, json.dumps(build))]:
            with self.subTest(status=status, body=body), self.assertRaisesRegex(
                    findings.ReproFailed, f'exit status {status}' if status else 'verdict'):
                self.only(fixture.finding(repro=fixture.REPRO), sandbox=command(body, status))

    def test_candidate_timeout_or_kill_is_still_a_difference(self):
        # bench.py answers differ for both (see test_bench_oracle), not a process failure.
        cases = [fixture.finding(id=kind, repro=fixture.REPRO) for kind in ('timeout', 'killed')]
        results = self.process(*cases, sandbox=sandbox('differ'))
        self.assertEqual([f['repro_result'] for f in results['findings']], ['reproduced'] * 2)

    def test_sandbox_gets_only_findings_with_a_repro_and_a_real_quote(self):
        seen = []

        def recording(cases):
            seen.extend(cases)
            return {case['id']: 'differ' for case in cases}

        self.process(fixture.finding(id='F1', repro=fixture.REPRO), fixture.finding(id='F2'),
                     fixture.finding(id='F3', repro=fixture.REPRO,
                                     evidence={'source': 'code', 'file': 'x.go', 'quote': 'nope'}),
                     sandbox=recording)
        self.assertEqual(seen, [{'id': 'F1', **fixture.REPRO}])

    def test_without_a_sandbox_a_repro_is_recorded_as_not_run(self):
        result, finding = self.only(fixture.finding(severity='P0', repro=fixture.REPRO))
        self.assertEqual(finding['repro_result'], 'not_run')
        self.assertEqual(result['verdict'], 'request_changes')
        self.assertEqual(result['counts']['repro_not_run'], 1)

    def test_sandbox_failure_gives_no_verdict(self):
        for mode in ('fail', 'silent'):
            with self.subTest(mode), self.assertRaises(findings.ReproFailed):
                self.process(fixture.finding(severity='P0', repro=fixture.REPRO), sandbox=sandbox(mode))

    def test_sandbox_command_must_answer_every_case_with_a_known_result(self):
        cases = [{'id': 'F1', **fixture.REPRO}]
        self.assertEqual(sandbox('match')(cases), {'F1': 'match'})
        for label, code in {
            'unknown result': 'print(\'{"schema": 1, "results": {"F1": "pass"}}\')',
            'extra case': 'print(\'{"schema": 1, "results": {"F1": "match", "F2": "match"}}\')',
            'extra field': 'print(\'{"schema": 1, "results": {"F1": "match"}, "note": 1}\')',
            'not JSON': 'print("match")', 'nothing': 'pass', 'nonzero exit': 'raise SystemExit(1)',
            'slow': 'import time; time.sleep(30)',
        }.items():
            with self.subTest(label), self.assertRaises(repro.SandboxError):
                repro.command_sandbox([sys.executable, '-c', code], timeout=2)(cases)
        with self.assertRaises(repro.SandboxError):
            repro.command_sandbox(['/nonexistent/sandbox'])(cases)

    def test_routine_without_a_specific_fix_becomes_complex(self):
        for reported, fix, expected in (('Routine', '', 'Complex'), ('Routine', '  ', 'Complex'),
                                        ('Routine', 'Use <', 'Routine'), ('Difficult', '', 'Difficult'),
                                        ('Complex', '', 'Complex')):
            with self.subTest(reported=reported, fix=fix):
                _, finding = self.only(fixture.finding(fix_complexity=reported, specific_fix=fix))
                self.assertEqual(finding['fix_complexity'], expected)
                self.assertEqual(finding['fix_complexity_reported'], reported)


if __name__ == '__main__':
    unittest.main()
