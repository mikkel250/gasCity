import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_REPO = Path(__file__).resolve().parents[2]
_POSTCHECK = _REPO / 'infra/operator/live-stopped-preflight-postcheck.py'
_PROJECTOR = _REPO / 'infra/option-c/suspended-event-project.py'


def load_postcheck():
    spec = importlib.util.spec_from_file_location('live_stopped_preflight_postcheck', _POSTCHECK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PostcheckExitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_postcheck()
        cls.projector = _PROJECTOR.read_text()

    def _prior(self):
      return {
          'protected': {},
          'bootstrap': {'sha256': 'a', 'meta': {'uid': 0, 'gid': 0, 'mode': 0o644, 'mtime_ns': 0}},
          'suspension': {'sha256': 'b', 'meta': {'uid': 0, 'gid': 0, 'mode': 0o644, 'mtime_ns': 0}},
          'installation_config': {'sha256': 'c', 'meta': {'uid': 0, 'gid': 0, 'mode': 0o644, 'mtime_ns': 0}},
          'journal': {'records': 0, 'sha256': 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'},
          'expected_events': [{'seq': 11, 'type': 'controller.started'},
                              {'seq': 12, 'type': 'storage.binding.not_configured'}],
          'journal_anchor': 10,
          'journal_observed_head': 12,
        }

    def test_file_entry_rejects_symlinked_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / 'real'
            target.mkdir()
            (target / 'file').write_text('x\n')
            link = root / 'link'
            link.symlink_to(target)
            with self.assertRaises(ValueError):
                self.mod.file_entry(link / 'file')

    def test_exits_nonzero_when_preimage_drifts(self):
        exits = []

        def capture_exit(code=0):
            exits.append(code)
            raise SystemExit(code)

        with mock.patch.object(sys, 'stdin', io.StringIO(json.dumps(self._prior()))), \
             mock.patch.object(sys, 'stdout', io.StringIO()), \
             mock.patch.object(sys, 'argv', ['postcheck.py', self.projector]), \
             mock.patch.object(sys, 'exit', capture_exit), \
             mock.patch.object(self.mod, 'file_entry', return_value={'sha256': 'drift', 'meta': {}}), \
             mock.patch.object(self.mod, 'project_journal', return_value=[]):
            with self.assertRaises(SystemExit):
                self.mod.main()
        self.assertEqual(exits, [1])

    def test_project_journal_rejects_tail_mismatch(self):
        collect = load_collect_from_projector()
        prior = self._prior()
        with tempfile.TemporaryDirectory() as tmp:
            city_root = Path(tmp) / 'city'
            gc = city_root / '.gc'
            gc.mkdir(parents=True)
            (gc / 'events.jsonl').write_text(
                '{"seq":10,"type":"x"}\n{"seq":11,"type":"controller.started"}\n'
            )
            with mock.patch.object(self.mod, 'city', city_root):
                with self.assertRaises(ValueError):
                    self.mod.project_journal(prior, 10, 12, collect)


def load_collect_from_projector():
    spec = importlib.util.spec_from_file_location('suspended_event_project', _PROJECTOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.collect


if __name__ == '__main__':
    unittest.main()