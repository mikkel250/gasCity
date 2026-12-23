"""In-container assertions. Only run through ./run in the private PID namespace."""
import ctypes
import errno
import hashlib
import json
import os
import pty
from pathlib import Path
from select import select
import signal
import subprocess
import sys
from time import monotonic, sleep
import unittest

ROOT = Path('/factory/city/.gc/runtime/offline-deadline')
GUARD = '/rehearsal/guard.py'
BUDGET, GRACE = 2, 9
NATIVE = ROOT.parent / 'suspension-state.json'
KEEPER_MARGIN = 6


def invoke(case, budget=BUDGET):
    return [sys.executable, '-I', GUARD, '--keeper', case, str(budget)]


def events(case):
    return list(map(json.loads, (ROOT / case / 'workers').read_text().splitlines()))


def log(case, **data):
    print(json.dumps(dict(case=case, **data)), flush=True)


def wait_exit(pid, limit):
    while monotonic() < limit:
        exited, status = os.waitpid(pid, os.WNOHANG)
        if exited:
            return os.waitstatus_to_exitcode(status)
        sleep(.01)
    raise AssertionError(f'pid {pid} did not exit within bound')


@unittest.skipUnless(os.getenv('OFFLINE_DEADLINE') == 'fixture' and Path('/.dockerenv').exists(), 'use ./run')
class Deadline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Observe exit status of the orphaned guard after keeper death. Never
        # signal workers in a positive test, or reap them on an owner's behalf.
        if ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
            raise RuntimeError('need subreaper observer')

    def test_namespace(self):
        # Even a successful probe changes only a throwaway child's namespaces.
        pid = os.fork()
        if not pid:
            libc = ctypes.CDLL(None, use_errno=True)
            result = libc.unshare(0x10000000 | 0x20000000)  # CLONE_NEWUSER | CLONE_NEWPID
            os._exit(ctypes.get_errno() if result else 0)
        code = wait_exit(pid, monotonic() + 2)
        self.assertGreaterEqual(code, 0)
        log('namespace', unshare='CLONE_NEWUSER|CLONE_NEWPID', errno=code,
            result=errno.errorcode.get(code, 'success' if code == 0 else 'unknown'))

    def run_guard(self, case, expected, budget=BUDGET):
        result = subprocess.run(invoke(case, budget), timeout=BUDGET + GRACE + 1, capture_output=True, text=True)
        self.assertEqual(result.returncode, expected, result.stderr + result.stdout)
        return result.stdout.strip()

    def test_controls(self):
        for invalid in [0, -1, 'nan', 'inf', 'bad']:
            self.run_guard('clean', 75, invalid)
        self.assertFalse((ROOT / 'clean/workers').exists())
        for _ in range(2):
            self.run_guard('clean', 0)
        self.assertEqual([e['role'] for e in events('clean')], ['launch', 'launch'])
        for case in ('130', '137', '143'):
            self.run_guard(case, int(case))
        for case in ('clean', '130', '137', '143'):
            self.assertFalse(list((ROOT / case).glob('inflight-*')))
            self.assertFalse((ROOT / case / 'hold').exists())
        self.run_guard('129', 75)
        self.refusal('129', 'inflight')
        self.run_guard('bad-exit', 75)
        self.refusal('bad-exit', 'inflight')
        log('controls', paired=True, invalid_refused=5, clean_launches=2, released=[0, 130, 137, 143], denied=[1, 129])

    def refusal(self, case, marker):
        before = events(case)
        self.assertEqual(self.run_guard(case, 75), 'refused ' + marker)
        self.assertEqual(events(case), before)
        self.assertEqual(sum(e['role'] == 'launch' for e in before), 1)

    def held(self, case, raw):
        self.assertIsNone(json.loads(raw)['provider'])
        self.assertFalse(list((ROOT / case).glob('inflight-*')))
        self.refusal(case, 'hold')
        self.assertEqual((ROOT / case / 'hold/incident.json').read_bytes(), raw)
        return hashlib.sha256(raw).hexdigest()

    def start_pair(self, case):
        keeper = subprocess.Popen(invoke(case), stdout=subprocess.PIPE, text=True)
        self.addCleanup(keeper.stdout.close)
        return keeper, *self.wait_pair(case, keeper.pid)

    def wait_pair(self, case, pid):
        limit = monotonic() + 1.5
        ready = ROOT / case / 'workers'
        while not ready.exists() or len(ready.read_text().splitlines()) < 6:
            self.assertLess(monotonic(), limit, 'worker not ready')
            sleep(.01)
        launch, *rest = events(case)
        self.assertCountEqual([e['role'] for e in rest], ['ready', 'detached', 'leaf', 'leaf', 'leaf'])
        guard = launch['ppid']
        self.assertIn(f'PPid:\t{pid}', Path(f'/proc/{guard}/status').read_text().splitlines())
        self.assertEqual(self.run_guard(case, 75), 'busy')
        self.assertLess(monotonic(), launch['at'] + BUDGET)
        return guard, launch

    def test_both_kill(self):
        case = 'both-kill'
        keeper, guard, launch = self.start_pair(case)
        pids = {r['pid'] for r in events(case)}
        self.assertEqual(len(pids), 5)
        fds = [os.pidfd_open(pid) for pid in pids]
        try:
            keeper.kill()
            self.assertEqual(keeper.wait(timeout=1), -signal.SIGKILL)
            os.kill(guard, signal.SIGKILL)
            self.assertEqual(wait_exit(guard, monotonic() + 1), -signal.SIGKILL)
            self.assertLess(monotonic(), launch['at'] + BUDGET)
            sleep(max(0, launch['at'] + BUDGET + GRACE + .25 - monotonic()))
            self.refusal(case, 'inflight')
            self.assertEqual(len(list((ROOT / case).glob('inflight-*'))), 1)
            self.assertFalse((ROOT / case / 'hold').exists())
            self.assertEqual(select(fds, [], [], 0)[0], [], 'worker exited after both deaths')
            log(case, keeper=keeper.pid, guard=guard, survivors=sorted(pids), after_launch=monotonic() - launch['at'],
                budget=BUDGET, grace=GRACE, refusal='inflight', enforced=False, cleanup='test pidfds after observation')
        finally:
            for fd in fds:
                signal.pidfd_send_signal(fd, signal.SIGKILL)
                os.close(fd)
            # Reap in adoption order; leaves need not be direct children yet.
            limit = monotonic() + 2
            while pids:
                pid, status = os.waitpid(-1, os.WNOHANG)
                if pid:
                    pids.remove(pid)
                    self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGKILL)
                else:
                    self.assertLess(monotonic(), limit)
                    sleep(.01)

    def tree(self, case, data, held):
        self.assertTrue(data['reaped_all'])
        workers = events(case)
        launch, = [e for e in workers if e['role'] == 'launch']
        detached, = [e for e in workers if e['role'] == 'detached']
        self.assertLessEqual(data['start'], launch['at'])
        self.assertLess(launch['at'], data['deadline'])
        self.assertEqual(launch['ppid'], data['guard'])
        if case != 'pty-kill':
            self.assertEqual(launch['pgid'], os.getpgrp())
        self.assertNotEqual(detached['sid'], launch['sid'])
        self.assertEqual(detached['pid'], detached['sid'])
        self.assertIn(detached['pid'], data['term'])
        leaves = [e['pid'] for e in workers if e['role'] == 'leaf' and e['ppid'] == detached['pid']]
        self.assertEqual(len(leaves), 3)
        resistant = {detached['pid'], *leaves}
        if case not in ('orphan', 'pty-kill'):
            late, = [e for e in workers if e['role'] == 'late']
            self.assertGreaterEqual(late['at'], data.get('acted', held))
            resistant.add(late['pid'])
        self.assertTrue(resistant <= set(data['kill']))
        self.assertFalse(any(Path(f"/proc/{e['pid']}").exists() for e in workers))
        with self.assertRaises(ChildProcessError):
            os.waitpid(-1, os.WNOHANG)
        return workers

    def keeper_stops(self, case):
        before = monotonic()
        keeper, guard, launch = self.start_pair(case)
        incident = ROOT / case / 'hold/incident.json'
        if case == 'race':
            # The guard stops itself after publishing, before it can clean up.
            while not incident.exists():
                self.assertLess(monotonic(), launch['at'] + BUDGET + .5)
                sleep(.01)
            winner = incident.read_bytes()
        else:
            os.kill(guard, signal.SIGKILL if case == 'guard-kill' else signal.SIGSTOP)
        if case != 'guard-kill':
            while 'State:\tT (stopped)' not in Path(f'/proc/{guard}/status').read_text():
                self.assertLess(monotonic(), launch['at'] + BUDGET + .5)
                sleep(.01)
        observed = monotonic()
        limit = launch['at'] + BUDGET + GRACE
        self.assertEqual(keeper.wait(timeout=limit - observed), 124)
        end = monotonic()
        self.assertLessEqual(end, limit)
        self.assertEqual(keeper.stdout.read(), '')
        receipt, = (ROOT / case).glob('keeper-*.json')
        data = json.loads(receipt.read_text())
        self.assertEqual(data['keeper'], keeper.pid)
        self.assertEqual(data['guard'], guard)
        self.assertEqual(data['guard_exit'], -signal.SIGKILL)
        self.assertIsNone(data['provider'])
        self.assertLessEqual(before, data['start'])
        self.assertEqual(data['deadline'], data['start'] + BUDGET + KEEPER_MARGIN)
        if case == 'guard-kill':
            self.assertEqual(data['class'], 'guard_lost')
            self.assertLess(data['acted'], data['start'] + BUDGET)
        else:
            self.assertEqual(data['class'], 'guard_hung')
            self.assertLess(observed, data['deadline'])
            self.assertGreaterEqual(data['acted'], data['deadline'])
            if case == 'guard-stop':
                self.assertLess(observed, data['start'] + BUDGET)
        raw = incident.read_bytes()
        marker = json.loads(raw)
        self.assertEqual(receipt.name, "keeper-" + marker["launch"] + ".json")
        if case == 'race':
            self.assertNotIn('held', data)
            self.assertEqual(raw, winner)
            self.assertEqual(marker['class'], 'worker_wall_time_exceeded')
            self.assertLessEqual(marker['deadline'], marker['held'])
        else:
            self.assertEqual(marker, data)
            self.assertLessEqual(data['acted'], marker['held'])
        workers = self.tree(case, data, marker['held'])
        log(case, incident=marker, enforcement=data, workers=workers, exit=124, observed=observed,
            after_launch=end - launch['at'], sha256=self.held(case, raw), refusal='hold')

    def test_guard_kill(self):
        self.keeper_stops('guard-kill')

    def test_guard_stop(self):
        self.keeper_stops('guard-stop')

    def test_race(self):
        self.keeper_stops('race')

    def overrun(self, case, suspend):
        state = ROOT / case
        before = monotonic()
        fault = {}
        if case == 'pty-kill':
            keeper, master = pty.fork()
            if keeper == 0:
                os.execv(sys.executable, invoke(case))
            self.addCleanup(os.close, master)
            guard, launch = self.wait_pair(case, keeper)
            self.assertEqual(launch['sid'], keeper)
            self.assertEqual(launch['pgid'], keeper)
            self.assertEqual(os.tcgetpgrp(master), keeper)
            os.kill(keeper, signal.SIGKILL)
            self.assertEqual(wait_exit(keeper, monotonic() + 1), -signal.SIGKILL)
            fault = dict(keeper=keeper, keeper_exit=-9, observed=monotonic(), foreground=keeper)
            self.assertEqual(wait_exit(guard, launch['at'] + BUDGET + GRACE), 124)
        elif case == 'keeper-kill':
            keeper, guard, launch = self.start_pair(case)
            keeper.kill()
            self.assertEqual(keeper.wait(timeout=1), -signal.SIGKILL)
            fault = dict(keeper=keeper.pid, keeper_exit=keeper.returncode, observed=monotonic())
            self.assertEqual(wait_exit(guard, launch['at'] + BUDGET + GRACE), 124)
        else:
            self.run_guard(case, 124)
        end = monotonic()
        raw = (state / 'hold/incident.json').read_bytes()
        data = json.loads(raw)
        self.assertEqual(data['class'], 'worker_wall_time_exceeded')
        if suspend == 'nonzero':
            self.assertRegex(data['suspend'], r'^exit [1-9][0-9]*$')
        else:
            self.assertEqual(data['suspend'], suspend)
        self.assertLessEqual(before, data['start'])
        self.assertEqual(data['deadline'], data['start'] + BUDGET)
        if fault:
            self.assertLess(fault['observed'], data['deadline'])
        self.assertLessEqual(data['deadline'], data['held'])
        self.assertLessEqual(end, data['deadline'] + GRACE)
        if case == 'native':
            self.assertGreaterEqual(end - data['held'], 1.5)
        self.assertFalse(list(state.glob('keeper-*.json')))
        workers = self.tree(case, data, data['held'])
        log(case, incident=data, sha256=self.held(case, raw), workers=workers,
            exit=124, after_deadline=end - data['deadline'], refusal='hold', **fault)

    def test_keeper_kill(self):
        self.overrun('keeper-kill', 'nonzero')

    def test_pty_kill(self):
        self.overrun('pty-kill', 'nonzero')

    def test_failure(self):
        self.overrun('failure', 'nonzero')

    def test_timeout(self):
        self.overrun('timeout', 'timeout')

    def test_orphan(self):
        self.overrun('orphan', 'nonzero')

    def test_native(self):
        self.assertFalse(NATIVE.exists() and json.loads(NATIVE.read_text())['city']['suspended'])
        self.overrun('native', 'confirmed')
        self.assertTrue(json.loads(NATIVE.read_text())['city']['suspended'])

    def test_restart(self):
        self.assertTrue(json.loads(NATIVE.read_text())['city']['suspended'])
        for case in ('failure', 'native', 'guard-kill', 'guard-stop', 'keeper-kill', 'pty-kill', 'race'):
            incident = ROOT / case / 'hold/incident.json'
            log(case, sha256=self.held(case, incident.read_bytes()), refusal='hold', launches=1)


if __name__ == '__main__':
    if os.getenv('OFFLINE_DEADLINE') != 'fixture' or not Path('/.dockerenv').exists():
        sys.exit('Use ./run')
    unittest.main(verbosity=2, failfast=True)
