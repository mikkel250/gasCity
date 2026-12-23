"""Offline qualification, invoked only by ./run in its private PID namespace."""
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from time import monotonic, sleep

GUARD = '/opt/factory/pilot-workflow/cursor-guard'
STATE = Path('/factory/city/.gc/runtime/cursor-guard')
HOLD, INFLIGHT = STATE / 'hold', STATE / 'inflight'
EVENTS = Path('/tmp/events')
assert Path('/.dockerenv').exists() and Path('/opt/cursor-agent/cursor-agent').samefile('/fixtures/cursor-agent')
os.environ.update(PATH='/fixtures:' + os.environ['PATH'], WORKER_WALL_TIME='30m')


def run(*args, expected=0, reason=None, **env):
    p = subprocess.run([GUARD, *args], env=os.environ | env, capture_output=True, timeout=35)
    assert p.returncode == expected, (expected, p.returncode)
    if reason:
        assert reason.encode() in p.stderr, reason
    return p.stdout


def status():
    return json.loads(run('status'))


def marker(path=HOLD):
    return json.loads((path / 'incident.json').read_text())


def clear(token, restart=False):
    run('clear', token, '--reason', 'offline control', expected=75 if restart else 0,
        reason='restart container' if restart else None)
    if not restart:
        assert (STATE / 'history' / token / 'recovery.json').is_file()


def events():
    return {e['name']: e for e in map(json.loads, EVENTS.read_text().splitlines())}


def gone(pid):
    return not Path(f'/proc/{pid}').exists()


def wait(test):
    end = monotonic() + 3
    while monotonic() < end:
        if test():
            return
        sleep(.005)
    raise AssertionError('condition timed out')


def start(case, **env):
    EVENTS.write_text('')
    p = subprocess.Popen([GUARD, case], env=os.environ | env, stdout=subprocess.DEVNULL)
    wait(lambda: ('leaf' in events() and gone(events()['cli']['pid']) if 'orphan' in case else 'ready' in events()))
    return p


def barrier():
    # Stand-in gate: a free seat alone is NOT permission to judge.
    with (STATE / 'lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 'busy'
        boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        tick = Path('/proc/1/stat').read_text().rsplit(')', 1)[1].split()[19]
        for path in (HOLD, INFLIGHT):
            if path.exists():
                d = marker(path)
                if d.get('incarnation') == f'{boot}:{tick}' and (path == INFLIGHT or not d['reaped_all']):
                    return 'unproven'
        return 'ready'


def deadline(case, suspend=None, gate=False):
    suspended = Path('/tmp/suspended')
    suspended.unlink(missing_ok=True)
    p = start(case, FIXTURE_SUSPEND=suspend or '')
    assert barrier() == 'busy'
    data = marker(INFLIGHT)
    assert data['budget_seconds'] == 1 and not data['reaped_all']
    if gate:
        # Publish exactly as a concurrent gate would, while the seat is busy.
        pending = STATE / 'gate-pending'
        pending.mkdir()
        (pending / 'incident.json').write_text(json.dumps({'id': 'gate-id', 'class': 'gate_infrastructure'}))
        pending.rename(HOLD)
    assert p.wait(timeout=14) == 124
    elapsed = monotonic() - data['start']
    assert elapsed < (13 if suspend == 'hung' else 3), (case, suspend, elapsed, events())
    incident = marker(INFLIGHT if gate else HOLD)
    assert incident['id'] == data['id'] and incident['reaped_all'] is True
    assert incident['class'] == 'worker_wall_time_exceeded' and incident['provider'] is None
    seen = events()
    assert {'intermediate', 'detached', 'leaf'} <= seen.keys()
    assert seen['detached']['sid'] != seen['cli']['sid']
    if case != 'orphan':
        assert seen['term']['published'] and 'late' in seen
        assert 1 <= seen['term']['at'] - data['start'] < 1.5
    assert all(gone(e['pid']) for e in seen.values())
    if suspend:
        assert gone(int(suspended.read_text()))
    if gate:
        assert marker()['class'] == 'gate_infrastructure'
        assert {m['guard']: m['id'] for m in status()['markers']} == {'hold': 'gate-id', 'inflight': data['id']}
        clear('gate-id')
        assert marker(INFLIGHT) == incident and not HOLD.exists()
        run('0', expected=75, reason='abandoned reservation')
    clear(data['id'])
    assert not INFLIGHT.exists() and not HOLD.exists()
    print('deadline passed:', case, suspend, 'gate:', gate, flush=True)


def controls():
    for arg in ('--help', '--version', 'status'):
        run(arg)
        assert not INFLIGHT.exists() and not HOLD.exists() and not EVENTS.exists()
    for code in (0, 130, 137, 143, 1, 129):
        run(str(code), expected=code)
        if code in (1, 129):
            d = marker()
            assert d['class'] == 'cli_exit_failure' and d['exit_code'] == code and d['reaped_all'] is True
            clear(d['id'])
        assert not HOLD.exists() and not INFLIGHT.exists()
    for answer in ('run', 'decline', 'fail', 'error', 'run\nextra'):
        EVENTS.write_text('')
        failed = answer not in ('run', 'decline')
        run('0', expected=75 if failed else 0, GC_TEMPLATE='pilot-test-author', FIXTURE_PREPARE=answer)
        assert ('cli' in events()) == (answer == 'run') and not INFLIGHT.exists()
        if failed:
            assert marker()['class'] == 'prepare_failed' and marker()['reaped_all'] is True
            clear(marker()['id'])
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        p = start('tree')
        started = monotonic()
        p.send_signal(sig)
        assert p.wait(timeout=2) == 143 and monotonic() - started < 2
        assert all(gone(e['pid']) for e in events().values()) and 'late' in events()
        assert not HOLD.exists() and not INFLIGHT.exists()
    # A stop during cleanup must not erase a previously observed CLI failure.
    for case, code in [('failed-orphan', 1), ('exit129-orphan', 129)]:
        p = start(case)
        p.terminate()
        assert p.wait(timeout=2) == code and marker()['exit_code'] == code and marker()['reaped_all']
        assert marker()['class'] == 'cli_exit_failure' and marker()['provider'] == 'cursor'
        clear(marker()['id'])
    deadline('tree', 'failed')
    deadline('tree', 'hung')
    deadline('orphan')
    deadline('tree', gate=True)
    EVENTS.write_text('')
    run('0', GC_TEMPLATE='pilot-implementer', FIXTURE_PREPARE='orphan', expected=75, reason='prepare_failed')
    assert not events() and gone(int(Path('/tmp/prepare-child').read_text())) and marker()['reaped_all']
    clear(marker()['id'])


def fault(case):
    p = start(case)
    if case == 'abandoned':
        p.send_signal(signal.SIGSTOP)
        sleep(1.1)
        assert status()['overdue'] is True and barrier() == 'busy'
    else:
        wait(lambda: 'term' in events())
        assert events()['term']['published'] and marker()['reaped_all'] is False
    p.kill()
    assert p.wait(timeout=2) == -signal.SIGKILL
    wait(lambda: gone(events()['cli']['pid']))
    if case == 'interrupted':
        assert not gone(events()['leaf']['pid'])
    assert barrier() == 'unproven'
    before = EVENTS.read_text()
    run('0', expected=75, reason='abandoned reservation' if case == 'abandoned' else 'route held')
    assert EVENTS.read_text() == before
    d = status()
    assert d['guard'] == ('inflight' if case == 'abandoned' else 'hold')
    clear(d['id'], restart=True)
    Path('/tmp/old-id').write_text(d['id'])


phase, = sys.argv[1:]
if phase in ('missing', 'untrusted'):
    reason = 'untrusted' if phase == 'untrusted' else 'missing or invalid'
    run('0', expected=75, reason=reason + ' worker_wall_time')
    assert not EVENTS.exists() and not INFLIGHT.exists()
elif phase == 'controls':
    controls()
elif phase == 'restarted':
    assert barrier() == 'ready' and status()['id'] == Path('/tmp/old-id').read_text()
    clear(status()['id'])
    assert status()['guard'] == 'clear'
else:
    fault(phase)
print('Passed:', phase)
