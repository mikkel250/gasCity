"""What pilot-batch makes of a batch ledger: exactly what batch-stage accepts. No Docker and no Gas City.

    python3 -B -m unittest infra/tests/test_pilot_batch.py

batch-stage writes the good ledgers here. The damaged ones are made from them, with the digest chain
recomputed where a case says so by `sealed`, which follows the chain's description, not its code.
"""
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
BASE, CONFIG = 'a' * 40, 'c' * 64
BEADS = ('C1', 'C2')
STEPS = [(bead, stage) for bead in BEADS for stage in ('red', 'green')]
# Stands in for judge.py: it accepts every commit but the ones listed beside it, and notes each request. On a
# commit listed as slow it waits for a child in another session, which it stops on TERM, as judge.py does.
JUDGE = '''import argparse, hashlib, json, os, signal, subprocess, sys
from pathlib import Path
parser = argparse.ArgumentParser()
for name in ('git-dir', 'plan', 'bead', 'stage', 'parent', 'commit', 'test-commit'):
    parser.add_argument('--' + name)
parser.add_argument('--seed', type=int)
args = parser.parse_args()
here = Path(__file__).parent
with (here / 'calls').open('a') as calls:
    calls.write(args.commit + '\\n')
if args.commit in (here / 'slow').read_text().split():
    child = subprocess.Popen(['/bin/sleep', '60'], start_new_session=True)
    def stop(*_):
        child.kill()
        os._exit(143)
    signal.signal(signal.SIGTERM, stop)
    (here / 'child.tmp').write_text(str(child.pid))
    (here / 'child.tmp').rename(here / 'child')
    child.wait()
ok = args.commit not in (here / 'rejected').read_text().split()
verdict = dict(stage=args.stage, bead=args.bead, parent=args.parent, commit=args.commit, seed=args.seed,
               plan_sha256=hashlib.sha256(Path(args.plan).read_bytes()).hexdigest(), reason='stand-in',
               result='pass' if ok else 'quality', check=args.stage + (':pass' if ok else ':scope'))
if args.test_commit:
    verdict['test_commit'] = args.test_commit
print(json.dumps(verdict))
sys.exit(0 if ok else 10)
'''

# Runs pilot-batch as its own process, under a parent that a test can kill.
RUNNER = '''import importlib.machinery, importlib.util, sys
from pathlib import Path
from types import SimpleNamespace
program, judge, directory, parent = sys.argv[1:]
loader = importlib.machinery.SourceFileLoader('pilot_batch', program)
module = importlib.util.module_from_spec(importlib.util.spec_from_loader('pilot_batch', loader))
loader.exec_module(module)
module.JUDGE = Path(judge)
if sys.platform != 'linux':
    module.batch_stage.LIBC = SimpleNamespace(prctl=lambda *_: 0)
sys.exit(module.main(['verify', directory, parent]))
'''


def load(path, name):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


def overdue(_sig, _frame):
    # Not TimeoutError: that is an OSError, which pilot-batch would turn into an ordinary refusal.
    raise AssertionError('still running after 10 seconds')


class Ledger(unittest.TestCase):
    def setUp(self):
        self.addCleanup(signal.signal, signal.SIGALRM, signal.signal(signal.SIGALRM, overdue))
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        # Both programs in one directory, as build-image.sh installs them.
        tools = self.root / 'tools'
        tools.mkdir()
        for source in ('infra/pilot-profile/v2/pilot-batch', 'infra/pilot-workflow/batch-stage'):
            (tools / Path(source).name).write_bytes((ROOT / source).read_bytes())
        self.addCleanup(setattr, sys, 'dont_write_bytecode', sys.dont_write_bytecode)
        sys.dont_write_bytecode = True
        self.program = load(tools / 'pilot-batch', 'pilot_batch')
        self.gate = load(tools / 'batch-stage', 'batch_stage_for_test')
        self.program.JUDGE = self.root / 'judge.py'
        self.program.JUDGE.write_text(JUDGE)
        self.rejected = self.root / 'rejected'
        self.rejected.write_text('')
        self.slow = self.root / 'slow'
        self.slow.write_text('')
        for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):  # verify replaces these.
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
        if sys.platform != 'linux':  # Only Linux has prctl.
            self.program.batch_stage.LIBC = SimpleNamespace(prctl=lambda *_: 0)
        # Stands in for gc: it prints the bead that a test wrote, or fails without one.
        self.program.batch_stage.CITY, self.program.batch_stage.GC = self.root, self.root / 'gc'
        self.program.batch_stage.GC.write_text(f'#!/bin/sh\nexec cat "{self.root}/bead.json"\n')
        self.program.batch_stage.GC.chmod(0o755)
        self.batch = self.new_run('run-good')
        self.fill(self.batch)
        self.path = self.batch.ledger
        self.good = self.path.read_bytes()
        self.lines = self.good.splitlines(keepends=True)
        self.rows = [json.loads(line) for line in self.lines]

    def new_run(self, name):
        directory = self.root / 'runs' / name
        (directory / 'packs').mkdir(parents=True)
        plan = json.dumps({'base_commit': BASE, 'beads': [{'id': bead} for bead in BEADS]}).encode()
        self.plan_sha256 = hashlib.sha256(plan).hexdigest()
        (directory / 'plan.json').write_bytes(plan)
        (directory / 'manifest.json').write_text(json.dumps({
            'kind': 'batch', 'run': name, 'base': BASE, 'plan_sha256': self.plan_sha256, 'config_sha256': CONFIG,
            'profile': 'test-profile', 'beads': list(BEADS), 'trial': 'A/A rerun'}))
        (directory / 'ledger.jsonl').touch()
        run = self.gate.Run(directory)
        run.load()
        return run

    def dispatch(self, run, **changed):
        """Record this run's launch, as pilot-run launch does. A None leaves the field out."""
        manifest = (run.directory / 'manifest.json').read_bytes()
        launch = {'run': run.name, 'base': BASE, 'plan_sha256': self.plan_sha256, 'beads': list(BEADS),
                  'manifest_sha256': hashlib.sha256(manifest).hexdigest(), **changed}
        (run.directory / 'dispatch.json').write_text(json.dumps({
            'workflow_id': 'root-1', 'pre_launch': {key: value for key, value in launch.items() if value is not None}}))

    def fill(self, run):
        """C1 red fails once; then every stage passes, each commit on the one before."""
        self.dispatch(run)
        parent = BASE
        for number, (bead, stage) in enumerate(STEPS, 1):
            if number == 1:
                self.attempt(run, bead, stage, 1, parent, 'f' * 40, 'quality', 'red:scope')
            commit = str(number) * 40
            self.attempt(run, bead, stage, 2 if number == 1 else 1, parent, commit, 'pass', f'{stage}:pass')
            parent = commit

    def attempt(self, run, bead, stage, iteration, parent, commit, result, check):
        origin = dict(bead=bead, stage=stage, attempt=f'{bead}-{stage}-{iteration}', iteration=iteration, parent=parent)
        run.append('launch', **origin)
        run.append('judging', **origin, commit=commit, seed=7)
        run.append('verdict', **origin, commit=commit, seed=7, check=check, reason='test', started_at='s', ended_at='e',
                   **{'class': result})

    def sealed(self, rows):
        """These rows with a digest chain that holds, as someone who rewrites the whole ledger would leave them."""
        def digest(previous, body):
            return hashlib.sha256((previous + json.dumps(body, sort_keys=True)).encode()).hexdigest()

        previous, done = digest('', self.batch.identity), b''
        for row in rows:
            body = {key: value for key, value in row.items() if key != 'digest'}
            previous = digest(previous, body)
            done += json.dumps(dict(body, digest=previous), sort_keys=True).encode() + b'\n'
        return done

    def call(self, *args):
        """(exit status, stdout, stderr) of one pilot-batch command."""
        if args[0] == 'verify':
            args = (*args, os.getppid())
        # A reader that opens a FIFO as a file would block for ever. The limit is per call, because an alarm
        # rings once and a subTest goes on after a failure.
        signal.alarm(10)
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
                status = self.program.main([str(arg) for arg in args])
        finally:
            signal.alarm(0)
        return status, out.getvalue(), err.getvalue()

    def calls(self):
        calls = self.root / 'calls'
        return calls.read_text().split() if calls.exists() else []

    def gate_accepts(self):
        """Whether batch-stage itself reads this ledger. It may cut off an unfinished line, so the file is put back."""
        data = self.path.read_bytes()
        try:
            return bool(self.gate.Run(self.batch.directory).load() or self.batch.records())
        except self.gate.Infrastructure:
            return False
        finally:
            self.path.write_bytes(data)

    def assert_refused(self, reason):
        self.assertFalse(self.gate_accepts(), 'batch-stage accepts this ledger, so the case proves nothing')
        judged, reruns = len(self.calls()), set(self.batch.directory.glob('verify-*'))
        for command in ('chain', 'verify', 'report'):
            with self.subTest(command=command):
                status, out, err = self.call(command, self.batch.directory)
                self.assertEqual((status, out), (3, ''))
                self.assertIn(reason, err)
        with self.subTest(command='exhausted'):
            status, out, err = self.call('exhausted', self.root / 'runs', self.plan_sha256, 2)
            self.assertEqual((status, out), (3, ''))
        self.assertEqual(len(self.calls()), judged, 'a commit from a refused ledger was judged')
        self.assertEqual(set(self.batch.directory.glob('verify-*')), reruns)

    def test_accepts_what_batch_stage_wrote(self):
        self.assertTrue(self.gate_accepts())
        commits = [{'bead': bead, 'stage': stage, 'commit': str(number) * 40}
                   for number, (bead, stage) in enumerate(STEPS, 1)]
        expected = {'schema': 1, 'base': BASE, 'plan_sha256': self.plan_sha256, 'profile': 'test-profile',
                    'config_sha256': CONFIG, 'commits': commits}
        status, out, err = self.call('chain', self.batch.directory)
        self.assertEqual((status, json.loads(out), self.calls()), (0, expected, []), err)
        status, out, err = self.call('report', self.batch.directory)
        self.assertEqual(status, 0, err)
        self.assertIn('Accepted 4 of 4 stages; 1 failed attempts; 0 without a verdict; 5 launches; '
                      '0 refused launches', out)
        self.assertIn('Trial: A/A rerun', out)
        self.assertNotIn('unfinished', out)
        status, out, err = self.call('verify', self.batch.directory)
        self.assertEqual((status, json.loads(out)), (0, expected), err)
        # verify judged every accepted commit again, and only those.
        self.assertEqual(self.calls(), [entry['commit'] for entry in commits])
        self.assertEqual(self.path.read_bytes(), self.good)

    def test_verify_reruns_the_judge_on_a_ledger_that_holds(self):
        """The chain can't show a rewritten ledger. The judge still refuses a commit that breaks the rules."""
        def forged(row):
            return dict(row, commit='e' * 40) if row.get('commit') == '4' * 40 else row

        self.path.write_bytes(self.sealed(map(forged, self.rows)))
        self.assertTrue(self.gate_accepts())
        self.assertEqual(self.call('chain', self.batch.directory)[0], 0)
        self.rejected.write_text('e' * 40)
        status, out, err = self.call('verify', self.batch.directory)
        self.assertEqual((status, out), (3, ''))
        self.assertIn('no longer accept: C2 green (green:scope)', err)
        self.assertEqual(len(self.calls()), 4)

    def test_refuses_a_broken_chain(self):
        changed = json.dumps(dict(self.rows[-1], reason='other words'), sort_keys=True).encode() + b'\n'
        for name, data in {
            'a changed record': b''.join(self.lines[:-1]) + changed,
            'a missing record': b''.join(self.lines[:3] + self.lines[4:]),
            'a repeated record': b''.join(self.lines + self.lines[-1:]),
            'other bytes': self.good.replace(b'": ', b'":', 1),
        }.items():
            with self.subTest(name):
                self.path.write_bytes(data)
                self.assert_refused('the ledger is DAMAGED and none of its verdicts count')

    def test_refuses_a_reordered_record(self):
        self.path.write_bytes(b''.join([self.lines[1], self.lines[0], *self.lines[2:]]))
        self.assert_refused('ledger record 1 does not continue the digest chain')
        # Recomputing the chain does not help: judging cannot come before its launch.
        self.path.write_bytes(self.sealed([self.rows[1], self.rows[0], *self.rows[2:]]))
        self.assert_refused('ledger record 1 cannot follow the start of its attempt')

    def test_refuses_a_forged_verdict_in_a_recomputed_chain(self):
        failed, last = self.rows[2], self.rows[-1]
        self.assertEqual((failed['class'], last['class']), ('quality', 'pass'))
        for name, rows, reason in (
            ('a failure turned into a pass', [*self.rows[:2], dict(failed, **{'class': 'pass'}), *self.rows[3:]],
             'is a pass verdict that cannot have check red:scope'),
            ('a second pass', [*self.rows[:2], dict(failed, check='red:pass', **{'class': 'pass'}), *self.rows[3:]],
             'is a second pass for its bead and stage'),
            ('a commit that was not judged', [*self.rows[:-1], dict(last, commit='e' * 40)],
             'does not match the judging record of its attempt'),
            ('a verdict without judging', [*self.rows[:-2], last], 'does not match the judging record'),
            ('a verdict of another run', [*self.rows[:-1], dict(last, run='run-other')], 'is for another run'),
            ('a verdict with another parent', [*self.rows[:-1], dict(last, parent=BASE)],
             'disagrees with the earlier records of its attempt'),
        ):
            with self.subTest(name):
                self.path.write_bytes(self.sealed(rows))
                self.assert_refused(reason)

    def test_refuses_a_chain_off_the_lineage(self):
        """batch-stage's reader allows it, and its lineage rule does not. No approved chain either way."""
        rows = [dict(row, parent=BASE) if row['attempt'] == 'C2-green-1' else row for row in self.rows]
        self.path.write_bytes(self.sealed(rows))
        self.assertTrue(self.gate_accepts())
        for command in ('chain', 'verify'):
            status, out, err = self.call(command, self.batch.directory)
            self.assertEqual((status, out), (3, ''))
            self.assertIn('the accepted C2 green commit is not on the accepted commit before it', err)

    def test_an_unfinished_last_record_does_not_count(self):
        # After a whole ledger it changes nothing but the report, and stays for batch-stage to cut off.
        torn = self.good + self.lines[0][:40]
        self.path.write_bytes(torn)
        self.assertTrue(self.gate_accepts())
        self.assertEqual([self.call(command, self.batch.directory)[0] for command in ('chain', 'verify')], [0, 0])
        status, out, _ = self.call('report', self.batch.directory)
        self.assertEqual(status, 0)
        self.assertIn('The last ledger record is unfinished', out)
        self.assertEqual(self.path.read_bytes(), torn)
        # A pass that lost only its newline is not a pass.
        self.path.write_bytes(self.good[:-1])
        for command in ('chain', 'verify'):
            status, out, err = self.call(command, self.batch.directory)
            self.assertEqual((status, out), (3, ''))
            self.assertIn('C2 has no accepted green commit', err)
        self.assertIn('Accepted 3 of 4 stages', self.call('report', self.batch.directory)[1])
        # Anywhere else an unfinished record is damage.
        self.path.write_bytes(self.lines[0] + self.lines[1][:40] + b'\n' + b''.join(self.lines[2:]))
        self.assert_refused('the ledger has a damaged record')

    def test_waits_for_a_writer(self):
        """The ledger is read under its lock, so a record that is still being written is not taken for a torn one."""
        lock = self.gate.wait_lock(self.batch.directory / 'ledger.lock', lambda: None, 1)
        self.addCleanup(lock.close)
        self.path.write_bytes(self.good[:-10])

        def finish():
            self.path.write_bytes(self.good)
            lock.close()

        writer = threading.Timer(.5, finish)
        writer.start()
        self.addCleanup(writer.join)
        status, out, _ = self.call('report', self.batch.directory)
        self.assertEqual(status, 0)
        self.assertIn('Accepted 4 of 4 stages', out)
        self.assertNotIn('unfinished', out)

    def test_refuses_what_is_not_a_regular_file(self):
        """Like batch-stage, it follows no symlink and never waits on a FIFO."""
        for name in ('manifest.json', 'plan.json', 'ledger.jsonl', 'ledger.lock'):
            path, kept = self.batch.directory / name, self.root / 'kept'
            for kind in ('symlink', 'fifo'):
                with self.subTest(f'{kind} as {name}'):
                    path.rename(kept)
                    path.symlink_to(kept) if kind == 'symlink' else os.mkfifo(path)
                    try:
                        status, out, _ = self.call('chain', self.batch.directory)
                    finally:
                        path.unlink()
                        kept.rename(path)
                    self.assertEqual((status, out), (3, ''))
        self.assertEqual(self.call('chain', self.batch.directory)[0], 0)

    def test_exhausted_counts_only_checked_verdicts(self):
        runs = self.root / 'runs'
        self.assertEqual(self.call('exhausted', runs, self.plan_sha256, 2)[:2], (0, ''))
        spent = self.new_run('run-spent')
        self.dispatch(spent)
        self.attempt(spent, 'C1', 'red', 1, BASE, 'f' * 40, 'quality', 'red:scope')
        self.assertEqual(self.call('exhausted', runs, self.plan_sha256, 2)[:2], (0, ''))
        self.attempt(spent, 'C1', 'red', 2, BASE, 'e' * 40, 'quality', 'red:scope')
        self.assertEqual(self.call('exhausted', runs, self.plan_sha256, 2)[:2], (0, 'run-spent'))
        # A damaged run of another plan is not read.
        self.path.write_bytes(self.good[1:])
        self.assertEqual(self.call('exhausted', runs, 'b' * 64, 2)[:2], (0, ''))

    def workflow(self, run, status='closed', **changed):
        """Record this run's launch, and what Gas City answers about its workflow."""
        self.dispatch(run)
        metadata = {'gc.kind': 'workflow', 'gc.var.run': run.name, 'gc.outcome': 'fail', **changed}
        (self.root / 'bead.json').write_text(json.dumps([{'id': 'root-1', 'status': status, 'metadata': metadata}]))

    def launch(self, run, iteration, attempt=None, stage='red'):
        run.append('launch', bead='C1', stage=stage, attempt=attempt or f'C1-{stage}-{iteration}',
                   iteration=iteration, parent=BASE)

    def exhausted(self):
        return self.call('exhausted', self.root / 'runs', self.plan_sha256, 2)

    def test_exhausted_counts_a_last_attempt_without_a_verdict(self):
        """A worker that sets gc.outcome=fail skips the gate, and after the last attempt nothing records the gap."""
        spent = self.new_run('run-spent')
        self.attempt(spent, 'C1', 'red', 1, BASE, 'f' * 40, 'quality', 'red:scope')
        self.launch(spent, 2)
        self.workflow(spent)
        self.assertEqual(self.exhausted()[:2], (0, 'run-spent'))
        # The attempt may still be running or held.
        for status in ('open', 'in_progress'):
            self.workflow(spent, status)
            self.assertEqual(self.exhausted()[:2], (0, ''))
        # No answer is not the answer "not exhausted", and neither is an answer without a status.
        self.workflow(spent, '')
        status, out, err = self.exhausted()
        self.assertEqual((status, out), (3, ''))
        self.assertIn('root-1 has no status', err)
        self.workflow(spent, **{'gc.var.run': 'run-other'})
        self.assertEqual(self.exhausted()[:2], (3, ''))
        (self.root / 'bead.json').unlink()
        self.assertEqual(self.exhausted()[:2], (3, ''))
        self.workflow(spent)
        for record in ('{}', 'no JSON'):
            (spent.directory / 'dispatch.json').write_text(record)
            self.assertEqual(self.exhausted()[:2], (3, ''))
        (spent.directory / 'dispatch.json').unlink()
        status, out, err = self.exhausted()
        self.assertEqual((status, out), (3, ''))
        self.assertIn('its records do not tell', err)

    def test_exhausted_counts_attempts_not_launches(self):
        run = self.new_run('run-relaunched')
        self.launch(run, 1)
        self.launch(run, 1)
        self.workflow(run)
        self.assertEqual(self.exhausted()[:2], (0, ''))
        # A last attempt that passed leaves the step accepted.
        self.attempt(run, 'C1', 'red', 2, BASE, 'e' * 40, 'pass', 'red:pass')
        self.assertEqual(self.exhausted()[:2], (0, ''))
        self.launch(run, 2, stage='green')
        self.launch(run, 2, stage='green')
        self.assertEqual(self.exhausted()[:2], (0, 'run-relaunched'))

    def other_plan(self):
        """As `prepare` of an unrelated plan would ask."""
        return self.call('exhausted', self.root / 'runs', 'b' * 64, 2)

    def spend(self, run):
        self.dispatch(run)
        for number, commit in ((1, 'f' * 40), (2, 'e' * 40)):
            self.attempt(run, 'C1', 'red', number, BASE, commit, 'quality', 'red:scope')
        # What a worker's launch and the cook also leave.
        (run.directory / 'C1/red').mkdir(parents=True)
        (run.directory / 'cook.json').write_text('{}')

    def single_bead(self, name, launched):
        directory = self.root / 'runs' / name
        for part in ('artifacts', 'tests', 'implementation'):
            (directory / part).mkdir(parents=True)
        manifest = json.dumps({'run': name, 'base': BASE, 'task': 'help', 'config_sha256': CONFIG})
        (directory / 'manifest.json').write_text(manifest)
        if launched:
            (directory / 'dispatch.json').write_text(json.dumps({'workflow_id': 'root-1', 'pre_launch': {
                'run': name, 'task': 'help', 'manifest_sha256': hashlib.sha256(manifest.encode()).hexdigest()}}))
            (directory / 'artifacts/red.json').write_text('{}')
        return directory

    @contextlib.contextmanager
    def damaged(self, directory, name, damage):
        """One entry of a run missing, unreadable or with these bytes. Afterwards it is as it was."""
        path, kept = directory / name, self.root / 'kept-entry'
        present = path.exists()
        if present:
            path.rename(kept)
        if damage == 'FIFO':
            os.mkfifo(path)
        elif damage == 'link':
            path.symlink_to(kept)
        elif damage != 'missing':
            path.write_bytes(damage)
        try:
            yield
        finally:
            path.unlink(missing_ok=True)
            if present:
                kept.rename(path)

    def altered(self, directory):
        """{entry: its changed forms}, each well-formed: only what the records say of each other gives them away."""
        def read(name):
            return json.loads((directory / name).read_bytes()) if (directory / name).exists() else {'pre_launch': {}}

        def forms(record, *changes):
            return [json.dumps({key: value for key, value in {**record, **change}.items() if value is not None}).encode()
                    for change in changes]

        manifest, dispatch = read('manifest.json'), read('dispatch.json')
        other = {'task': None, 'plan_sha256': 'b' * 64}
        subjects = ({}, other, {'plan_sha256': None, 'task': 'quiet'}, {'run': 'run-other'},
                    {'plan_sha256': None, 'task': None}, {'plan_sha256': 'b' * 64, 'task': 'help'})
        launches = [{'pre_launch': json.loads(data)} for data in forms(
            dispatch['pre_launch'], *subjects[1:], {'manifest_sha256': None}, {'manifest_sha256': 'b' * 64})]
        return {'manifest.json': [b'{}', b'[]', *(data + b'\n' for data in forms(manifest, *subjects))],
                'dispatch.json': [b'{}', b'[]', b'{"pre_launch": 1}', *forms(dispatch, *launches)],
                'plan.json': [b'{}'], 'ledger.jsonl': [b'{}\n'], 'cook.json': [b'{}']}

    REFUSED = (3, '')

    def assert_table(self, directory, table, spent):
        """table: {entry: {damage: answers}}. The answers are those of `exhausted` for the plan of these runs and
        for another plan, and of `workflows`: True for the usual answer, False for a refusal."""
        usual = (0, spent), (0, ''), self.call('workflows', self.root / 'runs')[:2]
        self.assertEqual(usual[2][0], 0)
        for name, rows in table.items():
            for damage, expected in rows.items():
                kinds = {'missing': ['missing'], 'unreadable': ['FIFO', 'link', b'{"a": '],
                         'altered': self.altered(directory)[name]}[damage]
                for kind in kinds:
                    with self.subTest(entry=name, damage=damage, kind=kind), self.damaged(directory, name, kind):
                        answers = self.exhausted(), self.other_plan(), self.call('workflows', self.root / 'runs')
                        for answer, normal, wanted in zip(answers, usual, expected):
                            if wanted:
                                self.assertEqual(answer[:2], normal, answer[2])
                            else:
                                self.assertEqual((answer[0], answer[2].count(directory.name) > 0), (3, True), answer)
        self.assertEqual((self.exhausted()[:2], self.other_plan()[:2],
                          self.call('workflows', self.root / 'runs')[:2]), usual)

    ALL, NONE, OTHER_PLANS = (True,) * 3, (False,) * 3, (False, True, True)

    def test_a_damaged_launched_run_never_loses_its_attempts(self):
        """Its identity must hold for anyone to pass it over. Its plan and ledger matter only to the same plan."""
        spent = self.new_run('run-spent')
        self.spend(spent)
        every, plan_only = (dict.fromkeys(('missing', 'unreadable', 'altered'), answers)
                            for answers in (self.NONE, self.OTHER_PLANS))
        self.assert_table(spent.directory, {
            'manifest.json': every, 'dispatch.json': every, 'plan.json': plan_only, 'ledger.jsonl': plan_only,
            # `launch` alone reads it, at once. Here it only shows that there was a launch.
            'cook.json': dict.fromkeys(every, self.ALL)}, 'run-spent')

    def test_a_run_that_was_never_launched_spent_nothing(self):
        """As long as it is exactly what prepare left. Launching it checks the rest."""
        prepared = self.new_run('run-prepared')
        self.assert_table(prepared.directory, {
            'manifest.json': {'missing': self.ALL,  # An interrupted prepare. pilot-run launches none.
                              'unreadable': self.NONE},
            'dispatch.json': dict.fromkeys(('unreadable', 'altered'), self.NONE),
            'plan.json': {'missing': self.NONE, 'unreadable': self.ALL, 'altered': self.ALL},
            'ledger.jsonl': dict.fromkeys(('missing', 'unreadable', 'altered'), self.NONE),
            'cook.json': dict.fromkeys(('unreadable', 'altered'), self.NONE)}, '')
        manifest = json.loads((prepared.directory / 'manifest.json').read_text())
        for changed, answer in (({}, True), ({'plan_sha256': 'b' * 64}, True), ({'run': 'run-other'}, False),
                                ({'plan_sha256': None}, False), ({'plan_sha256': ['x']}, False),
                                ({'task': 'help'}, False), ({'plan_sha256': None, 'task': 'help'}, False)):
            with self.subTest(manifest=changed), \
                    self.damaged(prepared.directory, 'manifest.json', json.dumps({**manifest, **changed}).encode()):
                self.assertEqual(self.exhausted()[0], 0 if answer else 3)

    def test_a_single_bead_run_blocks_a_batch_only_if_it_is_damaged(self):
        launched, prepared = self.single_bead('run-single', True), self.single_bead('run-ready', False)
        every = dict.fromkeys(('missing', 'unreadable', 'altered'), self.NONE)
        self.assert_table(launched, {'manifest.json': every, 'dispatch.json': every}, '')
        self.assert_table(prepared, {
            'manifest.json': {'missing': self.ALL, 'unreadable': self.NONE},
            'dispatch.json': dict.fromkeys(('unreadable', 'altered'), self.NONE),
            'cook.json': dict.fromkeys(('unreadable', 'altered'), self.NONE)}, '')
        for extra in ('artifacts/red.json', 'green-recheck-1', '.manifest.tmp', 'plan.json'):
            with self.subTest(extra), self.damaged(prepared, extra, b'{}'):
                self.assertEqual(self.exhausted()[:2], self.REFUSED)

    def test_every_stage_of_prepare_can_be_interrupted(self):
        directory = self.root / 'runs/run-half'
        directory.mkdir()
        for steps in (('plan.json', 'packs', 'ledger.jsonl', '.manifest.tmp'),
                      ('artifacts', 'tests', 'implementation', '.manifest.tmp')):
            for number in range(len(steps) + 1):
                with self.subTest(steps[:number]):
                    for name in steps[:number]:
                        (directory / name).touch() if '.' in name else (directory / name).mkdir()
                    self.assertEqual(self.exhausted()[:2], (0, ''))
                    self.assertEqual(self.call('workflows', self.root / 'runs')[:2], (0, 'root-1\n'))
                    # The same with anything that only a launch leaves.
                    for name in ('ledger.lock', 'stage.log', 'cook.json', 'C1'):
                        with self.damaged(directory, name, b''):
                            self.assertEqual(self.exhausted()[:2], self.REFUSED, name)
                    for name in steps[:number]:
                        (directory / name).unlink() if '.' in name else (directory / name).rmdir()

    def test_an_empty_ledger_counts_nothing_only_if_no_worker_had_a_tree(self):
        global BEADS
        self.addCleanup(globals().__setitem__, 'BEADS', BEADS)
        BEADS = ('packs', 'C2')  # prepare makes a directory of the first name in every run.
        run = self.new_run('run-empty')
        (run.directory / 'packs/packs.implementer.json').write_text('{}')
        self.assertEqual(self.exhausted()[:2], (0, ''))
        self.dispatch(run)
        self.assertEqual(self.exhausted()[:2], (0, ''))
        for tree in ('packs/red', 'packs/green', 'packs/attempts', 'C2/red'):
            with self.subTest(tree):
                (run.directory / tree).mkdir(parents=True)
                status, out, err = self.exhausted()
                self.assertEqual((status, out), self.REFUSED)
                self.assertIn('a worker had a tree, but the ledger is empty', err)
                self.assertEqual(self.other_plan()[:2], (0, ''))
                (run.directory / tree).rmdir()
        self.assertEqual(self.exhausted()[:2], (0, ''))

    def test_refuses_a_run_that_cannot_be_listed(self):
        spent = self.new_run('run-spent')
        self.spend(spent)
        kept = self.root / 'kept'
        spent.directory.rename(kept)
        for make in (lambda path: path.symlink_to(kept), Path.touch):
            make(spent.directory)
            self.assertEqual((self.exhausted()[:2], self.other_plan()[:2]), (self.REFUSED,) * 2)
            spent.directory.unlink()
        kept.rename(spent.directory)
        spent.directory.chmod(0)
        try:
            self.assertEqual((self.exhausted()[:2], self.other_plan()[:2]), (self.REFUSED,) * 2)
        finally:
            spent.directory.chmod(0o755)
        self.assertEqual(self.exhausted()[:2], (0, 'run-spent'))

    def test_workflows_lists_every_launch(self):
        runs = self.root / 'runs'
        launched = self.new_run('run-launched')
        self.assertEqual(self.call('workflows', runs), (0, 'root-1\n', ''))
        self.dispatch(launched)
        self.assertEqual(self.call('workflows', runs), (0, 'root-1\nroot-1\n', ''))
        record = json.loads((launched.directory / 'dispatch.json').read_text())
        for root in (None, '', 'a b', 7):  # None: a cook that was never confirmed.
            (launched.directory / 'dispatch.json').write_text(json.dumps(dict(record, workflow_id=root)))
            status, _, err = self.call('workflows', runs)
            self.assertEqual(status, 3)
            self.assertIn('run-launched/dispatch.json has no confirmed workflow ID', err)

    def test_read_takes_only_a_regular_json_file(self):
        path, kept = self.root / 'file.json', self.root / 'kept.json'
        kept.write_text('{"a": 1}\n')
        path.write_text('{"a": 1}\n')
        status, out, err = self.call('read', path)
        self.assertEqual((status, json.loads(out)), (0, {
            'sha256': hashlib.sha256(b'{"a": 1}\n').hexdigest(), 'value': {'a': 1}}), err)
        path.unlink()
        for name, make in (('a missing file', lambda: None), ('a link', lambda: path.symlink_to(kept)),
                           ('a FIFO', lambda: os.mkfifo(path)), ('a directory', path.mkdir),
                           ('half a file', lambda: path.write_text('{"a": ')), ('no value', path.touch),
                           ('two values', lambda: path.write_text('{} {}')),
                           ('no text', lambda: path.write_bytes(b'\xff{}')),
                           ('deep nesting', lambda: path.write_text('[' * 200000))):
            with self.subTest(name):
                make()
                status, out, err = self.call('read', path)
                self.assertEqual((status, out), (3, ''))
                self.assertIn('cannot read', err)
                if path.is_dir():
                    path.rmdir()
                else:
                    path.unlink(missing_ok=True)

    def test_report_takes_no_trial_that_is_not_a_reason(self):
        path = self.batch.directory / 'manifest.json'
        manifest = json.loads(path.read_text())
        for trial in (True, False, 0, 1, '', ' \t\n', [], ['x'], {}, {'a': 1}):
            with self.subTest(trial=trial):
                path.write_text(json.dumps(dict(manifest, trial=trial)))
                status, out, err = self.call('report', self.batch.directory)
                self.assertEqual((status, out), (3, ''))
                self.assertIn('a trial that is not a reason', err)
        for present in ({'trial': None}, {}):
            path.write_text(json.dumps({key: value for key, value in manifest.items() if key != 'trial'} | present))
            status, out, err = self.call('report', self.batch.directory)
            self.assertEqual(status, 0, err)
            self.assertNotIn('Trial', out)

    def test_report_shows_every_launched_attempt(self):
        run = self.new_run('run-open')
        self.attempt(run, 'C1', 'red', 1, BASE, 'f' * 40, 'quality', 'red:scope')
        self.launch(run, 2)
        self.launch(run, 2)
        status, out, err = self.call('report', run.directory)
        self.assertEqual(status, 0, err)
        lines = out.splitlines()
        self.assertIn('C1 red attempt 1: quality (red:scope), 1 launch, s to e', lines)
        self.assertIn('C1 red attempt 2: no verdict, 2 launches', lines)
        self.assertIn('C1 green: not launched', lines)
        self.assertIn('Accepted 0 of 4 stages; 1 failed attempts; 1 without a verdict; 3 launches; '
                      '0 refused launches', lines)

    def test_the_runbook_check_compares_the_chain_with_the_host_records(self):
        """The commands an operator pastes, on sample files."""
        text = (ROOT / 'PILOT_RUNBOOK.md').read_text()
        block, = [part.split('```')[0] for part in text.split('```sh\n')[1:] if part.startswith('jq -enr --arg run')]
        plan = '{"beads": []}\n'
        chain = {'schema': 1, 'base': BASE, 'plan_sha256': hashlib.sha256(plan.encode()).hexdigest(),
                 'profile': 'composer-pilot-v2', 'config_sha256': 'c' * 64, 'commits': []}
        launch = dict({key: chain[key] for key in ('base', 'plan_sha256', 'profile', 'config_sha256')}, run='run-1',
                      main='d' * 40)
        # The city's answer for the current main, to exactly the question in the runbook.
        docker = self.root / 'bin/docker'
        docker.parent.mkdir()
        docker.write_text('#!/bin/sh\n[ "$*" = "compose exec -T city git -C /factory/pilot rev-parse --verify '
                          'refs/heads/main" ] && cat main\n')
        docker.chmod(0o755)

        def compared(chain=json.dumps(chain), launch=launch, plan=plan, main=launch['main'], run='run-1'):
            for old in self.root.glob('approved-chain-*'):
                old.unlink()
            (self.root / f'approved-chain-{run}.json').write_text(chain)
            (self.root / 'main').write_text(main)
            (self.root / 'launch-run-1.txt').write_text(f'Run: run-1\nLaunch snapshot:\n{json.dumps(launch)}\n')
            (self.root / 'plan.json').write_text(plan)
            done = subprocess.run(['/bin/bash', '-c', block], cwd=self.root, capture_output=True, text=True, timeout=30,
                                  env={**os.environ, 'RUN': 'run-1', 'PATH': f"{docker.parent}:{os.environ['PATH']}"})
            return done.returncode == 0 and \
                done.stdout == 'The approved chain of run-1 matches the launch, plan.json and main\n'

        self.assertTrue(compared())
        for key in ('base', 'plan_sha256', 'profile', 'config_sha256'):
            self.assertFalse(compared(json.dumps({**chain, key: 'changed'})), key)
            self.assertFalse(compared(launch={**launch, key: 'changed'}), key)
            self.assertFalse(compared(json.dumps({**chain, key: None}), {**launch, key: None}), key)
        # Everything in the container agrees on another plan.
        wider = {'plan_sha256': '0' * 64}
        self.assertFalse(compared(json.dumps({**chain, **wider}), {**launch, **wider}))
        self.assertFalse(compared(plan=plan + '\n'))
        self.assertFalse(compared(launch={**launch, 'run': 'run-2'}))
        # main moved, or cannot be read, or the launch did not record it. And only another run's chain is here.
        self.assertFalse(compared(main='e' * 40))
        self.assertFalse(compared(main=''))
        self.assertFalse(compared(launch={**launch, 'main': None}, main=''))
        self.assertFalse(compared(run='run-2'))
        self.assertTrue(compared())
        for damaged in ('', 'no JSON', json.dumps(chain) * 2):
            self.assertFalse(compared(damaged), damaged)

    def slow_child(self):
        """The process that the stand-in judge is waiting for."""
        path, deadline = self.root / 'child', time.monotonic() + 10
        while not path.exists():
            self.assertLess(time.monotonic(), deadline, 'the judge never started')
            time.sleep(.02)
        return int(path.read_text())

    def assert_gone(self, pid):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(.05)
        os.kill(pid, signal.SIGKILL)
        self.fail("the judge's own child outlived it")

    def test_a_judge_timeout_stops_its_children_and_leaves_the_other_results(self):
        self.program.batch_stage.JUDGE_LIMIT = 2
        self.slow.write_text('2' * 40)
        status, out, err = self.call('verify', self.batch.directory)
        self.assertEqual((status, out), (3, ''))
        self.assertIn('no longer accept: C1 green (infra:timeout)', err)
        self.assert_gone(self.slow_child())
        record, = self.batch.directory.glob('verify-*.json')
        self.assertEqual([row['ok'] for row in json.loads(record.read_text())['results']], [True, False, True, True])

    def test_a_stopped_verify_stops_the_judge_and_its_children(self):
        self.slow.write_text('2' * 40)
        script = self.root / 'runner.py'
        script.write_text(RUNNER)
        argv = [sys.executable, '-I', '-B', str(script), str(self.root / 'tools/pilot-batch'),
                str(self.program.JUDGE), str(self.batch.directory)]
        # verify is told who its parent is, as pilot-run tells it.
        shell = ['/bin/sh', '-c', '"$@" "$$"; exit $?', '_', *argv]
        for name in ('TERM', 'INT', 'HUP', 'its parent was killed'):
            with self.subTest(name):
                (self.root / 'child').unlink(missing_ok=True)
                orphan = name.startswith('its')
                # The shell stays the parent, because a command follows.
                process = subprocess.Popen(shell if orphan else [*argv, str(os.getpid())], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                child = self.slow_child()
                os.kill(process.pid, signal.SIGKILL if orphan else getattr(signal, 'SIG' + name))
                # An orphan keeps the pipes open, so this also waits for it.
                out, err = process.communicate(timeout=15)
                self.assertEqual(out, '')
                self.assertIn('stopped before every commit was judged again', err)
                self.assertEqual(process.returncode, -signal.SIGKILL if orphan else 3)
                self.assert_gone(child)
        self.assertEqual(list(self.batch.directory.glob('verify-*')), [])

    def test_a_verify_that_waits_for_the_ledger_notices_a_stop(self):
        """Stopped while another process holds the ledger lock, it judges nothing, also if it gets the lock after."""
        script = self.root / 'runner.py'
        script.write_text(RUNNER)
        argv = [sys.executable, '-I', '-B', str(script), str(self.root / 'tools/pilot-batch'),
                str(self.program.JUDGE), str(self.batch.directory)]
        for name in ('its parent was killed', 'TERM', 'nothing happened'):
            with self.subTest(name):
                lock = self.gate.wait_lock(self.batch.directory / 'ledger.lock', lambda: None, 1)
                self.addCleanup(lock.close)
                orphan = name.startswith('its')
                process = subprocess.Popen(['/bin/sh', '-c', '"$@" "$$"; exit $?', '_', *argv] if orphan
                                           else [*argv, str(os.getpid())],
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                time.sleep(1.5)  # It is waiting for the lock by now.
                if name != 'nothing happened':
                    os.kill(process.pid, signal.SIGKILL if orphan else signal.SIGTERM)
                    process.wait(timeout=5)
                lock.close()
                out, err = process.communicate(timeout=15)
                if name == 'nothing happened':  # The control: the same wait, then every commit judged.
                    self.assertEqual((process.returncode, len(self.calls())), (0, 4), err)
                    self.assertEqual(json.loads(out)['schema'], 1)
                    continue
                self.assertEqual((out, self.calls()), ('', []))
                self.assertIn('stopped before every commit was judged again', err)
                self.assertEqual(list(self.batch.directory.glob('verify-*')), [])

    def test_a_verify_whose_parent_died_before_it_started_judges_nothing(self):
        """By then this process has another parent, so only the number that pilot-run passed can tell."""
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err, \
                mock.patch.object(self.program, 'rejudge') as judge:
            status = self.program.main(['verify', str(self.batch.directory), str(os.getpid())])
        self.assertEqual((status, out.getvalue(), judge.call_count), (3, '', 0))
        self.assertIn('stopped before every commit was judged again', err.getvalue())
        self.assertEqual(self.call('verify', self.batch.directory)[0], 0)


if __name__ == '__main__':
    unittest.main()
