"""A real host lock and SIGKILL across ticks. Git fetches only from a throwaway local remote."""
import json
import plistlib
from pathlib import Path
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
        executable, _, script, action = job['ProgramArguments']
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

    def test_docker_down_on_wake_preserves_due_run_and_checks_billing_before_merge(self):
        self.invoke(*self.first)
        self.invoke('tick', mode='checks-pending', status=75)
        before = self.run_state()
        self.invoke('tick', mode='docker-down', status=75)
        self.assertEqual(self.run_state(), before)
        self.invoke('tick', mode='paid', status=1)
        self.assertIn('pay-as-you-go', self.run_state()['summary']['reason'])
        self.assertEqual(self.events().count('read-pr '), 1)
        self.assertNotIn('merge ', self.events())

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
