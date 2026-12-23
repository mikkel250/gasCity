#!/usr/bin/env python3
"""Focused regression tests for Lane B probe evidence and cleanup."""
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).parent / 'catalog-batch/lane-b-probes'
loader = SourceFileLoader('lane_b_probes', str(SCRIPT))
spec = spec_from_loader(loader.name, loader)
probes = module_from_spec(spec)
loader.exec_module(probes)


class ProbeEvidenceTests(unittest.TestCase):
    def probe(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return probes.Probe('p2-suspend', Path(temp.name))

    def test_p2_requires_deliberate_failure_before_passing_retry(self):
        probe = self.probe()
        probe.events = lambda kind: (
            [{'reply': {'bead_id': 'attempt-1'}}, {'reply': {'bead_id': 'attempt-2'}}]
            if kind == 'claim' else
            [{'attempt': 'attempt-2', 'iteration': 2, 'code': 0}]
        )
        with self.assertRaisesRegex(probes.Failure, 'deliberate failure'):
            probe.verify_deliberate_failure_then_pass({'attempt': 'attempt-1'})

    def test_p2_accepts_ordered_failure_then_pass_verdicts(self):
        probe = self.probe()
        probe.events = lambda kind: (
            [{'reply': {'bead_id': 'attempt-1'}}, {'reply': {'bead_id': 'attempt-2'}}]
            if kind == 'claim' else
            [{'attempt': 'attempt-1', 'iteration': 1, 'code': 1},
             {'attempt': 'attempt-2', 'iteration': 2, 'code': 0}]
        )
        probe.verify_deliberate_failure_then_pass({'attempt': 'attempt-1'})

    def test_p3_missing_verdict_is_reportable_failure(self):
        probe = self.probe()
        probe.events = lambda _kind: []
        with self.assertRaisesRegex(probes.Failure, 'without a recorded gate verdict'):
            probe.elapsed_to_verdict({'at': 1.0})

    @patch.object(probes.subprocess, 'run')
    def test_name_conflict_does_not_remove_unowned_container(self, run):
        probe = self.probe()
        run.return_value = subprocess.CompletedProcess([], 0, stdout='foreign-owner\n', stderr='')
        self.assertIsNone(probe.remove())
        run.assert_called_once_with(
            ['docker', 'inspect', '-f', '{{index .Config.Labels "io.gascity.lane-b-probe-owner"}}', probe.run_id],
            capture_output=True, text=True, timeout=15,
        )

    @patch.object(probes.subprocess, 'run')
    def test_cleanup_uses_captured_container_id(self, run):
        probe = self.probe()
        probe.container_id = 'container-id'
        run.return_value = subprocess.CompletedProcess([], 0, stdout='', stderr='')
        self.assertIsNone(probe.remove())
        run.assert_called_once_with(['docker', 'rm', '-f', 'container-id'],
                                    capture_output=True, text=True, timeout=40)


if __name__ == '__main__':
    unittest.main()
