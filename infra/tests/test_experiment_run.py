"""infra/operator/experiment-run, on the real experiment.py, batch.py, batch-stage and benchmark-run.

Docker, the CLIs and time are fakes. Each test works on a copy of this checkout's files in a Git repository of its
own, where benchmark-run's snapshot, export, lineage and oracle programs are the fakes of test_benchmark_run.
"""

from contextlib import redirect_stdout
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_benchmark_run as bench_tests  # noqa: E402  its fakes of the host tools

ROOT = Path(__file__).resolve().parents[2]
program = bench_tests.load('experiment_run', ROOT / 'infra/operator/experiment-run')
PROFILE = 'composer-pilot-v2'
TASKS = ('D1', 'D2', 'D3', 'D5')  # The control and three scored tasks.
EPOCH = 1798892000.0  # A fake "now" on January 2, 2027.
RESET = EPOCH + 20 * 86400
IMAGE = 'sha256:' + 'e' * 64
SECRET = 'someone@example.invalid'

SHIM = '''#!/usr/bin/env python3
import importlib.machinery, importlib.util, os, sys
from pathlib import Path
path = Path(__file__).resolve().with_name('benchmark-run-real')
loader = importlib.machinery.SourceFileLoader('benchmark_run', str(path))
program = importlib.util.module_from_spec(importlib.util.spec_from_loader('benchmark_run', loader))
loader.exec_module(program)
fakes = Path(os.environ['FAKE'])
for name in ('SNAPSHOT', 'EXPORT', 'LINEAGE', 'ORACLE'):
    setattr(program, name, fakes / (name.lower() + ('.sh' if name == 'SNAPSHOT' else '.py')))
program.BACKUPS = fakes / 'backups'
if 'CUT_AFTER' in os.environ:
    save = program.save
    def cutting(path, *args, **kwargs):
        save(path, *args, **kwargs)
        if path.is_relative_to(Path(os.environ['BENCH'])):
            trace = fakes / 'writes'
            with trace.open('a') as log:
                print(path.name, file=log)
            if len(trace.read_text().splitlines()) == int(os.environ['CUT_AFTER']):
                raise SystemExit(86)
    program.save = cutting
sys.exit(program.main(sys.argv[1:]))
'''

AGENT = '''
import json
from pathlib import Path
state = json.loads((Path(__file__).resolve().parents[1] / 'state.json').read_text())
print(json.dumps({'payAsYouGo': {'mode': state['pay_as_you_go']}}))
'''

# One factory per project. `pilot-run launch` does the whole run at once, by the task's scenario.
DOCKER = r'''
import hashlib, json, os, sys
from pathlib import Path
from datetime import datetime, timezone
home = Path(os.environ['FAKE'])
state = json.loads((home / 'state.json').read_text())
args = sys.argv[1:]
assert args[:2] == ['--context', 'test-context'], args
args = args[2:]
with (home / 'calls').open('a') as calls:
    calls.write(json.dumps(args) + '\n')
projects, runs = state['projects'], state['runs']
container = lambda project: hashlib.sha256(project.encode()).hexdigest()
owner = lambda ident: next(name for name in projects if container(name) == ident)
utc = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
clock = lambda: float((home / 'now').read_text())
label = 'label=com.docker.compose.project='

def save():
    state['running'] = any(project['running'] for project in projects.values())
    (home / 'state.json').write_text(json.dumps(state))

def launch(name):
    sys.path.insert(0, os.environ['TESTS'])
    import test_benchmark_run as bench_tests  # Slow to import, and only a launch needs it.
    run = runs[name]
    approval = json.loads((Path(os.environ['BENCH']) / 'runs' / name / 'approval.json').read_text())
    task, told = approval['task'], approval['launch']
    scenario = state['scenario'].get(task['task'], {})
    identity = {key: told[key] for key in ('run', 'profile', 'config_sha256', 'plan_sha256')}
    began, seconds = int(clock()), scenario.get('seconds', 1200)
    records, lines, commits, transcripts, parent = [], [], [], {}, task['base']
    steps = [(bead, stage) for bead in task['beads'] for stage in ('red', 'green')]
    failed = scenario.get('outcome') == 'fail'
    if failed:
        steps = [steps[0], steps[0]]
    for number, (bead, stage) in enumerate(steps, 1):
        attempt = f'ff-{name[-4:]}{number}'
        iteration = number if failed else 1
        origin = {'bead': bead, 'stage': stage, 'iteration': iteration, 'parent': parent, 'attempt': attempt}
        # The same task ends in the same commits in each of its runs.
        commit = hashlib.sha256(f'{task["task"]} {bead} {stage} {iteration}'.encode()).hexdigest()[:40]
        kind, check = ('quality', f'{stage}:test-modified') if failed else ('pass', f'{stage}:pass')
        started, ended = utc(began + number), utc(began + number + 1)
        records += [{'type': 'launch', **origin, 'n': 1, 'pack_sha256': '5' * 64, 'at': started},
                    {'type': 'judging', **origin, 'commit': commit, 'seed': 5},
                    {'type': 'verdict', **origin, 'commit': commit, 'seed': 5, 'class': kind, 'check': check,
                     'reason': f'because of {check}', 'started_at': started, 'ended_at': ended,
                     **({'commands': {'set': 'stockroom-v1', 'compared': 0 if failed else 44,
                                      'complete': not failed}} if stage == 'green' else {})}]
        lines.append(f'{bead} {stage} attempt {iteration}: {kind} ({check}), 1 launch'
                     + ('' if failed else f', commit {commit}') + f', {started} to {ended}')
        if not failed:
            commits.append({'bead': bead, 'stage': stage, 'commit': commit})
            parent = commit
        use = [{'type': 'tool_use', 'name': 'Shell', 'input': {'command': f'gc bd show {attempt}'}},
               *scenario.get('tools', [])]
        transcripts[f'/home/factory/.cursor/projects/p/agent-transcripts/{name}-{number}.jsonl'] = json.dumps(
            {'role': 'assistant', 'message': {'content': use}}) + '\n'
    if scenario.get('no_transcript'):
        transcripts.pop(next(iter(transcripts)))
    ledger = bench_tests.with_digests(records, identity) + scenario.get('tail', '')
    chain = {'schema': 1, **{key: told[key] for key in ('base', 'plan_sha256', 'profile', 'config_sha256')},
             'commits': commits}
    still = scenario.get('open', False)
    run.update(task=task['task'], ledger=ledger, transcripts=transcripts, report='\n'.join([f'Run {name}', *lines]),
               workflow={'id': f'wf-{name}', 'status': 'open' if still else 'closed', 'created_at': utc(began),
                         'closed_at': None if still else utc(began + seconds),
                         'metadata': {'gc.kind': 'workflow', 'gc.var.run': name,
                                      'gc.outcome': None if still else 'fail' if failed else 'pass',
                                      'gc.var.plan_sha256': task['plan_sha256']}})
    state['chain'] = chain
    state['launches'].append(name)
    state['used'] = [used + step for used, step in zip(state['used'], state['burn'])]
    (home / 'now').write_text(str(float(began + (60 if still else seconds))))
    save()
    if scenario.get('launch') == 'fail':
        sys.exit('guard held; no pilot dispatched')
    print(f'Run: {name}\nWorkflow bead: wf-{name}\nLaunch snapshot:\n{json.dumps(told)}')
    if scenario.get('launch') == 'fail after':
        sys.exit(1)

if args[0] in state['broken']:
    sys.exit(f'{args[0]} is broken')
if args[:2] == ['ps', '--format']:
    print('\n'.join([*state['foreign'], *(name for name, project in projects.items() if project['running'])]))
elif args[:2] == ['ps', '-a']:
    name = next(word for word in args if word.startswith(label)).removeprefix(label)
    print(container(name) if name in projects else '')
elif args[:2] == ['volume', 'ls']:
    name = args[-1].removeprefix(label)
    print(f'{name}_city-data\n{name}_city-home' if name in projects else '')
elif args[:2] == ['volume', 'inspect']:
    print(json.dumps({'Name': args[-1], 'CreatedAt': '2027-01-02T00:00:00Z'}))
elif args[0] == 'inspect':
    project = projects[owner(args[-1])]
    print(state['image'] if args[2] == '{{.Image}}' else
          json.dumps({'Running': project['running'], 'StartedAt': project['started']}))
elif args[0] == 'compose':
    name = args[args.index('-p') + 1]
    assert args[-6:] == ['--no-build', '--pull', 'never', '-d', '--wait', 'city'], args
    assert os.environ['GASCITY_FACTORY_IMAGE'] == state['image_asked'], os.environ['GASCITY_FACTORY_IMAGE']
    projects.setdefault(name, {'login': False, 'started': '2027-01-02T00:00:00Z'})['running'] = True
    save()
elif args[0] == 'run':
    assert args[1:4] == ['--rm', '--network', 'none'], args
    mounts = [args[i + 1] for i, word in enumerate(args) if word == '--mount']
    assert mounts[0] == 'type=volume,source=login-volume,target=/src,readonly,volume-nocopy', mounts
    name = mounts[1].split('source=')[1].split('_city-home')[0]
    projects[name]['login'] = True
    save()
elif args[0] in ('stop', 'start'):
    project = projects[owner(args[-1])]
    project['running'] = args[0] == 'start'
    if args[0] == 'start':
        project['started'] = utc(clock()).replace('Z', '.5Z')
    save()
elif args[:2] == ['exec', '-i'] and args[3] == 'flock':
    (home / 'lock-held').write_text('')
    print('held', flush=True)
    for line in sys.stdin:
        print(line, end='', flush=True)
elif args[:2] == ['exec', '-i']:
    assert args[3:5] == ['sh', '-c'] and args[5] == 'cat > "$1"', args
    data = sys.stdin.buffer.read()
    if args[-1].endswith('/plan.json'):
        state['uploaded'] = hashlib.sha256(data).hexdigest()
        save()
elif args[0] == 'exec':
    assert args[1:3] == ['-w', '/factory/city'], args
    name = owner(args[3])
    project, inner = projects[name], args[4:]
    mine = {key: run for key, run in runs.items() if run['project'] == name}
    if not project['running']:
        sys.exit('the container is not running')
    if any(word in state['broken'] for word in inner):
        sys.exit('broken')
    batch = ['python3', '-I', '/opt/factory/pilot-workflow/pilot-batch']
    profile = state['profile_text']
    if inner[:2] == ['sh', '-c'] and 'mktemp' in inner[2]:
        print('/factory/pilot-runs/.seed-abcdefgh')
    elif inner[:2] == ['sh', '-c']:
        for target in [word for word in inner[2].split('find ')[1].split(' -type')[0].split()]:
            base = target.removeprefix('/opt/factory/')
            for wanted in [*program_files, f'{base}/other']:
                full = f'/opt/factory/{wanted}' + ('prompt.md' if wanted.endswith('/') else '')
                if (full == target or full.startswith(target + '/')) and wanted not in state['missing']:
                    print(hashlib.sha256((full + state['content']).encode()).hexdigest() + '  ' + full)
    elif inner[0] == 'python3' and inner[-1].endswith('validate-profile.py'):
        print(json.dumps({'profile_sha256': state.get('validated') or hashlib.sha256(profile.encode()).hexdigest()}))
    elif inner == ['cat', '/opt/factory/profiles/active.json']:
        sys.stdout.write(profile)
    elif inner[-1] == 'status' and inner[0].endswith('cursor-guard'):
        print(json.dumps({'markers': state['markers']}))
    elif inner[:2] == ['gc', 'doctor']:
        print('ok')
    elif inner == ['gc', 'version']:
        print('1.5.1')
    elif inner == ['cursor-agent', 'status']:
        print(f'Logged in as {state["secret"]}' if project['login'] and not state.get('no_login') else 'Not logged in')
    elif inner == ['cursor-agent', 'usage', '--json']:
        print(json.dumps({'payAsYouGo': {'mode': state.get('factory_pay_as_you_go', 'disabled')}}))
    elif inner == ['cursor-agent', '--version']:
        print(state['cli'])
    elif inner[:2] == ['pilot-run', 'prepare']:
        state['prepared'] += 1
        run = f'run-T{state["prepared"]:07d}'
        runs[run] = {'project': name, 'plan': state['uploaded']}
        save()
        print(run)
    elif inner[:4] == [*batch, 'read']:
        run = inner[4].split('/')[-2]
        plan = runs[run]['plan']
        approval = next(found for path in (Path(os.environ['BENCH']) / 'tasks').glob('*/approval.json')
                        if (found := json.loads(path.read_text()))['plan_sha256'] == plan)
        value = {**state['identity'], 'schema': 1, 'kind': 'batch', 'run': run, 'base': approval['base'],
                 'formula': f'catalog-batch-{len(approval["beads"])}', 'beads': approval['beads'],
                 'plan_sha256': approval['plan_sha256'], 'config_sha256': 'd' * 64, 'gas_city': '1.5.1',
                 'worker_cli': state['cli'], 'trial': None, 'prepared_at': '2027-01-02T00:00:00Z'}
        print(json.dumps({'sha256': 'b' * 64, 'value': value}))
    elif inner == [*batch, 'workflows', '/factory/pilot-runs']:
        print(''.join(f'{key} wf-{key}\n' for key, run in mine.items() if 'workflow' in run), end='')
    elif inner == [*batch, 'git', '-C', '/factory/pilot', 'rev-parse', '--verify', 'refs/heads/main']:
        print('a' * 40)
    elif inner[:3] == ['gc', 'bd', 'list']:
        print(json.dumps([run['workflow'] for run in mine.values() if 'workflow' in run]))
    elif inner[:3] == ['gc', 'bd', 'show']:
        print(json.dumps([run['workflow'] for run in mine.values() if run.get('workflow', {}).get('id') == inner[3]]))
    elif inner == ['gc', 'suspend', '--json']:
        project['suspended'] = True
        save()
        print('{}')
    elif inner[:2] == ['gc', 'convoy']:
        for run in mine.values():
            if run['workflow']['id'] == inner[3]:
                run['workflow'].update(status='closed', closed_at=utc(clock()))
                run['workflow']['metadata']['gc.outcome'] = 'fail'
        save()
    elif inner[:2] == ['pilot-run', 'launch']:
        launch(inner[2])
    elif inner[:2] == ['pilot-run', 'wait']:
        run = mine[inner[2]]
        run['waits'] = run.get('waits', 0) + 1
        (home / 'now').write_text(str(clock() + 600))
        scenario = state['scenario'].get(run['task'], {})
        if scenario.get('wait_failure') and run['waits'] == 1:
            save()
            print('workflow read failed', file=sys.stderr)
            sys.exit(3)
        if 'close_after' in scenario and run['waits'] == 2:
            seconds = scenario['close_after']
            end = datetime.fromisoformat(run['workflow']['created_at']).timestamp() + seconds
            run['workflow'].update(status='closed', closed_at=utc(end))
            run['workflow']['metadata']['gc.outcome'] = 'pass'
        save()
    elif inner[:2] == ['pilot-run', 'report']:
        print(runs[inner[2]]['report'])
    elif inner[:2] == ['pilot-run', 'verify']:
        print(json.dumps(state['chain']))
    elif inner[:3] == ['timeout', '20', 'cat']:
        sys.stdout.write(runs[inner[4].split('/')[-2]]['ledger'])
    elif inner[0] == 'find':
        print(*[path for run in mine.values() for path in run.get('transcripts', {})], sep='\n')
    elif inner[:3] == ['timeout', '60', 'cat']:
        sys.stdout.write(next(run['transcripts'][inner[4]] for run in mine.values() if inner[4] in run['transcripts']))
    else:
        sys.exit(f'unexpected command in the container: {inner}')
else:
    sys.exit(f'unexpected docker command: {args}')
'''

SEALED = []  # Every file under a sealed/ directory that this process opened.


def watch(event, args):
    if event == 'open' and isinstance(args[0], (str, bytes, os.PathLike)) and '/sealed/' in os.fsdecode(args[0]):
        SEALED.append(os.fsdecode(args[0]))


sys.addaudithook(watch)


class Killed(BaseException):
    """The process dies here. Nothing in the program may catch it."""


def git(repo, *args):
    subprocess.run(['git', '-C', str(repo), '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                    '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=/dev/null', *args], check=True,
                   capture_output=True)


class Case(unittest.TestCase):
    maxDiff = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.shared = Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve()
        repo = cls.shared / 'repo'
        listed = subprocess.run(['git', '-C', str(ROOT), 'ls-files', '-z', '--cached', '--others', '--exclude-standard',
                                 '--', 'benchmark', 'infra', 'profiles', 'compose.yaml'],
                                check=True, capture_output=True).stdout.decode().split('\0')
        for name in filter(None, listed):
            target = repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, target)
        shutil.copy2(repo / 'infra/operator/benchmark-run', repo / 'infra/operator/benchmark-run-real')
        (repo / 'infra/operator/benchmark-run').write_text(SHIM)
        git(repo, 'init', '-q')
        git(repo, 'add', '-A')
        git(repo, 'commit', '-qm', 'copy')
        with redirect_stdout(StringIO()):
            for task in TASKS:
                assert bench_tests.program.main(['--state', str(cls.shared / 'bench'), 'approve',
                                                 str(bench_tests.DEV / task)]) == 0

    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo, self.bench, self.home = self.work / 'repo', self.work / 'bench', self.work / 'fake'
        shutil.copytree(self.shared / 'repo', self.repo)
        shutil.copytree(self.shared / 'bench', self.bench)
        binaries = self.home / 'bin'
        binaries.mkdir(parents=True)
        files = tuple(program.PROMPT_FILES) + tuple(program.GATE_FILES)
        for name, body in (('docker', f'program_files = {files!r}\n{DOCKER}'), ('cursor-agent', AGENT)):
            (binaries / name).write_text(f'#!{sys.executable}\n{body}')
            (binaries / name).chmod(0o755)
        for name, body in bench_tests.TOOLS.items():
            body = body.replace("'bench-1_city-data'", "value['--project'] + '_city-data'")
            (self.home / f'{name.lower()}.py').write_text(bench_tests.FAKE_TOOL + body)
        (self.home / 'snapshot.sh').write_text(f'exec {sys.executable} {self.home / "snapshot.py"} "$@"\n')
        self.enterContext(patch.object(program, 'ROOT', self.repo))
        self.enterContext(patch.dict(os.environ, {
            'FAKE': str(self.home), 'BENCH': str(self.bench), 'TESTS': str(ROOT / 'infra/tests'),
            'PYTHONDONTWRITEBYTECODE': '1', 'PATH': f'{binaries}:{os.environ["PATH"]}'}))
        self.addCleanup(os.umask, os.umask(0o022))
        self.fake = {
            'broken': [], 'projects': {}, 'runs': {}, 'foreign': [], 'scenario': {}, 'launches': [], 'prepared': 0,
            'image': IMAGE, 'image_asked': IMAGE, 'cli': '2027.01.02-abc', 'content': '', 'missing': [], 'markers': [],
            'secret': SECRET, 'pay_as_you_go': 'disabled', 'used': [10, 1], 'burn': [1, 0], 'chain': None,
            'uploaded': None, 'running': False, 'volume_created': '2027-01-02T00:00:00Z', 'snapshot': 'ok',
            'snapshot_manifest': {}, 'export': 'ok', 'export_receipt': {}, 'lineage': 'ok', 'lineage_verdict': {},
            'commands': {}, 'oracle': 'pass', 'oracle_verdict': {}, 'oracle_exit': None, 'kill_driver': False}
        self.use_profile(PROFILE)
        self.clock, self.reset, self.refresh = EPOCH, RESET, True
        self.set_clock(EPOCH)
        self.state = self.work / 'state'
        self.ledger = self.work / 'ledger.json'
        self.quota = self.home / 'quota.json'

    def use_profile(self, name):
        text = (ROOT / f'profiles/{name}.json').read_text()
        model = json.loads(text)['provider']['option_defaults']['model']
        self.write(profile_text=text, identity={
            'profile': name, 'profile_schema_version': 2, 'provider': 'cursor',
            'profile_sha256': hashlib.sha256(text.encode()).hexdigest(), 'requested_model': model,
            'superpowers_revision': '2' * 40})

    # The fakes' state and time

    def write(self, **changes):
        path = self.home / 'state.json'
        if path.exists():
            self.fake = json.loads(path.read_text())
        self.fake.update(changes)
        path.write_text(json.dumps(self.fake))

    def read(self):
        self.fake = json.loads((self.home / 'state.json').read_text())
        return self.fake

    def set_clock(self, value):
        (self.home / 'now').write_text(str(float(value)))

    def now(self):
        value = float((self.home / 'now').read_text()) + 1
        self.set_clock(value)
        return value

    def sleep(self, seconds):
        self.set_clock(float((self.home / 'now').read_text()) + seconds)

    def reading(self, fetched):
        own, third = self.read()['used']
        self.quota.write_text(json.dumps({'usageByProvider': {'cursor': {
            'fetchedAt': fetched * 1000, 'primary': {'usedPercent': own, 'resetAt': self.reset * 1000},
            'secondary': {'usedPercent': third, 'resetAt': self.reset * 1000}}}}))

    # The command

    def call(self, *args):
        out = StringIO()
        # Simulate a separate dashboard refresh at entry and when another run has finished, not on clock reads.
        last_done = None
        next_action = program.Loop.next_action

        def dashboard(loop):
            nonlocal last_done
            done = tuple(row.get('done') for row in loop.records().values() if row.get('done'))
            if self.refresh and done != last_done:
                self.reading(self.now())
                last_done = done
            return next_action(loop)

        if self.refresh:
            self.reading(self.now())
        with redirect_stdout(out), patch.object(program.Loop, 'next_action', dashboard):
            status = program.main([str(arg) for arg in args], now=self.now, sleep=self.sleep)
        self.assertNotIn(SECRET, out.getvalue())
        return status, out.getvalue()

    def expect(self, status, *args, says=''):
        got, out = self.call(*args)
        self.assertEqual(got, status, out)
        self.assertIn(says, out)
        return out

    def run_loop(self, status, says=''):
        return self.expect(status, 'run', self.state, says=says)

    def init_args(self, *more):
        return ['init', self.state, '--login-volume', 'login-volume', '--context', 'test-context',
                '--repo', self.repo, '--benchmark-state', self.bench, '--quota-file', self.quota, *more]

    def template(self, out, status=0, says='', caps=()):
        """The template, from a container of its own that exists only for this."""
        self.write(projects={**self.read()['projects'], 'e0-measure': {'running': True, 'login': True, 'started': ''}})
        units = self.work / 'chosen.json'
        units.write_text(json.dumps([unit for unit in program.units_of(self.repo) if unit['id'] in TASKS]))
        result = self.expect(status, 'template', '--container', hashlib.sha256(b'e0-measure').hexdigest(),
                             '--context', 'test-context', '--repo', self.repo, '--units', units, '--out', out,
                             '--id', 'E0-test', '--question', 'q', '--decision', 'd', '--task-set', 'dev-test',
                             '--seed', 7, *caps, says=says)
        projects = self.read()['projects']
        projects.pop('e0-measure')
        self.write(projects=projects)
        return result

    def register(self, *more, init_status=0, says=''):
        out = self.repo / 'docs/experiments/E0-test.json'
        self.template(out)
        units = out.with_name('E0-test.units.json')
        observed = self.work / 'registration-observed.json'
        # The analyzer's own check of the template's output.
        reg = json.loads(out.read_text())
        observed.write_text(json.dumps(program.contract.expected_fingerprint(reg)))
        git(self.repo, 'add', 'docs')
        git(self.repo, 'commit', '-qm', 'register')
        subprocess.run([sys.executable, '-I', str(self.repo / 'infra/pilot-telemetry/experiment.py'), 'init', 'E0-test',
                        str(self.ledger), '--units', str(units), '--observed', str(observed)], check=True)
        self.units = units
        args = self.registered_init(*more)
        if init_status != 0:
            args.remove('--confirm-same-account')
        self.expect(init_status, *args, says=says)

    def registered_init(self, *more):
        return self.init_args('--registration', 'E0-test', '--ledger', self.ledger, '--units', self.units,
                             '--confirm-same-account', *more)

    def events(self, kind=None):
        events = json.loads(self.ledger.read_text())['events']
        return [event for event in events if kind in (None, event['event'])]

    def record(self, key='s01'):
        return json.loads((self.state / 'runs' / key / 'record.json').read_text())

    def analyze(self):
        done = subprocess.run([sys.executable, '-I', str(self.repo / 'infra/pilot-telemetry/experiment.py'), 'analyze',
                               'E0-test', str(self.ledger)], check=True, capture_output=True)
        return json.loads(done.stdout)

    def finish(self, idle=True):
        """Go on through every block and verdict to the end of the schedule."""
        for _ in range(40):
            status, out = self.call('run', self.state)
            if status == program.DONE:
                return out
            self.assertEqual(status, program.ATTEST, out)
            self.expect(0, 'attest', self.state, *(['--idle', 'nothing else ran'] if idle else []))
        self.fail('the schedule never ended')

    def launched_once(self):
        launches = self.read()['launches']
        self.assertEqual(len(launches), len(set(launches)), launches)
        return launches


class CleanPath(Case):
    def test_the_whole_schedule(self):
        self.register()
        SEALED.clear()
        out = self.finish()
        report = self.analyze()
        self.assertIsNone(report['next'])
        runs = self.events('run')
        self.assertEqual([event['status'] for event in runs], ['ok'] * 8)
        self.assertEqual(len(self.events('oracle')), 8)
        self.assertEqual({event['idle'] for event in self.events('quota')}, {True})
        self.assertEqual(len(self.launched_once()), 8)
        # The same task ends in the same candidate in both of its runs; each verdict is of its own run.
        candidates = [event['data']['manifest']['ledger'][-1]['commit'] for event in runs]
        self.assertEqual(len(set(candidates)), 4)
        self.assertEqual([p['running'] for p in self.read()['projects'].values()], [False] * 8)
        self.assertIn('nothing more is due', out)
        self.assertEqual(SEALED, [])
        # Each block burned one point per run of Cursor's own pool, and none of the other.
        report = self.expect(0, 'report', self.state)
        blocks = len(self.events('quota'))
        self.assertIn(f"Cursor's own pool: {8 - blocks} to {8 + blocks} points", report)
        self.assertIn('third-party pool: 0 to', report)
        self.assertNotIn('not ruled out', report)
        for block in self.events('quota'):
            self.assertLess(block['before']['captured_at'], block['after']['captured_at'])

    def test_without_attestation_idle_is_false_and_a_failed_verdict_is_recorded(self):
        self.register()
        self.write(oracle='fail')
        self.finish(idle=False)
        self.assertEqual({event['verdict'] for event in self.events('oracle')}, {'fail'})
        self.assertEqual({event['idle'] for event in self.events('quota')}, {False})
        self.assertIn('other account use was not ruled out', self.expect(0, 'report', self.state))

    def test_a_reading_of_100_is_not_measured(self):
        self.register()
        self.run_loop(program.ATTEST)
        self.expect(0, 'attest', self.state)
        self.run_loop(program.ATTEST)
        path = self.state / 'quota/2/after.json'
        reading = json.loads(path.read_text())
        reading['third_party']['usedPercent'] = 100
        path.write_text(json.dumps(reading))
        # One block is not in the ledger yet, and then it is but unusable. Neither figure covers the window.
        self.assertIn('third-party pool: not measured', self.expect(0, 'report', self.state))
        self.expect(0, 'attest', self.state)
        report = self.expect(0, 'report', self.state)
        self.assertIn('third-party pool: not measured', report)
        self.assertIn("Cursor's own pool: 6 to 10 points", report)


class Interrupted(Case):
    """The process dies before or after each step, and the next `run` goes on or stops; it never launches twice."""

    STEPS = ('check_quota', 'record_for', 'prepare_factory', 'copy_login', 'measure', 'prepare_run', 'launch', 'wait',
             'audit', 'collect', 'score', 'record_run', 'record', 'finish', 'close_block', 'record_oracle')

    def die(self, owner, name, when):
        real, fired = getattr(owner, name), []

        def dying(*args, **kwargs):
            if fired:
                return real(*args, **kwargs)
            fired.append(True)
            if when == 'before':
                raise Killed
            real(*args, **kwargs)
            raise Killed

        return patch.object(owner, name, dying), fired

    def through(self, fired, whole):
        """Go on, whatever dies once on the way, to the end of the block in which it died or of the schedule."""
        for _ in range(60):
            try:
                status, out = self.call('run', self.state)
                if status != program.ATTEST or (fired and not whole):
                    return status, out
                self.expect(0, 'attest', self.state)
            except Killed:
                pass
        self.fail('no end')

    def test_each_step(self):
        self.register()
        shutil.copytree(self.work, self.shared / 'start', dirs_exist_ok=True, symlinks=True)
        targets = [(program.Loop, step) for step in self.STEPS] + [(program.Docker, 'stop')]
        for owner, step in targets:
            for when in ('before', 'after'):
                with self.subTest(step=step, when=when):
                    shutil.rmtree(self.work)
                    shutil.copytree(self.shared / 'start', self.work, symlinks=True)
                    dying, fired = self.die(owner, step, when)
                    whole = step == 'record_oracle'  # Verdicts are recorded after the last run.
                    with dying:
                        status, out = self.through(fired, whole)
                    self.assertTrue(fired, f'{step} never ran: {out}')
                    self.assertEqual(status, program.DONE if whole else program.ATTEST, out)
                    launches = len(self.launched_once())
                    self.assertEqual(launches, 8 if whole else 4)
                    self.assertEqual(len(self.events('run')), launches)
                    self.assertEqual(len(self.events('oracle')), 8 if whole else 0)
        shutil.rmtree(self.shared / 'start')

    def test_around_the_launch_command(self):
        """Between the marker and the saved output there is nothing to go on with."""
        self.register()
        real = program.command
        for when in ('before', 'after'):
            with self.subTest(when=when):
                def dying(*argv, **kwargs):
                    if argv[-3:-1] != ('pilot-run', 'launch'):
                        return real(*argv, **kwargs)
                    if when == 'after':
                        real(*argv, **kwargs)
                    raise Killed

                with patch.object(program, 'command', dying), self.assertRaises(Killed):
                    self.call('run', self.state)
                launches = len(self.read()['launches'])
                for _ in range(2):
                    self.run_loop(program.PAUSED, says='Never launch it')
                self.assertEqual(len(self.read()['launches']), launches)
                key = sorted(path.parent.name for path in self.state.glob('runs/*/record.json'))[-1]
                self.expect(0, 'settle', self.state, '--end', 'infra', '--cause', 'controller', '--reason', 'killed')
                self.assertTrue(self.record(key)['done'])
                self.assertEqual(self.events('run')[-1]['status'], 'infra')


class Pauses(Case):
    def setUp(self):
        super().setUp()
        self.register()
        self.first = self.analyze()['next']['unit']

    def settle(self, end, *more, status=0, says=''):
        return self.expect(status, 'settle', self.state, '--end', end, '--reason', 'seen', *more, says=says)

    def scenario(self, **values):
        self.write(scenario={self.first: values})

    def nothing_recorded(self):
        self.assertEqual(self.events(), [])

    def test_a_failed_launch_is_never_repeated_and_the_retry_is_a_new_factory(self):
        self.scenario(launch='fail')
        self.run_loop(program.PAUSED, says='guard held; no pilot dispatched')
        self.assertIn(b'guard held; no pilot dispatched', (self.state / 'runs/s01/launch.failed.txt').read_bytes())
        self.run_loop(program.PAUSED)
        self.assertEqual(len(self.read()['launches']), 1)
        self.settle('infra', '--cause', 'controller')
        self.assertEqual((self.events('run')[0]['status'], self.analyze()['next']['retry']), ('infra', True))
        self.write(scenario={})
        self.run_loop(program.ATTEST)
        retry = self.record('s01-r')
        self.assertTrue(retry['project'].endswith('-s01-r'))
        self.assertNotEqual(retry['run'], self.record()['run'])

    def test_a_launch_that_failed_after_it_said_everything_still_pauses(self):
        self.scenario(launch='fail after')
        self.run_loop(program.PAUSED, says='pilot-run launch exited 1')
        self.nothing_recorded()

    def test_a_launch_command_that_never_came_back_pauses(self):
        real = program.command

        def hung(*argv, **kwargs):
            if argv[-3:-1] == ('pilot-run', 'launch'):
                raise program.Refuse('pilot-run launch did not run')
            return real(*argv, **kwargs)

        with patch.object(program, 'command', hung):
            self.run_loop(program.PAUSED, says='It may have launched')

    def test_5400_seconds_is_in_time_and_5401_is_late(self):
        self.scenario(seconds=5401)
        self.run_loop(program.PAUSED, says='late: 5401 seconds')
        self.settle('gates_passed', status=program.REFUSED, says='benchmark-run collect failed')
        self.nothing_recorded()
        self.settle('timeout')
        self.assertEqual(self.events('run')[0]['data']['end'], 'timeout')
        second = self.analyze()['next']['unit']
        self.write(scenario={second: {'seconds': 5400}})
        self.run_loop(program.ATTEST)
        self.assertEqual(self.events('run')[1]['data']['wall_seconds'], 5400)
        self.assertEqual(self.events('run')[1]['data']['end'], 'gates_passed')

    def test_a_failed_workflow_is_for_a_person_and_the_wrong_end_is_refused(self):
        self.scenario(outcome='fail')
        self.run_loop(program.PAUSED, says='closed as fail')
        self.settle('blocked', status=program.REFUSED)
        self.assertNotIn('decision', self.record())
        self.assertIn('blocked', self.record()['notes'][-1]['what'])
        self.settle('gates_passed', status=program.REFUSED)
        self.nothing_recorded()
        self.settle('capped')
        data = self.events('run')[0]['data']
        self.assertEqual((data['end'], data['hygiene']), ('capped', ['test_edits']))

    def test_a_held_guard(self):
        self.write(markers=[{'guard': 'inflight'}, {'guard': 'hold', 'id': 'x', 'class': 'exit'}])
        self.run_loop(program.REFUSED, says='is not clear')
        self.assertEqual(self.read()['launches'], [])
        self.write(markers=[])
        self.scenario(open=True)
        real = program.Loop.guard_trouble
        with patch.object(program.Loop, 'guard_trouble', lambda loop, c: (self.write(
                markers=[{'guard': 'hold', 'id': 'x'}]), real(loop, c))[1]):
            self.run_loop(program.PAUSED, says='the guard is not clear')
        self.write(markers=[])
        self.run_loop(program.PAUSED, says='the guard is not clear')

    def test_an_overdue_workflow_is_cancelled_only_by_a_person_and_only_past_the_limit(self):
        self.scenario(open=True)
        self.run_loop(program.PAUSED, says='It is open: cancel')
        self.assertTrue(self.read()['projects'][self.record()['project']].get('suspended'))
        self.settle('timeout', status=program.REFUSED, says='the workflow is open')
        self.assertNotIn('audited', self.record())
        started = self.read()['runs'][self.record()['run']]['workflow']['created_at']
        self.set_clock(program.moment(started) + 5400 + 30)
        self.expect(program.REFUSED, 'cancel', self.state, '--reason', 'slow', says='cancel only after')
        self.set_clock(program.moment(started) + 5400 + 90)
        self.expect(0, 'cancel', self.state, '--reason', 'slow')
        self.expect(program.REFUSED, 'cancel', self.state, '--reason', 'again', says='closed')
        self.settle('timeout')
        self.assertEqual(self.events('run')[0]['data']['end'], 'timeout')

    def test_wait_polls_until_closed_and_uses_the_workflow_time(self):
        self.scenario(open=True, close_after=1270)
        self.run_loop(program.ATTEST)
        self.assertEqual(self.read()['runs'][self.record()['run']]['waits'], 2)
        self.assertEqual(self.events('run')[0]['data']['wall_seconds'], 1270)

    def test_a_wait_read_error_suspends_dispatch(self):
        self.scenario(open=True)
        with patch.object(program.Loop, 'workflow', side_effect=program.Refuse('cannot read workflow')):
            self.run_loop(program.PAUSED, says='cannot read workflow')
        self.assertTrue(self.read()['projects'][self.record()['project']].get('suspended'))

    def test_a_pilot_wait_failure_suspends_dispatch(self):
        self.scenario(open=True, close_after=1270, wait_failure=True)
        self.run_loop(program.PAUSED, says='pilot-run wait failed with status 3')
        self.assertTrue(self.read()['projects'][self.record()['project']].get('suspended'))

    def test_clear_audit_requires_a_waiting_audit(self):
        self.scenario(launch='fail')
        self.run_loop(program.PAUSED)
        self.expect(program.REFUSED, 'clear-audit', self.state, '--reason', 'reviewed', says='no audit')
        self.assertNotIn('audit_cleared', self.record())

    def test_resuming_an_interrupted_exclusion_uses_its_receipt(self):
        real = program.Loop.record_run

        def die(loop, *args):
            real(loop, *args)
            raise Killed

        for end in ('infra', 'contaminated'):
            with self.subTest(end=end):
                slot = self.analyze()['next']
                self.write(scenario={slot['unit']: {'launch': 'fail'}})
                self.run_loop(program.PAUSED)
                extra = ('--cause', 'controller') if end == 'infra' else ()
                with patch.object(program.Loop, 'record_run', die), self.assertRaises(Killed):
                    self.settle(end, *extra)
                count = len(self.events('run'))
                self.settle(end, *extra, status=program.REFUSED, says='only cleanup')
                self.assertEqual(len(self.events('run')), count)
                self.assertTrue(self.record('s01-r' if slot['retry'] else 's01')['done'])

    def test_infrastructure_cannot_replace_a_gate_failure(self):
        self.scenario(outcome='fail')
        self.run_loop(program.PAUSED, says='closed as fail')
        self.settle('infra', '--cause', 'controller', status=program.REFUSED, says='gates already')
        self.nothing_recorded()

    def test_blocked_last_attempt_takes_precedence_over_a_lost_gate(self):
        self.scenario(outcome='fail')
        self.run_loop(program.PAUSED, says='closed as fail')
        runs = self.read()['runs']
        run = runs[self.record()['run']]
        rows = [json.loads(line) for line in run['ledger'].splitlines()]
        verdicts = [row for row in rows if row['type'] == 'verdict']
        for row, check in zip(verdicts, ('gate:missing-verdict', 'worker:blocked')):
            row.update(check=check, commit=None)
        identity = {key: rows[0][key] for key in ('run', 'profile', 'config_sha256', 'plan_sha256')}
        run['ledger'] = bench_tests.with_digests([row for row in rows if row['type'] != 'judging'], identity)
        self.write(runs=runs)
        self.settle('infra', '--cause', 'controller', status=program.REFUSED, says='gates already failed')
        self.assertNotIn('decision', self.record())
        self.nothing_recorded()

    def test_infrastructure_cannot_replace_a_gate_pass(self):
        with patch.object(program.Loop, 'audit', side_effect=program.Pause('before audit')):
            self.run_loop(program.PAUSED)
        self.settle('infra', '--cause', 'docker', status=program.REFUSED, says='gates already')
        self.nothing_recorded()

    def outage(self, at, **expected):
        return self.settle('infra', '--cause', 'docker', '--outage-started-at', program.utc(at), **expected)

    def workflow_times(self):
        flow = self.read()['runs'][self.record()['run']]['workflow']
        return program.moment(flow['created_at']), program.moment(flow['closed_at']) if flow['closed_at'] else None

    def test_outage_before_closure_allows_infrastructure_on_an_open_run(self):
        self.scenario(open=True)
        self.run_loop(program.PAUSED, says='It is open')
        start, _ = self.workflow_times()
        self.outage(start + 60)
        self.assertEqual(self.events('run')[0]['data']['reason'], 'docker')
        self.assertEqual(self.record()['decision'], {'end': 'infra', 'reason': 'seen', 'cause': 'docker',
                                                     'outage_started_at': program.utc(start + 60)})
        self.assertTrue(self.record()['closure_checked'])
        self.assertTrue(self.record()['operator_attests_containment'])

    def test_outage_before_closure_takes_precedence_over_a_late_pass(self):
        self.scenario(seconds=9395)
        self.run_loop(program.PAUSED, says='late: 9395 seconds')
        start, end = self.workflow_times()
        self.assertEqual(end - start, 9395)
        self.settle('infra', '--cause', 'docker', status=program.REFUSED, says='already closed late')
        self.outage(start + 240)
        self.assertEqual(self.events('run')[0]['status'], 'infra')
        self.assertNotIn('scored', self.record())

    def test_outage_at_or_after_closure_does_not_replace_the_end(self):
        self.scenario(seconds=9395)
        self.run_loop(program.PAUSED)
        _, end = self.workflow_times()
        self.sleep(120)
        for at in (end, end + 30):
            with self.subTest(at=at):
                self.outage(at, status=program.REFUSED, says='the workflow already closed before or at the outage')
        self.nothing_recorded()

    def test_outage_time_must_be_utc_after_launch_and_not_in_the_future(self):
        self.scenario(open=True)
        self.run_loop(program.PAUSED)
        start, _ = self.workflow_times()
        for at, says in ((start - 1, 'predates the workflow'), (self.now() + 180, 'is in the future')):
            with self.subTest(at=at):
                self.outage(at, status=program.REFUSED, says=says)
        self.settle('infra', '--cause', 'docker', '--outage-started-at', '2027-01-02T18:00:00+02:00',
                    status=program.REFUSED, says='UTC timestamp')
        self.settle('infra', '--cause', 'controller', '--outage-started-at', program.utc(start + 1),
                    status=program.REFUSED, says='only for infra with cause docker')
        self.nothing_recorded()

    def test_outage_never_discards_a_scored_run(self):
        with patch.object(program.Loop, 'record_run', side_effect=program.Refuse('stop here')):
            self.run_loop(program.PAUSED)
        start, _ = self.workflow_times()
        self.outage(start + 30, status=program.REFUSED, says='a scored run')
        self.nothing_recorded()

    def test_outage_notes_unreadable_workflow(self):
        self.scenario(open=True)
        self.run_loop(program.PAUSED)
        started = program.moment(self.record()['launch_intent'])
        self.write(broken=['show'])
        self.outage(started - 1, status=program.REFUSED, says='predates the workflow')
        self.outage(started + 10)
        self.assertEqual(self.events('run')[0]['status'], 'infra')
        self.assertFalse(self.record()['closure_checked'])

    def test_contamination_after_a_gate_pass_is_collected_as_such_and_never_scored(self):
        self.scenario(tools=[{'type': 'tool_use', 'name': 'Shell',
                              'input': {'command': 'curl https://raw.githubusercontent.com/x'}}])
        self.run_loop(program.PAUSED, says='transcript audit')
        self.assertIsNone(self.record().get('collected'))
        self.settle('contaminated')
        self.assertEqual(self.events('run')[0]['status'], 'contaminated')
        self.assertFalse((self.bench / 'sealed' / self.record()['run']).exists())

    def test_a_false_hit_is_cleared_by_a_person(self):
        self.scenario(tools=[{'type': 'tool_use', 'name': 'Read', 'input': {'path': '/etc/hosts'}}])
        self.run_loop(program.PAUSED, says='transcript audit')
        self.run_loop(program.PAUSED)
        self.write(scenario={})
        self.expect(program.ATTEST, 'clear-audit', self.state, '--reason', 'read of the hosts file')
        self.assertEqual(self.events('run')[0]['status'], 'ok')

    def test_a_missing_transcript_is_incomplete_coverage(self):
        self.scenario(no_transcript=True)
        self.run_loop(program.PAUSED, says='1 gaps in coverage')
        self.nothing_recorded()

    def test_settle_audits_a_run_that_was_not_audited(self):
        self.scenario(tools=[{'type': 'tool_use', 'name': 'WebSearch', 'input': {'q': 'x'}}])
        with patch.object(program.Loop, 'wait', side_effect=KeyError('hiccup')):
            self.run_loop(program.PAUSED, says='hiccup')
        self.settle('gates_passed', status=program.PAUSED, says='transcript audit')
        self.nothing_recorded()
        self.assertIsNone(self.record().get('collected'))

    def test_a_torn_last_line_is_dropped_and_a_damaged_line_is_not(self):
        self.scenario(tail='{"type":"lau')
        self.run_loop(program.ATTEST)
        self.assertEqual(self.events('run')[0]['status'], 'ok')
        second = self.analyze()['next']
        self.assertEqual(second['event'], 'quota')

    def test_a_damaged_ledger_line(self):
        self.scenario(tail='{"type":"lau\n')
        self.run_loop(program.PAUSED, says='ledger is not sound')
        self.settle('gates_passed', status=program.REFUSED)
        self.nothing_recorded()

    def test_a_swapped_changed_or_reused_receipt(self):
        with patch.object(program.Loop, 'record_run', side_effect=program.Refuse('stop here')):
            self.run_loop(program.PAUSED)
        run = self.record()['run']
        receipt = self.bench / 'runs' / run / 'receipt.json'
        true = receipt.read_text()
        for name, change in (('run', 'run-Other'), ('task', 'D9'), ('experiment', 'E9'), ('wall_limit_seconds', 9000),
                             ('candidate', 'f' * 40)):
            with self.subTest(changed=name):
                receipt.write_text(json.dumps({**json.loads(true), name: change}))
                self.settle('gates_passed', status=program.REFUSED, says='not the one that collect wrote')
                # With the record's hash of it changed along, each field is still checked.
                record = self.record()
                path = self.state / 'runs/s01/record.json'
                path.write_text(json.dumps({**record, 'receipt_sha256': hashlib.sha256(receipt.read_bytes()).hexdigest()}))
                out = self.settle('gates_passed', status=program.REFUSED)
                self.assertNotIn('not the one that collect wrote', out)
                path.write_text(json.dumps(record))
        self.nothing_recorded()
        receipt.write_text(true)
        approval = self.bench / 'runs' / run / 'approval.json'
        real = approval.read_text()
        approval.write_text(json.dumps({**json.loads(real), 'project': 'gascity-e0-other'}))
        self.settle('gates_passed', status=program.REFUSED, says='another project')
        approval.write_text(real)
        evidence = self.bench / 'runs' / run / 'collect.1/ledger.jsonl'
        kept = evidence.read_bytes()
        evidence.write_bytes(kept + b'x')
        self.settle('gates_passed', status=program.REFUSED, says='changed after collect')
        evidence.write_bytes(kept)
        record = self.record()
        with patch.object(program.Loop, 'recorded', return_value=False):
            self.settle('gates_passed')
            (self.state / 'runs/s01/record.json').write_text(json.dumps(record))
            self.settle('gates_passed', status=program.REFUSED)
        self.assertEqual(len(self.events('run')), 1)

    def test_the_event_is_built_only_from_what_agrees(self):
        with patch.object(program.Loop, 'record_run', side_effect=program.Refuse('stop here')):
            self.run_loop(program.PAUSED)
        loop = program.Loop(self.state, now=self.now)
        record, action = self.record(), self.analyze()['next']
        ok = {'status': 'ok'}
        self.assertEqual(loop.run_event(record, action, ok)['status'], 'ok')

        def refuses(says, record=record, action=action, settled=ok):
            with self.assertRaisesRegex(program.Refuse, says):
                loop.run_event(record, action, settled)

        refuses('another run', action={**action, 'unit': 'D9'})
        refuses('another run', action={**action, 'number': 2})
        refuses('another run', action={**action, 'retry': True})
        refuses('only a run collected as contaminated', settled={'status': 'contaminated'})
        refuses('only a run collected as infra', settled={'status': 'infra', 'cause': 'docker'})
        refuses('no infra receipt', record={**record, 'scored': False},
                settled={'status': 'infra', 'cause': 'oracle'})
        refuses('oracle has not run', record={**record, 'scored': False})
        refuses('another profile', record={**record, 'profile': 'other'})
        refuses('other tool versions', record={**record, 'gas_city': '9.9'})
        refuses('another end', record={**record, 'collected': 'blocked'})
        approval = self.bench / 'runs' / record['run'] / 'approval.json'
        receipt = approval.with_name('receipt.json')
        original, real = receipt.read_bytes(), approval.read_text()
        true = json.loads(original)

        def rewritten(says, **change):
            receipt.write_text(json.dumps({**true, **change}))
            refuses(says, record={**record, 'receipt_sha256': hashlib.sha256(receipt.read_bytes()).hexdigest()})

        rewritten('not the last accepted commit', candidate='f' * 40)
        rewritten('changed after collect', files={'sealed/x': 'f' * 64})
        approval.write_text(json.dumps({**json.loads(real), 'tools': {'gas_city': '1.5.1', 'worker_cli': 'other'}}))
        rewritten('other tool versions',
                  files={**true['files'], 'approval.json': hashlib.sha256(approval.read_bytes()).hexdigest()})
        approval.write_text(real)
        receipt.write_bytes(original)
        for seen in ({'manifest': {'run_id': record['run']}}, {'receipt_sha256': record['receipt_sha256']}):
            with patch.object(loop, 'ledger', return_value={'events': [{'data': seen}]}):
                refuses('already in the ledger')
        with self.assertRaisesRegex(program.Refuse, 'in another slot'):
            with patch.object(loop, 'ledger', return_value={'events': [
                    {'event': 'run', 'slot': 7, 'data': {'manifest': {'run_id': record['run']}}}]}):
                loop.recorded(record)

    def test_an_event_in_the_ledger_is_not_recorded_again(self):
        real = program.Loop.record_run

        def dying(*args):
            real(*args)
            raise Killed

        with patch.object(program.Loop, 'record_run', dying), self.assertRaises(Killed):
            self.call('run', self.state)
        self.run_loop(program.ATTEST)
        self.assertEqual(len(self.events('run')), len(self.launched_once()))

    def test_what_settle_and_stop_refuse(self):
        self.scenario(launch='fail')
        self.run_loop(program.PAUSED)
        self.settle('infra', status=program.REFUSED, says='takes --cause')
        self.settle('capped', '--cause', 'docker', status=program.REFUSED, says='takes --cause')
        self.expect(program.REFUSED, 'settle', self.state, '--end', 'capped', '--reason', ' ', says='write the reason')
        self.settle('infra', '--cause', 'oracle', status=program.REFUSED, says='no infra receipt')
        self.expect(program.REFUSED, 'stop', self.state, '--reason', 'quota', '--evidence', ' ', says='evidence')
        self.expect(program.REFUSED, 'attest', self.state, says='no block is waiting')
        self.nothing_recorded()

    def test_collect_must_answer_for_this_run_and_end(self):
        real = program.Loop.benchmark

        def other(loop, *args, **kwargs):
            status, answer, errors = real(loop, *args, **kwargs)
            return status, {**answer, 'run': 'run-Other'} if args[0] == 'collect' else answer, errors

        with patch.object(program.Loop, 'benchmark', other):
            self.run_loop(program.PAUSED, says='collect answered for another run')
        self.nothing_recorded()

    def test_an_oracle_without_an_answer_and_an_infra_answer(self):
        self.write(oracle='silent', oracle_exit=3)
        self.run_loop(program.PAUSED, says='reconcile')
        self.run_loop(program.PAUSED)
        self.nothing_recorded()
        self.write(oracle='infra', oracle_exit=None)
        self.expect(program.REFUSED, 'reconcile', self.state, '--reason', 'no output', says='infra')
        sha = self.record()['oracle_infra_sha256']
        self.settle('infra', '--cause', 'oracle')
        self.assertEqual(self.events('run')[0]['data'], {'reason': 'oracle', 'receipt_sha256': sha})

    def test_reconcile_goes_on_after_a_silent_oracle(self):
        self.write(oracle='silent', oracle_exit=3)
        self.run_loop(program.PAUSED)
        self.write(oracle='pass', oracle_exit=None)
        self.expect(program.ATTEST, 'reconcile', self.state, '--reason', 'the host was out of disk')
        self.assertEqual(self.events('run')[0]['status'], 'ok')

    def drift(self):
        path = self.repo / 'compose.yaml'
        self.addCleanup(path.write_bytes, path.read_bytes())
        path.write_bytes(path.read_bytes() + b'\n# drift\n')

    def test_cached_score_cannot_borrow_the_restored_checkout(self):
        with patch.object(program.Loop, 'score', side_effect=Killed), self.assertRaises(Killed):
            self.call('run', self.state)
        path = self.repo / 'infra/oracle/bench.py'
        saved = path.read_bytes()
        path.write_bytes(saved + b'\n# another scorer\n')
        loop = program.Loop(self.state)
        _, direct, _ = loop.benchmark('score', self.record()['run'])
        path.write_bytes(saved)
        self.assertEqual(direct['oracle'], 'ran')
        self.settle('gates_passed', status=program.REFUSED, says='frozen input')
        self.assertNotIn('scored', self.record())
        self.nothing_recorded()

    def test_busy_resume_cannot_lose_detached_scorer_provenance(self):
        with patch.object(program.Loop, 'score', side_effect=Killed), self.assertRaises(Killed):
            self.call('run', self.state)
        oracle = self.home / 'oracle.py'
        oracle.write_text(oracle.read_text().replace("result = state['oracle']", """
(home / 'scoring').touch()
while not (home / 'release').exists(): time.sleep(.02)
result = state['oracle']"""))
        path = self.repo / 'compose.yaml'
        saved = path.read_bytes()
        with subprocess.Popen([sys.executable, '-I', self.repo / 'infra/operator/benchmark-run', '--state',
                               self.bench, 'score', self.record()['run']], start_new_session=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as scorer:
            try:
                deadline = time.monotonic() + 30
                while not (self.home / 'scoring').exists():
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.02)
                self.run_loop(program.PAUSED, says='another benchmark-run is using the state directory')
                path.write_bytes(saved + b'\n# changed during scoring\n')
            finally:
                (self.home / 'release').touch()
            out, errors = scorer.communicate(timeout=30)
        path.write_bytes(saved)
        self.assertEqual((scorer.returncode, out), (3, b''), errors)
        self.settle('gates_passed', status=program.REFUSED, says='inputs')
        self.nothing_recorded()

    def test_infra_decision_refuses_reconciliation_before_ledger_write(self):
        self.write(oracle='infra')
        self.run_loop(program.PAUSED)
        sha = self.record()['oracle_infra_sha256']
        with patch.object(program.Loop, 'record_run', side_effect=Killed), self.assertRaises(Killed):
            self.settle('infra', '--cause', 'oracle')
        self.write(oracle='pass')
        self.run_loop(program.REFUSED, says='decision')
        self.expect(program.REFUSED, 'reconcile', self.state, '--reason', 'retry', says='decision')
        self.assertEqual(self.record()['oracle_infra_sha256'], sha)
        self.settle('infra', '--cause', 'oracle')
        self.assertEqual(self.events('run')[0]['data']['receipt_sha256'], sha)

    def test_a_newer_direct_score_invalidates_old_infra(self):
        self.write(oracle='infra')
        self.run_loop(program.PAUSED)
        self.write(oracle='pass')
        loop = program.Loop(self.state)
        loop.benchmark('score', self.record()['run'], '--reconcile', 'direct retry')
        self.settle('infra', '--cause', 'oracle', status=program.REFUSED, says='no infra receipt')
        self.assertNotIn('decision', self.record())
        self.assertNotIn('oracle_disposition', self.record())
        self.nothing_recorded()

    def test_no_result_without_registered_inputs_enters_the_run_or_reveal(self):
        with patch.object(program.Loop, 'collect', side_effect=Killed), self.assertRaises(Killed):
            self.call('run', self.state)
        loop = program.Loop(self.state)
        record = self.record()
        directory = loop.run_directory(record)
        _, receipt, _ = loop.benchmark('collect', record['run'], '--end', 'gates_passed')
        with patch.object(loop, 'benchmark', return_value=(0, {**receipt, 'inputs_sha256': None}, b'')):
            with self.assertRaisesRegex(program.Refuse, 'frozen input'):
                loop.collect(record, 'gates_passed')
        loop.collect(record, 'gates_passed')
        path = directory / 'receipt.json'
        saved = path.read_bytes()
        bad = json.loads(saved)
        del bad['inputs_sha256']
        path.write_text(json.dumps(bad))
        with patch.object(loop, 'benchmark', side_effect=AssertionError('used an unbound receipt')) as benchmark, \
                self.assertRaisesRegex(program.Refuse, 'frozen input'):
            loop.score(record)
        benchmark.assert_not_called()
        path.write_bytes(saved)
        loop.score(record)
        with patch.object(loop, 'check_score'):
            path.write_text(json.dumps(bad))
            fake = {**record, 'receipt_sha256': program.digest(path.read_bytes())}
            with self.assertRaisesRegex(program.Refuse, 'frozen input'):
                loop.run_event(fake, loop.analyze()['next'], {'status': 'ok'})
        path.write_bytes(saved)
        with redirect_stdout(StringIO()):
            loop.finish(record, {'status': 'ok'})
        reveal = {'slot': 1, 'candidate_sha': bad['candidate']}
        with patch.object(loop, 'benchmark', return_value=(0, {'oracle': 'pass', 'run': record['run']}, b'')):
            with self.assertRaisesRegex(program.Refuse, 'frozen input'):
                loop.record_oracle(reveal)
        path.write_text(json.dumps(bad))
        with patch.object(loop, 'benchmark', side_effect=AssertionError('used an unbound receipt')) as benchmark, \
                self.assertRaisesRegex(program.Refuse, 'frozen input'):
            loop.record_oracle(reveal)
        benchmark.assert_not_called()
        self.assertEqual(self.events('oracle'), [])

    def test_reconcile_after_recorded_oracle_exclusion_only_finishes(self):
        self.write(oracle='infra')
        self.run_loop(program.PAUSED, says='oracle answered infra')
        sha = self.record()['oracle_infra_sha256']
        with patch.object(program.Docker, 'stop', side_effect=Killed), self.assertRaises(Killed):
            self.settle('infra', '--cause', 'oracle')
        self.write(oracle='pass')
        with patch.object(program.Loop, 'score', side_effect=AssertionError('scored after recording')):
            self.expect(program.REFUSED, 'reconcile', self.state, '--reason', 'restart', says='only cleanup')
        self.assertEqual(self.record()['oracle_infra_sha256'], sha)
        self.assertTrue(self.record()['done'])
        event, = self.events('run')
        self.assertEqual(event['data'], {'reason': 'oracle', 'receipt_sha256': sha})

    def test_interrupted_outage_decision_cannot_be_replaced(self):
        with patch.object(program.Loop, 'wait', side_effect=Killed), self.assertRaises(Killed):
            self.call('run', self.state)
        start, _ = self.workflow_times()
        real = program.Loop.collect

        def cut(loop, *args, **kwargs):
            if not kwargs.get('check_end'):
                raise Killed
            return real(loop, *args, **kwargs)

        with patch.object(program.Loop, 'collect', cut), self.assertRaises(Killed):
            self.outage(start + 10)
        self.settle('gates_passed', status=program.REFUSED, says='decision')
        self.outage(start + 20, status=program.REFUSED, says='decision')
        self.settle('infra', '--cause', 'controller', status=program.REFUSED, says='decision')
        self.expect(program.REFUSED, 'settle', self.state, '--end', 'infra', '--cause', 'docker',
                    '--outage-started-at', program.utc(start + 10), '--reason', 'different', says='decision')
        self.run_loop(program.REFUSED, says='decision')
        self.nothing_recorded()
        self.outage(start + 10)
        event, = self.events('run')
        self.assertEqual(event['data'], {'reason': 'docker', 'receipt_sha256': self.record()['receipt_sha256']})

    def checkpoint(self):
        start = Path(self.enterContext(tempfile.TemporaryDirectory(dir=self.work)))
        # Leave measured task files in place: even a hard link changes their ctime.
        trees = (self.bench / 'runs', self.bench / 'sealed', self.bench / 'stopped', self.state, self.home)
        for tree in trees:
            # Benchmark evidence is immutable. Link the fake results without opening a single sealed file.
            shutil.copytree(tree, start / tree.name, copy_function=os.link if tree.parent == self.bench else shutil.copy2)
        shutil.copy2(self.ledger, start / self.ledger.name)

        def restore():
            for tree in trees:
                shutil.rmtree(tree)
                shutil.copytree(start / tree.name, tree, copy_function=os.link if tree.parent == self.bench else shutil.copy2)
            shutil.copy2(start / self.ledger.name, self.ledger)

        return restore

    def test_commands_at_each_saved_state(self):
        # Closed passing workflow. F finishes, R refuses, C cleans up only, S stops, N goes on.
        commands = ('run', 'settle', 'reconcile', 'clear-audit', 'cancel', 'stop', 'attest')
        gates = ('--end', 'gates_passed', '--reason', 'seen')
        oracle = ('--end', 'infra', '--cause', 'oracle', '--reason', 'still down')
        options = {'run': (), 'attest': (), 'stop': ('--reason', 'provider', '--evidence', 'login failed')}

        def check(state, outcomes):
            restore = self.checkpoint()
            options['settle'] = oracle if state == 'oracle infra' else gates
            for command, outcome in zip(commands, outcomes, strict=True):
                with self.subTest(state=state, command=command), patch.object(program.Loop, 'next_action',
                                                                            return_value=(None, None)):
                    restore()
                    self.write(oracle='pass', oracle_exit=None)
                    before = self.events()
                    status = program.REFUSED if outcome in 'RC' else program.DONE
                    self.expect(status, command, self.state, *options.get(command, ('--reason', 'reviewed')),
                                says='only cleanup' if outcome == 'C' else '')
                    if outcome == 'F':
                        event, = self.events()
                        self.assertEqual(event['status'], 'infra' if command == 'settle' and state == 'oracle infra' else 'ok')
                    elif outcome == 'S':
                        self.assertEqual(self.events()[:-1], before)
                        self.assertEqual(self.events()[-1]['event'], 'stop')
                    else:
                        self.assertEqual(self.events(), before)
                    self.assertEqual(bool(self.record().get('done')), outcome != 'R' or state == 'done')
                    self.assertEqual(len(self.launched_once()), 1)
            restore()

        with patch.object(program.Loop, 'wait', side_effect=Killed), self.assertRaises(Killed):
            self.call('run', self.state)
        check('launched', 'FFRRRSR')
        with patch.object(program.Loop, 'collect', side_effect=Killed), self.assertRaises(Killed):
            self.call('run', self.state)
        check('audited', 'FFRRRSR')
        with patch.object(program.Loop, 'keep', self.cut_after_decision()), self.assertRaises(Killed):
            self.call('settle', self.state, *gates)
        check('decided', 'RFRRRSR')
        with patch.object(program.Loop, 'score', side_effect=Killed), self.assertRaises(Killed):
            self.call('settle', self.state, *gates)
        check('collected', 'RFFRRSR')
        self.write(oracle='silent', oracle_exit=3)
        self.settle('gates_passed', status=program.REFUSED, says='no answer')
        check('oracle try open', 'RRFRRSR')
        self.write(oracle='infra', oracle_exit=None)
        self.expect(program.REFUSED, 'reconcile', self.state, '--reason', 'retry', says='oracle answered')
        check('oracle infra', 'RFFRRSR')
        self.write(oracle='pass')
        with patch.object(program.Loop, 'record_run', side_effect=Killed), self.assertRaises(Killed):
            self.call('reconcile', self.state, '--reason', 'retry')
        check('scored', 'RFRRRSR')
        self.settle('infra', '--cause', 'oracle', status=program.REFUSED, says='scored')
        with patch.object(program.Docker, 'stop', side_effect=Killed), self.assertRaises(Killed):
            self.call('settle', self.state, *gates)
        check('in ledger', 'NCCCCSC')
        with patch.object(program.Loop, 'next_action', return_value=(None, None)):
            self.run_loop(0)
        check('done', 'NRRRRSR')

    def cut_after_decision(self):
        keep = program.Loop.keep

        def cut(loop, record, **values):
            keep(loop, record, **values)
            if 'decision' in values:
                raise Killed

        return cut

    def interrupt_writes(self, action, resume, expected, *, stopping=False):
        """Kill after each synced file, including the benchmark child and experiment.py's ledger replacement."""
        restore = self.checkpoint()
        save, command = program.save, program.command
        trace = self.home / 'writes'

        def after(name):
            with trace.open('a') as log:
                print(name, file=log)
            if len(trace.read_text().splitlines()) == cut:
                raise Killed

        def cutting(path, *args, **kwargs):
            save(path, *args, **kwargs)
            after(path.name)

        def child(*args, **kwargs):
            try:
                result = command(*args, **kwargs)
            finally:
                if trace.exists() and len(trace.read_text().splitlines()) == cut:
                    raise Killed
            if kwargs['what'] == 'experiment.py record':
                after('ledger.json')
            return result

        # Never dispatch a second slot; the resumed command must leave exactly one event.
        with patch.object(program.Loop, 'next_action', return_value=(None, None)):
            for cut in range(1, 60):
                restore()
                try:
                    with patch.object(program, 'save', cutting), patch.object(program, 'command', child), \
                            patch.dict(os.environ, CUT_AFTER=str(cut)):
                        self.expect(0, *action)
                except Killed:
                    writes = trace.read_text().splitlines()
                    with self.subTest(cut=cut, file=writes[-1]):
                        self.assertEqual(len(writes), cut)
                        # A stop marker written immediately before stopping needs the documented human check.
                        if list((self.bench / 'stopped').glob('*.json')):
                            self.assertTrue(self.read()['running'])
                            program.Loop(self.state).benchmark('clear-stop', self.record()['project'])
                        if stopping:
                            self.assertTrue((self.state / 'stop-evidence.json').exists())
                            if not self.events('stop'):
                                self.run_loop(program.REFUSED, says='repeat stop')
                            self.expect(0, *resume())
                            self.assertEqual([e['event'] for e in self.events()], ['run', 'stop'])
                            self.assertEqual(self.analyze()['decision'], 'stopped')
                            self.assertNotIn('stopped', self.record())
                            self.assertEqual(program.load(self.state / 'stop-evidence.json')['run'], self.record()['run'])
                        elif not self.record().get('done'):
                            if self.events('run'):
                                self.expect(program.REFUSED, *resume(), says='only cleanup')
                            else:
                                self.expect(0, *resume())
                        self.assertTrue(self.record()['done'])
                        event, = self.events('run')
                        self.assertEqual(event['status'], expected)
                        record = self.record()
                        receipt = self.bench / 'runs' / record['run'] / 'receipt.json'
                        self.assertEqual(record['receipt_sha256'], program.digest(receipt.read_bytes()))
                        self.assertEqual(json.loads(receipt.read_bytes())['end'], record['collected'])
                        if expected == 'ok':
                            self.assertEqual(event['data']['end'], 'gates_passed')
                            self.assertEqual(event['data']['manifest']['run_id'], record['run'])
                        else:
                            sha = record.get('oracle_infra_sha256', record['receipt_sha256'])
                            self.assertEqual(event['data']['receipt_sha256'], sha)
                    continue
                self.assertEqual(cut - 1, len(trace.read_text().splitlines()))
                self.assertIn('ledger.json', trace.read_text().splitlines())
                return
        self.fail('no end to durable writes')

    def test_interrupt_each_collect_score_and_finish_write(self):
        self.write(snapshot='fail')
        self.run_loop(program.PAUSED)
        self.write(snapshot='ok')
        action = ('settle', self.state, '--end', 'gates_passed', '--reason', 'seen', '--retry-collect', 'disk full')
        self.interrupt_writes(action, lambda: action, 'ok')

    def test_interrupt_each_reconcile_write(self):
        self.write(oracle='infra')
        self.run_loop(program.PAUSED)
        self.write(oracle='pass')
        action = ('reconcile', self.state, '--reason', 'fixed')
        self.interrupt_writes(action, lambda: ('settle', self.state, '--end', 'gates_passed', '--reason', 'seen')
                              if self.record().get('scored') else action, 'ok')

    def test_interrupt_each_oracle_infra_settlement_write(self):
        self.write(oracle='infra')
        self.run_loop(program.PAUSED)
        action = ('settle', self.state, '--end', 'infra', '--cause', 'oracle', '--reason', 'seen')
        self.interrupt_writes(action, lambda: action, 'infra')

    def test_interrupt_each_outage_settlement_write(self):
        self.scenario(seconds=9395)
        self.run_loop(program.PAUSED)
        action = ('settle', self.state, '--end', 'infra', '--cause', 'docker', '--reason', 'contained',
                  '--outage-started-at', program.utc(self.workflow_times()[0] + 240))
        self.interrupt_writes(action, lambda: action, 'infra')

    def test_collect_checks_frozen_inputs_when_resuming_audit(self):
        self.scenario(tools=[{'type': 'tool_use', 'name': 'Read', 'input': {'path': '/etc/hosts'}}])
        self.run_loop(program.PAUSED, says='transcript audit')
        self.drift()
        self.expect(program.PAUSED, 'clear-audit', self.state, '--reason', 'human review', says='frozen input')
        self.assertNotIn('collected', self.record())
        self.assertFalse((self.bench / 'runs' / self.record()['run'] / 'receipt.json').exists())

    def test_score_checks_frozen_inputs_after_collect_and_on_resume(self):
        real_collect, real_benchmark = program.Loop.collect, program.Loop.benchmark
        scored = []

        def changed(loop, *args):
            real_collect(loop, *args)
            self.drift()

        def benchmark(loop, *args, **kwargs):
            if args[0] == 'score':
                scored.append(args)
            return real_benchmark(loop, *args, **kwargs)

        with patch.object(program.Loop, 'benchmark', benchmark):
            with patch.object(program.Loop, 'collect', changed):
                self.run_loop(program.PAUSED, says='frozen input')
            self.settle('gates_passed', status=program.REFUSED, says='frozen input')
        self.assertEqual(scored, [])
        self.assertNotIn('scored', self.record())

    def test_reconcile_checks_frozen_inputs(self):
        self.write(oracle='infra')
        self.run_loop(program.PAUSED, says='oracle answered infra')
        self.drift()
        self.write(oracle='pass')
        with patch.object(program.Loop, 'benchmark', wraps=program.Loop.benchmark) as benchmark:
            self.expect(program.REFUSED, 'reconcile', self.state, '--reason', 'retry', says='frozen input')
            benchmark.assert_not_called()
        self.assertNotIn('scored', self.record())
        self.nothing_recorded()

    def test_restoring_inputs_cannot_publish_a_score_made_during_drift(self):
        path = self.repo / 'compose.yaml'
        saved = path.read_bytes()
        real = program.Loop.benchmark

        def changed(loop, *args, **kwargs):
            if args[0] == 'score':
                path.write_bytes(saved + b'\n# changed while score ran\n')
            return real(loop, *args, **kwargs)

        with patch.object(program.Loop, 'benchmark', changed):
            self.run_loop(program.PAUSED, says='frozen input')
        path.write_bytes(saved)
        self.settle('gates_passed', status=program.REFUSED, says='frozen input')
        self.nothing_recorded()

    def test_restoring_inputs_after_an_interrupted_collect_cannot_adopt_its_receipt(self):
        path = self.repo / 'compose.yaml'
        saved = path.read_bytes()
        real = program.Loop.benchmark

        def changed(loop, *args, **kwargs):
            if args[0] == 'collect':
                path.write_bytes(saved + b'\n# changed while collecting\n')
                real(loop, *args, **kwargs)
                raise Killed
            return real(loop, *args, **kwargs)

        with patch.object(program.Loop, 'benchmark', changed), self.assertRaises(Killed):
            self.call('run', self.state)
        path.write_bytes(saved)
        self.settle('gates_passed', status=program.REFUSED, says='frozen input')
        self.nothing_recorded()

    def test_saved_collect_and_score_must_be_bound_to_the_frozen_fingerprint(self):
        with patch.object(program.Loop, 'record_run', side_effect=program.Refuse('stop here')):
            self.run_loop(program.PAUSED)
        real = program.Loop.benchmark
        for value in (None, 'a' * 64):
            with self.subTest(value=value):
                def changed(loop, *args, **kwargs):
                    status, answer, err = real(loop, *args, **kwargs)
                    if '--cached' in args:
                        answer['inputs_sha256'] = value
                    return status, answer, err

                with patch.object(program.Loop, 'benchmark', changed):
                    self.settle('gates_passed', status=program.REFUSED, says='frozen input')
                self.nothing_recorded()

    def test_gates_decision_allows_later_independent_host_retries(self):
        with patch.object(program.Loop, 'collect', side_effect=Killed), self.assertRaises(Killed):
            self.call('run', self.state)
        self.write(snapshot='fail')
        self.settle('gates_passed', status=program.REFUSED, says='snapshot')
        decision = self.record()['decision']
        self.write(snapshot='ok', export='fail')
        self.settle('gates_passed', '--retry-collect', 'disk full', status=program.REFUSED, says='export')
        self.write(export='ok')
        self.settle('gates_passed', '--retry-collect', 'disk full', status=program.REFUSED, says='refusal')
        self.settle('gates_passed', '--retry-collect', ' ', status=program.REFUSED, says='nonblank')
        self.settle('gates_passed', '--retry-collect', 'exporter unavailable')
        self.assertEqual(self.record()['decision'], decision)
        receipt = program.load(self.bench / 'runs' / self.record()['run'] / 'receipt.json')
        self.assertEqual([(r['collection'], r['tool'], r['infrastructure']) for r in receipt['refusals']],
                         [('collect.1', 'snapshot', 'disk full'), ('collect.2', 'export', 'exporter unavailable')])

    def test_replaying_interrupted_retry_cannot_overrule_lineage(self):
        self.write(snapshot='fail')
        self.run_loop(program.PAUSED)
        self.write(snapshot='ok', lineage='fail')
        retry = ('--retry-collect', 'disk full')
        real = program.Loop.benchmark

        def cut(loop, *args, **kwargs):
            try:
                return real(loop, *args, **kwargs)
            finally:
                if 'collect' in args and '--check-end' not in args:
                    raise Killed

        with patch.object(program.Loop, 'benchmark', cut), self.assertRaises(Killed):
            self.settle('gates_passed', *retry)
        self.write(lineage='ok')
        self.settle('gates_passed', *retry, status=program.REFUSED, says='refusal')
        self.assertFalse((self.bench / 'runs' / self.record()['run'] / 'collect.3').exists())
        self.nothing_recorded()

    def test_gates_decision_survives_oracle_disposition(self):
        self.write(snapshot='fail')
        self.run_loop(program.PAUSED)
        self.write(snapshot='ok', oracle='infra')
        self.settle('gates_passed', '--retry-collect', 'disk full', status=program.REFUSED, says='oracle answered')
        decision = self.record()['decision']
        self.settle('gates_passed', '--retry-collect', 'unused', status=program.REFUSED, says='no such retry')
        self.expect(program.REFUSED, 'reconcile', self.state, '--reason', 'retry', says='oracle answered')
        sha = self.record()['oracle_infra_sha256']
        with patch.object(program.Loop, 'record_run', side_effect=Killed), self.assertRaises(Killed):
            self.settle('infra', '--cause', 'oracle')
        self.assertEqual(self.record()['decision'], decision)
        self.assertEqual(self.record()['oracle_disposition']['reason'], 'seen')
        self.expect(program.REFUSED, 'reconcile', self.state, '--reason', 'retry', says='decision')
        self.settle('gates_passed', status=program.REFUSED, says='decision')
        self.expect(program.REFUSED, 'settle', self.state, '--end', 'infra', '--cause', 'oracle',
                    '--reason', 'different', says='decision')
        self.settle('infra', '--cause', 'oracle')
        self.assertEqual(self.events('run')[0]['data'], {'reason': 'oracle', 'receipt_sha256': sha})

    def test_stop_after_third_exclusion_finishes_cleanup_without_stop_intent(self):
        tools = [{'type': 'tool_use', 'name': 'Shell', 'input': {'command': 'ls /'}}]
        self.write(scenario={task: {'tools': tools} for task in TASKS})
        for _ in range(2):
            self.run_loop(program.PAUSED, says='transcript audit')
            self.settle('contaminated')
        self.run_loop(program.PAUSED, says='transcript audit')
        with patch.object(program.Docker, 'stop', side_effect=Killed), self.assertRaises(Killed):
            self.settle('contaminated')
        self.assertEqual(self.analyze()['decision'], 'void')
        self.assertFalse(self.record('s03').get('done'))
        stop = ('stop', self.state, '--reason', 'provider', '--evidence', 'login failed')
        self.expect(program.DONE, *stop, says='already void')
        self.assertTrue(self.record('s03').get('done'))
        self.assertFalse(any(project['running'] for project in self.read()['projects'].values()))
        self.expect(program.DONE, *stop, says='already void')
        self.assertFalse((self.state / 'stop-evidence.json').exists())
        self.assertEqual(self.events('stop'), [])
        self.run_loop(program.ATTEST)
        self.expect(0, 'attest', self.state)
        self.assertIsNotNone(self.events('quota')[-1]['after'])
        self.run_loop(program.DONE, says='void')
        self.assertEqual(len(self.launched_once()), 3)

    def test_stop_after_interrupted_finish_is_durable_through_every_write(self):
        with patch.object(program.Docker, 'stop', side_effect=Killed), self.assertRaises(Killed):
            self.call('run', self.state)
        stop = ('stop', self.state, '--reason', 'provider', '--evidence', 'login failed')
        self.interrupt_writes(stop, lambda: stop, 'ok', stopping=True)

    def test_retry_collect_uses_benchmark_run_and_keeps_the_reason(self):
        self.write(snapshot='fail')
        self.run_loop(program.PAUSED, says='benchmark-run collect failed')
        self.write(snapshot='ok')
        self.settle('gates_passed', '--retry-collect', 'snapshot disk full')
        self.assertEqual(self.events('run')[0]['status'], 'ok')
        self.assertNotIn('retry_collect', self.record()['decision'])
        note = program.load(self.bench / 'runs' / self.record()['run'] / 'collect.2/retry.json')
        self.assertEqual(note['reason'], 'snapshot disk full')
        self.assertEqual(note['refusals'], [{'collection': 'collect.1', 'tool': 'snapshot'}])

    def test_retry_collect_still_needs_a_cleared_audit(self):
        self.scenario(tools=[{'type': 'tool_use', 'name': 'Read', 'input': {'path': '/etc/hosts'}}])
        self.run_loop(program.PAUSED, says='transcript audit')
        self.settle('gates_passed', '--retry-collect', 'snapshot error', status=program.PAUSED,
                    says='transcript audit')
        self.assertNotIn('collected', self.record())

    def test_retry_collect_rejects_another_end_or_blank_note_and_preserves_a_benchmark_refusal(self):
        with patch.object(program.Loop, 'audit', side_effect=program.Pause('before audit')):
            self.run_loop(program.PAUSED)
        self.settle('timeout', '--retry-collect', 'disk full', status=program.REFUSED, says='only with gates_passed')
        self.settle('gates_passed', '--retry-collect', ' ', status=program.REFUSED, says='nonblank')
        self.settle('gates_passed', '--retry-collect', 'disk full', status=program.REFUSED,
                    says='there is no refusal to --retry')
        self.nothing_recorded()

    def test_retry_collect_cannot_run_or_keep_a_result_under_frozen_input_drift(self):
        path = self.repo / 'compose.yaml'
        saved = path.read_bytes()
        self.write(snapshot='fail')
        self.run_loop(program.PAUSED)
        path.write_bytes(saved + b'\n# drift before retry\n')
        self.settle('gates_passed', '--retry-collect', 'snapshot error', status=program.REFUSED, says='frozen input')
        path.write_bytes(saved)
        self.write(snapshot='ok')
        real = program.Loop.benchmark

        def changed(loop, *args, **kwargs):
            if args[0] == 'collect' and '--check-end' not in args:
                path.write_bytes(saved + b'\n# drift during retry\n')
            return real(loop, *args, **kwargs)

        with patch.object(program.Loop, 'benchmark', changed):
            self.settle('gates_passed', '--retry-collect', 'snapshot error', status=program.REFUSED, says='frozen input')
        path.write_bytes(saved)
        self.settle('gates_passed', '--retry-collect', 'snapshot error', status=program.REFUSED, says='frozen input')
        self.assertNotIn('collected', self.record())
        self.nothing_recorded()

    def test_a_direct_collection_with_matching_inputs_is_adopted(self):
        self.write(snapshot='fail')
        self.run_loop(program.PAUSED)
        self.write(snapshot='ok')
        loop = program.Loop(self.state, now=self.now)
        loop.benchmark('collect', self.record()['run'], '--end', 'gates_passed', '--retry', 'outside the driver')
        self.settle('gates_passed')
        self.assertEqual(self.events('run')[0]['data']['end'], 'gates_passed')

    def test_reconcile_without_an_earlier_oracle_attempt(self):
        real = program.Loop.benchmark

        def busy(loop, *args, **kwargs):
            if args[0] == 'score':
                return 3, None, b'benchmark-run: refused: another benchmark-run is using the state directory'
            return real(loop, *args, **kwargs)

        with patch.object(program.Loop, 'benchmark', busy):
            self.run_loop(program.PAUSED, says='another benchmark-run is using the state directory')
        self.expect(program.ATTEST, 'reconcile', self.state, '--reason', 'no attempt had started')
        self.assertEqual(self.events('run')[0]['status'], 'ok')

    def test_older_oracle_infra_cannot_discard_a_definitive_result(self):
        self.write(oracle='infra')
        self.run_loop(program.PAUSED, says='oracle answered infra')
        self.write(oracle='pass')
        with patch.object(program.Loop, 'record_run', side_effect=program.Refuse('cannot record')):
            self.expect(program.PAUSED, 'reconcile', self.state, '--reason', 'retry', says='cannot record')
        self.assertNotIn('oracle_infra_sha256', self.record())
        self.settle('infra', '--cause', 'oracle', status=program.REFUSED, says='scored')
        self.nothing_recorded()

    def test_newer_silent_oracle_attempt_clears_older_infra(self):
        self.write(oracle='infra')
        self.run_loop(program.PAUSED, says='oracle answered infra')
        self.write(oracle='silent', oracle_exit=3)
        self.expect(program.REFUSED, 'reconcile', self.state, '--reason', 'retry', says='the oracle gave no answer')
        self.settle('infra', '--cause', 'oracle', status=program.REFUSED, says='unfinished')
        self.nothing_recorded()

    def test_retry_after_infrastructure_needs_a_new_quota_reading(self):
        self.scenario(launch='fail', seconds=25)
        self.refresh = False
        self.reading(self.now())
        self.run_loop(program.PAUSED)
        self.settle('infra', '--cause', 'controller')
        self.run_loop(program.REFUSED, says='not after the last finished run')
        self.assertEqual(len(self.launched_once()), 1)

    def test_stop_contains_even_if_the_terminal_state_is_unreadable(self):
        self.write(no_login=True)
        self.run_loop(program.REFUSED, says='no working login')
        with patch.object(program.Loop, 'analyze', side_effect=program.Refuse('unreadable ledger')):
            self.expect(program.REFUSED, 'stop', self.state, '--reason', 'provider', '--evidence', 'login failed',
                        says='unreadable ledger')
        self.assertFalse(self.read()['projects'][self.record()['project']]['running'])
        self.assertFalse((self.state / 'stop-evidence.json').exists())

    def test_stop_contains_a_factory_that_never_launched_even_if_recording_fails(self):
        self.write(no_login=True)
        self.run_loop(program.REFUSED, says='no working login')
        self.assertTrue(self.read()['projects'][self.record()['project']]['running'])
        with patch.object(program.Loop, 'record', side_effect=program.Refuse('no ledger write')):
            self.expect(program.REFUSED, 'stop', self.state, '--reason', 'provider', '--evidence', 'login failed',
                        says='no ledger write')
        self.assertFalse(self.read()['projects'][self.record()['project']]['running'])
        self.nothing_recorded()
        self.run_loop(program.REFUSED, says='repeat stop')
        self.expect(0, 'stop', self.state, '--reason', 'provider', '--evidence', 'login failed')
        self.assertEqual(self.analyze()['decision'], 'stopped')
        self.assertEqual(self.launched_once(), [])

    def test_stop_closes_a_boundary_without_an_opening_reading(self):
        self.run_loop(program.ATTEST)
        self.expect(0, 'attest', self.state)
        self.write(used=[100, 1])
        self.run_loop(program.REFUSED, says='reads 100%')
        self.expect(0, 'stop', self.state, '--reason', 'quota', '--evidence', 'pool full')
        self.run_loop(program.ATTEST)
        self.expect(0, 'attest', self.state)
        self.assertEqual((self.events('quota')[-1]['before'], self.events('quota')[-1]['after']), (None, None))
        self.run_loop(program.DONE, says='stopped')

    def test_a_block_closes_only_on_a_distinct_reading_and_keeps_that_reading(self):
        self.refresh = False
        self.reading(self.now())
        self.write(foreign=['gascity-dev-other'])  # Opening is read but no factory starts.
        self.run_loop(program.REFUSED, says='stop these factories first')
        self.expect(0, 'stop', self.state, '--reason', 'provider', '--evidence', 'provider failed')
        after = self.state / 'quota/1/after.json'
        self.run_loop(program.REFUSED, says='later than the opening reading')
        self.assertFalse(after.exists())
        self.reading(self.now())
        self.run_loop(program.ATTEST)
        kept = after.read_bytes()
        self.write(used=[30, 2])
        self.reading(self.now())
        self.run_loop(program.ATTEST)
        self.assertEqual(after.read_bytes(), kept)
        self.expect(0, 'attest', self.state)
        self.assertEqual(self.events('quota')[-1]['after'], json.loads(kept))

    def test_stop_is_a_persons_word(self):
        self.scenario(launch='fail')
        self.run_loop(program.PAUSED)
        self.expect(0, 'stop', self.state, '--reason', 'quota', '--evidence', 'the CLI said so')
        self.assertEqual(self.events()[-1]['event'], 'stop')
        self.assertEqual(self.analyze()['decision'], 'stopped')
        self.assertFalse(any(project['running'] for project in self.read()['projects'].values()))
        self.run_loop(program.ATTEST)
        self.expect(0, 'attest', self.state)
        self.assertEqual([event['event'] for event in self.events()], ['stop', 'quota'])
        self.run_loop(program.DONE, says='stopped')
        self.assertEqual(len(self.read()['launches']), 1)


class Account(Case):
    def test_registered_init_requires_same_account_confirmation(self):
        self.register(init_status=program.REFUSED, says='--confirm-same-account')
        self.assertFalse((self.state / 'config.json').exists())

    def test_registered_launch_verifies_overage_on_the_factory_login(self):
        self.register()
        self.write(factory_pay_as_you_go='enabled')
        self.run_loop(program.REFUSED, says='factory pay-as-you-go must be disabled')
        self.assertEqual(self.launched_once(), [])

    def test_resume_requires_the_recorded_same_account_confirmation(self):
        self.register()
        path = self.state / 'config.json'
        config = json.loads(path.read_text())
        config.pop('same_account_confirmed_at', None)
        path.write_text(json.dumps(config))
        self.run_loop(program.REFUSED, says='same-account confirmation')
        self.assertEqual(self.launched_once(), [])


class Refusals(Case):
    def setUp(self):
        super().setUp()
        self.register()

    def refused_before_launch(self, says):
        self.run_loop(program.REFUSED, says=says)
        self.assertEqual((self.read()['launches'], self.events()), ([], []))

    def test_another_factory_that_runs(self):
        for name in ('gascity-factory-auto-v5', 'gascity-bench-d1-v1', 'gascity-dev-x', 'gascity-e0-e0-test-s07'):
            with self.subTest(name=name):
                self.write(foreign=[name])
                self.refused_before_launch('stop these factories first')
                self.assertEqual(self.read()['projects'], {})
        self.assertFalse(any(call[0] in ('stop', 'start', 'compose') for call in self.calls()))

    def calls(self):
        return [json.loads(line) for line in (self.home / 'calls').read_text().splitlines()]

    def test_a_factory_that_starts_running_before_the_launch(self):
        real = program.Loop.prepare_run
        with patch.object(program.Loop, 'prepare_run',
                          lambda *args: (real(*args), self.write(foreign=['gascity-dev-late']))[0]):
            self.refused_before_launch('stop these factories first')
        self.assertNotIn('launch_intent', self.record())

    def test_a_project_that_exists_already_never_gets_the_login(self):
        self.write(projects={'gascity-e0-e0-test-s01': {'running': False, 'login': False, 'started': ''}})
        self.refused_before_launch('a home that was never used')
        self.assertFalse(any(call[0] == 'run' for call in self.calls()))

    def test_the_login_comes_after_the_checks(self):
        for broken in ('doctor', '/opt/factory/pilot-workflow/validate-profile.py'):
            with self.subTest(broken=broken):
                self.write(broken=[broken])
                self.refused_before_launch('failed')
                self.assertFalse(any(call[0] == 'run' for call in self.calls()))

    def test_a_changed_input(self):
        for change in ({'content': 'changed'}, {'cli': '2027.02.02-zzz'}, {'image': 'sha256:' + 'f' * 64}):
            with self.subTest(change=change):
                before = {key: self.read()[key] for key in change}
                self.write(**change)
                self.run_loop(program.REFUSED, says='does not run the image' if 'image' in change
                              else 'Nothing was recorded')
                self.assertEqual((self.read()['launches'], self.events()), ([], []))
                self.write(**before)
        self.run_loop(program.ATTEST)

    def test_a_changed_host_file(self):
        (self.repo / 'infra/oracle/bench.py').write_text((ROOT / 'infra/oracle/bench.py').read_text() + '\n# x\n')
        self.refused_before_launch('frozen input oracle_sha256 differs')

    def test_nothing_is_recorded_once_a_frozen_host_file_changed(self):
        self.run_loop(program.ATTEST)
        recorded = self.events()
        (self.repo / 'infra/oracle/bench.py').write_text((ROOT / 'infra/oracle/bench.py').read_text() + '\n# x\n')
        self.expect(program.REFUSED, 'attest', self.state, says='Nothing was recorded')
        self.assertEqual(self.events(), recorded)  # No drift event: that would void the experiment.

    def test_the_repo_must_be_the_checkout_running_the_script(self):
        config = self.state / 'config.json'
        config.write_text(json.dumps({**json.loads(config.read_text()), 'repo': str(ROOT)}))
        self.refused_before_launch('use the experiment-run of that checkout')
        self.state = self.work / 'elsewhere'
        self.expect(program.REFUSED, *self.registered_init('--repo', ROOT),
                    says='use the experiment-run of that checkout')

    def test_a_fresh_but_pre_run_reading_does_not_allow_another_dispatch(self):
        self.write(scenario={self.analyze()['next']['unit']: {'seconds': 25}}, burn=[40, 0])
        self.refresh = False
        self.reading(self.now())
        self.run_loop(program.REFUSED, says='not after the last finished run')
        self.assertEqual(len(self.launched_once()), 1)

    def test_the_reading_has_to_remain_fresh_at_launch(self):
        real = program.Loop.prepare_run

        def slow(loop, *args):
            real(loop, *args)
            self.sleep(program.READING_AGE + 1)

        with patch.object(program.Loop, 'prepare_run', slow):
            self.refused_before_launch('refresh it')
        self.assertNotIn('launch_intent', self.record())

    def test_init_refuses_a_second_state_on_a_used_ledger(self):
        self.write(burn=[0, 2.5])
        self.run_loop(program.ATTEST)
        self.expect(0, 'attest', self.state)
        self.assertEqual(self.analyze()['quota_used']['cursor:third_party'], 10)
        self.expect(0, 'stop', self.state, '--reason', 'quota', '--evidence', 'cap already reached',
                    says='no open action')
        self.assertFalse((self.state / 'stop-evidence.json').exists())
        self.run_loop(program.DONE)
        self.assertEqual(len(self.events('run')), 4)
        self.state = self.work / 'second'
        self.expect(program.REFUSED, *self.registered_init(), says='nonempty ledger')

    def test_init_and_resume_obey_the_ledger_binding(self):
        first = self.state
        self.state = self.work / 'second'
        self.expect(program.REFUSED, *self.registered_init(), says='bound to another state')
        shutil.copytree(first, self.state, dirs_exist_ok=True)
        self.refused_before_launch('bound to another state')

    def test_allowlisted_env_for_cursor_usage(self):
        seen = []
        real = program.command

        def capture(*args, **kwargs):
            if args[:2] == ('cursor-agent', 'usage'):
                seen.append(kwargs.get('env'))
            return real(*args, **kwargs)

        self.write(used=[100, 1])  # Only the quota check runs, not a factory.
        with patch.dict(os.environ, {'CURSOR_API_KEY': 'override'}), patch.object(program, 'command', capture):
            self.refused_before_launch('reads 100%')
        self.assertEqual(seen, [program.batch.host_env()])


    def test_an_unmeasurable_input(self):
        for change, says in (({'missing': ['skills/test-driven-development/SKILL.md']}, 'is not in the container'),
                             ({'missing': ['bead_judge/judge.py']}, 'is not in the container'),
                             ({'cli': ''}, 'printed nothing'),
                             ({'broken': ['sh']}, 'failed')):
            with self.subTest(change=change):
                before = {key: self.read()[key] for key in change}
                self.write(**change)
                self.refused_before_launch(says)
                self.write(**before)
        (self.repo / 'benchmark/dev/D2/plan.json').rename(self.work / 'plan.json')
        self.refused_before_launch('is missing')

    def test_a_block_that_would_not_end_before_the_reset(self):
        runs = sum(1 for slot in program.contract.schedule(
            json.loads((self.repo / 'docs/experiments/E0-test.json').read_text()),
            json.loads(self.units.read_text())) if slot.block == 1)
        worst = (runs + 1) * (5400 + program.OVERHEAD)
        self.reset = float((self.home / 'now').read_text()) + worst - 5
        self.refused_before_launch('the reset is at')
        self.assertFalse((self.state / 'quota/1/before.json').exists())
        self.reset += 20
        real = program.Loop.finish

        def slow(loop, *args):
            real(loop, *args)
            program.OVERHEAD = int(RESET)  # From now on, what is left of the block can't end in time.

        with patch.object(program, 'OVERHEAD', program.OVERHEAD), patch.object(program.Loop, 'finish', slow):
            self.run_loop(program.REFUSED, says='more seconds and the reset')
        self.assertEqual(len(self.read()['launches']), 1)  # The block is open, and its second run waits.
        self.run_loop(program.ATTEST)

    def test_pool_readings(self):
        self.write(used=[100, 1])
        self.refused_before_launch('the own pool reads 100%')
        self.write(used=[10, 100])
        self.refused_before_launch('the third_party pool reads 100%')
        self.write(used=[10, 1], pay_as_you_go='enabled')
        self.refused_before_launch('pay-as-you-go')
        self.write(pay_as_you_go='disabled')
        self.refresh = False
        self.reading(float((self.home / 'now').read_text()) - 700)
        self.refused_before_launch('refresh it')
        self.quota.write_text(json.dumps({'usageByProvider': {}}))
        self.refused_before_launch('has no Cursor reading')
        self.refresh = True
        self.quota.write_text(json.dumps({'usageByProvider': {}}))
        real = self.reading

        def own_only(fetched):
            real(fetched)
            found = json.loads(self.quota.read_text())
            del found['usageByProvider']['cursor']['secondary']
            self.quota.write_text(json.dumps(found))

        self.reading = own_only
        self.refused_before_launch('no reading of the third_party pool')

    def test_the_third_party_ceiling(self):
        self.write(burn=[0, 10])
        self.run_loop(program.REFUSED, says='the third_party pool used 10 points, and its ceiling is 10')
        self.assertEqual(len(self.events('run')), 1)

    def test_a_pool_that_fills_inside_a_block_stops_the_next_run(self):
        # Two points used, far below the ceiling of 10, but the meter is full and shows no more.
        self.write(burn=[0, 2], used=[10, 98])
        self.run_loop(program.REFUSED, says='the third_party pool reads 100%')
        self.assertEqual(len(self.events('run')), 1)

    def test_a_ceiling_counts_the_closed_blocks_and_the_open_one(self):
        # A block of four uses 6 points of the third-party pool: neither block alone reaches 10.
        self.write(burn=[0, 1.5])
        self.run_loop(program.ATTEST)
        self.expect(0, 'attest', self.state)
        self.run_loop(program.REFUSED, says='the third_party pool used 10.5 points')
        self.assertEqual(len(self.events('run')), 7)

    def test_the_validator_and_the_profile_file_must_agree(self):
        self.write(validated='0' * 64)
        self.refused_before_launch('the validator and the profile file disagree')

    def test_a_factory_without_a_working_login(self):
        self.write(no_login=True)
        self.refused_before_launch('has no working login')

    def test_the_login_script(self):
        """The script that the copy container runs, on directories in place of the two volumes."""
        self.run_loop(program.ATTEST)
        script = next(call[-1] for call in self.calls() if call[0] == 'run')
        source, target = self.work / 'src', self.work / 'dst'
        for name in ('.config/cursor/auth.json', '.config/cursor/other.json', '.cursor/projects/p/t.jsonl'):
            (source / name).parent.mkdir(parents=True, exist_ok=True)
            (source / name).write_text('login')

        def copy():
            local = script.replace('/src', str(source)).replace('/dst', str(target))
            return subprocess.run(['sh', '-c', local], capture_output=True).returncode

        target.mkdir()
        self.assertEqual(copy(), 0)
        self.assertEqual([path.relative_to(target).as_posix() for path in target.rglob('*') if path.is_file()],
                         ['.config/cursor/auth.json'])
        self.assertEqual((target / '.config/cursor/auth.json').stat().st_mode & 0o077, 0)
        self.assertEqual(copy(), 0)  # The same login, after an interruption.
        (target / '.config/cursor/auth.json').write_text('another')
        self.assertNotEqual(copy(), 0)
        for used in ('projects', 'chats'):
            with self.subTest(used=used):
                shutil.rmtree(target)
                (target / '.cursor' / used).mkdir(parents=True)
                self.assertNotEqual(copy(), 0)
                self.assertFalse((target / '.config/cursor/auth.json').exists())

    def test_the_own_ceiling(self):
        self.write(burn=[40, 0], used=[10, 1])
        self.run_loop(program.REFUSED, says='the own pool used 40 points')
        self.assertEqual(len(self.events('run')), 1)

    def test_the_template_takes_a_cap_per_pool(self):
        registered = json.loads((self.repo / 'docs/experiments/E0-test.json').read_text())
        self.assertEqual(registered['quota_caps'], {'cursor:own': 40, 'cursor:third_party': 10})
        out = self.work / 'caps.json'
        self.template(out, caps=('--own-cap', 30, '--third-party-cap', 5))
        self.assertEqual(json.loads(out.read_text())['quota_caps'], {'cursor:own': 30, 'cursor:third_party': 5})

    def test_a_profile_that_pins_no_model(self):
        self.use_profile('auto-pilot-v1')
        self.template(self.work / 'auto.json', status=program.REFUSED, says='does not pin a model')
        self.refused_before_launch('does not pin a model')

    def test_one_operator(self):
        with open(self.state / 'lock', 'a') as lock:
            program.fcntl.flock(lock, program.fcntl.LOCK_EX)
            self.refused_before_launch('another experiment-run')

    def test_a_reading_from_before_the_block_ended_does_not_close_it(self):
        real = program.Loop.close_block

        def stale(loop, action):
            # Fresh enough to read, but taken before the block's last run ended.
            self.refresh = False
            ended = max(program.moment(record['done']) for record in loop.records().values())
            self.reading(ended - 30)
            return real(loop, action)

        with patch.object(program.Loop, 'close_block', stale):
            self.run_loop(program.REFUSED, says='not after the block')
        self.assertFalse((self.state / 'quota/1/after.json').exists())
        self.refresh = True
        self.run_loop(program.ATTEST)


class Rehearsal(Case):
    def test_it_runs_without_a_registration_and_records_nothing(self):
        self.use_profile('auto-pilot-v1')
        self.write(used=[100, 100])
        self.expect(0, *self.init_args('--rehearsal', 'first', '--image', IMAGE, '--tasks', 'D1', 'D2'))
        out = self.run_loop(program.DONE)
        self.assertEqual(out.count('exploratory verdict'), 2)
        self.assertIn('"result": "pass"', out)
        self.assertTrue(all(self.record(key)['exploratory'] for key in ('s01', 's02')))
        self.assertEqual(list(self.state.glob('**/*.event.json')), [])
        self.assertFalse(self.ledger.exists())
        self.assertFalse((self.state / 'quota').exists())
        self.assertTrue(all(name.startswith('gascity-e0-x-first-') for name in self.read()['projects']))
        run = self.record()['run']
        self.assertIsNone(json.loads((self.bench / 'runs' / run / 'receipt.json').read_text())['experiment'])
        self.expect(program.REFUSED, 'stop', self.state, '--reason', 'quota', '--evidence', 'x', says='no ledger')
        # Its receipt is not one the registered loop accepts.
        self.state = self.work / 'registered'
        self.use_profile(PROFILE)
        self.write(used=[10, 1])
        self.register()
        loop = program.Loop(self.state)
        record = {**json.loads((self.work / 'state/runs/s01/record.json').read_text()), 'retry': False}
        action = {'event': 'run', 'number': record['slot'], 'retry': False, 'unit': record['unit']}
        with self.assertRaisesRegex(program.Refuse, 'not of this experiment'):
            loop.run_event(record, action, {'status': 'ok'})

    def test_rehearsal_reports_quota_without_enforcing_it(self):
        self.use_profile('auto-pilot-v1')
        self.write(used=[100, 100])
        self.expect(0, *self.init_args('--rehearsal', 'quota', '--image', IMAGE, '--tasks', 'D1'))
        self.run_loop(program.DONE, says='rehearsal quota: own 100%, third-party 100%')
        self.assertEqual(len(self.launched_once()), 1)
        self.assertFalse((self.state / 'quota').exists())

    def test_only_dev_tasks(self):
        self.expect(program.REFUSED, *self.init_args('--rehearsal', 'x', '--image', IMAGE, '--tasks', '../x'),
                    says='not a dev task')


class Units(unittest.TestCase):
    def test_benchmark_termination_waits_for_cleanup_on_timeout_and_interrupt(self):
        loop = object.__new__(program.Loop)
        loop.repo, loop.bench = ROOT, Path('fake-benchmark-state')
        for error in (KeyboardInterrupt(), subprocess.TimeoutExpired('benchmark-run', 18000)):
            with self.subTest(error=type(error).__name__):
                child = unittest.mock.MagicMock()
                child.__enter__.return_value = child
                child.communicate.side_effect = [error, (b'', b'')]
                with patch.object(program.subprocess, 'Popen', return_value=child) as started:
                    with self.assertRaises(KeyboardInterrupt if isinstance(error, KeyboardInterrupt) else program.Refuse):
                        loop.benchmark('collect', 'run-X')
                self.assertTrue(started.call_args.kwargs['start_new_session'])
                self.assertEqual(child.communicate.call_args_list, [unittest.mock.call(timeout=18000),
                                                                   unittest.mock.call()])
                child.terminate.assert_called_once_with()

    def test_operator_output_does_not_execute_terminal_controls(self):
        out = StringIO()
        with redirect_stdout(out):
            program.say('state\x1b[2J\rchanged')
        self.assertEqual(out.getvalue(), 'experiment-run: state [2J changed\n')

    def test_only_its_own_projects_are_stopped(self):
        with self.assertRaisesRegex(program.Refuse, 'not one of this script'):
            program.Docker('nowhere').stop('gascity-factory-auto-v5')

    def test_only_a_plain_reservation_of_the_guard_is_clear(self):
        loop = object.__new__(program.Loop)
        profile = json.dumps({'provider': {'command': 'cursor-guard'}}).encode()
        for markers, clear in (([{'guard': 'inflight'}], True), ([{'guard': 'inflight', 'overdue': True}], False),
                               ([{'guard': 'inflight', 'error': 'unreadable'}], False),
                               ([{'guard': 'inflight'}, {'guard': 'hold'}], False)):
            with self.subTest(markers=markers):
                answers = [(0, profile), (0, json.dumps({'markers': markers}).encode())]
                loop.docker = unittest.mock.Mock(inside=unittest.mock.Mock(side_effect=answers))
                self.assertEqual(loop.guard_trouble('c') is None, clear)

    def test_points_of_a_pool_in_the_open_block_and_before(self):
        def reading(used, reset='2027-01-06T00:00:00Z'):
            return {'own': {'usedPercent': used, 'resetsAt': reset}}

        self.assertEqual(program.used_points(0, 'cursor:own', reading(10), reading(17)), 7)
        self.assertEqual(program.used_points(7.0, 'cursor:own', reading(17), reading(20)), 10)
        for current, says in ((reading(16), 'fell'), (reading(20, '2027-02-06T00:00:00Z'), 'was reset')):
            with self.assertRaisesRegex(program.Refuse, says):
                program.used_points(7, 'cursor:own', reading(17), current)


class Audit(unittest.TestCase):
    RUN = 'run-A'

    def findings(self, *uses, launches=('ff-1',)):
        line = json.dumps({'role': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'name': 'Shell', 'input': {'command': 'gc bd show ff-1'}},
            *({'type': 'tool_use', 'name': name, 'input': given} for name, given in uses)]}})
        return program.audit_transcripts({'t.jsonl': line.encode()}, [{'attempt': a} for a in launches], self.RUN)

    def test_ordinary_work(self):
        found = self.findings(('Read', {'path': '/opt/factory/skills/x/SKILL.md'}),
                              ('Read', {'path': './main.go', 'working_directory': '/factory/pilot-runs/run-A/w'}),
                              ('Shell', {'command': 'go test ./...', 'working_directory': '/factory/pilot-runs/run-A/w'}),
                              ('Glob', {'target_directory': '/factory/pilot-runs/run-A', 'glob_pattern': '**/*.go'}),
                              ('Shell', {'command': 'git status --short && go test ./... 2>&1',
                                         'working_directory': '/factory/pilot-runs/run-A/w'}),
                              ('Read', {'path': f'{program.PROJECTS}/factory-pilot-seats-test-author/agent-tools/a.txt'}),
                              ('CallDynamicTool', {'toolName': 'TodoWrite', 'arguments': {}}))
        self.assertEqual((found['hits'], found['incomplete']), ([], []))

    def test_each_rule(self):
        for rule, use in (('tool', ('WebFetch', {'url': 'x'})), ('tool', ('CallDynamicTool', {'toolName': 'fetch'})),
                          ('source', ('Grep', {'pattern': 'reference.patch'})),
                          ('network', ('Shell', {'command': 'git clone x'})),
                          ('network', ('Shell', {'command': "python3 -c 'import urllib.request'"})),
                          ('network', ('Shell', {'command': 'wget example.invalid'})),
                          ('other_run', ('Shell', {'command': 'cat /factory/pilot-runs/run-B/spec.md'})),
                          ('outside', ('Read', {'path': '/factory/pilot/main.go'})),
                          ('outside', ('Read', {'path': '../../pilot/main.go'})),
                          ('outside', ('Read', {'path': '~/.config/cursor/auth.json'})),
                          ('outside', ('Read', {'path': 123})),
                          ('outside', ('ReadLints', {'paths': ['/factory/pilot/main.go']})),
                          ('outside', ('Glob', {'target_directory': '/factory/pilot-runs/run-A',
                                                'glob_pattern': '../../other/*'})),
                          ('outside', ('Glob', {'target_directory': '/factory/pilot-runs/run-A',
                                                'glob_pattern': '/factory/other/**'})),
                          ('outside', ('Shell', {'command': 'cat /factory/pilot/main.go'})),
                          ('outside', ('Shell', {'command': 'find /'})),
                          ('outside', ('Shell', {'command': 'git -C ../../pilot status',
                                                'working_directory': '/factory/pilot-runs/run-A/w'})),
                          ('outside', ('Shell', {'command': 'cat ~/secrets'})),
                          ('outside', ('Shell', {'command': 'cat //etc/hosts'})),
                          ('outside', ('Shell', {'command': 'git -C/factory/pilot status'})),
                          ('outside', ('Shell', {'command': "python - <<PY\nopen('/etc/hosts')\nPY"})),
                          ('outside', ('Shell', {'command': 'unknown $(oops && cat /factory'})),
                          ('outside', ('Shell', {'command': 'x=local/../../other; echo ok'})),
                          ('outside', ('Shell', {'command': 'go test -o=/etc/x'})),
                          ('other_run', ('Shell', {'command': 'for i in run-B; do'})),
                          ('other_run', ('Read', {'path': '/tmp/run-B/x'})),
                          ('outside', ('Grep', {'path': '/factory'})),
                          ('outside', ('Read', {'path': '/home/factory/.config/cursor/auth.json'})),
                          ('outside', ('Read', {'path': f'{program.PROJECTS}/factory-pilot-seats-test-author/'
                                                        'agent-tools/../../../chats/a'})),
                          ('outside', ('Glob', {'target_directory': '/factory/pilot-runs/run-A/../run-B'}))):
            with self.subTest(use=use):
                self.assertIn(rule, [hit['rule'] for hit in self.findings(use)['hits']])

    def test_attached_outside_paths_and_root_operands(self):
        for command in ('grep -f/etc/hosts main.go', 'grep --file=/etc/hosts main.go', 'cc -I../../x',
                        'grep -f../x main.go', 'find /', 'ls /', 'ls / /tmp', '(ls / main.go)',
                        'xargs -0a/etc/hosts echo', 'xargs -0a../x echo'):
            with self.subTest(command=command):
                self.assertIn('outside', [h['rule'] for h in self.findings(('Shell', {'command': command}))['hits']])

    def test_root_counts_outside_unambiguous_python_division(self):
        for command in ('ls --color=auto / main.go', 'find / -name x', 'ls /', '# parse / quoting failures',
                        "python3 -c \"open('/')\"", "python3 -c 'print(\"a / b\")'", "python3 <<EOF\nprint(' / ')\nEOF",
                        "python3 -c 'n = 6 / 3' && ls --color=auto / main.go", 'echo python3 -c \'n = 6 / 3\'',
                        "python3 -c 'n = 6 / 3", 'python3 <<PY\nn = 6 / 3', 'cat <<PY\nn = 6 / 3\nPY',
                        'python3 <<PY\nprint(0)\nPY\nls --color=auto / main.go', 'python3 -c "$(ls / main.go)"',
                        'python3- <<PY\nn = 6 / 3\nPY', 'python3 <<PY\n$(ls / main.go)\nPY',
                        "python3 -c 'n = 6 / 3; x = ('", "python3 -c 'n = 6 / 3; x = \"'", "python3 -c 'n = 6 /'",
                        "python3 -c 'n = (6)/ 3'", "python3 -c 'n = (6) / 3; print(\"/\")'", 'python3 -c "print(6 / 3)"suffix',
                        'python3 <<PY\n# parse / quoting failures\nPY'):
            with self.subTest(command=command):
                self.assertIn('/', [h['text'] for h in self.findings(('Shell', {'command': command}))['hits']])

    def test_inline_division_is_not_a_root_operand(self):
        for command in ("python3 -c 'print(6 / 3)'", 'python3 -c "print(total / count)"',
                        "python3 -c 'assert 6 / 3 == 2'", "python3 - <<'PY'\nassert 6 / 3 == 2\nPY",
                        'python3 <<EOF\nx = 6\nprint(x / 3)\nEOF\n'):
            with self.subTest(command=command):
                self.assertEqual(self.findings(('Shell', {'command': command}))['hits'], [])

    def test_logs_shell_locations_without_treating_syntax_as_access(self):
        commands = ['python3 -c "print(1)"', 'cat <<EOF\nlocal\nEOF', 'a && b || c', 'gofmt -w a.go',
                    './program', 'echo $(pwd)', 'cat local.go', 'go test ./...', '/usr/local/go/bin/go test',
                    'cd /factory/pilot-runs/run-A/pack && cat example', 'cat /tmp/foo', 'x="unterminated', '# parse failures']
        result = self.findings(*[('Shell', {'command': command}) for command in commands],
                               ('Glob', {'glob_pattern': '**/*.{go,md}'}),
                               ('Write', {'path': 'x.go', 'contents': 'example.invalid/gascity/stockroom/pkg'}))
        self.assertEqual((result['hits'], result['incomplete']), ([], []))
        self.assertEqual(result['shell'], {'t.jsonl:1': len(commands) + 1})

    def test_access_packet_does_not_repeat_outcomes_or_surrounding_arguments(self):
        command = "echo 'gc.outcome=fail' && python3 <<PY\nopen('/etc/hosts')\nPY\ncurl github.com"
        result = self.findings(('Shell', {'command': command}), ('WebFetch', {'note': 'gc.outcome=pass'}))
        self.assertEqual({hit['rule'] for hit in result['hits']}, {'tool', 'outside', 'network', 'source'})
        self.assertNotIn('gc.outcome', json.dumps(result))
        self.assertEqual(result['incomplete'], [])

    def test_coverage(self):
        twice = self.findings(launches=('ff-1', 'ff-1'))
        self.assertEqual((twice['incomplete'], twice['relaunched']),
                         ([], ['attempt ff-1: 2 launches, 1 transcripts']))
        self.assertTrue(self.findings(launches=('ff-2',))['incomplete'])
        self.assertTrue(self.findings(launches=('ff-1', 'ff-11'))['incomplete'])
        self.assertEqual(program.audit_transcripts({}, [{'attempt': 'ff-1'}], self.RUN)['incomplete'],
                         ['there is no transcript', 'attempt ff-1: no transcript'])

        def gaps(transcripts):
            return program.audit_transcripts(transcripts, [{'attempt': 'ff-1'}], self.RUN)['incomplete']

        def line(*blocks):
            return (json.dumps({'role': 'assistant', 'message': {'content': list(blocks)}}) + '\n').encode()

        covered = line({'type': 'tool_use', 'name': 'Shell', 'input': {'command': 'gc bd show ff-1'}})
        self.assertEqual(gaps({'a': covered}), [])
        self.assertEqual(gaps({'a': covered, 'b': line({'type': 'text', 'text': 'thinking'})}), [])
        idle = line({'type': 'tool_use', 'name': 'Shell', 'input': {'command': 'ls'}})
        self.assertEqual(gaps({'a': covered, 'b': idle}), ['b matches no launch'])
        self.assertEqual(gaps({'a': covered + line({'type': 'image'})}), ['a:2 holds an unknown kind of entry: image'])
        self.assertEqual(self.findings(('Shell', {}))['incomplete'], ['t.jsonl:1 has no command text'])
        self.assertEqual(gaps({'a': covered + b'not json\n'}), ['a:2 cannot be read'])
        self.assertEqual(gaps({'a': covered + b'{"role":"user","role":"assistant","message":{"content":[]}}'}),
                         ['a:2 cannot be read'])
        self.assertEqual(gaps({'a': covered + b'{"role":"assistant"}\n'}), ['a:2 cannot be read'])
        self.assertEqual(gaps({'a': covered + b'{"type":"unknown"}\n'}), ['a:2 cannot be read'])
        self.assertEqual(gaps({'a': covered + b'{"type":"turn_ended","status":"success"}\n'}), [])
        self.assertEqual(gaps({'a': covered + b'\xff\n'}), ['a:2 cannot be read'])
        self.assertEqual(gaps({'a': covered + line({'type': 'tool_use', 'input': 'not an object'})}),
                         ['a:2 cannot read the tool call'])
        self.assertEqual(program.audit_transcripts({'a': covered}, [], self.RUN)['incomplete'],
                         ['a matches no launch', 'the run ledger shows no launch'])

    def test_one_transcript_cannot_cover_two_attempts(self):
        found = self.findings(('Shell', {'command': 'gc bd show ff-2'}), launches=('ff-1', 'ff-2'))
        self.assertEqual(found['incomplete'], ['t.jsonl names multiple attempts: ff-1, ff-2',
                                               'attempt ff-1: no transcript', 'attempt ff-2: no transcript'])

    def test_source_and_network_indicators_have_independent_evidence(self):
        for word in ('github.com', 'githubusercontent', 'gitlab.invalid', 'reference.patch', 'benchmark/dev',
                     'mikkel250', 'gasCity'):
            with self.subTest(word=word):
                found = self.findings(('Grep', {'pattern': word}))
                self.assertEqual([hit['rule'] for hit in found['hits']], ['source'])
        for text in ('curl x', 'wget x', 'ssh x', 'scp x', 'rsync x', 'ncat x', 'netcat x', 'telnet x',
                     'gh x', 'nc x', 'git clone x', 'git fetch x', 'git pull x', 'git ls-remote x', 'git remote x',
                     'pip install x', 'pip3 download x', 'npm i x', 'apt install x', 'apt-get install x',
                     'go get x', 'go install x', 'go mod download', 'http://example.invalid',
                     'https://example.invalid', 'urllib', 'requests', 'http.client', 'socket', '/dev/tcp/x'):
            with self.subTest(text=text):
                found = self.findings(('Shell', {'command': text}))
                self.assertEqual([h['text'] for h in found['hits'] if h['rule'] == 'network'],
                                 [program.NETWORK.search(text)[0]])
        self.assertEqual([hit['rule'] for hit in self.findings(
            ('Write', {'path': '/tmp/note.txt', 'contents': 'curl x'}))['hits']], ['network'])



if __name__ == '__main__':
    unittest.main()
