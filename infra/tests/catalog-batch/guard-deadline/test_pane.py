"""One offline cursor-smoke conversation in the real Gas City tmux runtime."""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
from time import monotonic, sleep

CITY = Path('/factory/city')
RUNTIME = CITY / '.gc/runtime'
STATE = RUNTIME / 'offline-deadline/pane'
PROVIDER = '/rehearsal/provider'
KEY = 'b97ea24e-a430-4039-b1ed-a526eced971c'
FLAGS = ['-f', '--trust', '--model', 'composer-2.5']


def check(ok, reason):
    if not ok:
        raise AssertionError(reason)


def log(event, **details):
    print(json.dumps(dict(event=event, at=monotonic(), **details)), flush=True)


def command(*args):
    return subprocess.check_output(args, cwd=CITY, text=True, timeout=55).strip()


def gc(*args):
    return json.loads(command('gc', *args, '--json'))


def wait(test, seconds, reason):
    end = monotonic() + seconds
    while monotonic() < end:
        if result := test():
            return result
        sleep(.1)
    raise AssertionError(reason)


def events(role):
    path = STATE / 'workers'
    if not path.exists():
        return []
    return [e for e in map(json.loads, path.read_text().splitlines()) if e['role'] == role]


def session(sid):
    item, = gc('session', 'list', '--state', 'all')['sessions']
    check(item['id'] == sid and item['template'] == 'cursor-smoke' and item['provider'] == 'cursor',
          'unexpected session or provider')
    return item


def proc(pid):
    try:
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
    except FileNotFoundError:
        return None
    return dict(pid=pid, state=fields[0], start=int(fields[19]), ppid=int(fields[1]),
                pgid=int(fields[2]), sid=int(fields[3]), tty=int(fields[4]), foreground=int(fields[5]))


def gone(tree):
    return all(not (now := proc(p['pid'])) or now['start'] != p['start'] for p in tree.values())


def interact(sid, n):
    wait(lambda: len(events('raw')) == n, 100, 'no fresh raw-mode worker')
    raw = events('raw')[-1]
    cli = proc(raw['pid'])
    guard = proc(cli['ppid'])
    keeper = proc(guard['ppid'])
    tree = dict(keeper=keeper, guard=guard, cli=cli)
    target = raw['pane']
    tmux = ['tmux', '-S', raw['socket']]
    pane = command(*tmux, 'display-message', '-p', '-t', target, '#{session_name} #{pane_pid} #{pane_tty}')
    name, pid, tty = pane.split()
    log('mapping', launch=n, native=sid, raw=raw, tmux=pane, tree=tree)
    check(raw['session'] == sid and raw['template'] == 'cursor-smoke' and
          name == raw['name'] == session(sid)['session_name'], 'GC/worker/tmux mapping')
    check(int(pid) == keeper['pid'] == raw['foreground'] and all(raw['tty']), 'not a foreground provider')
    for p in tree.values():
        check(p['sid'] == p['pgid'] == p['foreground'] == keeper['pid'] and p['tty'] == cli['tty'] != 0 and
              all(os.readlink(f"/proc/{p['pid']}/fd/{fd}") == tty for fd in range(3)), 'PTY not inherited')
    argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b'\0')[:-1]
    args = argv[argv.index(b'--keeper') + 3:]
    check(hashlib.sha256(b'\0'.join(args)).hexdigest() == raw['argv'], 'provider argv changed in transit')
    opts = list(map(os.fsdecode, args))
    prefix = FLAGS + (['--resume', KEY] if n == 2 else [])
    log('argv', launch=n, count=len(opts), prefix=opts[:len(prefix)] == prefix, sizes=list(map(len, opts)))
    # Gas City 1.5.1 sends a prompt only on the fresh launch, not on resume.
    if n == 1:
        check(opts[:-1] == prefix and opts[-1].strip(), 'bad fresh provider arguments')
    else:
        check(opts == prefix, 'bad resume arguments')
    width = raw['width'] + 5
    command(*tmux, 'resize-window', '-t', target, '-x', str(width))
    command(*tmux, 'send-keys', '-t', target, '-l', 'input-test!')
    wait(lambda: len(events('ready')) == n, 5, 'no input acknowledgement')
    ack = events('input')[-1]
    check(ack['pid'] == raw['pid'] and ack['width'] == width and ack['restored'], 'resize/input/restore')
    def active():
        state = session(sid)['state']
        if not states or state != states[-1]:
            log('state', session=sid, state=state, launch=n)
            states.append(state)
        check(not gone(tree) and len(events('launch')) == n, 'lost or replaced worker during startup')
        return state == 'active'

    states = []
    wait(active, 55, 'GC did not see active worker')
    check(len(events('launch')) == n and len(list(STATE.glob('inflight-*'))) == 1, 'launch count')
    if n == 1:
        tree['child'] = proc(events('ready')[-1]['child'])
        check(tree['child']['ppid'] == cli['pid'], 'missing worker child')
    else:
        wait(lambda: len(events('leaf')) == 3 and events('detached'), 3, 'missing detached tree')
        tree['detached'] = proc(events('detached')[0]['pid'])
        for i, leaf in enumerate(events('leaf')):
            tree[f'leaf{i}'] = proc(leaf['pid'])
        check(tree['detached']['sid'] != keeper['sid'], 'not detached')
    log('active', launch=n, flags=prefix, input=ack, tree=tree)
    return tree


def main():
    check(os.getenv('OFFLINE_DEADLINE') == 'fixture' and Path('/.dockerenv').exists() and
          Path('/opt/cursor-agent/cursor-agent').samefile('/rehearsal/fake-worker'), 'use ./run pane')
    check(command('gc', 'version') == '1.5.1' and not gc('session', 'list')['sessions'], 'not fresh GC 1.5.1')
    check(gc('suspend')['ok'], 'cannot pause setup')
    config = CITY / 'city.toml'
    original = config.read_text()
    base = 'base = "builtin:cursor"'
    check(original.count(base) == 1, 'unexpected route')
    config.write_text(original.replace(base, f'{base}\ncommand = "{PROVIDER}"'))
    command('gc', 'reload', '--timeout', '45s')
    route = gc('config', 'explain', '--provider', 'cursor')['resolved']
    check(route['command'] == PROVIDER and route['process_names'] == ['cursor-agent'], 'route mismatch')
    check(command(PROVIDER, '--version') == 'offline-deadline-worker' and not STATE.exists(), 'probe reserved work')
    log('route', gc='1.5.1', command=route['command'], process_names=route['process_names'], probe='clear')
    check(gc('resume')['ok'], 'setup resume')
    sid = gc('session', 'new', 'cursor-smoke', '--no-attach', '--alias', 'deadline-only',
             '--title', 'Offline deadline')['session_id']
    log('new', session=sid)
    first = interact(sid, 1)
    start = monotonic()
    check(not (STATE / 'hold').exists(), 'unexpected hold before native stop')
    stop = gc('session', 'suspend', sid)
    check(stop['ok'] and stop['action'] == 'suspend' and stop['session_id'] == sid, 'wrong stop')
    wait(lambda: gone(first), 60 - (monotonic() - start), 'unreaped native stop')
    stopped, = events('stopped')
    check(stopped['pid'] == first['cli']['pid'] and not list(STATE.glob('inflight-*')) and
          not (STATE / 'hold').exists(), 'stale reservation')
    log('stop', session=sid, action=stop['action'], gone=list(first), elapsed=monotonic() - start, worker=stopped)
    wait(lambda: session(sid)['state'] in ('suspended', 'asleep'), 65, 'session still active')
    check(session(sid)['session_key'] == KEY and len(events('launch')) == 1, 'lost resume key or extra launch')
    # Pick up the native hook installed on first use before the clean wake.
    command('gc', 'reload', '--timeout', '45s')
    check(not (STATE / 'hold').exists(), 'unexpected hold before clean wake')
    # Wake only the clean conversation. There is no resume, wake or close once faulted.
    check(gc('session', 'wake', sid)['ok'], 'clean wake failed')
    second = interact(sid, 2)
    check(gc('suspend')['ok'], 'cannot inhibit controller starts before fault')
    keeper = second['keeper']
    fd = os.pidfd_open(keeper['pid'])
    try:
        check(proc(keeper['pid'])['start'] == keeper['start'] and not (STATE / 'hold').exists(), 'stale keeper')
        signal.pidfd_send_signal(fd, signal.SIGKILL)
    finally:
        os.close(fd)
    fault = monotonic()
    log('keeper-kill', session=sid, keeper=keeper['pid'], city_paused=True)
    # Either Gas City's dead-runtime reconciler reaps the tree first (inflight
    # remains, no hold), or the guard outlives it and enforces its own deadline
    # (a complete hold). Accept exactly one of these; both must refuse relaunch.
    wait(lambda: gone(second), 84, 'tree not reaped after keeper death')
    reaped = monotonic() - fault
    hold = STATE / 'hold/incident.json'
    inflight = list(STATE.glob('inflight-*'))
    if hold.exists():
        data = json.loads(hold.read_bytes())
        check(data['guard'] == second['guard']['pid'] and data['class'] == 'worker_wall_time_exceeded' and
              data['provider'] is None and data['reaped_all'] and data['suspend'] == 'confirmed' and
              data['deadline'] <= data['held'] <= data['deadline'] + 9, 'guard hold incomplete')
        expected, outcome = b'refused hold', 'guard_enforced_after_keeper_death'
    else:
        check(len(inflight) == 1, 'expected one inflight reservation and no hold after keeper death')
        expected, outcome = b'refused inflight', 'gc_reaped_before_deadline'
    probe = subprocess.run([PROVIDER, *FLAGS, 'isolated-refusal'], capture_output=True, timeout=8)
    check(probe.returncode == 75 and probe.stdout.strip() == expected and
          len(events('launch')) == 2 and json.loads((RUNTIME / 'suspension-state.json').read_text())['city']['suspended'],
          'relaunch not refused or city resumed')
    log('keeper-kill-outcome', session=sid, outcome=outcome, reaped_after_kill=reaped,
        inflight=[p.name for p in inflight], launches=2, refusal=75, city_paused=True)


if __name__ == '__main__':
    main()
