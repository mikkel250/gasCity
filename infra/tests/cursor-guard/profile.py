"""Stream a root-owned fixture profile to docker cp, independent of host UID."""
import argparse
import io
import json
from pathlib import Path
import sys
import tarfile

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--factory-owned', action='store_true', help='owned by the worker user, so untrusted')
parser.add_argument('--cli', choices=('cursor', 'claude', 'codex'), default='cursor')
parser.add_argument('--command', help='guard path the provider launches through (default: the CLI\'s own entry)')
parser.add_argument('--wall-time', default='3m')
args = parser.parse_args()
# The args and options of the committed profile, so the guard is tested with what it will read.
SOURCE = {'cursor': 'composer-pilot-v2', 'claude': 'haiku-pilot-v1', 'codex': 'codex-pilot-v1'}[args.cli]
provider = json.loads((Path(__file__).resolve().parents[3] / f'profiles/{SOURCE}.json').read_text())['provider']
command = args.command or f'/opt/factory/pilot-workflow/{args.cli}-guard'
content = json.dumps({'worker_wall_time': args.wall_time,
                      'provider': {**provider, 'command': command}}).encode() + b'\n'
with tarfile.open(fileobj=sys.stdout.buffer, mode='w|') as archive:
    directory = tarfile.TarInfo('profiles')
    directory.type = tarfile.DIRTYPE
    directory.mode = 0o755
    archive.addfile(directory)
    profile = tarfile.TarInfo('profiles/active.json')
    if args.factory_owned:
        profile.uid = 10001
    profile.size = len(content)
    archive.addfile(profile, io.BytesIO(content))
