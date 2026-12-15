import importlib.util
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

_REPO = Path(__file__).resolve().parents[2]
_PROBE = _REPO / 'infra/operator/live-stopped-preflight-probe.py'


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

    def test_open_non_root_bead_refuses(self):
        self.beads[1]['status'] = 'open'
        with self.assertRaisesRegex(ValueError, 'nonclosed bead'):
            self.observe()

    def test_duplicate_json_member_refuses(self):
        with patch.object(self.probe, 'cli', return_value=b'{"sessions":[],"sessions":[]}'):
            with self.assertRaisesRegex(ValueError, 'duplicate JSON member'):
                self.probe.collect_store()


class LayoutAndJournalTests(unittest.TestCase):
    def setUp(self):
        self.probe = load_probe()

    def test_migrated_checks_unmanaged_files_and_guarded_checks_both(self):
        with TemporaryDirectory() as root:
            city = Path(root).resolve()
            pack = city / 'pack.toml'
            config = city / 'city.toml'
            pack.write_text('original pack')
            config.write_text('original config')
            prior = {'protected': {p.name: self.probe.file_entry(p) for p in [pack, config]}}
            with patch.object(self.probe, 'city', city):
                pack.write_text('migrated pack')
                with self.assertRaisesRegex(ValueError, 'guarded preimage differs: pack.toml'):
                    self.probe.verify_protected(prior, 'guarded')
                self.probe.verify_protected(prior, 'migrated')
                config.write_text('changed config')
                with self.assertRaisesRegex(ValueError, 'guarded preimage differs: city.toml'):
                    self.probe.verify_protected(prior, 'migrated')

    def test_unknown_layout_refuses(self):
        with self.assertRaisesRegex(ValueError, 'unknown protected layout'):
            self.probe.verify_protected({'protected': {}}, 'partial')


if __name__ == '__main__':
    unittest.main()