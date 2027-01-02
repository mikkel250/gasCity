"""Run inside the disposable planner container. Only checked events and selected rollout fields leave it."""
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import sys
import time


AUTH, OVERFLOW, SECRET = 70, 71, 72
# A JWT or an API key, never the end of a word such as task-scheduler-config. In JSON a token can follow an escape such as
# \n, whose last character is a letter. Every key shape in use is longer than 20 characters and holds a digit.
TOKEN = re.compile(rb'(?:(?<![A-Za-z0-9])|(?<=\\[bfnrt])|(?<=\\u[0-9a-fA-F]{4}))'
                   rb'(?:eyJ[\w-]*\.[\w-]+\.[\w-]+|sk-(?=[\w-]*[0-9])[\w-]{20,})')
ASCII_ESCAPE = re.compile(rb'\\{1,2}u00([0-7][a-fA-F0-9])')


def capture(child, limits, timeout=None):
    """Drain both pipes concurrently. The host deadline also bounds the in-container invocation."""
    deadline = None if timeout is None else time.monotonic() + timeout
    data = [bytearray(), bytearray()]
    with selectors.DefaultSelector() as streams, child.stdout, child.stderr:
        streams.register(child.stdout, selectors.EVENT_READ, 0)
        streams.register(child.stderr, selectors.EVENT_READ, 1)
        while streams.get_map():
            left = None if deadline is None else deadline - time.monotonic()
            if (left is not None and left <= 0) or not (ready := streams.select(left)):
                raise subprocess.TimeoutExpired(child.args, timeout)
            for key, _ in ready:
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    streams.unregister(key.fileobj)
                data[key.data].extend(chunk)
                if len(data[key.data]) > limits[key.data]:
                    raise OverflowError
    child.wait(timeout=None if deadline is None else deadline - time.monotonic())
    return data


def login_tokens(path):
    login = json.loads(path.read_bytes())
    tokens = login.get('tokens') if isinstance(login, dict) else None
    if (not isinstance(tokens, dict) or login.get('auth_mode') != 'chatgpt' or login.get('OPENAI_API_KEY') is not None
            or tokens.get('refresh_token') != ''
            or not all(isinstance(tokens.get(key), str) and tokens[key] for key in ('id_token', 'access_token'))):
        raise ValueError
    return [tokens[key].encode() for key in ('access_token', 'id_token')]


def sensitive(streams, tokens=()):
    def contains(data):
        return TOKEN.search(data) or any(value in data for value in tokens)

    for data in streams:
        if contains(data):
            return True
        # The answer is itself JSON inside a JSON event. Check ASCII token characters even
        # when either serialization escapes them, before saving either representation.
        if b'\\u' in data and contains(ASCII_ESCAPE.sub(lambda match: bytes([int(match[1], 16)]), data)):
            return True
    return False


def summary(rows):
    contexts, completions = [], []
    for row in rows:
        payload = row['payload']
        if row['type'] == 'turn_context':
            contexts.append([payload.get('model'), payload.get('effort')])
        elif row['type'] == 'event_msg' and payload.get('type') == 'task_complete':
            completions.append(payload.get('error'))
    error = completions[0] if len(completions) == 1 else None
    return dict(type='gascity.session', contexts=contexts, completed=completions == [None],
                codex_error_info=error.get('codex_error_info') if isinstance(error, dict) else None)


def session(home):
    try:
        path, = (home / 'sessions').rglob('rollout-*.jsonl')
        if path.stat().st_size > 32 * 1024 * 1024:
            return summary([])
        with path.open('rb') as lines:
            return summary(json.loads(line) for line in lines)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return summary([])


def main():
    home = Path.home() / '.codex'
    login = home / 'auth.json'
    try:
        if os.access(login, os.W_OK):
            return AUTH
        tokens = login_tokens(login)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return AUTH
    env = {k: v for k, v in os.environ.items() if not k.startswith(('CODEX_', 'OPENAI_', 'CHATGPT_'))}
    with open('/planner/prompt.txt', 'rb') as prompt:
        child = subprocess.Popen(sys.argv[3:], env=env, stdin=prompt, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            stdout, stderr = capture(child, tuple(map(int, sys.argv[1:3])))
        except OverflowError:
            child.kill()
            child.wait()
            return OVERFLOW
    metadata = json.dumps(session(home)).encode() + b'\n'
    if sensitive((stdout, stderr, metadata), tokens):
        return SECRET
    sys.stdout.buffer.write(metadata)
    sys.stdout.buffer.write(stdout)
    sys.stderr.buffer.write(stderr)
    return child.returncode


if __name__ == '__main__':
    sys.exit(main())
