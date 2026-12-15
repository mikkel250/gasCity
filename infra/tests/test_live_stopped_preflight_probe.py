import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

_REPO = Path(__file__).resolve().parents[2]
_PROBE = _REPO / 'infra/operator/live-stopped-preflight-probe.py'
_PAIR = _REPO / 'infra/option-c/config-pair.py'


def load_probe():
    spec = importlib.util.spec_from_file_location('live_stopped_preflight_probe', _PROBE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class AllowedStderrTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.probe = load_probe()

    def test_bd_proxy_line_allowed(self):
        self.assertTrue(self.probe.allowed_stderr_line('gc bd: answering from the city store'))

    def test_tmux_cache_without_server_allowed(self):
        line = (
            '2026/12/13 22:49:35 tmux state cache: refresh failed in 2.135ms: '
            'runtime unavailable: liveness observation failed: no tmux server running'
        )
        self.assertTrue(self.probe.allowed_stderr_line(line))

    def test_unrelated_stderr_rejected(self):
        self.assertFalse(self.probe.allowed_stderr_line('cursor-guard: CLI exit 1'))

    def test_cli_failure_redacts_stdout(self):
        msg = self.probe._redact_cli_output(b'secret-bytes', b'err line\n')
        self.assertIn('stdout_bytes=12', msg)
        self.assertNotIn('secret', msg)
        self.assertNotIn('err line', msg)

    def test_sleeping_with_closed_flag_not_quiescent(self):
        self.assertFalse(self.probe.session_is_quiescent({'closed': True, 'state': 'sleeping'}))

    def test_closed_state_is_quiescent(self):
        self.assertTrue(self.probe.session_is_quiescent({'closed': True, 'state': 'closed'}))


class CliLifecycleTests(unittest.TestCase):
    child_code = ('import os, pathlib, sys, time; '
                  'pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(60)')

    def assert_child_gone(self, marker):
        child = int(marker.read_text())
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            return
        os.kill(child, signal.SIGKILL)
        self.fail('probe returned with its child still alive')

    def test_inner_timeout_kills_and_reaps_cli(self):
        probe = load_probe()
        with TemporaryDirectory() as tmp:
            marker = Path(tmp, 'pid')
            with self.assertRaises(subprocess.TimeoutExpired):
                probe.run_cli((sys.executable, '-c', self.child_code, str(marker)), timeout=1)
            self.assert_child_gone(marker)

    def test_term_to_probe_kills_and_reaps_cli(self):
        with TemporaryDirectory() as tmp:
            marker = Path(tmp, 'pid')
            call = 'import runpy, sys; runpy.run_path(sys.argv[1])["cli"]("fixture", *sys.argv[2:])'
            with subprocess.Popen([sys.executable, '-c', call, str(_PROBE),
                                   sys.executable, '-c', self.child_code, str(marker)]) as probe:
                try:
                    deadline = time.monotonic() + 5
                    while not marker.exists() and probe.poll() is None and time.monotonic() < deadline:
                        time.sleep(.02)
                    self.assertTrue(marker.exists(), 'probe did not spawn its CLI')
                    probe.terminate()
                    self.assertEqual(probe.wait(timeout=5), 128 + signal.SIGTERM)
                    self.assert_child_gone(marker)
                finally:
                    if probe.poll() is None:
                        probe.kill()


class StoreDigestTests(unittest.TestCase):
    def setUp(self):
        self.probe = load_probe()
        self.sessions = []
        self.beads = [
            {'id': 'ff-root', 'status': 'closed', 'metadata': {'gc.kind': 'workflow'}},
            {'id': 'ff-child', 'status': 'closed', 'title': 'Original'},
        ]

    def observe(self):
        replies = [json.dumps({'sessions': self.sessions}).encode(), json.dumps(self.beads).encode()]
        with patch.object(self.probe, 'cli', side_effect=replies):
            return self.probe.collect_store()[1]

    def test_closed_non_root_change_is_detected_without_count_or_root_changes(self):
        original = self.observe()
        self.beads[1]['title'] = 'Changed'
        changed = self.observe()
        self.assertEqual({k: v for k, v in original.items() if k != 'sha256'},
                         {k: v for k, v in changed.items() if k != 'sha256'})
        self.assertNotEqual(original['sha256'], changed['sha256'])

    def test_record_order_is_ignored_but_other_fields_are_preserved(self):
        original = self.observe()
        self.beads.reverse()
        self.assertEqual(original, self.observe())
        self.assertEqual(original['sessions'], 0)
        self.assertEqual(original['closed_beads'], 2)
        self.assertEqual(original['roots'], 1)

    def test_duplicate_id_refuses(self):
        self.beads.append({'id': 'ff-child', 'status': 'closed'})
        with self.assertRaisesRegex(ValueError, 'duplicate bead id'):
            self.observe()

    def test_non_quiescent_session_refuses_before_reading_beads(self):
        for state in ('sleeping', 'unrecognized'):
            with self.subTest(state=state):
                payload = {'sessions': [{'id': 'session-1', 'state': state, 'closed': True}]}
                with patch.object(self.probe, 'cli', return_value=json.dumps(payload).encode()) as cli:
                    with self.assertRaisesRegex(ValueError, 'active, sleeping or unclassified sessions'):
                        self.probe.collect_store()
                    cli.assert_called_once_with('session list', 'gc', '--city', str(self.probe.city),
                                                'session', 'list', '--state', 'all', '--json')

    def test_open_non_root_bead_refuses(self):
        self.beads[1]['status'] = 'open'
        with self.assertRaisesRegex(ValueError, 'nonclosed bead'):
            self.observe()

    def test_duplicate_json_member_refuses(self):
        with patch.object(self.probe, 'cli', return_value=b'{"sessions":[],"sessions":[]}'):
            with self.assertRaisesRegex(ValueError, 'duplicate JSON member'):
                self.probe.collect_store()


class RunReceiptTests(unittest.TestCase):
    def setUp(self):
        self.probe = load_probe()
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        runs = Path(root.name)
        runs_patch = patch.object(self.probe, 'runs', runs)
        emit_patch = patch.object(self.probe, 'emit')
        runs_patch.start()
        self.emit = emit_patch.start()
        self.addCleanup(runs_patch.stop)
        self.addCleanup(emit_patch.stop)
        self.lock = runs / 'launch.lock'
        self.lock.touch()
        self.run = runs / 'run-fixture'
        self.run.mkdir()
        (self.run / 'artifacts').mkdir()
        files = {'dispatch.json': '{"workflow_id":"fixture"}', 'manifest.json': '{}', 'artifacts/red.json': '{}'}
        for rel, content in files.items():
            (self.run / rel).write_text(content)
        self.prior = {'launch_lock': self.probe.file_entry(self.lock), 'runs': [
            {'run': self.run.name, 'kind': 'sling', 'root': 'fixture',
             'files': {rel: self.probe.file_entry(self.run / rel) for rel in files}}
        ]}

    def test_run_receipt_reports_lock_separately_for_legacy_prior(self):
        legacy = {'runs': self.prior['runs']}
        self.assertEqual(set(self.probe.observe_runs(legacy)), {self.run.name})
        self.assertEqual(self.emit.call_args.kwargs['launch_lock'], self.prior['launch_lock'])
        self.assertEqual(self.emit.call_args.kwargs['count'], 1)
        self.lock.unlink()
        self.probe.observe_runs(legacy)
        self.assertIsNone(self.emit.call_args.kwargs['launch_lock'])

    def test_changed_or_missing_launch_lock_refuses_with_frozen_prior(self):
        self.probe.observe_runs(self.prior)
        self.lock.write_text('changed')
        with self.assertRaisesRegex(ValueError, 'launch.lock differs'):
            self.probe.observe_runs(self.prior)
        self.lock.unlink()
        with self.assertRaisesRegex(ValueError, 'launch.lock differs'):
            self.probe.observe_runs(self.prior)
        self.prior['launch_lock'] = None
        self.probe.observe_runs(self.prior)
        self.lock.touch()
        with self.assertRaisesRegex(ValueError, 'launch.lock differs'):
            self.probe.observe_runs(self.prior)

    def test_dispatch_byte_drift_refuses_even_with_same_root(self):
        dispatch = self.run / 'dispatch.json'
        dispatch.write_text(dispatch.read_text() + '\n')
        with self.assertRaisesRegex(ValueError, 'run evidence changed in run-fixture/dispatch.json'):
            self.probe.observe_runs(self.prior)


class LayoutAndJournalTests(unittest.TestCase):
    def setUp(self):
        self.probe = load_probe()

    def test_migrated_checks_unmanaged_files_and_guarded_checks_both(self):
        managed = self.probe.load_managed_paths(_PAIR.read_text())
        with TemporaryDirectory() as root:
            city = Path(root).resolve()
            for rel in managed | {'city.toml'}:
                path = city / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('original')
            prior = {'protected': {rel: self.probe.file_entry(city / rel) for rel in managed | {'city.toml'}}}
            with patch.object(self.probe, 'city', city):
                (city / 'pack.toml').write_text('migrated pack')
                with self.assertRaisesRegex(ValueError, 'guarded preimage differs: pack.toml'):
                    self.probe.verify_protected(prior, 'guarded')
                with self.assertRaisesRegex(ValueError, 'managed paths missing'):
                    self.probe.verify_protected(prior, 'migrated')
                with self.assertRaisesRegex(ValueError, 'managed paths missing'):
                    self.probe.verify_protected(prior, 'migrated', managed | {'new-managed.toml'})
                self.assertEqual(self.probe.verify_protected(prior, 'migrated', managed), 1)
                (city / 'city.toml').write_text('changed config')
                with self.assertRaisesRegex(ValueError, 'guarded preimage differs: city.toml'):
                    self.probe.verify_protected(prior, 'migrated', managed)

    def test_unknown_layout_refuses(self):
        with self.assertRaisesRegex(ValueError, 'unknown protected layout'):
            self.probe.verify_protected({'protected': {}}, 'partial')


if __name__ == '__main__':
    unittest.main()