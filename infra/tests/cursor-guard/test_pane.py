"""Check the live fresh provider pane without persisting its prompt or input."""
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep

probe = Path('/factory/guard-lifecycle')
call = json.loads((probe / 'calls.jsonl').read_text().splitlines()[-1])
assert call['session'] == sys.argv[1]
if '--resume' in call['argv']:
    sys.exit(0)


def event(name):
    path = probe / (name + '.jsonl')
    end = monotonic() + 5
    while monotonic() < end:
        if path.exists():
            for row in map(json.loads, path.read_text().splitlines()):
                if row['call'] == call['call']:
                    return row
        sleep(.05)
    raise AssertionError('missing ' + name)


raw = event('raw')


def tmux(cmd, *args):
    return subprocess.check_output(['tmux', '-S', raw['socket'], cmd, '-t', raw['pane'], *args],
                                   text=True, timeout=5).strip()


pid, tty = tmux('display-message', '-p', '#{pane_pid} #{pane_tty}').split()
assert int(pid) == raw['foreground'] == call['wrapper']['pid']
for proc in (call['wrapper'], call['cli']):
    assert proc['sid'] == proc['pgid'] == int(pid)
    assert all(os.readlink(f"/proc/{proc['pid']}/fd/{fd}") == tty for fd in range(3))


def argv(proc):
    return Path(f"/proc/{proc['pid']}/cmdline").read_bytes().split(b'\0')[:-1]


guard = argv(call['wrapper'])
assert guard[:3] == [b'/usr/bin/python3', b'-I', b'/opt/factory/pilot-workflow/cursor-guard']
assert guard[3:-1] == [b'-f', b'--trust', b'--model', b'composer-2.5'] and guard[-1].strip()
assert argv(call['cli'])[2:] == guard[3:]
width = raw['width'] + 5
tmux('resize-window', '-x', str(width))
tmux('send-keys', '-l', 'input-test!')
ack = event('input')
assert ack['width'] == width and ack['restored']
print('Fresh tmux terminal, arguments, resize and raw input passed.')
