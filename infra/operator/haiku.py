"""Host-only login for one-shot Claude calls. The image pin is not part of the image."""
from contextvars import ContextVar
import os
import re
import selectors
import subprocess
import time

IMAGE = 'sha256:fe4dce0b6003b9c49ec666f0dfce446d23e93fc8074dfdbd1c189a29fcfc8464'  # haiku-pilot-v1, canaries passed January 2, 2027
TOKEN = 'CLAUDE_CODE_OAUTH_TOKEN'
SERVICE = 'gascity-factory-claude'
# The host operator can journal a failed call before the planner or reviewer reduces it to a reason.
observe_call = ContextVar('observe_call', default=None)


def check(image):
    for key in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', TOKEN, 'DOCKER_HOST'):
        if key in os.environ:
            raise ValueError(f'unset {key} before starting a Haiku run')
    if not IMAGE or not re.fullmatch('sha256:[0-9a-f]{64}', IMAGE):
        raise ValueError('set IMAGE in infra/operator/haiku.py to the qualified Haiku image ID')
    if image != IMAGE:
        raise ValueError('not the qualified Haiku image')


def create(command):
    """Only docker create receives the token, and only for the local pinned image."""
    # The login is the last Docker option, immediately before the image ID.
    check(command[command.index(TOKEN) + 1])
    if os.environ.get('DOCKER_CONTEXT') != 'desktop-linux':
        raise ValueError('Haiku requires DOCKER_CONTEXT=desktop-linux')
    endpoint = subprocess.run(['docker', 'context', 'inspect', 'desktop-linux', '--format',
                               '{{.Endpoints.docker.Host}}'], capture_output=True, timeout=30)
    if endpoint.returncode or not endpoint.stdout.startswith(b'unix:///'):
        raise ValueError('Docker context desktop-linux is not a local Unix socket')
    result = subprocess.run(['security', 'find-generic-password', '-a', os.environ.get('USER', ''), '-s', SERVICE, '-w'],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30)
    token = result.stdout.rstrip(b'\n')
    if result.returncode or not re.fullmatch(rb'[A-Za-z0-9_-]+', token) or token.startswith(b'sk-ant-api'):
        raise ValueError(f'cannot read a Claude setup token from Keychain item {SERVICE}')
    env = {**os.environ, TOKEN: token.decode('ascii'), 'DOCKER_CLI_HINTS': 'false'}
    result = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=60, start_new_session=True)
    if result.returncode:
        raise ValueError('could not create the Haiku container')
    return token


def capture(child, token, timeout, limits):
    """Bound both pipes in memory and reject a credential echo before writing any evidence."""
    deadline = time.monotonic() + timeout
    data = [bytearray(), bytearray()]
    with selectors.DefaultSelector() as streams, child.stdout, child.stderr:
        streams.register(child.stdout, selectors.EVENT_READ, 0)
        streams.register(child.stderr, selectors.EVENT_READ, 1)
        while streams.get_map():
            left = deadline - time.monotonic()
            if left <= 0 or not (ready := streams.select(left)):
                raise subprocess.TimeoutExpired(child.args, timeout)
            for key, _ in ready:
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    streams.unregister(key.fileobj)
                    continue
                data[key.data].extend(chunk)
                if len(data[key.data]) > limits[key.data]:
                    raise OverflowError
    child.wait(timeout=deadline - time.monotonic())
    if any(token in stream for stream in data):
        raise ValueError('Claude output contained the login; discarded')
    if observe := observe_call.get():
        observe(bytes(data[0]), child.returncode)
    return data
