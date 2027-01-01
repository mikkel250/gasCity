#!/usr/bin/env python3
"""Tests of infra/operator/benchmark-run.

`approve` runs for real against the dev tasks, so it needs Git, Go and infra/planner/requirements.txt. For `collect`
and `score` a fake `docker` on PATH plays the factory, and fake programs stand in for the snapshot, the exporter,
lineage, the oracle and the experiment ledger. Nothing here reaches a factory.

    python3 -B -m unittest infra/tests/test_benchmark_run.py

BENCHMARK_RUN_DOCKER=1 adds one run with a disposable Compose project, in which the volumes, the stop, the snapshot,
the export, lineage and the oracle are real, on D1's reference solution and a real test of it.
"""
import ast
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.machinery
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
DEV = ROOT / 'benchmark' / 'dev'
PROFILE = ROOT / 'profiles/auto-pilot-v1.json'
SHA = hashlib.sha256
STARTED = 1798628400  # 2026-12-30T11:00:00Z


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


program = load('benchmark_run', ROOT / 'infra/operator/benchmark-run')
gate = load('batch_stage_for_benchmark_run', ROOT / 'infra/pilot-workflow/batch-stage')

# Every fake reads its answers from $FAKE/state.json, and writes each call to $FAKE/calls.
DOCKER = r'''
import json, os, signal, sys, time
from pathlib import Path
signal.pthread_sigmask(signal.SIG_SETMASK, [])  # The real client takes signals, whatever it inherits.
home = Path(os.environ['FAKE'])
state = json.loads((home / 'state.json').read_text())
args = sys.argv[1:]
real = os.environ.get('REAL_DOCKER')
if real and args[0] != '--context':  # The calls of lineage and the oracle.
    os.execv(real, [real, *args])
assert args[:2] == ['--context', 'test-context'], args
args = args[2:]
with (home / 'calls').open('a') as calls:
    calls.write(json.dumps(args) + '\n')

def change(**fields):
    (home / 'state.json').write_text(json.dumps({**state, **fields}))

if args[0] in state['broken']:
    sys.exit(f'{args[0]} is broken')
if args[0] == state['hangs']:
    time.sleep(60)
if args[0] == state['floods']:
    while True:
        sys.stdout.write('x' * 65536)
if real and (args[0] != 'exec' or args[1] == '-i'):
    os.execv(real, [real, *args])
if args[0] == 'ps':
    assert 'label=com.docker.compose.project=bench-1' in args and 'label=com.docker.compose.service=city' in args
    print('\n'.join(state['containers']))
elif args[:2] == ['volume', 'inspect']:
    print(json.dumps({'Name': args[-1], 'CreatedAt': state['volume_created']}))
elif args[:2] == ['inspect', '--format']:
    print({'{{json .State}}': json.dumps({'Running': state['running'], 'StartedAt': state['started_at']}),
           '{{.Image}}': 'sha256:' + 'e' * 64}[args[2]])
elif args[0] == 'stop':
    if not (home / 'lock-held').exists():
        sys.exit('a launch could begin now')
    # The daemon goes on with the stop when its client is gone.
    if state['slow_stop'] and os.fork():
        time.sleep(2)
        sys.exit()
    if state['slow_stop']:
        os.setsid()
        for stream in range(3):  # The daemon does not have the client's pipes.
            os.dup2(os.open(os.devnull, os.O_RDWR), stream)
        (home / 'stopping').touch()
        time.sleep(1)
    change(running=False)
elif args[0] == 'start':
    if not state['running']:  # Docker accepts a start of a container that runs, and does nothing.
        change(running=True, started_at=time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime()) + f'.{time.time_ns() % 10**9:09}Z')
elif args[:2] == ['exec', '-i']:
    assert args[3:] == ['flock', '-n', '/factory/pilot-runs/launch.lock', 'sh', '-c', 'echo held; exec cat'], args
    if state['launching'] == 'hang':
        sys.stdin.read()
    if state['launching']:
        sys.exit(1)
    (home / 'lock-held').write_text(str(os.getpid()))
    print('held', flush=True)
    for line in sys.stdin:
        print(line, end='', flush=True)
    (home / 'lock-held').unlink()
elif args[0] == 'exec':
    if not state['running']:
        sys.exit('the container is not running')
    inner = args[4:]
    batch = ['python3', '-I', '/opt/factory/pilot-workflow/pilot-batch']
    if inner[:4] == [*batch, 'read']:
        assert inner[4].startswith('/factory/pilot-runs/')
        print(json.dumps(state['manifest']))
    elif inner == [*batch, 'workflows', '/factory/pilot-runs']:
        print(*state['launched'], sep='\n', end='\n' if state['launched'] else '')
    elif inner == [*batch, 'git', '-C', '/factory/pilot', 'rev-parse', '--verify', 'refs/heads/main']:
        told, *later = state['main'] if isinstance(state['main'], list) else [state['main']]
        if later:  # Another answer each time, up to the last one.
            change(main=later)
        print(told)
    elif inner[:3] == ['gc', 'bd', 'list']:
        print(json.dumps(state['workflows']))
        if state['lock_dies'] and (home / 'lock-held').exists():
            os.kill(int((home / 'lock-held').read_text()), signal.SIGKILL)
            (home / 'lock-held').unlink()
    elif inner[:3] == ['gc', 'bd', 'show']:
        print(json.dumps(state['show'] or [row for row in state['workflows'] + state['attempts'] if row['id'] == inner[3]]))
    elif inner[:4] == ['timeout', '20', 'cat', '--']:
        sys.stdout.write(state['ledger'])
    elif inner[:2] == ['pilot-run', 'report']:
        print(state['report'])
    elif inner[:2] == ['pilot-run', 'verify']:
        if state['chain'] is None:
            sys.exit('the accepted commits did not verify')
        print(json.dumps(state['chain']))
    else:
        sys.exit(f'unexpected command in the container: {inner}')
else:
    sys.exit(f'unexpected docker command: {args}')
'''
SNAPSHOT = r'''
import hashlib, json, signal, sys, time
from pathlib import Path
value = dict(zip(sys.argv[1::2], sys.argv[2::2]))
assert value.keys() == {'--context', '--project', '--archive-image', '--backup-dir'}, value
assert not state['running'], 'the snapshot needs a stopped factory'
target = Path(value['--backup-dir'])
target.mkdir()
if state['snapshot'] == 'slow cleanup':
    def cleanup(*_):
        (home / 'cleaning').touch()
        time.sleep(1)
        with (home / 'calls').open('a') as calls:
            calls.write('["cleaned"]\n')
        sys.exit(143)
    signal.signal(signal.SIGTERM, cleanup)
    (home / 'hanging').touch()
    time.sleep(60)
if state['snapshot'] == 'hang':
    (home / 'hanging').write_text(str(os.getpid()))
    time.sleep(60)
if state['snapshot'] == 'fail':
    sys.exit('volume-snapshot: no space')
if state['snapshot'] == 'empty':
    sys.exit()
archive = b'the archived objects'
(target / 'city-data.tar.gz').write_bytes(archive)
(target / 'manifest.json').write_text(json.dumps({
    'compose_project': value['--project'], 'archive_sha256': {'data': hashlib.sha256(archive).hexdigest()},
    'volumes': {'data': {'name': 'bench-1_city-data', 'created_at': state['volume_created'], 'driver': 'local'}},
    **state['snapshot_manifest']}))
'''
EXPORT = r'''
import argparse, hashlib, json, sys
from pathlib import Path
parser = argparse.ArgumentParser()
for name in ('--context', '--snapshot-sha256', 'snapshot', 'output', 'base', 'candidate'):
    parser.add_argument(name)
args = parser.parse_args()
assert hashlib.sha256(Path(args.snapshot).read_bytes()).hexdigest() == args.snapshot_sha256
if state['export'] == 'fail':
    print(json.dumps({'reason': 'missing_commit'}))
    sys.exit(3)
bundle = f'bundle of {args.candidate}'.encode()
Path(args.output).write_bytes(bundle)
print(json.dumps({'reason': 'exported', 'base': args.base, 'candidate': args.candidate,
                  'snapshot_sha256': args.snapshot_sha256, 'bundle_sha256': hashlib.sha256(bundle).hexdigest(),
                  **state['export_receipt']}))
'''
LINEAGE = r'''
import argparse, hashlib, json, sys, time
from pathlib import Path
parser = argparse.ArgumentParser()
for name in ('--bundle-sha256', '--plan-sha256', '--spec', 'bundle', 'plan', 'candidate'):
    parser.add_argument(name, **({'required': True} if name[0] == '-' else {}))
args = parser.parse_args()
def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
plan = json.loads(Path(args.plan).read_text())
assert (digest(args.bundle), digest(args.plan)) == (args.bundle_sha256, args.plan_sha256)
assert digest(args.spec) == plan['spec_sha256']
if state['lineage'] in ('fail', 'infra'):
    if state['kill_driver']:
        os.kill(os.getppid(), 9)
        time.sleep(1)
    print(json.dumps({'reason': 'green_failed' if state['lineage'] == 'fail' else 'judge_infrastructure',
                      'check': 'green:test:TestSecretName'}))
    sys.exit(1 if state['lineage'] == 'fail' else 3)
commits = [dict(entry) for entry in state['chain']['commits']]
for entry in commits:
    if entry['stage'] == 'green':
        entry['commands'] = {'set': 'stockroom-v1', 'compared': 44, 'complete': True, **state['commands']}
print(json.dumps({'reason': 'pass', 'base': plan['base_commit'], 'candidate': args.candidate,
                  'bundle_sha256': args.bundle_sha256, 'plan_sha256': args.plan_sha256, 'beads': len(plan['beads']),
                  'judged': len(commits), 'commits': commits, **state['lineage_verdict']}))
'''
ORACLE = r'''
import argparse, json, sys, time
parser = argparse.ArgumentParser()
parser.add_argument('command', choices=['score'])
parser.add_argument('--reveal')
parser.add_argument('--suite-sha256', required=True)
for name in ('bundle', 'suite', 'base', 'candidate'):
    parser.add_argument(name)
args = parser.parse_args()
result = state['oracle']
if result == 'silent':
    sys.exit(state['oracle_exit'])
if result == 'hang':
    (home / 'hanging').write_text(str(os.getpid()))
    time.sleep(60)
print('left container SECRET alone', file=sys.stderr)
print(json.dumps({'schema': 1, 'result': result, 'base': args.base, 'candidate': args.candidate,
                  'suite_sha256': args.suite_sha256, **({'reason': f'why {result}'} if args.reveal else {}),
                  **state['oracle_verdict']}))
sys.stdout.flush()
if state['kill_driver']:
    os.kill(os.getppid(), 9)
sys.exit({'pass': 0, 'fail': 1, 'infra': 3}[result] if state['oracle_exit'] is None else state['oracle_exit'])
'''
EXPERIMENT = r'''
import json, sys
assert sys.argv[1:3] == ['analyze', 'E9-test'], sys.argv
if state['next'] is None:
    sys.exit('analyze: prior ledger hash differs')
print(json.dumps({'next': state['next'], 'paired_outcomes': state['paired_outcomes']}))
'''
FAKE_TOOL = r'''
import json, os
from pathlib import Path
home = Path(os.environ['FAKE'])
state = json.loads((home / 'state.json').read_text())
with (home / 'calls').open('a') as calls:
    calls.write(json.dumps([Path(__file__).stem, os.environ.get('DOCKER_CONTEXT')]) + '\n')
'''

TOOLS = {'SNAPSHOT': SNAPSHOT, 'EXPORT': EXPORT, 'LINEAGE': LINEAGE, 'ORACLE': ORACLE, 'EXPERIMENT': EXPERIMENT}


def with_digests(records, identity):
    """The records as batch-stage would have written them, or as a forger who knows the format would."""
    previous, lines = gate.chain_digest('', identity), []
    for record in records:
        record = {**record, **identity}
        record['digest'] = previous = gate.chain_digest(previous, record)
        lines.append(gate.canonical(record).decode() + '\n')
    return ''.join(lines)


class Case(unittest.TestCase):
    """A state directory, a fake factory on PATH, and one approved and launched run of D2 (three beads)."""
    maxDiff = None
    RUN = 'run-Abc12345'
    ROOT_BEAD = 'ff-1ab'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.shared = Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve()
        with redirect_stdout(StringIO()):
            for task in ('D1', 'D2'):
                assert program.main(['--state', str(cls.shared / 'state'), 'approve', str(DEV / task)]) == 0

    def setUp(self):
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):  # main replaces these.
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
        self.addCleanup(os.umask, os.umask(0o022))
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = self.work / 'state'
        shutil.copytree(self.shared / 'state', self.state)
        self.home = self.work / 'fake'
        (self.home / 'bin').mkdir(parents=True)
        docker = self.home / 'bin' / 'docker'
        docker.write_text(f'#!{sys.executable}\n{DOCKER}')
        docker.chmod(0o755)
        self.enterContext(patch.dict(os.environ, {'FAKE': str(self.home), 'PATH': f'{docker.parent}:{os.environ["PATH"]}'}))
        self.enterContext(patch.object(program, 'BACKUPS', self.work / 'backups'))
        self.use_fakes()
        self.task = json.loads((self.state / 'tasks/D2/approval.json').read_text())
        self.identity = {'profile': 'auto-pilot-v1', 'profile_schema_version': 2, 'provider': 'cursor',
                         'profile_sha256': SHA(PROFILE.read_bytes()).hexdigest(), 'requested_model': 'auto',
                         'superpowers_revision': '2' * 40}
        self.fake = {
            'broken': [], 'containers': ['c' * 64], 'volume_created': '2026-12-30T10:00:00Z', 'running': True,
            'launched': [], 'workflows': [], 'main': 'a' * 40, 'ledger': '', 'report': '', 'chain': None,
            'manifest': {'sha256': 'b' * 64, 'value': self.manifest()}, 'snapshot': 'ok', 'snapshot_manifest': {},
            'export': 'ok', 'export_receipt': {}, 'lineage': 'ok', 'lineage_verdict': {}, 'commands': {},
            'oracle': 'pass', 'oracle_verdict': {}, 'oracle_exit': None, 'kill_driver': False, 'next': None,
            'paired_outcomes': [], 'show': None, 'attempts': [], 'launching': False, 'slow_stop': False, 'hangs': None,
            'floods': None, 'lock_dies': False, 'started_at': '2026-12-30T10:00:00.5Z'}
        self.write()

    def use_fakes(self):
        for name in TOOLS:
            path = self.home / f'{name.lower()}.py'
            path.write_text(FAKE_TOOL + TOOLS[name])
            if name == 'SNAPSHOT':  # The one program that runs under bash.
                script = self.home / 'snapshot.sh'
                script.write_text(f'exec {sys.executable} {path} "$@"\n')
                path = script
            self.enterContext(patch.object(program, name, path))

    def manifest(self, run=RUN, task=None, **changes):
        task = task or self.task
        return {**self.identity, 'schema': 1, 'kind': 'batch', 'run': run, 'base': task['base'],
                'formula': f'catalog-batch-{len(task["beads"])}', 'beads': task['beads'], 'plan_sha256': task['plan_sha256'],
                'config_sha256': 'd' * 64, 'gas_city': '1.5.1', 'worker_cli': '2026.12.01', 'trial': None,
                'prepared_at': '2026-12-30T10:05:00Z', **changes}

    def write(self, **changes):
        self.fake.update(changes)
        (self.home / 'state.json').write_text(json.dumps(self.fake))

    def reread(self):
        self.fake = json.loads((self.home / 'state.json').read_text())
        return self.fake

    def calls(self):
        path = self.home / 'calls'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def called(self, name):
        return sum(call[0] == name for call in self.calls())

    def call(self, *args):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = program.main(['--state', str(self.state), *map(str, args)])
        return status, out.getvalue(), err.getvalue()

    def passes(self, *args, status=0):
        code, out, err = self.call(*args)
        self.assertEqual((code, err), (status, ''))
        return json.loads(out)

    def refused(self, reason, *args):
        code, out, err = self.call(*args)
        self.assertEqual((code, out), (3, ''), err)
        self.assertTrue(err.splitlines()[-1].startswith('benchmark-run: refused: '), err)
        self.assertIn(reason, err)
        return err

    def bind(self, run=RUN, task=None, *more):
        return ('approve', task or DEV / 'D2', '--context', 'test-context', '--project', 'bench-1', '--run', run,
                '--wall-limit', '3300', *more)

    def launched(self, *more, task=None):
        """Approve the run and launch it: Gas City has its workflow, and the operator has the launch's output."""
        self.directory = Path(self.passes(*self.bind(self.RUN, task, *more))['directory'])
        self.approval = approval = json.loads((self.directory / 'approval.json').read_text())
        self.task = approval['task']
        self.save_launch(approval['launch'])
        self.write(launched=[f'{self.RUN} {self.ROOT_BEAD}'])
        self.close('pass')

    def save_launch(self, snapshot, root=ROOT_BEAD):
        (self.directory / 'launch.txt').write_text(
            f'Run: {self.RUN}\nWorkflow bead: {root}\nEvents after: 7\n'
            f'Launch snapshot (keep a copy outside the container):\n{json.dumps(snapshot)}\n')

    def close(self, outcome, seconds=1200, status='closed', **metadata):
        ended = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(STARTED + seconds))
        self.write(workflows=[{
            'id': self.ROOT_BEAD, 'status': status, 'created_at': '2026-12-30T11:00:00Z', 'closed_at': ended,
            'metadata': {'gc.kind': 'workflow', 'gc.var.run': self.RUN, 'gc.outcome': outcome,
                         'gc.var.plan_sha256': self.task['plan_sha256'], **metadata}}])

    def tell(self, attempts, **identity):
        """Write a ledger with these attempts, (bead, stage, iteration, check or None), and the report of it."""
        launch = self.approval['launch']
        identity = {**{key: launch[key] for key in ('run', 'profile', 'config_sha256', 'plan_sha256')}, **identity}
        records, lines, commits, parent = [], [], [], self.task['base']
        for number, (bead, stage, iteration, check, *launches) in enumerate(attempts, 1):
            origin = {'bead': bead, 'stage': stage, 'iteration': iteration, 'parent': parent, 'attempt': f'ff-a{number}'}
            launches = launches[0] if launches else 1
            records += [{'type': 'launch', **origin, 'n': n, 'pack_sha256': '5' * 64} for n in range(1, launches + 1)]
            times = '1 launch' if launches == 1 else f'{launches} launches'
            if check is None:
                lines.append(f'{bead} {stage} attempt {iteration}: no verdict, {times}')
                continue
            passed, commit = check.endswith(':pass'), None
            if check not in gate.UNJUDGED:
                commit = SHA(f'{number}'.encode()).hexdigest()[:40]
                records.append({'type': 'judging', **origin, 'commit': commit, 'seed': 5})
            kind = 'pass' if passed else 'quality'
            records.append({'type': 'verdict', **origin, 'commit': commit, 'seed': 5, 'class': kind, 'check': check,
                            'reason': f'because of {check}', 'started_at': '2026-12-30T11:01:00Z',
                            'ended_at': '2026-12-30T11:02:00Z', **({'commands': {
                                **program.COMMANDS, **({} if passed else {'compared': 0, 'complete': False})}}
                                if stage == 'green' and commit else {})})
            lines.append(f'{bead} {stage} attempt {iteration}: {kind} ({check}), {times}'
                         + (f', commit {commit}' if passed else '') + ', 2026-12-30T11:01:00Z to 2026-12-30T11:02:00Z')
            if passed:
                commits.append({'bead': bead, 'stage': stage, 'commit': commit})
                parent = commit
        chain = {'schema': 1, **{key: launch[key] for key in ('base', 'plan_sha256', 'profile', 'config_sha256')},
                 'commits': commits}
        self.records = records
        self.write(ledger=with_digests(records, identity), report='\n'.join([f'Run {self.RUN}: 3 beads', *lines]), chain=chain)

    def tell_pass(self):
        self.tell([(bead, stage, 1, f'{stage}:pass') for bead in self.task['beads'] for stage in ('red', 'green')])

    def receipt(self):
        return json.loads((self.directory / 'receipt.json').read_text())

    def evidence(self):
        """The directory of the latest collection."""
        return max(self.directory.glob('collect.*'), key=lambda path: int(path.suffix[1:]))

    def details(self):
        """What the last command that kept a detail said there."""
        return json.loads((self.state / 'details.jsonl').read_text().splitlines()[-1])['detail']

    def start_again(self):
        """Forget every collection, for the next case of a loop."""
        (self.directory / 'receipt.json').unlink(missing_ok=True)
        for path in self.directory.glob('collect.*'):
            shutil.rmtree(path)

    def run_apart(self, *args):
        """The command in a process of its own, with the fakes, so that a test can signal or kill it."""
        script = textwrap.dedent('''
            import importlib.machinery, importlib.util, json, sys
            from pathlib import Path
            loader = importlib.machinery.SourceFileLoader('benchmark_run', sys.argv[1])
            program = importlib.util.module_from_spec(importlib.util.spec_from_loader('benchmark_run', loader))
            loader.exec_module(program)
            for name, path in json.loads(sys.argv[2]).items():
                setattr(program, name, Path(path))
            sys.exit(program.main(sys.argv[3:]))
            ''')
        paths = {name: str(getattr(program, name)) for name in (*TOOLS, 'BACKUPS')}
        return subprocess.Popen([sys.executable, '-B', '-c', script, str(ROOT / 'infra/operator/benchmark-run'),
                                 json.dumps(paths), '--state', str(self.state), *map(str, args)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)

    def finished(self, out):
        """Wait for the program that writes this file, which lost its parent."""
        with out.open() as answer:
            program.fcntl.flock(answer, program.fcntl.LOCK_SH)

    def wait_for(self, name):
        deadline = time.monotonic() + 30
        while not (self.home / name).exists():
            self.assertLess(time.monotonic(), deadline, f'{name} never appeared')
            time.sleep(.05)


class Approve(Case):
    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.work / 'copy.git'), *args], env=program.admit.COMMIT_ENV, check=True,
                              capture_output=True, text=True).stdout

    def test_every_dev_task_gets_the_base_its_plan_names(self):
        for number in range(1, 10):
            task = f'D{number}'
            with self.subTest(task=task):
                approval = self.passes('approve', DEV / task)
                plan = json.loads((DEV / task / 'plan.json').read_text())
                package = json.loads((DEV / task / 'task.json').read_text())
                self.assertEqual({key: approval[key] for key in ('task', 'dev', 'base', 'spec_sha256', 'plan_sha256',
                                                                 'beads', 'suite_sha256')},
                                 {'task': task, 'dev': True, 'base': plan['base_commit'], 'spec_sha256': plan['spec_sha256'],
                                  'plan_sha256': SHA((DEV / task / 'plan.json').read_bytes()).hexdigest(),
                                  'beads': [bead['id'] for bead in plan['beads']], 'suite_sha256': package['suite_sha256']})
                directory = Path(approval['directory'])
                self.assertEqual({path.name for path in directory.iterdir()},
                                 {'approval.json', 'seed.bundle', 'plan.json', 'spec.md'})
                for name in ('plan.json', 'spec.md'):
                    self.assertEqual((directory / name).read_bytes(), (DEV / task / name).read_bytes())
                self.assertEqual(SHA((directory / 'seed.bundle').read_bytes()).hexdigest(), approval['bundle_sha256'])

                # A bundle with one ref, to a commit without a parent, and with nothing that commit doesn't reach.
                shutil.rmtree(self.work / 'copy.git', ignore_errors=True)
                subprocess.run(['git', 'init', '--quiet', '--bare', '--object-format=sha1', str(self.work / 'copy.git')], check=True)
                self.assertEqual(self.git('bundle', 'unbundle', str(directory / 'seed.bundle')).split(),
                                 [approval['base'], 'refs/heads/seed'])
                reached = self.git('rev-list', '--objects', '--no-object-names', approval['base']).split()
                held = self.git('cat-file', '--batch-all-objects', '--batch-check=%(objectname)').split()
                self.assertEqual(sorted(held), sorted(reached))
                self.assertEqual(self.git('rev-list', '--parents', approval['base']).split(), [approval['base']])
                self.assertEqual(self.git('rev-parse', approval['base'] + '^{tree}').strip(), package['base_tree'])
                names = self.git('ls-tree', '-r', '--name-only', approval['base']).splitlines()
                self.assertIn('go.mod', names)
                for name in names:
                    self.assertFalse({'suite.json', 'reference.patch', 'seed.patch', 'task.json', 'wrong'}
                                     & set(Path(name).parts), name)

    def package(self, source='D1', name='T1'):
        """A task package outside the checkout. Its suite is a dev suite, so nothing in it is secret."""
        package = self.work / 'packages' / name
        package.mkdir(parents=True)
        for file in ('spec.md', 'plan.json', 'suite.json', 'seed.patch'):
            if (DEV / source / file).exists():
                shutil.copy(DEV / source / file, package / file)
        (package / 'suite.json').chmod(0o600)
        self.edit(package, 'task.json', json.loads((DEV / source / 'task.json').read_text()), id=name)
        return package

    @staticmethod
    def edit(package, name, value=None, **changes):
        value = value or json.loads((package / name).read_text())
        (package / name).write_text(json.dumps({**value, **changes}))

    def test_a_package_that_is_not_what_it_says(self):
        self.refused('the task package is not valid', 'approve', DEV / 'D10')
        self.assertIn('there is no plan.json in ', self.details())
        package = self.package()
        self.passes('approve', package)
        self.assertFalse(json.loads((self.state / 'tasks/T1/approval.json').read_text())['dev'])
        shutil.rmtree(self.state / 'tasks/T1')
        base, tree = '1' * 40, '2' * 40
        for reason, name, changes in (
                ('the task package is not valid (see', 'task.json', {'id': 'T2'}),
                ('the task package is not valid (see', 'task.json', {'suite_sha256': '0' * 64}),
                ('the seed is not the one', 'task.json', {'base_tree': tree}),
                ('the seed is not the one', 'plan.json', {'base_commit': base}),
                ('preflight refused the plan', 'plan.json', {'spec_sha256': '0' * 64}),
                ('preflight refused the plan', 'plan.json', {'beads': []})):
            with self.subTest(reason=reason, name=name):
                before = (package / name).read_bytes()
                self.edit(package, name, **changes)
                self.refused(reason, 'approve', package)
                (package / name).write_bytes(before)
        blocked = {'status': 'blocked', 'beads': [], 'questions': [
            {'requirements': ['R1'], 'question': 'Which?', 'choices': ['this', 'that']}]}
        self.edit(package, 'plan.json', **blocked)
        self.refused('the task package is not valid', 'approve', package)
        self.assertEqual(self.details(), 'the plan is not ready')
        self.assertFalse((self.state / 'tasks/T1').exists())
        self.assertEqual([path.name for path in (self.state / 'tasks').iterdir() if path.name.startswith('.')], [])

    def test_a_task_id_that_is_not_a_plain_name(self):
        self.refused('the task package is not valid', 'approve', self.package(name='T 1'))
        self.assertEqual(self.details(), 'the task ID is not a plain name')

    def test_the_title_scan_runs(self):
        package = self.package()
        spec = (package / 'spec.md').read_text() + '\n# Catalog CLI batch\n'
        (package / 'spec.md').write_text(spec)
        self.edit(package, 'plan.json', spec_sha256=SHA(spec.encode()).hexdigest())
        # The package is private, so the reason stays out of the output. The same check gives it for a dev task.
        self.assertNotIn('Catalog', self.refused('preflight refused the plan', 'approve', package))
        with patch.object(program.bench, 'locate_suite', lambda path: ('dev', path)):
            self.refused('Catalog spec does not match the approved version', 'approve', package)

    def test_a_seed_with_a_private_file_is_refused(self):
        package = self.package()
        (package / 'seed.patch').write_text(textwrap.dedent('''\
            diff --git a/docs/suite.json b/docs/suite.json
            new file mode 100644
            --- /dev/null
            +++ b/docs/suite.json
            @@ -0,0 +1 @@
            +{}
            '''))
        self.refused('the seed is not the one', 'approve', package)
        self.assertEqual(self.details(), 'it holds a private file')

    def test_repeating_an_approval(self):
        first = self.passes('approve', DEV / 'D2')
        self.assertEqual({key: first[key] for key in self.task}, self.task)
        bundle = self.state / 'tasks/D2/seed.bundle'
        data = bundle.read_bytes()
        bundle.write_bytes(data + b'x')
        self.refused('seed.bundle', 'approve', DEV / 'D2')
        self.refused('seed.bundle', *self.bind())
        bundle.write_bytes(data)
        path = self.state / 'tasks/D2/approval.json'
        path.write_text(json.dumps({**self.task, 'beads': ['B1']}))
        self.refused('the task was approved before with other contents', 'approve', DEV / 'D2')

    def test_an_interrupted_approval_can_be_repeated(self):
        shutil.rmtree(self.state / 'tasks/D2')
        with patch.object(program, 'now', side_effect=SystemExit(143)), self.assertRaises(SystemExit):
            self.call('approve', DEV / 'D2')
        self.assertFalse((self.state / 'tasks/D2').exists())
        self.assertEqual(self.passes('approve', DEV / 'D2')['base'], self.task['base'])

    def test_the_state_directory(self):
        self.state.chmod(0o750)
        self.refused('must be yours alone', 'approve', DEV / 'D2')
        self.state.chmod(0o700)
        with patch.object(program.os, 'getuid', return_value=os.getuid() + 1):
            self.refused('must be yours alone', 'approve', DEV / 'D2')
        inside = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT / 'infra/tests')))
        self.state, state = inside, self.state
        self.refused('outside the checkout', 'approve', DEV / 'D2')
        self.state = state
        with (self.state / 'lock').open('a') as lock:
            program.fcntl.flock(lock, program.fcntl.LOCK_EX)
            self.refused('another benchmark-run', 'approve', DEV / 'D2')

    def test_a_run_is_bound_with_what_the_factory_said_before_any_launch(self):
        approval = self.passes(*self.bind())
        expected = {**self.identity, 'run': self.RUN, 'base': self.task['base'], 'plan_sha256': self.task['plan_sha256'],
                    'beads': self.task['beads'], 'manifest_sha256': 'b' * 64, 'config_sha256': 'd' * 64, 'main': 'a' * 40}
        self.assertEqual(approval['launch'], expected)
        self.assertEqual({key: approval[key] for key in ('task', 'project', 'wall_limit_seconds', 'experiment', 'max_attempts',
                                                         'volume', 'tools')},
                         {'task': self.task, 'project': 'bench-1', 'wall_limit_seconds': 3300, 'experiment': None,
                          'max_attempts': 2, 'tools': {'gas_city': '1.5.1', 'worker_cli': '2026.12.01'},
                          'volume': {'name': 'bench-1_city-data', 'created_at': '2026-12-30T10:00:00Z'}})
        # A repeat needs no factory, and changes nothing.
        self.write(broken=['ps'], launched=[f'{self.RUN} ff-1'])
        self.assertEqual(self.passes(*self.bind()), approval)
        self.refused('was approved before with other values', *self.bind(self.RUN, DEV / 'D1'))
        self.refused('was approved before with other values', *self.bind(self.RUN, None, '--experiment', 'E9-test'))
        for old, new in (('3300', '3301'), ('bench-1', 'bench-2'), ('test-context', 'other-context')):
            self.refused('was approved before with other values', *(new if arg == old else arg for arg in self.bind()))

    def test_approval_names_the_selected_units_not_a_caller_supplied_fingerprint(self):
        path = self.work / 'units.json'
        bound = (*self.bind(), '--experiment', 'E9-test', '--units', path)
        units = [{'id': 'D1'}, {'id': 'D2'}]
        path.write_text(json.dumps(units[:1]))
        self.refused('inputs', *bound)
        path.write_text(json.dumps(units))
        self.refused('give --project', *self.bind(), '--units', path)
        self.passes(*bound)
        run = program.Run(self.state, self.RUN)
        self.assertEqual(run.approval['units'], units)
        self.assertEqual(run.approval['units_sha256'], program.freeze.contract.units_sha256(units))
        self.assertEqual(run.inputs()['inputs_sha256'],
                         program.freeze.fingerprint_sha256(program.freeze.measure_host(ROOT, units)))
        run.approval['units_sha256'] = '0' * 64
        with self.assertRaisesRegex(program.Refused, 'inputs'):
            run.inputs()
        run.approval['units_sha256'] = program.freeze.contract.units_sha256(units)
        with patch.object(program.freeze, 'input_stamp', side_effect=['original', 'changed']):
            with self.assertRaisesRegex(program.Refused, 'inputs'):
                run.inputs()
        run.task['suite_sha256'] = '1' * 64
        with self.assertRaisesRegex(program.Refused, 'inputs'):
            run.inputs()

    def test_the_prepared_run_must_be_the_approved_task(self):
        for key, value in (('kind', 'single'), ('run', 'run-Other'), ('base', '3' * 40), ('plan_sha256', '3' * 64),
                           ('beads', ['B2', 'B1', 'B3'])):
            with self.subTest(key=key):
                self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest(**{key: value})})
                self.refused(f'it has another {key}', *self.bind())
        self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest(replay={'bead': 'B1'})})
        self.refused('is a replay', *self.bind())
        self.write(manifest={'sha256': 'b' * 64, 'value': None})
        self.refused('the manifest is not a JSON object', *self.bind())
        self.assertEqual(list((self.state / 'runs').iterdir()), [])

    def test_the_configuration_is_recorded_only_before_the_first_launch(self):
        self.write(launched=['run-Earlier ff-0'])
        self.refused('has run on this volume', *self.bind())
        # Its directory was moved away, and Gas City still has it.
        self.write(launched=[], workflows=[{'id': 'ff-0', 'metadata': {}}])
        self.refused('has run on this volume', *self.bind())
        self.write(workflows={})
        self.refused('did not list its workflows', *self.bind())
        self.write(workflows=[])
        for change in ({'profile_sha256': '4' * 64}, {'profile': '../profiles/auto-pilot-v1'}):
            self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest(**change)})
            self.refused('it runs another', *self.bind())
        self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest(superpowers_revision=None)})
        self.refused('no whole profile', *self.bind())
        for change in ({'config_sha256': None}, {'worker_cli': ''}):
            self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest(**change)})
            self.refused('no configuration hash, tool version or main', *self.bind())
        self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest()}, main='HEAD')
        self.refused('no configuration hash, tool version or main', *self.bind())
        self.assertEqual(list((self.state / 'factories').iterdir()), [])

    def test_later_runs_are_held_to_the_first_record(self):
        self.passes(*self.bind())
        later, other = 'run-Later123', json.loads((self.state / 'tasks/D1/approval.json').read_text())

        def prepared(**changes):
            self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest(later, other, **changes)})

        self.write(launched=[f'{self.RUN} ff-1'])
        for key, value in (('config_sha256', '5' * 64), ('requested_model', 'other'), ('worker_cli', 'newer')):
            with self.subTest(key=key):
                prepared(**{key: value})
                self.refused(f'it has another {key}', *self.bind(later, DEV / 'D1'))
        prepared()
        self.write(main='6' * 40, launched=[f'{later} ff-2'])
        self.refused('Approve a run before its launch', *self.bind(later, DEV / 'D1'))
        self.write(launched=[], workflows=[{'id': 'ff-2', 'metadata': {'gc.var.run': later}}])
        self.refused('Approve a run before its launch', *self.bind(later, DEV / 'D1'))
        self.write(workflows=[])
        # main as it was before any worker ran, not as it is now.
        self.assertEqual(self.passes(*self.bind(later, DEV / 'D1'))['launch']['main'], 'a' * 40)
        # New volumes under the same project name are another factory, and get a record of their own.
        self.write(volume_created='2026-12-31T10:00:00Z', manifest={'sha256': 'b' * 64, 'value': self.manifest('run-New')})
        self.assertEqual(self.passes(*self.bind('run-New'))['launch']['main'], '6' * 40)
        self.assertEqual(len(list((self.state / 'factories').iterdir())), 2)

    def test_a_volume_serves_one_run_of_a_task(self):
        """A second one could read the solution of the first."""
        self.passes(*self.bind())
        again = {'sha256': 'b' * 64, 'value': self.manifest('run-Again')}
        self.write(manifest=again)  # Also while the first is not launched yet: both could be.
        self.refused(f'another run of the same task was approved on this volume. Use fresh volumes: {self.RUN}', *self.bind('run-Again'))
        self.write(launched=[f'{self.RUN} ff-1'])
        self.refused(f'another run of the same task was approved on this volume. Use fresh volumes: {self.RUN}', *self.bind('run-Again'))
        # The same task under another name.
        path = self.state / 'runs' / self.RUN / 'approval.json'
        approval = json.loads(path.read_text())
        path.write_text(json.dumps({**approval, 'task': {**approval['task'], 'task': 'D0'}}))
        self.refused('another run of the same task was approved on this volume', *self.bind('run-Again'))
        path.write_text(json.dumps(approval))
        # Nobody can tell what a run did that was launched without an approval.
        other = json.loads((self.state / 'tasks/D1/approval.json').read_text())
        for changes in ({'launched': [f'{self.RUN} ff-1', 'run-Stray ff-2']}, {'workflows': [{'id': 'ff-2', 'metadata': {}}]}):
            self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest('run-Again', other)}, **changes)
            self.refused('a workflow that was not approved here has run on this volume', *self.bind('run-Again', DEV / 'D1'))
        self.write(launched=[], workflows=[], volume_created='2026-12-31T10:00:00Z', manifest=again)
        self.passes(*self.bind('run-Again'))

    def test_a_task_is_its_contents_and_not_its_place(self):
        """Another checkout has the same dev task. Approving it there, or tying a run to it, is a repeat."""
        first = self.passes(*self.bind())
        shutil.copytree(DEV / 'D2', self.work / 'other' / 'D2')
        with patch.object(program.bench, 'locate_suite', lambda path: ('dev', path)):
            self.assertEqual({**self.passes('approve', self.work / 'other/D2'), 'directory': 0}, {**self.task, 'directory': 0})
            self.assertEqual(self.passes(*self.bind(self.RUN, self.work / 'other/D2')), first)
        self.assertNotIn(str(ROOT), (self.state / 'runs' / self.RUN / 'approval.json').read_text())
        package = self.package()
        self.passes('approve', package)
        (package.parent / 'moved').mkdir()
        package.rename(package.parent / 'moved' / 'T1')
        self.passes('approve', package.parent / 'moved' / 'T1')
        self.refused('the task package is not valid', 'approve', package)

    def test_what_approve_shows(self):
        real = program.preflight.preflight_schema2

        def warned(*args, **options):
            plan, extra, warnings = real(*args, **options)
            return plan, extra, [*warnings, 'TestSecretName is long']

        package = self.package()
        answer = self.passes(*self.bind(self.RUN, None, '--experiment', 'E9-test'))
        self.assertEqual(answer.keys(), {'run', 'task', 'project', 'approved_at', 'directory'})
        self.assertEqual(answer['task'], self.task['task'])  # Not the task's approval, which names the beads.
        shutil.rmtree(self.state / 'runs' / self.RUN)
        with patch.object(program.preflight, 'preflight_schema2', warned):
            self.assertIn('preflight has a warning: TestSecretName is long', self.call('approve', DEV / 'D1')[2])
            code, out, err = self.call('approve', package)
        self.assertEqual((code, err), (0, 'benchmark-run: preflight has a warning (see the end of details.jsonl in the '
                                          'state directory)\n'))
        answer = json.loads(out)
        self.assertEqual(answer.keys(), {'task', 'approved_at', 'directory'})
        self.task = json.loads((self.state / 'tasks/T1/approval.json').read_text())
        self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest()})
        answer = self.passes(*self.bind(self.RUN, package, '--experiment', 'E9-test'))
        self.assertEqual(answer.keys(), {'run', 'task', 'project', 'approved_at', 'directory'})
        self.assertEqual(answer['task'], 'T1')
        self.edit(package, 'task.json', suite_sha256='x', title='TestSecretName')
        self.edit(package, 'plan.json', beads=[{'id': 'TestSecretName'}])
        self.assertNotIn('Secret', self.refused('the task package is not valid', 'approve', package))

    def test_an_error_that_cannot_be_kept_is_still_no_verdict(self):
        """A full disk fails the command and then its note of why. Status 1 would say that the candidate failed."""
        self.state.mkdir(mode=0o700, exist_ok=True)
        (self.state / 'details.jsonl').unlink(missing_ok=True)
        (self.state / 'details.jsonl').mkdir()  # Nothing can be appended to it.
        with patch.object(program, 'approve', side_effect=OSError('TestSecretName: no space left')):
            code, out, err = self.call('approve', DEV / 'D1')
        self.assertEqual((code, out, err), (3, '', 'benchmark-run: refused: unexpected error\n'))
        with patch.object(program, 'approve', side_effect=OSError('TestSecretName')), \
                patch.object(program, 'show', side_effect=OSError('no terminal')):
            self.assertEqual(self.call('approve', DEV / 'D1'), (3, '', ''))
        with patch.object(program, 'approve', return_value=({}, 0)), patch.object(program, 'show', side_effect=OSError('pipe')):
            self.assertEqual(self.call('approve', DEV / 'D1'), (3, '', ''))

    def test_what_a_run_needs(self):
        self.refused('give --project, --run and --wall-limit together', 'approve', DEV / 'D2', '--run', self.RUN)
        self.refused('give --project, --run and --wall-limit together', 'approve', DEV / 'D2', '--experiment', 'E9-test')
        self.refused('the run ID, project name', *self.bind('../run-1'))
        self.refused('the run ID, project name', *('../bench' if arg == 'bench-1' else arg for arg in self.bind()))
        self.refused('the run ID, project name', *self.bind(self.RUN, None, '--experiment', '../x'))
        limited = list(self.bind())
        limited[limited.index('3300')] = '0'
        self.refused('the run ID, project name', *limited)
        for found in ([], ['c' * 64, 'd' * 64]):
            self.write(containers=found)
            self.refused(f'has {len(found)} city containers', *self.bind())
        self.write(containers=['c' * 64], volume_created='')
        self.refused('has no name or creation time', *self.bind())
        self.write(volume_created='2026-12-30T10:00:00Z', running=False)
        self.refused('the container is not running', *self.bind())
        self.refused('needs --experiment', *self.bind(self.RUN, self.package()))


class Collect(Case):
    PASS = ('collect', Case.RUN, '--end', 'gates_passed')
    RETRY = (*PASS, '--retry', 'Docker had crashed')

    def setUp(self):
        super().setUp()
        self.launched()
        self.tell_pass()

    def end(self, end, *more):
        return ('collect', self.RUN, '--end', end, *more)

    def nothing_exported(self):
        self.assertEqual([self.called(name) for name in ('stop', 'snapshot', 'export', 'lineage')], [0, 0, 0, 0])
        self.assertFalse((self.directory / 'receipt.json').exists())

    def test_check_end_is_read_only_and_agrees_with_collect(self):
        def contents():
            return {p.relative_to(self.state): p.read_bytes() if p.is_file() else None
                    for p in self.state.rglob('*')}

        for actual in ('gates_passed', 'blocked', 'capped', 'timeout'):
            self.close('fail' if actual in ('blocked', 'capped') else 'pass', 4000 if actual == 'timeout' else 1200)
            if actual in ('blocked', 'capped'):
                self.tell([('B1', 'red', 1, 'red:compile'),
                           ('B1', 'red', 2, 'worker:blocked' if actual == 'blocked' else 'red:compile')])
            else:
                self.tell_pass()
            for end in ('gates_passed', 'blocked', 'capped', 'timeout', 'infra', 'contaminated'):
                with self.subTest(actual=actual, end=end):
                    self.start_again()
                    args = self.end(end, *(['--reason', 'contained'] if end in program.WRITTEN else []))
                    before, calls = contents(), len(self.calls())
                    code, out, err = self.call(*args, '--check-end')
                    self.assertEqual(contents(), before)
                    self.assertFalse(any(c[0] in ('stop', 'start', 'snapshot', 'export', 'lineage')
                                         for c in self.calls()[calls:]))
                    self.assertEqual(code, self.call(*args)[0], err)
                    if not code:
                        self.assertEqual(json.loads(out), {'fits': True})
        self.start_again()
        self.close(None, status='open')
        self.refused('not closed', *self.PASS, '--check-end')
        self.refused('written --reason', *self.end('infra'), '--check-end')

    def test_check_end_recognizes_restart_without_clearing_stop(self):
        marker = self.state / 'stopped/bench-1.json'
        self.write(broken=['start'], snapshot='fail')
        self.refused('volume-snapshot', *self.PASS)
        before = marker.read_bytes()
        for since in (None, '2026-12-30T10:00:00.5Z', '2026-12-30T10:00:00.4Z'):
            self.write(broken=[], running=bool(since), started_at=since)
            self.refused('not settled', *self.RETRY, '--check-end')
        self.write(running=True, started_at='2026-12-30T10:00:00.6Z', snapshot='ok')
        self.assertTrue(self.passes(*self.RETRY, '--check-end')['fits'])
        self.assertTrue(marker.exists())
        self.assertEqual(marker.read_bytes(), before)
        self.assertEqual(self.evidence().name, 'collect.1')
        self.passes(*self.RETRY)
        self.assertFalse(marker.exists())

    def test_retry_cannot_cover_a_later_refusal(self):
        self.write(snapshot='fail')
        self.refused('volume-snapshot', *self.PASS)
        self.write(snapshot='ok', lineage='fail')
        self.refused('green_failed', *self.RETRY)
        self.write(lineage='ok')
        for more in (('--check-end',), ()):
            self.refused('refusal', *self.RETRY, *more)
        self.assertEqual(self.called('lineage'), 1)
        note = json.loads((self.evidence() / 'retry.json').read_bytes())
        self.assertEqual(note['refusals'], [{'collection': 'collect.1', 'tool': 'snapshot'}])

    def test_retry_names_the_exact_outstanding_collection_and_tool(self):
        self.write(snapshot='fail')
        self.refused('volume-snapshot', *self.PASS)
        self.write(snapshot='ok')
        (self.directory / 'collect.2').mkdir()
        for number, tool in ((1, 'lineage'), (3, 'snapshot')):
            with self.subTest(number=number, tool=tool):
                note = {'reason': 'fixed', 'refusals': [{'collection': f'collect.{number}', 'tool': tool}]}
                (self.evidence() / 'retry.json').write_text(json.dumps(note))
                self.refused('changed', *self.PASS, '--check-end')

    def test_interrupted_retry_finds_its_authorization_across_empty_directories(self):
        self.write(snapshot='fail')
        self.refused('volume-snapshot', *self.PASS)
        self.write(snapshot='ok')
        with patch.object(program, 'examine', side_effect=SystemExit(86)), self.assertRaises(SystemExit):
            self.call(*self.RETRY)
        note = self.evidence() / 'retry.json'
        before = note.read_bytes()
        (self.directory / 'collect.3').mkdir()
        self.refused('no refusal', *self.PASS, '--retry', 'another reason')
        self.assertTrue(self.passes(*self.RETRY, '--check-end')['fits'])
        self.passes(*self.RETRY)
        self.assertEqual(note.read_bytes(), before)
        self.assertEqual(list(self.directory.glob('collect.*/retry.json')), [note])
        self.assertEqual(self.receipt()['refusals'][0]['infrastructure'], self.RETRY[-1])

    def test_collect_measures_inputs_at_both_ends(self):
        with patch.object(program.Run, 'inputs', side_effect=[{'inputs_sha256': 'a' * 64},
                                                             {'inputs_sha256': 'b' * 64}]):
            self.refused('inputs', *self.PASS)
        self.assertFalse((self.directory / 'receipt.json').exists())
        answer = self.passes(*self.PASS)
        self.assertEqual(answer['inputs_sha256'], self.receipt()['inputs_sha256'])
        with patch.object(program.Run, 'inputs', side_effect=AssertionError('relabelled cached receipt')):
            self.assertEqual(answer, self.passes(*self.PASS))

    def test_a_run_that_passed(self):
        answer = self.passes(*self.PASS)
        receipt, data = self.receipt(), (self.directory / 'receipt.json').read_bytes()
        self.assertEqual((answer['end'], answer['receipt_sha256']), ('gates_passed', SHA(data).hexdigest()))
        candidate = self.fake['chain']['commits'][-1]['commit']
        self.assertEqual({key: receipt[key] for key in ('run', 'task', 'end', 'reason', 'outcome', 'wall_seconds', 'candidate',
                                                        'started_at', 'ended_at', 'problems', 'refusals', 'main', 'evidence')},
                         {'run': self.RUN, 'task': 'D2', 'end': 'gates_passed', 'reason': None, 'outcome': 'pass',
                          'wall_seconds': 1200, 'candidate': candidate, 'started_at': '2026-12-30T11:00:00Z',
                          'ended_at': '2026-12-30T11:20:00Z', 'problems': [], 'refusals': [], 'main': 'a' * 40,
                          'evidence': 'collect.1'})
        self.assertEqual(len(receipt['attempts']), 6)
        self.assertEqual((self.evidence() / 'ledger.jsonl').read_text(), self.fake['ledger'])
        self.assertEqual(set(receipt['files']), {'approval.json', *(f'collect.1/{name}' for name in (
            'candidate.bundle', 'chain.json', 'export.err', 'export.json', 'export.out', 'launch.txt', 'ledger.jsonl',
            'lineage.err', 'lineage.json', 'lineage.out', 'report.txt', 'snapshot.err', 'snapshot.json', 'snapshot.out',
            'workflow.json'))})
        for name, digest in receipt['files'].items():
            self.assertEqual(SHA((self.directory / name).read_bytes()).hexdigest(), digest)
        self.assertTrue(self.reread()['running'], 'the factory runs again')
        self.assertEqual(list((self.state / 'stopped').iterdir()), [])
        # Every tool worked on the approved Docker context. The fake docker checks its own.
        self.assertEqual({call[1] for call in self.calls() if call[0] in ('snapshot', 'export', 'lineage')}, {'test-context'})
        # A repeat answers from the receipt, without the factory.
        self.write(broken=['ps', 'exec'])
        before = len(self.calls())
        self.assertEqual(self.passes(*self.PASS), answer)
        self.assertEqual((len(self.calls()), (self.directory / 'receipt.json').read_bytes()), (before, data))
        self.refused('was already collected with another end or reason: gates_passed', *self.end('capped'))
        (self.evidence() / 'ledger.jsonl').write_text('')
        self.refused('a kept file changed, or cannot be read: collect.1/ledger.jsonl', *self.PASS)
        (self.evidence() / 'ledger.jsonl').unlink()
        self.refused('a kept file changed, or cannot be read: collect.1/ledger.jsonl', *self.PASS)

    def test_a_run_nobody_approved(self):
        self.refused('the run was not approved', 'collect', 'run-Unknown', '--end', 'gates_passed')
        self.refused('the run ID, project name', 'collect', '../x', '--end', 'gates_passed')
        (self.directory / 'approval.json').write_text(json.dumps({**self.approval, 'run': 'run-Other'}))
        self.refused('a kept file changed', *self.PASS)
        self.assertEqual(self.details(), 'the approval is for another run')

    def test_the_launch_must_be_the_approved_one(self):
        launch = self.approval['launch']
        for key in launch:
            with self.subTest(key=key):
                self.save_launch({**launch, key: 'changed'})
                self.refused(f'does not match the approval: {key}', *self.PASS)
                self.save_launch({name: value for name, value in launch.items() if name != key})
                self.refused(f'does not match the approval: {key}', *self.PASS)
        self.save_launch({**launch, 'replay': {'bead': 'B1'}})
        self.refused('does not match the approval: replay', *self.PASS)
        self.save_launch(launch, root='')
        self.refused('does not name one workflow', *self.PASS)
        self.save_launch(launch, root=f'{self.ROOT_BEAD}\nWorkflow bead: ff-2')
        self.refused('does not name one workflow', *self.PASS)
        (self.directory / 'launch.txt').write_text('')
        self.refused('does not match the approval: not one JSON object', *self.PASS)
        (self.directory / 'launch.txt').unlink()
        self.refused('launch.txt must hold what', *self.PASS)
        self.nothing_exported()

    def test_a_launch_chain_and_ledger_rewritten_together(self):
        """Everything in the container agrees with itself, on another plan, base or configuration."""
        real = self.approval
        for key, value in (('plan_sha256', '7' * 64), ('config_sha256', '7' * 64), ('base', '7' * 40)):
            with self.subTest(key=key):
                self.approval = {**real, 'launch': {**real['launch'], key: value}}
                self.tell_pass()
                self.close('pass', **({'gc.var.plan_sha256': value} if key == 'plan_sha256' else {}))
                self.save_launch(self.approval['launch'])
                self.refused(f'does not match the approval: {key}', *self.PASS)
                # With the operator's own copy of the launch, the records are refused as well.
                self.save_launch(real['launch'])
                self.refused({'plan_sha256': 'ff-1ab is another one',
                              'config_sha256': 'the ledger is not a sound one of the approved run',
                              'base': 'the chain does not match the approval and the ledger'}[key], *self.PASS)
        self.nothing_exported()

    def test_the_workflow_must_be_this_runs_and_have_passed(self):
        for reason, change in (
                ('ff-1ab is another one', {'gc.var.run': 'run-Other'}),
                ('ff-1ab is another one', {'gc.kind': 'task'}),
                ('ff-1ab is another one', {'gc.var.plan_sha256': '8' * 64})):
            with self.subTest(change=change):
                self.close('pass', **change)
                self.refused(reason, *self.PASS)
        self.close('pass', status='open')
        self.refused('the workflow is not closed', *self.PASS)
        for outcome in ('fail', 'skipped', None):
            self.close(outcome)
            self.refused(f'ended as {outcome} after' if outcome else 'closed as None after', *self.PASS)
        self.write(workflows=[])
        self.refused('Gas City does not show ff-1ab', *self.PASS)
        self.close('pass')
        self.write(show=[{**self.fake['workflows'][0], 'id': 'ff-other'}])
        self.refused('Gas City does not show ff-1ab', *self.PASS)
        self.write(show=None)
        self.close('pass', seconds=-1)
        self.refused('closed as pass after -1 seconds', *self.PASS)
        self.close('pass')
        self.fake['workflows'][0]['closed_at'] = None
        self.write()
        self.refused('not a UTC time: None', *self.PASS)
        self.nothing_exported()

    def test_verify_must_pass_and_match(self):
        chain = self.fake['chain']
        commits = chain['commits']
        self.write(chain=None)
        self.refused('the accepted commits did not verify', *self.PASS)
        for reason, changed in (
                ('it has other values', {**chain, 'config_sha256': '9' * 64}),
                ('it has other values', {**chain, 'base': '9' * 40}),
                ('it has other values', {**chain, 'kind': 'replay'}),
                ('it does not have the commits that the ledger accepts', {**chain, 'commits': commits[:-1]}),
                ('it does not have the commits that the ledger accepts', {**chain, 'commits': commits[2:4] + commits[:2] + commits[4:]}),
                ('it does not have the commits that the ledger accepts', {**chain, 'commits': [{**commits[0], 'source': 'run-Other'}, *commits[1:]]}),
                ('it does not have the commits that the ledger accepts', {**chain, 'commits': [*commits[:-1], {**commits[-1], 'commit': '9' * 40}]})):
            with self.subTest(reason=reason):
                self.write(chain=changed)
                self.refused(reason, *self.PASS)
        self.write(chain=chain, main='9' * 40)
        self.refused('main is not the approved commit', *self.PASS)
        # A ledger that stops short is refused even with a chain that stops there too.
        self.tell([('B1', 'red', 1, 'red:pass'), ('B1', 'green', 1, 'green:pass')])
        self.write(main='a' * 40)
        self.refused('does not accept one commit for every approved step', *self.PASS)
        self.nothing_exported()

    def test_the_ledger_and_the_report(self):
        good, report = self.fake['ledger'], self.fake['report']
        lines = good.splitlines(keepends=True)
        for ledger in ('', ''.join(lines[:-1])):
            self.write(ledger=ledger)
            self.refused('do not list the same attempts', *self.PASS)
        for ledger in (''.join(lines[1:]), good.replace('"seed": 5', '"seed": 6', 1), 'x\n'):
            self.write(ledger=ledger)
            self.refused('the ledger is not a sound one of the approved run', *self.PASS)
            self.assertEqual((self.evidence() / 'ledger.jsonl').read_text(), ledger, 'kept for diagnosis')
        self.tell([(bead, stage, 1, f'{stage}:pass') for bead in self.task['beads'] for stage in ('red', 'green')],
                  run='run-Other')
        self.refused('the ledger is not a sound one of the approved run', *self.PASS)
        first = report.splitlines()[1]
        for change in ((first, 'B1 red attempt 1: no verdict, 1 launch'), ('1 launch,', '2 launches,'),
                       (', commit ', ', commit 0'), ('T11:01', 'T10:01'), (first, f'{first}\n{first}'), (first + '\n', '')):
            with self.subTest(change=change):
                self.write(ledger=good, report=report.replace(*change, 1))
                self.refused('do not list the same attempts', *self.PASS)
        self.nothing_exported()

    def test_the_whole_ledger_must_be_what_the_approval_allows(self):
        """Ledgers that hold under the gate's own rules, with a report, a chain and a workflow that agree."""
        rest = [(bead, stage, 1, f'{stage}:pass') for bead in self.task['beads'] for stage in ('red', 'green')][1:]
        wrong = 'the ledger is not a sound one of the approved run: record '

        def told(*attempts):
            return lambda: self.tell(attempts)

        def changed(change, number=0):
            def work():
                self.tell_pass()
                for record in self.records:
                    if record['attempt'] == self.records[number]['attempt']:
                        record.update(change)
                launch = self.approval['launch']
                self.write(ledger=with_digests(self.records, {key: launch[key] for key in (
                    'run', 'profile', 'config_sha256', 'plan_sha256')}))
            return work

        for reason, forge in (
                # A third attempt, which passes.
                (wrong + '7 is over the approved number of attempts', told(
                    ('B1', 'red', 1, 'red:compile'), ('B1', 'red', 2, 'red:compile'), ('B1', 'red', 3, 'red:pass'), *rest)),
                # The same three, two of them under one number.
                (wrong + '7 does not have the next attempt number', told(
                    ('B1', 'red', 1, 'red:compile'), ('B1', 'red', 2, 'red:compile'), ('B1', 'red', 2, 'red:pass'), *rest)),
                (wrong + '4 does not have the next attempt number', told(
                    ('B1', 'red', 1, 'red:compile'), ('B1', 'red', 1, 'red:pass'), *rest)),
                (wrong + '1 does not have the next attempt number', told(('B1', 'red', 2, 'red:pass'), *rest)),
                (wrong + '2 starts another attempt before', told(
                    ('B1', 'red', 1, None), ('B1', 'red', 2, 'red:pass'), *rest)),
                (wrong + '1 is not of the step that is due', told(*rest, ('B1', 'red', 1, 'red:pass'))),
                (wrong + '19 is not of the step that is due', told(
                    ('B1', 'red', 1, 'red:pass'), *rest, ('B3', 'green', 2, 'green:compile'))),
                (wrong + '1 does not start from the commit', changed({'parent': '9' * 40})),
                (wrong + '4 does not start from the commit', changed({'parent': self.task['base']}, 3)),
                (wrong + '1 does not have the next attempt number', changed({'iteration': True})),
                (wrong + '1 is of a replay', changed({'source': {'run': 'run-Other'}}))):
            with self.subTest(reason=reason):
                forge()
                gate.read_records(self.fake['ledger'].encode(), {key: self.approval['launch'][key] for key in (
                    'run', 'profile', 'config_sha256', 'plan_sha256')},
                                  (program.COMMANDS['set'], program.COMMANDS['compared']))
                for end, outcome, seconds in (('gates_passed', 'pass', 9), ('blocked', 'fail', 9), ('capped', 'fail', 9),
                                              ('timeout', 'skipped', 3301)):
                    self.close(outcome, seconds=seconds)
                    self.refused(reason, *self.end(end))
        self.nothing_exported()

    def test_a_relaunch_is_not_another_attempt(self):
        rest = [(bead, stage, 1, f'{stage}:pass') for bead in self.task['beads'] for stage in ('red', 'green')][1:]
        self.tell([('B1', 'red', 1, 'red:compile', 2), ('B1', 'red', 2, 'red:pass', 2), *rest])
        self.passes(*self.PASS)
        self.assertIn('B1 red attempt 1: quality (red:compile), 2 launches', self.receipt()['attempts'][0])

    def test_the_report_format_is_the_factorys(self):
        """pilot-batch itself, on this ledger, prints the attempt lines that collect wants to see."""
        image = self.work / 'image'  # It has the two programs side by side.
        image.mkdir()
        for name in ('pilot-profile/v2/pilot-batch', 'pilot-workflow/batch-stage'):
            shutil.copy(ROOT / 'infra' / name, image)
        batch = load('pilot_batch_for_benchmark_run', image / 'pilot-batch')
        batch.batch_stage.JUDGE = str(ROOT / 'infra/bead_judge/judge.py')  # Read for its command sets.
        self.tell([('B1', 'red', 1, 'worker:blocked', 2), ('B1', 'red', 2, 'red:pass'), ('B1', 'green', 1, None)])
        run = self.work / self.RUN
        run.mkdir()
        (run / 'manifest.json').write_text(json.dumps(self.manifest()))
        for name in ('plan.json', 'spec.md'):
            shutil.copy(self.state / 'tasks/D2' / name, run)
        (run / 'ledger.jsonl').write_text(self.fake['ledger'])
        self.write(report='\n'.join(batch.report(run)))
        self.close('skipped', seconds=3301)
        self.passes(*self.end('timeout'))
        self.assertEqual(len(self.receipt()['attempts']), 3)

    def test_the_factory_must_be_the_approved_one(self):
        self.write(volume_created='2026-12-31T00:00:00Z')
        self.refused('the data volume is another one', *self.PASS)
        self.nothing_exported()

    def test_no_launch_can_slip_in_before_the_stop(self):
        self.write(workflows=[*self.fake['workflows'], {'id': 'ff-2', 'status': 'open'}])
        self.refused('another workflow is open', *self.PASS)
        self.nothing_exported()
        # `pilot-run launch` holds its lock, and its workflow is not there yet.
        self.close('pass')
        self.write(launching=True)
        self.refused('a launch is in progress', *self.PASS)
        self.nothing_exported()
        self.write(launching='hang')
        with patch.object(program, 'DOCKER_SECONDS', 2):
            self.refused('a launch is in progress', *self.PASS)
        self.write(launching=False)
        self.passes(*self.PASS)  # The fake docker refuses a stop without the lock.
        kinds = [('lock' if call[1] == '-i' else 'list' if 'list' in call else None) if call[0] == 'exec' else call[0]
                 for call in self.calls()]
        lock = len(kinds) - 1 - kinds[::-1].index('lock')
        self.assertEqual(kinds[lock:lock + 4], ['lock', 'list', 'inspect', 'stop'], 'the look at the workflows is under the lock')
        self.assertFalse((self.home / 'lock-held').exists())

    def test_a_launch_lock_that_is_lost_stops_nothing(self):
        """Its holder dies while the workflows are listed, and a launch could begin."""
        self.write(lock_dies=True)
        self.refused('the launch lock was lost, so nothing was stopped', *self.PASS)
        self.assertEqual((self.called('stop'), self.called('start')), (0, 0))
        self.assertTrue(self.reread()['running'])
        self.assertEqual(list((self.state / 'stopped').iterdir()), [])
        self.nothing_exported()
        self.write(lock_dies=False)
        self.passes(*self.PASS)

    def test_the_run_must_be_among_the_workflows_that_are_closed(self):
        self.write(show=self.fake['workflows'], workflows=[])
        self.refused('or this one is not listed', *self.PASS)
        self.nothing_exported()

    def test_main_must_be_the_approved_commit_every_time_it_is_read(self):
        approved, other = 'a' * 40, '9' * 40
        for told in ([other, approved], [approved, other]):
            self.write(main=told)
            self.refused(f'main is not the approved commit: {other}', *self.PASS)
        self.nothing_exported()
        self.write(main=[other, approved])
        self.passes(*self.end('infra', '--reason', 'main moved and came back'))
        self.assertEqual(self.receipt()['main'], None)
        self.assertIn(f'main is not the approved commit: {other}', self.receipt()['problems'])
        self.start_again()
        self.tell([('B1', 'red', 1, 'red:compile'), ('B1', 'red', 2, 'red:compile')])
        self.close('fail')
        self.write(main=other)
        self.refused('main is not the approved commit', *self.end('capped'))

    def test_a_snapshot_that_fails_or_does_not_match(self):
        self.write(snapshot='fail')
        self.refused('the approved factory: exit 1: volume-snapshot: no space', *self.PASS)
        self.assertTrue(self.reread()['running'], 'the factory runs again')
        for reason, change in (('it is of another factory', {'compose_project': 'bench-2'}),
                               ('it is of another factory', {'volumes': {'data': {'name': 'bench-1_city-data', 'created_at': 'x'}}}),
                               ('does not match its manifest', {'archive_sha256': {'data': '0' * 64}})):
            with self.subTest(change=change):
                self.write(snapshot='ok', snapshot_manifest=change)
                self.refused(reason, *self.PASS, '--retry', f'fixed snapshot {self.evidence().name}')
        self.assertEqual(self.called('export'), 0)
        self.assertEqual(sorted(path.name for path in (self.work / 'backups').iterdir()),
                         [f'{self.RUN}-bench-1-{number}' for number in (1, 2, 3, 4)], 'no backup was reused or removed')

    def test_an_export_or_lineage_that_does_not_agree(self):
        full = 'it did not compare all 44 stockroom-v1 commands for every bead'
        for tool, reason, change in (
                ('export', 'exit 3: {"reason": "missing_commit"}', {'export': 'fail'}),
                *(('export', 'for another candidate, snapshot or bundle', {'export': 'ok', 'export_receipt': change})
                  for change in ({'candidate': '9' * 40}, {'base': '9' * 40}, {'snapshot_sha256': '9' * 64},
                                 {'bundle_sha256': '9' * 64}, {'reason': 'interrupted'}, {'reason': 'no_change'})),
                ('lineage', 'exit 1: {"reason": "green_failed"', {'export_receipt': {},
                                                                                         'lineage': 'fail'}),
                ('lineage', 'exit 3: {', {'lineage': 'infra'}),
                *(('lineage', 'something other than the approved chain', {'lineage': 'ok', 'lineage_verdict': change})
                  for change in (
                    {'candidate': '9' * 40}, {'bundle_sha256': '9' * 64}, {'plan_sha256': '9' * 64}, {'base': '9' * 40},
                    {'judged': 5}, {'beads': 2}, {'reason': 'nothing_judged'}, {'commits': None}, {'commits': []})),
                *(('lineage', full, {'lineage_verdict': {}, 'commands': change}) for change in (
                    {'complete': False}, {'complete': None}, {'complete': 1}, {'set': 'catalog'}, {'compared': 0},
                    {'compared': 43}, {'compared': 45}, {'compared': 44.0}, {'compared': '44'}, {'skipped': 1}))):
            with self.subTest(change=change):
                self.start_again()
                self.write(**change)
                self.refused(reason, *self.PASS)
                self.assertFalse((self.directory / 'receipt.json').exists())
                # With good evidence the next time, it is still refused.
                self.write(export='ok', export_receipt={}, lineage='ok', lineage_verdict={}, commands={})
                before = len(self.calls())
                self.refused('an earlier refusal by a host tool stands', *self.PASS)
                self.assertEqual((len(self.calls()), self.evidence().name), (before, 'collect.1'))

    def test_a_refusal_by_a_host_tool_stands_until_the_operator_explains_it(self):
        self.refused('there is no refusal to --retry', *self.RETRY)
        self.write(lineage='fail')
        self.refused('green_failed', *self.PASS)
        self.write(lineage='infra')
        self.refused('judge_infrastructure', *self.RETRY)
        self.write(lineage='ok')
        # The first explanation does not cover the second refusal.
        self.refused('records why it was infrastructure: collect.2: lineage', *self.PASS)
        self.refused('there is no refusal to --retry', *self.end('capped', '--retry', 'x'))
        self.passes(*self.PASS, '--retry', 'the disk was full')
        refusals = self.receipt()['refusals']
        self.assertEqual([(old['collection'], old['tool'], old['infrastructure']) for old in refusals], [
            ('collect.1', 'lineage', 'Docker had crashed'), ('collect.2', 'lineage', 'the disk was full')])
        self.assertIn('green_failed', refusals[0]['reason'])
        self.assertEqual(self.receipt()['evidence'], 'collect.3')

    def test_a_refusal_counts_from_the_moment_it_is_on_record(self):
        """The command is cut off right after the decision of a step, or right before. The next evidence is good."""
        real = program.save
        for step, change in (('snapshot', {'snapshot': 'fail'}), ('snapshot', {'snapshot': 'empty'}), ('snapshot', {'snapshot_manifest': {'compose_project': 'x'}}),
                             ('export', {'export': 'fail'}), ('export', {'export_receipt': {'base': '9' * 40}}),
                             ('lineage', {'lineage': 'fail'}), ('lineage', {'commands': {'compared': 43}})):
            for recorded in (True, False):
                with self.subTest(step=step, change=change, recorded=recorded):
                    self.start_again()
                    self.write(**change)

                    def save(path, data, **options):
                        if path.name != f'{step}.json':
                            return real(path, data, **options)
                        if recorded:
                            real(path, data, **options)
                        raise SystemExit(143)

                    with patch.object(program, 'save', save), self.assertRaises(SystemExit):
                        self.call(*self.PASS)
                    self.assertTrue(self.reread()['running'])
                    self.write(snapshot='ok', snapshot_manifest={}, export='ok', export_receipt={}, lineage='ok', commands={})
                    if recorded:
                        for path in self.evidence().glob('*.out'):
                            path.write_text('{"reason": "pass"}')  # Nobody asks the raw answer again.
                        self.refused(f'records why it was infrastructure: collect.1: {program.REASONS[step]}', *self.PASS)
                        self.passes(*self.RETRY)
                    else:
                        self.passes(*self.PASS)
                    self.assertEqual(self.receipt()['evidence'], 'collect.2')

    def test_a_retry_never_uses_the_evidence_of_an_earlier_one(self):
        """The workflow passes and lineage breaks. Then the factory says that the run failed, and lineage works."""
        self.write(lineage='infra')
        self.refused('judge_infrastructure', *self.PASS)
        first = {path.name: path.read_bytes() for path in self.evidence().iterdir()}
        chain = self.fake['chain']
        self.tell([('B1', 'red', 1, 'red:compile'), ('B1', 'red', 2, 'red:compile')])
        self.close('fail')
        self.write(lineage='ok', chain=chain)
        self.refused('it shows capped:', *self.end('blocked'))
        self.refused('ended as fail after', *self.RETRY)
        self.close('pass')
        self.refused('does not accept one commit for every approved step', *self.PASS)
        self.assertEqual({path.name: path.read_bytes() for path in (self.directory / 'collect.1').iterdir()}, first)
        self.assertFalse((self.directory / 'receipt.json').exists())
        # Nor when what an earlier one kept is what would be missing now.
        self.tell_pass()
        self.write(broken=['stop'])
        self.refused('docker stop exited 1', *self.PASS)

    def test_an_approved_file_that_changed(self):
        for name in ('spec.md', 'plan.json', 'seed.bundle'):
            path = self.state / 'tasks/D2' / name
            data = path.read_bytes()
            path.write_bytes(data + b' ')
            self.refused('a kept file changed', *self.PASS)
            self.assertIn(name, self.details())
            path.write_bytes(data)
        self.nothing_exported()

    def test_another_end_after_an_unfinished_one(self):
        self.write(lineage='fail')
        self.refused('lineage did not pass, or', *self.PASS)
        self.refused('ended as pass after', *self.end('capped'))
        self.write(broken=['ps'])
        self.passes(*self.end('infra', '--reason', 'lineage does not run'))
        receipt = self.receipt()
        self.assertIn('docker ps exited 1: ps is broken', receipt['problems'][0])
        self.assertEqual([(old['collection'], old['tool']) for old in receipt['refusals']], [('collect.1', 'lineage')])
        self.assertNotIn('infrastructure', receipt['refusals'][0])
        self.assertNotIn('candidate', receipt)

    def test_an_interrupted_collection_starts_afresh(self):
        """Cut the command off before each file it writes. The repeat ends with the same receipt, from its own evidence."""
        real, names = program.save, []

        def spy(path, data, **options):
            names.append(path.name)
            real(path, data, **options)

        with patch.object(program, 'save', spy):
            self.passes(*self.PASS)
        self.assertEqual(names, ['launch.txt', 'workflow.json', 'ledger.jsonl', 'report.txt', 'chain.json', 'bench-1.json',
                                 'snapshot.json', 'export.json', 'lineage.json', 'receipt.json'])
        whole = self.receipt()
        for cut in names:
            with self.subTest(cut=cut):
                self.start_again()

                def save(path, data, **options):
                    if path.name == cut:
                        raise SystemExit(143)
                    real(path, data, **options)

                with patch.object(program, 'save', save), self.assertRaises(SystemExit):
                    self.call(*self.PASS)
                self.assertTrue(self.reread()['running'])
                self.assertFalse((self.directory / 'receipt.json').exists())
                self.passes(*self.PASS)
                receipt = self.receipt()
                self.assertEqual({name.partition('/')[0] for name in receipt['files']}, {'approval.json', 'collect.2'})
                varies = ('collected_at', 'files', 'evidence', 'snapshot')
                self.assertEqual({key: value for key, value in receipt.items() if key not in varies},
                                 {key: value for key, value in whole.items() if key not in varies})

    def test_evidence_is_never_overwritten(self):
        path = self.work / 'evidence'
        program.save(path, b'first')
        with self.assertRaises(FileExistsError):
            program.save(path, b'second')
        self.assertEqual(path.read_bytes(), b'first')
        # Killed between the two names of a file: the next save must not write through the leftover one.
        (self.work / '.evidence.tmp').unlink()
        os.link(path, self.work / '.evidence.tmp')
        with self.assertRaises(FileExistsError):
            program.save(path, b'second')
        self.assertEqual(path.read_bytes(), b'first')

    def test_a_stop_signal_starts_the_factory_again(self):
        for name, during, change in ((signal.SIGTERM, 'hanging', {'snapshot': 'hang'}),
                                     (signal.SIGHUP, 'hanging', {'snapshot': 'hang'}),
                                     (signal.SIGINT, 'hanging', {'snapshot': 'hang'}),
                                     (signal.SIGTERM, 'stopping', {'slow_stop': True}),
                                     (signal.SIGHUP, 'stopping', {'slow_stop': True}),
                                     (signal.SIGINT, 'stopping', {'slow_stop': True})):
            with self.subTest(signal=name, during=during):
                (self.home / during).unlink(missing_ok=True)
                self.write(**{'snapshot': 'ok', 'slow_stop': False, **change})
                with self.run_apart(*self.PASS) as process:
                    self.wait_for(during)
                    os.killpg(process.pid, name)  # As Ctrl-C does: also to the Docker client.
                    self.assertEqual(process.wait(timeout=30), 128 + name)
                time.sleep(1.5)  # A stop that the daemon still carries on would show now.
                self.assertTrue(self.reread()['running'])
                self.assertFalse((self.directory / 'receipt.json').exists())
        # More signals do not cut the snapshot's cleanup short: the factory starts only after that.
        (self.home / 'hanging').unlink()
        self.write(snapshot='slow cleanup', slow_stop=False)
        with self.run_apart(*self.PASS) as process:
            self.wait_for('hanging')
            process.send_signal(signal.SIGTERM)
            self.wait_for('cleaning')
            for _ in range(2):
                process.send_signal(signal.SIGTERM)
                time.sleep(.2)
            self.assertEqual(process.wait(timeout=30), 143)
        self.assertEqual([call[0] for call in self.calls() if call[0] in ('cleaned', 'start')][-2:], ['cleaned', 'start'])
        self.write(snapshot='ok')
        self.passes(*self.PASS)
        self.assertEqual(list((self.state / 'stopped').iterdir()), [])

    NOTICE = f'and Docker does not show that it was started again: bench-1, by {Case.RUN}. If it is stopped, start it ' \
             f'with: docker --context test-context start {"c" * 64}'

    def test_a_stop_that_fails(self):
        """Docker may still be stopping the container, however long it goes on running."""
        self.write(broken=['stop'])
        err = self.refused('docker stop exited 1: stop is broken', *self.PASS)
        self.assertIn(self.NOTICE, err)
        self.assertEqual(self.called('start'), 1, 'it may have stopped all the same')
        self.write(broken=[])
        for _ in range(2):
            self.assertIn(self.NOTICE, self.refused('an earlier stop of this factory is not settled', *self.PASS))
        self.assertEqual(self.called('stop'), 1)
        self.refused('no stop of this factory is on record', 'clear-stop', 'bench-2')
        self.refused('the run ID, project name', 'clear-stop', '../runs/x')
        code, out, _ = self.call('clear-stop', 'bench-1')
        self.assertEqual((code, json.loads(out)), (0, {'project': 'bench-1'}))
        self.passes(*self.PASS)

    def test_a_stop_that_goes_on_after_the_command_was_killed(self):
        """The next command comes while the container still runs, and Docker stops it only then."""
        marker = self.state / 'stopped/bench-1.json'
        self.write(slow_stop=True)
        with self.run_apart(*self.PASS) as process:
            self.wait_for('stopping')
            process.kill()
        self.assertTrue(self.reread()['running'])
        self.assertIn(self.NOTICE, self.call('approve', DEV / 'D1')[2])
        self.assertTrue(marker.exists())
        time.sleep(1.5)
        self.assertFalse(self.reread()['running'])
        self.assertIn(self.NOTICE, self.call('approve', DEV / 'D1')[2])
        # Only a start after the stop clears it. Docker drops the zeros at the end of a fraction.
        for since, over in (('2026-12-30T10:00:00.5Z', False), ('2026-12-30T10:00:00.49Z', False), ('2026-12-30T10:00:00Z', False),
                            ('0001-01-01T00:00:00Z', False), ('yesterday', False), ('2026-12-30T10:00:00.51Z', True)):
            with self.subTest(since=since):
                self.write(running=True, started_at=since, slow_stop=False)
                self.assertEqual(self.NOTICE in self.call('approve', DEV / 'D1')[2], not over)
                self.assertEqual(marker.exists(), not over)
        self.passes(*self.PASS)

    def test_a_factory_left_stopped_is_noticed(self):
        """By every later command, whatever it is for, until the factory was started."""
        self.write(broken=['start'])
        code, _, err = self.call(*self.PASS)
        self.assertEqual(code, 0, 'the evidence is whole')
        self.assertIn(self.NOTICE, err)
        self.start_again()
        self.write(broken=[], running=False)
        self.assertIn(self.NOTICE, self.call('approve', DEV / 'D1')[2])
        self.write(running=True, started_at='2026-12-30T12:00:00Z')
        self.passes('approve', DEV / 'D1')
        self.write(running=False)
        self.passes('approve', DEV / 'D1')  # Stopped by someone else, later on.
        # Killed outright during the snapshot. Another end is recorded then.
        self.write(running=True, snapshot='hang')
        with self.run_apart(*self.PASS) as process:
            self.wait_for('hanging')
            process.kill()
        self.assertFalse(self.reread()['running'])
        code, _, err = self.call(*self.end('infra', '--reason', 'the host died'))
        self.assertEqual(code, 0)
        self.assertIn(self.NOTICE, err)
        self.write(broken=['inspect'])
        self.assertIn(self.NOTICE, self.call(*self.end('infra', '--reason', 'the host died'))[2])

    def test_output_without_end(self):
        with patch.object(program, 'OUTPUT_LIMIT', 200_000):
            self.write(ledger='x' * 200_001)
            self.refused('docker exec printed more than 200000 bytes', *self.PASS)
            self.assertFalse((self.evidence() / 'ledger.jsonl').exists())
            self.tell_pass()
            self.write(floods='ps')
            self.refused('docker ps printed more than 200000 bytes', *self.PASS)
            (self.work / 'long').write_bytes(b'x' * 200_001)
            with self.assertRaisesRegex(program.Refused, 'too large'):
                program.read_capped(self.work / 'long')
        self.write(floods=None, hangs='ps')
        with patch.object(program, 'DOCKER_SECONDS', .5):
            self.refused('docker ps did not answer in 0.5 seconds', *self.PASS)
            self.passes(*self.end('infra', '--reason', 'Docker hangs'))
        self.assertEqual(self.receipt()['problems'], ['Docker or another program failed or did not start: docker ps did not answer in 0.5 seconds'])

    def test_worker_text_cannot_write_to_the_terminal(self):
        self.close('\x1b[2K\rbenchmark-run: collected\u202e' + 'x' * 9999)
        err = self.refused('closed as  [2K benchmark-run: collected x', *self.PASS)
        self.assertEqual(err.count('\n'), 1)
        self.assertTrue(err.removesuffix('\n').isprintable())
        self.assertLess(len(err), 1300)

    def withheld(self, code, detail, *args):
        """Refused with this entry of the program's list and nothing else. The detail is in the file."""
        status, out, err = self.call(*args)
        self.assertEqual((status, out), (3, ''))
        self.assertEqual(err, f'benchmark-run: refused: {program.REASONS[code]} (see the end of details.jsonl in the state directory)\n')
        self.assertIn(detail, self.details())

    def test_a_private_run_and_a_sealed_one_show_nothing_of_the_plan(self):
        secret = 'TestSecretName'
        first = [('B1', 'red', 1, 'red:pass')]
        lost = [*first, ('B1', 'green', 1, f'green:test:{secret}'), ('B1', 'green', 2, f'green:test:{secret}')]
        for dev, experiment in ((False, 'E9-test'), (True, 'E9-test'), (False, None)):
            with self.subTest(dev=dev):
                approval = {**self.approval, 'experiment': experiment, 'task': {**self.task, 'dev': dev}}
                (self.directory / 'approval.json').write_text(json.dumps(approval))
                self.start_again()
                self.tell_pass()
                self.save_launch({**self.approval['launch'], secret: 1})
                self.withheld('launch', secret, *self.PASS)
                self.save_launch(self.approval['launch'])
                self.close(secret)
                self.withheld('workflow', secret, *self.PASS)
                self.close('fail')
                self.withheld('end', 'ended as fail', *self.PASS)
                self.close('pass')
                self.write(main=secret)
                self.withheld('main', secret, *self.PASS)
                self.write(main='a' * 40, ledger=f'{secret}\n')
                self.withheld('ledger', 'damaged', *self.PASS)
                self.write(show=[{'id': secret}])
                self.withheld('workflow', 'does not show', *self.PASS)
                self.write(show=[{secret: 1}])
                self.withheld('unexpected', 'KeyError', *self.PASS)
                self.tell_pass()
                self.write(show=None, chain=None)
                self.withheld('tool', 'did not verify', *self.PASS)
                self.tell_pass()
                self.write(lineage='fail')
                self.withheld('lineage', secret, *self.PASS)
                self.withheld('stands', secret, *self.PASS)
                self.write(lineage='ok')
                # An attempt without a verdict, whose ledger ID or native bead has the name.
                self.tell([*first, ('B1', 'green', 1, 'green:compile'), ('B1', 'green', 2, None)])
                self.close('fail')
                launch = {key: self.approval['launch'][key] for key in ('run', 'profile', 'config_sha256', 'plan_sha256')}
                self.records[-1]['attempt'] = secret
                self.write(ledger=with_digests(self.records, launch), attempts=[])
                self.withheld('workflow', secret, *self.end('capped'))
                self.write(attempts=[{'id': secret, 'status': 'closed', 'metadata': {'factory.bead': secret}}])
                self.withheld('attempt', secret, *self.end('capped'))
                self.tell(lost)
                self.withheld('end', secret, *self.end('blocked'))
                answer = self.passes(*self.end('capped'))
                self.assertEqual(answer.keys(), {'run', 'end', 'receipt', 'receipt_sha256', 'inputs_sha256'})
                self.assertIn(secret, self.receipt()['reason'])
                self.withheld('collected', 'capped', *self.PASS)
                (self.directory / 'receipt.json').unlink()
                self.assertEqual(self.passes(*self.end('infra', '--reason', 'my own words')).keys(), answer.keys())
                self.assertEqual(self.receipt()['reason'], 'my own words')
                (self.directory / 'receipt.json').unlink()
                # The notice of a stopped factory names its container and project.
                self.tell_pass()
                self.close('pass')
                self.start_again()
                self.write(broken=['start'])
                self.assertEqual(self.call(*self.PASS)[2], f'benchmark-run: {program.REASONS["stopped"]} (see the end of '
                                 'details.jsonl in the state directory)\n')
                self.assertIn('docker --context test-context start', self.details())
                self.write(broken=[], running=True)
                self.assertEqual(self.call('clear-stop', 'bench-1')[0], 0)

    def test_one_function_prints(self):
        """And what it prints for a private run does not depend on the detail, so no call can leak one."""
        tree = ast.parse((ROOT / 'infra/operator/benchmark-run').read_text())
        printing = {function.name for function in ast.walk(tree) if isinstance(function, ast.FunctionDef)
                    for node in ast.walk(function) if isinstance(node, ast.Name) and node.id == 'print'
                    or isinstance(node, ast.Attribute) and node.attr in ('stdout', 'stderr')
                    and isinstance(node.value, ast.Name) and node.value.id == 'sys'}
        self.assertEqual(printing, {'show'})
        for code in program.REASONS:
            said = []
            for detail in ('one', 'TestSecretName'):
                with redirect_stderr(StringIO()) as err:
                    program.show(self.state, False, code, detail)
                said.append(err.getvalue())
            self.assertEqual(said[0], said[1])
        with redirect_stdout(StringIO()) as out:
            program.show(self.state, False, answer={'run': self.RUN, 'reason': 'TestSecretName', 'TestSecretName': 1})
        self.assertEqual(json.loads(out.getvalue()), {'run': self.RUN})

    def test_blocked_and_capped_follow_the_ledger(self):
        first = [('B1', 'red', 1, 'red:pass'), ('B1', 'green', 1, 'green:pass')]
        for end, attempts, reason in (
                ('capped', [('B2', 'red', 1, 'red:compile'), ('B2', 'red', 2, 'red:stub-fails')],
                 'B2 red attempt 2: red:stub-fails: because of red:stub-fails'),
                ('blocked', [('B2', 'red', 1, 'red:compile'), ('B2', 'red', 2, 'worker:blocked')],
                 'B2 red attempt 2: worker:blocked: because of worker:blocked'),
                ('capped', [('B2', 'red', 1, 'worker:blocked'), ('B2', 'red', 2, 'red:compile')],
                 'B2 red attempt 2: red:compile: because of red:compile')):
            with self.subTest(attempts=attempts):
                self.start_again()
                self.tell(first + attempts)
                self.close('fail')
                other = {'capped': 'blocked', 'blocked': 'capped'}[end]
                self.refused(f'it shows {end}:', *self.end(other))
                self.assertEqual(self.passes(*self.end(end))['reason'], reason)
                receipt = self.receipt()
                self.assertEqual(len(receipt['attempts']), 4)
                self.assertNotIn('candidate', receipt)
                self.assertEqual((self.evidence() / 'ledger.jsonl').read_text(), self.fake['ledger'])
                (self.directory / 'receipt.json').unlink()
                self.nothing_exported()

    def test_a_last_attempt_without_a_verdict(self):
        """The attempt's own bead tells a worker that skipped the gate from a gate that was lost."""
        first = [('B1', 'red', 1, 'red:pass'), ('B1', 'green', 1, 'green:pass'), ('B2', 'red', 1, 'red:compile')]
        self.tell([*first, ('B2', 'red', 2, None)])
        self.close('fail')
        infra = self.end('infra', '--reason', 'the gate died')

        def bead(status, outcome, root=self.ROOT_BEAD, **changed):
            self.write(attempts=[{'id': 'ff-a4', 'status': status, 'metadata': {
                'gc.outcome': outcome, 'gc.root_bead_id': root, 'gc.iteration': '2', 'factory.bead': 'B2', 'factory.stage': 'red', **changed}}])

        bead('closed', 'fail')
        self.refused('That is capped, and earns no other run', *infra, '--check-end')
        self.refused('it shows capped:', *self.end('blocked'))
        self.refused('That is capped, and earns no other run', *infra)
        self.assertIn('the worker set gc.outcome=fail', self.passes(*self.end('capped'))['reason'])
        self.assertIn('collect.3/last-attempt.json', self.receipt()['files'])
        for status, outcome in (('closed', 'pass'), ('closed', 'skipped'), ('open', None), ('in_progress', None)):
            with self.subTest(status=status, outcome=outcome):
                self.start_again()
                bead(status, outcome)
                self.refused('it shows infra:', *self.end('capped'))
                self.refused('it shows infra:', *self.end('blocked'))
                self.passes(*infra)
        for *told, changed in (('closed', None, {}), ('closed', 'odd', {}), ('closed', 'fail', 'ff-other', {}), ('odd', 'pass', {}),
                               # Another bead, stage or attempt than the ledger has.
                               ('closed', 'fail', {'gc.iteration': '1'}), ('closed', 'fail', {'gc.iteration': 2}),
                               ('closed', 'fail', {'factory.stage': 'green'}), ('closed', 'fail', {'factory.bead': 'B1'}),
                               ('closed', 'pass', {'gc.iteration': None})):
            with self.subTest(told=told, changed=changed):
                self.start_again()
                bead(*told, **changed)
                for args in (self.end('capped'), infra):
                    self.refused('do not agree on what became of it', *args)
        self.write(attempts=[])
        for args in (self.end('capped'), infra):
            self.refused('Gas City does not show ff-a4', *args)
        # The first attempt of two: the step was not out of attempts, whatever its worker did.
        self.tell([('B1', 'red', 1, None)])
        self.refused('no step failed every attempt it may have', *self.end('capped'))
        self.passes(*infra)
        # An earlier gate that was lost cost the step an attempt.
        self.start_again()
        self.tell([('B1', 'red', 1, 'gate:missing-verdict'), ('B1', 'red', 2, 'red:compile')])
        self.refused('it shows infra:', *self.end('capped'))
        self.passes(*infra)
        self.start_again()
        self.tell([('B1', 'red', 1, 'gate:missing-verdict'), ('B1', 'red', 2, 'red:pass'),
                   ('B1', 'green', 1, 'worker:self-failed'), ('B1', 'green', 2, 'green:compile')])
        self.passes(*self.end('capped'))  # That was another step.

    def test_blocked_and_capped_need_their_evidence(self):
        for end in ('blocked', 'capped'):
            with self.subTest(end=end):
                self.close('pass')
                self.refused('ended as pass after', *self.end(end))
                self.close('skipped')
                self.refused('ended as skipped after', *self.end(end))
                self.close('fail', status='open')
                self.refused('the workflow is not closed', *self.end(end))
                self.close('fail')
                self.tell_pass()
                self.refused('no step failed every attempt it may have', *self.end(end))
                self.tell([('B1', 'red', 1, 'red:compile')])
                self.refused('no step failed every attempt it may have', *self.end(end))
                self.tell([('B1', 'red', 1, 'red:compile'), ('B1', 'red', 2, 'red:pass')])
                self.refused('no step failed every attempt it may have', *self.end(end))
                self.tell([])
                self.refused('no step failed every attempt it may have', *self.end(end))
                self.write(ledger='damaged\n')
                self.refused('the ledger is not a sound one', *self.end(end))
                self.refused('no other end takes one', *self.end(end, '--reason', 'it looks blocked'))
        self.nothing_exported()

    def test_a_run_over_its_wall_limit_is_a_timeout(self):
        """However it ended. The other ends must be inside the limit."""
        capped = [('B1', 'red', 1, 'red:compile'), ('B1', 'red', 2, 'red:compile')]
        for outcome, end, attempts in (('pass', 'gates_passed', None), ('fail', 'capped', capped),
                                       ('skipped', None, [('B1', 'red', 1, 'red:pass'), ('B1', 'green', 1, None)]),
                                       ('skipped', None, [])):
            with self.subTest(outcome=outcome, attempts=attempts):
                self.start_again()
                self.tell_pass() if attempts is None else self.tell(attempts)
                self.close(outcome, seconds=3300)
                self.refused('after 3300 seconds, and may take 3300', *self.end('timeout'))
                self.close(outcome, seconds=3301, status='open')
                self.refused('the workflow is not closed', *self.end('timeout'))
                self.close(outcome, seconds=3301)
                for other in ('gates_passed', 'blocked', 'capped'):
                    self.refused('after 3301 seconds, and may take 3300', *self.end(other))
                self.assertEqual(self.passes(*self.end('timeout'))['reason'], 'ran for 3301 seconds, over the limit of 3300')
                receipt = self.receipt()
                self.assertEqual({key: receipt[key] for key in ('wall_seconds', 'wall_limit_seconds', 'outcome', 'ended_at')},
                                 {'wall_seconds': 3301, 'wall_limit_seconds': 3300, 'outcome': outcome,
                                  'ended_at': '2026-12-30T11:55:01Z'})
                self.assertNotIn('candidate', receipt)
                self.refused('so there is nothing to score: timeout', 'score', self.RUN)
                (self.directory / 'receipt.json').unlink()
                self.nothing_exported()
                if end:  # The last second still counts.
                    self.close(outcome, seconds=3300)
                    self.passes(*self.end(end))
                    self.write(ledger='')
                    (self.home / 'calls').unlink()
        self.close('odd', seconds=3301)
        self.refused('closed as odd after 3301 seconds', *self.end('timeout'))

    def test_infra_and_contaminated_rest_on_a_written_reason(self):
        for end in ('infra', 'contaminated'):
            with self.subTest(end=end):
                self.start_again()
                self.refused('need a written --reason', *self.end(end))
                self.refused('need a written --reason', *self.end(end, '--reason', ' '))
                answer = self.passes(*self.end(end, '--reason', 'the guard latched'))
                self.assertEqual((answer['reason'], self.receipt()['problems']), ('the guard latched', []))
                self.assertEqual((self.evidence() / 'ledger.jsonl').read_text(), self.fake['ledger'])
                self.assertEqual(self.passes(*self.end(end, '--reason', 'the guard latched')), answer)
                self.refused('was already collected', *self.end(end, '--reason', 'something else'))
                (self.directory / 'receipt.json').unlink()
                self.nothing_exported()

    def test_infra_keeps_what_is_left_and_says_what_is_missing(self):
        self.write(ledger='damaged\n')
        (self.directory / 'launch.txt').unlink()
        self.passes(*self.end('infra', '--reason', 'disk full'))
        receipt = self.receipt()
        self.assertEqual(len(receipt['problems']), 2)
        self.assertIn('launch.txt must hold what', receipt['problems'][0])
        self.assertIn('not a sound one', receipt['problems'][1])
        self.assertIn('collect.1/ledger.jsonl', receipt['files'])
        self.assertEqual((receipt['started_at'], receipt['wall_seconds']), (None, None))
        self.start_again()
        self.write(containers=[])
        self.passes(*self.end('infra', '--reason', 'the container is gone'))
        self.assertIn('0 city containers', self.receipt()['problems'][1])
        self.start_again()
        self.write(containers=['c' * 64])
        self.save_launch(self.approval['launch'])
        self.fake['workflows'][0]['closed_at'] = 'yesterday'
        self.write()
        self.passes(*self.end('infra', '--reason', 'the clock is wrong'))
        self.assertIn("not a UTC time: 'yesterday'", self.receipt()['problems'][0])
        self.assertEqual((self.receipt()['started_at'], self.receipt()['ended_at']), (None, None))
        self.start_again()
        self.write(show=[7])
        self.passes(*self.end('infra', '--reason', 'Gas City answers nonsense'))
        self.assertIn('TypeError', self.receipt()['problems'][0])
        self.start_again()
        # A run that still works.
        self.write(show=None)
        self.close(None, status='open')
        self.fake['workflows'][0]['closed_at'] = None
        self.tell([('B1', 'red', 1, None)])
        self.passes(*self.end('infra', '--reason', 'guard latched'))
        self.assertEqual((self.receipt()['ended_at'], self.receipt()['problems']), (None, []))


class Score(Case):
    SCORE = ('score', Case.RUN)

    def collected(self, *more, task=None):
        self.launched(*more, task=task)
        self.tell_pass()
        self.passes('collect', self.RUN, '--end', 'gates_passed')
        self.candidate = self.receipt()['candidate']

    def private_package(self):
        package = Approve.package(self, 'D1', 'T1')
        self.passes('approve', package)
        self.task = json.loads((self.state / 'tasks/T1/approval.json').read_text())
        self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest()})
        return package

    edit = staticmethod(Approve.edit)

    def due(self, slot=1, run=Case.RUN, candidate=None, rows=(), **changes):
        """What `experiment.py analyze` says when it asks for this slot's verdict."""
        candidate = candidate or self.candidate
        row = {'number': slot, 'run_id': run, 'candidate_sha': candidate}
        self.write(next={'event': 'oracle', 'slot': slot, 'candidate_sha': candidate, **changes},
                   paired_outcomes=[{'unit': 'D1', 'class': 'bugfix', 'kind': 'scored', 'A': [row, *rows]}])

    def interrupted_score(self):
        # Exercise the unit-bound measurement with a local, unsealed fake answer.
        self.launched()
        units = [{'id': 'D2'}]
        approval = {**self.approval, 'units': units, 'units_sha256': program.freeze.contract.units_sha256(units)}
        (self.directory / 'approval.json').write_text(json.dumps(approval))
        self.tell_pass()
        self.passes('collect', self.RUN, '--end', 'gates_passed')
        self.package = self.work / 'dev/D2'
        shutil.copytree(DEV / 'D2', self.package)
        self.enterContext(patch.object(program.bench, 'DEV', self.package.parent))
        self.write(oracle='fail')
        with patch.object(program.Oracle, 'verdict', side_effect=SystemExit(86)), self.assertRaises(SystemExit):
            self.call(*self.SCORE)
        self.start = self.directory / 'score/1.inputs.json'
        self.before = self.start.read_bytes()
        self.write(oracle='pass')

    def assert_invalidated(self):
        self.assertEqual(json.loads(self.start.read_bytes()), {'invalid': True})
        self.refused('inputs', *self.SCORE)
        self.assertEqual(self.called('oracle'), 1)
        self.assertEqual(self.passes(*self.SCORE, '--reconcile', 'confirmed drift')['oracle'], 'pass')
        self.assertEqual(self.called('oracle'), 2)

    def swapped_task(self, directory, name, reason='inputs', *, missing=False):
        original = directory.rename(self.work / 'original')
        shutil.copytree(original, directory)
        path = directory / name
        if missing:
            path.unlink()
        else:
            path.write_bytes(path.read_bytes() + b' ')
        self.refused(reason, *self.SCORE)
        directory.rename(self.work / 'substitute')
        original.rename(directory)  # Even the original file identities and timestamps are back.
        self.assert_invalidated()

    def test_raw_answer_rejects_swapped_suite_even_after_rename_back(self):
        self.interrupted_score()
        self.swapped_task(self.package, 'suite.json', 'suite')

    def test_raw_answer_rejects_swapped_approved_task(self):
        self.interrupted_score()
        self.swapped_task(self.state / 'tasks/D2', 'spec.md', 'a kept file changed')

    def test_raw_answer_rejects_changed_checkout_task(self):
        self.interrupted_score()
        path = self.package / 'plan.json'
        original = path.read_bytes()
        path.write_bytes(original + b' ')
        self.refused('inputs', *self.SCORE)
        path.write_bytes(original)
        self.assert_invalidated()

    def test_raw_answer_rejects_missing_file_in_readable_directory(self):
        self.interrupted_score()
        self.swapped_task(self.package, 'suite.json', missing=True)

    def test_raw_answer_rejects_invalid_task_json(self):
        self.interrupted_score()
        path = self.package / 'task.json'
        original = path.read_bytes()
        path.write_text('{')
        self.refused('inputs', *self.SCORE)
        path.write_bytes(original)
        self.assert_invalidated()

    def test_raw_answer_rejects_changed_task_suite_digest(self):
        self.interrupted_score()
        path = self.package / 'task.json'
        original = path.read_bytes()
        path.write_text(json.dumps({**json.loads(original), 'suite_sha256': '0' * 64}))
        self.refused('inputs', *self.SCORE)
        path.write_bytes(original)
        self.assert_invalidated()

    def test_raw_answer_rejects_missing_git_entry_after_successful_listing(self):
        self.interrupted_score()
        with patch.object(program.freeze, 'command', return_value=(0, b'')):
            self.refused('inputs', *self.SCORE)
        self.assert_invalidated()

    def test_raw_answer_rejects_non_file_suite(self):
        self.interrupted_score()
        original = self.package.rename(self.work / 'original')
        (self.package / 'suite.json').mkdir(parents=True)
        self.refused('suite', *self.SCORE)
        self.package.rename(self.work / 'substitute')
        original.rename(self.package)
        self.assert_invalidated()

    def test_raw_answer_rejects_changed_units(self):
        self.interrupted_score()
        run = program.Run(self.state, self.RUN)
        run.approval['units_sha256'] = '0' * 64
        with patch.object(program, 'Run', return_value=run):
            self.refused('inputs', *self.SCORE)
        self.assert_invalidated()

    def test_raw_answer_rejects_changed_fingerprint(self):
        self.interrupted_score()
        with patch.object(program.freeze.contract, 'analyzer_sha256', return_value='0' * 64):
            self.refused('inputs', *self.SCORE)
        self.assert_invalidated()

    def test_raw_answer_rejects_change_during_measurement(self):
        self.interrupted_score()
        stamp = json.loads(self.before)['stamp']
        with patch.object(program.freeze, 'input_stamp', side_effect=[stamp, 'changed']):
            self.refused('inputs', *self.SCORE)
        self.assert_invalidated()

    def assert_recoverable(self):
        self.assertEqual(self.start.read_bytes(), self.before)
        self.assertEqual(self.passes(*self.SCORE, status=1)['oracle'], 'fail')
        self.assertEqual(self.called('oracle'), 1)

    def test_measurement_error_missing_directory_preserves_raw_answer(self):
        self.interrupted_score()
        original = self.package.rename(self.work / 'original')
        self.refused('No such file', *self.SCORE)
        original.rename(self.package)
        self.assert_recoverable()

    def test_measurement_error_file_still_listed_preserves_raw_answer(self):
        self.interrupted_score()
        with patch.object(program.freeze, 'input_stamp', side_effect=FileNotFoundError(
                2, 'file unavailable', str(self.package / 'suite.json'))):
            self.refused('file unavailable', *self.SCORE)
        self.assert_recoverable()

    def test_measurement_error_in_git_preserves_raw_answer(self):
        self.interrupted_score()
        with patch.object(program.freeze, 'command', side_effect=program.freeze.Refuse('git ls-files failed')):
            self.refused('git ls-files failed', *self.SCORE, '--reconcile', 'check again')
        self.assert_recoverable()

    def test_measurement_error_in_io_preserves_raw_answer(self):
        self.interrupted_score()
        with patch.object(program.freeze, 'input_stamp', side_effect=OSError('disk error')):
            self.refused('disk error', *self.SCORE, '--reconcile', 'check again')
        self.assert_recoverable()

    def test_measurement_error_in_permissions_preserves_raw_answer(self):
        self.interrupted_score()
        real = program.file_sha256

        def denied(path):
            if path.name == 'suite.json':
                raise PermissionError('cannot read suite')
            return real(path)

        with patch.object(program, 'file_sha256', denied):
            self.refused('cannot read suite', *self.SCORE)
        self.assert_recoverable()

    def test_measurement_error_missing_in_unreadable_directory_preserves_raw_answer(self):
        self.interrupted_score()
        original = self.package.rename(self.work / 'original')
        self.package.mkdir()
        real = os.listdir

        def denied(path):
            if Path(path) == self.package:
                raise PermissionError('cannot list directory')
            return real(path)

        with patch.object(os, 'listdir', denied):
            self.refused('cannot list directory', *self.SCORE)
        self.package.rmdir()
        original.rename(self.package)
        self.assert_recoverable()

    def test_cached_verdict_keeps_its_inputs_even_after_a_kill(self):
        self.collected()
        actual = program.Run(self.state, self.RUN).inputs()
        self.write(oracle='fail')
        real = program.save

        def cut(path, *args, **kwargs):
            if path.name == '1.json':
                raise SystemExit(143)
            real(path, *args, **kwargs)

        with patch.object(program, 'save', cut), self.assertRaises(SystemExit):
            self.call(*self.SCORE)
        other = {**actual, 'inputs_sha256': '1' * 64}
        def interrupt_after_invalidation(path, *args, **kwargs):
            real(path, *args, **kwargs)
            if path.name == '1.inputs.json':
                raise SystemExit(143)

        with patch.object(program.Run, 'inputs', return_value=other), \
                patch.object(program, 'save', interrupt_after_invalidation), self.assertRaises(SystemExit):
            self.call(*self.SCORE)
        self.refused('inputs', *self.SCORE)
        self.assertEqual(self.called('oracle'), 1)
        self.write(oracle='pass')
        with patch.object(program.Oracle, 'ask', side_effect=SystemExit(143)), self.assertRaises(SystemExit):
            self.call(*self.SCORE, '--reconcile', 'confirmed drift')
        self.assertEqual(self.passes(*self.SCORE)['oracle'], 'pass')
        self.assertEqual(self.called('oracle'), 2)

    def test_score_never_relabels_cached_or_legacy_answers(self):
        self.collected()
        first = self.passes(*self.SCORE)
        self.assertRegex(first['inputs_sha256'], '^[0-9a-f]{64}$')
        with patch.object(program.Run, 'inputs', side_effect=AssertionError('rehashing a cached score')):
            self.assertEqual(first, self.passes(*self.SCORE))
        path = self.directory / 'score/1.json'
        old = json.loads(path.read_bytes())
        self.assertEqual(old.pop('inputs_sha256'), first['inputs_sha256'])
        path.write_text(json.dumps(old))
        self.refused(program.REASONS['cached_invalid'], *self.SCORE)
        receipt = self.receipt()
        receipt.pop('inputs_sha256')
        (self.directory / 'receipt.json').write_text(json.dumps(receipt))
        self.refused(program.REASONS['inputs'], 'collect', self.RUN, '--end', 'gates_passed')
        self.assertEqual(self.called('oracle'), 1)

    def test_cached_score_still_checks_the_approved_task_files(self):
        self.collected()
        self.passes(*self.SCORE)
        (self.state / 'tasks/D2/plan.json').write_bytes(b'changed')
        self.refused('a kept file changed', *self.SCORE, '--cached')
        self.refused('a kept file changed', *self.SCORE)

    def test_cached_is_read_only_and_only_answers_for_the_latest_try(self):
        self.collected('--experiment', 'E9-test')
        cached = (*self.SCORE, '--cached')

        def check(*more, refuses=None, expected=None):
            def snapshot():
                return {p.relative_to(self.state): p.stat().st_mtime_ns for p in self.state.rglob('*')}

            before, calls = snapshot(), self.called('oracle')
            code, out, err = self.call(*cached, *more)
            self.assertEqual((snapshot(), self.called('oracle')), (before, calls))
            self.assertNotRegex(out + err, r'\b(pass|fail)\b')
            if refuses:
                self.assertEqual((code, out), (3, ''))
                self.assertIn(refuses, err)
            else:
                self.assertEqual((json.loads(out), err), (expected, ''))

        check(refuses='no completed try')
        check('--reconcile', 'try again', refuses='--cached')
        check('--ledger', 'ledger.json', refuses='--cached')
        self.write(oracle='infra')
        first = self.passes(*self.SCORE, status=3)
        check(expected=first)
        self.write(oracle='silent', oracle_exit=3)
        with patch.object(program.Oracle, 'ask', side_effect=SystemExit(143)), self.assertRaises(SystemExit):
            self.call(*self.SCORE, '--reconcile', 'retry')
        check(refuses='reconciled')
        self.refused('no whole verdict', *self.SCORE)
        check(refuses='unfinished')
        self.write(oracle='fail', oracle_exit=None)
        last = self.passes(*self.SCORE, '--reconcile', 'retry')
        self.assertEqual(last['oracle'], 'ran')
        check(expected=last)
        real = Path.read_bytes

        def unreadable(path):
            if path.name == '3.json':
                raise OSError('disk error')
            return real(path)

        with patch.object(Path, 'read_bytes', unreadable):
            check(refuses='unreadable')

    def test_suite_must_still_match_at_the_end_of_a_try(self):
        package = self.private_package()
        self.collected('--experiment', 'E9-test', task=package)
        suite = package / 'suite.json'
        original = suite.read_bytes()
        run_tool = program.run_tool

        def changed(*args, **kwargs):
            status = run_tool(*args, **kwargs)
            suite.write_bytes(original + b' ')
            return status

        with patch.object(program, 'run_tool', changed):
            self.refused('suite', *self.SCORE)
        suite.write_bytes(original)
        self.refused('inputs', *self.SCORE)
        self.assertEqual(self.called('oracle'), 1)

    def test_a_dev_trial_shows_everything(self):
        self.collected()
        for result, status in (('fail', 1), ('pass', 0)):
            self.write(oracle=result)
            answer = self.passes(*self.SCORE, status=status)
            self.assertEqual((answer['oracle'], answer['verdict']['reason']), (result, f'why {result}'))
            # The answer stands. A second run could replace a fail with a pass.
            self.write(oracle={'fail': 'pass', 'pass': 'fail'}[result])
            self.assertEqual(self.passes(*self.SCORE, status=status), answer)
            self.refused('there is nothing to --reconcile', *self.SCORE, '--reconcile', 'x')
            shutil.rmtree(self.directory / 'score')
        self.assertEqual({call[1] for call in self.calls() if call[0] == 'oracle'}, {'test-context'})
        self.refused('there is nothing to --reconcile', *self.SCORE, '--reconcile', 'x')
        self.refused('is not part of an experiment', *self.SCORE, '--ledger', 'x')

    def test_only_a_collected_candidate_is_scored(self):
        self.launched()
        self.refused('was not collected as gates_passed', *self.SCORE)
        self.passes('collect', self.RUN, '--end', 'infra', '--reason', 'docker')
        self.refused('so there is nothing to score: infra', *self.SCORE)
        self.assertEqual(self.called('oracle'), 0)

    def test_a_bundle_that_changed_is_not_scored(self):
        self.collected()
        (self.evidence() / 'candidate.bundle').write_bytes(b'other')
        self.refused('a kept file changed, or cannot be read: collect.1/candidate.bundle', *self.SCORE)
        self.assertEqual(self.called('oracle'), 0)

    def test_the_suite_may_move_but_not_change(self):
        package = self.private_package()
        self.collected('--experiment', 'E9-test', task=package)
        moved = self.work / 'elsewhere' / 'T1'
        moved.parent.mkdir()
        package.rename(moved)
        self.refused('Approve the task again from where it is', *self.SCORE)
        self.passes('approve', moved)
        suite = (moved / 'suite.json').read_bytes()
        (moved / 'suite.json').write_bytes(suite + b' ')
        self.refused('Approve the task again from where it is', *self.SCORE)
        (moved / 'suite.json').write_bytes(suite)
        self.assertEqual(self.passes(*self.SCORE)['oracle'], 'ran')

    def test_an_experiment_shows_only_that_the_oracle_ran(self):
        for package in (None, self.private_package()):
            for result in ('pass', 'fail'):
                with self.subTest(package=package, result=result):
                    shutil.rmtree(self.state / 'runs')
                    shutil.rmtree(self.state / 'sealed')
                    task = json.loads((self.state / f'tasks/{"T1" if package else "D2"}/approval.json').read_text())
                    self.write(oracle=result, launched=[], workflows=[], next=None,
                               manifest={'sha256': 'b' * 64, 'value': self.manifest(task=task)})
                    self.collected('--experiment', 'E9-test', task=package)
                    code, out, err = self.call(*self.SCORE)
                    self.assertEqual((code, json.loads(out), err), (0, {'run': self.RUN, 'oracle': 'ran', 'inputs_sha256': self.receipt()['inputs_sha256']}, ''))
                    self.assertEqual({path.name for path in self.directory.iterdir()},
                                     {'approval.json', 'launch.txt', 'receipt.json', 'collect.1'})
                    # Not before the round ends, whatever ledger is given.
                    unseal = (*self.SCORE, '--ledger', 'ledger.json')
                    self.refused('Docker or another program failed', *unseal)
                    other = '9' * 40
                    for due in ({'event': 'run'}, {'event': 'quota'}, {'candidate': other}, {'candidate_sha': other},
                                # Another run that ended in the same commit is due, and this one is not.
                                {'run': 'run-Other'}, {'slot': 2, 'run': 'run-Other', 'rows': [
                                    {'number': 1, 'run_id': self.RUN, 'candidate_sha': self.candidate}]},
                                {'rows': [{'number': 1, 'run_id': 'run-Other', 'candidate_sha': self.candidate}]}):
                        with self.subTest(due=due):
                            self.due(**due)
                            err = self.refused('the verdict stays sealed', *unseal)
                            self.assertNotIn(result, err)
                    self.write(next={}, paired_outcomes=[])
                    self.refused('the verdict stays sealed', *unseal)
                    self.due(slot=2, rows=[{'number': 1, 'run_id': 'run-Other', 'candidate_sha': self.candidate}])
                    answer = self.passes(*unseal, status={'pass': 0, 'fail': 1}[result])
                    self.assertEqual(answer['oracle'], result)
                    self.assertEqual(answer.keys(), {'run', 'oracle', 'receipt', 'receipt_sha256', 'inputs_sha256'})
                    self.assertIn(result, Path(answer['receipt']).read_text())

    def test_an_infrastructure_failure_is_reported_at_once_and_can_be_repeated(self):
        """Without a reason that tells how far the oracle came: it tries the base only after the candidate passed."""
        for package in (None, self.private_package()):
            with self.subTest(package=package):
                shutil.rmtree(self.state / 'runs')
                shutil.rmtree(self.state / 'sealed')
                task = json.loads((self.state / f'tasks/{"T1" if package else "D2"}/approval.json').read_text())
                self.write(launched=[], workflows=[], manifest={'sha256': 'b' * 64, 'value': self.manifest(task=task)})
                self.collected('--experiment', 'E9-test', task=package)
                self.write(oracle='infra', oracle_verdict={'reason': 'base_inconclusive', 'base_tree': '1' * 40})
                asked = self.called('oracle')
                for number, more in ((1, ()), (1, ()), (2, ('--reconcile', 'the disk was full')), (2, ())):
                    answer = self.passes(*self.SCORE, *more, status=3)
                    self.assertEqual((answer.keys(), answer['oracle'], Path(answer['receipt']).name),
                                     ({'run', 'oracle', 'receipt', 'receipt_sha256', 'inputs_sha256'}, 'infra', f'{number}.json'))
                    self.assertEqual(self.called('oracle'), asked + number)
                    kept = Path(answer['receipt']).read_bytes()
                    self.assertEqual(SHA(kept).hexdigest(), answer['receipt_sha256'])
                    self.assertEqual({**json.loads(kept), 'at': 0}, {'schema': 1, 'result': 'infra', 'reason': None, 'at': 0, 'inputs_sha256': answer['inputs_sha256']})
                self.write(oracle='pass', oracle_verdict={})
                self.assertEqual(self.passes(*self.SCORE, '--reconcile', 'x'), {'run': self.RUN, 'oracle': 'ran', 'inputs_sha256': self.receipt()['inputs_sha256']})
                self.assertEqual(self.passes('collect', self.RUN, '--end', 'gates_passed')['end'], 'gates_passed')

    def test_a_dev_infrastructure_failure_says_why(self):
        self.collected()
        self.write(oracle='infra')
        self.assertEqual(self.passes(*self.SCORE, status=3)['verdict']['reason'], 'why infra')

    def test_an_unclear_answer_is_not_asked_again(self):
        """It may have been a fail. Only the operator can say that there was no answer."""
        self.collected('--experiment', 'E9-test')
        silent = [{'oracle': 'silent', 'oracle_exit': status} for status in (0, 1, 2, 3, 143)]
        for change in ({'oracle_verdict': {'result': 'pass'}}, {'oracle_verdict': {'candidate': '9' * 40}},
                       {'oracle_verdict': {'base': '9' * 40}}, {'oracle_verdict': {'suite_sha256': '9' * 64}},
                       {'oracle_exit': 0}, {'oracle_exit': 3}, {'oracle': 'infra', 'oracle_exit': 1}, *silent):
            with self.subTest(change=change):
                shutil.rmtree(self.state / 'sealed')
                self.write(**{'oracle': 'fail', 'oracle_verdict': {}, 'oracle_exit': None, **change})
                for _ in range(2):
                    self.assertNotIn('fail', self.refused('the oracle gave no whole verdict', *self.SCORE))
                self.write(oracle='pass', oracle_verdict={}, oracle_exit=None)
                self.refused('is not asked again', *self.SCORE)
                asked = self.called('oracle')
                self.assertEqual(self.passes(*self.SCORE, '--reconcile', 'the disk was full')['oracle'], 'ran')
                self.assertEqual(self.called('oracle'), asked + 1)
                note = json.loads((self.state / 'sealed' / self.RUN / '1.reconciled.json').read_text())
                self.assertEqual(note['reason'], 'the disk was full')
                self.refused('there is nothing to --reconcile', *self.SCORE, '--reconcile', 'again')

    def test_an_oracle_that_never_started_is_asked_again(self):
        self.collected()
        with patch.object(program.sys, 'executable', '/nonexistent/python'):
            self.refused('/nonexistent/python did not start', *self.SCORE)
        self.assertEqual([p.name for p in (self.directory / 'score').iterdir()], ['1.inputs.json'])
        self.assertEqual(self.passes(*self.SCORE)['oracle'], 'pass')
        # The operator's word is on record, and the command was cut off before it asked again.
        shutil.rmtree(self.directory / 'score')
        self.write(oracle='silent', oracle_exit=3)
        self.refused('the oracle gave no whole verdict', *self.SCORE)
        self.write(oracle='pass', oracle_exit=None)
        with patch.object(program.Oracle, 'ask', side_effect=SystemExit(143)), self.assertRaises(SystemExit):
            self.call(*self.SCORE, '--reconcile', 'the disk was full')
        self.assertEqual(self.passes(*self.SCORE)['oracle'], 'pass')

    def test_a_verdict_survives_a_command_that_was_killed_after_it(self):
        self.collected()
        self.write(oracle='fail', kill_driver=True)
        with self.run_apart(*self.SCORE) as process:
            self.assertEqual(process.wait(timeout=30), -signal.SIGKILL)
        self.finished(self.directory / 'score/1.out')
        self.assertFalse((self.directory / 'score/1.json').exists())
        self.write(oracle='pass', kill_driver=False)
        measured = self.directory / 'score/1.inputs.json'
        before = measured.read_bytes()
        measured.unlink()
        self.refused(program.REASONS['inputs'], *self.SCORE)
        measured.write_bytes(before)
        self.assertEqual(self.passes(*self.SCORE, status=1)['oracle'], 'fail')
        self.assertEqual(self.called('oracle'), 1)
        # The same for a stop between the answer and its record.
        for name in ('1.exit', '1.json'):
            shutil.rmtree(self.directory / 'score')
            self.write(oracle='fail')
            real = program.save

            def save(path, data, **options):
                if path.name == name:
                    raise SystemExit(143)
                real(path, data, **options)

            with patch.object(program, 'save', save), self.assertRaises(SystemExit):
                self.call(*self.SCORE)
            self.write(oracle='pass')
            self.assertEqual(self.passes(*self.SCORE, status=1)['oracle'], 'fail')

    def test_an_oracle_that_was_cut_off_must_be_reconciled(self):
        self.collected()
        self.write(oracle='hang')
        with self.run_apart(*self.SCORE) as process:
            self.wait_for('hanging')
            process.kill()
        self.write(oracle='pass')
        for more in ((), ('--reconcile', 'the host died')):
            self.refused('the oracle of an earlier command is still running', *self.SCORE, *more)
        os.kill(int((self.home / 'hanging').read_text()), signal.SIGKILL)
        self.finished(self.directory / 'score/1.out')
        self.refused('gave no whole verdict', *self.SCORE)
        self.assertEqual(self.called('oracle'), 1)
        # The oracle answers a stop signal, even if this command is gone by then.
        with (self.directory / 'score/1.out').open('w') as out:
            out.write('{"schema": 1, "result": "infra", "reason": "interrupted"}\n')
        self.assertEqual(self.passes(*self.SCORE, status=3)['oracle'], 'infra')
        self.assertEqual(self.passes(*self.SCORE, '--reconcile', 'it was stopped')['oracle'], 'pass')
        # A new unclear try is not covered by the note on the last one.
        shutil.rmtree(self.directory / 'score')
        self.write(oracle='silent', oracle_exit=1)
        self.refused('why there was no answer: try 1', *self.SCORE)
        self.refused('why there was no answer: try 2', *self.SCORE, '--reconcile', 'the host slept')

    def test_a_crash_is_never_a_failed_candidate(self):
        self.collected()
        with patch.object(program.Oracle, 'ask', side_effect=IndexError('x')):
            self.refused("unexpected error: IndexError('x')", *self.SCORE)


@unittest.skipUnless(os.environ.get('BENCHMARK_RUN_DOCKER') == '1', 'set BENCHMARK_RUN_DOCKER=1')
class DockerRun(Case):
    """The real volumes, stop, snapshot, export, lineage and oracle, on D1's reference solution."""

    def docker(self, *args, **options):
        return subprocess.run([self.real, *args], check=True, capture_output=True, text=True, **options).stdout.strip()

    def test_the_reference_solution_of_d1(self):
        self.real = shutil.which('docker', path=os.environ['PATH'].partition(':')[2])
        project, context = f's6-test-{uuid4().hex[:10]}', self.docker('context', 'show')
        image = self.docker('image', 'inspect', '--format', '{{.Id}}', program.bench.IMAGE)
        docker = self.home / 'bin' / 'docker'
        # The fake answers for the programs inside the container. All else goes to the real Docker.
        docker.write_text(docker.read_text().replace("'test-context'", repr(context)))
        self.enterContext(patch.dict(os.environ, {'REAL_DOCKER': self.real}))
        for name, value in (('SNAPSHOT', 'infra/operator/volume-snapshot.sh'), ('EXPORT', 'infra/oracle/export_candidate.py'),
                            ('LINEAGE', 'infra/lineage/catalog.py'), ('ORACLE', 'infra/oracle/bench.py')):
            self.enterContext(patch.object(program, name, ROOT / value))

        self.task = json.loads((self.state / 'tasks/D1/approval.json').read_text())
        self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest()})
        repo = self.work / 'pilot'
        env = {**program.admit.COMMIT_ENV, 'HOME': str(self.work)}

        def git(*args):
            return subprocess.run(['git', '-C', str(repo), *args], env=env, check=True, capture_output=True, text=True).stdout.strip()

        subprocess.run(['git', 'clone', '--quiet', '--branch', 'seed', str(self.state / 'tasks/D1/seed.bundle'), str(repo)],
                       env=env, check=True, capture_output=True)
        test = repo / json.loads((DEV / 'D1/plan.json').read_text())['beads'][0]['test_files'][0]
        shutil.copyfile(ROOT / 'infra/tests/stockroom' / f'{test.name}.fixture', test)
        git('add', '--all')
        git('commit', '--quiet', '-m', 'red')
        red = git('rev-parse', 'HEAD')
        git('apply', str(DEV / 'D1/reference.patch'))
        git('add', '--all')
        git('commit', '--quiet', '-m', 'green')
        green = git('rev-parse', 'HEAD')

        volumes = [f'{project}_{role}' for role in ('city-data', 'city-home')]
        labels = [f'com.docker.compose.{name}' for name in (f'project={project}', 'service=city', 'oneoff=False')]
        self.addCleanup(lambda: self.docker('volume', 'rm', '-f', *volumes))
        self.addCleanup(lambda: self.docker('rm', '-f', f'{project}-city-1'))
        for volume in volumes:
            self.docker('volume', 'create', '--label', labels[0], volume)
        self.docker('create', '--name', f'{project}-city-1', '--network', 'none',
                    *(word for label in labels for word in ('--label', label)),
                    '-v', f'{volumes[0]}:/factory', '-v', f'{volumes[1]}:/home/factory', '--entrypoint', 'sleep', image, '3600')
        self.docker('cp', f'{repo}/.', f'{project}-city-1:/factory/pilot')
        self.docker('start', f'{project}-city-1')
        self.docker('exec', f'{project}-city-1', 'mkdir', '/factory/pilot-runs')

        bind = ['approve', DEV / 'D1', '--context', context, '--project', project, '--run', self.RUN, '--wall-limit', '3300']
        self.approval = self.passes(*bind)
        self.directory = Path(self.approval['directory'])
        self.save_launch(self.approval['launch'])
        self.close('pass')
        self.tell_pass()
        ledger, chain = self.fake['ledger'], self.fake['chain']
        records = [json.loads(line) for line in ledger.splitlines()]
        real = dict(zip([entry['commit'] for entry in chain['commits']], (red, green)))
        for record in records:
            record.update({key: real[record[key]] for key in ('commit', 'parent') if record.get(key) in real})
        identity = {key: self.approval['launch'][key] for key in ('run', 'profile', 'config_sha256', 'plan_sha256')}
        for entry in chain['commits']:
            entry['commit'] = real[entry['commit']]
        report = self.fake['report']
        for told, commit in real.items():
            report = report.replace(told, commit)
        self.write(ledger=with_digests(records, identity), chain=chain, report=report)

        # What `pilot-run launch` does, while this command has the lock and once it is gone.
        launch = [self.real, 'exec', f'{project}-city-1', 'flock', '-n', '/factory/pilot-runs/launch.lock']
        factory = program.Factory(project, context)
        with factory.launch_lock():
            self.assertEqual(subprocess.run([*launch, 'true']).returncode, 1)
        self.assertEqual(subprocess.run([*launch, 'true']).returncode, 0)
        with subprocess.Popen([*launch, 'sh', '-c', 'echo held; exec sleep 600'], stdout=subprocess.PIPE) as other:
            self.assertEqual(other.stdout.readline(), b'held\n')
            self.refused('a launch is in progress', 'collect', self.RUN, '--end', 'gates_passed')
            self.docker('restart', '-t', '0', f'{project}-city-1')
        # The operator's `docker restart` settles a stop, and a container that only runs does not.
        marker, since = self.state / 'stopped' / f'{project}.json', program.running_since(context, factory.container)
        for started, settled in ((since, False), (since[:-1] + '/', True)):  # '/' sorts before every digit.
            marker.write_text(json.dumps({'project': project, 'context': context, 'container': factory.container,
                                          'run': self.RUN, 'shown': True, 'running_since': started}))
            self.call('approve', DEV / 'D1')
            self.assertEqual(marker.exists(), not settled)

        self.passes('collect', self.RUN, '--end', 'gates_passed')
        self.assertEqual(self.receipt()['candidate'], green)
        self.assertEqual(self.docker('inspect', '--format', '{{.State.Running}}', f'{project}-city-1'), 'true')
        self.assertGreater(program.running_since(context, factory.container), since)
        self.assertEqual(list(marker.parent.iterdir()), [], 'Docker itself showed the restart')
        # What the real lineage says is what the fake one says above.
        said = json.loads((self.evidence() / 'lineage.out').read_text())
        self.assertEqual({key: said[key] for key in ('reason', 'base', 'candidate', 'plan_sha256', 'bundle_sha256', 'beads', 'judged')},
                         {'reason': 'pass', 'base': self.task['base'], 'candidate': green, 'plan_sha256': self.task['plan_sha256'],
                          'bundle_sha256': self.receipt()['bundle_sha256'], 'beads': 1, 'judged': 2})
        self.assertEqual([(entry['stage'], entry['check'], entry.get('commands')) for entry in said['commits']],
                         [('red', 'red:pass', None), ('green', 'green:pass', program.COMMANDS)])
        verdict = self.passes('score', self.RUN)['verdict']
        self.assertEqual((verdict['result'], verdict['passed'], verdict['total']), ('pass', 16, 16))


if __name__ == '__main__':
    unittest.main()
