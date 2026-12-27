#!/usr/bin/env python3
"""Score an exported benchmark candidate against a task's oracle suite, outside the factory.

    bench.py score [--reveal dev] --suite-sha256 HEX BUNDLE SUITE BASE CANDIDATE
    bench.py repro BUNDLE BASE CANDIDATE < request.json

`score` prints one JSON verdict: `pass`, `fail` or `infra`, plus hashes. Only a
suite inside benchmark/dev, with `--reveal dev`, adds a reason and counts.
`repro` serves the reviewer's sandbox interface (infra/reviewer/repro.py).
README.md has the details.
"""
import contextlib
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import sys
import tempfile
import time
import uuid

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from catalog import (  # noqa: E402
    BUILD_FAILURES, IMAGE, NO_PROGRAM, PROXIES, SHA, STOP_SIGNALS, Refused, VerdictParser,
    build, defer_interrupts, open_regular, sandbox, unique_object,
)

CHECKOUT = Path(__file__).resolve().parents[2]
DEV = CHECKOUT / 'benchmark' / 'dev'
RUNNER_SOURCE = Path(__file__).with_name('benchrun.go')
SUITE_LIMIT = 16 * 1024 * 1024
CASE_LIMIT = 200
STDIN_LIMIT = 64 * 1024 * 1024
CONTAINER_MEMORY_MIB = 512
MEMORY_LIMIT_MIB = 256  # half the case container's memory, so the limit is always the tighter one
# A case container holds about 16 MiB before its program has allocated anything
# (README.md, "What memory_mib measures"). A limit must be clear of that.
MEMORY_FLOOR_MIB = 32
TIMEOUT_LIMIT = 120
HEADER_LIMIT = 1024 * 1024  # benchrun.go's headerLimit
# benchrun is the case container's first process. The program runs as another
# user, which may not signal, trace or write to it.
RUNNER_USER = '65533:65533'
PROGRAM_USER = '65534:65534'
START_SECONDS = 30  # for Docker to start a case container, and then the program in it
DOCKER_SECONDS = 15  # for Docker to create a case container, or to describe one
REMOVE_SECONDS = 30  # for Docker to remove one, running or not
# What a case container gets beyond its case's own timeout: the rest of its
# input, benchrun's wait for open pipes, and Docker's own delay.
CASE_MARGIN = 30
OUTPUT_LIMIT = 4096  # benchrun prints "ready", one result and its hash
DEFAULT_TIMEOUT = 10
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
SHA256 = re.compile(r'[0-9a-f]{64}')
STAMP = '%Y-%m-%dT%H:%M:%SZ'
PLACEHOLDER = re.compile(r'\{(t|[ir])(?:%([1-9][0-9]*))?(?:\+([0-9]+))?(?::0([1-9]))?\}')
SUITE_FIELDS = {'id', 'requirements', 'args', 'stdin', 'stdin_gen', 'exit', 'stdout', 'stdout_sha256', 'stdout_bytes',
                'stderr', 'stderr_sha256', 'stderr_bytes', 'memory_mib', 'timeout_seconds'}
REPRO_FIELDS = {'id', 'args', 'stdin', 'exit', 'stdout', 'stderr'}
REPRO_STREAM_LIMIT = 64 * 1024
RESULT_FIELDS = {'exit', 'timed_out', 'failed', 'stdout', 'stderr', 'peak_kib'}
EMPTY_STREAM = {'sha256': hashlib.sha256(b'').hexdigest(), 'bytes': 0}

RUNNER_BUILD = r'''
set -eu
export HOME=/tmp GOTOOLCHAIN=local GOENV=off GOWORK=off GOPROXY=off GOSUMDB=off CGO_ENABLED=0 GOFLAGS=
mkdir /tmp/src
cd /tmp/src
head -c 1048577 > benchrun.go
[ "$(wc -c < benchrun.go)" -le 1048576 ] || exit 20
go build -trimpath -buildvcs=false -o /tmp/benchrun benchrun.go >/dev/null 2>&1 || exit 25
sha256sum < /tmp/benchrun | head -c 64
exec head -c 16777217 /tmp/benchrun
'''

# What one case can come to. `exit`, `stdout` and `stderr` name the first thing
# that differs, in that order, for a program that ran to a normal end.
WRONG_ANSWER = ('exit', 'stdout', 'stderr')
# The reason for a run with failed cases is the first that applies here, so it
# does not depend on case order.
CASE_REASONS = (
    (WRONG_ANSWER, 'case_mismatch'), (('memory',), 'case_memory_limit'), (('output_limit',), 'case_output_limit'),
    (('timeout',), 'case_timeout'), (('killed',), 'case_killed'), (('open_pipes',), 'case_open_pipes'),
    (('not_started',), 'case_not_started'),
)
# Only these show that a tree fails the suite. The others can depend on the host.
REJECTING = {*WRONG_ANSWER, 'memory'}


class CaseFailure(Refused):
    """A case container that Docker did not create, start, describe or remove, or not in time.

    `stage` names the call: `create`, `start` (benchrun did not say it was ready), `launch` (the
    `docker exec` that starts the launcher), `inspect`, `remove`, or `deadline` when it was the
    caller's own time that ran out. It is for the operator. Admission prints it. A verdict never does:
    `score` and `repro` print the reason they always printed, and for a private suite not that.

    `before_program` is True only if the failure came before Docker was asked to start the launcher.
    No program existed then, so nothing about the candidate was seen and the case may be run again.
    """

    def __init__(self, reason, stage, before_program=False):
        super().__init__(reason, 3)
        self.stage = stage
        self.before_program = before_program


def docker_call(stage, command, seconds, before_program=False, **options):
    """Run one Docker command for a case container. Failing, or taking more than `seconds`, is a CaseFailure."""
    try:
        return subprocess.run(command, check=True, timeout=seconds, **options)
    except subprocess.TimeoutExpired:
        raise CaseFailure('docker_timeout', stage, before_program) from None
    except subprocess.CalledProcessError:
        raise CaseFailure('infra_error', stage, before_program) from None


def expand_stdin(gen):
    """Expand a stdin_gen object into bytes. The same object always gives the same bytes."""
    if not isinstance(gen, dict) or set(gen) - {'header', 'repeat', 'start', 'step_seconds', 'seed', 'block', 'footer'}:
        raise ValueError('stdin_gen: unknown or missing fields')
    repeat, block = gen.get('repeat'), gen.get('block')
    step, state = gen.get('step_seconds', 1), gen.get('seed', 0)
    if not (type(repeat) is int and 0 < repeat <= 1_000_000 and isinstance(block, list) and block
            and all(isinstance(line, str) for line in block) and type(step) is int and step >= 0
            and type(state) is int and 0 <= state < 2 ** 64):
        raise ValueError('stdin_gen: bad repeat, block, step_seconds or seed')
    try:
        start = datetime.strptime(gen.get('start', '2026-01-01T00:00:00Z'), STAMP).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        raise ValueError('stdin_gen: bad start') from None
    header, footer = gen.get('header', ''), gen.get('footer', '')
    if not isinstance(header, str) or not isinstance(footer, str):
        raise ValueError('stdin_gen: header and footer must be strings')
    out = bytearray()

    def append(text):
        data = text.encode()
        if len(out) + len(data) > STDIN_LIMIT:
            raise ValueError('stdin_gen: more than 64 MiB')
        out.extend(data)

    def value(match):
        nonlocal state
        kind, modulus, plus, width = match.groups()
        if kind == 't':
            return stamp
        if kind == 'i':
            number = i
        else:  # one step of a 64-bit linear congruential generator per use
            state = (state * 6364136223846793005 + 1442695040888963407) % 2 ** 64
            number = state >> 33
        if modulus:
            number %= int(modulus)
        number += int(plus or 0)
        return str(number).zfill(int(width or 0))

    append(header)
    for i in range(repeat):
        try:
            stamp = (start + timedelta(seconds=i * step)).strftime(STAMP)
        except OverflowError:
            raise ValueError('stdin_gen: timestamps pass year 9999') from None
        for line in block:
            append(PLACEHOLDER.sub(value, line) + '\n')
    append(footer)
    return bytes(out)


def invalid():
    # Says nothing about the suite, so that no message can carry a case.
    return ValueError('invalid suite')


def expected_stream(case, name, text_limit):
    """Return (sha256, size) for an expected stream given as text or as a hash."""
    if name in case:
        if f'{name}_sha256' in case or f'{name}_bytes' in case or not isinstance(case[name], str):
            raise invalid()
        data = case[name].encode()
        if len(data) > text_limit:
            raise invalid()
        return hashlib.sha256(data).hexdigest(), len(data)
    digest, size = case.get(f'{name}_sha256'), case.get(f'{name}_bytes')
    if not (isinstance(digest, str) and SHA256.fullmatch(digest) and type(size) is int and size >= 0):
        raise invalid()
    return digest, size


def plain_case(case, fields, max_args, arg_bytes, max_exit, text_limit):
    """Check the parts every case has, and return the case as the runner and the comparison need it."""
    if not isinstance(case, dict) or set(case) - fields or not isinstance(case.get('id'), str):
        raise invalid()
    args = case.get('args')
    if (not isinstance(args, list) or len(args) > max_args
            or any(not isinstance(arg, str) or '\0' in arg or len(arg.encode()) > arg_bytes for arg in args)):
        raise invalid()
    if ('stdin' in case) == ('stdin_gen' in case) or not isinstance(case.get('stdin', ''), str):
        raise invalid()
    if type(case.get('exit')) is not int or not 0 <= case['exit'] <= max_exit:
        raise invalid()
    stdin = case['stdin'].encode() if 'stdin' in case else None
    if stdin is not None and len(stdin) > text_limit:
        raise invalid()
    # JSON can need six bytes for one of an argument's, so the count above does not bound this.
    if len(frame_header(args, TIMEOUT_LIMIT, STDIN_LIMIT)) > HEADER_LIMIT:
        raise invalid()
    return {'id': case['id'], 'args': args, 'stdin': stdin, 'stdin_gen': case.get('stdin_gen'), 'exit': case['exit'],
            'stdout': expected_stream(case, 'stdout', text_limit),
            'stderr': expected_stream(case, 'stderr', text_limit),
            'memory_kib': None, 'timeout': DEFAULT_TIMEOUT, 'requirements': ()}


def parse_suite(raw):
    """Return the cases of a suite file, or raise a ValueError that says nothing about them."""
    try:
        if len(raw) > SUITE_LIMIT:
            raise ValueError('suite too large')
        return suite_cases(raw)
    except (ValueError, RecursionError):
        pass
    raise invalid()  # raised out here so that it does not even refer to the error that names a case


def suite_cases(raw):
    suite = json.loads(raw.decode(), object_pairs_hook=unique_object)
    # The dev suites also name their task. Nothing here reads it.
    if not isinstance(suite, dict) or not {'schema', 'cases'} <= set(suite) <= {'schema', 'cases', 'task'} \
            or type(suite['schema']) is not int or suite['schema'] != 1 \
            or not isinstance(suite.get('task', ''), str) or not isinstance(suite['cases'], list) \
            or not 0 < len(suite['cases']) <= CASE_LIMIT:
        raise invalid()
    cases, seen = [], set()
    for entry in suite['cases']:
        case = plain_case(entry, SUITE_FIELDS, 64, 4096, 125, SUITE_LIMIT)
        ids = entry.get('requirements')
        if (not ID.fullmatch(case['id']) or case['id'] in seen or not isinstance(ids, list) or not ids
                or any(not isinstance(item, str) or not ID.fullmatch(item) for item in ids)):
            raise invalid()
        seen.add(case['id'])
        case['requirements'] = tuple(dict.fromkeys(ids))
        for name, low, top in (('memory_mib', MEMORY_FLOOR_MIB, MEMORY_LIMIT_MIB),
                               ('timeout_seconds', 1, TIMEOUT_LIMIT)):
            if name in entry and not (type(entry[name]) is int and low <= entry[name] <= top):
                raise invalid()
        if 'memory_mib' in entry:
            case['memory_kib'] = entry['memory_mib'] * 1024
        case['timeout'] = entry.get('timeout_seconds', DEFAULT_TIMEOUT)
        cases.append(case)
    return cases


def parse_repro(raw):
    """Return the cases of a reviewer's request (infra/reviewer/repro.py). They are claims, not oracle cases."""
    try:
        request = json.loads(raw.decode(), object_pairs_hook=unique_object)
        if not isinstance(request, dict) or set(request) != {'schema', 'cases'} or type(request['schema']) is not int \
                or request['schema'] != 1 or not isinstance(request['cases'], list) \
                or len(request['cases']) > CASE_LIMIT:
            raise invalid()
        cases = []
        for entry in request['cases']:
            if not isinstance(entry, dict) or set(entry) != REPRO_FIELDS:
                raise invalid()
            cases.append(plain_case(entry, REPRO_FIELDS, 16, 1024, 255, REPRO_STREAM_LIMIT))
        if len({case['id'] for case in cases}) != len(cases):
            raise invalid()
        return cases
    except (ValueError, RecursionError):
        raise Refused('invalid_request') from None


def locate_suite(path):
    """Return ('dev' or 'private', resolved path). A suite elsewhere in the checkout is refused."""
    try:
        resolved = path.resolve(strict=True)
        # Compare directory identity, not spelling (e.g. case-folded APFS).
        if DEV.is_dir() and any(parent.samefile(DEV) for parent in resolved.parents):
            return 'dev', resolved
        if any(parent.samefile(CHECKOUT) for parent in resolved.parents):
            raise ValueError('a suite in the repository belongs in benchmark/dev')
        return 'private', resolved
    except (ValueError, OSError):
        raise Refused('invalid_suite') from None


def load_suite(path, place, approved_sha256):
    try:
        with open_regular(path) as handle:
            metadata = os.fstat(handle.fileno())
            if place != 'dev' and (metadata.st_uid != os.getuid() or metadata.st_mode & 0o077):
                raise ValueError('suite must be private to the operator')
            raw = handle.read(SUITE_LIMIT + 1)  # parse_suite refuses the extra byte
        if hashlib.sha256(raw).hexdigest() != approved_sha256:
            raise Refused('suite_mismatch')
        return parse_suite(raw)
    except (ValueError, OSError):
        raise Refused('invalid_suite') from None


def frame_header(args, timeout, stdin_bytes):
    return json.dumps({'args': args, 'timeout_seconds': timeout, 'stdin_bytes': stdin_bytes}).encode() + b'\n'


def write_request(cases, out):
    """Write each case's arguments and input as a frame for benchrun, and return where each frame is in `out`.

    Nothing else about a case goes in.
    """
    frames = []
    for case in cases:
        data = case['stdin'] if case['stdin'] is not None else expand_stdin(case['stdin_gen'])
        header = frame_header(case['args'], case['timeout'], len(data))
        digest = hashlib.sha256(header)
        digest.update(data)
        frame = header + data + digest.hexdigest().encode() + b'\n'
        frames.append((out.tell(), len(frame)))
        out.write(frame)
    out.flush()
    return frames


def build_runner():
    """Compile benchrun.go in the oracle's build sandbox and return the executable."""
    with open_regular(RUNNER_SOURCE) as source:
        status, runner, _ = sandbox(source, '/bin/bash', ['-c', RUNNER_BUILD, 'runner'])
    digest, runner = runner[:64], runner[64:]
    # As for a candidate: a damaged transfer is an infrastructure failure.
    if status or not runner or hashlib.sha256(runner).hexdigest().encode() != digest:
        raise Refused('infra_error')
    return runner


class Attached:
    """A case container's attached Docker client, read within bounds."""

    def __init__(self, name, stdin):
        self.child = subprocess.Popen(['docker', 'start', '-ai', name], stdin=stdin,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.stdout = bytearray()
        self.selector = selectors.DefaultSelector()
        for stream in (self.child.stdout, self.child.stderr):
            self.selector.register(stream, selectors.EVENT_READ)

    def read(self, deadline, until=None):
        """Read until stdout holds `until`, or else until both streams end. False if `deadline` comes first."""
        while self.selector.get_map() and (until is None or until not in self.stdout):
            wait = deadline - time.monotonic()
            if wait <= 0 or not (ready := self.selector.select(wait)):
                return False
            for key, _ in ready:
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    self.selector.unregister(key.fileobj)
                elif key.fileobj is self.child.stdout:  # stderr is the Docker client's, and says nothing here
                    if len(self.stdout) + len(chunk) > OUTPUT_LIMIT:
                        raise Refused('infra_error')
                    self.stdout.extend(chunk)
        return True

    def status(self, deadline):
        """The client's exit status, or None if `deadline` comes first."""
        try:
            return self.child.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            return None

    def close(self):
        self.selector.close()
        if self.child.poll() is None:
            self.child.kill()
        self.child.wait()
        self.child.stdout.close()
        self.child.stderr.close()


def absent(**fields):
    """A result for a case whose container ended without benchrun's own."""
    return {'exit': -1, 'timed_out': False, 'stdout': EMPTY_STREAM, 'stderr': EMPTY_STREAM, 'peak_kib': 0, **fields}


def case_container(frame, mount, timeout, deadline):
    """Run one case, whose frame is the file `frame`, in a container of its own. Returns a result as benchrun gives it.

    The container is the unit that is measured and thrown away: its control
    group holds this case's memory and nothing else, and its processes, its
    System V objects and its memory go when it is removed. It has no writable
    directory, no shared memory mount and no message queues.

    benchrun is its first process and runs as RUNNER_USER. `docker exec` then
    starts `benchrun launch` as PROGRAM_USER, which runs the program. The two
    users are what keeps the program from acting on benchrun: no capability is
    added for it, and neither is root.

    Limits, timeouts and case content travel on stdin, never in Docker's stored
    configuration. The result is read from the attached client and from
    `docker inspect`, never by running something in a container that may no
    longer respond. `deadline` is the caller's own, on time.monotonic().
    """
    name = f'gascity-bench-{uuid.uuid4().hex}'
    bind = io.StringIO()
    csv.writer(bind, lineterminator='').writerow(['type=bind', f'src={mount}', 'dst=/oracle', 'readonly'])
    command = [
        'docker', 'create', '-i', '--name', name, '--pull', 'never',
        '--label', f'org.gascity.oracle.pid={os.getpid()}',
        '--network', 'none', '--ipc', 'none', '--read-only', '--cap-drop', 'ALL',
        '--security-opt', 'no-new-privileges', '--user', RUNNER_USER,
        '--pids-limit', '128', '--memory', f'{CONTAINER_MEMORY_MIB}m', '--memory-swap', f'{CONTAINER_MEMORY_MIB}m',
        '--cpus', '1',
        # Docker mounts /dev/mqueue writable even with --ipc none.
        '--ulimit', 'msgqueue=0',
        # The launcher runs ./program, from the directory both are mounted in.
        '--log-driver', 'none', '--mount', bind.getvalue(), '--workdir', '/oracle', '--entrypoint', '/oracle/benchrun',
    ]
    # Docker otherwise injects proxies from the operator's client config.
    for key in PROXIES:
        command.extend(['--env', f'{key}=', '--env', f'{key.lower()}='])
    command.append(IMAGE)

    def within(seconds):
        """A deadline `seconds` from now, and whether the caller's own comes sooner."""
        mine = time.monotonic() + seconds
        return (deadline, True) if deadline is not None and deadline < mine else (mine, False)

    attached = None
    try:
        # Finish the create request before handling a stop signal, so cleanup
        # can see the resulting container even if the operator interrupted us.
        with defer_interrupts():
            docker_call('create', command, DOCKER_SECONDS, True, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, start_new_session=True)
        attached = Attached(name, frame)
        # No program exists yet, so whatever goes wrong up to here is not its doing.
        limit, callers = within(START_SECONDS)
        if not attached.read(limit, b'ready\n'):
            raise CaseFailure('docker_timeout', 'deadline' if callers else 'start', True)
        if not attached.stdout.startswith(b'ready\n'):
            raise CaseFailure('infra_error', 'start', True)
        # From this call on a program may exist, whatever Docker says of the call itself.
        limit, callers = within(START_SECONDS)
        try:
            docker_call('launch', ['docker', 'exec', '-d', '--user', PROGRAM_USER, name, '/oracle/benchrun', 'launch'],
                        max(1, limit - time.monotonic()), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except CaseFailure as exc:
            if callers and exc.reason == 'docker_timeout':
                exc.stage = 'deadline'
            raise
        limit, callers = within(START_SECONDS + timeout + CASE_MARGIN)
        status = attached.status(limit) if attached.read(limit) else None
        if status is None:
            if callers:
                raise CaseFailure('docker_timeout', 'deadline')
            # The container outlasted its case. Whether the program brought that
            # about or not, the case did not end in its time, and that is all
            # this says. The container is ended from outside, below.
            return absent(timed_out=True)
        lines = bytes(attached.stdout).split(b'\n')
        if not status and len(lines) == 4 and not lines[3] \
                and hashlib.sha256(lines[1] + b'\n').hexdigest().encode() == lines[2]:
            return parse_result(lines[1])
        # benchrun gave no result of its own.
        described = docker_call('inspect', ['docker', 'inspect', '--format', '{{json .State}}', name],
                                DOCKER_SECONDS, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            state = json.loads(described.stdout)
            ended_for_memory = state['Status'] == 'exited' and not state['Error'] and state['OOMKilled']
        except (ValueError, KeyError, TypeError):
            raise CaseFailure('infra_error', 'inspect') from None
        if ended_for_memory:
            # The kernel ended benchrun because this container, which holds this
            # one case, reached its memory limit.
            return absent(failed='killed', peak_kib=CONTAINER_MEMORY_MIB * 1024)
        # Anything else is benchrun or the Docker client failing, never an answer from the program.
        raise Refused('infra_error')
    finally:
        with defer_interrupts():
            if attached is not None:
                attached.close()
            # This also ends a container that no longer responds.
            try:
                cleanup = subprocess.run(['docker', 'rm', '-f', name], capture_output=True,
                                         timeout=REMOVE_SECONDS, start_new_session=True)
            except subprocess.TimeoutExpired:
                cleanup = None
            if cleanup is None or cleanup.returncode and b'No such container' not in cleanup.stderr:
                # The container may still be there, so this is the answer whatever the case came to.
                raise CaseFailure('cleanup_failed', 'remove')


def parse_result(line):
    """Return benchrun's result for a case. Anything but one well-formed result is an infrastructure failure."""
    try:
        result = json.loads(line, object_pairs_hook=unique_object)
        if (not isinstance(result, dict) or set(result) - RESULT_FIELDS
                or type(result['exit']) is not int or type(result['timed_out']) is not bool
                or not isinstance(result.get('failed', ''), str) or type(result['peak_kib']) is not int):
            raise ValueError('wrong fields')
        for name in ('stdout', 'stderr'):
            stream = result[name]
            if (not isinstance(stream, dict) or set(stream) != {'sha256', 'bytes'}
                    or not isinstance(stream['sha256'], str) or type(stream['bytes']) is not int):
                raise ValueError('wrong stream')
    except (ValueError, KeyError):
        raise Refused('infra_error') from None
    return result


def outcome(case, result):
    """Compare one result with what the case expects. Returns 'pass' or what went wrong."""
    failed = result.get('failed', '')
    if failed in ('input', 'execution'):  # the case did not get the input the host sent
        raise Refused('infra_error')
    if failed == 'start':
        return 'not_started'
    if result['timed_out']:
        return 'timeout'
    if failed == 'output limit':
        return 'output_limit'
    # What the case's own container held, and so this case's doing and no other's.
    over = case['memory_kib'] is not None and result['peak_kib'] > case['memory_kib']
    if failed in ('killed', 'lost'):
        # A kill alone does not say why. The kernel ends a process for memory
        # only at the container's limit, which is above every case limit.
        return 'memory' if over else 'killed'
    if failed == 'output pipes':
        return 'open_pipes'
    if failed:
        raise Refused('infra_error')
    if result['exit'] != case['exit']:
        return 'exit'
    for name in ('stdout', 'stderr'):
        if (result[name]['sha256'], result[name]['bytes']) != case[name]:
            return name
    return 'memory' if over else 'pass'


@contextlib.contextmanager
def mounted(program, runner):
    """Yield a directory that holds the program and benchrun, for case containers to mount."""
    with tempfile.TemporaryDirectory(prefix='gascity-bench-') as scratch:
        # The parent stays private. The container's unprivileged users get this
        # directory alone, through a read-only bind mount.
        mount = Path(scratch).resolve() / 'oracle'
        mount.mkdir()
        for name, data in (('program', program), ('benchrun', runner)):
            (mount / name).write_bytes(data)
            (mount / name).chmod(0o555)
        mount.chmod(0o755)
        yield mount


def run_cases(program, runner, framed, frames, cases, deadline=None, retried=None):
    """Run every case against a built program, each in its own container. Returns (outcomes, benchrun's results).

    `frames` is what write_request returned for the file `framed`. Past `deadline`, on
    time.monotonic(), the run ends as an infrastructure failure.

    A case whose container failed before Docker was asked to start the launcher is run once more, in
    a new container: no program existed, so there was nothing to see and nothing is hidden. After
    that request a program may have run, and what it did must stand, so nothing is run again.
    `retried`, if given, is a list that gets what failed each time, as "reason at stage".
    """
    outcomes, results = [], []
    with mounted(program, runner) as mount:
        # Every case runs, whatever the earlier ones did: stopping at a failure
        # would turn a count into that case's position.
        for case, (offset, size) in zip(cases, frames, strict=True):
            with tempfile.TemporaryFile() as frame:
                # A container's client reads its input to the end, so it is given this frame alone.
                framed.seek(offset)
                while size:
                    chunk = framed.read(min(size, 1024 * 1024))
                    if not chunk:
                        raise Refused('infra_error')
                    frame.write(chunk)
                    size -= len(chunk)
                for again in (False, True):
                    if deadline is not None and time.monotonic() >= deadline:
                        raise CaseFailure('docker_timeout', 'deadline')
                    frame.seek(0)  # a container that failed may have read some of it
                    try:
                        result = case_container(frame, mount, case['timeout'], deadline)
                        break
                    except CaseFailure as exc:
                        if again or not exc.before_program or exc.stage == 'deadline':
                            raise
                        if retried is not None:
                            retried.append(f'{exc.reason} at {exc.stage}')
            results.append(result)
            outcomes.append(outcome(case, result))
    return outcomes, results


def reason_for(outcomes):
    kinds = set(outcomes) - {'pass'}
    return next(reason for group, reason in CASE_REASONS if kinds.intersection(group))


def build_tree(bundle, base, candidate, target, hashes, name, base_reasons=False):
    """Build one tree of the bundle and record its SHA as hashes[name], also when the build then fails.

    Returns the program, or None for a base tree without one.
    """
    status, program, tree = build(bundle, base, candidate, target)
    if tree:
        hashes[name] = tree
    if base_reasons and status == NO_PROGRAM and tree:
        return None
    if status in BUILD_FAILURES:
        reason, exit_status = BUILD_FAILURES[status]
        if base_reasons:
            # The compiler can also fail for lack of resources, so an unbuildable
            # base program says nothing about the suite.
            raise Refused('base_build_failed' if reason == 'build_failed' else reason)
        raise Refused(reason, exit_status)
    if status or not program or not tree:
        raise Refused('infra_error')
    return program


class Report:
    """What a run may print: hashes always, the rest only for a suite inside benchmark/dev."""

    def __init__(self):
        self.reveal = False
        self.hashes = {}
        self.detail = {}


def score(args, report):
    place, suite = locate_suite(args.suite)
    if args.reveal:
        if place != 'dev':
            raise Refused('reveal_refused')
        report.reveal = True
    if not all(SHA.fullmatch(sha) for sha in (args.base, args.candidate)):
        raise Refused('invalid_sha')
    report.hashes.update(base=args.base, candidate=args.candidate)
    if args.base == args.candidate:
        raise Refused('no_change')
    cases = load_suite(suite, place, args.suite_sha256)
    report.hashes['suite_sha256'] = args.suite_sha256
    try:
        bundle = open_regular(args.bundle)
    except (OSError, ValueError):
        raise Refused('invalid_bundle') from None
    with bundle, tempfile.TemporaryFile() as request:
        try:
            frames = write_request(cases, request)
        except ValueError:
            raise Refused('invalid_suite') from None
        runner = build_runner()
        program = build_tree(bundle, args.base, args.candidate, args.candidate, report.hashes, 'tree')
        outcomes, _ = run_cases(program, runner, request, frames, cases)
        requirements = {}
        for case, result in zip(cases, outcomes, strict=True):
            for requirement in case['requirements']:
                counts = requirements.setdefault(requirement, {'passed': 0, 'total': 0})
                counts['total'] += 1
                counts['passed'] += result == 'pass'
        report.detail.update(total=len(cases), passed=outcomes.count('pass'), requirements=requirements,
                             cases={case['id']: result for case, result in zip(cases, outcomes, strict=True)})
        if report.detail['passed'] != len(cases):
            raise Refused(reason_for(outcomes), 1)
        # A suite the base also passes cannot tell the two apart. Admission
        # showed that the seed fails; this shows that it is this seed and this suite.
        program = build_tree(bundle, args.base, args.candidate, args.base, report.hashes, 'base_tree', True)
        if program is None:
            report.detail.update(base_built=False, base_passed=0)
            return
        outcomes, _ = run_cases(program, runner, request, frames, cases)
        if not REJECTING.intersection(outcomes):
            raise Refused('suite_not_discriminating' if set(outcomes) == {'pass'} else 'base_inconclusive')
        report.detail.update(base_built=True, base_passed=outcomes.count('pass'))


def repro(args, report):
    if not all(SHA.fullmatch(sha) for sha in (args.base, args.candidate)):
        raise Refused('invalid_sha')
    raw = sys.stdin.buffer.read(SUITE_LIMIT + 1)
    if len(raw) > SUITE_LIMIT:
        raise Refused('invalid_request')
    cases = parse_repro(raw)
    report.detail['results'] = {}
    if not cases:
        return
    try:
        bundle = open_regular(args.bundle)
    except (OSError, ValueError):
        raise Refused('invalid_bundle') from None
    with bundle, tempfile.TemporaryFile() as request:
        frames = write_request(cases, request)
        runner = build_runner()
        program = build_tree(bundle, args.base, args.candidate, args.candidate, {}, 'tree')
        outcomes, _ = run_cases(program, runner, request, frames, cases)
    # A case that never started is not an answer about the candidate, so there is none for the batch.
    if 'not_started' in outcomes:
        raise Refused('case_not_started')
    # Only the exact stated exit status and output is a match. A timeout or a kill is not.
    report.detail['results'] = {case['id']: 'match' if result == 'pass' else 'differ'
                                for case, result in zip(cases, outcomes, strict=True)}


def ignore_signal(_signum, _frame):
    """Do nothing. Not SIG_IGN: Python reports on stderr a signal that was already on its way to a handler."""


def interrupted(_signum, _frame):
    # Only the first stop signal raises. Cleanup and the verdict then run undisturbed.
    for sig in STOP_SIGNALS:
        signal.signal(sig, ignore_signal)
    raise Refused('interrupted')


def guarded(work):
    """Run work() and return (result, reason). Nothing escapes: no traceback can carry a case."""
    outcome_ = ('infra', 'interrupted')
    try:
        try:
            work()
            outcome_ = ('pass', 'pass')
        except Refused as exc:
            outcome_ = ('fail' if exc.status == 1 else 'infra', exc.reason)
        except Exception:  # noqa: BLE001  any error at all is an infrastructure failure
            outcome_ = ('infra', 'infra_error')
        for sig in STOP_SIGNALS:
            signal.signal(sig, ignore_signal)
    except Refused:  # the one stop signal, arriving outside work()
        outcome_ = ('infra', 'interrupted')
    return outcome_


def main(argv=None):
    parser = VerdictParser(description=__doc__.split('\n\n')[0], allow_abbrev=False)
    commands = parser.add_subparsers(dest='command', required=True)
    scoring = commands.add_parser('score', allow_abbrev=False, help='print a verdict for a candidate')
    scoring.add_argument('--suite-sha256', required=True, help='approved suite digest')
    scoring.add_argument('--reveal', choices=('dev',),
                         help='add the reason and counts; only for a suite inside benchmark/dev')
    reproducing = commands.add_parser('repro', allow_abbrev=False, help="run a reviewer's cases, read from stdin")
    for command in (scoring, reproducing):
        command.add_argument('bundle', type=Path)
    scoring.add_argument('suite', type=Path)
    for command in (scoring, reproducing):
        command.add_argument('base', help='trusted base commit SHA')
        command.add_argument('candidate', help='candidate commit SHA')
    report, parsed = Report(), []

    def work():
        for sig in STOP_SIGNALS:
            signal.signal(sig, interrupted)
        parsed.append(parser.parse_args(argv))
        (repro if parsed[0].command == 'repro' else score)(parsed[0], report)

    result, reason = guarded(work)
    if parsed and parsed[0].command == 'repro':
        verdict = {'schema': 1, 'results': report.detail['results']} if result == 'pass' else \
            {'schema': 1, 'result': result, 'reason': reason}
    else:
        verdict = {'schema': 1, 'result': result, 'image': IMAGE, **report.hashes}
        if report.reveal:
            verdict.update(report.detail, reason=reason)
    try:
        print(json.dumps(verdict, sort_keys=True), flush=True)
    except OSError:
        return 3
    return {'pass': 0, 'fail': 1, 'infra': 3}[result]


if __name__ == '__main__':
    raise SystemExit(main())
