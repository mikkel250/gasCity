import importlib.util
import unittest
from pathlib import Path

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


if __name__ == '__main__':
    unittest.main()