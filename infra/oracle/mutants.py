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
from catalog_diagnostics import extract_files, is_test  # noqa: E402

NOTE = 'Diagnostic only. Not a gate: a survivor is a lead to check, not a fault in the candidate.'
MUTATOR = Path(__file__).resolve().with_name('mutate.go')
CHAIN_LIMIT = 64 * 1024
BEAD = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}')
MAX_MUTANTS = 3000
MUTANT_LIST_LIMIT = 16 * 1024 * 1024
MUTANTS_AT_ONCE = 4
# For each package's test binary, from its start, so it also ends one that hangs before its first test.
TEST_SECONDS = 30
# For the build and every package. timeout(1) kills the run 5 s after this.
SUITE_SECONDS = 120
SUITE_OUTPUT_LIMIT = 2 * 1024 * 1024
# The files a container writes are held in memory and count towards this.
SUITE_MEMORY = '1g'
# With more mutants than this without an answer, Docker is the problem and no more are tried.
MAX_INFRASTRUCTURE_FAILURES = 5
# Only these say something about the tests.
VERDICTS = ('caught', 'survived')
ABNORMAL = ('out_of_memory', 'scratch_full', 'timeout', 'output_limit', 'crash', 'no_tests')
OUTCOMES = ('not_built', *VERDICTS, *ABNORMAL)
EXITED = re.compile(r'mutants: exit ([0-9]{1,3})\n')

# Tests get a temporary directory of their own: one that they fill must not end a build.
GO = r'''
export HOME=/tmp/home GOCACHE=/tmp/cache GOPATH=/tmp/gopath GOTMPDIR=/tmp/build TMPDIR=/scratch
export GOTOOLCHAIN=local GOENV=off GOWORK=off GOPROXY=off GOSUMDB=off CGO_ENABLED=0 GOFLAGS=
mkdir -p "$HOME" "$GOCACHE" "$GOTMPDIR" /tmp/work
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
# go list names the files that go test compiles here.
LIST_MUTANTS = USE_CACHE + r'''
cd /tmp/work
go build -o /tmp/mutate mutate.go
cd new
go list -e -json=Dir,GoFiles ./... > /tmp/packages
exec /tmp/mutate /tmp/work/new /tmp/work/old < /tmp/packages
'''
# The results have a file system of their own, which a test that fills its own does not touch.
# Each test binary's exit status goes into its package's output, so the events tell whose it is.
# Vet is off: it would reject a mutant such as x != 1 || x != 2 that no test noticed.
RUN_SUITE = USE_CACHE + r'''
limit=$1 test_seconds=$2 suite_seconds=$3
cat > /run/mutants/test <<'END'
limit=$1
shift
timeout --kill-after=1s "${limit}s" "$@"
status=$?
# timeout(1) gives 137, not 124, for a binary that ignored its first signal.
if [ "$status" = 137 ] && [ "$SECONDS" -ge "$limit" ]; then status=124; fi
printf '\nmutants: exit %s\n' "$status"
exit "$status"
END
cd /tmp/work
set +e
timeout --kill-after=5s "${suite_seconds}s" go test -json -count=1 -vet=off \
    -exec "bash /run/mutants/test $test_seconds" ./... 2> /dev/null | head -c "$limit" > /run/mutants/events
status=${PIPESTATUS[0]}
# Not every kernel counts these. Docker's own OOMKilled then has to do.
kills=$(sed -n 's/^oom_kill //p' /sys/fs/cgroup/memory.events 2> /dev/null)
full=$(df --output=avail /tmp /scratch | awk 'NR > 1 && $1 < 1024 { full = 1 } END { print full + 0 }')
set -e
{
    echo "$status ${kills:-0} $full"
    cat /run/mutants/events
} > /run/mutants/result
sha256sum < /run/mutants/result | head -c 64
exec cat /run/mutants/result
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
        left = True
        try:
            with defer_interrupts():
                self.stop()
                try:
                    removed = docker('volume', 'rm', '-f', self.cache).returncode == 0
                except subprocess.TimeoutExpired:
                    removed = False
                left = bool(self.names) or not removed
        finally:
            # That something may remain is the answer, also when a stop signal waited for the cleanup.
            if left:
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
                    memory='4g', cpus='4', fill=True)[0] != 0:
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
            '--tmpfs', '/tmp:rw,nosuid,nodev,exec,size=768m,mode=1777',
            '--tmpfs', '/scratch:rw,nosuid,nodev,exec,size=256m,mode=1777',
            '--tmpfs', '/run/mutants:rw,nosuid,nodev,noexec,size=8m,mode=1777', '--log-driver', 'none',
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


def archive(files, executable=()):
    """Pack {path: bytes} as an open temporary file. The paths in `executable` get that mode."""
    packed = tempfile.TemporaryFile()
    with tarfile.open(fileobj=packed, mode='w') as tar:
        for path, body in files.items():
            entry = tarfile.TarInfo(path)
            entry.size, entry.mode = len(body), 0o755 if path in executable else 0o644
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


def list_mutants(sandboxes, bead):
    """Add to a bead its mutants, the changed files they are in and the functions with a changed line."""
    before, after = bead['trees']
    files = {'mutate.go': MUTATOR.read_bytes()}
    files.update((f'new/{path}', body) for path, body in after.items())
    files.update((f'old/{path}', body) for path, body in before.items() if path.endswith('.go'))
    with archive(files) as stdin:
        status, stdout, _ = sandboxes.run(stdin, LIST_MUTANTS, [], seconds=120,
                                          limit=MUTANT_LIST_LIMIT, memory='1g', cpus='2')
    if status != 0:
        raise Refused('infra_error')
    found = json.loads(stdout)
    if not {entry['file'] for entry in found['mutants']} <= set(found['files']) <= set(bead['files_not_mutated']):
        raise Refused('infra_error')
    bead.update(found, files_not_mutated=[path for path in bead['files_not_mutated'] if path not in found['files']])


def run_suite(sandboxes, tree, executable=()):
    """Run `go test ./...` on {path: bytes} in a container of its own; return one of OUTCOMES."""
    with archive(tree, executable) as stdin:
        status, stdout, out_of_memory = sandboxes.run(
            stdin, RUN_SUITE, list(map(str, (SUITE_OUTPUT_LIMIT, TEST_SECONDS, SUITE_SECONDS))),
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
    go_status, kills, scratch_full = map(int, header.split())
    return suite_outcome(go_status, bool(kills or out_of_memory), bool(scratch_full), events)


def suite_outcome(go_status, out_of_memory, scratch_full, raw):
    """Give a run that Docker completed its one outcome. Whatever is not plainly caught or survived is neither."""
    # With one of these, whatever else failed may have failed because of it.
    if out_of_memory:
        return 'out_of_memory'
    if scratch_full:
        return 'scratch_full'
    if go_status in (124, 137):
        return 'timeout'
    if len(raw) >= SUITE_OUTPUT_LIMIT:
        return 'output_limit'
    packages = {}
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict):
            continue
        action, package, test, output = map(event.get, ('Action', 'Package', 'Test', 'Output'))
        if action == 'build-fail':
            return 'not_built'
        if not isinstance(package, str):
            continue
        seen = packages.setdefault(package, {'exit': None, 'running': set(), 'pass': 0, 'fail': 0})
        if isinstance(output, str) and (exited := EXITED.fullmatch(output)):
            seen['exit'] = int(exited[1])
        if isinstance(test, str):
            if action == 'run':
                seen['running'].add(test)
            elif action in ('pass', 'fail', 'skip'):
                seen['running'].discard(test)
                if action != 'skip':
                    seen[action] += 1
    ended = [seen for seen in packages.values() if seen['exit'] is not None]
    if any(seen['exit'] == 124 for seen in ended):
        return 'timeout'
    # A test binary exits 1 if its tests ran to an end and one failed. A panic also counts as a failed
    # test, but exits 2. Code that calls os.Exit(1) fails no test or leaves one running.
    failed = [seen for seen in ended if seen['exit']]
    if any(seen['exit'] != 1 or not seen['fail'] or seen['running'] for seen in failed):
        return 'crash'
    if failed:
        return 'caught'
    if go_status:
        return 'crash' if ended else 'not_built'
    return 'survived' if any(seen['pass'] for seen in ended) else 'no_tests'


def mutated(tree, mutant):
    body = tree[mutant['file']]
    return tree | {mutant['file']: body[:mutant['start']] + mutant['replacement'].encode() + body[mutant['end']:]}


def answer(sandboxes, bead, mutant=None):
    """Run a mutant or the unmodified suite; return (outcome, None), or (None, reason) if Docker gave none."""
    try:
        tree = bead['trees'][1]
        return run_suite(sandboxes, mutated(tree, mutant) if mutant else tree, bead['executable']), None
    except Refused as exc:
        return None, exc.reason
    except (OSError, ValueError, subprocess.SubprocessError):
        return None, 'infra_error'


def run_mutants(sandboxes, beads):
    """Give mutants their outcome, a few at a time. Those it does not get to stay without one."""
    # Only the main thread may take a stop signal: it ends the others.
    workers = ThreadPoolExecutor(MUTANTS_AT_ONCE, initializer=signal.pthread_sigmask,
                                 initargs=(signal.SIG_BLOCK, STOP_SIGNALS))
    failures, finished = 0, False
    try:
        listed = [(bead, mutant) for bead in beads for mutant in bead['mutants']]
        futures = {workers.submit(answer, sandboxes, bead, mutant): mutant for bead, mutant in listed[:MAX_MUTANTS]}
        for done, future in enumerate(as_completed(futures), 1):
            mutant = futures[future]
            mutant['outcome'], mutant['reason'] = future.result()
            failures += mutant['outcome'] is None
            if failures > MAX_INFRASTRUCTURE_FAILURES:
                break
            if done % 25 == 0 or done == len(futures):
                print(f'{done} of {len(futures)} mutants done', file=sys.stderr, flush=True)
        else:
            finished = True
    finally:
        with defer_interrupts():
            if not finished:
                sandboxes.stop()
            workers.shutdown(wait=True, cancel_futures=True)


def complete(bead):
    """Whether the bead's suite passed unmodified and every mutant was tried."""
    return bead['unmodified_suite'] == 'passed' and all(mutant.get('outcome') for mutant in bead['mutants'])


def bead_report(bead):
    def listed(wanted, *extra):
        fields = ('file', 'line', 'column', 'function', 'operator', 'before', 'after', 'source', *extra)
        return [{field: mutant[field] for field in fields} for mutant in tried if wanted(mutant['outcome'])]

    tried = [mutant for mutant in bead['mutants'] if 'outcome' in mutant]
    counts = {outcome: sum(mutant['outcome'] == outcome for mutant in tried) for outcome in OUTCOMES}
    judged = {(mutant['file'], mutant['declaration']) for mutant in tried if mutant['outcome'] in VERDICTS}
    return {
        **{key: bead[key] for key in ('bead', 'parent', 'commit', 'unmodified_suite', 'files', 'files_not_mutated')},
        'judged': bool(judged),
        'functions_not_judged': [entry for entry in bead['functions'] if (entry['file'], entry['line']) not in judged],
        'mutants': len(bead['mutants']),
        **{outcome: counts[outcome] for outcome in ('not_built', *VERDICTS)},
        'abnormal': {outcome: counts[outcome] for outcome in ABNORMAL},
        'infrastructure_failed': sum(mutant['outcome'] is None for mutant in tried),
        'not_tried': len(bead['mutants']) - len(tried),
        'survivors': listed(lambda outcome: outcome == 'survived'),
        'abnormal_mutants': listed(lambda outcome: outcome in ABNORMAL, 'outcome'),
        'infrastructure_failures': listed(lambda outcome: outcome is None, 'reason'),
    }


def report(args, result):
    beads = accepted_beads(args.chain)
    for bead in beads:
        # The parent and the green commit, checked as the oracle checks a base and its candidate.
        (before, _), (after, executable) = extract_files(
            argparse.Namespace(bundle=args.bundle, base=bead['parent'], candidate=bead['commit']))
        if 'go.mod' not in after:
            raise Refused('no_go_module')
        changed = sorted(path for path, body in after.items()
                         if path.endswith('.go') and not is_test(path) and before.get(path) != body)
        bead.update(trees=(before, after), executable=executable, unmodified_suite='not_run',
                    files=[], files_not_mutated=changed, functions=[], mutants=[])
    with Sandboxes() as sandboxes:
        try:
            sandboxes.fill_cache()
            for bead in beads:
                outcome, _ = answer(sandboxes, bead)
                # Without a passing suite, a failure says nothing about a mutant, so the bead gets none.
                bead['unmodified_suite'] = {'survived': 'passed', 'caught': 'failed',
                                            None: 'infrastructure_failed'}.get(outcome, outcome)
                if outcome == 'survived':
                    list_mutants(sandboxes, bead)
            run_mutants(sandboxes, beads)
        finally:
            # Whatever ends the run, what is finished stands.
            with defer_interrupts():
                result['beads'] = [bead_report(bead) for bead in beads]
    return 'completed' if all(map(complete, beads)) else 'incomplete'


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
    # Whether every bead's mutants were all tried. What came of it is in the report, never in the exit status.
    return 0 if reason == 'completed' else 3


if __name__ == '__main__':
    raise SystemExit(main())
