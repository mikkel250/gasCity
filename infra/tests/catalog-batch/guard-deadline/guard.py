"""Linux deadline experiment. Only the mounted fake worker can be launched."""
import ctypes
import fcntl
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
from time import monotonic, sleep
from uuid import uuid4

CITY = Path('/factory/city')
RUNTIME = CITY / '.gc/runtime'
WORKER = '/opt/cursor-agent/cursor-agent'
PR_SET_CHILD_SUBREAPER = 36
SUSPEND_LIMIT, TERM_WINDOW, STOP_LIMIT = 3, .4, 2
KEEPER_MARGIN = SUSPEND_LIMIT + STOP_LIMIT + 1
CASES = ('guard-kill', 'guard-stop', 'keeper-kill', 'both-kill', 'race', 'pty-kill',
         'clean', 'bad-exit', 'orphan', 'failure', 'timeout', 'native', 'pane', '129', '130', '137', '143')


def children():
    pid = os.getpid()
    return list(map(int, Path(f'/proc/{pid}/task/{pid}/children').read_text().split()))


def preflight():
    # A session leader's death can HUP the foreground group. Catch (do not
    # ignore) these signals: exec restores the worker's default dispositions.
    for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: None)
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    if ctypes.CDLL(None).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0 or children():
        raise RuntimeError('need a dedicated subreaper')
    fd = os.pidfd_open(os.getpid())
    try:
        signal.pidfd_send_signal(fd, 0)
    finally:
        os.close(fd)


def reap():
    # ECHILD, not a snapshot of known PIDs, proves the subreaper is empty.
    while True:
        try:
            if os.waitpid(-1, os.WNOHANG)[0] == 0:
                return False
        except ChildProcessError:
            return True


def stop_tree():
    term, kill = set(), set()
    start = monotonic()
    while not reap():
        now = monotonic()
        if now >= start + STOP_LIMIT:
            return dict(term=sorted(term), kill=sorted(kill), reaped_all=False, remaining_children=children())
        sig, sent = (signal.SIGTERM, term) if now < start + TERM_WINDOW else (signal.SIGKILL, kill)
        # Only signal direct children. No one else can reap them between this
        # read and pidfd_open. Orphans become direct children as parents die;
        # repeat even after KILL to catch deeper layers and late forks.
        for pid in children():
            if pid in sent:
                continue
            try:
                fd = os.pidfd_open(pid)
                try:
                    signal.pidfd_send_signal(fd, sig)
                    sent.add(pid)
                finally:
                    os.close(fd)
            except ProcessLookupError:
                pass
        sleep(.01)
    return dict(term=sorted(term), kill=sorted(kill), reaped_all=True)


def suspend(case):
    cmd = ['gc', '--city', str(CITY), 'suspend', '--json']
    if case == 'timeout':
        cmd = ['sleep', '30']
    elif case == 'native':
        # A successful, genuinely slow native command inside the timeout.
        cmd = ['sh', '-c', 'sleep 1.5; exec "$@"', 'delay', *cmd]
    elif case != 'pane':
        cmd.append('--invalid-fixture-option')  # actual nonzero native exit, not a pause
    try:
        result = subprocess.run(cmd, timeout=SUSPEND_LIMIT, capture_output=True, check=True)
        ok = json.loads(result.stdout)['ok'] is True
        paused = json.loads((RUNTIME / 'suspension-state.json').read_text())['city']['suspended'] is True
        return 'confirmed' if ok and paused else 'failed'
    except subprocess.TimeoutExpired:
        return 'timeout'
    except subprocess.CalledProcessError as error:
        return f'exit {error.returncode}'
    except (OSError, ValueError, TypeError, KeyError):
        return 'failed'


def record(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data) + '\n')
    tmp.replace(path)


def worker_exit(status):
    code = os.waitstatus_to_exitcode(status)
    return 128 - code if code < 0 else code


def run(case, budget, pending, args):
    state = pending.parent
    # Check the source before the destination: a concurrent keeper may rename.
    if any(state.glob('inflight-*')):
        marker = 'inflight'
    elif (state / 'hold').exists():
        marker = 'hold'
    else:
        marker = None
    if marker:
        suspend(case)
        print('refused', marker)
        return 75
    preflight()
    pending.mkdir()
    argv = args if case == 'pane' else ['--fixture', str(state), case]
    start = monotonic()
    worker = os.posix_spawn(WORKER, [WORKER, *argv], os.environ,
                            setsigdef=[signal.SIGPIPE, signal.SIGXFSZ])
    deadline = start + budget
    reaped_pid = 0
    while monotonic() < deadline:
        if not reaped_pid:
            reaped_pid, status = os.waitpid(worker, os.WNOHANG)
        if reaped_pid and reap() and monotonic() < deadline:
            code = worker_exit(status)
            if code in (0, 130, 137, 143):
                pending.rmdir()
                return code
            # No provider classification or recovery in this fixture.
            return 75
        sleep(.01)

    incident = {'class': 'worker_wall_time_exceeded', 'provider': None, 'start': start,
                'deadline': deadline, 'guard': os.getpid()}
    return enforce(case, pending, incident, None)


def enforce(case, pending, incident, guard):
    state = pending.parent
    hold = state / 'hold'
    launch = pending.name.removeprefix('inflight-')
    incident['launch'] = launch
    if guard is not None:
        # Do not put even the first receipt write on the keeper's kill path.
        # The unique reservation continues denying launches during adoption.
        try:
            if guard.returncode is None:
                guard.kill()
            incident['guard_exit'] = guard.wait(timeout=.5)
        except subprocess.TimeoutExpired:
            incident['guard_exit'] = 'timeout'
        finally:
            incident.update(stop_tree())
    try:
        try:
            pending.rename(hold)
        except FileNotFoundError:
            # Never take another launch's reservation or replace a winner.
            if not hold.is_dir():
                return 75
        else:
            incident['held'] = monotonic()
            if guard is None:
                record(hold / 'incident.json', incident)
                if case == 'race':
                    os.kill(os.getpid(), signal.SIGSTOP)
                incident['suspend'] = suspend(case)
    finally:
        if guard is None:
            incident.update(stop_tree())
        else:
            record(state / f'keeper-{launch}.json', incident)
    if 'held' in incident:
        record(hold / 'incident.json', incident)
    return 124 if incident['reaped_all'] and incident.get('guard_exit') != 'timeout' else 75


def keep(case, budget, pending, args):
    preflight()
    start = monotonic()
    deadline = start + budget + KEEPER_MARGIN
    guard = subprocess.Popen([sys.executable, '-I', __file__, '--child', pending.name, case, str(budget), *args])
    while True:
        status = guard.poll()
        if status is not None:
            if status >= 0 and not children():
                return status
            reason = 'guard_lost'
            break
        if monotonic() >= deadline:
            reason = 'guard_hung'
            break
        sleep(.01)

    incident = {'class': reason, 'provider': None, 'start': start, 'deadline': deadline,
                'acted': monotonic(), 'keeper': os.getpid(), 'guard': guard.pid}
    return enforce(case, pending, incident, guard)


def main():
    if (os.getenv('OFFLINE_DEADLINE') != 'fixture' or not Path('/.dockerenv').exists()
            or not Path(WORKER).samefile('/rehearsal/fake-worker')):
        return 75
    args = sys.argv[1:]
    keeper = args[:1] == ['--keeper']
    if args[:1] == ['--child'] and len(args) >= 2:
        name, args = args[1], args[2:]
        if not name.startswith('inflight-') or '/' in name:
            return 75
    else:
        name = 'inflight-' + uuid4().hex
        if keeper:
            args = args[1:]
    if len(args) < 2:
        return 75
    case, value, *args = args
    if case not in CASES or bool(args) != (case == 'pane'):
        return 75
    if case == 'pane' and args in (['--help'], ['--version']):
        os.execv(WORKER, [WORKER, *args])
    budget = float(value)
    if not math.isfinite(budget) or budget <= 0:
        return 75
    state = RUNTIME / 'offline-deadline' / case
    state.mkdir(parents=True, exist_ok=True)
    if keeper:
        return keep(case, budget, state / name, args)
    with (state / 'lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('busy')
            return 75
        return run(case, budget, state / name, args)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, AttributeError) as error:
        print(error, file=sys.stderr)
        sys.exit(75)
