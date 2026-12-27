"""Held-out suite generator and qualification. Run with CATALOG_ORACLE_DOCKER=1 for Docker cases.

Every suite here is generated or written for the test. None is the real suite.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / 'infra/oracle/catalog_suite.py'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    bytecode, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = bytecode
    return module


suite_tool = load('catalog_suite_under_test', TOOL)
oracle = load('catalog_oracle_under_test', ROOT / 'infra/oracle/catalog.py')
implementations = load('catalog_implementations_under_test', ROOT / 'infra/tests/catalog-batch/implementations.py')
INVALID = 'invalid catalog code: expected AA-123\n'
USAGE = 'usage: catalog-check CODE\n'


def run_tool(*args, timeout=30):
    result = subprocess.run([sys.executable, '-I', str(TOOL), *map(str, args)], capture_output=True, timeout=timeout)
    return result.returncode, result.stdout, result.stderr


class Model(unittest.TestCase):
    def test_single_code_usage_and_help(self):
        for args, want in (
            (['AB-123'], (0, 'AB-123\n', '')),
            (['ab-123'], (1, '', INVALID)),
            (['AB-123\n'], (1, '', INVALID)),
            ([''], (1, '', INVALID)),
            (['AB-１２３'], (1, '', INVALID)),
            (['--Batch'], (1, '', INVALID)),
            (['-h'], (1, '', INVALID)),
            ([], (2, '', USAGE)),
            (['AB-123', 'CD-456'], (2, '', USAGE)),
            (['--batch', 'AB-123'], (2, '', USAGE)),
            (['--help', '--batch'], (2, '', USAGE)),
            (['--help'], (0, 'usage: catalog-check CODE\n       catalog-check --batch\n', '')),
        ):
            with self.subTest(args=args):
                self.assertEqual(suite_tool.expected(args, 'ZZ-000\n'), want)

    def test_batch_records(self):
        for stdin, want in (
            ('', (0, '', '')),
            ('AB-123\nCD-456\n', (0, 'AB-123\nCD-456\n', '')),
            ('AB-123\r\nCD-456', (0, 'AB-123\nCD-456\n', '')),
            ('\n', (1, '', 'line 1: invalid catalog code ""\n')),
            ('AB-123\r', (1, '', 'line 1: invalid catalog code "AB-123\\r"\n')),
            ('\r\r\nAB-123\n', (1, 'AB-123\n', 'line 1: invalid catalog code "\\r"\n')),
            ('ZZ-000\r\nab-123\r\n\r\nAB-123\n AB-123 ', (1, 'ZZ-000\nAB-123\n', (
                'line 2: invalid catalog code "ab-123"\nline 3: invalid catalog code ""\n'
                'line 5: invalid catalog code " AB-123 "\n'))),
            ('"a\\b"\t\x01\x7f\n', (1, '', 'line 1: invalid catalog code "\\"a\\\\b\\"\\t\\x01\\x7f"\n')),
        ):
            with self.subTest(stdin=stdin):
                self.assertEqual(suite_tool.expected(['--batch'], stdin), want)

    def test_quoting_outside_the_model_is_refused(self):
        with self.assertRaises(ValueError):
            suite_tool.go_quote('Å')


class Generator(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)

    def test_writes_a_private_suite_and_prints_only_count_and_digest(self):
        suite = self.directory / 'suite.json'
        rc, stdout, stderr = run_tool('generate', suite)
        self.assertEqual((rc, stderr), (0, b''))
        self.assertRegex(stdout.decode(), r'\A\{"cases": \d+, "sha256": "[0-9a-f]{64}"\}\n\Z')
        printed = json.loads(stdout)
        self.assertEqual(suite.stat().st_mode & 0o777, 0o600)
        self.assertEqual(printed['sha256'], hashlib.sha256(suite.read_bytes()).hexdigest())
        # The evaluator's own parser accepts it, so it is within the 24-case and size limits.
        self.assertEqual(len(oracle.suite_cases(suite, printed['sha256'])), printed['cases'])
        self.assertEqual(os.listdir(self.directory), ['suite.json'])

    def test_refuses_an_existing_path_a_symlink_and_the_checkout(self):
        existing = self.directory / 'existing.json'
        existing.write_text('keep')
        link = self.directory / 'link.json'
        link.symlink_to(self.directory / 'target.json')
        inside = ROOT / 'infra/oracle/refused-suite.json'
        for output in (existing, link, inside, self.directory / 'missing/suite.json'):
            with self.subTest(output=output):
                rc, stdout, stderr = run_tool('generate', output)
                self.assertEqual((rc, stdout), (3, b''))
                self.assertTrue(stderr.startswith(b'catalog_suite: '))
        self.assertEqual(existing.read_text(), 'keep')
        self.assertFalse((self.directory / 'target.json').exists())
        self.assertFalse(inside.exists())

    def test_each_run_draws_new_cases(self):
        digests = {json.loads(run_tool('generate', self.directory / f'{n}.json')[1])['sha256'] for n in range(3)}
        self.assertEqual(len(digests), 3)

    def test_every_suite_covers_the_required_kinds_of_case(self):
        def batch(case):
            return case['args'] == ['--batch']

        def one_argument(case, status):
            return len(case['args']) == 1 and case['exit'] == status and case['args'][0] not in ('--batch', '--help')

        kinds = {
            'legacy valid': lambda c: one_argument(c, 0) and c['stdout'] == c['args'][0] + '\n',
            'legacy invalid': lambda c: one_argument(c, 1) and not c['args'][0].startswith('-'),
            'usage: no arguments': lambda c: c['args'] == [] and c['exit'] == 2,
            'usage: several codes': lambda c: len(c['args']) > 1 and c['exit'] == 2 and '--' not in ''.join(c['args']),
            'usage: batch with extra': lambda c: c['args'][:1] == ['--batch'] and len(c['args']) == 2 and c['stdin'],
            'usage: help with extra': lambda c: c['args'][:1] == ['--help'] and len(c['args']) == 2,
            'near-miss batch case': lambda c: one_argument(c, 1) and c['args'][0].lower() == '--batch',
            'near-miss batch prefix': lambda c: one_argument(c, 1) and c['args'][0].startswith('--batch'),
            'near-miss help case': lambda c: one_argument(c, 1) and c['args'][0].lower() == '--help',
            'near-miss help alias': lambda c: one_argument(c, 1) and c['args'][0] in ('-h', '-help', 'help'),
            'help': lambda c: c['args'] == ['--help'] and c['exit'] == 0,
            'batch empty': lambda c: batch(c) and c['stdin'] == '',
            'batch valid in order': lambda c: batch(c) and c['exit'] == 0 and len(set(c['stdout'].split())) > 1,
            'batch CRLF': lambda c: batch(c) and c['exit'] == 0 and '\r\n' in c['stdin'],
            'batch mixed': lambda c: batch(c) and c['stdout'] and c['stderr'].count('\n') > 1,
            'batch blank': lambda c: batch(c) and 'invalid catalog code ""\n' in c['stderr'],
            'batch unterminated': lambda c: batch(c) and c['stdout'] and not c['stdin'].endswith(('\n', '\r')),
            'batch unterminated CR': lambda c: batch(c) and c['stdin'].endswith('\r'),
            'batch quoting': lambda c: batch(c) and '\\"' in c['stderr'] and '\\\\' in c['stderr'],
        }
        rng = secrets.SystemRandom()
        for _ in range(200):
            cases = suite_tool.generate(rng)
            self.assertLessEqual(len(cases), 24)
            self.assertLessEqual(len(json.dumps(cases)), 128 * 1024)
            missing = [kind for kind, matches in kinds.items() if not any(matches(case) for case in cases)]
            self.assertEqual(missing, [])

    @unittest.skipUnless(shutil.which('go'), 'needs a host Go toolchain')
    def test_model_agrees_with_the_fixture_and_every_suite_catches_every_fault(self):
        env = dict(os.environ, GOTOOLCHAIN='local', GOENV='off', GOWORK='off', GOPROXY='off',
                   GOSUMDB='off', GOFLAGS='', CGO_ENABLED='0')
        good = implementations.reference()
        variants = {'reference': good, 'seed': implementations.seed()}
        variants.update((name, implementations.faulty(name, good)) for name in implementations.CLI_FAULTS)
        for name, files in variants.items():
            source = self.directory / f'{name}-source'
            source.mkdir()
            for path, body in files.items():
                if not path.endswith('_test.go'):
                    (source / path).write_bytes(body)
            subprocess.run(['go', 'build', '-o', self.directory / name, '.'], cwd=source, env=env,
                           check=True, capture_output=True, timeout=120)

        def passes(name, cases):
            for case in cases:
                run = subprocess.run([self.directory / name, *case['args']], input=case['stdin'].encode(),
                                     capture_output=True, timeout=10)
                if (run.returncode, run.stdout, run.stderr) != (
                        case['exit'], case['stdout'].encode(), case['stderr'].encode()):
                    return False
            return True

        rng = secrets.SystemRandom()
        for _ in range(8):
            cases = suite_tool.generate(rng)
            self.assertTrue(passes('reference', cases))
            self.assertEqual([name for name in variants if name != 'reference' and passes(name, cases)], [])


class Verdicts(unittest.TestCase):
    """How qualify reads the oracle's verdicts. The oracle and the candidates are stubbed."""
    PASS = (0, {'reason': 'pass', 'total': 24, 'base_built': True})
    CAUGHT = (1, {'reason': 'case_mismatch'})

    def qualify(self, verdicts, jobs=2):
        def stub(_suite, _digest, _bundle, _base, candidate):
            verdict = verdicts[candidate]
            return verdict() if callable(verdict) else verdict

        candidates = (Path('unused.bundle'), 'seed', {name: name for name in verdicts})
        with mock.patch.object(suite_tool, 'build_candidates', return_value=candidates), \
                mock.patch.object(suite_tool, 'oracle', stub), mock.patch.object(suite_tool.sys, 'stderr'):
            return suite_tool.qualify(Path('unused.json'), '0' * 64, jobs)

    def test_only_a_wrong_answer_counts_as_catching_a_fault(self):
        rc, report = self.qualify({'reference': self.PASS, 'a': self.CAUGHT})
        self.assertEqual((rc, report['reason'], report['faults']),
                         (0, 'qualified', {'total': 1, 'caught': 1, 'uncaught': []}))
        rc, report = self.qualify({'reference': self.PASS, 'a': self.CAUGHT, 'b': (3, {'reason': 'infra_error'}),
                                   'c': (1, {'reason': 'case_timeout'}), 'd': self.PASS,
                                   'e': (1, {'reason': 'build_failed'})})
        self.assertEqual((rc, report['reason']), (3, 'oracle_refused'), report)
        self.assertEqual(report['oracle_reasons'], ['build_failed', 'case_timeout', 'infra_error'])
        self.assertEqual(report['faults'], {'total': 5, 'caught': 1, 'uncaught': ['d']})

    def test_reference_failures(self):
        for verdict, want in (
            ((1, {'reason': 'case_mismatch', 'total': 24}), (1, 'reference_failed', 'case_mismatch', None)),
            ((1, {'reason': 'suite_not_discriminating', 'total': 24}), (1, 'seed_passes', 'pass', False)),
            # The host can cause these, so they say nothing about the model or the fixture.
            ((1, {'reason': 'case_timeout', 'total': 24}), (3, 'oracle_refused', 'case_timeout', None)),
            ((1, {'reason': 'case_killed', 'total': 24}), (3, 'oracle_refused', 'case_killed', None)),
            ((3, {'reason': 'infra_error'}), (3, 'oracle_refused', 'infra_error', None)),
            ((0, {'reason': 'pass', 'total': 24}), (3, 'oracle_refused', 'pass', None)),
        ):
            with self.subTest(verdict=verdict):
                rc, report = self.qualify({'reference': verdict})
                self.assertEqual((rc, report['reason'], report['reference'], report['seed_fails']), want)
                self.assertEqual(report['faults'], {'total': 0, 'caught': 0, 'uncaught': []})

    def test_interrupt_starts_no_queued_oracle_run(self):
        started, lock, in_flight = [], threading.Lock(), threading.Event()

        def slow():
            with lock:
                started.append(1)
                if len(started) == 2:
                    in_flight.set()
            threading.Event().wait(0.3)
            return self.CAUGHT

        def interrupted(_runs):
            self.assertTrue(in_flight.wait(10))
            raise KeyboardInterrupt

        faults = [f'fault-{n}' for n in range(8)]
        with mock.patch.object(suite_tool, 'as_completed', interrupted), self.assertRaises(KeyboardInterrupt):
            self.qualify({'reference': self.PASS, **dict.fromkeys(faults, slow)})
        self.assertEqual(len(started), 2)


@unittest.skipUnless(os.getenv('CATALOG_ORACLE_DOCKER') == '1', 'opt-in Docker canaries')
class Qualification(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.suite = Path(temp.name) / 'suite.json'

    def write(self, *invocations):
        cases = []
        for args, stdin in invocations:
            status, stdout, stderr = suite_tool.expected(args, stdin)
            cases.append({'args': args, 'stdin': stdin, 'exit': status, 'stdout': stdout, 'stderr': stderr})
        self.suite.touch(mode=0o600)
        self.suite.write_text(json.dumps(cases))
        return cases

    def qualify(self, digest=None):
        digest = digest or hashlib.sha256(self.suite.read_bytes()).hexdigest()
        rc, stdout, _ = run_tool('qualify', '--suite-sha256', digest, self.suite, timeout=1500)
        return rc, json.loads(stdout)

    def test_generated_suite_qualifies_without_showing_a_case(self):
        rc, stdout, _ = run_tool('generate', self.suite)
        self.assertEqual(rc, 0)
        rc, report = self.qualify(json.loads(stdout)['sha256'])
        total = len(implementations.CLI_FAULTS)
        self.assertEqual((rc, report['reason'], report['reference'], report['seed_fails']),
                         (0, 'qualified', 'pass', True), report)
        self.assertEqual(report['faults'], {'total': total, 'caught': total, 'uncaught': []})
        self.assertEqual(set(report), {'schema', 'suite_sha256', 'total', 'reference', 'seed_fails', 'faults', 'reason'})
        for case in json.loads(self.suite.read_text()):
            for text in (*case['args'], case['stdin'], case['stderr']):
                if len(text) > 8:
                    self.assertNotIn(text, json.dumps(report))

    def test_suite_that_misses_faults_is_not_qualified(self):
        self.write((['--help'], ''), (['--batch'], 'AB-123\n'))
        rc, report = self.qualify()
        self.assertEqual((rc, report['reason'], report['seed_fails']), (1, 'faults_uncaught', True), report)
        self.assertIn('batch-skips-blank', report['faults']['uncaught'])
        self.assertNotIn('help-omits-batch', report['faults']['uncaught'])
        self.assertEqual(report['faults']['caught'] + len(report['faults']['uncaught']), report['faults']['total'])

    def test_suite_the_seed_passes_is_not_qualified(self):
        self.write((['AB-123'], ''), ([], ''))
        rc, report = self.qualify()
        self.assertEqual((rc, report['reason'], report['seed_fails']), (1, 'seed_passes', False), report)

    def test_suite_that_rejects_the_reference_is_not_qualified(self):
        cases = self.write((['--help'], ''))
        cases[0]['stdout'] = 'usage: catalog-check CODE\n'
        self.suite.write_text(json.dumps(cases))
        rc, report = self.qualify()
        self.assertEqual((rc, report['reason'], report['reference']), (1, 'reference_failed', 'case_mismatch'), report)

    def test_unapproved_suite_is_refused(self):
        self.write((['--help'], ''))
        rc, report = self.qualify('1' * 64)
        self.assertEqual((rc, report['reason'], report['reference']), (3, 'oracle_refused', 'suite_mismatch'), report)


if __name__ == '__main__':
    unittest.main()
