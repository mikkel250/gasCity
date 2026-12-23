#!/usr/bin/env python3
"""Focused regression tests for Lane B probe evidence and cleanup."""
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from contextlib import redirect_stdout
from io import StringIO
import json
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
FIXTURE = Path(__file__).parent / 'catalog-batch/lane-b-fixture'
fixture_loader = SourceFileLoader('lane_b_fixture', str(FIXTURE))
fixture_spec = spec_from_loader(fixture_loader.name, fixture_loader)
fixture = module_from_spec(fixture_spec)
fixture_loader.exec_module(fixture)


class FixtureExitTests(unittest.TestCase):
    @patch.object(fixture.os, 'waitpid', side_effect=[(42, 7 << 8), ChildProcessError])
    def test_reaper_preserves_nonzero_worker_exit(self, waitpid):
        failures = []
        self.assertTrue(fixture.reap_all(failures))
        self.assertEqual(failures, [7])
        self.assertEqual(waitpid.call_count, 2)

    def test_signal_exit_maps_to_shell_status(self):
        self.assertEqual(fixture.child_exit_code(fixture.signal.SIGTERM), 128 + fixture.signal.SIGTERM)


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
        with self.assertRaises(probes.Failure) as failure:
            probe.verify_deliberate_failure_then_pass({'attempt': 'attempt-1'})
        self.assertIn('deliberate failure', str(failure.exception))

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
        with self.assertRaises(probes.Failure) as failure:
            probe.elapsed_to_verdict({'at': 1.0})
        self.assertIn('without a recorded gate verdict', str(failure.exception))

    @patch.object(probes.subprocess, 'run')
    def test_name_conflict_does_not_remove_unowned_container(self, run):
        probe = self.probe()
        run.return_value = subprocess.CompletedProcess([], 0, stdout='foreign-owner\n', stderr='')
        self.assertIsNone(probe.remove())
        run.assert_called_once_with(
            ['docker', 'inspect', '-f', '{{index .Config.Labels "io.gascity.lane-b-probe-owner"}}', probe.run_id],
            capture_output=True, text=True, timeout=15,
        )

    @patch.object(probes, 'sleep')
    @patch.object(probes.subprocess, 'run')
    def test_missing_container_is_reconciled_before_accepting_absence(self, run, sleep):
        probe = self.probe()
        run.return_value = subprocess.CompletedProcess([], 1, stdout='', stderr='Error: No such object')
        self.assertIsNone(probe.remove())
        self.assertEqual(run.call_count, 11)
        self.assertEqual(sleep.call_count, 10)

    @patch.object(probes.subprocess, 'run')
    def test_inspection_failure_is_returned_for_result_reporting(self, run):
        probe = self.probe()
        run.return_value = subprocess.CompletedProcess([], 1, stdout='', stderr='Docker daemon unavailable')
        self.assertEqual(probe.remove(), 'could not inspect possible probe container: Docker daemon unavailable')

    def test_cleanup_failure_preserves_probe_failure_reason(self):
        probe = self.probe()
        probe.case = 'p1'
        probe.start = lambda *_: None
        probe.cook = lambda: None
        probe.p1 = lambda: probes.require(False, 'attempt was charged')
        probe.observations = lambda: []
        probe.remove = lambda: 'Docker rm failed'
        with redirect_stdout(StringIO()):
            verdict = probe.run('image', Path('formula'))
        result = json.loads(probe.evidence.read_text().splitlines()[-1])
        self.assertEqual(verdict, 'fail')
        self.assertEqual(result['verdict'], 'fail')
        self.assertIn('attempt was charged', result['reason'])
        self.assertIn('Docker rm failed', result['reason'])

    def test_cleanup_failure_downgrades_pass_to_inconclusive(self):
        probe = self.probe()
        probe.case = 'p1'
        probe.start = lambda *_: None
        probe.cook = lambda: None
        probe.p1 = lambda: 'probe passed'
        probe.observations = lambda: []
        probe.remove = lambda: 'Docker rm failed'
        with redirect_stdout(StringIO()):
            verdict = probe.run('image', Path('formula'))
        result = json.loads(probe.evidence.read_text().splitlines()[-1])
        self.assertEqual(verdict, 'inconclusive')
        self.assertEqual(result['verdict'], 'inconclusive')
        self.assertIn('probe passed', result['reason'])
        self.assertIn('Docker rm failed', result['reason'])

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
