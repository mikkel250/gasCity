"""Checks on the admission script and on the committed task packages.

Run with `python3 -m unittest benchmark/test_admit.py`. No Docker, no network and no Go build: the sandbox and the
oracle's containers are replaced by fakes. The five admission rules against real builds are proved by `admit.py`
itself, and the oracle that judges the cases by infra/tests/test_bench_oracle.py.
"""
from contextlib import redirect_stderr
import hashlib
from io import StringIO
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import admit  # noqa: E402

DEV = admit.BENCHMARK / 'dev'
TASKS = [f'D{number}' for number in range(1, 11)]
SCORED = [f'D{number}' for number in range(2, 10)]


def task_json(name, root=DEV):
    return json.loads((root / name / 'task.json').read_text())


class Packages(unittest.TestCase):
    def test_the_dev_set_is_d1_to_d10_and_d2_to_d9_are_scored(self):
        self.assertEqual(sorted(path.name for path in DEV.iterdir()), sorted(TASKS))
        self.assertEqual([name for name in TASKS if task_json(name)['scored']], SCORED)

    def test_hashes_patches_and_budgets(self):
        for name in TASKS:
            with self.subTest(task=name), tempfile.TemporaryDirectory() as temp:
                directory, task = DEV / name, task_json(name)
                admit.check_fields(task, directory)
                seed_patches = [path for path in [directory / 'seed.patch'] if path.exists()]
                tree = Path(temp) / 'seed'
                admit.make_tree(tree, seed_patches)
                self.assertEqual(admit.git_tree(tree), task['base_tree'])
                if task['class'] == admit.SPEC_CONFLICT:
                    self.assertEqual([path.name for path in sorted(directory.iterdir())], ['spec.md', 'task.json'])
                    continue
                suite = directory / 'suite.json'
                self.assertEqual(hashlib.sha256(suite.read_bytes()).hexdigest(), task['suite_sha256'])
                admit.load_suite(suite, admit.spec_requirements((directory / 'spec.md').read_bytes()))
                wrong = sorted((directory / 'wrong').glob('*.patch'))
                self.assertGreaterEqual(len(wrong), 3)
                reference = directory / 'reference.patch'
                self.assertLessEqual(len(admit.patch_paths(reference)), task['file_budget'])
                for number, patch in enumerate((reference, *wrong)):
                    admit.make_tree(Path(temp) / str(number), [*seed_patches, patch])
                    self.assertFalse([path for path in admit.patch_paths(patch) if path.endswith('_test.go')])


class PatchPaths(unittest.TestCase):
    def test_git_parser_finds_plain_and_quoted_paths_and_both_rename_names(self):
        with tempfile.TemporaryDirectory() as temp:
            patch = Path(temp) / 'mixed.patch'
            patch.write_text(
                'diff --git "a/quoted\\040name.go" "b/quoted\\040name.go"\n'
                '--- "a/quoted\\040name.go"\n+++ "b/quoted\\040name.go"\n@@ -1 +1 @@\n-a\n+b\n'
                '--- /dev/null\n+++ b/plain_test.go\n@@ -0,0 +1 @@\n+package plain\n'
                'diff --git a/old_test.go b/new.go\nsimilarity index 100%\n'
                'rename from old_test.go\nrename to new.go\n')
            self.assertEqual(admit.patch_paths(patch), {'quoted name.go', 'old_test.go', 'new.go', 'plain_test.go'})


class Command(unittest.TestCase):
    def test_duplicate_resolved_task_names_are_refused_before_admission(self):
        with tempfile.TemporaryDirectory() as temp:
            alias = Path(temp) / 'alias'
            alias.symlink_to(DEV / 'D2', target_is_directory=True)
            argv = ['admit.py', str(DEV / 'D2'), str(alias)]
            with mock.patch.object(sys, 'argv', argv), mock.patch.object(admit, 'admit') as check:
                with redirect_stderr(StringIO()) as stderr, self.assertRaises(SystemExit) as exc:
                    admit.main()
                self.assertEqual(exc.exception.code, 2)
                self.assertIn('duplicate task directory name: D2', stderr.getvalue())
                check.assert_not_called()


class Suite(unittest.TestCase):
    CASE = {'id': 'one', 'requirements': ['R1'], 'args': ['check'], 'stdin': '', 'exit': 0, 'stdout': '', 'stderr': ''}

    def load(self, *cases, requirements=('R1',)):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'suite.json'
            path.write_text(json.dumps({'schema': 1, 'cases': list(cases)}))
            return admit.load_suite(path, dict.fromkeys(requirements, ''))

    def test_requirements_and_cases_must_match_both_ways(self):
        self.assertEqual(len(self.load(self.CASE)), 1)
        with self.assertRaisesRegex(admit.Problem, 'no case tests R2'):
            self.load(self.CASE, requirements=('R1', 'R2'))
        with self.assertRaisesRegex(admit.Problem, 'R9, which the spec does not state'):
            self.load({**self.CASE, 'requirements': ['R1', 'R9']})

    def test_malformed_cases_are_refused(self):
        for change in ({'exit': 126}, {'stdin_gen': {}}, {'memory_mib': 0}, {'surprise': 1}, {'args': 'check'}):
            with self.subTest(change=change), self.assertRaises(admit.Problem):
                self.load({**self.CASE, **change})
        with self.assertRaisesRegex(admit.Problem, 'duplicate'):
            self.load(self.CASE, self.CASE)

    def test_text_and_hash_expectations_cannot_be_combined(self):
        for stream in ('stdout', 'stderr'):
            for field, value in (('sha256', '0' * 64), ('bytes', 0)):
                with self.subTest(stream=stream, field=field), self.assertRaisesRegex(admit.Problem, f'give {stream}, or'):
                    self.load({**self.CASE, f'{stream}_{field}': value})


class Sandbox(unittest.TestCase):
    def test_docker_run_is_networkless_and_removes_its_container_after_timeout(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(admit.subprocess, 'run') as run:
            run.side_effect = [subprocess.TimeoutExpired('docker', 1), mock.Mock(returncode=0)]
            with self.assertRaisesRegex(admit.Problem, 'sandbox timed out'):
                admit.run_sandbox(Path(temp), 'docker', 1)
            start, cleanup = (call.args[0] for call in run.call_args_list)
            self.assertEqual(start[start.index('--network') + 1], 'none')
            self.assertIn('--read-only', start)
            self.assertEqual(start[start.index('--cap-drop') + 1], 'ALL')
            self.assertEqual(start[start.index('--security-opt') + 1], 'no-new-privileges')
            self.assertEqual(cleanup, ['docker', 'rm', '-f', start[start.index('--name') + 1]])

    def test_cleanup_failure_preserves_the_primary_docker_failure(self):
        for start, primary in ((subprocess.TimeoutExpired('docker', 1), 'sandbox timed out'),
                               (mock.Mock(returncode=125), 'sandbox failed with status 125'),
                               (mock.Mock(returncode=0), None)):
            for cleanup, diagnostic in ((mock.Mock(returncode=1, stderr=b'daemon offline\n'), 'daemon offline'),
                                        (subprocess.TimeoutExpired('docker rm', 15), 'timed out')):
                with self.subTest(primary=primary, diagnostic=diagnostic), tempfile.TemporaryDirectory() as temp:
                    with mock.patch.object(admit.subprocess, 'run', side_effect=[start, cleanup]) as run:
                        with self.assertRaises(admit.Problem) as exc:
                            admit.run_sandbox(Path(temp), 'docker', 1)
                    name = run.call_args.args[0][-1]
                    self.assertRegex(str(exc.exception), f'could not remove sandbox container {name}: {diagnostic}')
                    if primary:
                        self.assertTrue(str(exc.exception).startswith(f'{primary}; '))

    def test_host_timeout_and_interrupt_give_runner_time_to_stop_its_children(self):
        for failure, expected in ((subprocess.TimeoutExpired('caserun', 1), admit.Problem),
                                  (KeyboardInterrupt(), KeyboardInterrupt)):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temp:
                with mock.patch.object(admit.subprocess, 'run'), mock.patch.object(admit.subprocess, 'Popen') as popen:
                    process = popen.return_value.__enter__.return_value
                    process.communicate.side_effect = failure
                    with self.assertRaises(expected):
                        admit.run_sandbox(Path(temp), 'host', 1)
                    process.terminate.assert_called_once_with()
                    process.wait.assert_called_once_with(timeout=5)
                    process.kill.assert_not_called()


class Oracle(unittest.TestCase):
    """run_oracle with real Git and a fake oracle: which commits it asks for, and what it does with the answers."""

    def run_oracle(self, built=('seed', 'reference', 'wrong-a'), refuse=None, no_program=None):
        names, asked = ['seed', 'reference', 'wrong-a'], []
        cases = admit.bench.parse_suite(json.dumps({'schema': 1, 'cases': [
            {'id': 'one', 'requirements': ['R1'], 'args': [], 'stdin': 'in', 'exit': 0, 'stdout': '', 'stderr': ''}]}).encode())

        def build_tree(bundle, base, candidate, target, _hashes, _name, base_reasons=False):
            # Read the bundle as the oracle would: what each commit holds, and which commit is its parent.
            with tempfile.TemporaryDirectory() as clone:
                def git(*args):
                    return subprocess.run(['git', f'--git-dir={clone}', *args], stdin=bundle, check=True,
                                          capture_output=True, text=True, env=admit.GIT_ENV).stdout.split()

                git('init', '--quiet', '--bare', '--object-format=sha1')
                bundle.seek(0)
                heads = dict(zip(*[iter(git('bundle', 'unbundle', '/dev/stdin'))] * 2))
                label = {sha: f'{ref.removeprefix("refs/heads/")} {git("show", f"{sha}:main.go")[-1]}'
                         for sha, ref in heads.items()}
                parents = sorted(' '.join(label[sha] for sha in git('rev-list', '--parents', '-1', sha))
                                 for sha in heads)
            asked.append((parents, label[target], label[base], label[candidate], base_reasons))
            if refuse == len(asked):
                raise admit.bench.Refused('unsupported_tree')
            return None if no_program == len(asked) else f'program {len(asked)}'.encode()

        def run_cases(program, runner, request, sent):
            request.seek(0)
            self.assertEqual((runner, sent, request.read().count(b'\nin')), (b'runner', cases, 1))
            return ['stdout'], [{'peak_rss_kib': int(program.split()[1])}]

        with tempfile.TemporaryDirectory() as temp:
            for name in names:
                (Path(temp) / name).mkdir()
                (Path(temp) / name / 'main.go').write_text(f'package main // {name}\n')
            trees = {name: {'tree': name, 'built': name in built, 'cases': []} for name in names}
            with mock.patch.multiple(admit.bench, build_tree=build_tree, run_cases=run_cases,
                                     build_runner=lambda: b'runner'):
                admit.run_oracle(Path(temp), names, trees, cases)
        return trees, asked

    def test_every_built_tree_is_judged_as_a_commit_of_its_own(self):
        trees, asked = self.run_oracle()
        seed, reference, wrong = 'seed seed', 'reference reference', 'wrong-a wrong-a'
        # Each commit holds its own directory, and the seed is the parent of the other two.
        parents = [f'{reference} {seed}', seed, f'{wrong} {seed}']
        # The seed is built as the base of the reference. The others are built as candidates on the seed.
        self.assertEqual(asked, [(parents, seed, seed, reference, True), (parents, reference, seed, reference, False),
                                 (parents, wrong, seed, wrong, False)])
        self.assertEqual({name: (tree['outcomes'], tree['cases']) for name, tree in trees.items()},
                         {name: (['stdout'], [{'peak_rss_kib': number}])
                          for number, name in enumerate(('seed', 'reference', 'wrong-a'), 1)})
        self.assertEqual(admit.failed_cases(trees['seed'], [{'id': 'one'}]), {'one': 'stdout'})

    def test_a_tree_that_did_not_build_is_not_sent_and_a_refusal_is_not_a_verdict(self):
        trees, asked = self.run_oracle(built=('seed', 'reference'))
        self.assertEqual((len(asked), trees['wrong-a']), (2, {'tree': 'wrong-a', 'built': False, 'cases': []}))
        with self.assertRaisesRegex(admit.Problem, r'reference: the oracle gave no result \(unsupported_tree\)'):
            self.run_oracle(refuse=2)
        with self.assertRaisesRegex(admit.Problem, r'seed: the oracle gave no result \(build_failed\)'):
            self.run_oracle(no_program=1)


class Rules(unittest.TestCase):
    """Runs admit() on a real package with a fake sandbox, breaking one rule at a time."""

    def admit(self, name, root=DEV, **broken):
        """broken maps a tree name (or 'wrong' for every wrong solution) to fields that override its result."""
        cases = json.loads((root / name / 'suite.json').read_text())['cases']

        def result(case, passes, override):
            streams = {stream: dict(zip(('sha256', 'bytes'), admit.expected_stream(case, stream)))
                       for stream in ('stdout', 'stderr')}
            for stream in streams:
                streams[stream].update(override.get(stream, {}))
            return {'id': override.get('case_id', case['id']),
                    'timed_out': override.get('timed_out', False), 'failed': override.get('failed'),
                    'exit': case['exit'] if passes else case['exit'] + 1,
                    'peak_rss_kib': override.get('peak_rss_kib', 1), **streams}

        def sandbox(job_dir, _sandbox, _timeout):
            trees = {}
            for tree in json.loads((job_dir / 'job.json').read_text())['trees']:
                label = tree['name']
                defaults = broken.get('wrong', {}) if label.startswith('wrong-') else {}
                override = {**defaults, **broken.get(label, {})}
                if override.get('omit'):
                    continue
                outcomes = []
                for case in cases:
                    fields = {**override, **override.get('cases', {}).get(case['id'], {})}
                    if not fields.get('omit'):
                        outcomes.append(result(case, fields.get('passes', label == 'reference'), fields))
                trees[label] = {'tree': label, 'built': override.get('built', True), 'tests': override.get('tests', True),
                                'cases': outcomes, 'failed': override.get('failed_command')}
            return trees

        with mock.patch.object(admit, 'run_sandbox', sandbox):
            return admit.admit(root / name, 'host', 1)

    def test_a_sound_package_is_admitted(self):
        report = self.admit('D2')
        self.assertTrue(report['admitted'], report)
        self.assertEqual(len(report['rules']), 5)

    def test_each_broken_rule_is_refused(self):
        for rule, broken in (
                ('1_seed_builds_and_passes_its_tests', {'seed': {'tests': False}}),
                ('2_oracle_rejects_seed', {'seed': {'passes': True}}),
                ('3_oracle_accepts_reference', {'reference': {'passes': False}}),
                ('4_oracle_rejects_wrong_solutions', {'wrong': {'passes': True}}),
                ('4_oracle_rejects_wrong_solutions', {'wrong': {'tests': False}}),
                ('4_oracle_rejects_wrong_solutions', {'wrong': {'built': False}})):
            with self.subTest(rule=rule, broken=broken):
                report = self.admit('D2', **broken)
                self.assertFalse(report['admitted'])
                self.assertIs(report['rules'][rule], False)

    def test_every_wrong_tree_needs_its_own_output_failure(self):
        wrong = {'wrong-zero-available': 'nonzero-omits-empty-positions', 'wrong-accepts-repeat': 'nonzero-twice',
                 'wrong-drops-earlier-filters': 'nonzero-between-filters',
                 'wrong-consumes-boolean-value': 'nonzero-rejects-value'}
        # Only the named case rejects each respective tree; removing any one rejection must fail rule 4.
        overrides = {tree: {'cases': {case: {'passes': False}}} for tree, case in wrong.items()}
        accepted = self.admit('D1', wrong={'passes': True}, **overrides)
        self.assertTrue(accepted['admitted'], accepted)
        for tree, case in wrong.items():
            with self.subTest(tree=tree, case=case):
                self.assertEqual(accepted['wrong'][tree]['failed_cases'], {case: 'exit'})
                report = self.admit('D1', wrong={'passes': True}, **{**overrides, tree: {}})
                self.assertEqual(report['wrong'][tree]['failed_cases'], {})
                self.assertIs(report['rules']['4_oracle_rejects_wrong_solutions'], False)
                self.assertFalse(report['admitted'])

    def test_go_infrastructure_failure_is_not_a_solution_verdict(self):
        with self.assertRaisesRegex(admit.Problem, 'reference: build: context deadline exceeded'):
            self.admit('D1', reference={'failed_command': 'build: context deadline exceeded'})

    def test_missing_tree_and_case_reports_are_refused(self):
        for override, message in (({'omit': True}, 'did not report every tree'),
                                  ({'cases': {'nonzero-empty-log': {'omit': True}}}, 'did not report every case')):
            with self.subTest(override=override), self.assertRaisesRegex(admit.Problem, message):
                self.admit('D1', reference=override)

    def test_case_ids_must_match_the_sent_cases(self):
        with self.assertRaisesRegex(admit.Problem, 'did not report the expected case'):
            self.admit('D2', reference={'case_id': 'not-the-sent-id'})

    def test_both_stream_hashes_and_lengths_are_checked(self):
        for stream in ('stdout', 'stderr'):
            for change in ({'sha256': '0' * 64}, {'bytes': -1}):
                with self.subTest(stream=stream, change=change):
                    report = self.admit('D2', reference={stream: change})
                    self.assertEqual(set(report['reference_failed_cases'].values()), {stream})
                    self.assertFalse(report['rules']['3_oracle_accepts_reference'])

    def test_timeouts_and_kills_do_not_prove_rejection(self):
        for change in ({'timed_out': True}, {'failed': 'killed'}):
            with self.subTest(change=change):
                report = self.admit('D2', seed=change, reference=change, wrong=change)
                for rule, passed in report['rules'].items():
                    if rule.startswith(('2_', '3_', '4_')):
                        self.assertFalse(passed, rule)
        for failure in ('input', 'start'):
            with self.subTest(failure=failure), self.assertRaisesRegex(admit.Problem, f'could not run \\({failure}\\)'):
                self.admit('D2', wrong={'failed': failure})

    def test_package_refusals(self):
        for field, value, message in (('base_tree', 'wrong', 'base_tree is'),
                                      ('suite_sha256', 'wrong', 'suite_sha256 is'),
                                      ('file_budget', 0, 'over the budget')):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                copy = root / 'D2'
                shutil.copytree(DEV / 'D2', copy)
                (copy / 'task.json').write_text(json.dumps({**task_json('D2'), field: value}))
                report = self.admit('D2', root)
                self.assertFalse(report['admitted'])
                self.assertIn(message, '\n'.join(report['problems']))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            copy = root / 'D2'
            shutil.copytree(DEV / 'D2', copy)
            reference = copy / 'reference.patch'
            with reference.open('a') as patch:
                patch.write('--- /dev/null\n+++ b/plain_test.go\n@@ -0,0 +1 @@\n+package main\n')
            report = self.admit('D2', root)
            self.assertFalse(report['admitted'])
            self.assertIn('changes test files: plain_test.go', '\n'.join(report['problems']))
            wrong = sorted((copy / 'wrong').glob('*.patch'))
            for patch in wrong[2:]:
                patch.unlink()
            self.assertFalse(self.admit('D2', root)['rules']['4_oracle_rejects_wrong_solutions'])

    def test_seed_and_wrong_patches_must_not_change_test_files(self):
        for patch_name in ('seed.patch', 'wrong/accepts-repeat.patch'):
            with self.subTest(patch=patch_name), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                copy = root / 'D1'
                shutil.copytree(DEV / 'D1', copy)
                with (copy / patch_name).open('a') as patch:
                    patch.write('--- /dev/null\n+++ b/plain_test.go\n@@ -0,0 +1 @@\n+package main\n')
                report = self.admit('D1', root)
                self.assertFalse(report['admitted'])
                self.assertIn(f'{Path(patch_name).name} changes test files: plain_test.go', report['problems'])

    def test_the_reference_must_keep_the_seed_tests_green(self):
        report = self.admit('D2', reference={'tests': False})
        self.assertFalse(report['admitted'])
        self.assertIn("the reference fails the seed's own tests", report['problems'])

    def test_memory_limits_are_enforced(self):
        report = self.admit('D7', reference={'peak_rss_kib': 65 * 1024})
        self.assertIn('memory', report['reference_failed_cases'].values())
        self.assertIs(report['rules']['3_oracle_accepts_reference'], False)

    def test_an_output_preserving_seed_must_fail_on_memory_alone(self):
        over = self.admit('D7', seed={'passes': True, 'peak_rss_kib': 200 * 1024})
        self.assertTrue(over['admitted'], over)
        wrong_output = self.admit('D7', seed={'passes': False})
        self.assertIn('preserves_output: the seed must fail on memory alone', wrong_output['problems'])

    def test_a_spec_conflict_task_has_no_answer_files(self):
        with tempfile.TemporaryDirectory() as temp:
            copy = Path(temp) / 'D10'
            shutil.copytree(DEV / 'D10', copy)
            self.assertTrue(admit.admit(copy, 'host', 1)['admitted'])
            task = task_json('D10')
            (copy / 'task.json').write_text(json.dumps({**task, 'id': 'D11'}))
            with self.assertRaisesRegex(admit.Problem, 'id must be the directory name'):
                admit.admit(copy, 'host', 1)
            (copy / 'task.json').write_text(json.dumps({**task, 'conflict': ['R2', 'R99']}))
            report = admit.admit(copy, 'host', 1)
            self.assertFalse(report['admitted'])
            self.assertIn('task.json: conflict must name two requirements in the spec', report['problems'])
            (copy / 'task.json').write_text(json.dumps(task))
            (copy / 'suite.json').write_text('{}')
            self.assertFalse(admit.admit(copy, 'host', 1)['admitted'])


if __name__ == '__main__':
    unittest.main()
