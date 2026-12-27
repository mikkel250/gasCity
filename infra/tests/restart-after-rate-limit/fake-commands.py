"""Fake `docker`, `cursor-agent` and `claude` for infra/tests/test_restart_after_rate_limit.py.

The test installs this file under each of those names, after a line that sets
GUARD_SOURCE to the checkout's infra/experimental/cursor-guard. `docker` accepts
exactly the four factory commands the restart script may run. `status` and
`clear` are the real guard's own functions, loaded from GUARD_SOURCE; only the
facts they take from the container are replaced (see load_guard). `gc resume
--json` prints Gas City 1.5.1's reply. `gc reload --json` prints nothing: the
script reads only its exit code. The two quota commands print whatever fixture
the test saved.
"""
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
import os
from pathlib import Path
import signal
import sys
import time

ROOT = Path(os.environ['HOME'])
NAME = Path(sys.argv[0]).name
ARGS = sys.argv[1:]
GUARD = '/opt/factory/pilot-workflow/cursor-guard'


def record(command):
    with (ROOT / 'calls.jsonl').open('a') as out:
        out.write(json.dumps({'command': command, 'argv': [NAME, *ARGS], 'env': sorted(os.environ),
                              'cwd': os.listdir('.') if NAME == 'claude' else None}) + '\n')


def fault(point, command):
    """Kill the calling script, or hold this command open, as the test asked."""
    path = ROOT / 'faults.json'
    faults = json.loads(path.read_text())
    if faults.get('kill_' + point) == command:
        if faults.get('skip', 0):
            faults['skip'] -= 1
            path.write_text(json.dumps(faults))
            return faults
        del faults['kill_' + point]
        path.write_text(json.dumps(faults))
        os.kill(os.getppid(), signal.SIGKILL)
        sys.exit(0)
    if point == 'before' and faults.get('block') == command:
        (ROOT / 'blocked').write_text('')
        deadline = time.monotonic() + 30
        while not (ROOT / 'release').exists() and time.monotonic() < deadline:
            time.sleep(.02)
    return faults


def load_guard(faults):
    """The real guard, told where its state is, which container this is, the time, and how to suspend."""
    sys.dont_write_bytecode = True  # Leave nothing beside the guard's source.
    loader = SourceFileLoader('cursor_guard', GUARD_SOURCE)  # Set by the line the test puts first.
    guard = module_from_spec(spec_from_loader(loader.name, loader))
    loader.exec_module(guard)

    def suspend(marker=None, recovery=False):
        if faults.get('suspend_fails'):
            return False
        (ROOT / 'city.json').write_text(json.dumps({'suspended': True}))
        return True

    guard.STATE = ROOT / 'guard'
    guard.HOLD, guard.INFLIGHT = guard.STATE / 'hold', guard.STATE / 'inflight'
    guard.incarnation = lambda: (ROOT / 'incarnation').read_text()
    guard.monotonic = lambda: float((ROOT / 'monotonic').read_text())
    guard.suspend = suspend
    return guard


def docker():
    prefix = ['compose', '--project-directory', str(ROOT / 'checkout'), 'exec', '-T']
    rest = ARGS[len(prefix):] if ARGS[:len(prefix)] == prefix else None
    if rest == ['city', GUARD, 'status']:
        command = 'status'
    elif rest and rest[:3] == ['city', GUARD, 'clear']:
        command = 'clear'
    elif rest == ['-w', '/factory/city', 'city', 'gc', 'resume', '--json']:
        command = 'resume'
    elif rest == ['-w', '/factory/city', 'city', 'gc', 'reload', '--json']:
        command = 'reload'
    else:
        record('unexpected')
        return 97
    record(command)
    faults = fault('before', command)
    if faults.get('docker_exit') is not None:
        return faults['docker_exit']  # For example: the service is not running.
    if command == 'status':
        if faults.get('status_garbage'):
            print('not json')
            return 0
        code = load_guard(faults).status()
        if faults.get('status_exit') is not None:
            code = faults['status_exit']  # The guard answered, but the command did not end as status does.
    elif command == 'clear':
        guard = load_guard(faults)
        code = guard.clear(rest[2:])  # A refusal leaves through the guard's own exit, with status 75.
        if faults.get('marker_after_clear'):
            guard.INFLIGHT.mkdir()
    elif command == 'reload':
        if faults.get('reload_fails'):
            return 1
        # Whether the city was suspended when the controller rebuilt its list of ready work.
        suspended = json.loads((ROOT / 'city.json').read_text())['suspended']
        with (ROOT / 'reloaded').open('a') as out:
            out.write(('suspended' if suspended else 'resumed') + '\n')
        code = 0
    else:
        if faults.get('resume_fails'):
            return 1
        (ROOT / 'city.json').write_text(json.dumps({'suspended': False}))
        with (ROOT / 'resumed').open('a') as out:
            out.write('resumed\n')
        print('{"schema_version":"1","ok":true,"command":"resume","action":"resume",'
              '"message":"City resumed.","city_path":"/factory/city"}')
        code = 0
    fault('after', command)
    return code


def quota(expected):
    if ARGS != expected:
        record('unexpected')
        return 91
    record('quota')
    fault('before', 'quota')
    fixture = json.loads((ROOT / (NAME + '.json')).read_text())
    print('private diagnostics', file=sys.stderr)
    sys.stdout.write(fixture['stdout'])
    sys.stdout.flush()
    fault('after', 'quota')
    return fixture['exit']


if NAME == 'docker':
    sys.exit(docker())
if NAME == 'cursor-agent':
    sys.exit(quota(['usage', '--json']))
if NAME == 'claude':
    sys.exit(quota(['-p', 'Reply OK', '--model', 'claude-haiku-5-5', '--output-format', 'stream-json', '--verbose']))
sys.exit(98)
