#!/usr/bin/env python3
"""List the lines of accepted code that no test constrains. It informs a person; it is never a gate."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import io
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tarfile
import tempfile
import threading
import uuid

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from catalog import (  # noqa: E402
    IMAGE, PROXIES, SHA, STOP_SIGNALS, Refused, VerdictParser,
    bounded_output, defer_interrupts, open_regular, unique_object,
)
from catalog_diagnostics import extract, is_test  # noqa: E402

NOTE = 'Diagnostic only. Not a gate: a survivor is a lead to check, not a fault in the candidate.'
MUTATOR = Path(__file__).resolve().with_name('mutate.go')
CHAIN_LIMIT = 64 * 1024
BEAD = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}')
MAX_MUTANTS = 3000
MUTANT_LIST_LIMIT = 16 * 1024 * 1024
MUTANTS_AT_ONCE = 4
# go test's own limit ends a hanging package first, so its output says that it hung.
GO_TEST_SECONDS = 30
# For the build and every package. timeout(1) kills the run 5 s after this.
SUITE_SECONDS = 120
SUITE_OUTPUT_LIMIT = 2 * 1024 * 1024
# The files a container writes are held in memory and count towards this.
SUITE_MEMORY = '1g'
# With this many mutants without an answer, Docker is the problem.
MAX_INFRASTRUCTURE_FAILURES = 5
ABNORMAL = ('timeout', 'out_of_memory', 'crash', 'output_limit')
OUTCOMES = ('not_built', 'caught', 'survived', *ABNORMAL)

GO = r'''
export HOME=/tmp/home GOCACHE=/tmp/cache GOPATH=/tmp/gopath TMPDIR=/tmp/scratch
export GOTOOLCHAIN=local GOENV=off GOWORK=off GOPROXY=off GOSUMDB=off CGO_ENABLED=0 GOFLAGS=
mkdir -p "$HOME" "$GOCACHE" "$TMPDIR" /tmp/work
'''
# The standard library, compiled once. No code from the bundle has run by then.
# The image's /var/tmp is writable for every user, and so is a new volume there.
FILL_CACHE = 'set -eu' + GO + r'''
export GOCACHE=/var/tmp/cache
cd /tmp/work
exec go build std
'''
# Links into the read-only volume. What this container compiles goes to its own /tmp.
USE_CACHE = 'set -eu' + GO + r'''
cp -rs /var/tmp/cache/. "$GOCACHE/"
tar -xf - -C /tmp/work
'''
LIST_MUTANTS = USE_CACHE + r'''
cd /tmp/work
go build -o /tmp/mutate mutate.go
cd changes
exec /tmp/mutate "$@"
'''
# Vet is off: it would reject a mutant such as x != 1 || x != 2 that no test noticed.
RUN_SUITE = USE_CACHE + r'''
limit=$1 go_seconds=$2 suite_seconds=$3
: > /tmp/statuses
cat > /tmp/run-test <<'END'
#!/bin/bash
"$@"
status=$?
echo "$status" >> /tmp/statuses
exit "$status"
END
chmod +x /tmp/run-test
cd /tmp/work
set +e
timeout --kill-after=5s "${suite_seconds}s" go test -json -count=1 -vet=off -failfast \
    -timeout "${go_seconds}s" -exec /tmp/run-test ./... 2> /dev/null | head -c "$limit" > /tmp/events
status=${PIPESTATUS[0]}
set -e
{
    echo "$status" $(sed -n 's/^oom_kill //p' /sys/fs/cgroup/memory.events) $(cat /tmp/statuses)
    cat /tmp/events
} > /tmp/result
sha256sum < /tmp/result | head -c 64
exec cat /tmp/result
'''


class Sandboxes:
    """The run's containers and its build cache. Whatever is still there at the end is removed."""

    def __init__(self):
        self.cache = f'gascity-mutants-cache-{uuid.uuid4().hex}'
        self.names = set()
        self.lock = threading.Lock()
        self.stopping = False

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        with defer_interrupts():
            self.stop()
            try:
                removed = docker('volume', 'rm', '-f', self.cache).returncode == 0
            except subprocess.TimeoutExpired:
                removed = False
            if self.names or not removed:
                raise Refused('cleanup_failed')

    def stop(self):
        """Refuse new containers and remove those there are, which ends the wait of whoever started them."""
        self.stopping = True
        with self.lock:
            names = sorted(self.names)
        for name in names:
            self.remove(name)

    def remove(self, name):
        try:
            removal = docker('rm', '-f', name)
        except subprocess.TimeoutExpired:
            return
        if removal.returncode == 0 or b'No such container' in removal.stderr:
            with self.lock:
                self.names.discard(name)

    def fill_cache(self):
        with defer_interrupts():
            docker('volume', 'create', '--label', f'org.gascity.diagnostic.pid={os.getpid()}',
                   self.cache).check_returncode()
        if self.run(subprocess.DEVNULL, FILL_CACHE, [], seconds=300, limit=65536,
                    memory='4g', cpus='4', fill=True)[0]:
            raise Refused('infra_error')

    def run(self, stdin, script, args, *, seconds, limit, memory, cpus, fill=False):
        """Run a script in a networkless container of its own; return (status, stdout, out of memory).

        The status is None if the container was still running when its time was up.
        """
        name = f'gascity-mutants-{uuid.uuid4().hex}'
        command = [
            'create', '-i', '--name', name, '--pull', 'never',
            '--label', f'org.gascity.diagnostic.pid={os.getpid()}',
            '--network', 'none', '--read-only', '--cap-drop', 'ALL',
            '--security-opt', 'no-new-privileges', '--user', '65534:65534',
            '--pids-limit', '512', '--memory', memory, '--memory-swap', memory, '--cpus', cpus,
            '--tmpfs', '/tmp:rw,nosuid,nodev,exec,size=768m,mode=1777', '--log-driver', 'none',
            '--mount', f'type=volume,src={self.cache},dst=/var/tmp' + ('' if fill else ',readonly'),
            '--entrypoint', '/bin/bash',
        ]
        # Docker otherwise injects proxies from the operator's client config.
        for key in PROXIES:
            command.extend(['--env', f'{key}=', '--env', f'{key.lower()}='])
        command.extend([IMAGE, '-c', script, 'mutants', *args])
        try:
            # Finish the create request before handling a stop signal, so that
            # cleanup can see the resulting container.
            with defer_interrupts():
                with self.lock:
                    self.names.add(name)
                docker(*command).check_returncode()
            if self.stopping:
                raise Refused('interrupted')
            try:
                status, stdout, _ = bounded_output(['docker', 'start', '-ai', name], stdin, seconds, limit,
                                                   ('sandbox_timeout',), ('infra_error',), shared_limit=True)
            except Refused as exc:
                if exc.reason == 'sandbox_timeout' and self.state(name)['Running']:
                    return None, b'', False
                raise
            state = self.state(name)
            if state['Status'] != 'exited' or state['Error'] or state['ExitCode'] != status:
                raise Refused('infra_error')
            return status, stdout, state['OOMKilled']
        finally:
            with defer_interrupts():
                self.remove(name)

    @staticmethod
    def state(name):
        inspected = docker('inspect', '--format', '{{json .State}}', name)
        inspected.check_returncode()
        return json.loads(inspected.stdout)


def docker(*args):
    # A session of its own keeps a Ctrl-C in the terminal from ending the request halfway.
    return subprocess.run(['docker', *args], stdin=subprocess.DEVNULL, capture_output=True,
                          timeout=60, start_new_session=True)


def archive(files):
    """Pack {path: bytes} as an open temporary file."""
    packed = tempfile.TemporaryFile()
    with tarfile.open(fileobj=packed, mode='w') as tar:
        for path, body in files.items():
            entry = tarfile.TarInfo(path)
            entry.size, entry.mode = len(body), 0o644
            tar.addfile(entry, io.BytesIO(body))
    packed.seek(0)
    return packed


def accepted_beads(path):
    """Read the green commits and their parents from the approved chain that `pilot-run verify` prints."""
    try:
        with open_regular(path) as handle:
            raw = handle.read(CHAIN_LIMIT + 1)
        if len(raw) > CHAIN_LIMIT:
            raise ValueError('chain too large')
        chain = json.loads(raw.decode(), object_pairs_hook=unique_object)
        if not isinstance(chain, dict) or chain.get('schema') != 1 or not isinstance(chain.get('commits'), list):
            raise ValueError('not an approved chain')
        parent, beads = chain.get('base'), []
        if not isinstance(parent, str) or not SHA.fullmatch(parent):
            raise ValueError('invalid base')
        for entry in chain['commits']:
            if (not isinstance(entry, dict) or set(entry) != {'bead', 'stage', 'commit'}
                    or not all(isinstance(value, str) for value in entry.values())
                    or not BEAD.fullmatch(entry['bead']) or not SHA.fullmatch(entry['commit'])
                    or entry['stage'] not in ('red', 'green')):
                raise ValueError('invalid commit')
            if entry['stage'] == 'green':
                beads.append({'bead': entry['bead'], 'parent': parent, 'commit': entry['commit']})
            parent = entry['commit']
        if not beads:
            raise ValueError('no green commit')
    except (OSError, ValueError, RecursionError):
        raise Refused('invalid_chain') from None
    return beads


def in_module(path, tree):
    """Whether `go test ./...` at the root looks at the file's directory."""
    directories = path.split('/')[:-1]
    return not any(
        name in ('testdata', 'vendor') or name.startswith(('.', '_'))
        or '/'.join([*directories[:depth], 'go.mod']) in tree
        for depth, name in enumerate(directories, 1))


def list_mutants(sandboxes, beads):
    """Add to each bead its mutants, the files they are in and the changed files that have none."""
    files = {'mutate.go': MUTATOR.read_bytes()}
    for index, bead in enumerate(beads):
        before, after = bead['trees']
        changed = [path for path, body in sorted(after.items())
                   if path.endswith('.go') and not is_test(path) and before.get(path) != body]
        bead['files'] = [path for path in changed if in_module(path, after)]
        bead['files_not_mutated'] = [path for path in changed if path not in bead['files']]
        # The marker keeps the directory there for a bead without changed files.
        files[f'changes/{index}/new/none'] = b''
        for path in bead['files']:
            files[f'changes/{index}/new/{path}'] = after[path]
            if path in before:
                files[f'changes/{index}/old/{path}'] = before[path]
    with archive(files) as stdin:
        status, stdout, _ = sandboxes.run(stdin, LIST_MUTANTS, list(map(str, range(len(beads)))), seconds=120,
                                          limit=MUTANT_LIST_LIMIT, memory='1g', cpus='2')
    if status:
        raise Refused('infra_error')
    found = json.loads(stdout)
    if len(found) != len(beads):
        raise Refused('infra_error')
    for bead, listed in zip(beads, found):
        skipped = set(listed['not_mutated']) - {'none'}
        bead['files'] = [path for path in bead['files'] if path not in skipped]
        bead['files_not_mutated'] = sorted([*bead['files_not_mutated'], *skipped])
        bead['mutants'] = listed['mutants']
        if any(mutant['file'] not in bead['files'] for mutant in bead['mutants']):
            raise Refused('infra_error')
    if sum(len(bead['mutants']) for bead in beads) > MAX_MUTANTS:
        raise Refused('too_many_mutants')


def run_suite(sandboxes, tree):
    """Run `go test ./...` on {path: bytes} in a container of its own; return one of OUTCOMES."""
    with archive(tree) as stdin:
        status, stdout, out_of_memory = sandboxes.run(
            stdin, RUN_SUITE, list(map(str, (SUITE_OUTPUT_LIMIT, GO_TEST_SECONDS, SUITE_SECONDS))),
            seconds=SUITE_SECONDS + 60, limit=SUITE_OUTPUT_LIMIT + 65536, memory=SUITE_MEMORY, cpus='2')
    if status is None:
        # Everything in the container has a limit that ends sooner, so the suite kept it from ending.
        return 'timeout'
    if out_of_memory and status == 137:
        # The kernel ended the shell too, so there is no result to read.
        return 'out_of_memory'
    digest, body = stdout[:64], stdout[64:]
    if status or hashlib.sha256(body).hexdigest().encode() != digest:
        raise Refused('infra_error')
    header, _, events = body.partition(b'\n')
    go_status, kills, *binaries = map(int, header.split())
    return suite_outcome(go_status, bool(kills or out_of_memory), binaries, events)


def suite_outcome(go_status, out_of_memory, binaries, raw):
    """Classify a run by go test's status, the status of each test binary, and the events."""
    if out_of_memory:
        # Whatever else failed may have failed because of it.
        return 'out_of_memory'
    if go_status in (124, 137):
        return 'timeout'
    if len(raw) >= SUITE_OUTPUT_LIMIT:
        return 'output_limit'
    built, failed, timed_out = True, False, False
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict):
            continue
        action = event.get('Action')
        built &= action != 'build-fail'
        failed |= action == 'fail' and isinstance(event.get('Test'), str)
        timed_out |= action == 'output' and str(event.get('Output')).startswith('panic: test timed out after ')
    if not built:
        return 'not_built'
    if go_status == 0 and not binaries:
        raise Refused('no_tests')
    if go_status == 0 and not any(binaries):
        return 'survived'
    # A test binary exits 1 if its tests ran to an end and one failed. A panic
    # also counts as a failed test, but exits 2, and a signal gives more than 128.
    # Code under test that calls os.Exit(1) fails no test.
    if failed and 1 in binaries:
        return 'caught'
    if any(binaries):
        return 'timeout' if timed_out else 'crash'
    # go test failed without a test binary that did.
    raise Refused('infra_error')


def mutated(tree, mutant):
    body = tree[mutant['file']]
    return tree | {mutant['file']: body[:mutant['start']] + mutant['replacement'].encode() + body[mutant['end']:]}


def answer(sandboxes, tree, mutant):
    """Return (outcome, None), or (None, reason) if the infrastructure gave none."""
    try:
        return run_suite(sandboxes, mutated(tree, mutant)), None
    except Refused as exc:
        return None, exc.reason
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, 'infra_error'


def run_mutants(sandboxes, beads):
    """Give every mutant its outcome, a few at a time."""
    # Only the main thread may take a stop signal: it ends the others.
    workers = ThreadPoolExecutor(MUTANTS_AT_ONCE, initializer=signal.pthread_sigmask,
                                 initargs=(signal.SIG_BLOCK, STOP_SIGNALS))
    failures = 0
    try:
        futures = {workers.submit(answer, sandboxes, bead['trees'][1], mutant): mutant
                   for bead in beads for mutant in bead['mutants']}
        for done, future in enumerate(as_completed(futures), 1):
            mutant = futures[future]
            mutant['outcome'], mutant['reason'] = future.result()
            failures += mutant['outcome'] is None
            if failures > MAX_INFRASTRUCTURE_FAILURES:
                raise Refused('infra_error')
            if done % 25 == 0 or done == len(futures):
                print(f'{done} of {len(futures)} mutants done', file=sys.stderr, flush=True)
    finally:
        with defer_interrupts():
            if sys.exc_info()[0]:
                sandboxes.stop()
            workers.shutdown(wait=True, cancel_futures=True)
    return failures


def bead_report(bead):
    def listed(wanted, *extra):
        fields = ('file', 'line', 'column', 'function', 'operator', 'before', 'after', 'source', *extra)
        return [{field: mutant[field] for field in fields} for mutant in bead['mutants'] if wanted(mutant['outcome'])]

    counts = {outcome: sum(mutant['outcome'] == outcome for mutant in bead['mutants']) for outcome in OUTCOMES}
    return {
        **{key: bead[key] for key in ('bead', 'parent', 'commit', 'files', 'files_not_mutated')},
        'mutants': len(bead['mutants']),
        **{outcome: counts[outcome] for outcome in ('not_built', 'caught', 'survived')},
        'abnormal': {outcome: counts[outcome] for outcome in ABNORMAL},
        'infrastructure_failed': sum(mutant['outcome'] is None for mutant in bead['mutants']),
        'survivors': listed(lambda outcome: outcome == 'survived'),
        'abnormal_mutants': listed(lambda outcome: outcome in ABNORMAL, 'outcome'),
        'infrastructure_failures': listed(lambda outcome: outcome is None, 'reason'),
    }


def report(args, result):
    beads = accepted_beads(args.chain)
    for bead in beads:
        # The parent and the green commit, checked as the oracle checks a base and its candidate.
        bead['trees'] = extract(argparse.Namespace(bundle=args.bundle, base=bead['parent'], candidate=bead['commit']))
        if 'go.mod' not in bead['trees'][1]:
            raise Refused('no_go_module')
    with Sandboxes() as sandboxes:
        sandboxes.fill_cache()
        list_mutants(sandboxes, beads)
        for bead in beads:
            outcome = run_suite(sandboxes, bead['trees'][1])
            if outcome != 'survived':
                # Without a passing suite, a failure says nothing about the mutant.
                result.update(bead=bead['bead'], unmodified_suite='failed' if outcome == 'caught' else outcome)
                raise Refused('unmodified_suite_fails')
        failures = run_mutants(sandboxes, beads)
    result['beads'] = [bead_report(bead) for bead in beads]
    return 'incomplete' if failures else 'completed'


def interrupted(_signum, _frame):
    # Cleanup has its own time limits. A second signal must not cut it short.
    for sig in STOP_SIGNALS:
        signal.signal(sig, signal.SIG_IGN)
    raise Refused('interrupted')


def main():
    parser = VerdictParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('bundle', type=Path, help='exported bundle that holds every accepted commit')
    parser.add_argument('chain', type=Path, help='approved chain, as pilot-run verify prints it')
    for sig in STOP_SIGNALS:
        signal.signal(sig, interrupted)
    result = {'schema': 1, 'check': 'mutants', 'gate': False, 'note': NOTE, 'image': IMAGE}
    try:
        reason = report(parser.parse_args(), result)
    except Refused as exc:
        reason = exc.reason
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        reason = 'infra_error'
    print(json.dumps(dict(result, reason=reason), sort_keys=True))
    # Whether every mutant was tried. What came of it is in the report, never in the exit status.
    return 0 if reason == 'completed' else 3


if __name__ == '__main__':
    raise SystemExit(main())
