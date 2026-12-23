"""Self-test: gate-canaries must catch a gate that always accepts or always refuses.

Set GATE_CANARIES_IMAGE to a factory image ID to include the Docker cases.
"""
from contextlib import redirect_stdout
from importlib.machinery import SourceFileLoader
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
loader = SourceFileLoader('gate_canaries', str(TESTS / 'gate-canaries'))
canaries = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(canaries)
import gate_canary_host_cases as host_cases  # noqa: E402  (gate-canaries sets the path)
import gate_canary_image_cases as image_cases  # noqa: E402

ACCEPTED, Case = canaries.ACCEPTED, canaries.Case
IMAGE = os.getenv('GATE_CANARIES_IMAGE')
ALL_CASES = canaries.image_cases(False) + canaries.COMPLETION_CASES + canaries.HOST_CASES


def failed(cases, outcomes):
    with redirect_stdout(io.StringIO()):
        return {name: wrong for _, name, wrong in canaries.report(cases, outcomes)}


class JudgeTests(unittest.TestCase):
    cases = [Case('gate', 'control', ACCEPTED), Case('gate', 'bad', 'right reason'),
             Case('gate', 'gap', 'future reason', 'F0', ACCEPTED)]
    good = {('gate', 'control'): ACCEPTED, ('gate', 'bad'): 'right reason', ('gate', 'gap'): ACCEPTED}

    def test_expected_outcomes_pass(self):
        self.assertEqual(failed(self.cases, self.good), {})

    def test_each_wrong_outcome_fails(self):
        for name, outcome, message in (
                ('control', 'right reason', 'expected'), ('bad', ACCEPTED, 'expected'),
                ('bad', 'another reason', 'expected'), ('bad', 'right reason and more', 'expected'),
                ('gap', 'future reason', 'move the case to closed'), ('gap', 'other reason', 'move the case to closed'),
                ('gap', 'no verdict: timeout', 'expected the known false pass')):
            with self.subTest(name=name, outcome=outcome):
                result = failed(self.cases, {**self.good, ('gate', name): outcome})
                self.assertEqual(list(result), [name])
                self.assertIn(message, result[name])

    def test_missing_or_unknown_case_fails(self):
        for key in self.good:
            outcomes = {k: v for k, v in self.good.items() if k != key}
            self.assertEqual(failed(self.cases, outcomes), {key[1]: canaries.NOT_RUN})
        self.assertIn('new', failed(self.cases, {**self.good, ('gate', 'new'): ACCEPTED}))

    def test_gate_needs_a_control_and_a_closed_refusal(self):
        for dropped in ('control', 'bad'):
            cases = [case for case in self.cases if case.name != dropped]
            outcomes = {k: v for k, v in self.good.items() if k[1] != dropped}
            self.assertEqual(list(failed(cases, outcomes)), ['*'])

    def test_skipped_missing_or_failing_host_test_is_not_a_pass(self):
        class Sample(unittest.TestCase):
            def test_skipped(self):
                self.skipTest('no Docker')

            def test_failing(self):
                self.fail('gate accepted it')

        with mock.patch.object(canaries, 'Sample', Sample, create=True), \
                mock.patch.dict('sys.modules', gate_canaries=canaries):
            for name, outcome in (('test_skipped', canaries.NOT_RUN), ('test_failing', 'no verdict'),
                                  ('test_missing', 'no verdict')):
                with self.subTest(name=name):
                    case = Case('gate', name, 'reason', test='gate_canaries.Sample.' + name)
                    self.assertTrue(canaries.host_outcome(case).startswith(outcome))

    def test_bad_image_argument_is_refused(self):
        for argv in ([], ['latest'], ['sha256:abc'], ['sha256:' + 'a' * 64, 'extra']):
            with self.subTest(argv=argv), mock.patch('sys.stderr', io.StringIO()):
                self.assertEqual(canaries.main(argv), 2)


class TableTests(unittest.TestCase):
    def test_every_written_case_is_listed_once(self):
        listed = [(case.gate, case.name) for case in ALL_CASES if not case.test and case.gate != 'installed-check']
        written = [(gate, name) for gate, cases in image_cases.CASES.items() for name in cases]
        written += [(gate, name) for gate, (_, cases) in host_cases.CASES.items() for name in cases]
        self.assertEqual(sorted(listed), sorted(written))
        keys = [(case.gate, case.name) for case in ALL_CASES]
        self.assertEqual(len(keys), len(set(keys)))

    def test_open_cases_name_an_audit_finding(self):
        for case in ALL_CASES:
            if case.today:
                self.assertRegex(case.audit, r'^F\d+$', case)
                self.assertNotEqual(case.today, case.want, case)

    def test_only_f1_and_its_side_effect_differ_on_the_old_check(self):
        old, new = canaries.image_cases(True), canaries.image_cases(False)
        changed = [(a.name, bool(a.today), bool(b.today)) for a, b in zip(old, new, strict=True) if a != b]
        self.assertEqual(changed, [('matches-checkout', True, False), ('no-test-added', False, False),
                                   ('baseline-skip-inserted', True, False), ('testmain-inserted', True, False)])


@unittest.skipUnless(IMAGE, 'set GATE_CANARIES_IMAGE for the Docker cases')
class StubGateTests(unittest.TestCase):
    """Replace one gate at a time and count what the canaries notice."""

    def assert_caught(self, cases, mode, outcomes):
        result = failed(cases, outcomes)
        if mode == 'accept':
            expected = {case.name for case in cases if case.want != ACCEPTED and not case.today}
        elif mode == 'refuse':
            expected = {case.name for case in cases if case.control}
        else:
            expected = {case.name for case in cases}
        self.assertTrue(expected)
        self.assertLessEqual(expected, result.keys())

    def test_image_gates(self):
        details, _ = canaries.run_in_image(IMAGE, [])
        cases = canaries.image_cases(details['hashes']['check'] == canaries.OLD_CHECK)
        gates = ['check-red', 'check-green', 'batch-rehearsal']
        if details['layout'] == 'option-c':
            cases += canaries.COMPLETION_CASES
            gates.append('completion')
        for gate in gates:
            mine = [case for case in cases if case.gate == gate]
            for mode in ('accept', 'refuse', 'nonsense'):
                with self.subTest(gate=gate, mode=mode):
                    _, outcomes = canaries.run_in_image(IMAGE, mine, {gate: mode})
                    self.assert_caught(mine, mode, outcomes)

    def test_image_without_gates_fails(self):
        with self.assertRaisesRegex(RuntimeError, 'expected one gate directory'):
            canaries.run_in_image(host_cases.publisher.pub.IMAGE, [])

    def check_host_gate(self, gate, mode):
        cases = [case for case in canaries.HOST_CASES if case.gate == gate]
        with mock.patch('sys.stderr', io.StringIO()):
            outcomes = canaries.run_host_cases(cases)
        self.assert_caught(cases, mode, outcomes)

    def test_preflight(self):
        with tempfile.TemporaryDirectory() as scratch:
            stub = Path(scratch)
            shutil.copy(host_cases.planner.PLANNER / 'catalog-batch.json', stub)
            refusal = 'print("preflight: {}", file=sys.stderr); sys.exit(2)'
            for mode, body in (('accept', 'print("[]")'),
                               ('refuse', refusal.format('plan must be a nonempty array of beads')),
                               ('nonsense', refusal.format('always refuses'))):
                (stub / 'preflight.py').write_text(f'import sys\n{body}\n')
                with self.subTest(mode=mode), mock.patch.object(host_cases.planner, 'PLANNER', stub):
                    self.check_host_gate('preflight', mode)

    def test_oracle(self):
        with tempfile.TemporaryDirectory() as scratch:
            stub = Path(scratch) / 'catalog.py'
            for mode, status, reason in (('accept', 0, 'pass'), ('refuse', 1, 'case_mismatch'),
                                         ('nonsense', 3, 'always_refuses')):
                verdict = json.dumps({'reason': reason, 'total': 1, 'passed': 1})
                stub.write_text(f'import sys\nprint({verdict!r})\nsys.exit({status})\n')
                with self.subTest(mode=mode), mock.patch.object(host_cases.oracle, 'RUNNER', stub):
                    self.check_host_gate('oracle', mode)

    def test_secret_scan(self):
        refused = host_cases.publisher.pub.Refused
        for mode, effect in (('accept', None), ('refuse', refused('secret_found')),
                             ('nonsense', refused('always_refuses'))):
            with self.subTest(mode=mode), mock.patch.object(host_cases.publisher.pub, 'scan', side_effect=effect):
                self.check_host_gate('secret-scan', mode)

    def test_publisher(self):
        for mode, reason, state in (('accept', 'pass', 'checked'),
                                    ('refuse', 'integration_failed', 'not_published'),
                                    ('nonsense', 'always_refuses', 'not_published')):
            with self.subTest(mode=mode), mock.patch.object(
                    host_cases.publisher.pub, 'run', return_value={'reason': reason, 'state': state}):
                self.check_host_gate('publisher', mode)


if __name__ == '__main__':
    unittest.main()
