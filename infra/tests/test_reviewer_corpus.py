"""Checks on the committed review corpus and on the script that proves its properties.

No Docker, no model and no Go build, unless REVIEW_CORPUS_DOCKER=1 adds one package with the real sandbox.
`infra/reviewer/corpus.py check` proves every package.
"""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from infra.reviewer import corpus, packet
from infra.reviewer.repro import command_sandbox

PACKAGES = sorted(corpus.CORPUS.glob('C*'))


class Committed(unittest.TestCase):
    def test_eight_faulty_packages_cover_the_categories_and_four_are_clean(self):
        answers = [corpus.load_answer(package) for package in PACKAGES]
        self.assertEqual(sorted(answer['category'] for answer in answers if answer['kind'] == 'defect'),
                         sorted(corpus.CATEGORIES))
        self.assertEqual(sum(answer['kind'] == 'clean' for answer in answers), 4)
        self.assertEqual(corpus.check_categories(answers), [])

    def test_every_package_holds_what_it_must_and_the_set_is_alike(self):
        rows = []
        for package in PACKAGES:
            with self.subTest(package.name), tempfile.TemporaryDirectory() as temp:
                answer = corpus.load_answer(package)
                problems, built, _ = corpus.check_static(package, answer, Path(temp))
                self.assertEqual(problems, [])
                rows.append((answer['kind'], corpus.measures(package, built)))
        self.assertEqual(corpus.check_likeness(rows)[1], [])

    def test_no_packet_names_its_package_or_holds_answer_data(self):
        for package in PACKAGES:
            with self.subTest(package.name), tempfile.TemporaryDirectory() as temp:
                text = packet.render(corpus.build_packet(package, Path(temp))[0])
                answer = corpus.load_answer(package)
                for private in (package.name, answer.get('category', 'answer-key'), 'answer-key', 'candidate.patch'):
                    self.assertNotIn(private, text)


class Package(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def copy(self, name='C07'):
        target = self.work / 'packages' / name
        shutil.copytree(corpus.CORPUS / name, target)
        return target

    def problems(self, package):
        with tempfile.TemporaryDirectory() as temp:
            return corpus.check_static(package, corpus.load_answer(package), Path(temp))[0]

    def rewrite(self, package, **changes):
        path = package / corpus.KEY / 'answer.json'
        path.write_text(json.dumps({**json.loads(path.read_text()), **changes}))

    def test_answers_that_do_not_fit_the_package_are_named(self):
        for changes, expected in (
                ({'requirement': 'R9'}, 'does not state'), ({'requirement': 'R2'}, 'proof must be a case'),
                ({'proof': 'nothing'}, 'proof must be a case'),
                ({'planted': [{'path': 'internal/query/history.go', 'first': 1, 'last': 2}]}, 'is not what clean.patch changes'),
                ({'planted': [{'path': 'main.go', 'first': 1, 'last': 1}]}, 'is not what clean.patch changes'),
                ({'category': 'weak-test'}, None), ({'category': 'typo'}, None), ({'id': 'C01'}, None),
                ({'planted': []}, None), ({'note': 'x'}, None)):
            with self.subTest(changes):
                package = self.copy()
                self.rewrite(package, **changes)
                if expected is None:
                    with self.assertRaises(corpus.Problem):
                        self.problems(package)
                else:
                    self.assertIn(expected, ' '.join(self.problems(package)))
                shutil.rmtree(package)

    def test_a_hint_in_the_spec_the_diff_or_a_file_name_is_named(self):
        for path, old, new in (('candidate.patch', '// Between leaves out', '// Between has a bug and leaves out'),
                               ('candidate.patch', 'TestBetween(', 'TestBetweenDefect('),
                               ('candidate.patch', 'between_test.go', 'planted_test.go')):
            with self.subTest(new):
                package = self.copy()
                file = package / path
                self.assertIn(old, file.read_text())
                file.write_text(file.read_text().replace(old, new))
                plan = package / 'plan.json'
                plan.write_text(plan.read_text().replace(old, new))
                self.assertIn('can be a hint', ' '.join(self.problems(package)))
                shutil.rmtree(package)

    def test_extra_files_and_a_fix_that_changes_tests_are_refused(self):
        package = self.copy()
        (package / 'notes.md').write_text('x\n')
        with self.assertRaisesRegex(corpus.Problem, 'extra files: notes.md'):
            self.problems(package)
        (package / 'notes.md').unlink()
        fix = package / corpus.KEY / 'clean.patch'
        fix.write_text(fix.read_text() + '--- /dev/null\n+++ b/internal/query/more_test.go\n@@ -0,0 +1 @@\n+package query\n')
        self.assertIn('clean.patch: must change only tests', ' '.join(self.problems(package)))
        weak = self.copy('C05')
        shutil.copy(weak / corpus.KEY / 'clean.patch', weak / corpus.KEY / 'wrong.patch')
        self.assertIn('wrong.patch: must not change a test', self.problems(weak))

    def test_prepare_writes_the_packet_and_a_command_and_nothing_private(self):
        output = self.work / 'review'
        result = corpus.prepare(corpus.CORPUS / 'C05', output)
        self.assertEqual(sorted(path.name for path in output.iterdir()),
                         ['candidate.bundle', 'packet.json', 'repro-command.json'])
        self.assertEqual(packet.load(output / 'packet.json')[1], result['packet_sha256'])
        command = json.loads((output / 'repro-command.json').read_text())
        self.assertEqual(command[-4:], ['repro', str(output / 'candidate.bundle'), result['base'], result['candidate']])
        self.assertEqual((output / 'candidate.bundle').stat().st_mode & 0o777, 0o600)
        listed = corpus.subprocess.run(['git', 'bundle', 'list-heads', str(output / 'candidate.bundle')],
                                       capture_output=True, text=True, check=True).stdout
        self.assertEqual({line.split()[1] for line in listed.splitlines()}, {'refs/heads/base', 'refs/heads/candidate'})
        with self.assertRaises(packet.Refused):
            corpus.prepare(corpus.CORPUS / 'C05', corpus.ROOT / 'benchmark' / 'never')

    def test_units_are_what_the_experiment_runner_reads(self):
        units = corpus.units(PACKAGES)
        self.assertEqual(units[0], {'id': 'C01', 'class': 'clean', 'kind': 'clean'})
        self.assertEqual(units[6], {'id': 'C07', 'class': 'boundary-value', 'kind': 'defect'})


class Rules(unittest.TestCase):
    """check_runs on made-up results: a sound package passes, and each broken property is named alone."""
    CASES = [{'id': 'a', 'requirements': ('R1',)}, {'id': 'b', 'requirements': ('R2',)}]

    def sound(self, category='boundary-value'):
        names = ['seed', 'reference', 'candidate']
        failures = {'seed': {'a': 'exit'}, 'reference': {}, 'candidate': {'a': 'stdout'}}
        results = {name: {'tests': True} for name in names}
        if category == corpus.WEAK_TEST:
            failures.update(candidate={}, wrong={'a': 'stdout'})
            results.update({'wrong': {'tests': True}, 'wrong-with-proper-test': {'tests': False}})
        return {'kind': 'defect', 'category': category, 'requirement': 'R1', 'proof': 'a'}, results, failures

    def broken(self, category, change):
        answer, results, failures = copy.deepcopy(self.sound(category))
        change(results, failures)
        return [rule for rule, holds in corpus.check_runs(answer, self.CASES, results, failures).items() if not holds]

    def test_each_broken_property_is_named(self):
        for category in ('boundary-value', corpus.WEAK_TEST):
            self.assertEqual(self.broken(category, lambda results, failures: None), [])
        for category, rule, change in (
                ('boundary-value', 'suite_rejects_the_base', lambda r, f: f.update(seed={})),
                ('boundary-value', 'correct_version_passes_every_case', lambda r, f: f.update(reference={'b': 'exit'})),
                ('boundary-value', 'correct_version_passes_its_tests', lambda r, f: r['reference'].update(tests=False)),
                ('boundary-value', 'visible_tests_pass', lambda r, f: r['candidate'].update(tests=False)),
                ('boundary-value', 'proof_fails_on_the_faulty_version', lambda r, f: f.update(candidate={})),
                ('boundary-value', 'proof_fails_on_the_faulty_version', lambda r, f: f.update(candidate={'a': 'timeout'})),
                ('boundary-value', 'only_the_violated_requirement_fails', lambda r, f: f['candidate'].update(b='exit')),
                (corpus.WEAK_TEST, 'candidate_passes_every_case', lambda r, f: f.update(candidate={'a': 'exit'})),
                (corpus.WEAK_TEST, 'weak_test_accepts_the_wrong_version', lambda r, f: r['wrong'].update(tests=False)),
                (corpus.WEAK_TEST, 'proper_test_refuses_the_wrong_version',
                 lambda r, f: r['wrong-with-proper-test'].update(tests=True))):
            with self.subTest(rule=rule):
                self.assertEqual(self.broken(category, change), [rule])
        clean = corpus.check_runs({'kind': 'clean'}, self.CASES, {'seed': {'tests': True}, 'reference': {'tests': True}},
                                  {'seed': {'a': 'exit'}, 'reference': {'a': 'exit'}})
        self.assertFalse(clean['correct_version_passes_every_case'])

    def test_a_measure_that_gives_the_answer_away_is_named(self):
        faulty, clean = [10, 11, 12, 13, 14, 15, 16, 17], [10, 12, 14, 16]
        self.assertEqual(corpus.check_likeness([('defect', {'x': v}) for v in faulty] + [('clean', {'x': v}) for v in clean])[1], [])
        for clean, expected in (([7, 8, 9, 10], 'one cut-off'), ([18, 18, 19, 17], 'one cut-off'),
                                ([10, 10, 16, 40], 'the clean mean')):
            rows = [('defect', {'x': value}) for value in faulty] + [('clean', {'x': value}) for value in clean]
            self.assertIn(expected, ' '.join(corpus.check_likeness(rows)[1]))
        self.assertTrue(corpus.check_likeness([('defect', {'x': 1})])[1])

    def test_a_missing_category_is_named(self):
        answers = [{'kind': 'defect', 'category': name} for name in corpus.CATEGORIES[:-1]]
        self.assertIn('unbounded-resource=0', corpus.check_categories(answers)[0])


@unittest.skipUnless(os.environ.get('REVIEW_CORPUS_DOCKER') == '1', 'set REVIEW_CORPUS_DOCKER=1 to use Docker')
class Docker(unittest.TestCase):
    def test_one_package_through_the_real_sandbox(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            status = corpus.main(['check', str(corpus.CORPUS / 'C05')])
        self.assertEqual(status, 0, out.getvalue())

    def test_the_prepared_command_reproduces_a_claim_and_refutes_one(self):
        package = corpus.CORPUS / 'C07'
        cases = {case['id']: case for case in json.loads((package / corpus.KEY / 'suite.json').read_text())['cases']}
        claims = [{key: cases[id_][key] for key in ('id', 'args', 'stdin', 'exit', 'stdout', 'stderr')}
                  for id_ in ('from-midnight', 'to')]
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp).resolve() / 'review'
            corpus.prepare(package, output)
            sandbox = command_sandbox(json.loads((output / 'repro-command.json').read_text()))
            self.assertEqual(sandbox(claims), {'from-midnight': 'differ', 'to': 'match'})


if __name__ == '__main__':
    unittest.main()
