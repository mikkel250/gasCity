"""A real host lock and SIGKILL across ticks. Git fetches only from a throwaway local remote."""
import fcntl
import json
import plistlib
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import unittest

from infra.tests import test_factory_run as host


class TickTests(unittest.TestCase):
    prepare = host.FactoryRunTests.prepare
    git = host.FactoryRunTests.git
    advance = host.FactoryRunTests.advance

    def setUp(self):
        self.prepare()
        self.env['CLOCK'] = '1798848000'
        self.first = ['queue', 'add', *self.new[1:], '--merge']
        self.second = ['queue', 'add', *self.new[1:-2]]

    def invoke(self, *args, mode='', status=0):
        result = subprocess.run([sys.executable, '-IBc', host.FAKE_COMMAND, *args], cwd=host.ROOT,
                                env=dict(self.env, SCENARIO=mode), capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        self.assertNotIn('NOT_FOR_LOGS', result.stdout + result.stderr)
        return result.stdout + result.stderr

    def events(self):
        path = self.home / 'calls'
        return path.read_text().splitlines() if path.exists() else []

    def queue(self):
        return json.loads((self.root / 'queue.json').read_bytes())

    def run_state(self, index=0):
        return json.loads((self.root / self.queue()[index]['id'] / 'run.json').read_bytes())

    def test_launch_agent_at_login_every_five_minutes_with_explicit_paths(self):
        data = (host.ROOT / 'infra/operator/factory-run.plist.example').read_bytes()
        job = plistlib.loads(data.replace(b'/ABSOLUTE/HOME', b'/Users/operator'))
        self.assertTrue(job['RunAtLoad'])
        self.assertEqual(job['StartInterval'], 300)
        awake, idle, executable, _, script, action = job['ProgramArguments']
        self.assertEqual((awake, idle), ('/usr/bin/caffeinate', '-i'))  # No idle sleep in the middle of a batch.
        self.assertEqual(action, 'tick')
        self.assertEqual(script, job['WorkingDirectory'] + '/infra/operator/factory-run')
        paths = job['EnvironmentVariables']['PATH'].split(':')
        self.assertIn(str(Path(executable).parent), paths)
        self.assertIn('/Users/operator/.local/bin', paths)
        self.assertIn('/usr/local/bin', paths)
        self.assertTrue(all(Path(path).is_absolute() for path in paths))

    def test_idle_overlap_and_manual_run_share_lock(self):
        self.invoke('tick')
        self.assertEqual(self.events(), [])
        self.invoke(*self.first)
        with subprocess.Popen([sys.executable, '-IBc', host.FAKE_COMMAND, 'tick'], cwd=host.ROOT,
                              env=dict(self.env, SCENARIO='hold-tick'), text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as active:
            try:
                self.assertEqual(active.stdout.readline(), 'locked\n')
                self.invoke('tick')
                self.assertIn('active', self.invoke(*self.new, status=1))
                self.assertEqual(self.events(), ['queued ', 'info '])
                self.assertIn('Already queued', self.invoke(*self.first))
                self.assertIn(self.queue()[0]['id'], self.invoke('queue', 'show'))
            finally:
                _, errors = active.communicate('continue\n', timeout=15)
            self.assertEqual(active.returncode, 0, errors)
        self.assertEqual(self.events().count('merge '), 1)

    def test_docker_down_no_try_then_wake(self):
        self.invoke(*self.first)
        for _ in range(5):
            self.invoke('tick', mode='docker-down', status=75)
        self.assertEqual(self.events().count('open '), 5)
        self.assertLessEqual(self.events().count('info '), 50)
        self.assertEqual(self.events().count('notify '), 1)
        self.assertNotIn('registered ', self.events())
        self.invoke('tick')
        self.assertEqual(self.run_state()['summary']['outcome'], 'merged')

    def test_no_spec_or_option_drift_and_queue_stops_for_person(self):
        path = self.home / 'spec-copy.md'
        path.write_bytes(Path(self.new[4]).read_bytes())
        self.first[5] = str(path)
        self.invoke(*self.first)
        self.invoke(*self.second)
        path.write_text('changed')
        shown = self.invoke('queue', 'show')
        self.assertLess(shown.index(self.queue()[0]['id']), shown.index(self.queue()[1]['id']))
        self.invoke('tick', mode='blocked', status=1)
        self.assertEqual(self.run_state()['profile'], 'auto-pilot-v1')
        self.assertEqual(self.run_state()['summary']['outcome'], 'fail')
        self.assertEqual(self.run_state()['spec_sha256'], host.digest(Path(self.new[4])))
        for _ in range(2):
            self.invoke('tick')
        self.assertEqual(self.events().count('notify '), 1)
        self.assertEqual(self.events().count('registered '), 1)
        self.assertEqual(self.events().count('info '), 1)

    def test_no_later_base_or_automatic_haiku_and_no_tampered_copy(self):
        self.assertIn('--base', self.invoke(*self.second, status=1))
        self.invoke(*self.first)
        self.assertIn('--base', self.invoke(*self.first[:-1], status=1))
        item, = self.queue()
        self.assertEqual(item['options']['profile'], 'auto-pilot-v1')
        item['spec'] += 'changed'
        (self.root / 'queue.json').write_text(json.dumps([item]))
        self.assertIn('hash mismatch', self.invoke('tick', status=1))
        self.assertNotIn('seed ', self.events())

    def test_kills_adding_registering_publishing_merging_and_advancing(self):
        self.fake_remote()
        self.invoke(*self.first, mode='kill-before-queued', status=-signal.SIGKILL)
        self.assertFalse((self.root / 'queue.json').exists())
        self.invoke(*self.first, mode='kill-queued', status=-signal.SIGKILL)
        self.invoke(*self.first)  # Lost acknowledgement of the append.
        self.invoke(*self.second)
        self.assertEqual(len(self.queue()), 2)
        first_id = self.queue()[0]['id']
        for step in ('before-registered', 'registered', 'publish', 'merge', 'sync-fork', 'completed'):
            self.invoke('tick', mode='kill-' + step, status=-signal.SIGKILL)
            self.assertEqual(first_id, self.queue()[0]['id'])
        self.assertEqual(self.events().count('create '), 1)
        self.assertEqual(self.events().count('merge '), 1)
        self.assertEqual(self.run_state()['summary']['merge_commit'], self.commit)
        (self.home / 'base').write_text(self.commit)
        self.invoke('tick', mode='kill-fetch', status=-signal.SIGKILL)
        self.invoke('tick')
        self.assertEqual(self.run_state(1)['base'], self.commit)
        self.assertEqual(self.run_state(1)['summary']['outcome'], 'ready to publish')
        self.assertEqual(self.events().count('fetch ' + self.commit), 2)
        repo = self.root / self.queue()[1]['id'] / 'fetch-base.2/base.git'
        self.assertEqual(self.git('-C', str(repo), 'rev-parse', '--verify', self.commit + '^{commit}'), self.commit)
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.new[-1])
        self.assertEqual(self.events().count('registered '), 2)
        self.assertEqual(self.events().count('seed '), 2)

    def fake_remote(self, *, wrong_parents=False):
        self.env.update(GIT_AUTHOR_NAME='Tester', GIT_AUTHOR_EMAIL='t@example.invalid',
                        GIT_COMMITTER_NAME='Tester', GIT_COMMITTER_EMAIL='t@example.invalid')
        self.git('clone', '--quiet', '--bare', '.', 'upstream.git')
        tree = self.git('rev-parse', 'HEAD^{tree}')
        head = self.git('--git-dir=upstream.git', 'commit-tree', tree, '-p', self.new[-1], '-m', 'candidate')
        first, second = (head, self.new[-1]) if wrong_parents else (self.new[-1], head)
        self.commit = self.git('--git-dir=upstream.git', 'commit-tree', tree, '-p', first, '-p', second, '-m', 'merge')
        self.git('--git-dir=upstream.git', 'update-ref', 'refs/heads/main', self.commit)
        self.env['FAKE_MERGE'] = ' '.join((self.commit, head, tree))

    def test_wrong_local_parents_stop_before_second_seed(self):
        self.fake_remote(wrong_parents=True)
        self.invoke(*self.first)
        self.invoke(*self.second)
        self.invoke('tick')
        self.assertIn('local merge does not match', self.invoke('tick', status=1))
        self.assertEqual(self.events().count('fetch ' + self.commit), 1)
        self.assertEqual(self.events().count('seed '), 1)

    def test_inconsistent_previous_receipt_stops_before_fetch(self):
        self.fake_remote()
        self.invoke(*self.first)
        self.invoke(*self.second)
        self.invoke('tick')
        path = self.root / self.queue()[0]['id'] / 'run.json'
        data = self.run_state()
        data['base'] = 'a' * 40
        path.write_text(json.dumps(data))
        self.assertIn('invalid previous merge', self.invoke('tick', status=1))
        self.assertNotIn('fetch ' + self.commit, self.events())
        self.assertEqual(self.events().count('seed '), 1)

    def test_corrupt_run_cannot_restart_a_completed_item(self):
        self.invoke(*self.first)
        self.invoke('tick')
        path = self.root / self.queue()[0]['id'] / 'run.json'
        path.write_text('null')
        self.assertIn('unreadable', self.invoke('tick', status=1))
        self.assertEqual(self.events().count('registered '), 1)
        self.assertEqual(self.events().count('create '), 1)

    def test_manual_pause_due_after_reboot_and_overage_on_wake(self):
        self.env['TEST_HAIKU'] = '1'
        self.invoke(*self.new, '--profile', 'haiku-pilot-v1', mode='limit', status=75)
        before = self.events()
        self.invoke('tick')
        self.assertEqual(before, self.events())
        self.advance()
        self.invoke('tick', mode='paid', status=1)
        self.invoke('tick')
        self.assertEqual(self.events().count('notify '), 1)
        self.assertNotIn('plan ', self.events())

    def test_docker_down_on_wake_preserves_due_run_and_merge_ignores_billing(self):
        self.invoke(*self.first)
        self.invoke('tick', mode='checks-pending', status=75)
        before = self.run_state()
        self.invoke('tick', mode='docker-down', status=75)
        self.assertEqual(self.run_state(), before)
        self.invoke('tick', mode='paid')
        self.assertEqual(self.run_state()['summary']['outcome'], 'merged')
        self.assertEqual(self.events().count('read-pr '), 2)

    def standalone(self):
        queued = [item['id'] for item in self.queue()] if (self.root / 'queue.json').exists() else []
        path, = (p for p in self.root.glob('*/run.json') if p.parent.name not in queued)
        return path, json.loads(path.read_bytes())

    def test_queue_waits_for_an_unfinished_standalone_run(self):
        for haiku, mode, status in ((True, 'plan-limit', 75), (False, 'interrupt-wait', 1)):
            with self.subTest(mode=mode):
                self.setUp()
                if haiku:
                    self.env['TEST_HAIKU'] = '1'
                    self.new += ['--profile', 'haiku-pilot-v1']
                self.invoke(*self.new, '--merge', mode=mode, status=status)
                self.invoke(*self.first, *self.new[7:])
                for _ in range(2):
                    self.assertIn('Queue waits for run', self.invoke('tick'))
                self.assertFalse((self.root / self.queue()[0]['id']).exists())
                path, _ = self.standalone()
                self.advance()
                self.invoke(*(['tick'] if haiku else ['resume', path.parent.name]))
                self.assertEqual(self.standalone()[1]['summary']['outcome'], 'merged')
                (self.home / 'merged').unlink()  # The fake host has one PR.
                (self.home / 'pr').unlink()
                self.invoke('tick')
                self.assertEqual(self.run_state()['summary']['outcome'], 'merged')

    def test_one_unfinished_run_at_a_time(self):
        self.env['TEST_HAIKU'] = '1'
        haiku = ['--profile', 'haiku-pilot-v1']
        self.invoke(*self.first, *haiku)
        self.invoke('tick', mode='plan-limit', status=75)
        before = self.events()
        self.assertIn('is unfinished', self.invoke(*self.new, *haiku, status=1))
        self.assertEqual(self.events(), before)
        self.assertEqual(len(list(self.root.glob('*/run.json'))), 1)
        self.advance()
        self.invoke('tick')
        self.assertEqual(self.run_state()['summary']['outcome'], 'merged')

    def test_resume_refuses_while_another_run_is_unfinished(self):
        self.invoke(*self.new, mode='blocked', status=1)
        path, _ = self.standalone()
        self.invoke(*self.first)
        self.invoke('tick', mode='interrupt-wait', status=1)
        self.assertIn('is unfinished', self.invoke('resume', path.parent.name, status=1))

    def test_parked_run_frees_the_factory_and_can_be_resumed(self):
        self.env['TEST_HAIKU'] = '1'
        self.invoke(*self.new, '--profile', 'haiku-pilot-v1', '--merge', mode='plan-limit', status=75)
        path, _ = self.standalone()
        self.invoke('park', path.parent.name)
        self.advance()
        self.invoke('tick')  # It no longer wakes by itself.
        self.assertEqual(self.standalone()[1]['summary']['outcome'], 'parked')
        self.assertIn('only a paused', self.invoke('park', path.parent.name, status=1))
        self.invoke('resume', path.parent.name)
        self.assertEqual(self.standalone()[1]['summary']['outcome'], 'merged')

    def test_a_batch_with_an_unread_result_cannot_be_parked(self):
        self.invoke(*self.new, '--merge', mode='interrupt-wait', status=1)
        path, _ = self.standalone()
        before = self.events()
        self.assertIn('finished batch', self.invoke('park', path.parent.name, status=1))
        self.assertEqual(self.events(), before)
        self.invoke('resume', path.parent.name)
        data = self.standalone()[1]
        self.assertEqual(data['summary']['outcome'], 'merged')
        self.assertEqual([t['outcome'] for t in data['tries'] if t['step'] == 'launch'], ['pass'])

    def test_a_possible_merge_cannot_be_parked(self):
        self.invoke(*self.first)
        self.invoke('tick', mode='lost-response', status=1)
        self.assertIn('may have merged', self.invoke('park', self.queue()[0]['id'], status=1))

    def test_finished_or_failed_standalone_run_does_not_hold_the_queue(self):
        self.invoke(*self.new, mode='blocked', status=1)
        self.invoke(*self.first)
        self.invoke('tick')
        self.assertEqual(self.run_state()['summary']['outcome'], 'merged')

    def test_runs_from_before_tick_are_left_alone(self):
        self.invoke(*self.new, mode='kill-plan', status=-signal.SIGKILL)
        path, = self.root.glob('*/run.json')
        data = json.loads(path.read_bytes())
        del data['automatic']
        path.write_text(json.dumps(data))
        before = self.events()
        self.invoke('tick')
        self.assertEqual(self.events(), before)

    def test_queue_item_waits_for_another_factory_with_one_notice(self):
        self.invoke(*self.first)
        for _ in range(3):
            self.invoke('tick', mode='busy', status=75)
        self.assertEqual(self.events().count('notify '), 1)
        self.assertEqual(self.run_state()['summary']['outcome'], 'paused')
        self.invoke('tick')
        self.assertEqual(self.run_state()['summary']['outcome'], 'merged')

    def test_clear_drops_a_failed_queue_and_accepts_a_new_base(self):
        self.assertIn('empty', self.invoke('queue', 'clear'))
        self.invoke(*self.first)
        self.invoke(*self.second)
        self.invoke('tick', mode='blocked', status=1)
        old, saved = self.queue(), (self.root / 'queue.json').read_bytes()
        self.assertIn('--base', self.invoke(*self.first[:-1], '--profile', 'haiku-pilot-v1', status=1))
        said = self.invoke('queue', 'clear')
        for item in old:
            self.assertIn(item['id'], said)
        self.assertFalse((self.root / 'queue.json').exists())
        kept, = self.root.glob('queue-2*.json')
        self.assertEqual(kept.read_bytes(), saved)
        self.assertTrue((self.root / old[0]['id'] / 'run.json').exists())
        self.invoke(*self.first)
        self.invoke('tick')
        self.assertEqual(self.run_state()['summary']['outcome'], 'merged')

    def test_clear_refuses_while_a_run_is_active_or_unfinished(self):
        self.invoke(*self.first)
        with subprocess.Popen([sys.executable, '-IBc', host.FAKE_COMMAND, 'tick'], cwd=host.ROOT,
                              env=dict(self.env, SCENARIO='hold-tick'), text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as active:
            try:
                self.assertEqual(active.stdout.readline(), 'locked\n')
                self.assertIn('active', self.invoke('queue', 'clear', status=1))
            finally:
                active.communicate('continue\n', timeout=15)
        self.setUp()
        self.invoke(*self.first)
        self.invoke('tick', mode='interrupt-wait', status=1)
        self.assertIn('unfinished', self.invoke('queue', 'clear', status=1))
        self.assertEqual(len(self.queue()), 1)
        # An add in progress also holds it off.
        self.invoke('resume', self.queue()[0]['id'])
        with (self.root / 'queue.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaises(subprocess.TimeoutExpired):
                subprocess.run([sys.executable, '-IBc', host.FAKE_COMMAND, 'queue', 'clear'], cwd=host.ROOT,
                               env=dict(self.env, SCENARIO=''), capture_output=True, timeout=3)
        self.assertEqual(len(self.queue()), 1)

    def test_merged_queue_accepts_a_new_base_without_clearing(self):
        self.invoke(*self.first)
        self.invoke('tick')
        (self.home / 'merged').unlink()
        (self.home / 'pr').unlink()
        self.git('-c', 'user.name=Tester', '-c', 'user.email=t@example.invalid', 'commit', '-q', '--allow-empty', '-m', 'x')
        base = self.git('rev-parse', 'HEAD')
        (self.home / 'base').write_text(base)
        again = [base if arg == self.new[-1] else arg for arg in self.first]
        self.invoke(*again)
        self.assertIn('--base', self.invoke(*again[:-2], base[::-1], '--merge', status=1))  # One is now unmerged.
        self.invoke('tick')
        self.assertEqual(self.run_state(1)['base'], base)
        self.assertNotIn('parent', self.run_state(1))
        self.assertEqual(self.run_state(1)['summary']['outcome'], 'merged')

    def test_checks_pending_for_an_hour_notifies_once_and_stops_retrying(self):
        self.invoke(*self.first)
        self.invoke('tick', mode='checks-pending', status=75)
        self.assertNotIn('notify ', self.events())
        path = self.root / self.queue()[0]['id'] / 'run.json'
        data = self.run_state()
        data['tries'][-1]['start'] = '2026-01-01T00:00:00+00:00'
        path.write_text(json.dumps(data))
        self.invoke('tick', mode='checks-pending', status=1)
        calls = self.events()
        self.assertEqual(calls.count('notify '), 1)
        self.invoke('tick', mode='checks-pending')
        self.assertEqual(self.events(), calls)
        self.invoke('resume', self.queue()[0]['id'])
        self.assertEqual(self.run_state()['summary']['outcome'], 'merged')

    def test_tick_error_shows_its_reason_and_notifies_once_per_incident(self):
        bad = self.root / 'stop-percent.json'
        self.invoke('tick')
        for count in (1, 2):
            bad.write_text('[]')
            for _ in range(2):
                self.assertIn('expected an object of stop percentages', self.invoke('tick', status=1))
            self.assertEqual(self.events().count('notify '), count)
            bad.unlink()
            self.invoke('tick')
        bad.write_text('[]')
        self.invoke('tick', status=1)
        bad.unlink()
        (self.root / 'queue.json').write_text('[null]')  # A different error before any recovery.
        self.assertIn('invalid queue.json', self.invoke('tick', status=1))
        self.assertEqual(self.events().count('notify '), 4)

    def test_unexpected_tick_error_names_its_place_without_secrets(self):
        self.invoke(*self.first)
        item, = self.queue()
        item['options']['repo'] = None
        del item['spec']
        (self.root / 'queue.json').write_text(json.dumps([item]))
        for _ in range(2):
            said = self.invoke('tick', status=1)
            self.assertRegex(said, r"KeyError at factory_queue\.py:\d+: 'spec'")
        self.assertEqual(self.events().count('notify '), 1)
        secret = runpy.run_path(str(host.ROOT / 'infra/operator/factory-run'))['SECRET']
        text = secret.sub('[masked]', 'x sk-ant-oat01-a_b-c ghp_abc1 github_pat_a1_b2 someone@example.invalid y')
        self.assertEqual(text, 'x [masked] [masked] [masked] [masked] y')

    def test_undelivered_notices_are_retried(self):
        self.env['NOTIFY_FAILS'] = '1'
        self.invoke(*self.first)
        self.invoke('tick', mode='blocked', status=1)
        self.invoke('tick')
        self.assertEqual(self.events().count('notify '), 2)
        del self.env['NOTIFY_FAILS']
        self.invoke('tick')
        self.invoke('tick')
        self.assertEqual(self.events().count('notify '), 3)

    def test_docker_notice_survives_a_kill_and_returns_after_recovery(self):
        self.invoke(*self.first)
        (self.root / 'docker-failures.json').write_text('3')  # Killed after saving the count, before the notice.
        for _ in range(2):
            self.invoke('tick', mode='docker-down', status=75)
        self.assertEqual(self.events().count('notify '), 1)
        self.invoke('tick', mode='checks-pending', status=75)
        for _ in range(4):
            self.invoke('tick', mode='docker-down', status=75)
        self.assertEqual(self.events().count('notify '), 2)

    def test_failed_login_removal_is_retried_by_tick(self):
        self.env.update(TEST_HAIKU='1', RM_FAILS='1')
        self.invoke(*self.first, '--profile', 'haiku-pilot-v1')
        for _ in range(2):
            self.assertIn('could not be removed', self.invoke('tick', mode='plan-paid', status=1))
        self.assertEqual(self.events().count('notify '), 1)
        self.assertNotIn('summary', self.run_state())
        del self.env['RM_FAILS']
        self.invoke('tick', status=1)
        self.assertEqual(self.run_state()['summary']['outcome'], 'fail')
        self.assertIn('overage', self.run_state()['summary']['reason'])
        self.assertFalse((self.home / 'login-container').exists())
        self.assertEqual(self.events().count('plan '), 1)

    def test_interrupted_merge_needs_one_notice_and_manual_readback(self):
        self.invoke(*self.first)
        self.invoke('tick', mode='lost-response', status=1)
        self.assertEqual(self.events().count('notify '), 1)
        self.invoke('tick')
        self.assertEqual(self.events().count('notify '), 1)
        self.invoke('resume', self.queue()[0]['id'])
        self.assertEqual(self.events().count('merge '), 1)
        self.assertEqual(self.run_state()['summary']['outcome'], 'merged')

    def test_kill_on_planner_pause_honors_until_and_does_not_spend_try(self):
        self.env.update(TEST_HAIKU='1', KILL_AT='pause-running')
        self.invoke(*self.first, '--profile', 'haiku-pilot-v1')
        self.invoke('tick', mode='plan-limit', status=-signal.SIGKILL)
        del self.env['KILL_AT']
        self.invoke('tick', status=75)
        self.assertEqual(self.run_state()['summary']['until'], '2027-01-02T00:10:00Z')
        before = self.events()
        self.advance(599)
        self.invoke('tick')
        self.assertEqual(self.events(), before)
        self.advance(1)
        self.invoke('tick')
        self.assertEqual(self.run_state()['summary']['outcome'], 'merged')
        self.assertEqual([t['outcome'] for t in self.run_state()['tries'] if t['step'] == 'plan'], ['paused', 'pass'])

    def test_kill_before_pause_cleanup_settles_then_idle_until_due(self):
        self.env['TEST_HAIKU'] = '1'
        self.invoke(*self.first, '--profile', 'haiku-pilot-v1')
        self.env['KILL_AT'] = 'pause-paused'
        self.invoke('tick', mode='batch-limit', status=-signal.SIGKILL)
        del self.env['KILL_AT']
        self.invoke('tick', status=75)
        self.assertFalse((self.home / 'city').exists())
        self.assertEqual(self.run_state()['summary']['outcome'], 'paused')
        calls = self.events()
        self.invoke('tick')
        self.assertEqual(calls, self.events())

    def test_kill_at_each_pause_transition_preserves_limit_and_relaunches_once(self):
        for point in ('pause-running', 'worker-log', 'report', 'pause-paused', 'down', 'pause-summary'):
            with self.subTest(point=point):
                self.setUp()
                self.env['TEST_HAIKU'] = '1'
                self.invoke(*self.first, '--profile', 'haiku-pilot-v1')
                self.env['KILL_AT'] = point
                self.invoke('tick', mode='batch-limit', status=-signal.SIGKILL)
                self.assertIn('limit', self.run_state()['tries'][-1])
                del self.env['KILL_AT']
                self.advance()
                self.invoke('tick')
                self.assertEqual(self.run_state()['summary']['outcome'], 'merged')
                self.assertEqual(self.events().count('merge '), 1)
                self.assertEqual(self.events().count('plan '), 1)
                self.assertEqual(len([s for s in self.events() if s.startswith('launch ')]), 2)
                self.assertNotIn('no_result', [t['outcome'] for t in self.run_state()['tries']])
