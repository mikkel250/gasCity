"""Offline batch-stage tests, invoked only by ./run inside its disposable container.

Real Git and a real seat lock; Gas City, the judging module and the pack renderer are stand-ins.
`batch` shares one run and executes in order, like the stages of a batch. Every
other group makes its own run, so `./run GROUP...` can run it alone.
"""
import ast
from contextlib import contextmanager
import errno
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
from threading import Event, Thread, Timer
from time import monotonic, sleep
import tomllib
from types import SimpleNamespace
from uuid import uuid4

STAGE = '/opt/factory/pilot-workflow/batch-stage'
PILOT_BATCH = '/opt/factory/pilot-workflow/pilot-batch'
GUARD = '/opt/factory/pilot-workflow/cursor-guard'
CITY = Path('/factory/city')
STATE = CITY / '.gc/runtime/cursor-guard'
HOLD, INFLIGHT = STATE / 'hold', STATE / 'inflight'
REPO = Path('/factory/pilot')
RUN = Path('/factory/pilot-runs/r1')
GC_STATE, JUDGE_MODE, JUDGE_CALLS = Path('/tmp/gc-state.json'), Path('/tmp/judge-mode'), Path('/tmp/judge-calls')
PACK_MODE, PACK_CALLS = Path('/tmp/pack-mode'), Path('/tmp/pack-calls')
PACK_SHA256 = '5' * 64  # For a launch that a test writes to the ledger itself.
GIT = ['/usr/bin/git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid']
DIFF_MARKER = 'EARLIER_DIFF_MARKER'
SPEC = b'- **R1.** The stand-in spec of these runs.\n'
COMMANDS = {'set': 'stand-in', 'compared': 3, 'complete': True}  # As the stand-in judge gives them.
ROLE = {'red': 'pilot-test-author', 'green': 'pilot-implementer'}
PROFILES = Path('/profiles')
# Profiles as ./run has root write them: name, text, mode, and the longest reservation in seconds.
ROOT_PROFILES = (
    ('minutes', '{"worker_wall_time": "30m"}', 0o644, 1800), ('hours', '{"worker_wall_time": "2h"}', 0o444, 7200),
    ('seconds', '{"worker_wall_time": "90s"}', 0o644, 90), ('short', '{"worker_wall_time": "5s"}', 0o644, 30),
    ('longest', '{"worker_wall_time": "9223372036s"}', 0o644, 9223372036),
    ('over-range', '{"worker_wall_time": "9223372037s"}', 0o644, 30),
    ('null', '{"worker_wall_time": null}', 0o644, 30), ('zero', '{"worker_wall_time": "0m"}', 0o644, 30),
    ('empty', '{}', 0o644, 30), ('list', '[]', 0o644, 30), ('cut', '{', 0o644, 30), ('deep', '[' * 100000, 0o644, 30),
    ('group-writable', '{"worker_wall_time": "30m"}', 0o664, 30),
    ('world-writable', '{"worker_wall_time": "30m"}', 0o646, 30))
assert Path('/.dockerenv').exists()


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


def pack_calls():
    return [json.loads(line) for line in PACK_CALLS.read_text().splitlines()] if PACK_CALLS.exists() else []


def published(launched):
    """The pack of this launch record, if its hash names the kept copy."""
    data = (RUN / 'packs' / f'{launched["pack_sha256"]}.json').read_bytes()
    assert hashlib.sha256(data).hexdigest() == launched['pack_sha256'], launched
    return json.loads(data)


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
    publish({'ready': list(ready), 'beads': {
        name: {'status': status, 'metadata': metadata} for name, (status, metadata) in rows.items()}})


def publish(state):
    """Replace the bead store in one step: the stand-in gc must never read half of it."""
    staged = GC_STATE.with_name(GC_STATE.name + '.tmp')
    staged.write_text(json.dumps(state))
    staged.replace(GC_STATE)


def attempt(bead, stage, iteration, **extra):
    role = ROLE[stage]
    # As Gas City 1.5.1 writes them: a retry carries gc.kind=task, a first attempt has no gc.kind.
    return {'gc.routed_to': role, 'gc.iteration': str(iteration), 'gc.attempt': str(iteration),
            'gc.work_dir': f'{RUN}/{bead}/{stage}', **({'gc.kind': 'task'} if iteration > 1 else {}), **extra}


@contextmanager
def seat(launch, role='pilot-test-author', **fields):
    """Hold the seat as the guard does while it calls prepare or runs a worker."""
    with (STATE / 'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        put_marker(INFLIGHT, incident(id=launch, role=role, **fields))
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
    return git('rev-parse', 'HEAD')


class Blocked(BaseException):
    """The code under test never came back. Not an Exception, so that a gate does not take it for a fault."""


@contextmanager
def limited(seconds):
    """Fail, instead of hanging the group, if the body is still waiting after this long."""
    def expire(_sig, _frame):
        raise Blocked(f'still waiting after {seconds} seconds')

    before = signal.signal(signal.SIGALRM, expire)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, before)


def fifo(path, _kept):
    """A FIFO that nobody reads or writes."""
    os.mkfifo(path)


@contextmanager
def replaced(path, put):
    """A FIFO, or a symlink to the file itself, in place of this file until the body or restore() ends it."""
    kept = path.with_name(path.name + '.kept')
    if path.exists():
        path.rename(kept)
    put(path, kept)

    def restore():
        path.unlink()
        if kept.exists():
            kept.rename(path)

    try:
        yield restore
    finally:
        if path.is_fifo() or path.is_symlink():
            restore()


def incident(kind='reservation', **change):
    """The text of an incident of this class as the guard or the gate writes it, except for the changes."""
    data = {'id': str(uuid4()), 'class': kind, 'provider': None}
    if kind != 'gate_infrastructure':
        data.update(role='pilot-implementer', incarnation=incarnation(), phase='worker', deadline=monotonic() + 30,
                    reaped_all=False)
    return json.dumps(dict(data, **change))


def put_marker(path, text):
    """Publish a marker whose incident is this text, in one step like the guard and the gate."""
    pending = STATE / 'pending-marker'
    pending.mkdir()
    (pending / 'incident.json').write_text(text)
    pending.rename(path)


def fresh_fixtures():
    """Forget what an earlier group left in the stand-ins and beside the guard's markers, so any order works."""
    os.chdir('/')
    assert not HOLD.exists() and not INFLIGHT.exists()
    for name in ('gc-state.json', 'gc-suspends', 'judge-mode', 'judge-calls', 'judge-stopped', 'killed-git', 'pack-mode',
                 'pack-calls'):
        Path('/tmp', name).unlink(missing_ok=True)
    (STATE / 'stage.log').unlink(missing_ok=True)


def new_run(name, base, count=3):
    """Create an empty run on the seed commit and point the helpers above at it."""
    global RUN
    RUN = Path('/factory/pilot-runs') / name
    names = [f'C{n}' for n in range(1, count + 1)]
    RUN.mkdir(parents=True)
    plan = json.dumps({'schema': 2, 'base_commit': base, 'spec_sha256': hashlib.sha256(SPEC).hexdigest(),
                       'beads': [{'id': bead} for bead in names]}).encode()
    (RUN / 'plan.json').write_bytes(plan)
    (RUN / 'spec.md').write_bytes(SPEC)
    (RUN / 'manifest.json').write_text(json.dumps({
        'schema': 1, 'kind': 'batch', 'run': name, 'base': base, 'profile': 'test-profile',
        'config_sha256': 'c' * 64, 'plan_sha256': hashlib.sha256(plan).hexdigest(), 'beads': names}))
    (RUN / 'ledger.jsonl').touch()


def launch(bead, stage, name, iteration=1):
    """Make one attempt ready and prepare it, as a guard launch would."""
    beads([name], **{name: ('open', attempt(bead, stage, iteration))})
    answer, launch_id = prepare(ROLE[stage])
    assert answer == 'run\n', answer
    return launch_id


def state_events(name):
    """Events logged before a run was known: they go beside the guard's markers."""
    log = STATE / 'stage.log'
    rows = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return [row for row in rows if row['event'] == name]


def prepare_answers(base):
    # Nothing ready: decline, and nothing is recorded.
    beads(a1=('open', attempt('C1', 'red', 1)))
    assert prepare('pilot-test-author')[0] == 'decline\n' and not ledger() and not (RUN / 'C1').exists()
    # A single-bead pilot uses the same role: run, with no worktree change. single_bead_shapes has the rest.
    beads(['p1'], p1=('open', {'gc.routed_to': 'pilot-test-author', 'gc.iteration': '1',
                                'gc.work_dir': '/factory/pilot-runs/run-a1B2c3D4/tests'}))
    assert prepare('pilot-test-author')[0] == 'run\n' and not ledger()
    # Only the guard that holds the seat for this launch may prepare.
    beads(['a1'], a1=('open', attempt('C1', 'red', 1)))
    prepare('pilot-test-author', expected=1, held=False)
    with seat(str(uuid4())):
        assert subprocess.run([STAGE, 'prepare', 'pilot-test-author', str(uuid4())],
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
    bad = commit('C1', 'red', 'catalog_c1_test.go', f'package main // {DIFF_MARKER}\n')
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
    assert call['spec'] == str(RUN / 'spec.md')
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
    assert DIFF_MARKER not in json.dumps(pack) and set(pack['previous_attempt']) == {'check', 'output'}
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
    assert verdict['commands'] == COMMANDS and not any('commands' in row for row in ledger() if row['stage'] == 'red')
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
    assert int(limit) == stage_module().PREPARE_LIMIT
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


def start_gate(bead, stage, name, iteration, dispatcher=False, program=(STAGE, 'gate')):
    """Start a gate. With dispatcher=True its parent is a separate process the test can kill."""
    env = {'GC_BEAD_ID': name, 'GC_ITERATION': str(iteration), 'HOME': str(CITY), 'PATH': '/usr/bin:/bin'}
    if not dispatcher:
        return subprocess.Popen([STAGE, 'gate'], cwd=RUN / bead / stage, env=env), None
    code = ('import subprocess, sys\n'
            'gate = subprocess.Popen(sys.argv[1:])\n'
            'print(gate.pid, flush=True)\n'
            'sys.exit(gate.wait())\n')
    parent = subprocess.Popen([sys.executable, '-I', '-c', code, *program], cwd=RUN / bead / stage, env=env,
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
    put_marker(HOLD, incident('gate_infrastructure'))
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
    with seat(str(uuid4()), 'pilot-implementer'):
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


def stage_module():
    """batch-stage as a module, for rules that would each cost a 25-second hold through the command."""
    return load('batch_stage', STAGE)


def load(name, path):
    if name not in sys.modules:
        loader = importlib.machinery.SourceFileLoader(name, path)
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
        sys.dont_write_bytecode = True
        loader.exec_module(module)
        sys.modules[name] = module
    return sys.modules[name]


@contextmanager
def patched(target, **values):
    """Replace attributes of a module, class or object, and put them back."""
    saved = {name: getattr(target, name) for name in values}
    for name, value in values.items():
        setattr(target, name, value)
    try:
        yield
    finally:
        for name, value in saved.items():
            setattr(target, name, value)


def in_stage(bead, stage, name, iteration=1):
    """A gate for this attempt in this process, started as the check would start it."""
    os.chdir(RUN / bead / stage)
    os.environ.update(GC_BEAD_ID=name, GC_ITERATION=str(iteration))
    return stage_module().Gate(os.getppid())


def stopped(module, action):
    """The action must end in the gate's stop, with nothing returned."""
    try:
        result = action()
    except module.Stopped:
        return
    finally:
        module.stop_signal = None
    raise AssertionError(f'expected a stop, got {result!r}')


class Operator(Thread):
    """Acts once on the next hold from another thread, as an operator would."""

    def __init__(self, respond):
        super().__init__(daemon=True)
        self.respond, self.incident = respond, None
        self.start()

    def run(self):
        self.incident = wait(lambda: HOLD.exists() and json.loads((HOLD / 'incident.json').read_text()), seconds=40)
        self.respond()

    def held(self):
        """The incident it acted on."""
        self.join(45)
        assert self.incident and not self.is_alive(), 'no hold was published'
        return self.incident


def never_a_guess(parent):
    module = stage_module()
    head = commit('C3', 'red', 'catalog_c3_test.go', 'package main // c3\n')
    gate_ = in_stage('C3', 'red', 'c3-red-3', 3)
    run = module.Run(RUN)
    run.load()

    # The barrier: a free seat lock alone proves nothing.
    elsewhere = '01234567-89ab-cdef-0123-456789abcdef:42'
    assert gate_.marker_problem() is None
    for path, kind, change, problem in (
        (INFLIGHT, 'reservation', {}, True),
        (INFLIGHT, 'cli_exit_failure', {'reaped_all': True}, True),
        (INFLIGHT, 'reservation', {'incarnation': elsewhere}, False),
        (INFLIGHT, 'reservation', {'incarnation': 'not an incarnation'}, True),
        (INFLIGHT, 'gate_infrastructure', {}, True),
        (HOLD, 'worker_wall_time_exceeded', {'reaped_all': True}, False),
        (HOLD, 'worker_wall_time_exceeded', {}, True),
        (HOLD, 'worker_stop_incomplete', {'reaped_all': None}, True),
        (HOLD, 'worker_stop_incomplete', {'incarnation': elsewhere}, False),
        (HOLD, 'gate_infrastructure', {}, False),
    ):
        put_marker(path, incident(kind, **change))
        assert bool(gate_.marker_problem()) == problem, (path.name, kind, change, gate_.marker_problem())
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
        ({'result': 'pass', 'commands': COMMANDS}, 'infra:judge-output'),  # Only a green commit has any.
        ({'result': 'infrastructure', 'check': 'infra:toolchain'}, 'infra:toolchain'),
        ({'result': 'infrastructure', 'check': 'input:plan', 'exit': 0}, 'input:plan'),
        ({'raw': 'PASS\n'}, 'infra:judge-output'),
        ({'raw': ''}, 'infra:judge-output'),
        ({'raw': '{"result": "pass"}\n'}, 'infra:judge-output'),
    ):
        JUDGE_MODE.write_text(json.dumps(mode))
        refused(module, check, lambda: gate_.judge(run, parent, None, head, 5))
    judge('pass')
    assert gate_.judge(run, parent, None, head, 5) == ('pass', 'red:pass', 'stand-in reason', '', None)
    judge('pass', sleep=30)
    with patched(module, JUDGE_LIMIT=1):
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
    publish({'ready': [], 'beads': {}, 'fail': ['show']})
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


def batch(base):
    new_run('r1', base)
    prepare_answers(base)
    green = one_verdict_per_attempt(base)
    relaunch_limit(green)
    killed_prepare(green)
    held_claim(green)
    red = gate_faults(green)
    accepted = signals_and_kills(red)
    worker_reports(accepted)
    never_a_guess(accepted)


@contextmanager
def collected(name, wrong):
    """Note a failed case and go on, so one run names every case that fails."""
    try:
        yield
    except AssertionError as exc:
        wrong.append(f'{name}: {exc}')


def sealed(*rows):
    """The rows with the digest chain that batch-stage would give them, computed here from its description."""
    def digest(previous, body):
        return hashlib.sha256((previous + json.dumps(body, sort_keys=True)).encode()).hexdigest()

    manifest = json.loads((RUN / 'manifest.json').read_text())
    previous = digest('', {key: manifest[key] for key in ('run', 'profile', 'config_sha256', 'plan_sha256')})
    done = []
    for row in rows:
        body = {key: value for key, value in row.items() if key != 'digest'}
        previous = digest(previous, body)
        done.append(dict(body, digest=previous))
    return done


def write_ledger(*rows):
    """Replace the ledger with these rows in a valid digest chain."""
    (RUN / 'ledger.jsonl').write_text(''.join(json.dumps(row, sort_keys=True) + '\n' for row in sealed(*rows)))


def context_packs(base):
    """Each launch gets a pack from the commit it starts from, and the ledger has the hash of exactly those bytes."""
    module = stage_module()
    renderer = Path('/commit_packs.py').read_text()
    assert re.findall(r'^INTERFACE_DRIFT_STATUS = (\d+)$', renderer, re.M) == [str(module.INTERFACE_DRIFT)]
    new_run('r-packs', base)
    packs = RUN / 'packs'
    # Nothing is rendered unless a worker starts.
    beads()
    assert prepare('pilot-test-author')[0] == 'decline\n' and not pack_calls() and not packs.exists()
    launch_id = launch('C1', 'red', 'k1')
    first, = ledger('launch')
    call, = pack_calls()
    assert {key: call[key] for key in ('repo', 'commit', 'bead', 'role', 'run_id', 'spec', 'plan', 'previous_attempt')} == {
        'repo': str(REPO), 'commit': base, 'bead': 'C1', 'role': 'test-author', 'run_id': 'r-packs',
        'spec': str(RUN / 'spec.md'), 'plan': str(RUN / 'plan.json'), 'previous_attempt': None}, call
    # A home, build cache and temporary directory of its own, new and gone again, and nothing else that a worker can set.
    env, scratch = call['environment'], str(Path(call['output']).parent)
    assert (env['HOME'], env['TMPDIR'], env['GOCACHE']) == (scratch, scratch, f'{scratch}/go-cache'), env
    assert set(env) - {'LC_CTYPE'} == {'HOME', 'PATH', 'TMPDIR', 'GOCACHE'} and call['scratch'] == [], call
    assert scratch.startswith('/tmp/batch-pack-') and not Path(scratch).exists()
    given = packs / 'C1.test-author.json'
    assert published(first) == json.loads(given.read_text()) == {
        'bead_id': 'C1', 'role': 'test-author', 'run_id': 'r-packs', 'parent_commit': base,
        'plan_sha256': first['plan_sha256']} and first['launch'] == launch_id
    assert oct(given.stat().st_mode)[-3:] == '444' and sorted(path.name for path in packs.iterdir()) == sorted(
        [given.name, f'{first["pack_sha256"]}.json'])
    timed = events('launch')[-1]
    assert 0 <= timed['render'] <= timed['seconds'] < 30 and timed['before_tree'] <= timed['seconds'], timed

    # Attempt 2 has its own pack and hash, whatever attempt 1 did to the pack it had. Both kept copies match.
    commit('C1', 'red', 'catalog_c1_test.go', 'package main // k1\n')
    given.chmod(0o644)
    given.write_text('{"criteria": "none"}')
    judge('quality', 'red:scope', reason='outside the test', detail='y' * 5000)
    gate('C1', 'red', 'k1', 1, 1)
    beads(['k2'], k1=('closed', attempt('C1', 'red', 1)), k2=('open', attempt('C1', 'red', 2)))
    assert prepare('pilot-test-author')[0] == 'run\n'
    _, second = ledger('launch')
    assert first['pack_sha256'] != second['pack_sha256'] and 'previous_attempt' not in published(first)
    assert published(second) == json.loads(given.read_text())
    assert published(second)['previous_attempt']['check'] == 'red:scope'
    # The same launch again renders the same bytes, and has the same hash.
    assert prepare('pilot-test-author')[0] == 'run\n'
    assert [row['pack_sha256'] for row in ledger('launch')[1:]] == [second['pack_sha256']] * 2
    # The implementer's pack is from the accepted tests, which are its own parent commit.
    red = commit('C1', 'red', 'catalog_c1_test.go', 'package main // k2\n')
    judge('pass')
    gate('C1', 'red', 'k2', 2, 0)
    launch('C1', 'green', 'k3')
    third = ledger('launch')[-1]
    assert (published(third)['parent_commit'], published(third)['role']) == (red, 'implementer')

    # What an earlier worker can leave under the names it knows is replaced, never followed or waited for.
    kept, target = (RUN / 'ledger.jsonl').read_bytes, Path('/tmp/pack-target')
    green = packs / 'C1.implementer.json'
    for name, plant in {
        'a link to the ledger': lambda path: path.symlink_to(RUN / 'ledger.jsonl'),
        'a link to nothing': lambda path: path.symlink_to(target),
        'a FIFO': os.mkfifo, 'a read-only file': lambda path: (path.write_text('{}'), path.chmod(0)),
    }.items():
        cleared()
        for path in (green, green.with_name(green.name + '.tmp')):
            path.unlink(missing_ok=True)
            plant(path)
        before = kept()
        assert prepare('pilot-implementer')[0] == 'run\n', name
        assert kept().startswith(before) and not target.exists(), name
        assert not green.is_symlink() and json.loads(green.read_text()) == published(ledger()[-1]), name
        green.with_name(green.name + '.tmp').unlink()

    def fails(check, reason, name):
        """Prepare fails, so the guard holds. Nothing is launched or spent, and the worker's pack is as it was."""
        cleared()
        records, before = ledger(), green.read_bytes() if green.is_file() else None
        failed = len(events('prepare-failed'))
        prepare('pilot-implementer', expected=1)
        fault = events('prepare-failed')[failed]
        assert fault['check'] == check and reason in fault['reason'], (name, fault)
        assert ledger() == records and before == (green.read_bytes() if green.is_file() else None), name
        assert not list(Path('/tmp').glob('batch-pack-*')) and not list(packs.glob('.new-*')), name

    drift = 'commit packs: interface_drift: C1: package "." does not declare function "f"'
    for name, mode, check, reason in (
        ('drift', {'exit': 3, 'stderr': drift + '\n'}, 'infra:interface-drift', f'the renderer exited 3: {drift}'),
        ('a refusal', {'exit': 2, 'stderr': 'too big\n'}, 'infra:pack', 'the renderer exited 2: too big'),
        ('a crash', {'exit': 1}, 'infra:pack', 'the renderer exited 1'),
        ('no pack', {'output': False}, 'infra:pack', 'left no usable pack'),
        ('another hash', {'digest': '5' * 64}, 'infra:pack', 'not the pack that was asked for'),
        *((f'another {field}', {'pack': {field: 'other'}}, 'infra:pack', 'not the pack that was asked for')
          for field in ('run_id', 'bead_id', 'role', 'parent_commit', 'plan_sha256')),
    ):
        PACK_MODE.write_text(json.dumps(mode))
        fails(check, reason, name)
    # One that takes too long is stopped in time for prepare to say so itself.
    PACK_MODE.write_text(json.dumps({'sleep': 60}))
    started = monotonic()
    fails('infra:pack', 'the pack was not rendered: python3 did not finish within', 'a slow renderer')
    limit, = re.findall(r'within (\d+) seconds', events('prepare-failed')[-1]['reason'])
    assert int(limit) <= module.PREPARE_LIMIT - 3 and monotonic() - started < module.PREPARE_LIMIT, limit
    assert gone(pack_calls()[-1]['pid'])
    # Its time counts from the guard's deadline, not from its own start: here a claim took most of it.
    with seat(launch_id := str(uuid4()), 'pilot-implementer', deadline=monotonic() + 9):
        subprocess.run([STAGE, 'prepare', 'pilot-implementer', launch_id], capture_output=True, timeout=60)
    limit, = re.findall(r'within (\d+) seconds', events('prepare-failed')[-1]['reason'])
    assert int(limit) <= 6, limit
    # Stopped while it renders, as the guard stops a launch: its scratch directory stays, until the next launch.
    cleared()
    count = len(pack_calls())
    with seat(launch_id := str(uuid4()), 'pilot-implementer'):
        stopped = subprocess.Popen([STAGE, 'prepare', 'pilot-implementer', launch_id], stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, start_new_session=True)
        wait(lambda: len(pack_calls()) > count)
        os.killpg(stopped.pid, signal.SIGTERM)
        stopped.communicate(timeout=30)
        wait(lambda: gone(pack_calls()[-1]['pid']))
    left, = Path('/tmp').glob('batch-pack-*')
    PACK_MODE.unlink()
    (left / 'link').symlink_to(RUN)
    cleared()
    assert prepare('pilot-implementer')[0] == 'run\n' and not list(Path('/tmp').glob('batch-pack-*')) and RUN.is_dir()
    # A directory in the place of a pack, and packs that are not a directory here.
    green.unlink()
    green.mkdir()
    fails('infra:pack', 'cannot write the pack', 'a directory')
    green.rmdir()
    away = packs.rename(RUN / 'packs.away')
    packs.symlink_to(away)
    fails('infra:pack', 'a link, not a directory', 'a link to a directory')
    packs.unlink()
    packs.touch()
    fails('infra:pack', 'cannot write the pack', 'a file')
    packs.unlink()
    away.rename(packs)
    # Killed after the pack was in place: no launch on record. The next launch renders again.
    cleared()
    records = ledger()
    code = (f'import importlib.machinery, os, signal, sys\nsys.dont_write_bytecode = True\n'
            f'stage = importlib.machinery.SourceFileLoader("batch_stage", {STAGE!r}).load_module()\n'
            'stage.Run.append = lambda *_args, **_fields: os.kill(os.getpid(), signal.SIGKILL)\n'
            'stage.prepare(*sys.argv[1:])\n')
    launch_id = str(uuid4())
    with seat(launch_id, 'pilot-implementer'):
        killed = subprocess.run([sys.executable, '-I', '-W', 'ignore', '-c', code, 'pilot-implementer', launch_id],
                                capture_output=True, text=True, timeout=60)
    assert killed.returncode == -signal.SIGKILL and green.is_file() and ledger() == records, killed
    assert prepare('pilot-implementer')[0] == 'run\n' and published(ledger()[-1])['parent_commit'] == red


def ledger_chain(base):
    """A changed, repeated, moved or missing record is an infrastructure fault, before anything is judged or built."""
    module = stage_module()
    new_run('r-chain', base)
    launch('C1', 'red', 'v1')
    head = commit('C1', 'red', 'catalog_c1_test.go', 'package main // v1\n')
    judge('infrastructure', 'infra:toolchain')
    gate_ = in_stage('C1', 'red', 'v1')
    refused(module, 'infra:toolchain', gate_.judge_once)
    path, calls = RUN / 'ledger.jsonl', len(judge_calls())
    # Damage is refused before a verdict exists too: not judged and then refused by the next read.
    judge('pass')
    started, judging = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(started + judging + judging)
    refused(module, 'infra:ledger', gate_.judge_once)
    assert len(judge_calls()) == calls and len(ledger()) == 3, 'judged on a damaged ledger'
    path.write_bytes(started + judging)
    assert gate_.judge_once() == 0 and ledger() == sealed(*ledger())
    good = path.read_bytes()
    started, judging, verdict = good.splitlines(keepends=True)
    calls, before = calls + 1, len(ledger())
    beads(['v2'], v1=('closed', attempt('C1', 'red', 1)), v2=('open', attempt('C1', 'green', 1)))

    def changed(line, **change):
        return json.dumps(dict(json.loads(line), **change), sort_keys=True).encode() + b'\n'

    bare = json.dumps({key: value for key, value in json.loads(verdict).items() if key != 'digest'},
                      sort_keys=True).encode() + b'\n'

    wrong = []
    for name, lines in {
        'a launch without the hash of its pack': [
            json.dumps(sealed({key: value for key, value in json.loads(started).items() if key != 'pack_sha256'})[0],
                       sort_keys=True).encode() + b'\n'],
        'a launch with half a hash of its pack': [
            json.dumps(sealed(dict(json.loads(started), pack_sha256='5' * 32))[0], sort_keys=True).encode() + b'\n'],
        'a changed launch': [changed(started, n=2), judging, verdict],
        'a launch for another plan': [changed(started, plan_sha256='d' * 64), judging, verdict],
        'a changed judging record': [started, changed(judging, at='2026-01-01T00:00:00Z'), verdict],
        'a judging record of another run': [started, changed(judging, run='r1'), verdict],
        'a changed verdict': [started, judging, changed(verdict, reason='other words')],
        'an added field': [started, judging, changed(verdict, note='x')],
        'a record with no digest': [started, judging, bare],
        'a repeated launch': [started, started, judging, verdict],
        'a repeated judging record': [started, judging, judging, verdict],
        'a repeated verdict': [started, judging, verdict, verdict],
        'records in another order': [judging, started, verdict],
        'no first record': [judging, verdict],
        'no middle record': [started, verdict],
        'the same values in other bytes': [started, judging.replace(b'": ', b'":', 1), verdict],
        'another line ending': [started, judging[:-1] + b'\r\n', verdict],
        'an empty line': [started, b'\n', judging, verdict],
        'a line that is not an object': [started, b'[]\n', judging, verdict],
    }.items():
        path.write_bytes(b''.join(lines))
        with collected(name, wrong):
            refused(module, 'infra:ledger', gate_.judge_once)
            assert len(judge_calls()) == calls and path.read_bytes() == b''.join(lines)
    assert not wrong, wrong
    # Prepare reads through the same check, and so does every append.
    path.write_bytes(started + judging + judging + verdict)
    prepare('pilot-implementer', expected=1)
    assert events('prepare-failed')[-1]['check'] == 'infra:ledger' and not (RUN / 'C1/green').exists()
    refused(module, 'infra:ledger', lambda: gate_.run.append('launch', bead='C1', stage='green', attempt='v2',
                                                              iteration=1, parent=head, pack_sha256=PACK_SHA256))
    # The ledger of another run, whole and undamaged, is not this run's.
    manifest = (RUN / 'manifest.json').read_text()
    path.write_bytes(good)
    (RUN / 'manifest.json').write_text(manifest.replace('test-profile', 'other-profile'))
    refused(module, 'infra:ledger', gate_.judge_once)
    (RUN / 'manifest.json').write_text(manifest)
    # A missing tail cannot be seen, and accepts nothing: with the pass gone the next stage does not start,
    # and the gate judges the recorded commit again, or finds no launch to judge.
    path.write_bytes(started + judging)
    prepare('pilot-implementer', expected=1)
    fault = events('prepare-failed')[-1]
    assert fault['check'] == 'infra:ledger' and 'no accepted red commit' in fault['reason'], fault
    judge('quality', 'red:scope', reason='outside the test')
    assert gate_.judge_once() == 1 and len(judge_calls()) == calls + 1
    assert judge_calls()[-1]['seed'] == json.loads(judging)['seed'] and len(ledger()) == before
    path.write_bytes(b'')
    refused(module, 'infra:ledger', gate_.judge_once)
    prepare('pilot-implementer', expected=1)
    assert len(judge_calls()) == calls + 1
    path.write_bytes(good)
    assert gate_.judge_once() == 0 and prepare('pilot-implementer')[0] == 'run\n'
    clean('C1', 'green', head)


def seeded_ledger(base):
    """A program that makes a run can fill its ledger through Run.append, and the next stage starts from it."""
    module = stage_module()
    commits, parent = [], base
    git('checkout', '-q', '-b', 'seeded', base)
    for stage in ('red', 'green'):
        (REPO / f'{stage}.go').write_text('package main\n')
        git('add', '.')
        git('commit', '-qm', stage)
        commits.append(git('rev-parse', 'HEAD'))
    git('checkout', '-q', 'main')
    new_run('r-seeded', base)
    run = module.Run(RUN)
    run.load()
    for stage, head in zip(('red', 'green'), commits):
        origin = dict(bead='C1', stage=stage, attempt=f'source/{stage}', iteration=1, parent=parent)
        run.append('launch', **origin, pack_sha256=PACK_SHA256)
        run.append('judging', **origin, commit=head, seed=7)
        run.append('verdict', **origin, commit=head, seed=7, check=f'{stage}:pass', reason='accepted in run source',
                   **{'class': 'pass'}, **({'commands': COMMANDS} if stage == 'green' else {}))
        parent = head
    assert ledger() == sealed(*ledger())
    launch('C2', 'red', 'q1')
    clean('C2', 'red', commits[1])
    head = commit('C2', 'red', 'catalog_c2_test.go', 'package main // q1\n')
    judge('pass')
    gate('C2', 'red', 'q1', 1, 0)
    assert ledger('verdict')[-1]['commit'] == head
    git('branch', '-qD', 'seeded')


def durability(base):
    """A verdict is returned only once it is known to be on disk."""
    module = stage_module()
    new_run('r-durability', base)
    launch('C1', 'red', 'd1')
    head = commit('C1', 'red', 'catalog_c1_test.go', 'package main // d1\n')
    gate_ = in_stage('C1', 'red', 'd1')
    judge('pass')
    calls, real_fsync, fault = len(judge_calls()), os.fsync, {'mode': None}

    def fsync(descriptor):
        """Fail as a disk would: always, or once for the write of a verdict, which is how Linux reports a lost page.

        'rollback' fails that write and then the sync after it was taken back.
        """
        ledger_file = RUN / 'ledger.jsonl'
        if os.fstat(descriptor).st_ino == ledger_file.stat().st_ino:
            last = ledger_file.read_bytes().splitlines()[-1:]
            written = bool(last) and json.loads(last[0])['type'] == 'verdict'
            if fault['mode'] in ('always', 'taken back') or (fault['mode'] in ('verdict', 'rollback') and written):
                fault['mode'] = {'always': 'always', 'rollback': 'taken back'}.get(fault['mode'])
                raise OSError(errno.EIO, 'injected fsync failure')
        return real_fsync(descriptor)

    with patched(os, fsync=fsync):
        # The verdict is written in full and its fsync fails. Linux reports that once: the next fsync succeeds
        # although the page was never stored. So the failed append must leave nothing to replay.
        fault['mode'] = 'verdict'
        refused(module, 'infra:ledger', gate_.judge_once)
        assert fault['mode'] is None and not ledger('verdict'), 'a failed append left a replayable verdict'
        # The retry asks the judge again about the same commit and seed, and writes the verdict afresh.
        assert gate_.judge_once() == 0 and len(judge_calls()) == calls + 2 and not events('replay')
        verdict, = ledger('verdict')
        judging, = ledger('judging')
        assert (verdict['commit'], verdict['seed']) == (head, judging['seed']) == (
            judge_calls()[-1]['commit'], judge_calls()[-1]['seed']), verdict
        # A complete verdict may be a killed writer's, still only in memory: no replay until it is synced.
        # A later sync that succeeds proves nothing, so a gate that saw one fail never reads this ledger again.
        fault['mode'] = 'always'
        refused(module, 'infra:ledger', gate_.judge_once)
        fault['mode'] = None
        refused(module, 'infra:ledger', gate_.judge_once)
        assert not events('replay')
        # A later gate process syncs, then replays.
        gate_ = in_stage('C1', 'red', 'd1')
        assert gate_.judge_once() == 0 and len(events('replay')) == 1 and len(judge_calls()) == calls + 2
        # If a failed append cannot be taken back either, the same holds.
        launch('C1', 'green', 'd2')
        commit('C1', 'green', 'code.go', 'package main // d2\n')
        gate_ = in_stage('C1', 'green', 'd2')

        def stuck(_descriptor, _length):
            raise OSError(errno.EIO, 'injected truncate failure')

        fault['mode'] = 'verdict'
        with patched(os, ftruncate=stuck):
            refused(module, 'infra:ledger', gate_.judge_once)
        assert fault['mode'] is None and len(ledger('verdict')) == 2, 'the fault did not leave its record'
        for _ in range(2):
            refused(module, 'infra:ledger', gate_.judge_once)
        assert len(events('replay')) == 1
        # A later gate process finds a complete record like any killed writer's: it syncs, then replays.
        assert in_stage('C1', 'green', 'd2').judge_once() == 0 and len(events('replay')) == 2
        # Taken back, but the sync of that fails: the disk may still hold the record, so the same holds.
        launch('C2', 'red', 'd3')
        commit('C2', 'red', 'catalog_c2_test.go', 'package main // d3\n')
        gate_ = in_stage('C2', 'red', 'd3')
        fault['mode'] = 'rollback'
        refused(module, 'infra:ledger', gate_.judge_once)
        assert fault['mode'] is None and len(ledger('verdict')) == 2, 'the record was not taken back'
        calls = len(judge_calls())
        for _ in range(2):
            refused(module, 'infra:ledger', gate_.judge_once)
        assert len(judge_calls()) == calls and len(ledger('verdict')) == 2
        assert in_stage('C2', 'red', 'd3').judge_once() == 0 and len(judge_calls()) == calls + 1


def ledger_order(base):
    """Records that nobody could have written in that order are refused, although each digest is right."""
    module = stage_module()
    new_run('r-order', base)
    launch('C1', 'red', 'v1')
    head = commit('C1', 'red', 'catalog_c1_test.go', 'package main // v1\n')
    judge('quality', 'red:scope', reason='outside the test')
    gate('C1', 'red', 'v1', 1, 1)
    started, judged, quality = ledger()
    assert [row['type'] for row in (started, judged, quality)] == ['launch', 'judging', 'verdict']
    gate_ = in_stage('C1', 'red', 'v1')
    calls = len(judge_calls())
    passed = dict(quality, **{'class': 'pass'}, check='red:pass')
    unjudged = {key: value for key, value in dict(quality, commit=None).items() if key != 'seed'}
    held = dict(started, type='refused', **{'class': 'claim_held'}, n=1)
    limit = dict(held, **{'class': 'relaunch_limit'})
    lost = dict(unjudged, check='gate:missing-verdict')

    def without(row, key):
        return {name: value for name, value in row.items() if name != key}

    def every(*rows, **change):
        """The same records, changed alike."""
        return [dict(row, **change) for row in rows]

    # Controls: every order that prepare and the gate do write.
    for rows, expected in (
        ([started, judged, quality], 1),
        ([started, judged, passed], 0),
        ([started, started, judged, passed], 0),  # A crash relaunch of the same attempt.
        # Held claims, and a relaunch limit that the operator cleared.
        ([held, started, held, held, started, limit, limit, started, judged, passed], 0),
        *(([started, dict(unjudged, check=check)], 1)
          for check in ('worker:blocked', 'worker:self-failed', 'gate:missing-verdict')),
        ([started, judged, dict(unjudged, check='worker:blocked')], 1),  # Blocked was read after a failed try.
        ([started, judged, lost, *every(started, judged, passed, attempt='v2', iteration=2)], 1),  # A recorded gap.
    ):
        write_ledger(*rows)
        assert gate_.judge_once() == expected and len(judge_calls()) == calls, rows[-1]
    wrong = []
    for name, rows in {
        'an unknown record': [started, dict(started, type='note')],
        'no class': [started, judged, without(quality, 'class')],
        'a class that is not a verdict': [started, judged, dict(quality, **{'class': 'infrastructure'})],
        'no check': [started, judged, without(quality, 'check')],
        'a verdict for another run': [started, judged, dict(passed, run='r1')],
        'a launch of another plan': [dict(started, plan_sha256='d' * 64), judged, passed],
        'judging under another profile': [started, dict(judged, profile='other-profile'), passed],
        'everything under another configuration': every(started, judged, passed, config_sha256='d' * 64),
        'no launch': [judged, passed],
        'only a refused launch': [held, judged, passed],
        'a launch for another bead': [dict(started, bead='C2'), judged, passed],
        'one launch of two disagrees': [dict(started, stage='green'), started, judged, passed],
        'a refused launch of another iteration': [started, dict(held, iteration=2), judged, passed],
        'judging from another parent': [started, dict(judged, parent=head), passed],
        'a verdict for another iteration': [started, judged, dict(passed, iteration=2)],
        'a launch after judging': [started, judged, started],
        'a refused launch after judging': [started, judged, held],
        'two judging records': [started, judged, judged],
        'two judging records and a verdict': [started, judged, judged, passed],
        'no judging record': [started, passed],
        'no judging record, commit or seed': [started, dict(passed, commit=None, seed=None)],
        'the judge was asked about another commit': [started, dict(judged, commit=base), passed],
        'another seed': [started, judged, dict(passed, seed=judged['seed'] + 1)],
        'no seed': [started, without(judged, 'seed'), without(passed, 'seed')],
        'a judged verdict with no commit': [started, judged, dict(quality, commit=None)],
        # The judging record and its verdict agree, on something that names no commit or no seed.
        **{f'{field} {value!r} in both': [started, dict(judged, **{field: value}), dict(passed, **{field: value})]
           for field, values in (('commit', (None, 'HEAD', head[:12], head.upper(), head + '\n', 5)),
                                 ('seed', (None, True, '5', 5.0))) for value in values},
        'no commit and no seed in both': every(started, judged, passed, commit=None, seed=None),
        'judging without a commit, not yet judged': [started, dict(judged, commit=None)],
        'judging with a seed that is a bool, not yet judged': [started, dict(judged, seed=True)],
        'two verdicts': [started, judged, quality, quality],
        'a failure and a pass for one attempt': [started, judged, quality, passed],
        'two verdicts without a judge': [started, lost, dict(unjudged, check='worker:blocked')],
        'a verdict without a judge after a pass': [started, judged, passed, lost],
        'a launch after the verdict': [started, judged, passed, started],
        'a refused launch after the verdict': [started, judged, passed, limit],
        'judging after the verdict': [started, dict(unjudged, check='worker:blocked'), judged],
        'a second pass for the stage': [*every(started, judged, passed, attempt='v0'), started, judged, passed],
        'a blocked worker with a commit': [started, dict(unjudged, check='worker:blocked', commit=head)],
        'a blocked worker that passes': [started, dict(unjudged, check='worker:blocked', **{'class': 'pass'})],
        'another bead, consistently': every(started, judged, passed, bead='C2'),
        'another stage, consistently': every(started, judged, passed, stage='green', check='green:pass',
                                               commands=COMMANDS),
        'another iteration, consistently': every(started, judged, passed, iteration=2),
        'another parent, consistently': every(started, judged, passed, parent=head),
        # A failure whose check name says that there is no verdict, or belongs to another stage.
        **{f'a failure with check {check!r}': [started, judged, dict(quality, check=check)]
           for check in (*NOT_A_FAILURE, 'worker:blocked')},
        'a pass with a failing check': [started, judged, dict(passed, check='red:scope')],
        'a pass with the check of the other stage': [started, judged, dict(passed, check='green:pass')],
    }.items():
        write_ledger(*rows)
        before = len(judge_calls())
        with collected(name, wrong):
            refused(module, 'infra:ledger', gate_.judge_once)
            assert len(judge_calls()) == before, 'refused only after it was judged'
    assert not wrong, wrong
    # Replay reads the manifest first, so a damaged one is an infrastructure fault too.
    write_ledger(started, judged, passed)
    (RUN / 'manifest.json').rename(RUN / 'manifest.away')
    refused(module, 'infra:manifest', gate_.judge_once)
    (RUN / 'manifest.away').rename(RUN / 'manifest.json')
    assert gate_.judge_once() == 0
    # Prepare builds the next stage on accepted verdicts through the same check.
    beads(['v2'], v1=('closed', attempt('C1', 'red', 1)), v2=('open', attempt('C1', 'green', 1)))
    for rows in ([started, judged, quality, passed], [started, passed], [judged, passed], [held, judged, passed],
                 [*every(started, judged, passed, attempt='v0'), started, judged, passed]):
        write_ledger(*rows)
        prepare('pilot-implementer', expected=1)
        assert events('prepare-failed')[-1]['check'] == 'infra:ledger' and not (RUN / 'C1/green').exists()
    # The gate writes no verdict that the next read would refuse, and returns none.
    rows = [*every(started, judged, passed, attempt='v0'), started]
    write_ledger(*rows)
    judge('pass')
    refused(module, 'infra:ledger', gate_.judge_once)
    assert len(judge_calls()) == calls + 1 and [row['type'] for row in ledger()[len(rows):]] == ['judging']
    judge('quality', 'red:scope', reason='outside the test')
    assert gate_.judge_once() == 1
    write_ledger(started, judged, passed)
    assert prepare('pilot-implementer')[0] == 'run\n'
    clean('C1', 'green', head)


# Checks that no quality verdict on red may carry.
NOT_A_FAILURE = ('infra:timeout', 'input:plan', 'red:pass', 'red:', 'red', '', 'scope', 'green:pass', 'green:scope',
                 'red:suite-unstable', 'red:parent-suite')


def verdict_names(base):
    """Only a check name that judge.py uses for a verdict spends an attempt, from the judge as from the ledger."""
    module = stage_module()
    new_run('r-names', base)
    launch('C1', 'red', 'n1')
    head = commit('C1', 'red', 'catalog_c1_test.go', 'package main // n1\n')
    gate_ = in_stage('C1', 'red', 'n1')
    wrong, judged = [], (RUN / 'ledger.jsonl').read_bytes()
    for check in (*filter(None, NOT_A_FAILURE), *module.UNJUDGED):
        judge('quality', check)
        with collected(check, wrong):
            refused(module, 'infra:judge-output', gate_.judge_once)
        (RUN / 'ledger.jsonl').write_bytes(judged)
    assert not wrong, wrong
    judge('quality', 'red:scope', reason='stand-in')
    assert gate_.judge_once() == 1
    # The rule against the names in judge.py itself. Every name there with a stage in front is either the
    # check of a Quality or means that there is no verdict.
    tree = ast.parse(Path('/judge.py').read_text())

    def names(node):
        """The check names a string can stand for: {self.stage} is either stage, anything else some rule."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found = [node.value]
        elif isinstance(node, ast.JoinedStr):
            found = [''.join(part.value if isinstance(part, ast.Constant) else
                             stage if ast.unparse(part.value).endswith('.stage') else 'some-rule'
                             for part in node.values) for stage in ('red', 'green')]
        else:
            found = []
        return {name for name in found if re.fullmatch(r'(red|green):[\w-]+', name)}

    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    charges = [list(ast.walk(node.args[0])) for node in calls if getattr(node.func, 'id', None) == 'Quality']
    found = [set().union(*map(names, nodes)) for nodes in charges]
    assert len(charges) > 20 and all(found), 'a quality check without a stage in front'
    charged, inside = set().union(*found), {id(node) for nodes in charges for node in nodes}
    no_verdict = set().union(*(names(node) for node in ast.walk(tree) if id(node) not in inside))
    no_verdict -= {'red:pass', 'green:pass'}
    # Rules that reach a Quality through a variable: refuse(RULE, ...), and a suite check's (RULE, reason).
    rules = {node.args[0].value for node in calls
             if getattr(node.func, 'id', None) == 'refuse' and isinstance(node.args[0], ast.Constant)}
    returned = [node.value.elts[0] for node in ast.walk(tree)
                if isinstance(node, ast.Return) and isinstance(node.value, ast.Tuple)]
    rules |= {part.value for node in returned for part in ast.walk(node)
              if isinstance(part, ast.Constant) and isinstance(part.value, str)}
    assert {'scope', 'vet', 'test-skipped', 'panic', 'suite', 'regression'} <= rules and len(no_verdict) >= 6, (
        rules, no_verdict)
    charged |= {f'{stage}:{rule}' for stage in ('red', 'green') for rule in rules} | {'green:test:TestListQuiet'}
    for name in sorted(charged):
        assert module.verdict_fits(name.partition(':')[0], 'quality', name, head), f'{name} is a quality check'
    for name in sorted(no_verdict):
        assert not module.verdict_fits(name.partition(':')[0], 'quality', name, head), f'{name} is no verdict'
    assert {name.partition(':')[2] for name in no_verdict} == set(module.NO_VERDICT)


@contextmanager
def spoilt_spec(make):
    """The run's spec moved away and replaced by what make(path, the right one) leaves, until the body ends."""
    spec, kept = RUN / 'spec.md', RUN / 'spec.kept'
    spec.rename(kept)
    make(spec, kept)
    try:
        yield
    finally:
        spec.unlink(missing_ok=True)
        kept.rename(spec)


BAD_SPECS = {
    'missing': (lambda spec, kept: None, 'no spec.md: it was removed, or an older image prepared the run'),
    'changed': (lambda spec, kept: spec.write_bytes(SPEC + b'\n'), 'spec.md does not match the spec_sha256'),
    'a link to the right one': (lambda spec, kept: spec.symlink_to(kept), 'cannot read spec.md'),
    'a FIFO': (fifo, 'cannot read spec.md'),
    'too large': (lambda spec, kept: spec.write_bytes(b'x' * (64 * 1024 + 1)), 'over 65536 bytes'),
}


def spec_reads(base):
    """Without the plan's own spec prepare launches nothing, and the gate judges nothing and replays no verdict."""
    module = stage_module()
    new_run('r-spec', base)
    beads(['p1'], p1=('open', attempt('C1', 'red', 1)))
    for name, (make, reason) in BAD_SPECS.items():
        with limited(45), spoilt_spec(make):
            prepare('pilot-test-author', expected=1)
        fault = events('prepare-failed')[-1]
        assert fault['check'] == 'infra:spec' and reason in fault['reason'], (name, fault)
        assert not ledger() and not (RUN / 'C1').exists(), name
    launch('C1', 'red', 'p1')
    head = commit('C1', 'red', 'catalog_c1_test.go', 'package main // p1\n')
    gate_ = in_stage('C1', 'red', 'p1')
    judge('pass')

    def nothing_decided():
        before, calls = (RUN / 'ledger.jsonl').read_bytes(), len(judge_calls())
        for name, (make, reason) in BAD_SPECS.items():
            with limited(45), spoilt_spec(make):
                refused(module, 'infra:spec', gate_.judge_once)
                try:
                    module.Run(RUN).load()
                except module.Infrastructure as exc:
                    assert reason in exc.reason, (name, exc.reason)
            assert (RUN / 'ledger.jsonl').read_bytes() == before and len(judge_calls()) == calls, name

    nothing_decided()
    assert gate_.judge_once() == 0 and ledger('verdict')[-1]['commit'] == head
    # Now the verdict is on record. The gate checks the spec before it repeats that.
    nothing_decided()
    replays = len(events('replay'))
    assert gate_.judge_once() == 0 and len(events('replay')) == replays + 1 and len(ledger('verdict')) == 1
    # Through the command: a hold that spends nothing, and one verdict once the operator has put the spec back.
    launch('C1', 'green', 'p2')
    commit('C1', 'green', 'code.go', 'package main // p2\n')
    gate_ = in_stage('C1', 'green', 'p2')
    kept = RUN / 'spec.kept'
    (RUN / 'spec.md').rename(kept)

    def restored():
        kept.rename(RUN / 'spec.md')
        shutil.rmtree(HOLD)

    with patched(module, RETRY_PAUSES=(0, 0, 0)):
        person = Operator(restored)
        assert gate_.decide() == 0
    held = person.held()
    assert (held['class'], held['check'], held['attempt']) == ('gate_infrastructure', 'infra:spec', 'p2'), held
    assert [(row['class'], row['attempt']) for row in ledger('verdict')] == [('pass', 'p1'), ('pass', 'p2')]


def comparison(base):
    """A green pass counts only if the judge compared every command, and no other answer costs an attempt."""
    module = stage_module()
    new_run('r-commands', base)
    judge('pass')
    launch('C1', 'red', 'm1')
    commit('C1', 'red', 'catalog_c1_test.go', 'package main // m1\n')
    gate('C1', 'red', 'm1', 1, 0)
    launch('C1', 'green', 'm2')
    commit('C1', 'green', 'code.go', 'package main // m2\n')
    gate_ = in_stage('C1', 'green', 'm2')
    for commands in (None, {**COMMANDS, 'complete': False}, {**COMMANDS, 'complete': 'true'},
                     {**COMMANDS, 'compared': 0}, {**COMMANDS, 'set': None}, {'set': 'stand-in', 'compared': 3}, {**COMMANDS, 'more': 1}, [COMMANDS],
                     {**COMMANDS, 'compared': 2}, {**COMMANDS, 'compared': 4}, {**COMMANDS, 'set': 'stand-in-catalog'}):
        judge('pass', commands=commands)
        refused(module, 'infra:judge-output', gate_.judge_once)
        assert len(ledger('verdict')) == 1, commands
    judge('quality', 'green:scope', commands=None)
    refused(module, 'infra:judge-output', gate_.judge_once)
    # A failed verdict says how far the comparison got. Attempt 2 passes.
    unfinished = {'set': 'stand-in', 'compared': 0, 'complete': False}
    judge('quality', 'green:scope', commands=unfinished)
    assert gate_.judge_once() == 1 and ledger('verdict')[-1]['commands'] == unfinished
    beads(['m3'], m2=('closed', attempt('C1', 'green', 1)), m3=('open', attempt('C1', 'green', 2)))
    assert prepare('pilot-implementer')[0] == 'run\n'
    commit('C1', 'green', 'code.go', 'package main // m3\n')
    judge('pass')
    gate('C1', 'green', 'm3', 2, 0)
    assert ledger('verdict')[-1]['commands'] == COMMANDS
    # A pass on record without one is damage: nobody builds on it.
    rows = [{key: value for key, value in row.items() if key != 'digest'} for row in ledger()]
    beads(['m4'], m4=('open', attempt('C2', 'red', 1)))
    for commands in (None, unfinished, {**COMMANDS, 'compared': 2}, {**COMMANDS, 'set': 'stand-in-catalog'}):
        write_ledger(*rows[:-1], {**rows[-1], 'commands': commands})
        prepare('pilot-test-author', expected=1)
        assert events('prepare-failed')[-1]['check'] == 'infra:ledger' and not (RUN / 'C2').exists()
        refused(module, 'infra:ledger', in_stage('C1', 'green', 'm3', 2).judge_once)
    write_ledger(*rows)
    assert in_stage('C1', 'green', 'm3', 2).judge_once() == 0
    assert prepare('pilot-test-author')[0] == 'run\n'


def native_stop(base):
    """A stop or a lost parent is seen at every point where the gate could still write or return."""
    module = stage_module()
    new_run('r-stop', base)
    launch('C1', 'red', 's1')
    head = commit('C1', 'red', 'catalog_c1_test.go', 'package main // s1\n')
    gate_ = in_stage('C1', 'red', 's1')
    judge('pass')

    # As the child exits: the stop arrives while the gate sleeps between two polls, and the child is gone
    # by the next one.
    def stop_as_child_exits(_seconds):
        os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOWAIT)
        module.stop_signal = signal.SIGTERM

    assert module.call(['/bin/sleep', '.2'], cwd='/', seconds=5, tick=gate_.tick)[0] == 0
    with patched(module, sleep=stop_as_child_exits):
        stopped(module, lambda: module.call(['/bin/sleep', '.2'], cwd='/', seconds=5, tick=gate_.tick))
    # Right before the verdict is written: the judge has answered and the ledger lock is free, so nothing
    # waits and nothing else looks.
    real_judge, real_wait_lock, judged = gate_.judge, module.wait_lock, []

    def judge_then_arm(*args):
        result = real_judge(*args)
        judged.append(result)
        return result

    def stop_at_the_write(path, *args):
        lock = real_wait_lock(path, *args)
        if judged and path.name == 'ledger.lock':
            module.stop_signal = signal.SIGTERM
        return lock

    with patched(gate_, judge=judge_then_arm), patched(module, wait_lock=stop_at_the_write):
        stopped(module, gate_.judge_once)
    assert judged and not ledger('verdict'), 'a verdict was written after the stop'
    assert gate_.judge_once() == 0 and ledger('verdict')[-1]['commit'] == head
    # After the verdict is written: the gate must still outlive its dispatcher, and the rerun replays.
    # This gate waits exactly there, at the log line that follows the write.
    launch('C1', 'green', 's2')
    commit('C1', 'green', 'code.go', 'package main // s2\n')
    judge('quality', 'green:scope', reason='undeclared file')
    calls, go_on = len(judge_calls()), Path('/tmp/go-on')
    waits_at_verdict = (
        'import importlib.machinery, importlib.util, pathlib, sys, time\n'
        'sys.dont_write_bytecode = True\n'
        'loader = importlib.machinery.SourceFileLoader("batch_stage", sys.argv[1])\n'
        'module = importlib.util.module_from_spec(importlib.util.spec_from_loader("batch_stage", loader))\n'
        'loader.exec_module(module)\n'
        'real = module.Run.log\n'
        'def log(run, event, **fields):\n'
        '    real(run, event, **fields)\n'
        '    while event == "verdict" and not pathlib.Path(sys.argv[2]).exists():\n'
        '        time.sleep(.02)\n'
        'module.Run.log = log\n'
        'sys.exit(module.main(["gate"]))\n')
    go_on.unlink(missing_ok=True)
    dispatcher, pid = start_gate('C1', 'green', 's2', 1, dispatcher=True, program=(
        sys.executable, '-I', '-c', waits_at_verdict, STAGE, str(go_on)))
    try:
        wait(lambda: [row for row in events('verdict') if row['attempt'] == 's2'], seconds=30)
        assert [row for row in ledger('verdict') if row['attempt'] == 's2'] and not events('gate-signal')
        os.kill(pid, signal.SIGTERM)
        sleep(.3)
        go_on.touch()
        wait(lambda: events('gate-signal'))
        sleep(1)
        assert dispatcher.poll() is None and not gone(pid), 'the gate returned its verdict before its dispatcher went'
        assert events('gate-signal')[-1]['signal'] == signal.SIGTERM
    finally:
        go_on.touch()
        dispatcher.kill()
        dispatcher.wait()
        try:
            wait(lambda: gone(pid), seconds=5)
        finally:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
            go_on.unlink()
    gate('C1', 'green', 's2', 1, 1)
    verdict, = [row for row in ledger('verdict') if row['attempt'] == 's2']
    assert verdict['check'] == 'green:scope' and len(judge_calls()) == calls + 1 and events('replay')


def stale_blocked(base):
    """A worker that dies after reporting blocked does not fail the relaunch of the same attempt."""
    new_run('r-blocked', base)
    launch('C1', 'red', 'b1')
    blocked = attempt('C1', 'red', 1, **{'factory.blocked': 'the criteria contradict each other'})

    def reopen(**faults):
        publish({'ready': ['b1'], 'beads': {'b1': {'status': 'open', 'metadata': dict(blocked)}}, **faults})

    def stored():
        return json.loads(GC_STATE.read_text())['beads']['b1']['metadata'].get('factory.blocked')

    # The report cannot be removed: no launch. Neither a refused write nor one that changed nothing counts.
    for faults in ({'fail': ['update']}, {'ignore': ['update']}):
        reopen(**faults)
        prepare('pilot-test-author', expected=1)
        fault = events('prepare-failed')[-1]
        assert fault['check'] == 'infra:bead' and 'factory.blocked' in fault['reason'], fault
        assert len(ledger('launch')) == 1 and stored()
    # Removed before the launch is recorded. The relaunched worker's good commit is judged on its merits.
    reopen()
    assert prepare('pilot-test-author')[0] == 'run\n' and stored() is None and len(ledger('launch')) == 2
    head = commit('C1', 'red', 'catalog_c1_test.go', 'package main // b1\n')
    judge('pass')
    calls = len(judge_calls())
    gate('C1', 'red', 'b1', 1, 0)
    verdict, = ledger('verdict')
    assert (verdict['check'], verdict['commit']) == ('red:pass', head) and len(judge_calls()) == calls + 1
    # Control: a report made by the launch that submitted is still charged (worker_reports has the rest).
    launch('C1', 'green', 'b2')
    beads(b2=('closed', attempt('C1', 'green', 1, **{'factory.blocked': 'cannot be done'})))
    gate('C1', 'green', 'b2', 1, 1)
    assert ledger('verdict')[-1]['check'] == 'worker:blocked' and len(judge_calls()) == calls + 1


def skipped_step(base):
    """A session launched for a step that Gas City is about to skip is declined. Any other missing commit holds."""
    new_run('r-skip', base)
    limit, = re.findall(r'^PREPARE_LIMIT = (\d+)$', Path(GUARD).read_text(), re.M)
    assert 2 * stage_module().SKIP_WAIT <= int(limit)

    def meets(bead, stage, status, expected=0, delay=2, fail=(), **metadata):
        """Prepare for a ready step whose bead gets this status and metadata after the delay."""
        name = f'{bead}-{stage}'.lower()
        state = {'ready': [name], 'fail': list(fail),
                 'beads': {name: {'status': 'open', 'metadata': attempt(bead, stage, 1)}}}
        publish(state)
        later = {**state, 'ready': [name] if status == 'open' else [], 'beads': {
            name: {'status': status, 'metadata': attempt(bead, stage, 1, **metadata)}}}
        before, timer = ledger(), Timer(delay, publish, [later])
        timer.start()
        started = monotonic()
        answer, launch_id = prepare(ROLE[stage], expected=expected)
        took = monotonic() - started
        timer.join()
        # Nothing is spent or recorded as a launch, and there is no tree to work in.
        assert ledger() == before and not (RUN / bead / stage).exists()
        assert answer == ('' if expected else 'decline\n'), answer
        return took, launch_id

    # Red waits for the green of the bead before it, and green for its own red.
    for number, (bead, stage, reason) in enumerate((('C3', 'red', 'C2 has no accepted green commit'),
                                                    ('C1', 'green', 'C1 has no accepted red commit')), 1):
        took, launch_id = meets(bead, stage, 'closed', **{'gc.outcome': 'skipped'})
        assert 2 <= took < stage_module().SKIP_WAIT, took
        row = events('skipped')[-1]
        assert (row['attempt'], row['launch']) == (f'{bead}-{stage}'.lower(), launch_id) and reason in row['reason'], row
        # It cannot repeat: the next launch finds nothing, and does not wait.
        assert prepare(ROLE[stage])[0] == 'decline\n' and len(events('skipped')) == number
    assert not events('prepare-failed') and not ledger()

    # Closed with another outcome or none, never closed (whatever a worker wrote on it), or unreadable.
    for status, waits, fail, metadata in (
            ('closed', False, (), {'gc.outcome': 'fail'}), ('closed', False, (), {'gc.outcome': 'pass'}),
            ('closed', False, (), {}), ('open', True, (), {'gc.outcome': 'skipped'}),
            ('closed', True, ('show',), {'gc.outcome': 'skipped'})):
        took, launch_id = meets('C3', 'red', status, expected=1, fail=fail, **metadata)
        fault, case = events('prepare-failed')[-1], (status, fail, metadata)
        assert (fault['launch'], fault['check']) == (launch_id, 'infra:ledger'), (case, fault)
        assert 'C2 has no accepted green commit' in fault['reason'], (case, fault)
        seen = events('not-skipped')[-1]
        assert seen['launch'] == launch_id, (case, seen)
        assert ('gc bd show exited' if fail else f'{status}, outcome {metadata.get("gc.outcome")}') in seen['last'], (case, seen)
        assert (took >= stage_module().SKIP_WAIT) == waits and took < int(limit), (case, took)
    # A read that fails for a moment is repeated.
    publish({'ready': ['c3-red'], 'fail': ['show'],
             'beads': {'c3-red': {'status': 'open', 'metadata': attempt('C3', 'red', 1)}}})
    timer = Timer(2, beads, kwargs={'c3-red': ('closed', attempt('C3', 'red', 1, **{'gc.outcome': 'skipped'}))})
    timer.start()
    assert prepare(ROLE['red'])[0] == 'decline\n'
    timer.join()

    # A commit accepted on another parent is damage, not a missing commit: no wait, and no decline.
    launch('C1', 'red', 'k1')
    commit('C1', 'red', 'catalog_c1_test.go', 'package main // k1\n')
    judge('pass')
    gate('C1', 'red', 'k1', 1, 0)
    write_ledger(*(dict(row, parent='b' * 40) for row in ledger()))
    took, _ = meets('C1', 'green', 'closed', expected=1, **{'gc.outcome': 'skipped'})
    assert took < 2 and 'no accepted red commit on' in events('prepare-failed')[-1]['reason'], took
    assert len(events('skipped')) == 3


def killed_add(base):
    """Git itself is killed partway through `worktree add`. The next launch still gets a clean tree."""
    new_run('r-add', base)
    launch('C1', 'red', 'k1')
    (RUN / 'C1/red/dirty.go').write_text('package main\n')
    # Someone else's worktree, locked on purpose, is not ours to unlock.
    other = Path('/tmp/other-tree')
    git('worktree', 'add', '-q', '-B', 'other', other, base)
    git('worktree', 'lock', other)
    attributes = REPO / '.git/info/attributes'
    attributes.parent.mkdir(exist_ok=True)
    attributes.write_text('*.go filter=kill\n')
    Path('/tmp/kill-during-add').touch()
    before = len(ledger())
    prepare('pilot-test-author', expected=1)
    attributes.unlink()
    assert events('prepare-failed')[-1]['check'] == 'infra:git' and len(ledger()) == before
    assert 'worktree add' in Path('/tmp/killed-git').read_text()
    registration, = [path.parent for path in (REPO / '.git/worktrees').glob('*/gitdir')
                     if path.read_text().strip() == f'{RUN}/C1/red/.git']
    assert (registration / 'locked').exists(), 'the kill did not leave the lock this test is about'
    assert prepare('pilot-test-author')[0] == 'run\n'
    clean('C1', 'red', base)
    assert len(list((RUN / 'C1/attempts').glob('red-*/dirty.go'))) == 1 and len(ledger()) == before + 1
    assert (REPO / '.git/worktrees/other-tree/locked').exists(), 'an unrelated worktree was unlocked'
    git('worktree', 'unlock', other)
    git('worktree', 'remove', other)


def gate_setup(base):
    """A fault outside the judging itself still ends in the hold, never in an exit status or a silent loop."""
    module = stage_module()
    new_run('r-setup', base)
    launch('C1', 'red', 'g1')
    commit('C1', 'red', 'catalog_c1_test.go', 'package main // g1\n')
    gate_ = in_stage('C1', 'red', 'g1')
    judge('pass')
    lock = RUN / 'gate.lock'

    def repaired(repair):
        def respond():
            repair()
            shutil.rmtree(HOLD)
        return Operator(respond)

    with patched(module, RETRY_PAUSES=(0, 0, 0)):
        # The gate lock cannot be opened: three tries, the hold, and one verdict after the operator's repair.
        lock.unlink(missing_ok=True)
        lock.mkdir()
        person = repaired(lock.rmdir)
        assert gate_.decide() == 0
        held = person.held()
        assert (held['class'], held['check'], held['attempt']) == ('gate_infrastructure', 'infra:lock', 'g1'), held
        assert [(row['check'], row['number']) for row in events('infrastructure')] == [
            ('infra:lock', number) for number in (1, 2, 3)]
        assert len(ledger('verdict')) == 1
        # A FIFO in place of a file that the gate opens is refused, never waited on, and so is a symlink, even to
        # the file itself: the hold, then one verdict.
        launch('C1', 'green', 'g2')
        commit('C1', 'green', 'code.go', 'package main // g2\n')
        fresh, gate_ = (RUN / 'ledger.jsonl').read_bytes(), in_stage('C1', 'green', 'g2')
        files = ((lock, 'infra:lock'), (RUN / 'ledger.lock', 'infra:lock'), (STATE / 'lock', 'infra:error'),
                 (RUN / 'ledger.jsonl', 'infra:ledger'), (RUN / 'manifest.json', 'infra:manifest'),
                 (RUN / 'plan.json', 'infra:manifest'), (RUN / 'spec.md', 'infra:spec'))
        for put, (path, check) in ((put, file) for put in (fifo, Path.symlink_to) for file in files):
            tries = len(events('infrastructure'))
            with limited(45), replaced(path, put) as restore:
                person = repaired(restore)
                assert gate_.decide() == 0, path
            assert person.held()['check'] == check, (path, person.incident)
            assert [row['check'] for row in events('infrastructure')[tries:]] == [check] * 3, path
            assert len(ledger('verdict')) == 2, path
            (RUN / 'ledger.jsonl').write_bytes(fresh)
        # The log decides nothing, so a FIFO there only loses its lines.
        with limited(45), replaced(RUN / 'stage.log', fifo):
            assert gate_.decide() == 0
        (RUN / 'ledger.jsonl').write_bytes(fresh)
        # Prepare opens the seat lock the same way.
        launch_id = str(uuid4())
        put_marker(INFLIGHT, incident(id=launch_id))
        with replaced(STATE / 'lock', fifo):
            argv = [STAGE, 'prepare', ROLE['red'], launch_id]
            assert subprocess.run(argv, capture_output=True, timeout=20).returncode == 1
        shutil.rmtree(INFLIGHT)
        # The suspend call cannot even start: the hold stands and the gate waits on it.
        suspends = len(events('suspend'))

        def no_room(*_args, **_kwargs):
            raise OSError(errno.ENOSPC, 'injected: no temporary file')

        person = repaired(lambda: None)
        with patched(module.tempfile, TemporaryFile=no_room):
            gate_.hold(module.Infrastructure('infra:test', 'injected'))
        assert person.held()['check'] == 'infra:test'
        assert len(events('suspend')) == suspends + 1 and events('suspend')[-1]['ok'] is False
        # An unexpected error in a try is never the worker's fault.
        def broken():
            raise KeyError('injected')

        faults, whole = len(events('infrastructure')), gate_.barrier
        person = repaired(lambda: setattr(gate_, 'barrier', whole))
        gate_.barrier = broken
        assert gate_.decide() == 0
        held = person.held()
        assert held['check'] == 'infra:error' and 'KeyError' in held['reason'], held
        assert [row['check'] for row in events('infrastructure')[faults:]] == ['infra:error'] * 3
        # The check's directory is gone before the gate reads it: a context fault and a hold, not exit 1.
        vanished = Path('/tmp/vanished')
        vanished.mkdir()
        os.chdir(vanished)
        vanished.rmdir()
        lost = module.Gate(os.getppid())
        refused(module, 'infra:context', lost.judge_once)

        def stop():
            module.stop_signal = signal.SIGTERM

        person = Operator(stop)
        stopped(module, lost.decide)
        assert person.held()['check'] == 'infra:context'
        shutil.rmtree(HOLD)
        os.chdir(RUN / 'C1/green')
        # gate() itself: a fault that escapes decide is logged and retried, and the third in a row holds.
        outcomes, holds = [RuntimeError('injected 1'), RuntimeError('injected 2'), RuntimeError('injected 3'), 1], []

        def decide(_self):
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        handlers = {sig: signal.getsignal(sig) for sig in module.STOP_SIGNALS}
        try:
            with patched(module.Gate, decide=decide, hold=lambda _self, failure: holds.append(failure)):
                assert module.gate() == 1 and not outcomes
        finally:
            for sig, handler in handlers.items():
                signal.signal(sig, handler)
        assert [row['reason'] for row in events('gate-error')] == [f'RuntimeError: injected {n}' for n in (1, 2, 3)]
        assert [(failure.check, failure.reason) for failure in holds] == [('infra:error', 'RuntimeError: injected 3')]
    assert not HOLD.exists()


def competing_gates(base):
    """Two checks of one attempt: the hold of one binds the other, and neither waits for the other for ever."""
    module = stage_module()
    new_run('r-compete', base)
    launch('C1', 'red', 'c1')
    head = commit('C1', 'red', 'catalog_c1_test.go', 'package main // c1\n')
    gate_ = in_stage('C1', 'red', 'c1')
    lock, real_judge, seen = RUN / 'gate.lock', gate_.judge_once, []
    theirs = str(uuid4())

    def free():
        """Whether another gate could start a try now."""
        with lock.open('a') as other:
            try:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
        return True

    def other_gate_holds():
        """This gate's first try fails. While it sleeps, another gate uses up its tries and publishes a hold."""
        seen.append(HOLD.exists())
        gate_.judge_once = real_judge
        put_marker(HOLD, incident('gate_infrastructure', id=theirs))
        raise module.Infrastructure('infra:test', 'injected')

    def acknowledge(calls, tries):
        def respond():
            sleep(2)  # Long enough for every remaining try, had the gate gone on.
            seen.append((len(judge_calls()) - calls, len(events('infrastructure')) - tries, free()))
            shutil.rmtree(HOLD)
        return respond

    judge('pass')
    with patched(module, RETRY_PAUSES=(0, .1, .1)):
        # Before judging: the retry finds the hold, uses up no try, frees the lock and waits for the operator.
        gate_.judge_once = other_gate_holds
        person = Operator(acknowledge(len(judge_calls()), 0))
        assert gate_.decide() == 0 and person.held()['id'] == theirs
        assert seen == [False, (0, 1, True)], seen
        verdict, = ledger('verdict')
        assert verdict['commit'] == head and [row['number'] for row in events('infrastructure')] == [1]
        # Before a replay: the recorded verdict waits for the acknowledgement as well.
        gate_.judge_once = other_gate_holds
        replays = len(events('replay'))
        person = Operator(acknowledge(len(judge_calls()), 1))
        assert gate_.decide() == 0 and person.held() and seen[2:] == [False, (0, 1, True)], seen
        assert len(events('replay')) == replays + 1
        # A gate publishes its own hold before it frees the lock, so no other try starts in between.
        published, real_rename = [], Path.rename

        def rename(path, target):
            if target == HOLD:
                published.append(free())
            return real_rename(path, target)

        broken = [module.Infrastructure('infra:test', f'injected {number}') for number in (1, 2, 3)]

        def fail():
            raise broken.pop(0)

        gate_.judge_once = fail

        def repair():
            wait(lambda: len(events('hold-poll')) > polls)
            gate_.judge_once = real_judge
            seen.append(free())
            shutil.rmtree(HOLD)

        polls = len(events('hold-poll'))
        person = Operator(repair)
        with patched(Path, rename=rename):
            assert gate_.decide() == 0
        assert person.held()['reason'] == 'injected 3' and published == [False], published
        assert seen[-1] is True and not broken, 'the gate polls with gate.lock still taken'
        # A stalled process keeps the lock: each try gives up, and the gate holds with infra:lock.
        tries = len(events('infrastructure'))
        with lock.open('a') as stalled, patched(module, GATE_LOCK_LIMIT=.5):
            fcntl.flock(stalled, fcntl.LOCK_EX | fcntl.LOCK_NB)
            person = Operator(lambda: (fcntl.flock(stalled, fcntl.LOCK_UN), shutil.rmtree(HOLD)))
            # Were the wait unbounded, this would end it, and no hold would have been published.
            release = Timer(20, fcntl.flock, (stalled, fcntl.LOCK_UN))
            release.start()
            assert gate_.decide() == 0
            release.cancel()
        assert person.held()['check'] == 'infra:lock'
        assert [(row['check'], row['number']) for row in events('infrastructure')[tries:]] == [
            ('infra:lock', number) for number in (1, 2, 3)]
        # A holder may still wait at the barrier for a worker, so the wait includes that worker's deadline.
        put_marker(INFLIGHT, incident(deadline=monotonic() + 2))
        tries = len(events('infrastructure'))

        def no_hold(failure, _release):
            raise AssertionError(f'gave up on a gate that was waiting for its worker: {failure.check}')

        with lock.open('a') as busy, patched(module, GATE_LOCK_LIMIT=.5, KILL_MARGIN=1), patched(gate_, hold=no_hold):
            fcntl.flock(busy, fcntl.LOCK_EX | fcntl.LOCK_NB)
            release = Timer(2, fcntl.flock, (busy, fcntl.LOCK_UN))
            release.start()
            assert gate_.decide() == 0
            release.join()
        assert len(events('infrastructure')) == tries, 'a try gave up on a gate that was waiting for its worker'
        shutil.rmtree(INFLIGHT)
        # Nor does a damaged deadline in the reservation keep it waiting.
        for deadline in (float('inf'), monotonic() + 10 ** 6):
            put_marker(INFLIGHT, incident(deadline=deadline))
            calls, tries = len(judge_calls()), len(events('infrastructure'))
            with limited(60), lock.open('a') as stalled, patched(module, GATE_LOCK_LIMIT=.5):
                fcntl.flock(stalled, fcntl.LOCK_EX | fcntl.LOCK_NB)
                person = Operator(lambda: (shutil.rmtree(INFLIGHT), fcntl.flock(stalled, fcntl.LOCK_UN),
                                           shutil.rmtree(HOLD)))
                assert gate_.decide() == 0
            assert person.held()['check'] == 'infra:lock' and len(judge_calls()) == calls, deadline
            assert [row['check'] for row in events('infrastructure')[tries:]] == ['infra:lock'] * 3, deadline
        # A gate's hold, or one that cannot be read, stands when this gate starts, or appears while it waits for the
        # lock. It judges and replays nothing and uses up no try until the operator clears it.
        real_read, unread = module.read_file, {'left': 0}

        def read_file(path, *limit):
            if path == HOLD / 'incident.json' and HOLD.exists() and unread['left']:
                unread['left'] -= 1
                raise OSError(errno.EIO, 'injected read failure')
            return real_read(path, *limit)

        def counts():
            return len(judge_calls()), len(events('replay')), len(events('infrastructure'))

        def held_off(hold, waiting, times=0):
            """The status of this gate under this hold, and what it did after the operator cleared it."""
            before, polls, during, contended = counts(), len(events('hold-poll')), [], Event()
            real_lock = fcntl.flock

            def flock(file, operation):
                try:
                    real_lock(file, operation)
                except BlockingIOError:
                    if Path(file.name) == lock:
                        contended.set()
                    raise

            def publish_hold():
                unread['left'] = times
                put_marker(HOLD, hold)

            def other_gate(busy):
                if waiting:
                    assert contended.wait(10), 'this gate never waited for the lock'
                    publish_hold()
                real_lock(busy, fcntl.LOCK_UN)
                wait(lambda: len(events('hold-poll')) > polls or counts() != before)
                sleep(.5)  # Long enough to judge or replay, had the gate gone on.
                during.extend((counts(), free(), unread['left'] < max(times, 1), len(events('hold-poll')) - polls))
                shutil.rmtree(HOLD)

            if not waiting:
                publish_hold()
            watched = SimpleNamespace(flock=flock, LOCK_EX=fcntl.LOCK_EX, LOCK_NB=fcntl.LOCK_NB)
            with limited(30), lock.open('a') as busy, patched(module, read_file=read_file, fcntl=watched):
                real_lock(busy, fcntl.LOCK_EX | fcntl.LOCK_NB)
                other = Thread(target=other_gate, args=(busy,), daemon=True)
                other.start()
                status = gate_.decide()
                other.join()
            assert during == [before, True, True, 1], (hold, waiting, times, before, during)
            return status, tuple(now - then for now, then in zip(counts(), before))

        for bead, stage, name, times in (('C1', 'green', 'c2', 1), ('C2', 'red', 'c3', 10 ** 6)):
            launch(bead, stage, name)
            commit(bead, stage, f'{name}.go', f'package main // {name}\n')
            gate_ = in_stage(bead, stage, name)
            for done in ((1, 0, 0), (0, 1, 0)):  # Judged, then replayed.
                assert held_off(incident('gate_infrastructure'), True, times) == (0, done), name
        for kind in ('', [], {}, 7, None, 'unknown'):
            for waiting in (False, True):
                assert held_off(incident('worker_wall_time_exceeded', **{'class': kind}), waiting) == (0, (0, 1, 0))
        # A guard's own hold that proves its worker gone stops neither check.
        put_marker(HOLD, incident('worker_wall_time_exceeded', reaped_all=True))
        before = counts()
        with limited(30):
            assert gate_.decide() == 0 and counts() == (before[0], before[1] + 1, before[2])
        shutil.rmtree(HOLD)
    # Under the lock one try waits for three ledger locks, one gc and four git commands, each for TOOL_LIMIT,
    # for a seat with no reservation, for the judge, and up to 10 seconds to stop the command that overran.
    assert module.GATE_LOCK_LIMIT > module.UNRESERVED_LIMIT + module.JUDGE_LIMIT + 8 * module.TOOL_LIMIT + 10
    assert not HOLD.exists()


def single_bead_shapes(base):
    """Prepare answers run without a tree only for the single-bead pilots' own work directories."""
    new_run('r-single', base)
    run_id = 'run-a1B2c3D4'  # As pilot-run names a run: mktemp run-XXXXXXXX.
    # Controls: every step of every installed single-bead formula.
    shapes = set()
    for path in sorted(Path('/formulas').glob('*.formula.toml')):
        for step in tomllib.loads(path.read_text())['steps']:
            metadata = step.get('metadata', {})
            if 'gc.run_target' in metadata:
                shapes.add((path.name, metadata['gc.run_target'], metadata['gc.work_dir'].replace('{{run}}', run_id)))
    assert len(shapes) >= 4 and {role for _, role, _ in shapes} == set(ROLE.values()), shapes

    def answer(role, work_dir, expected=0):
        metadata = {'gc.routed_to': role, 'gc.iteration': '1', **({} if work_dir is None else {'gc.work_dir': work_dir})}
        beads(['p1'], p1=('open', metadata))
        return prepare(role, expected=expected)[0]

    for formula, role, work_dir in sorted(shapes):
        assert answer(role, work_dir) == 'run\n', (formula, role, work_dir)
    # Anything else is not proof that the bead is outside a batch.
    author, implementer = ROLE['red'], ROLE['green']
    for role, work_dir in (
        (author, None),
        (author, ''),
        (author, 5),
        (author, f'{RUN}/C1/red/'),
        (author, f'{RUN}/C1/red/.'),
        (author, f'{RUN}/C1'),
        (author, f'/factory/pilot-runs/{run_id}/implementation'),
        (implementer, f'/factory/pilot-runs/{run_id}/tests'),
        (author, f'/factory/pilot-runs/{run_id}/tests/'),
        (author, f'/factory/pilot-runs/{run_id}/tests\n'),
        (author, '/factory/pilot-runs/pilot-1/tests'),
        (author, '/factory/pilot-runs/run-a1_b2/tests'),
        (author, f'/factory/catalog-rehearsals/{run_id}/tests'),
        (author, '/factory/catalog-rehearsals/lane-b/C1/red'),
        (author, f'{run_id}/tests'),
    ):
        faults = len(state_events('prepare-failed'))
        assert answer(role, work_dir, expected=1) == '', (role, work_dir)
        fault, = state_events('prepare-failed')[faults:]
        assert fault['check'] == 'infra:bead' and 'work directory' in fault['reason'], (work_dir, fault)
    assert not ledger() and not (RUN / 'C1').exists()


def git_hardening(base):
    """Prepare's Git calls run nothing a worker left in the shared Git directory, and read the real objects."""
    new_run('r-git', base)
    ran = {name: Path(f'/tmp/{name}-ran') for name in ('hook', 'fsmonitor')}
    # A replace ref would give the next worker another commit's files under the accepted parent's name.
    git('checkout', '-q', '-b', 'planted')
    (REPO / 'planted.go').write_text('package main\n')
    git('add', 'planted.go')
    git('commit', '-qm', 'Planted')
    git('replace', base, git('rev-parse', 'HEAD'))
    git('checkout', '-q', 'main')
    hooks = REPO / '.git/hooks'
    hooks.mkdir(exist_ok=True)
    for name in ('post-checkout', 'reference-transaction'):
        (hooks / name).write_text(f'#!/bin/sh\ntouch {ran["hook"]}\n')
        (hooks / name).chmod(0o755)
    monitor = Path('/tmp/fsmonitor')
    monitor.write_text(f'#!/bin/sh\ntouch {ran["fsmonitor"]}\nexit 1\n')
    monitor.chmod(0o755)
    git('config', 'core.fsmonitor', monitor)
    try:
        # Controls: Git without the protections runs both and reads the replacement.
        git('checkout', '-q', 'main')
        git('status', '--porcelain')
        assert ran['hook'].exists() and ran['fsmonitor'].exists(), 'the fixtures do nothing'
        assert 'planted.go' in git('ls-tree', '--name-only', base)
        for path in ran.values():
            path.unlink()
        launch('C1', 'red', 'h1')
        assert not ran['hook'].exists(), 'prepare ran a hook from the shared Git directory'
        assert not ran['fsmonitor'].exists(), 'prepare ran the configured fsmonitor command'
        assert sorted(path.name for path in (RUN / 'C1/red').iterdir()) == ['.git', 'main.go'], 'a replace ref was read'
        # The gate reads HEAD and the common directory the same way.
        commit('C1', 'red', 'catalog_c1_test.go', 'package main // h1\n')
        for path in ran.values():
            path.unlink(missing_ok=True)  # The test's own commit ran them.
        judge('pass')
        gate('C1', 'red', 'h1', 1, 0)
        assert not ran['hook'].exists() and not ran['fsmonitor'].exists()
    finally:
        git('config', '--unset', 'core.fsmonitor')
        shutil.rmtree(hooks)
        git('replace', '-d', base)
        git('branch', '-qD', 'planted')
    clean('C1', 'red', git('rev-parse', 'HEAD', cwd=RUN / 'C1/red'))


MARKS = Path('/tmp/configured-ran')
HOOKS_OFF = ('-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false')


def marking(name, status=0):
    """A command for a repository setting: it leaves a mark and passes its input through."""
    path = Path('/tmp') / f'mark-{name}'
    path.write_text(f'#!/bin/sh\ntouch {MARKS}/{name}\n[ -t 0 ] || cat\nexit {status}\n')
    path.chmod(0o755)
    return str(path)


def marks():
    """What ran since the last look."""
    found = {path.name for path in MARKS.iterdir()}
    for name in found:
        (MARKS / name).unlink()
    return found


@contextmanager
def worker_settings(attributes, *settings):
    """The shared repository as a worker could leave it: these attributes and settings, until the body ends."""
    config, info = REPO / '.git/config', REPO / '.git/info/attributes'
    kept = config.read_bytes()
    info.parent.mkdir(exist_ok=True)
    info.write_text(attributes)
    MARKS.mkdir(exist_ok=True)
    try:
        for setting in settings:
            git('config', *setting)
        marks()
        yield
    finally:
        config.write_bytes(kept)
        (REPO / '.git/config.worktree').unlink(missing_ok=True)
        info.unlink()


def checked_out(base, branch='control', fails=False):
    """The control: what runs when Git checks out this commit with only hooks and fsmonitor off."""
    tree = Path('/tmp/control-tree')
    done = subprocess.run([*GIT, *HOOKS_OFF, 'worktree', 'add', '-q', '-B', branch, tree, base], cwd=REPO,
                          capture_output=True)
    assert (done.returncode != 0) == fails, ('the control checkout', done)
    content = (tree / 'main.go').read_bytes() if (tree / 'main.go').exists() else None
    if content is not None:
        os.utime(tree / 'main.go', (1, 1))  # Status then reads the file again, through the clean filter.
        subprocess.run([*GIT, *HOOKS_OFF, 'status', '--porcelain'], cwd=tree, capture_output=True)
    ran = marks()
    shutil.rmtree(tree, ignore_errors=True)
    subprocess.run([*GIT, *HOOKS_OFF, 'worktree', 'prune'], cwd=REPO, check=True)
    subprocess.run([*GIT, *HOOKS_OFF, 'branch', '-qD', branch], cwd=REPO, capture_output=True)
    return ran, content


def configured_commands(base):
    """Prepare and the gate start no program that the shared repository's config or attributes name."""
    module = stage_module()
    seed = b'package main\n'

    def refused_launch(name, reason):
        beads([name], **{name: ('open', attempt('C1', 'red', 1))})
        prepare('pilot-test-author', expected=1)
        fault = events('prepare-failed')[-1]
        assert fault['check'] == 'infra:git' and reason in fault['reason'], fault
        assert not ledger() and not marks()

    # A filter: its commands do not run, required or not, and the tree holds the committed bytes. The name has
    # characters that `git -c NAME=VALUE` cannot carry.
    driver = 'filter.W=x.y'
    smudge, clean_ = (f'{driver}.smudge', marking('smudge')), (f'{driver}.clean', marking('clean'))
    for number, (settings, expected, fails) in enumerate((
        ((smudge, clean_), {'smudge', 'clean'}, False),
        ((smudge, clean_, (f'{driver}.required', 'true')), {'smudge', 'clean'}, False),
        (((f'{driver}.process', marking('process', 1)), (f'{driver}.required', 'true')), {'process'}, True),
        # In the config file of the main worktree, which `worktree add` copies to the new one.
        ((('extensions.worktreeConfig', 'true'), ('--worktree', *smudge), ('--worktree', *clean_)), {'smudge', 'clean'},
         False),
        # An attribute may also name a filter that has no command, or none at all.
        (((f'{driver}.required', 'true'),), set(), False),
        ((), set(), False),
    )):
        new_run(f'r-filter-{number}', base)
        with worker_settings('*.go filter=W=x.y\n', *settings):
            ran, _ = checked_out(base, fails=fails)
            assert ran == expected, ('the control ran', ran, settings)
            reread = Path('/tmp/reread-new-tree')
            reread.touch()  # Else the index could tell prepare's status enough, and no clean filter would be due.
            launch('C1', 'red', f'filter-{number}')
            reread.unlink()
            assert not marks(), ('prepare ran a configured filter', settings)
            assert (RUN / 'C1/red/main.go').read_bytes() == seed
            judge('pass')
            tree = RUN / 'C1/red'
            # A commit made without the index, because the test's own Git would run the filters.
            git('update-ref', 'HEAD', git('commit-tree', 'HEAD^{tree}', '-p', 'HEAD', '-m', 'red', cwd=tree), cwd=tree)
            gate('C1', 'red', f'filter-{number}', 1, 0)
            assert not marks(), ('the gate ran a configured filter', settings)

    # A file that the config includes can apply to the new branch or tree only, so its keys cannot be listed.
    hidden = Path('/tmp/hidden-config')
    hidden.write_text(f'[filter "w"]\n\tsmudge = {marking("smudge")}\n')
    for number, key in enumerate(('include.path', 'includeIf.onbranch:batch/**.path')):
        new_run(f'r-include-{number}', base)
        with worker_settings('*.go filter=w\n', (key, str(hidden))):
            assert checked_out(base, 'batch/control')[0] == {'smudge'}, key
            refused_launch(f'include-{number}', 'includes another file')
    # Neither can the keys of a config that Git cannot read.
    new_run('r-damaged', base)
    with worker_settings(''):
        with (REPO / '.git/config').open('a') as config:
            config.write('[filter "w"\n')
        refused_launch('damaged', 'cannot list the Git config')

    # Attributes can change bytes with no command, and status calls the result clean.
    new_run('r-eol', base)
    with worker_settings('*.go eol=crlf\n'):
        assert checked_out(base) == (set(), seed.replace(b'\n', b'\r\n'))
        refused_launch('eol', 'exact bytes')

    # Git quotes this name in some listings, but it is an ordinary file.
    git('checkout', '-q', '-b', 'quoted')
    (REPO / 'notes".txt').write_text('kept\n')
    git('add', 'notes".txt')
    git('commit', '-qm', 'Quoted')
    new_run('r-quoted', git('rev-parse', 'HEAD'))
    git('checkout', '-q', 'main')
    launch('C1', 'red', 'quoted')
    assert (RUN / 'C1/red/notes".txt').read_text() == 'kept\n'

    # In a partial clone, reading a missing object fetches it with a command that the config names.
    new_run('r-fetch', base)
    launch('C1', 'red', 'fetch')
    commit('C1', 'red', 'catalog_c1_test.go', 'package main // fetch\n')
    tree, missing = RUN / 'C1/red', '12' * 20
    branch = REPO / '.git' / git('symbolic-ref', 'HEAD', cwd=tree)
    with worker_settings('', ('core.repositoryFormatVersion', '1'), ('extensions.partialClone', 'o'),
                         ('remote.o.promisor', 'true'), ('remote.o.url', str(REPO)),
                         ('remote.o.uploadpack', f'touch {MARKS}/uploadpack; false')):
        gate_, head = in_stage('C1', 'red', 'fetch'), branch.read_text()
        branch.write_text(f'{missing}\n')
        subprocess.run([*GIT, *HOOKS_OFF, 'rev-parse', '--verify', '--quiet', 'HEAD^{commit}'], cwd=tree,
                       stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
        assert marks() == {'uploadpack'}, 'the control fetched nothing'
        refused(module, 'infra:git', gate_.judge_once)
        assert not marks() and not ledger('judging'), 'the gate ran a configured fetch command'
        branch.write_text(head)
        judge('pass')
        assert gate_.judge_once() == 0
    os.chdir('/')


def pilot_run_git(base):
    """pilot-run's Git, which goes through `pilot-batch git`, starts no configured program even on a terminal."""
    git('checkout', '-q', '-b', 'changed')
    (REPO / 'main.go').write_text('package main // changed\n')
    (REPO / 'other.go').write_text('package main\n')
    git('add', '.')
    git('commit', '-qm', 'Changed')
    changed = git('rev-parse', 'HEAD')
    git('checkout', '-q', 'main')

    def run(prefix, *args):
        """The output of Git with a terminal, where it would start a pager, and what it started."""
        master, terminal = os.openpty()
        done = subprocess.run([*prefix, '-C', str(REPO), *args], stdin=subprocess.DEVNULL, stdout=terminal,
                              stderr=subprocess.PIPE, timeout=60)
        os.close(terminal)
        output = b''
        try:
            while part := os.read(master, 65536):
                output += part
        except OSError:  # Linux reports the closed terminal so.
            pass
        os.close(master)
        assert done.returncode == 0, (args, done)
        return output, marks()

    tree = Path('/tmp/pilot-tree')
    no_programs = ('--no-ext-diff', '--no-textconv')
    commands = ((('worktree', 'add', '-b', 'pilot/x', str(tree), base), {'smudge', 'pager.worktree'}),
                (('worktree', 'add', '--no-checkout', '-b', 'pilot/x', str(tree), base), {'pager.worktree'}),
                (('archive', base), {'smudge', 'pager.archive'}),
                (('show-ref', '--verify', '--hash', 'refs/heads/main'), {'pager.show-ref'}),
                (('diff', *no_programs, base, changed, '--'), {'pager.diff'}))
    settings = [(f'pager.{name}', marking(f'pager.{name}')) for name in ('worktree', 'archive', 'show-ref', 'diff')]
    settings += [('filter.w.smudge', marking('smudge')), ('filter.w.clean', marking('clean')),
                 ('diff.external', marking('external')), ('diff.w.command', marking('command')),
                 ('diff.w.textconv', marking('textconv'))]
    with worker_settings('*.go filter=w diff=w\n', *settings):
        for args, expected in commands:
            for prefix, wanted in ((['/usr/bin/git', *HOOKS_OFF], expected), ([PILOT_BATCH, 'git'], set())):
                output, ran = run(prefix, *args)
                assert ran == wanted, (prefix, args, ran)
                if args[0] == 'worktree':
                    assert '--no-checkout' in args or (tree / 'main.go').read_text() == 'package main\n'
                    git(*HOOKS_OFF, 'worktree', 'remove', '--force', tree)
                    git('branch', '-qD', 'pilot/x')
                    marks()
        assert b'+package main // changed' in output, output
        # Control for the two flags: they, not the environment, stop the configured diff command.
        assert run([PILOT_BATCH, 'git'], 'diff', base, changed, '--')[1] == {'command'}
    with worker_settings('', ('include.path', '/tmp/hidden-config')):
        done = subprocess.run([PILOT_BATCH, 'git', '-C', str(REPO), 'rev-parse', 'HEAD'], capture_output=True, text=True)
        assert (done.returncode, done.stdout) == (3, '') and 'includes another file' in done.stderr, done
    git('branch', '-qD', 'changed')
    config_race(base, changed)
    exports(base)


def config_race(base, changed):
    """A live worker adds commands after git_env listed the config: nothing that pilot-run calls starts one."""
    config, late, listed, used = REPO / '.git/config', *map(Path, ('/tmp/late', '/tmp/config-listed', '/tmp/config-used'))
    hooks, tree, out = Path('/tmp/late-hooks'), Path('/tmp/race-tree'), Path('/tmp/race-export')
    hooks.mkdir()
    for name in ('post-checkout', 'reference-transaction', 'post-index-change'):
        (hooks / name).symlink_to(marking('late-hook'))
    late.write_text(f'[core]\n\thooksPath = {hooks}\n\tfsmonitor = {marking("late-monitor", 1)}\n'
                    f'[filter "w"]\n\tsmudge = {marking("late-smudge")}\n\tclean = {marking("late-clean")}\n'
                    f'[diff]\n\texternal = {marking("late-external")}\n'
                    f'[diff "w"]\n\tcommand = {marking("late-command")}\n\ttextconv = {marking("late-textconv")}\n')

    def ran(*args):
        done = subprocess.run([PILOT_BATCH, *map(str, args)], stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        assert done.returncode == 0, (args, done)
        assert config.read_bytes() == used.read_bytes(), 'the worker changed nothing'
        return marks()

    def remove(path):
        config.write_bytes(listed.read_bytes())
        git('worktree', 'remove', '--force', path)
        git('branch', '-qD', 'race')
        marks()

    with worker_settings('* filter=w diff=w\nmain.go export-ignore\n'):
        listed.write_bytes(config.read_bytes())
        used.write_bytes(config.read_bytes() + f'[include]\n\tpath = {late}\n'.encode())
        try:
            # Controls: the listing cannot protect a command that runs filters.
            assert ran('git', '-C', REPO, 'archive', changed) == {'late-smudge'}
            assert ran('git', '-C', REPO, 'worktree', 'add', '-b', 'race', tree, base) == {'late-smudge'}
            remove(tree)
            # What pilot-run calls instead, in its order, and its other commands.
            os.utime(REPO / 'main.go', (1, 1))
            out.mkdir()
            for args in (('git', '-C', REPO, 'rev-parse', '--verify', f'{base}^{{commit}}'),
                         ('export', REPO, changed, out),
                         ('git', '-C', REPO, 'worktree', 'add', '--no-checkout', '-b', 'race', tree, base),
                         ('git', '-C', tree, 'read-tree', base),
                         ('export', REPO, base, tree),
                         ('git', '-C', tree, 'rev-parse', 'HEAD'),
                         ('git', '-C', REPO, 'show-ref', '--verify', '--hash', 'refs/heads/main'),
                         ('git', '-C', REPO, 'diff', '--no-ext-diff', '--no-textconv', base, changed, '--')):
                assert ran(*args) == set(), args
            assert (out / 'main.go').read_text() == 'package main // changed\n', 'an attribute hid or changed a file'
            config.write_bytes(listed.read_bytes())
            assert (tree / 'main.go').read_text() == 'package main\n'
            assert git('status', '--porcelain', '--untracked-files=all', cwd=tree) == '', 'not a clean worktree'
            remove(tree)
        finally:
            listed.unlink()
            used.unlink()
    shutil.rmtree(out)


def exports(base):
    """pilot-batch export writes every regular file as committed, and refuses anything else."""
    git('checkout', '-q', '-b', 'odd')
    contents = {'notes".txt': b'', 'a dir/x.sh': b'#!/bin/sh\r\n\xff', 'main.go': b'no newline at the end'}
    for name, content in contents.items():
        (REPO / name).parent.mkdir(exist_ok=True)
        (REPO / name).write_bytes(content)
    (REPO / 'a dir/x.sh').chmod(0o755)
    git('add', '.')
    git('commit', '-qm', 'Odd')
    odd = git('rev-parse', 'HEAD')
    (REPO / 'link').symlink_to('/etc')
    git('add', 'link')
    git('commit', '-qm', 'Link')
    link = git('rev-parse', 'HEAD')
    git('checkout', '-q', 'main')
    git('branch', '-qD', 'odd')

    def export(commit, status):
        target = Path('/tmp/exported')
        target.mkdir()
        done = subprocess.run([PILOT_BATCH, 'export', REPO, commit, target], capture_output=True, text=True, timeout=60)
        assert done.returncode == status, (commit, done)
        found = {path.relative_to(target).as_posix(): (path.read_bytes(), path.stat().st_mode & 0o111 != 0)
                 for path in target.rglob('*') if path.is_file()}
        shutil.rmtree(target)
        return found, done.stderr

    found, _ = export(odd, 0)
    assert found.keys() == set(git('ls-tree', '-r', '-z', '--name-only', odd).strip('\0').split('\0'))
    for name, content in contents.items():
        assert found[name] == (content, name == 'a dir/x.sh'), name
    found, reason = export(link, 3)
    assert not found and "'link' is not a regular file" in reason, (found, reason)
    assert 'cannot export' in export('12' * 20, 3)[1]


def fail_closed_rules(base):
    """Rules the earlier groups never broke: each refuses for its own reason."""
    module = stage_module()
    new_run('r-rules', base)
    launch('C1', 'red', 'f1')
    head = commit('C1', 'red', 'catalog_c1_test.go', 'package main // f1\n')
    gate_ = in_stage('C1', 'red', 'f1')
    tree = RUN / 'C1/red'
    # The commit is resolved once. A first try records it; after that the tree may not move.
    judge('infrastructure', 'infra:toolchain')
    refused(module, 'infra:toolchain', gate_.judge_once)
    assert ledger('judging')[0]['commit'] == head
    later = commit('C1', 'red', 'catalog_c1_test.go', 'package main // moved\n')
    judge('pass')
    refused(module, 'infra:commit', gate_.judge_once)
    assert later != head and not ledger('verdict')
    git('reset', '-q', '--hard', head, cwd=tree)
    assert gate_.judge_once() == 0 and ledger('verdict')[0]['commit'] == head
    # The stage path must be a worktree of the pilot repository, not some other repository left there.
    launch('C1', 'green', 'f2')
    commit('C1', 'green', 'code.go', 'package main // f2\n')
    gate_ = in_stage('C1', 'green', 'f2')
    tree, aside = RUN / 'C1/green', RUN / 'C1/green.aside'
    tree.rename(aside)
    tree.mkdir()
    git('init', '-q', '-b', 'main', cwd=tree)
    (tree / 'code.go').write_text('package main\n')
    git('add', 'code.go', cwd=tree)
    git('commit', '-qm', 'Standalone', cwd=tree)
    os.chdir(tree)
    refused(module, 'infra:commit', gate_.judge_once)
    assert len(ledger('judging')) == 1
    os.chdir('/')
    shutil.rmtree(tree)
    aside.rename(tree)
    os.chdir(tree)
    assert gate_.judge_once() == 0
    # The barrier does not wait for ever on a seat that stays held.
    assert not INFLIGHT.exists() and not HOLD.exists()
    with patched(module, UNRESERVED_LIMIT=1, KILL_MARGIN=1), (STATE / 'lock').open('a') as seat_lock:
        fcntl.flock(seat_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for deadline, least, most in ((None, 1, 3), (2, 3, 6), (float('inf'), 1, 3), (float('-inf'), 1, 3),
                                      (float('nan'), 1, 3), (10 ** 6, 1, 3)):
            if deadline:
                # A reservation is waited on until its own deadline plus the kill margin, not the shorter limit.
                # A deadline that no guard sets does not count.
                put_marker(INFLIGHT, incident(deadline=monotonic() + deadline))
            # Were the rule missing, the barrier would wait until this frees the seat, and then pass.
            release = Timer(most + 2, fcntl.flock, (seat_lock, fcntl.LOCK_UN))
            release.start()
            gate_.waited, begun = False, monotonic()
            refused(module, 'infra:barrier', gate_.barrier)
            assert least <= monotonic() - begun < most, (deadline, monotonic() - begun)
            release.cancel()
            release.join()
            shutil.rmtree(INFLIGHT, ignore_errors=True)
    assert gate_.barrier() is None
    # Beside a live worker with a damaged deadline the gate ends in the hold: not judged, and no attempt spent.
    launch('C2', 'red', 'f3')
    commit('C2', 'red', 'catalog_c2_test.go', 'package main // f3\n')
    gate_, calls, during = in_stage('C2', 'red', 'f3'), len(judge_calls()), []
    put_marker(INFLIGHT, incident(deadline=float('inf')))
    with limited(60), patched(module, UNRESERVED_LIMIT=1, RETRY_PAUSES=(0, 0, 0)), (STATE / 'lock').open('a') as worker:
        fcntl.flock(worker, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def worker_gone():
            during.append(len(judge_calls()) - calls)
            shutil.rmtree(INFLIGHT)
            fcntl.flock(worker, fcntl.LOCK_UN)
            shutil.rmtree(HOLD)

        person = Operator(worker_gone)
        assert gate_.decide() == 0
    assert person.held()['check'] == 'infra:barrier' and during == [0] and len(judge_calls()) == calls + 1
    marker_rules(module, gate_)
    # Lineage: red starts from the previous bead's accepted green, green from the bead's own accepted red.
    run = module.Run(RUN)
    run.load()
    one, two, three = 'a' * 40, 'b' * 40, 'c' * 40
    red = {'type': 'verdict', 'attempt': 'x', 'class': 'pass', 'bead': 'C1', 'stage': 'red', 'commit': one,
           'parent': run.base}
    green = dict(red, attempt='y', stage='green', commit=two, parent=one)
    assert module.lineage([], run, 'C1', 'red') == (run.base, None)
    assert module.lineage([red], run, 'C1', 'green') == (run.base, one)
    assert module.lineage([red, green], run, 'C2', 'red') == (two, None)
    assert module.accepted([dict(red, **{'class': 'quality'})], 'C1', 'red') is None
    for name, action in {
        'green with no accepted red': lambda: module.lineage([], run, 'C1', 'green'),
        'green on a red that failed': lambda: module.lineage([dict(red, **{'class': 'quality'})], run, 'C1', 'green'),
        'red accepted on another parent': lambda: module.lineage([dict(red, parent=three)], run, 'C1', 'green'),
        'the previous bead has no accepted green': lambda: module.lineage([red], run, 'C2', 'red'),
    }.items():
        try:
            refused(module, 'infra:ledger', action)
        except AssertionError as exc:
            raise AssertionError(f'{name}: {exc}') from None
    # An attempt that was spent with no verdict, and no gc.outcome=fail to explain it, gets its record
    # from the next launch.
    new_run('r-gap', base)
    launch('C1', 'red', 'm1')
    beads(['m2'], m1=('closed', attempt('C1', 'red', 1, **{'gc.outcome': 'pass'})),
          m2=('open', attempt('C1', 'red', 2)))
    assert prepare('pilot-test-author')[0] == 'run\n'
    gap, = ledger('verdict')
    assert (gap['check'], gap['class'], gap['attempt'], gap['iteration'], gap['commit']) == (
        'gate:missing-verdict', 'quality', 'm1', 1, None), gap
    pack = json.loads((RUN / 'packs/C1.test-author.json').read_text())
    assert pack['previous_attempt']['check'] == 'gate:missing-verdict', pack
    # The same happens when the ledger loses a quality verdict after Gas City made attempt 2: nothing is judged
    # again or accepted, but the name of the failure and its feedback are gone.
    new_run('r-lost', base)
    launch('C1', 'red', 'l1')
    commit('C1', 'red', 'catalog_c1_test.go', 'package main // l1\n')
    judge('quality', 'red:scope', reason='outside the test')
    gate('C1', 'red', 'l1', 1, 1)
    path, calls = RUN / 'ledger.jsonl', len(judge_calls())
    path.write_bytes(b''.join(path.read_bytes().splitlines(keepends=True)[:-1]))
    beads(['l2'], l1=('closed', attempt('C1', 'red', 1)), l2=('open', attempt('C1', 'red', 2)))
    assert prepare('pilot-test-author')[0] == 'run\n'
    gap, = ledger('verdict')
    assert (gap['check'], gap['class'], gap['attempt'], gap['commit']) == (
        'gate:missing-verdict', 'quality', 'l1', None) and len(judge_calls()) == calls, gap
    text = (RUN / 'packs/C1.test-author.json').read_text()
    assert json.loads(text)['previous_attempt']['check'] == 'gate:missing-verdict'
    assert 'red:scope' not in text and 'outside the test' not in text
    # Each launch record that is lost gives one relaunch back.
    kept = [row for row in ledger() if row['attempt'] == 'l1']
    assert [prepare('pilot-test-author')[0] for _ in range(2)] == ['run\n', 'limit\n']
    write_ledger(*kept)
    assert [prepare('pilot-test-author')[0] for _ in range(3)] == ['run\n', 'run\n', 'limit\n']
    # With the launch of attempt 1 gone as well there is nothing to record the gap for, and prepare fails.
    write_ledger()
    prepare('pilot-test-author', expected=1)
    assert 'no single failed verdict' in events('prepare-failed')[-1]['reason']


def marker_rules(module, gate_):
    """A marker is what the guard or the gate writes, or it is unreadable. The rest of the gate asks no more."""
    guard, gate_hold = load('cursor_guard', GUARD), module.Gate.gate_hold
    # Every class the guard writes is on the list, and what the guard and the gate really write is readable.
    kinds = {node.args[1].value for node in ast.walk(ast.parse(Path(GUARD).read_text()))
             if isinstance(node, ast.Call) and getattr(node.func, 'id', None) == 'latch'}
    assert len(kinds) > 4 and kinds | {'reservation'} == set(module.GUARD_CLASSES), kinds
    # The guard drains a worker past its deadline and then suspends the city, before a gate gives up on the seat.
    assert guard.DRAIN_LIMIT + guard.SUSPEND_LIMIT + guard.STOP_LIMIT < module.KILL_MARGIN
    assert module.marker(INFLIGHT) is None and module.marker(HOLD) is None and not gate_hold(None)
    for kind in module.GUARD_CLASSES:
        data = guard.reserve('pilot-implementer', 60, 'cursor')
        assert module.marker(INFLIGHT) == data and module.seat_deadline() == data['deadline'] + module.KILL_MARGIN
        if kind == 'reservation':
            INFLIGHT.rename(HOLD)  # A guard killed as it latched.
        else:
            with patched(guard, suspend=lambda _marker: True):
                guard.latch(data, kind, 75)
        assert module.marker(HOLD) == data and data['class'] == kind and not gate_hold(data)
        shutil.rmtree(HOLD)
    with patched(gate_, wait_for_hold=lambda _blocking: None):
        gate_.hold(module.Infrastructure('infra:test', 'injected'))
    assert module.marker(HOLD)['check'] == 'infra:test' and gate_hold(module.marker(HOLD))
    shutil.rmtree(HOLD)
    # Anything else is unreadable in either place, and counts as a gate's hold.
    inf, nan = float('inf'), float('nan')
    for text in (
        '', '{"id"', '{}', '[]', 'null', '7', '"id"', '[' * 100000,
        *(incident('gate_infrastructure', id=value) for value in ('', 'a', None, 7, [])),
        *(incident(**{'class': value}) for value in ('', 'unknown', 'gate', None, 7, True, [], ['reservation'], {})),
        *(incident(id=value) for value in ('', 'a', None, 7)),
        *(incident(incarnation=value) for value in ('', 'here', None, 7)),
        *(incident(reaped_all=value) for value in ('true', None, 0, 1)),
        *(incident(deadline=value) for value in (inf, -inf, nan, True, False, 0.0, -5.0, 10 ** 400, '9', None, [])),
        incident().replace('"deadline"', '"other"'), incident().replace('"class"', '"other"'),
    ):
        for path in (INFLIGHT, HOLD):
            put_marker(path, text)
            assert module.marker(path) == {} and gate_hold(module.marker(path)), (path.name, text[:200])
            assert module.seat_deadline() is None
            shutil.rmtree(path)
    put_marker(INFLIGHT, incident('gate_infrastructure'))  # No gate reserves the seat.
    assert module.marker(INFLIGHT) == {}
    shutil.rmtree(INFLIGHT)
    put_marker(HOLD, incident('worker_wall_time_exceeded', reaped_all=True))
    file, kept = HOLD / 'incident.json', STATE / 'incident.kept'
    kept.write_text(file.read_text())
    for damage in (lambda: file.chmod(0), file.unlink, file.mkdir, lambda: (file.rmdir(), os.mkfifo(file)),
                   lambda: (file.unlink(), file.symlink_to(kept))):
        damage()
        with limited(10):
            assert module.marker(HOLD) == {} and gate_hold(module.marker(HOLD))
    shutil.rmtree(HOLD)
    kept.unlink()
    for put in (HOLD.touch, lambda: HOLD.symlink_to('nowhere')):  # Not even a directory.
        put()
        assert module.marker(HOLD) == {}
        HOLD.unlink()
    for path in (INFLIGHT, HOLD):  # Nor does the barrier pass either marker without its incident.
        path.mkdir()
        refused(module, 'infra:barrier', gate_.barrier)

        def lstat(_path):
            raise OSError(errno.EIO, 'injected lookup failure')

        with patched(Path, lstat=lstat), patched(os, lstat=lstat):  # Only a marker that is known to be missing is absent.
            assert module.marker(path) == {}
        path.rmdir()

    def usable(deadline, **change):
        put_marker(INFLIGHT, incident(deadline=deadline, **change))
        try:
            return module.seat_deadline() is not None
        finally:
            shutil.rmtree(INFLIGHT)

    def by_guard(profile):
        """The wall time that the guard itself takes from this profile, or None if it refuses."""
        with patched(guard, PROFILE=profile):
            try:
                return guard.budget(guard.profile())
            except (SystemExit, RecursionError):
                return None

    # A deadline counts up to the longest reservation: the guard's limit on prepare, or the wall time in a profile
    # that the guard would take. A symlink, or a profile that a worker owns, is not one.
    own = Path('/tmp/active.json')
    own.write_text(ROOT_PROFILES[0][1])
    for profile, seconds in (*((PROFILES / name, seconds) for name, _, _, seconds in ROOT_PROFILES),
                             (PROFILES / 'symlink', 30), (own, 30), (PROFILES / 'missing', 30)):
        assert max(30, by_guard(profile) or 0) == seconds, profile
        with patched(module, PROFILE=profile):
            assert module.longest_reservation() == seconds, profile
            assert usable(monotonic() + seconds - 5) and not usable(monotonic() + seconds + 5), profile
    own.unlink()
    # The clock of another container says nothing here.
    assert usable(monotonic() + 5) and not usable(
        monotonic() + 5, incarnation='01234567-89ab-cdef-0123-456789abcdef:42')


def gate_killed_after_pass(base):
    """The accepted residual: only the gate is killed after it wrote a pass. It must fail closed."""
    new_run('r-residual', base)
    launch('C1', 'red', 'p1')
    head = commit('C1', 'red', 'catalog_c1_test.go', 'package main // p1\n')
    judge('pass')
    gate('C1', 'red', 'p1', 1, 0)
    # Gas City saw the check die, spent the attempt and made attempt 2. The ledger says attempt 1 passed.
    beads(['p2'], p1=('closed', attempt('C1', 'red', 1)), p2=('open', attempt('C1', 'red', 2)))
    for _ in range(2):  # Every launch, so also after clear and resume.
        prepare('pilot-test-author', expected=1)
        fault = events('prepare-failed')[-1]
        assert fault['check'] == 'infra:ledger' and 'no single failed verdict' in fault['reason'], fault
    # Nothing was launched or lost: the pass and its commit are still the record.
    verdict, = ledger('verdict')
    assert (verdict['class'], verdict['commit']) == ('pass', head) and len(ledger('launch')) == 1
    assert git('rev-parse', 'HEAD', cwd=RUN / 'C1/attempts/red-1') == head


GROUPS = {group.__name__: group for group in (
    batch, context_packs, durability, ledger_chain, ledger_order, seeded_ledger, verdict_names, spec_reads, comparison, native_stop,
    stale_blocked, skipped_step, killed_add, gate_setup, competing_gates, single_bead_shapes, git_hardening, configured_commands,
    pilot_run_git, fail_closed_rules, gate_killed_after_pass)}


def write_profiles():
    """As root, before the tests run: the profiles that marker_rules reads."""
    PROFILES.mkdir()
    for name, text, mode, _ in ROOT_PROFILES:
        (PROFILES / name).write_text(text)
        (PROFILES / name).chmod(mode)
    (PROFILES / 'symlink').symlink_to(ROOT_PROFILES[0][0])


def main(names):
    if names == ['--write-profiles']:
        return write_profiles()
    assert os.getuid() == 10001
    unknown = [name for name in names if name not in GROUPS]
    if unknown:
        print(f'unknown group {unknown}; choose from: {" ".join(GROUPS)}', file=sys.stderr)
        return 2
    base = setup()
    for name in names or GROUPS:
        fresh_fixtures()
        GROUPS[name](base)
        print(f'Passed: {name}', flush=True)
    if not names:
        print('Passed: batch-stage')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
