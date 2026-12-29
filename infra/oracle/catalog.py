#!/usr/bin/env python3
"""Evaluate an exported Catalog Git bundle outside the factory."""
import argparse
from contextlib import contextmanager
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import tempfile
import time
import uuid

IMAGE = 'golang:1.27.3-bookworm@sha256:dc0963f32053e4bc451d24d87e3892d42d01021b61f093e98eb95c0352bb84b0'
SHA = re.compile(r'[0-9a-f]{40}')
SUITE_LIMIT = 128 * 1024
STREAM_LIMIT = 65536
PROXIES = ('HTTP_PROXY', 'HTTPS_PROXY', 'FTP_PROXY', 'ALL_PROXY', 'NO_PROXY')
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)

# No Git configuration, checkout, hooks or attributes from the bundle are used.
# An archive is only made after checking the commit and every tree entry.
BUILD = r'''
set -eu
export HOME=/tmp GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
base=$1
candidate=$2
target=$3
mkdir /tmp/repo /tmp/src
git init --bare --object-format=sha1 -q /tmp/repo
cd /tmp/repo
head -c 16777217 > /tmp/candidate.bundle
[ "$(wc -c < /tmp/candidate.bundle)" -le 16777216 ] || exit 20
git bundle unbundle /tmp/candidate.bundle >/dev/null 2>&1 || exit 20
for sha in "$base" "$candidate"; do
    [ "$(git rev-parse --verify "$sha^{commit}" 2>/dev/null)" = "$sha" ] || exit 21
done
git fsck --strict --no-reflogs --no-dangling "$candidate" >/dev/null 2>&1 || exit 20
if git merge-base --is-ancestor "$base" "$candidate"; then
    :
else
    [ "$?" = 1 ] && exit 22
    exit 20
fi
[ "$(git rev-parse "$candidate^{tree}")" != "$(git rev-parse "$base^{tree}")" ] || exit 23
tree=$(git rev-parse "$target^{tree}")
# ls-tree quotes unfamiliar bytes unless asked for NULs. Use the NUL form
# and examine raw names in bash so even names with newlines are checked.
git ls-tree -r -z "$tree" > /tmp/paths
program=
while IFS= read -r -d '' entry; do
    meta=${entry%%$'\t'*}
    path=${entry#*$'\t'}
    case "$meta" in
        '100644 blob '*|'100755 blob '*) ;;
        *) exit 24 ;;
    esac
    case "/$path" in
        */.gitattributes) exit 24 ;;
    esac
    case "$path" in
        */*|*_test.go) ;;
        *.go) program=1 ;;
    esac
done < /tmp/paths
printf '%s\n' "$tree" >&2
[ -n "$program" ] || exit 26
git archive --format=tar "$tree" > /tmp/source.tar
tar -xf /tmp/source.tar -C /tmp/src
cd /tmp/src
export GOTOOLCHAIN=local GOENV=off GOWORK=off GOPROXY=off GOSUMDB=off CGO_ENABLED=0 GOFLAGS=
go build -mod=readonly -trimpath -buildvcs=false -o /tmp/catalog . >/dev/null 2>&1 || exit 25
# A library also builds, but to an archive that exec would hand to a shell.
[ "$(head -c 4 /tmp/catalog)" = $'\177ELF' ] || exit 25
sha256sum < /tmp/catalog | head -c 64
exec head -c 16777217 /tmp/catalog
'''
# Case input goes over stdin, which also keeps it out of Docker's persisted
# container configuration. Both directions carry a SHA-256, so input or output
# that Docker cut short or added to is an infrastructure failure, never an
# answer from the program. The digest is not a defense against the program,
# which controls its own output anyway.
PROBE = r'''
set -eu
IFS= read -r -N 64 digest
cat > /tmp/in
[ "$(sha256sum < /tmp/in)" = "$digest  -" ]
exec 3< /tmp/in
IFS= read -r -d '' -u 3 count
args=()
for ((i = 0; i < count; i++)); do
    IFS= read -r -d '' -u 3 arg
    args+=("$arg")
done
status=0
# The file size limit (KiB) is above the output limit, so an overrun still shows.
cat <&3 | (
    ulimit -f 128
    exec timeout --kill-after=1s 3s /catalog "${args[@]}" 3<&-
) > /tmp/out 2> /tmp/err || status=$?
{
    printf '%s %s %s\n' "$status" "$(stat -c %s /tmp/out)" "$(stat -c %s /tmp/err)"
    head -c 65537 /tmp/out
    head -c 65537 /tmp/err
} > /tmp/result
sha256sum < /tmp/result | head -c 64
cat /tmp/result
'''
BUILD_FAILURES = {
    20: ('invalid_bundle', 3), 21: ('sha_mismatch', 3),
    22: ('not_descendant', 3), 23: ('no_change', 3),
    24: ('unsupported_tree', 3), 25: ('build_failed', 1),
    26: ('build_failed', 1),
}
NO_PROGRAM = 26
# Reported reason when cases fail in different ways: the first listed here, so
# the verdict does not depend on case order. Only a mismatch is a wrong answer
# from a program that ran to completion. The others can depend on the host, so
# they fail a candidate but do not show that the base fails the suite.
CASE_FAILURES = ('case_mismatch', 'case_output_limit', 'case_timeout',
                 'case_out_of_memory', 'case_killed', 'case_not_started')


class Refused(Exception):
    def __init__(self, reason, status=3):
        self.reason = reason
        self.status = status


class VerdictParser(argparse.ArgumentParser):
    def error(self, _message):
        raise Refused('invalid_arguments')


@contextmanager
def defer_interrupts():
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def open_regular(path):
    # Avoid hanging on a FIFO or following a final-component symlink.
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    handle = os.fdopen(fd, 'rb')
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        handle.close()
        raise ValueError('not a regular file')
    return handle


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate field')
    return result


def suite_cases(path, approved_sha256):
    try:
        checkout = Path(__file__).resolve().parents[2]
        # Compare directory identity, not spelling (e.g. case-folded APFS).
        if any(parent.samefile(checkout) for parent in path.resolve(strict=True).parents):
            raise ValueError('suite belongs outside the repository')
        with open_regular(path) as handle:
            metadata = os.fstat(handle.fileno())
            if metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
                raise ValueError('suite must be private to the operator')
            raw = handle.read(SUITE_LIMIT + 1)
        if len(raw) > SUITE_LIMIT:
            raise ValueError('suite too large')
        if hashlib.sha256(raw).hexdigest() != approved_sha256:
            raise Refused('suite_mismatch')
        cases = json.loads(raw.decode(), object_pairs_hook=unique_object)
        if not isinstance(cases, list) or not 1 <= len(cases) <= 24:
            raise ValueError('wrong case count')
        for case in cases:
            if not isinstance(case, dict) or set(case) != {'args', 'stdin', 'exit', 'stdout', 'stderr'}:
                raise ValueError('wrong fields')
            args = case['args']
            if (not isinstance(args, list) or len(args) > 16
                    or any(not isinstance(arg, str) or '\0' in arg or len(arg.encode()) > 1024 for arg in args)):
                raise ValueError('invalid arguments')
            if type(case['exit']) is not int or case['exit'] not in (0, 1, 2):
                raise ValueError('invalid exit')
            for stream in ('stdin', 'stdout', 'stderr'):
                if not isinstance(case[stream], str):
                    raise ValueError('invalid stream')
                case[stream] = case[stream].encode()
                if len(case[stream]) > STREAM_LIMIT:
                    raise ValueError('stream too large')
    except (ValueError, OSError, RecursionError):
        raise Refused('invalid_suite') from None
    return cases


def bounded_output(command, stdin, seconds, limit, timeout_reason, limit_reason, shared_limit=False):
    # Read both streams concurrently; communicate() would buffer without a bound.
    # `limit` applies to each stream, or with `shared_limit` to the two together.
    with subprocess.Popen(command, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
        try:
            deadline = time.monotonic() + seconds
            buffers = {child.stdout: bytearray(), child.stderr: bytearray()}
            with selectors.DefaultSelector() as selector:
                for stream in buffers:
                    selector.register(stream, selectors.EVENT_READ)
                while selector.get_map():
                    wait = deadline - time.monotonic()
                    if wait <= 0 or not (ready := selector.select(wait)):
                        raise Refused(*timeout_reason)
                    for key, _ in ready:
                        stream = key.fileobj
                        chunk = os.read(stream.fileno(), 65536)
                        if not chunk:
                            selector.unregister(stream)
                            continue
                        data = buffers[stream]
                        held = sum(map(len, buffers.values())) if shared_limit else len(data)
                        if held + len(chunk) > limit:
                            raise Refused(*limit_reason)
                        data.extend(chunk)
            try:
                status = child.wait(timeout=max(0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                raise Refused(*timeout_reason) from None
            return status, bytes(buffers[child.stdout]), bytes(buffers[child.stderr])
        finally:
            if child.poll() is None:
                child.kill()


def case_output(framed):
    digest, body = framed[:64], framed[64:]
    if hashlib.sha256(body).hexdigest().encode() != digest:
        raise Refused('infra_error')
    header, _, streams = body.partition(b'\n')
    try:
        status, stdout, stderr = map(int, header.split())
    except ValueError:
        raise Refused('infra_error') from None
    if max(stdout, stderr) > STREAM_LIMIT:
        raise Refused('case_output_limit', 1)
    if status == 124:
        raise Refused('case_timeout', 1)
    if status > 128:  # ended by a signal
        raise Refused('case_killed', 1)
    if status in (125, 126, 127):  # timeout(1) could not run the program
        raise Refused('case_not_started', 1)
    if len(streams) != stdout + stderr:
        raise Refused('infra_error')
    return status, streams[:stdout], streams[stdout:]


def sandbox(stdin, entrypoint, args, *, binary=None, deadline=None):
    name = f'gascity-oracle-{uuid.uuid4().hex}'

    def left(seconds):
        # A caller with a deadline of its own, on time.monotonic(), gets what is left of it if that is less.
        if deadline is None:
            return seconds
        if (remaining := deadline - time.monotonic()) <= 0:
            raise Refused('docker_timeout')
        return min(seconds, remaining)

    command = [
        'docker', 'create', '-i', '--name', name, '--pull', 'never',
        '--label', f'org.gascity.oracle.pid={os.getpid()}',
        '--network', 'none', '--read-only', '--cap-drop', 'ALL',
        '--security-opt', 'no-new-privileges', '--user', '65534:65534',
        '--pids-limit', '128', '--memory', '512m', '--memory-swap', '512m', '--cpus', '1',
        '--tmpfs', '/tmp:rw,nosuid,nodev,noexec,size=256m,mode=1777', '--log-driver', 'none',
        '--entrypoint', entrypoint,
    ]
    # Docker otherwise injects proxies from the operator's client config.
    for key in PROXIES:
        command.extend(['--env', f'{key}=', '--env', f'{key.lower()}='])
    if binary is not None:
        mount = io.StringIO()
        csv.writer(mount, lineterminator='').writerow(
            ['type=bind', f'src={binary}', 'dst=/catalog', 'readonly'],
        )
        command.extend(['--mount', mount.getvalue()])
    command.extend([IMAGE, *args])
    create_seconds = left(15)  # before anything is asked of Docker, so that nothing needs removing
    try:
        # Finish the create request before handling a stop signal, so cleanup
        # can see the resulting container even if the operator interrupted us.
        with defer_interrupts():
            subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           check=True, timeout=create_seconds, start_new_session=True)
        output = bounded_output(['docker', 'start', '-ai', name], stdin, left(90 if binary is None else 20),
                                16 * 1024 * 1024 + 64 if binary is None else 2 * STREAM_LIMIT + 1024,
                                ('build_timeout', 3) if binary is None else ('docker_timeout', 3),
                                ('build_output_limit', 3) if binary is None else ('infra_error', 3))
        # Do not count a Docker client failure as a candidate exit code.
        state = subprocess.check_output(
            ['docker', 'inspect', '--format', '{{json .State}}', name], stderr=subprocess.DEVNULL, timeout=left(15),
        )
        state = json.loads(state)
        if state['Status'] != 'exited' or state['Error'] or state['ExitCode'] != output[0]:
            raise Refused('infra_error')
        if binary is not None:
            if state['OOMKilled']:
                raise Refused('case_out_of_memory', 1)
            if output[0]:  # the probe itself failed
                raise Refused('infra_error')
            # Anything on stderr is from the Docker client, not the program.
            return case_output(output[1])
        return output
    finally:
        # A timeout terminates only the attached Docker client. Explicitly
        # remove the container before honoring another stop signal.
        unremoved = False
        try:
            with defer_interrupts():
                try:
                    cleanup = subprocess.run(['docker', 'rm', '-f', name], capture_output=True,
                                             timeout=15, start_new_session=True)
                    if cleanup.returncode and b'No such container' not in cleanup.stderr:
                        raise Refused('cleanup_failed')
                except (Refused, subprocess.TimeoutExpired):
                    unremoved = deadline is not None
                    raise
        finally:
            # For a caller with a deadline, that the container may remain is the answer: also when
            # the removal did not end, and whatever stop signal waited for it and is handled as
            # the block above ends.
            if unremoved:
                raise Refused('cleanup_failed')


def build(bundle, base, candidate, target, *, deadline=None):
    os.lseek(bundle.fileno(), 0, os.SEEK_SET)
    status, program, metadata = sandbox(
        bundle, '/bin/bash', ['-c', BUILD, 'build', base, candidate, target], deadline=deadline)
    if status == 0:
        # As for case output: a damaged transfer is not the program's fault.
        digest, program = program[:64], program[64:]
        if hashlib.sha256(program).hexdigest().encode() != digest:
            raise Refused('infra_error')
    tree = metadata.decode('ascii', errors='replace').rstrip('\n')
    return status, program, tree if SHA.fullmatch(tree) else None


def run_suite(cases, program):
    # Return one reason per failed case. Always run every case: stopping at a
    # failure would turn the reported count into that case's index.
    failures = []
    with tempfile.TemporaryDirectory(prefix='gascity-oracle-') as scratch:
        binary = Path(scratch).resolve() / 'catalog'
        binary.write_bytes(program)
        # The parent dir remains private; the container's unprivileged user
        # gets only this executable through the exact read-only bind mount.
        binary.chmod(0o555)
        for case in cases:
            with tempfile.TemporaryFile() as stdin:
                fields = [str(len(case['args'])), *case['args']]
                body = b''.join(field.encode() + b'\0' for field in fields) + case['stdin']
                stdin.write(hashlib.sha256(body).hexdigest().encode() + body)
                stdin.seek(0)
                try:
                    actual = sandbox(stdin, '/bin/bash', ['-c', PROBE], binary=binary)
                except Refused as exc:
                    if exc.status != 1:
                        raise
                    failures.append(exc.reason)
                    continue
            if actual != (case['exit'], case['stdout'], case['stderr']):
                failures.append('case_mismatch')
    return failures


def check_base(args, bundle, cases, result):
    status, program, tree = build(bundle, args.base, args.candidate, args.base)
    if status == NO_PROGRAM and tree:
        result.update(base_built=False, base_passed=0)
        return
    if status in BUILD_FAILURES:
        reason = BUILD_FAILURES[status][0]
        # The compiler can also fail for lack of resources, so an unbuildable
        # base program says nothing about the suite.
        raise Refused('base_build_failed' if reason == 'build_failed' else reason)
    if status or not program or not tree:
        raise Refused('infra_error')
    failures = run_suite(cases, program)
    if args.expect_base_pass:
        # The flag waives a wrong answer, not evidence that the base ran.
        inconclusive = failures == ['case_not_started'] * len(cases)
    else:
        inconclusive = failures and 'case_mismatch' not in failures
    if inconclusive:
        raise Refused('base_inconclusive')
    result.update(base_built=True, base_passed=len(cases) - len(failures))
    if not failures and not args.expect_base_pass:
        raise Refused('suite_not_discriminating')


def evaluate(args, result):
    result['expect_base_pass'] = args.expect_base_pass
    if not all(SHA.fullmatch(sha) for sha in (args.base, args.candidate)):
        raise Refused('invalid_sha')
    result.update(base=args.base, candidate=args.candidate)
    if args.base == args.candidate:
        raise Refused('no_change')
    cases = suite_cases(args.suite, args.suite_sha256)
    result['suite_sha256'] = args.suite_sha256
    result['total'] = len(cases)
    try:
        bundle = open_regular(args.bundle)
    except (OSError, ValueError):
        raise Refused('invalid_bundle') from None
    with bundle:
        status, program, tree = build(bundle, args.base, args.candidate, args.candidate)
        if tree:
            result['tree'] = tree
        if status in BUILD_FAILURES:
            raise Refused(*BUILD_FAILURES[status])
        if status or not program or not tree:
            raise Refused('infra_error')
        failures = run_suite(cases, program)
        result['passed'] = len(cases) - len(failures)
        if failures:
            raise Refused(min(failures, key=CASE_FAILURES.index), 1)
        check_base(args, bundle, cases, result)


def interrupted(_signum, _frame):
    raise Refused('interrupted')


def main():
    parser = VerdictParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--suite-sha256', required=True, help='approved suite digest')
    parser.add_argument('--expect-base-pass', action='store_true',
                        help='behavior-preserving change: allow the base to pass the suite')
    parser.add_argument('bundle', type=Path)
    parser.add_argument('suite', type=Path)
    parser.add_argument('base', help='trusted base commit SHA')
    parser.add_argument('candidate', help='candidate commit SHA')
    for sig in STOP_SIGNALS:
        signal.signal(sig, interrupted)
    result = {'schema': 1, 'image': IMAGE, 'total': 0}
    status, reason = 0, 'pass'
    try:
        evaluate(parser.parse_args(), result)
    except Refused as exc:
        status, reason = exc.status, exc.reason
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        status, reason = 3, 'infra_error'
    print(json.dumps(dict(result, reason=reason), sort_keys=True))
    return status


if __name__ == '__main__':
    raise SystemExit(main())
