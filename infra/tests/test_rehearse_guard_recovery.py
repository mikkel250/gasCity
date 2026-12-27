#!/usr/bin/env python3
"""Offline regressions for guard refusal evidence and container ownership."""
from contextlib import redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).with_name('rehearse-guard-recovery.py')
spec = spec_from_file_location('rehearse_guard_recovery', SCRIPT)
rehearsal = module_from_spec(spec)
spec.loader.exec_module(rehearsal)


class GuardRecoveryTests(unittest.TestCase):
    def run_rehearsal(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / 'runs.jsonl'
            args = ['rehearse-guard-recovery.py', '--image', 'offline-city', '--stop', 'refusal',
                    '--recover', 'reload', '--hold-seconds', '0', '--output', str(output)]
            with patch.object(rehearsal.sys, 'argv', args), redirect_stdout(StringIO()):
                status = rehearsal.main()
            return status, json.loads(output.read_text())

    def test_refusals_and_quarantine_during_hold_are_gated(self):
        for count, quarantined, reason in ((4, False, None), (5, False, '5 guard starts'),
                                           (4, True, 'the session was quarantined')):
            with self.subTest(count=count, quarantined=quarantined):
                city = rehearsal.City('offline-city', 'refusal', 0)
                stamp = '2026-12-27T00:00:00Z'
                open_bead = {'id': 'bead', 'status': 'open'}
                closed_bead = dict(open_bead, status='closed', metadata={
                    'gc.outcome': 'pass', 'gc.claimed_at': stamp,
                })
                recovered = False

                def exec_in_city(*args, **kwargs):
                    return f'{count}\n' if 'native-suspend.log' in args[-1] else 'run\n'

                def events(kind):
                    return [] if recovered and kind == 'city.suspended' else [{'ts': stamp}]

                def health():
                    if quarantined and not recovered:
                        return [{'startup_health_quarantined_until': '9999-12-31T23:59:59Z'}]
                    return []

                def recover(*_args):
                    nonlocal recovered
                    recovered = True

                with patch.object(rehearsal, 'City', return_value=city), \
                        patch.dict(rehearsal.RECOVERIES, reload=recover), \
                        patch.multiple(city, start=lambda: None, remove=lambda: None,
                                       x=exec_in_city, events=events,
                                       author_bead=lambda: closed_bead if recovered else open_bead,
                                       calls=lambda: [{}] if recovered else [],
                                       guard=lambda: {'guard': 'hold', 'class': 'gate_infrastructure', 'id': 'hold'},
                                       suspended=lambda: not recovered, health=health, ticks=lambda: []):
                    status, row = self.run_rehearsal()
                self.assertEqual(status, int(reason is not None), row)
                self.assertEqual(row['refusal_count'], count)
                self.assertEqual(recovered, reason is None)
                if reason:
                    self.assertIn(reason, row['reason'])
                else:
                    self.assertEqual(row['suspended_at'], stamp)

    @patch.object(rehearsal.subprocess, 'run')
    def test_create_name_collision_never_removes_existing_container(self, run):
        run.return_value = subprocess.CompletedProcess([], 1, stdout=b'', stderr=b'container name is in use')
        status, row = self.run_rehearsal()
        self.assertEqual(status, 1)
        self.assertIn('container name is in use', row['reason'])
        self.assertEqual([call.args[0][:2] for call in run.call_args_list], [['docker', 'create']])

    def test_partial_diagnostics_do_not_skip_owned_container_removal(self):
        city = rehearsal.City('offline-city', 'refusal', 0)
        city.container_id = 'owned-id'

        def docker(*args, **kwargs):
            if args[0] == 'rm':
                raise rehearsal.Failure('rm failed')
            if rehearsal.GUARD in args:
                raise subprocess.TimeoutExpired(args, kwargs['timeout'])
            return 'captured'

        with patch.object(rehearsal, 'City', return_value=city), \
                patch.object(rehearsal, 'rehearse', side_effect=rehearsal.Failure('bead did not close')), \
                patch.object(city, 'docker', side_effect=docker) as command:
            status, row = self.run_rehearsal()
        self.assertEqual(status, 1)
        self.assertIn('bead did not close; could not remove container owned-id: rm failed', row['reason'])
        self.assertIn('diagnostic capture failed', row['diagnostics']['guard']['error'])
        self.assertEqual(row['diagnostics']['trace'], 'captured')
        self.assertEqual([call.args[0] for call in command.call_args_list], ['exec'] * 4 + ['rm'])
        self.assertEqual(command.call_args.args, ('rm', '--force', 'owned-id'))


if __name__ == '__main__':
    unittest.main()
