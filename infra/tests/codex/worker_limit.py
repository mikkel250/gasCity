"""What a real Codex worker does at its limit under the real Gas City and guard, and whether factory-run sees it.

    python3 -B infra/tests/codex/worker_limit.py IMAGE [--claim] [--watch MINUTES]

One disposable container without a network. The CLI and guard are the image's own; a stub refuses every model call the way
the service does (--claim: only after the worker has taken its bead). --watch keeps printing the guard's state afterwards.
"""
import argparse
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch
from uuid import uuid4

HERE = Path(__file__).resolve().parent
sys.path[0] = str(HERE.parents[2])  # Not this directory: its planner.py hides infra/planner.
from infra.operator import batch_steps as batch, codex  # noqa: E402


def docker(*args, **kwargs):
    return subprocess.run(['docker', '--context', batch.CONTEXT, *args], check=True, capture_output=True, timeout=300, **kwargs).stdout.decode()


def claimed(inside):
    """Gas City's own record. The stub only knows that it sent the claim command."""
    beads = json.loads(docker(*inside, 'gc', 'bd', 'list', '--status', 'in_progress', '--limit', '0', '--json'))
    return [bead['id'] for bead in beads if bead.get('assignee')]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('image')
    parser.add_argument('--claim', action='store_true')
    parser.add_argument('--watch', type=int, default=0)
    args = parser.parse_args()
    project = 'codex-worker-limit-' + uuid4().hex[:8]  # Not a name that factory-run takes for a factory.
    city = project + '-city-1'
    inside = ('exec', '-w', '/factory/city', city)
    with tempfile.TemporaryDirectory() as temp:
        try:
            docker('run', '-d', '--init', '--name', city, '--pull', 'never', '--network', 'none', args.image)
            for _ in range(90):
                if subprocess.run(['docker', '--context', batch.CONTEXT, *inside, 'curl', '-fsS', '--max-time', '2',
                                   'http://127.0.0.1:8372/v0/city/first-factory/status'], capture_output=True).returncode == 0:
                    break
                time.sleep(2)
            docker('cp', str(HERE / 'stub.py'), city + ':/stub.py')
            login = subprocess.check_output([sys.executable, str(HERE / 'stub.py'), 'login'])
            docker('exec', '-i', city, 'sh', '-c', 'umask 077; cat > ~/.codex/auth.json', input=login)
            docker('exec', '--user', 'root', city, 'sh', '-ec', 'mkdir /opt/real; mv /opt/codex/codex /opt/real/; '
                   'echo 127.0.0.1 chatgpt.com >> /etc/hosts')
            docker('cp', str(HERE.parent / 'codex-pilot-fixture'), city + ':/opt/codex/codex')
            docker('exec', city, 'mkdir', '-p', '/tmp/lane-b')
            docker('exec', '-d', city, 'python3', '-I', '/stub.py', 'worker', 'claim-limit' if args.claim else 'limit')
            time.sleep(5)
            pilot = docker(*inside, 'pilot-run', 'prepare', '--task', 'help').strip()
            launched = dict(step='launch', outcome='pass', directory='launch.1', project=project, pilot=pilot, account=2,
                            account_hash=json.loads(docker('exec', city, 'python3', '-I', '-c', codex.PROGRAM.read_text(),
                                                           'sessions').splitlines()[0])['account'],
                            launched_at=batch.running_since(project), dispatched=int(time.time()),
                            profile='codex-pilot-v1', requested_model='gpt-6-luna')
            docker(*inside, 'pilot-run', 'launch', pilot)
            run = runpy.run_path(str(HERE.parents[2] / 'infra/operator/factory-run'))['Run'](
                Path(temp), dict(account=2, profile='codex-pilot-v1', tries=[launched]))
            run.current = dict(step='wait', outcome='running', waiting_for='launch', account=2, subscription='codex-2')
            run.tries.append(run.current)
            run.out, run.limit_seen = Path(temp), False  # Set by attempt().
            soon = int(time.time()) + 900
            reading = dict(subscription='codex-2', five_hour=dict(used=100, reset=soon), seven_day=dict(used=60, reset=soon))
            began, last = time.monotonic(), None
            with patch.object(codex, 'probe', lambda *_, **__: reading):  # The stub refuses, but reports no usage.
                while time.monotonic() - began < 600:
                    time.sleep(60)  # As between two polls of `pilot-run wait`.
                    try:
                        batch.wait_guard(run, subprocess.CompletedProcess((), 2, b'', b''))
                    except batch.Pause as exc:
                        beads = claimed(inside)
                        if bool(beads) != args.claim:
                            raise SystemExit(f'FAIL: the worker holds {beads or "no bead"}, {"with" if args.claim else "without"} --claim')
                        print(f'PASS paused after {time.monotonic() - began:.0f} s: {exc}', json.dumps(run.current['rejection']), flush=True)
                        break
                else:
                    raise SystemExit('FAIL: the refusal was not seen within ten minutes')
            while time.monotonic() - began < args.watch * 60:
                status = json.loads(docker('exec', city, batch.TOOLS + '/codex-guard', 'status'))
                _, rows = codex.sessions(batch.command, city)
                state = (status.get('guard'), status.get('class'), status.get('at'), len(rows), rows[-1]['state'], rows[-1]['error'])
                if state != last:
                    print(f'{time.monotonic() - began:.0f} s: guard {state[:3]}, {state[3]} session(s), newest {state[4:]}, '
                          f'explained: {codex.explains(rows[-1], launched, status)}', flush=True)
                    last = state
                time.sleep(15)
        finally:
            subprocess.run(['docker', '--context', batch.CONTEXT, 'rm', '-fv', city], capture_output=True)


if __name__ == '__main__':
    main()
