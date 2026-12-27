"""What pilot-batch decides for a replay from an accepted test commit. No Docker and no Gas City.

    python3 -B -m unittest infra/tests/test_pilot_replay.py

The run directories are written here, and the judging module is a stand-in that passes a commit
unless the test names it. pilot-run and the gate are driven in the built image by
`lane-b-batch installed-replay`.
"""
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
PILOT_BATCH = ROOT / 'infra/pilot-profile/v2/pilot-batch'
# What infra/publisher/catalog.py accepts as an approved chain: exactly these keys.
APPROVED_KEYS = {'schema', 'base', 'plan_sha256', 'profile', 'config_sha256', 'commits'}
JUDGE = '''
import hashlib, json, sys
from pathlib import Path
here = Path(__file__).parent
args = dict(zip(sys.argv[1::2], sys.argv[2::2]))
with (here / 'calls').open('a') as out:
    out.write(json.dumps(args) + '\\n')
mode = json.loads((here / 'mode').read_text())
if args['--commit'] in mode.get('silent', []):
    sys.exit(0)
verdict = dict(stage=args['--stage'], bead=args['--bead'], parent=args['--parent'], commit=args['--commit'],
               seed=int(args['--seed']), plan_sha256=hashlib.sha256(Path(args['--plan']).read_bytes()).hexdigest(),
               result='pass', check=args['--stage'] + ':pass', reason='pass')
if '--test-commit' in args:
    verdict['test_commit'] = args['--test-commit']
if args['--commit'] in mode.get('refuse', []):
    verdict.update(result='quality', check=args['--stage'] + ':tests', reason='a test failed')
print(json.dumps(verdict))
sys.exit(0 if verdict['result'] == 'pass' else 10)
'''
BASE = '0' * 40
BEADS = ['C1', 'C2', 'C3']
PLAN = json.dumps({'schema': 2, 'base_commit': BASE, 'beads': [{'id': bead} for bead in BEADS]}).encode()
PLAN_SHA256 = hashlib.sha256(PLAN).hexdigest()
SOURCE, REPLAY = 'run-source', 'run-replay'
CONFIG, OLD_CONFIG = 'c' * 64, 'd' * 64


def sha(text):
    """A stand-in commit ID: 40 hex characters that differ for each text."""
    return hashlib.sha256(text.encode()).hexdigest()[:40]


def load():
    sys.dont_write_bytecode = True
    loader = importlib.machinery.SourceFileLoader('pilot_batch', str(PILOT_BATCH))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader('pilot_batch', loader))
    loader.exec_module(module)
    return module


class Case(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.runs = self.root / 'runs'
        self.batch = load()
        self.batch.JUDGE = self.root / 'judge.py'
        self.batch.JUDGE.write_text(JUDGE)
        self.batch.GIT_DIR = self.root / 'git'
        self.judge()
        # The source run accepted C1 and the tests of C2, then failed C2 green twice.
        self.c1_red, self.c1_green, self.c2_red = sha('c1 red'), sha('c1 green'), sha('c2 red')
        self.write_run(SOURCE, [
            self.verdict(SOURCE, 'C1', 'red', self.c1_red, BASE, attempt='ff-1'),
            self.verdict(SOURCE, 'C1', 'green', self.c1_green, self.c1_red, attempt='ff-2'),
            self.verdict(SOURCE, 'C2', 'red', sha('c2 red, no tests'), self.c1_green, attempt='ff-3', result='quality'),
            self.verdict(SOURCE, 'C2', 'red', self.c2_red, self.c1_green, attempt='ff-4', iteration=2),
            self.verdict(SOURCE, 'C2', 'green', sha('c2 green 1'), self.c2_red, attempt='ff-5', result='quality'),
            self.verdict(SOURCE, 'C2', 'green', sha('c2 green 2'), self.c2_red, attempt='ff-6', result='quality',
                         iteration=2),
        ], config=OLD_CONFIG)

    def copy(self):
        """A new path for the plan a replay writes."""
        self.copies = getattr(self, 'copies', 0) + 1
        return self.root / f'plan-copy-{self.copies}.json'

    def judge(self, **mode):
        (self.root / 'mode').write_text(json.dumps(mode))

    def judged(self):
        path = self.root / 'calls'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def verdict(self, run, bead, stage, commit, parent, *, attempt, result='pass', iteration=1, config=None,
                profile='composer-pilot-v2', plan=PLAN_SHA256, **fields):
        return {'type': 'verdict', 'run': run, 'profile': profile, 'plan_sha256': plan,
                'config_sha256': config or (OLD_CONFIG if run == SOURCE else CONFIG), 'bead': bead, 'stage': stage,
                'attempt': attempt, 'iteration': iteration, 'parent': parent, 'commit': commit, 'class': result,
                'check': f'{stage}:pass' if result == 'pass' else f'{stage}:tests', 'seed': 7,
                'started_at': '2026-12-27T10:00:00Z', 'ended_at': '2026-12-27T10:01:00Z', **fields}

    def write_run(self, run, records, *, config=CONFIG, plan=PLAN, **manifest):
        directory = self.runs / run
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'plan.json').write_bytes(plan)
        (directory / 'manifest.json').write_text(json.dumps({
            'schema': 1, 'kind': 'batch', 'run': run, 'base': BASE, 'beads': BEADS, 'plan_sha256': PLAN_SHA256,
            'profile': 'composer-pilot-v2', 'config_sha256': config, 'trial': None, **manifest}))
        self.write_ledger(run, records)
        return directory

    def write_ledger(self, run, records):
        (self.runs / run / 'ledger.jsonl').write_text(''.join(json.dumps(record) + '\n' for record in records))

    def ledger(self, run):
        return [json.loads(line) for line in (self.runs / run / 'ledger.jsonl').read_text().splitlines()]

    def edit_ledger(self, run, change):
        self.write_ledger(run, change(self.ledger(run)))

    def main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = self.batch.main([str(arg) for arg in args])
        return status, out.getvalue(), err.getvalue()

    def answer(self, *args):
        status, out, err = self.main(*args)
        self.assertEqual(status, 0, err)
        return json.loads(out)

    def refused(self, reason, *args):
        status, out, err = self.main(*args)
        self.assertEqual((status, out), (3, ''), err)
        self.assertIn(reason, err)


class ReplaySource(Case):
    """pilot-batch replay RUNS TEST_COMMIT PLAN_COPY: where a replay starts, or why there is none."""

    def test_names_the_run_bead_and_plan_that_accepted_the_tests(self):
        source = self.answer('replay', self.runs, self.c2_red, self.copy())
        self.assertEqual(source['replay'], {
            'source_run': SOURCE, 'bead': 'C2', 'test_commit': self.c2_red, 'start': self.c1_green,
            'source_profile': 'composer-pilot-v2', 'source_config_sha256': OLD_CONFIG})
        self.assertEqual(source.keys(), {'replay', 'ledger'})

    def test_writes_the_plan_the_tests_were_accepted_for(self):
        """The replay run takes this copy as its plan, so it is the plan the source run's manifest names."""
        copy = self.copy()
        self.answer('replay', self.runs, self.c2_red, copy)
        self.assertEqual(copy.read_bytes(), PLAN)

    def test_refuses_a_plan_copy_that_exists(self):
        copy = self.copy()
        copy.write_bytes(b'another plan')
        self.refused(f'cannot write the plan copy {copy}', 'replay', self.runs, self.c2_red, copy)
        self.assertEqual((copy.read_bytes(), self.judged()), (b'another plan', []))

    def test_the_ledger_starts_with_the_accepted_verdicts_up_to_the_tests(self):
        """The gate reads its lineage from these. Failed attempts and later stages are left out."""
        seeds = self.answer('replay', self.runs, self.c2_red, self.copy())['ledger']
        self.assertEqual([(seed['bead'], seed['stage'], seed['commit'], seed['parent'], seed['class'])
                          for seed in seeds],
                         [('C1', 'red', self.c1_red, BASE, 'pass'), ('C1', 'green', self.c1_green, self.c1_red, 'pass'),
                          ('C2', 'red', self.c2_red, self.c1_green, 'pass')])
        # The source run's own records apart from the attempt, which no new attempt bead can match.
        self.assertEqual([seed['attempt'] for seed in seeds], [f'{SOURCE}/ff-1', f'{SOURCE}/ff-2', f'{SOURCE}/ff-4'])
        self.assertTrue(all(not self.batch_bead_id(seed['attempt']) for seed in seeds))
        self.assertTrue(self.batch_bead_id('ff-4'))
        originals = {record['attempt']: record for record in self.ledger(SOURCE)}
        for seed in seeds:
            self.assertEqual({**seed, 'attempt': seed['attempt'].split('/')[1]},
                             originals[seed['attempt'].split('/')[1]])

    @staticmethod
    def batch_bead_id(attempt):
        """Whether batch-stage would take this for an attempt bead's ID (its BEAD_ID)."""
        source = (ROOT / 'infra/pilot-workflow/batch-stage').read_text()
        pattern = re.search(r"^BEAD_ID = re\.compile\(r'(.+)'\)$", source, re.M)[1]
        return re.fullmatch(pattern, attempt) is not None

    def test_the_first_bead_starts_from_the_base(self):
        source = self.answer('replay', self.runs, self.c1_red, self.copy())
        self.assertEqual((source['replay']['bead'], source['replay']['start']), ('C1', BASE))
        self.assertEqual([seed['commit'] for seed in source['ledger']], [self.c1_red])

    def test_reruns_the_judging_rules_on_every_commit_up_to_the_tests(self):
        copy = self.copy()
        self.answer('replay', self.runs, self.c2_red, copy)
        # Judged against the copy the replay run will use, not a second read of the source run's file.
        common = {'--git-dir': str(self.batch.GIT_DIR), '--plan': str(copy), '--seed': '7'}
        self.assertEqual(self.judged(), [
            {**common, '--bead': 'C1', '--stage': 'red', '--parent': BASE, '--commit': self.c1_red},
            {**common, '--bead': 'C1', '--stage': 'green', '--parent': BASE, '--commit': self.c1_green,
             '--test-commit': self.c1_red},
            {**common, '--bead': 'C2', '--stage': 'red', '--parent': self.c1_green, '--commit': self.c2_red}])

    def test_refuses_tests_the_judging_rules_no_longer_accept(self):
        self.judge(refuse=[self.c2_red])
        self.refused(f'the judging rules no longer accept, in {SOURCE}: C2 red (red:tests)',
                     'replay', self.runs, self.c2_red, self.copy())

    def test_refuses_tests_built_on_a_commit_the_judging_rules_no_longer_accept(self):
        self.judge(refuse=[self.c1_green])
        self.refused('the judging rules no longer accept', 'replay', self.runs, self.c2_red, self.copy())
        self.judge(silent=[self.c1_red])
        self.refused('C1 red (infra:judge-output)', 'replay', self.runs, self.c2_red, self.copy())

    def test_refuses_a_commit_that_is_not_a_full_id(self):
        for commit in (self.c2_red[:12], self.c2_red.upper(), self.c2_red + '0', 'HEAD', ''):
            self.refused('full 40-character ID', 'replay', self.runs, commit, self.copy())
        self.assertEqual(self.judged(), [])

    def test_refuses_a_commit_no_run_accepted_as_tests(self):
        self.refused(f"no run has a passing red verdict for {sha('other')}", 'replay', self.runs, sha('other'), self.copy())
        self.refused(f'no run has a passing red verdict for {BASE}', 'replay', self.runs, BASE, self.copy())
        # An accepted implementation commit is not a test commit, and says so.
        self.refused(f'{SOURCE} has it as C1 green (pass)', 'replay', self.runs, self.c1_green, self.copy())
        self.assertEqual(self.judged(), [])

    def test_refuses_tests_that_failed_the_red_check(self):
        commit = sha('c2 red, no tests')
        self.refused(f'no run has a passing red verdict for {commit}: {SOURCE} has it as C2 red (quality)',
                     'replay', self.runs, commit, self.copy())
        self.assertEqual(self.judged(), [])

    def test_refuses_a_red_verdict_without_an_accepted_commit_before_it(self):
        self.edit_ledger(SOURCE, lambda rows: [row for row in rows if row['attempt'] != 'ff-2'])
        self.refused('C1 has 0 accepted green commits, not one', 'replay', self.runs, self.c2_red, self.copy())

    def test_refuses_a_red_verdict_that_is_not_on_the_accepted_commit_before_it(self):
        def move(rows):
            rows[3]['parent'] = self.c1_red
            return rows
        self.edit_ledger(SOURCE, move)
        self.refused('the accepted C2 red commit is not on the accepted commit before it',
                     'replay', self.runs, self.c2_red, self.copy())

    def test_refuses_a_red_verdict_for_another_plan(self):
        """The same plan and bead: the verdict must be for the plan its run stores."""
        def other_plan(rows):
            rows[3]['plan_sha256'] = 'e' * 64
            return rows
        self.edit_ledger(SOURCE, other_plan)
        self.refused('the accepted C2 red verdict belongs to another run, plan, profile or config',
                     'replay', self.runs, self.c2_red, self.copy())

    def test_refuses_a_source_run_whose_plan_is_not_the_one_in_its_manifest(self):
        (self.runs / SOURCE / 'plan.json').write_bytes(PLAN + b'\n')
        self.refused(f'plan.json of {SOURCE} does not match the manifest plan_sha256',
                     'replay', self.runs, self.c2_red, self.copy())

    def test_refuses_a_red_verdict_for_a_bead_the_plan_does_not_have(self):
        self.edit_ledger(SOURCE, lambda rows: rows + [
            self.verdict(SOURCE, 'C9', 'red', sha('c9 red'), self.c1_green, attempt='ff-9')])
        self.refused(f"{SOURCE} accepted {sha('c9 red')} for 'C9', which is not a bead of its plan",
                     'replay', self.runs, sha('c9 red'), self.copy())

    def test_refuses_a_commit_two_runs_accepted(self):
        self.write_run('run-other', [self.verdict('run-other', 'C1', 'red', self.c1_red, BASE, attempt='ff-7')])
        self.refused(f'more than one passing red verdict names {self.c1_red}: run-other, {SOURCE}',
                     'replay', self.runs, self.c1_red, self.copy())

    def test_a_copy_of_the_verdict_in_another_run_is_not_a_source(self):
        """A replay run's ledger starts with its source's verdicts. They are still the source's."""
        seeds = self.answer('replay', self.runs, self.c2_red, self.copy())['ledger']
        self.write_run(REPLAY, seeds)
        # Control: the copy neither hides the source nor counts as a second one.
        self.assertEqual(self.answer('replay', self.runs, self.c2_red, self.copy())['replay']['source_run'], SOURCE)
        # Without the source's own record, the copy alone supports nothing.
        self.edit_ledger(SOURCE, lambda rows: [row for row in rows if row['attempt'] != 'ff-4'])
        self.refused(f'no run has a passing red verdict for {self.c2_red}', 'replay', self.runs, self.c2_red, self.copy())

    def test_single_bead_runs_are_not_searched(self):
        directory = self.runs / 'run-single'
        directory.mkdir()
        (directory / 'manifest.json').write_text(json.dumps({'run': 'run-single', 'task': 'help'}))
        self.assertEqual(self.answer('replay', self.runs, self.c2_red, self.copy())['replay']['source_run'], SOURCE)

    def test_refuses_when_a_run_cannot_be_read(self):
        directory = self.runs / 'run-damaged'
        directory.mkdir()
        (directory / 'manifest.json').write_text('{')
        self.refused('cannot read', 'replay', self.runs, self.c2_red, self.copy())
        (directory / 'manifest.json').write_text(json.dumps({'kind': 'batch'}))
        self.refused('cannot read the ledger of run-damaged', 'replay', self.runs, self.c2_red, self.copy())


class ReplayRun(Case):
    """chain, verify and report on the run that pilot-run prepare --from-test-commit made."""

    def setUp(self):
        super().setUp()
        source = self.answer('replay', self.runs, self.c2_red, self.copy())
        (self.root / 'calls').unlink()
        self.c2_green = sha('c2 green replayed')
        self.seeds = source['ledger']
        self.directory = self.write_run(REPLAY, self.seeds, replay=source['replay'], trial='rerun C2 green')
        self.launch = {'type': 'launch', 'run': REPLAY, 'bead': 'C2', 'stage': 'green', 'attempt': 'ff-20',
                       'iteration': 1, 'parent': self.c2_red}
        self.passing = self.verdict(REPLAY, 'C2', 'green', self.c2_green, self.c2_red, attempt='ff-20',
                                    test_commit=self.c2_red, bead_parent=self.c1_green)

    def accept(self, **changes):
        self.write_ledger(REPLAY, [*self.seeds, self.launch, {**self.passing, **changes}])

    def edit_manifest(self, change):
        path = self.directory / 'manifest.json'
        manifest = json.loads(path.read_text())
        change(manifest)
        path.write_text(json.dumps(manifest))

    def test_chain_names_the_one_commit_the_replay_accepted(self):
        self.accept()
        self.assertEqual(self.answer('chain', self.directory), {
            'schema': 1, 'kind': 'replay', 'run': REPLAY, 'source_run': SOURCE, 'bead': 'C2',
            'test_commit': self.c2_red, 'commit': self.c2_green, 'base': BASE, 'plan_sha256': PLAN_SHA256,
            'profile': 'composer-pilot-v2', 'config_sha256': CONFIG})
        self.assertEqual(self.judged(), [])

    def test_the_result_is_not_an_approved_chain(self):
        """The publisher takes exactly an approved chain's keys, so it refuses this."""
        self.accept()
        result = self.answer('chain', self.directory)
        self.assertNotEqual(result.keys(), APPROVED_KEYS)
        self.assertNotIn('commits', result)
        publisher = (ROOT / 'infra/publisher/catalog.py').read_text()
        self.assertIn("chain.keys() != {'schema', 'base', 'plan_sha256', 'profile', 'config_sha256', 'commits'}",
                      publisher)

    def test_verify_rejudges_the_green_commit_on_the_accepted_tests(self):
        self.accept()
        result = self.answer('verify', self.directory)
        self.assertEqual((result['kind'], result['commit']), ('replay', self.c2_green))
        self.assertEqual(self.judged(), [{
            '--git-dir': str(self.batch.GIT_DIR), '--plan': str(self.directory / 'plan.json'), '--bead': 'C2',
            '--stage': 'green', '--parent': self.c1_green, '--test-commit': self.c2_red, '--commit': self.c2_green,
            '--seed': '7'}])
        record, = (json.loads(path.read_text()) for path in self.directory.glob('verify-*.json'))
        self.assertEqual((record['ok'], record['approved_chain'], record['replay']), (True, None, result))

    def test_verify_refuses_a_commit_the_judging_rules_no_longer_accept(self):
        self.accept()
        self.judge(refuse=[self.c2_green])
        self.refused('the judging rules no longer accept: C2 green (green:tests)', 'verify', self.directory)
        record, = (json.loads(path.read_text()) for path in self.directory.glob('verify-*.json'))
        self.assertEqual((record['ok'], record['approved_chain'], record['replay']), (False, None, None))

    def test_nothing_is_accepted_before_the_green_verdict(self):
        self.write_ledger(REPLAY, [*self.seeds, self.launch])
        for action in ('chain', 'verify'):
            self.refused('C2 has 0 accepted green commits, not one', action, self.directory)
        self.accept(**{'class': 'quality'})
        self.refused('C2 has 0 accepted green commits, not one', 'chain', self.directory)
        self.assertEqual(self.judged(), [])

    def test_the_source_runs_green_verdict_is_not_the_replays(self):
        """A verdict under the source run's name cannot stand for one the replay's gate gave."""
        green = self.verdict(SOURCE, 'C2', 'green', self.c2_green, self.c2_red, attempt=f'{SOURCE}/ff-6')
        self.write_ledger(REPLAY, [*self.seeds, green])
        self.refused('the accepted C2 green verdict belongs to another run, plan, profile or config',
                     'chain', self.directory)
        # The replay's config is the one it was prepared under, not the source's.
        self.accept(config_sha256=OLD_CONFIG)
        self.refused('belongs to another run, plan, profile or config', 'chain', self.directory)

    def test_refuses_a_green_commit_that_is_not_on_the_test_commit(self):
        self.accept(parent=self.c1_green)
        self.refused('the accepted C2 green commit is not on the accepted commit before it', 'chain', self.directory)

    def test_refuses_two_accepted_green_commits(self):
        second = self.verdict(REPLAY, 'C2', 'green', sha('another'), self.c2_red, attempt='ff-21', iteration=2)
        self.write_ledger(REPLAY, [*self.seeds, self.passing, second])
        self.refused('C2 has 2 accepted green commits, not one', 'chain', self.directory)

    def test_refuses_a_ledger_that_no_longer_starts_from_the_named_tests(self):
        other = sha('weaker tests')
        self.write_ledger(REPLAY, [*self.seeds[:2], {**self.seeds[2], 'commit': other}, self.launch,
                                   {**self.passing, 'parent': other}])
        self.refused(f'the ledger of {REPLAY} does not start from the test commit its manifest names',
                     'chain', self.directory)
        self.write_ledger(REPLAY, [*self.seeds[:2], self.launch, self.passing])
        self.refused('C2 has 0 accepted red commits, not one', 'chain', self.directory)
        # The stages before the tests, too: the commit the bead starts from is part of the request.
        self.write_ledger(REPLAY, [self.seeds[0], {**self.seeds[1], 'commit': other},
                                   {**self.seeds[2], 'parent': other}, self.launch, self.passing])
        self.refused('does not start from the test commit its manifest names', 'chain', self.directory)

    def test_refuses_seed_verdicts_that_are_not_the_source_runs(self):
        self.write_ledger(REPLAY, [*self.seeds[:2], {**self.seeds[2], 'run': REPLAY, 'config_sha256': CONFIG},
                                   self.launch, self.passing])
        self.refused('the accepted C2 red verdict belongs to another run, plan, profile or config',
                     'chain', self.directory)
        self.accept()
        self.edit_manifest(lambda manifest: manifest['replay'].update(source_config_sha256='f' * 64))
        self.refused('belongs to another run, plan, profile or config', 'chain', self.directory)

    def test_refuses_a_damaged_replay_record(self):
        self.accept()
        original = (self.directory / 'manifest.json').read_text()
        changes = (
            lambda replay: replay.pop('source_run'), lambda replay: replay.update(extra='x'),
            lambda replay: replay.update(bead='C9'), lambda replay: replay.update(bead=2),
            lambda replay: replay.update(source_run=REPLAY), lambda replay: replay.update(test_commit='abc'),
            lambda replay: replay.update(start=''), lambda replay: replay.update(start=BASE[:12]),
            lambda replay: replay.update(source_config_sha256='0' * 40),
            lambda replay: replay.update(source_profile=''),
        )
        for change in changes:
            (self.directory / 'manifest.json').write_text(original)
            self.edit_manifest(lambda manifest: change(manifest['replay']))
            for action in ('chain', 'verify', 'report'):
                self.refused(f'{REPLAY} has no valid replay record in its manifest', action, self.directory)
        (self.directory / 'manifest.json').write_text(original)
        self.edit_manifest(lambda manifest: manifest.update(replay=[]))
        self.refused('no valid replay record', 'chain', self.directory)
        self.assertEqual(self.judged(), [])
        # Control: the untouched manifest is accepted.
        (self.directory / 'manifest.json').write_text(original)
        self.assertEqual(self.answer('chain', self.directory)['commit'], self.c2_green)

    def test_report_counts_only_the_replays_own_attempts(self):
        failed = self.verdict(REPLAY, 'C2', 'green', sha('c2 green bad'), self.c2_red, attempt='ff-19',
                              result='quality')
        self.write_ledger(REPLAY, [*self.seeds, {**self.launch, 'attempt': 'ff-19'}, failed,
                                   {**self.launch, 'iteration': 2}, {**self.passing, 'iteration': 2}])
        status, out, _ = self.main('report', self.directory)
        self.assertEqual(status, 0)
        self.assertEqual(out.splitlines(), [
            f'Run {REPLAY}: replay of C2 green, plan {PLAN_SHA256}',
            f'Base {BASE}, profile composer-pilot-v2, config {CONFIG}',
            f'Test commit {self.c2_red}, accepted by {SOURCE} under profile composer-pilot-v2, config {OLD_CONFIG}',
            'Trial: rerun C2 green',
            'C2 green attempt 1: quality (green:tests), 1 launch, 2026-12-27T10:00:00Z to 2026-12-27T10:01:00Z',
            f'C2 green attempt 2: pass (green:pass), 1 launch, commit {self.c2_green}, '
            '2026-12-27T10:00:00Z to 2026-12-27T10:01:00Z',
            'Accepted 1 of 1 stages; 1 failed attempts; 2 launches; 0 refused launches'])

    def test_a_replay_that_fails_every_attempt_exhausts_the_plan_like_a_batch(self):
        """The exhausted-plan rule is the batch's: copied passes never count as failures."""
        self.edit_ledger(SOURCE, lambda rows: rows[:4])
        status, out, _ = self.main('exhausted', self.runs, PLAN_SHA256, 2)
        self.assertEqual((status, out), (0, ''))
        failures = [self.verdict(REPLAY, 'C2', 'green', sha(f'bad {n}'), self.c2_red, attempt=f'ff-3{n}',
                                 result='quality', iteration=n) for n in (1, 2)]
        self.write_ledger(REPLAY, [*self.seeds, failures[0]])
        self.assertEqual(self.main('exhausted', self.runs, PLAN_SHA256, 2)[1], '')
        self.write_ledger(REPLAY, [*self.seeds, *failures])
        self.assertEqual(self.main('exhausted', self.runs, PLAN_SHA256, 2)[1], REPLAY)


class Batch(Case):
    """Control: a whole batch is read as before."""

    def setUp(self):
        super().setUp()
        self.commits = {(bead, stage): sha(f'{bead} {stage}') for bead in BEADS for stage in ('red', 'green')}
        records, parent = [], BASE
        for number, ((bead, stage), commit) in enumerate(self.commits.items()):
            records.append(self.verdict('run-batch', bead, stage, commit, parent, attempt=f'ff-{number}'))
            parent = commit
        self.directory = self.write_run('run-batch', records)

    def test_chain_and_verify_print_the_approved_chain(self):
        chain = self.answer('chain', self.directory)
        self.assertEqual(chain.keys(), APPROVED_KEYS)
        self.assertEqual([(entry['bead'], entry['stage'], entry['commit']) for entry in chain['commits']],
                         [(*step, commit) for step, commit in self.commits.items()])
        self.assertEqual(self.answer('verify', self.directory), chain)
        self.assertEqual(len(self.judged()), 6)
        record, = (json.loads(path.read_text()) for path in self.directory.glob('verify-*.json'))
        self.assertEqual(record['approved_chain'], chain)
        self.assertNotIn('replay', record)

    def test_a_batch_missing_a_stage_has_no_chain(self):
        self.edit_ledger('run-batch', lambda rows: rows[:-1])
        self.refused('C3 has 0 accepted green commits, not one', 'chain', self.directory)

    def test_report_lists_every_stage(self):
        status, out, _ = self.main('report', self.directory)
        self.assertEqual(status, 0)
        self.assertEqual(out.splitlines()[0], f'Run run-batch: 3 beads, plan {PLAN_SHA256}')
        self.assertEqual(out.splitlines()[-1], 'Accepted 6 of 6 stages; 0 failed attempts; 0 launches; '
                                               '0 refused launches')

    def test_usage(self):
        status, _, err = self.main('replay', self.runs)
        self.assertEqual(status, 2)
        self.assertIn('replay RUNS TEST_COMMIT', err)


if __name__ == '__main__':
    unittest.main()
