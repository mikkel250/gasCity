"""Deterministic wait boundaries and unkillable child controls in the private test container."""
from contextlib import redirect_stderr
import errno
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import signal
import sys
import tempfile
from time import monotonic, sleep
from unittest.mock import patch

entry, cli = sys.argv[1:]
loader = SourceFileLoader('guard', entry)
guard = module_from_spec(spec_from_loader(loader.name, loader))
loader.exec_module(guard)
guard.ENTRY = entry  # As launched by Gas City, not as imported here.
PROVIDER = guard.profile()['provider']
ROUTE = [*PROVIDER['args'], *(item for key in ('model', 'effort') if key in PROVIDER['option_defaults']
                              for item in (f'--{key}', PROVIDER['option_defaults'][key]))]
if cli == 'codex':
    ROUTE = [*PROVIDER['args'], '--dangerously-bypass-approvals-and-sandbox', '--model', 'gpt-6-luna',
             '-c', 'model_reasoning_effort=medium']


def prompt(value):
    return '[first-factory] pilot-test-author-1\n' + value if cli == 'codex' else value


assert Path('/.dockerenv').exists() and Path(guard.CLIS[cli]).samefile('/fixtures/cursor-agent')


def wait_boundaries():
    with patch.object(os, 'fork', return_value=123):
        tree = guard.Tree(['fake'], shared_signals=(signal.SIGHUP,))
    # The last poll observes ECHILD at the deadline, not a live process.
    with patch.object(os, 'waitpid', side_effect=[(123, 0), ChildProcessError]), \
            patch.object(guard, 'monotonic', return_value=10):
        assert tree.wait(10) == 'done' and tree.code == 0

    # HUP 100 ms before the deadline. The guard's correlation wait is not work.
    clock = 9.9

    def advance(seconds):
        nonlocal clock
        clock += seconds

    with patch.object(guard, 'monotonic', lambda: clock), patch.object(guard, 'sleep', advance), \
            patch.object(os, 'fork', return_value=123), \
            patch.object(os, 'waitpid', side_effect=[(123, signal.SIGHUP), ChildProcessError]):
        tree = guard.Tree(['fake'], shared_signals=(signal.SIGHUP,))
        assert tree.wait(10) == 'done' and tree.code == 129 and clock >= 10.15
        assert not tree.shared_stop()
        for delta in (-.35, -.25, .25, .35):
            guard.guard_signals[signal.SIGHUP] = tree.root_exit_at + delta
            assert tree.shared_stop() == (abs(delta) <= .25)
        guard.guard_signals.clear()


def failed_before_signal(operation):
    # Simulate the exit between wait's last poll and stop's first reap.
    wait = guard.Tree.wait

    def stop_after_exit(tree, deadline, **kwargs):
        if kwargs.get('suspending'):
            return wait(tree, deadline, **kwargs)
        os.waitid(os.P_PID, tree.pid, os.WEXITED | os.WNOWAIT)
        guard.request_stop(signal.SIGTERM, None)
        assert tree.code is None
        return 'stop'

    with patch.object(guard.Tree, 'wait', stop_after_exit), patch.object(os, 'kill') as kill:
        if operation == 'prepare':
            with patch.object(guard, 'BATCH_STAGE', '/bin/false'):
                assert guard.prepare(guard.reserve('stop-race', 60)) == 75
        else:
            assert guard.launch([*ROUTE, prompt('1')]) == 1
        kill.assert_not_called()
    incident = json.loads((guard.HOLD / 'incident.json').read_text())
    assert incident['class'] == ('prepare_failed' if operation == 'prepare' else 'cli_exit_failure')
    assert incident['provider'] == (None if operation == 'prepare' else cli)
    assert incident['reaped_all']
    shutil.rmtree(guard.HOLD)
    guard.stop_deadline = None
    guard.guard_signals.clear()


def incomplete(operation):
    # Only the worker ignores all kill attempts; gc suspend runs for real.
    tree = guard.Tree(['/bin/sleep', '30'])
    end = 'deadline' if operation.startswith('deadline') else 'stop'
    real_tree = guard.Tree

    def spawn(argv, *args, **kwargs):
        return tree if argv[0] in (guard.CLIS[cli], guard.BATCH_STAGE) else real_tree(argv, *args, **kwargs)

    def wait(*args, **kwargs):
        if end == 'stop':
            guard.request_stop(signal.SIGTERM, None)
        return end

    def kill(_pid, _sig):
        if operation == 'deadline-then-stop':
            guard.request_stop(signal.SIGTERM, None)

    started = monotonic()
    try:
        with patch.object(guard, 'Tree', spawn), patch.object(tree, 'wait', wait), \
                patch.object(os, 'kill', kill), patch.object(guard, 'DRAIN_LIMIT', 3):
            if operation == 'prepare':
                code = guard.prepare(guard.reserve('stop-budget-test', 60))
            else:
                code = guard.launch([*ROUTE, prompt('0')])
        incident = json.loads((guard.HOLD / 'incident.json').read_text())
        entry = json.loads((guard.HOLD / 'native-suspend.log').read_text())
        # Only a deadline without an external stop drains past STOP_LIMIT, and that ends too.
        elapsed = monotonic() - started
        assert 3 <= elapsed < 5 if operation == 'deadline' else elapsed < 2, (operation, elapsed)
        assert incident['reaped_all'] is False and not tree.empty
        if end == 'stop':
            assert code == 143 and incident['class'] == 'worker_stop_incomplete'
            assert entry['deferred'] and not entry['ok']
        else:
            assert code == 124 and incident['class'] == 'worker_wall_time_exceeded'
            assert entry['ok'] == (operation == 'deadline') and entry['deferred'] != entry['ok']
        errors = StringIO()
        try:
            with redirect_stderr(errors):
                guard.clear(['clear', incident['id'], '--reason', 'offline control'])
        except SystemExit as error:
            assert error.code == 75 and 'containment unproven; restart container' in errors.getvalue()
        else:
            raise AssertionError('incomplete stop was clearable without restart')
    finally:
        os.kill(tree.pid, signal.SIGKILL)
        os.waitpid(tree.pid, 0)
    shutil.rmtree(guard.HOLD)
    guard.stop_deadline = None
    guard.guard_signals.clear()


def deadline_drain():
    # KILL starts only after STOP_LIMIT here, so an ordinary stop gives up on this worker.
    # As launch() does. Otherwise init adopts the descendant, and the guard calls its tree empty.
    guard.prctl(guard.PR_SET_CHILD_SUBREAPER, 1)
    with tempfile.TemporaryFile() as output:
        tree = guard.Tree(['/bin/sh', '-c', 'trap "" TERM; sleep 30 & echo $!; wait'], output)
        while not (line := os.pread(output.fileno(), 20, 0)).endswith(b'\n'):
            sleep(.01)
    processes = [Path(f'/proc/{pid}') for pid in (tree.pid, int(line))]
    assert (processes[1] / 'stat').read_text().rsplit(')', 1)[1].split()[1] == str(tree.pid)
    data = guard.reserve('drain-test', 60, cli)
    with patch.object(guard, 'TERM_WINDOW', guard.STOP_LIMIT + .1):
        assert tree.stop() is False
        assert guard.latch(data, 'worker_wall_time_exceeded', 124, tree) == 124
    incident = json.loads((guard.HOLD / 'incident.json').read_text())
    assert incident['reaped_all'] is True and tree.empty and tree.root_signal == signal.SIGKILL
    assert not any(process.exists() for process in processes), processes  # Whatever the guard recorded.
    shutil.rmtree(guard.HOLD)


def failed_record_write():
    # A full disk during a record update must not strand the seat at release.
    data = guard.reserve('write-failure', 60)
    before = (guard.INFLIGHT / 'incident.json').read_text()
    with patch.object(os, 'fsync', side_effect=OSError(errno.ENOSPC, 'fixture')):
        try:
            guard.record(guard.INFLIGHT, dict(data, cli_exit_code=0))
        except OSError as error:
            assert error.errno == errno.ENOSPC
        else:
            raise AssertionError('failed write was not reported')
    assert [p.name for p in guard.INFLIGHT.iterdir()] == ['incident.json']
    assert (guard.INFLIGHT / 'incident.json').read_text() == before
    guard.release(data)
    assert not guard.INFLIGHT.exists() and not (guard.STATE / data['id']).exists()


def unavailable_cli():
    # With its own CLI missing the guard refuses; the other installed CLI is not a substitute.
    errors = StringIO()
    with patch.dict(guard.CLIS, {cli: '/opt/missing/' + Path(guard.CLIS[cli]).name}), \
            patch.object(os, 'fork') as fork, redirect_stderr(errors):
        try:
            guard.launch([*ROUTE, prompt('0')])
        except SystemExit as error:
            assert error.code == 75 and 'CLI unavailable' in errors.getvalue()
        else:
            raise AssertionError('launched without the configured CLI')
        fork.assert_not_called()
    assert not guard.INFLIGHT.exists() and not guard.HOLD.exists()


wait_boundaries()
failed_record_write()
deadline_drain()
unavailable_cli()
with patch.object(guard, 'warm_stores', return_value=True):
    for operation in ('prepare', 'launch'):
        failed_before_signal(operation)
    for operation in ('prepare', 'launch', 'deadline', 'deadline-then-stop'):
        incomplete(operation)
