#!/usr/bin/env python3
"""Host diagnostics for an exported Catalog candidate. They inform a person; they are never a gate."""
import argparse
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
import uuid

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from catalog import (  # noqa: E402
    IMAGE, PROXIES, SHA, STOP_SIGNALS, Refused, VerdictParser,
    bounded_output, defer_interrupts, interrupted, open_regular,
)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests/catalog-batch'))
import implementations  # noqa: E402

NOTE = 'Diagnostic only. Not a gate: it neither accepts nor rejects a candidate.'
TREE_LIMIT = 16 * 1024 * 1024
JOB_OUTPUT_LIMIT = 2 * 1024 * 1024
# The host holds this output in memory, so the total does not grow with the number of jobs.
TOTAL_OUTPUT_LIMIT = 64 * 1024 * 1024
# Each file is another job. An 8-bead plan writes eight test files, plus any edit to the seed's own.
MAX_TEST_FILES = 16
JOBS_AT_ONCE = 4
# go test's own limit ends a hanging test first, so its output still names the tests that ran.
GO_TEST_SECONDS = 60
# Also covers the build. timeout(1) kills the job 5 s after this.
JOB_SECONDS = 120
TEST_FUNCTION = re.compile(r'(?m)^func\s+((?:Test|Fuzz|Example)\w*)\s*\(')
# Git only: no checkout, hooks, attributes or configuration from the bundle are used.
EXTRACT = r'''
set -eu
export HOME=/tmp GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_NO_REPLACE_OBJECTS=1
base=$1
candidate=$2
mkdir /tmp/repo /tmp/out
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
for name in base candidate; do
    if [ "$name" = base ]; then sha=$base; else sha=$candidate; fi
    tree=$(git rev-parse "$sha^{tree}")
    git ls-tree -r -z "$tree" > /tmp/paths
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
    done < /tmp/paths
    mkdir "/tmp/out/$name"
    git archive --format=tar "$tree" > /tmp/tree.tar
    tar -xf /tmp/tree.tar -C "/tmp/out/$name"
done
exec tar -cf - -C /tmp/out base candidate
'''
# Each job is one directory holding a complete Go package. The first job runs
# alone, which also compiles the standard library once for the others.
RUN_JOBS = r'''
set -u
export HOME=/tmp/home GOCACHE=/tmp/cache GOPATH=/tmp/gopath
export GOTOOLCHAIN=local GOENV=off GOWORK=off GOPROXY=off GOSUMDB=off CGO_ENABLED=0 GOFLAGS=-mod=readonly
limit=$1 go_seconds=$2 job_seconds=$3 at_once=$4
mkdir /tmp/home /tmp/jobs /tmp/results /tmp/scratch
tar -xf - -C /tmp/jobs || exit 30
run_job() {
    cd "/tmp/jobs/$1" || exit 30
    # A test that builds into a fixed path under the temporary directory must not meet another job's files.
    export TMPDIR="/tmp/scratch/$1"
    mkdir "$TMPDIR" || exit 30
    timeout --kill-after=5s "${job_seconds}s" go test -json -count=1 -timeout "${go_seconds}s" . 2> /dev/null |
        head -c "$limit" > "/tmp/results/$1.json"
    printf '%s %s\n' "${PIPESTATUS[0]}" "${PIPESTATUS[1]}" > "/tmp/results/$1.status"
}
export -f run_job
export limit go_seconds job_seconds
ls /tmp/jobs > /tmp/order
# run_job changes directory, so each call gets its own shell.
(run_job "$(head -n 1 /tmp/order)")
tail -n +2 /tmp/order | xargs -r -P "$at_once" -I '{}' bash -c 'run_job "$1"' job '{}' || exit 30
exec tar -cf - -C /tmp/results .
'''
EXTRACT_FAILURES = {20: 'invalid_bundle', 21: 'sha_mismatch', 22: 'not_descendant',
                    23: 'no_change', 24: 'unsupported_tree'}


def sandbox(stdin, script, args, *, seconds, limit, scratch, memory, cpus):
    """Run a script in a networkless container whose only input is stdin."""
    name = f'gascity-diagnostic-{uuid.uuid4().hex}'
    command = [
        'docker', 'create', '-i', '--name', name, '--pull', 'never',
        '--label', f'org.gascity.diagnostic.pid={os.getpid()}',
        '--network', 'none', '--read-only', '--cap-drop', 'ALL',
        '--security-opt', 'no-new-privileges', '--user', '65534:65534',
        '--pids-limit', '512', '--memory', memory, '--memory-swap', memory, '--cpus', cpus,
        '--tmpfs', f'/tmp:rw,nosuid,nodev,{scratch},mode=1777', '--log-driver', 'none',
        '--entrypoint', '/bin/bash',
    ]
    # Docker otherwise injects proxies from the operator's client config.
    for key in PROXIES:
        command.extend(['--env', f'{key}=', '--env', f'{key.lower()}='])
    command.extend([IMAGE, '-c', script, 'diagnostic', *args])
    try:
        # Finish the create request before handling a stop signal, so cleanup
        # can see the resulting container even if the operator interrupted us.
        with defer_interrupts():
            subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           check=True, timeout=15, start_new_session=True)
        status, stdout, _ = bounded_output(['docker', 'start', '-ai', name], stdin, seconds, limit,
                                           ('sandbox_timeout',), ('sandbox_output_limit',), shared_limit=True)
        state = json.loads(subprocess.check_output(
            ['docker', 'inspect', '--format', '{{json .State}}', name], stderr=subprocess.DEVNULL, timeout=15))
        if state['Status'] != 'exited' or state['Error'] or state['OOMKilled'] or state['ExitCode'] != status:
            raise Refused('infra_error')
        return status, stdout
    finally:
        with defer_interrupts():
            cleanup = subprocess.run(['docker', 'rm', '-f', name], capture_output=True,
                                     timeout=15, start_new_session=True)
            if cleanup.returncode and b'No such container' not in cleanup.stderr:
                raise Refused('cleanup_failed')


def tar_members(data):
    """Yield (name, bytes) for the regular files of a tar the sandbox produced."""
    for name, body, _ in tar_files(data):
        yield name, body


def tar_files(data):
    """Yield (name, bytes, whether it is executable) for the regular files of a tar the sandbox produced.

    Nothing is written to the host: the contents stay in memory.
    """
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as archive:
            for member in archive:
                parts = member.name.removeprefix('./').split('/')
                if member.isdir():
                    continue
                plain = member.type in (tarfile.REGTYPE, tarfile.AREGTYPE) and member.sparse is None
                # Code under test can reach the sandbox's output, and a sparse
                # member may declare far more data than the archive holds.
                if not plain or member.size > len(data) or any(part in ('', '.', '..') for part in parts):
                    raise Refused('unsupported_tree')
                yield '/'.join(parts), archive.extractfile(member).read(), bool(member.mode & 0o100)
    except tarfile.TarError:
        raise Refused('infra_error') from None


def extract(args):
    """Return the base and candidate trees as {path: bytes}, checked as the oracle checks them."""
    (base, _), (candidate, _) = extract_files(args)
    return base, candidate


def extract_files(args):
    """Return for the base and the candidate ({path: bytes}, the executable paths), checked as for `extract`."""
    try:
        bundle = open_regular(args.bundle)
    except (OSError, ValueError):
        raise Refused('invalid_bundle') from None
    with bundle:
        status, output = sandbox(bundle, EXTRACT, [args.base, args.candidate], seconds=90, limit=TREE_LIMIT,
                                 scratch='noexec,size=256m', memory='512m', cpus='1')
    if status in EXTRACT_FAILURES:
        raise Refused(EXTRACT_FAILURES[status])
    if status:
        raise Refused('infra_error')
    trees = {'base': ({}, set()), 'candidate': ({}, set())}
    for name, body, executable in tar_files(output):
        side, _, path = name.partition('/')
        if side not in trees or not path:
            raise Refused('infra_error')
        files, executables = trees[side]
        files[path] = body
        if executable:
            executables.add(path)
    return trees['base'], trees['candidate']


def is_test(path):
    return path.endswith('_test.go')


def jobs_deadline(count):
    """Seconds in which every job can use its whole limit, so a hanging test cannot cost the report."""
    rounds = 1 + -(-(count - 1) // JOBS_AT_ONCE)
    return rounds * (JOB_SECONDS + 5) + 60


def run_jobs(jobs):
    """Run `go test` on each {path: bytes} package in one sandbox; return {job: (status, tests)}.

    `tests` maps a test name to pass, fail, skip or unfinished (it started and
    never reported), or is None if no test could start.
    """
    order = {f'{index:03d}': name for index, name in enumerate(jobs)}
    with tempfile.TemporaryFile() as stdin:
        with tarfile.open(fileobj=stdin, mode='w') as archive:
            for directory, name in order.items():
                for path, body in jobs[name].items():
                    entry = tarfile.TarInfo(f'{directory}/{path}')
                    entry.size, entry.mode = len(body), 0o644
                    archive.addfile(entry, io.BytesIO(body))
        stdin.seek(0)
        print(f'running go test on {len(jobs)} packages in one sandbox; this can take several minutes',
              file=sys.stderr, flush=True)
        limits = [JOB_OUTPUT_LIMIT, GO_TEST_SECONDS, JOB_SECONDS, JOBS_AT_ONCE]
        status, output = sandbox(stdin, RUN_JOBS, list(map(str, limits)), seconds=jobs_deadline(len(jobs)),
                                 limit=min(len(jobs) * (JOB_OUTPUT_LIMIT + 4096) + 65536, TOTAL_OUTPUT_LIMIT),
                                 scratch='exec,size=2g', memory='4g', cpus='4')
    if status:
        raise Refused('infra_error')
    files = dict(tar_members(output))
    results = {}
    for directory, name in order.items():
        try:
            exit_status, head_status = map(int, files[f'{directory}.status'].split())
            raw = files[f'{directory}.json']
        except (KeyError, ValueError):
            raise Refused('infra_error') from None
        results[name] = job_result(exit_status, head_status, raw)
    return results


def job_result(exit_status, head_status, raw):
    if head_status or len(raw) >= JOB_OUTPUT_LIMIT:
        return 'output_limit', {}
    events = []
    for line in raw.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(event, dict):
            events.append(event)
    if any(event.get('Action') == 'build-fail' for event in events):
        return 'build_failed', None
    tests = {}
    for event in events:
        if not isinstance(event.get('Test'), str):
            continue
        if event.get('Action') == 'run':
            # Stays if the test hangs or the process ends under it: go test then reports only the package.
            tests[event['Test']] = 'unfinished'
        elif event.get('Action') in ('pass', 'fail', 'skip'):
            tests[event['Test']] = event['Action']
    if exit_status in (124, 137):
        return 'timeout', tests
    if exit_status not in (0, 1):
        return 'error', tests
    if exit_status and not tests:
        # The package failed before any test started, e.g. in TestMain or init.
        return 'no_test_results', None
    return ('pass' if exit_status == 0 else 'fail'), tests


def test_names(files):
    return {name for body in files.values() for name in TEST_FUNCTION.findall(body.decode(errors='replace'))}


def declared(tests, files):
    """Keep the results of tests declared in `files`, including their subtests."""
    names = test_names(files)
    return {name: outcome for name, outcome in tests.items() if name.partition('/')[0] in names}


def test_quality(args, result):
    base, candidate = extract(args)
    tests = {path: body for path, body in candidate.items() if '/' not in path and is_test(path)}
    written = {path: body for path, body in tests.items() if base.get(path) != body}
    if len(written) > MAX_TEST_FILES:
        raise Refused('too_many_test_files')
    result['test_files'] = sorted(written)
    if not written:
        raise Refused('no_worker_tests')
    good = {path: body for path, body in implementations.reference().items() if not is_test(path)}
    kept = {path: body for path, body in tests.items() if path not in written}
    jobs = {'reference': good | tests}
    # Used only to name the file at fault if the tests do not run together.
    jobs.update((f'alone:{path}', good | kept | {path: body}) for path, body in written.items())
    jobs.update((f'fault:{name}', implementations.faulty(name, good) | tests) for name in implementations.FAULTS)
    results = run_jobs(jobs)
    status, outcomes = results['reference']
    if outcomes is None:
        result['reference'] = {'outcome': status, 'files_not_running_alone': sorted(
            path for path in written if results[f'alone:{path}'][1] is None)}
        return 'tests_do_not_run_with_reference'
    outcomes = declared(outcomes, written)
    trusted = {name for name, outcome in outcomes.items() if outcome == 'pass'}
    result['reference'] = {
        'outcome': status,
        'tests_passing': len(trusted),
        'tests_rejecting_reference': sorted(name for name, outcome in outcomes.items() if outcome == 'fail'),
        'tests_skipped': sorted(name for name, outcome in outcomes.items() if outcome == 'skip'),
        'tests_unfinished': sorted(name for name, outcome in outcomes.items() if outcome == 'unfinished'),
        'tests_not_run': sorted(test_names(written) - set(outcomes)),
    }
    caught, uncaught, inconclusive = [], [], []
    for name in implementations.FAULTS:
        fault_status, fault_outcomes = results[f'fault:{name}']
        # Only a test the reference passes says anything by failing.
        if fault_outcomes is not None and any(fault_outcomes.get(test) == 'fail' for test in trusted):
            caught.append(name)
        # A trusted test or subtest that hung or never ran on the fault might have caught it.
        elif fault_status in ('pass', 'fail') and all(
                fault_outcomes.get(test, 'unfinished') != 'unfinished' for test in trusted):
            uncaught.append(name)
        else:
            inconclusive.append(name)
    result['faults'] = {'total': len(implementations.FAULTS), 'caught': len(caught),
                        'uncaught': uncaught, 'inconclusive': inconclusive}
    return 'completed'


def public_checks(args, result):
    _, candidate = extract(args)
    fixtures = implementations.fixture_tests()
    source = {path: body for path, body in candidate.items() if not is_test(path)}
    result['fixture_tests'] = sorted(fixtures)
    status, outcomes = run_jobs({'candidate': source | fixtures})['candidate']
    result['outcome'] = status
    if outcomes is None:
        # no_test_results: it built, then ended before any test started, as from a panic in init.
        return ('fixture_tests_did_not_run' if status == 'no_test_results'
                else 'candidate_does_not_build_with_fixture_tests')
    outcomes = declared(outcomes, fixtures)
    expected = test_names(fixtures)
    result['tests'] = {
        'passed': sum(outcome == 'pass' for outcome in outcomes.values()),
        'failed': sorted(name for name, outcome in outcomes.items() if outcome == 'fail'),
        'not_run': sorted(name for name in expected if outcomes.get(name) not in ('pass', 'fail')),
    }
    return 'completed'


def main():
    parser = VerdictParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('check', choices=('test-quality', 'public-checks'))
    parser.add_argument('bundle', type=Path)
    parser.add_argument('base', help='trusted base commit SHA')
    parser.add_argument('candidate', help='candidate commit SHA')
    for sig in STOP_SIGNALS:
        signal.signal(sig, interrupted)
    result = {'schema': 1, 'gate': False, 'note': NOTE, 'image': IMAGE}
    status = 3
    try:
        args = parser.parse_args()
        result['check'] = args.check
        if not all(SHA.fullmatch(sha) for sha in (args.base, args.candidate)):
            raise Refused('invalid_sha')
        result.update(base=args.base, candidate=args.candidate)
        reason = (test_quality if args.check == 'test-quality' else public_checks)(args, result)
        # The diagnostic ran. What it found is in the report, never in the exit status.
        status = 0
    except Refused as exc:
        reason = exc.reason
    except (OSError, ValueError, subprocess.SubprocessError):
        reason = 'infra_error'
    print(json.dumps(dict(result, reason=reason), sort_keys=True))
    return status


if __name__ == '__main__':
    raise SystemExit(main())
