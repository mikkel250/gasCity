"""The factory's ChatGPT Plus logins for Codex: reading and refreshing them, limits, copies and cost.

Only codex-login and the probe mount a whole login volume. Every other container gets the single file run/auth.json,
which has no refresh token. Nothing here sees a login value: codex_container.py checks and replaces them in place.
"""
from contextlib import contextmanager, suppress
from datetime import datetime
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import subprocess
import time

from infra.operator import batch_steps as batch, factory_limits as limits
from infra.planner import runner

IMAGE = 'sha256:bf9c5a6eb9c2a6857c59d9227c6cd2c4449ad4dee833268597937dab61015302'  # codex-pilot-v1, built from 025c9e5
VOLUMES = {1: 'gascity-codex-login-1', 2: 'gascity-codex-login-2'}
PROGRAM = Path(__file__).with_name('codex_container.py')
UNSET = re.compile(r'(?:OPENAI|CODEX|CHATGPT)_.*(?:KEY|TOKEN|URL).*|DOCKER_HOST', re.I)
WINDOWS = {'five_hour': 5 * 3600, 'seven_day': limits.WEEK}
MARGIN = 5 * 60
BATCH_SECONDS = (95 + 15) * 60  # The longest batch wait, plus time to start and drain.
HASH = re.compile('[0-9a-f]{12}')
SESSION = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
STAMP = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?Z')
SEATS = ('/factory/pilot-seats/test-author', '/factory/pilot-seats/implementer')
REFUSED = 'usage_limit_exceeded'


def check(image):
    for key in os.environ:
        if UNSET.fullmatch(key):
            raise ValueError(f'unset {key} before starting a Codex run')
    if image != IMAGE:
        raise ValueError('not the qualified Codex image')


def sign_in_again(account, why):
    return f'codex-{account}: {why}; run infra/operator/codex-login {account} again'


def mount(volume, target, *options):
    return '--mount', ','.join((f'type=volume,src={volume}', f'dst={target}', 'volume-nocopy', *options))


def finish_containers(label):
    """Let a login container end by itself: it may be replacing the refresh token, and the old one is dead by then."""
    for name in batch.docker('ps', '-q', '--filter', 'label=' + label).split():
        with suppress(subprocess.TimeoutExpired):
            batch.command('docker', 'wait', name, timeout=75, check=False)
    if ids := batch.docker('ps', '-aq', '--filter', 'label=' + label).split():
        batch.docker('rm', '-f', *ids)


def container(action, *args, mounts, network='none', interactive=False, label=()):
    """One disposable container without a log. The program text holds no login value."""
    return ['docker', 'run', '--rm', '--pull', 'never', '--log-driver', 'none', *(['-it'] if interactive else []),
            '--label', f'org.gascity.codex.pid={os.getpid()}', *label, '--network', network, '--read-only', '--cap-drop', 'ALL',
            '--security-opt', 'no-new-privileges', '--user', '10001:10001', '--pids-limit', '256', '--memory', '1g',
            '--tmpfs', '/tmp:rw,nosuid,nodev,size=64m,mode=1777',
            '--tmpfs', '/home/factory:rw,nosuid,nodev,size=64m,uid=10001,gid=10001,mode=0700',
            *mounts, '--entrypoint', '/usr/bin/python3', IMAGE, '-I', '-c', PROGRAM.read_text(), action, *args]


def ask(action, *args, **options):
    try:
        result = batch.command(*container(action, *args, **options), timeout=90, check=False)
    except subprocess.TimeoutExpired:  # Its own text is the whole command, program included.
        raise batch.NoResult(f'the Codex login container did not answer in time ({action})') from None
    if result.returncode:
        raise batch.NoResult(f'the Codex login container failed ({action}, exit {result.returncode})')
    try:
        return batch.parse(result.stdout, '')
    except batch.Stop:
        raise batch.NoResult(f'unreadable answer from the Codex login container ({action})') from None


def whole(number, name):
    if type(number) is not int or not 0 <= number < 2**33:
        raise batch.NoResult(f'Codex {name} is missing or unreadable')
    return number


def credits_left(credits):
    """None when the plan clearly has no paid credits. Codex spends them by itself once a window is used up."""
    if not isinstance(credits, dict) or type(credits.get('hasCredits')) is not bool or type(credits.get('unlimited')) is not bool:
        return 'its credit fields are missing or unclear'
    balance = credits.get('balance')
    try:
        amount = Decimal(0) if balance is None else Decimal(balance) if isinstance(balance, str) else None
        if amount is None or not amount.is_finite():
            raise InvalidOperation
    except InvalidOperation:
        return 'its credit balance is unclear'
    if credits['unlimited'] or credits['hasCredits'] or amount:
        return 'it has credits, which Codex would spend'
    return None


def checked(account, answer):
    """A reading that is safe to record. Anything that could cost money, or isn't ChatGPT Plus, is a stop."""
    name = f'codex-{account}'
    if answer.get('error') == 'login':
        raise batch.Stop(sign_in_again(account, 'the login is missing, damaged or can no longer be refreshed'))
    if answer.get('error'):
        raise batch.NoResult(f'{name}: plan and usage could not be read')
    if answer.get('type') != 'chatgpt':
        raise batch.Stop(f'{name} is not a ChatGPT login')
    main, others = answer.get('limits'), answer.get('others')
    if not isinstance(main, dict) or not isinstance(others, list) or not all(isinstance(row, dict) for row in others):
        raise batch.NoResult(f'{name}: plan and usage could not be read')
    if (answer.get('planType'), main.get('planType')) != ('plus', 'plus'):
        raise batch.Stop(f'{name} is not on ChatGPT Plus')
    # Only the main limit carries credits today. If another ever does, the same rule applies to it.
    for row in (main, *(row for row in others if row.get('credits') is not None)):
        if why := credits_left(row.get('credits')):
            raise batch.Stop(f'{name}: {why}')
    if any(row.get('spendLimit') is not False for row in (main, *others)):
        raise batch.Stop(f'{name} has a spending limit, so it may be able to spend')
    if not HASH.fullmatch(str(answer.get('account'))) or type(answer.get('refreshed')) is not bool:
        raise batch.NoResult(f'{name}: plan and usage could not be read')
    reading = dict(subscription=name, at=limits.utc(time.time()), account=answer['account'], plan='plus', credits=False,
                   refreshed=answer['refreshed'], token_expires=limits.utc(whole(answer.get('expires'), 'token expiry')),
                   five_hour=None, seven_day=None)
    windows = main.get('windows')
    for window in windows if isinstance(windows, list) else ():
        if window is None:
            continue
        minutes = window.get('windowDurationMins') if isinstance(window, dict) else None
        for key, length in WINDOWS.items():
            if type(minutes) is int and minutes * 60 == length:
                used = whole(window.get('usedPercent'), 'usage')
                if reading[key]:
                    raise batch.NoResult(f'{name}: usage is unreadable')
                reading[key] = dict(used=min(used, 100), reset=whole(window.get('resetsAt'), 'reset time'))
    return reading


def whole_login(account):
    """A label for what mounts a whole login volume. Two of these at once could each spend the one refresh token."""
    return f'org.gascity.codex.login={VOLUMES[account]}'


def read(account, *, refresh=True, login='home'):
    finish_containers(whole_login(account))  # One may be left from a killed command.
    return checked(account, ask('probe', login, 'refresh' if refresh else 'keep', network='bridge',
                                mounts=mount(VOLUMES[account], '/login'), label=('--label', whole_login(account))))


def epoch(stamp):
    """Seconds since 1970. ValueError for anything but a real UTC time."""
    if not isinstance(stamp, str) or not STAMP.fullmatch(stamp):
        raise ValueError('not a UTC time')
    return datetime.fromisoformat(stamp).timestamp()


def probe(run, seconds=0, *, refresh=True):
    """Read and refresh the account of this try. Every stop is saved before any caller can turn it into a retry."""
    account = run.current['account']
    if stop := run.data.get('account_stops', {}).get(str(account)):
        run.refuse(stop)
    try:
        reading = read(account, refresh=refresh)
    except batch.Stop as exc:
        run.refuse(str(exc))
    run.current.setdefault('usage', []).append(dict(reading=reading))
    run.current['account_hash'] = reading['account']
    known = run.data.setdefault('account_hashes', {}).setdefault(str(account), reading['account'])
    run.save()
    if known != reading['account']:
        run.refuse(f'codex-{account} is signed in to another ChatGPT account than earlier in this run')
    if epoch(reading['token_expires']) < time.time() + seconds:
        if not reading['refreshed']:  # OpenAI's login service didn't answer. A dead login is a stop above.
            raise batch.NoResult(f'codex-{account}: the login could not be refreshed just now')
        run.refuse(sign_in_again(account, f'a new token does not last the {seconds // 60} minutes the next call needs'))
    return reading


def subscription(run, seconds):
    """At the start of a step, and right before a launch."""
    week = probe(run, seconds)['seven_day'] or {}
    run.probed = True
    limits.reserve(run, week.get('used'), week.get('reset'))


def refused(run, record):
    """Codex itself refused this call at a limit. Save that first: only the reset comes from the next reading.

    If that reading is interrupted or killed, factory-run calls this again with the saved record.
    """
    run.current['rejection'] = record = dict(record, seen=record.get('seen') or limits.utc(time.time()))
    run.save()
    spent = []
    for delay in (10, 10, 0):
        try:
            reading = probe(run, refresh=False)
            # Percentages are whole points, so a spent window can read 99. They never count without the refusal.
            spent = [limits.checked_refusal(reading['subscription'], record, key, reading[key]['reset'], WINDOWS)
                     for key in WINDOWS if reading[key] and reading[key]['used'] >= 99]
            break
        except (batch.NoResult, OSError, subprocess.SubprocessError):
            time.sleep(delay)
    if spent and None not in spent:
        run.pause(max(spent, key=lambda limit: limit['reset']))
    # No reading, or no spent window in it: try again in a quarter of an hour. Twice without progress needs a person.
    run.pause(dict(provider=run.current['subscription'], kind='refusal', window='unknown', record=record,
                   reset=max(int(time.time()), int(epoch(record['seen'])) + 900)))


CALL_STOPS = {
    'model_rerouted': 'Codex answered with another model than GPT-6 Luna',
    'model_mismatch': 'the session record does not name GPT-6 Luna',
    'credential_leak': 'the output of a call contained a login value and was discarded',
}
# The reviewer and fix planner report these as no_result, which would buy a second try.
FINAL = {*CALL_STOPS, 'auth', 'invalid_profile'}


@contextmanager
def checked_calls(run):
    """Probe before every headless Codex call and read its refusal right after it.

    The planner makes up to four calls in one step and has no hook between them. It can't get one without a new image,
    so this wraps the one function that the planner, reviewer and fix planner all start a container with.
    """
    start = runner.run_container

    def call(command, name, stdout, stderr, timeout, **options):
        if runner.CODEX_EXEC not in command:
            return start(command, name, stdout, stderr, timeout, **options)  # A version or profile check.
        if not run.probed or epoch(run.current['usage'][-1]['reading']['token_expires']) < time.time() + timeout + MARGIN:
            probe(run, timeout + MARGIN)
        run.probed = False
        entry = dict(call=name, tokens=None)
        run.current['usage'].append(entry)
        run.save()
        failure = status = None
        try:
            status = start(command, name, stdout, stderr, timeout, **options)
        except (runner.Refused, KeyboardInterrupt) as exc:
            failure = exc
            # A failed `docker rm` is raised over the call's own refusal. The refusal decides what happens next. The
            # container is removed before the run settles, or at the next wake (remove_one_shots).
            if getattr(exc, 'reason', None) == 'cleanup_failed' and isinstance(exc.__context__, runner.Refused):
                failure = exc.__context__
        reason = getattr(failure, 'reason', None)
        if stdout.exists():  # Saved only once it is complete and holds no login value, whatever Docker did after that.
            stream = runner.read_codex_stream(stdout.read_bytes())
            result = stream['result'] or {}
            entry['tokens'] = runner.token_counts(result.get('usage'))
            run.save()
            try:
                runner.judge_codex(stream, int(result.get('type') == 'turn.failed') if failure else status)
            except runner.Refused as exc:
                if not failure:
                    reason = exc.reason  # The caller judges the same stream.
                elif exc.reason != 'no_result':
                    failure, reason = exc, exc.reason
        if reason == 'auth':
            run.refuse(sign_in_again(run.current['account'], 'Codex rejected the login'))
        if reason in CALL_STOPS:
            run.refuse(CALL_STOPS[reason])
        if reason == 'quota':
            refused(run, dict(codex_error_info=stream['error'], call=name))
        if failure:
            raise failure
        return status

    runner.run_container = call
    try:
        yield
    finally:
        runner.run_container = start


def sessions(command, city):
    """The workers' login, and their session files oldest first, reduced to fields that hold no text.

    The workers can write all of it. A session that can't be read keeps its place with no state, so that an older one
    is never taken for the newest.
    """
    try:
        result = command('docker', 'exec', city, 'python3', '-I', '-c', PROGRAM.read_text(), 'sessions', timeout=30, check=False)
    except subprocess.TimeoutExpired:
        raise limits.NoResult('the worker sessions could not be read in time') from None
    if result.returncode:
        raise limits.NoResult('cannot read the worker sessions')
    login, rows = None, []
    for line in result.stdout.splitlines():
        try:
            row = json.loads(line)
            if row['type'] == 'login':
                if row['state'] in ('missing', 'damaged') or row['state'] == 'valid' and HASH.fullmatch(row['account']):
                    login = dict(state=row['state'], account=row.get('account'))
                continue
            if not SESSION.fullmatch(row['id']) or not row['file'].endswith(row['id'] + '.jsonl'):
                raise ValueError
            epoch(row['started'])
            if row['at'] is not None or row['state'] in ('task_complete', 'turn_aborted'):
                epoch(row['at'])
            rows.append(dict(session=row['id'], started=row['started'], at=row['at'], state=row['state'] if row['state'] in
                             ('task_started', 'task_complete', 'turn_aborted') else None,
                             seat=row['cwd'] if row['cwd'] in SEATS else None,
                             requested=row['models'] == [[runner.CODEX_MODEL, 'medium']],
                             error=row['error'] if row['error'] in (None, REFUSED) else 'other'))
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            rows.append(dict.fromkeys(('session', 'started', 'at', 'state', 'seat', 'requested', 'error')))
    return login, rows


def explains(row, launched, status):
    """Did this launch's newest session end at the limit, and does the guard's state follow from that?"""
    markers = status.get('markers')
    if (not row['seat'] or not row['requested'] or (row['state'], row['error']) != ('task_complete', REFUSED)
            or not isinstance(markers, list) or len(markers) > 1):
        return False
    began, ended, now = epoch(row['started']), epoch(row['at']), time.time()
    # Docker's clock can be off by a little. Each launch has a new project, so no older session can be there.
    if not launched['dispatched'] - 60 <= began <= ended <= now + 60:
        return False
    if not markers:
        return True
    marker = markers[0]
    if not isinstance(marker, dict) or marker.get('cli') != 'codex':
        return False
    try:
        at, kind = epoch(marker.get('at')), marker.get('class')
    except ValueError:
        return False
    if marker.get('guard') == 'inflight':  # Still at its prompt: started before the session, not since.
        return marker.get('phase') == 'worker' and at <= began + 1
    # Gas City keeps ending a refused worker and starting another. In a batch step the guard allows two starts.
    return (marker.get('guard') == 'hold' and marker.get('reaped_all') is True and at >= int(ended)
            and (kind == 'relaunch_limit' or marker.get('phase') == 'worker'
                 and (kind == 'worker_wall_time_exceeded' or kind == 'cli_exit_failure' and marker.get('provider') == 'codex')))


def check_workers(run, launched, city, status, returncode, settled):
    """One poll of a batch. No answer about the workers' login is never a pass: NoResult, and it is asked again.

    returncode: 0 when the batch passed, 1 when it failed, 2 while it runs. wait() sorts out every other ending first.
    settled: the batch has ended or run out of time, so there is no next poll.
    """
    login, rows = sessions(batch.command, city)
    if login is None:
        raise batch.NoResult('the workers\' login could not be read')
    if login['state'] != 'valid':
        run.refuse({'missing': 'the workers\' login was removed', 'damaged': 'the workers\' login was damaged'}[login['state']])
    if login['account'] != launched['account_hash']:
        run.refuse('the workers\' login was changed to another account')
    newest = rows[-1] if rows else None
    if returncode == 0 or newest is None or newest['state'] in (None, 'task_started'):
        return
    if newest['error'] != REFUSED:
        run.limit_seen = False
        return
    if not explains(newest, launched, status):
        return
    # A worker can finish its bead and only then be refused. Look twice before giving up a batch that still runs.
    first, run.limit_seen = not run.limit_seen, True
    if not settled and status.get('guard') != 'hold' and (first or status.get('guard') == 'clear'):
        return
    refused(run, dict(codex_error_info=REFUSED, **{key: newest[key] for key in ('session', 'started', 'at')}))


def install_login(run, project):
    """Journal the copy before it is made, so that a kill can't leave one that nobody removes."""
    run.current['login_copy'] = True
    run.save()
    login = mount(VOLUMES[run.current['account']], '/from/auth.json', 'volume-subpath=run/auth.json', 'readonly')
    answer = ask('copy', mounts=[*login, *mount(project + '_city-home', '/to')])
    if answer != dict(copied=True):
        raise batch.NoResult('the login could not be copied into the factory')


def remove_login(record):
    """Take the login copy out of a factory's home volume, which outlives its container."""
    volume = record['project'] + '_city-home'
    try:
        batch.remove_one_shots(record)  # An interrupted copy must not finish after this.
        if volume in batch.docker('volume', 'ls', '-q').split() and (
                ask('remove', mounts=mount(volume, '/to')) != dict(removed=True)):
            raise batch.NoResult('files remain')
    except (batch.Stop, batch.NoResult, OSError, subprocess.SubprocessError) as exc:
        reason = exc if isinstance(exc, (batch.Stop, batch.NoResult)) else type(exc).__name__
        raise batch.NoResult(f"{record['directory']}: the login copy in {volume} could not be removed ({reason}); "
                             'the next resume or tick tries again') from None


def closing_reading(run):
    """What the last calls used. The step's result is already saved, so a failure only leaves the cost unknown."""
    account = run.current['account']
    try:
        run.current.setdefault('usage', []).append(dict(reading=read(account, refresh=False)))
        run.save()
    except batch.Stop as exc:  # This step made its calls before, so it keeps its result. probe() refuses the next one.
        run.data.setdefault('account_stops', {})[str(account)] = str(exc)
        run.save()
        print(f'STOP: {exc}. This run makes no further Codex call.', flush=True)
    except (batch.NoResult, OSError, subprocess.SubprocessError):
        print('Codex usage after this step could not be read.', flush=True)


def points(first, last, key):
    first, last = first[key], last[key]
    # An unused window's reset moves with the clock until its first call, so allow a few minutes.
    if not first or not last or abs(last['reset'] - first['reset']) > 600 or last['used'] < first['used']:
        return 'unavailable'
    return last['used'] - first['used']


def cost(tries):
    """Whole percentage points per account. Other sessions on the same account count too."""
    result = {}
    for name in sorted({t['subscription'] for t in tries}):
        rows = []
        for t in (t for t in tries if t['subscription'] == name):
            if t.get('waiting_for'):
                rows.append(dict(batch=True))
            rows += t.get('usage', [])
        readings = [row['reading'] for row in rows if 'reading' in row]
        complete = bool(rows) and 'reading' in rows[0] and 'reading' in rows[-1]
        result[name] = {label: points(readings[0], readings[-1], key) if complete else 'unavailable'
                        for label, key in (('week_points', 'seven_day'), ('five_hour_points', 'five_hour'))}
    return result


def describe(reading):
    def window(key):
        value = reading[key]
        return f"{value['used']}% (resets {limits.utc(value['reset'])})" if value else 'unknown'
    return f"plus, week {window('seven_day')}, 5-hour {window('five_hour')}, no credits"
