#!/usr/bin/env python3
"""Export one exact Catalog candidate as a standalone Git bundle; do not evaluate it."""
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
import uuid

# Permit only the adjacent trusted module when invoked with python -I.
sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from catalog import (  # noqa: E402
    IMAGE, PROXIES, SHA, STOP_SIGNALS, Refused, VerdictParser,
    bounded_output, defer_interrupts, interrupted,
)

LIMIT = 16 * 1024 * 1024
NAME = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]*')
PROJECT = re.compile(r'[a-z0-9][a-z0-9_-]*')
EXPORT = r'''
set -eu
export HOME=/tmp GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
base=$1
candidate=$2
objects=/source-objects
[ ! -L "$objects/info" ] && [ ! -e "$objects/info/alternates" ] &&
    [ ! -L "$objects/info/alternates" ] || exit 20
mkdir /tmp/repo
cd /tmp/repo
git init --bare --object-format=sha1 -q
# Never open the source Git config, refs, worktree metadata or hooks.
printf '%s\n' "$objects" > objects/info/alternates
for sha in "$base" "$candidate"; do
    [ "$(git cat-file -t "$sha")" = commit ] || exit 21
done
if git merge-base --is-ancestor "$base" "$candidate"; then
    :
else
    [ "$?" = 1 ] && exit 22
    exit 20
fi
git update-ref refs/heads/candidate "$candidate"
# No exclusions: the oracle imports into an empty repository.
exec git bundle create --quiet --version=2 - refs/heads/candidate
'''


def docker_json(docker, *args):
    rc, out, _ = bounded_output([*docker, *args], subprocess.DEVNULL, 15, 65536,
                                ('docker_timeout', 3), ('infra_error', 3))
    if rc:
        raise Refused('infra_error')
    return json.loads(out)


def volume_identity(docker, name, project):
    volume = docker_json(docker, 'volume', 'inspect', '--format', '{{json .}}', name)
    labels = volume.get('Labels') or {}
    if (volume.get('Name') != name or volume.get('Driver') != 'local'
            or volume.get('Scope') != 'local' or volume.get('Options')
            or not volume.get('CreatedAt')
            or labels.get('com.docker.compose.project', project) != project
            or labels.get('com.docker.compose.volume', 'city-data') != 'city-data'):
        raise Refused('invalid_source')
    return volume


def output_location(path):
    try:
        try:
            parent = path.parent.resolve(strict=True)
        except RuntimeError:
            # Older pathlib versions raise RuntimeError for a symlink cycle.
            raise Refused('invalid_output') from None
        info = parent.stat()
        checkout = Path(__file__).resolve().parents[2]
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
                or os.path.lexists(parent / path.name)
                or any(part.samefile(checkout) for part in (parent, *parent.parents))):
            raise Refused('invalid_output')
        return parent / path.name
    except OSError:
        raise Refused('invalid_output') from None


def export_bundle(docker, volume, base, candidate, check_source, receipt):
    name = f'gascity-export-{uuid.uuid4().hex}'
    command = [*docker, 'create', '--name', name, '--pull', 'never',
               '--label', f'org.gascity.export.pid={os.getpid()}',
               '--network', 'none', '--read-only', '--cap-drop', 'ALL',
               '--security-opt', 'no-new-privileges', '--user', '10001:10001',
               '--pids-limit', '64', '--memory', '512m', '--memory-swap', '512m', '--cpus', '1',
               '--tmpfs', '/tmp:rw,nosuid,nodev,noexec,size=32m,mode=1777', '--log-driver', 'none',
               '--mount', (f'type=volume,src={volume},dst=/source-objects,'
                           'volume-subpath=pilot/.git/objects,readonly,volume-nocopy'),
               '--entrypoint', '/bin/bash']
    for key in PROXIES:
        command.extend(['--env', f'{key}=', '--env', f'{key.lower()}='])
    command.extend([IMAGE, '-c', EXPORT, 'export', base, candidate])
    create_uncertain = True
    try:
        with defer_interrupts():
            try:
                subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=15, check=True, start_new_session=True)
            except subprocess.CalledProcessError:
                create_uncertain = False
                raise
            create_uncertain = False
        check_source()
        rc, bundle, _ = bounded_output([*docker, 'start', '-a', name], subprocess.DEVNULL, 45, LIMIT,
                                       ('export_timeout', 3), ('export_output_limit', 3))
        state = docker_json(docker, 'container', 'inspect', name, '--format', '{{json .State}}')
        if (state['Status'] != 'exited' or state['Error'] or state['OOMKilled']
                or state['ExitCode'] != rc):
            raise Refused('infra_error')
        if rc:
            raise Refused({20: 'invalid_source', 21: 'missing_commit', 22: 'not_descendant'}.get(rc, 'infra_error'))
        header = f'# v2 git bundle\n{candidate} refs/heads/candidate\n\nPACK'.encode('ascii')
        if not bundle.startswith(header):
            raise Refused('invalid_bundle')
        return bundle
    finally:
        with defer_interrupts():
            try:
                cleanup = subprocess.run([*docker, 'rm', '-f', name], capture_output=True,
                                         timeout=15, start_new_session=True)
                removed = not cleanup.returncode or (
                    not create_uncertain and b'No such container' in cleanup.stderr
                )
            except (OSError, subprocess.SubprocessError):
                removed = False
            if not removed:
                receipt['helper'] = name
                raise Refused('cleanup_failed')


def export(args, receipt):
    if not all(SHA.fullmatch(sha) for sha in (args.base, args.candidate)):
        raise Refused('invalid_sha')
    if args.base == args.candidate:
        raise Refused('no_change')
    if not NAME.fullmatch(args.context) or not PROJECT.fullmatch(args.project):
        raise Refused('invalid_source')
    path = output_location(args.output)
    docker = ['docker', '--context', args.context]
    volume = f'{args.project}_city-data'
    source = volume_identity(docker, volume, args.project)
    config = docker_json(docker, 'image', 'inspect', IMAGE, '--format', '{{json .Config}}')
    if config.get('Volumes'):
        raise Refused('invalid_source')
    def check_source():
        if volume_identity(docker, volume, args.project) != source:
            raise Refused('source_changed')

    receipt.update(context=args.context, volume=volume)
    bundle = export_bundle(docker, volume, args.base, args.candidate, check_source, receipt)
    check_source()
    metadata = dict(base=args.base, candidate=args.candidate, context=args.context,
                    project=args.project, volume=volume, volume_created_at=source['CreatedAt'],
                    bundle_bytes=len(bundle), bundle_sha256=hashlib.sha256(bundle).hexdigest())
    # Once linked, the destination belongs to the operator, even if staging cleanup fails.
    try:
        with tempfile.TemporaryDirectory(prefix='.gascity-export-', dir=path.parent) as tmp:
            staged = Path(tmp) / 'bundle'
            fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'wb') as handle:
                handle.write(bundle)
            with defer_interrupts():
                os.link(staged, path)
                receipt.update(metadata)
    except OSError:
        if 'bundle_sha256' not in receipt:
            raise Refused('invalid_output') from None
        receipt['staging_cleanup_failed'] = True


def main():
    parser = VerdictParser(description=__doc__)
    parser.add_argument('--context', default='desktop-linux')
    parser.add_argument('--project', default='gascity-factory-clean-v1')
    parser.add_argument('output', type=Path, help='new bundle path outside the checkout')
    parser.add_argument('base', help='trusted base commit SHA')
    parser.add_argument('candidate', help='terminal candidate commit SHA')
    receipt = {'schema': 1, 'image': IMAGE}

    def stop_before_commit(signum, frame):
        if 'bundle_sha256' not in receipt:
            interrupted(signum, frame)

    for sig in STOP_SIGNALS:
        signal.signal(sig, stop_before_commit)
    status, reason = 0, 'exported'
    try:
        export(parser.parse_args(), receipt)
    except Refused as exc:
        status, reason = exc.status, exc.reason
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        status, reason = 3, 'infra_error'
    print(json.dumps(dict(receipt, reason=reason), sort_keys=True))
    return status


if __name__ == '__main__':
    raise SystemExit(main())
