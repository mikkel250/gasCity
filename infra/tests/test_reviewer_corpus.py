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
from unittest import mock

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
                ({'planted': [{'path': 'internal/query/history.go', 'first': 22, 'last': 60}]}, 'is not what clean.patch changes'),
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
                               ('candidate.patch', 'TestBetween(', 'TestBetweenDefect(')):
            with self.subTest(new):
                package = self.copy()
                file = package / path
                self.assertIn(old, file.read_text())
                file.write_text(file.read_text().replace(old, new))
                plan = package / 'plan.json'
                plan.write_text(plan.read_text().replace(old, new))
                self.assertIn('can be a hint', ' '.join(self.problems(package)))
                shutil.rmtree(package)

    def test_a_hint_in_a_file_name_alone_is_named(self):
        package = self.copy()
        with open(package / 'candidate.patch', 'a') as patch:
            patch.write('diff --git a/internal/query/planted.go b/internal/query/planted.go\nnew file mode 100644\n'
                        '--- /dev/null\n+++ b/internal/query/planted.go\n@@ -0,0 +1 @@\n+package query\n')
        self.assertEqual(self.problems(package), ["internal/query/planted.go: the word 'planted' can be a hint"])

    def test_a_planted_line_in_a_file_that_the_candidate_does_not_change_is_named(self):
        package = self.copy()
        first = (corpus.admit.SEED / 'main.go').read_text().split('\n')[:2]
        with open(package / corpus.KEY / 'clean.patch', 'a') as patch:
            patch.write('diff --git a/main.go b/main.go\n--- a/main.go\n+++ b/main.go\n@@ -1,2 +1,2 @@\n'
                        f'-{first[0]}\n+// Changed.\n {first[1]}\n')
        self.rewrite(package, planted=[{'path': 'main.go', 'first': 1, 'last': 1}])
        self.assertEqual(self.problems(package), ['answer.json: main.go:1-1 is not what clean.patch changes'])

    def test_each_tree_is_made_from_its_own_patches(self):
        def trees(name):
            package = corpus.CORPUS / name
            return {tree: [path.relative_to(package).as_posix() for path in applied]
                    for tree, applied in corpus.patches(package, corpus.load_answer(package)).items()}
        candidate, clean, wrong = 'candidate.patch', 'answer-key/clean.patch', 'answer-key/wrong.patch'
        faulty = {'seed': [], 'reference': [candidate, clean], 'candidate': [candidate]}
        self.assertEqual(trees('C08'), {'seed': [], 'reference': [candidate]})
        self.assertEqual(trees('C07'), faulty)
        self.assertEqual(trees('C05'), {**faulty, 'wrong': [candidate, wrong],
                                        'wrong-with-proper-test': [candidate, wrong, clean],
                                        'wrong-compiles-proper-test': [candidate, wrong, clean]})

    def test_the_compile_check_never_replaces_a_test(self):
        for name, text, ok in (('a_test.go', 'package  query\n', True), ('a_test.go', '// Doc.\npackage\tquery_test // x\n', True),
                               ('zz_only_compile_test.go', 'package query\n', False), ('a_test.go', '/**/ package query\n', False)):
            with self.subTest(name=name, text=text), tempfile.TemporaryDirectory() as temp:
                file = Path(temp) / name
                file.write_text(text)
                if ok:
                    corpus.only_compile_tests(Path(temp))
                    self.assertRegex((Path(temp) / 'zz_only_compile_test.go').read_text(), r'\Apackage query(_test)?\n')
                else:
                    with self.assertRaisesRegex(corpus.Problem, 'zz_only_compile_test.go exists'):
                        corpus.only_compile_tests(Path(temp))
                self.assertEqual(file.read_text(), text)

    def test_a_hint_in_the_spec_or_the_plan_alone_is_named(self):
        for name, old, new in (('spec.md', '# A range', '# A wrong range'), ('plan.json', 'prints a range', 'prints a buggy range')):
            with self.subTest(name):
                package = self.copy()
                file = package / name
                self.assertIn(old, file.read_text())
                file.write_text(file.read_text().replace(old, new))
                plan = json.loads((package / 'plan.json').read_text())
                plan['spec_sha256'] = corpus.admit.hashlib.sha256((package / 'spec.md').read_bytes()).hexdigest()
                (package / 'plan.json').write_text(json.dumps(plan))
                self.assertIn(f'{name}: the word', ' '.join(self.problems(package)))
                shutil.rmtree(package)

    def test_a_plan_that_preflight_refuses_is_refused(self):
        for change, reason in ((lambda plan: plan.pop('base_commit'), 'base_commit'),
                               (lambda plan: plan['beads'][0]['red'].update(tests=[]), 'red.tests'),
                               (lambda plan: plan.update(status='blocked'), 'only a ready plan')):
            with self.subTest(reason):
                package = self.copy()
                plan = json.loads((package / 'plan.json').read_text())
                change(plan)
                (package / 'plan.json').write_text(json.dumps(plan))
                with self.assertRaisesRegex(corpus.Problem, reason):
                    self.problems(package)
                shutil.rmtree(package)

    def test_every_tree_must_be_reported_and_built(self):
        package, answer = corpus.CORPUS / 'C05', corpus.load_answer(corpus.CORPUS / 'C05')
        names = list(corpus.patches(package, answer))

        def run(change):
            results = {name: {'tree': name, 'built': True, 'tests': True, 'cases': []} for name in names}
            change(results)
            with tempfile.TemporaryDirectory() as temp, mock.patch.object(corpus.admit, 'run_sandbox', return_value=results):
                got = corpus.run_trees(package, answer, [], Path(temp), 'host', None)
                extra = sorted(path.relative_to(temp).as_posix() for path in Path(temp).rglob('zz_only_compile_test.go'))
            return got, extra

        (results, failures), extra = run(lambda results: None)
        self.assertEqual((sorted(results), sorted(failures)),
                         (sorted(names), ['candidate', 'reference', 'seed', 'wrong']))
        self.assertTrue(extra and all(path.startswith(f'job/trees/{corpus.COMPILES}/') for path in extra), extra)
        for change, reason in ((lambda results: results.pop('wrong'), 'did not report every tree'),
                               (lambda results: results['candidate'].update(failed='go test'), 'candidate: go test'),
                               (lambda results: results['reference'].update(built=False), 'reference does not build')):
            with self.subTest(reason), self.assertRaisesRegex(corpus.admit.Problem, reason):
                run(change)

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
            results.update({'wrong': {'tests': True}, corpus.PROPER: {'tests': False}, corpus.COMPILES: {'tests': True}})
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
                 lambda r, f: r[corpus.PROPER].update(tests=True)),
                (corpus.WEAK_TEST, 'proper_test_compiles_with_the_wrong_version',
                 lambda r, f: r[corpus.COMPILES].update(tests=False))):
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


class Command(unittest.TestCase):
    """`check` itself, with check_package replaced: what it reports and when it exits 0."""
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def check(self, *arguments, change=None, sizes=lambda name: 10):
        """A set of one package for each category and four clean ones. Returns (status, report, stderr)."""
        names = [*corpus.CATEGORIES, 'clean-1', 'clean-2', 'clean-3', 'clean-4']
        for name in names:
            (self.work / 'set' / name).mkdir(parents=True, exist_ok=True)

        def package(path, _sandbox, _timeout):
            entry = {'ok': True, 'problems': [], 'rules': {}}
            if change and path.name == names[0]:
                change(entry)
            kind = 'clean' if path.name.startswith('clean') else 'defect'
            return {'kind': kind, 'category': path.name}, entry, {'x': sizes(path.name)}

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(corpus, 'check_package', package), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = corpus.main(['check', '--sandbox', 'host', *map(str, arguments)])
        return status, json.loads(out.getvalue()), err.getvalue()

    def test_a_whole_set_is_compared_and_single_packages_say_that_they_are_not(self):
        whole = ('--set', self.work / 'set')
        status, report, _ = self.check(*whole)
        self.assertEqual((status, report['set_checked'], report['set_problems'], len(report['packages'])), (0, True, [], 12))
        status, report, err = self.check(self.work / 'set' / 'clean-1')
        self.assertEqual((status, report['set_checked'], list(report['packages'])), (0, False, ['clean-1']))
        self.assertIn('not compared as a set', err)
        status, report, _ = self.check(*whole, sizes=lambda name: 60 if name.startswith('clean') else 10)
        self.assertEqual(status, 1)
        self.assertIn('one cut-off', ' '.join(report['set_problems']))
        shutil.rmtree(self.work / 'set' / corpus.CATEGORIES[0])
        with mock.patch.object(Path, 'mkdir'):
            self.assertIn('not equally represented', ' '.join(self.check(*whole)[1]['set_problems']))

    def test_one_bad_package_fails_the_check(self):
        def raises(_entry):
            raise corpus.Problem('no such tree')
        for change in (lambda entry: entry.update(ok=False), raises):
            status, report, _ = self.check('--set', self.work / 'set', change=change)
            self.assertEqual((status, report['packages'][corpus.CATEGORIES[0]]['ok']), (1, False))

    def test_a_package_is_ok_only_with_every_rule_and_no_problem(self):
        package = corpus.CORPUS / 'C07'
        for problems, rules, ok in (([], {'a': True}, True), (['x'], {'a': True}, False), ([], {'a': True, 'b': False}, False)):
            with mock.patch.multiple(corpus, check_static=lambda *_: (problems, None, []), run_trees=lambda *_: ({}, {}),
                                     check_runs=lambda *_: rules, measures=lambda *_: {}):
                self.assertIs(corpus.check_package(package, 'host', 9)[1]['ok'], ok)

    def test_ambiguous_arguments_are_refused(self):
        (self.work / 'other' / 'clean-1').mkdir(parents=True)
        for arguments, reason in ((('--set', self.work / 'set', self.work / 'set' / 'clean-1'), 'not both'),
                                  ((self.work / 'set' / 'clean-1', self.work / 'other' / 'clean-1'), 'same ID')):
            err = io.StringIO()
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(err):
                corpus.main(['check', *map(str, arguments)])
            self.assertIn(reason, err.getvalue())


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
