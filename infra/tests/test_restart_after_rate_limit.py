#!/usr/bin/env python3
"""Offline tests for infra/operator/restart-after-rate-limit.py.

Nothing here reaches Docker, Gas City, Cursor or Claude. The script's child
commands resolve through a PATH that holds only the fakes below:

- `docker` accepts exactly the three factory commands the script may run and
  answers them as the real programs do. `status` and `clear` follow
  infra/experimental/cursor-guard (PR #60): the same marker walk, JSON shape,
  messages, refusal rules and exit codes (0, or 75 for a refusal or incomplete
  evidence). `gc resume --json` prints Gas City 1.5.1's reply.
- `cursor-agent usage --json` and the one-line `claude` call print whatever
  quota fixture the test saved.

The fake guard adds one field the real guard does not have yet: `task`.
"""

import importlib.util
import json
import os
from pathlib import Path
import plistlib
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from uuid import uuid4


REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / 'infra/operator/restart-after-rate-limit.py'
PLIST = REPO / 'infra/operator/restart-after-rate-limit.plist.example'
NOW = 1_800_000_000  # An arbitrary fixed clock; every pass is told the time.
HOUR = 3600

DRIVER = '''
import importlib.util, sys
spec = importlib.util.spec_from_file_location('restart_after_rate_limit', sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
sys.exit(module.main(sys.argv[3:], now=float(sys.argv[2])))
'''

FAKE = r'''
import json, os, re, signal, sys, time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(os.environ['HOME'])
NAME = Path(sys.argv[0]).name
ARGS = sys.argv[1:]
GUARD = '/opt/factory/pilot-workflow/cursor-guard'
STATE = ROOT / 'guard'
HOLD, INFLIGHT = STATE / 'hold', STATE / 'inflight'


def record(command):
    with (ROOT / 'calls.jsonl').open('a') as out:
        out.write(json.dumps({'command': command, 'argv': [NAME, *ARGS], 'env': sorted(os.environ),
                              'cwd': os.listdir('.') if NAME == 'claude' else None}) + '\n')


def fault(point, command):
    """Kill the calling script, or hold this command open, as the test asked."""
    path = ROOT / 'faults.json'
    faults = json.loads(path.read_text())
    if faults.get('kill_' + point) == command:
        if faults.get('skip', 0):
            faults['skip'] -= 1
            path.write_text(json.dumps(faults))
            return faults
        del faults['kill_' + point]
        path.write_text(json.dumps(faults))
        os.kill(os.getppid(), signal.SIGKILL)
        sys.exit(0)
    if point == 'before' and faults.get('block') == command:
        (ROOT / 'blocked').write_text('')
        deadline = time.monotonic() + 30
        while not (ROOT / 'release').exists() and time.monotonic() < deadline:
            time.sleep(.02)
    return faults


def refuse(message):
    print('cursor-guard:', message, file=sys.stderr)
    sys.exit(75)


def incarnation():
    return (ROOT / 'incarnation').read_text()


def markers():
    for path in (INFLIGHT, HOLD):
        if not path.exists():
            continue
        try:
            data = json.loads((path / 'incident.json').read_text())
            if isinstance(data, dict) and re.fullmatch('[a-zA-Z0-9-]+', data.get('id', '')):
                yield path, data
                continue
        except (OSError, ValueError, TypeError):
            pass
        yield path, None


def status():
    entries = []
    incomplete = False
    for path, data in markers():
        if data is None:
            incomplete = True
            data = {'error': 'incomplete evidence'}
        elif path == INFLIGHT:
            data['overdue'] = (data['incarnation'] != incarnation() or
                               float((ROOT / 'monotonic').read_text()) >= data['deadline'])
        entries.append(dict(data, guard=path.name))
    result = entries[-1] if entries else {'guard': 'clear', 'note': 'does not imply city is resumed'}
    print(json.dumps(dict(result, markers=entries)))
    return 75 if incomplete else 0


def clear(args, faults):
    if len(args) != 4 or args[2] != '--reason' or not args[3].strip():
        refuse('usage: cursor-guard clear INCIDENT_ID --reason TEXT')
    incident = args[1]
    found = [(path, data) for path, data in markers() if data and data['id'] == incident]
    if len(found) != 1:
        refuse('incident ID mismatch or incomplete evidence')
    path, data = found[0]
    gate = path == HOLD and data.get('class') == 'gate_infrastructure'
    if not gate and (data.get('class') == 'reservation' or data.get('reaped_all') is not True):
        if data.get('incarnation') == incarnation():
            refuse('containment unproven; restart container before clearing')
    if faults.get('suspend_fails'):
        refuse('could not confirm native city suspension; marker retained')
    (ROOT / 'city.json').write_text(json.dumps({'suspended': True}))
    history = STATE / 'history'
    history.mkdir(exist_ok=True)
    if (history / incident).exists():
        refuse('incident already archived; marker retained')
    (path / 'recovery.json').write_text(json.dumps(dict(
        acknowledged_at=datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), reason=args[3],
        city_left_suspended=True)))
    path.rename(history / incident)
    if faults.get('marker_after_clear'):
        INFLIGHT.mkdir()
    print(f'Acknowledged {incident}. City remains suspended; inspect work and use gc resume explicitly.')
    return 0


def docker():
    prefix = ['compose', '--project-directory', str(ROOT / 'checkout'), 'exec', '-T']
    rest = ARGS[len(prefix):] if ARGS[:len(prefix)] == prefix else None
    if rest == ['city', GUARD, 'status']:
        command = 'status'
    elif rest and rest[:3] == ['city', GUARD, 'clear']:
        command = 'clear'
    elif rest == ['-w', '/factory/city', 'city', 'gc', 'resume', '--json']:
        command = 'resume'
    else:
        record('unexpected')
        return 97
    record(command)
    faults = fault('before', command)
    if faults.get('docker_exit') is not None:
        return faults['docker_exit']  # For example: the service is not running.
    if command == 'status':
        if faults.get('status_garbage'):
            print('not json')
            return 0
        code = status()
        if faults.get('status_exit') is not None:
            code = faults['status_exit']  # The guard answered, but the command did not end as status does.
    elif command == 'clear':
        code = clear(rest[2:], faults)
    else:
        if faults.get('resume_fails'):
            return 1
        (ROOT / 'city.json').write_text(json.dumps({'suspended': False}))
        with (ROOT / 'resumed').open('a') as out:
            out.write('resumed\n')
        print('{"schema_version":"1","ok":true,"command":"resume","action":"resume",'
              '"message":"City resumed.","city_path":"/factory/city"}')
        code = 0
    fault('after', command)
    return code


def quota(expected):
    if ARGS != expected:
        record('unexpected')
        return 91
    record('quota')
    fault('before', 'quota')
    fixture = json.loads((ROOT / (NAME + '.json')).read_text())
    print('private diagnostics', file=sys.stderr)
    sys.stdout.write(fixture['stdout'])
    sys.stdout.flush()
    fault('after', 'quota')
    return fixture['exit']


if NAME == 'docker':
    sys.exit(docker())
if NAME == 'cursor-agent':
    sys.exit(quota(['usage', '--json']))
if NAME == 'claude':
    sys.exit(quota(['-p', 'Reply OK', '--model', 'claude-haiku-5-5', '--output-format', 'stream-json', '--verbose']))
sys.exit(98)
'''


def utc(epoch):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(epoch))


def load_script():
    spec = importlib.util.spec_from_file_location('restart_after_rate_limit', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RestartAfterRateLimitTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        for name in ('docker', 'cursor-agent', 'claude'):
            fake = self.bin / name
            fake.write_text(f'#!{sys.executable} -I\n{FAKE}', encoding='utf-8')
            fake.chmod(0o700)
        self.guard = self.root / 'guard'
        self.guard.mkdir()
        self.state_dir = self.root / 'state'
        self.incarnation = f'{uuid4()}:100'
        (self.root / 'incarnation').write_text(self.incarnation)
        (self.root / 'monotonic').write_text('50')
        (self.root / 'city.json').write_text(json.dumps({'suspended': True}))
        self.faults()
        self.cursor(12.5, NOW + 20 * 24 * HOUR)
        self.claude()
        # Only the fakes are on PATH. The extra variables must never reach a child command.
        self.env = {'PATH': str(self.bin), 'HOME': str(self.root), 'TMPDIR': str(self.root),
                    'COMPOSE_PROJECT_NAME': 'rehearsal', 'COMPOSE_FILE': 'other.yaml',
                    'CURSOR_API_KEY': 'synthetic-override', 'ANTHROPIC_API_KEY': 'synthetic-override',
                    'ANTHROPIC_BASE_URL': 'https://example.invalid'}

    # Fixtures

    def faults(self, **faults):
        (self.root / 'faults.json').write_text(json.dumps(faults))

    def cursor(self, used, reset, exit_code=0, raw=None, **changes):
        usage = {'usedPercent': used, 'resetsAt': utc(reset), 'payAsYouGo': {'mode': 'disabled', 'spend': 0},
                 'account': 'private account'}
        usage.update(changes)
        stdout = json.dumps(usage) if raw is None else raw
        (self.root / 'cursor-agent.json').write_text(json.dumps({'exit': exit_code, 'stdout': stdout}))

    def claude(self, five=(0.2, NOW + 5 * HOUR), week=(0.3, NOW + 100 * HOUR), exit_code=0, source='none',
               raw=None, drop=(), **info):
        limit = {'status': 'allowed', 'isUsingOverage': False, 'overageStatus': 'rejected',
                 'unifiedWindows': {'five_hour': {'utilization': five[0], 'resetsAt': five[1]},
                                    'seven_day': {'utilization': week[0], 'resetsAt': week[1]}}}
        limit.update(info)
        for key in drop:
            del limit['unifiedWindows'][key]
        events = [{'type': 'system', 'subtype': 'init', 'apiKeySource': source, 'cwd': 'private path'},
                  {'type': 'assistant', 'message': {'content': 'private\u2028reply'}},
                  {'type': 'rate_limit_event', 'rate_limit_info': limit},
                  {'type': 'result', 'result': 'private reply'}]
        stdout = ''.join(json.dumps(event, ensure_ascii=False) + '\n' for event in events) if raw is None else raw
        (self.root / 'claude.json').write_text(json.dumps({'exit': exit_code, 'stdout': stdout}))

    def marker(self, name='hold', kind='cli_exit_failure', provider='cursor', task='C1', reaped_all=True,
               incarnation=None, deadline=100):
        """Publish a guard marker with the fields the real guard records, and return its incident ID."""
        incident = str(uuid4())
        data = {'id': incident, 'role': 'pilot-implementer', 'incarnation': incarnation or self.incarnation,
                'start': 10.0, 'budget_seconds': 1800, 'at': utc(NOW - 60), 'phase': 'worker',
                'deadline': deadline, 'class': kind, 'provider': provider, 'reaped_all': reaped_all,
                'recovery': 'explicit_acknowledgement_and_native_resume'}
        if kind != 'reservation':
            data['exit_code'] = 124 if kind == 'worker_wall_time_exceeded' else 1
        if task is not None:
            data['task'] = task
        path = self.guard / name
        path.mkdir()
        (path / 'incident.json').write_text(json.dumps(data))
        return incident

    # Running and observing

    def run_pass(self, now, provider='cursor', check=True):
        result = subprocess.run(
            [sys.executable, '-I', '-c', DRIVER, str(SCRIPT), str(now), '--provider', provider,
             '--state-dir', str(self.state_dir), '--project-directory', str(self.root / 'checkout')],
            env=self.env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def calls(self, start=0):
        path = self.root / 'calls.jsonl'
        lines = path.read_text().splitlines() if path.exists() else []
        return [json.loads(line) for line in lines][start:]

    def commands(self, start=0):
        return [call['command'] for call in self.calls(start)]

    def state(self):
        return json.loads((self.state_dir / 'state.json').read_text())

    def stage(self, incident):
        return self.state()['incidents'][incident]['stage']

    def notices(self):
        directory = self.state_dir / 'notifications'
        return sorted(path.read_text() for path in directory.iterdir()) if directory.exists() else []

    def held(self):
        return (self.guard / 'hold').exists()

    def suspended(self):
        return json.loads((self.root / 'city.json').read_text())['suspended']

    def resumes(self):
        path = self.root / 'resumed'
        return len(path.read_text().splitlines()) if path.exists() else 0

    def assert_owner(self, incident, text):
        """The incident went to the owner with one notice, and nothing was cleared or resumed."""
        self.assertEqual(self.stage(incident), 'owner')
        notices = [notice for notice in self.notices() if incident in notice]
        self.assertEqual(len(notices), 1, self.notices())
        self.assertIn(text, notices[0])
        self.assertNotIn('clear', self.commands())
        self.assertNotIn('resume', self.commands())
        self.assertTrue(self.suspended())

    def confirmed_stop(self, reset=NOW + HOUR, **marker):
        """A rate-limit hold seen once while Cursor reports an exhausted allowance."""
        incident = self.marker(**marker)
        self.cursor(100, reset)
        self.run_pass(NOW)
        self.assertEqual(self.stage(incident), 'waiting')
        return incident

    def resume_once(self, task, start):
        """One whole incident for a task: confirmed, then resumed or refused after the reset."""
        incident = self.marker(task=task)
        self.cursor(100, start + HOUR)
        self.run_pass(start)
        self.cursor(40, start + 30 * 24 * HOUR)
        self.run_pass(start + HOUR + 60)
        return incident

    # The state table

    def test_factory_not_held_does_nothing(self):
        for provider in ('cursor', 'claude'):
            with self.subTest(provider=provider):
                self.run_pass(NOW, provider)
        self.marker('inflight', kind='reservation', provider=None)  # A worker is running inside its deadline.
        self.run_pass(NOW)
        self.assertEqual(self.commands(), ['status', 'status', 'status'])
        self.assertFalse((self.state_dir / 'state.json').exists())
        self.assertEqual(self.notices(), [])
        self.assertTrue((self.guard / 'inflight').exists())

    def test_newly_held_reads_quota_once_and_saves_cause_reset_and_incident(self):
        incident = self.confirmed_stop(reset=NOW + 2 * HOUR)
        self.assertEqual(self.commands(), ['status', 'quota'])
        saved = self.state()['incidents'][incident]
        self.assertEqual((saved['cause'], saved['reset_at'], saved['task'], saved['class']),
                         ('rate_limit', utc(NOW + 2 * HOUR), 'C1', 'cli_exit_failure'))
        self.assertEqual(saved['first_seen'], utc(NOW))
        self.assertEqual(self.state()['resume_counts'], {})
        for later in (NOW + 300, NOW + 600, NOW + HOUR):
            self.run_pass(later)
        self.assertEqual(self.commands().count('quota'), 1)
        self.assertEqual(self.notices(), [])
        self.assertTrue(self.held())

    def test_unconfirmed_cause_notifies_the_owner_once_and_stays_held(self):
        incident = self.marker()
        self.cursor(64.77, NOW + 2 * HOUR)
        for later in range(4):
            self.run_pass(NOW + 300 * later)
        self.assert_owner(incident, 'not a confirmed rate limit: the cursor quota data shows no exhausted window')
        self.assertEqual(self.commands(), ['status', 'quota', 'status', 'status', 'status'])
        self.assertEqual(len(self.notices()), 1)
        self.assertTrue(self.held())

    def test_does_nothing_until_one_minute_after_the_providers_reset(self):
        for reset in (NOW + 17 * 60, NOW + 4 * HOUR):  # The wait follows the provider, not a fixed delay.
            with self.subTest(reset=reset):
                self.setUp()
                incident = self.confirmed_stop(reset=reset)
                self.cursor(30, reset + 30 * 24 * HOUR)
                self.run_pass(reset - 1)
                self.run_pass(reset + 59)
                self.assertEqual(self.commands(), ['status', 'quota', 'status', 'status'])
                self.assertEqual(self.stage(incident), 'waiting')
                self.assertTrue(self.held())
                self.run_pass(reset + 60)
                self.assertEqual(self.stage(incident), 'resumed')

    def test_quota_available_and_under_the_cap_clears_the_hold_and_resumes(self):
        incident = self.confirmed_stop()
        self.cursor(3, NOW + 30 * 24 * HOUR)
        before = len(self.calls())
        result = self.run_pass(NOW + HOUR + 60)
        self.assertEqual(self.commands(before), ['status', 'quota', 'clear', 'status', 'resume'])
        clear = self.calls(before)[2]['argv']
        self.assertEqual(clear[-4:-1], ['clear', incident, '--reason'])
        self.assertIn('confirmed cursor rate limit', clear[-1])
        self.assertIn('resume 1 of 2 for task C1', clear[-1])
        self.assertFalse(self.held())
        recovery = json.loads((self.guard / 'history' / incident / 'recovery.json').read_text())
        self.assertEqual(recovery['reason'], clear[-1])
        self.assertFalse(self.suspended())
        self.assertEqual(self.state()['resume_counts'], {'C1': 1})
        self.assertEqual(self.stage(incident), 'resumed')
        self.assertEqual(self.notices(), [])
        self.assertIn('hold cleared and city resumed', result.stderr)
        self.run_pass(NOW + 2 * HOUR)
        self.assertEqual(self.resumes(), 1)

    def test_still_exhausted_after_the_reset_saves_the_new_reset_time(self):
        incident = self.confirmed_stop()
        self.cursor(100, NOW + 3 * HOUR)
        self.run_pass(NOW + HOUR + 60)
        self.assertEqual(self.state()['incidents'][incident]['reset_at'], utc(NOW + 3 * HOUR))
        self.assertEqual(self.stage(incident), 'waiting')
        self.run_pass(NOW + 2 * HOUR)
        self.assertEqual(self.commands(), ['status', 'quota', 'status', 'quota', 'status'])
        self.assertEqual(self.notices(), [])
        self.assertTrue(self.held())
        self.cursor(10, NOW + 30 * 24 * HOUR)
        self.run_pass(NOW + 3 * HOUR + 60)
        self.assertEqual(self.stage(incident), 'resumed')

    def test_after_the_reset_anything_else_goes_to_the_owner(self):
        cases = (
            (lambda: self.cursor(100, NOW + HOUR + 60 + 7 * HOUR), 'more than 6 hours away'),
            (lambda: self.cursor(100, NOW + HOUR), 'no future reset time'),
            (lambda: self.cursor(5, NOW + 9 * HOUR, exit_code=7), 'unreadable at the reset time'),
            (lambda: self.cursor(5, NOW + 9 * HOUR, payAsYouGo={'mode': 'enabled'}), 'pay-as-you-go is not disabled'),
            (lambda: self.marker('inflight', kind='reservation', incarnation='old'), 'other markers'),
        )
        for change, text in cases:
            with self.subTest(text=text):
                self.setUp()
                incident = self.confirmed_stop()
                change()
                self.run_pass(NOW + HOUR + 60)
                self.assert_owner(incident, text)
                self.assertTrue(self.held())
                self.assertEqual(self.state()['resume_counts'], {})

    # Confirmation needs the provider's own data

    def test_missing_or_unreadable_cursor_quota_is_never_a_confirmation(self):
        cases = (
            (dict(exit_code=7), 'usage --json failed'),
            (dict(raw='private account'), 'no valid usage'),
            (dict(raw=''), 'no valid usage'),
            (dict(raw='[100]'), 'pay-as-you-go is not disabled'),
            (dict(raw='{"usedPercent": NaN}'), 'no valid usage'),
            (dict(raw='{"usedPercent": 100, "usedPercent": 100}'), 'no valid usage'),
            (dict(payAsYouGo={'mode': 'enabled'}), 'pay-as-you-go is not disabled'),
            (dict(payAsYouGo=None), 'pay-as-you-go is not disabled'),
            (dict(usedPercent='100'), 'no valid usage'),
            (dict(usedPercent=True), 'no valid usage'),
            (dict(usedPercent=-1), 'no valid usage'),
            (dict(resetsAt=None), 'no valid usage'),
            (dict(resetsAt='private account'), 'no valid usage'),
            (dict(resetsAt=utc(NOW - 5)), 'no future reset time'),
        )
        for changes, text in cases:
            with self.subTest(changes=changes):
                self.setUp()
                incident = self.marker()
                self.cursor(100, NOW + HOUR, **changes)
                result = self.run_pass(NOW)
                self.assert_owner(incident, 'not a confirmed rate limit: cursor quota data is unreadable')
                self.assertIn(text, self.notices()[0])
                self.assertNotIn('private', result.stderr + self.notices()[0])
                self.run_pass(NOW + 2 * HOUR)
                self.assertEqual(self.commands().count('quota'), 1)

    def test_missing_or_unreadable_claude_quota_is_never_a_confirmation(self):
        exhausted = dict(five=(1.0, NOW + HOUR))
        cases = (
            (dict(exit_code=1, raw=''), 'no valid stream JSON'),  # A failed call alone proves nothing.
            (dict(exit_code=1, raw='{"type":"system","subtype":"init","apiKeySource":"none"}\n'),
             'no rate_limit_event'),
            (dict(exit_code=1), 'failed without showing an exhausted window'),
            (dict(raw='private reply\n', **exhausted), 'no valid stream JSON'),
            (dict(raw='[1]\n', **exhausted), 'no valid stream JSON'),
            (dict(raw='{"type":"rate_limit_event"}\n', **exhausted), 'subscription login'),
            (dict(source='ANTHROPIC_API_KEY', **exhausted), 'subscription login'),
            (dict(isUsingOverage=True, **exhausted), 'paid overage'),
            (dict(overageStatus='allowed', **exhausted), 'paid overage'),
            (dict(unifiedWindows=None, **exhausted), 'five_hour rate limit window'),
            (dict(drop=('seven_day',), **exhausted), 'seven_day rate limit window'),
            (dict(five=('1.0', NOW + HOUR)), 'five_hour rate limit window'),
            (dict(five=(1.0, 'soon')), 'five_hour rate limit window'),
            (dict(five=(-0.1, NOW + HOUR)), 'five_hour rate limit window'),
            (dict(five=(1.0, 0)), 'five_hour rate limit window'),
            (dict(week=(1.0, 10 ** 12)), 'seven_day rate limit window'),
            (dict(five=(1.0, NOW - 5)), 'no future reset time'),
        )
        for changes, text in cases:
            with self.subTest(changes=changes):
                self.setUp()
                incident = self.marker(provider=None)
                self.claude(**changes)
                result = self.run_pass(NOW, 'claude')
                self.assert_owner(incident, 'not a confirmed rate limit: claude quota data is unreadable')
                self.assertIn(text, self.notices()[0])
                self.assertNotIn('private', result.stderr + self.notices()[0])

    def test_claude_call_that_fails_on_an_exhausted_window_is_a_confirmation(self):
        incident = self.marker(provider=None)
        self.claude(five=(1.0, NOW + 2 * HOUR), exit_code=1, status='rejected')
        self.run_pass(NOW, 'claude')
        saved = self.state()['incidents'][incident]
        self.assertEqual((saved['stage'], saved['cause'], saved['reset_at']),
                         ('waiting', 'rate_limit', utc(NOW + 2 * HOUR)))
        self.assertEqual(self.notices(), [])

    def test_waits_for_the_latest_reset_among_exhausted_windows(self):
        cases = (
            (dict(five=(1.0, NOW + HOUR), week=(1.0, NOW + 3 * HOUR)), NOW + 3 * HOUR),
            (dict(five=(1.0, NOW + 4 * HOUR), week=(1.0, NOW + 2 * HOUR)), NOW + 4 * HOUR),
            # A later reset of a window that still has room does not extend the wait.
            (dict(five=(1.0, NOW + HOUR), week=(0.4, NOW + 3 * HOUR)), NOW + HOUR),
        )
        for windows, reset in cases:
            with self.subTest(windows=windows):
                self.setUp()
                incident = self.marker(provider=None)
                self.claude(**windows)
                self.run_pass(NOW, 'claude')
                self.assertEqual(self.state()['incidents'][incident]['reset_at'], utc(reset))

    def test_claude_resumes_after_the_five_hour_reset(self):
        incident = self.marker(provider=None)
        self.claude(five=(1.0, NOW + 2 * HOUR), exit_code=1)
        self.run_pass(NOW, 'claude')
        self.claude(five=(0.01, NOW + 7 * HOUR), week=(0.74, NOW + 100 * HOUR))
        self.run_pass(NOW + 2 * HOUR + 60, 'claude')
        self.assertEqual(self.stage(incident), 'resumed')
        self.assertFalse(self.suspended())
        self.assertIn('confirmed claude rate limit', self.calls()[-3]['argv'][-1])

    def test_claude_weekly_usage_at_the_dispatch_pause_goes_to_the_owner(self):
        incident = self.marker(provider=None)
        self.claude(five=(1.0, NOW + 2 * HOUR))
        self.run_pass(NOW, 'claude')
        self.claude(five=(0.01, NOW + 7 * HOUR), week=(0.75, NOW + 100 * HOUR))
        self.run_pass(NOW + 2 * HOUR + 60, 'claude')
        self.assert_owner(incident, 'Claude weekly usage is 75%')

    def test_claude_call_is_made_only_after_a_stop_and_at_the_reset_time(self):
        def model_calls():
            return [call for call in self.calls() if call['argv'][0] == 'claude']

        self.run_pass(NOW - 600, 'claude')
        self.marker('inflight', kind='reservation', provider=None)
        self.run_pass(NOW - 300, 'claude')
        self.assertEqual(model_calls(), [])  # Healthy: no model call.
        (self.guard / 'inflight').rename(self.guard / 'released')
        self.marker(provider=None)
        self.claude(five=(1.0, NOW + 2 * HOUR), exit_code=1)
        self.run_pass(NOW, 'claude')
        self.assertEqual(len(model_calls()), 1)  # The stop is first seen.
        for later in range(300, 2 * HOUR + 60, 300):
            self.run_pass(NOW + later, 'claude')
        self.assertEqual(len(model_calls()), 1)  # Waiting: no model call.
        self.claude(five=(0.0, NOW + 7 * HOUR))
        self.run_pass(NOW + 2 * HOUR + 60, 'claude')
        self.run_pass(NOW + 2 * HOUR + 360, 'claude')
        self.assertEqual(len(model_calls()), 2)  # The reset time.
        call = model_calls()[0]
        self.assertEqual(call['argv'][1:], ['-p', 'Reply OK', '--model', 'claude-haiku-5-5',
                                            '--output-format', 'stream-json', '--verbose'])
        self.assertEqual(call['cwd'], [])  # No project settings or instructions.

    def test_claude_call_that_cannot_run_or_times_out_is_unreadable(self):
        module = load_script()
        with patch.object(module, 'run_command', return_value=(None, b'')):
            with self.assertRaisesRegex(module.Unreadable, 'could not run or timed out'):
                module.claude_quota()
            with self.assertRaisesRegex(module.Unreadable, 'usage --json failed'):
                module.cursor_quota()
        with patch.object(module.subprocess, 'run', side_effect=subprocess.TimeoutExpired('claude', 60)) as run:
            self.assertEqual(module.run_command(['claude'], 60), (None, b''))
        self.assertEqual(run.call_args.kwargs['timeout'], 60)
        self.assertIs(run.call_args.kwargs['stdin'], subprocess.DEVNULL)

    # What may be resumed at all

    def test_time_overrun_is_a_rate_limit_only_if_the_quota_data_says_so(self):
        overrun = dict(kind='worker_wall_time_exceeded', provider=None)
        incident = self.marker(**overrun)
        self.cursor(81, NOW + HOUR)
        self.run_pass(NOW)
        self.assert_owner(incident, 'not a confirmed rate limit: the cursor quota data shows no exhausted window')
        self.setUp()
        incident = self.confirmed_stop(**overrun)
        self.cursor(81, NOW + 30 * 24 * HOUR)
        self.run_pass(NOW + HOUR + 60)
        self.assertEqual(self.stage(incident), 'resumed')

    def test_holds_that_are_not_provider_stops_go_to_the_owner_without_a_quota_read(self):
        for kind in ('gate_infrastructure', 'prepare_failed', 'worker_stop_incomplete', 'relaunch_limit', None, 7):
            with self.subTest(kind=kind):
                self.setUp()
                incident = self.marker(kind=kind, provider=None)
                self.cursor(100, NOW + HOUR)
                self.run_pass(NOW)
                self.assert_owner(incident, 'is not a provider stop')
                self.assertEqual(self.commands(), ['status'])

    def test_unproven_containment_goes_to_the_owner(self):
        for reaped_all in (False, None, 'true'):
            with self.subTest(reaped_all=reaped_all):
                self.setUp()
                incident = self.marker(reaped_all=reaped_all)
                self.cursor(100, NOW + HOUR)
                self.run_pass(NOW)
                self.assert_owner(incident, 'containment is unproven')
                self.assertEqual(self.commands(), ['status'])

    def test_hold_recorded_for_another_provider_goes_to_the_owner(self):
        incident = self.marker(provider='cursor')
        self.claude(five=(1.0, NOW + HOUR))
        self.run_pass(NOW, 'claude')
        self.assert_owner(incident, 'the guard recorded provider cursor, not claude')
        self.assertEqual(self.commands(), ['status'])

    def test_abandoned_inflight_reservation_always_goes_to_the_owner(self):
        cases = (dict(incarnation='older-container'),  # The container restarted under it.
                 dict(deadline=40))                    # Its deadline passed.
        for abandoned in cases:
            with self.subTest(abandoned=abandoned):
                self.setUp()
                incident = self.marker('inflight', kind='reservation', provider=None, **abandoned)
                self.cursor(100, NOW + HOUR)
                for later in (0, 300, HOUR + 60):
                    self.run_pass(NOW + later)
                self.assert_owner(incident, 'an abandoned inflight reservation needs the owner')
                self.assertNotIn('quota', self.commands())
                self.assertTrue((self.guard / 'inflight').exists())

    def test_rate_limit_hold_beside_another_marker_goes_to_the_owner(self):
        retained = self.marker('inflight', provider='cursor')  # An incident kept in inflight beside a gate hold.
        gate = self.marker(kind='gate_infrastructure', provider=None)
        self.cursor(100, NOW + HOUR)
        self.run_pass(NOW)
        self.assert_owner(retained, 'an incident retained in inflight beside another hold needs the owner')
        self.assert_owner(gate, 'other markers or incomplete evidence')
        self.setUp()
        abandoned = self.marker('inflight', kind='reservation', provider=None, incarnation='older-container')
        hold = self.marker()
        self.cursor(100, NOW + HOUR)
        self.run_pass(NOW)
        self.run_pass(NOW + HOUR + 60)
        self.assert_owner(abandoned, 'abandoned inflight reservation')
        self.assert_owner(hold, 'other markers or incomplete evidence')
        self.assertEqual(len(self.notices()), 2)

    def test_incomplete_guard_evidence_goes_to_the_owner_once_per_occurrence(self):
        (self.guard / 'hold').mkdir()  # A hold with no readable incident: status exits 75.
        self.cursor(100, NOW + HOUR)
        self.run_pass(NOW)
        self.run_pass(NOW + 300)
        self.assertEqual(self.commands(), ['status', 'status'])
        self.assertEqual(len(self.notices()), 1)
        self.assertIn('incomplete evidence for its hold marker', self.notices()[0])
        (self.guard / 'hold').rmdir()
        self.run_pass(NOW + 600)
        (self.guard / 'hold').mkdir()
        self.run_pass(NOW + 900)
        self.assertEqual(len(self.notices()), 2)

    def test_reset_more_than_six_hours_away_notifies_instead_of_waiting(self):
        incident = self.marker()
        self.cursor(100, NOW + 6 * HOUR + 60)
        self.run_pass(NOW)
        self.assert_owner(incident, 'more than 6 hours away')
        self.assertIn('other profile under the switching rules', self.notices()[0])
        self.assertEqual(self.state()['incidents'][incident]['cause'], 'rate_limit')
        self.cursor(5, NOW + 30 * 24 * HOUR)
        self.run_pass(NOW + 6 * HOUR + 120)
        self.assert_owner(incident, 'more than 6 hours away')  # Handed over: no later automatic resume.
        self.setUp()
        incident = self.marker()
        self.cursor(100, NOW + 6 * HOUR)
        self.run_pass(NOW)
        self.assertEqual(self.stage(incident), 'waiting')
        self.assertEqual(self.notices(), [])

    def test_factory_is_reached_only_through_guard_status_guard_clear_and_gc_resume(self):
        self.confirmed_stop()
        self.cursor(3, NOW + 30 * 24 * HOUR)
        self.run_pass(NOW + HOUR + 60)
        exec_prefix = ['docker', 'compose', '--project-directory', str(self.root / 'checkout'), 'exec', '-T']
        guard = '/opt/factory/pilot-workflow/cursor-guard'
        shapes = {'status': [*exec_prefix, 'city', guard, 'status'],
                  'clear': [*exec_prefix, 'city', guard, 'clear'],
                  'resume': [*exec_prefix, '-w', '/factory/city', 'city', 'gc', 'resume', '--json'],
                  'quota': ['cursor-agent', 'usage', '--json']}
        self.assertEqual({call['command'] for call in self.calls()}, set(shapes))  # Never 'unexpected'.
        for call in self.calls():
            shape = shapes[call['command']]
            self.assertEqual(call['argv'][:len(shape)], shape)
            # No Compose override, API key or base URL reaches a child, so nothing can redirect
            # the command to another project, profile, model or billing route.
            self.assertLessEqual(set(call['env']) - {'__CF_USER_TEXT_ENCODING', 'LC_CTYPE'},
                                 {'HOME', 'PATH', 'TMPDIR'})
        # The script never touched guard state itself: the fake guard archived it through `clear`.
        self.assertEqual(sorted(path.name for path in self.guard.iterdir()), ['history'])

    def test_guard_status_without_a_usable_answer_does_nothing(self):
        incident = self.confirmed_stop()
        self.cursor(3, NOW + 30 * 24 * HOUR)
        before = self.state()
        for fault in (dict(docker_exit=1), dict(docker_exit=137), dict(status_garbage=True),
                      dict(status_exit=1), dict(status_exit=137)):
            with self.subTest(fault=fault):
                self.faults(**fault)
                result = self.run_pass(NOW + HOUR + 60, check=False)
                self.assertEqual(result.returncode, 1)
                self.assertIn('no usable answer', result.stderr)
        self.assertEqual(self.state(), before)
        self.assertEqual(self.commands(), ['status', 'quota', 'status', 'status', 'status', 'status', 'status'])
        self.assertEqual(self.stage(incident), 'waiting')

    def test_hold_cleared_by_the_owner_while_waiting_is_closed_without_action(self):
        incident = self.confirmed_stop()
        (self.guard / 'hold').rename(self.guard / 'archived-by-owner')
        self.cursor(3, NOW + 30 * 24 * HOUR)
        self.run_pass(NOW + HOUR + 60)
        self.assertEqual(self.stage(incident), 'closed')
        self.assertEqual(self.commands(), ['status', 'quota', 'status'])
        self.assertEqual(self.notices(), [])
        self.assertTrue(self.suspended())

    # The cap

    def test_cap_of_two_resumes_per_task_survives_restarts_and_is_never_reset(self):
        counts = []
        start = NOW
        for expected in ('resumed', 'resumed', 'owner', 'owner'):
            incident = self.resume_once('C1', start)
            self.assertEqual(self.stage(incident), expected)
            counts.append(self.state()['resume_counts']['C1'])
            if expected == 'owner':
                self.assertIn('task C1 already had 2 automatic resumes', self.notices()[-1])
                self.assertTrue(self.held())
                (self.guard / 'hold').rename(self.guard / f'owner-cleared-{start}')  # The owner clears it by hand.
            start += 3 * HOUR
            self.run_pass(start - HOUR)  # A healthy pass in between.
        self.assertEqual(counts, [1, 2, 2, 2])
        self.assertEqual(self.resumes(), 2)
        other = self.resume_once('C2', start)  # Another task has its own budget.
        self.assertEqual(self.stage(other), 'resumed')
        self.assertEqual(self.state()['resume_counts'], {'C1': 2, 'C2': 1})
        self.assertEqual(len(self.notices()), 2)

    def test_stops_without_a_task_share_one_budget(self):
        # The real guard names no task today: every such stop draws on the same two resumes.
        stages = [self.stage(self.resume_once(task, NOW + 3 * HOUR * index))
                  for index, task in enumerate((None, None, None))]
        self.assertEqual(stages, ['resumed', 'resumed', 'owner'])
        self.assertEqual(self.state()['resume_counts'], {'unidentified-task': 2})
        (self.guard / 'hold').rename(self.guard / 'owner-cleared')
        # A task name that is not a plain ID draws on the same budget.
        self.assertEqual(self.stage(self.resume_once('../escape', NOW + 12 * HOUR)), 'owner')
        self.assertEqual(self.state()['resume_counts'], {'unidentified-task': 2})

    def test_resume_is_charged_before_the_hold_is_cleared(self):
        incident = self.confirmed_stop()
        self.cursor(3, NOW + 30 * 24 * HOUR)
        module = load_script()
        save = module.save_state

        def fail_the_charge(path, state):
            if state['incidents'][incident]['stage'] == 'resuming':
                raise OSError('disk full')
            save(path, state)

        argv = ['--provider', 'cursor', '--state-dir', str(self.state_dir),
                '--project-directory', str(self.root / 'checkout')]
        with patch.dict(os.environ, self.env, clear=True), patch.object(module, 'save_state', fail_the_charge), \
                patch.object(sys, 'stderr'):
            self.assertEqual(module.main(argv, now=NOW + HOUR + 60), 1)
        self.assertEqual(self.commands(), ['status', 'quota', 'status', 'quota'])  # No clear without the charge.
        self.assertEqual((self.stage(incident), self.state()['resume_counts']), ('waiting', {}))
        self.assertTrue(self.held())

    # Crash and rerun

    def test_crash_before_the_resume_is_charged_reruns_cleanly(self):
        for point, command, skip in (('before', 'status', 0), ('after', 'quota', 0),
                                     ('before', 'status', 1), ('after', 'quota', 1)):
            with self.subTest(point=point, command=command, skip=skip):
                self.setUp()
                incident = self.marker()
                self.cursor(100, NOW + HOUR)
                self.faults(**{'kill_' + point: command, 'skip': skip})
                first = self.run_pass(NOW, check=False)
                if first.returncode:
                    self.assertEqual(first.returncode, -signal.SIGKILL)
                    self.assertFalse((self.state_dir / 'state.json').exists())
                    self.run_pass(NOW)
                self.assertEqual(self.stage(incident), 'waiting')
                self.cursor(3, NOW + 30 * 24 * HOUR)
                if skip:
                    self.assertEqual(self.run_pass(NOW + HOUR + 60, check=False).returncode, -signal.SIGKILL)
                    self.assertEqual((self.stage(incident), self.state()['resume_counts']), ('waiting', {}))
                self.run_pass(NOW + HOUR + 60)
                self.assertEqual(self.stage(incident), 'resumed')
                self.assertEqual((self.state()['resume_counts'], self.resumes()), ({'C1': 1}, 1))
                self.assertEqual(self.notices(), [])

    def test_crash_after_the_resume_is_charged_never_resumes_twice_or_loses_the_count(self):
        cases = (
            # (kill point, command, skipped calls, hold left, city left suspended, notice)
            ('before', 'clear', 0, True, True, 'the hold is still in place'),
            ('after', 'clear', 0, False, True, 'the hold is cleared and the city may still be suspended'),
            ('before', 'status', 1, False, True, 'the hold is cleared and the city may still be suspended'),
            ('before', 'resume', 0, False, True, 'the hold is cleared and the city may still be suspended'),
            ('after', 'resume', 0, False, False, 'the hold is cleared and the city may still be suspended'),
        )
        for point, command, skip, held, suspended, text in cases:
            with self.subTest(point=point, command=command):
                self.setUp()
                incident = self.confirmed_stop()
                self.cursor(3, NOW + 30 * 24 * HOUR)
                self.faults(**{'kill_' + point: command, 'skip': skip})
                crashed = self.run_pass(NOW + HOUR + 60, check=False)
                self.assertEqual(crashed.returncode, -signal.SIGKILL)
                self.assertEqual((self.stage(incident), self.state()['resume_counts']), ('resuming', {'C1': 1}))
                actions = [command for command in self.commands() if command in ('clear', 'resume')]
                for later in (HOUR + 360, HOUR + 660, 2 * HOUR):
                    self.run_pass(NOW + later)
                # The rerun repeats neither command, keeps the count, and tells the owner once.
                self.assertEqual([command for command in self.commands() if command in ('clear', 'resume')], actions)
                self.assertEqual(self.state()['resume_counts'], {'C1': 1})
                self.assertEqual(self.stage(incident), 'owner')
                self.assertEqual(len(self.notices()), 1)
                self.assertIn('an automatic resume was interrupted; ' + text, self.notices()[0])
                self.assertEqual((self.held(), self.suspended()), (held, suspended))
                self.assertLessEqual(self.resumes(), 1)

    def test_interrupted_resume_still_counts_toward_the_cap(self):
        incident = self.confirmed_stop()
        self.cursor(3, NOW + 30 * 24 * HOUR)
        self.faults(kill_before='clear')
        self.run_pass(NOW + HOUR + 60, check=False)
        self.run_pass(NOW + HOUR + 360)
        self.assertEqual(self.stage(incident), 'owner')
        (self.guard / 'hold').rename(self.guard / 'owner-cleared')
        self.assertEqual(self.stage(self.resume_once('C1', NOW + 3 * HOUR)), 'resumed')
        self.assertEqual(self.stage(self.resume_once('C1', NOW + 6 * HOUR)), 'owner')
        self.assertEqual(self.state()['resume_counts'], {'C1': 2})
        self.assertEqual(self.resumes(), 1)

    def test_failed_clear_or_resume_goes_to_the_owner_and_is_not_retried(self):
        cases = ((dict(suspend_fails=True), 'cursor-guard clear did not succeed', True, ['clear']),
                 (dict(marker_after_clear=True), 'the guard does not report clear', False, ['clear']),
                 (dict(resume_fails=True), 'gc resume did not succeed', False, ['clear', 'resume']))
        for fault, text, held, actions in cases:
            with self.subTest(fault=fault):
                self.setUp()
                incident = self.confirmed_stop()
                self.cursor(3, NOW + 30 * 24 * HOUR)
                self.faults(**fault)
                self.run_pass(NOW + HOUR + 60)
                self.faults()
                self.run_pass(NOW + HOUR + 360)
                self.assertEqual(self.stage(incident), 'owner')
                # The marker left behind in the second case is a separate incident with its own notice.
                notices = [notice for notice in self.notices() if incident in notice]
                self.assertEqual(len(notices), 1)
                self.assertIn(text, notices[0])
                self.assertEqual([command for command in self.commands() if command in ('clear', 'resume')], actions)
                self.assertEqual((self.held(), self.suspended()), (held, True))
                self.assertEqual(self.state()['resume_counts'], {'C1': 1})

    def test_owner_is_notified_through_one_function_once_per_incident(self):
        incident = self.marker()
        self.cursor(40, NOW + HOUR)
        module = load_script()
        argv = ['--provider', 'cursor', '--state-dir', str(self.state_dir),
                '--project-directory', str(self.root / 'checkout')]
        with patch.dict(os.environ, self.env, clear=True), patch.object(sys, 'stderr') as stderr, \
                patch.object(module, 'notify_owner') as notify:
            for later in (0, 300, 600):
                self.assertEqual(module.main(argv, now=NOW + later), 0)
        self.assertEqual(notify.call_count, 1)
        state_dir, name, message = notify.call_args.args
        self.assertEqual(state_dir, self.state_dir)
        self.assertIn(incident, name)
        self.assertIn(f'incident {incident}: not a confirmed rate limit', message)
        # With the function replaced, nothing else told the owner.
        self.assertEqual(self.notices(), [])
        self.assertNotIn('OWNER', ''.join(str(call) for call in stderr.mock_calls))

    def test_crash_between_the_decision_and_its_notice_still_notifies_once(self):
        incident = self.marker()
        self.cursor(40, NOW + HOUR)
        module = load_script()
        argv = ['--provider', 'cursor', '--state-dir', str(self.state_dir),
                '--project-directory', str(self.root / 'checkout')]
        with patch.dict(os.environ, self.env, clear=True), patch.object(sys, 'stderr'), \
                patch.object(module, 'notify_owner', side_effect=OSError('killed')):
            self.assertEqual(module.main(argv, now=NOW), 1)
        self.assertEqual((self.stage(incident), self.state()['incidents'][incident]['notified']), ('owner', False))
        self.assertEqual(self.notices(), [])
        self.cursor(100, NOW + HOUR)  # The saved decision stands; quota is not read again.
        first = self.run_pass(NOW + 300)
        second = self.run_pass(NOW + 600)
        self.assertEqual(len(self.notices()), 1)
        self.assertIn('no exhausted window', self.notices()[0])
        self.assertEqual((first.stderr.count('OWNER ACTION NEEDED'), second.stderr), (1, ''))
        self.assertEqual(self.commands().count('quota'), 1)
        # A run that died after writing the notice but before recording it does not repeat it.
        state = self.state()
        state['incidents'][incident]['notified'] = False
        (self.state_dir / 'state.json').write_text(json.dumps(state))
        self.assertEqual(self.run_pass(NOW + 900).stderr, '')
        self.assertEqual(len(self.notices()), 1)
        self.assertTrue(self.state()['incidents'][incident]['notified'])

    def test_state_is_replaced_atomically_and_an_untrusted_state_file_stops_the_script(self):
        incident = self.confirmed_stop()
        good = (self.state_dir / 'state.json').read_bytes()
        (self.state_dir / 'state.json.tmp').write_text('{"version": 1, "resume_counts": {}, "incid')  # A torn write.
        self.run_pass(NOW + 300)
        self.assertEqual(self.stage(incident), 'waiting')
        module = load_script()
        with patch.object(module.os, 'replace', side_effect=OSError('killed')):
            with self.assertRaises(OSError):
                module.save_state(self.state_dir / 'state.json', {'version': 1})
        self.assertEqual((self.state_dir / 'state.json').read_bytes(), good)
        self.cursor(3, NOW + 30 * 24 * HOUR)
        state = json.loads(good)
        corrupt = (
            good[:-20], b'', b'[]',
            json.dumps(dict(state, version=2)).encode(),
            json.dumps(dict(state, resume_counts={'C1': -1})).encode(),
            json.dumps(dict(state, resume_counts={'C1': True})).encode(),
            json.dumps(dict(state, incidents={incident: dict(state['incidents'][incident], stage='new')})).encode(),
            json.dumps(dict(state, incidents={incident: dict(state['incidents'][incident], reset_at=None)})).encode(),
            json.dumps({key: state[key] for key in ('version', 'incidents')}).encode(),
        )
        for raw in corrupt:
            with self.subTest(raw=raw[:40]):
                (self.state_dir / 'state.json').write_bytes(raw)
                before = len(self.calls())
                result = self.run_pass(NOW + HOUR + 60, check=False)
                self.assertEqual(result.returncode, 1)
                self.assertIn('not a valid version 1 state file', result.stderr)
                self.assertEqual(self.commands(before), [])  # Not even a status call, and never a resume.
                self.assertEqual((self.state_dir / 'state.json').read_bytes(), raw)
        self.assertTrue(self.held())

    # Overlapping runs

    def overlap(self, command, now):
        self.faults(block=command)
        first = subprocess.Popen(
            [sys.executable, '-I', '-c', DRIVER, str(SCRIPT), str(now), '--provider', 'cursor',
             '--state-dir', str(self.state_dir), '--project-directory', str(self.root / 'checkout')],
            env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 30
            while not (self.root / 'blocked').exists():
                self.assertLess(time.monotonic(), deadline, 'first run never reached the blocked command')
                time.sleep(.02)
            before = len(self.calls())
            second = self.run_pass(now)
            self.assertIn('another run holds the lock; nothing done', second.stderr)
            self.assertEqual(self.commands(before), [])
        finally:
            (self.root / 'release').write_text('')
            self.assertEqual(first.wait(timeout=60), 0)

    def test_overlapping_runs_cannot_both_resume(self):
        incident = self.confirmed_stop()
        self.cursor(3, NOW + 30 * 24 * HOUR)
        self.overlap('clear', NOW + HOUR + 60)
        self.assertEqual(self.stage(incident), 'resumed')
        self.assertEqual(self.commands().count('clear'), 1)
        self.assertEqual((self.resumes(), self.state()['resume_counts']), (1, {'C1': 1}))

    def test_overlapping_runs_read_quota_once_for_a_new_stop(self):
        self.marker()
        self.cursor(100, NOW + HOUR)
        self.overlap('status', NOW)
        self.assertEqual(self.commands(), ['status', 'quota'])

    # The installed entry point and its documentation

    def test_script_run_directly_uses_the_real_clock(self):
        command = [sys.executable, '-I', str(SCRIPT), '--provider', 'cursor', '--state-dir', str(self.state_dir),
                   '--project-directory', str(self.root / 'checkout')]
        healthy = subprocess.run(command, env=self.env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                 timeout=120)
        self.assertEqual((healthy.returncode, healthy.stdout, healthy.stderr), (0, '', ''))
        incident = self.marker()
        reset = int(time.time()) + HOUR
        self.cursor(100, reset)
        for _ in range(2):
            held = subprocess.run(command, env=self.env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  timeout=120)
            self.assertEqual(held.returncode, 0, held.stderr)
        saved = self.state()['incidents'][incident]
        self.assertEqual((saved['stage'], saved['reset_at']), ('waiting', utc(reset)))
        self.assertEqual(self.commands(), ['status', 'status', 'quota', 'status'])
        self.assertEqual(self.state_dir.stat().st_mode & 0o077, 0)
        self.assertEqual((self.state_dir / 'state.json').stat().st_mode & 0o077, 0)

    def test_provider_is_required_and_limited_to_the_two_approved_ones(self):
        for arguments in ([], ['--provider', 'openai']):
            with self.subTest(arguments=arguments):
                result = subprocess.run([sys.executable, '-I', str(SCRIPT), *arguments, '--state-dir',
                                         str(self.state_dir)], env=self.env, stdin=subprocess.DEVNULL,
                                        capture_output=True, text=True, timeout=120)
                self.assertEqual(result.returncode, 2)
        self.assertEqual(self.calls(), [])

    def test_launchd_example_runs_the_script_every_five_minutes(self):
        with PLIST.open('rb') as source:
            job = plistlib.load(source)
        self.assertEqual(job['StartInterval'], 300)
        self.assertNotIn('KeepAlive', job)
        self.assertFalse(job.get('RunAtLoad', False))
        arguments = job['ProgramArguments']
        self.assertEqual(arguments[:2], ['/usr/bin/python3', '-I'])
        self.assertTrue(arguments[2].endswith('/infra/operator/restart-after-rate-limit.py'))
        self.assertEqual(arguments[3], '--provider')
        self.assertIn(arguments[4], ('cursor', 'claude'))
        self.assertEqual(set(job['EnvironmentVariables']), {'PATH'})
        runbook = (REPO / 'PILOT_RUNBOOK.md').read_text(encoding='utf-8')
        self.assertIn('infra/operator/restart-after-rate-limit.py', runbook)
        self.assertIn('infra/operator/restart-after-rate-limit.plist.example', runbook)


if __name__ == '__main__':
    unittest.main()
