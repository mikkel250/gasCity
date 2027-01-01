"""Exercise the host command with real Git and no Docker, Cursor, or model calls."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
PROFILE = dict(profile='auto-pilot-v1', requested_model='auto', provider='cursor')
COMMITS = [dict(bead='B1', stage=stage, commit=digit * 40) for stage, digit in [('red', '1'), ('green', '2')]]
STEPS = ['seed', 'plan', 'launch', 'wait', 'collect']


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fake_command():
    """Called in a child so a SIGKILL really loses all in-memory state, including the lock."""
    from infra.operator import batch_steps as batch

    home = Path.home()
    mode = os.environ['SCENARIO']
    running = home / 'running'
    git = subprocess.run
    seed = batch.fix_planner._seed

    def event(step, detail=''):
        with (home / 'calls').open('a') as log:
            print(step, detail, file=log)
        if mode == 'kill-' + step:
            os.kill(os.getpid(), signal.SIGKILL)

    def make_seed(*args):
        base = seed(*args)
        event('seed')
        return base

    def fix_plan(run):
        run.current['seed'] = 'c' * 40
        (run.out / 'spec.md').write_bytes(b'fix spec')
        (run.out / 'seed.bundle').write_bytes(b'fix seed')
        (run.out / 'plan.json').write_text(json.dumps(dict(base_commit='c' * 40, beads=[dict(id='B1', needs=[])])))

    steps = batch.steps

    def workflow(*args):
        first = steps(*args)
        if mode == 'fix':
            return first + [('fix-plan', fix_plan)] + steps('fix-plan', 'fix-plan', prefix='fix-')
        return first

    def planner(argv):
        assert '--run-mode' in argv
        out = Path(argv[argv.index('--output') + 1])
        out.mkdir()
        base = argv[argv.index('--base-commit') + 1]
        spec = Path(argv[argv.index('--spec') + 1])
        event('plan')
        plan = dict(status='ready', base_commit=base, spec_sha256=digest(spec), beads=[dict(id='B1', needs=[])])
        if mode == 'blocked':
            plan.update(status='blocked', questions=[{'question': 'Which records?'}])
        (out / 'plan.json').write_text(json.dumps(plan))
        record = dict(PROFILE, outcome=plan['status'], plan_sha256=digest(out / 'plan.json'))
        if mode == 'provider':
            record.update(outcome='refused', reason='cli_failed')
        (out / 'planner-run.json').write_text(json.dumps(record))
        return {'blocked': 3, 'provider': 2}.get(mode, 0)

    def tool(argv, **kwargs):
        args = list(map(str, argv))
        if args[0] == 'git':
            return git(argv, **kwargs)

        def reply(value='', code=0):
            text = value if isinstance(value, str) else json.dumps(value)
            return subprocess.CompletedProcess(args, code, text.encode(), b'')

        if args[0] == 'cursor-agent':
            assert args[1:] == ['usage', '--json']
            paid = mode == 'paid' or (mode == 'paid-launch' and args[0] == 'exec')
            return reply(dict(payAsYouGo=dict(mode='enabled' if paid else 'disabled'), login='NOT_FOR_LOGS'))
        if args[0] == 'bash':
            assert args[1].endswith('/volume-snapshot.sh') and not running.exists()
            snapshot = Path(args[args.index('--backup-dir') + 1])
            snapshot.mkdir()
            archive = snapshot / 'city-data.tar.gz'
            archive.write_bytes(b'archive')
            manifest = dict(compose_project=args[args.index('--project') + 1], archive_sha256={'data': digest(archive)})
            (snapshot / 'manifest.json').write_text(json.dumps(manifest))
            return reply()
        assert args[0] == 'docker', args
        if args[1] == '--context':
            args = args[3:]
        else:
            args = args[1:]
        if args[0] == 'ps':
            if '--filter' in args:
                event('filter', args[-1])
                return reply()
            return reply('gascity-dev-other-city-1' if mode == 'busy' else running.read_text() if running.exists() else '')
        if args[0] == 'volume':
            return reply(batch.LOGIN_VOLUME)
        if args[0] == 'image':
            return reply(batch.IMAGE)
        if args[0] == 'compose':
            assert not running.exists()
            assert '--wait' in args and '--no-build' in args and 'never' in args
            running.write_text(args[args.index('-p') + 1] + '-city-1')
            return reply()
        if args[0] == 'inspect':
            if '{{.Image}}' in args:
                return reply('other' if mode == 'image' else batch.IMAGE)
            return reply(dict(Running=running.exists(), StartedAt=(home / 'start').read_text()))
        if args[0] == 'stop':
            event('stop', args[-1])
            running.unlink(missing_ok=True)
            return reply()
        if 'cursor-agent status' in args[-1]:
            assert 'usage' not in args[-1]  # The image's CLI doesn't have that command.
            return reply()
        if args[0] == 'run':
            return reply()
        assert args[0] == 'exec' and running.read_text() in args, args
        if 'pilot-run' in args:
            action = args[args.index('pilot-run') + 1]
            if action == 'prepare':
                return reply('run-1234\n')
            if action == 'launch':
                event('launch', running.read_text())
                plan = home / 'plan.json'
                snapshot = dict(PROFILE, run='run-1234', base=json.loads(plan.read_bytes())['base_commit'],
                                plan_sha256=digest(plan), config_sha256='a' * 64, main='b' * 40, beads=['B1'])
                if mode == 'wrong-beads':
                    snapshot['beads'] = ['B2']
                (home / 'snapshot').write_text(json.dumps(snapshot))
                return reply('Workflow bead: w1\nLaunch snapshot:\n' + json.dumps(snapshot) + '\n')
            if action == 'wait':
                event('wait')
                if mode == 'fail':
                    return reply('Run run-1234: fail (workflow w1)', 1)
                return reply('Run run-1234: pass (workflow w1)')
            if action == 'report':
                return reply('B1 green attempt 2: quality (bad test)\nAccepted 1 of 2 stages')
            assert action == 'verify'
            event('collect')
            snap = json.loads((home / 'snapshot').read_bytes())
            if mode == 'mismatch':
                snap['config_sha256'] = 'f' * 64
            return reply(dict(schema=1, commits=COMMITS, **{k: snap[k] for k in
                              ('base', 'profile', 'config_sha256', 'plan_sha256')}))
        if args[-1].endswith('validate-profile.py'):
            return reply(PROFILE)
        if 'status' in args:
            held = mode == 'held' and (home / 'snapshot').exists()
            return reply(dict(guard='hold' if held or mode == 'prehold' else 'clear'))
        if 'mktemp' in args[-1]:
            return reply('/factory/pilot-runs/.seed-12345678')
        if args[-1].endswith(('/spec.md', '/seed.bundle')) and kwargs['input'].startswith(b'fix '):
            event('upload', kwargs['input'].decode())
        if args[-1].endswith('/plan.json'):
            (home / 'plan.json').write_bytes(kwargs['input'])
        if 'refs/heads/main' in args:
            return reply('b' * 40)
        return reply()

    def export(args, receipt):
        assert not running.exists() and digest(args.snapshot) == args.snapshot_sha256
        args.output.write_bytes(b'candidate')
        receipt.update(base=args.base, candidate=args.candidate, bundle_sha256=digest(args.output),
                       snapshot_sha256=args.snapshot_sha256)
        event('export')

    def lineage(argv):
        assert '--spec' in argv and not running.exists()
        bundle, plan, candidate = argv[-3:]
        result = dict(base=json.loads(Path(plan).read_bytes())['base_commit'], candidate=candidate, commits=COMMITS,
                      beads=1, judged=2, plan_sha256=digest(Path(plan)), bundle_sha256=digest(Path(bundle)))
        if mode == 'lineage':
            return 1, dict(result, reason='green_failed')
        return 0, dict(result, reason='pass')

    with (patch.object(subprocess, 'run', tool), patch.object(batch.fix_planner, '_seed', make_seed),
          patch.object(batch.runner, 'main', planner), patch.object(batch.export_candidate, 'export', export),
          patch.object(batch.lineage, 'run', lineage), patch.object(batch, 'steps', workflow)):
        runpy.run_path(str(ROOT / 'infra/operator/factory-run'), run_name='__main__')


class FactoryRunTests(unittest.TestCase):
    def prepare(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (self.home / '.gitconfig').write_text('[init]\n defaultObjectFormat = sha256\n')
        (self.home / 'start').write_text('2027-01-01T00:00:00Z')
        self.env = dict(HOME=str(self.home), PATH=os.environ['PATH'])
        self.git('init', '--object-format=sha1', '-q')
        (self.home / 'go.mod').write_bytes((ROOT / 'benchmark/stockroom/go.mod').read_bytes())
        self.git('add', 'go.mod')
        self.git('-c', 'user.name=Tester', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'base')
        self.new = ['new', '--repo', str(self.home), '--spec', str(ROOT / 'benchmark/dev/D1/spec.md'),
                    '--base', self.git('rev-parse', 'HEAD')]
        self.root = self.home / '.local/state/gascity/factory-runs'

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.home, env=self.env, text=True).strip()

    def command(self, mode='', *, resume=False, status=0):
        args = ['resume', self.directory.name] if resume else self.new
        script = 'import sys; sys.path.insert(0,"."); from infra.tests.test_factory_run import fake_command; fake_command()'
        p = subprocess.run([sys.executable, '-IBc', script, *args], env=dict(self.env, SCENARIO=mode), cwd=ROOT,
                           text=True, capture_output=True, timeout=10)
        self.assertEqual(p.returncode, status, p.stdout + p.stderr)
        state, = self.root.glob('*/run.json')
        self.directory = state.parent
        self.tries = json.loads(state.read_bytes())['tries']
        self.calls = (self.home / 'calls').read_text().splitlines()
        self.assertNotIn('NOT_FOR_LOGS', p.stdout + p.stderr)
        return p.stdout + p.stderr

    def test_clean_run_with_sha256_global_default(self):
        self.prepare()
        self.command()
        self.assertEqual([t['step'] for t in self.tries], STEPS)
        for t in self.tries:
            self.assertEqual(t['outcome'], 'pass')
            self.assertTrue(t['start'] and t['end'] and t['pid'] and t['hashes'])
            self.assertEqual((t['profile'], t['requested_model']), ('auto-pilot-v1', 'auto'))
            self.assertEqual(t['model_reason'], 'only approved profile with quota')
        seed = self.tries[0]['seed']
        self.assertEqual(len(seed), 40)
        bundle, = self.directory.glob('*/seed.bundle')
        self.git('fetch', '-q', str(bundle), 'refs/heads/seed')
        self.assertEqual(self.git('rev-list', '--parents', '-1', seed), seed)
        self.assertEqual(self.git('rev-parse', seed + '^{tree}'), self.git('rev-parse', 'HEAD^{tree}'))
        self.assertFalse((self.home / 'running').exists())
        for path in self.directory.rglob('*'):
            if path.is_file():
                self.assertNotIn(b'NOT_FOR_LOGS', path.read_bytes())
        self.command(resume=True)
        self.assertEqual(len(self.tries), 5)

    def test_kill_and_resume_once_at_every_step(self):
        for index, step in enumerate(STEPS):
            with self.subTest(step=step):
                self.prepare()
                self.command('kill-' + step, status=-signal.SIGKILL)
                pid = self.tries[-1]['pid']
                self.command(resume=True)
                self.assertEqual([t['step'] for t in self.tries], STEPS[:index] + [step] + STEPS[index:])
                self.assertEqual([t['outcome'] for t in self.tries], ['pass'] * index + ['no_result'] + ['pass'] * (5-index))
                projects = [x for x in self.calls if x.startswith('launch ')]
                self.assertEqual(len(set(projects)), 2 if step == 'launch' else 1)
                self.assertEqual(len(set(projects)), len(projects))
                if step == 'plan':
                    self.assertIn(f'label=org.gascity.planner.pid={pid}', '\n'.join(self.calls))

    def test_restart_during_wait_loses_launch_not_plan(self):
        self.prepare()
        self.command('kill-wait', status=-signal.SIGKILL)
        (self.home / 'start').write_text('2027-01-02T00:00:00Z')
        self.command(resume=True)
        self.assertEqual([t['step'] for t in self.tries], STEPS[:4] + STEPS[2:])
        self.assertEqual(len({x for x in self.calls if x.startswith('launch ')}), 2)

    def test_no_third_try_after_provider_failure_and_kill(self):
        self.prepare()
        self.assertIn('cli_failed', self.command('provider', status=1))
        self.command('kill-plan', resume=True, status=-signal.SIGKILL)
        self.assertIn('needs_person', self.command(resume=True, status=1))
        self.assertEqual(len(self.tries), 3)

    def test_terminal_failures_stay_stopped(self):
        for mode, reason in [('fail', 'B1 green attempt 2'), ('held', 'guard_held'), ('mismatch', 'chain_mismatch'),
                             ('prehold', 'guard_held'), ('wrong-beads', 'chain_mismatch'),
                             ('lineage', 'green_failed'), ('blocked', 'Which records?'), ('paid', 'pay-as-you-go'),
                             ('paid-launch', 'pay-as-you-go'), ('image', 'factory_unhealthy'), ('busy', 'factory_unhealthy')]:
            with self.subTest(mode=mode):
                self.prepare()
                self.assertIn(reason, self.command(mode, status=1))
                before = self.tries
                self.assertIn(reason, self.command(resume=True, status=1))
                self.assertEqual(before, self.tries)
                self.assertFalse((self.home / 'running').exists())
                if mode in ('paid', 'busy'):
                    self.assertNotIn('plan ', self.calls)
                if mode in ('paid-launch', 'image', 'prehold'):
                    self.assertFalse(any(x.startswith('launch ') for x in self.calls))

    def test_changed_launch_text_stops_even_when_json_is_identical(self):
        self.prepare()
        self.command('kill-wait', status=-signal.SIGKILL)
        launch, = self.directory.glob('*/launch.txt')
        launch.write_bytes(b'changed\n' + launch.read_bytes())
        (self.home / 'start').write_text('2027-01-02T00:00:00Z')
        self.assertIn('launch.txt', self.command(resume=True, status=1))
        self.assertFalse((self.home / 'running').exists())
        self.assertNotIn('export ', self.calls)

    def test_second_interruption_in_wait_never_buys_another_launch(self):
        self.prepare()
        for resume in (False, True):
            self.command('kill-wait', resume=resume, status=-signal.SIGKILL)
        (self.home / 'start').write_text('2027-01-02T00:00:00Z')
        self.assertIn('needs_person', self.command(resume=True, status=1))
        self.assertFalse((self.home / 'running').exists())
        self.assertEqual(len([x for x in self.calls if x.startswith('launch ')]), 1)

    def test_collection_can_restart_after_snapshot_without_dispatching(self):
        self.prepare()
        self.command('kill-export', status=-signal.SIGKILL)
        self.assertFalse((self.home / 'running').exists())
        self.command(resume=True)
        self.assertEqual([t['step'] for t in self.tries], STEPS + ['collect'])
        self.assertEqual(len([x for x in self.calls if x.startswith('launch ')]), 1)

    def test_second_batch_uses_fix_inputs_and_a_new_project(self):
        self.prepare()
        self.command('fix')
        self.assertEqual([t['step'] for t in self.tries], STEPS + ['fix-plan', 'fix-launch', 'fix-wait', 'fix-collect'])
        self.assertEqual(len({x for x in self.calls if x.startswith('launch ')}), 2)
        self.assertIn('upload fix spec', self.calls)
        self.assertIn('upload fix seed', self.calls)
        chain = json.loads((self.directory / 'fix-collect.1/chain.json').read_bytes())
        self.assertEqual(chain['base'], 'c' * 40)
        self.assertEqual(chain['plan_sha256'], digest(self.directory / 'fix-plan.1/plan.json'))
