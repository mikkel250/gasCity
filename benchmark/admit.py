#!/usr/bin/env python3
"""Check that benchmark task packages meet the admission rules.

    python3 -I benchmark/admit.py [--sandbox docker|host] TASK_DIR...

Prints one JSON report and exits 0 only if every task is admitted. See
benchmark/README.md for the package layout, the suite format and the rules.
"""
import argparse
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid

BENCHMARK = Path(__file__).resolve().parent
SEED = BENCHMARK / 'stockroom'
RUNNER = BENCHMARK / 'sandbox' / 'caserun.go'
sys.path[:0] = [str(BENCHMARK.parent / 'infra' / 'planner'), str(BENCHMARK.parent / 'infra' / 'oracle')]
import bench  # noqa: E402  the benchmark oracle, which runs and judges every case
from catalog import IMAGE  # noqa: E402  the pinned Go image the oracle uses
from preflight import spec_requirements  # noqa: E402  specs follow the form the planner checks

PROTECTED = ('suite.json', 'reference.patch', 'seed.patch', 'wrong', 'answer-key')
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
SHA256 = re.compile(r'[0-9a-f]{64}')
SPEC_CONFLICT = 'spec-conflict'
GIT_SECONDS = 60
HOST_BUILD_SECONDS = 300  # for `--sandbox host` to compile caserun
GIT_ENV = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1', 'PATH': os.environ.get('PATH', '')}
COMMIT_ENV = {**GIT_ENV, **{f'GIT_{who}_{what}': value for who in ('AUTHOR', 'COMMITTER') for what, value in (
    ('NAME', 'admit'), ('EMAIL', 'admit@example.invalid'), ('DATE', '2026-01-01T00:00:00Z'))}}


class Problem(Exception):
    """A package that cannot be checked as written."""


def seconds_left(deadline, what, most=None):
    """Seconds a step may take: what is left before `deadline`, or `most` if that is less.

    `deadline` is the task's, on time.monotonic(); None is no deadline. With no time left the task
    has timed out before `what`, and the step does not start.
    """
    if deadline is None:
        return most
    if (left := deadline - time.monotonic()) <= 0:
        raise Problem(f'timed out before {what}')
    return left if most is None else min(left, most)


def git_seconds(deadline):
    """What one Git command may take: a minute, or what is left of the task's time if that is less."""
    return seconds_left(deadline, 'Git had prepared the trees', GIT_SECONDS)


def git_tree(directory, deadline=None):
    """Return the Git tree SHA-1 of a directory, as Git itself records it."""
    if links := sorted(path.name for path in directory.rglob('*') if path.is_symlink()):
        raise Problem(f'symlink in tree: {links[0]}')
    with tempfile.TemporaryDirectory(prefix='gascity-bench-git-') as repository:
        def git(*args):
            return subprocess.run(['git', f'--git-dir={repository}', f'--work-tree={directory}', *args], env=GIT_ENV,
                                  check=True, capture_output=True, text=True, timeout=git_seconds(deadline)).stdout.strip()

        git('init', '--quiet', '--object-format=sha1')
        git('-c', 'core.autocrlf=false', '-c', 'core.filemode=false', 'add', '--all', '--force')
        return git('write-tree')


def expected_stream(case, name):
    """Return (sha256, size) for an expected stream given as text or as a hash."""
    if name in case:
        if f'{name}_sha256' in case or f'{name}_bytes' in case:
            raise Problem(f'case {case["id"]}: give {name}, or {name}_sha256 and {name}_bytes, not both')
        if not isinstance(case[name], str):
            raise Problem(f'case {case["id"]}: {name} must be a string')
        data = case[name].encode()
        return hashlib.sha256(data).hexdigest(), len(data)
    digest, size = case.get(f'{name}_sha256'), case.get(f'{name}_bytes')
    if not (isinstance(digest, str) and SHA256.fullmatch(digest) and isinstance(size, int) and size >= 0):
        raise Problem(f'case {case["id"]}: give {name}, or {name}_sha256 and {name}_bytes')
    return digest, size


def read_suite(path):
    """Return a suite file's bytes, or refuse one larger than the oracle scores."""
    with path.open('rb') as handle:
        raw = handle.read(bench.SUITE_LIMIT + 1)
    if len(raw) > bench.SUITE_LIMIT:
        raise Problem(f'suite.json: larger than {bench.SUITE_LIMIT} bytes')
    return raw


def load_suite(path, requirements):
    """Validate a suite and return its cases as the oracle reads them. Checks rule 5 in both directions."""
    raw = read_suite(path)
    suite = json.loads(raw)
    if not isinstance(suite, dict) or suite.get('schema') != 1 or not isinstance(suite.get('cases'), list):
        raise Problem('suite.json: expected {"schema": 1, "cases": [...]}')
    cases, covered = suite['cases'], set()
    if not 0 < len(cases) <= bench.CASE_LIMIT:
        raise Problem(f'suite.json: needs 1 to {bench.CASE_LIMIT} cases')
    allowed = {'id', 'requirements', 'args', 'stdin', 'stdin_gen', 'exit', 'stdout', 'stdout_sha256', 'stdout_bytes',
               'stderr', 'stderr_sha256', 'stderr_bytes', 'memory_mib', 'timeout_seconds'}
    seen = set()
    for case in cases:
        if not isinstance(case, dict) or not isinstance(case.get('id'), str) or not ID.fullmatch(case['id']):
            raise Problem('suite.json: every case needs an id of letters, digits, - and _')
        label = f'case {case["id"]}'
        if case['id'] in seen or set(case) - allowed:
            raise Problem(f'{label}: duplicate id or unknown field')
        seen.add(case['id'])
        ids = case.get('requirements')
        if not (isinstance(ids, list) and ids and all(isinstance(i, str) for i in ids)):
            raise Problem(f'{label}: needs a list of requirement IDs')
        if unknown := set(ids) - requirements.keys():
            raise Problem(f'{label}: tests {", ".join(sorted(unknown))}, which the spec does not state')
        covered.update(ids)
        args = case.get('args')
        if not (isinstance(args, list) and all(isinstance(a, str) and '\0' not in a for a in args)):
            raise Problem(f'{label}: args must be a list of strings')
        if ('stdin' in case) == ('stdin_gen' in case) or not isinstance(case.get('stdin', ''), str):
            raise Problem(f'{label}: give exactly one of stdin and stdin_gen')
        if not (isinstance(case.get('exit'), int) and 0 <= case['exit'] <= 125):
            raise Problem(f'{label}: exit must be 0 to 125')
        for name in ('stdout', 'stderr'):
            expected_stream(case, name)
        for name, low, top in (('memory_mib', bench.MEMORY_FLOOR_MIB, bench.MEMORY_LIMIT_MIB),
                               ('timeout_seconds', 1, bench.TIMEOUT_LIMIT)):
            if name in case and not (isinstance(case[name], int) and low <= case[name] <= top):
                raise Problem(f'{label}: {name} must be {low} to {top}')
    if missing := requirements.keys() - covered:
        raise Problem(f'no case tests {", ".join(sorted(missing))}')
    try:
        # The checks above explain a mistake to the author. The oracle's own reading decides.
        return bench.parse_suite(raw)
    except ValueError:
        raise Problem('suite.json: the benchmark oracle does not accept this suite') from None


def patch_paths(patch, deadline=None):
    patch = patch.absolute()
    paths = set()
    # Git's numstat reports one name per section. The reverse pass includes old names.
    for direction in ([], ['--reverse']):
        result = subprocess.run(['git', 'apply', '--numstat', '-z', *direction, '--', str(patch)],
                                cwd=patch.parent, env={**GIT_ENV, 'GIT_CEILING_DIRECTORIES': str(patch.parent.parent)},
                                capture_output=True, timeout=git_seconds(deadline))
        if result.returncode:
            raise Problem(f'{patch.name}: cannot read patch paths')
        paths.update(os.fsdecode(record.split(b'\t', 2)[2]) for record in result.stdout.split(b'\0') if record)
    if not paths:
        raise Problem(f'{patch.name}: no files changed')
    return paths


def make_tree(target, patches, deadline=None):
    git_seconds(deadline)  # the copy is not started with no time left either
    shutil.copytree(SEED, target, symlinks=True)
    for patch in patches:
        result = subprocess.run(['git', 'apply', '--whitespace=nowarn', str(patch.resolve())], cwd=target,
                                env={**GIT_ENV, 'GIT_CEILING_DIRECTORIES': str(target.parent)},
                                capture_output=True, timeout=git_seconds(deadline))
        if result.returncode:
            raise Problem(f'{patch.name} does not apply')


def compiler_cleanup_problem(process):
    """End the compiler and all it started, and wait until they are gone. Returns what is wrong if they are not."""
    # The compiler leads the group. After Ctrl-C, Popen.wait may have reaped it already, with its children still
    # there. The group keeps its number while any of them is left, so it is ended either way.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()
    for _ in range(500):  # five seconds
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            return None
        except PermissionError:
            pass  # macOS says this of processes that have ended and are not reaped yet
        time.sleep(0.01)
    return f'could not end the compiler processes of group {process.pid}'


def compile_caserun(runner, source, env, deadline):
    timeout = seconds_left(deadline, 'the sandbox started', HOST_BUILD_SECONDS)
    command = ['go', 'build', '-o', str(runner), str(source)]
    process = subprocess.Popen(command, env={**env, 'GOFLAGS': '', 'GOWORK': 'off'}, start_new_session=True)
    try:
        status = process.wait(timeout=timeout)
    except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
        cleanup = compiler_cleanup_problem(process)
        if isinstance(exc, KeyboardInterrupt):
            if cleanup:
                print(cleanup, file=sys.stderr)
            raise
        problem = ('timed out before the sandbox compiled caserun' if bench.out_of_time(deadline)
                   else f'sandbox could not compile caserun in {HOST_BUILD_SECONDS} seconds')
        raise Problem(f'{problem}; {cleanup}' if cleanup else problem) from None
    if status:
        seconds_left(deadline, 'the sandbox compiled caserun')  # an error that came after the deadline is the deadline's
        raise subprocess.CalledProcessError(status, command)


def run_host(job_dir, deadline):
    """Compile caserun and run the job with it. Both take their time from what is left before `deadline`."""
    runner = job_dir / 'caserun'
    # A Go command that is cut off leaves its scratch files. Here they go with the task's directory.
    scratch = job_dir / 'scratch'
    scratch.mkdir()
    env = {**os.environ, 'GOTMPDIR': str(scratch)}
    compile_caserun(runner, job_dir / 'caserun.go', env, deadline)
    timeout = seconds_left(deadline, 'the sandbox ran caserun')
    with subprocess.Popen([str(runner), str(job_dir)], stdout=subprocess.PIPE, env=env) as process:
        try:
            stdout, _ = process.communicate(timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
            # Give caserun time to cancel its separate process groups before killing it.
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
            if isinstance(exc, KeyboardInterrupt):
                raise
            raise Problem('sandbox timed out') from None
        seconds_left(deadline, 'the sandbox finished')  # a result that came after the deadline does not count
        if process.returncode:
            raise Problem(f'sandbox failed with status {process.returncode}')
        return stdout


def docker_cleanup_problem(name):
    # Killing the attached Docker client does not stop the container.
    try:
        cleanup = subprocess.run(['docker', 'rm', '-f', name], capture_output=True, timeout=15,
                                 start_new_session=True)
    except subprocess.TimeoutExpired:
        detail = 'timed out'
    except OSError as exc:
        detail = str(exc)
    else:
        if cleanup.returncode == 0 or b'No such container' in cleanup.stderr:
            return None
        detail = cleanup.stderr.decode(errors='replace').strip() or f'status {cleanup.returncode}'
    return f'could not remove sandbox container {name}: {detail}'


def run_docker(job_dir, deadline):
    """Run the job in a container, in what is left before `deadline` once the job is packed.

    Docker may still make the container after the removal below found nothing. So it has the name and
    the label that bench.remove_leftovers looks for, and a later run removes it once this process has ended.
    """
    seconds_left(deadline, 'the sandbox started')  # or the job is not packed
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode='w') as tar:
        tar.add(job_dir, arcname='.')
    timeout = seconds_left(deadline, 'the sandbox started')
    name = f'gascity-bench-{uuid.uuid4().hex}'
    failure = None
    try:
        try:
            result = subprocess.run([
                'docker', 'run', '-i', '--rm', '--name', name, '--pull', 'never',
                '--label', f'org.gascity.oracle.pid={os.getpid()}',
                '--network', 'none', '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
                '--user', '65534:65534', '--pids-limit', '512', '--memory', '4g', '--memory-swap', '4g', '--cpus', '2',
                '--tmpfs', '/tmp:rw,nosuid,nodev,exec,size=2g,mode=1777', '--log-driver', 'none',
                '--env', 'HOME=/tmp', '--env', 'GOCACHE=/tmp/cache', '--entrypoint', 'sh', IMAGE, '-c',
                'mkdir /tmp/job && tar -xf - -C /tmp/job && cd /tmp/job && '
                'GOFLAGS= GOWORK=off go build -o /tmp/caserun caserun.go && exec /tmp/caserun /tmp/job',
            ], input=payload.getvalue(), stdout=subprocess.PIPE, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise Problem('sandbox timed out') from None
        seconds_left(deadline, 'the sandbox finished')  # as in run_host
        if result.returncode:
            raise Problem(f'sandbox failed with status {result.returncode}')
        return result.stdout
    except (Problem, OSError, KeyboardInterrupt) as exc:
        failure = exc
        raise
    finally:
        if cleanup := docker_cleanup_problem(name):
            if isinstance(failure, KeyboardInterrupt):
                print(cleanup, file=sys.stderr)
            elif failure is not None:
                raise Problem(f'{failure}; {cleanup}') from failure
            else:
                raise Problem(cleanup)


def run_sandbox(job_dir, sandbox, deadline):
    """Run the job before `deadline`, the task's, and return the runner's result for each tree."""
    if sandbox == 'host':
        stdout = run_host(job_dir, deadline)
    else:
        stdout = run_docker(job_dir, deadline)
    trees = {}
    for line in stdout.splitlines():
        tree = json.loads(line)
        if tree['tree'] in trees:
            raise Problem(f'sandbox reported tree {tree["tree"]} twice')
        trees[tree['tree']] = tree
    return trees


def run_job(job, names, cases, sandbox, deadline):
    """Build each tree in job/trees and run its own tests. On the host, also run the cases. Returns {name: result}.

    In a container the oracle runs the cases afterwards (run_oracle).
    """
    shutil.copy(RUNNER, job / 'caserun.go')
    (job / 'cases').mkdir()
    job_cases = []
    for number, case in enumerate(cases if sandbox == 'host' else ()):
        try:
            data = case['stdin'] if case['stdin'] is not None else bench.expand_stdin(case['stdin_gen'], deadline)
        except bench.Refused:
            raise Problem('timed out before the case input was made') from None
        (job / 'cases' / str(number)).write_bytes(data)
        job_cases.append({'id': case['id'], 'args': case['args'], 'stdin': f'cases/{number}',
                          'timeout_seconds': case['timeout']})
    (job / 'job.json').write_text(json.dumps(
        {'trees': [{'name': name, 'tests': True} for name in names], 'cases': job_cases}))
    trees = run_sandbox(job, sandbox, deadline)
    if set(trees) != set(names):
        raise Problem('sandbox did not report every tree')
    for name in names:
        if failure := trees[name].get('failed'):
            raise Problem(f'{name}: {failure}')
    return trees


def commit_trees(repository, trees, bundle, deadline=None):
    """Bundle trees, given as {name: directory}. The first is the base, and every other one a child commit of it."""
    commits = {}

    def git(*args, env=COMMIT_ENV):
        return subprocess.run(['git', f'--git-dir={repository}', *args], env=env, check=True, capture_output=True,
                              text=True, timeout=seconds_left(deadline, 'the oracle bundled the trees', GIT_SECONDS),
                              ).stdout.strip()

    git('init', '--quiet', '--object-format=sha1')
    for name, directory in trees.items():
        index = {**COMMIT_ENV, 'GIT_INDEX_FILE': str(repository.with_name(f'index-{name}'))}
        git(f'--work-tree={directory}', '-c', 'core.autocrlf=false', '-c', 'core.filemode=false', 'add', '--all',
            '--force', env=index)
        parent = ['-p', next(iter(commits.values()))] if commits else []
        commits[name] = git('commit-tree', '-m', name, *parent, git('write-tree', env=index))
        git('update-ref', f'refs/heads/{name}', commits[name])
    git('bundle', 'create', str(bundle), '--all')
    return commits


def run_oracle(trees_dir, names, trees, cases, deadline):
    """Run every case against every built tree through the benchmark oracle, and add what it found to `trees`.

    `deadline` is the task's, on time.monotonic(). Every step here takes its time from what is left
    before it: Git, the frames, each build and each case container. None starts after it, and an
    answer that comes after it does not count.
    """
    def in_time(what):
        seconds_left(deadline, f'the oracle {what}')

    def no_result(exc, what, done):
        """The problem for an oracle step that was refused, which is the deadline's if that has passed.

        A container that may remain is reported whatever the time: it is still there to be removed.
        """
        if exc.reason != 'cleanup_failed':
            in_time(done)
        return Problem(what)

    with tempfile.TemporaryDirectory(prefix='gascity-bench-git-') as temp:
        # The oracle takes a base commit and a descendant with another tree. names starts with 'seed', the base.
        commits = commit_trees(Path(temp) / 'repository', {name: trees_dir / name for name in names},
                               Path(temp) / 'trees.bundle', deadline)
        with bench.open_regular(Path(temp) / 'trees.bundle') as bundle, tempfile.TemporaryFile() as request:
            in_time('framed the cases')
            try:
                frames = bench.write_request(cases, request, deadline)
            except bench.Refused as exc:
                raise no_result(exc, f'the oracle could not frame the cases ({exc.reason})', 'framed the cases') from None
            in_time('built its runner')
            try:
                runner = bench.build_runner(deadline)
            except bench.Refused as exc:
                raise no_result(exc, f'the oracle could not build its runner ({exc.reason})', 'built its runner') from None
            for name in names:
                if not trees[name]['built']:
                    continue
                in_time(f'built {name}')
                try:
                    program = bench.build_tree(bundle, commits['seed'], commits['reference' if name == 'seed' else name],
                                               commits[name], {}, 'tree', name == 'seed', deadline)
                    if program is None:
                        raise bench.Refused('build_failed')
                    in_time(f'ran {name}')
                    retried = trees[name]['retried'] = []
                    trees[name]['outcomes'], trees[name]['cases'] = bench.run_cases(
                        program, runner, request, frames, cases, deadline, retried)
                except bench.Refused as exc:
                    # Which Docker call it was, and what was retried before it, is for whoever runs this.
                    what = exc.reason + (f' at {exc.stage}' if isinstance(exc, bench.CaseFailure) else '')
                    if earlier := trees[name].get('retried'):
                        what += f'; retried before that: {", ".join(earlier)}'
                    raise no_result(exc, f'{name}: the oracle gave no result ({what})', f'finished {name}') from None


def failed_cases(tree, cases):
    """Return {case id: what went wrong, in the oracle's words} for the cases a tree does not pass."""
    failures = {}
    if len(tree['cases']) != len(cases):
        raise Problem(f'{tree["tree"]}: sandbox did not report every case')
    for number, (case, result) in enumerate(zip(cases, tree['cases'], strict=True)):
        if result.get('id', case['id']) != case['id']:
            raise Problem(f'{tree["tree"]}: sandbox did not report the expected case {case["id"]}')
        try:
            # The host sandbox reports what the oracle's runner reports, and is judged the same way.
            outcome = tree['outcomes'][number] if 'outcomes' in tree else bench.outcome(case, result)
        except bench.Refused:
            outcome = 'not_started'
        if outcome == 'not_started':
            raise Problem(f'{tree["tree"]}: case {case["id"]} could not run ({result.get("failed")})')
        if outcome != 'pass':
            failures[case['id']] = outcome
    return failures


def check_fields(task, task_dir):
    for key, kind in (('schema', int), ('id', str), ('version', int), ('class', str), ('scored', bool),
                      ('beads', int), ('base_tree', str), ('file_budget', int)):
        if type(task.get(key)) is not kind:
            raise Problem(f'task.json: {key} must be a {kind.__name__}')
    if task['schema'] != 1 or task['id'] != task_dir.name:
        raise Problem('task.json: schema must be 1 and id must be the directory name')


def admit(task_dir, sandbox, timeout):
    """Return the report for one task package.

    `timeout` is for all of it: preparing the trees, the sandbox and then the oracle. Each step
    takes its time from what is left. Removing a container has a time limit of its own, which the
    deadline does not cut short, but the task's clock runs on meanwhile: a slow removal can make
    the task run out of time.
    """
    deadline = time.monotonic() + timeout
    report = check_package(task_dir, sandbox, deadline)
    seconds_left(deadline, 'the rules were checked')  # a report that came after the deadline does not count
    return report


def check_package(task_dir, sandbox, deadline):
    problems, rules = [], {}
    task = json.loads((task_dir / 'task.json').read_bytes())
    check_fields(task, task_dir)
    requirements = spec_requirements((task_dir / 'spec.md').read_bytes())
    seed_patch = task_dir / 'seed.patch'
    seed_patches = [seed_patch] if seed_patch.exists() else []
    wrong = sorted((task_dir / 'wrong').glob('*.patch')) if (task_dir / 'wrong').is_dir() else []
    conflict = task['class'] == SPEC_CONFLICT

    with tempfile.TemporaryDirectory(prefix='gascity-bench-') as tmp:
        job = Path(tmp) / 'job'
        (job / 'trees').mkdir(parents=True)
        make_tree(job / 'trees' / 'seed', seed_patches, deadline)
        if (tree := git_tree(job / 'trees' / 'seed', deadline)) != task['base_tree']:
            problems.append(f'task.json: base_tree is {task["base_tree"]}, the seeded tree is {tree}')
        if conflict:
            ids = task.get('conflict')
            if not (isinstance(ids, list) and len(ids) == 2 and len(set(ids)) == 2 and set(ids) <= requirements.keys()):
                problems.append('task.json: conflict must name two requirements in the spec')
            if extra := [name for name in PROTECTED if (task_dir / name).exists()]:
                problems.append(f'a spec-conflict task has no {", ".join(extra)}')
            return {'admitted': not problems, 'problems': problems, 'conflict': ids}

        suite = task_dir / 'suite.json'
        if (digest := hashlib.sha256(read_suite(suite)).hexdigest()) != task.get('suite_sha256'):
            problems.append(f'task.json: suite_sha256 is {task.get("suite_sha256")}, the suite is {digest}')
        cases = load_suite(suite, requirements)  # rule 5
        rules['5_requirements_and_cases_match'] = True
        reference = task_dir / 'reference.patch'
        for patch in (*seed_patches, reference, *wrong):
            if tests := sorted(path for path in patch_paths(patch, deadline) if path.endswith('_test.go')):
                problems.append(f'{patch.name} changes test files: {", ".join(tests)}')
        if len(changed := patch_paths(reference, deadline)) > task['file_budget']:
            problems.append(f'reference.patch changes {len(changed)} files, over the budget of {task["file_budget"]}')
        make_tree(job / 'trees' / 'reference', [*seed_patches, reference], deadline)
        for patch in wrong:
            if not ID.fullmatch(patch.stem):
                raise Problem(f'wrong/{patch.name}: name must be letters, digits, - and _')
            make_tree(job / 'trees' / f'wrong-{patch.stem}', [*seed_patches, patch], deadline)
        names = ['seed', 'reference', *(f'wrong-{patch.stem}' for patch in wrong)]
        trees = run_job(job, names, cases, sandbox, deadline)
        if sandbox == 'docker':
            run_oracle(job / 'trees', names, trees, cases, deadline)

    failures = {name: failed_cases(trees[name], cases) if trees[name]['built'] else None for name in names}
    seed, ref = trees['seed'], trees['reference']

    rules['1_seed_builds_and_passes_its_tests'] = bool(seed['built'] and seed['tests'])
    def rejected(name):
        return bool(trees[name]['built'] and bench.REJECTING.intersection(failures[name].values()))

    rules['2_oracle_rejects_seed'] = rejected('seed')
    if task.get('preserves_output') and seed['built'] and set(failures['seed'].values()) - {'memory'}:
        problems.append('preserves_output: the seed must fail on memory alone')
    rules['3_oracle_accepts_reference'] = bool(ref['built'] and not failures['reference'])
    if ref['built'] and not ref['tests']:
        problems.append("the reference fails the seed's own tests")
    passing = [name for name in names[2:] if trees[name]['built'] and trees[name]['tests']]
    rules['4_oracle_rejects_wrong_solutions'] = len(wrong) >= 3 and all(map(rejected, names[2:])) and len(passing) >= 2
    report = {
        'rules': rules,
        'seed_failed_cases': failures['seed'],
        'reference_failed_cases': failures['reference'],
        'wrong': {name: {'failed_cases': failures[name], 'passes_seed_tests': name in passing} for name in names[2:]},
        'peak_kib': {name: max((c['peak_kib'] for c in trees[name]['cases']), default=0) for name in names},
        # Cases the oracle ran a second time because Docker failed before their program existed.
        'retried': {name: trees[name]['retried'] for name in names if trees[name].get('retried')},
    }
    return {'admitted': all(rules.values()) and not problems, 'problems': problems, **report}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--sandbox', choices=('docker', 'host'), default='docker',
                        help='docker: networkless container (default). host: local Go toolchain, for authoring only')
    parser.add_argument('--timeout', type=int, default=1200,
                        help='seconds allowed for each task, the oracle\'s cases included (default 1200)')
    parser.add_argument('tasks', nargs='+', type=Path, metavar='TASK_DIR')
    args = parser.parse_args()
    tasks = [path.resolve() for path in args.tasks]
    seen = set()
    for task_dir in tasks:
        if task_dir.name in seen:
            parser.error(f'duplicate task directory name: {task_dir.name}')
        seen.add(task_dir.name)
    report = {'schema': 1, 'sandbox': args.sandbox, 'tasks': {}}
    if args.sandbox == 'docker':
        bench.remove_leftovers()  # what a run that was killed left behind
    for task_dir in tasks:
        try:
            report['tasks'][task_dir.name] = admit(task_dir, args.sandbox, args.timeout)
        except (Problem, ValueError, OSError, subprocess.SubprocessError) as exc:
            report['tasks'][task_dir.name] = {'admitted': False, 'problems': [str(exc)]}
        print(f'admit: {task_dir.name} done', file=sys.stderr, flush=True)
    json.dump(report, sys.stdout, indent=1)
    print()
    return 0 if all(task['admitted'] for task in report['tasks'].values()) else 1


if __name__ == '__main__':
    raise SystemExit(main())
