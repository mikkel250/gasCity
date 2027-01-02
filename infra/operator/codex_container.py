"""Runs only inside disposable containers of the pinned Codex image (see codex.py). Never prints a login value.

The login volume is /login: home/ holds the refreshable login, run/auth.json a copy without the refresh token and
new/ a login that codex-login has not accepted yet.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import selectors
import shutil
import signal
import subprocess
import sys
import time

CODEX = '/opt/codex/codex'
SETTINGS = ('cli_auth_credentials_store=file', 'check_for_update_on_startup=false', 'features.apps=false',
            'features.plugins=false', 'web_search=disabled')
LOGIN, SOURCE, TARGET = Path('/login'), Path('/from/auth.json'), Path('/to')  # Where codex.py mounts them.
SECONDS = 45  # For one probe. codex.py waits longer, so a refreshed login is always saved.


class Unusable(Exception):
    """The reason is a fixed word. Provider text never leaves the container."""


def environment(directory):
    return {'HOME': '/home/factory', 'PATH': '/usr/bin:/bin', 'CODEX_HOME': str(directory), 'TERM': os.environ.get('TERM', 'dumb')}


def arguments():
    return [arg for value in SETTINGS for arg in ('-c', value)]


def read_login(directory):
    try:
        login = json.loads((directory / 'auth.json').read_bytes())
        tokens = login['tokens']
        if (login.get('auth_mode') != 'chatgpt' or login.get('OPENAI_API_KEY') is not None
                or not all(isinstance(tokens[k], str) and tokens[k] for k in ('id_token', 'access_token', 'account_id'))
                or not isinstance(tokens['refresh_token'], str)):
            raise ValueError
        return login, tokens
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise Unusable('login') from None


def account(tokens):
    return hashlib.sha256(tokens['account_id'].encode()).hexdigest()[:12]


def expires(token):
    try:
        body = token.split('.')[1]
        value = json.loads(base64.urlsafe_b64decode(body + '=' * (-len(body) % 4)))['exp']
        if type(value) is int:
            return value
    except (ValueError, KeyError, IndexError, TypeError, RecursionError):
        pass
    raise Unusable('login')


def sync(fd):
    os.fsync(fd)
    os.close(fd)


def replace(directory, name, data):
    """Write one private file whole. directory is an open descriptor, so no link in its path is followed."""
    temporary = name + '.new'
    discard(directory, temporary)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    with os.fdopen(fd, 'wb') as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
    os.fsync(directory)


def discard(directory, name):
    try:
        os.unlink(name, dir_fd=directory)
    except FileNotFoundError:
        pass
    except OSError:  # Linux says EISDIR for a directory.
        shutil.rmtree(name, dir_fd=directory)


def open_directory(path, **options):
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, **options)


def publish(login, tokens):
    """The copy that model containers and workers get. It can't refresh the login."""
    copy = dict(auth_mode='chatgpt', OPENAI_API_KEY=None, last_refresh=login.get('last_refresh'),
                tokens=dict({k: tokens[k] for k in ('id_token', 'access_token', 'account_id')}, refresh_token=''))
    directory = open_directory(LOGIN / 'run')
    replace(directory, 'auth.json', json.dumps(copy).encode())
    os.close(directory)


def server(directory, requests):
    """Ask codex app-server over stdio. None of these methods starts a model turn."""
    child = subprocess.Popen([CODEX, 'app-server', '--strict-config', '--forced-login-method', 'chatgpt', *arguments()],
                             env=environment(directory), cwd='/tmp', stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL)
    deadline, buffer, answers = time.monotonic() + SECONDS, b'', []
    try:
        with selectors.DefaultSelector() as ready:
            ready.register(child.stdout, selectors.EVENT_READ)
            for number, (method, params) in enumerate(requests, 1):
                child.stdin.write(json.dumps(dict(id=number, method=method, params=params)).encode() + b'\n')
                child.stdin.flush()
                answer = None
                while answer is None:
                    line, newline, rest = buffer.partition(b'\n')
                    if newline:
                        buffer = rest
                        row = json.loads(line)
                        if row.get('id') == number and 'method' not in row:
                            answer = row
                        continue
                    if not ready.select(max(0, deadline - time.monotonic())):
                        raise Unusable('usage')
                    chunk = os.read(child.stdout.fileno(), 65536)
                    if not chunk or len(buffer) > 4 * 1024 * 1024:
                        raise Unusable('usage')
                    buffer += chunk
                answers.append(answer.get('result'))
                if method == 'initialize':
                    child.stdin.write(b'{"method":"initialized"}\n')
    except (OSError, ValueError, AttributeError, RecursionError):
        raise Unusable('usage') from None
    finally:
        child.stdin.close()
        try:
            child.wait(10)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
    return answers[1:]


def snapshot(value):
    if not isinstance(value, dict):
        raise Unusable('usage')

    def pick(part, keys):
        return {k: part.get(k) for k in keys} if isinstance(part, dict) else part

    return dict(planType=value.get('planType'), spendLimit=value.get('individualLimit') is not None,
                credits=pick(value.get('credits'), ('hasCredits', 'unlimited', 'balance')),
                windows=[pick(value.get(k), ('usedPercent', 'windowDurationMins', 'resetsAt'))
                         for k in ('primary', 'secondary')])


def probe(name, refresh):
    directory = LOGIN / name
    _, before = read_login(directory)
    found, usage = server(directory, [
        ('initialize', dict(clientInfo=dict(name='gascity', version='1'))),
        ('account/read', dict(refreshToken=refresh == 'refresh')),
        ('account/rateLimits/read', dict(excludeResetCreditDetails=True))])
    found = found.get('account') if isinstance(found, dict) else None
    login, tokens = read_login(directory)
    if account(tokens) != account(before):
        raise Unusable('login')
    if not isinstance(found, dict):  # The CLI drops the account only after a final answer that it can't refresh.
        raise Unusable('login')
    if name == 'home':
        publish(login, tokens)  # Even if usage can't be read, the copy must match the refreshed login.
    if not isinstance(usage, dict) or usage.get('accountId') not in (None, tokens['account_id']):
        raise Unusable('usage')
    others = usage.get('rateLimitsByLimitId') or {}
    return dict(account=account(tokens), expires=expires(tokens['access_token']), type=found.get('type'),
                refreshed=tokens['access_token'] != before['access_token'], planType=found.get('planType'),
                limits=snapshot(usage.get('rateLimits')),
                others=[snapshot(others[key]) for key in sorted(others) if key != 'codex'])


def forget():
    for path in (LOGIN / 'new').iterdir():
        shutil.rmtree(path) if path.is_dir() and not path.is_symlink() else path.unlink()
    return dict(forgotten=True)


def sign_in():
    forget()
    return subprocess.call([CODEX, 'login', '--device-auth', *arguments(), '-c', 'forced_login_method=chatgpt'],
                           env=environment(LOGIN / 'new'), cwd='/tmp')


def accept():
    """Replace the saved login. codex-login repeats this after a lost answer, so a login that has moved stays moved."""
    if (LOGIN / 'new/auth.json').exists():
        read_login(LOGIN / 'new')
        os.replace(LOGIN / 'new/auth.json', LOGIN / 'home/auth.json')
        for name in ('home', 'new'):
            sync(open_directory(LOGIN / name))
    login, tokens = read_login(LOGIN / 'home')
    publish(login, tokens)
    forget()
    return dict(account=account(tokens))


def copy():
    """Put the checked copy in a city's home. Workers can write there, so follow no link."""
    data = SOURCE.read_bytes()
    if json.loads(data)['tokens']['refresh_token'] != '':
        raise Unusable('login')
    home = open_directory(TARGET)
    try:
        os.mkdir('.codex', 0o700, dir_fd=home)
    except FileExistsError:
        pass
    directory = open_directory('.codex', dir_fd=home)
    replace(directory, 'auth.json', data)
    return dict(copied=True)


def remove():
    home = open_directory(TARGET)
    try:
        directory = open_directory('.codex', dir_fd=home)
    except FileNotFoundError:
        return dict(removed=True)
    except OSError:  # A link or a file where the directory was.
        discard(home, '.codex')
        os.fsync(home)
        return dict(removed=True)
    for name in os.listdir(directory):
        if name.startswith('auth.json'):  # Also what an interrupted copy or the CLI itself left beside it.
            discard(directory, name)
    os.fsync(directory)
    return dict(removed=not any(name.startswith('auth.json') for name in os.listdir(directory)))


def worker_login(directory):
    """Say what became of the workers' copy. Look again before calling it missing or damaged: a write may be half done."""
    for wait in (1, 1, 0):
        try:
            (directory / 'auth.json').read_bytes()
            return dict(type='login', state='valid', account=account(read_login(directory)[1]))
        except (FileNotFoundError, NotADirectoryError):
            state = 'missing'
        except OSError:
            state = 'unreadable'  # codex.py takes this for no answer, and asks again.
        except (Unusable, ValueError):
            state = 'damaged'
        time.sleep(wait)
    return dict(type='login', state=state)


def session(path):
    row = dict(type='session', file=path.name, models=[], state=None, at=None, error=None)
    with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as lines:
        for line in lines:
            if not line.endswith(b'\n'):
                break  # Still being written.
            event = json.loads(line)
            payload = event['payload']
            if event['type'] == 'session_meta':
                row.update({k: payload.get(k) for k in ('id', 'cwd')}, started=payload.get('timestamp'))
            elif event['type'] == 'turn_context':
                model = [payload.get('model'), payload.get('effort')]
                if model not in row['models']:
                    row['models'].append(model)
            elif event['type'] == 'event_msg' and payload.get('type') in ('task_started', 'task_complete', 'turn_aborted'):
                error = payload.get('error')
                row.update(state=payload['type'], at=event.get('timestamp'),
                           error=error.get('codex_error_info') if isinstance(error, dict) else None)
    if not isinstance(row['error'], (str, type(None))):
        row['error'] = 'other'
    return row


def sessions():
    """Run in the city itself: how each worker's last turn ended, and whose login the workers have."""
    home = Path.home() / '.codex'
    print(json.dumps(worker_login(home)))
    for path in sorted(home.glob('sessions/*/*/*/rollout-*.jsonl'), key=lambda path: path.name)[-20:]:
        try:
            if path.lstat().st_size > 64 * 1024 * 1024:
                raise ValueError
            row = session(path)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            row = dict(type='session', file=path.name)  # Unusable, but it keeps its place.
        print(json.dumps(row))


def main(action, *args):
    os.umask(0o077)
    if action == 'login':
        return sign_in()
    for stop in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(stop, signal.SIG_IGN)  # Ctrl-C on the host must not cut off a refresh.
    if action == 'sessions':
        return sessions()
    try:
        answer = {'probe': probe, 'accept': accept, 'copy': copy, 'remove': remove, 'forget': forget,
                  'identity': lambda: dict(account=account(read_login(LOGIN / 'home')[1]))}[action](*args)
    except Unusable as exc:
        answer = dict(error=str(exc))
    print(json.dumps(answer))
    return 0


if __name__ == '__main__':
    sys.exit(main(*sys.argv[1:]))
