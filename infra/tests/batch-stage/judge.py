"""Stand-in judging module for the batch-stage tests. Never decides anything itself.

It records each request in /tmp/judge-calls and answers as /tmp/judge-mode says:
{"result": "pass" | "quality" | "infrastructure", "check": ..., "exit": N, "sleep": SECONDS,
 "commands": VALUE, "change": {FIELD: VALUE}, "raw": TEXT}
A green verdict has the commands of a complete comparison unless the mode names others.
batch-stage also imports it for the command sets. The spec of the test runs is not CATALOG_SPEC, so they are the ones
with the fixed set.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import sys
import time
from types import SimpleNamespace

EXIT = {'pass': 0, 'quality': 10, 'infrastructure': 3}
COMMAND_SETS = {'catalog': 'stand-in-catalog', 'stockroom': 'stand-in'}
STOCKROOM_CALLS = ('first', 'second', 'third')
preflight = SimpleNamespace(CATALOG='catalog', STOCKROOM='stockroom', CATALOG_SPEC=Path(__file__))


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('--git-dir', required=True)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--spec', type=Path, required=True)
    parser.add_argument('--bead', required=True)
    parser.add_argument('--stage', choices=('red', 'green'), required=True)
    parser.add_argument('--parent', required=True)
    parser.add_argument('--test-commit')
    parser.add_argument('--commit', required=True)
    parser.add_argument('--seed', type=int, required=True)
    request = parser.parse_args()
    mode = json.loads(Path('/tmp/judge-mode').read_text())
    with Path('/tmp/judge-calls').open('a') as out:
        out.write(json.dumps(dict(vars(request), plan=str(request.plan), spec=str(request.spec), pid=os.getpid(), sid=os.getsid(0),
                                  environment=sorted(os.environ))) + '\n')

    def stopped(_signum, _frame):
        Path('/tmp/judge-stopped').write_text(str(os.getpid()))
        sys.exit(3)

    signal.signal(signal.SIGTERM, stopped)
    time.sleep(mode.get('sleep', 0))
    if 'raw' in mode:
        sys.stdout.write(mode['raw'])
        sys.exit(mode.get('exit', 0))
    result = mode['result']
    verdict = {'schema': 1, 'stage': request.stage, 'bead': request.bead, 'parent': request.parent,
               'commit': request.commit, 'seed': request.seed, 'result': result,
               'check': mode.get('check', f'{request.stage}:pass'), 'reason': mode.get('reason', 'stand-in reason'),
               'plan_sha256': hashlib.sha256(request.plan.read_bytes()).hexdigest(), 'seconds': 0.0}
    if request.test_commit is not None:
        verdict['test_commit'] = request.test_commit
    if request.stage == 'green':
        verdict['commands'] = {'set': 'stand-in', 'compared': 3, 'complete': True}
    if 'commands' in mode:
        verdict['commands'] = mode['commands']
    if result != 'pass':
        verdict['detail'] = mode.get('detail', '')
    verdict.update(mode.get('change', {}))
    print(json.dumps(verdict, sort_keys=True), flush=True)
    sys.exit(mode.get('exit', EXIT[result]))


if __name__ == '__main__':
    main()
