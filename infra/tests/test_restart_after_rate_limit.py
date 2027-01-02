#!/usr/bin/env python3
"""Offline tests for infra/operator/restart-after-rate-limit.py.

Nothing here reaches Docker, Gas City, Cursor or Claude. The script's child
commands resolve through a PATH that holds only the fakes in
restart-after-rate-limit/fake-commands.py:

- `docker` accepts exactly the four factory commands the script may run.
  `status` and `clear` run the real guard's own functions, loaded from
  infra/experimental/cursor-guard, over a guard state directory in the test's
  temporary directory. The guard's `main` (seat lock, procfs check) and its
  `gc suspend` call are Linux- and container-only and are not run.
  `gc resume --json` prints Gas City 1.5.1's reply. `gc reload --json` records
  whether the city was suspended when it ran.
- `cursor-agent usage --json` and the one-line `claude` call print whatever
  quota fixture the test saved.

Markers are written by `marker()`, with the fields the real guard latches (one
test holds the two equal) plus one the guard does not have yet: `task`.
"""

from contextlib import redirect_stderr
from importlib.machinery import SourceFileLoader
import importlib.util
from io import StringIO
import json
import os
from pathlib import Path
import plistlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4


REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / 'infra/operator/restart-after-rate-limit.py'
GUARD = REPO / 'infra/experimental/cursor-guard'
FAKE = Path(__file__).with_name('restart-after-rate-limit') / 'fake-commands.py'
BATCH = REPO / 'infra/pilot-telemetry/batch.py'
PLIST = REPO / 'infra/operator/restart-after-rate-limit.plist.example'
NOW = 1_800_000_000  # An arbitrary fixed clock; every pass is told the time.
HOUR = 3600
YEAR_2099 = 4_070_908_800  # A reset time for batch.py's readers, which compare it with the real clock.
FROM_CLI = object()  # marker(): record the provider the way the guard does, from the CLI it ran.

DRIVER = '''
import importlib.util, sys
spec = importlib.util.spec_from_file_location('restart_after_rate_limit', sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
sys.exit(module.main(sys.argv[3:], now=float(sys.argv[2])))
'''



def utc(epoch):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(epoch))


def load_source(path):
    loader = SourceFileLoader(path.stem.replace('-', '_'), str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    with patch.object(sys, 'dont_write_bytecode', True):  # The guard has no .py suffix; leave nothing beside it.
        loader.exec_module(module)
    return module


def load_script():
    return load_source(SCRIPT)


class RestartAfterRateLimitTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.bin = self.root / 'bin'
        self.bin.mkdir()
        self.install_fakes(GUARD)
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
        for provider in ('cursor', 'claude'):
            self.same_account(provider)
        # Only the fakes are on PATH. The extra variables must never reach a child command.
        self.env = {'PATH': str(self.bin), 'HOME': str(self.root), 'TMPDIR': str(self.root),
                    'COMPOSE_PROJECT_NAME': 'rehearsal', 'COMPOSE_FILE': 'other.yaml',
                    'CURSOR_API_KEY': 'synthetic-override', 'ANTHROPIC_API_KEY': 'synthetic-override',
                    'ANTHROPIC_BASE_URL': 'https://example.invalid'}

    # Fixtures

    def install_fakes(self, guard_source):
        for name in ('docker', 'cursor-agent', 'claude'):
            fake = self.bin / name
            fake.write_text(f'#!{sys.executable} -I\nGUARD_SOURCE = {str(guard_source)!r}\n'
                            + FAKE.read_text(encoding='utf-8'), encoding='utf-8')
            fake.chmod(0o700)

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

    def same_account(self, provider, checked=NOW - 24 * HOUR):
        """Save the operator's record that this host and the factory use the same account."""
        self.state_dir.mkdir(mode=0o700, exist_ok=True)
        text = utc(checked) if isinstance(checked, int) else checked
        (self.state_dir / f'same-account-{provider}').write_text(text + '\n')

    def marker(self, name='hold', kind='cli_exit_failure', cli='cursor', provider=FROM_CLI, task='C1',
               reaped_all=True, incarnation=None, deadline=100, at=NOW - 60):
        """Publish a guard marker with the fields the real guard records, and return its incident ID.

        `cli` is the CLI the profile names, which the guard records on every reservation.
        Unless a test names one, the provider is what the guard writes: that CLI on a CLI
        exit and null otherwise.
        """
        incident = str(uuid4())
        if provider is FROM_CLI:
            provider = cli if kind == 'cli_exit_failure' else None
        data = {'id': incident, 'role': 'pilot-implementer', 'cli': cli,
                'incarnation': incarnation or self.incarnation,
                'start': 10.0, 'budget_seconds': 1800, 'at': utc(at) if isinstance(at, int) else at,
                'phase': 'worker', 'deadline': deadline, 'class': kind, 'provider': provider,
                'reaped_all': reaped_all, 'recovery': 'explicit_acknowledgement_and_native_resume'}
        if kind != 'reservation':
            data['exit_code'] = 124 if kind == 'worker_wall_time_exceeded' else 1
        if kind == 'cli_exit_failure':
            data['cli_exit_code'] = 1
        if task is not None:
            data['task'] = task
        path = self.guard / name
        path.mkdir()
        (path / 'incident.json').write_text(json.dumps(data))
        return incident

    def rewrite_marker(self, **changes):
        record = self.guard / 'hold' / 'incident.json'
        record.write_text(json.dumps(dict(json.loads(record.read_text()), **changes)))

    # Running and observing

    def run_pass(self, now, provider='cursor', check=True):
        result = subprocess.run(
            [sys.executable, '-I', '-c', DRIVER, str(SCRIPT), str(now), '--provider', provider,
             '--state-dir', str(self.state_dir), '--project-directory', str(self.root / 'checkout')],
            env=self.env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def run_in_process(self, module, now, provider='cursor', stderr=None):
        """One pass inside this process, so a test can replace one of the script's functions."""
        argv = ['--provider', provider, '--state-dir', str(self.state_dir),
                '--project-directory', str(self.root / 'checkout')]
        with patch.dict(os.environ, self.env, clear=True), patch.object(sys, 'stderr', stderr or StringIO()):
            return module.main(argv, now=now)

    def slow_pass(self, now, provider, seconds, injected=True):
        """One in-process pass whose quota read takes `seconds`, on a clock that only the read moves.

        `injected` hands main() that clock; otherwise main() runs as installed, on time.time().
        """
        module = load_script()
        elapsed = [0]
        read = module.QUOTA_READERS[provider]

        def quota():
            windows = read()
            elapsed[0] = seconds
            return windows

        def clock():
            return now + elapsed[0]

        argv = ['--provider', provider, '--state-dir', str(self.state_dir),
                '--project-directory', str(self.root / 'checkout')]
        with patch.dict(module.QUOTA_READERS, {provider: quota}), patch.dict(os.environ, self.env, clear=True), \
                patch.object(sys, 'stderr', StringIO()), \
                patch.object(module.time, 'time', clock if not injected else time.time):
            result = module.main(argv, now=now, clock=clock) if injected else module.main(argv)
        self.assertEqual((result, elapsed[0]), (0, seconds))  # The pass did read quota.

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

    def reloads(self):
        """What the city was, 'suspended' or 'resumed', each time a `gc reload` ran to its end."""
        path = self.root / 'reloaded'
        return path.read_text().splitlines() if path.exists() else []

    def actions(self, start=0):
        """The commands that change the factory, in the order the script ran them."""
        return [command for command in self.commands(start) if command in ('clear', 'resume', 'reload')]

    def assert_owner(self, incident, text):
        """The incident went to the owner with one notice, and nothing was cleared, resumed or reloaded."""
        self.assertEqual(self.stage(incident), 'owner')
        notices = [notice for notice in self.notices() if incident in notice]
        self.assertEqual(len(notices), 1, self.notices())
        self.assertIn(text, notices[0])
        self.assertEqual(self.actions(), [])
        self.assertTrue(self.suspended())

    def assert_resume_stands(self, incident, reload):
        """Resumed once and counted once, whatever became of the reload: nothing repeated, no handover."""
        saved = self.state()['incidents'][incident]
        self.assertEqual((saved['stage'], saved.get('reload')), ('resumed', reload))
        self.assertEqual(self.state()['resume_counts'], {'C1': 1})
        self.assertEqual(self.actions(), ['clear', 'resume', 'reload'])
        self.assertEqual((self.held(), self.suspended(), self.resumes()), (False, False, 1))
        self.assertEqual(self.notices(), [])

    def confirmed_stop(self, reset=NOW + HOUR, **marker):
        """A rate-limit hold seen once while Cursor reports an exhausted allowance."""
        incident = self.marker(**marker)
        self.cursor(100, reset)
        self.run_pass(NOW)
        self.assertEqual(self.stage(incident), 'waiting')
        return incident

    def resume_once(self, task, start):
        """One whole incident for a task: confirmed, then resumed or refused after the reset."""
        incident = self.marker(task=task, at=start - 60)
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

    def test_window_just_under_100_percent_is_not_exhausted(self):
        incident = self.marker()
        self.cursor(99.9, NOW + HOUR)
        self.run_pass(NOW)
        self.assert_owner(incident, 'not a confirmed rate limit: the cursor quota data shows no exhausted window')
        # Claude: neither window confirms at 99.9%, and a failed call at 99.9% is not a reading at all.
        for exit_code, text in ((0, 'the claude quota data shows no exhausted window'),
                                (1, 'the Claude call failed without showing an exhausted window')):
            with self.subTest(exit_code=exit_code):
                self.setUp()
                incident = self.marker(cli='claude')
                self.claude(five=(0.999, NOW + HOUR), week=(0.999, NOW + 2 * HOUR), exit_code=exit_code)
                self.run_pass(NOW, 'claude')
                self.assert_owner(incident, text)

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
        self.assertEqual(self.commands(before), ['status', 'quota', 'clear', 'status', 'resume', 'reload'])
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
            (lambda: self.cursor(5, NOW + HOUR), 'no future reset time'),  # Low usage from an expired window.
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
            (dict(week=(0.3, NOW - 5), **exhausted), 'no future reset time'),  # The other window is out of date.
        )
        for changes, text in cases:
            with self.subTest(changes=changes):
                self.setUp()
                incident = self.marker(cli='claude')
                self.claude(**changes)
                result = self.run_pass(NOW, 'claude')
                self.assert_owner(incident, 'not a confirmed rate limit: claude quota data is unreadable')
                self.assertIn(text, self.notices()[0])
                self.assertNotIn('private', result.stderr + self.notices()[0])

    def test_claude_call_that_fails_on_an_exhausted_window_is_a_confirmation(self):
        incident = self.marker(cli='claude')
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
                incident = self.marker(cli='claude')
                self.claude(**windows)
                self.run_pass(NOW, 'claude')
                self.assertEqual(self.state()['incidents'][incident]['reset_at'], utc(reset))

    def test_claude_resumes_after_the_five_hour_reset(self):
        # A Claude CLI exit, and a time overrun, which the guard records with no provider.
        for marker in (dict(cli='claude'), dict(cli='claude', kind='worker_wall_time_exceeded')):
            with self.subTest(marker=marker):
                self.setUp()
                incident = self.marker(**marker)
                self.claude(five=(1.0, NOW + 2 * HOUR), exit_code=1)
                self.run_pass(NOW, 'claude')
                self.claude(five=(0.01, NOW + 7 * HOUR), week=(0.84, NOW + 100 * HOUR))
                self.run_pass(NOW + 2 * HOUR + 60, 'claude')
                self.assertEqual(self.stage(incident), 'resumed')
                self.assertFalse(self.suspended())
                clear = next(call for call in self.calls() if call['command'] == 'clear')
                self.assertIn('confirmed claude rate limit', clear['argv'][-1])

    def test_expired_claude_window_is_not_available_quota_after_the_reset(self):
        now = NOW + 2 * HOUR + 60
        for windows in (dict(five=(0.01, now)), dict(five=(0.01, now + 5 * HOUR), week=(0.3, now - 5))):
            with self.subTest(windows=windows):
                self.setUp()
                incident = self.marker(cli='claude')
                self.claude(five=(1.0, NOW + 2 * HOUR))
                self.run_pass(NOW, 'claude')
                self.claude(**windows)
                self.run_pass(now, 'claude')
                self.assert_owner(incident, 'a quota window has no future reset time')
                self.assertEqual(self.state()['resume_counts'], {})

    def test_window_that_expires_while_quota_is_read_is_not_available_quota(self):
        now = NOW + 2 * HOUR + 60
        for injected in (True, False):
            for seconds, stage in ((20, 'owner'), (10, 'owner'), (9, 'resumed')):
                with self.subTest(injected=injected, seconds=seconds):
                    self.setUp()
                    incident = self.marker(cli='claude')
                    self.claude(five=(1.0, NOW + 2 * HOUR))
                    self.run_pass(NOW, 'claude')
                    self.claude(five=(0.01, now + 10))
                    self.slow_pass(now, 'claude', seconds, injected)
                    if stage == 'owner':
                        self.assert_owner(incident, 'a quota window has no future reset time')
                        self.assertEqual(self.state()['resume_counts'], {})
                    else:
                        self.assertEqual(self.stage(incident), stage)

    def test_window_that_expires_during_the_first_read_is_never_a_confirmation(self):
        for injected in (True, False):
            with self.subTest(injected=injected):
                self.setUp()
                incident = self.marker(cli='claude')
                self.claude(five=(1.0, NOW + HOUR), week=(0.3, NOW + 10))
                self.slow_pass(NOW, 'claude', 20, injected)
                self.assert_owner(incident, 'a quota window has no future reset time')

    def test_stop_is_stale_if_the_first_read_arrives_long_after_it(self):
        for seconds, stage in ((HOUR, 'owner'), (14 * 60, 'waiting')):  # The stop was 60 s before the pass.
            with self.subTest(seconds=seconds):
                self.setUp()
                incident = self.marker()
                self.cursor(100, NOW + 2 * HOUR)
                self.slow_pass(NOW, 'cursor', seconds)
                if stage == 'owner':
                    self.assert_owner(incident, 'more than 15 minutes before this check')
                else:
                    self.assertEqual(self.stage(incident), stage)

    def test_distance_to_the_reset_is_measured_from_when_quota_arrived(self):
        incident = self.marker()
        self.cursor(100, NOW + 6 * HOUR + 30)  # More than 6 hours from the start of the pass, less from the read.
        self.slow_pass(NOW, 'cursor', 40)
        self.assertEqual(self.stage(incident), 'waiting')
        self.cursor(100, NOW + 13 * HOUR + 30)
        self.slow_pass(NOW + 7 * HOUR, 'cursor', HOUR)  # Again more than 6 hours from the start, less from the read.
        self.assertEqual((self.stage(incident), self.state()['incidents'][incident]['reset_at']),
                         ('waiting', utc(NOW + 13 * HOUR + 30)))

    def test_claude_weekly_usage_at_the_dispatch_pause_goes_to_the_owner(self):
        incident = self.marker(cli='claude')
        self.claude(five=(1.0, NOW + 2 * HOUR))
        self.run_pass(NOW, 'claude')
        self.claude(five=(0.01, NOW + 7 * HOUR), week=(0.85, NOW + 100 * HOUR))
        self.run_pass(NOW + 2 * HOUR + 60, 'claude')
        self.assert_owner(incident, 'Claude weekly usage is 85%')

    def test_claude_call_is_made_only_after_a_stop_and_at_the_reset_time(self):
        def model_calls():
            return [call for call in self.calls() if call['argv'][0] == 'claude']

        self.run_pass(NOW - 600, 'claude')
        self.marker('inflight', kind='reservation', provider=None)
        self.run_pass(NOW - 300, 'claude')
        self.assertEqual(model_calls(), [])  # Healthy: no model call.
        (self.guard / 'inflight').rename(self.guard / 'released')
        self.marker(cli='claude')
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

    def test_hold_the_guard_is_still_recording_is_judged_on_the_next_pass(self):
        # The guard publishes the hold, stops the workers (8 seconds at most), then records reaped_all true.
        for at in (NOW - 59, NOW + 60):
            with self.subTest(at=at):
                self.setUp()
                incident = self.marker(reaped_all=False, at=at)
                self.cursor(100, NOW + HOUR)
                result = self.run_pass(NOW)  # Lands between the guard's two records.
                self.assertIn(f'incident {incident}: the guard recorded this stop seconds ago', result.stderr)
                self.assertEqual(self.commands(), ['status'])
                self.assertFalse((self.state_dir / 'state.json').exists())  # No verdict saved,
                self.assertEqual(self.notices(), [])                        # and none sent.
                self.rewrite_marker(reaped_all=True)
                self.run_pass(NOW + 300)
                self.assertEqual(self.stage(incident), 'waiting')
                self.assertEqual(self.commands(), ['status', 'status', 'quota'])
        # Workers the guard could not stop: the next pass hands the hold to the owner.
        self.setUp()
        incident = self.marker(reaped_all=False, at=NOW - 59)
        self.cursor(100, NOW + HOUR)
        self.run_pass(NOW)
        self.run_pass(NOW + 300)
        self.assert_owner(incident, 'containment is unproven')
        self.assertEqual(self.commands(), ['status', 'status'])
        # Nothing else waits a pass: an older record, another value, another class or marker, a bad time.
        cases = ((dict(reaped_all=False, at=NOW - 60), 'containment is unproven'),
                 (dict(reaped_all=None, at=NOW - 5), 'containment is unproven'),
                 (dict(reaped_all=False, at=NOW + 61), 'containment is unproven'),
                 (dict(reaped_all=False, at='just now'), 'containment is unproven'),
                 (dict(reaped_all=False, at=NOW - 5, kind='gate_infrastructure', provider=None),
                  'is not a provider stop'),
                 (dict(reaped_all=False, at=NOW - 5, name='inflight'), 'retained in inflight'))
        for marker, text in cases:
            with self.subTest(marker=marker):
                self.setUp()
                incident = self.marker(**marker)
                self.cursor(100, NOW + HOUR)
                self.run_pass(NOW)
                self.assert_owner(incident, text)

    def test_hold_recorded_for_another_provider_goes_to_the_owner(self):
        incident = self.marker()  # A Cursor CLI exit, seen by a job that reads Claude's quota.
        self.claude(five=(1.0, NOW + HOUR))
        self.run_pass(NOW, 'claude')
        self.assert_owner(incident, 'the guard recorded provider cursor, not claude')
        self.assertEqual(self.commands(), ['status'])

    def test_time_overrun_of_another_providers_cli_goes_to_the_owner(self):
        # The guard latches a time overrun with no provider, so only `cli` says whose quota explains it.
        overrun = dict(kind='worker_wall_time_exceeded')
        for cli, job in (('claude', 'cursor'), ('cursor', 'claude')):
            with self.subTest(cli=cli, job=job):
                self.setUp()
                incident = self.marker(cli=cli, **overrun)
                self.cursor(100, NOW + HOUR)
                self.claude(five=(1.0, NOW + HOUR))
                for later in (0, HOUR + 60):
                    self.run_pass(NOW + later, job)
                self.assert_owner(incident, f'the guard recorded a stop of the {cli} CLI, not {job}')
                self.assertEqual(self.commands(), ['status', 'status'])  # The other provider's quota is not read.
                self.assertTrue(self.held())
        # Controls: the job's own CLI, and a hold that names no CLI, are still left to the quota data.
        for control in ('cursor', None, 'absent'):
            with self.subTest(control=control):
                self.setUp()
                incident = self.marker(cli='cursor' if control == 'absent' else control, **overrun)
                if control == 'absent':
                    record = self.guard / 'hold' / 'incident.json'
                    data = json.loads(record.read_text())
                    del data['cli']
                    record.write_text(json.dumps(data))
                self.cursor(100, NOW + HOUR)
                self.run_pass(NOW)
                self.assertEqual(self.stage(incident), 'waiting')
                self.cursor(3, NOW + 30 * 24 * HOUR)
                self.run_pass(NOW + HOUR + 60)
                self.assertEqual(self.stage(incident), 'resumed')
                self.assertEqual(self.notices(), [])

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

    def test_factory_is_reached_only_through_guard_status_guard_clear_gc_resume_and_gc_reload(self):
        self.confirmed_stop()
        self.cursor(3, NOW + 30 * 24 * HOUR)
        self.run_pass(NOW + HOUR + 60)
        exec_prefix = ['docker', 'compose', '--project-directory', str(self.root / 'checkout'), 'exec', '-T']
        guard = '/opt/factory/pilot-workflow/cursor-guard'
        shapes = {'status': [*exec_prefix, 'city', guard, 'status'],
                  'clear': [*exec_prefix, 'city', guard, 'clear'],
                  'resume': [*exec_prefix, '-w', '/factory/city', 'city', 'gc', 'resume', '--json'],
                  'reload': [*exec_prefix, '-w', '/factory/city', 'city', 'gc', 'reload', '--json'],
                  'quota': ['cursor-agent', 'usage', '--json']}
        self.assertEqual({call['command'] for call in self.calls()}, set(shapes))  # Never 'unexpected'.
        for call in self.calls():
            shape = shapes[call['command']]
            self.assertEqual(call['argv'][:len(shape)], shape)
            if call['command'] != 'clear':  # Only clear takes more: the incident ID and the reason.
                self.assertEqual(call['argv'], shape)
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
        self.assertEqual(self.state(), dict(before, guard_silent={'since': utc(NOW + HOUR + 60), 'notified': False}))
        self.assertEqual(self.notices(), [])
        self.assertTrue(self.held())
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

    # Evidence must belong to the stop it releases

    def test_incident_is_never_resumed_under_another_provider_than_the_one_that_confirmed_it(self):
        # A time overrun carries no provider on its marker, so only the saved incident can tell.
        incident = self.confirmed_stop(kind='worker_wall_time_exceeded')
        self.assertEqual(self.state()['incidents'][incident]['provider'], 'cursor')
        self.claude(five=(0.01, NOW + 7 * HOUR))  # Claude has room; Cursor is still exhausted.
        before = len(self.calls())
        self.run_pass(NOW + HOUR + 60, 'claude')
        self.assert_owner(incident, 'confirmed as a cursor rate limit, but this job now runs with --provider claude')
        self.assertEqual(self.commands(before), ['status'])  # No Claude call either.
        self.assertTrue(self.held())
        self.assertEqual(self.state()['resume_counts'], {})

    def test_hold_that_changed_while_waiting_is_judged_again_before_the_resume(self):
        cases = ((dict(reaped_all=False), 'containment is unproven'),
                 ({'class': 'gate_infrastructure'}, 'is not a provider stop'),
                 (dict(provider='claude'), 'the guard recorded provider claude, not cursor'),
                 (dict(cli='claude'), 'the guard recorded a stop of the claude CLI, not cursor'))
        for change, text in cases:
            with self.subTest(change=change):
                self.setUp()
                incident = self.confirmed_stop()
                self.rewrite_marker(**change)
                self.cursor(3, NOW + 30 * 24 * HOUR)
                before = len(self.calls())
                self.run_pass(NOW + HOUR + 60)
                self.assert_owner(incident, text)
                self.assertEqual(self.commands(before), ['status'])

    def test_stop_first_seen_long_after_it_happened_is_never_confirmed(self):
        cases = ((NOW - 15 * 60 - 1, 'more than 15 minutes before this check'),
                 (NOW - 30 * 24 * HOUR, 'more than 15 minutes before this check'),
                 (NOW + 61, 'a stop time in the future'),
                 (None, 'no valid stop time'),
                 ('yesterday', 'no valid stop time'),
                 ('2026-13-45T99:99:99Z', 'no valid stop time'))
        for at, text in cases:
            with self.subTest(at=at):
                self.setUp()
                incident = self.marker(at=at)
                self.cursor(100, NOW + HOUR)  # Exhausted now, which says nothing about an old stop.
                self.run_pass(NOW)
                self.assert_owner(incident, 'not a confirmed rate limit: ')
                self.assertIn(text, self.notices()[0])
                self.assertEqual(self.commands(), ['status'])
        for at in (NOW - 15 * 60, NOW + 60):
            with self.subTest(at=at):
                self.setUp()
                self.confirmed_stop(at=at)

    def test_quota_is_no_evidence_without_a_record_that_host_and_factory_use_one_account(self):
        # The quota commands report this host's login; the factory's login may be another account.
        cases = (None,                 # Never recorded.
                 '',
                 'yes',
                 '2026-13-45T99:99:99Z',
                 utc(NOW + 61))        # A check dated after this pass.
        for provider in ('cursor', 'claude'):
            for record in cases:
                with self.subTest(provider=provider, record=record):
                    self.setUp()
                    (self.state_dir / f'same-account-{provider}').unlink()  # The other provider's stays.
                    if record is not None:
                        self.same_account(provider, record)
                    incident = self.marker(cli=provider)
                    self.cursor(100, NOW + HOUR)
                    self.claude(five=(1.0, NOW + HOUR))
                    self.run_pass(NOW, provider)
                    self.assert_owner(incident, f'not a confirmed rate limit: no valid {self.state_dir}/'
                                                f'same-account-{provider} records')
                    self.assertIn(f'use the same {provider} account', self.notices()[0])
                    self.assertEqual(self.commands(), ['status'])  # No quota read and no model call.
                    self.same_account(provider)  # Recording the check later does not reopen the hold.
                    self.run_pass(NOW + 300, provider)
                    self.assertEqual((self.stage(incident), self.commands()), ('owner', ['status', 'status']))
        self.setUp()
        self.same_account('cursor', NOW + 60)  # Within the allowance for the two clocks.
        incident = self.confirmed_stop()
        self.assertEqual(self.state()['incidents'][incident]['account_check'], utc(NOW + 60))

    def test_account_record_removed_or_replaced_while_waiting_sends_the_hold_to_the_owner(self):
        # The confirmation rests on the check that was on record when the quota was read.
        changes = (lambda: (self.state_dir / 'same-account-cursor').unlink(),
                   lambda: self.same_account('cursor', NOW + 120),
                   lambda: self.same_account('cursor', 'yes'))
        for change in changes:
            with self.subTest(change=change):
                self.setUp()
                incident = self.confirmed_stop()
                self.assertEqual(self.state()['incidents'][incident]['account_check'], utc(NOW - 24 * HOUR))
                change()
                self.cursor(3, NOW + 30 * 24 * HOUR)
                before = len(self.calls())
                self.run_pass(NOW + 300)  # Told at once, not at the reset time.
                self.assert_owner(incident, 'same-account-cursor is missing or has changed since this stop was '
                                            'confirmed')
                self.assertEqual(self.commands(before), ['status'])
                self.same_account('cursor')  # Putting the old record back does not reopen the hold.
                self.run_pass(NOW + HOUR + 60)
                self.assertEqual((self.stage(incident), self.held()), ('owner', True))

    def test_hold_present_again_after_the_script_finished_with_it_goes_to_the_owner(self):
        # A snapshot taken while held, restored later, brings the hold back under the same incident ID.
        for finished in ('resumed', 'closed'):
            with self.subTest(finished=finished):
                self.setUp()
                incident = self.confirmed_stop()
                shutil.copytree(self.guard / 'hold', self.root / 'snapshot')
                self.cursor(3, NOW + 30 * 24 * HOUR)
                if finished == 'closed':
                    (self.guard / 'hold').rename(self.guard / 'archived-by-owner')
                self.run_pass(NOW + HOUR + 60)
                self.assertEqual((self.stage(incident), self.notices()), (finished, []))
                shutil.copytree(self.root / 'snapshot', self.guard / 'hold')
                (self.root / 'city.json').write_text(json.dumps({'suspended': True}))
                before = len(self.calls())
                for later in (2 * HOUR, 2 * HOUR + 300):
                    self.run_pass(NOW + later)
                self.assertEqual(self.stage(incident), 'owner')
                self.assertEqual(len(self.notices()), 1)
                self.assertIn('present again after this script recorded it as finished', self.notices()[0])
                self.assertEqual(self.commands(before), ['status', 'status'])
                self.assertEqual((self.held(), self.suspended()), (True, True))

    # The operator's pause

    def test_pause_file_stops_automatic_resume_until_it_is_removed(self):
        incident = self.confirmed_stop()
        self.cursor(3, NOW + 30 * 24 * HOUR)
        (self.state_dir / 'pause').write_text('')
        before = len(self.calls())
        result = self.run_pass(NOW + HOUR + 60)
        self.assertIn('automatic resume is paused', result.stderr)
        self.assertEqual(self.commands(before), ['status'])  # Not even a quota read.
        self.assertEqual((self.stage(incident), self.state()['resume_counts']), ('waiting', {}))
        self.assertEqual((self.held(), self.suspended(), self.notices()), (True, True, []))
        (self.state_dir / 'pause').unlink()
        self.run_pass(NOW + HOUR + 360)
        self.assertEqual(self.stage(incident), 'resumed')

    def test_pause_file_created_during_a_pass_stops_it_before_the_next_step(self):
        def then_pause(function):
            def wrapped(*args):
                result = function(*args)
                (self.state_dir / 'pause').write_text('')
                return result
            return wrapped

        incident = self.confirmed_stop()
        self.cursor(3, NOW + 30 * 24 * HOUR)
        module = load_script()
        with patch.dict(module.QUOTA_READERS, cursor=then_pause(module.cursor_quota)):
            self.assertEqual(self.run_in_process(module, NOW + HOUR + 60), 0)
        self.assertEqual(self.commands(), ['status', 'quota', 'status', 'quota'])  # Paused before the charge.
        self.assertEqual((self.stage(incident), self.state()['resume_counts']), ('waiting', {}))
        (self.state_dir / 'pause').unlink()
        with patch.object(module.Factory, 'clear', then_pause(module.Factory.clear)):
            self.assertEqual(self.run_in_process(module, NOW + HOUR + 360), 0)
        self.assertEqual(self.stage(incident), 'owner')
        self.assertIn('the hold was cleared, then', self.notices()[0])
        self.assertEqual(self.actions(), ['clear'])
        self.assertEqual((self.held(), self.suspended(), self.state()['resume_counts']), (False, True, {'C1': 1}))

    # When the guard gives no answer

    def test_interrupted_resume_reaches_the_owner_while_guard_status_gives_no_answer(self):
        incident = self.confirmed_stop()
        self.cursor(3, NOW + 30 * 24 * HOUR)
        self.faults(kill_before='clear')
        self.assertEqual(self.run_pass(NOW + HOUR + 60, check=False).returncode, -signal.SIGKILL)
        self.faults(docker_exit=1)  # The container did not come back.
        for later in (HOUR + 360, HOUR + 660):
            self.assertEqual(self.run_pass(NOW + later, check=False).returncode, 1)
        self.assertEqual(self.stage(incident), 'owner')
        self.assertEqual(len(self.notices()), 1)
        self.assertIn('cursor-guard status gives no answer, so the state of the hold is unknown', self.notices()[0])
        self.assertEqual(self.commands(), ['status', 'quota', 'status', 'quota', 'clear', 'status', 'status'])
        self.assertEqual((self.resumes(), self.state()['resume_counts']), (0, {'C1': 1}))

    def test_saved_notice_is_delivered_while_guard_status_gives_no_answer(self):
        incident = self.marker()
        self.cursor(40, NOW + HOUR)
        module = load_script()
        with patch.object(module, 'notify_owner', side_effect=OSError('killed')):
            self.assertEqual(self.run_in_process(module, NOW), 1)
        self.assertEqual(self.notices(), [])
        self.faults(status_garbage=True)
        self.assertEqual(self.run_pass(NOW + 300, check=False).returncode, 1)
        self.assert_owner(incident, 'not a confirmed rate limit')

    def test_guard_status_unanswered_for_fifteen_minutes_notifies_the_owner_once(self):
        self.faults(docker_exit=1)
        for later in (0, 300, 899):
            self.assertEqual(self.run_pass(NOW + later, check=False).returncode, 1)
        self.assertEqual(self.notices(), [])
        for later in (900, 1200, 6 * HOUR):
            self.assertEqual(self.run_pass(NOW + later, check=False).returncode, 1)
        self.assertEqual(len(self.notices()), 1)
        self.assertIn(f'cursor-guard status has given no usable answer since {utc(NOW)}', self.notices()[0])
        self.faults()
        self.run_pass(NOW + 7 * HOUR)  # It answers again, so the next silence is a new one.
        self.assertIsNone(self.state()['guard_silent'])
        self.faults(status_exit=1)
        for later in (8 * HOUR, 8 * HOUR + 899):
            self.run_pass(NOW + later, check=False)
        self.assertEqual(len(self.notices()), 1)
        self.run_pass(NOW + 8 * HOUR + 900, check=False)
        self.assertEqual(len(self.notices()), 2)
        self.assertEqual(set(self.commands()), {'status'})

    def test_notice_for_an_unreadable_marker_survives_the_markers_disappearance(self):
        (self.guard / 'hold').mkdir()
        module = load_script()
        with patch.object(module, 'notify_owner', side_effect=OSError('killed')):
            self.assertEqual(self.run_in_process(module, NOW), 1)
        self.assertEqual(self.notices(), [])
        (self.guard / 'hold').rmdir()  # Repaired or removed before the next pass.
        self.run_pass(NOW + 300)
        self.assertEqual(len(self.notices()), 1)
        self.assertIn('incomplete evidence for its hold marker', self.notices()[0])
        self.run_pass(NOW + 600)
        self.assertEqual(self.state()['incidents'], {})  # Delivered, then forgotten: the next one is new.
        (self.guard / 'hold').mkdir()
        self.run_pass(NOW + 900)
        self.assertEqual(len(self.notices()), 2)

    def test_waiting_incident_stays_open_while_its_marker_is_unreadable(self):
        incident = self.confirmed_stop()
        self.cursor(3, NOW + 30 * 24 * HOUR)
        record = self.guard / 'hold' / 'incident.json'
        record.rename(self.root / 'incident.json')
        before = len(self.calls())
        result = self.run_pass(NOW + HOUR + 60)
        self.assertEqual(self.stage(incident), 'waiting')  # Still held: not "cleared outside this script".
        self.assertNotIn('no longer held', result.stderr)
        self.assertEqual(self.commands(before), ['status'])
        self.assertEqual(len(self.notices()), 1)
        self.assertIn('incomplete evidence for its hold marker', self.notices()[0])
        (self.root / 'incident.json').rename(record)
        self.run_pass(NOW + HOUR + 360)
        self.assertEqual(self.stage(incident), 'resumed')

    def test_no_quota_call_while_the_state_file_cannot_be_written(self):
        module = load_script()
        self.marker()
        self.cursor(100, NOW + HOUR)
        with patch.object(module, 'save_state', side_effect=OSError('read-only')):
            for later in (0, 300):
                self.assertEqual(self.run_in_process(module, NOW + later), 1)
        self.assertEqual(self.commands(), ['status', 'status'])  # One read per stop, not one per pass.
        self.run_pass(NOW + 600)
        self.cursor(3, NOW + 30 * 24 * HOUR)
        before = len(self.calls())
        with patch.object(module, 'save_state', side_effect=OSError('read-only')):
            self.assertEqual(self.run_in_process(module, NOW + HOUR + 60), 1)
        self.assertEqual(self.commands(before), ['status'])
        self.assertTrue(self.held())

    # The fakes stand for the real programs

    def test_fake_guard_runs_the_real_guards_code(self):
        # A change to the guard's status output must reach this suite, not a copy of it.
        source = GUARD.read_text(encoding='utf-8')
        self.assertEqual(source.count('markers=entries'), 1)
        changed = self.root / 'cursor-guard'
        changed.write_text(source.replace('markers=entries', 'incidents=entries'), encoding='utf-8')
        self.install_fakes(changed)
        self.marker()
        result = self.run_pass(NOW, check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn('no usable answer', result.stderr)
        self.assertEqual(self.commands(), ['status'])

    def test_marker_fixture_has_the_fields_the_real_guard_latches(self):
        guard = load_source(GUARD)
        guard.STATE = self.root / 'real-guard'
        guard.HOLD, guard.INFLIGHT = guard.STATE / 'hold', guard.STATE / 'inflight'
        guard.STATE.mkdir()
        guard.incarnation = lambda: self.incarnation
        guard.suspend = lambda marker=None, recovery=False: True
        module = load_script()
        # One quota reader per CLI the guard runs, except Codex: factory-run alone pauses and resumes its runs.
        self.assertEqual(set(guard.CLIS) - {'codex'}, set(module.QUOTA_READERS))
        for cli in module.QUOTA_READERS:
            for kind, code in (('cli_exit_failure', 1), ('worker_wall_time_exceeded', 124)):
                with self.subTest(cli=cli, kind=kind):
                    data = guard.reserve('pilot-implementer', 1800, cli)  # As launch() does, from the profile.
                    data.update(phase='worker')  # launch() records this when the CLI starts,
                    if kind == 'cli_exit_failure':
                        data['cli_exit_code'] = code  # and this when it exits.
                    with redirect_stderr(StringIO()):
                        guard.latch(data, kind, code, SimpleNamespace(empty=True))  # The whole tree was reaped.
                    latched = json.loads((guard.HOLD / 'incident.json').read_text())
                    self.marker(kind=kind, cli=cli, task=None)
                    fixture = json.loads((self.guard / 'hold' / 'incident.json').read_text())
                    shutil.rmtree(guard.HOLD)
                    shutil.rmtree(self.guard / 'hold')
                    self.assertEqual(sorted(fixture), sorted(latched))
                    for field in ('class', 'cli', 'provider', 'reaped_all', 'exit_code', 'recovery', 'phase',
                                  'role', 'budget_seconds'):
                        self.assertEqual(fixture[field], latched[field], field)
                    # The script accepts the guard's own record as a stop the quota data may confirm.
                    latched['guard'] = 'hold'
                    self.assertIsNone(module.unconfirmable(latched, True, cli))
                    self.assertIsNone(module.stale_stop(latched, time.time()))

    def test_claude_call_and_windows_match_the_batch_telemetry_reader(self):
        module, batch = load_script(), load_source(BATCH)
        self.assertEqual(module.CLAUDE_PROBE_COMMAND, batch.CLAUDE_QUOTA_COMMAND)
        self.assertEqual(module.CLAUDE_WINDOWS, batch.CLAUDE_WINDOWS)

    def test_quota_readers_agree_with_the_batch_telemetry_readers(self):
        """The script keeps its own copy of batch.py's quota readers; the same output must get the same answer.

        A billing or validity check added to either reader needs its refused output added
        here, so that the other reader is held to it.
        """
        module, batch = load_script(), load_source(BATCH)

        def both(provider):
            """Each reader's windows as [(used percent, reset epoch)], or None if it refused."""
            with patch.dict(os.environ, self.env, clear=True):
                try:
                    ours = [(round(used, 4), reset) for _, used, reset in module.QUOTA_READERS[provider]()]
                except module.Unreadable:
                    ours = None
                try:
                    snapshot = (batch.claude_quota if provider == 'claude' else batch.cursor_quota)()
                    theirs = [(used, reset.timestamp()) for used, reset in batch.validate_snapshot(snapshot)[2].values()]
                except ValueError:
                    theirs = None
            return ours, theirs

        self.claude(five=(0.2, YEAR_2099), week=(0.3, YEAR_2099))
        good = json.loads((self.root / 'claude.json').read_text())['stdout']
        overage = json.dumps({'type': 'rate_limit_event', 'rate_limit_info': {
            'isUsingOverage': True, 'overageStatus': 'rejected'}}) + '\n'
        api_key = json.dumps({'type': 'system', 'subtype': 'init', 'apiKeySource': 'ANTHROPIC_API_KEY'}) + '\n'
        accepted = (
            ('cursor', dict(usedPercent=0)), ('cursor', dict(usedPercent=64.77)), ('cursor', dict(usedPercent=99.9)),
            ('cursor', dict(usedPercent=100)),
            ('claude', dict()), ('claude', dict(five=(0, YEAR_2099))), ('claude', dict(five=(0.999, YEAR_2099))),
            ('claude', dict(five=(1.0, YEAR_2099), week=(1, YEAR_2099 + HOUR))),
        )
        refused = (
            ('cursor', dict(exit_code=7)), ('cursor', dict(raw='private account')), ('cursor', dict(raw='')),
            ('cursor', dict(raw='[100]')), ('cursor', dict(raw='{"usedPercent": NaN}')),
            ('cursor', dict(raw='{"payAsYouGo": {"mode": "disabled"}, "payAsYouGo": {"mode": "disabled"}}')),
            ('cursor', dict(payAsYouGo={'mode': 'enabled'})), ('cursor', dict(payAsYouGo={'mode': False})),
            ('cursor', dict(payAsYouGo={})), ('cursor', dict(payAsYouGo=None)),
            ('cursor', dict(usedPercent='64.77')), ('cursor', dict(usedPercent=True)),
            ('cursor', dict(usedPercent=-1)), ('cursor', dict(usedPercent=None)),
            ('cursor', dict(resetsAt=None)), ('cursor', dict(resetsAt='private account')),
            ('cursor', dict(resetsAt=YEAR_2099)),
            ('claude', dict(source='ANTHROPIC_API_KEY')), ('claude', dict(source=None)),
            ('claude', dict(raw=good + api_key)),  # A later init event names an API key.
            ('claude', dict(isUsingOverage=True)), ('claude', dict(isUsingOverage=None)),
            ('claude', dict(overageStatus='allowed')), ('claude', dict(overageStatus='allowed_warning')),
            ('claude', dict(overageStatus=None)),
            ('claude', dict(raw=overage + good)),  # An earlier rate_limit_event shows paid overage in use.
            ('claude', dict(unifiedWindows=None)), ('claude', dict(drop=('five_hour',))),
            ('claude', dict(drop=('seven_day',))),
            ('claude', dict(five=('0.2', YEAR_2099))), ('claude', dict(five=(True, YEAR_2099))),
            ('claude', dict(five=(-0.1, YEAR_2099))), ('claude', dict(week=(None, YEAR_2099))),
            ('claude', dict(five=(0.2, 'soon'))), ('claude', dict(five=(0.2, 0))),
            ('claude', dict(five=(0.2, float(YEAR_2099)))), ('claude', dict(week=(0.3, 10 ** 12))),
            ('claude', dict(raw='{"type":"rate_limit_event"}\n')), ('claude', dict(raw='private reply\n')),
            ('claude', dict(raw='[1]\n')), ('claude', dict(raw='')),
            ('claude', dict(exit_code=1)),  # A failed call with no exhausted window.
        )
        # Where the two differ on purpose. batch.py records a percentage from a working call. This
        # script asks only whether a window is exhausted: a call that fails on an exhausted window
        # is the reading it exists for, and a figure above 100% is exhausted.
        script_only = (
            ('claude', dict(five=(1.0, YEAR_2099), exit_code=1)),
            ('claude', dict(five=(1.5, YEAR_2099))),
            ('cursor', dict(usedPercent=101)),
        )
        for cases, expected in ((accepted, 'both'), (refused, 'neither'), (script_only, 'script only')):
            for provider, changes in cases:
                with self.subTest(expected=expected, provider=provider, changes=changes):
                    if provider == 'cursor':
                        self.cursor(12.5, YEAR_2099, **changes)
                    else:
                        self.claude(**{'five': (0.2, YEAR_2099), 'week': (0.3, YEAR_2099), **changes})
                    ours, theirs = both(provider)
                    if expected == 'both':
                        self.assertIsNotNone(ours)
                        self.assertEqual(ours, theirs)
                    else:
                        self.assertIsNone(theirs)
                        self.assertEqual(ours is None, expected == 'neither')

    def test_missing_provider_cli_is_reported_before_any_stop(self):
        (self.bin / 'cursor-agent').unlink()
        result = self.run_pass(NOW, check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn('not found on PATH: cursor-agent', result.stderr)
        self.assertEqual(self.commands(), ['status'])  # The pass still runs: a stop would still reach the owner.
        self.assertEqual(self.run_pass(NOW, 'claude').stderr, '')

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

        with patch.object(module, 'save_state', fail_the_charge):
            self.assertEqual(self.run_in_process(module, NOW + HOUR + 60), 1)
        self.assertEqual(self.commands(), ['status', 'quota', 'status', 'quota'])  # No clear without the charge.
        self.assertEqual((self.stage(incident), self.state()['resume_counts']), ('waiting', {}))
        self.assertTrue(self.held())

    # Crash and rerun

    def test_crash_before_the_resume_is_charged_reruns_cleanly(self):
        for point, command, skip in (('before', 'status', 0), ('before', 'status', 1), ('after', 'quota', 1)):
            with self.subTest(point=point, command=command, skip=skip):
                self.setUp()
                incident = self.marker()
                self.cursor(100, NOW + HOUR)
                self.faults(**{'kill_' + point: command, 'skip': skip})
                first = self.run_pass(NOW, check=False)
                if first.returncode:
                    self.assertEqual(first.returncode, -signal.SIGKILL)
                    self.assertFalse((self.state_dir / 'state.json').exists())  # The hold was not seen yet.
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

    def test_first_look_cut_short_goes_to_the_owner_without_a_second_quota_read(self):
        for point in ('before', 'after'):
            with self.subTest(point=point):
                self.setUp()
                incident = self.marker()
                self.cursor(40, NOW + 2 * HOUR)  # Quota was available, so this stop was something else.
                self.faults(**{'kill_' + point: 'quota'})
                self.assertEqual(self.run_pass(NOW, check=False).returncode, -signal.SIGKILL)
                self.assertEqual(self.stage(incident), 'observing')
                self.cursor(100, NOW + 2 * HOUR)  # It ran out before the next pass.
                for later in (300, 600, 2 * HOUR + 60):
                    self.run_pass(NOW + later)
                self.assert_owner(incident, 'the pass that first saw this stop ended before it saved')
                self.assertEqual(self.commands().count('quota'), 1)
                self.assertTrue(self.held())

    def test_first_look_cut_short_on_a_hold_the_owner_then_cleared_is_closed(self):
        incident = self.marker()
        self.faults(kill_after='quota')
        self.assertEqual(self.run_pass(NOW, check=False).returncode, -signal.SIGKILL)
        (self.guard / 'hold').rename(self.guard / 'owner-cleared')
        self.run_pass(NOW + 300)
        self.assertEqual((self.stage(incident), self.notices(), self.actions()), ('closed', [], []))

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
                actions = self.actions()
                self.assertNotIn('reload', actions)
                for later in (HOUR + 360, HOUR + 660, 2 * HOUR):
                    self.run_pass(NOW + later)
                # The rerun repeats neither command, runs no reload, keeps the count, and tells the owner once.
                self.assertEqual(self.actions(), actions)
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
                self.assertEqual(self.actions(), actions)
                self.assertEqual((self.held(), self.suspended()), (held, True))
                self.assertEqual(self.state()['resume_counts'], {'C1': 1})

    # The reload after a resume

    def test_successful_resume_is_followed_by_one_gc_reload(self):
        incident = self.confirmed_stop()
        self.cursor(3, NOW + 30 * 24 * HOUR)
        result = self.run_pass(NOW + HOUR + 60)
        self.assertEqual(self.commands()[-2:], ['resume', 'reload'])
        self.assertEqual(self.reloads(), ['resumed'])  # Gas City looked for work with the city already resumed.
        self.assert_resume_stands(incident, 'done')
        self.assertIn(f'incident {incident}: gc reload ran', result.stderr)
        self.assertNotIn('5 to 6 minutes', result.stderr)
        for later in (HOUR + 360, HOUR + 660):
            self.assertEqual(self.run_pass(NOW + later).stderr, '')
        self.assert_resume_stands(incident, 'done')  # Once: no later pass reloads again.

    def test_failed_gc_reload_is_reported_and_leaves_the_resume_standing(self):
        incident = self.confirmed_stop()
        self.cursor(3, NOW + 30 * 24 * HOUR)
        self.faults(reload_fails=True)
        result = self.run_pass(NOW + HOUR + 60)  # Exit 0: the resume succeeded.
        self.assertIn(f'incident {incident}: gc reload exited 1. The city is resumed and the resume stands; '
                      'nothing is repeated. Ready work may take about 5 to 6 minutes to be claimed.', result.stderr)
        self.assertIn('hold cleared and city resumed', result.stderr)
        self.assertNotIn('OWNER', result.stderr)
        self.assertEqual(self.reloads(), [])
        self.assert_resume_stands(incident, 'failed')
        self.faults()
        for later in (HOUR + 360, HOUR + 660):
            self.assertEqual(self.run_pass(NOW + later).stderr, '')
        self.assert_resume_stands(incident, 'failed')  # Not retried, not handed over, count unchanged.
        # The failed reload cost the task nothing: its second automatic resume is still available.
        self.assertEqual(self.stage(self.resume_once('C1', NOW + 3 * HOUR)), 'resumed')
        self.assertEqual(self.state()['resume_counts'], {'C1': 2})

    def test_gc_reload_that_times_out_is_reported_and_leaves_the_resume_standing(self):
        incident = self.confirmed_stop()
        self.cursor(3, NOW + 30 * 24 * HOUR)
        module = load_script()
        self.assertEqual(module.RELOAD_TIMEOUT_SECONDS, 60)
        self.faults(block='reload')  # The fake holds the command open for 30 seconds.
        stderr = StringIO()
        started = time.monotonic()
        with patch.object(module, 'RELOAD_TIMEOUT_SECONDS', 1):
            self.assertEqual(self.run_in_process(module, NOW + HOUR + 60, stderr=stderr), 0)
        self.assertLess(time.monotonic() - started, 20)
        self.assertTrue((self.root / 'blocked').exists())  # The reload had started when it was cut off.
        self.assertIn(f'incident {incident}: gc reload could not run or did not finish within 1 seconds. The city '
                      'is resumed and the resume stands; nothing is repeated. Ready work may take about 5 to 6 '
                      'minutes to be claimed.', stderr.getvalue())
        self.assertEqual(self.reloads(), [])
        self.assert_resume_stands(incident, 'failed')
        self.faults()
        self.assertEqual(self.run_pass(NOW + HOUR + 360).stderr, '')
        self.assert_resume_stands(incident, 'failed')

    def test_crash_between_gc_resume_and_the_end_of_gc_reload_repeats_nothing(self):
        cases = (('before', False, []),          # Killed as the reload started,
                 ('after', False, ['resumed']),  # after it ran but before that was saved,
                 ('before', True, []))           # and with the guard giving no answer on the passes that follow.
        for point, guard_silent, reloads in cases:
            with self.subTest(point=point, guard_silent=guard_silent):
                self.setUp()
                incident = self.confirmed_stop()
                self.cursor(3, NOW + 30 * 24 * HOUR)
                self.faults(**{'kill_' + point: 'reload'})
                crashed = self.run_pass(NOW + HOUR + 60, check=False)
                self.assertEqual(crashed.returncode, -signal.SIGKILL)
                # Saved as resumed before the reload began: the crash cost the reload, not the resume.
                self.assert_resume_stands(incident, 'pending')
                self.faults(**(dict(docker_exit=1) if guard_silent else {}))
                before = len(self.calls())
                later = [self.run_pass(NOW + HOUR + seconds, check=False) for seconds in (360, 660, 960)]
                self.assertEqual([result.returncode for result in later], [1 if guard_silent else 0] * 3)
                # No later pass runs clear, resume or reload again.
                self.assertEqual(self.commands(before), ['status'] * 3)
                self.assertEqual(self.reloads(), reloads)
                self.assertIn(f'incident {incident}: the pass that resumed the city ended before gc reload '
                              'finished. The city is resumed and the resume stands; nothing is repeated. Ready '
                              'work may take about 5 to 6 minutes to be claimed.', later[0].stderr)
                for result in later[1:]:  # Said once.
                    self.assertNotIn('gc reload', result.stderr)
                self.assert_resume_stands(incident, 'interrupted')

    def test_gc_reload_never_runs_unless_this_pass_saw_gc_resume_succeed(self):
        cases = ((dict(resume_fails=True), 'gc resume did not succeed', True),
                 (dict(suspend_fails=True), 'cursor-guard clear did not succeed', True),
                 (dict(marker_after_clear=True), 'the guard does not report clear', True),
                 (dict(kill_before='resume'), 'an automatic resume was interrupted', True),
                 # The city did resume, but the pass died before it knew: a later pass does not reload for it.
                 (dict(kill_after='resume'), 'an automatic resume was interrupted', False))
        for fault, text, suspended in cases:
            with self.subTest(fault=fault):
                self.setUp()
                incident = self.confirmed_stop()
                self.cursor(3, NOW + 30 * 24 * HOUR)
                self.faults(**fault)
                self.run_pass(NOW + HOUR + 60, check=False)
                self.faults()
                for later in (HOUR + 360, HOUR + 660):
                    self.run_pass(NOW + later)
                self.assertNotIn('reload', self.commands())
                self.assertEqual(self.reloads(), [])
                self.assertEqual(self.stage(incident), 'owner')
                self.assertNotIn('reload', self.state()['incidents'][incident])
                self.assertIn(text, next(notice for notice in self.notices() if incident in notice))
                self.assertEqual(self.suspended(), suspended)

    def test_owner_is_notified_through_one_function_once_per_incident(self):
        incident = self.marker()
        self.cursor(40, NOW + HOUR)
        module = load_script()
        stderr = StringIO()
        with patch.object(module, 'notify_owner') as notify:
            for later in (0, 300, 600):
                self.assertEqual(self.run_in_process(module, NOW + later, stderr=stderr), 0)
        self.assertEqual(notify.call_count, 1)
        state_dir, name, message = notify.call_args.args
        self.assertEqual(state_dir, self.state_dir)
        self.assertIn(incident, name)
        self.assertIn(f'incident {incident}: not a confirmed rate limit', message)
        # With the function replaced, nothing else told the owner.
        self.assertEqual(self.notices(), [])
        self.assertNotIn('OWNER', stderr.getvalue())

    def test_crash_between_the_decision_and_its_notice_still_notifies_once(self):
        incident = self.marker()
        self.cursor(40, NOW + HOUR)
        module = load_script()
        with patch.object(module, 'notify_owner', side_effect=OSError('killed')):
            self.assertEqual(self.run_in_process(module, NOW), 1)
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
            json.dumps(dict(state, incidents={incident: dict(state['incidents'][incident], provider='openai')})).encode(),
            json.dumps(dict(state, incidents={incident: dict(state['incidents'][incident],
                                                             account_check=None)})).encode(),
            json.dumps(dict(state, guard_silent={'since': 'yesterday', 'notified': False})).encode(),
            json.dumps(dict(state, guard_silent={'since': utc(NOW)})).encode(),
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
        shutil.rmtree(self.state_dir)  # The script creates its own state directory.
        healthy = subprocess.run(command, env=self.env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                 timeout=120)
        self.assertEqual((healthy.returncode, healthy.stdout, healthy.stderr), (0, '', ''))
        self.same_account('cursor', int(time.time()) - 60)
        incident = self.marker(at=int(time.time()))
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
        # A worktree kept for the job at a merged commit, never the checkout where branches are developed.
        self.assertEqual(arguments[2], '/ABSOLUTE/PATH/TO/RESTART-JOB-WORKTREE/infra/operator/'
                                       'restart-after-rate-limit.py')
        self.assertEqual(arguments[3], '--provider')
        self.assertIn(arguments[4], ('cursor', 'claude'))
        self.assertEqual(set(job['EnvironmentVariables']), {'PATH'})
        self.assertIn('same-account', PLIST.read_text(encoding='utf-8'))
        # Where this host keeps cursor-agent and claude.
        self.assertIn('/ABSOLUTE/PATH/TO/HOME/.local/bin', job['EnvironmentVariables']['PATH'].split(':'))

    def test_runbook_keeps_the_job_on_reviewed_code_under_the_cap_and_pausable(self):
        runbook = (REPO / 'PILOT_RUNBOOK.md').read_text(encoding='utf-8')
        section = runbook.split('\n## Automatic restart after a rate limit\n')[1].split('\n## ')[0]
        self.assertIn('infra/operator/restart-after-rate-limit.py', section)
        self.assertIn('infra/operator/restart-after-rate-limit.plist.example', section)
        # The job runs from its own worktree at a merged commit, not the development checkout.
        self.assertIn('git worktree add --detach', section)
        self.assertIn('Never run the job from the checkout where branches are developed', section)
        # Nothing tells the operator to lower a count, which would let a task pass the cap of two.
        self.assertIn('Never edit `resume_counts`', section)
        self.assertNotIn('by hand. Stops', section)
        # The stop procedure pauses the job, which cannot tell a guard hold from `gc suspend`.
        stop = next(line for line in runbook.splitlines() if line.startswith('**Stop and verify.**'))
        self.assertIn('touch ~/.local/state/gascity/restart-after-rate-limit/pause', stop)
        # Quota read on this host is evidence only if the factory uses the same account.
        self.assertIn('- **Same account:**', section)
        self.assertIn('Before loading the job, and again after any change to the host login, the factory login',
                      section)
        self.assertIn('restart-after-rate-limit/same-account-cursor', section)
        self.assertIn('Without a valid record for its `--provider` the script reads no quota', section)
        # Every command the script sends the factory is named, with what a failed reload means.
        self.assertIn('`cursor-guard status`, `cursor-guard clear`, `gc resume --json` and `gc reload --json`', section)
        self.assertIn('After a successful resume it runs `gc reload` once', section)
        self.assertIn('the resume stands', section)
        # The rules Part 4 does not ask for are named as this script's own choices.
        self.assertIn('**Rules beyond Part 4:**', section)
        self.assertIn('Each can only leave a hold with the owner', section)
        # Today's guard never records a Claude CLI exit as Claude's.
        self.assertIn('needs a guard that records provider `claude`', section)

    def test_script_docstring_names_each_rule_beyond_the_plan_as_its_own_choice(self):
        heading, rules = ' '.join(load_script().__doc__.split()).split('Rules beyond Part 4. ')
        self.assertIn('Rules: Part 4 of docs/plans/2026-12-25-haiku-contingency.md', heading)
        # The reload is in the plan, and the docstring says what it can and cannot change.
        self.assertIn('`gc resume` and one `gc reload` after a resume that succeeded', heading)
        self.assertIn('no later pass runs clear, resume or reload again. A resume that failed gets no reload.',
                      heading)
        plan = (REPO / 'docs/plans/2026-12-25-haiku-contingency.md').read_text(encoding='utf-8')
        part_4 = plan.split('\n## Part 4: Automatic restart after a rate limit\n')[1].split('\n## ')[0]
        self.assertIn('-> clear the hold, resume the city, reload once', part_4)
        self.assertIn('After a `gc resume` that succeeded, run `gc reload` once.', part_4)
        self.assertIn('The plan does not ask for these.', rules)
        self.assertIn('can only leave a hold with the owner, never resume one the plan keeps held', rules)
        for rule in ('Only a hold of class `cli_exit_failure` or `worker_wall_time_exceeded`, alone,',
                     'is left to the next pass',
                     'first seen more than 15 minutes after the guard recorded it',
                     '`STATE_DIR/same-account-PROVIDER`',
                     'The first look at a stop is saved before quota is read',
                     'Every quota window must have a reset still to come',
                     'a time overrun of another provider\'s CLI goes to the owner on `cli`',
                     'A run under another `--provider` hands it to the owner',
                     'share one budget of two resumes',
                     'A failed or interrupted resume keeps its count and is never repeated',
                     'A handover to the owner is final',
                     'present again after the script finished with it',
                     'While `STATE_DIR/pause` exists the script clears and resumes nothing',
                     'no usable answer for 15 minutes, the owner is told once'):
            self.assertIn(rule, rules)


if __name__ == '__main__':
    unittest.main()
