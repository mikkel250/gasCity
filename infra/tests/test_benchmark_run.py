#!/usr/bin/env python3
"""Tests of infra/operator/benchmark-run.

`approve` runs for real against the dev tasks, so it needs Git, Go and infra/planner/requirements.txt. For `collect`
and `score` a fake `docker` on PATH plays the factory, and fake programs stand in for the snapshot, the exporter,
lineage, the oracle and the experiment ledger. The fake lineage has the `--spec` and `commands` that unit S5 of
docs/plans/frontier/stockroom-dispatch.md promises. Nothing here reaches a factory.

    python3 -B -m unittest infra/tests/test_benchmark_run.py

BENCHMARK_RUN_DOCKER=1 adds one run with a disposable Compose project, in which the volumes, the stop, the snapshot,
the export and the oracle are real, on D1's reference solution.
"""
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
import json, os, sys
from pathlib import Path
home = Path(os.environ['FAKE'])
state = json.loads((home / 'state.json').read_text())
args = sys.argv[1:]
real = os.environ.get('REAL_DOCKER')
if real and args[0] != '--context':  # The oracle's own calls.
    os.execv(real, [real, *args])
assert args[:2] == ['--context', 'test-context'], args
args = args[2:]
with (home / 'calls').open('a') as calls:
    calls.write(json.dumps(args) + '\n')

def change(**fields):
    (home / 'state.json').write_text(json.dumps({**state, **fields}))

if args[0] in state['broken']:
    sys.exit(f'{args[0]} is broken')
if real and args[0] != 'exec':
    os.execv(real, [real, *args])
if args[0] == 'ps':
    assert 'label=com.docker.compose.project=bench-1' in args and 'label=com.docker.compose.service=city' in args
    print('\n'.join(state['containers']))
elif args[:2] == ['volume', 'inspect']:
    print(json.dumps({'Name': args[-1], 'CreatedAt': state['volume_created']}))
elif args[:2] == ['inspect', '--format']:
    print({'{{json .State.Running}}': json.dumps(state['running']), '{{.Image}}': 'sha256:' + 'e' * 64}[args[2]])
elif args[0] in ('stop', 'start'):
    change(running=args[0] == 'start')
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
        print(state['main'])
    elif inner[:3] == ['gc', 'bd', 'list']:
        print(json.dumps(state['workflows']))
    elif inner[:3] == ['gc', 'bd', 'show']:
        print(json.dumps(state['show'] or [row for row in state['workflows'] if row['id'] == inner[3]]))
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
import hashlib, json, sys, time
from pathlib import Path
value = dict(zip(sys.argv[1::2], sys.argv[2::2]))
assert value.keys() == {'--context', '--project', '--archive-image', '--backup-dir'}, value
assert not state['running'], 'the snapshot needs a stopped factory'
target = Path(value['--backup-dir'])
target.mkdir()
if state['snapshot'] == 'hang':
    (home / 'hanging').touch()
    time.sleep(60)
if state['snapshot'] == 'fail':
    sys.exit('volume-snapshot: no space')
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
import argparse, hashlib, json, sys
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
if state['lineage'] == 'fail':
    print(json.dumps({'reason': 'green_failed'}))
    sys.exit(1)
commits = [dict(entry) for entry in state['chain']['commits']]
for entry in commits:
    if entry['stage'] == 'green':
        entry['commands'] = {'set': 'stockroom-v1', 'compared': 44, 'complete': True, **state['commands']}
print(json.dumps({'reason': 'pass', 'base': plan['base_commit'], 'candidate': args.candidate,
                  'bundle_sha256': args.bundle_sha256, 'plan_sha256': args.plan_sha256, 'beads': len(plan['beads']),
                  'judged': len(commits), 'commits': commits, **state['lineage_verdict']}))
'''
ORACLE = r'''
import argparse, json, sys
parser = argparse.ArgumentParser()
parser.add_argument('command', choices=['score'])
parser.add_argument('--reveal')
parser.add_argument('--suite-sha256', required=True)
for name in ('bundle', 'suite', 'base', 'candidate'):
    parser.add_argument(name)
args = parser.parse_args()
result = state['oracle']
print('left container SECRET alone', file=sys.stderr)
print(json.dumps({'schema': 1, 'result': result, 'base': args.base, 'candidate': args.candidate,
                  'suite_sha256': args.suite_sha256, **({'reason': f'why {result}'} if args.reveal else {}),
                  **state['oracle_verdict']}))
sys.exit({'pass': 0, 'fail': 1, 'infra': 3}[result])
'''
EXPERIMENT = r'''
import json, sys
assert sys.argv[1:3] == ['analyze', 'E9-test'], sys.argv
if state['next'] is None:
    sys.exit('analyze: prior ledger hash differs')
print(json.dumps({'next': state['next']}))
'''
FAKE_TOOL = r'''
import json, os
from pathlib import Path
home = Path(os.environ['FAKE'])
state = json.loads((home / 'state.json').read_text())
with (home / 'calls').open('a') as calls:
    calls.write(json.dumps([Path(__file__).stem]) + '\n')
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
            'oracle': 'pass', 'oracle_verdict': {}, 'next': None, 'show': None}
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
        self.assertTrue(err.startswith('benchmark-run: refused: '), err)
        self.assertIn(reason, err)
        return err

    def bind(self, run=RUN, task=None, *more):
        return ('approve', task or DEV / 'D2', '--context', 'test-context', '--project', 'bench-1', '--run', run,
                '--wall-limit', '3300', *more)

    def launched(self, *more, task=None):
        """Approve the run and launch it: Gas City has its workflow, and the operator has the launch's output."""
        approval = self.passes(*self.bind(self.RUN, task, *more))
        self.approval, self.directory = approval, Path(approval['directory'])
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
        for number, (bead, stage, iteration, check) in enumerate(attempts, 1):
            origin = {'bead': bead, 'stage': stage, 'iteration': iteration, 'parent': parent, 'attempt': f'ff-a{number}'}
            records.append({'type': 'launch', **origin, 'n': 1})
            if check is None:
                lines.append(f'{bead} {stage} attempt {iteration}: no verdict, 1 launch')
                continue
            passed, commit = check.endswith(':pass'), None
            if not check.startswith('worker:'):
                commit = SHA(f'{number}'.encode()).hexdigest()[:40]
                records.append({'type': 'judging', **origin, 'commit': commit, 'seed': 5})
            kind = 'pass' if passed else 'quality'
            records.append({'type': 'verdict', **origin, 'commit': commit, 'seed': 5, 'class': kind, 'check': check,
                            'reason': f'because of {check}'})
            lines.append(f'{bead} {stage} attempt {iteration}: {kind} ({check}), 1 launch'
                         + (f', commit {commit}' if passed else '') + ', 2026-12-30T11:01:00Z to 2026-12-30T11:02:00Z')
            if passed:
                commits.append({'bead': bead, 'stage': stage, 'commit': commit})
                parent = commit
        chain = {'schema': 1, **{key: launch[key] for key in ('base', 'plan_sha256', 'profile', 'config_sha256')},
                 'commits': commits}
        self.write(ledger=with_digests(records, identity), report='\n'.join([f'Run {self.RUN}: 3 beads', *lines]), chain=chain)

    def tell_pass(self):
        self.tell([(bead, stage, 1, f'{stage}:pass') for bead in self.task['beads'] for stage in ('red', 'green')])

    def receipt(self):
        return json.loads((self.directory / 'receipt.json').read_text())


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
        self.refused('D10 has no plan', 'approve', DEV / 'D10')
        package = self.package()
        self.assertFalse(self.passes('approve', package)['dev'])
        shutil.rmtree(self.state / 'tasks/T1')
        base, tree = '1' * 40, '2' * 40
        for reason, name, changes in (
                ('id must be the directory name', 'task.json', {'id': 'T2'}),
                ('suite.json is not the suite', 'task.json', {'suite_sha256': '0' * 64}),
                ('and task.json names ' + tree, 'task.json', {'base_tree': tree}),
                ('and the plan names ' + base, 'plan.json', {'base_commit': base}),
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
        self.refused('the plan is not ready', 'approve', package)
        self.assertFalse((self.state / 'tasks/T1').exists())
        self.assertEqual([path.name for path in (self.state / 'tasks').iterdir() if path.name.startswith('.')], [])

    def test_a_task_id_that_is_not_a_plain_name(self):
        self.refused('the task ID is not a plain name', 'approve', self.package(name='T 1'))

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
        self.refused('the seed holds a private file', 'approve', package)

    def test_repeating_an_approval(self):
        first = self.passes('approve', DEV / 'D2')
        self.assertEqual({key: first[key] for key in self.task}, self.task)
        bundle = self.state / 'tasks/D2/seed.bundle'
        data = bundle.read_bytes()
        bundle.write_bytes(data + b'x')
        self.refused('seed.bundle is not the approved file', 'approve', DEV / 'D2')
        self.refused('seed.bundle is not the approved file', *self.bind())
        bundle.write_bytes(data)
        path = self.state / 'tasks/D2/approval.json'
        path.write_text(json.dumps({**self.task, 'beads': ['B1']}))
        self.refused('D2 was approved before with other contents', 'approve', DEV / 'D2')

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
        self.refused('must be outside the checkout', 'approve', DEV / 'D2')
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

    def test_the_prepared_run_must_be_the_approved_task(self):
        for key, value in (('kind', 'single'), ('run', 'run-Other'), ('base', '3' * 40), ('plan_sha256', '3' * 64),
                           ('beads', ['B2', 'B1', 'B3'])):
            with self.subTest(key=key):
                self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest(**{key: value})})
                self.refused(f'the prepared run has another {key}', *self.bind())
        self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest(replay={'bead': 'B1'})})
        self.refused('is a replay', *self.bind())
        self.write(manifest={'sha256': 'b' * 64, 'value': None})
        self.refused('the manifest is not a JSON object', *self.bind())
        self.assertEqual(list((self.state / 'runs').iterdir()), [])

    def test_the_configuration_is_recorded_only_before_the_first_launch(self):
        self.write(launched=['run-Earlier ff-0'])
        self.refused('has run a workflow', *self.bind())
        # Its directory was moved away, and Gas City still has it.
        self.write(launched=[], workflows=[{'id': 'ff-0', 'metadata': {}}])
        self.refused('has run a workflow', *self.bind())
        self.write(workflows={})
        self.refused('did not list its workflows', *self.bind())
        self.write(workflows=[])
        for change in ({'profile_sha256': '4' * 64}, {'profile': '../profiles/auto-pilot-v1'}):
            self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest(**change)})
            self.refused('profile of this checkout', *self.bind())
        self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest(superpowers_revision=None)})
        self.refused('does not name the whole profile', *self.bind())
        for change in ({'config_sha256': None}, {'worker_cli': ''}):
            self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest(**change)})
            self.refused('does not name its configuration', *self.bind())
        self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest()}, main='HEAD')
        self.refused('does not name its configuration', *self.bind())
        self.assertEqual(list((self.state / 'factories').iterdir()), [])

    def test_later_runs_are_held_to_the_first_record(self):
        self.passes(*self.bind())
        later = 'run-Later123'
        self.write(launched=[f'{self.RUN} ff-1'], manifest={'sha256': 'b' * 64, 'value': self.manifest(later)})
        for key, value in (('config_sha256', '5' * 64), ('requested_model', 'other'), ('worker_cli', 'newer')):
            with self.subTest(key=key):
                self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest(later, **{key: value})})
                self.refused(f'the prepared run has another {key}', *self.bind(later))
        self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest(later)}, main='6' * 40)
        self.write(launched=[f'{later} ff-2'])
        self.refused('Approve a run before its launch', *self.bind(later))
        self.write(launched=[], workflows=[{'id': 'ff-2', 'metadata': {'gc.var.run': later}}])
        self.refused('Approve a run before its launch', *self.bind(later))
        self.write(workflows=[])
        # main as it was before any worker ran, not as it is now.
        self.assertEqual(self.passes(*self.bind(later))['launch']['main'], 'a' * 40)
        # New volumes under the same project name are another factory, and get a record of their own.
        self.write(volume_created='2026-12-31T10:00:00Z', manifest={'sha256': 'b' * 64, 'value': self.manifest('run-New')})
        self.assertEqual(self.passes(*self.bind('run-New'))['launch']['main'], '6' * 40)
        self.assertEqual(len(list((self.state / 'factories').iterdir())), 2)

    def test_what_a_run_needs(self):
        self.refused('give --project, --run and --wall-limit together', 'approve', DEV / 'D2', '--run', self.RUN)
        self.refused('give --project, --run and --wall-limit together', 'approve', DEV / 'D2', '--experiment', 'E9-test')
        self.refused('invalid run ID', *self.bind('../run-1'))
        self.refused('invalid run ID or project name', *('../bench' if arg == 'bench-1' else arg for arg in self.bind()))
        self.refused('invalid experiment ID', *self.bind(self.RUN, None, '--experiment', '../x'))
        limited = list(self.bind())
        limited[limited.index('3300')] = '0'
        self.refused('limit must be positive', *limited)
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

    def setUp(self):
        super().setUp()
        self.launched()
        self.tell_pass()

    def end(self, end, *more):
        return ('collect', self.RUN, '--end', end, *more)

    def nothing_exported(self):
        self.assertEqual([self.called(name) for name in ('stop', 'snapshot', 'export', 'lineage')], [0, 0, 0, 0])
        self.assertFalse((self.directory / 'receipt.json').exists())

    def test_a_run_that_passed(self):
        answer = self.passes(*self.PASS)
        receipt, data = self.receipt(), (self.directory / 'receipt.json').read_bytes()
        self.assertEqual((answer['end'], answer['receipt_sha256']), ('gates_passed', SHA(data).hexdigest()))
        candidate = self.fake['chain']['commits'][-1]['commit']
        self.assertEqual({key: receipt[key] for key in ('run', 'task', 'end', 'reason', 'outcome', 'wall_seconds', 'candidate',
                                                        'started_at', 'ended_at', 'problems', 'main')},
                         {'run': self.RUN, 'task': 'D2', 'end': 'gates_passed', 'reason': None, 'outcome': 'pass',
                          'wall_seconds': 1200, 'candidate': candidate, 'started_at': '2026-12-30T11:00:00Z',
                          'ended_at': '2026-12-30T11:20:00Z', 'problems': [], 'main': 'a' * 40})
        self.assertEqual(len(receipt['attempts']), 6)
        self.assertEqual((self.directory / 'ledger.jsonl').read_text(), self.fake['ledger'])
        self.assertEqual(set(receipt['files']), {'approval.json', 'candidate.bundle', 'chain.json', 'export.json', 'launch.txt',
                                                 'ledger.jsonl', 'lineage.json', 'report.txt', 'snapshot.json', 'workflow.json'})
        for name, digest in receipt['files'].items():
            self.assertEqual(SHA((self.directory / name).read_bytes()).hexdigest(), digest)
        self.assertTrue(self.reread()['running'], 'the factory runs again')
        # A repeat answers from the receipt, without the factory.
        self.write(broken=['ps', 'exec'])
        before = len(self.calls())
        self.assertEqual(self.passes(*self.PASS), answer)
        self.assertEqual((len(self.calls()), (self.directory / 'receipt.json').read_bytes()), (before, data))
        self.refused('was already collected as gates_passed', *self.end('capped'))
        (self.directory / 'ledger.jsonl').write_text('')
        self.refused('a file changed after it was collected: ledger.jsonl', *self.PASS)

    def test_a_run_nobody_approved(self):
        self.refused('run-Unknown was not approved', 'collect', 'run-Unknown', '--end', 'gates_passed')
        self.refused('invalid run ID', 'collect', '../x', '--end', 'gates_passed')
        (self.directory / 'approval.json').write_text(json.dumps({**self.approval, 'run': 'run-Other'}))
        self.refused('the approval is for another run', *self.PASS)

    def test_the_launch_must_be_the_approved_one(self):
        launch = self.approval['launch']
        for key in launch:
            with self.subTest(key=key):
                self.save_launch({**launch, key: 'changed'})
                self.refused(f'the launch does not match the approval: {key}', *self.PASS)
                self.save_launch({name: value for name, value in launch.items() if name != key})
                self.refused(f'the launch does not match the approval: {key}', *self.PASS)
        self.save_launch({**launch, 'replay': {'bead': 'B1'}})
        self.refused('the launch does not match the approval: replay', *self.PASS)
        self.save_launch(launch, root='')
        self.refused('does not name one workflow', *self.PASS)
        self.save_launch(launch, root=f'{self.ROOT_BEAD}\nWorkflow bead: ff-2')
        self.refused('does not name one workflow', *self.PASS)
        (self.directory / 'launch.txt').write_text('')
        self.refused('the launch snapshot is not one JSON object', *self.PASS)
        (self.directory / 'launch.txt').unlink()
        self.refused('launch.txt is missing', *self.PASS)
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
                self.refused(f'the launch does not match the approval: {key}', *self.PASS)
                # With the operator's own copy of the launch, the records are refused as well.
                self.save_launch(real['launch'])
                self.refused({'plan_sha256': 'is not the workflow of this run and plan',
                              'config_sha256': 'the ledger is not a sound one of the approved run',
                              'base': 'the chain does not match the approval'}[key], *self.PASS)
        self.nothing_exported()

    def test_the_workflow_must_be_this_runs_and_have_passed(self):
        for reason, change in (
                ('is not the workflow of this run', {'gc.var.run': 'run-Other'}),
                ('is not the workflow of this run', {'gc.kind': 'task'}),
                ('is not the workflow of this run', {'gc.var.plan_sha256': '8' * 64})):
            with self.subTest(change=change):
                self.close('pass', **change)
                self.refused(reason, *self.PASS)
        self.close('pass', status='open')
        self.refused('the workflow is not closed', *self.PASS)
        for outcome in ('fail', 'skipped', None):
            self.close(outcome)
            self.refused(f'closed the workflow as {outcome}, which is not gates_passed', *self.PASS)
        self.write(workflows=[])
        self.refused('Gas City does not show workflow', *self.PASS)
        self.close('pass')
        self.write(show=[{**self.fake['workflows'][0], 'id': 'ff-other'}])
        self.refused('Gas City does not show workflow', *self.PASS)
        self.write(show=None)
        self.close('pass')
        self.fake['workflows'][0]['closed_at'] = None
        self.write()
        self.refused('closed_at is not a UTC time', *self.PASS)
        self.nothing_exported()

    def test_verify_must_pass_and_match(self):
        chain = self.fake['chain']
        commits = chain['commits']
        self.write(chain=None)
        self.refused('the accepted commits did not verify', *self.PASS)
        for reason, changed in (
                ('does not match the approval', {**chain, 'config_sha256': '9' * 64}),
                ('does not match the approval', {**chain, 'base': '9' * 40}),
                ('or is a replay', {**chain, 'kind': 'replay'}),
                ('one commit for every approved step', {**chain, 'commits': commits[:-1]}),
                ('one commit for every approved step', {**chain, 'commits': commits[2:4] + commits[:2] + commits[4:]}),
                ('one commit for every approved step', {**chain, 'commits': [*commits[:-1], {**commits[-1], 'commit': 'x'}]}),
                ('do not accept the same commits', {**chain, 'commits': [*commits[:-1], {**commits[-1], 'commit': '9' * 40}]})):
            with self.subTest(reason=reason):
                self.write(chain=changed)
                self.refused(reason, *self.PASS)
        self.write(chain=chain, main='9' * 40)
        self.refused('main moved during the run', *self.PASS)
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
        self.tell_pass()
        self.tell([(bead, stage, 1, f'{stage}:pass') for bead in self.task['beads'] for stage in ('red', 'green')],
                  run='run-Other')
        self.refused('the ledger is not a sound one of the approved run', *self.PASS)
        self.write(ledger=good, report=report.replace('B2 red attempt 1: pass (red:pass)', 'B2 red attempt 1: no verdict'))
        self.refused('do not list the same attempts', *self.PASS)
        self.nothing_exported()
        # Refused ledgers are kept for diagnosis, each once, and never under the validated ledger's name.
        kept = {path.name for path in self.directory.glob('ledger-refused.jsonl*')}
        self.assertEqual(len(kept), 4)

    def test_the_factory_must_be_the_approved_one(self):
        self.write(volume_created='2026-12-31T00:00:00Z')
        self.refused('the data volume is not the one', *self.PASS)
        self.nothing_exported()

    def test_another_open_workflow_keeps_the_factory_running(self):
        self.write(workflows=[*self.fake['workflows'], {'id': 'ff-2', 'status': 'open'}])
        self.refused('another workflow is open', *self.PASS)
        self.nothing_exported()

    def test_a_snapshot_that_fails_or_does_not_match(self):
        self.write(snapshot='fail')
        self.refused('the snapshot failed: volume-snapshot: no space', *self.PASS)
        self.assertTrue(self.reread()['running'], 'the factory runs again')
        for reason, change in (('of another factory', {'compose_project': 'bench-2'}),
                               ('of another factory', {'volumes': {'data': {'name': 'bench-1_city-data', 'created_at': 'x'}}}),
                               ('does not match its manifest', {'archive_sha256': {'data': '0' * 64}})):
            with self.subTest(change=change):
                shutil.rmtree(self.work / 'backups')
                self.write(snapshot='ok', snapshot_manifest=change)
                self.refused(reason, *self.PASS)
        self.assertEqual(self.called('export'), 0)

    def test_an_export_or_lineage_that_does_not_agree(self):
        for reason, change in (
                ('the export failed', {'export': 'fail'}),
                ('for another candidate, snapshot or bundle', {'export': 'ok', 'export_receipt': {'candidate': '9' * 40}}),
                ('for another candidate, snapshot or bundle', {'export_receipt': {'base': '9' * 40}}),
                ('for another candidate, snapshot or bundle', {'export_receipt': {'snapshot_sha256': '9' * 64}}),
                ('for another candidate, snapshot or bundle', {'export_receipt': {'bundle_sha256': '9' * 64}}),
                ('lineage did not pass (exit 1): {"reason": "green_failed"}', {'export_receipt': {},
                                                                              'lineage': 'fail'}),
                *(('something other than the approved chain', {'lineage': 'ok', 'lineage_verdict': change}) for change in (
                    {'candidate': '9' * 40}, {'bundle_sha256': '9' * 64}, {'plan_sha256': '9' * 64}, {'base': '9' * 40},
                    {'judged': 5}, {'beads': 2}, {'reason': 'nothing_judged'}, {'commits': None}, {'commits': []})),
                *(('the whole stockroom-v1 command set for B1', {'lineage_verdict': {}, 'commands': change}) for change in (
                    {'complete': False}, {'complete': None}, {'set': 'catalog'}))):
            with self.subTest(change=change):
                self.write(**change)
                self.refused(reason, *self.PASS)
                self.assertFalse((self.directory / 'receipt.json').exists())
        self.assertEqual(self.called('stop'), 1, 'one snapshot served every try')
        failures = [json.loads(line)['step'] for line in (self.directory / 'failures.jsonl').read_text().splitlines()]
        self.assertEqual(failures, ['export', 'lineage'])
        self.write(commands={})
        self.passes(*self.PASS)
        self.assertIn('failures.jsonl', self.receipt()['files'])

    def test_an_approved_file_that_changed(self):
        for name in ('spec.md', 'plan.json', 'seed.bundle'):
            path = self.state / 'tasks/D2' / name
            data = path.read_bytes()
            path.write_bytes(data + b' ')
            self.refused(f'{name} is not the approved file', *self.PASS)
            path.write_bytes(data)
        self.nothing_exported()

    def test_another_end_after_an_unfinished_one_reads_the_factory_again(self):
        self.write(lineage='fail')
        self.refused('lineage did not pass', *self.PASS)
        self.refused('closed the workflow as pass, which is not capped', *self.end('capped'))
        self.write(broken=['ps'])
        self.passes(*self.end('infra', '--reason', 'lineage does not run'))
        self.assertIn('ps is broken', self.receipt()['problems'][0])
        self.assertNotIn('candidate', self.receipt())

    def test_a_kept_bundle_that_changed(self):
        self.write(lineage='fail')
        self.refused('lineage did not pass', *self.PASS)
        (self.directory / 'candidate.bundle').write_bytes(b'other')
        self.write(lineage='ok')
        self.refused('candidate.bundle is not what was exported', *self.PASS)

    def test_an_interrupted_collection_goes_on_where_it_stopped(self):
        """Cut the command off before each file it writes. The repeat ends with one snapshot and the same receipt."""
        real, names = program.save, []
        with patch.object(program, 'save', lambda path, data: (names.append(path.name), real(path, data))):
            self.passes(*self.PASS)
        self.assertEqual(names, ['workflow.json', 'ledger.jsonl', 'report.txt', 'chain.json', 'snapshot.json', 'export.json',
                                 'lineage.json', 'receipt.json'])
        whole = self.receipt()
        for cut in names:
            with self.subTest(cut=cut):
                for path in self.directory.iterdir():
                    if path.name not in ('approval.json', 'launch.txt'):
                        path.unlink()
                shutil.rmtree(self.work / 'backups')
                (self.home / 'calls').unlink()

                def save(path, data):
                    if path.name == cut:
                        raise SystemExit(143)
                    real(path, data)

                with patch.object(program, 'save', save), self.assertRaises(SystemExit):
                    self.call(*self.PASS)
                self.assertTrue(self.reread()['running'])
                self.passes(*self.PASS)
                self.assertEqual(self.called('snapshot'), 1)
                self.assertEqual({key: value for key, value in self.receipt().items() if key != 'collected_at'},
                                 {key: value for key, value in whole.items() if key != 'collected_at'})

    def test_a_command_killed_with_the_factory_stopped(self):
        """Nothing ran after the kill, so the factory stays down until the command is repeated."""
        self.write(snapshot='fail')
        self.refused('the snapshot failed', *self.PASS)  # Leaves an archive directory without a manifest.
        self.write(snapshot='ok', running=False)
        self.passes(*self.PASS)
        self.assertTrue(self.reread()['running'])
        self.assertEqual(sorted(path.name for path in (self.work / 'backups').iterdir()),
                         [f'{self.RUN}-bench-1-1', f'{self.RUN}-bench-1-2'])
        # Killed after the archive was finished: it is used, and the factory is started.
        for name in ('receipt.json', 'snapshot.json', 'export.json', 'lineage.json', 'candidate.bundle'):
            (self.directory / name).unlink()
        self.write(running=False)
        self.passes(*self.PASS)
        self.assertTrue(self.reread()['running'])
        self.assertEqual(self.called('snapshot'), 2)

    def test_a_stop_signal_during_the_snapshot_starts_the_factory_again(self):
        self.write(snapshot='hang')
        script = textwrap.dedent('''
            import importlib.machinery, importlib.util, sys
            from pathlib import Path
            loader = importlib.machinery.SourceFileLoader('benchmark_run', sys.argv[1])
            program = importlib.util.module_from_spec(importlib.util.spec_from_loader('benchmark_run', loader))
            loader.exec_module(program)
            program.SNAPSHOT, program.BACKUPS = Path(sys.argv[2]), Path(sys.argv[3])
            sys.exit(program.main(sys.argv[4:]))
            ''')
        with subprocess.Popen([sys.executable, '-B', '-c', script, str(ROOT / 'infra/operator/benchmark-run'),
                               str(program.SNAPSHOT), str(program.BACKUPS), '--state', str(self.state), *self.PASS],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            deadline = time.monotonic() + 30
            while not (self.home / 'hanging').exists() and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertFalse(self.reread()['running'])
            process.send_signal(signal.SIGTERM)
            self.assertEqual(process.wait(timeout=30), 143)
        self.assertTrue(self.reread()['running'])
        self.assertFalse((self.directory / 'receipt.json').exists())

    def test_blocked_and_capped_follow_the_ledger(self):
        first = [('B1', 'red', 1, 'red:pass'), ('B1', 'green', 1, 'green:pass')]
        for end, attempts, reason in (
                ('capped', [('B2', 'red', 1, 'red:compile'), ('B2', 'red', 2, 'red:stub-fails')],
                 'B2 red attempt 2: red:stub-fails: because of red:stub-fails'),
                ('blocked', [('B2', 'red', 1, 'red:compile'), ('B2', 'red', 2, 'worker:blocked')],
                 'B2 red attempt 2: worker:blocked: because of worker:blocked'),
                ('capped', [('B2', 'red', 1, 'worker:blocked'), ('B2', 'red', 2, 'red:compile')],
                 'B2 red attempt 2: red:compile: because of red:compile'),
                ('capped', [('B2', 'red', 1, 'red:compile'), ('B2', 'red', 2, None)], 'B2 red attempt 2: no verdict')):
            with self.subTest(attempts=attempts):
                self.tell(first + attempts)
                self.close('fail')
                other = {'capped': 'blocked', 'blocked': 'capped'}[end]
                self.refused(f'the ledger shows {end}, not {other}', *self.end(other))
                self.assertEqual(self.passes(*self.end(end))['reason'], reason)
                receipt = self.receipt()
                self.assertEqual(len(receipt['attempts']), 4)
                self.assertNotIn('candidate', receipt)
                self.assertEqual((self.directory / 'ledger.jsonl').read_text(), self.fake['ledger'])
                (self.directory / 'receipt.json').unlink()
                self.nothing_exported()

    def test_blocked_and_capped_need_their_evidence(self):
        for end in ('blocked', 'capped'):
            with self.subTest(end=end):
                self.close('pass')
                self.refused(f'closed the workflow as pass, which is not {end}', *self.end(end))
                self.close('skipped')
                self.refused(f'closed the workflow as skipped, which is not {end}', *self.end(end))
                self.close('fail', status='open')
                self.refused('the workflow is not closed', *self.end(end))
                self.close('fail')
                self.tell_pass()
                self.refused('does not show why the run ended', *self.end(end))
                self.tell([('B1', 'red', 1, 'red:compile')])
                self.refused('B1 red did not fail every attempt', *self.end(end))
                self.tell([('B1', 'red', 1, 'red:compile'), ('B1', 'red', 2, 'red:pass')])
                self.refused('B1 red did not fail every attempt', *self.end(end))
                self.tell([])
                self.refused('it has no attempt', *self.end(end))
                self.write(ledger='damaged\n')
                self.refused('the ledger is not a sound one', *self.end(end))
                self.refused('no other end takes one', *self.end(end, '--reason', 'it looks blocked'))
        self.nothing_exported()

    def test_timeout(self):
        self.tell([('B1', 'red', 1, 'red:pass'), ('B1', 'green', 1, None)])
        self.close('skipped', seconds=3299)
        self.refused('cancelled after 3299 of the 3300 seconds', *self.end('timeout'))
        self.close('fail', seconds=3300)
        self.refused('closed the workflow as fail, which is not timeout', *self.end('timeout'))
        self.close('skipped', seconds=3300, status='open')
        self.refused('the workflow is not closed', *self.end('timeout'))
        self.nothing_exported()
        self.close('skipped', seconds=3300)
        self.passes(*self.end('timeout'))
        receipt = self.receipt()
        self.assertEqual((receipt['wall_seconds'], receipt['wall_limit_seconds'], len(receipt['attempts'])), (3300, 3300, 2))
        # One that no worker ever claimed has an empty ledger.
        (self.directory / 'receipt.json').unlink()
        self.tell([])
        self.passes(*self.end('timeout'))
        self.assertEqual(self.receipt()['attempts'], [])

    def test_infra_and_contaminated_rest_on_a_written_reason(self):
        for end in ('infra', 'contaminated'):
            with self.subTest(end=end):
                self.refused('need a written --reason', *self.end(end))
                self.refused('need a written --reason', *self.end(end, '--reason', ' '))
                answer = self.passes(*self.end(end, '--reason', 'the guard latched'))
                self.assertEqual((answer['reason'], self.receipt()['problems']), ('the guard latched', []))
                self.assertEqual((self.directory / 'ledger.jsonl').read_text(), self.fake['ledger'])
                self.assertEqual(self.passes(*self.end(end, '--reason', 'the guard latched')), answer)
                self.refused('was already collected as', *self.end(end, '--reason', 'something else'))
                (self.directory / 'receipt.json').unlink()
                self.nothing_exported()

    def test_infra_keeps_what_is_left_and_says_what_is_missing(self):
        self.write(ledger='damaged\n')
        (self.directory / 'launch.txt').unlink()
        self.passes(*self.end('infra', '--reason', 'disk full'))
        receipt = self.receipt()
        self.assertEqual(len(receipt['problems']), 2)
        self.assertIn('launch.txt is missing', receipt['problems'][0])
        self.assertIn('not a sound one', receipt['problems'][1])
        self.assertIn('ledger-refused.jsonl', receipt['files'])
        self.assertEqual((receipt['started_at'], receipt['wall_seconds']), (None, None))
        (self.directory / 'receipt.json').unlink()
        self.write(containers=[])
        self.passes(*self.end('infra', '--reason', 'the container is gone'))
        self.assertIn('0 city containers', self.receipt()['problems'][1])
        (self.directory / 'receipt.json').unlink()
        self.write(containers=['c' * 64])
        self.save_launch(self.approval['launch'])
        self.fake['workflows'][0]['closed_at'] = 'yesterday'
        self.write()
        self.passes(*self.end('infra', '--reason', 'the clock is wrong'))
        self.assertIn("closed_at is not a UTC time: 'yesterday'", self.receipt()['problems'])
        (self.directory / 'receipt.json').unlink()
        self.write(show=[7])
        self.passes(*self.end('infra', '--reason', 'Gas City answers nonsense'))
        self.assertIn('TypeError', self.receipt()['problems'][0])
        (self.directory / 'receipt.json').unlink()
        self.write(show=None)
        # A run that still works: its ledger may grow until the next try, and neither copy is lost.
        self.write(containers=['c' * 64])
        self.save_launch(self.approval['launch'])
        self.close(None, status='open')
        self.fake['workflows'][0]['closed_at'] = None
        self.tell([('B1', 'red', 1, None)])
        with patch.object(program, 'answer', side_effect=SystemExit(143)), self.assertRaises(SystemExit):
            self.call(*self.end('infra', '--reason', 'guard latched'))
        (self.directory / 'receipt.json').unlink()
        self.tell([('B1', 'red', 1, 'red:pass')])
        self.passes(*self.end('infra', '--reason', 'guard latched'))
        self.assertTrue({'ledger.jsonl', 'ledger.jsonl.1'} <= self.receipt()['files'].keys())
        self.assertEqual(self.receipt()['ended_at'], None)


class Score(Case):
    SCORE = ('score', Case.RUN)

    def collected(self, *more, task=None):
        self.launched(*more, task=task)
        self.tell_pass()
        self.passes('collect', self.RUN, '--end', 'gates_passed')

    def private_package(self):
        package = Approve.package(self, 'D1', 'T1')
        self.passes('approve', package)
        self.task = json.loads((self.state / 'tasks/T1/approval.json').read_text())
        self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest()})
        return package

    edit = staticmethod(Approve.edit)

    def test_a_dev_trial_shows_everything(self):
        self.collected()
        for result, status in (('fail', 1), ('pass', 0)):
            self.write(oracle=result)
            answer = self.passes(*self.SCORE, status=status)
            self.assertEqual((answer['oracle'], answer['verdict']['reason']), (result, f'why {result}'))
            # The answer stands. A second run could replace a fail with a pass.
            self.write(oracle={'fail': 'pass', 'pass': 'fail'}[result])
            self.assertEqual(self.passes(*self.SCORE, status=status), answer)
            (self.directory / 'oracle.json').unlink()
        self.refused('is not part of an experiment', *self.SCORE, '--ledger', 'x')

    def test_only_a_collected_candidate_is_scored(self):
        self.launched()
        self.refused('was not collected', *self.SCORE)
        self.passes('collect', self.RUN, '--end', 'infra', '--reason', 'docker')
        self.refused('ended as infra, so there is nothing to score', *self.SCORE)
        self.assertEqual(self.called('oracle'), 0)

    def test_a_bundle_that_changed_is_not_scored(self):
        self.collected()
        (self.directory / 'candidate.bundle').write_bytes(b'other')
        self.refused('a file changed after it was collected: candidate.bundle', *self.SCORE)
        self.assertEqual(self.called('oracle'), 0)

    def test_an_experiment_shows_only_that_the_oracle_ran(self):
        for package in (None, self.private_package()):
            for result in ('pass', 'fail'):
                with self.subTest(package=package, result=result):
                    shutil.rmtree(self.state / 'runs')
                    (self.state / 'sealed' / f'{self.RUN}.json').unlink(missing_ok=True)
                    self.write(oracle=result, launched=[], workflows=[], next=None)
                    if package is None:
                        self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest(
                            task=json.loads((self.state / 'tasks/D2/approval.json').read_text()))})
                    else:
                        self.write(manifest={'sha256': 'b' * 64, 'value': self.manifest(
                            task=json.loads((self.state / 'tasks/T1/approval.json').read_text()))})
                    self.collected('--experiment', 'E9-test', task=package)
                    code, out, err = self.call(*self.SCORE)
                    self.assertEqual((code, json.loads(out), err), (0, {'run': self.RUN, 'oracle': 'ran'}, ''))
                    for path in self.directory.iterdir():
                        self.assertNotIn('oracle', path.name)
                    candidate = self.receipt()['candidate']
                    # Not before the round ends, whatever ledger is given.
                    self.refused('the experiment ledger was refused', *self.SCORE, '--ledger', 'ledger.json')
                    for due in ({'event': 'run', 'slot': 3}, {'event': 'quota'}, {'event': 'oracle', 'candidate_sha': '9' * 40},
                                {'event': 'run', 'candidate_sha': candidate}, {}):
                        self.write(next=due)
                        self.refused('the verdict stays sealed', *self.SCORE, '--ledger', 'ledger.json')
                    self.write(next={'event': 'oracle', 'slot': 1, 'candidate_sha': candidate})
                    answer = self.passes(*self.SCORE, '--ledger', 'ledger.json', status={'pass': 0, 'fail': 1}[result])
                    self.assertEqual(answer['oracle'], result)
                    self.assertEqual('reason' in answer['verdict'], package is None)

    def test_an_infrastructure_failure_is_reported_at_once_and_can_be_repeated(self):
        package = self.private_package()
        self.collected('--experiment', 'E9-test', task=package)
        self.write(oracle='infra')
        for number in (1, 2):
            answer = self.passes(*self.SCORE, status=3)
            self.assertEqual((answer['oracle'], answer['reason'], Path(answer['receipt']).name),
                             ('infra', None, f'oracle-infra.json.{number}'))
            self.assertEqual(SHA(Path(answer['receipt']).read_bytes()).hexdigest(), answer['receipt_sha256'])
        # A verdict that contradicts itself or the approval is no answer, and does not say what it would have been.
        self.write(oracle='fail')
        for change in ({'result': 'pass'}, {'candidate': '9' * 40}, {'base': '9' * 40}, {'suite_sha256': '9' * 64}):
            with self.subTest(change=change):
                self.write(oracle_verdict=change)
                code, out, err = self.call(*self.SCORE)
                answer = json.loads(out)
                self.assertEqual((code, answer['oracle'], answer['reason'], err), (3, 'infra', None, ''))
                kept = json.loads(Path(answer['receipt']).read_text())
                self.assertEqual(kept.keys() - {'at'}, {'schema', 'result', 'reason'})
        self.write(oracle_verdict={})
        self.assertEqual(self.passes(*self.SCORE), {'run': self.RUN, 'oracle': 'ran'})
        self.assertEqual(self.passes('collect', self.RUN, '--end', 'gates_passed')['end'], 'gates_passed')

    def test_a_dev_infrastructure_failure_says_why(self):
        self.collected()
        self.write(oracle='infra')
        self.assertEqual(self.passes(*self.SCORE, status=3)['reason'], 'why infra')

    def test_a_crash_is_never_a_failed_candidate(self):
        self.collected()
        with patch.object(program, 'ask_oracle', side_effect=IndexError('x')):
            self.refused("IndexError('x')", *self.SCORE)


@unittest.skipUnless(os.environ.get('BENCHMARK_RUN_DOCKER') == '1', 'set BENCHMARK_RUN_DOCKER=1')
class DockerRun(Case):
    """The real volumes, stop, snapshot, export and oracle, on D1's reference solution. Lineage stays a fake."""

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
                            ('ORACLE', 'infra/oracle/bench.py')):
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
        test.write_text(f'package {test.parent.name}\n')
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
        self.write(ledger=with_digests(records, identity), chain=chain)

        self.passes('collect', self.RUN, '--end', 'gates_passed')
        self.assertEqual(self.receipt()['candidate'], green)
        self.assertEqual(self.docker('inspect', '--format', '{{.State.Running}}', f'{project}-city-1'), 'true')
        verdict = self.passes('score', self.RUN)['verdict']
        self.assertEqual((verdict['result'], verdict['passed'], verdict['total']), ('pass', 16, 16))


if __name__ == '__main__':
    unittest.main()
