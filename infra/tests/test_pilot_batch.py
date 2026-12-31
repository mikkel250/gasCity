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
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock
import zlib

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'infra')]
from benchmark import admit  # noqa: E402
from planner import preflight, runner  # noqa: E402  as pilot-batch imports them in the image
BASE, CONFIG = 'a' * 40, 'c' * 64
SPEC = b'- **R1.** The stand-in spec of these runs.\n'
# These runs are not on the Catalog spec, so the judge's own definitions make them stockroom runs.
COMMANDS = {'set': 'stockroom-v1', 'compared': 44, 'complete': True}
REAL_JUDGE = ROOT / 'infra/bead_judge/judge.py'
BEADS = ('C1', 'C2')
STEPS = [(bead, stage) for bead in BEADS for stage in ('red', 'green')]
# Stands in for judge.py: it accepts every commit but the ones listed beside it, and notes each request. On a
# commit listed as slow it waits for a child in another session, which it stops on TERM, as judge.py does.
JUDGE = '''import argparse, hashlib, json, os, signal, subprocess, sys
from pathlib import Path
parser = argparse.ArgumentParser()
for name in ('git-dir', 'plan', 'spec', 'bead', 'stage', 'parent', 'commit', 'test-commit'):
    parser.add_argument('--' + name)
parser.add_argument('--seed', type=int)
args = parser.parse_args()
here = Path(__file__).parent
with (here / 'calls').open('a') as calls:
    calls.write(args.commit + '\\n')
with (here / 'specs').open('a') as specs:
    specs.write(args.spec + '\\n')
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
if args.stage == 'green':
    verdict['commands'] = json.loads((here / 'commands').read_text())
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
module.batch_stage.JUDGE = '@REAL@'
if sys.platform != 'linux':
    module.batch_stage.LIBC = SimpleNamespace(prctl=lambda *_: 0)
sys.exit(module.main(['verify', directory, parent]))
'''.replace('@REAL@', str(REAL_JUDGE))


# Runs import-seed as its own process, which a test can kill.
IMPORTER = '''import importlib.machinery, importlib.util, os, sys
from pathlib import Path
from types import SimpleNamespace
program, factory, judge, shims, *arguments = sys.argv[1:]
loader = importlib.machinery.SourceFileLoader('pilot_batch', program)
module = importlib.util.module_from_spec(importlib.util.spec_from_loader('pilot_batch', loader))
loader.exec_module(module)
module.FACTORY, module.JUDGE = Path(factory), Path(judge)
module.batch_stage.GIT_ENV['PATH'] = shims + ':' + os.environ['PATH']
if sys.platform != 'linux':
    module.batch_stage.LIBC = SimpleNamespace(prctl=lambda *_: 0)
sys.exit(module.main(['import-seed', *arguments]))
'''


def load(path, name):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


def overdue(_sig, _frame):
    # Not TimeoutError: that is an OSError, which pilot-batch would turn into an ordinary refusal.
    raise AssertionError('still running after 10 seconds')


def pack_of(attempt):
    """A hash for the context pack of this attempt."""
    return hashlib.sha256(attempt.encode()).hexdigest()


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
        self.gate.JUDGE = self.program.batch_stage.JUDGE = str(REAL_JUDGE)  # Read for its command sets.
        self.rejected = self.root / 'rejected'
        self.rejected.write_text('')
        self.slow = self.root / 'slow'
        self.slow.write_text('')
        (self.root / 'commands').write_text(json.dumps(COMMANDS))
        for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):  # verify replaces these.
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
        if sys.platform != 'linux':  # Only Linux has prctl.
            self.program.batch_stage.LIBC = SimpleNamespace(prctl=lambda *_: 0)
        self.batch = self.new_run('run-good')
        self.fill(self.batch)
        self.path = self.batch.ledger
        self.good = self.path.read_bytes()
        self.lines = self.good.splitlines(keepends=True)
        self.rows = [json.loads(line) for line in self.lines]

    def new_run(self, name):
        directory = self.root / 'runs' / name
        directory.mkdir(parents=True)
        plan = json.dumps({'base_commit': BASE, 'spec_sha256': hashlib.sha256(SPEC).hexdigest(),
                           'beads': [{'id': bead} for bead in BEADS]}).encode()
        self.plan_sha256 = hashlib.sha256(plan).hexdigest()
        (directory / 'spec.md').write_bytes(SPEC)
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
        run.append('launch', **origin, pack_sha256=pack_of(origin['attempt']))
        run.append('judging', **origin, commit=commit, seed=7)
        run.append('verdict', **origin, commit=commit, seed=7, check=check, reason='test', started_at='s', ended_at='e',
                   **{'class': result}, **({'commands': COMMANDS} if stage == 'green' else {}))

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
        for name in ('manifest.json', 'plan.json', 'spec.md', 'ledger.jsonl', 'ledger.lock'):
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

    def assert_unusable(self, reason):
        """No reader of the run takes it, and nothing in it is judged. The gate reads it through the same function."""
        self.assertFalse(self.gate_accepts())
        judged = len(self.calls())
        for command in ('chain', 'verify', 'report'):
            with self.subTest(command=command):
                status, out, err = self.call(command, self.batch.directory)
                self.assertEqual((status, out), (3, ''))
                self.assertIn(reason, err)
        status, out, err = self.call('spec', self.batch.directory, self.plan_sha256)
        self.assertEqual((status, out), (3, ''))
        self.assertIn(reason, err)
        self.assertEqual((len(self.calls()), list(self.batch.directory.glob('verify-*'))), (judged, []))

    def test_refuses_a_run_without_the_spec_of_its_plan(self):
        spec, kept = self.batch.directory / 'spec.md', self.root / 'kept'
        digest = hashlib.sha256(SPEC).hexdigest()
        self.assertEqual(self.call('spec', self.batch.directory, self.plan_sha256), (0, digest + '\n', ''))
        spec.rename(kept)
        for name, make, reason in (
                ('missing', lambda: None, 'the run has no spec.md: it was removed, or an older image prepared the run'),
                ('one byte more', lambda: spec.write_bytes(SPEC + b'\n'), 'spec.md does not match the spec_sha256'),
                ('empty', spec.touch, 'spec.md does not match the spec_sha256'),
                ('a link to the right one', lambda: spec.symlink_to(kept), 'cannot read spec.md: OSError'),
                ('a FIFO', lambda: os.mkfifo(spec), 'cannot read spec.md: OSError'),
                ('a directory', spec.mkdir, 'cannot read spec.md: OSError')):
            with self.subTest(name):
                make()
                self.assert_unusable(reason)
                spec.rmdir() if spec.is_dir() else spec.unlink(missing_ok=True)
        kept.rename(spec)
        self.assertEqual(self.call('verify', self.batch.directory)[0], 0)
        # Another run's plan and spec may fit each other. launch and verify name the plan they checked.
        status, out, err = self.call('spec', self.batch.directory, 'b' * 64)
        self.assertEqual((status, out), (3, ''))
        self.assertIn(f"the plan is not {'b' * 64}", err)

    def test_a_spec_is_read_up_to_the_limit_of_the_judge(self):
        self.assertEqual(self.gate.SPEC_LIMIT, preflight.SPEC_LIMIT)
        for size, status in ((preflight.SPEC_LIMIT, 0), (preflight.SPEC_LIMIT + 1, 3)):
            spec = b'x' * size
            plan = json.loads((self.batch.directory / 'plan.json').read_text())
            data = json.dumps({**plan, 'spec_sha256': hashlib.sha256(spec).hexdigest()}).encode()
            run = self.new_run(f'run-{size}')
            (run.directory / 'spec.md').write_bytes(spec)
            (run.directory / 'plan.json').write_bytes(data)
            digest = hashlib.sha256(data).hexdigest()
            manifest = json.loads((run.directory / 'manifest.json').read_text())
            (run.directory / 'manifest.json').write_text(json.dumps({**manifest, 'plan_sha256': digest}))
            with self.subTest(size):
                answer = self.call('spec', run.directory, digest)
                self.assertEqual(answer[0], status, answer)
                self.assertIn('' if status == 0 else f'over {preflight.SPEC_LIMIT} bytes', answer[2])

    def test_refuses_a_plan_that_names_no_spec(self):
        path = self.batch.directory / 'plan.json'
        plan = json.loads(path.read_text())
        manifest = json.loads((self.batch.directory / 'manifest.json').read_text())
        for value in (None, '', 'a' * 63, 7):
            data = json.dumps({**plan, 'spec_sha256': value}).encode()
            path.write_bytes(data)
            self.plan_sha256 = hashlib.sha256(data).hexdigest()
            (self.batch.directory / 'manifest.json').write_text(json.dumps({**manifest, 'plan_sha256': self.plan_sha256}))
            with self.subTest(value):
                self.assert_unusable('valid batch manifest' if isinstance(value, str) else 'cannot read the run manifest')

    BAD_COMMANDS = {
        'none': None, 'unfinished': {**COMMANDS, 'complete': False}, 'nothing compared': {**COMMANDS, 'compared': 0},
        'no set': {**COMMANDS, 'set': None}, 'an empty set name': {**COMMANDS, 'set': ''},
        'complete as text': {**COMMANDS, 'complete': 'true'}, 'complete as a number': {**COMMANDS, 'complete': 1},
        'a count that is no number': {**COMMANDS, 'compared': '44'}, 'a bool as count': {**COMMANDS, 'compared': True},
        'a field too few': {'complete': True, 'compared': 44}, 'a field too many': {**COMMANDS, 'more': 1}, 'a list': [COMMANDS],
        'one call': {**COMMANDS, 'compared': 1}, 'a call too few': {**COMMANDS, 'compared': 43},
        'a call too many': {**COMMANDS, 'compared': 45}, 'an unknown set': {**COMMANDS, 'set': 'other'},
        'the set of Catalog': {**COMMANDS, 'set': 'catalog-v1'},
        'a comparison of Catalog': {'set': 'catalog-v1', 'compared': 248, 'complete': True}}

    def test_refuses_a_green_pass_without_a_complete_comparison(self):
        last = self.rows[-1]
        self.assertEqual((last['stage'], last['class'], last['commands']), ('green', 'pass', COMMANDS))
        self.path.write_bytes(self.sealed(self.rows))  # Control: the same rows, sealed the same way.
        self.assertTrue(self.gate_accepts())
        for name, commands in self.BAD_COMMANDS.items():
            with self.subTest(name):
                self.path.write_bytes(self.sealed([*self.rows[:-1], {**last, 'commands': commands}]))
                self.assert_refused('is a green pass verdict that cannot have commands')
        self.path.write_bytes(self.sealed([*self.rows[:-1], {key: last[key] for key in last if key != 'commands'}]))
        self.assert_refused('is a green pass verdict that cannot have commands null')

    def test_a_failed_green_verdict_may_say_how_far_the_comparison_got(self):
        failed = {**self.rows[-1], 'class': 'quality', 'check': 'green:scope'}
        for commands, fits in (({**COMMANDS, 'complete': False, 'compared': 0}, True), (COMMANDS, True),
                               ({'set': None, 'compared': 0, 'complete': False}, True), (None, False),
                               ({**COMMANDS, 'compared': -1}, False), ({**COMMANDS, 'set': 1}, False),
                               ({**COMMANDS, 'complete': False}, True), ({**COMMANDS, 'compared': 43}, False),
                               ({**COMMANDS, 'complete': False, 'compared': 45}, False),
                               ({**COMMANDS, 'complete': False, 'set': 'catalog-v1'}, False)):
            with self.subTest(commands):
                self.path.write_bytes(self.sealed([*self.rows[:-1], {**failed, 'commands': commands}]))
                self.assertEqual(self.gate_accepts(), fits)

    def test_a_catalog_run_has_the_set_of_catalog_and_any_number_of_calls(self):
        catalog = preflight.CATALOG_SPEC.read_bytes()
        self.assertEqual(self.gate.command_set(catalog), ('catalog-v1', None))
        self.assertEqual(self.gate.command_set(catalog + b'\n'), ('stockroom-v1', 44))
        for commands, fits in (({'set': 'catalog-v1', 'compared': 1, 'complete': True}, True),
                               ({'set': 'catalog-v1', 'compared': 248, 'complete': True}, True),
                               ({'set': 'catalog-v1', 'compared': 0, 'complete': True}, False),
                               ({'set': 'catalog-v1', 'compared': 248, 'complete': False}, False), (COMMANDS, False)):
            with self.subTest(commands):
                self.assertIs(self.gate.commands_fit('green', 'pass', 'green:pass', commands, ('catalog-v1', None)), fits)

    def test_a_judge_without_command_sets_is_no_verdict(self):
        """A fault of the image. It must hold, because a gate that dies would spend an attempt."""
        self.gate.judge_module.cache_clear()
        for judge in ('missing.py', 'judge.py'):  # The stand-in ends at once for want of arguments.
            self.gate.JUDGE = str(self.root / 'broken.py')
            if judge == 'judge.py':
                (self.root / 'broken.py').write_text('COMMAND_SETS = {}\n')
            with self.assertRaises(self.gate.Infrastructure) as raised:
                self.batch.load()
            self.assertEqual(raised.exception.check, 'infra:toolchain')

    def test_only_a_judged_green_commit_has_commands(self):
        number = next(number for number, row in enumerate(self.rows) if (row['type'], row['stage'], row.get('class'))
                      == ('verdict', 'red', 'pass'))
        rows = list(self.rows)
        rows[number] = {**rows[number], 'commands': COMMANDS}
        self.path.write_bytes(self.sealed(rows))
        self.assert_refused('is a red pass verdict that cannot have commands')
        launch = self.rows[-3]
        for commands, fits in ((None, True), (COMMANDS, False)):
            blocked = {**launch, 'type': 'verdict', 'class': 'quality', 'check': 'worker:blocked', 'commit': None}
            self.path.write_bytes(self.sealed([*self.rows[:-2], {**blocked, 'commands': commands}]))
            self.assertEqual(self.gate_accepts(), fits, commands)

    def test_verify_judges_with_the_runs_spec_and_keeps_what_was_compared(self):
        self.assertEqual(self.call('verify', self.batch.directory)[0], 0)
        self.assertEqual((self.root / 'specs').read_text().split(), [str(self.batch.directory / 'spec.md')] * 4)
        record, = self.batch.directory.glob('verify-*.json')
        self.assertEqual([(row['stage'], row.get('commands')) for row in json.loads(record.read_text())['results']],
                         [('red', None), ('green', COMMANDS)] * 2)
        self.assertEqual(['commands' in row for row in json.loads(record.read_text())['results']],
                         [False, True] * 2)

    def test_verify_keeps_the_hash_of_every_launchs_pack(self):
        """Also of an attempt that failed, whether or not the commits still pass."""
        launched = [{'bead': 'C1', 'stage': 'red', 'iteration': 1, 'attempt': 'C1-red-1', 'pack_sha256': pack_of('C1-red-1')}]
        for number, (bead, stage) in enumerate(STEPS, 1):
            iteration = 2 if number == 1 else 1
            attempt = f'{bead}-{stage}-{iteration}'
            launched.append({'bead': bead, 'stage': stage, 'iteration': iteration, 'attempt': attempt,
                             'pack_sha256': pack_of(attempt)})
        for commands, status in ((COMMANDS, 0), ({**COMMANDS, 'complete': False}, 3)):
            (self.root / 'commands').write_text(json.dumps(commands))
            self.assertEqual(self.call('verify', self.batch.directory)[0], status)
            path, = self.batch.directory.glob('verify-*.json')
            self.assertEqual(json.loads(path.read_text())['packs'], launched)
            path.unlink()

    def test_a_launch_names_its_pack(self):
        for name, change in (('none', {}), ('null', {'pack_sha256': None}), ('half', {'pack_sha256': 'a' * 32}),
                             ('text', {'pack_sha256': 'g' * 64})):
            with self.subTest(name):
                first = {key: value for key, value in self.rows[0].items() if key != 'pack_sha256'}
                self.path.write_bytes(self.sealed([{**first, **change}, *self.rows[1:]]))
                self.assert_refused('ledger record 1 ')
        self.path.write_bytes(self.sealed(self.rows))
        self.assertTrue(self.gate_accepts())

    def test_verify_refuses_a_judge_that_passes_without_a_complete_comparison(self):
        for name, commands in self.BAD_COMMANDS.items():
            with self.subTest(name):
                (self.root / 'commands').write_text(json.dumps(commands))
                status, out, err = self.call('verify', self.batch.directory)
                self.assertEqual((status, out), (3, ''))
                self.assertIn('no longer accept: C1 green (infra:judge-output), C2 green (infra:judge-output)', err)
                path, = self.batch.directory.glob('verify-*.json')
                record = json.loads(path.read_text())
                self.assertEqual((record['ok'], record['approved_chain']), (False, None))
                self.assertEqual([(row['ok'], row.get('commands')) for row in record['results']],
                                 [(True, None), (False, commands)] * 2)
                path.unlink()  # The next one could get the same name within a second.

    def launched(self, plan_sha256=None):
        """Which runs launched the plan of these runs, or another one."""
        return self.call('launched', self.root / 'runs', plan_sha256 or self.plan_sha256)

    def other_plan(self):
        """As `prepare` of an unrelated plan would ask."""
        return self.launched('b' * 64)

    def test_launched_names_every_launch_of_the_plan_whatever_became_of_it(self):
        self.assertEqual(self.launched(), (0, 'run-good', ''))  # It passed.
        repeat = self.new_run('run-repeat')
        self.assertEqual(self.launched()[:2], (0, 'run-good'))
        self.dispatch(repeat)
        # No attempt yet, one that failed or has no verdict, a ledger that lost its last record or all of them.
        self.assertEqual(self.launched()[:2], (0, 'run-good\nrun-repeat'))
        self.attempt(repeat, 'C1', 'red', 1, BASE, 'f' * 40, 'quality', 'red:scope')
        repeat.append('launch', bead='C1', stage='red', attempt='C1-red-2', iteration=2, parent=BASE,
                      pack_sha256=pack_of('C1-red-2'))
        whole = repeat.ledger.read_bytes()
        for data in (whole, whole[:-1], whole[:len(whole) // 2], b'', b'no ledger\n'):
            repeat.ledger.write_bytes(data)
            self.assertEqual(self.launched()[:2], (0, 'run-good\nrun-repeat'))
        # A cook that Gas City never confirmed may have made a workflow.
        record = json.loads((repeat.directory / 'dispatch.json').read_text())
        del record['workflow_id']
        (repeat.directory / 'dispatch.json').write_text(json.dumps(record))
        self.assertEqual(self.launched()[:2], (0, 'run-good\nrun-repeat'))
        self.assertEqual(self.other_plan(), (0, '', ''))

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
                'plan.json': [b'{}'], 'spec.md': [b'other'], 'ledger.jsonl': [b'{}\n'], 'cook.json': [b'{}']}

    REFUSED = (3, '')

    def assert_table(self, directory, table, launched='run-good'):
        """table: {entry: {damage: whether it changes nothing}}. If not, the run is refused by `launched`, for the
        plan of these runs and for another one, and by `workflows`."""
        usual = (0, launched), (0, ''), self.call('workflows', self.root / 'runs')[:2]
        self.assertEqual(usual[2][0], 0)
        for name, rows in table.items():
            for damage, harmless in rows.items():
                kinds = {'missing': ['missing'], 'unreadable': ['FIFO', 'link', b'{"a": '],
                         'altered': self.altered(directory)[name]}[damage]
                for kind in kinds:
                    with self.subTest(entry=name, damage=damage, kind=kind), self.damaged(directory, name, kind):
                        answers = self.launched(), self.other_plan(), self.call('workflows', self.root / 'runs')
                        for answer, normal in zip(answers, usual):
                            if harmless:
                                self.assertEqual(answer[:2], normal, answer[2])
                            else:
                                self.assertEqual((answer[0], answer[2].count(directory.name) > 0), (3, True), answer)
        self.assertEqual((self.launched()[:2], self.other_plan()[:2],
                          self.call('workflows', self.root / 'runs')[:2]), usual)

    KINDS = 'missing', 'unreadable', 'altered'

    def test_a_launch_of_the_plan_cannot_vanish(self):
        """The two records that tell whose launch it was must hold. Nothing else is read."""
        run = self.new_run('run-launched')
        self.dispatch(run)
        (run.directory / 'C1/red').mkdir(parents=True)  # What a worker's launch and the cook also leave.
        (run.directory / 'cook.json').write_text('{}')
        self.assert_table(run.directory, {
            **{name: dict.fromkeys(self.KINDS, False) for name in ('manifest.json', 'dispatch.json')},
            **{name: dict.fromkeys(self.KINDS, True)
               for name in ('plan.json', 'spec.md', 'ledger.jsonl', 'cook.json')},
        }, 'run-good\nrun-launched')

    def test_a_run_that_was_never_launched_does_not_count(self):
        """As long as it is exactly what prepare left. Launching it checks the rest."""
        prepared = self.new_run('run-prepared')
        self.assert_table(prepared.directory, {
            'manifest.json': {'missing': True,  # An interrupted prepare. pilot-run launches none.
                              'unreadable': False},
            'dispatch.json': dict.fromkeys(('unreadable', 'altered'), False),
            'plan.json': {'missing': False, 'unreadable': True, 'altered': True},
            'spec.md': {'missing': False, 'unreadable': True, 'altered': True},
            'ledger.jsonl': dict.fromkeys(self.KINDS, False),
            'cook.json': dict.fromkeys(('unreadable', 'altered'), False)})
        manifest = json.loads((prepared.directory / 'manifest.json').read_text())
        for changed, answer in (({}, True), ({'plan_sha256': 'b' * 64}, True), ({'run': 'run-other'}, False),
                                ({'plan_sha256': None}, False), ({'plan_sha256': ['x']}, False),
                                ({'task': 'help'}, False), ({'plan_sha256': None, 'task': 'help'}, False)):
            with self.subTest(manifest=changed), \
                    self.damaged(prepared.directory, 'manifest.json', json.dumps({**manifest, **changed}).encode()):
                self.assertEqual(self.launched()[0], 0 if answer else 3)

    def test_a_single_bead_run_blocks_a_batch_only_if_it_is_damaged(self):
        launched, prepared = self.single_bead('run-single', True), self.single_bead('run-ready', False)
        every = dict.fromkeys(self.KINDS, False)
        self.assert_table(launched, {'manifest.json': every, 'dispatch.json': every})
        self.assert_table(prepared, {
            'manifest.json': {'missing': True, 'unreadable': False},
            'dispatch.json': dict.fromkeys(('unreadable', 'altered'), False),
            'cook.json': dict.fromkeys(('unreadable', 'altered'), False)})
        for extra in ('artifacts/red.json', 'green-recheck-1', '.manifest.tmp', 'plan.json'):
            with self.subTest(extra), self.damaged(prepared, extra, b'{}'):
                self.assertEqual(self.launched()[:2], self.REFUSED)

    def test_every_stage_of_prepare_can_be_interrupted(self):
        directory = self.root / 'runs/run-half'
        directory.mkdir()
        for steps in (('plan.json', 'spec.md', 'ledger.jsonl', '.manifest.tmp'),
                      ('artifacts', 'tests', 'implementation', '.manifest.tmp')):
            for number in range(len(steps) + 1):
                with self.subTest(steps[:number]):
                    for name in steps[:number]:
                        (directory / name).touch() if '.' in name else (directory / name).mkdir()
                    self.assertEqual(self.launched()[:2], (0, 'run-good'))
                    self.assertEqual(self.call('workflows', self.root / 'runs')[:2], (0, 'run-good root-1\n'))
                    # The same with anything that only a launch leaves.
                    for name in ('ledger.lock', 'stage.log', 'cook.json', 'packs', 'C1'):
                        with self.damaged(directory, name, b''):
                            self.assertEqual(self.launched()[:2], self.REFUSED, name)
                    for name in steps[:number]:
                        (directory / name).unlink() if '.' in name else (directory / name).rmdir()

    def test_a_run_with_packs_was_launched(self):
        """Packs are rendered as each worker starts, so prepare leaves none. An empty directory counts too."""
        prepared = self.new_run('run-prepared')
        packs, manifest = prepared.directory / 'packs', prepared.directory / 'manifest.json'
        kept = manifest.read_bytes()
        for present in (True, False):
            manifest.write_bytes(kept) if present else manifest.unlink()
            self.assertEqual((self.launched()[:2], self.other_plan()[:2]), ((0, 'run-good'), (0, '')))
            packs.mkdir()
            for name in (None, 'C1.implementer.json'):
                with self.subTest(name, manifest=present):
                    if name:
                        (packs / name).write_text('{}')
                    self.assertEqual((self.launched()[:2], self.other_plan()[:2]), (self.REFUSED,) * 2)
            (packs / name).unlink()
            packs.rmdir()

    def test_refuses_a_run_that_cannot_be_listed(self):
        run = self.new_run('run-launched')
        self.dispatch(run)
        kept = self.root / 'kept'
        run.directory.rename(kept)
        for make in (lambda path: path.symlink_to(kept), Path.touch):
            make(run.directory)
            self.assertEqual((self.launched()[:2], self.other_plan()[:2]), (self.REFUSED,) * 2)
            run.directory.unlink()
        kept.rename(run.directory)
        run.directory.chmod(0)
        try:
            self.assertEqual((self.launched()[:2], self.other_plan()[:2]), (self.REFUSED,) * 2)
        finally:
            run.directory.chmod(0o755)
        self.assertEqual(self.launched()[:2], (0, 'run-good\nrun-launched'))

    def test_workflows_lists_every_launch(self):
        runs = self.root / 'runs'
        launched = self.new_run('run-launched')
        self.assertEqual(self.call('workflows', runs), (0, 'run-good root-1\n', ''))
        self.dispatch(launched)
        self.assertEqual(self.call('workflows', runs), (0, 'run-good root-1\nrun-launched root-1\n', ''))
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
        for _ in range(2):
            run.append('launch', bead='C1', stage='red', attempt='C1-red-2', iteration=2, parent=BASE,
                       pack_sha256=pack_of('C1-red-2'))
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
        # The replay check has a block of its own (test_pilot_replay.py). This one guards publishing.
        block, = [part.split('```')[0] for part in text.split('```sh\n')[1:]
                  if 'DO NOT PUBLISH' in part.split('```')[0]]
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
        # A replay of the last step holds a verdict for every stage. Stripped of its replay markers in the run
        # directory, it verifies as a batch with a chain that agrees with the launch in all but this.
        replay = {'source_run': 'run-0', 'bead': 'C5', 'test_commit': 'e' * 40, 'start': 'f' * 40,
                  'source_profile': 'composer-pilot-v2', 'source_config_sha256': 'c' * 64}
        for value in (replay, {}, None):
            self.assertFalse(compared(launch={**launch, 'replay': value}), value)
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


class Seed(unittest.TestCase):
    """take, checkout-seed and import-seed: what a stockroom task may bring into the pilot repository."""

    @classmethod
    def setUpClass(cls):
        scratch = tempfile.TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.shared = Path(scratch.name).resolve()
        # The documented seed commit of D1. D8 starts from the same one.
        cls.source, tree = cls.shared / 'source.git', cls.shared / 'tree'
        admit.make_tree(tree, [])
        cls.git(None, 'init', '-q', '--bare', '--object-format=sha1', cls.source)
        cls.git(cls.source, f'--work-tree={tree}', 'add', '--all', '--force')
        cls.tree = cls.git(cls.source, 'write-tree')
        cls.base = cls.git(cls.source, 'commit-tree', '-m', 'seed', cls.tree)
        cls.module = cls.git(cls.source, 'rev-parse', f'{cls.base}:go.mod')

    @staticmethod
    def git(repo, *args, data=None):
        where = [] if repo is None else ['--git-dir', str(repo)]
        return subprocess.run(['git', *where, *map(str, args)], check=True, input=data, capture_output=True,
                              env=admit.COMMIT_ENV).stdout.decode().strip()

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        tools = self.root / 'tools'
        tools.mkdir()
        for source in ('infra/pilot-profile/v2/pilot-batch', 'infra/pilot-workflow/batch-stage'):
            (tools / Path(source).name).write_bytes((ROOT / source).read_bytes())
        self.addCleanup(setattr, sys, 'dont_write_bytecode', sys.dont_write_bytecode)
        self.program = load(tools / 'pilot-batch', 'pilot_batch')
        self.program.FACTORY = ROOT / 'infra'
        # Takes every base, so that each test fails for its own reason. test_refuses_a_seed_that_the_judge_would_refuse_as_a_base
        # has the real one.
        self.program.JUDGE = self.root / 'judge.py'
        self.program.JUDGE.write_text('import sys\nprint(\'{"check": "red:lineage"}\')\nsys.exit(10)\n')
        if sys.platform != 'linux':
            self.program.batch_stage.LIBC = SimpleNamespace(prctl=lambda *_: 0)
        # The factory's repository, with a root of its own on main.
        self.pilot, self.claim = self.root / 'pilot', self.root / 'seed.claim'
        self.git(None, 'init', '-q', '-b', 'main', '--object-format=sha1', self.pilot)
        self.pilot_git = self.pilot / '.git'
        self.git(self.pilot_git, 'update-ref', 'refs/heads/main', self.commit(self.pilot_git, {'go.mod': b'module x\n'}))
        self.plan, self.spec = ROOT / 'benchmark/dev/D1/plan.json', ROOT / 'benchmark/dev/D1/spec.md'
        self.bundle = self.bundle_of(self.source, self.base)

    def commit(self, repo, files, *parents, tree=None, message='seed'):
        """A commit with these files on top of `tree`, which no ref reaches."""
        names = {}
        for path, data in files.items():
            names[path] = data if isinstance(data, tuple) else ('100644', self.git(repo, 'hash-object', '-w', '--stdin',
                                                                                   data=data))
        rows = {line.partition('\t')[2]: line for line in (self.git(repo, 'ls-tree', tree).splitlines() if tree else ())}
        for path, (mode, oid) in names.items():
            rows[path] = f"{mode} {'tree' if mode == '40000' else 'commit' if mode == '160000' else 'blob'} {oid}\t{path}"
        made = self.git(repo, 'mktree', '--missing', data=''.join(f'{row}\n' for row in rows.values()).encode())
        return self.git(repo, 'commit-tree', '-m', message, *(item for parent in parents for item in ('-p', parent)), made)

    def bundle_of(self, repo, commit, *more, header=None, objects=None):
        """A bundle with this commit under refs/heads/seed, or with a header and a list of objects of our own."""
        path = self.root / f'bundle-{len(list(self.root.glob("bundle-*")))}'
        self.git(repo, 'update-ref', 'refs/heads/seed', commit)
        if header is None and objects is None:
            self.git(repo, 'bundle', 'create', '--quiet', '--version=2', path, 'refs/heads/seed', *more)
            return path
        names = objects or self.git(repo, 'rev-list', '--objects', '--no-object-names', commit).split()
        pack = subprocess.run(['git', '--git-dir', str(repo), 'pack-objects', '--stdout', '-q'], check=True,
                              input='\n'.join(names).encode() + b'\n', capture_output=True, env=admit.COMMIT_ENV).stdout
        path.write_bytes((header or f'# v2 git bundle\n{commit} refs/heads/seed\n\n'.encode()) + pack)
        return path

    def copy_source(self):
        """A repository to make other seeds in."""
        repo = self.root / f'copy-{len(list(self.root.glob("copy-*")))}'
        self.git(None, 'clone', '-q', '--bare', self.source, repo)
        # A clone takes only what a ref reaches.
        self.git(repo, 'fetch', '-q', self.bundle, 'refs/heads/seed:refs/heads/first')
        return repo

    def plan_on(self, base, spec=None):
        """D1's plan as if it were written for another base or spec."""
        path = self.root / f'plan-{len(list(self.root.glob("plan-*")))}'
        plan = {**json.loads(self.plan.read_text()), 'base_commit': base}
        path.write_text(json.dumps(plan))
        return path

    def objects(self):
        """Every object that Git finds in the pilot repository, and every file of the objects directory."""
        directory = self.pilot_git / 'objects'
        return (set(self.git(self.pilot_git, 'cat-file', '--batch-all-objects', '--batch-check').splitlines()),
                {path.relative_to(directory): path.read_bytes() for path in directory.rglob('*') if path.is_file()})

    def call(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            status = self.program.main([str(arg) for arg in args])
        return status, out.getvalue(), err.getvalue()

    def checkout(self, bundle, plan=None, spec=None):
        target = self.root / f'checkout-{len(list(self.root.glob("checkout-*")))}'
        return target, self.call('checkout-seed', bundle, plan or self.plan, spec or self.spec, target)

    def add(self, bundle, plan=None, spec=None):
        return self.call('import-seed', bundle, plan or self.plan, spec or self.spec, self.pilot, self.claim)

    def refused(self, reason, bundle, plan=None, spec=None):
        """Neither command takes it, and the pilot repository is as it was."""
        before = self.objects()
        answers = [self.checkout(bundle, plan, spec)[1]]
        if spec is None:
            answers.append(self.add(bundle, plan))
        for answer in answers:
            self.assertEqual(answer[:2], (3, ''), answer)
            self.assertIn('the seed is refused: ', answer[2])
            self.assertRegex(answer[2], reason)
        self.assertEqual(self.objects(), before)

    def test_the_seeds_of_d1_and_d8_are_checked_out_and_added(self):
        for task in ('D1', 'D8'):
            with self.subTest(task):
                plan, spec = (ROOT / 'benchmark/dev' / task / name for name in ('plan.json', 'spec.md'))
                target, answer = self.checkout(self.bundle, plan, spec)
                self.assertEqual(answer, (0, '', ''))
                self.assertEqual({path.relative_to(target): path.read_bytes() for path in target.rglob('*') if path.is_file()},
                                 {path.relative_to(self.shared / 'tree'): path.read_bytes()
                                  for path in (self.shared / 'tree').rglob('*') if path.is_file()})
        main = self.git(self.pilot_git, 'for-each-ref')
        before = self.objects()
        self.assertEqual(self.add(self.bundle), (0, '', ''))
        added = self.objects()[0] - before[0]
        self.assertEqual({line.split()[0] for line in added},
                         set(self.git(self.source, 'rev-list', '--objects', '--no-object-names', self.base).split()))
        self.assertEqual(self.git(self.pilot_git, 'for-each-ref'), main)
        self.git(self.pilot_git, 'fsck', '--strict', self.base)
        # A second run on this seed adds no object.
        held = self.objects()[0]
        self.assertEqual((self.add(self.bundle), self.objects()[0]), ((0, '', ''), held))

    def test_refuses_a_bundle_that_is_not_the_plans_base(self):
        repo = self.copy_source()
        other = self.commit(repo, {}, tree=self.tree, message='another seed')
        bundle = self.bundle_of(repo, other)
        self.refused(f'it holds commit {other}, and the base_commit of the plan is {self.base}', bundle)
        self.assertEqual(self.checkout(bundle, self.plan_on(other))[1][0], 0)  # Control: it is a good seed otherwise.
        self.refused('the plan names no base commit', self.bundle, self.plan_on('main'))

    def test_refuses_a_seed_with_a_parent(self):
        repo = self.copy_source()
        child = self.commit(repo, {}, self.base, tree=self.tree, message='child')
        self.refused('its commit has a parent', self.bundle_of(repo, child), self.plan_on(child))
        # One that a Git bundle leaves out of the pack, too.
        self.refused('exactly one ref and no prerequisite', self.bundle_of(repo, child, f'^{self.base}'), self.plan_on(child))

    def test_refuses_an_object_that_the_seed_does_not_reach(self):
        repo = self.copy_source()
        extra = self.git(repo, 'hash-object', '-w', '--stdin', data=b'the fix\n')
        names = self.git(repo, 'rev-list', '--objects', '--no-object-names', self.base).split()
        self.assertEqual(self.add(self.bundle_of(repo, self.base, objects=names))[0], 0)  # Control.
        self.refused('it holds an object that its commit does not reach',
                     self.bundle_of(repo, self.base, objects=[*names, extra]))
        self.refused('rev-list failed', self.bundle_of(repo, self.base, objects=names[:-1]))

    def test_refuses_every_other_form_of_bundle(self):
        ref = f'{self.base} refs/heads/seed\n'
        good = f'# v2 git bundle\n{ref}\n'.encode()
        self.assertEqual(self.checkout(self.bundle_of(self.source, self.base, header=good))[1][0], 0)  # Control.
        for name, header in (('two refs', f'# v2 git bundle\n{ref}{self.base} refs/heads/other\n\n'),
                             ('no ref', '# v2 git bundle\n\n'), ('a prerequisite', f'# v2 git bundle\n-{self.base} x\n{ref}\n'),
                             ('version 3', f'# v3 git bundle\n@object-format=sha1\n{ref}\n'), ('no header', '\n')):
            with self.subTest(name):
                self.refused('exactly one ref', self.bundle_of(self.source, self.base, header=header.encode()))
        half = self.root / 'half'
        half.write_bytes(self.bundle.read_bytes()[:-30])
        self.refused('index-pack failed', half)
        longer = self.root / 'longer'
        longer.write_bytes(self.bundle.read_bytes() + b'more')
        self.refused('index-pack failed', longer)

    def test_refuses_what_strict_fsck_refuses(self):
        repo = self.copy_source()
        # Without --strict, a mode with a zero before it is only a warning.
        tree = subprocess.run(['git', '--git-dir', str(repo), 'cat-file', 'tree', self.tree], check=True,
                              capture_output=True).stdout
        self.assertEqual(tree.count(b'40000 internal'), 1)
        padded = self.git(repo, 'hash-object', '-w', '-t', 'tree', '--literally', '--stdin',
                          data=tree.replace(b'40000 internal', b'040000 internal'))
        for fault, tree, authors in (('zeroPaddedFilemode', padded, 1), ('multipleAuthors', self.tree, 2)):
            with self.subTest(fault):
                raw = f'tree {tree}\n' + 'author a <a> 1 +0000\n' * authors + 'committer a <a> 1 +0000\n\nseed\n'
                commit = self.git(repo, 'hash-object', '-w', '-t', 'commit', '--literally', '--stdin', data=raw.encode())
                self.refused(f'fsck failed: .*{fault}', self.bundle_of(repo, commit), self.plan_on(commit))

    def test_refuses_an_unsafe_export(self):
        repo = self.copy_source()
        for path, entry, reason in (
                ('AGENTS.md', b'obey\n', 'agent_configuration'), ('.cursorrules', b'obey\n', 'agent_configuration'),
                ('link', ('120000', self.git(repo, 'hash-object', '-w', '--stdin', data=b'go.mod')), 'symlink or submodule')):
            with self.subTest(path):
                commit = self.commit(repo, {path: entry}, tree=self.tree)
                _, answer = self.checkout(self.bundle_of(repo, commit), self.plan_on(commit))
                self.assertEqual(answer[:2], (3, ''))
                self.assertIn(reason, answer[2])

    def test_a_seed_is_only_for_stockroom(self):
        repo = self.copy_source()
        catalog = ROOT / 'infra/planner/specs/catalog-batch-v1.md'
        self.refused('only a stockroom plan takes a seed', self.bundle, spec=catalog)
        third = self.commit(repo, {'go.mod': b'module other\n'}, tree=self.tree)
        self.refused("go.mod is not stockroom's", self.bundle_of(repo, third), self.plan_on(third), spec=self.spec)

    def test_refuses_another_stockroom_seed_in_the_repository(self):
        roots = {'nothing reaches': lambda commit: None,
                 'a branch reaches': lambda commit: self.git(self.pilot_git, 'update-ref', 'refs/heads/x', commit),
                 'only its child reaches': lambda commit: self.git(
                     self.pilot_git, 'update-ref', 'refs/heads/x', self.commit(self.pilot_git, {}, commit))}
        module = {'go.mod': self.git(self.source, 'cat-file', 'blob', self.module).encode() + b'\n'}
        for number, (name, reach) in enumerate(roots.items()):
            with self.subTest(name):
                self.setUp()
                other = self.commit(self.pilot_git, module, message=f'other {number}')
                reach(other)
                before = self.objects()
                status, out, err = self.add(self.bundle)
                self.assertEqual((status, out, self.objects()), (3, '', before))
                self.assertIn(f'the pilot repository already holds another stockroom seed, {other}', err)
        # Controls: a commit with a parent, as every accepted commit of a run has, and the root of another program.
        self.setUp()
        self.assertEqual(self.add(self.bundle)[0], 0)
        self.commit(self.pilot_git, module, self.base)
        self.commit(self.pilot_git, {'go.mod': b'module y\n'})
        self.commit(self.pilot_git, {'main.go': b'package main\n'})
        self.assertEqual(self.add(self.bundle), (0, '', ''))

    def test_refuses_a_repository_it_cannot_read_whole(self):
        lost = self.commit(self.pilot_git, {'go.mod': b'module z\n'})
        path = self.pilot_git / 'objects' / lost[:2] / lost[2:]
        path.chmod(0o644)
        path.write_bytes(b'damaged')
        status, out, err = self.add(self.bundle)
        self.assertEqual((status, out), (3, ''), err)
        path.unlink()
        self.assertEqual(self.add(self.bundle)[0], 0)
        # Git keeps an object that it already has. Here the seed's tree is an empty one under the right name.
        self.setUp()
        path = self.pilot_git / 'objects' / self.tree[:2] / self.tree[2:]
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(zlib.compress(b'tree 0\0'))
        files = self.objects()[1]
        status, out, err = self.add(self.bundle)
        self.assertEqual((status, out), (3, ''))
        self.assertIn('index-pack', err)
        self.assertLessEqual(files.items(), self.objects()[1].items())

    def git_that(self, index_pack):
        """Put a Git first on the path of the pilot repository's commands that does this instead of index-pack."""
        shim = self.root / 'bin/git'
        shim.parent.mkdir(exist_ok=True)
        real = shutil.which('git', path=self.program.batch_stage.ENV['PATH'])
        shim.write_text(f"""#!/bin/bash
git() {{ {real} "$@"; }}
packs={self.pilot_git}/objects/pack
[[ $3 == index-pack ]] || exec {real} "$@"
{index_pack}
""")
        shim.chmod(0o755)
        path = mock.patch.dict(self.program.batch_stage.GIT_ENV, PATH=f"{shim.parent}:{os.environ['PATH']}")
        path.start()
        self.addCleanup(path.stop)

    def another_seed(self):
        """(bundle, plan) of the same program under another commit, as if one of the two had a planted fault."""
        repo = self.copy_source()
        other = self.commit(repo, {}, tree=self.tree, message='another seed')
        return self.bundle_of(repo, other), self.plan_on(other)

    def imported_by_a_process(self):
        """Run import-seed as pilot-run does, in a process that can be killed. Returns how it ended."""
        run = subprocess.run([sys.executable, '-c', IMPORTER, self.root / 'tools/pilot-batch', ROOT / 'infra',
                              self.program.JUDGE, self.root / 'bin', self.bundle, self.plan, self.spec, self.pilot,
                              self.claim], capture_output=True, timeout=60, check=False)
        return run.returncode

    def test_a_killed_import_is_completed_by_the_next_one_and_shuts_out_every_other_seed(self):
        """Killed at each step. A second seed gets in only if the first had not claimed the volumes."""
        steps = {'before the claim': None,
                 'after the claim': 'kill -KILL $PPID',
                 'while it writes': 'head -c 3000 > "$packs/tmp_pack_x"; kill -KILL $PPID',
                 'before the index is there': 'git "$@"; rm -f "$packs"/*.idx; kill -KILL $PPID',
                 'after the import': 'git "$@"; kill -KILL $PPID'}
        for name, index_pack in steps.items():
            with self.subTest(name):
                self.setUp()
                before = self.objects()
                self.git_that(index_pack or 'exit 1')
                good = self.program.JUDGE.read_text()
                if index_pack is None:
                    self.program.JUDGE.write_text('import os, signal\nos.kill(os.getppid(), signal.SIGKILL)\n')
                self.assertEqual(self.imported_by_a_process(), -signal.SIGKILL)
                self.program.JUDGE.write_text(good)
                self.assertEqual(self.claim.exists(), index_pack is not None)
                left = self.objects()[1]
                self.git_that('git "$@"')
                other = self.another_seed()
                if index_pack is None:
                    self.assertEqual(self.objects(), before)
                    self.assertEqual(self.add(*other), (0, '', ''))
                    continue
                status, _, err = self.add(*other)
                self.assertEqual(status, 3)
                self.assertRegex(err, f'(belong to|already holds) another (stockroom )?seed, {self.base}')
                self.assertEqual(self.objects()[1], left)
                self.assertEqual(self.add(self.bundle), (0, '', ''))
                self.git(self.pilot_git, 'fsck', '--strict', self.base)
                self.assertLessEqual(left.keys(), self.objects()[1].keys())  # Nothing in there is ever removed.

    def test_an_import_that_fails_can_be_repeated(self):
        for name, index_pack in {'cut short': 'head -c 3000 | git "$@"', 'no room': 'trap "" XFSZ; ulimit -f 2; git "$@"',
                                 'out of time': 'git "$@"; exec sleep 30'}.items():
            with self.subTest(name):
                self.setUp()
                self.program.batch_stage.TOOL_LIMIT = 3
                self.git_that(index_pack)
                self.assertEqual(self.add(self.bundle)[:2], (3, ''))
                self.assertEqual(self.claim.read_text(), f'{self.base}\n')
                self.git_that('git "$@"')
                self.assertEqual(self.add(self.bundle), (0, '', ''))

    def test_the_claim_is_there_before_the_repository_changes(self):
        self.git_that(f'cp {self.claim} {self.root}/seen; git "$@"')
        self.assertEqual(self.add(self.bundle), (0, '', ''))
        self.assertEqual((self.root / 'seen').read_text(), f'{self.base}\n')

    def test_a_refused_seed_claims_nothing(self):
        before = self.objects()
        self.program.JUDGE.write_text('')
        self.assertEqual((self.add(self.bundle)[0], self.claim.exists(), self.objects()), (3, False, before))

    def test_only_the_claimed_seed_gets_in(self):
        for name, claim in {'another seed': 'e' * 40 + '\n', 'an empty claim': '', 'damage': self.base[:20]}.items():
            with self.subTest(name):
                self.claim.write_text(claim)
                before = self.objects()
                status, _, err = self.add(self.bundle)
                self.assertEqual((status, self.objects(), self.claim.read_text()), (3, before, claim))
                self.assertIn('these volumes belong to another seed', err)
                self.assertEqual(self.call('claimed', self.claim, self.base)[0], 3)
        self.claim.unlink()
        self.assertEqual(self.call('claimed', self.claim, self.base)[0], 3)
        self.claim.symlink_to(self.root / 'nowhere')
        self.assertEqual((self.add(self.bundle)[0], self.call('claimed', self.claim, self.base)[0]), (3, 3))
        self.claim.unlink()
        self.assertEqual(self.add(self.bundle)[0], 0)
        self.assertEqual(self.call('claimed', self.claim, self.base), (0, '', ''))
        self.assertEqual(self.call('claimed', self.claim, 'e' * 40)[0], 3)

    def test_no_file_of_the_repository_is_ever_removed(self):
        packs = self.pilot_git / 'objects/pack'
        for name in ('tmp_pack_a1', 'pack-1234.pack', 'pack-1234.rev', 'notes'):  # Such as a pack that lost its index.
            (packs / name).write_bytes(b'left')
        before = self.objects()[1]
        self.assertEqual(self.add(self.bundle), (0, '', ''))
        self.assertLessEqual(before.items(), self.objects()[1].items())

    def test_refuses_a_seed_that_the_judge_would_refuse_as_a_base(self):
        """With the real judge, because the rules are its own."""
        self.program.JUDGE = REAL_JUDGE
        path = mock.patch.dict(self.program.batch_stage.ENV, PATH=os.environ['PATH'])
        path.start()
        self.addCleanup(path.stop)
        repo = self.copy_source()
        readme = self.git(repo, 'rev-parse', f'{self.base}:README.md')
        self.git(repo, 'cat-file', '-e', readme)
        for name, files, reason in (
                ('an executable file', {'README.md': ('100755', readme)}, 'input:base: file-mode'),
                ('an empty file', {'notes.txt': b''}, 'input:base: object-size'),
                ('a large file', {'notes.txt': b'x' * 70000}, 'input:base: object-size'),
                ('a format character', {'notes.txt': '\ufeffnotes\n'.encode()}, 'input:base: text'),
                ('a Go file that is not ASCII', {'notes.go': '// caf\u00e9\npackage main\n'.encode()}, 'input:base: text'),
                ('a Go file that is not formatted', {'notes.go': b'package  main\n'}, 'input:parent: format')):
            with self.subTest(name):
                commit = self.commit(repo, files, tree=self.tree)
                before = self.objects()
                status, out, err = self.add(self.bundle_of(repo, commit), self.plan_on(commit))
                self.assertEqual((status, out, self.objects()), (3, '', before))
                self.assertIn(f'the seed is refused: the judge does not take it as a base: {reason}', err)
        self.assertEqual(self.add(self.bundle), (0, '', ''))  # Control.

    def test_only_the_judges_refusal_of_the_lineage_lets_a_seed_in(self):
        for answer, status in (('{"check": "red:lineage"}', 0), ('{"check": "red:pass"}', 10), ('{}', 10), ('', 10),
                               ('no JSON', 10), ('[]', 10), ('{"check": "red:scope"}', 10)):
            with self.subTest(answer):
                before = self.objects()
                self.program.JUDGE.write_text(f'import sys\nprint({answer!r})\nsys.exit({status})\n')
                self.assertEqual((self.add(self.bundle)[0], self.objects()), (3, before))

    def test_take_copies_one_regular_file_within_its_limit(self):
        source, copy = self.root / 'given', self.root / 'taken'
        for kind, limit in (('spec', preflight.SPEC_LIMIT), ('seed', self.program.SEED_LIMIT)):
            source.write_bytes(b'x' * limit)
            self.assertEqual(self.call('take', kind, source, copy), (0, '', ''))
            self.assertEqual(copy.read_bytes(), source.read_bytes())
            copy.unlink()
            source.write_bytes(b'x' * (limit + 1))
            status, _, err = self.call('take', kind, source, copy)
            self.assertEqual((status, copy.exists()), (3, False))
            self.assertIn(f'over {limit} bytes', err)
        source.write_bytes(b'spec')
        link, pipe = self.root / 'link', self.root / 'pipe'
        link.symlink_to(source)
        os.mkfifo(pipe)
        self.addCleanup(signal.signal, signal.SIGALRM, signal.signal(signal.SIGALRM, overdue))
        for path in (link, pipe, self.root, self.root / 'missing'):
            with self.subTest(path.name):
                signal.alarm(10)
                try:
                    self.assertEqual((self.call('take', 'spec', path, copy)[0], copy.exists()), (3, False))
                finally:
                    signal.alarm(0)
        copy.write_bytes(b'mine')
        self.assertEqual((self.call('take', 'spec', source, copy)[0], copy.read_bytes()), (3, b'mine'))


if __name__ == '__main__':
    unittest.main()
