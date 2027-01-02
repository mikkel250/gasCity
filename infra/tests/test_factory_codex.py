"""factory-run on a Codex account: a fake host with no Docker, login or model call. See codex/login.py for the real CLI."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from infra.operator import codex, factory_limits as limits
from infra.planner import runner
from infra.tests import test_factory_run as host
from infra.tests.test_planner_runner import codex_stream

ACCOUNT = hashlib.sha256(b'first account').hexdigest()[:12]
OTHER = hashlib.sha256(b'another account').hexdigest()[:12]
NOW = 1798848000
COMMAND = 'import sys; sys.path.insert(0, "."); from infra.tests.test_factory_codex import fake_command; fake_command()'
LOGIN_ACTIONS = ('probe', 'copy', 'remove')


def usage(**changes):
    """What codex_container.py prints for a healthy Plus account, with text that must never be recorded."""
    row = dict(planType='plus', spendLimit=False, credits=dict(hasCredits=False, unlimited=False, balance='0'),
               windows=[dict(usedPercent=10, windowDurationMins=300, resetsAt=NOW + 9000),
                        dict(usedPercent=40, windowDurationMins=10080, resetsAt=NOW + 400000)])
    answer = dict(account=ACCOUNT, expires=NOW + 864000, type='chatgpt', refreshed=True, planType='plus', limits=row, others=[],
                  email='NOT_FOR_LOGS')
    row.update({k: changes.pop(k) for k in ('credits', 'windows', 'spendLimit') if k in changes})
    if 'limitPlan' in changes:
        row['planType'] = changes.pop('limitPlan')
    return dict(answer, **changes)


def session(when, /, **changes):
    name = '01a2d687-0730-7db1-8c0c-e144a62d68bb'
    stamp = limits.utc(when).replace('Z', '.154Z')
    return dict(dict(type='session', id=name, file=f'rollout-x-{name}.jsonl', cwd=codex.SEATS[0], started=stamp, at=stamp,
                     models=[['gpt-6-luna', 'medium']], state='task_complete', error='usage_limit_exceeded',
                     message='NOT_FOR_LOGS'), **changes)


def marker(when, /, **changes):
    return dict(dict(id='abc-123', guard='inflight', phase='worker', cli='codex', provider=None, reaped_all=False,
                     at=limits.utc(when), **{'class': 'reservation'}), **changes)


def fake_command():
    """Layer the Codex CLI and login containers over the fake host of the other profiles, in a killable child."""
    from infra.operator import batch_steps as batch
    from infra.reviewer import review_steps

    home, case = Path.home(), json.loads(os.environ.get('CODEX', '{}'))
    program, run_path = codex.PROGRAM.read_text(), runpy.run_path
    spent = home / 'spent'  # Holds the reset of the window that the last refusal used up.

    def event(step, detail=''):
        with (home / 'calls').open('a') as log:
            print(step, detail, file=log)
        if os.environ.get('KILL_AT') == step:
            os.kill(os.getpid(), signal.SIGKILL)

    def answer(value):
        return subprocess.CompletedProcess((), 0, json.dumps(value).encode(), b'NOT_FOR_LOGS')

    def layered(*args, **kwargs):
        tool, start, planner = subprocess.run, runner.run_container, runner.main
        steps = {name: getattr(review_steps, name) for name in ('review', 'plan_fix', 'recheck')}
        probes = [0]

        def reading(refresh):
            probes[0] += 1
            event('probe', refresh)
            value = usage(**case.get('usage', {}))
            if (at := case.get('from_probe')) and probes[0] < at:
                value = usage()
            if 'CLIMB' in os.environ:  # Three points per reading.
                count = (home / 'calls').read_text().count('probe ')
                value['limits']['windows'][0]['usedPercent'] += 3 * count
                value['limits']['windows'][1]['usedPercent'] += count
            if spent.exists() and time.time() < int(spent.read_text()):
                value['limits']['windows'][0].update(usedPercent=100, resetsAt=int(spent.read_text()))
                value.update(case.get('after_limit', {}))
            return value

        def refuse():
            spent.write_text(str(int(time.time()) + 600))

        def run(argv, **options):
            args = list(map(str, argv))
            assert args[0] != 'cursor-agent' and 'claude-factory-up' not in args[0], args
            (home / 'argv').open('a').write(json.dumps(args[:-1]) + json.dumps(options.get('env', {})) + '\n')
            if program in args:
                action = args[args.index(program) + 1]
                mounts = ' '.join(a for a in args if a.startswith('type='))
                if action == 'sessions':
                    event('sessions')
                    if case.get('unreadable'):
                        return subprocess.CompletedProcess((), 1, b'', b'')
                    now = int(time.time())
                    rows = [dict(type='login', account=case.get('worker_account', ACCOUNT))]
                    if case.get('limit') == 'batch' and (home / 'snapshot').exists():
                        refuse()
                        rows.append(session(now, **case.get('session', {})))
                    return subprocess.CompletedProcess((), 0, '\n'.join(map(json.dumps, rows)).encode(), b'')
                assert args[:3] == ['docker', 'run', '--rm'] and codex.IMAGE in args and '--log-driver' in args
                assert action in LOGIN_ACTIONS
                if action == 'probe':
                    assert 'src=gascity-codex-login-2,dst=/login' in mounts
                    return answer(reading(args[-1]))
                assert 'dst=/login' not in mounts and args[args.index('--network') + 1] == 'none'
                if action == 'copy':
                    assert 'volume-subpath=run/auth.json' in mounts and '_city-home,dst=/to' in mounts
                    event('copying')
                    (home / 'login-copy').write_text(mounts.split('src=')[-1].split(',')[0])
                    if case.get('copy') == 'hangs':
                        raise subprocess.TimeoutExpired('docker', 90)
                    event('copied')
                    return answer(dict(copied=True))
                event('removing')
                if 'KEEP_COPY' in os.environ:
                    return answer(dict(removed=False))
                assert (home / 'login-copy').read_text() + ',' in mounts or not (home / 'login-copy').exists()
                (home / 'login-copy').unlink(missing_ok=True)
                event('removed-copy')
                return answer(dict(removed=True))
            if args[:3] == ['docker', 'volume', 'ls']:
                kept = home / 'login-copy'
                volume = kept.read_text() if kept.exists() else ''
                return subprocess.CompletedProcess((), 0, volume.encode(), b'')
            if 'pilot-run' in args and args[args.index('pilot-run') + 1] == 'launch':
                assert (home / 'login-copy').exists()
            if 'pilot-run' in args and args[args.index('pilot-run') + 1] == 'wait' and case.get('limit') == 'batch':
                event('wait')
                return subprocess.CompletedProcess((), case.get('wait', 2), b'Run run-1234: fail', b'')
            if args[-1] == 'status' and case.get('limit') == 'batch' and (home / 'snapshot').exists():
                if case.get('wait') == 0:
                    return answer(dict(guard='clear', markers=[]))
                return answer(dict(marker(int(time.time())), markers=[marker(int(time.time()), **case.get('marker', {}))]))
            return tool(argv, **options)

        def cli(command, name, stdout, stderr, timeout, **options):
            assert runner.CODEX_EXEC in command and 'volume-subpath=run/auth.json' in ' '.join(command)
            event('call')
            step = json.loads(next((home / '.local/state/gascity/factory-runs').glob('*/run.json')).read_bytes())['tries'][-1]['step']
            failure = case.get('call', {}).get(step) or ('limit' if case.get('limit') == step else None)
            if failure == 'limit':
                refuse()
            if failure in ('auth-bridge', 'credential_leak', 'timeout'):
                raise runner.Refused({'auth-bridge': 'auth'}.get(failure, failure), 'NOT_FOR_LOGS')
            stdout.write_bytes(codex_stream(failure or 'ok'))
            stderr.write_bytes(b'')
            return {'limit': 1, 'auth': 1}.get(failure, 0)

        def model(out, volume):
            assert volume == 'gascity-codex-login-2'
            number = len(list(out.glob('*.stream')))
            (out / 'prompt').write_text('x')
            command = runner.container_command('gascity-planner-x', codex.IMAGE, 'bridge', runner.cli_arguments(runner.CODEX_MODEL),
                                               login_volume=volume, entrypoint=runner.CODEX, prompt_file=out / 'prompt')
            return runner.run_container(command, 'gascity-planner-x', out / f'{number}.stream', out / f'{number}.err', 900)

        def plan(argv):
            out = Path(argv[argv.index('--output') + 1])
            for _ in range(case.get('calls', 1)):
                status = model(out.parent, argv[argv.index('--login-volume') + 1])
                assert status == 0
            return planner(argv)

        def reviewed(name):
            def call(*args, **options):
                try:
                    if model(args[4 if name == 'plan_fix' else -1] if name != 'plan_fix' else args[3], options['login_volume']):
                        return dict(outcome='no_result', reason='no_result')
                except Exception as exc:  # As the reviewer does: every unexpected exception becomes a retry.
                    return dict(outcome='no_result', reason=getattr(exc, 'reason', 'internal_error'))
                return steps[name](*args, **options)
            return call

        with (patch.object(subprocess, 'run', run), patch.object(runner, 'run_container', cli), patch.object(runner, 'main', plan),
              patch.multiple(review_steps, **{name: reviewed(name) for name in steps})):
            return run_path(*args, **kwargs)

    with (patch.object(host, 'PROFILE', dict(profile='codex-pilot-v1', requested_model='gpt-6-luna', provider='codex')),
          patch.object(batch, 'IMAGE', codex.IMAGE), patch.object(batch, 'LOGIN_VOLUME', 'gascity-codex-login-2'),
          patch.object(runpy, 'run_path', layered)):
        host.fake_command()


class CodexRunTests(unittest.TestCase):
    prepare, git, advance = (getattr(host.FactoryRunTests, name) for name in ('prepare', 'git', 'advance'))

    def setUp(self):
        self.prepare()
        self.env['CLOCK'] = str(NOW)
        self.new += ['--profile', 'codex-pilot-v1', '--account', '2']

    def invoke(self, *args, mode='', status=0, kill=None, **case):
        env = dict(self.env, SCENARIO=mode, CODEX=json.dumps(case), **({'KILL_AT': kill} if kill else {}))
        done = subprocess.run([sys.executable, '-IBc', COMMAND, *args], cwd=host.ROOT, env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(done.returncode, -signal.SIGKILL if kill else status, done.stdout + done.stderr)
        self.assertNotIn('NOT_FOR_LOGS', done.stdout + done.stderr)
        states = list(self.root.glob('*/run.json'))
        if states:
            self.path, = states
            self.data = json.loads(self.path.read_bytes())
            self.tries = self.data['tries']
            self.assertNotIn('NOT_FOR_LOGS', self.path.read_text())
        self.events = (self.home / 'calls').read_text().splitlines() if (self.home / 'calls').exists() else []
        return done.stdout + done.stderr

    def resume(self, **options):
        return self.invoke('resume', self.path.parent.name, **options)

    def count(self, step):
        return sum(event.split()[0] == step for event in self.events)

    def outcomes(self, step):
        return [t['outcome'] for t in self.tries if t['step'] == step]

    def test_queue_through_tick_with_limits_in_planning_and_in_a_batch_and_a_fix_round(self):
        self.env['CLIMB'] = '1'
        self.invoke('queue', 'add', *self.new[1:], '--merge')
        self.assertIn('account 2', self.invoke('queue', 'show'))
        self.invoke('tick', mode='fix', limit='plan', status=75)
        self.assertEqual(self.outcomes('plan'), ['paused'])
        self.assertEqual(self.data['summary']['until'], limits.utc(NOW + 600))
        before = self.events
        self.invoke('tick', mode='fix')
        self.assertEqual(self.events, before)  # Not due yet.
        self.advance()
        self.invoke('tick', mode='fix', limit='batch', status=75)
        self.assertEqual((self.outcomes('launch'), self.outcomes('wait')), (['invalidated'], ['paused']))
        self.assertFalse((self.home / 'login-copy').exists())
        self.assertFalse((self.home / 'city').exists())
        self.advance()
        self.invoke('tick', mode='fix')
        self.assertEqual(self.data['summary']['outcome'], 'merged')
        self.assertEqual((self.outcomes('plan'), self.outcomes('launch')), (['paused', 'pass'], ['invalidated', 'pass']))
        self.assertEqual([t['step'] for t in self.tries[-10:]],
                         ['collect', 'review', 'fix-plan', 'fix-launch', 'fix-wait', 'fix-collect', 'recheck', 'publish', 'merge', 'sync-fork'])
        self.assertEqual(self.count('copied'), 3)
        self.assertFalse((self.home / 'login-copy').exists())
        for t in self.tries:
            self.assertEqual((t['account'], t['subscription'], t['profile']), (2, 'codex-2', 'codex-pilot-v1'))
            self.assertEqual(t.get('account_hash', ACCOUNT), ACCOUNT)
            self.assertFalse(t.get('login_copy'))
        calls = [row for t in self.tries for row in t.get('usage', []) if 'call' in row]
        self.assertEqual(len(calls), 5)
        self.assertIsNone(calls[0]['tokens'])  # The refused call used none.
        self.assertGreater(calls[1]['tokens']['input_tokens'], 0)
        for path in self.path.parent.rglob('*'):
            if path.is_file():
                self.assertNotIn(b'NOT_FOR_LOGS', path.read_bytes())

    def test_clean_run_probes_before_every_call_and_launch_and_prints_points(self):
        self.env['CLIMB'] = '1'
        screen = self.invoke(*self.new, calls=3)
        model = [e.split()[0] for e in self.events if e.split()[0] in ('probe', 'call', 'copied', 'launch')]
        self.assertEqual(model, ['probe', 'call'] * 3 + ['probe', 'copied', 'launch', 'probe', 'probe', 'call', 'probe'])
        readings = [row['reading'] for t in self.tries for row in t.get('usage', []) if 'reading' in row]
        self.assertEqual(self.data['summary']['cost'], {'codex-2': dict(week_points=6, five_hour_points=18)})
        self.assertIn('"five_hour_points": 18', screen)
        self.assertEqual(readings[0]['five_hour'], dict(used=13, reset=NOW + 9000))
        self.assertEqual(self.data['account_hashes'], {'2': ACCOUNT})

    def test_the_account_option_goes_with_codex_only(self):
        for args in (self.new[:-2], [*self.new[:-4], '--account', '2'], [*self.new[:-1], '3']):
            done = subprocess.run([sys.executable, '-IBc', COMMAND, *args], cwd=host.ROOT, env=dict(self.env, SCENARIO=''),
                                  capture_output=True, text=True, timeout=20)
            self.assertEqual(done.returncode, 2, done.stderr)
            self.assertIn('--account', done.stderr)
        self.assertFalse(self.root.exists() and list(self.root.glob('*/run.json')))

    def test_keys_tokens_and_addresses_in_the_shell_are_refused_before_any_step(self):
        for name in ('OPENAI_API_KEY', 'CODEX_API_KEY', 'OPENAI_BASE_URL', 'CHATGPT_BASE_URL', 'CODEX_ACCESS_TOKEN', 'DOCKER_HOST'):
            with self.subTest(name):
                done = subprocess.run([sys.executable, '-IBc', COMMAND, *self.new], cwd=host.ROOT,
                                      env=dict(self.env, SCENARIO='', **{name: ''}), capture_output=True, text=True, timeout=20)
                self.assertEqual(done.returncode, 1)
                self.assertIn('unset ' + name, done.stderr)
                self.assertFalse(list(self.root.glob('*/run.json')))

    def test_money_plan_and_login_stops_are_final_at_every_kind_of_step(self):
        credits = dict(hasCredits=False, unlimited=False, balance='0')
        for name, change, reason in (
                ('paid credits', dict(credits=dict(credits, hasCredits=True, balance='5')), 'credits'),
                ('contradiction', dict(credits=dict(credits, balance='5')), 'credits'),
                ('unlimited', dict(credits=dict(credits, unlimited=True)), 'credits'),
                ('missing', dict(credits=None), 'missing'), ('no flag', dict(credits=dict(unlimited=False)), 'missing'),
                ('words', dict(credits=dict(credits, balance='none')), 'unclear'), ('nan', dict(credits=dict(credits, balance='NaN')), 'unclear'),
                ('number', dict(credits=dict(credits, balance=0)), 'unclear'), ('spend', dict(spendLimit=True), 'spending'),
                ('pro', dict(planType='pro', limitPlan='pro'), 'Plus'), ('two plans', dict(limitPlan='free'), 'Plus'),
                ('api key', dict(type='apiKey'), 'ChatGPT login'), ('dead login', dict(error='login'), 'codex-login 2 again'),
                ('short token', dict(expires=NOW + 60), 'codex-login 2 again')):
            with self.subTest(name):
                self.setUp()
                self.assertIn(reason, self.invoke(*self.new, usage=change, status=1))
                self.assertEqual((self.tries[-1]['step'], self.tries[-1]['outcome']), ('plan', 'fail'))
                self.assertEqual(self.count('call'), 0)
                self.assertIn(reason, self.resume(status=1))
                self.assertEqual(len(self.tries), 2)
        # The same stop between two planner calls, at the launch and where the reviewer would hide it.
        for probe, step, calls in ((2, 'plan', 1), (3, 'launch', 2), (5, 'review', 2)):
            with self.subTest(step=step):
                self.setUp()
                self.assertIn('credits', self.invoke(*self.new, calls=2, from_probe=probe, status=1,
                                                     usage=dict(credits=dict(credits, hasCredits=True))))
                self.assertEqual((self.tries[-1]['step'], self.tries[-1]['outcome'], self.count('call')), (step, 'fail', calls))
                self.assertFalse((self.home / 'login-copy').exists())
                self.assertIn('credits', self.resume(status=1))

    def test_token_life_covers_the_next_call_not_the_whole_run(self):
        # Enough for planning, too little for a batch: nothing is launched or copied.
        self.assertIn('110 minutes', self.invoke(*self.new, usage=dict(expires=NOW + 100 * 60), status=1))
        self.assertEqual((self.tries[-1]['step'], self.count('call'), self.count('copying')), ('launch', 1, 0))
        # A refresh that fails for now only matters once the old token is too short, and then it's a fault.
        self.setUp()
        self.invoke(*self.new, usage=dict(refreshed=False))
        self.setUp()
        self.assertIn('could not be refreshed', self.invoke(*self.new, usage=dict(refreshed=False, expires=NOW + 60), status=1))
        self.assertEqual(self.tries[-1]['outcome'], 'no_result')

    def test_unreadable_usage_is_a_fault_not_zero(self):
        for change in (dict(error='usage'), dict(windows=[dict(usedPercent='1', windowDurationMins=300, resetsAt=NOW + 9)]),
                       dict(windows=[dict(usedPercent=1, windowDurationMins=300, resetsAt=None)]), dict(expires=None),
                       dict(windows=[dict(usedPercent=1, windowDurationMins=300, resetsAt=NOW + 9)] * 2), dict(expires=10**15),
                       dict(limits=None), dict(error='unexpected')):
            with self.subTest(change=change):
                self.setUp()
                self.invoke(*self.new, usage=change, status=1)
                self.assertEqual((self.tries[-1]['outcome'], self.count('call')), ('no_result', 0))

    def test_changed_account_is_refused(self):
        self.invoke(*self.new, limit='plan', status=75)
        self.advance()
        self.assertIn('another ChatGPT account', self.resume(usage=dict(account=OTHER), status=1))
        self.assertEqual(self.tries[-1]['outcome'], 'fail')
        self.assertEqual(self.tries[-1]['account_hash'], OTHER)
        self.assertEqual(self.count('call'), 1)
        self.setUp()
        self.assertIn('login was changed', self.invoke(*self.new, worker_account=OTHER, status=1))
        self.assertEqual(self.tries[-1]['outcome'], 'fail')
        self.assertFalse((self.home / 'login-copy').exists())

    def test_a_limit_pauses_every_headless_step(self):
        for step in ('plan', 'review', 'fix-plan', 'recheck'):
            with self.subTest(step):
                self.setUp()
                self.invoke(*self.new, mode='fix', limit=step, status=75)
                last = self.tries[-1]
                self.assertEqual((last['step'], last['outcome'], last['until']), (step, 'paused', limits.utc(NOW + 600)))
                self.assertEqual(last['rejection']['codex_error_info'], 'usage_limit_exceeded')
                self.assertEqual((last['limit']['provider'], last['limit']['window']), ('codex-2', 'five_hour'))
                self.assertEqual(self.data['summary']['cost'], {'codex-2': {'week_points': 0, 'five_hour_points': 'unavailable'}})
                self.advance()
                self.resume(mode='fix')
                self.assertEqual(self.data['summary']['outcome'], 'ready to publish')
                self.assertEqual(self.outcomes(step), ['paused', 'pass'])

    def test_both_windows_spent_wait_for_the_later_reset(self):
        week = NOW + 300000
        windows = [dict(usedPercent=100, windowDurationMins=300, resetsAt=NOW + 600),
                   dict(usedPercent=99, windowDurationMins=10080, resetsAt=week)]
        self.invoke(*self.new, limit='plan', usage=dict(windows=windows), status=75)
        self.assertEqual((self.tries[-1]['limit']['window'], self.tries[-1]['limit']['reset']), ('seven_day', week))

    def test_full_windows_alone_never_stop_a_run(self):
        windows = [dict(usedPercent=101, windowDurationMins=minutes, resetsAt=NOW + 600) for minutes in (300, 10080)]
        self.invoke(*self.new, usage=dict(windows=windows))
        self.assertEqual(self.data['summary']['outcome'], 'ready to publish')
        # Nor do they explain another failure.
        self.setUp()
        self.invoke(*self.new, usage=dict(windows=windows), call=dict(review='timeout'), status=1)
        self.assertEqual(self.tries[-1]['outcome'], 'no_result')

    def test_refusal_without_a_usable_reset_waits_a_quarter_of_an_hour_and_needs_a_person_the_second_time(self):
        for after in (dict(error='usage'), dict(limits=usage()['limits'])):
            with self.subTest(after=after):
                self.setUp()
                self.invoke(*self.new, limit='plan', after_limit=after, status=75)
                self.assertEqual((self.tries[-1]['limit']['window'], self.tries[-1]['until']), ('unknown', limits.utc(NOW + 900)))
                self.advance(901)
                self.invoke('tick', limit='plan', after_limit=after, status=1)
                self.assertEqual(self.data['summary']['outcome'], 'needs_person')
        # Credits that turn up at the limit are the danger, so they stop the run, also where the reviewer hides exceptions.
        for step in ('plan', 'review'):
            self.setUp()
            self.assertIn('credits', self.invoke(*self.new, limit=step, status=1, after_limit=dict(
                limits=usage(credits=dict(hasCredits=True, unlimited=False, balance='1'))['limits'])))
            self.assertEqual((self.tries[-1]['step'], self.tries[-1]['outcome']), (step, 'fail'))

    def test_login_model_and_leak_refusals_stop_every_step(self):
        for step in ('plan', 'review', 'fix-plan', 'recheck'):
            for failure, reason in (('auth', 'codex-login 2 again'), ('auth-bridge', 'codex-login 2 again'),
                                    ('reroute', 'another model'), ('credential_leak', 'login value')):
                with self.subTest(step=step, failure=failure):
                    self.setUp()
                    self.assertIn(reason, self.invoke(*self.new, mode='fix', call={step: failure}, status=1))
                    self.assertEqual((self.tries[-1]['step'], self.tries[-1]['outcome']), (step, 'fail'))

    def test_kills_around_a_refused_call_keep_it_a_pause(self):
        for point in ('pause-running', 'pause-paused', 'pause-summary'):
            with self.subTest(point):
                self.setUp()
                self.invoke(*self.new, limit='review', kill=point)
                self.assertIn('limit', self.tries[-1])
                self.resume(status=75)
                self.advance()
                self.resume()
                self.assertEqual(self.outcomes('review'), ['paused', 'pass'])
        # Killed after the refusal was saved and before the reset was read.
        for when, status in ((0, 75), (5000, 0)):
            with self.subTest(when=when):
                self.setUp()
                self.invoke(*self.new, limit='plan', status=75)
                last = self.tries[-1]
                for key in ('limit', 'until', 'progress', 'reason', 'end'):
                    last.pop(key)
                last.update(outcome='running')
                self.data.pop('summary')
                self.path.write_text(json.dumps(self.data))
                self.env['CLOCK'] = str(NOW + when)
                self.resume(status=status)
                self.assertEqual(self.tries[1]['until'], limits.utc(NOW + (when or 600)))
                self.assertEqual(self.outcomes('plan'), ['paused'] if status else ['paused', 'pass'])

    def test_batch_limit_is_bound_to_the_launch_and_seen_within_two_polls(self):
        self.invoke(*self.new, limit='batch', status=75)
        self.assertEqual(self.count('wait'), 2)
        last = self.tries[-1]
        self.assertEqual((last['outcome'], last['rejection']['session'], last['limit']['window']),
                         ('paused', session(NOW)['id'], 'five_hour'))
        self.assertIn('usage_limit_exceeded', (self.path.parent / 'wait.1/worker.log').read_text())
        self.assertEqual(self.data['summary']['cost'], {'codex-2': {'week_points': 0, 'five_hour_points': 'unavailable'}})
        for name, case in {
                'older session': dict(session=dict(started=limits.utc(NOW - 3600), at=limits.utc(NOW - 3600)),
                                      marker=marker(NOW - 3600)),
                'another model': dict(session=dict(models=[['gpt-6.2-sol', 'medium']])),
                'another directory': dict(session=dict(cwd='/tmp')),
                'another error': dict(session=dict(error='unauthorized')),
                'later success': dict(session=dict(error=None)),
                'gate hold': dict(marker=marker(NOW, guard='hold', phase='gate', reaped_all=True, **{'class': 'gate_infrastructure'})),
                'loose hold': dict(marker=marker(NOW, guard='hold', reaped_all=False, **{'class': 'worker_wall_time_exceeded'})),
        }.items():
            with self.subTest(name):
                self.setUp()
                self.invoke(*self.new, limit='batch', wait=1, status=1, **case)
                self.assertIn('batch_failed', self.tries[-1]['reason'])
                self.assertEqual(self.tries[-1]['outcome'], 'fail')

    def test_holds_that_follow_from_the_limit_are_explained(self):
        for name, change in (('time', {'class': 'worker_wall_time_exceeded'}), ('exit', {'class': 'cli_exit_failure', 'provider': 'codex'}),
                             ('third start', {'class': 'relaunch_limit', 'phase': 'prepare'})):
            with self.subTest(name):
                row = codex.sessions(lambda *a, **k: subprocess.CompletedProcess(a, 0, json.dumps(session(NOW)).encode(), b''), 'city')[1][0]
                hold = marker(NOW + 30, guard='hold', reaped_all=True, **change)
                with patch.object(time, 'time', return_value=NOW + 40):
                    self.assertTrue(codex.explains(row, dict(dispatched=NOW), dict(markers=[hold])))
                    self.assertFalse(codex.explains(row, dict(dispatched=NOW), dict(markers=[hold, hold])))
                    self.assertFalse(codex.explains(row, dict(dispatched=NOW), dict(markers=[dict(hold, at=limits.utc(NOW - 9))])))

    def test_batch_that_ended_waits_for_readable_evidence_before_it_fails(self):
        self.invoke(*self.new, limit='batch', wait=1, unreadable=True, status=1)
        self.assertEqual(self.tries[-1]['outcome'], 'no_result')
        self.assertTrue((self.home / 'city').exists())
        self.resume(limit='batch', wait=1, status=75)
        self.assertEqual((self.outcomes('wait'), self.outcomes('launch')), (['no_result', 'paused'], ['invalidated']))
        # Seen for the first time at the deadline, there is no second look.
        self.setUp()
        self.env['POLL_SECONDS'] = '5700'
        self.invoke(*self.new, limit='batch', status=75)
        self.assertEqual((self.count('wait'), self.outcomes('wait')), (1, ['paused']))

    def test_batch_that_passed_ignores_a_late_refusal(self):
        self.invoke(*self.new, limit='batch', wait=0)
        self.assertEqual(self.outcomes('wait'), ['pass'])

    def test_kills_during_a_batch_pause_relaunch_once_and_leave_no_login(self):
        for point in ('pause-running', 'report', 'pause-paused', 'down', 'removing', 'removed-copy', 'pause-summary'):
            with self.subTest(point):
                self.setUp()
                self.invoke(*self.new, limit='batch', kill=point)
                self.assertIn('limit', self.tries[-1])
                self.advance()
                self.resume()
                self.assertEqual(self.data['summary']['outcome'], 'ready to publish')
                self.assertEqual((self.count('plan'), self.count('launch')), (1, 2))
                self.assertNotIn('no_result', [t['outcome'] for t in self.tries])
                self.assertFalse((self.home / 'login-copy').exists())
                self.assertFalse(any(t.get('login_copy') for t in self.tries))

    def test_kill_during_the_login_copy_removes_it_before_the_next_launch(self):
        for point in ('copying', 'copied'):
            with self.subTest(point):
                self.setUp()
                self.invoke(*self.new, kill=point)
                self.assertTrue(self.tries[-1]['login_copy'])
                self.assertEqual((self.home / 'login-copy').exists(), point == 'copied')
                self.resume()
                self.assertEqual(self.outcomes('launch'), ['no_result', 'pass'])
                self.assertFalse((self.home / 'login-copy').exists())
                self.assertTrue(any('org.gascity.codex.pid=' in e for e in self.events))

    def test_a_copy_that_hangs_is_ended_before_its_file_is_removed(self):
        self.invoke(*self.new, copy='hangs', status=1)
        self.assertEqual(self.tries[-1]['outcome'], 'no_result')
        ended = next(i for i, event in enumerate(self.events) if 'org.gascity.codex.pid=' in event)
        self.assertLess(ended, self.events.index('removing '))

    def test_failed_removal_is_reported_and_retried(self):
        self.env['KEEP_COPY'] = '1'
        for resume in (False, True):
            said = self.invoke(*(['tick'] if resume else self.new), limit='batch', status=1)
            self.assertIn('login copy in gascity-frun-', said)
            self.assertIn('tries again', said)
            self.assertNotIn('summary', self.data)
        del self.env['KEEP_COPY']
        self.invoke('tick', status=75)
        self.assertEqual(self.data['summary']['outcome'], 'paused')
        self.assertFalse((self.home / 'login-copy').exists())
        self.assertEqual(self.count('launch'), 1)

    def test_login_copy_stays_for_an_interrupted_wait_and_goes_when_parked_or_collected(self):
        self.invoke(*self.new, mode='interrupt-wait', status=1)
        self.assertTrue((self.home / 'login-copy').exists())
        self.resume()
        self.assertFalse((self.home / 'login-copy').exists())
        self.assertLess(self.events.index('removed-copy '), self.events.index('collect '))
        self.setUp()
        self.invoke(*self.new, limit='batch', status=75)
        (self.home / 'login-copy').write_text(self.tries[2]['project'] + '_city-home')  # As if the removal was never reached.
        self.tries[2]['login_copy'] = True
        self.path.write_text(json.dumps(self.data))
        self.invoke('park', self.path.parent.name)
        self.assertEqual(self.data['summary']['outcome'], 'parked')
        self.assertFalse((self.home / 'login-copy').exists())

    def test_reserve_counts_the_week_only_and_only_when_set(self):
        windows = [dict(usedPercent=99, windowDurationMins=300, resetsAt=NOW + 600),
                   dict(usedPercent=85, windowDurationMins=10080, resetsAt=NOW + 5000)]
        self.root.mkdir(parents=True)
        setting = self.root / 'stop-percent.json'
        setting.write_text('{"codex-1": 1, "claude": 1, "codex-2": 86}')
        self.invoke(*self.new, usage=dict(windows=windows))
        self.assertEqual(self.data['summary']['outcome'], 'ready to publish')
        self.setUp()
        self.root.mkdir(parents=True)
        setting = self.root / 'stop-percent.json'
        setting.write_text('{"codex-2": 85}')
        self.invoke(*self.new, usage=dict(windows=windows), status=75)
        self.assertEqual((self.tries[-1]['limit']['kind'], self.tries[-1]['limit']['window'], self.tries[-1]['until']),
                         ('reserve', 'seven_day', limits.utc(NOW + 5000)))
        self.assertEqual(self.count('call'), 0)
        setting.write_text('{}')
        self.invoke('tick', usage=dict(windows=windows))
        self.assertEqual(self.data['summary']['outcome'], 'ready to publish')


class ContainerTests(unittest.TestCase):
    def test_a_login_container_gets_time_to_finish_and_then_goes(self):
        done = []

        def command(*args, **kwargs):
            done.append(args[1:])
            if args[1] == 'wait':
                raise subprocess.TimeoutExpired(args, kwargs['timeout'])
            return subprocess.CompletedProcess(args, 0, b'abc\n' if args[1] == 'ps' else b'', b'')

        with patch.object(codex.batch, 'command', command):
            codex.finish_containers('x=1')
        self.assertEqual([args[0] for args in done], ['ps', 'wait', 'ps', 'rm'])
        self.assertEqual(done[-1], ('rm', '-f', 'abc'))

    def test_a_damaged_answer_is_a_fault_and_not_a_verdict(self):
        for output in (b'', b'{"account":', b'[]'):
            with patch.object(codex.batch, 'command', return_value=subprocess.CompletedProcess((), 0, output, b'')):
                with self.assertRaises(limits.NoResult):
                    codex.ask('probe', mounts=())


class CostTests(unittest.TestCase):
    def tries(self, *windows, name='codex-2'):
        rows = []
        for week, reset in windows:
            value = None if week is None else dict(used=week, reset=reset)
            rows += [dict(reading=dict(seven_day=value, five_hour=value)), dict(call='x', tokens=None)]
        return [dict(subscription=name, usage=rows[:-1])]

    def test_points_or_unavailable_per_account(self):
        both = lambda value: dict(week_points=value, five_hour_points=value)  # noqa: E731
        self.assertEqual(codex.cost(self.tries((10, 100), (14, 130))), {'codex-2': both(4)})
        for name, tries in {'reset': self.tries((10, 100), (14, 9000)), 'fell': self.tries((10, 100), (4, 100)),
                            'missing': self.tries((None, 0), (4, 100)), 'none': [dict(subscription='codex-2')]}.items():
            with self.subTest(name):
                self.assertEqual(codex.cost(tries), {'codex-2': both('unavailable')})
        tries = self.tries((10, 100), (14, 100))
        tries[0]['usage'].append(dict(call='unread', tokens=None))
        self.assertEqual(codex.cost(tries)['codex-2'], both('unavailable'))
        tries = self.tries((10, 100), (14, 100)) + [dict(subscription='codex-2', waiting_for='launch')]
        self.assertEqual(codex.cost(tries)['codex-2'], both('unavailable'))
        tries = self.tries((10, 100), (14, 100)) + self.tries((50, 100), (51, 100), name='codex-1')
        self.assertEqual(codex.cost(tries), {'codex-1': both(1), 'codex-2': both(4)})


if __name__ == '__main__':
    unittest.main()
