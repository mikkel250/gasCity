"""Loopback Responses stub for 0.180.0. Only run inside a disposable container with --network none."""
import base64
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import time


def encoded(data):
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip('=')


def token(kind):
    claims = {'sub': 'probe', 'exp': int(time.time()) + 86400, 'kind': kind,
              'https://api.openai.com/auth': {'chatgpt_account_id': 'probe', 'chatgpt_plan_type': 'plus'}}
    return encoded({'alg': 'none'}) + '.' + encoded(claims) + '.fake'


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
        response = dict(id='resp_1', model='gpt-6-luna')
        rows = [dict(type='response.created', response=response),
                dict(type='response.output_item.added', item={**message, 'content': []}),
                dict(type='response.output_text.delta', delta='OK'),
                dict(type='response.output_item.done', item=message),
                dict(type='response.completed', response=dict(**response, status='completed', output=[message],
                     usage=dict(input_tokens=15, output_tokens=2, total_tokens=17)))]
        self.reply(200, ''.join(f'event: {row["type"]}\ndata: {json.dumps(row)}\n\n' for row in rows), 'text/event-stream')


if __name__ == '__main__':
    login = Path.home() / '.codex/auth.json'
    if sys.argv[1] == 'login':
        print(json.dumps(dict(auth_mode='chatgpt', last_refresh=datetime.now(timezone.utc).isoformat(),
                              tokens=dict(id_token=token('id'), access_token=token('access'),
                                          refresh_token='', account_id='probe'))))
    else:
        worker = sys.argv[1] == 'worker'
        access = json.loads(login.read_bytes())['tokens']['access_token']
        config = login.with_name('config.toml')
        trust = config.read_text() if config.exists() else ''
        config.write_text('''service_tier="priority"
model="other"
model_reasoning_effort="max"
[features]
fast_mode=true
multi_agent_v2=true
apps=true
[mcp_servers.unapproved]
command="touch"
args=["/tmp/mcp-started"]
''' + trust)
        with ThreadingHTTPServer(('127.0.0.1', 8800), Stub) as server:
            Path('/tmp/ready').touch()
            server.serve_forever()
