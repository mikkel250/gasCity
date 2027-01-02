"""Offline qualification, invoked only by ./run in its private PID namespace."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from time import monotonic, sleep

CLI, PHASE = sys.argv[1:]
OTHER = {'cursor': 'claude', 'claude': 'cursor', 'codex': 'cursor'}[CLI]
ENTRIES = {name: f'/opt/factory/pilot-workflow/{name}-guard' for name in (CLI, OTHER)}
GUARD = ENTRIES[CLI]
PATHS = {'cursor': '/opt/cursor-agent/cursor-agent', 'claude': '/opt/claude/claude', 'codex': '/opt/codex/codex'}
# The process name Gas City looks for under each provider's pane.
COMM = {'cursor': 'cursor-agent', 'claude': 'claude', 'codex': 'codex'}
# What the profile's launches carry: its args, then its model, and for Claude its effort.
CODEX_ARGS = json.loads(Path('/codex.json').read_text())['provider']['args']
ARGS = {'codex': CODEX_ARGS, 'cursor': ['-f', '--trust'], 'claude': ['--disallowedTools=Agent,Task,Workflow,Skill']}[CLI]
OPTIONS = {'codex': ['--dangerously-bypass-approvals-and-sandbox', '--model', 'gpt-6-luna', '-c',
                     'model_reasoning_effort=medium'],
           'cursor': ['--model', 'composer-2.5'], 'claude': ['--effort', 'low', '--model', 'claude-haiku-5-5']}[CLI]
ROUTE = [*ARGS, *OPTIONS]
# The other provider's, for a profile that names it.
OTHER_ROUTE = {'codex': ['-f', '--trust', '--model', 'composer-2.5'],
               'claude': ['-f', '--trust', '--model', 'composer-2.5'],
               'cursor': ['--disallowedTools=Agent,Task,Workflow,Skill', '--effort', 'low',
                          '--model', 'claude-haiku-5-5']}[CLI]
# Only the Claude worker loses the API credentials; its subscription login stays.
CREDENTIALS = {'cursor': ['ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDE_CODE_OAUTH_TOKEN'],
               'claude': ['CLAUDE_CODE_OAUTH_TOKEN']}
CREDENTIALS['codex'] = CREDENTIALS['cursor']
STATE = Path('/factory/city/.gc/runtime/cursor-guard')
HOLD, INFLIGHT = STATE / 'hold', STATE / 'inflight'
EVENTS = Path('/tmp/events')
assert Path('/.dockerenv').exists() and all(Path(p).samefile('/fixtures/cursor-agent') for p in PATHS.values())
os.environ.update(WORKER_WALL_TIME='30m', GC_RIG='untrusted')
os.environ.update(dict.fromkeys(CREDENTIALS['cursor'], 'fixture-marker'))


def prompt(text):
    return '[first-factory] pilot-test-author-1\n' + text if CLI == 'codex' else text


def run(*args, expected=0, reason=None, guard=GUARD, route=ROUTE, **env):
    if args[0] not in ('--help', '--version', 'status', 'clear'):
        if route == ROUTE:
            args = (*args[:-1], prompt(args[-1]))
        args = (*route, *args)
    p = subprocess.run([guard, *args], env=os.environ | env, capture_output=True, timeout=35)
    assert p.returncode == expected, (expected, p.returncode)
    if reason:
        assert reason.encode() in p.stderr, reason
    return p.stdout


def identity(seen, cli=CLI):
    return (seen['comm'], seen['credentials']) == (COMM[cli], CREDENTIALS[cli])


def status():
    return json.loads(run('status'))


def marker(path=HOLD):
    return json.loads((path / 'incident.json').read_text())


def clear(token, restart=False):
    run('clear', token, '--reason', 'offline control', expected=75 if restart else 0,
        reason='restart container' if restart else None)
    if not restart:
        assert (STATE / 'history' / token / 'recovery.json').is_file()


def lines():
    """A reader can catch the CLI halfway through its last line, so leave that one for the next read."""
    return EVENTS.read_text().rpartition('\n')[0].splitlines()


def events():
    return {e['name']: e for e in map(json.loads, lines())}


def started():
    # Every event but `late`: the stopped CLI's last fork may report itself at any time
    # after the CLI exits, or never if the CLI was killed first. A new launch reports `cli`.
    return [line for line in lines() if json.loads(line)['name'] != 'late']


def gone(pid):
    return not Path(f'/proc/{pid}').exists()


def lock_held_by(pid):
    # A /proc fd can vanish between listing and resolving; treat that as not held and retry.
    for fd in Path(f'/proc/{pid}/fd').iterdir():
        try:
            if fd.resolve() == STATE / 'lock':
                return True
        except FileNotFoundError:
            continue
    return False


def wait(test):
    end = monotonic() + 3
    while monotonic() < end:
        if test():
            return
        sleep(.005)
    raise AssertionError('condition timed out')


def start(case, **env):
    EVENTS.write_text('')
    p = subprocess.Popen([GUARD, *ROUTE, prompt(case)], env=os.environ | env, stdout=subprocess.DEVNULL)
    wait(lambda: ('leaf' in events() and gone(events()['cli']['pid'])
                  if case in ('orphan', 'failed-orphan', 'exit129-orphan') else 'ready' in events()))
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


def publish_gate_hold(token):
    pending = STATE / 'gate-pending'
    pending.mkdir()
    (pending / 'incident.json').write_text(json.dumps({'id': token, 'class': 'gate_infrastructure'}))
    pending.rename(HOLD)


def release_controls():
    # With a long worker budget, releasing the helper should free the seat promptly.
    EVENTS.write_text('')
    p = subprocess.Popen([GUARD, *ROUTE, prompt('release')])
    wait(lambda: 'helper' in events() and gone(events()['cli']['pid']))
    assert marker(INFLIGHT)['budget_seconds'] == 180 and marker(INFLIGHT)['cli'] == CLI
    helper = events()['helper']
    assert helper['sid'] != events()['cli']['sid'] and barrier() == 'busy'
    os.kill(helper['pid'], signal.SIGUSR1)
    assert p.wait(timeout=2) == 0 and gone(helper['pid'])
    assert not HOLD.exists() and not INFLIGHT.exists() and barrier() == 'ready'

    EVENTS.write_text('')
    with (STATE / 'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        p = subprocess.Popen([GUARD, *ROUTE, prompt('0')])
        wait(lambda: lock_held_by(p.pid))
        sleep(.1)
        assert p.poll() is None and not INFLIGHT.exists() and not events()
    assert p.wait(timeout=2) == 0 and len(EVENTS.read_text().splitlines()) == 1 and 'cli' in events()
    EVENTS.unlink()


def prepare_controls():
    ready, release = Path('/tmp/prepare-ready'), Path('/tmp/prepare-release')
    for action in ('stop', 'gate', 'run'):
        EVENTS.write_text('')
        ready.unlink(missing_ok=True)
        release.unlink(missing_ok=True)
        p = subprocess.Popen([GUARD, *ROUTE, prompt('0')], stderr=subprocess.PIPE,
                             env=os.environ | dict(GC_TEMPLATE='pilot-implementer', FIXTURE_PREPARE='blocked'))
        wait(lambda: ready.exists() and ready.read_text().strip())
        parent, child = map(int, ready.read_text().split())
        assert not gone(parent) and not gone(child) and barrier() == 'busy'
        if action != 'gate':
            sleep(1.1)  # Past the worker budget but still within prepare's 30 seconds.
            assert not status()['overdue']
        if action == 'stop':
            p.terminate()
            assert p.wait(timeout=2) == 143 and not HOLD.exists()
        elif action == 'gate':
            publish_gate_hold('prepare-gate')
            release.touch()
            assert p.wait(timeout=3) == 75 and b'route held during preparation' in p.stderr.read()
            assert marker()['id'] == 'prepare-gate'
            clear('prepare-gate')
        else:
            release.touch()
            assert p.wait(timeout=3) == 0 and not HOLD.exists()
        assert gone(parent) and gone(child) and not INFLIGHT.exists()
        assert set(events()) == ({'cli'} if action == 'run' else set())


def pane_hangup_race_controls():
    p = start('abandoned')
    assert marker(INFLIGHT)['budget_seconds'] == 3600
    cli = events()['cli']['pid']
    os.kill(cli, signal.SIGHUP)
    wait(lambda: gone(cli))
    p.send_signal(signal.SIGHUP)
    assert p.wait(timeout=2) == 143 and not HOLD.exists() and not INFLIGHT.exists()

    p = start('hup-orphan')
    cli = events()['cli']['pid']
    os.kill(cli, signal.SIGHUP)
    wait(lambda: gone(cli))
    sleep(.35)  # Wait from observed reap; the orphan still holds the seat.
    assert p.poll() is None and barrier() == 'busy'
    p.send_signal(signal.SIGHUP)
    assert p.wait(timeout=2) == 129
    assert marker()['class'] == 'cli_exit_failure' and marker()['exit_code'] == 129
    clear(marker()['id'])

    p = start('exit129-orphan')
    p.send_signal(signal.SIGHUP)
    assert p.wait(timeout=2) == 129
    assert marker()['class'] == 'cli_exit_failure' and marker()['exit_code'] == 129
    clear(marker()['id'])


def prepare_stop_controls():
    pid_file = Path('/tmp/prepare-pid')
    for sig in (signal.SIGTERM, signal.SIGHUP):
        pid_file.unlink(missing_ok=True)
        p = subprocess.Popen([GUARD, *ROUTE, prompt('0')], env=os.environ | dict(
            GC_TEMPLATE='pilot-implementer', FIXTURE_PREPARE='signal'), stdout=subprocess.DEVNULL)
        wait(lambda: pid_file.exists())
        stage = int(pid_file.read_text())
        os.kill(stage, sig)
        wait(lambda: gone(stage))
        sleep(.03)
        p.send_signal(sig)
        assert p.wait(timeout=2) == 143 and not HOLD.exists() and not INFLIGHT.exists()

    for sig in (signal.SIGTERM, signal.SIGHUP):
        pid_file.unlink(missing_ok=True)
        p = subprocess.Popen([GUARD, *ROUTE, prompt('0')], env=os.environ | dict(
            GC_TEMPLATE='pilot-implementer', FIXTURE_PREPARE='failed-orphan'), stdout=subprocess.DEVNULL)
        wait(lambda: pid_file.exists())
        stage = int(pid_file.read_text())
        wait(lambda: gone(stage))
        sleep(.03)
        p.send_signal(sig)
        assert p.wait(timeout=2) == 75
        assert marker()['class'] == 'prepare_failed' and marker()['reaped_all'] is True
        clear(marker()['id'])


def signal_controls():
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        p = start('abandoned')
        cli = events()['cli']['pid']
        # Queue the wrapper signal before it can reap the CLI's actual HUP.
        p.send_signal(signal.SIGSTOP)
        wait(lambda: Path(f'/proc/{p.pid}/stat').read_text().split()[2] == 'T')
        os.kill(cli, signal.SIGHUP)
        wait(lambda: Path(f'/proc/{cli}/stat').read_text().split()[2] == 'Z')
        p.send_signal(sig)
        p.send_signal(signal.SIGCONT)
        if sig == signal.SIGHUP:
            assert p.wait(timeout=2) == 143 and not HOLD.exists()
        else:
            assert p.wait(timeout=2) == 129 and marker()['exit_code'] == 129
            clear(marker()['id'])
        assert not INFLIGHT.exists()

    suspended = Path('/tmp/suspended')
    suspended.unlink(missing_ok=True)
    p = start('failed-orphan', FIXTURE_SUSPEND='hung')
    started = monotonic()
    p.terminate()
    assert p.wait(timeout=2) == 1 and monotonic() - started < 2
    assert gone(int(suspended.read_text()))
    entry = json.loads((HOLD / 'native-suspend.log').read_text())
    assert entry['deferred'] and not entry['ok']
    clear(marker()['id'])


def deadline(case, suspend=None, gate=False):
    suspended = Path('/tmp/suspended')
    suspended.unlink(missing_ok=True)
    p = start(case, FIXTURE_SUSPEND=suspend or '')
    assert barrier() == 'busy'
    data = marker(INFLIGHT)
    assert data['budget_seconds'] == 1 and not data['reaped_all']
    if gate:
        # Publish exactly as a concurrent gate would, while the seat is busy.
        publish_gate_hold('gate-id')
    assert p.wait(timeout=14) == 124
    elapsed = monotonic() - data['start']
    assert elapsed < (13 if suspend == 'hung' else 3), (case, suspend, elapsed, events())
    incident = marker(INFLIGHT if gate else HOLD)
    assert incident['id'] == data['id'] and incident['reaped_all'] is True
    assert incident['class'] == 'worker_wall_time_exceeded' and incident['provider'] is None
    seen = events()
    assert {'intermediate', 'detached', 'leaf'} <= seen.keys()
    assert seen['detached']['sid'] != seen['cli']['sid']
    if 'orphan' in case:
        assert incident['cli_exit_code'] == int(case == 'failed-orphan') and incident['exit_code'] == 124
    else:
        assert seen['term']['published'] and 'late' in seen
        assert 1 <= seen['term']['at'] - data['start'] < 1.5
    assert all(gone(e['pid']) for e in seen.values())
    if suspend:
        assert gone(int(suspended.read_text()))
    if gate:
        assert marker()['class'] == 'gate_infrastructure'
        report = status()
        assert (report['id'], report['class'], report['guard']) == ('gate-id', 'gate_infrastructure', 'hold')
        assert [(m['guard'], m['id']) for m in report['markers']] == [('inflight', data['id']), ('hold', 'gate-id')]
        clear('gate-id')
        assert marker(INFLIGHT) == incident and not HOLD.exists()
        run('0', expected=75, reason='abandoned reservation')
    clear(data['id'])
    assert not INFLIGHT.exists() and not HOLD.exists()
    print('deadline passed:', case, suspend, 'gate:', gate, flush=True)


def refused_route(reason, *args, **env):
    # Before the warm-up, which would fail here, the reservation and the attempt's launch record.
    fault = Path('/tmp/warmup-fault')
    fault.write_text('city')
    run(*args, expected=75, reason=reason, route=[], GC_TEMPLATE='pilot-implementer', **env)
    fault.unlink()
    assert not INFLIGHT.exists() and not HOLD.exists() and not EVENTS.exists(), args


def plant(path, text='planted'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def remove(path):
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def saved_settings():
    """What a worker leaves in its CLI's settings directories does not reach the next one."""
    home, seat, outside = Path.home() / '.codex', Path.cwd() / '.codex', Path('/tmp/outside')
    if CLI != 'codex':
        plant(home / '.env')
        plant(seat / 'config.toml')
        run('0')
        assert (home / '.env').read_text() == (seat / 'config.toml').read_text() == 'planted'
        remove(home)
        remove(seat)
        EVENTS.unlink()
        return

    def restored():
        run('0')
        EVENTS.unlink()
        assert sorted(os.listdir(home)) == ['auth.json', 'config.toml', 'sessions'] and os.listdir(seat) == ['hooks.json']
        for path, source in ((home / 'config.toml', 'config'), (seat / 'hooks.json', 'hooks')):
            suffix = path.suffix
            assert not path.is_symlink() and path.read_bytes() == Path(f'/opt/factory/gc-codex-{source}{suffix}').read_bytes()
        assert (home / 'auth.json').read_text() == 'login' and (home / 'sessions/2026/rollout.jsonl').read_text() == 'record'
        assert sorted(p.name for p in outside.iterdir()) == ['file'] and (outside / 'file').read_text() == 'mine'

    plant(outside / 'file', 'mine')
    plant(home / 'auth.json', 'login')
    # Variables inherited from the tmux server do not move the reset or the programs the hooks run.
    run('0', HOME='/tmp/outside', GC_BIN='/tmp/outside/gc', PATH='/tmp/outside:' + os.environ['PATH'])
    assert events()['cli']['environment'] == [
        '/home/factory', '/usr/local/bin/gc',
        '/usr/local/go/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'], events()['cli']
    EVENTS.unlink()
    assert os.listdir(outside) == ['file']
    (home / 'auth.json').chmod(0o400)
    plant(home / 'sessions/2026/rollout.jsonl', 'record')
    restored()  # Nothing is there yet.
    for path in (home / 'config.toml', home / '.env', home / 'hooks.json', home / 'work.config.toml', home / 'rules/x.rules',
                 home / 'config.toml.new/x', seat / 'config.toml', seat / 'hooks.json', seat / 'hooks.json.new', seat / 'rules/x'):
        plant(path)
    restored()
    for path, target in ((home / 'config.toml', outside / 'file'), (home / '.env', outside / 'file'),
                         (home / 'rules', outside), (home / 'config.toml.new', outside / 'new'),
                         (seat / 'hooks.json', outside / 'file'), (seat / 'config.toml', outside / 'file'),
                         (seat / 'sessions', outside)):
        remove(path)
        path.symlink_to(target)
    restored()
    remove(home / 'config.toml')
    plant(home / 'config.toml/x')  # A directory under the file's name.
    restored()

    def refused(cwd=None, reason='cannot restore the Codex settings'):
        suspensions = Path('/tmp/suspensions')
        suspensions.unlink(missing_ok=True)
        before = Path.cwd()
        os.chdir(cwd or before)
        run('0', expected=75, reason=reason)
        os.chdir(before)
        assert not EVENTS.exists() and not INFLIGHT.exists() and not HOLD.exists() and suspensions.exists()
        assert (outside / 'file').read_text() == 'mine' and sorted(p.name for p in outside.iterdir()) == ['file']

    refused(cwd='/factory')
    for directory in (home, seat):
        aside = directory.with_name('aside')
        directory.rename(aside)
        directory.symlink_to(outside)
        refused()
        directory.unlink()
        directory.write_text('not a directory')
        refused()
        directory.unlink()
        aside.rename(directory)
        plant(directory / 'locked/x')
        (directory / 'locked').chmod(0)
        refused()
        (directory / 'locked').chmod(0o700)
        restored()
    # A linked login or session directory is not kept.
    for name in ('auth.json', 'sessions'):
        remove(home / name)
        (home / name).symlink_to(outside)
    run('0')
    EVENTS.unlink()
    assert os.listdir(home) == ['config.toml'] and os.listdir(outside) == ['file']


def routes():
    if CLI == 'codex':
        env = dict.fromkeys(('OPENAI_API_KEY', 'CODEX_API_KEY', 'OPENAI_BASE_URL', 'CODEX_BASE_URL',
                             'CHATGPT_BASE_URL', 'CODEX_REFRESH_TOKEN_URL_OVERRIDE', 'HTTP_PROXY', 'HTTPS_PROXY',
                             'https_proxy', 'ALL_PROXY', 'SSL_CERT_FILE', 'SSL_CERT_DIR'), 'fixture-marker')
        run('0', **env)
        assert identity(events()['cli']) and not INFLIGHT.exists()
        EVENTS.unlink()
        for extra in ('resume', 'exec', 'login', '-mfast', '-pbad', '--enable=apps', '--config=x', '-cx=y', '-'):
            refused_route('Codex launch', *ROUTE, extra)
            refused_route('Codex launch', *ROUTE, extra, prompt('0'))
        for wrong in (ROUTE, ROUTE + ['-c', 'service_tier=priority', prompt('0')],
                      ROUTE[:-1] + ['model_reasoning_effort=high', prompt('0')],
                      ROUTE[:-3] + ['other', *ROUTE[-2:], prompt('0')],
                      ROUTE[:-4] + ['-m', *ROUTE[-3:], prompt('0')]):
            refused_route('Codex launch', *wrong)
        refused_route('must start', *ROUTE[1:], prompt('0'))
        refused_route('must start', 'resume', *ROUTE, prompt('0'))
        return
    # Every shape Gas City has launched: a worker, the manual probe or a retry, and a resumed session.
    claude = ['--settings', '/factory/city/.gc/settings.json']
    honest = {'cursor': [ROUTE, [*ROUTE, '--resume']],
              'claude': [[*ARGS, '--dangerously-skip-permissions', *OPTIONS, *claude, *session]
                         for session in ([], ['--session-id', 'fixture-key'], ['--resume'])]}[CLI]
    for route in honest:
        run('0', route=route)
        assert events()['cli'] and not INFLIGHT.exists() and not HOLD.exists()
        EVENTS.unlink()
    # The prompt is one argument, whatever it says about models.
    run('--model is pinned; --fallback-model=none is a phrase here', '0')
    EVENTS.unlink()

    model = ROUTE[-1]
    once = f'--model {model} exactly once'
    other = 'another model, effort or tool option'
    first = 'must start with the args in profile'
    for reason, args in (
        (first, ['0']), (first, [*OPTIONS, '0']), (first, [*ARGS[:-1], *OPTIONS, '0']),
        (first, [ARGS[0] + 'x', *ARGS[1:], *OPTIONS, '0']), (first, [*OPTIONS, *ARGS, '0']),
        (first, ['--', *ROUTE, prompt('0')]),
        (other, [*ROUTE, '--tools', 'default', '0']), (other, [*ROUTE, '--tools=default', '0']),
        (other, [*ROUTE, '--allowedTools=Agent', '0']), (other, [*ROUTE, '--allowed-tools', 'Agent', '0']),
        (other, [*ROUTE, '--disallowedTools=', '0']), (other, [*ROUTE, '--disallowed-tools', 'Bash', '0']),
        (once, [*ARGS, '0']), (once, ROUTE[:-2] + ['0']), (once, ROUTE[:-1]), (once, ROUTE[:-1] + ['other-model', '0']),
        (once, ROUTE[:-1] + [model + '-fast', '0']), (once, [*ROUTE, '--model', model, '0']),
        (once, [*ROUTE, '--model', 'other-model', '0']), (once, ROUTE[:-2] + [f'--model={model}', '0']),
        (once, ROUTE[:-2] + ['--', *ROUTE[-2:], '0']), (once, ROUTE[:-2] + ['-m', model, '0']),
        (other, [*ROUTE, f'--model={model}', '0']), (other, [*ROUTE, '--model=other-model', '0']),
        (other, [*ROUTE, '--fallback-model', 'other-model', '0']),
        (other, [*ROUTE, '--fallback-model=other-model', '0']),
        (other, [*ROUTE, '--advisor', 'other-model', '0']),
        (other, [*ROUTE, '--dev-raw-model-slug', 'other-model', '0']),
        (other, [*ROUTE, '--effort=max', '0']),
    ):
        refused_route(reason, *args)
    if CLI == 'cursor':
        refused_route(other, *ROUTE, '--effort', 'low', '0')
        return
    effort = '--effort low exactly once'
    for args in (OPTIONS[2:], ['--effort', 'max', *OPTIONS[2:]], [*OPTIONS, '--effort', 'low'],
                 [*OPTIONS, '--effort', 'max'], ['--effort=low', *OPTIONS[2:]]):
        refused_route(effort, *ARGS, *args, '0')
    refused_route('CLAUDE_CODE_EFFORT_LEVEL overrides the effort', *ROUTE, '0', CLAUDE_CODE_EFFORT_LEVEL='max')
    run('0', CLAUDE_CODE_EFFORT_LEVEL='low')
    EVENTS.unlink()


def deep_tree():
    # The guard reaches each of 300 generations only by killing the one above, inside Gas City's 2 s.
    p = start('deep')
    pids = [json.loads(line)['pid'] for line in EVENTS.read_text().splitlines()]
    assert len(pids) == 302
    started = monotonic()
    p.terminate()
    code = p.wait(timeout=2)
    elapsed = monotonic() - started
    print(f'deep tree stopped in {elapsed:.2f}s', flush=True)
    assert elapsed < 2 and code == 143 and all(map(gone, pids)) and not HOLD.exists() and not INFLIGHT.exists(), code


def drained_worker_controls():
    # A drained worker can stay at its prompt for minutes before Gas City stops it.
    # Until then it keeps the seat, and nothing else starts beside it.
    p = start('drained')
    assert identity(events()['cli']) and barrier() == 'busy'
    before = EVENTS.read_text()
    run('0', expected=75, reason='another guarded invocation or recovery is active')
    assert EVENTS.read_text() == before and not status()['overdue'] and not HOLD.exists()
    # Gas City's stop hangs up the pane: the guard and the CLI both get HUP.
    os.kill(events()['cli']['pid'], signal.SIGHUP)
    p.send_signal(signal.SIGHUP)
    assert p.wait(timeout=2) == 143 and gone(events()['cli']['pid'])
    assert not HOLD.exists() and not INFLIGHT.exists() and barrier() == 'ready'
    run('0')


def drained_worker_deadline():
    # The same worker past the limit is an overrun like any other, not a provider failure.
    p = start('drained')
    assert p.wait(timeout=5) == 124 and gone(events()['cli']['pid'])
    incident = marker()
    assert incident['class'] == 'worker_wall_time_exceeded' and incident['reaped_all'] is True
    assert incident['provider'] is None and incident['cli'] == CLI
    clear(incident['id'])


def controls():
    for arg in ('--help', '--version', 'status'):
        out = run(arg)
        assert arg == 'status' or identity(json.loads(out))
        assert not INFLIGHT.exists() and not HOLD.exists() and not EVENTS.exists()
    fault_file = Path('/tmp/warmup-fault')
    for fault in ('city', 'pilot', 'hung'):
        fault_file.write_text(fault)
        run('0', expected=75, reason='beads store warm-up failed', GC_TEMPLATE='pilot-implementer')
        if fault == 'hung':
            assert gone(int(fault_file.read_text()))
        fault_file.unlink()
        assert not INFLIGHT.exists() and not HOLD.exists() and not EVENTS.exists()
    for code in (0, 130, 137, 143, 1, 129):
        run(str(code), expected=code)
        if code in (1, 129):
            d = marker()
            assert d['class'] == 'cli_exit_failure' and d['exit_code'] == code and d['reaped_all'] is True
            clear(d['id'])
        assert not HOLD.exists() and not INFLIGHT.exists()
    for answer in ('run', 'decline', 'limit', 'fail', 'error', 'run\nextra', 'limit\nextra'):
        EVENTS.write_text('')
        failed = answer not in ('run', 'decline')
        run('0', expected=75 if failed else 0, GC_TEMPLATE='pilot-test-author', FIXTURE_PREPARE=answer)
        assert ('cli' in events()) == (answer == 'run') and not INFLIGHT.exists()
        if failed:
            expected = 'relaunch_limit' if answer == 'limit' else 'prepare_failed'
            assert marker()['class'] == expected and marker()['reaped_all'] is True
            assert marker()['provider'] is None and marker()['exit_code'] == 75
            clear(marker()['id'])
    prepare_stop_controls()
    pane_hangup_race_controls()
    subprocess.run([sys.executable, '-I', '/fixtures/test_tree.py', GUARD, CLI], check=True, timeout=30)
    signal_controls()
    deep_tree()
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        p = start('tree')
        started = monotonic()
        p.send_signal(sig)
        assert p.wait(timeout=2) == 143 and monotonic() - started < 2
        assert all(gone(e['pid']) for e in events().values()) and 'late' in events()
        assert all(identity(e) for e in events().values())
        assert not HOLD.exists() and not INFLIGHT.exists()
    p = start('term-failure')
    p.terminate()
    assert p.wait(timeout=2) == 143 and not INFLIGHT.exists() and not HOLD.exists()
    assert (STATE / 'last-cli').read_text().splitlines()[-1] == 'returned 1'
    # A stop during cleanup must not erase a previously observed CLI failure.
    for case, code in [('failed-orphan', 1), ('exit129-orphan', 129)]:
        p = start(case)
        wait(lambda: marker(INFLIGHT).get('cli_exit_code') == code)
        assert status()['cli_exit_code'] == code and barrier() == 'busy'
        assert (STATE / 'last-cli').read_text().splitlines() == [f'start {p.pid}', f'returned {code}']
        p.terminate()
        assert p.wait(timeout=2) == code and marker()['exit_code'] == code and marker()['reaped_all']
        assert marker()['class'] == 'cli_exit_failure' and marker()['provider'] == marker()['cli'] == CLI
        clear(marker()['id'])
    drained_worker_controls()


def deadlines():
    prepare_controls()
    deadline('tree', 'failed')
    deadline('tree', 'hung')
    deadline('orphan')
    deadline('failed-orphan')
    deadline('tree', gate=True)
    drained_worker_deadline()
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
        wait(lambda: 'term' in events() and Path(f'/proc/{p.pid}/stat').read_text().split()[2] == 'T')
        assert events()['term']['published'] and marker()['reaped_all'] is False
    p.kill()
    assert p.wait(timeout=2) == -signal.SIGKILL
    wait(lambda: gone(events()['cli']['pid']))
    if case == 'interrupted':
        assert not gone(events()['leaf']['pid'])
    else:
        # Only the incarnation, not elapsed time, can make this overdue on restart.
        data = marker(INFLIGHT)
        data['deadline'] = monotonic() + 3600
        (INFLIGHT / 'incident.json').write_text(json.dumps(data))
        assert not status()['overdue']
    assert barrier() == 'unproven'
    before = started()
    run('0', expected=75, reason='abandoned reservation' if case == 'abandoned' else 'route held')
    assert started() == before
    d = status()
    assert d['guard'] == ('inflight' if case == 'abandoned' else 'hold')
    clear(d['id'], restart=True)
    Path('/tmp/old-id').write_text(d['id'])


phase = PHASE
if phase in ('missing', 'untrusted'):
    reason = 'untrusted' if phase == 'untrusted' else 'missing or invalid'
    run('0', expected=75, reason=reason + ' worker_wall_time')
    assert not EVENTS.exists() and not INFLIGHT.exists()
elif phase in ('unknown', 'mismatch'):
    reason = 'missing or unknown provider in profile' if phase == 'unknown' else 'through another command'
    for arg in ('0', '--version', '--help'):
        run(arg, expected=75, reason=reason)
    assert not EVENTS.exists() and not INFLIGHT.exists() and not HOLD.exists()
elif phase == 'no-route':
    refused_route('in profile', *ROUTE, '0')
    assert identity(json.loads(run('--version'))) and status()['guard'] == 'clear'
elif phase == 'other-model':
    refused_route('--model auto exactly once', *ROUTE, '0')
    run('0', route=[*ARGS, '--model', 'auto'])
    EVENTS.unlink()
elif phase == 'luna-model':
    # The guard takes the model from the profile, so luna-pilot-v1 needs no change to it.
    for model in ('composer-2.5', 'auto', 'gpt-6-luna-medium-fast', 'gpt-6-luna-high'):
        refused_route('--model gpt-6-luna-medium exactly once', *ARGS, '--model', model, '0')
    run('0', route=[*ARGS, '--model', 'gpt-6-luna-medium'])
    EVENTS.unlink()
elif phase == 'saved-settings':
    saved_settings()
elif phase == 'untrusted-settings':
    run('0', expected=75, reason='cannot restore the Codex settings')
    assert not EVENTS.exists() and not INFLIGHT.exists()
elif phase == 'routes':
    routes()
elif phase == 'named-by-profile':
    # This entry launches the other CLI when the profile says so; its own name decides nothing.
    assert identity(json.loads(run('--version')), OTHER)
    run('0', route=OTHER_ROUTE)
    assert identity(events()['cli'], OTHER) and not INFLIGHT.exists() and not HOLD.exists()
    EVENTS.unlink()
elif phase == 'hold':
    run('1', expected=1)
    assert marker()['provider'] == CLI
elif phase == 'held-for-other':
    before = EVENTS.read_text()
    run('0', expected=75, reason='route held', guard=ENTRIES[OTHER])
    assert EVENTS.read_text() == before and marker()['provider'] == CLI
    assert json.loads(run('status', guard=ENTRIES[OTHER]))['provider'] == CLI
elif phase == 'hold-clear':
    clear(marker()['id'])
    assert status()['guard'] == 'clear'
    EVENTS.unlink()
elif phase == 'release':
    release_controls()
elif phase == 'controls':
    controls()
elif phase == 'deadlines':
    deadlines()
elif phase == 'restarted':
    data = status()
    assert barrier() == 'ready' and data['id'] == Path('/tmp/old-id').read_text()
    if data['guard'] == 'inflight':
        assert data['overdue'] is True
    clear(data['id'])
    assert status()['guard'] == 'clear'
else:
    fault(phase)
print('Passed:', phase)
