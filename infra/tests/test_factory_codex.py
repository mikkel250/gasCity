"""factory-run on a Codex account: a fake host with no Docker, login or model call. See codex/login.py for the real CLI."""
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from infra.operator import codex, codex_container as container, factory_limits as limits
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
            if (at := case.get('from_probe')) and probes[0] < at or probes[0] > case.get('until_probe', 99):
                value = usage()
            if spent.exists() and case.get('stops', 0) >= (refusals := (home / 'calls').read_text().count('reset-read ') + 1):
                event('reset-read', refusals)
                signal.raise_signal(getattr(signal, case['signal']))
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
                    rows = [dict(dict(type='login', state='valid', account=ACCOUNT), **case.get('worker_login', {}))]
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
                if 'wait_error' in case:
                    return subprocess.CompletedProcess((), case['wait'], b'', case['wait_error'].encode())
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
            try:
                if failure in ('auth-bridge', 'credential_leak', 'timeout'):
                    raise runner.Refused({'auth-bridge': 'auth'}.get(failure, failure), 'NOT_FOR_LOGS')
                stdout.write_bytes(codex_stream(failure or 'ok'))
                stderr.write_bytes(b'')
                return {'limit': 1, 'auth': 1}.get(failure, 0)
            finally:  # As the runner does. CallTests uses the real one.
                if case.get('left_behind'):
                    (home / 'login-container').write_text(str(os.getpid()))
                    raise runner.Refused('cleanup_failed', 'NOT_FOR_LOGS') from None

        def model(out, volume):
            assert volume == 'gascity-codex-login-2'
            number = len(list(out.glob('*.stream')))
            (out / 'prompt').write_text('x')
            command = runner.container_command('gascity-planner-x', codex.IMAGE, 'bridge', runner.cli_arguments(runner.CODEX_MODEL),
                                               login_volume=volume, entrypoint=runner.CODEX, prompt_file=out / 'prompt')
            return runner.run_container(command, 'gascity-planner-x', out / f'{number}.stream', out / f'{number}.err', 900)

        def plan(argv):
            out = Path(argv[argv.index('--output') + 1])
            before = {stop: signal.signal(stop, runner.interrupted) for stop in runner.STOP_SIGNALS}
            try:
                for _ in range(case.get('calls', 1)):
                    status = model(out.parent, argv[argv.index('--login-volume') + 1])
                    assert status == 0
            except runner.Refused as exc:
                out.mkdir()
                (out / 'planner-run.json').write_text(json.dumps(dict(outcome='refused', reason=exc.reason)))
                return 2
            finally:
                for stop, handler in before.items():
                    signal.signal(stop, handler)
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
        self.assertIn('login was changed', self.invoke(*self.new, worker_login=dict(account=OTHER), status=1))
        self.assertEqual(self.tries[-1]['outcome'], 'fail')
        self.assertFalse((self.home / 'login-copy').exists())

    def test_a_batch_passes_only_with_the_login_it_was_launched_with(self):
        for state in ('missing', 'damaged'):
            for limit in ({}, dict(limit='batch')):  # A passed batch, and one whose worker was also refused.
                with self.subTest(state=state, limit=limit):
                    self.setUp()
                    word = {'missing': 'removed'}.get(state, state)
                    self.assertIn(f"workers' login was {word}", self.invoke(*self.new, worker_login=dict(state=state), status=1, **limit))
                    self.assertEqual((self.tries[-1]['step'], self.tries[-1]['outcome'], self.count('collect')), ('wait', 'fail', 0))
                    self.assertFalse((self.home / 'login-copy').exists() or (self.home / 'city').exists())
                    self.resume(status=1)
                    self.assertEqual((self.count('wait'), self.count('call')), (1, 1))
        # No answer is neither a pass nor a stop. The factory stays for the next look.
        for case in (dict(worker_login=dict(state='unreadable')), dict(worker_login=dict(account='short')), dict(unreadable=True)):
            with self.subTest(case=case):
                self.setUp()
                self.invoke(*self.new, status=1, **case)
                self.assertEqual((self.tries[-1]['step'], self.tries[-1]['outcome'], self.count('collect')), ('wait', 'no_result', 0))
                self.resume()
                self.assertEqual((self.outcomes('wait'), self.count('launch')), (['no_result', 'pass'], 1))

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

    def test_a_failed_container_removal_changes_no_refusal(self):
        for step in ('plan', 'review'):
            for failure, reason in (('auth', 'codex-login 2 again'), ('auth-bridge', 'codex-login 2 again'),
                                    ('reroute', 'another model'), ('credential_leak', 'login value'), ('limit', None)):
                with self.subTest(step=step, failure=failure):
                    self.setUp()
                    self.env['RM_FAILS'] = '1'
                    case = dict(call={step: failure}, left_behind=True)
                    if step == 'review':  # Only the review's container stays.
                        self.invoke(*self.new, kill='collect')
                    calls = self.count('call') if step == 'review' else 0
                    for again in (False, True):
                        said = self.invoke(*(['resume', self.path.parent.name] if again or step == 'review' else self.new), status=1, **case)
                        self.assertIn('could not be removed', said)
                        self.assertNotIn('summary', self.data)
                        self.assertEqual((self.tries[-1]['step'], self.tries[-1]['outcome']), (step, 'fail' if reason else 'paused'))
                        self.assertEqual(self.count('call'), calls + 1)
                    del self.env['RM_FAILS']
                    said = self.resume(status=1 if reason else 75)
                    self.assertIn(reason or 'five_hour refusal', said)
                    self.assertFalse((self.home / 'login-container').exists())
                    self.assertEqual(self.count('call'), calls + 1)
        # An answer that was fine is still worth nothing while its container may run.
        self.setUp()
        self.invoke(*self.new, left_behind=True, status=1)
        self.assertEqual((self.tries[-1]['outcome'], self.tries[-1]['reason']), ('no_result', 'cleanup_failed'))

    def test_interrupts_while_the_reset_is_read_never_spend_a_try(self):
        for step in ('plan', 'review', 'batch'):
            for name in ('SIGINT', 'SIGTERM'):
                with self.subTest(step=step, name=name):
                    self.setUp()
                    self.invoke(*self.new, limit=step, stops=1, signal=name, status=75)
                    last = self.tries[-1]
                    self.assertEqual((last['outcome'], last['until'], last['limit']['window']), ('paused', limits.utc(NOW + 600), 'five_hour'))
                    self.assertFalse((self.home / 'city').exists() or (self.home / 'login-copy').exists())
                    # A second one leaves the reading to the next wake, as a kill does.
                    self.setUp()
                    self.invoke(*self.new, limit=step, stops=2, signal=name, status=-signal.SIGINT)
                    self.assertEqual((self.tries[-1]['outcome'], 'limit' in self.tries[-1]), ('running', False))
                    self.resume(limit=step, status=75)
                    self.assertEqual(self.tries[-1]['until'], limits.utc(NOW + 600))
                    self.advance()
                    self.resume()
                    self.assertEqual(self.data['summary']['outcome'], 'ready to publish')
                    self.assertNotIn('no_result', [t['outcome'] for t in self.tries])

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

    def test_damaged_records_are_final_whatever_a_session_says(self):
        for case in ({}, dict(unreadable=True), dict(worker_login=dict(state='unreadable'))):
            with self.subTest(case=case):
                self.setUp()
                self.invoke(*self.new, limit='batch', wait=3, status=1,
                            wait_error='pilot-run: workflow w1 reports pass but the ledger is damaged', **case)
                self.assertEqual((self.tries[-1]['outcome'], self.outcomes('launch')), ('fail', ['pass']))
                self.assertIn('batch_failed', self.tries[-1]['reason'])
                self.assertNotIn('rejection', self.tries[-1])
                self.assertFalse((self.home / 'city').exists() or (self.home / 'login-copy').exists())
                self.resume(status=1)
                self.assertEqual(self.count('launch'), 1)
        # Exit 1 without the batch's own line is a lost connection. It says nothing, so a limit can't explain it.
        self.setUp()
        self.invoke(*self.new, limit='batch', wait=1, wait_error='error during connect', status=1)
        self.assertEqual((self.tries[-1]['outcome'], self.outcomes('launch')), ('no_result', ['pass']))

    def test_bad_times_in_a_session_file_end_the_batch_as_a_failure(self):
        for change in (dict(started='2027-13-45T00:00:00Z'), dict(at='2027-01-01T99:00:00Z'), dict(at=None)):
            with self.subTest(change=change):
                self.setUp()
                self.assertIn('batch_failed', self.invoke(*self.new, limit='batch', wait=1, session=change, status=1))
                self.assertEqual(self.tries[-1]['outcome'], 'fail')
                self.assertFalse((self.home / 'city').exists() or (self.home / 'login-copy').exists())

    def test_credits_at_the_closing_reading_stop_the_run_before_its_next_call(self):
        credits = dict(credits=dict(hasCredits=True, unlimited=False, balance='5'))
        # Seen after the batch, and gone again at the next reading: still a stop, without that reading.
        said = self.invoke(*self.new, usage=credits, from_probe=3, until_probe=3, status=1)
        self.assertIn('STOP: codex-2: it has credits', said)
        self.assertNotIn('could not be read', said)
        self.assertEqual((self.tries[-1]['step'], self.tries[-1]['outcome']), ('review', 'fail'))
        self.assertIn('credits', self.tries[-1]['reason'])
        self.assertEqual((self.count('call'), self.count('probe')), (1, 3))
        # After the last call there is nothing left to stop, but the reason is said and saved.
        self.setUp()
        self.assertIn('STOP: codex-2: it has credits', self.invoke(*self.new, usage=credits, from_probe=5))
        self.assertEqual(self.data['summary']['outcome'], 'ready to publish')
        self.assertIn('credits', self.data['account_stops']['2'])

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

    def test_a_timeout_names_the_step_and_not_the_program(self):
        with patch.object(subprocess, 'run', side_effect=lambda argv, **kwargs: (_ for _ in ()).throw(
                subprocess.TimeoutExpired(argv, kwargs['timeout']))):
            for call in (lambda: codex.ask('copy', mounts=()), lambda: codex.sessions(codex.batch.command, 'city')):
                with self.assertRaises(limits.NoResult) as caught:
                    call()
                self.assertIn('in time', str(caught.exception))
                self.assertLess(len(str(caught.exception)), 100)

    def test_only_one_container_at_a_time_has_a_login_volume(self):
        done = []

        def command(*args, **kwargs):
            done.append(args)
            return subprocess.CompletedProcess(args, 0, b'abc\n' if args[1] == 'ps' else json.dumps(usage()).encode(), b'')

        with patch.object(codex.batch, 'command', command):
            codex.read(2)
        label = 'org.gascity.codex.login=gascity-codex-login-2'
        self.assertEqual([args[1] for args in done], ['ps', 'wait', 'ps', 'rm', 'run'])  # Wait for the other one first.
        self.assertEqual({args[-1] for args in done if args[1] == 'ps'}, {'label=' + label})
        self.assertIn(('--label', label), list(zip(done[-1], done[-1][1:])))

    def test_every_limit_counts_for_credits_and_spending(self):
        row = dict(usage()['limits'], credits=None)
        self.assertEqual(codex.checked(2, usage(others=[row]))['plan'], 'plus')
        paid = dict(hasCredits=True, unlimited=False, balance='0')
        for change, reason in ((dict(credits=paid), 'credits'), (dict(credits=dict(paid, hasCredits='no')), 'missing or unclear'),
                               (dict(spendLimit=True), 'spending'), (dict(spendLimit=None), 'spending')):
            with self.subTest(change=change), self.assertRaisesRegex(limits.Stop, reason):
                codex.checked(2, usage(others=[row, dict(row, **change)]))


class CallTests(unittest.TestCase):
    """checked_calls around the planner's real run_container, with only Docker faked."""

    def call(self, case='ok', status=None, *, inspect=None, removed=1):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        stream = codex_stream(case)
        status = {'limit': 1, 'auth': 1}.get(case, 0) if status is None else status
        run = SimpleNamespace(current=dict(account=2, usage=[]), probed=True, save=lambda: None, refuse=self.refuse)
        child = SimpleNamespace(returncode=status, poll=lambda: status)
        run.current['usage'].append(dict(reading=dict(token_expires='2099-01-01T00:00:00Z')))

        def docker(*args):
            if args[0] == 'inspect' and inspect:
                raise inspect
            return json.dumps(dict(Status='exited', Error='', ExitCode=status)).encode()

        with (patch.object(runner, 'docker', docker), patch.object(subprocess, 'Popen', return_value=child),
              patch.object(runner.codex_exec, 'capture', return_value=(stream, b'')), patch.object(runner, 'ignore_stop_signals'),
              patch.object(subprocess, 'run', return_value=subprocess.CompletedProcess((), removed, b'', b'daemon is busy')),
              patch.object(codex, 'refused', lambda run, record: self.refuse(record['codex_error_info'])), codex.checked_calls(run)):
            return runner.run_container(['docker', 'create', runner.CODEX_EXEC], 'x', directory / 'out', directory / 'err', 60)

    def refuse(self, reason):
        raise limits.Stop(reason)

    def test_the_calls_own_refusal_outlives_a_failed_removal(self):
        for removed in (0, 1):
            for case, status, reason in (('limit', 1, codex.REFUSED), ('auth', 1, 'codex-login 2 again'), ('reroute', 0, 'another model'),
                                         ('ok', runner.codex_exec.AUTH, 'codex-login 2 again'),
                                         ('ok', runner.codex_exec.SECRET, 'login value')):
                with self.subTest(case=case, status=status, removed=removed), self.assertRaisesRegex(limits.Stop, reason):
                    self.call(case, status, removed=removed)
        self.assertEqual(self.call(removed=0), 0)
        with self.assertRaises(runner.Refused) as caught:  # A good answer is no answer while its container may run.
            self.call(removed=1)
        self.assertEqual(caught.exception.reason, 'cleanup_failed')

    def test_a_saved_refusal_counts_when_docker_fails_or_the_owner_stops_after_it(self):
        for error in (runner.Refused('docker_failed', ''), KeyboardInterrupt()):
            with self.subTest(error=error):
                with self.assertRaisesRegex(limits.Stop, codex.REFUSED):
                    self.call('limit', inspect=error, removed=0)
                with self.assertRaises(type(error)):  # And without one, the failure stays what it was.
                    self.call(inspect=error, removed=0)


class WorkerTests(unittest.TestCase):
    """One poll of a batch, from the container's own lines."""

    def poll(self, *rows, polls=1, markers=(), returncode=2, settled=False):
        lines = [dict(type='login', state='valid', account=ACCOUNT), *rows]
        answer = subprocess.CompletedProcess((), 0, '\n'.join(map(json.dumps, lines)).encode(), b'')
        run = SimpleNamespace(limit_seen=False, refuse=self.fail)
        guard = markers[0]['guard'] if markers else 'clear'
        with (patch.object(codex.batch, 'command', return_value=answer), patch.object(time, 'time', return_value=NOW + 40),
              patch.object(codex, 'refused', side_effect=limits.Pause('limit')) as refused):
            try:
                for _ in range(polls):
                    codex.check_workers(run, dict(account_hash=ACCOUNT, dispatched=NOW), 'city', dict(guard=guard, markers=list(markers)),
                                        returncode, settled)
            except limits.Pause:
                return refused.call_args.args[1]['started']
        return None

    def test_only_the_newest_session_explains_a_batch(self):
        old, new = session(NOW), session(NOW + 9, id='01a2d687-0730-7db1-8c0c-e144a62d68bc',
                                         file='rollout-y-01a2d687-0730-7db1-8c0c-e144a62d68bc.jsonl')
        inflight = [marker(NOW + 9)]
        self.assertEqual(self.poll(dict(old, error=None), new, settled=True, markers=inflight), new['started'])
        for name, change in dict(passed=dict(error=None), running=dict(state='task_started', error=None), other=dict(error='unauthorized'),
                                 date=dict(started='2027-13-45T00:00:00Z'), hour=dict(at='2027-01-01T99:00:00Z'), endless=dict(at=None),
                                 aborted=dict(state='turn_aborted', at=None), number=dict(started=5), name=dict(id='x')).items():
            with self.subTest(name):
                self.assertIsNone(self.poll(old, dict(new, **change), settled=True))
        self.assertIsNone(self.poll(old, dict(type='session', file=new['file']), settled=True))  # Unusable in the container.
        self.assertIsNone(self.poll(settled=True))

    def test_when_one_look_is_enough(self):
        row, hold = session(NOW), marker(NOW + 30, guard='hold', reaped_all=True, **{'class': 'relaunch_limit'})
        self.assertIsNone(self.poll(row, markers=[marker(NOW)]))  # The worker may have finished its task first.
        self.assertTrue(self.poll(row, markers=[marker(NOW)], polls=2))
        self.assertIsNone(self.poll(row, polls=2))  # Nobody is at the prompt any more, so the batch may be moving on.
        self.assertTrue(self.poll(row, settled=True))
        self.assertTrue(self.poll(row, markers=[hold]))
        self.assertIsNone(self.poll(row, markers=[hold], returncode=0))

    def test_a_different_ending_in_between_starts_the_count_again(self):
        run = SimpleNamespace(limit_seen=True, refuse=self.fail)
        answer = subprocess.CompletedProcess((), 0, '\n'.join(map(json.dumps, [
            dict(type='login', state='valid', account=ACCOUNT), session(NOW, error=None)])).encode(), b'')
        with patch.object(codex.batch, 'command', return_value=answer):
            codex.check_workers(run, dict(account_hash=ACCOUNT, dispatched=NOW), 'city', dict(guard='inflight', markers=[marker(NOW)]), 2, False)
        self.assertFalse(run.limit_seen)

    def test_each_part_of_the_guards_state_must_follow_from_the_refusal(self):
        row = dict(session=session(NOW)['id'], started=limits.utc(NOW), at=limits.utc(NOW + 5), state='task_complete', seat=codex.SEATS[0],
                   requested=True, error=codex.REFUSED)
        hold = marker(NOW + 30, guard='hold', reaped_all=True, **{'class': 'worker_wall_time_exceeded'})
        left = dict(hold, **{'class': 'cli_exit_failure', 'provider': 'codex'})

        def explains(row=row, *markers):
            with patch.object(time, 'time', return_value=NOW + 40):
                return codex.explains(row, dict(dispatched=NOW), dict(markers=list(markers)))

        for good in (marker(NOW), hold, left, dict(hold, phase='prepare', **{'class': 'relaunch_limit'})):
            self.assertTrue(explains(row, good))
        for name, bad in {'inflight for later': marker(NOW + 30), 'inflight in prepare': marker(NOW, phase='prepare'),
                          'inflight of another CLI': marker(NOW, cli='claude'), 'hold of another CLI': dict(hold, cli='claude'),
                          'hold in prepare': dict(hold, phase='prepare'), 'exit in prepare': dict(left, phase='prepare'),
                          'exit without the provider': dict(left, provider=None), 'exit of another provider': dict(left, provider='claude'),
                          'other class': dict(hold, **{'class': 'worker_stop_incomplete'}), 'not reaped': dict(hold, reaped_all=False),
                          'before the refusal': dict(hold, at=limits.utc(NOW + 4)), 'bad date': dict(hold, at='2027-13-45T00:00:00Z'),
                          'no date': dict(hold, at=None), 'other state': dict(hold, guard='clear'), 'no marker': 'x'}.items():
            with self.subTest(name):
                self.assertFalse(explains(row, bad))
        for name, change in {'before the launch': dict(started=limits.utc(NOW - 61)), 'ends first': dict(at=limits.utc(NOW - 1)),
                             'in the future': dict(at=limits.utc(NOW + 101)), 'seat': dict(seat=None), 'model': dict(requested=False),
                             'aborted': dict(state='turn_aborted'), 'error': dict(error='other')}.items():
            with self.subTest(name):
                self.assertFalse(explains(dict(row, **change)))
        self.assertTrue(explains(row))
        self.assertFalse(codex.explains(row, dict(dispatched=NOW), dict(markers=None)))


class Logins:
    """codex_container.py itself, on temporary directories instead of volumes."""

    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        for name in ('home', 'run', 'new', 'city'):
            (self.root / name).mkdir()
        self.enterContext(patch.multiple(container, LOGIN=self.root, SOURCE=self.root / 'run/auth.json', TARGET=self.root / 'city'))

    def login(self, account='first account', **changes):
        return dict(dict(auth_mode='chatgpt', OPENAI_API_KEY=None, last_refresh='then', tokens=dict(
            id_token='id', access_token='access', refresh_token='REFRESH', account_id=account)), **changes)

    def write(self, place, login):
        (self.root / place / 'auth.json').write_text(json.dumps(login))

    def saved(self, place):
        return json.loads((self.root / place / 'auth.json').read_bytes())

    def main(self, *args):
        handlers = {stop: signal.getsignal(stop) for stop in runner.STOP_SIGNALS}
        old, out = os.umask(0o077), io.StringIO()
        try:
            with redirect_stdout(out):
                container.main(*args)
        finally:
            os.umask(old)
            for stop, handler in handlers.items():
                signal.signal(stop, handler)
        return json.loads(out.getvalue())


class CustodyTests(Logins, unittest.TestCase):
    def test_the_refresh_token_never_leaves_the_home_login(self):
        login = self.login()
        self.write('home', login)
        container.publish(login, login['tokens'])
        self.assertEqual(self.saved('home'), login)
        self.assertEqual(self.saved('run'), self.login(tokens=dict(login['tokens'], refresh_token='')))
        self.assertEqual(self.main('copy'), dict(copied=True))
        self.assertEqual(self.saved('city/.codex'), self.saved('run'))
        self.assertNotIn('REFRESH', (self.root / 'city/.codex/auth.json').read_text())
        self.assertEqual((self.root / 'city/.codex/auth.json').stat().st_mode & 0o777, 0o600)
        # If the published file ever held one, no factory gets it.
        (self.root / 'city/.codex/auth.json').unlink()
        self.write('run', login)
        self.assertEqual(self.main('copy'), dict(error='login'))
        self.assertFalse((self.root / 'city/.codex/auth.json').exists())

    def test_only_a_chatgpt_login_is_usable(self):
        self.write('home', self.login())
        self.assertEqual(self.main('identity'), dict(account=ACCOUNT))
        tokens = self.login()['tokens']
        for name, login in {'key': self.login(OPENAI_API_KEY='sk-x'), 'mode': self.login(auth_mode='apikey'), 'no mode': self.login(auth_mode=None),
                            'no account': self.login(tokens=dict(tokens, account_id='')), 'no tokens': self.login(tokens=None),
                            'list': []}.items():
            with self.subTest(name):
                self.write('home', login)
                self.assertEqual(self.main('identity'), dict(error='login'))
                # Nor does it replace a good one.
                self.write('home', self.login())
                self.write('new', login)
                self.assertEqual(self.main('accept'), dict(error='login'))
                self.assertEqual(self.saved('home'), self.login())

    def test_accepting_can_be_repeated_from_any_point(self):
        other = self.login('another account')
        for point in ('start', 'moved', 'published', 'done'):
            with self.subTest(point):
                self.setUp()
                self.write('home', self.login())
                self.write('new', other)
                if stop := {'moved': 'publish', 'published': 'forget'}.get(point):
                    with patch.object(container, stop, side_effect=OSError), self.assertRaises(OSError):
                        container.accept()
                elif point == 'done':
                    container.accept()
                self.assertEqual(self.main('accept'), dict(account=OTHER))
                self.assertEqual(self.saved('home'), other)
                self.assertEqual(self.saved('run')['tokens']['account_id'], 'another account')
                self.assertEqual(os.listdir(self.root / 'new'), [])

    def sessions(self):
        """The program as the city runs it, and the host's reading of it."""
        env = dict(HOME=str(self.root / 'city'), PATH=os.environ['PATH'])
        return codex.sessions(lambda *args, **kwargs: subprocess.run(
            [sys.executable, '-I', *args[args.index('-c'):]], env=env, capture_output=True, timeout=20), 'city')

    def rollout(self, number, *events, tail=b''):
        name = f'01a2d687-0730-7db1-8c0c-e144a62d68b{number}'
        day = self.root / 'city/.codex/sessions/2027/01/02'
        day.mkdir(parents=True, exist_ok=True)
        meta = dict(type='session_meta', payload=dict(id=name, cwd=codex.SEATS[0], timestamp='2027-01-02T00:00:00.1Z'))
        turn = dict(type='turn_context', payload=dict(model='gpt-6-luna', effort='medium', text='NOT_FOR_LOGS'))
        path = day / f'rollout-2027-01-02T00-00-0{number}-{name}.jsonl'
        path.write_bytes(b''.join(json.dumps(row).encode() + b'\n' for row in (meta, turn, *events)) + tail)
        return path

    def ending(self, error=codex.REFUSED, kind='task_complete', at='2027-01-02T00:00:05.1Z'):
        return dict(type='event_msg', timestamp=at, payload=dict(type=kind, error=error and dict(codex_error_info=error, message='NOT_FOR_LOGS')))

    def test_a_workers_ending_is_read_from_its_session_file(self):
        (self.root / 'city/.codex').mkdir()
        self.write('city/.codex', self.login(tokens=dict(self.login()['tokens'], refresh_token='')))
        self.rollout(1, self.ending())
        self.rollout(2, self.ending(None))
        self.rollout(3, self.ending(), self.ending(None, 'task_started'))
        self.rollout(4, self.ending(dict(nested='error')))
        self.rollout(5, self.ending(), tail=json.dumps(self.ending(None, 'task_started')).encode())  # A line still being written.
        login, rows = self.sessions()
        self.assertEqual(login, dict(state='valid', account=ACCOUNT))
        self.assertEqual([(row['state'], row['error']) for row in rows],
                         [('task_complete', codex.REFUSED), ('task_complete', None), ('task_started', None), ('task_complete', 'other'),
                          ('task_complete', codex.REFUSED)])
        self.assertTrue(all(row['seat'] and row['requested'] for row in rows))
        self.assertNotIn('NOT_FOR_LOGS', json.dumps(rows))
        # Files that can't be used stay in line, the newest included.
        self.rollout(6, self.ending(at=None))
        self.rollout(7, tail=b'{]\n')
        self.rollout(8).write_bytes(b'')
        with self.rollout(9).open('ab') as big:
            big.truncate(65 * 1024 * 1024)
        _, rows = self.sessions()
        self.assertEqual([row['state'] for row in rows[-4:]], [None] * 4)
        self.assertEqual(len(rows), 9)

    def test_what_became_of_the_workers_login(self):
        home = self.root / 'city/.codex'
        with patch.object(time, 'sleep'):
            self.assertEqual(container.worker_login(home)['state'], 'missing')
            home.mkdir()
            self.assertEqual(container.worker_login(home)['state'], 'missing')
            for data in (b'', b'{', json.dumps(self.login(OPENAI_API_KEY='sk-x')).encode(),
                         json.dumps(self.login(account='\ud800')).encode()):
                (home / 'auth.json').write_bytes(data)
                self.assertEqual(container.worker_login(home)['state'], 'damaged')
            (home / 'auth.json').unlink()
            (home / 'auth.json').mkdir()
            self.assertEqual(container.worker_login(home)['state'], 'unreadable')
            (home / 'auth.json').rmdir()
        # A write that is half done at the first look is no damage.
        (home / 'auth.json').write_bytes(b'{')
        with patch.object(time, 'sleep', lambda _: self.write('city/.codex', self.login('another account'))):
            self.assertEqual(container.worker_login(home), dict(type='login', state='valid', account=OTHER))


class SignInTests(Logins, unittest.TestCase):
    """codex-login while it replaces a login. Its container is codex_container.py on the temporary directories."""

    def save(self, *faults):
        """Each fault hits one accept container: before it runs, after it (its answer is lost), or Ctrl-C at that moment."""
        self.write('home', self.login())
        self.write('new', self.login('another account'))
        faults = iter(faults)

        def ask(action, **options):
            self.assertEqual(action, 'accept')
            fault = next(faults, None)
            if fault == 'before':
                raise limits.NoResult('NOT_FOR_LOGS')
            answer = self.main('accept')
            if fault == 'interrupt':
                signal.raise_signal(signal.SIGINT)
            if fault == 'after':
                raise limits.NoResult('NOT_FOR_LOGS')
            return answer

        script = runpy.run_path(str(host.ROOT / 'infra/operator/codex-login'))['save']
        with patch.object(codex, 'ask', ask), patch.object(codex, 'finish_containers') as finished:
            try:
                script(1, dict(account=OTHER))
                raised = None
            except (limits.Stop, KeyboardInterrupt) as exc:
                raised = exc
        self.assertTrue(finished.called)
        return script.__globals__['state'], raised

    def test_it_says_what_is_true_of_the_saved_login(self):
        for faults in ((), ('before',), ('after',), ('interrupt',)):
            with self.subTest(faults):
                state, raised = self.save(*faults)
                self.assertEqual(state, 'the new login is saved')
                self.assertEqual(type(raised), KeyboardInterrupt if 'interrupt' in faults else type(None))
                self.assertEqual(self.saved('home'), self.login('another account'))
        for faults in (('before', 'before'), ('after', 'after')):
            with self.subTest(faults):
                state, raised = self.save(*faults)
                self.assertIn('may or may not', str(raised))
                self.assertIn('codex-login 1 --check', str(raised))
                self.assertNotIn('unchanged', str(raised))
        self.login, good = (lambda *args: dict(good(), auth_mode='x') if args else good()), self.login
        state, raised = self.save()
        self.assertIn('an earlier login is unchanged', str(raised))
        self.assertEqual(self.saved('home'), good())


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
