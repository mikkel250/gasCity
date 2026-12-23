"""Deterministic host checks for the offline deadline owners. No Docker or signals."""
import json
from pathlib import Path
from subprocess import TimeoutExpired
import runpy
import tempfile
import unittest
from unittest.mock import Mock, patch

fixture = runpy.run_path(str(Path(__file__).with_name('guard.py')))


class Ownership(unittest.TestCase):
    def test_only_rename_winner_writes_but_both_stop(self):
        enforce = fixture['enforce']
        for keeper_first in (True, False):
            with self.subTest(keeper_first=keeper_first), tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp)
                (state / 'inflight-first').mkdir()
                guard = Mock(returncode=None)
                guard.wait.return_value = -9
                stop = Mock(return_value={'reaped_all': True})
                suspend = Mock(return_value='failed')
                with patch.dict(enforce.__globals__, stop_tree=stop, suspend=suspend):
                    for first, keeper in ((True, keeper_first), (False, not keeper_first)):
                        incident = {'class': 'guard_hung' if keeper else 'worker_wall_time_exceeded'}
                        enforce('failure', state / 'inflight-first', incident, guard if keeper else None)
                        self.assertEqual('held' in incident, first)
                        self.assertTrue(incident['reaped_all'])
                        raw = (state / 'hold/incident.json').read_bytes()
                        if first:
                            winner = raw
                        else:
                            self.assertEqual(raw, winner)
                self.assertEqual(stop.call_count, 2)
                self.assertEqual(suspend.call_count, int(not keeper_first))
                guard.kill.assert_called_once_with()

    def test_rename_winner_dies_before_record(self):
        enforce = fixture['enforce']
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / 'hold').mkdir()
            stop = Mock(return_value={'reaped_all': True})
            with patch.dict(enforce.__globals__, stop_tree=stop):
                enforce('failure', state / 'inflight-first', {}, None)
            stop.assert_called_once_with()
            self.assertEqual(list((state / 'hold').iterdir()), [])

    def test_record_failure_still_stops_workers(self):
        enforce = fixture['enforce']
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / 'inflight-first').mkdir()
            stop = Mock(return_value={'reaped_all': True})
            with patch.dict(enforce.__globals__, stop_tree=stop, record=Mock(side_effect=OSError)), \
                    self.assertRaises(OSError):
                enforce('failure', state / 'inflight-first', {}, None)
            stop.assert_called_once_with()
            self.assertTrue((state / 'hold').is_dir())


    def test_old_keeper_cannot_hold_new_reservation(self):
        enforce = fixture['enforce']
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / 'inflight-next').mkdir()
            guard = Mock(returncode=-9)
            guard.wait.return_value = -9
            with patch.dict(enforce.__globals__, stop_tree=lambda: {'reaped_all': True}):
                self.assertEqual(enforce('failure', state / 'inflight-first', {}, guard), 75)
            self.assertTrue((state / 'inflight-next').is_dir())
            self.assertFalse((state / 'hold').exists())

    def test_keeper_wait_timeout_still_stops_before_writing(self):
        enforce = fixture['enforce']
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            pending = state / 'inflight-first'
            pending.mkdir()
            guard = Mock(returncode=None)
            guard.wait.side_effect = TimeoutExpired('guard', .5)
            order = []
            guard.kill.side_effect = lambda: order.append('kill')
            def stop():
                order.append('stop')
                return {'reaped_all': True}
            def record(*args):
                order.append('record')
                fixture['record'](*args)
            with patch.dict(enforce.__globals__, stop_tree=stop, record=record):
                self.assertEqual(enforce('failure', pending, {}, guard), 75)
            self.assertEqual(order[:2], ['kill', 'stop'])
            receipt = json.loads((state / 'keeper-first.json').read_text())
            self.assertTrue(receipt['reaped_all'])
            self.assertEqual(receipt['guard_exit'], 'timeout')

    def test_worker_exit_mapping(self):
        for code in (0, 1, 129, 130, 137, 143):
            self.assertEqual(fixture['worker_exit'](code << 8), code)
        for sig in (1, 2, 9, 15):
            self.assertEqual(fixture['worker_exit'](sig), 128 + sig)


if __name__ == '__main__':
    unittest.main()
