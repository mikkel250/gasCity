"""Offline batch-stage tests, invoked only by ./run inside its disposable container.

Real Git and a real seat lock; Gas City and the judging module are stand-ins.
The tests share one run and execute in order, like the stages of a batch.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
from threading import Timer
from time import monotonic, sleep
from uuid import uuid4

STAGE = '/opt/factory/pilot-workflow/batch-stage'
GUARD = '/opt/factory/pilot-workflow/cursor-guard'
CITY = Path('/factory/city')
STATE = CITY / '.gc/runtime/cursor-guard'
HOLD, INFLIGHT = STATE / 'hold', STATE / 'inflight'
REPO = Path('/factory/pilot')
RUN = Path('/factory/pilot-runs/r1')
GC_STATE, JUDGE_MODE, JUDGE_CALLS = Path('/tmp/gc-state.json'), Path('/tmp/judge-mode'), Path('/tmp/judge-calls')
GIT = ['/usr/bin/git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid']
SECRET = 'EARLIER_DIFF_MARKER'
assert Path('/.dockerenv').exists() and os.getuid() == 10001


def git(*args, cwd=REPO):
    return subprocess.run([*GIT, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def incarnation():
    boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    return f"{boot}:{Path('/proc/1/stat').read_text().rsplit(')', 1)[1].split()[19]}"


def ledger(kind=None):
    rows = [json.loads(line) for line in (RUN / 'ledger.jsonl').read_text().splitlines()]
    return [row for row in rows if kind in (None, row['type'])]


def events(name):
    rows = [json.loads(line) for line in (RUN / 'stage.log').read_text().splitlines()]
    return [row for row in rows if row['event'] == name]


def judge_calls():
    return [json.loads(line) for line in JUDGE_CALLS.read_text().splitlines()] if JUDGE_CALLS.exists() else []


def wait(test, seconds=10):
    end = monotonic() + seconds
    while monotonic() < end:
        if result := test():
            return result
        sleep(.02)
    raise AssertionError('condition timed out')


def beads(ready=(), **rows):
    """Publish the stand-in bead store: NAME=(status, metadata)."""
    GC_STATE.write_text(json.dumps({'ready': list(ready), 'beads': {
        name: {'status': status, 'metadata': metadata} for name, (status, metadata) in rows.items()}}))


def attempt(bead, stage, iteration, **extra):
    role = {'red': 'pilot-test-author', 'green': 'pilot-implementer'}[stage]
    # As Gas City 1.5.1 writes them: a retry carries gc.kind=task, a first attempt has no gc.kind.
    return {'gc.routed_to': role, 'gc.iteration': str(iteration), 'gc.attempt': str(iteration),
            'gc.work_dir': f'{RUN}/{bead}/{stage}', **({'gc.kind': 'task'} if iteration > 1 else {}), **extra}


@contextmanager
def seat(launch, role='pilot-test-author'):
    """Hold the seat as the guard does while it calls prepare or runs a worker."""
    with (STATE / 'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        INFLIGHT.mkdir()
        (INFLIGHT / 'incident.json').write_text(json.dumps({
            'id': launch, 'role': role, 'class': 'reservation', 'reaped_all': False,
            'incarnation': incarnation(), 'phase': 'prepare', 'deadline': monotonic() + 30}))
        try:
            yield
        finally:
            shutil.rmtree(INFLIGHT)


def prepare(role, launch=None, expected=0, held=True):
    launch = launch or str(uuid4())
    argv = [STAGE, 'prepare', role, launch]
    if held:
        with seat(launch, role):
            done = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    else:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    assert done.returncode == expected, (done.returncode, done.stdout, done.stderr)
    return done.stdout, launch


def gate(bead, stage, name, iteration, expected, timeout=90, **env):
    done = subprocess.run([STAGE, 'gate'], cwd=RUN / bead / stage, timeout=timeout, capture_output=True, text=True,
                          env={'GC_BEAD_ID': name, 'GC_ITERATION': str(iteration), 'HOME': str(CITY),
                               'PATH': '/usr/bin:/bin', **env})
    assert done.returncode == expected, (done.returncode, done.stdout, done.stderr)


def judge(result, check=None, **more):
    JUDGE_MODE.write_text(json.dumps(dict(result=result, **({'check': check} if check else {}), **more)))


def commit(bead, stage, name, content):
    tree = RUN / bead / stage
    (tree / name).write_text(content)
    git('add', '--', name, cwd=tree)
    git('commit', '-qm', f'{bead} {stage}', cwd=tree)
    return git('rev-parse', 'HEAD', cwd=tree)


def clean(bead, stage, parent):
    tree = RUN / bead / stage
    assert git('rev-parse', 'HEAD', cwd=tree) == parent
    assert git('status', '--porcelain', '--untracked-files=all', '--ignored', cwd=tree) == ''


def setup():
    STATE.mkdir(parents=True)
    REPO.mkdir()
    git('init', '-q', '-b', 'main')
    (REPO / 'main.go').write_text('package main\n')
    git('add', 'main.go')
    git('commit', '-qm', 'Seed')
    base = git('rev-parse', 'HEAD')
    (RUN / 'packs').mkdir(parents=True)
    plan = json.dumps({'schema': 2, 'base_commit': base, 'beads': [{'id': f'C{n}'} for n in (1, 2, 3)]}).encode()
    (RUN / 'plan.json').write_bytes(plan)
    (RUN / 'manifest.json').write_text(json.dumps({
        'schema': 1, 'kind': 'batch', 'run': 'r1', 'base': base, 'profile': 'test-profile',
        'config_sha256': 'c' * 64, 'plan_sha256': hashlib.sha256(plan).hexdigest(), 'beads': ['C1', 'C2', 'C3']}))
    for bead in ('C1', 'C2', 'C3'):
        for role in ('test-author', 'implementer'):
            (RUN / 'packs' / f'{bead}.{role}.json').write_text(json.dumps({'bead_id': bead, 'role': role}))
    (RUN / 'ledger.jsonl').touch()
    return base


def prepare_answers(base):
    # Nothing ready: decline, and nothing is recorded.
    beads(a1=('open', attempt('C1', 'red', 1)))
    assert prepare('pilot-test-author')[0] == 'decline\n' and not ledger() and not (RUN / 'C1').exists()
    # A single-bead pilot uses the same role: run, with no worktree change.
    beads(['p1'], p1=('open', {'gc.routed_to': 'pilot-test-author', 'gc.iteration': '1',
                                'gc.work_dir': '/factory/pilot-runs/pilot-1/tests'}))
    assert prepare('pilot-test-author')[0] == 'run\n' and not ledger()
    # Only the guard that holds the seat for this launch may prepare.
    beads(['a1'], a1=('open', attempt('C1', 'red', 1)))
    prepare('pilot-test-author', expected=1, held=False)
    with seat('another-launch'):
        assert subprocess.run([STAGE, 'prepare', 'pilot-test-author', 'this-launch'],
                              capture_output=True).returncode == 1
    prepare('pilot-janitor', expected=1)
    # More than one launchable bead for the role is a failure.
    beads(['a1'], a1=('open', attempt('C1', 'red', 1)), stray=('in_progress', attempt('C2', 'red', 1)))
    prepare('pilot-test-author', expected=1)
    assert not ledger() and not (RUN / 'C1').exists()
    # All first attempts are open; only the ready one for this role counts. Spec, scope-check and
    # other roles' beads are ignored.
    rows = {f'{bead.lower()}-{stage}': ('open', attempt(bead, stage, 1))
            for bead in ('C1', 'C2') for stage in ('red', 'green')}
    rows['spec'] = ('open', {'gc.routed_to': 'pilot-test-author', 'gc.kind': 'spec'})
    rows['scope'] = ('open', {'gc.routed_to': 'pilot-test-author', 'gc.kind': 'scope-check', 'gc.attempt': '2'})
    beads(['c1-red', 'spec', 'scope'], **rows)
    assert prepare('pilot-implementer', role_launch := str(uuid4()))[0] == 'decline\n'
    answer, launch = prepare('pilot-test-author')
    assert answer == 'run\n'
    clean('C1', 'red', base)
    record, = ledger()
    assert (record['type'], record['attempt'], record['bead'], record['stage'], record['iteration'], record['n'],
            record['parent'], record['launch']) == ('launch', 'c1-red', 'C1', 'red', 1, 1, base, launch), record
    assert record['branch'] == f'batch/r1/C1/red/{launch}' == git('branch', '--show-current', cwd=RUN / 'C1/red')
    manifest = json.loads((RUN / 'manifest.json').read_text())
    assert all(record[key] == manifest[key] for key in ('profile', 'config_sha256', 'plan_sha256')), record
    assert record['run'] == 'r1' and role_launch not in (RUN / 'ledger.jsonl').read_text()


def one_verdict_per_attempt(base):
    # Attempt 1 fails for quality. The record carries what the acceptance list names.
    bad = commit('C1', 'red', 'catalog_c1_test.go', f'package main // {SECRET}\n')
    (RUN / 'C1/red/residue.txt').write_text('left behind\n')
    judge('quality', 'red:scope', reason='changed files outside the test', detail='x' * 10000)
    gate('C1', 'red', 'c1-red', 1, 1)
    judging, = ledger('judging')
    verdict, = ledger('verdict')
    assert (verdict['class'], verdict['check'], verdict['commit'], verdict['parent'], verdict['attempt'],
            verdict['bead'], verdict['stage'], verdict['iteration'], verdict['seed']) == (
        'quality', 'red:scope', bad, base, 'c1-red', 'C1', 'red', 1, judging['seed']), verdict
    assert len(verdict['detail']) <= 4096 and verdict['started_at'] <= verdict['ended_at']
    assert verdict['plan_sha256'] == hashlib.sha256((RUN / 'plan.json').read_bytes()).hexdigest()
    call, = judge_calls()
    assert (call['bead'], call['stage'], call['parent'], call['commit'], call['test_commit'], call['seed']) == (
        'C1', 'red', base, bad, None, judging['seed']), call
    assert call['git_dir'] == str(REPO / '.git') and call['plan'] == str(RUN / 'plan.json')
    # Python adds LC_CTYPE itself when it coerces the C locale; nothing else may reach the judge.
    assert call['sid'] == call['pid'] and set(call['environment']) - {'LC_CTYPE'} == {'HOME', 'PATH'}, call
    # Gas City reruns the check after a crash between our write and its own: same verdict, nothing new.
    judge('pass')
    gate('C1', 'red', 'c1-red', 1, 1)
    assert len(ledger('verdict')) == 1 and len(judge_calls()) == 1 and events('replay')
    # Attempt 2: a clean tree from the accepted parent, the first tree retained, and a pack that
    # names the failed check with at most 4 KiB of gate output, never the earlier diff.
    beads(['c1-red-2'], **{'c1-red': ('closed', attempt('C1', 'red', 1)),
                           'c1-red-2': ('open', attempt('C1', 'red', 2))})
    assert prepare('pilot-test-author')[0] == 'run\n'
    clean('C1', 'red', base)
    retained = RUN / 'C1/attempts/red-1'
    assert git('rev-parse', 'HEAD', cwd=retained) == bad and (retained / 'residue.txt').exists()
    pack = json.loads((RUN / 'packs/C1.test-author.json').read_text())
    assert pack['previous_attempt']['check'] == 'red:scope' and pack['bead_id'] == 'C1', pack
    assert 'changed files outside the test' in pack['previous_attempt']['output']
    assert len(pack['previous_attempt']['output'].encode()) <= 4096
    assert SECRET not in json.dumps(pack) and set(pack['previous_attempt']) == {'check', 'output'}
    red = commit('C1', 'red', 'catalog_c1_test.go', 'package main // good\n')
    gate('C1', 'red', 'c1-red-2', 2, 0)
    assert [row['class'] for row in ledger('verdict')] == ['quality', 'pass']
    # Green starts from the accepted red commit, and the judge gets both commits.
    beads(['c1-green'], **{'c1-green': ('open', attempt('C1', 'green', 1))})
    assert prepare('pilot-test-author')[0] == 'decline\n'
    assert prepare('pilot-implementer')[0] == 'run\n'
    clean('C1', 'green', red)
    green = commit('C1', 'green', 'code.go', 'package main\n')
    gate('C1', 'green', 'c1-green', 1, 0)
    call = judge_calls()[-1]
    assert (call['stage'], call['parent'], call['test_commit'], call['commit']) == ('green', base, red, green), call
    verdict = ledger('verdict')[-1]
    assert (verdict['parent'], verdict['test_commit'], verdict['commit']) == (red, red, green), verdict
    # The next bead starts from the accepted green commit.
    beads(['c2-red'], **{'c2-red': ('open', attempt('C2', 'red', 1))})
    assert prepare('pilot-test-author')[0] == 'run\n'
    clean('C2', 'red', green)
    return green


def relaunch_limit(parent):
    # The session died after claiming and Gas City reopened the bead: the second launch is clean
    # and the third is refused.
    tree = RUN / 'C2/red'
    (tree / 'half-written.go').write_text('package main\n')
    (REPO / '.git/index.lock').touch()  # A killed worker's leftovers must not block the launch.
    beads(['c2-red'], **{'c2-red': ('open', attempt('C2', 'red', 1))})
    assert prepare('pilot-test-author')[0] == 'run\n'
    clean('C2', 'red', parent)
    assert (RUN / 'C2/attempts/red-1/half-written.go').exists()
    assert [row['n'] for row in ledger('launch') if row['attempt'] == 'c2-red'] == [1, 2]
    answer, refused = prepare('pilot-test-author')
    assert answer == 'limit\n' and not (RUN / 'C2/attempts/red-2').exists()
    record = ledger('refused')[-1]
    assert (record['attempt'], record['class'], record['launch']) == ('c2-red', 'relaunch_limit', refused), record
    assert prepare('pilot-test-author')[0] == 'limit\n'
    # The guard's hold carries the launch ID, and clear archives it under that ID: two more launches.
    (STATE / 'history' / refused).mkdir(parents=True)
    (STATE / 'history' / refused / 'recovery.json').write_text('{}')
    for number in (1, 2):
        assert prepare('pilot-test-author')[0] == 'run\n'
        assert ledger('launch')[-1]['n'] == number
    assert prepare('pilot-test-author')[0] == 'limit\n'
    clean('C2', 'red', parent)


def cleared():
    """Act as the operator's clear for the newest launch, so the relaunch count starts again."""
    path = STATE / 'history' / ledger('launch')[-1]['launch']
    path.mkdir(parents=True, exist_ok=True)
    (path / 'recovery.json').write_text('{}')


def killed_prepare(parent):
    # Gas City can kill a launch at any step. The next launch still gets a clean tree,
    # and a launch that never answered leaves no record.
    for number, step in enumerate(('worktree prune', 'worktree move', 'worktree add', 'rev-parse HEAD',
                                   'status --porcelain')):
        cleared()
        before = len(ledger())
        (RUN / 'C2/red' / f'dirty-{number}.go').write_text('package main\n')
        Path('/tmp/kill-after').write_text(step)
        answer, _ = prepare('pilot-test-author', expected=-signal.SIGKILL)
        assert answer == '' and len(ledger()) == before and not Path('/tmp/kill-after').exists(), step
        assert prepare('pilot-test-author')[0] == 'run\n', step
        clean('C2', 'red', parent)
        assert len(list((RUN / 'C2/attempts').glob(f'red-*/dirty-{number}.go'))) == 1, step
        assert len(ledger()) == before + 1


def held_claim(parent):
    # Gas City can start the replacement session before it reopens the dead session's claim.
    held = {'c2-red': ('in_progress', attempt('C2', 'red', 1))}
    reopen = lambda: beads(['c2-red'], **{'c2-red': ('open', attempt('C2', 'red', 1))})
    # The wait is a named constant, and leaves the rest of prepare half of the guard's limit.
    limit, = re.findall(r'^PREPARE_LIMIT = (\d+)$', Path(GUARD).read_text(), re.M)
    reopen_wait, = re.findall(r'^REOPEN_WAIT = (\d+)$', Path(STAGE).read_text(), re.M)
    assert 2 * int(reopen_wait) <= int(limit), (reopen_wait, limit)

    def declined(number, expected=0):
        (RUN / 'C2/red/kept.go').write_text('package main\n')
        beads(**held)
        launches, started = len(ledger('launch')), monotonic()
        answer, launch = prepare('pilot-test-author', expected=expected)
        record = ledger()[-1]
        assert monotonic() - started >= 15 and answer == ('' if expected else 'decline\n'), (answer, started)
        assert (record['type'], record['attempt'], record['class'], record['n'], record['launch']) == (
            'refused', 'c2-red', 'claim_held', number, launch), record
        # Cursor never starts, the tree is untouched and nothing is recorded as a launch.
        assert len(ledger('launch')) == launches and (RUN / 'C2/red/kept.go').exists()
        return launch

    # Still held after the wait: decline.
    cleared()
    declined(1)
    # Reopened while prepare waits: one launch. The decline did not count toward the relaunch limit.
    timer = Timer(2, reopen)
    timer.start()
    started = monotonic()
    assert prepare('pilot-test-author')[0] == 'run\n' and monotonic() - started >= 2
    timer.join()
    assert ledger('launch')[-1]['n'] == 1 and len(events('claim-held')) == 1
    clean('C2', 'red', parent)
    # Declines count in a row: the launch started the count again.
    declined(1)
    reopen()
    assert prepare('pilot-test-author')[0] == 'run\n' and ledger('launch')[-1]['n'] == 2
    clean('C2', 'red', parent)
    # A claim that is never reopened ends in a hold: the fourth launch in a row fails.
    cleared()
    for number in (1, 2, 3):
        declined(number)
    failed = declined(4, expected=1)
    fault = events('prepare-failed')[-1]
    assert (fault['launch'], fault['check']) == (failed, 'infra:bead') and 'still claimed' in fault['reason'], fault
    # The operator clears that hold: the count starts again, and no decline was counted as a launch.
    (STATE / 'history' / failed).mkdir(parents=True)
    (STATE / 'history' / failed / 'recovery.json').write_text('{}')
    declined(1)
    reopen()
    assert prepare('pilot-test-author')[0] == 'run\n' and ledger('launch')[-1]['n'] == 1
    clean('C2', 'red', parent)
    assert len(events('claim-held')) == 7


def start_gate(bead, stage, name, iteration, dispatcher=False):
    """Start a gate. With dispatcher=True its parent is a separate process the test can kill."""
    env = {'GC_BEAD_ID': name, 'GC_ITERATION': str(iteration), 'HOME': str(CITY), 'PATH': '/usr/bin:/bin'}
    if not dispatcher:
        return subprocess.Popen([STAGE, 'gate'], cwd=RUN / bead / stage, env=env), None
    code = ('import subprocess, sys\n'
            'gate = subprocess.Popen(sys.argv[1:])\n'
            'print(gate.pid, flush=True)\n'
            'sys.exit(gate.wait())\n')
    parent = subprocess.Popen([sys.executable, '-I', '-c', code, STAGE, 'gate'], cwd=RUN / bead / stage, env=env,
                              stdout=subprocess.PIPE, text=True)
    return parent, int(parent.stdout.readline())


def gone(pid):
    try:
        return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0] == 'Z'
    except (FileNotFoundError, ProcessLookupError):
        return True


def gate_faults(parent):
    # A transient fault recovers in place: one verdict, no hold.
    red = commit('C2', 'red', 'catalog_c2_test.go', 'package main // c2\n')
    (RUN / 'manifest.json').rename(RUN / 'manifest.away')
    judge('pass')
    calls = len(judge_calls())
    gate_process, _ = start_gate('C2', 'red', 'c2-red', 1)
    fault = wait(lambda: events('infrastructure'))[-1]
    assert fault['check'] == 'infra:manifest' and fault['number'] == 1 and gate_process.poll() is None
    (RUN / 'manifest.away').rename(RUN / 'manifest.json')
    assert gate_process.wait(timeout=20) == 0 and not HOLD.exists() and len(events('infrastructure')) == 1
    assert ledger('verdict')[-1]['commit'] == red and len(judge_calls()) == calls + 1
    # A persistent fault: hold, suspend, no verdict and no exit. After the operator clears it,
    # the same commit is judged.
    beads(['c2-green'], **{'c2-green': ('open', attempt('C2', 'green', 1))})
    assert prepare('pilot-implementer')[0] == 'run\n'
    green = commit('C2', 'green', 'batch.go', 'package main\n')
    (RUN / 'ledger.jsonl').rename(RUN / 'ledger.away')
    judge('quality', 'green:scope', reason='undeclared file')
    gate_process, _ = start_gate('C2', 'green', 'c2-green', 1)
    held = wait(lambda: HOLD.exists() and json.loads((HOLD / 'incident.json').read_text()), seconds=45)
    assert (held['class'], held['check'], held['attempt'], held['bead'], held['stage'], held['provider']) == (
        'gate_infrastructure', 'infra:ledger', 'c2-green', 'C2', 'green', None), held
    assert [row['number'] for row in events('infrastructure')[1:]] == [1, 2, 3]
    wait(lambda: Path('/tmp/gc-suspends').exists() and events('suspend'))
    sleep(1)
    assert gate_process.poll() is None and len(judge_calls()) == calls + 1
    assert not (RUN / 'ledger.jsonl').exists(), 'the gate must never create a ledger'
    (RUN / 'ledger.away').rename(RUN / 'ledger.jsonl')
    shutil.rmtree(HOLD)
    assert gate_process.wait(timeout=20) == 1
    verdict = ledger('verdict')[-1]
    assert (verdict['check'], verdict['commit'], verdict['class']) == ('green:scope', green, 'quality'), verdict
    return red


def signals_and_kills(red):
    beads(['c2-green-2'], **{'c2-green': ('closed', attempt('C2', 'green', 1)),
                             'c2-green-2': ('open', attempt('C2', 'green', 2))})
    assert prepare('pilot-implementer')[0] == 'run\n'
    assert json.loads((RUN / 'packs/C2.implementer.json').read_text())['previous_attempt']['check'] == 'green:scope'
    head = commit('C2', 'green', 'batch.go', 'package main // again\n')
    verdicts = len(ledger('verdict'))
    judge('pass', sleep=60)
    # A gate that starts under a gate hold goes straight to polling.
    HOLD.mkdir()
    (HOLD / 'incident.json').write_text(json.dumps({'id': 'earlier', 'class': 'gate_infrastructure'}))
    calls = len(judge_calls())
    dispatcher, pid = start_gate('C2', 'green', 'c2-green-2', 2, dispatcher=True)
    wait(lambda: events('hold-poll'))
    sleep(.5)
    assert len(judge_calls()) == calls
    shutil.rmtree(HOLD)
    # The signal rule: stop the judge, write nothing, and outlive the dispatcher, but not for long.
    for number, sig in enumerate((signal.SIGHUP, signal.SIGTERM, signal.SIGINT), 1):
        if dispatcher is None:
            dispatcher, pid = start_gate('C2', 'green', 'c2-green-2', 2, dispatcher=True)
        call = wait(lambda: len(judge_calls()) == calls + number and judge_calls()[-1], seconds=15)
        Path('/tmp/judge-stopped').unlink(missing_ok=True)
        os.kill(pid, sig)
        wait(lambda: Path('/tmp/judge-stopped').exists() and gone(call['pid']))
        sleep(1)
        assert dispatcher.poll() is None and not gone(pid), 'the gate exited before its dispatcher'
        assert events('gate-signal')[-1]['signal'] == sig
        dispatcher.kill()
        wait(lambda: gone(pid), seconds=3)
        dispatcher.wait()
        dispatcher = None
    # An orphan at the barrier leaves, and frees the gate lock.
    with seat('worker-launch', 'pilot-implementer'):
        waits = len(events('barrier-wait'))
        dispatcher, pid = start_gate('C2', 'green', 'c2-green-2', 2, dispatcher=True)
        wait(lambda: len(events('barrier-wait')) > waits)
        dispatcher.kill()
        wait(lambda: gone(pid), seconds=3)
        dispatcher.wait()
        with (RUN / 'gate.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # The gate waits while the worker holds the seat, then judges once it is released.
        waits = len(events('barrier-wait'))
        gate_process, _ = start_gate('C2', 'green', 'c2-green-2', 2)
        wait(lambda: len(events('barrier-wait')) > waits)
        sleep(.5)
        assert len(judge_calls()) == calls + 3 and gate_process.poll() is None
    call = wait(lambda: len(judge_calls()) == calls + 4 and judge_calls()[-1], seconds=15)
    # SIGKILL in the middle of judging: the judge does not outlive the gate.
    Path('/tmp/judge-stopped').unlink(missing_ok=True)
    gate_process.kill()
    gate_process.wait()
    wait(lambda: Path('/tmp/judge-stopped').exists() and gone(call['pid']))
    # Every rerun judged the same commit with the same seed, and wrote nothing.
    record, = [row for row in ledger('judging') if row['attempt'] == 'c2-green-2']
    assert {(row['commit'], row['seed'], row['test_commit']) for row in judge_calls()[calls:]} == {
        (head, record['seed'], red)}
    assert len(ledger('verdict')) == verdicts
    # A write that was cut short was never returned: it is dropped, and the rerun gives one verdict.
    with (RUN / 'ledger.jsonl').open('a') as out:
        out.write('{"type": "verdict", "attempt": "c2-green-2", "class": "pa')
    judge('pass')
    gate('C2', 'green', 'c2-green-2', 2, 0)
    gate('C2', 'green', 'c2-green-2', 2, 0)
    assert len(ledger('verdict')) == verdicts + 1 and ledger('verdict')[-1]['commit'] == head
    assert len([row for row in ledger('judging') if row['attempt'] == 'c2-green-2']) == 1
    return head


def worker_reports(parent):
    # A blocked worker: the gate reads factory.blocked from the attempt bead and asks no judge.
    beads(['c3-red'], **{'c3-red': ('open', attempt('C3', 'red', 1))})
    assert prepare('pilot-test-author')[0] == 'run\n'
    clean('C3', 'red', parent)
    (RUN / 'C3/red/notes.txt').write_text('unfinished\n')
    blocked = attempt('C3', 'red', 1, **{'factory.blocked': 'the criteria contradict each other', 'gc.outcome': 'pass'})
    beads(**{'c3-red': ('closed', blocked)})
    calls = len(judge_calls())
    gate('C3', 'red', 'c3-red', 1, 1)
    verdict = ledger('verdict')[-1]
    assert (verdict['check'], verdict['class'], verdict['commit'], verdict['attempt']) == (
        'worker:blocked', 'quality', None, 'c3-red'), verdict
    assert 'contradict' in verdict['reason'] and len(judge_calls()) == calls
    beads(['c3-red-2'], **{'c3-red': ('closed', blocked), 'c3-red-2': ('open', attempt('C3', 'red', 2))})
    assert prepare('pilot-test-author')[0] == 'run\n'
    clean('C3', 'red', parent)
    assert json.loads((RUN / 'packs/C3.test-author.json').read_text())['previous_attempt']['check'] == 'worker:blocked'
    # A worker that disobeys and sets gc.outcome=fail: Gas City skips the check and spends the attempt.
    # The next launch is still clean, and it records the gap.
    (RUN / 'C3/red/abandoned.go').write_text('package main\n')
    failed = attempt('C3', 'red', 2, **{'gc.outcome': 'fail'})
    beads(['c3-red-3'], **{'c3-red-2': ('closed', failed), 'c3-red-3': ('open', attempt('C3', 'red', 3))})
    verdicts = len(ledger('verdict'))
    assert prepare('pilot-test-author')[0] == 'run\n'
    clean('C3', 'red', parent)
    gap, = ledger('verdict')[verdicts:]
    assert (gap['check'], gap['class'], gap['attempt'], gap['iteration'], gap['commit']) == (
        'worker:self-failed', 'quality', 'c3-red-2', 2, None), gap
    pack = json.loads((RUN / 'packs/C3.test-author.json').read_text())
    assert pack['previous_attempt']['check'] == 'worker:self-failed', pack


def refused(module, check, action):
    try:
        result = action()
    except module.Infrastructure as exc:
        assert exc.check == check, (check, exc.check, exc.reason)
    else:
        raise AssertionError(f'expected {check}, got {result!r}')


def never_a_guess(parent):
    """Rules that would each cost a 25-second hold through the command, called directly instead."""
    loader = importlib.machinery.SourceFileLoader('batch_stage', STAGE)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader('batch_stage', loader))
    sys.dont_write_bytecode = True
    loader.exec_module(module)
    head = commit('C3', 'red', 'catalog_c3_test.go', 'package main // c3\n')
    os.chdir(RUN / 'C3/red')
    os.environ.update(GC_BEAD_ID='c3-red-3', GC_ITERATION='3')
    gate_ = module.Gate(os.getppid())
    run = module.Run(RUN)
    run.load()

    def put(path, **data):
        shutil.rmtree(path, ignore_errors=True)
        path.mkdir()
        (path / 'incident.json').write_text(json.dumps(data))

    # The barrier: a free seat lock alone proves nothing.
    here, elsewhere = incarnation(), '01234567-89ab-cdef-0123-456789abcdef:42'
    assert gate_.marker_problem() is None
    for path, data, problem in (
        (INFLIGHT, {'id': 'a', 'incarnation': here, 'reaped_all': False}, True),
        (INFLIGHT, {'id': 'a', 'incarnation': here, 'reaped_all': True}, True),
        (INFLIGHT, {'id': 'a', 'incarnation': elsewhere, 'reaped_all': False}, False),
        (INFLIGHT, {'id': 'a', 'incarnation': 'not an incarnation'}, True),
        (HOLD, {'id': 'b', 'class': 'worker_wall_time_exceeded', 'incarnation': here, 'reaped_all': True}, False),
        (HOLD, {'id': 'b', 'class': 'worker_wall_time_exceeded', 'incarnation': here, 'reaped_all': False}, True),
        (HOLD, {'id': 'b', 'class': 'worker_stop_incomplete', 'incarnation': here}, True),
        (HOLD, {'id': 'b', 'class': 'worker_stop_incomplete', 'incarnation': elsewhere, 'reaped_all': False}, False),
        (HOLD, {'id': 'b', 'class': 'gate_infrastructure'}, False),
    ):
        put(path, **data)
        assert bool(gate_.marker_problem()) == problem, (path.name, data, gate_.marker_problem())
        if problem:
            refused(module, 'infra:barrier', gate_.barrier)
        shutil.rmtree(path)
    HOLD.mkdir()
    assert gate_.marker_problem() and not shutil.rmtree(HOLD)
    # Only the judging module's own pass or quality verdict for this exact request counts.
    for mode, check in (
        ({'result': 'pass', 'exit': 10}, 'infra:judge-output'),
        ({'result': 'quality', 'check': 'red:scope', 'exit': 0}, 'infra:judge-output'),
        ({'result': 'quality', 'check': 'red:scope', 'exit': 1}, 'infra:judge-output'),
        ({'result': 'pass', 'check': 'red:scope'}, 'infra:judge-output'),
        ({'result': 'quality', 'check': 'red:pass'}, 'infra:judge-output'),
        ({'result': 'pass', 'change': {'commit': parent}}, 'infra:judge-output'),
        ({'result': 'pass', 'change': {'bead': 'C2'}}, 'infra:judge-output'),
        ({'result': 'pass', 'change': {'seed': 6}}, 'infra:judge-output'),
        ({'result': 'pass', 'change': {'plan_sha256': 'd' * 64}}, 'infra:plan-mismatch'),
        ({'result': 'infrastructure', 'check': 'infra:toolchain'}, 'infra:toolchain'),
        ({'result': 'infrastructure', 'check': 'input:plan', 'exit': 0}, 'input:plan'),
        ({'raw': 'PASS\n'}, 'infra:judge-output'),
        ({'raw': ''}, 'infra:judge-output'),
        ({'raw': '{"result": "pass"}\n'}, 'infra:judge-output'),
    ):
        JUDGE_MODE.write_text(json.dumps(mode))
        refused(module, check, lambda: gate_.judge(run, parent, None, head, 5))
    judge('pass')
    assert gate_.judge(run, parent, None, head, 5) == ('pass', 'red:pass', 'stand-in reason', '')
    module.JUDGE_LIMIT = 1
    judge('pass', sleep=30)
    refused(module, 'infra:judge-timeout', lambda: gate_.judge(run, parent, None, head, 5))
    wait(lambda: Path('/tmp/judge-stopped').exists())
    # A gate that inspected nothing never passes.
    judge('pass')
    verdicts = len(ledger('verdict'))
    for rename in ('ledger.jsonl', 'manifest.json', 'plan.json'):
        (RUN / rename).rename(RUN / 'away')
        refused(module, 'infra:ledger' if rename == 'ledger.jsonl' else 'infra:manifest', gate_.judge_once)
        (RUN / 'away').rename(RUN / rename)
    plan = (RUN / 'plan.json').read_bytes()
    (RUN / 'plan.json').write_bytes(plan + b'\n')
    refused(module, 'infra:manifest', gate_.judge_once)
    (RUN / 'plan.json').write_bytes(plan)
    saved = (RUN / 'ledger.jsonl').read_bytes()
    (RUN / 'ledger.jsonl').write_bytes(saved + b'not a record\n')
    refused(module, 'infra:ledger', gate_.judge_once)
    (RUN / 'ledger.jsonl').write_bytes(saved)
    GC_STATE.write_text(json.dumps({'ready': [], 'beads': {}, 'fail': ['show']}))
    refused(module, 'infra:bead', gate_.judge_once)
    beads(**{'c3-red-3': ('closed', attempt('C3', 'red', 3))})
    os.environ['GC_BEAD_ID'] = 'never-launched'  # An attempt prepare never recorded has nothing to judge.
    refused(module, 'infra:ledger', module.Gate(os.getppid()).judge_once)
    os.environ['GC_BEAD_ID'] = 'c3-red-3'
    os.chdir('/')
    refused(module, 'infra:context', module.Gate(os.getppid()).judge_once)
    os.chdir(RUN / 'C3/red')
    for name, value in (('GC_ITERATION', ''), ('GC_ITERATION', '2'), ('GC_BEAD_ID', '')):
        saved_value, os.environ[name] = os.environ[name], value
        refused(module, 'infra:ledger' if value == '2' else 'infra:context', module.Gate(os.getppid()).judge_once)
        os.environ[name] = saved_value
    assert len(ledger('verdict')) == verdicts and not HOLD.exists()


def main():
    base = setup()
    prepare_answers(base)
    green = one_verdict_per_attempt(base)
    relaunch_limit(green)
    killed_prepare(green)
    held_claim(green)
    red = gate_faults(green)
    accepted = signals_and_kills(red)
    worker_reports(accepted)
    never_a_guess(accepted)
    print('Passed: batch-stage')


if __name__ == '__main__':
    sys.exit(main())
