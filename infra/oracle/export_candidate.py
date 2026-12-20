#!/usr/bin/env python3
"""Export an exact Catalog candidate from a verified, private city-data snapshot."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tarfile
import tempfile
import uuid
import zlib

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from catalog import (  # noqa: E402
    IMAGE, PROXIES, SHA, STOP_SIGNALS, Refused, VerdictParser,
    bounded_output, defer_interrupts, interrupted, open_regular,
)

BUNDLE_LIMIT = 16 * 1024 * 1024
SNAPSHOT_LIMIT = 256 * 1024 * 1024
EXPANDED_LIMIT = 1024 * 1024 * 1024
OBJECT_LIMIT = 24 * 1024 * 1024
NAME = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]*')
DIGEST = re.compile(r'[0-9a-f]{64}')
OBJECTS = 'pilot/.git/objects'
PARENTS = {'pilot', 'pilot/.git', OBJECTS}
OBJECT_FILE = re.compile(r'(?:[0-9a-f]{2}/[0-9a-f]{38}|pack/pack-[0-9a-f]{40}\.(?:pack|idx))')
OBJECT_DIR = re.compile(r'(?:[0-9a-f]{2}|pack|info)')
IGNORED_METADATA = re.compile(r'(?:info/(?:packs|commit-graph)|pack/pack-[0-9a-f]{40}\.(?:rev|bitmap|keep|mtimes))')
EXPORT = r'''
set -eu
export HOME=/tmp GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_NO_REPLACE_OBJECTS=1
base=$1
candidate=$2
mkdir /tmp/source /tmp/repo
tar -xf - -C /tmp/source
cd /tmp/repo
git init --bare --object-format=sha1 -q
# The input tar has only regular object files, never repository config or refs.
printf '/tmp/source\n' > objects/info/alternates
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
bundle=/tmp/candidate.bundle
git bundle create --quiet --version=2 "$bundle" refs/heads/candidate || exit 23
[ "$(stat -c %s "$bundle")" -le "$3" ] || exit 24
# Check the exact outgoing pack without source alternates or unreachable objects.
git init --bare --object-format=sha1 -q /tmp/verify
cd /tmp/verify
git bundle unbundle "$bundle" >/dev/null 2>&1 || exit 23
git fsck --strict --no-reflogs --no-dangling "$candidate" >/dev/null 2>&1 || exit 23
exec /bin/cat "$bundle"
'''


class ExpandedSnapshot:
    def __init__(self, stream):
        self.stream = stream
        self.remaining = EXPANDED_LIMIT

    def read(self, size):
        data = self.stream.read(min(size, self.remaining + 1))
        self.remaining -= len(data)
        if self.remaining < 0:
            raise Refused('snapshot_limit')
        return data


class StrictTarInfo(tarfile.TarInfo):
    @classmethod
    def fromtarfile(cls, archive):
        try:
            return super().fromtarfile(archive)
        except (tarfile.InvalidHeaderError, tarfile.EmptyHeaderError, tarfile.TruncatedHeaderError) as exc:
            # TarFile.next otherwise treats a bad header after the first member as EOF.
            raise tarfile.ReadError('invalid snapshot tar header') from exc


def objects_from_snapshot(path, digest, destination, destination_dir):
    try:
        with open_regular(path) as handle, tempfile.TemporaryFile(dir=destination_dir) as verified:
            info = os.fstat(handle.fileno())
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise Refused('invalid_snapshot')
            if info.st_size > SNAPSHOT_LIMIT:
                raise Refused('snapshot_limit')
            remaining = SNAPSHOT_LIMIT
            checksum = hashlib.sha256()
            while chunk := handle.read(min(1024 * 1024, remaining + 1)):
                remaining -= len(chunk)
                if remaining < 0:
                    raise Refused('snapshot_limit')
                checksum.update(chunk)
                verified.write(chunk)
            if checksum.hexdigest() != digest:
                raise Refused('snapshot_hash_mismatch')
            verified.seek(0)
            filter_objects(verified, destination)
        destination.seek(0)
    except (OSError, EOFError, ValueError, OverflowError, RecursionError, tarfile.TarError, zlib.error):
        raise Refused('invalid_snapshot') from None


def filter_objects(verified, destination):
    seen = set()
    size = 0
    with gzip.GzipFile(fileobj=verified) as expanded, tarfile.open(fileobj=destination, mode='w|') as out:
        source = ExpandedSnapshot(expanded)
        with tarfile.open(fileobj=source, mode='r|', tarinfo=StrictTarInfo) as archive:
            for entry in archive:
                if entry.size < 0:
                    raise Refused('invalid_snapshot')
                name = entry.name.removeprefix('./')
                if name == '.':
                    continue
                if any(part in ('', '.', '..') for part in name.split('/')):
                    raise Refused('invalid_snapshot')
                if name not in PARENTS and not name.startswith(OBJECTS + '/'):
                    continue
                if name in seen:
                    raise Refused('invalid_snapshot')
                seen.add(name)
                if name in PARENTS:
                    if not entry.isdir():
                        raise Refused('invalid_snapshot')
                    continue
                relative = name[len(OBJECTS) + 1:]
                if entry.isdir() and OBJECT_DIR.fullmatch(relative):
                    continue
                regular = entry.type in (tarfile.REGTYPE, tarfile.AREGTYPE) and entry.sparse is None
                if regular and IGNORED_METADATA.fullmatch(relative):
                    continue
                if not regular or not OBJECT_FILE.fullmatch(relative) or entry.size <= 0:
                    raise Refused('invalid_snapshot')
                size += entry.size + 512
                if size > OBJECT_LIMIT:
                    raise Refused('snapshot_limit')
                clean = tarfile.TarInfo(relative)
                clean.size = entry.size
                clean.mode = 0o600
                with archive.extractfile(entry) as data:
                    out.addfile(clean, data)
            # TarFile stops at the first zero block. Require the second one,
            # then consume only zero padding through the checked gzip trailer.
            end = bytes(tarfile.BLOCKSIZE)
            if archive.fileobj.read(len(end)) != end:
                raise Refused('invalid_snapshot')
            while padding := archive.fileobj.read(65536):
                if padding.strip(b'\0'):
                    raise Refused('invalid_snapshot')
    if not size:
        raise Refused('invalid_snapshot')


def docker_json(docker, *args):
    rc, out, _ = bounded_output([*docker, *args], subprocess.DEVNULL, 15, 65536,
                                ('docker_timeout', 3), ('infra_error', 3))
    if rc:
        raise Refused('infra_error')
    return json.loads(out)


def output_location(path):
    try:
        parent = path.parent.resolve(strict=True)
        info = parent.stat()
        checkout = Path(__file__).resolve().parents[2]
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
                or os.path.lexists(parent / path.name)
                or any(part.samefile(checkout) for part in (parent, *parent.parents))):
            raise Refused('invalid_output')
        # A private leaf is insufficient if another user can swap an ancestor.
        for ancestor in parent.parents:
            entry = ancestor.stat()
            if (entry.st_uid not in (0, os.getuid())
                    or entry.st_mode & 0o022 and not entry.st_mode & stat.S_ISVTX):
                raise Refused('invalid_output')
        return parent / path.name
    except (OSError, RuntimeError):
        raise Refused('invalid_output') from None


def export_bundle(docker, source, base, candidate, receipt):
    name = f'gascity-export-{uuid.uuid4().hex}'
    command = [*docker, 'create', '-i', '--name', name, '--pull', 'never',
               '--label', f'org.gascity.export.pid={os.getpid()}',
               '--network', 'none', '--read-only', '--cap-drop', 'ALL',
               '--security-opt', 'no-new-privileges', '--user', '10001:10001',
               '--pids-limit', '64', '--memory', '512m', '--memory-swap', '512m', '--cpus', '1',
               '--tmpfs', '/tmp:rw,nosuid,nodev,noexec,size=96m,mode=1777', '--log-driver', 'none',
               '--entrypoint', '/bin/bash']
    for key in PROXIES:
        command.extend(['--env', f'{key}=', '--env', f'{key.lower()}='])
    command.extend([IMAGE, '-c', EXPORT, 'export', base, candidate, str(BUNDLE_LIMIT)])
    create_uncertain = True
    try:
        with defer_interrupts():
            subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=15, check=True, start_new_session=True)
            create_uncertain = False
        if docker_json(docker, 'container', 'inspect', name, '--format', '{{json .Mounts}}') != []:
            raise Refused('invalid_sandbox')
        rc, bundle, _ = bounded_output([*docker, 'start', '-ai', name], source, 45, BUNDLE_LIMIT,
                                       ('export_timeout', 3), ('export_output_limit', 3))
        state = docker_json(docker, 'container', 'inspect', name, '--format', '{{json .State}}')
        if (state['Status'] != 'exited' or state['Error'] or state['OOMKilled']
                or state['ExitCode'] != rc):
            raise Refused('infra_error')
        if rc:
            raise Refused({21: 'missing_commit', 22: 'not_descendant', 23: 'corrupt_objects',
                           24: 'export_output_limit'}.get(rc, 'infra_error'))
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
    if not NAME.fullmatch(args.context) or not DIGEST.fullmatch(args.snapshot_sha256):
        raise Refused('invalid_arguments')
    path = output_location(args.output)
    docker = ['docker', '--context', args.context]
    receipt.update(context=args.context, snapshot_sha256=args.snapshot_sha256)
    with tempfile.TemporaryFile(dir=path.parent) as source:
        objects_from_snapshot(args.snapshot, args.snapshot_sha256, source, path.parent)
        config = docker_json(docker, 'image', 'inspect', IMAGE, '--format', '{{json .Config}}')
        if config.get('Volumes'):
            raise Refused('invalid_sandbox')
        bundle = export_bundle(docker, source, args.base, args.candidate, receipt)
    metadata = dict(base=args.base, candidate=args.candidate,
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
    parser.add_argument('--snapshot-sha256', required=True, help='city-data archive digest from the verified manifest')
    parser.add_argument('snapshot', type=Path, help='private city-data.tar.gz from an existing snapshot')
    parser.add_argument('output', type=Path, help='new bundle path outside the checkout')
    parser.add_argument('base', help='trusted base commit SHA')
    parser.add_argument('candidate', help='terminal candidate commit SHA')
    receipt = {'schema': 2, 'image': IMAGE}

    def stop_before_commit(signum, frame):
        if not {'bundle_sha256', 'helper'} & receipt.keys():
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
