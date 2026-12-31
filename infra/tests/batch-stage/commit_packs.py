"""Stand-in pack renderer for the batch-stage tests: the arguments it was given, as a pack.

It records each call in /tmp/pack-calls. /tmp/pack-mode, if there, changes what it does:
{"exit": N, "stderr": TEXT, "sleep": SECONDS, "pack": {FIELD: VALUE}, "digest": TEXT, "output": false}
The real renderer runs in test_planner_commit_packs.py, the gate canaries and pilot-run-v2-seed.sh.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time

INTERFACE_DRIFT_STATUS = 3


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('--run-mode', action='store_true', required=True)
    for name in ('--repo', '--commit', '--bead', '--role', '--run-id', '--spec', '--output'):
        parser.add_argument(name, required=True)
    parser.add_argument('--previous-attempt')
    parser.add_argument('plan')
    args = parser.parse_args()
    path = Path('/tmp/pack-mode')
    mode = json.loads(path.read_text()) if path.exists() else {}
    with Path('/tmp/pack-calls').open('a') as calls:
        calls.write(json.dumps(dict(vars(args), environment=dict(os.environ), umask=os.umask(0o077), pid=os.getpid(),
                                    scratch=sorted(os.listdir(Path(args.output).parent)))) + '\n')
    time.sleep(mode.get('sleep', 0))
    sys.stderr.write(mode.get('stderr', ''))
    if 'exit' in mode:
        sys.exit(mode['exit'])
    pack = {'bead_id': args.bead, 'role': args.role, 'run_id': args.run_id, 'parent_commit': args.commit,
            'plan_sha256': hashlib.sha256(Path(args.plan).read_bytes()).hexdigest()}
    if args.previous_attempt:
        pack['previous_attempt'] = json.loads(Path(args.previous_attempt).read_text())
    data = json.dumps({**pack, **mode.get('pack', {})}).encode()
    if mode.get('output', True):
        with open(args.output, 'xb') as out:
            out.write(data)
    print(json.dumps({'pack_sha256': mode.get('digest', hashlib.sha256(data).hexdigest())}))
