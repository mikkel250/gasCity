"""Checks on the admission script and on the committed task packages.

Run with `python3 -m unittest benchmark/test_admit.py`. No Docker, no network and no Go build: the sandbox is
replaced by a fake. The five admission rules against real builds are proved by `admit.py` itself.
"""
import hashlib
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


class Stdin(unittest.TestCase):
    def test_placeholders(self):
        gen = {'header': 'h\n', 'repeat': 3, 'start': '2026-01-01T23:59:59Z', 'step_seconds': 1,
               'block': ['{t} {i} {i%2} {i%2+1:03}'], 'footer': 'f\n'}
        self.assertEqual(admit.expand_stdin(gen), (b'h\n2026-01-01T23:59:59Z 0 0 001\n'
                                                   b'2026-01-02T00:00:00Z 1 1 002\n'
                                                   b'2026-01-02T00:00:01Z 2 0 001\nf\n'))

    def test_random_values_depend_only_on_the_seed(self):
        gen = {'repeat': 50, 'seed': 7, 'block': ['{r%1000}']}
        self.assertEqual(admit.expand_stdin(gen), admit.expand_stdin(gen))
        self.assertNotEqual(admit.expand_stdin(gen), admit.expand_stdin({**gen, 'seed': 8}))

    def test_limit_counts_all_utf8_bytes(self):
        gen = {'header': 'h', 'repeat': 1, 'block': ['é'], 'footer': 'f'}
        with mock.patch.object(admit, 'STDIN_LIMIT', 5):
            self.assertEqual(admit.expand_stdin(gen), 'hé\nf'.encode())
            for change in ({'header': 'hhhhh'}, {'footer': 'ff'}, {'block': ['éé']}):
                with self.subTest(change=change), self.assertRaisesRegex(admit.Problem, 'more than 64 MiB'):
                    admit.expand_stdin({**gen, **change})

    def test_bad_generators_are_refused(self):
        for gen in ({'repeat': 0, 'block': ['x']}, {'repeat': 1, 'block': []}, {'repeat': 1, 'block': ['x'], 'x': 1},
                    {'repeat': 1_000_000, 'block': ['x' * 100]}):
            with self.subTest(gen=str(gen)[:60]), self.assertRaises(admit.Problem):
                admit.expand_stdin(gen)


class Sandbox(unittest.TestCase):
    def test_docker_run_is_networkless_and_removes_its_container_after_timeout(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(admit.subprocess, 'run') as run:
            run.side_effect = [subprocess.TimeoutExpired('docker', 1), mock.Mock(returncode=0)]
            with self.assertRaisesRegex(admit.Problem, 'sandbox timed out'):
                admit.run_sandbox(Path(temp), 'docker', 1)
            start, cleanup = (call.args[0] for call in run.call_args_list)
            self.assertEqual(start[start.index('--network') + 1], 'none')
            self.assertEqual(cleanup, ['docker', 'rm', '-f', start[start.index('--name') + 1]])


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
            return {'timed_out': override.get('timed_out', False), 'failed': override.get('failed'),
                    'exit': case['exit'] if passes else case['exit'] + 1,
                    'peak_rss_kib': override.get('peak_rss_kib', 1), **streams}

        def sandbox(job_dir, _sandbox, _timeout):
            trees = {}
            for tree in json.loads((job_dir / 'job.json').read_text())['trees']:
                label = tree['name']
                override = broken.get('wrong' if label.startswith('wrong-') else label, {})
                passes = override.get('passes', label == 'reference')
                trees[label] = {'tree': label, 'built': override.get('built', True), 'tests': override.get('tests', True),
                                'cases': [result(case, passes, override) for case in cases]}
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

    def test_both_stream_hashes_and_lengths_are_checked(self):
        for stream in ('stdout', 'stderr'):
            for change in ({'sha256': '0' * 64}, {'bytes': -1}):
                with self.subTest(stream=stream, change=change):
                    report = self.admit('D2', reference={stream: change})
                    self.assertIn('output', report['reference_failed_cases'].values())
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
            (copy / 'suite.json').write_text('{}')
            self.assertFalse(admit.admit(copy, 'host', 1)['admitted'])


if __name__ == '__main__':
    unittest.main()
