#!/usr/bin/env python3
"""The real codex-login, probe, login copy and reviewer call, with the image's own CLI and no network.

    python3 -B infra/tests/codex/login.py IMAGE

Disposable volumes only. A `docker` on PATH puts a loopback stand-in for chatgpt.com and auth.openai.com into the
containers that would use the network, trusted through their certificate file, so product commands run unchanged. Every login
value holds MARK, which may appear in no argument, environment, output or saved file.
"""
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import pty
import signal
import ssl
import subprocess
import sys
import time

MARK = 'MARKERVALUE'
STATE = Path('/state')
SERVE = ('python3 -I /login-test.py serve & until test -e /tmp/ready; do sleep .05; done; exec /usr/bin/python3 "$@"')


def token(account, number):
    def part(data):
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip('=')
    claims = dict(sub=MARK, email=f'{MARK}@example.invalid', exp=int(time.time()) + 864000, n=number)
    claims['https://api.openai.com/auth'] = dict(chatgpt_account_id=account, chatgpt_user_id='user', chatgpt_plan_type='plus')
    return f'{part(dict(alg="none"))}.{part(claims)}.{MARK}{number}'


class Stub(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, data, kind='application/json'):
        body = (data if isinstance(data, str) else json.dumps(data)).encode()
        self.send_response(status)
        self.send_header('Content-type', kind)
        self.send_header('Content-length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_one(self):
        case = json.loads((STATE / 'case.json').read_bytes())
        body = self.rfile.read(int(self.headers.get('content-length') or 0))
        with (STATE / 'requests').open('a') as log:
            print(self.command, self.headers['Host'], self.path.split('?')[0], file=log)
        if self.path.endswith('/deviceauth/usercode'):
            return self.reply(200, dict(device_auth_id='device', user_code='ABCD-1234', interval='1'))
        if self.path.endswith('/deviceauth/token'):
            return self.reply(200, dict(authorization_code='code', code_challenge='c', code_verifier='v'))
        if self.path == '/oauth/token':
            issued = STATE / 'issued.json'
            live = json.loads(issued.read_bytes()) if issued.exists() else {}
            if b'refresh_token' in body and b'authorization_code' not in body:
                old = json.loads(body)['refresh_token']
                if case.get('refresh') == 'down':
                    return self.reply(503, {})
                if case.get('refresh') == 'dead' or old not in live:
                    return self.reply(401, dict(error=dict(code='refresh_token_reused')))
                account = live.pop(old)  # A refresh token works once.
            else:
                account = case['account']
            number = int(time.time() * 1000)
            live[f'refresh-{MARK}-{number}'] = account
            issued.write_text(json.dumps(live))
            time.sleep(case.get('slow', 0))  # The old token is dead and the new one not saved yet.
            return self.reply(200, dict(id_token=token(account, number), access_token=token(account, number + 1),
                                        refresh_token=f'refresh-{MARK}-{number}'))
        if 'accounts/check' in self.path:
            return self.reply(200, dict(accounts=[dict(id=case['account'], name=MARK, account_routing_override='NO_CONSTRAINT',
                                                       workspace_backend_origin='https://chatgpt.com')]))
        if self.path.endswith('/wham/usage'):
            def window(used, seconds):
                return dict(used_percent=used, limit_window_seconds=seconds, reset_after_seconds=600, reset_at=int(time.time()) + 600)
            credits = dict(has_credits=False, unlimited=False, balance='0')
            return self.reply(200, dict(plan_type='plus', account_id=case['account'], user_id='user', credits=case.get('credits', credits),
                                        rate_limit=dict(allowed=True, limit_reached=False, primary_window=window(case.get('used', 12), 18000),
                                                        secondary_window=window(67, 604800))))
        if self.path.endswith('/responses') and self.command == 'POST':
            if case.get('used') == 100:
                return self.reply(429, dict(error=dict(type='usage_limit_reached', plan_type='plus', resets_at=int(time.time()) + 600)))
            message = dict(type='message', id='msg_1', role='assistant', status='completed', phase='final_answer',
                           content=[dict(type='output_text', text=case['answer'])])
            response = dict(id='resp_1', model='gpt-6-luna')
            rows = [dict(type='response.created', response=response), dict(type='response.output_item.done', item=message),
                    dict(type='response.completed', response=dict(**response, status='completed', output=[message],
                         usage=dict(input_tokens=15, output_tokens=2, total_tokens=17)))]
            return self.reply(200, ''.join(f'event: {row["type"]}\ndata: {json.dumps(row)}\n\n' for row in rows), 'text/event-stream')
        return self.reply(426 if self.headers.get('Upgrade') else 404, {})

    do_GET = do_POST = handle_one


def serve():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(STATE / 'cert.pem', STATE / 'key.pem')
    with ThreadingHTTPServer(('127.0.0.1', 443), Stub) as server:
        server.socket = context.wrap_socket(server.socket, server_side=True)
        Path('/tmp/ready').touch()
        server.serve_forever()


def shim(args):
    """Stand in for `docker`: log the whole command and environment, then take the network away."""
    state = Path(__file__).resolve().parent
    with (state / 'docker.log').open('a') as log:
        print(json.dumps([args, dict(os.environ)]), file=log)
    if args[0] in ('run', 'create') and 'bridge' in args and args[args.index('--entrypoint') + 1] == '/usr/bin/python3':
        args[args.index('bridge')] = 'none'
        args[args.index('--entrypoint') + 1] = '/bin/sh'
        image = next(i for i, arg in enumerate(args) if arg.startswith('sha256:'))
        args[image:image + 1] = [
            '--add-host', 'chatgpt.com:127.0.0.1', '--add-host', 'auth.openai.com:127.0.0.1', '--mount', f'type=bind,src={state},dst=/state',
            '--mount', f'type=bind,src={state}/login.py,dst=/login-test.py,readonly',
            '--mount', f'type=bind,src={state}/cert.pem,dst=/etc/ssl/certs/ca-certificates.crt,readonly', args[image], '-c', SERVE, '_']
    real, fault = (state / 'real-docker').read_text(), state / 'accept-fault'
    if args[-1] == 'accept' and fault.exists():
        kind = fault.read_text()
        fault.unlink()
        if kind == 'lost':  # The login is replaced, and codex-login never hears of it.
            subprocess.run([real, *args], check=True, stdout=subprocess.DEVNULL)
            sys.exit(125)
        args[args.index('--entrypoint') + 1] = '/bin/sh'
        image = next(i for i, arg in enumerate(args) if arg.startswith('sha256:'))
        args[image + 1:image + 1] = ['-c', 'sleep 3; exec /usr/bin/python3 "$@"', '_']
    os.execv(real, ['docker', *args])


class Checks:
    def __init__(self, image, work):
        sys.path[0] = self.root = str(Path(__file__).resolve().parents[3])  # Not this directory: its planner.py hides infra/planner.
        from infra.operator import codex
        from uuid import uuid4
        self.codex, self.work, self.state = codex, work, work / 'state'
        name = 'codex-login-test-' + uuid4().hex[:8]
        self.volumes = {1: name + '-1', 2: name + '-2'}
        self.city = name + '-city'
        codex.IMAGE, codex.VOLUMES = image, self.volumes
        self.home = work / 'home'
        for path in (self.state, self.home, work / 'bin'):
            path.mkdir()
        (self.home / '.docker').symlink_to(Path.home() / '.docker')
        import shutil
        (self.state / 'real-docker').write_text(shutil.which('docker'))
        shutil.copy(__file__, self.state / 'login.py')
        script = work / 'bin/docker'
        script.write_text(f'#!/bin/sh\nexec {sys.executable} -I {self.state}/login.py shim "$@"\n')
        script.chmod(0o755)
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2', '-subj', '/CN=chatgpt.com', '-addext',
                        'subjectAltName=DNS:chatgpt.com,DNS:auth.openai.com', '-addext', 'basicConstraints=critical,CA:FALSE', '-keyout',
                        str(self.state / 'key.pem'), '-out', str(self.state / 'cert.pem')], check=True, capture_output=True)
        os.environ.update(HOME=str(self.home), PATH=f'{work}/bin:{os.environ["PATH"]}', DOCKER_CONTEXT='desktop-linux')
        self.screens = []

    def case(self, account='acct-' + MARK + '-1', **case):
        (self.state / 'case.json').write_text(json.dumps(dict(case, account=account)))

    def start(self, *args):
        """The product script in its own terminal, with only the volume names changed."""
        code = (f'import runpy, sys; sys.path.insert(0, {self.root!r}); from infra.operator import codex; codex.VOLUMES = {self.volumes!r}; '
                f'codex.IMAGE = {self.codex.IMAGE!r}; sys.argv = ["codex-login", *{list(args)!r}]; '
                f'runpy.run_path({self.root!r} + "/infra/operator/codex-login", run_name="__main__")')
        pid, terminal = pty.fork()
        if not pid:
            os.execv(sys.executable, [sys.executable, '-B', '-c', code])
        return pid, terminal

    def finish(self, started, status=0):
        pid, terminal = started
        screen = b''
        while True:
            try:
                chunk = os.read(terminal, 65536)
            except OSError:
                break
            if not chunk:
                break
            screen += chunk
        code = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
        os.close(terminal)
        self.screens.append(screen)
        assert code == status, (code, screen.decode())
        return screen.decode()

    def login(self, *args, status=0):
        return self.finish(self.start(*args), status)

    def volume(self, name, script, *data):
        return subprocess.run(['docker', 'run', '--rm', '--pull', 'never', '--network', 'none', '--user', '10001', '--mount',
                               f'type=volume,src={name},dst=/v', '--entrypoint', 'sh', self.codex.IMAGE, '-ec', script], check=True,
                              capture_output=True, timeout=60).stdout.decode()

    def auth(self, account, part='home'):
        return json.loads(self.volume(self.volumes[account], f'cat /v/{part}/auth.json'))

    def sign_in(self):
        self.case()
        screen = self.login('1')
        last = screen.strip().splitlines()[-1]
        assert last.startswith('account 1: plus, week 67% (resets ') and last.endswith('no credits'), screen
        assert '5-hour 12%' in last and 'ABCD-1234' in screen
        saved, copy = self.auth(1), self.auth(1, 'run')
        assert saved['tokens']['refresh_token'] and copy['tokens']['refresh_token'] == ''
        assert copy['tokens']['access_token'] == saved['tokens']['access_token'] and copy['OPENAI_API_KEY'] is None
        listing = self.volume(self.volumes[1], 'stat -c "%a %u %n" /v/home/auth.json /v/run/auth.json; ls -A /v/new')
        assert listing.split() == ['600', '10001', '/v/home/auth.json', '600', '10001', '/v/run/auth.json'], listing
        print('PASS sign in')

    def refusals(self):
        self.case()
        assert 'same ChatGPT account' in self.login('2', status=1)
        assert self.volume(self.volumes[2], 'ls -A /v/home /v/run /v/new').split() == ['/v/home:', '/v/new:', '/v/run:']
        before = self.auth(1)
        for credits in (dict(has_credits=True, unlimited=False, balance='5'), dict(has_credits=False, unlimited=True), None):
            self.case(account='acct-' + MARK + '-3', credits=credits)
            assert 'credit' in self.login('1', status=1)
            assert self.auth(1) == before
        done = subprocess.run([sys.executable, '-B', self.root + '/infra/operator/codex-login', '1'], capture_output=True, text=True)
        assert done.returncode == 1 and 'your own Terminal' in done.stderr, done
        self.case(account='acct-' + MARK + '-2')
        self.login('2')
        assert self.auth(2)['tokens']['account_id'] != before['tokens']['account_id']
        self.case(account='acct-' + MARK + '-4')
        self.login('1')  # Running it again replaces the login.
        assert self.auth(1)['tokens']['account_id'].endswith('-4')
        print('PASS refused sign-ins change nothing; another sign-in replaces')

    def interrupted(self):
        fault = self.state / 'accept-fault'
        self.case(account='acct-' + MARK + '-5')
        fault.write_text('slow')
        started = self.start('1')
        while fault.exists():
            time.sleep(.1)
        time.sleep(1)
        os.killpg(started[0], signal.SIGINT)
        assert 'stopped; the new login is saved' in self.finish(started, 1)
        assert self.auth(1)['tokens']['account_id'].endswith('-5') and self.auth(1, 'run')['tokens']['account_id'].endswith('-5')
        self.case(account='acct-' + MARK + '-4')
        fault.write_text('lost')
        self.login('1')
        assert self.auth(1)['tokens']['account_id'].endswith('-4') and not fault.exists()
        print('PASS a sign-in that is interrupted or loses its answer while it replaces a login finishes, and says so')

    def probes(self):
        self.case(account='acct-' + MARK + '-4')
        (self.state / 'requests').unlink()
        before = self.auth(1)['tokens']
        self.login('1', '--check')
        after = self.auth(1)['tokens']
        assert before['refresh_token'] != after['refresh_token'] and self.auth(1, 'run')['tokens']['access_token'] == after['access_token']
        paths = {line.split()[2] for line in (self.state / 'requests').read_text().splitlines()}
        assert paths <= {'/oauth/token', '/backend-api/wham/usage', '/backend-api/wham/accounts/check', '/backend-api/codex/models',
                         '/backend-api/wham/statsig/bootstrap'}, paths
        assert '/backend-api/wham/usage' in paths
        self.case(account='acct-' + MARK + '-4', refresh='down')
        self.login('1', '--check')
        assert self.auth(1)['tokens'] == after
        # Interrupted or killed after OpenAI has spent the old token: the container still saves the new one.
        for stop in (signal.SIGINT, signal.SIGKILL):
            self.case(account='acct-' + MARK + '-4', slow=4)
            (self.state / 'requests').unlink()
            started = self.start('1', '--check')
            while not (self.state / 'requests').exists() or '/oauth/token' not in (self.state / 'requests').read_text():
                time.sleep(.1)
            os.killpg(started[0], stop)
            self.finish(started, {signal.SIGINT: 1}.get(stop, -stop))
            self.login('1', '--check')
        self.case(account='acct-' + MARK + '-4', refresh='dead')
        assert 'run infra/operator/codex-login 1 again' in self.login('1', '--check', status=1)
        self.case(account='acct-' + MARK + '-4')
        self.login('1', '--check')
        print('PASS probes refresh without a model call and survive interruption')

    def run(self, **record):
        """Just enough of factory-run's Run for the product functions below."""
        from types import SimpleNamespace
        from infra.operator import factory_limits as limits
        import runpy
        run = object.__new__(runpy.run_path(self.root + '/infra/operator/factory-run')['Run'])
        run.__dict__.update(SimpleNamespace(data={}, tries=[], provider='codex', stops={}, probed=False, save=lambda: None,
                                            current=dict(account=1, subscription='codex-1', outcome='running', **record)).__dict__)
        run.tries.append(run.current)
        return run, limits

    def copies(self):
        codex, home = self.codex, self.city + '_city-home'
        run, limits = self.run(project=self.city, directory='launch.1', step='launch', pid=os.getpid())
        plant = 'echo untouched > /v/victim; rm -rf /v/.codex; '
        subprocess.run(['docker', 'run', '--rm', '--network', 'none', '--user', '0', '--mount', f'type=volume,src={home},dst=/v',
                        '--entrypoint', 'chown', codex.IMAGE, '10001', '/v'], check=True, capture_output=True)
        self.volume(home, plant + 'mkdir /v/.codex; ln -s /v/victim /v/.codex/auth.json; ln -s /v/victim /v/.codex/auth.json.new')
        codex.install_login(run, self.city)
        listing = self.volume(home, 'cat /v/victim; stat -c "%F %a %u" /v/.codex/auth.json; ls -A /v/.codex; cat /v/.codex/auth.json')
        assert listing.startswith('untouched\nregular file 600 10001\nauth.json\n'), listing[:200]
        assert json.loads(listing.splitlines()[-1]) == self.auth(1, 'run')
        self.volume(home, 'ln -s /v/victim /v/.codex/auth.json.lock; mkdir /v/.codex/auth.json.new')
        codex.remove_login(run.current)
        assert self.volume(home, 'cat /v/victim; ls -A /v/.codex') == 'untouched\n'
        # A worker that swapped the whole directory for a link gets no login, and the link goes.
        self.volume(home, plant + 'mkdir /v/elsewhere; ln -s /v/elsewhere /v/.codex')
        try:
            codex.install_login(run, self.city)
            raise AssertionError('followed a link')
        except limits.NoResult:
            pass
        codex.remove_login(run.current)
        assert self.volume(home, 'ls -A /v/elsewhere; test ! -L /v/.codex') == ''
        subprocess.run(['docker', 'volume', 'rm', home], check=True, capture_output=True)
        codex.remove_login(run.current)  # Already gone, and not created again.
        assert home not in subprocess.run(['docker', 'volume', 'ls', '-q'], capture_output=True, text=True).stdout
        print('PASS login copies follow no link and are removed')

    def reviewer(self):
        from infra.planner import runner
        from infra.reviewer import packet, review
        from infra.tests.reviewer import fixture
        packet.write_packets(self.work / 'packets', packet.build(*fixture.write_inputs(self.work / 'inputs')))
        arguments = ['--image', self.codex.IMAGE, '--login-volume', self.volumes[1], '--model', runner.CODEX_MODEL, '--reported-model',
                     runner.CODEX_MODEL, '--timeout', '90', '--no-repro']
        for name, used in (('answered', 12), ('refused', 100)):
            self.case(account='acct-' + MARK + '-4', answer=json.dumps(fixture.answer()), used=used)
            run, limits = self.run()
            with self.codex.checked_calls(run):
                record, _ = review.run([*arguments, '--output', str(self.work / name), str(self.work / 'packets/packet.json')])
            if used == 12:
                assert (record['status'], record['verdict']) == ('reviewed', 'no_changes_requested'), record
                assert [list(row) for row in run.current['usage']] == [['reading'], ['call', 'tokens']]
                assert run.current['usage'][1]['tokens']['input_tokens'] == 15
            else:
                assert record['status'] == 'review_failed' and record['verdict'] is None, record
                limit = run.current['limit']
                assert (limit['kind'], limit['window'], limit['record']['codex_error_info']) == ('refusal', 'five_hour', 'usage_limit_exceeded')
            (self.work / (name + '.json')).write_text(json.dumps(run.current))
        print('PASS the reviewer on the real CLI: an answer with its tokens, and a limit that pauses')

    def secrets(self):
        assert MARK in json.dumps(self.auth(1))
        for name in ('docker.log',):
            assert MARK not in (self.state / name).read_text(), name
        assert MARK.encode() not in b''.join(self.screens), 'on screen'
        for path in self.work.rglob('*'):
            if path.is_file() and self.state not in path.parents and self.home not in path.parents:
                assert MARK.encode() not in path.read_bytes(), path
        for path in (self.home / '.local').rglob('*'):
            assert path.is_dir() or MARK.encode() not in path.read_bytes(), path
        print('PASS no login value in arguments, environment, screens or files')


def main(image):
    import tempfile
    with tempfile.TemporaryDirectory() as temp:
        checks = Checks(image, Path(temp).resolve())
        try:
            for step in (checks.sign_in, checks.refusals, checks.interrupted, checks.probes, checks.copies, checks.reviewer, checks.secrets):
                step()
        finally:
            for volume in (*checks.volumes.values(), checks.city + '_city-home'):
                subprocess.run(['docker', 'volume', 'rm', '-f', volume], capture_output=True)


if __name__ == '__main__':
    if sys.argv[1] == 'serve':
        serve()
    elif sys.argv[1] == 'shim':
        shim(sys.argv[2:])
    else:
        main(sys.argv[1])
