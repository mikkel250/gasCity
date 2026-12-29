#!/usr/bin/env python3
"""Clear a guard hold and resume the city after a provider-confirmed rate limit.

One pass per invocation; launchd runs it every 5 minutes. Rules: Part 4 of
docs/plans/2026-12-25-haiku-contingency.md. It reaches the factory only through
`cursor-guard status`, `cursor-guard clear`, `gc resume` and one `gc reload`
after a resume that succeeded, and makes no quota or model call unless the
guard reports a stop.

The reload only shortens a wait. While the city is suspended Gas City caches an
empty list of ready work, and `gc resume` does not refresh it, so work can stay
unclaimed for about 5 to 6 minutes. `gc reload` rebuilds the list at once. The
city is recorded as resumed before the reload starts, so a reload that fails,
times out or is cut short by a crash is logged and saved on the incident
(`reload`: `failed` or `interrupted`) and changes nothing else: the resume
stands, its count stands, the hold is not handed to the owner, and no later
pass runs clear, resume or reload again. A resume that failed gets no reload.

Rules beyond Part 4. The plan does not ask for these. Each is a deliberate choice
that can only leave a hold with the owner, never resume one the plan keeps held.
Its cost is a restart that a person does by hand.

- Only a hold of class `cli_exit_failure` or `worker_wall_time_exceeded`, alone,
  with complete evidence and `reaped_all: true`, can be a rate limit: Part 4
  names an exit and a hang as the ways a limit may show, and the guard's `clear`
  refuses unproven containment. Any other class, a second marker or unproven
  containment goes to the owner unread. A hold the guard recorded under a
  minute ago, with `reaped_all` still false, is left to the next pass instead:
  the guard may still be stopping its workers.
- The quota reading must explain the stop: a hold first seen more than 15
  minutes after the guard recorded it goes to the owner, whatever the quota
  says. A rate limit the Mac slept through is therefore restarted by hand. The
  same limit applies to when the first quota reading arrives.
- The quota reading must be the factory account's. The quota commands report
  this host's login, and the script cannot see the factory's. It reads quota only
  while `STATE_DIR/same-account-PROVIDER` holds the UTC time at which the
  operator checked that both use one account. With no valid record, or one
  removed or rewritten since a stop was confirmed, the hold goes to the owner.
- A stop belongs to the CLI the guard ran. The guard names that CLI as `cli` on
  every hold but as `provider` only on a CLI exit, so a time overrun of another
  provider's CLI goes to the owner on `cli`. A hold with no `cli` is judged
  without it.
- The first look at a stop is saved before quota is read. If the pass ends before it
  saves a verdict, the hold goes to the owner: quota read later could show a limit
  reached after the stop.
- Every quota window must have a reset still to come, whether it is exhausted or not.
  One already past means the data is out of date, and the hold goes to the owner.
  "Still to come" is judged by the clock when the reading arrives, not when the pass began.
- An incident belongs to the provider whose quota confirmed it. A run under
  another `--provider` hands it to the owner.
- Stops for which the guard names no task share one budget of two resumes, so no
  task can pass its cap by being unnamed. The script never lowers a count.
- A resume is counted before `clear` runs. A failed or interrupted resume keeps
  its count and is never repeated.
- A handover to the owner is final: the script never acts on that hold again,
  even once quota is back, because every hold it does not resume needs a person.
  That includes a reset more than 6 hours away, where the host session may start
  runs on the other profile, and one unreadable quota reading at the reset time.
- A hold that is present again after the script finished with it (a restored
  snapshot) goes to the owner.
- While `STATE_DIR/pause` exists the script clears and resumes nothing. The
  script cannot tell a guard hold from an operator's `gc suspend`.
- If `cursor-guard status` gives no usable answer for 15 minutes, the owner is
  told once, since no hold can be seen meanwhile. A container stopped on purpose
  produces the same notice.
"""

import argparse
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time


MAX_AUTO_RESUMES = 2
RESET_MARGIN_SECONDS = 60
FAR_RESET_SECONDS = 6 * 3600
# Three launchd intervals. A stop first seen later than this is not explained by a quota reading now.
STALE_STOP_SECONDS = 15 * 60
# How far the guard's clock in the container may run ahead of this host's.
CLOCK_SKEW_SECONDS = 60
# How long after recording a stop the guard may still be stopping its workers. Its own limit is 1.5 seconds.
LATCH_SETTLE_SECONDS = 60
# How long `gc reload` may take. Its own limit is 5 minutes, which is when the next pass is due.
RELOAD_TIMEOUT_SECONDS = 60
# How long `cursor-guard status` may go unanswered before the owner is told.
GUARD_SILENCE_SECONDS = 15 * 60
# Switching rule 6: Haiku dispatch pauses at this share of the Claude week.
CLAUDE_WEEKLY_PAUSE_PERCENT = 75
# Guard hold classes a provider limit can produce: the CLI exited, or it hung until the deadline.
RATE_LIMIT_CLASSES = ('cli_exit_failure', 'worker_wall_time_exceeded')
# What a resume without a finished gc reload costs.
RELOAD_DELAY = 'Ready work may take about 5 to 6 minutes to be claimed.'
# Budget shared by every stop whose incident names no task, so the cap still holds.
UNIDENTIFIED_TASK = 'unidentified-task'
# Start of the key of a marker with no readable incident ID. The underscore keeps it apart from every ID.
UNIDENTIFIED_PREFIX = 'unidentified_'

GUARD = '/opt/factory/pilot-workflow/cursor-guard'
CURSOR_USAGE_COMMAND = ['cursor-agent', 'usage', '--json']
# The readers below repeat cursor_quota() and claude_quota() in infra/pilot-telemetry/batch.py
# instead of importing them: that tool refuses a failed call, which here is evidence, and an
# import would let a change to a telemetry tool decide what clears a hold. The tests run the
# same output through both readers and hold the command and windows equal.
CLAUDE_PROBE_COMMAND = ['claude', '-p', 'Reply OK', '--model', 'claude-haiku-5-5',
                        '--output-format', 'stream-json', '--verbose']
# Window name to its key in rate_limit_event unifiedWindows.
CLAUDE_WINDOWS = {'five_hour': 'five_hour', 'weekly': 'seven_day'}

INCIDENT_ID = r'[A-Za-z0-9-]{1,128}'
TASK_ID = r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}'
UTC = r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z'
STATE_VERSION = 1
# observing: first seen, quota being read, no verdict yet. waiting: confirmed, before the reset.
# resuming: counted, clear and resume under way.
# resumed, owner, closed: final; the script never acts on the incident again.
# A resumed incident also records its one gc reload: pending, then done, failed or interrupted.
STAGES = ('observing', 'waiting', 'resuming', 'resumed', 'owner', 'closed')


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
QUOTA_COMMANDS = {'cursor': CURSOR_USAGE_COMMAND, 'claude': CLAUDE_PROBE_COMMAND}


def same_account_check(path, now):
    """When the operator recorded that this host and the factory use the same account, or None.

    Both quota readers report the account this host is signed in to. The factory signs in
    separately, and nothing this script may run shows which account that is. So a quota
    reading is evidence about a factory stop only while the operator's record says the two
    are the same account. The record is one line: the UTC time of that check.
    """
    try:
        checked = path.read_text(encoding='utf-8').strip()
        if utc_epoch(checked) > now + CLOCK_SKEW_SECONDS:
            return None
    except (OSError, ValueError):
        return None
    return checked


def exhausted_reset(windows, now):
    """The latest reset among exhausted windows, or None if no window is exhausted."""
    # A window whose reset is past is old data, so its percentage is no evidence of room either.
    if any(reset <= now for _, _, reset in windows):
        raise Unreadable('a quota window has no future reset time')
    return max((reset for _, used, reset in windows if used >= 100), default=None)


def dispatch_pause(provider, windows):
    """Why dispatch must stay paused although no window is exhausted, or None."""
    if provider == 'claude':
        weekly = next(used for name, used, _ in windows if name == 'weekly')
        if weekly >= CLAUDE_WEEKLY_PAUSE_PERCENT:
            return (f'Claude weekly usage is {weekly:.0f}%, at or above the '
                    f'{CLAUDE_WEEKLY_PAUSE_PERCENT}% pause for Haiku dispatch')
    return None


# The factory: the guard's own status and clear commands, gc resume and gc reload.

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

    def reload(self):
        """The exit code of `gc reload`, or None if it could not run or did not finish in time."""
        return run_command([*self.exec, '-w', '/factory/city', 'city', 'gc', 'reload', '--json'],
                           RELOAD_TIMEOUT_SECONDS)[0]


def marker_key(marker):
    value = marker.get('id')
    if isinstance(value, str) and re.fullmatch(INCIDENT_ID, value):
        return value
    return UNIDENTIFIED_PREFIX + marker['guard']


def unidentified(key):
    """Whether the key stands for a marker with no readable incident ID."""
    return key.startswith(UNIDENTIFIED_PREFIX)


def running_worker(marker):
    return (marker['guard'] == 'inflight' and marker.get('class') == 'reservation'
            and marker.get('overdue') is False and not unidentified(marker_key(marker)))


def task_key(marker):
    task = marker.get('task')
    return task if isinstance(task, str) and re.fullmatch(TASK_ID, task) else UNIDENTIFIED_TASK


def unconfirmable(marker, sole_hold, provider):
    """Why this stop can never be confirmed as a rate limit, or None if the quota data decides."""
    if unidentified(marker_key(marker)):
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
    # A time overrun carries no provider, only the CLI that ran. Its quota is not the one read here.
    if isinstance(marker.get('cli'), str) and marker['cli'] != provider:
        return f'the guard recorded a stop of the {label(marker["cli"])} CLI, not {provider}'
    return None


def still_latching(marker, now):
    """Whether the guard recorded this stop seconds ago and may not have finished stopping its workers.

    The guard publishes a hold with `reaped_all: false`, stops the worker processes, then
    records `reaped_all: true`. A verdict on the first of those records would be final, so a
    pass that may have landed between them leaves the hold to the next pass.
    """
    try:
        age = now - utc_epoch(marker.get('at'))
    except ValueError:
        return False
    return (marker['guard'] == 'hold' and marker.get('class') in RATE_LIMIT_CLASSES
            and marker.get('reaped_all') is False and -CLOCK_SKEW_SECONDS <= age < LATCH_SETTLE_SECONDS)


def stale_stop(marker, now):
    """Why a quota reading taken now cannot explain this stop, or None if the stop is recent."""
    try:
        age = now - utc_epoch(marker.get('at'))
    except ValueError:
        return 'the guard recorded no valid stop time'
    if age > STALE_STOP_SECONDS:
        return (f'the stop was recorded at {marker["at"]}, more than {STALE_STOP_SECONDS // 60} minutes '
                'before it was first seen, so quota data read now cannot confirm it')
    if age < -CLOCK_SKEW_SECONDS:
        return f'the guard recorded a stop time in the future ({marker["at"]})'
    return None


# Durable state: one file, replaced atomically.

def load_state(path):
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {'version': STATE_VERSION, 'resume_counts': {}, 'incidents': {}, 'guard_silent': None}
    try:
        state = parse_json(raw)
        valid = (isinstance(state, dict)
                 and state.keys() == {'version', 'resume_counts', 'incidents', 'guard_silent'}
                 and state['version'] == STATE_VERSION
                 and isinstance(state['resume_counts'], dict) and isinstance(state['incidents'], dict)
                 and all(type(count) is int and count >= 0 for count in state['resume_counts'].values()))
        silence = state['guard_silent'] if valid else None
        if silence is not None:
            valid = (isinstance(silence, dict) and silence.keys() == {'since', 'notified'}
                     and type(silence['notified']) is bool)
            utc_epoch(silence.get('since') if valid else None)
        for incident in state['incidents'].values() if valid else ():
            valid = (valid and isinstance(incident, dict) and incident.get('stage') in STAGES
                     and incident.get('provider') in QUOTA_READERS
                     and isinstance(incident.get('task'), str) and type(incident.get('notified')) is bool
                     and isinstance(incident.get('notice'), (str, type(None))))
            utc_epoch(incident.get('first_seen'))
            if incident.get('stage') == 'waiting':
                utc_epoch(incident.get('reset_at'))
                utc_epoch(incident.get('account_check'))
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
    """One pass over the guard's markers.

    `now` is when the pass began. A quota read can take a minute, or hours if the Mac
    sleeps, so what a reading says is judged by `clock` once it has arrived.
    """

    def __init__(self, state_dir, factory, provider, now, clock):
        self.state_dir = state_dir
        self.state_path = state_dir / 'state.json'
        self.pause_path = state_dir / 'pause'
        self.account_path = state_dir / f'same-account-{provider}'
        self.factory = factory
        self.provider = provider
        self.now = now
        self.clock = clock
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

    def paused(self):
        """Whether the operator has paused automatic resumes by creating STATE_DIR/pause."""
        return os.path.lexists(self.pause_path)

    def notify_once(self, record, since, subject, message):
        """Deliver a saved decision, unless its record says it was delivered."""
        if not record['notified']:
            notify_owner(self.state_dir, f'{since.replace(":", "").replace("-", "")}-{subject}', message)
            record['notified'] = True
            self.save()

    def deliver_notices(self):
        for key, incident in self.incidents.items():
            if incident['stage'] == 'owner':
                self.notify_once(incident, incident['first_seen'], key, incident['notice'])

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
            elif key in present:
                if incident['stage'] == 'observing':
                    # Quota may have run out since that pass, so a reading now cannot explain the stop.
                    self.hand_to_owner(key, 'not a confirmed rate limit: the pass that first saw this stop ended '
                                            'before it saved what the quota data showed. Left held.')
            elif unidentified(key):
                # Forget the occurrence so the next one is reported, but not before its notice is out.
                if incident['stage'] != 'owner' or incident['notified']:
                    del self.incidents[key]
                    self.save()
            elif incident['stage'] in ('observing', 'waiting') and not any(unidentified(other) for other in present):
                # An unreadable marker may be this very hold, so only a readable answer closes it.
                incident['stage'] = 'closed'
                self.save()
                self.log(f'incident {key} is no longer held; cleared outside this script')

    def far_reset(self, reset):
        return (f'confirmed {self.provider} rate limit, but the reset at {utc_text(reset)} is more than '
                f'{FAR_RESET_SECONDS // 3600} hours away. Left held with no automatic resume. Decide whether '
                'to start new runs on the other profile under the switching rules.')

    def first_sight(self, key, marker, sole_hold):
        """Newly held: read quota once; save the cause, reset time and incident ID."""
        cause = unconfirmable(marker, sole_hold, self.provider) or stale_stop(marker, self.now)
        check = reset = None
        if cause is None:
            check = same_account_check(self.account_path, self.now)
            if check is None:
                cause = (f'no valid {self.account_path} records that this host and the factory use the same '
                         f'{self.provider} account, so quota data read here cannot confirm the stop')
        incident = self.incidents[key] = {
            'task': task_key(marker), 'class': label(marker.get('class')), 'first_seen': utc_text(self.now),
            'provider': self.provider, 'account_check': check, 'cause': cause, 'reset_at': None,
            'stage': 'observing', 'notice': None, 'notified': False}
        if cause is None:
            # A pass that dies from here on leaves a record, so no later one reads quota for this stop again.
            # A state file that cannot be written stops the pass before the provider is called.
            self.save()
            try:
                windows = QUOTA_READERS[self.provider]()
                read_at = self.clock()
                cause = stale_stop(marker, read_at)
                if cause is None:
                    reset = exhausted_reset(windows, read_at)
                    if reset is None:
                        cause = f'the {self.provider} quota data shows no exhausted window'
            except Unreadable as error:
                cause = f'{self.provider} quota data is unreadable ({error})'
        incident.update(cause='rate_limit' if cause is None else cause,
                        reset_at=None if reset is None else utc_text(reset))
        if cause is not None:
            self.hand_to_owner(key, f'not a confirmed rate limit: {cause}. Left held.')
        elif reset - read_at > FAR_RESET_SECONDS:
            self.hand_to_owner(key, self.far_reset(reset))
        else:
            incident['stage'] = 'waiting'
            self.save()
            self.log(f'incident {key}: confirmed {self.provider} rate limit; waiting for the reset at {utc_text(reset)}')

    def after_reset(self, key, marker, sole_hold):
        incident = self.incidents[key]
        if incident['provider'] != self.provider:
            return self.hand_to_owner(key, f'confirmed as a {incident["provider"]} rate limit, but this job now '
                                           f'runs with --provider {self.provider}. Left held.')
        if same_account_check(self.account_path, self.now) != incident['account_check']:
            return self.hand_to_owner(key, f'{self.account_path} is missing or has changed since this stop was '
                                           'confirmed, so the quota data may be another account\'s. Left held.')
        if self.now < utc_epoch(incident['reset_at']) + RESET_MARGIN_SECONDS:
            return
        if self.paused():
            return self.log(f'incident {key}: {self.pause_path} exists; automatic resume is paused')
        cause = unconfirmable(marker, sole_hold, self.provider)
        if cause is not None:
            return self.hand_to_owner(key, f'no longer a hold this script may clear: {cause}. Left held.')
        self.save()  # As at first sight: no provider call unless the state file can be written.
        try:
            windows = QUOTA_READERS[self.provider]()
            read_at = self.clock()
            reset = exhausted_reset(windows, read_at)
        except Unreadable as error:
            return self.hand_to_owner(key, f'{self.provider} quota data is unreadable at the reset time '
                                           f'({error}). Left held.')
        if reset is not None:
            if reset - read_at > FAR_RESET_SECONDS:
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
        if self.paused():  # Created while quota was being read.
            return self.log(f'incident {key}: {self.pause_path} exists; automatic resume is paused')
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
        if self.paused():
            return self.hand_to_owner(key, f'the hold was cleared, then {self.pause_path} appeared. '
                                           'City left suspended; the resume was counted.')
        if not self.factory.resume():
            return self.hand_to_owner(key, 'the hold was cleared but gc resume did not succeed. '
                                           'The city may still be suspended; the resume was counted.')
        # The city is resumed. Save that before the reload: from here on a failure or a crash
        # can cost only the reload, and no later pass can read it as an interrupted resume.
        incident.update(stage='resumed', reload='pending')
        self.save()
        self.log(f'incident {key}: hold cleared and city resumed ({number} of {MAX_AUTO_RESUMES} for task {task})')
        self.reload(key)

    def reload(self, key):
        """Have Gas City look for ready work now instead of in about 5 minutes. Run once, after a resume."""
        code = self.factory.reload()
        if code == 0:
            self.log(f'incident {key}: gc reload ran; ready work can be claimed without the wait')
        else:
            how = (f'could not run or did not finish within {RELOAD_TIMEOUT_SECONDS} seconds' if code is None
                   else f'exited {code}')
            self.log(f'incident {key}: gc reload {how}. The city is resumed and the resume stands; nothing '
                     f'is repeated. {RELOAD_DELAY} Run `gc reload --json` in /factory/city to end the wait.')
        self.incidents[key]['reload'] = 'done' if code == 0 else 'failed'
        self.save()

    def settle_interrupted_reloads(self):
        """A pass that ended between gc resume and the end of gc reload: say so once and repeat nothing.

        Whoever holds the lock sees `pending` only from a pass that is gone. The reload is not run
        now: the wait it would have saved is mostly over, and a reload of a city that has been
        suspended again would cache the empty list once more.
        """
        for key, incident in self.incidents.items():
            if incident.get('reload') == 'pending':
                self.log(f'incident {key}: the pass that resumed the city ended before gc reload finished. '
                         f'The city is resumed and the resume stands; nothing is repeated. {RELOAD_DELAY}')
                incident['reload'] = 'interrupted'
                self.save()

    def guard_silent(self):
        """No answer from `cursor-guard status`: clear and resume nothing, but keep the owner informed."""
        self.log('cursor-guard status gave no usable answer; nothing cleared or resumed')
        for key, incident in self.incidents.items():
            if incident['stage'] == 'resuming':
                self.hand_to_owner(key, 'an automatic resume was interrupted, and cursor-guard status gives no '
                                        'answer, so the state of the hold is unknown. Check the container, the '
                                        'guard and the city by hand.')
        if self.state['guard_silent'] is None:
            self.state['guard_silent'] = {'since': utc_text(self.now), 'notified': False}
            self.save()
        silence = self.state['guard_silent']
        if self.now - utc_epoch(silence['since']) >= GUARD_SILENCE_SECONDS:
            self.notify_once(silence, silence['since'], 'guard_silent',
                             f'cursor-guard status has given no usable answer since {silence["since"]}. Until it '
                             'answers, no hold can be seen, reported or cleared. Check Docker and the city container.')
        self.deliver_notices()
        return 1

    def once(self):
        missing = [name for name in ('docker', QUOTA_COMMANDS[self.provider][0]) if shutil.which(name) is None]
        if missing:
            self.log(f'not found on PATH: {", ".join(missing)}. No stop can be confirmed until this is fixed')
        self.settle_interrupted_reloads()
        answer = self.factory.markers()
        if answer is None:
            return self.guard_silent()
        if self.state['guard_silent'] is not None:
            self.state['guard_silent'] = None
            self.save()
        markers, complete = answer
        present = {marker_key(marker): marker for marker in markers if not running_worker(marker)}
        self.reconcile(present)
        sole_hold = complete and len(markers) == 1 and markers[0]['guard'] == 'hold'
        for key, marker in present.items():
            if key not in self.incidents:
                if still_latching(marker, self.now):
                    self.log(f'incident {key}: the guard recorded this stop seconds ago and has not yet '
                             'recorded its workers stopped; left for the next pass')
                else:
                    self.first_sight(key, marker, sole_hold)
            elif self.incidents[key]['stage'] == 'waiting':
                self.after_reset(key, marker, sole_hold)
            elif self.incidents[key]['stage'] in ('resumed', 'closed'):
                self.hand_to_owner(key, 'the hold is present again after this script recorded it as finished; '
                                        'the factory may have been restored from a snapshot. Left held.')
        self.deliver_notices()
        return 1 if missing else 0


def main(argv=None, now=None, clock=None):
    """`now` and `clock` are for tests. A given `now` also stands for every later reading unless `clock` is given."""
    if clock is None:
        clock = time.time if now is None else lambda: now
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
                       clock() if now is None else now, clock).once()
    except (OSError, StateError) as error:
        print(f'restart-after-rate-limit: {error}; nothing more done', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
