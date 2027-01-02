"""Read-only diagnostics from an interrupted batch. Never copy a terminal or a worker transcript."""
from datetime import datetime
import json
import re
import subprocess
import time

from infra.operator import factory_limits as limits


# Run inside the city. Session files are diagnostic only: there is no verified incident-to-session binding.
SESSION_TAIL = '''
import json, os, pathlib, stat
root = pathlib.Path.home() / '.claude/projects'
for path in root.glob('*/*.jsonl'):
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode):
                continue
            f.seek(max(0, info.st_size - 262144))
            for line in reversed(f.read().splitlines()):
                event = json.loads(line)
                if event.get('type') == 'assistant':
                    row = {k: event.get(k) for k in ('type', 'error', 'timestamp', 'sessionId')}
                    row['model'] = event.get('message', {}).get('model')
                    print(json.dumps(row))
                    break
    except (OSError, ValueError, AttributeError, RecursionError):
        continue
'''


def worker_log(command, city, directory, haiku, sessions=None):
    inside = ('docker', 'exec', city)
    log = directory / 'worker.log'
    try:
        result = command(*inside, 'cat', '/factory/city/.gc/runtime/cursor-guard/last-cli', timeout=10, check=False)
        lines = [line for line in result.stdout.splitlines() if re.fullmatch(rb'(start|returned) -?\d{1,10}', line)]
        if lines:
            log.write_bytes(b'\n'.join(lines) + b'\n')
        if sessions:
            with log.open('a') as f:
                for row in sessions(command, city)[1]:
                    print(json.dumps(row), file=f)
        if haiku:
            result = command(*inside, 'python3', '-I', '-c', SESSION_TAIL, timeout=10, check=False)
            for line in result.stdout.splitlines():
                row = json.loads(line)
                if (isinstance(row, dict) and row.get('type') == 'assistant'
                        and re.fullmatch(r'[0-9a-f-]{36}', str(row.get('sessionId')))
                        and re.fullmatch(r'[0-9TZ:.+-]{20,35}', str(row.get('timestamp')))):
                    safe = {key: row[key] for key in ('type', 'sessionId', 'timestamp')}
                    if row.get('error') == 'rate_limit':
                        safe['error'] = 'rate_limit'
                    if row.get('model') in (limits.runner.HAIKU_MODEL, '<synthetic>'):
                        safe['model'] = row['model']
                    with log.open('a') as f:
                        print(json.dumps(safe), file=f)
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError, limits.NoResult):
        pass  # The worker may already be gone.


def report_lines(raw):
    # The batch reporter includes free text (trial reasons and check details). Keep just structured fields.
    pattern = re.compile(r'(?:[A-Za-z0-9_-]+ (?:green|red)(?: attempt [0-9]+: (?:no verdict|pass|quality|infra|fail)|: not launched)'
                         r'|Accepted [0-9]+ of [0-9]+ stages|Run run-[a-zA-Z0-9]+: [0-9]+ beads, plan [0-9a-f]{64}'
                         r'|Base [a-f0-9]{40}, profile (?:auto|haiku|codex)-pilot-v1, config [0-9a-f]{64})')
    return [match[0] for line in raw.decode(errors='replace').splitlines()
            if not line.startswith('sk-') and (match := pattern.match(line))]


GUARD_WORDS = {
    'guard': ('clear', 'hold', 'inflight'), 'phase': ('prepare', 'worker'),
    'cli': ('cursor', 'claude', 'codex'), 'provider': ('cursor', 'claude', 'codex'),
    'class': ('reservation', 'cli_exit_failure', 'worker_wall_time_exceeded', 'worker_stop_incomplete',
              'prepare_failed', 'relaunch_limit'),
}
INCIDENT = re.compile(r'[a-fA-F0-9-]{1,128}')
TIMESTAMP = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z')


def guard_summary(status):
    def fields(marker):
        saved = {k: marker[k] for k, choices in GUARD_WORDS.items() if marker.get(k) in choices}
        for key, pattern in (('id', INCIDENT), ('at', TIMESTAMP)):
            if isinstance(marker.get(key), str) and pattern.fullmatch(marker[key]):
                saved[key] = marker[key]
        for key in ('overdue', 'reaped_all', 'cli_exit_code', 'exit_code'):
            if type(marker.get(key)) in (bool, int):
                saved[key] = marker[key]
        return saved

    markers = status.get('markers')
    return dict(fields(status), markers=[fields(m) for m in markers if isinstance(m, dict)]
                if isinstance(markers, list) else [])


def held_limit(status, provider, launched):
    markers = status.get('markers')
    if not isinstance(markers, list) or len(markers) != 1 or not isinstance(markers[0], dict):
        return None
    hold = markers[0]
    if (hold.get('guard') != 'hold' or hold.get('phase') != 'worker' or hold.get('reaped_all') is not True
            or not isinstance(hold.get('id'), str) or not INCIDENT.fullmatch(hold['id'])
            or any(status.get(k) != hold.get(k) for k in (*GUARD_WORDS, 'id', 'at', 'reaped_all',
                                                         'exit_code', 'cli_exit_code', 'rate_limit_event'))
            or hold.get('cli') != provider or not isinstance(hold.get('at'), str) or not TIMESTAMP.fullmatch(hold['at'])
            or type(hold.get('exit_code')) is not int or not hold['exit_code']):
        return None
    if hold.get('class') == 'cli_exit_failure':
        if (hold.get('provider') != provider or type(hold.get('cli_exit_code')) is not int
                or hold['cli_exit_code'] != hold['exit_code']):
            return None
    elif (hold.get('class') != 'worker_wall_time_exceeded' or hold['exit_code'] != 124
          or hold.get('provider') is not None):
        return None
    try:
        at = datetime.fromisoformat(hold['at']).timestamp()
        if not launched['dispatched'] <= at <= time.time():
            return None
    except (KeyError, ValueError, TypeError, OverflowError):
        return None
    event = hold.get('rate_limit_event')
    if not isinstance(event, dict) or event.get('type') != 'rate_limit_event':
        return None
    info = event.get('rate_limit_info')
    if isinstance(info, dict) and (limit := limits.refusal(provider, [info])):
        return dict(limit, incident=hold['id'])
    return None
