"""Exercise the installed planner with a disposable login and only a loopback backend.

    python3 -B infra/tests/codex/planner.py IMAGE
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import uuid4

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))
from infra.planner import runner


def call(image, volume, work, echo=None):
    name = 'codex-planner-test-' + uuid4().hex
    command = runner.container_command(name, image, 'none', runner.cli_arguments(runner.CODEX_MODEL),
                                       login_volume=volume, entrypoint=runner.CODEX, prompt_file=work / 'prompt')
    # Start the backend in the same network-less container as the real call, under the CLI's own endpoint name. The
    # test trusts its certificate and turns off compression so the stub can inspect every tool and the prompt.
    start = '''set -eu
        python3 -I /stub.py planner &
        until test -e /tmp/ready; do sleep .1; done
        export SSL_CERT_FILE=/tmp/chatgpt.pem
        status=0; /usr/bin/python3 "$@" || status=$?
        test ! -e /tmp/redirected || { echo "the planted settings redirected the planner" >&2; exit 99; }
        exit "$status"'''
    command[command.index('--entrypoint') + 1] = '/bin/sh'
    index = command.index(image)
    command[index:index + 1] = ['--mount', runner.mount('type=bind', f'src={HERE}/stub.py', 'dst=/stub.py', 'readonly'),
                                image, '-c', start, '_']
    command[2:2] = ['--add-host', 'chatgpt.com:127.0.0.1']
    command[-1:-1] = ['-c', 'features.enable_request_compression=false']
    if echo:
        # A non-JWT marker proves the bridge checks the actual login, not just a pattern.
        command[command.index(runner.CODEX):] = ['/bin/sh', '-c', f'jq -r .tokens.id_token ~/.codex/auth.json >&{echo}']
    stdout, stderr = work / f'{name}.out', work / f'{name}.err'
    try:
        status = runner.run_container(command, name, stdout, stderr, 75)
    except runner.Refused as exc:
        if not echo or exc.reason != 'credential_leak' or stdout.exists() or stderr.exists():
            raise
        return
    assert not echo
    stream = runner.read_codex_stream(stdout.read_bytes())
    assert runner.judge_codex(stream, status) == 'OK'
    assert stream['result']['usage']['input_tokens'] == 15
    assert b'turn_context' not in stdout.read_bytes() and b'last_agent_message' not in stdout.read_bytes()


def main(image):
    volume = runner.docker('volume', 'create').decode().strip()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            (work / 'prompt').write_text('Reply OK. ' + 'large file ' * 14000 + 'end-of-code')
            (work / 'prompt').chmod(0o444)
            for fake in (False, True):
                login = subprocess.check_output([sys.executable, str(HERE / 'stub.py'), 'login'])
                if fake:
                    copy = json.loads(login)
                    copy['tokens']['id_token'] = 'non-jwt-marker'
                    login = json.dumps(copy).encode()
                subprocess.run(['docker', 'run', '--rm', '--network', 'none', '--pull', 'never', '--log-driver', 'none',
                                '-i', '--user', '0', '-v', f'{volume}:/copy', '--entrypoint', 'sh', image,
                                '-ec', 'mkdir -p /copy/run; cat > /copy/run/auth.json; chmod 600 /copy/run/auth.json; '
                                'chown 10001:10001 /copy/run/auth.json'], input=login, check=True, timeout=60)
                for echo in ((1, 2) if fake else (None,)):
                    call(image, volume, work, echo)
    finally:
        runner.docker('volume', 'rm', volume)
    print('PASS real Codex planner, stdin, no tools, no redirect by planted settings, checked login and credential echoes on both streams')


if __name__ == '__main__':
    main(sys.argv[1])
