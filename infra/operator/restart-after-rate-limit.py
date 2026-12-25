#!/usr/bin/env python3
"""Clear a guard hold and resume the city after a provider-confirmed rate limit.

One pass per invocation; launchd runs it every 5 minutes. Rules: Part 4 of
docs/plans/2026-12-25-haiku-contingency.md. It reaches the factory only through
`cursor-guard status`, `cursor-guard clear` and `gc resume`, and makes no quota
or model call unless the guard reports a stop.
"""

import argparse
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time


MAX_AUTO_RESUMES = 2
RESET_MARGIN_SECONDS = 60
FAR_RESET_SECONDS = 6 * 3600
# Switching rule 6: Haiku dispatch pauses at this share of the Claude week.
CLAUDE_WEEKLY_PAUSE_PERCENT = 75
# Guard hold classes a provider limit can produce: the CLI exited, or it hung until the deadline.
RATE_LIMIT_CLASSES = ('cli_exit_failure', 'worker_wall_time_exceeded')
# Budget shared by every stop whose incident names no task, so the cap still holds.
UNIDENTIFIED_TASK = 'unidentified-task'

GUARD = '/opt/factory/pilot-workflow/cursor-guard'
CURSOR_USAGE_COMMAND = ['cursor-agent', 'usage', '--json']
CLAUDE_PROBE_COMMAND = ['claude', '-p', 'Reply OK', '--model', 'claude-haiku-5-5',
                        '--output-format', 'stream-json', '--verbose']
# Window name to its key in rate_limit_event unifiedWindows.
CLAUDE_WINDOWS = {'five_hour': 'five_hour', 'weekly': 'seven_day'}

INCIDENT_ID = r'[A-Za-z0-9-]{1,128}'
TASK_ID = r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}'
UTC = r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z'
STATE_VERSION = 1
# waiting: confirmed, before the reset. resuming: counted, clear and resume under way.
# resumed, owner, closed: final; the script never acts on the incident again.
STAGES = ('waiting', 'resuming', 'resumed', 'owner', 'closed')


class Unreadable(Exception):
    """Quota data that is missing, malformed or unsafe to act on."""


class StateError(Exception):
    """A state file this script cannot trust."""


def unique_object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError('duplicate JSON key')
    return data


def invalid_number(_):
    raise ValueError('non-finite JSON number')


def parse_json(raw):
    return json.loads(raw, object_pairs_hook=unique_object, parse_constant=invalid_number)


def is_number(value):
    return type(value) in (int, float) and math.isfinite(value)


def utc_text(epoch):
    return datetime.fromtimestamp(math.ceil(epoch), timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def utc_epoch(value):
    if not isinstance(value, str) or not re.fullmatch(UTC, value):
        raise ValueError('expected an ISO 8601 UTC timestamp ending in Z')
    return datetime.fromisoformat(value[:-1] + '+00:00').timestamp()


def label(value):
    """A guard-supplied word that is safe to repeat in a log line or notice."""
    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', value) else 'unrecognized'


def host_env():
    # Compose overrides, API keys and base-URL settings never reach a child command.
    return {key: os.environ[key] for key in ('HOME', 'PATH', 'USER', 'TMPDIR') if key in os.environ}


def run_command(argv, timeout, cwd=None):
    """Return (exit code, stdout), or (None, b'') if the command could not run or timed out."""
    try:
        result = subprocess.run(argv, cwd=cwd, env=host_env(), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None, b''
    return result.returncode, result.stdout


# Provider quota. Each reader returns [(window name, used percent, reset epoch)].

def cursor_quota():
    code, out = run_command(CURSOR_USAGE_COMMAND, 30)
    if code != 0:
        raise Unreadable('cursor-agent usage --json failed')
    try:
        usage = parse_json(out)
        mode = usage.get('payAsYouGo') if isinstance(usage, dict) else None
        if not isinstance(mode, dict) or mode.get('mode') != 'disabled':
            raise Unreadable('Cursor pay-as-you-go is not disabled')
        used = usage.get('usedPercent')
        if not is_number(used) or used < 0:
            raise ValueError('usedPercent')
        return [('allowance', used, utc_epoch(usage.get('resetsAt')))]
    except (ValueError, RecursionError):
        raise Unreadable('cursor-agent usage --json returned no valid usage') from None


def claude_quota():
    """Read the rate_limit_event of one small Haiku call on the subscription.

    An exhausted window can make the call itself fail, so the exit code does not
    decide readability: a failed call counts only if its own event shows an
    exhausted window.
    """
    # An empty directory keeps project settings and instructions out of the call.
    with tempfile.TemporaryDirectory() as cwd:
        code, out = run_command(CLAUDE_PROBE_COMMAND, 60, cwd=cwd)
    if code is None:
        raise Unreadable('the Claude call could not run or timed out')
    try:
        # Split on newline only: JSON strings may hold other Unicode line separators.
        events = [parse_json(line) for line in out.decode('utf-8').split('\n') if line.strip()]
    except (ValueError, RecursionError):
        raise Unreadable('the Claude call returned no valid stream JSON') from None
    if not events or not all(isinstance(event, dict) for event in events):
        raise Unreadable('the Claude call returned no valid stream JSON')
    sources = [event.get('apiKeySource') for event in events
               if event.get('type') == 'system' and event.get('subtype') == 'init']
    if not sources or any(source != 'none' for source in sources):
        raise Unreadable('Claude is not using the subscription login')
    limits = [event.get('rate_limit_info') for event in events if event.get('type') == 'rate_limit_event']
    if not limits or not all(isinstance(info, dict) for info in limits):
        raise Unreadable('the Claude call returned no rate_limit_event')
    if any(info.get('isUsingOverage') is not False or info.get('overageStatus') != 'rejected' for info in limits):
        raise Unreadable('Claude paid overage is in use or not disabled')
    reported = limits[-1].get('unifiedWindows')
    windows = []
    for name, key in CLAUDE_WINDOWS.items():
        window = reported.get(key) if isinstance(reported, dict) else None
        used, resets = (window.get('utilization'), window.get('resetsAt')) if isinstance(window, dict) else (None, None)
        if not is_number(used) or used < 0 or type(resets) is not int or not 0 < resets < 10 ** 11:
            raise Unreadable(f'missing or malformed {key} rate limit window')
        windows.append((name, used * 100, resets))
    if code != 0 and not any(used >= 100 for _, used, _ in windows):
        raise Unreadable('the Claude call failed without showing an exhausted window')
    return windows


QUOTA_READERS = {'cursor': cursor_quota, 'claude': claude_quota}


def exhausted_reset(windows, now):
    """The latest reset among exhausted windows, or None if no window is exhausted."""
    resets = [reset for _, used, reset in windows if used >= 100]
    if any(reset <= now for reset in resets):
        raise Unreadable('an exhausted window has no future reset time')
    return max(resets, default=None)


def dispatch_pause(provider, windows):
    """Why dispatch must stay paused although no window is exhausted, or None."""
    if provider == 'claude':
        weekly = next(used for name, used, _ in windows if name == 'weekly')
        if weekly >= CLAUDE_WEEKLY_PAUSE_PERCENT:
            return (f'Claude weekly usage is {weekly:.0f}%, at or above the '
                    f'{CLAUDE_WEEKLY_PAUSE_PERCENT}% pause for Haiku dispatch')
    return None


# The factory: the guard's own status and clear commands, and gc resume.

class Factory:
    def __init__(self, project_directory):
        self.exec = ['docker', 'compose', '--project-directory', str(project_directory), 'exec', '-T']

    def markers(self):
        """Return (markers, complete) from `cursor-guard status`, or None if the guard gave no answer."""
        code, out = run_command([*self.exec, 'city', GUARD, 'status'], 60)
        if code not in (0, 75):
            return None
        try:
            markers = parse_json(out)['markers']
        except (ValueError, KeyError, TypeError, RecursionError):
            return None
        if not isinstance(markers, list) or not all(
                isinstance(marker, dict) and marker.get('guard') in ('hold', 'inflight') for marker in markers):
            return None
        return markers, code == 0

    def clear(self, incident, reason):
        return run_command([*self.exec, 'city', GUARD, 'clear', incident, '--reason', reason], 60)[0] == 0

    def resume(self):
        return run_command([*self.exec, '-w', '/factory/city', 'city', 'gc', 'resume', '--json'], 60)[0] == 0


def marker_key(marker):
    value = marker.get('id')
    if isinstance(value, str) and re.fullmatch(INCIDENT_ID, value):
        return value
    return 'unidentified_' + marker['guard']  # The underscore keeps it apart from every incident ID.


def running_worker(marker):
    return (marker['guard'] == 'inflight' and marker.get('class') == 'reservation'
            and marker.get('overdue') is False and not marker_key(marker).startswith('unidentified_'))


def task_key(marker):
    task = marker.get('task')
    return task if isinstance(task, str) and re.fullmatch(TASK_ID, task) else UNIDENTIFIED_TASK


def unconfirmable(marker, sole_hold, provider):
    """Why this stop can never be confirmed as a rate limit, or None if the quota data decides."""
    if marker_key(marker).startswith('unidentified_'):
        return f'the guard reports incomplete evidence for its {marker["guard"]} marker'
    if marker['guard'] == 'inflight':
        if marker.get('class') == 'reservation':
            return 'an abandoned inflight reservation needs the owner'
        return 'an incident retained in inflight beside another hold needs the owner'
    if not sole_hold:
        return 'the guard reports other markers or incomplete evidence beside this hold'
    if marker.get('class') not in RATE_LIMIT_CLASSES:
        return f'hold class {label(marker.get("class"))} is not a provider stop'
    if marker.get('reaped_all') is not True:
        return 'worker containment is unproven (reaped_all is not true)'
    if marker.get('provider') not in (None, provider):
        return f'the guard recorded provider {label(marker.get("provider"))}, not {provider}'
    return None


# Durable state: one file, replaced atomically.

def load_state(path):
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {'version': STATE_VERSION, 'resume_counts': {}, 'incidents': {}}
    try:
        state = parse_json(raw)
        valid = (isinstance(state, dict) and state.keys() == {'version', 'resume_counts', 'incidents'}
                 and state['version'] == STATE_VERSION
                 and isinstance(state['resume_counts'], dict) and isinstance(state['incidents'], dict)
                 and all(type(count) is int and count >= 0 for count in state['resume_counts'].values()))
        for incident in state['incidents'].values() if valid else ():
            valid = (valid and isinstance(incident, dict) and incident.get('stage') in STAGES
                     and isinstance(incident.get('task'), str) and type(incident.get('notified')) is bool
                     and isinstance(incident.get('notice'), (str, type(None))))
            utc_epoch(incident.get('first_seen'))
            if incident.get('stage') == 'waiting':
                utc_epoch(incident.get('reset_at'))
    except (ValueError, RecursionError, AttributeError):
        valid = False
    if not valid:
        raise StateError(f'{path} is not a valid version {STATE_VERSION} state file')
    return state


def save_state(path, state):
    tmp = path.with_name(path.name + '.tmp')
    with open(tmp, 'w', encoding='utf-8') as out:
        out.write(json.dumps(state, indent=2, sort_keys=True) + '\n')
        out.flush()
        os.fsync(out.fileno())
    os.replace(tmp, path)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def notify_owner(state_dir, name, message):
    """Tell the owner about one incident, once. Replace this function to change the channel."""
    directory = state_dir / 'notifications'
    directory.mkdir(exist_ok=True)
    notice = directory / f'{name}.txt'
    if notice.exists():
        return  # Delivered by a run that died before recording it.
    tmp = directory / f'{name}.tmp'
    tmp.write_text(message + '\n', encoding='utf-8')
    os.replace(tmp, notice)
    print(f'restart-after-rate-limit: OWNER ACTION NEEDED: {message}', file=sys.stderr)


class Run:
    """One pass over the guard's markers, at one reading of the clock."""

    def __init__(self, state_dir, factory, provider, now):
        self.state_dir = state_dir
        self.state_path = state_dir / 'state.json'
        self.factory = factory
        self.provider = provider
        self.now = now
        self.state = load_state(self.state_path)
        self.incidents = self.state['incidents']

    def log(self, message):
        print(f'restart-after-rate-limit: {utc_text(self.now)} {message}', file=sys.stderr)

    def save(self):
        save_state(self.state_path, self.state)

    def hand_to_owner(self, key, message):
        # Record the decision before delivering it, so a rerun delivers the same notice.
        self.incidents[key].update(stage='owner', notice=f'incident {key}: {message}', notified=False)
        self.save()

    def deliver_notices(self):
        for key, incident in self.incidents.items():
            if incident['stage'] == 'owner' and not incident['notified']:
                stamp = incident['first_seen'].replace(':', '').replace('-', '')
                notify_owner(self.state_dir, f'{stamp}-{key}', incident['notice'])
                incident['notified'] = True
                self.save()

    def reconcile(self, present):
        """Settle tracked incidents whose last run died or whose marker is gone."""
        for key in list(self.incidents):
            incident = self.incidents[key]
            if incident['stage'] == 'resuming':
                # The count is already charged. Never repeat clear or gc resume.
                where = ('the hold is still in place' if key in present
                         else 'the hold is cleared and the city may still be suspended')
                self.hand_to_owner(key, f'an automatic resume was interrupted; {where}. '
                                        'Check the city and finish or abandon the resume by hand.')
            elif key not in present and key.startswith('unidentified_'):
                del self.incidents[key]
                self.save()
            elif key not in present and incident['stage'] == 'waiting':
                incident['stage'] = 'closed'
                self.save()
                self.log(f'incident {key} is no longer held; cleared outside this script')

    def far_reset(self, reset):
        return (f'confirmed {self.provider} rate limit, but the reset at {utc_text(reset)} is more than '
                f'{FAR_RESET_SECONDS // 3600} hours away. Left held with no automatic resume. Decide whether '
                'to start new runs on the other profile under the switching rules.')

    def first_sight(self, key, marker, sole_hold):
        """Newly held: read quota once; save the cause, reset time and incident ID."""
        cause = unconfirmable(marker, sole_hold, self.provider)
        reset = None
        if cause is None:
            try:
                reset = exhausted_reset(QUOTA_READERS[self.provider](), self.now)
                if reset is None:
                    cause = f'the {self.provider} quota data shows no exhausted window'
            except Unreadable as error:
                cause = f'{self.provider} quota data is unreadable ({error})'
        self.incidents[key] = {
            'task': task_key(marker), 'class': label(marker.get('class')), 'first_seen': utc_text(self.now),
            'cause': 'rate_limit' if cause is None else cause,
            'reset_at': None if reset is None else utc_text(reset),
            'stage': 'waiting', 'notice': None, 'notified': False}
        if cause is not None:
            self.hand_to_owner(key, f'not a confirmed rate limit: {cause}. Left held.')
        elif reset - self.now > FAR_RESET_SECONDS:
            self.hand_to_owner(key, self.far_reset(reset))
        else:
            self.save()
            self.log(f'incident {key}: confirmed {self.provider} rate limit; waiting for the reset at {utc_text(reset)}')

    def after_reset(self, key, sole_hold):
        incident = self.incidents[key]
        if self.now < utc_epoch(incident['reset_at']) + RESET_MARGIN_SECONDS:
            return
        if not sole_hold:
            return self.hand_to_owner(key, 'the guard now reports other markers or incomplete evidence. Left held.')
        try:
            windows = QUOTA_READERS[self.provider]()
            reset = exhausted_reset(windows, self.now)
        except Unreadable as error:
            return self.hand_to_owner(key, f'{self.provider} quota data is unreadable at the reset time '
                                           f'({error}). Left held.')
        if reset is not None:
            if reset - self.now > FAR_RESET_SECONDS:
                return self.hand_to_owner(key, self.far_reset(reset))
            incident['reset_at'] = utc_text(reset)
            self.save()
            return self.log(f'incident {key}: quota still exhausted; new reset at {utc_text(reset)}')
        pause = dispatch_pause(self.provider, windows)
        if pause is not None:
            return self.hand_to_owner(key, f'{pause}. Left held.')
        task = incident['task']
        count = self.state['resume_counts'].get(task, 0)
        if count >= MAX_AUTO_RESUMES:
            return self.hand_to_owner(key, f'task {task} already had {count} automatic resumes. Left held.')
        self.resume(key, task, count + 1)

    def resume(self, key, task, number):
        incident = self.incidents[key]
        # Charge the resume before acting: a crash from here on can over-count but never double-resume.
        self.state['resume_counts'][task] = number
        incident.update(stage='resuming', resume_number=number)
        self.save()
        reason = (f'automatic restart after a confirmed {self.provider} rate limit; quota reset '
                  f'{incident["reset_at"]}; resume {number} of {MAX_AUTO_RESUMES} for task {task}')
        if not self.factory.clear(key, reason):
            return self.hand_to_owner(key, 'cursor-guard clear did not succeed. Check the guard status; '
                                           'the resume was counted.')
        if self.factory.markers() != ([], True):
            return self.hand_to_owner(key, 'the hold was cleared but the guard does not report clear. '
                                           'City left suspended; the resume was counted.')
        if not self.factory.resume():
            return self.hand_to_owner(key, 'the hold was cleared but gc resume did not succeed. '
                                           'The city may still be suspended; the resume was counted.')
        incident['stage'] = 'resumed'
        self.save()
        self.log(f'incident {key}: hold cleared and city resumed ({number} of {MAX_AUTO_RESUMES} for task {task})')

    def once(self):
        answer = self.factory.markers()
        if answer is None:
            self.log('cursor-guard status gave no usable answer; nothing done')
            return 1
        markers, complete = answer
        present = {marker_key(marker): marker for marker in markers if not running_worker(marker)}
        self.reconcile(present)
        sole_hold = complete and len(markers) == 1 and markers[0]['guard'] == 'hold'
        for key, marker in present.items():
            if key not in self.incidents:
                self.first_sight(key, marker, sole_hold)
            elif self.incidents[key]['stage'] == 'waiting':
                self.after_reset(key, sole_hold)
        self.deliver_notices()
        return 0


def main(argv=None, now=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--provider', choices=tuple(QUOTA_READERS), required=True,
                        help="the installed factory profile's provider; this script never changes it")
    parser.add_argument('--state-dir', type=Path,
                        default=Path.home() / '.local/state/gascity/restart-after-rate-limit')
    parser.add_argument('--project-directory', type=Path, default=Path(__file__).resolve().parents[2],
                        help='checkout whose compose.yaml names the factory')
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        args.state_dir.mkdir(parents=True, exist_ok=True)
        with open(args.state_dir / 'lock', 'a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print('restart-after-rate-limit: another run holds the lock; nothing done', file=sys.stderr)
                return 0
            return Run(args.state_dir, Factory(args.project_directory), args.provider,
                       time.time() if now is None else now).once()
    except (OSError, StateError) as error:
        print(f'restart-after-rate-limit: {error}; nothing more done', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
