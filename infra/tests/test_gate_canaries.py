"""Self-test: gate-canaries must catch a gate that always accepts or always refuses.

Set GATE_CANARIES_IMAGE to a factory image ID to include the Docker cases.
"""
from contextlib import nullcontext, redirect_stdout
from hashlib import sha256
from importlib.machinery import SourceFileLoader
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

TESTS = Path(__file__).resolve().parent
loader = SourceFileLoader('gate_canaries', str(TESTS / 'gate-canaries'))
canaries = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(canaries)
import gate_canary_batch_cases as batch_cases  # noqa: E402  (gate-canaries sets the path)
import gate_canary_host_cases as host_cases  # noqa: E402
import gate_canary_image_cases as image_cases  # noqa: E402

ACCEPTED, Case = canaries.ACCEPTED, canaries.Case
IMAGE = os.getenv('GATE_CANARIES_IMAGE')
ALL_CASES = (canaries.image_cases(False) + canaries.completion_cases() + canaries.batch_cases()
             + canaries.HOST_CASES)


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
                ('gap', 'no verdict: timeout', 'expected the known false pass'),
                ('gap', 'host test failed: AssertionError', 'expected the known false pass')):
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

            @unittest.expectedFailure
            def test_expected_failure(self):
                self.fail('gate accepted it')

            @unittest.expectedFailure
            def test_unexpected_success(self):
                pass

            def test_passing(self):
                pass

        with mock.patch.object(canaries, 'Sample', Sample, create=True), \
                mock.patch.dict('sys.modules', gate_canaries=canaries):
            for name, outcome in (('test_skipped', canaries.NOT_RUN), ('test_failing', 'host test failed'),
                                  ('test_expected_failure', 'host test failed'),
                                  ('test_unexpected_success', 'host test failed'),
                                  ('test_missing', 'no verdict'), ('test_passing', 'reason')):
                with self.subTest(name=name):
                    case = Case('gate', name, 'reason', test='gate_canaries.Sample.' + name)
                    self.assertTrue(canaries.host_outcome(case).startswith(outcome))

    def test_receipt_records_every_case_and_marks_the_old_gate_smoke_test_only(self):
        cases = [Case('check-red', 'gap', 'reason', 'F3', ACCEPTED), Case('batch-red', 'gap', 'reason', 'F3', ACCEPTED),
                 Case('batch-red', 'bad', 'reason'), Case('batch-red', 'lost', 'reason')]
        outcomes = {('check-red', 'gap'): ACCEPTED, ('batch-red', 'gap'): ACCEPTED, ('batch-red', 'bad'): ACCEPTED}
        failures = [('batch-red', 'bad', 'wrong'), ('batch-red', 'lost', canaries.NOT_RUN)]
        record = canaries.receipt('sha256:' + 'a' * 64, 'option-c', {'check': 'b' * 64}, None, cases, outcomes,
                                  failures, ('d' * 40, ''))
        self.assertEqual([(row['gate'], row['case'], row['outcome'], row['ok'], row['smoke_test_only'])
                          for row in record['cases']],
                         [('check-red', 'gap', ACCEPTED, True, True), ('batch-red', 'gap', ACCEPTED, True, False),
                          ('batch-red', 'bad', ACCEPTED, False, False),
                          ('batch-red', 'lost', canaries.NOT_RUN, False, False)])
        self.assertEqual((record['total'], record['open'], record['failed'], record['passed']), (4, 2, 2, False))
        self.assertEqual(record['gate_hashes'], {'check': 'b' * 64})

    def test_receipt_that_cannot_be_written_is_refused_before_any_case_runs(self):
        with tempfile.NamedTemporaryFile() as existing, mock.patch('sys.stderr', io.StringIO()), \
                mock.patch.object(canaries, 'run_in_image') as ran, \
                mock.patch.object(canaries.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)):
            self.assertEqual(canaries.main(['sha256:' + 'a' * 64, existing.name]), 2)
        ran.assert_not_called()

    def test_receipt_in_a_directory_that_takes_no_file_is_refused_before_any_case_runs(self):
        if os.geteuid() == 0:
            self.skipTest('root can write anywhere')
        with tempfile.TemporaryDirectory() as scratch, mock.patch('sys.stderr', io.StringIO()), \
                mock.patch.object(canaries, 'run_in_image') as ran, \
                mock.patch.object(canaries.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)):
            os.chmod(scratch, 0o500)
            self.assertEqual(canaries.main(['sha256:' + 'a' * 64, scratch + '/receipt.json']), 2)
        ran.assert_not_called()

    def test_run_prints_batch_hashes_and_names_the_commit_it_started_on(self):
        hashes = {'check': 'b' * 64, 'check-batch': 'c' * 64, 'verification.sh': ''}
        files = {'pilot-workflow/batch-stage': 'd' * 64, 'bead_judge/judge.py': 'e' * 64}
        real = subprocess.run

        def without_docker(command, **options):
            return subprocess.CompletedProcess(command, 0) if command[0] == 'docker' else real(command, **options)

        def image(image_id, cases, stubs=None, batch=False):
            return ({'files': files} if batch else {'layout': 'option-c', 'hashes': hashes}), {}

        # An edit to a file that was already changed, tracked or not, leaves the commit and the status alone.
        for moved in ('', 'commit', 'tracked.txt', 'untracked.txt'):
            with self.subTest(moved=moved), tempfile.TemporaryDirectory() as scratch:
                tested, other = Path(scratch) / 'tested', Path(scratch) / 'other'

                def git(repository, *args):
                    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
                    env.update({f'GIT_{who}_{key}': value for who in ('AUTHOR', 'COMMITTER')
                                for key, value in (('NAME', 't'), ('EMAIL', 't@example.invalid'))})
                    return real(['git', '-C', str(repository), *args], env=env, capture_output=True, text=True,
                                check=True).stdout.strip()

                for repository in (tested, other):
                    repository.mkdir()
                    git(repository, 'init', '-q')
                    (repository / 'tracked.txt').write_text('committed')
                    git(repository, 'add', '.')
                    git(repository, 'commit', '-q', '-m', repository.name)
                dirty = moved.endswith('.txt')
                if dirty:
                    for name in ('tracked.txt', 'untracked.txt'):
                        (tested / name).write_text('changed before')
                started = git(tested, 'rev-parse', 'HEAD')

                def host(cases):
                    before = git(tested, 'status', '--porcelain')
                    if dirty:
                        (tested / moved).write_text('changed during')
                        self.assertEqual(git(tested, 'status', '--porcelain'), before)
                    elif moved:
                        git(tested, 'commit', '-q', '--allow-empty', '-m', 'moved')
                    return {}

                output, destination = io.StringIO(), tested / 'receipt.json'
                with mock.patch.multiple(canaries, ROOT=tested, run_in_image=image, run_host_cases=host,
                                         report=lambda cases, outcomes: [],
                                         compare_with_checkout=lambda hashes: ACCEPTED,
                                         compare_batch_with_checkout=lambda files: ACCEPTED), \
                        mock.patch.object(canaries.subprocess, 'run', without_docker), \
                        mock.patch.dict(os.environ, GIT_DIR=str(other / '.git')), redirect_stdout(output):
                    status = canaries.main(['sha256:' + 'a' * 64, str(destination)])
                record = json.loads(destination.read_text())
                self.assertEqual(record['checkout'], {'commit': started, 'clean': not dirty})
                self.assertEqual((status, record['passed']), (int(bool(moved)), not moved))
                for name, value in files.items():
                    self.assertIn(f'  /opt/factory/{name} {value}\n', output.getvalue())

    def test_batch_image_that_differs_from_the_checkout_is_named(self):
        files = {name: sha256((canaries.ROOT / path).read_bytes()).hexdigest()
                 for name, path in canaries.BATCH_PROGRAMS.items()}
        outcome = canaries.compare_batch_with_checkout({**files, 'bead_judge/old.sh': 'f' * 64})
        self.assertTrue(outcome.startswith('differs: '), outcome)
        for name in ('bead_judge/judge.py', 'bead_judge/old.sh', 'planner/preflight.py'):
            self.assertIn(name, outcome)
        self.assertNotIn('batch-stage', outcome)

    def test_bad_image_argument_is_refused(self):
        for argv in ([], ['latest'], ['sha256:abc'], ['sha256:' + 'a' * 64, 'receipt', 'extra']):
            with self.subTest(argv=argv), mock.patch('sys.stderr', io.StringIO()):
                self.assertEqual(canaries.main(argv), 2)


class SingleBeadGateTests(unittest.TestCase):
    """The canaries read exit status, result and reason apart, so no refusal can pass for "no verdict"."""

    def outcome(self, status, result, reason):
        with tempfile.TemporaryDirectory() as scratch:
            run = object.__new__(image_cases.PilotRun)
            run.dir, run.base = Path(scratch), 'a' * 40
            run.tests = run.implementation = run.dir
            run.artifacts.mkdir()
            gate, record = run.dir / 'gate', json.dumps({'stage': 'green', 'result': result, 'reason': reason})
            gate.write_text(f"#!/bin/sh\necho '{record}' > artifacts/green.json\n"
                            f"echo 'pilot green: {reason}' >&2\nexit {status}\n")
            gate.chmod(0o755)
            run.gates = {'check-green': str(gate)}
            with mock.patch.object(image_cases, 'command', return_value='a' * 40):
                return run.gate('green')

    def test_exit_status_result_and_reason_must_all_match(self):
        want = canaries.no_verdict('the approved base fails too: Go test suite failed')
        case = Case('check-green', 'go-fails', want)
        self.assertEqual(canaries.problem(case, self.outcome(*want)), '')
        self.assertEqual(self.outcome(1, 'fail', want[2]), want[2])
        for status, result, reason in ((1, 'fail', want[2]), (1, 'fail', f'infrastructure: {want[2]}'),
                                       (1, 'fail', str(want)), (1, 'infrastructure', want[2]),
                                       (3, 'fail', want[2]), (3, 'infrastructure', 'another reason')):
            with self.subTest(status=status, result=result, reason=reason):
                # A shell word in single quotes cannot hold one.
                self.assertTrue(canaries.problem(case, self.outcome(status, result, reason.replace("'", ''))))


class TableTests(unittest.TestCase):
    def test_every_written_case_is_listed_once(self):
        listed = [(case.gate, case.name) for case in ALL_CASES if not case.test and case.gate != 'installed-check']
        written = [(gate, name) for gate, cases in image_cases.CASES.items() for name in cases]
        written += [(gate, name) for gate, cases in batch_cases.CASES.items() for name in cases]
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
        self.assertEqual([name for name, was_open, _ in changed if was_open],
                         ['matches-checkout', 'baseline-skip-inserted', 'testmain-inserted', 'planted-build-cache',
                          'planted-program', 'planted-build-cache', 'planted-program', 'repository-in-tmp',
                          'planted-repository-in-tmp'])
        self.assertEqual([name for name, was_open, _ in changed if not was_open],
                         ['no-test-added', 'go-fails', 'go-fails-after-a-passing-test',
                          'go-fails-after-a-wrong-failure', 'no-room-for-the-base', 'test-log-is-a-directory',
                          'go-fails', 'go-fails-at-the-build', 'build-cannot-write', 'go-fails-at-a-probe',
                          'test-log-is-a-directory', 'error-log-is-read-only', 'repository-in-tmp-wrong-alias'])
        self.assertFalse(any(still_open for _, _, still_open in changed))

    def test_only_known_images_are_excused_at_completion(self):
        def still_open(verification):
            return [case.name for case in canaries.completion_cases(verification) if case.today]

        old, unbound = canaries.UNBOUND_VERIFICATIONS
        f10 = ['manifest-task-changed', 'manifest-base-changed']
        self.assertEqual(old, canaries.OLD_VERIFICATION)
        self.assertEqual(unbound, sha256((canaries.ROOT / 'infra/option-c/verification.sh').read_bytes()).hexdigest())
        self.assertEqual(still_open(old), [*f10, 'forged-green-record'])
        self.assertEqual(still_open(unbound), f10)
        # The batch image, or one that nobody has seen.
        batch = sha256((canaries.ROOT / 'infra/pilot-profile/v2/verification.sh').read_bytes()).hexdigest()
        self.assertEqual([still_open(batch), still_open('')], [[], []])


class StubChecks(unittest.TestCase):
    """Check what the canaries notice when one gate is replaced by a stub."""

    @staticmethod
    def real_verdict(outcome):
        return not outcome.startswith((canaries.NOT_RUN, 'no verdict', 'inconsistent'))

    # batch-rehearsal good-pair needs an accepted red before green; a refusing stub cannot get there.
    BATCH_REHEARSAL_STUB_CASES = ('empty-commit', 'testmain-new-file', 'stateful-golden')

    def detection_cases(self, cases, mode):
        if mode == 'accept':
            return [case for case in cases if case.want != ACCEPTED and not case.today]
        if mode == 'refuse':
            if cases and cases[0].gate == 'batch-rehearsal':
                return [case for case in cases if case.name in self.BATCH_REHEARSAL_STUB_CASES]
            return [case for case in cases if case.control]
        if cases and cases[0].gate == 'batch-rehearsal':
            return [case for case in cases if case.name in self.BATCH_REHEARSAL_STUB_CASES]
        return list(cases)

    def assert_image_stub_cases(self, cases, mode, outcomes, stub_answer):
        self.assertEqual(outcomes.keys(), {(case.gate, case.name) for case in cases}, 'incomplete results')
        caught = failed(cases, outcomes)
        detect = self.detection_cases(cases, mode)
        self.assertTrue(detect, f'no stub detection cases for {cases[0].gate}/{mode}')
        for case in detect:
            outcome = outcomes[case.gate, case.name]
            self.assertTrue(self.real_verdict(outcome), f'{case.name}: {outcome}')
            self.assertIn(case.name, caught, f'{mode} stub not caught')
            if mode == 'accept':
                self.assertEqual(outcome, ACCEPTED)
            else:
                self.assertIn(stub_answer, outcome)
        for case in cases:
            if case.control and mode == 'accept':
                outcome = outcomes[case.gate, case.name]
                self.assertTrue(self.real_verdict(outcome), outcome)
                self.assertFalse(canaries.problem(case, outcome), outcome)
                self.assertNotIn(case.name, caught)
            if (case.want != ACCEPTED and not case.today and not case.control and mode == 'accept'
                    and self.real_verdict(outcomes[case.gate, case.name])):
                outcome = outcomes[case.gate, case.name]
                self.assertEqual(outcome, ACCEPTED)
                self.assertIn(case.name, caught)
            if (case.today or mode == 'accept' or case.want == ACCEPTED or case.control
                    or case in detect):
                continue
            outcome = outcomes[case.gate, case.name]
            if not self.real_verdict(outcome):
                continue
            if mode == 'refuse' and outcome == case.want:
                continue
            self.assertIn(case.name, caught)
            if mode == 'nonsense':
                self.assertIn(stub_answer, outcome)

    def assert_caught(self, cases, mode, outcomes, answered):
        """`answered` tells an answer from the stub apart from a case that never got one."""
        self.assertEqual(outcomes.keys(), {(case.gate, case.name) for case in cases}, 'incomplete results')
        if mode == 'accept':
            expected = [case for case in cases if case.want != ACCEPTED and not case.today]
        elif mode == 'refuse':
            expected = [case for case in cases if case.control]
        else:
            expected = cases
        self.assertTrue(expected)
        caught = failed(cases, outcomes)
        for case in expected:
            outcome = outcomes[case.gate, case.name]
            self.assertIn(case.name, caught, f'{mode} stub not caught')
            self.assertTrue(answered(outcome), f'{case.name} got no answer from the stub: {outcome}')

    def check_host_gate(self, gate, mode, stub_calls):
        """`stub_calls` returns how often the stub has run so far."""
        cases = [case for case in canaries.HOST_CASES if case.gate == gate]
        outcomes = {}
        for case in cases:
            before = stub_calls()
            with mock.patch('sys.stderr', io.StringIO()):
                outcomes.update(canaries.run_host_cases([case]))
            self.assertGreater(stub_calls(), before, f'{case.name} never ran the stub: {outcomes}')
        self.assert_caught(cases, mode, outcomes,
                           lambda outcome: not outcome.startswith((canaries.NOT_RUN, 'no verdict')))

    def check_preflight_stubs(self, *stubs):
        with tempfile.TemporaryDirectory() as scratch:
            stub, calls = Path(scratch), Path(scratch) / 'calls'
            shutil.copy(host_cases.planner.PLANNER / 'catalog-batch.json', stub)
            calls.touch()
            for mode, body in stubs:
                (stub / 'preflight.py').write_text(
                    f'import sys\nwith open({str(calls)!r}, "a") as log: log.write("x")\n{body}\n')
                with self.subTest(mode=mode, body=body), mock.patch.object(host_cases.planner, 'PLANNER', stub):
                    self.check_host_gate('preflight', mode, lambda: calls.stat().st_size)


    def check_schema2_stubs(self, *stubs):
        """Replace only validate_schema2, which both planner scripts call."""
        with tempfile.TemporaryDirectory() as scratch:
            planner, calls = Path(scratch) / 'planner', Path(scratch) / 'calls'
            shutil.copytree(host_cases.schema2.PLANNER, planner, ignore=shutil.ignore_patterns('__pycache__'))
            calls.touch()
            source = (planner / 'preflight.py').read_text()
            self.assertEqual(source.count('\ndef main():'), 1)
            for mode, body in stubs:
                stub = ('\ndef validate_schema2(args, draft, checkout, plan_sha256):\n'
                        f'    with open({str(calls)!r}, "a") as log: log.write("x")\n    {body}\n\n')
                (planner / 'preflight.py').write_text(source.replace('\ndef main():', stub + '\ndef main():'))
                with self.subTest(mode=mode), mock.patch.object(host_cases.schema2, 'PLANNER', planner):
                    self.check_host_gate('preflight-schema2', mode, lambda: calls.stat().st_size)


def preflight_refusal(reason):
    return f'print({"preflight: " + reason!r}, file=sys.stderr); sys.exit(2)'


class OfflineStubTests(StubChecks):
    def test_preflight(self):
        self.check_preflight_stubs(('accept', 'print("[]")'),
                                   ('refuse', preflight_refusal('plan must be a nonempty array of beads')),
                                   ('nonsense', preflight_refusal('always refuses')))

    def test_preflight_schema2(self):
        # The planner fills in cli_changes, and one reused test reads it from the accepted plan.
        accept = "return {**draft, 'beads': [{'cli_changes': [], **b} for b in draft['beads']]}, {}, []"
        self.check_schema2_stubs(('accept', accept),
                                 ('refuse', "raise ValueError('ready plan requires 1 to 6 beads')"),
                                 ('nonsense', "raise ValueError('always refuses')"))

    def test_publisher_batch(self):
        for mode, reason, state in (('accept', 'pass', 'checked'),
                                    ('refuse', 'invalid_plan', 'not_published'),
                                    ('nonsense', 'always_refuses', 'not_published')):
            with self.subTest(mode=mode), mock.patch.object(
                    host_cases.publisher.pub, 'run', return_value={'reason': reason, 'state': state}) as stub:
                self.check_host_gate('publisher-batch', mode, lambda: stub.call_count)

    def test_wrong_preflight_reason_with_the_expected_words_is_caught(self):
        # Contains every substring that test_planner_preflight.py looks for.
        self.check_preflight_stubs(('nonsense', preflight_refusal(
            "unexpected failure: context, files, invalid file path, symlink, not a file, file and directory, cycle, "
            "unknown dependency, duplicate bead, unordered overlap, duplicate file path, "
            "duplicate JSON key: 'files', duplicate JSON key: 'needs'")))

    def test_missing_answers_are_not_detected_faults(self):
        cases = [case for case in canaries.HOST_CASES if case.gate == 'preflight']
        keys = [(case.gate, case.name) for case in cases]
        for mode in ('accept', 'refuse', 'nonsense'):
            for outcomes, message in (({}, 'incomplete results'),
                                      (dict.fromkeys(keys, canaries.NOT_RUN), 'no answer'),
                                      (dict.fromkeys(keys, 'no verdict: RuntimeError'), 'no answer')):
                with self.subTest(mode=mode, message=message), self.assertRaisesRegex(AssertionError, message):
                    self.assert_caught(cases, mode, outcomes,
                                       lambda outcome: not outcome.startswith((canaries.NOT_RUN, 'no verdict')))

    def test_unreachable_stub_is_not_a_detected_fault(self):
        for mode in ('accept', 'refuse', 'nonsense'):
            # An error and a failed assertion, neither of them from the gate.
            for error in (RuntimeError, AssertionError):
                with self.subTest(mode=mode, error=error), \
                        mock.patch.object(host_cases.planner.PlannerPreflightTests, 'run_preflight',
                                          side_effect=error('fixture failed')), \
                        self.assertRaisesRegex(AssertionError, 'never ran the stub'):
                    self.check_host_gate('preflight', mode, lambda: 0)


class HostOutcomeTests(unittest.TestCase):
    """A gate whose exit status, state or output contradicts its reason has not given that answer."""

    def test_preflight_must_return_the_planned_path(self):
        for name, path in (('protected-path:go.mod', 'go.mod'), ('risk:go.mod', 'go.mod')):
            pack = {'id': 'A', 'files': [path], 'risk': {'tier': 'routine', 'flags': []}}
            for packs, consistent in (([pack], True), ([], False), ([{**pack, 'files': []}], False),
                                      ([{**pack, 'files': ['other.go']}], False), ([{**pack, 'id': 'B'}], False),
                                      ([pack, pack], False)):
                result = subprocess.CompletedProcess([], 0, json.dumps(packs), '')
                with self.subTest(name=name, packs=packs), mock.patch.object(
                        host_cases.planner.PlannerPreflightTests, 'run_preflight', return_value=result):
                    outcome = host_cases.observe('preflight', name)
                    self.assertEqual(outcome.startswith('inconsistent preflight'), not consistent, outcome)

    def test_oracle_status_must_match_the_reason(self):
        for status, reason, stderr, expected in (
                (3, 'invalid_bundle', b'', 'invalid_bundle'), (0, 'pass', b'', ACCEPTED),
                (0, 'invalid_bundle', b'', 'inconsistent'), (1, 'invalid_bundle', b'', 'inconsistent'),
                (3, 'invalid_bundle', b'trace', 'inconsistent'), (3, 'pass', b'', 'inconsistent')):
            with self.subTest(status=status, reason=reason, stderr=stderr), \
                    mock.patch.object(host_cases.oracle, 'approved', return_value=()), \
                    mock.patch.object(host_cases.oracle, 'run_oracle',
                                      return_value=(status, {'reason': reason}, stderr)):
                self.assertEqual(host_cases.oracle_empty_bundle(mock.MagicMock()).split(' ')[0], expected)

    def test_publisher_state_must_match_the_reason(self):
        for reason, state, expected in (
                ('invalid_bundle', 'not_published', 'invalid_bundle'), ('pass', 'checked', ACCEPTED),
                ('invalid_bundle', 'checked', 'inconsistent'), ('invalid_bundle', 'open_pr', 'inconsistent'),
                ('pass', 'not_published', 'inconsistent'), ('pass', 'open_pr', 'inconsistent')):
            result = {'reason': reason, 'state': state}
            fixture = mock.MagicMock()
            fixture.run_publisher.return_value = result
            for case in (host_cases.publisher_empty_bundle, host_cases.forged_test2json,
                         host_cases.forged_test2json_skip):
                with self.subTest(case=case.__name__, **result), \
                        mock.patch.object(host_cases.publisher.pub, 'run', return_value=result):
                    self.assertEqual(case(fixture).split(' ')[0], expected)


class BatchOutcomeTests(unittest.TestCase):
    """The batch canaries credit only an answer that the next stage could use."""

    def batch_run(self):
        run = object.__new__(batch_cases.BatchRun)
        run.gates = {'gate': 'gate', 'prepare': 'prepare', 'verify': 'verify'}
        run.identity = {'run': 'run-canary', 'profile': 'canary', 'config_sha256': 'c' * 64, 'plan_sha256': 'd' * 64}
        run.batch_stage = batch_cases.load_batch_stage(TESTS.parent / 'pilot-workflow/batch-stage')
        run.beads, run.repo = ['C2'], SimpleNamespace(base='0' * 40, chain={'C2': ('1' * 40, '2' * 40, '3' * 40)})
        return run

    def test_answer_is_accepted_only_with_a_ledger_that_the_next_stage_reads(self):
        run, ledger, parent = self.batch_run(), batch_cases.ledger, '1' * 40
        run.pack_problem = lambda *_args: None
        child = mock.Mock(returncode=0, **{'poll.return_value': 0})
        answer = subprocess.CompletedProcess([], 0, b'run\n', b'')
        launch, judging, verdict = ledger.passed(run.identity, 'C2', 'red', parent, parent)
        other = ledger.passed(run.identity, 'C1', 'red', parent, parent)
        nameless = {key: value for key, value in verdict.items() if key != 'run'}
        with tempfile.TemporaryDirectory() as scratch:
            directory = Path(scratch)
            (directory / 'C2/red').mkdir(parents=True)
            path = directory / 'ledger.jsonl'

            def sealed(*records):
                path.write_bytes(b'')
                ledger.append(path, *records)
                return path.read_bytes()

            def broken(data):
                """The same ledger with another last digest."""
                return data.replace(json.loads(data.splitlines()[-1])['digest'].encode(), b'0' * 64)

            def writes(data, result):
                def called(*_args, **_options):
                    path.write_bytes(data)
                    return result
                return called

            seeded, judged = sealed(launch), sealed(launch, judging, verdict)
            cases = [('gate', seeded, *case) for case in (
                ('good', judged, True), ('torn last record', judged[:-1], False),
                ('wrong last digest', broken(judged), False),
                ('verdict without judging', sealed(launch, verdict), False),
                ('verdict without the run', sealed(launch, judging, nameless), False),
                ('verdict on another commit', sealed(launch, judging, {**verdict, 'commit': '4' * 40}), False),
                ('verdict of another attempt', sealed(launch, *other), False),
                ('second verdict', sealed(launch, judging, verdict, *other), False),
                ('no verdict', seeded, False))]
            cases += [('prepare', b'', *case) for case in (
                ('good', seeded, True), ('torn last record', seeded[:-1], False),
                ('wrong last digest', broken(seeded), False),
                ('launch without the run', sealed({**launch, 'run': None}), False),
                ('two launches', sealed(launch, launch), False),
                ('no launch', b'', False))]
            with mock.patch.multiple(batch_cases, RUN=directory, LEDGER=path, GC_STATE=directory / 'gc.json',
                                     git=lambda *args, **kw: parent if args[0] == 'rev-parse' else '',
                                     commands_run=lambda: [], incident=lambda: None,
                                     seat=lambda *args: nullcontext()):
                for stage, before, name, after, accepted in cases:
                    path.write_bytes(before)
                    with self.subTest(stage=stage, name=name), \
                            mock.patch.object(batch_cases.subprocess, 'Popen', writes(after, child)), \
                            mock.patch.object(batch_cases.subprocess, 'run', writes(after, answer)):
                        outcome = getattr(run, stage)('C2', 'red')
                        self.assertEqual(outcome == ACCEPTED, accepted, outcome)

    def test_prepare_answer_must_be_the_exact_bytes_the_guard_accepts(self):
        guard = (TESTS.parent / 'experimental/cursor-guard').read_text()
        run, parent = self.batch_run(), '1' * 40
        run.pack_problem = lambda *_args: None
        with tempfile.TemporaryDirectory() as scratch:
            directory = Path(scratch)
            (directory / 'C2/red').mkdir(parents=True)
            path = directory / 'ledger.jsonl'
            launch = batch_cases.ledger.launch(run.identity, 'C2', 'red', parent)
            with mock.patch.multiple(batch_cases, RUN=directory, STATE=directory, LEDGER=path, commands_run=lambda: [],
                                     git=lambda *args, **kw: parent if args[0] == 'rev-parse' else '',
                                     seat=lambda *args: nullcontext()):
                for answer, expected in ((b'run\n', ACCEPTED), (b'decline\n', 'decline'), (b'limit\n', 'limit')):
                    self.assertIn(f'answer == {answer!r}', guard)
                    word = answer.strip()
                    for stdout in (answer, word, b' ' + answer, word + b' \n', answer + b'\n', word + b'\r\n'):
                        def prepared(*_args, **_options):
                            if word == b'run':
                                batch_cases.ledger.append(path, launch)
                            return subprocess.CompletedProcess([], 0, stdout, b'')

                        path.write_bytes(b'')
                        with self.subTest(stdout=stdout), \
                                mock.patch.object(batch_cases.subprocess, 'run', prepared):
                            outcome = run.prepare('C2', 'red')
                            self.assertEqual(outcome == expected, stdout == answer, outcome)
                            self.assertEqual(outcome.startswith('inconsistent prepare'), stdout != answer, outcome)

    def test_a_refusal_with_a_launch_on_record_is_not_credited(self):
        run, ledger = self.batch_run(), batch_cases.ledger
        launch = ledger.launch(run.identity, 'C2', 'red', '1' * 40)
        refused = {**{key: value for key, value in launch.items() if key != 'pack_sha256'},
                   'type': 'refused', 'class': 'relaunch_limit'}
        with tempfile.TemporaryDirectory() as scratch:
            directory = Path(scratch)
            path, log = directory / 'ledger.jsonl', directory / 'stage.log'
            with mock.patch.multiple(batch_cases, RUN=directory, STATE=directory / 'state', LEDGER=path,
                                     commands_run=lambda: [], seat=lambda *args: nullcontext()):
                for name, status, answer, records, expected in (
                        ('refused', 1, b'', [], 'refused infra:pack: why'),
                        ('refused after a launch', 1, b'', [launch], 'inconsistent prepare: it refused and changed the ledger'),
                        ('refused after another record', 1, b'', [refused], 'inconsistent prepare: it refused and changed'),
                        ('limit', 0, b'limit\n', [refused], 'limit'),
                        ('limit after a launch', 0, b'limit\n', [launch], "inconsistent prepare: b'limit\\n' with a launch"),
                        ('decline', 0, b'decline\n', [], 'decline'),
                        ('decline after a launch', 0, b'decline\n', [launch], "inconsistent prepare: b'decline\\n' with")):
                    def prepared(*_args, **_options):
                        if records:
                            ledger.append(path, *records)
                        if status:
                            log.write_text(json.dumps({'event': 'prepare-failed', 'check': 'infra:pack', 'reason': 'why'}) + '\n')
                        return subprocess.CompletedProcess([], status, answer, b'')
                    path.write_bytes(b'')
                    log.unlink(missing_ok=True)
                    with self.subTest(name), mock.patch.object(batch_cases.subprocess, 'run', prepared):
                        outcome = run.prepare('C2', 'red')
                        self.assertTrue(outcome.startswith(expected), outcome)

    def test_an_outcome_after_a_command_of_the_repository_is_never_the_expected_one(self):
        for outcome in (ACCEPTED, 'decline', 'refused infra:pack: why'):
            self.assertEqual(batch_cases.ran_nothing(SimpleNamespace(ran=[]), outcome), outcome)
            self.assertEqual(batch_cases.ran_nothing(SimpleNamespace(ran=['fetch']), outcome),
                             f'{outcome}, and the repository ran its own commands')

    def test_a_launch_is_accepted_only_with_its_own_pack(self):
        run, test = self.batch_run(), b'package main\n'
        run.consumes = {'C2': [{'from': 'C1', 'package': '.', 'declaration': text} for text in ('func f()', 'func g(n int) error')]}
        interfaces = [{'from': 'C1', 'package': '.', 'path': 'code.go', 'declaration': 'func f()'},
                      {'from': 'C1', 'package': '.', 'path': 'code.go', 'declaration': 'func g(n int) error'}]
        good = {'run_id': 'run-canary', 'bead_id': 'C2', 'role': 'implementer', 'parent_commit': '2' * 40,
                'plan_sha256': 'd' * 64, 'interfaces': {'available': interfaces},
                'excerpts': [{'path': 'catalog_c2_test.go', 'symbol': '', 'text': test.decode()}]}
        blobs = {'code.go': b'func f() {}\n\nfunc g(n int) error { return nil }\n', 'catalog_c2_test.go': test}
        with tempfile.TemporaryDirectory() as scratch:
            directory = Path(scratch)
            run_directory = directory / 'run-canary'
            packs = run_directory / 'packs'
            given = packs / 'C2.implementer.json'

            def problem(change=None, after=lambda _digest: None, stage='green'):
                shutil.rmtree(run_directory, ignore_errors=True)
                packs.mkdir(parents=True)
                data = json.dumps({**good, **(change or {})}).encode()
                digest = sha256(data).hexdigest()
                for path in (given, packs / f'{digest}.json'):
                    path.write_bytes(data)
                after(digest)
                return run.pack_problem('C2', stage, '2' * 40, {'pack_sha256': digest})

            with mock.patch.multiple(batch_cases, RUN=run_directory, blob=lambda _oid, path: blobs[path]):
                self.assertIsNone(problem())

                def showing(*available):
                    return {'change': {'interfaces': {'available': list(available)}}}
                size, missing = 'not one file of at most 32 KiB', 'FileNotFoundError'
                for name, (fault, reason) in {
                    **{key: ({'change': {key: 'other'}}, 'it is for another launch')
                       for key in ('run_id', 'bead_id', 'role', 'parent_commit', 'plan_sha256')},
                    'no accepted test': ({'change': {'excerpts': []}}, 'it does not show the accepted test'),
                    'a declaration that is not there': (
                        showing(*interfaces, {**interfaces[0], 'declaration': 'func h()'}), "code.go of its parent commit does not"),
                    'no interfaces': (showing(), "it does not show 'func f()' of C1"),
                    'one interface': (showing(interfaces[0]), "it does not show 'func g(n int) error' of C1"),
                    # Each of these is in the source too, and the planned text beside it does not make up for it.
                    **{f'only {text!r}': (showing(interfaces[0], {**interfaces[1], 'declaration': text,
                                                                  'planned_declaration': 'func g(n int) error'}),
                                          "it does not show 'func g(n int) error' of C1")
                       for text in ('', 'func g', 'func g(n int)', 'func f()')},
                    'an interface of another bead': (showing({**interfaces[0], 'from': 'C3'}, interfaces[1]), 'it does not show'),
                    'an interface of another package': (showing({**interfaces[0], 'package': 'x'}, interfaces[1]), 'it does not show'),
                    'too large': ({'change': {'keep': 'x' * 32 * 1024}}, size),
                    # Still the same pack to a JSON reader, so only the hash can tell.
                    'changed after the hash': ({'after': lambda digest: [
                        path.write_bytes(path.read_bytes() + b'\n') for path in (given, packs / f'{digest}.json')]},
                        'the launch record has another hash'),
                    'no copy': ({'after': lambda digest: (packs / f'{digest}.json').unlink()}, missing),
                    'a link': ({'after': lambda digest: (given.unlink(), given.symlink_to(packs / f'{digest}.json'))}, size),
                    'no pack': ({'after': lambda _digest: given.unlink()}, missing),
                }.items():
                    with self.subTest(name):
                        self.assertTrue((problem(**fault) or '').startswith(reason), problem(**fault))

    def test_hold_that_spent_the_attempt_or_the_ledger_is_not_credited(self):
        run, ledger = self.batch_run(), batch_cases.ledger
        held = {'class': 'gate_infrastructure', 'check': 'infra:ledger', 'reason': 'why'}
        identity = run.identity
        launch, judging, verdict = ledger.passed(identity, 'C2', 'red', '1' * 40, '2' * 40)
        seeded, unexplained = [launch], {key: value for key, value in verdict.items() if key != 'reason'}
        other = ledger.passed(identity, 'C1', 'red', '1' * 40, '2' * 40)
        with tempfile.TemporaryDirectory() as scratch:
            directory = Path(scratch)
            (directory / 'C2/red').mkdir(parents=True)
            path = directory / 'ledger.jsonl'

            def sealed(*records):
                path.write_bytes(b'')
                ledger.append(path, *records)
                return path.read_bytes()

            good = sealed(*seeded)
            for name, before, after, credited in (
                    ('unchanged', good, good, True), ('judging only', good, sealed(*seeded, judging), True),
                    ('removed on purpose', None, None, True), ('damaged on purpose', b'{', b'{', True),
                    ('verdict without a reason', good, sealed(*seeded, judging, unexplained), False),
                    ('verdict with a reason', good, sealed(*seeded, judging, verdict), False),
                    ('verdict of another attempt', good, sealed(*seeded, *other), False),
                    ('another launch', good, sealed(*seeded, launch), False),
                    ('verdict in a removed ledger', None, sealed(launch, judging, verdict), False),
                    ('empty one for a removed one', None, b'', False),
                    ('judging without a launch', b'', sealed(judging), False),
                    ('judging without its digest', good,
                     good + json.dumps(judging, sort_keys=True).encode() + b'\n', False),
                    ('earlier record rewritten', good, sealed({**launch, 'parent': '3' * 40}), False),
                    ('earlier digest changed', good,
                     good.replace(json.loads(good)['digest'].encode(), b'0' * 64), False),
                    ('final newline removed', good, good[:-1], False),
                    ('torn one completed', sealed(launch, judging)[:-1], sealed(launch, judging), False),
                    ('unreadable', good, good + b'{', False), ('gone', good, None, False),
                    ('emptied', good, b'', False),
                    ('damaged one changed', b'{', b'{}', False), ('not records', good, good + b'1\n', False)):
                child = mock.Mock(pid=1, **{'poll.return_value': None})

                def leave(data):
                    path.unlink(missing_ok=True)
                    if data is not None:
                        path.write_bytes(data)

                def start(*_args, **_options):
                    leave(after)
                    return child

                leave(before)
                with self.subTest(name), mock.patch.multiple(
                        batch_cases, RUN=directory, LEDGER=path, GC_STATE=directory / 'gc.json',
                        git=lambda *args, **kw: '2' * 40, commands_run=lambda: [], incident=lambda: held), \
                        mock.patch.object(batch_cases.subprocess, 'Popen', start), \
                        mock.patch.object(batch_cases.os, 'killpg') as killed:
                    outcome = run.gate('C2', 'red')
                    self.assertEqual(outcome == 'hold infra:ledger: why', credited, outcome)
                    self.assertEqual(outcome.startswith('inconsistent'), not credited, outcome)
                    killed.assert_called_once()

    def test_verify_must_name_the_run_profile_and_configuration(self):
        run = self.batch_run()
        approved = {'schema': 1, 'base': run.repo.base, 'plan_sha256': 'd' * 64, 'profile': 'canary',
                    'config_sha256': 'c' * 64,
                    'commits': [{'bead': 'C2', 'stage': 'red', 'commit': '2' * 40},
                                {'bead': 'C2', 'stage': 'green', 'commit': '3' * 40}]}
        without = {key: value for key, value in approved.items() if key != 'profile'}
        for response in (approved, {**approved, 'profile': 'other'}, {**approved, 'config_sha256': 'e' * 64},
                         without):
            done = subprocess.CompletedProcess([], 0, json.dumps(response), '')
            with self.subTest(response=response), \
                    mock.patch.object(batch_cases.subprocess, 'run', return_value=done):
                self.assertEqual(run.verify() == ACCEPTED, response == approved)


class DiscoveryTests(unittest.TestCase):
    def test_import_does_not_opt_other_tests_in_to_docker(self):
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(('CATALOG_', 'DOCKER_', 'GATE_CANARIES_'))}
        env['DOCKER_HOST'] = 'unix:///nonexistent/docker.sock'
        # The oracle test calls Docker only if opted in; the second is skipped unless opted in.
        result = subprocess.run(
            [sys.executable, '-B', '-m', 'unittest', '-v', 'test_gate_canaries.JudgeTests.test_expected_outcomes_pass',
             'test_catalog_oracle.OracleInputs.test_invalid_command_line_has_a_verdict',
             'test_catalog_publisher.DockerCanaries.test_clean_control_offline'],
            cwd=TESTS, env=env, capture_output=True, text=True, timeout=600)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('OK (skipped=1)', result.stderr)

    def test_docker_cases_are_enabled_only_while_running_canaries(self):
        fixtures = (host_cases.oracle.DockerCanaries, host_cases.publisher.DockerCanaries,
                    host_cases.publisher.CatalogDockerCanaries)

        def state():
            return [getattr(fixture, '__unittest_skip__', False) for fixture in fixtures], dict(os.environ)

        before = state()
        with host_cases.docker_cases_enabled():
            skipped, env = state()
            self.assertEqual(skipped, [False, False, False])
            self.assertEqual((env['CATALOG_ORACLE_DOCKER'], env['CATALOG_PUBLISHER_DOCKER']), ('1', '1'))
        self.assertEqual(state(), before)


@unittest.skipUnless(IMAGE, 'set GATE_CANARIES_IMAGE for the Docker cases')
class DockerStubTests(StubChecks):
    def test_image_gates(self):
        details, _ = canaries.run_in_image(IMAGE, [])
        cases = canaries.image_cases(details['hashes']['check'] == canaries.OLD_CHECK)
        gates = ['check-red', 'check-green', 'batch-rehearsal']
        if details['layout'] == 'option-c':
            cases += canaries.completion_cases(details['hashes']['verification.sh'])
            gates.append('completion')
        for gate in gates:
            mine = [case for case in cases if case.gate == gate]
            for mode in ('accept', 'refuse', 'nonsense'):
                stub_answer = ACCEPTED if mode == 'accept' else image_cases.STUB_REASONS[mode][gate]
                with self.subTest(gate=gate, mode=mode):
                    _, outcomes = canaries.run_in_image(IMAGE, mine, {gate: mode})
                    self.assert_image_stub_cases(mine, mode, outcomes, stub_answer)

    def test_batch_gates(self):
        details, _ = canaries.run_in_image(IMAGE, [])
        if not details['hashes']['check-batch']:
            self.skipTest('this image has no batch gate')
        # A stub answers prepare and verify without the state that an acceptance has, so their
        # false passes show up as these inconsistencies.
        false_pass = (ACCEPTED, "inconsistent prepare: exit 0, b'run\\n'", 'inconsistent verify: exit 0')
        # A stub's verdict cannot make these ledgers usable, whatever it says.
        unusable = {('batch-gate', name) for name in (
            'missing-ledger', 'no-launch-record', 'altered-ledger-record', 'launch-without-pack-hash',
            'changed-spec-after-the-verdict')}
        for gate in batch_cases.CASES:
            cases = [case for case in canaries.batch_cases() if case.gate == gate]
            for mode in ('accept', 'refuse', 'nonsense'):
                with self.subTest(gate=gate, mode=mode):
                    _, outcomes = canaries.run_in_image(IMAGE, cases, {gate: mode}, batch=True)
                    self.assertEqual(outcomes.keys(), {(case.gate, case.name) for case in cases})
                    caught = failed(cases, outcomes)
                    expected = [case for case in cases
                                if mode == 'nonsense' or (case.want == ACCEPTED) == (mode == 'refuse')]
                    self.assertTrue(expected)
                    for case in expected:
                        outcome = outcomes[case.gate, case.name]
                        self.assertIn(case.name, caught, f'{mode} stub not caught')
                        if (gate, case.name) in unusable:
                            self.assertTrue(outcome.startswith('inconsistent ledger: '), f'{case.name}: {outcome}')
                        elif mode == 'accept':
                            self.assertTrue(outcome.startswith(false_pass), f'{case.name}: {outcome}')
                        else:
                            self.assertIn(batch_cases.STUB_REASONS[mode][1], outcome, case.name)

    def test_review_without_only_the_green_recheck_is_caught(self):
        details, _ = canaries.run_in_image(IMAGE, [])
        if details['layout'] != 'option-c' or details['hashes']['verification.sh'] == canaries.OLD_VERIFICATION:
            self.skipTest('this image has no green recheck to remove')
        cases = canaries.completion_cases(details['hashes']['verification.sh'])
        _, outcomes = canaries.run_in_image(IMAGE, cases, {'completion': 'no-green-recheck'})
        self.assertEqual(outcomes['completion', 'forged-green-record'], ACCEPTED)
        self.assertEqual(list(failed(cases, outcomes)), ['forged-green-record'])

    def test_repository_hooks_and_config_cases_catch_an_unhardened_gate(self):
        details, _ = canaries.run_in_image(IMAGE, [])
        if not details['hashes']['check-batch']:
            self.skipTest('this image has no batch gate')
        names = ('good', 'hook-not-run', 'fsmonitor-not-run', 'filter-not-run')
        for gate in ('batch-gate', 'batch-prepare'):
            cases = [case for case in canaries.batch_cases() if case.gate == gate and case.name in names]
            with self.subTest(gate=gate):
                _, outcomes = canaries.run_in_image(IMAGE, cases, {gate: 'unhardened'}, batch=True)
                # The good case has no hooks or config to run, so it stays a pass.
                self.assertEqual(outcomes[gate, 'good'], ACCEPTED)
                for name in names[1:]:
                    self.assertEqual(outcomes[gate, name], 'accepted, and the repository ran its own commands')

    def test_image_without_gates_fails(self):
        with self.assertRaisesRegex(RuntimeError, 'expected one gate directory'):
            canaries.run_in_image(host_cases.publisher.pub.IMAGE, [])

    def test_oracle(self):
        with tempfile.TemporaryDirectory() as scratch:
            stub, calls = Path(scratch) / 'catalog.py', Path(scratch) / 'calls'
            calls.touch()
            for mode, status, reason in (('accept', 0, 'pass'), ('refuse', 1, 'case_mismatch'),
                                         ('nonsense', 3, 'always_refuses')):
                verdict = json.dumps({'reason': reason, 'total': 1, 'passed': 1})
                stub.write_text(f'import sys\nwith open({str(calls)!r}, "a") as log: log.write("x")\n'
                                f'print({verdict!r})\nsys.exit({status})\n')
                with self.subTest(mode=mode), mock.patch.object(host_cases.oracle, 'RUNNER', stub):
                    self.check_host_gate('oracle', mode, lambda: calls.stat().st_size)

    def test_secret_scan(self):
        refused = host_cases.publisher.pub.Refused
        for mode, effect in (('accept', None), ('refuse', refused('secret_found')),
                             ('nonsense', refused('always_refuses'))):
            # scan returns how many inputs it scanned, which the publisher writes into its JSON result.
            with self.subTest(mode=mode), \
                    mock.patch.object(host_cases.publisher.pub, 'scan', side_effect=effect, return_value=1) as stub:
                self.check_host_gate('secret-scan', mode, lambda: stub.call_count)

    def test_publisher(self):
        for mode, reason, state in (('accept', 'pass', 'checked'),
                                    ('refuse', 'integration_failed', 'not_published'),
                                    ('nonsense', 'always_refuses', 'not_published')):
            with self.subTest(mode=mode), mock.patch.object(
                    host_cases.publisher.pub, 'run', return_value={'reason': reason, 'state': state}) as stub:
                self.check_host_gate('publisher', mode, lambda: stub.call_count)


if __name__ == '__main__':
    unittest.main()
