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
# For Docker to start a case container, then to start the launcher in it, then
# for the launcher to say it is starting the program: this long for each.
START_SECONDS = 30
DOCKER_SECONDS = 15  # for Docker to create a case container, or to describe one
# Removing a case container is not cut short by any deadline: it has this long, whatever time the run has left.
REMOVE_SECONDS = 30
# For a `docker create` that did not answer in its time to answer after all, before the one removal
# that follows. The two together are all the time a case's cleanup can take.
RECONCILE_SECONDS = 30
# `repro`'s caller (infra/reviewer/repro.py) kills it after this long, and nothing is cleaned up then. A test
# holds the two together.
REPRO_CALLER_SECONDS = 300
# So `repro` has less: it gives up in time for the longest cleanup that can start at its deadline, which is that
# of a case whose `docker create` did not answer, and for 30 seconds more, in which Python starts and ends.
# The other steps that can outlast the deadline, remove_leftovers and the removal of a build container, take less,
# and nothing starts after any of them: only one is ever added.
REPRO_SECONDS = REPRO_CALLER_SECONDS - (RECONCILE_SECONDS + REMOVE_SECONDS) - 30
# No case or build container lasts this long, nor does admission's sandbox unless its --timeout is longer. One that
# has, and whose run still seems to be there, is reported.
LEFTOVER_SECONDS = 3600
# Between two looks at the caller's deadline while input is generated: this many lines or placeholders.
GENERATOR_STEPS = 4096
# What a case container gets beyond its case's own timeout: the rest of its
# input, benchrun's wait for open pipes, and Docker's own delay.
CASE_MARGIN = 30
OUTPUT_LIMIT = 4096  # benchrun prints "ready", "starting", "accepted", one result and its hash
# benchrun's first two lines, the same for every case. The second says that the
# launcher is ready to start the program: the case's time is counted from it.
MARKER = b'ready\nstarting\n'
# The third as well. The launcher writes it just before it starts the program,
# so without it nothing that happens is put down to the program.
ACCEPTED = MARKER + b'accepted\n'
STATE_FIELDS = ('Status', 'Running', 'Error', 'OOMKilled', 'ExitCode')  # of `docker inspect`, as read here
DEFAULT_TIMEOUT = 10
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
# A container as the search for leftovers lists it, one JSON object to a line. Any container can carry
# the label, with any text in it, so Docker quotes each value and each must be exactly as described here:
# a case container of this file's, a build container of catalog.py's or the sandbox of benchmark/admit.py,
# which is named as a case container is, and the process that made it.
LISTING = ('{"id":{{json .ID}},"name":{{json .Names}},"pid":{{json (.Label "org.gascity.oracle.pid")}},'
           '"created":{{json .CreatedAt}}}')
LEFTOVER = {'id': re.compile(r'[0-9a-f]{64}'), 'name': re.compile(r'gascity-(?:bench|oracle)-[0-9a-f]{32}'),
            'pid': re.compile(r'[1-9][0-9]{0,8}'), 'created': re.compile(r'.*')}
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
    """A case that got no answer because of Docker, the oracle's own processes or the caller's deadline.

    `stage` names what failed: `create`, `start` (benchrun did not say it was ready), `launch` (the
    `docker exec` that starts the launcher), `launcher` (it did not say it was about to start the program),
    `client` (the container ended and its attached client did not), `inspect`, `remove`, or
    `deadline` when it was the caller's own time that ran out. It is for the operator. Admission
    prints it. A verdict never does: `score` and `repro` print the reason they always printed, and
    for a private suite not that.

    `run_again` is True only if the case may be run again: its container was made and Docker was
    not yet asked to start the launcher, so no program existed, nothing about the candidate was
    seen, and it is known what became of the container. A create that failed is not that: its
    client can fail after Docker took the request, and the container may yet appear.
    """

    def __init__(self, reason, stage, run_again=False):
        super().__init__(reason, 3)
        self.stage = stage
        self.run_again = run_again


def out_of_time(deadline):
    """Whether the caller's deadline, on time.monotonic(), has come. None is no deadline."""
    return deadline is not None and time.monotonic() >= deadline


def docker_call(stage, command, seconds, run_again=False, **options):
    """Run one Docker command for a case container. Failing, or taking more than `seconds`, is a CaseFailure."""
    try:
        return subprocess.run(command, check=True, timeout=seconds, **options)
    except subprocess.TimeoutExpired:
        raise CaseFailure('docker_timeout', stage, run_again) from None
    except subprocess.CalledProcessError:
        raise CaseFailure('infra_error', stage, run_again) from None


def expand_stdin(gen, deadline=None):
    """Expand a stdin_gen object into bytes. The same object always gives the same bytes.

    Past `deadline`, on time.monotonic(), it stops with a CaseFailure.
    """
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
    worked = 0

    def work():
        # A block can be one line of many placeholders or many lines of none, so both are counted.
        nonlocal worked
        worked += 1
        if not worked % GENERATOR_STEPS and out_of_time(deadline):
            raise CaseFailure('docker_timeout', 'deadline')

    def append(text):
        work()
        data = text.encode()
        if len(out) + len(data) > STDIN_LIMIT:
            raise ValueError('stdin_gen: more than 64 MiB')
        out.extend(data)

    def value(match):
        nonlocal state
        work()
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

    if out_of_time(deadline):
        raise CaseFailure('docker_timeout', 'deadline')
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


def write_request(cases, out, deadline=None):
    """Write each case's arguments and input as a frame for benchrun, and return where each frame is in `out`.

    Nothing else about a case goes in. Past `deadline`, on time.monotonic(), it stops with a CaseFailure.
    """
    frames = []
    for case in cases:
        if out_of_time(deadline):
            raise CaseFailure('docker_timeout', 'deadline')
        data = case['stdin'] if case['stdin'] is not None else expand_stdin(case['stdin_gen'], deadline)
        header = frame_header(case['args'], case['timeout'], len(data))
        digest = hashlib.sha256(header)
        digest.update(data)
        frame = header + data + digest.hexdigest().encode() + b'\n'
        if out_of_time(deadline):  # making the input took time too
            raise CaseFailure('docker_timeout', 'deadline')
        frames.append((out.tell(), len(frame)))
        out.write(frame)
    out.flush()
    return frames


def build_runner(deadline=None):
    """Compile benchrun.go in the oracle's build sandbox and return the executable.

    The build gets no more time than is left before `deadline`, on time.monotonic().
    """
    with open_regular(RUNNER_SOURCE) as source:
        status, runner, _ = sandbox(source, '/bin/bash', ['-c', RUNNER_BUILD, 'runner'], deadline=deadline)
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


def remove_container(name, creating=None):
    """End and remove a case container, running or not. Returns whether it is known to be gone.

    `creating` is the `docker create` client if it did not answer in its time, else None. Until it
    answers, Docker may still make the container, and `docker rm -f` succeeds for a name that is
    not there yet just as for one it removed. So the client first gets RECONCILE_SECONDS more to
    answer. Then the container is removed, once, as any other is. If the client never answered,
    only a removal that names the container shows that it is gone.

    A client that answered with a failure may have failed after Docker took its request, and its
    container can then appear after the removal found nothing. That is not waited for: the next
    run removes it (remove_leftovers), and README.md says how to find it.
    """
    try:
        if creating is not None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                creating.wait(timeout=RECONCILE_SECONDS)
        try:
            removal = subprocess.run(['docker', 'rm', '-f', name], capture_output=True,
                                     timeout=REMOVE_SECONDS, start_new_session=True)
        except subprocess.TimeoutExpired:
            return False
        if removal.returncode and b'No such container' not in removal.stderr:
            return False
        return creating is None or creating.poll() is not None or name.encode() in removal.stdout.split()
    finally:
        if creating is not None:
            if creating.poll() is None:
                creating.kill()
            creating.wait()


def remove_leftovers():
    """Remove the containers that oracle and admission runs which have ended left on this Docker.

    Every such container is labelled with the process that made it, and runs share one Docker. A
    container whose process is gone is removed. One whose process is there is a running oracle's
    and is never touched. Process numbers are used again, so that process may be another: a
    container that has lasted LEFTOVER_SECONDS beside a process with its number is left and named
    on stderr, as is one that could not be removed. Nothing here changes a verdict. It all takes
    REMOVE_SECONDS at most: no removal starts after that, and what remains is named.
    """
    ends = time.monotonic() + REMOVE_SECONDS

    def report(what):
        if sys.stderr is None:  # it was closed before Python started, and print would write to stdout
            return
        try:
            print(f'bench: {what}', file=sys.stderr, flush=True)
        except OSError:
            # What was not written is still buffered. Python tries it again at exit and would then
            # end with a status of its own, so stderr is pointed at a file that takes it.
            null = os.open(os.devnull, os.O_WRONLY)
            os.dup2(null, sys.stderr.fileno())
            os.close(null)

    try:
        listed = subprocess.run(
            ['docker', 'ps', '-a', '--no-trunc', '--filter', 'label=org.gascity.oracle.pid', '--format', LISTING],
            check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=DOCKER_SECONDS).stdout
        listed = [json.loads(line) for line in listed.split(b'\n') if line]
    except (OSError, ValueError, subprocess.SubprocessError):
        return report('could not look for containers that earlier runs left')
    for container in listed:
        if not all(pattern.fullmatch(container[field]) for field, pattern in LEFTOVER.items()):
            continue  # not one that an oracle run made
        name, pid, created = container['name'], container['pid'], container['created']
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            left = ends - time.monotonic()
            if left <= 0:
                report(f'no time left to remove container {name}, left by process {pid}, which has ended')
                continue
            try:
                # By its ID: the one that was listed with this label, and no other.
                subprocess.run(['docker', 'rm', '-f', container['id']], check=True, capture_output=True,
                               timeout=left, start_new_session=True)
            except (OSError, subprocess.SubprocessError):
                report(f'could not remove container {name}, left by process {pid}, which has ended')
            continue
        except OSError:
            pass  # there is such a process, and it is another user's
        try:
            made = datetime.strptime(' '.join(created.split()[:3]), '%Y-%m-%d %H:%M:%S %z')
            old = datetime.now(timezone.utc) - made > timedelta(seconds=LEFTOVER_SECONDS)
        except ValueError:
            old = True
        if old:
            report(f'left container {name} alone: process {pid} exists, but the container is older than a run lasts')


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
    longer respond.

    A result is returned, and so charged to the program, only if the launcher
    said that it was about to start the program, and then only on one of three
    kinds of evidence. Anything else is a failure of the oracle's own, raised:
      - benchrun's own result, whole and with the hash it gave, from a client
        that then exited with status 0;
      - memory: nothing was said after that, and Docker says the container
        exited, its first process with status 137, ended by the kernel for
        memory, with no error of Docker's own;
      - stuck: the case's time ran out, and Docker says the container is still
        running.
    That no answer came in time is not evidence by itself.

    `deadline` is the caller's own, on time.monotonic(). Every step takes its
    time from what is left of it, and none starts after it. Removing the
    container is not cut short by it: that has REMOVE_SECONDS whatever is left.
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
        """When a step that may take `seconds` must end, and whether that is the caller's deadline.

        A step that would start at or after that deadline does not start.
        """
        now = time.monotonic()
        if deadline is None or deadline >= now + seconds:
            return now + seconds, False
        if deadline <= now:
            raise CaseFailure('docker_timeout', 'deadline')
        return deadline, True

    def call(stage, arguments, **options):
        limit, callers = within(START_SECONDS if stage == 'launch' else DOCKER_SECONDS)
        try:
            return docker_call(stage, ['docker', *arguments], limit - time.monotonic(), **options)
        except CaseFailure as exc:
            if callers and exc.reason == 'docker_timeout':
                exc.stage = 'deadline'
            raise

    def state():
        """What Docker says of the container now."""
        described = call('inspect', ['inspect', '--format', '{{json .State}}', name],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            fields = json.loads(described.stdout)
            return {field: fields[field] for field in STATE_FIELDS}
        except (ValueError, KeyError, TypeError):
            raise CaseFailure('infra_error', 'inspect') from None

    attached = creating = None
    try:
        # Finish the create request before handling a stop signal, so cleanup
        # can see the resulting container even if the operator interrupted us.
        with defer_interrupts():
            limit, callers = within(DOCKER_SECONDS)
            creating = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        start_new_session=True)
            try:
                refused = creating.wait(timeout=limit - time.monotonic())
            except subprocess.TimeoutExpired:
                # Docker may yet make the container, so the case is not run again under another
                # name. The client is left to answer: the removal below waits for it.
                raise CaseFailure('docker_timeout', 'deadline' if callers else 'create') from None
            creating = None
        if refused:
            # Not run again either: the client can fail after Docker took the request.
            raise CaseFailure('infra_error', 'create')
        # No program exists yet, so whatever goes wrong up to here is not its doing.
        limit, callers = within(START_SECONDS)
        attached = Attached(name, frame)
        if not attached.read(limit, b'ready\n'):
            raise CaseFailure('docker_timeout', 'deadline' if callers else 'start', True)
        if not attached.stdout.startswith(b'ready\n'):
            raise CaseFailure('infra_error', 'start', True)
        # From this call on a program may exist, whatever Docker says of the call itself.
        call('launch', ['exec', '-d', '--user', PROGRAM_USER, name, '/oracle/benchrun', 'launch'],
             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # The launcher has a time of its own to say that it is ready to start the program. Until
        # benchrun passes that on there is no program, and a launcher that is late is not one.
        limit, callers = within(START_SECONDS)
        if not attached.read(limit, MARKER):
            raise CaseFailure('docker_timeout', 'deadline' if callers else 'launcher')
        if not attached.stdout.startswith(MARKER):
            raise CaseFailure('infra_error', 'launcher')
        # The case's time starts here.
        limit, callers = within(timeout + CASE_MARGIN)
        status = attached.status(limit) if attached.read(limit) else None
        said = bytes(attached.stdout)
        if status is None:
            if callers:
                raise CaseFailure('docker_timeout', 'deadline')
            if state()['Running'] is True:
                if not said.startswith(ACCEPTED):
                    # The time ran out on a launcher that never got as far as starting the program.
                    raise CaseFailure('docker_timeout', 'launcher')
                # The program was started and its container outlasted the case: it ran out of
                # time, whatever keeps the container from saying so. It is ended from outside, below.
                return absent(timed_out=True)
            # The container ended and its client did not. What the case came to was not seen.
            raise CaseFailure('docker_timeout', 'client')
        lines = said.split(b'\n')
        if status == 0 and said.startswith(ACCEPTED) and len(lines) == 6 and not lines[5] \
                and hashlib.sha256(lines[3] + b'\n').hexdigest().encode() == lines[4]:
            return parse_result(lines[3])
        # benchrun gave no result of its own.
        ended = state()
        if said == ACCEPTED and ended['Status'] == 'exited' and ended['Error'] == '' \
                and ended['OOMKilled'] is True and ended['ExitCode'] == 137:
            # The kernel ended benchrun because this container, which holds this
            # one case, reached its memory limit.
            return absent(failed='killed', peak_kib=CONTAINER_MEMORY_MIB * 1024)
        # Anything else is benchrun or the Docker client failing, never an answer from the program.
        raise Refused('infra_error')
    finally:
        gone = False
        try:
            with defer_interrupts():
                if attached is not None:
                    attached.close()
                # This also ends a container that no longer responds.
                gone = remove_container(name, creating)
        finally:
            if not gone:
                # The container may still be there, so this is the answer whatever the case came to. It
                # is raised out here so that a stop signal that waited for the removal, and is handled
                # as the block above ends, does not take its place.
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

    A case whose container was made and failed before Docker was asked to start the launcher is run
    once more, in a new container: no program existed, so there was nothing to see and nothing is
    hidden. After that request a program may have run, and what it did must stand, so nothing is
    run again. Nor is a case whose `docker create` failed or did not answer: its first container
    may yet appear.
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
                    if out_of_time(deadline):
                        raise CaseFailure('docker_timeout', 'deadline')
                    frame.seek(0)  # a container that failed may have read some of it
                    try:
                        result = case_container(frame, mount, case['timeout'], deadline)
                        break
                    except CaseFailure as exc:
                        if again or not exc.run_again or exc.stage == 'deadline':
                            raise
                        if retried is not None:
                            retried.append(f'{exc.reason} at {exc.stage}')
            results.append(result)
            outcomes.append(outcome(case, result))
        # The last case had the same deadline as the others: an answer that came after it does not count.
        if out_of_time(deadline):
            raise CaseFailure('docker_timeout', 'deadline')
    return outcomes, results


def reason_for(outcomes):
    kinds = set(outcomes) - {'pass'}
    return next(reason for group, reason in CASE_REASONS if kinds.intersection(group))


def build_tree(bundle, base, candidate, target, hashes, name, base_reasons=False, deadline=None):
    """Build one tree of the bundle and record its SHA as hashes[name], also when the build then fails.

    Returns the program, or None for a base tree without one. The build gets no more time than is
    left before `deadline`, on time.monotonic().
    """
    status, program, tree = build(bundle, base, candidate, target, deadline=deadline)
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
        remove_leftovers()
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
    # Its caller kills it at a limit of its own, so it stops by itself before that and removes what it made.
    deadline = time.monotonic() + REPRO_SECONDS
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
    try:
        with bundle, tempfile.TemporaryFile() as request:
            frames = write_request(cases, request, deadline)
            if out_of_time(deadline):
                raise CaseFailure('docker_timeout', 'deadline')
            remove_leftovers()
            runner = build_runner(deadline)
            program = build_tree(bundle, args.base, args.candidate, args.candidate, {}, 'tree', deadline=deadline)
            outcomes, _ = run_cases(program, runner, request, frames, cases, deadline)
    except Refused as exc:
        # That the candidate does not build is an answer about it, and one that came too late does not count.
        if exc.status == 1 and out_of_time(deadline):
            raise CaseFailure('docker_timeout', 'deadline') from None
        raise
    # A case that never started is not an answer about the candidate, so there is none for the batch.
    if 'not_started' in outcomes:
        raise Refused('case_not_started')
    # Only the exact stated exit status and output is a match. A timeout or a kill is not.
    results = {case['id']: 'match' if result == 'pass' else 'differ'
               for case, result in zip(cases, outcomes, strict=True)}
    if out_of_time(deadline):  # closing the files took time too
        raise CaseFailure('docker_timeout', 'deadline')
    report.detail['results'] = results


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
