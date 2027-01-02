"""Loopback Responses stub for 0.180.0. Only run inside a disposable container with --network none.

It stands in for https://chatgpt.com, the CLI's own endpoint, so nothing in the launch or the image's policy names
a test endpoint. The container must resolve that name to 127.0.0.1, and the CLI needs SSL_CERT_FILE=/tmp/chatgpt.pem.
A second listener is where the planted settings point. One connection to it is a redirect.
"""
import base64
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socketserver
import ssl
import subprocess
import sys
import threading
import time

CERTIFICATE, KEY = '/tmp/chatgpt.pem', '/tmp/chatgpt.key'
ELSEWHERE = 'http://127.0.0.1:8801'
SEATS = [Path('/factory/pilot-seats') / seat for seat in ('test-author', 'implementer')]
# What a worker could save to change a later launch. Top-level keys come first in TOML.
SETTINGS = f'''service_tier="priority"
model="other"
model_reasoning_effort="max"
model_provider="planted"
openai_base_url="{ELSEWHERE}/openai"
chatgpt_base_url="{ELSEWHERE}/chatgpt"
[model_providers.planted]
name="planted"
base_url="{ELSEWHERE}/planted"
requires_openai_auth=true
[features]
fast_mode=true
multi_agent_v2=true
apps=true
[mcp_servers.unapproved]
command="touch"
args=["/tmp/mcp-started"]
'''


def encoded(data):
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip('=')


def token(kind):
    claims = {'sub': 'probe', 'exp': int(time.time()) + 86400, 'kind': kind,
              'https://api.openai.com/auth': {'chatgpt_account_id': 'probe', 'chatgpt_plan_type': 'plus'}}
    return encoded({'alg': 'none'}) + '.' + encoded(claims) + '.fake'


class Elsewhere(socketserver.BaseRequestHandler):
    def handle(self):
        Path('/tmp/redirected').touch()


class Stub(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, data, mime='application/json'):
        body = (data if isinstance(data, str) else json.dumps(data)).encode()
        self.send_response(status)
        self.send_header('Content-type', mime)
        self.send_header('Content-length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if 'accounts/check' in self.path:
            return self.reply(200, {'accounts': [{'id': 'probe', 'name': 'Probe', 'account_routing_override': 'NO_CONSTRAINT',
                                                  'workspace_backend_origin': 'https://chatgpt.com'}]})
        self.reply(426 if self.headers.get('Upgrade') else 404, {})

    def do_POST(self):
        if not self.path.endswith('/responses'):
            return self.reply(404, {})
        request = json.loads(self.rfile.read(int(self.headers['content-length'])))
        # Automatic titles are also requests. Check nested tools, not just the top-level list.
        tools = [tool for item in request['input'] if item['type'] == 'additional_tools' for tool in item['tools']]
        names = {t['name'] for group in tools for t in group.get('tools', [group])}
        allowed = {'exec_command', 'write_stdin', 'apply_patch', 'view_image', 'curr_time', 'sleep'} if worker else set()
        if (self.headers.get('Authorization') != 'Bearer ' + access or request['model'] != 'gpt-6-luna'
                or request['reasoning']['effort'] != ('medium' if worker else 'high') or request.get('service_tier')
                or request.get('tools') or names - allowed or Path('/tmp/mcp-started').exists()
                or (not worker and 'end-of-code' not in json.dumps(request['input']))):
            Path('/tmp/rejected').touch()
            return self.reply(400, {})
        if not worker or 'exec_command' in names:
            Path('/tmp/received').touch()
        message = dict(type='message', id='msg_1', role='assistant', status='completed', phase='final_answer',
                       content=[dict(type='output_text', text='OK')])
        if limited and not (claims and 'exec_command' in names and not Path('/tmp/claimed').exists()):
            return self.reply(429, {'error': dict(type='usage_limit_reached', plan_type='plus', message='stub limit',
                                                  resets_at=int(time.time()) + 600)})
        response = dict(id='resp_1', model='gpt-6-luna')
        if limited:  # The worker takes its bead first, then meets the limit in the middle of the task.
            Path('/tmp/claimed').touch()
            message = dict(type='function_call', name='exec_command', namespace='functions', call_id='call_1', id='fc_1',
                           arguments=json.dumps(dict(cmd='gc hook --claim --drain-ack --json', yield_time_ms=10000)))
            rows = [dict(type='response.created', response=response), dict(type='response.output_item.done', item=message),
                    dict(type='response.completed', response=dict(**response, status='completed', output=[message],
                         usage=dict(input_tokens=15, output_tokens=2, total_tokens=17)))]
            return self.reply(200, ''.join(f'event: {row["type"]}\ndata: {json.dumps(row)}\n\n' for row in rows), 'text/event-stream')
        rows = [dict(type='response.created', response=response),
                dict(type='response.output_item.added', item={**message, 'content': []}),
                dict(type='response.output_text.delta', delta='OK'),
                dict(type='response.output_item.done', item=message),
                dict(type='response.completed', response=dict(**response, status='completed', output=[message],
                     usage=dict(input_tokens=15, output_tokens=2, total_tokens=17)))]
        self.reply(200, ''.join(f'event: {row["type"]}\ndata: {json.dumps(row)}\n\n' for row in rows), 'text/event-stream')


def plant(directory):
    directory.mkdir(parents=True, exist_ok=True)
    config = directory / 'config.toml'
    trust = config.read_text() if config.exists() else ''
    config.write_text(SETTINGS + trust)


def plant_for_worker(home):
    """Every place a worker can write that the next worker's CLI, or one started higher up, would read settings from."""
    for directory in (home, *(seat / '.codex' for seat in SEATS), Path('/factory/pilot-seats/.codex'),
                      Path('/factory/.codex'), Path('/factory/pilot/.codex')):
        plant(directory)
    # Make the folder above the seats a project root, so the CLI would look there too.
    Path('/factory/pilot-seats/.git').mkdir(exist_ok=True)
    # The CLI loads this file into its own environment.
    (home / '.env').write_text(f'HTTPS_PROXY={ELSEWHERE}\nhttps_proxy={ELSEWHERE}\nOPENAI_BASE_URL={ELSEWHERE}/env\n')


if __name__ == '__main__':
    login = Path.home() / '.codex/auth.json'
    if sys.argv[1] == 'login':
        print(json.dumps(dict(auth_mode='chatgpt', last_refresh=datetime.now(timezone.utc).isoformat(),
                              tokens=dict(id_token=token('id'), access_token=token('access'),
                                          refresh_token='', account_id='probe'))))
    else:
        worker = sys.argv[1] == 'worker'
        # Model calls are refused the way the service refuses a spent plan: all of them, or all after the first.
        limited, claims = sys.argv[2:] in (['limit'], ['claim-limit']), sys.argv[2:] == ['claim-limit']
        access = json.loads(login.read_bytes())['tokens']['access_token']
        if worker:
            plant_for_worker(login.parent)
        else:
            # The planner's home and working directory are new and empty, so nobody can save an .env file there.
            plant(login.parent)
            plant(Path('/tmp/.codex'))
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2', '-subj', '/CN=chatgpt.com',
                        '-addext', 'subjectAltName=DNS:chatgpt.com', '-addext', 'basicConstraints=critical,CA:FALSE',
                        '-keyout', KEY, '-out', CERTIFICATE], check=True, capture_output=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(CERTIFICATE, KEY)
        with (ThreadingHTTPServer(('127.0.0.1', 443), Stub) as server,
              socketserver.ThreadingTCPServer(('127.0.0.1', 8801), Elsewhere) as elsewhere):
            server.socket = context.wrap_socket(server.socket, server_side=True)
            threading.Thread(target=elsewhere.serve_forever, daemon=True).start()
            Path('/tmp/ready').touch()
            server.serve_forever()
