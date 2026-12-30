import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from infra.planner import preflight, runner, score
from infra.tests.test_planner_runner import IMAGE, USAGE, profile_text, stream

ROOT = Path(__file__).resolve().parents[2]
SPECS = score.dev_specs()
WRONG_QUESTION = [['R3', 'R4']]
OTHER_IMAGE = 'sha256:' + 'b' * 64


def seed_repos(directory):
    """Commit each distinct dev base tree to its own repository; return the repository and commit of each spec."""
    seed = ROOT / 'benchmark' / 'stockroom'
    listed = subprocess.check_output(['git', '-C', str(ROOT), 'ls-files', '-z', '--', str(seed)], timeout=60)
    tracked = [(ROOT / path.decode()).relative_to(seed) for path in listed.split(b'\0') if path]
    env = {'PATH': os.environ['PATH'], 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull}
    built, bases = {}, {}
    for name, spec in SPECS.items():
        if spec['base_tree'] not in built:
            repo = directory / f'seed-{name}'
            for path in tracked:
                (repo / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(seed / path, repo / path)

            def git(*args):
                return subprocess.check_output(['git', '-C', str(repo), *args], env=env, text=True, timeout=60)

            # The dev base trees are SHA-1, whatever object format this Git defaults to.
            git('init', '-q', '--object-format=sha1')
            patch = ROOT / 'benchmark' / 'dev' / name / 'seed.patch'
            if patch.exists():
                git('apply', str(patch))
            git('add', '-A')
            git('-c', 'user.name=Planner test', '-c', 'user.email=planner@example.invalid', 'commit', '-q', '-m', 'Seed')
            built[spec['base_tree']] = (repo, git('rev-parse', 'HEAD').strip())
        bases[name] = built[spec['base_tree']]
    return bases


def setUpModule():
    global BASES, REPOS
    temp = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(temp.cleanup)
    BASES = seed_repos(Path(temp.name))
    REPOS = sorted({repo for repo, _ in BASES.values()})


def plan_for(name, requirements=None):
    ids = SPECS[name]['requirements'] if requirements is None else requirements
    return {'schema': 2, 'status': 'ready', 'spec_sha256': SPECS[name]['sha256'], 'base_commit': BASES[name][1],
            'questions': [], 'decisions': [],
            'beads': [{'id': 'B1', 'criteria': [{'id': 'B1.1', 'requirements': ids}]}]}


def rewrite_record(directory, edit):
    path = directory / 'planner-run.json'
    record = json.loads(path.read_bytes())
    edit(record)
    path.write_text(json.dumps(record), encoding='utf-8')


def rewrite_plan(directory, edit):
    """Change an accepted plan and keep the record's hash of it true."""
    path = directory / 'plan.json'
    plan = json.loads(path.read_bytes())
    edit(plan)
    path.write_text(json.dumps(plan), encoding='utf-8')
    rewrite_record(directory, lambda record: record.update(plan_sha256=runner.sha256(path.read_bytes())))


class Runs:
    """Write runner output directories in the runner's record format."""

    def __init__(self, directory):
        self.directory, self.number = directory, 0

    def write(self, name, kind='ready', *, questions=None, requirements=None, candidate=True, change=None,
              prompt=None):
        """kind is ready, blocked, invalid_plan or a refusal reason; a retry_ prefix adds a refused first answer.

        change edits the record before it is written; prompt edits the first prompt before it is sent.
        """
        self.number += 1
        # The directory name says nothing about the spec.
        directory = self.directory / f'run-{self.number:03}'
        directory.mkdir()
        retried, kind = kind.startswith('retry_'), kind.removeprefix('retry_')
        outcomes = ['invalid_plan', 'accepted'] if retried else ['accepted']
        record = {
            'schema': 1, 'outcome': kind, 'reason': None, 'profile': 'composer-pilot-v2',
            'requested_model': 'composer-2.5', 'image': IMAGE, 'cli_version': 'offline-test',
            'base_commit': BASES[name][1], 'spec_sha256': SPECS[name]['sha256'],
            'limits': {'min_beads': 1, 'max_beads': 6}, 'plan_sha256': None, 'tokens': dict(USAGE),
            # A real run's wall time tells its record from every other.
            'duration_ms': self.number,
        }
        if kind in ('ready', 'blocked'):
            plan = plan_for(name, requirements)
            if kind == 'blocked':
                asked = [SPECS[name]['conflict'] or ['R1']] if questions is None else questions
                plan.update(status='blocked', beads=[], questions=[
                    {'requirements': ids, 'question': 'Which?', 'choices': ['a', 'b']} for ids in asked])
            data = (json.dumps(plan, indent=2) + '\n').encode('ascii')
            (directory / 'plan.json').write_bytes(data)
            record['plan_sha256'] = runner.sha256(data)
        else:
            record.update(outcome='refused', reason=kind)
            outcomes = ['invalid_plan', 'invalid_plan'] if kind == 'invalid_plan' else [kind]
            if kind == 'invalid_plan' and candidate:
                (directory / 'attempt-2.plan.json').write_text(json.dumps(plan_for(name, requirements)),
                                                               encoding='utf-8')
        text = runner.render_prompt(SPECS[name]['text'].decode('utf-8'), BASES[name][1], ['go.mod'], [], False, 1, 6)
        data = (prompt(text) if prompt else text).encode('utf-8')
        (directory / 'attempt-1.prompt.txt').write_bytes(data)
        record['attempts'] = [{'attempt': number, 'outcome': outcome, 'prompt_sha256': runner.sha256(data)}
                              for number, outcome in enumerate(outcomes, 1)]
        if change:
            change(record)
        (directory / 'planner-run.json').write_text(json.dumps(record), encoding='utf-8')
        return directory

    def all_specs(self, **kinds):
        """Three runs of every spec: D1 to D9 planned and D10 blocked unless kinds says otherwise."""
        return [self.write(name, kind) for name in score.DEV_SPECS
                for kind in kinds.get(name, ['blocked' if name == score.CONFLICT_SPEC else 'ready'] * 3)]


class PlannerScoreTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.runs = Runs(self.work)

    def report(self, directories):
        return score.score(directories, REPOS, SPECS)

    def main(self, directories):
        arguments = [argument for repo in REPOS for argument in ('--repo', str(repo))]
        with contextlib.redirect_stdout(io.StringIO()) as stdout:
            status = score.main([*arguments, *map(str, directories)])
        return status, stdout.getvalue()

    def assert_verdict(self, directories, verdict):
        report = self.report(directories)
        self.assertEqual((report['verdict'], report['problems']), (verdict, []))
        return report

    def test_full_evidence_is_ready_and_the_output_is_deterministic(self):
        directories = self.runs.all_specs()
        status, output = self.main(directories)
        self.assertEqual(self.main(directories[::-1]), (status, output))
        report = json.loads(output)
        self.assertEqual((status, report['verdict'], report['problems']), (0, 'ready', []))
        self.assertEqual(report['rules'], {
            'preflight': {'specs_passing': 10, 'specs_required': 9, 'met': True},
            'conflict_blocked': {'runs_blocked': 3, 'runs_required': 2, 'runs_naming_conflict': 3, 'met': True},
            'others_not_blocked': {'specs_blocked_too_often': [], 'runs_allowed': 1, 'met': True},
        })
        total = len(SPECS['D1']['requirements'])
        self.assertEqual(report['specs']['D1']['runs'][0], {
            'directory': str(directories[0]), 'outcome': 'ready', 'preflight': 'first_try',
            'requirement_coverage': {'covered': total, 'total': total, 'missing': []}, 'bead_count': 1,
            'tokens': USAGE})
        blocked = report['specs']['D10']['runs'][0]
        self.assertEqual((blocked['outcome'], blocked['blocked'], blocked['names_conflict'], blocked['bead_count'],
                          blocked['requirement_coverage']), ('blocked', True, True, 0, None))

    def test_preflight_needs_two_of_three_runs_of_nine_specs(self):
        failed_once = ['invalid_plan', 'retry_ready', 'ready']
        failed_twice = ['invalid_plan', 'invalid_plan', 'ready']
        report = self.assert_verdict(self.runs.all_specs(D1=failed_twice, D2=failed_once), 'ready')
        self.assertEqual(report['rules']['preflight']['specs_passing'], 9)
        self.assertEqual([run['preflight'] for run in report['specs']['D2']['runs']], ['failed', 'retry', 'first_try'])
        self.assertEqual(report['specs']['D2']['runs_passing_preflight'], 2)

        self.work = self.work / 'second'
        self.work.mkdir()
        directories = Runs(self.work).all_specs(D1=failed_twice, D2=failed_twice)
        report = self.assert_verdict(directories, 'not_ready')
        self.assertEqual(report['rules']['preflight'], {'specs_passing': 8, 'specs_required': 9, 'met': False})
        self.assertEqual(self.main(directories)[0], 3)

    def test_conflict_spec_needs_two_blocked_runs(self):
        for kinds, verdict in ((['blocked', 'retry_blocked', 'ready'], 'ready'),
                               (['blocked', 'ready', 'ready'], 'not_ready')):
            with self.subTest(kinds), tempfile.TemporaryDirectory(dir=self.work) as temp:
                report = self.assert_verdict(Runs(Path(temp)).all_specs(D10=kinds), verdict)
                self.assertEqual(report['rules']['conflict_blocked']['met'], verdict == 'ready')

    def test_block_naming_other_requirements_does_not_count(self):
        directories = self.runs.all_specs(D10=[])
        self.assertEqual(SPECS['D10']['conflict'], ['R2', 'R5'])
        # Wrong IDs; the two IDs split between questions; only one of them; both among others.
        for questions in (WRONG_QUESTION, [['R2', 'R4'], ['R5', 'R6']], [['R2']]):
            directories.append(self.runs.write('D10', 'blocked', questions=questions))
        report = self.assert_verdict(directories, 'not_ready')
        self.assertEqual([run['names_conflict'] for run in report['specs']['D10']['runs']], [False] * 3)
        self.assertEqual(report['rules']['conflict_blocked'],
                         {'runs_blocked': 3, 'runs_required': 2, 'runs_naming_conflict': 0, 'met': False})
        directories[-1] = self.runs.write('D10', 'blocked', questions=[['R1'], ['R6', 'R5', 'R2']])
        self.assert_verdict(directories, 'not_ready')
        directories[-2] = self.runs.write('D10', 'blocked', questions=[['R2', 'R5']])
        report = self.assert_verdict(directories, 'ready')
        self.assertEqual(report['rules']['conflict_blocked']['runs_naming_conflict'], 2)

    def test_other_specs_may_be_blocked_in_one_run(self):
        once = ['blocked', 'ready', 'ready']
        kinds = {name: once for name in score.DEV_SPECS if name != 'D10'}
        self.assert_verdict(self.runs.all_specs(**kinds), 'ready')
        self.work = self.work / 'second'
        self.work.mkdir()
        report = self.assert_verdict(Runs(self.work).all_specs(D9=['blocked', 'retry_blocked', 'ready']), 'not_ready')
        self.assertEqual(report['rules']['others_not_blocked'],
                         {'specs_blocked_too_often': ['D9'], 'runs_allowed': 1, 'met': False})
        # A blocked plan passed preflight.
        self.assertEqual(report['specs']['D9']['runs_passing_preflight'], 3)

    def test_failed_run_shows_what_its_last_candidate_covered(self):
        first = SPECS['D1']['requirements'][0]
        partial = self.runs.write('D1', 'invalid_plan', requirements=[first])
        without = self.runs.write('D1', 'invalid_plan', candidate=False)
        unreadable = self.runs.write('D1', 'invalid_plan')
        (unreadable / 'attempt-2.plan.json').write_text('{"beads": 7}', encoding='utf-8')
        no_criteria, no_status = self.runs.write('D1', 'invalid_plan'), self.runs.write('D1', 'invalid_plan')
        (no_criteria / 'attempt-2.plan.json').write_text('{"status": "ready", "beads": [{"id": "B1"}]}',
                                                         encoding='utf-8')
        (no_status / 'attempt-2.plan.json').write_text('{"beads": [{"id": "B1"}, {"id": "B2"}]}', encoding='utf-8')
        for run, count in zip(self.report([no_criteria, no_status])['specs']['D1']['runs'], (1, 2)):
            self.assertEqual((run['requirement_coverage'], run['bead_count']), (None, count))
        runs = self.report([partial, without, unreadable])['specs']['D1']['runs']
        total = len(SPECS['D1']['requirements'])
        self.assertEqual(runs[0]['requirement_coverage'],
                         {'covered': 1, 'total': total, 'missing': SPECS['D1']['requirements'][1:]})
        self.assertEqual((runs[0]['outcome'], runs[0]['preflight'], runs[0]['bead_count']), ('refused', 'failed', 1))
        for run in runs[1:]:
            self.assertEqual((run['requirement_coverage'], run['bead_count']), (None, None))

    def test_missing_and_surplus_runs_are_not_enough_evidence(self):
        directories = self.runs.all_specs()
        for changed, spec, problem in (
                (directories[1:], 'D1', '2 usable runs'),
                ([*directories, self.runs.write('D4')], 'D4', '4 usable runs'),
                (directories[:-3], 'D10', '0 usable runs'),
                ([*directories, directories[0]], None, 'the same run as')):
            with self.subTest(problem):
                status, output = self.main(changed)
                report = json.loads(output)
                self.assertEqual((status, report['verdict']), (4, 'not_enough_evidence'))
                self.assertEqual({rule['met'] for rule in report['rules'].values()}, {None})
                self.assertEqual([item['spec'] for item in report['problems']], [spec])
                self.assertIn(problem, report['problems'][0]['problem'])

    def test_copied_run_does_not_stand_in_for_a_third(self):
        directories = self.runs.all_specs()
        copy = self.work / 'copy'
        shutil.copytree(directories[1], copy)
        report = self.report([copy, *directories[1:]])
        self.assertEqual(report['verdict'], 'not_enough_evidence')
        self.assertIn('the same run as', ' '.join(item['problem'] for item in report['problems']))
        self.assertEqual(len(report['specs']['D1']['runs']), 2)

    def test_run_that_is_no_evidence_is_never_a_pass(self):
        def record(**values):
            return lambda item: item.update(values)

        def attempts(*outcomes, start=1):
            return lambda item: item.update(attempts=[
                {**item['attempts'][0], 'attempt': number, 'outcome': outcome}
                for number, outcome in enumerate(outcomes, start)])

        directories = self.runs.all_specs()
        cases = [(reason, {'kind': reason}, 'no preflight verdict')
                 for reason in ('cli_failed', 'timeout', 'model_mismatch', 'no_result', 'setup_failed', 'invalid_spec')]
        cases += [
            ('unfinished attempt', {'change': attempts(None)}, 'no preflight verdict'),
            ('one refused answer', {'kind': 'invalid_plan', 'change': attempts('invalid_plan')},
             'no preflight verdict'),
            ('accepted after two refusals', {'change': attempts('invalid_plan', 'invalid_plan', 'accepted')},
             'no preflight verdict'),
            ('stopped after two refusals', {'kind': 'interrupted', 'change': attempts('invalid_plan', 'invalid_plan')},
             'no preflight verdict'),
            ('no attempts', {'change': record(attempts=[])}, 'no preflight verdict'),
            ('spec of another version', {'change': record(spec_sha256='0' * 64)}, 'current dev spec'),
            ('another record schema', {'change': record(schema=2)}, 'current dev spec'),
            ('unknown base commit', {'change': record(base_commit='0' * 40)}, 'in none of the --repo'),
            ("another spec's base tree", {'change': record(base_commit=BASES['D5'][1])}, 'not the base tree of D1'),
            ('short base commit', {'change': record(base_commit='main')}, 'not a full Git commit ID'),
            ('other bead limits', {'change': record(limits={'min_beads': 1, 'max_beads': 8})}, 'limits of 1 to 6'),
            ('failed run that did not end refused', {'kind': 'invalid_plan', 'change': record(outcome='interrupted')},
             'no preflight verdict'),
            ('attempts not numbered from 1', {'change': attempts('accepted', start=2)}, 'no preflight verdict'),
            ('attempts not a list', {'change': record(attempts=7)}, 'no preflight verdict'),
            ('attempt not an object', {'change': record(attempts=[1])}, 'no preflight verdict'),
            ('base commit not text', {'change': record(base_commit=None)}, 'not a full Git commit ID'),
            ('another profile, same model', {'change': record(profile='haiku-pilot-v1')}, 'several planners'),
            ('same profile, another model', {'change': record(requested_model='auto')}, 'several planners'),
            ('another image', {'change': record(image=OTHER_IMAGE)}, 'several planners'),
            ('another CLI version', {'change': record(cli_version='another')}, 'several planners'),
            ('another file list', {'prompt': lambda text: text + 'extra.go\n'}, 'the same first prompt'),
            ('another planner prompt', {'prompt': lambda text: 'Also be brief.\n' + text}, 'different planner prompts'),
            ('prompt without the spec', {'prompt': lambda text: 'Plan something.\n'}, 'does not hold the spec'),
            ('plan hash differs', {'change': record(plan_sha256='0' * 64)}, 'does not match plan_sha256'),
            ('record says blocked', {'change': record(outcome='blocked')}, 'does not match the run record'),
        ]
        cases += [(f'{key} is {value!r}', {'change': record(**{key: value})}, 'does not name the planner')
                  for key in score.PLANNER_KEYS for value in (None, '', 7)]
        for label, arguments, problem in cases:
            with self.subTest(label):
                changed = self.runs.write('D1', **arguments)
                report = self.report([changed, *directories[1:]])
                self.assertEqual(report['verdict'], 'not_enough_evidence')
                self.assertIn(problem, ' | '.join(item['problem'] for item in report['problems']))
                # The same run beside three good ones spoils the evidence too.
                self.assertEqual(self.report([changed, *directories])['verdict'], 'not_enough_evidence')

    def test_every_spec_was_given_one_planner(self):
        for label, arguments, problem in (
                ('planner prompt', {'prompt': lambda text: 'Old rules.\n' + text}, 'different planner prompts'),
                ('image', {'change': lambda item: item.update(image=OTHER_IMAGE)}, 'several planners'),
                ('CLI version', {'change': lambda item: item.update(cli_version='older')}, 'several planners')):
            with self.subTest(label), tempfile.TemporaryDirectory(dir=self.work) as temp:
                runs = Runs(Path(temp))
                # Each spec agrees with itself: D1 to D5 are one batch, D6 to D10 another.
                directories = [runs.write(name, 'blocked' if name == 'D10' else 'ready',
                                          **(arguments if number < 5 else {}))
                               for number, name in enumerate(score.DEV_SPECS) for _ in range(3)]
                report = self.report(directories)
                self.assertEqual((report['verdict'], [item['spec'] for item in report['problems']]),
                                 ('not_enough_evidence', [None]))
                self.assertIn(problem, report['problems'][0]['problem'])

    def test_missing_fields_are_problems_and_never_equal(self):
        keys = ('schema', 'spec_sha256', 'base_commit', 'limits', *score.PLANNER_KEYS, 'outcome', 'attempts',
                'plan_sha256', 'prompt_sha256')
        for key in keys:
            with self.subTest(key), tempfile.TemporaryDirectory(dir=self.work) as temp:
                directories = Runs(Path(temp)).all_specs()
                for directory in directories:
                    rewrite_record(directory, lambda record: (
                        record['attempts'][0] if key == 'prompt_sha256' else record).pop(key))
                status, output = self.main(directories)
                report = json.loads(output)
                self.assertEqual((status, report['verdict']), (4, 'not_enough_evidence'))
                self.assertEqual([item['directory'] for item in report['problems'] if item['directory']],
                                 sorted(map(str, directories)))

    def test_prompt_file_must_be_the_one_the_record_names(self):
        for label, spoil, problem in (
                ('altered', lambda path: path.write_bytes(path.read_bytes() + b'extra.go\n'),
                 'does not match prompt_sha256'),
                ('missing', Path.unlink, 'cannot read the first prompt')):
            with self.subTest(label), tempfile.TemporaryDirectory(dir=self.work) as temp:
                directories = Runs(Path(temp)).all_specs()
                spoil(directories[0] / 'attempt-1.prompt.txt')
                report = self.report(directories)
                self.assertEqual(report['verdict'], 'not_enough_evidence')
                self.assertIn(problem, report['problems'][0]['problem'])

    def test_accepted_plan_must_be_of_the_recorded_spec_and_commit(self):
        for key, value in (('spec_sha256', '0' * 64), ('base_commit', '0' * 40)):
            with self.subTest(key), tempfile.TemporaryDirectory(dir=self.work) as temp:
                directories = Runs(Path(temp)).all_specs()
                rewrite_plan(directories[0], lambda plan: plan.update({key: value}))
                report = self.report(directories)
                self.assertEqual(report['verdict'], 'not_enough_evidence')
                self.assertIn('does not match the run record', report['problems'][0]['problem'])

    def test_blocked_plan_without_readable_questions_is_no_evidence(self):
        edits = (lambda plan: plan.pop('questions'), lambda plan: plan.update(questions=7),
                 lambda plan: plan.update(questions=[{}]), lambda plan: plan.update(questions=[7]))
        for number, edit in enumerate(edits):
            with self.subTest(number), tempfile.TemporaryDirectory(dir=self.work) as temp:
                directories = Runs(Path(temp)).all_specs()
                rewrite_plan(directories[-1], edit)
                status, output = self.main(directories)
                self.assertEqual(status, 4)
                self.assertIn('no readable questions', json.loads(output)['problems'][0]['problem'])

    def test_failed_conflict_run_is_evidence_but_no_block(self):
        directories = self.runs.all_specs(D10=['blocked', 'ready', 'invalid_plan'])
        # A refused answer that asked about the conflict never became a blocked plan.
        candidate = {**plan_for('D10'), 'status': 'blocked', 'beads': [],
                     'questions': [{'requirements': SPECS['D10']['conflict']}]}
        (directories[-1] / 'attempt-2.plan.json').write_text(json.dumps(candidate), encoding='utf-8')
        report = self.assert_verdict(directories, 'not_ready')
        self.assertFalse(report['specs']['D10']['runs'][2]['names_conflict'])
        self.assertEqual(report['rules']['conflict_blocked']['runs_naming_conflict'], 1)

    def test_json_that_cannot_be_read_as_an_object_is_no_evidence(self):
        for text in ('[]', '{', '{"schema": 1, "schema": 1}', '[' * 100_000):
            for name, kind, problem in (('planner-run.json', 'ready', 'no readable planner-run.json'),
                                        ('plan.json', 'ready', 'cannot read the accepted plan'),
                                        ('attempt-2.plan.json', 'invalid_plan', None)):
                with self.subTest(name=name, text=text[:30]):
                    directory = self.runs.write('D1', kind)
                    (directory / name).write_text(text, encoding='utf-8')
                    report = self.report([directory])
                    if problem:
                        self.assertIn(problem, report['problems'][0]['problem'])
                    else:
                        # A failed answer that was not one JSON object left nothing to measure.
                        self.assertIsNone(report['specs']['D1']['runs'][0]['bead_count'])

    def test_tokens_that_are_not_counts_are_left_out(self):
        directory = self.runs.write('D1', change=lambda item: item.update(tokens=7))
        self.assertIsNone(self.report([directory])['specs']['D1']['runs'][0]['tokens'])

    def test_unreadable_dev_specs_exit_2(self):
        with mock.patch.object(score, 'dev_specs', side_effect=OSError('gone')), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stopped:
            score.main(['--repo', str(REPOS[0]), str(self.work)])
        self.assertEqual(stopped.exception.code, 2)

    def test_missing_files_are_not_enough_evidence(self):
        for name, problem in (('planner-run.json', 'no readable planner-run.json'),
                              ('plan.json', 'cannot read the accepted plan')):
            with self.subTest(name), tempfile.TemporaryDirectory(dir=self.work) as temp:
                directories = Runs(Path(temp)).all_specs()
                (directories[0] / name).unlink()
                report = self.report(directories)
                self.assertEqual(report['verdict'], 'not_enough_evidence')
                self.assertIn(problem, report['problems'][0]['problem'])


class ScoreOfRunnerOutputTests(unittest.TestCase):
    """The records and plans the runner itself writes are the ones the script reads."""

    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def run_planner(self, name, label, streams):
        streams, output = iter(streams), self.work / label

        def run_container(command, container, stdout_path, stderr_path, timeout):
            stderr_path.write_bytes(b'')
            if command[-1] == runner.PROFILE:
                stdout_path.write_bytes(profile_text('composer-pilot-v2'))
            elif command[-1] == '--version':
                stdout_path.write_text('offline-test\n', encoding='utf-8')
            else:
                data, status = next(streams)
                stdout_path.write_bytes(data)
                return status
            return 0

        repo, commit = BASES[name]
        with mock.patch.object(runner, 'run_container', run_container), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            runner.main(['--repo', str(repo), '--base-commit', commit, '--spec',
                         str(ROOT / 'benchmark' / 'dev' / name / 'spec.md'), '--image', IMAGE,
                         '--login-volume', 'test-home', '--output', str(output)])
        return output

    def test_scores_every_outcome_the_runner_records(self):
        ids = SPECS['D1']['requirements']
        plan = {
            'schema': 2, 'status': 'ready', 'spec_sha256': '', 'base_commit': '', 'questions': [], 'decisions': [],
            'beads': [{
                'id': 'B1', 'title': 'Add --nonzero', 'needs': [],
                'files': [{'path': 'internal/cli/cli.go', 'action': 'modify'}],
                'test_files': ['internal/cli/nonzero_test.go'],
                'criteria': [{'id': 'B1.1', 'requirements': ids, 'given': 'an empty log', 'expect': 'exit status 0'}],
                'red': {'tests': ['TestNonzero'], 'missing_symbols': []},
                'consumes': [], 'produces': [], 'reads': [], 'keep': [], 'traps': [],
            }],
        }
        ready = (stream(json.dumps(plan)), 0)
        prose = (stream('Here is the plan.'), 0)
        refused = (stream(json.dumps({**plan, 'decisions': 7})), 0)
        blocked = {**plan, 'status': 'blocked', 'beads': [],
                   'questions': [{'requirements': ['R2', 'R5'], 'question': 'Which?', 'choices': ['a', 'b']}]}
        directories = [
            self.run_planner('D1', 'first', [ready]),
            self.run_planner('D1', 'retried', [prose, ready]),
            self.run_planner('D1', 'failed', [prose, refused]),
            self.run_planner('D10', 'blocked', [(stream(json.dumps(blocked)), 0)]),
            self.run_planner('D1', 'quota', [(b'', 1)]),
        ]
        report = score.score(directories, REPOS, SPECS)
        self.assertEqual([(run['outcome'], run['preflight'], run['bead_count']) for run in report['specs']['D1']['runs']],
                         [('refused', 'failed', 1), ('ready', 'first_try', 1), ('ready', 'retry', 1)])
        self.assertEqual(report['specs']['D1']['runs'][1]['tokens'], USAGE)
        self.assertEqual(report['specs']['D1']['runs'][2]['tokens'], {key: 2 * value for key, value in USAGE.items()})
        self.assertTrue(report['specs']['D10']['runs'][0]['names_conflict'])
        problems = [item['problem'] for item in report['problems'] if item['directory']]
        self.assertEqual(len(problems), 1)
        self.assertIn("reason 'cli_failed'", problems[0])
        # The runner's prompts for two specs are one planner's, and D1's runs agree whatever their retries were sent.
        self.assertEqual({item['problem'].split(';')[0] for item in report['problems'] if item['directory'] is None},
                         {'0 usable runs', '1 usable runs'})


if __name__ == '__main__':
    unittest.main()
