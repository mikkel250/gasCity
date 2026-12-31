"""What pilot-batch decides for a replay from an accepted test commit. No Docker and no Gas City.

    python3 -B -m unittest infra/tests/test_pilot_replay.py

batch-stage writes the ledgers here. The edited ones are made from them with the digest chain recomputed, since
a changed record alone is damage, which test_pilot_batch.py covers. The judging module is a stand-in that passes
a commit unless the test names it. pilot-run and the gate are driven in the built image by
`lane-b-batch installed-replay`.
"""
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
with mock.patch.object(sys, 'path', [str(ROOT / 'infra'), *sys.path]):
    from publisher import catalog as publisher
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
    verdict['commands'] = {'set': 'catalog-v1', 'compared': 248, 'complete': True}
if args['--commit'] in mode.get('refuse', []):
    verdict.update(result='quality', check=args['--stage'] + ':tests', reason='a test failed')
print(json.dumps(verdict))
sys.exit(0 if verdict['result'] == 'pass' else 10)
'''
BASE = '0' * 40
BEADS = ['C1', 'C2', 'C3']
# Only Catalog plans can be replayed.
SPEC = ROOT / 'infra/planner/specs/catalog-batch-v1.md'
PLAN = json.dumps({'schema': 2, 'base_commit': BASE, 'spec_sha256': hashlib.sha256(SPEC.read_bytes()).hexdigest(),
                   'beads': [{'id': bead} for bead in BEADS]}).encode()
PLAN_SHA256 = hashlib.sha256(PLAN).hexdigest()
PROFILE = 'composer-pilot-v2'
SOURCE, REPLAY = 'run-source', 'run-replay'
CONFIG, OLD_CONFIG = 'c' * 64, 'd' * 64


def sha(text):
    """A stand-in commit ID: 40 hex characters that differ for each text."""
    return hashlib.sha256(text.encode()).hexdigest()[:40]


def load(path):
    loader = importlib.machinery.SourceFileLoader('pilot_batch', str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader('pilot_batch', loader))
    loader.exec_module(module)
    return module


class Case(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.runs = self.root / 'runs'
        # Both programs in one directory, as build-image.sh installs them.
        tools = self.root / 'tools'
        tools.mkdir()
        for source in ('infra/pilot-profile/v2/pilot-batch', 'infra/pilot-workflow/batch-stage'):
            (tools / Path(source).name).write_bytes((ROOT / source).read_bytes())
        self.addCleanup(setattr, sys, 'dont_write_bytecode', sys.dont_write_bytecode)
        sys.dont_write_bytecode = True
        self.batch = load(tools / 'pilot-batch')
        self.gate = self.batch.batch_stage
        if sys.platform != 'linux':  # Only Linux has prctl.
            self.gate.LIBC = SimpleNamespace(prctl=lambda *_: 0)
        for sig in self.gate.STOP_SIGNALS:  # Judging again replaces these.
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
        self.batch.JUDGE = self.root / 'judge.py'
        self.batch.JUDGE.write_text(JUDGE)
        self.batch.GIT_DIR = self.root / 'git'
        self.batch.CATALOG_SPEC = SPEC
        self.gate.JUDGE = str(ROOT / 'infra/bead_judge/judge.py')  # Read for its command sets.
        self.judge()
        # The source run accepted C1 and the tests of C2, then failed C2 green twice.
        self.c1_red, self.c1_green, self.c2_red = sha('c1 red'), sha('c1 green'), sha('c2 red')
        self.write_run(SOURCE, config=OLD_CONFIG)
        self.dispatch(SOURCE)
        self.attempt(SOURCE, 'C1', 'red', self.c1_red, BASE, attempt='ff-1')
        self.attempt(SOURCE, 'C1', 'green', self.c1_green, self.c1_red, attempt='ff-2')
        self.attempt(SOURCE, 'C2', 'red', sha('c2 red, no tests'), self.c1_green, attempt='ff-3', result='quality')
        self.attempt(SOURCE, 'C2', 'red', self.c2_red, self.c1_green, attempt='ff-4', iteration=2)
        for number in (1, 2):
            self.attempt(SOURCE, 'C2', 'green', sha(f'c2 green {number}'), self.c2_red, attempt=f'ff-{4 + number}',
                         result='quality', iteration=number)

    def copy(self):
        """A new path for the plan a replay writes."""
        self.copies = getattr(self, 'copies', 0) + 1
        return self.root / f'plan-copy-{self.copies}.json'

    def judge(self, **mode):
        (self.root / 'mode').write_text(json.dumps(mode))

    def judged(self):
        path = self.root / 'calls'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def write_run(self, name, *, config=CONFIG, beads=BEADS, **manifest):
        directory = self.runs / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'plan.json').write_bytes(PLAN)
        (directory / 'spec.md').write_bytes(SPEC.read_bytes())
        (directory / 'manifest.json').write_text(json.dumps({
            'schema': 1, 'kind': 'batch', 'run': name, 'base': BASE, 'beads': beads, 'plan_sha256': PLAN_SHA256,
            'profile': PROFILE, 'config_sha256': config, 'trial': None, **manifest}))
        (directory / 'ledger.jsonl').write_bytes(b'')
        return directory

    def dispatch(self, name):
        """The record that pilot-run launch leaves of this run."""
        data = (self.runs / name / 'manifest.json').read_bytes()
        manifest = json.loads(data)
        subject = {key: manifest[key] for key in ('run', 'plan_sha256', 'task') if key in manifest}
        (self.runs / name / 'dispatch.json').write_text(json.dumps({
            'workflow_id': f'ff-{name}', 'pre_launch': {**subject, 'manifest_sha256': hashlib.sha256(data).hexdigest()}}))

    def run_of(self, name):
        run = self.gate.Run(self.runs / name)
        run.load()
        return run

    def launch(self, name, bead, stage, parent, *, attempt, iteration=1):
        self.run_of(name).append('launch', bead=bead, stage=stage, attempt=attempt, iteration=iteration, parent=parent,
                                 launch=f'launch of {attempt}', n=1,
                                 pack_sha256=hashlib.sha256(f'pack of {attempt}'.encode()).hexdigest())

    def attempt(self, name, bead, stage, commit, parent, *, attempt, result='pass', iteration=1, **fields):
        """One launched and judged attempt, as batch-stage records it."""
        self.launch(name, bead, stage, parent, attempt=attempt, iteration=iteration)
        run, origin = self.run_of(name), dict(bead=bead, stage=stage, attempt=attempt, iteration=iteration, parent=parent)
        run.append('judging', **origin, commit=commit, seed=7, at='2026-12-27T10:00:00Z')
        run.append('verdict', **origin, commit=commit, seed=7, reason='stand-in', detail='',
                   check=f'{stage}:pass' if result == 'pass' else f'{stage}:scope',
                   started_at='2026-12-27T10:00:00Z', ended_at='2026-12-27T10:01:00Z', **{'class': result}, **fields,
                   **({'commands': {'set': 'catalog-v1', 'compared': 248, 'complete': True}} if stage == 'green' else {}))

    def ledger(self, name):
        return [json.loads(line) for line in (self.runs / name / 'ledger.jsonl').read_text().splitlines()]

    def edit_ledger(self, name, change):
        """Rewrite the ledger as a whole, with a digest chain that holds, computed from its description."""
        def digest(previous, body):
            return hashlib.sha256((previous + json.dumps(body, sort_keys=True)).encode()).hexdigest()

        previous, lines = digest('', self.run_of(name).identity), []
        for row in change(self.ledger(name)):
            body = {key: value for key, value in row.items() if key != 'digest'}
            previous = digest(previous, body)
            lines.append(json.dumps(dict(body, digest=previous), sort_keys=True) + '\n')
        (self.runs / name / 'ledger.jsonl').write_text(''.join(lines))

    def main(self, *args, stdin=''):
        if args[0] in ('replay', 'verify'):  # pilot-run gives its own process ID.
            args = (*args, os.getppid())
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(sys, 'stdin', io.StringIO(stdin)):
            status = self.batch.main([str(arg) for arg in args])
        return status, out.getvalue(), err.getvalue()

    def answer(self, *args):
        status, out, err = self.main(*args)
        self.assertEqual(status, 0, err)
        return json.loads(out)

    def refused(self, reason, *args, stdin=''):
        status, out, err = self.main(*args, stdin=stdin)
        self.assertEqual((status, out), (3, ''), err)
        self.assertIn(reason, err)

    def replay_run(self, commit, name=REPLAY, **manifest):
        """A prepared replay run, as pilot-run makes it. Returns (directory, what `replay` printed)."""
        source = self.answer('replay', self.runs, commit, self.copy())
        directory = self.write_run(name, **{'replay': source['replay'], 'trial': 'rerun one step', **manifest})
        status, out, err = self.main('seed', directory, stdin=json.dumps(source))
        self.assertEqual((status, out), (0, ''), err)
        return directory, source


class ReplaySource(Case):
    """pilot-batch replay RUNS TEST_COMMIT PLAN_COPY: where a replay starts, or why there is none."""

    def test_names_the_run_bead_and_plan_that_accepted_the_tests(self):
        source = self.answer('replay', self.runs, self.c2_red, self.copy())
        self.assertEqual(source['replay'], {
            'source_run': SOURCE, 'bead': 'C2', 'test_commit': self.c2_red, 'start': self.c1_green,
            'source_profile': PROFILE, 'source_config_sha256': OLD_CONFIG})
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

    def test_the_ledger_starts_with_the_accepted_stages_up_to_the_tests(self):
        """The gate reads its lineage from these. Failed attempts and later stages are left out."""
        rows = self.answer('replay', self.runs, self.c2_red, self.copy())['ledger']
        self.assertEqual([(row['type'], row['attempt']) for row in rows],
                         [(kind, f'{SOURCE}/{attempt}') for attempt in ('ff-1', 'ff-2', 'ff-4')
                          for kind in ('launch', 'judging', 'verdict')])
        self.assertIsNone(self.gate.BEAD_ID.fullmatch(rows[0]['attempt']))  # No new attempt bead can match it.
        originals = {(row['type'], row['attempt']): row for row in self.ledger(SOURCE)}
        for row in rows:
            # The source's record, apart from the identity and digest that the new ledger gives it.
            self.assertEqual(row.pop('source'), {'run': SOURCE, 'profile': PROFILE, 'config_sha256': OLD_CONFIG})
            row['attempt'] = row['attempt'].split('/')[1]
            original = originals[row['type'], row['attempt']]
            self.assertEqual(row, {key: value for key, value in original.items()
                                   if key not in ('run', 'profile', 'config_sha256', 'plan_sha256', 'digest')})

    def test_a_relaunched_attempt_gives_one_launch(self):
        self.write_run('run-relaunched')
        self.dispatch('run-relaunched')
        self.launch('run-relaunched', 'C1', 'red', BASE, attempt='ff-40')
        self.attempt('run-relaunched', 'C1', 'red', sha('relaunched'), BASE, attempt='ff-40')
        rows = self.answer('replay', self.runs, sha('relaunched'), self.copy())['ledger']
        self.assertEqual([row['type'] for row in rows], ['launch', 'judging', 'verdict'])

    def test_the_first_bead_starts_from_the_base(self):
        source = self.answer('replay', self.runs, self.c1_red, self.copy())
        self.assertEqual((source['replay']['bead'], source['replay']['start']), ('C1', BASE))
        self.assertEqual({row['stage'] for row in source['ledger']}, {'red'})

    def test_reruns_the_judging_rules_on_every_commit_up_to_the_tests(self):
        copy = self.copy()
        self.answer('replay', self.runs, self.c2_red, copy)
        # Judged against the copy the replay run will use, not a second read of the source run's file, and against the
        # installed spec, which no worker can change.
        common = {'--git-dir': str(self.batch.GIT_DIR), '--plan': str(copy), '--spec': str(SPEC), '--seed': '7'}
        self.assertEqual(self.judged(), [
            {**common, '--bead': 'C1', '--stage': 'red', '--parent': BASE, '--commit': self.c1_red},
            {**common, '--bead': 'C1', '--stage': 'green', '--parent': BASE, '--commit': self.c1_green,
             '--test-commit': self.c1_red},
            {**common, '--bead': 'C2', '--stage': 'red', '--parent': self.c1_green, '--commit': self.c2_red}])

    def test_refuses_tests_the_judging_rules_no_longer_accept(self):
        self.judge(refuse=[self.c2_red])
        self.refused(f'the judging rules no longer accept, in {SOURCE}: C2 red (red:tests: a test failed)',
                     'replay', self.runs, self.c2_red, self.copy())

    def test_refuses_tests_built_on_a_commit_the_judging_rules_no_longer_accept(self):
        self.judge(refuse=[self.c1_green])
        self.refused('the judging rules no longer accept', 'replay', self.runs, self.c2_red, self.copy())

    def test_a_judge_without_a_verdict_is_not_a_rule_refusal(self):
        self.judge(silent=[self.c1_red])
        status, out, err = self.main('replay', self.runs, self.c2_red, self.copy())
        self.assertEqual((status, out), (3, ''), err)
        self.assertIn(f'the judge could not decide, rerun prepare, in {SOURCE}: C1 red (infra:judge-output: '
                      'the judge gave no verdict: IndexError)', err)
        self.assertNotIn('no longer accept', err)
        # A rule refusal beside it settles the matter: rerunning would not help, and only the refusal is named.
        self.judge(silent=[self.c1_red], refuse=[self.c2_red])
        status, _, err = self.main('replay', self.runs, self.c2_red, self.copy())
        self.assertEqual(status, 3)
        self.assertIn(f'the judging rules no longer accept, in {SOURCE}: C2 red (red:tests: a test failed)', err)
        self.assertNotIn('rerun prepare', err)

    def use_spec(self, name, spec):
        """Have this run, its plan and its records speak of another spec."""
        directory = self.runs / name
        rows = self.ledger(name)
        plan = json.dumps({**json.loads(PLAN), 'spec_sha256': hashlib.sha256(spec).hexdigest()}).encode()
        digest = hashlib.sha256(plan).hexdigest()
        (directory / 'spec.md').write_bytes(spec)
        (directory / 'plan.json').write_bytes(plan)
        manifest = json.loads((directory / 'manifest.json').read_text())
        (directory / 'manifest.json').write_text(json.dumps({**manifest, 'plan_sha256': digest}))
        if (directory / 'dispatch.json').exists():
            self.dispatch(name)
        rows = [{**row, 'plan_sha256': digest} for row in rows]
        if spec != SPEC.read_bytes():  # What the judge compares in any other run.
            compared = {'commands': {'set': 'stockroom-v1', 'compared': 44, 'complete': True}}
            rows = [{**row, **compared} if 'commands' in row else row for row in rows]
        self.edit_ledger(name, lambda _: rows)

    def test_only_a_catalog_run_can_be_replayed(self):
        self.use_spec(SOURCE, SPEC.read_bytes())  # Control: the same edit with the same spec.
        self.answer('replay', self.runs, self.c2_red, self.copy())
        calls = len(self.judged())
        self.use_spec(SOURCE, b'- **R1.** Another program.\n')
        copy = self.copy()
        self.refused(f'{SOURCE}: its spec is not the Catalog spec, and only a Catalog run can be replayed',
                     'replay', self.runs, self.c2_red, copy)
        self.assertEqual((copy.exists(), len(self.judged())), (False, calls))

    def test_a_judge_that_did_not_compare_every_command_decides_nothing(self):
        self.batch.JUDGE.write_text(JUDGE.replace("'complete': True", "'complete': False"))
        self.refused(f'the judge could not decide, rerun prepare, in {SOURCE}: C1 green (infra:judge-output',
                     'replay', self.runs, self.c2_red, self.copy())

    def test_refuses_a_source_ledger_with_records_of_a_run_its_manifest_does_not_name(self):
        """The source's own tests still pass the chain's rules, so only this check sees it."""
        foreign = {'run': 'run-third', 'profile': PROFILE, 'config_sha256': OLD_CONFIG}
        self.edit_ledger(SOURCE, lambda rows: [
            dict(row, source=foreign) if row['attempt'] == 'ff-1' else row for row in rows])
        self.refused(f'{SOURCE}: the ledger has records of another run, but the manifest names no replay',
                     'replay', self.runs, self.c2_red, self.copy())
        self.assertEqual(self.judged(), [])

    def test_refuses_a_commit_that_is_not_a_full_id(self):
        for commit in (self.c2_red[:12], self.c2_red.upper(), self.c2_red + '0', 'HEAD', ''):
            self.refused('full 40-character ID', 'replay', self.runs, commit, self.copy())
        self.assertEqual(self.judged(), [])

    def test_refuses_a_commit_no_run_accepted_as_tests(self):
        for commit in (sha('other'), BASE):
            self.refused(f'no run has a passing red verdict for {commit}', 'replay', self.runs, commit, self.copy())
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
        self.refused('C1 has no accepted green commit', 'replay', self.runs, self.c2_red, self.copy())

    def test_refuses_a_red_verdict_that_is_not_on_the_accepted_commit_before_it(self):
        self.edit_ledger(SOURCE, lambda rows: [
            dict(row, parent=self.c1_red) if row['attempt'] == 'ff-4' else row for row in rows])
        self.refused('the accepted C2 red commit is not on the accepted commit before it',
                     'replay', self.runs, self.c2_red, self.copy())

    def test_refuses_a_source_run_that_batch_stage_would_refuse(self):
        ledger, plan = self.runs / SOURCE / 'ledger.jsonl', self.runs / SOURCE / 'plan.json'
        good = ledger.read_bytes()
        ledger.write_bytes(good.replace(b'stand-in', b'other', 1))
        self.refused('the ledger is DAMAGED', 'replay', self.runs, self.c2_red, self.copy())
        self.edit_ledger_for_another_plan(good)
        self.refused('is for another run, profile, configuration or plan',
                     'replay', self.runs, self.c2_red, self.copy())
        ledger.write_bytes(good)
        plan.write_bytes(PLAN + b'\n')
        self.refused('plan.json does not match the manifest plan_sha256',
                     'replay', self.runs, self.c2_red, self.copy())
        plan.write_bytes(PLAN)
        self.assertEqual(self.judged(), [])
        self.answer('replay', self.runs, self.c2_red, self.copy())

    def edit_ledger_for_another_plan(self, good):
        (self.runs / SOURCE / 'ledger.jsonl').write_bytes(good)
        self.edit_ledger(SOURCE, lambda rows: [
            dict(row, plan_sha256='e' * 64) if row['attempt'] == 'ff-4' else row for row in rows])

    def test_refuses_a_red_verdict_for_a_bead_the_plan_does_not_have(self):
        self.attempt(SOURCE, 'C9', 'red', sha('c9 red'), self.c1_green, attempt='ff-9')
        self.refused(f"{SOURCE} accepted {sha('c9 red')} for 'C9', which is not a bead of its plan",
                     'replay', self.runs, sha('c9 red'), self.copy())

    def test_refuses_a_commit_two_runs_accepted(self):
        self.write_run('run-other')
        self.dispatch('run-other')
        self.attempt('run-other', 'C1', 'red', self.c1_red, BASE, attempt='ff-7')
        self.refused(f'more than one passing red verdict names {self.c1_red}: run-other, {SOURCE}',
                     'replay', self.runs, self.c1_red, self.copy())

    def test_a_seed_in_another_run_is_not_a_source(self):
        """A replay run's ledger starts with its source's verdicts. They are still the source's."""
        self.replay_run(self.c2_red)
        self.dispatch(REPLAY)
        # Control: the seed neither hides the source nor counts as a second one.
        self.assertEqual(self.answer('replay', self.runs, self.c2_red, self.copy())['replay']['source_run'], SOURCE)
        # Without the source's own record, the seed alone supports nothing.
        self.edit_ledger(SOURCE, lambda rows: [row for row in rows if row['attempt'] != 'ff-4'])
        self.refused(f'no run has a passing red verdict for {self.c2_red}', 'replay', self.runs, self.c2_red, self.copy())

    def test_single_bead_runs_are_not_searched(self):
        directory = self.runs / 'run-single'
        for name in ('artifacts', 'tests', 'implementation'):
            (directory / name).mkdir(parents=True)
        (directory / 'manifest.json').write_text(json.dumps({'run': 'run-single', 'task': 'help'}))
        self.assertEqual(self.answer('replay', self.runs, self.c2_red, self.copy())['replay']['source_run'], SOURCE)
        self.dispatch('run-single')
        self.assertEqual(self.answer('replay', self.runs, self.c2_red, self.copy())['replay']['source_run'], SOURCE)

    def test_refuses_when_a_run_cannot_be_read(self):
        """It may hold the same commit, so the source would not be known to be the only one."""
        directory = self.write_run('run-damaged')
        good = (directory / 'manifest.json').read_bytes()
        (directory / 'manifest.json').write_text('{')
        self.refused('run-damaged may have been launched', 'replay', self.runs, self.c2_red, self.copy())
        (directory / 'manifest.json').write_bytes(good)
        self.dispatch('run-damaged')
        (directory / 'ledger.jsonl').write_text('{}\n')
        self.refused('run-damaged: the ledger is DAMAGED', 'replay', self.runs, self.c2_red, self.copy())
        (directory / 'ledger.jsonl').write_text('')
        self.assertEqual(self.judged(), [])
        self.answer('replay', self.runs, self.c2_red, self.copy())

    def test_judges_nothing_once_its_parent_is_gone(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            status = self.batch.main(['replay', str(self.runs), self.c2_red, str(self.copy()), str(os.getpid())])
        self.assertEqual((status, self.judged()), (3, []))
        self.assertIn('stopped before every commit', err.getvalue())


class Seed(Case):
    """pilot-batch seed RUN_DIR: the first records of a replay run's ledger."""

    def setUp(self):
        super().setUp()
        self.source = self.answer('replay', self.runs, self.c2_red, self.copy())

    def seed(self, answer=None, **manifest):
        directory = self.write_run(REPLAY, **{'replay': self.source['replay'], **manifest})
        return directory, json.dumps(self.source if answer is None else answer)

    def test_batch_stage_starts_the_green_step_from_the_accepted_tests(self):
        """The gate's own reader takes the ledger, and its lineage rule gives the tree and the test commit."""
        self.replay_run(self.c2_red)
        run = self.run_of(REPLAY)
        records = run.records()
        self.assertEqual(len(records), 9)
        self.assertEqual({row['run'] for row in records}, {REPLAY})
        self.assertEqual(self.gate.lineage(records, run, 'C2', 'green'), (self.c1_green, self.c2_red))
        # The step itself has no attempt yet: nothing to replay and no launch counted against it.
        self.assertFalse([row for row in records if (row['bead'], row['stage']) == ('C2', 'green')])
        # The next record of the gate continues the chain.
        self.attempt(REPLAY, 'C2', 'green', sha('new'), self.c2_red, attempt='ff-20')

    def test_refuses_a_ledger_that_is_not_empty(self):
        directory, _ = self.replay_run(self.c2_red)
        before = (directory / 'ledger.jsonl').read_bytes()
        self.refused('the ledger is not empty', 'seed', directory, stdin=json.dumps(self.source))
        self.assertEqual((directory / 'ledger.jsonl').read_bytes(), before)

    def test_refuses_another_bead_order_than_the_source_run_had(self):
        directory, answer = self.seed(beads=['C2', 'C1', 'C3'])
        self.refused('nor of a stage before it in the source run', 'seed', directory, stdin=answer)
        directory, answer = self.seed(beads=['C1', 'C3', 'C2'])
        self.refused('C3 has no accepted red commit', 'seed', directory, stdin=answer)

    def test_refuses_a_manifest_that_names_no_replay_or_another_one(self):
        directory, answer = self.seed(replay=None)
        self.refused('has records of another run, but the manifest names no replay', 'seed', directory, stdin=answer)
        directory, answer = self.seed({'ledger': []}, replay=None)
        self.refused(f'{REPLAY}: the manifest names no replay', 'seed', directory, stdin=answer)
        directory, answer = self.seed(replay={**self.source['replay'], 'test_commit': sha('other')})
        self.refused('does not start from the test commit its manifest names', 'seed', directory, stdin=answer)

    def test_refuses_an_answer_without_the_records(self):
        for answer in ('', '{}', '[]', '{"ledger": [{}]}', '{"ledger": [{"type": "launch"}]}'):
            directory, _ = self.seed()
            self.refused('cannot seed the ledger', 'seed', directory, stdin=answer)
        directory, _ = self.seed()
        # Verdicts alone, as slice 3's ledger rules refuse them.
        verdicts = [row for row in self.source['ledger'] if row['type'] == 'verdict']
        self.refused('cannot follow the start of its attempt', 'seed', directory, stdin=json.dumps({'ledger': verdicts}))


class ReplayRun(Case):
    """chain, verify and report on the run that pilot-run prepare --from-test-commit made."""

    def setUp(self):
        super().setUp()
        self.c2_green = sha('c2 green replayed')
        self.directory, _ = self.replay_run(self.c2_red, trial='rerun C2 green')
        (self.root / 'calls').unlink()

    def accept(self, commit=None, parent=None, **fields):
        self.attempt(REPLAY, 'C2', 'green', commit or self.c2_green, parent or self.c2_red, attempt='ff-20', **fields)

    def edit_manifest(self, change, directory=None):
        path = (directory or self.directory) / 'manifest.json'
        manifest = json.loads(path.read_text())
        change(manifest)
        path.write_text(json.dumps(manifest))

    def refused_everywhere(self, reason, directory=None):
        for action in ('chain', 'verify', 'report'):
            self.refused(reason, action, directory or self.directory)

    def test_chain_names_the_one_commit_the_replay_accepted(self):
        self.accept()
        self.assertEqual(self.answer('chain', self.directory), {
            'schema': 1, 'kind': 'replay', 'run': REPLAY, 'source_run': SOURCE, 'bead': 'C2',
            'test_commit': self.c2_red, 'commit': self.c2_green, 'base': BASE, 'plan_sha256': PLAN_SHA256,
            'profile': PROFILE, 'config_sha256': CONFIG})
        self.assertEqual(self.judged(), [])

    def test_the_result_is_not_an_approved_chain(self):
        """The publisher reads it as it reads an approved chain, and refuses it."""
        self.accept()
        result = self.answer('chain', self.directory)
        self.assertNotIn('commits', result)

        def read(chain):
            path = self.root / 'chain.json'
            path.write_text(json.dumps(chain))
            return publisher.approved_chain(SimpleNamespace(chain=path, plan_sha256=PLAN_SHA256),
                                            SimpleNamespace(base=BASE), SimpleNamespace(beads=BEADS))

        commits = [{'bead': bead, 'stage': stage, 'commit': sha(f'{bead} {stage}')}
                   for bead in BEADS for stage in ('red', 'green')]
        approved = {key: result[key] for key in ('schema', 'base', 'plan_sha256', 'profile', 'config_sha256')}
        # Control: with these commits, an approved chain's own keys are accepted.
        self.assertEqual(read({**approved, 'commits': commits}), {**approved, 'commits': commits})
        # Nor would a list of commits make a replay result publishable.
        for chain in (result, {**result, 'commits': commits}):
            with self.assertRaises(publisher.Refused) as refused:
                read(chain)
            self.assertEqual(str(refused.exception), 'invalid_approval')

    def test_a_ledger_with_every_stage_accepted_is_still_no_approved_chain(self):
        """A replay of the last step has a pass for every stage, five of them under another run's gate."""
        c2_green, c3_red = sha('c2 green'), sha('c3 red')
        self.write_run('run-long', config=OLD_CONFIG)
        self.dispatch('run-long')
        parent = BASE
        for number, (bead, stage, commit) in enumerate((
                ('C1', 'red', sha('1')), ('C1', 'green', sha('2')), ('C2', 'red', sha('3')),
                ('C2', 'green', c2_green), ('C3', 'red', c3_red))):
            self.attempt('run-long', bead, stage, commit, parent, attempt=f'gg-{number}')
            parent = commit
        directory, _ = self.replay_run(c3_red, 'run-last')
        (self.root / 'calls').unlink()
        self.attempt('run-last', 'C3', 'green', sha('c3 green'), c3_red, attempt='ff-30')
        # Control: as a replay it holds, and names the one commit it judged.
        result = self.answer('verify', directory)
        self.assertEqual((result['kind'], result['commit'], len(self.judged())), ('replay', sha('c3 green'), 1))
        # With the replay taken out of the manifest, nothing passes it off as a batch.
        self.edit_manifest(lambda manifest: manifest.pop('replay'), directory)
        self.refused_everywhere('has records of another run, but the manifest names no replay', directory)
        self.assertEqual(len(self.judged()), 1)

    def test_verify_rejudges_the_green_commit_on_the_accepted_tests(self):
        self.accept()
        result = self.answer('verify', self.directory)
        self.assertEqual((result['kind'], result['commit']), ('replay', self.c2_green))
        self.assertEqual(self.judged(), [{
            '--git-dir': str(self.batch.GIT_DIR), '--plan': str(self.directory / 'plan.json'),
            '--spec': str(self.directory / 'spec.md'), '--bead': 'C2',
            '--stage': 'green', '--parent': self.c1_green, '--test-commit': self.c2_red, '--commit': self.c2_green,
            '--seed': '7'}])
        record, = (json.loads(path.read_text()) for path in self.directory.glob('verify-*.json'))
        self.assertEqual((record['ok'], record['approved_chain'], record['replay']), (True, None, result))
        # The packs of its own launches. Those of the source run are in that run's file.
        self.assertEqual({row['bead'] + row['stage'] for row in record['packs']}, {'C2green'})
        self.assertEqual([row['pack_sha256'] for row in record['packs']],
                         [row['pack_sha256'] for row in self.ledger(REPLAY) if (row['type'], row['bead'], row['stage'])
                          == ('launch', 'C2', 'green')])

    def test_verify_refuses_a_commit_the_judging_rules_no_longer_accept(self):
        self.accept()
        self.judge(refuse=[self.c2_green])
        self.refused('the judging rules no longer accept: C2 green (green:tests)', 'verify', self.directory)
        record, = (json.loads(path.read_text()) for path in self.directory.glob('verify-*.json'))
        self.assertEqual((record['ok'], record['approved_chain'], record['replay']), (False, None, None))

    def test_nothing_is_accepted_before_the_green_verdict(self):
        self.launch(REPLAY, 'C2', 'green', self.c2_red, attempt='ff-19')
        for action in ('chain', 'verify'):
            self.refused('C2 has no accepted green commit', action, self.directory)
        self.accept(result='quality', iteration=2)
        self.refused('C2 has no accepted green commit', 'chain', self.directory)
        self.assertEqual(self.judged(), [])

    def test_only_the_replays_own_gate_gives_the_green_verdict(self):
        """A record of the source run cannot stand for the replayed step, nor the replay's own for an earlier one."""
        self.accept()
        good = self.ledger(REPLAY)
        source = good[0]['source']
        reason = 'is neither of the replayed step nor of a stage before it in the source run'
        for name, change in {
            'a green verdict of the source': lambda row: dict(row, source=source) if row['stage'] == 'green'
                                                          and row['bead'] == 'C2' else row,
            'tests of its own': lambda row: {key: value for key, value in row.items() if key != 'source'}
                                            if (row['bead'], row['stage']) == ('C2', 'red') else row,
            'tests under a bead ID, which the gate could take for a new attempt': lambda row: dict(
                row, attempt=row['attempt'].split('/')[-1]) if (row['bead'], row['stage']) == ('C2', 'red') else row,
            'tests of a third run': lambda row: dict(row, source=dict(source, run='run-third'))
                                                if (row['bead'], row['stage']) == ('C2', 'red') else row,
        }.items():
            with self.subTest(name):
                self.edit_ledger(REPLAY, lambda _: [change(row) for row in good])
                self.refused_everywhere(reason)
        self.edit_ledger(REPLAY, lambda _: good)
        self.edit_manifest(lambda manifest: manifest['replay'].update(source_config_sha256='f' * 64))
        self.refused_everywhere(reason)

    def test_refuses_a_green_commit_that_is_not_on_the_test_commit(self):
        self.accept(parent=self.c1_green)
        self.refused('the accepted C2 green commit is not on the accepted commit before it', 'chain', self.directory)

    def test_refuses_a_ledger_that_no_longer_starts_from_the_named_tests(self):
        self.accept()
        good, other = self.ledger(REPLAY), sha('weaker tests')

        def replaced(rows, old):
            return [{key: other if key in ('commit', 'parent') and value == old else value
                     for key, value in row.items()} for row in rows]

        # The tests, and the stages before them: the commit the bead starts from is part of the request.
        for old in (self.c2_red, self.c1_green):
            self.edit_ledger(REPLAY, lambda _: replaced(good, old))
            self.refused(f'{REPLAY}: the ledger does not start from the test commit its manifest names',
                         'chain', self.directory)
        self.edit_ledger(REPLAY, lambda _: good[:6] + good[9:])
        self.refused('C2 has no accepted red commit', 'chain', self.directory)
        self.edit_ledger(REPLAY, lambda _: good)
        self.assertEqual(self.answer('chain', self.directory)['commit'], self.c2_green)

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
            self.refused_everywhere(f'{REPLAY}: no valid replay record in the manifest')
        (self.directory / 'manifest.json').write_text(original)
        self.edit_manifest(lambda manifest: manifest.update(replay=[]))
        self.refused('no valid replay record', 'chain', self.directory)
        self.assertEqual(self.judged(), [])
        # Control: the untouched manifest is accepted.
        (self.directory / 'manifest.json').write_text(original)
        self.assertEqual(self.answer('chain', self.directory)['commit'], self.c2_green)

    def test_report_counts_only_the_replays_own_attempts(self):
        self.attempt(REPLAY, 'C2', 'green', sha('c2 green bad'), self.c2_red, attempt='ff-19', result='quality')
        self.launch(REPLAY, 'C2', 'green', self.c2_red, attempt='ff-20', iteration=2)
        head = [f'Run {REPLAY}: replay of C2 green, plan {PLAN_SHA256}',
                f'Base {BASE}, profile {PROFILE}, config {CONFIG}',
                f'Test commit {self.c2_red}, accepted by {SOURCE} under profile {PROFILE}, config {OLD_CONFIG}',
                'Trial: rerun C2 green',
                'C2 green attempt 1: quality (green:scope), 1 launch, 2026-12-27T10:00:00Z to 2026-12-27T10:01:00Z']
        status, out, err = self.main('report', self.directory)
        self.assertEqual((status, out.splitlines()), (0, [
            *head, 'C2 green attempt 2: no verdict, 1 launch',
            'Accepted 0 of 1 stages; 1 failed attempts; 1 without a verdict; 2 launches; 0 refused launches']), err)
        self.accept(iteration=2)
        self.assertEqual(self.main('report', self.directory)[1].splitlines(), [
            *head, f'C2 green attempt 2: pass (green:pass), 2 launches, commit {self.c2_green}, '
            '2026-12-27T10:00:00Z to 2026-12-27T10:01:00Z',
            'Accepted 1 of 1 stages; 1 failed attempts; 0 without a verdict; 3 launches; 0 refused launches'])

    def launch_snapshot(self):
        """What pilot-run launch prints of the run, as far as the runbook reads it."""
        manifest = json.loads((self.directory / 'manifest.json').read_text())
        return {key: manifest[key] for key in ('run', 'base', 'plan_sha256', 'profile', 'config_sha256', 'replay')}

    def compared(self, result, launch, **typed):
        """Paste the runbook's command after what the operator typed, in each shell. True if it accepts the result."""
        text = (ROOT / 'PILOT_RUNBOOK.md').read_text()
        block, = [part.split('```')[0] for part in text.split('```sh\n')[1:]
                  if 'The replay result matches the launch' in part.split('```')[0]]
        typed = {'RUN': REPLAY, 'SOURCE_RUN': SOURCE, 'BEAD': 'C2', 'TEST_COMMIT': self.c2_red, **typed}
        (self.root / 'plan.json').write_bytes(PLAN)  # The operator's own copy.
        (self.root / f'replay-{REPLAY}.json').write_text(json.dumps(result))
        (self.root / f'launch-{REPLAY}.txt').write_text(f'Launch snapshot:\n{json.dumps(launch)}\n')
        answers = set()
        for shell in (['/bin/bash'], *([[zsh, '-f']] if (zsh := shutil.which('zsh')) else [])):
            done = subprocess.run([*shell, '-c', block], cwd=self.root, env={**os.environ, **typed},
                                  capture_output=True, text=True, timeout=30)
            accepted = done.returncode == 0 and done.stdout == 'The replay result matches the launch\n'
            if not accepted:  # Refused by the comparison, not by a command that does not run.
                self.assertIn('DO NOT USE', done.stderr, shell)
            answers.add(accepted)
        answer, = answers
        return answer

    def test_the_runbook_check_compares_the_result_with_what_the_operator_typed(self):
        """The command an operator pastes, on sample files."""
        self.accept()
        result, launch = self.answer('chain', self.directory), self.launch_snapshot()
        self.assertTrue(self.compared(result, launch))
        for key in ('run', 'base', 'plan_sha256', 'profile', 'config_sha256', 'source_run', 'bead', 'test_commit', 'kind'):
            self.assertFalse(self.compared({**result, key: 'changed'}, launch), key)
        # Another ID in the result and the snapshot alike, as after a swap before the launch.
        for key, value in (('source_run', 'run-third'), ('bead', 'C1'), ('test_commit', sha('weaker tests'))):
            self.assertFalse(self.compared({**result, key: value},
                                           {**launch, 'replay': {**launch['replay'], key: value}}), key)
        other = 'e' * 64
        self.assertFalse(self.compared({**result, 'plan_sha256': other}, {**launch, 'plan_sha256': other}))
        self.assertFalse(self.compared({**result, 'run': 'run-other'}, {**launch, 'run': 'run-other'}))
        # The snapshot must agree too, and nothing typed may be missing.
        for key in ('source_run', 'bead', 'test_commit'):
            self.assertFalse(self.compared(result, {**launch, 'replay': {**launch['replay'], key: 'changed'}}), key)
        for name in ('SOURCE_RUN', 'BEAD', 'TEST_COMMIT'):
            self.assertFalse(self.compared(result, launch, **{name: ''}), name)
        self.assertFalse(self.compared({}, {}))

    def test_tests_swapped_before_the_launch_show_in_the_result(self):
        """Nothing in the container can tell: a commit, its records and the manifest all change together. The result
        names the test commit that was used, so the operator's own ID refuses it."""
        other = sha('weaker tests')
        self.edit_manifest(lambda manifest: manifest['replay'].update(test_commit=other))
        self.edit_ledger(REPLAY, lambda rows: [
            {key: other if value == self.c2_red else value for key, value in row.items()} for row in rows])
        self.dispatch(REPLAY)
        launch = self.launch_snapshot()
        self.accept(parent=other)
        result = self.answer('verify', self.directory)
        self.assertEqual((result['test_commit'], self.judged()[-1]['--test-commit']), (other, other))
        self.assertFalse(self.compared(result, launch))
        self.assertTrue(self.compared(result, launch, TEST_COMMIT=other))  # Only that ID refuses it.


class RunDirectory(Case):
    """How the commands that look at every run take a replay's directory, whose ledger is not empty before its launch."""

    def setUp(self):
        super().setUp()
        self.directory, _ = self.replay_run(self.c2_red)

    def launched(self, plan_sha256=PLAN_SHA256):
        status, out, err = self.main('launched', self.runs, plan_sha256)
        self.assertEqual(status, 0, err)
        return out.split()

    def blocks(self, reason):
        """Whatever plan or commit is asked about: the directory could be a launch that lost its record."""
        for args in (('launched', self.runs, PLAN_SHA256), ('launched', self.runs, 'e' * 64), ('workflows', self.runs),
                     ('replay', self.runs, self.c1_red, self.copy())):
            status, out, err = self.main(*args)
            self.assertEqual((status, out), (3, ''), args)
            self.assertIn(f'{REPLAY} may have been launched, and its records do not tell: ', err)
            self.assertIn(reason, err)

    def test_a_prepared_replay_blocks_no_run(self):
        self.assertEqual({path.name for path in self.directory.iterdir()}, self.batch.BATCH_ENTRIES)
        self.assertEqual(self.launched(), [SOURCE])
        self.assertEqual(self.main('workflows', self.runs)[:2], (0, f'{SOURCE} ff-{SOURCE}\n'))
        self.answer('replay', self.runs, self.c1_red, self.copy())
        # Nor does looking at it change it.
        self.assertEqual({path.name for path in self.directory.iterdir()}, self.batch.BATCH_ENTRIES)

    def test_a_launched_replay_is_a_launch_of_its_plan(self):
        """Whatever becomes of it, and whatever its ledger says then."""
        self.dispatch(REPLAY)
        self.assertEqual(self.launched(), [REPLAY, SOURCE])
        self.assertEqual(self.launched('e' * 64), [])
        self.attempt(REPLAY, 'C2', 'green', sha('good'), self.c2_red, attempt='ff-20')
        self.assertEqual(self.launched(), [REPLAY, SOURCE])
        (self.directory / 'ledger.jsonl').write_text('damaged')
        self.assertEqual(self.launched(), [REPLAY, SOURCE])

    def test_refuses_a_replay_whose_ledger_is_not_exactly_its_seeds(self):
        rows, more = self.ledger(REPLAY), 'the ledger holds more than the accepted stages that the replay starts from'
        own = dict(rows[6], stage='green', attempt='ff-20', parent=self.c2_red)
        del own['source']
        relaunched = dict(rows[6])
        failed = [dict(row, attempt=f'{SOURCE}/ff-3', commit=sha('c2 red, no tests')) for row in rows[6:9]]
        del failed[0]['commit']
        failed[2].update({'class': 'quality', 'check': 'red:scope'})
        for name, changed, reason in (
            ('one launch of its own', [*rows, own], more),
            ('a failed attempt before its tests', [*rows[:6], *failed, *rows[6:]], more),
            ('a second launch of its tests', [*rows[:6], relaunched, *rows[6:]], more),
            ('no verdict for its tests', rows[:-1], 'C2 has no accepted red commit'),
            ('no tests', rows[:-3], 'C2 has no accepted red commit'),
            ('no records', [], 'C1 has no accepted red commit'),
            ('other tests', [{key: sha('other') if key == 'commit' and value == self.c2_red else value
                              for key, value in row.items()} for row in rows], 'does not start from the test commit'),
        ):
            with self.subTest(name):
                self.edit_ledger(REPLAY, lambda _: changed)
                self.blocks(reason)
        self.edit_ledger(REPLAY, lambda _: rows)
        self.assertEqual(self.launched(), [SOURCE])

    def test_refuses_a_replay_that_the_gate_would_refuse(self):
        ledger, plan = self.directory / 'ledger.jsonl', self.directory / 'plan.json'
        good = ledger.read_bytes()
        ledger.write_bytes(good.replace(b'stand-in', b'other', 1))
        self.blocks('the ledger is DAMAGED')
        # Its writer finished every record before the run got its place.
        ledger.write_bytes(good + b'{"type": "launch"')
        self.blocks('the ledger holds more than')
        ledger.unlink()
        self.blocks('cannot read the ledger')
        os.mkfifo(ledger)
        self.blocks('cannot read the ledger')
        ledger.unlink()
        ledger.write_bytes(good)
        plan.write_bytes(PLAN + b'\n')
        self.blocks('plan.json does not match the manifest plan_sha256')
        plan.write_bytes(PLAN)
        self.assertEqual(self.launched(), [SOURCE])

    def test_refuses_a_replay_of_another_program(self):
        """Prepare makes none. This one was rewritten as a whole since."""
        ReplaySource.use_spec(self, REPLAY, SPEC.read_bytes())
        self.assertEqual(self.launched(), [SOURCE])
        ReplaySource.use_spec(self, REPLAY, b'- **R1.** Another program.\n')
        self.blocks('only a Catalog run can be replayed')

    def test_only_a_manifest_with_a_replay_excuses_a_ledger_with_records(self):
        path = self.directory / 'manifest.json'
        good = path.read_text()
        for replay, reason in ((None, 'holds the results of one'), ([], 'no valid replay record in the manifest'),
                               ({}, 'no valid replay record in the manifest')):
            path.write_text(json.dumps({**json.loads(good), 'replay': replay}))
            self.blocks(reason)
        path.write_text(good)
        self.assertEqual(self.launched(), [SOURCE])


class Batch(Case):
    """Control: a whole batch is read as before."""

    def setUp(self):
        super().setUp()
        self.commits = {(bead, stage): sha(f'{bead} {stage}') for bead in BEADS for stage in ('red', 'green')}
        self.directory, parent = self.write_run('run-batch'), BASE
        for number, ((bead, stage), commit) in enumerate(self.commits.items()):
            self.attempt('run-batch', bead, stage, commit, parent, attempt=f'ff-{number}')
            parent = commit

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
        self.refused('C3 has no accepted green commit', 'chain', self.directory)

    def test_usage(self):
        status, _, err = self.main('replay', self.runs)
        self.assertEqual(status, 2)
        self.assertIn('replay RUNS TEST_COMMIT', err)


if __name__ == '__main__':
    unittest.main()
