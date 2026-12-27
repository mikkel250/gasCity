#!/usr/bin/env python3
"""Check that benchmark task packages meet the admission rules.

    python3 -I benchmark/admit.py [--sandbox docker|host] TASK_DIR...

Prints one JSON report and exits 0 only if every task is admitted. See
benchmark/README.md for the package layout, the suite format and the rules.
"""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import uuid

BENCHMARK = Path(__file__).resolve().parent
SEED = BENCHMARK / 'stockroom'
RUNNER = BENCHMARK / 'sandbox' / 'caserun.go'
sys.path[:0] = [str(BENCHMARK.parent / 'infra' / 'planner'), str(BENCHMARK.parent / 'infra' / 'oracle')]
from catalog import IMAGE  # noqa: E402  the pinned Go image the oracle uses
from preflight import spec_requirements  # noqa: E402  specs follow the form the planner checks

PROTECTED = ('suite.json', 'reference.patch', 'seed.patch', 'wrong')
CASE_LIMIT = 200
STDIN_LIMIT = 64 * 1024 * 1024
ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
SHA256 = re.compile(r'[0-9a-f]{64}')
STAMP = '%Y-%m-%dT%H:%M:%SZ'
PLACEHOLDER = re.compile(r'\{(t|[ir])(?:%([1-9][0-9]*))?(?:\+([0-9]+))?(?::0([1-9]))?\}')
SPEC_CONFLICT = 'spec-conflict'
GIT_ENV = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1', 'PATH': os.environ.get('PATH', '')}


class Problem(Exception):
    """A package that cannot be checked as written."""


def git_tree(directory):
    """Return the Git tree SHA-1 of a directory, as Git itself records it."""
    if links := sorted(path.name for path in directory.rglob('*') if path.is_symlink()):
        raise Problem(f'symlink in tree: {links[0]}')
    with tempfile.TemporaryDirectory(prefix='gascity-bench-git-') as repository:
        def git(*args):
            return subprocess.run(['git', f'--git-dir={repository}', f'--work-tree={directory}', *args],
                                  env=GIT_ENV, check=True, capture_output=True, text=True, timeout=60).stdout.strip()

        git('init', '--quiet', '--object-format=sha1')
        git('-c', 'core.autocrlf=false', '-c', 'core.filemode=false', 'add', '--all', '--force')
        return git('write-tree')


def expand_stdin(gen):
    """Expand a stdin_gen object into bytes. The same object always gives the same bytes."""
    if not isinstance(gen, dict) or set(gen) - {'header', 'repeat', 'start', 'step_seconds', 'seed', 'block', 'footer'}:
        raise Problem('stdin_gen: unknown or missing fields')
    repeat, block = gen.get('repeat'), gen.get('block')
    step, state = gen.get('step_seconds', 1), gen.get('seed', 0)
    if not (isinstance(repeat, int) and 0 < repeat <= 1_000_000 and isinstance(block, list) and block
            and all(isinstance(line, str) for line in block) and isinstance(step, int) and step >= 0
            and isinstance(state, int) and 0 <= state < 2 ** 64):
        raise Problem('stdin_gen: bad repeat, block, step_seconds or seed')
    try:
        start = datetime.strptime(gen.get('start', '2026-01-01T00:00:00Z'), STAMP).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        raise Problem('stdin_gen: bad start') from None
    header, footer = gen.get('header', ''), gen.get('footer', '')
    if not isinstance(header, str) or not isinstance(footer, str):
        raise Problem('stdin_gen: header and footer must be strings')
    out = bytearray()

    def append(text):
        data = text.encode()
        if len(out) + len(data) > STDIN_LIMIT:
            raise Problem('stdin_gen: more than 64 MiB')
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
        stamp = (start + timedelta(seconds=i * step)).strftime(STAMP)
        for line in block:
            append(PLACEHOLDER.sub(value, line) + '\n')
    append(footer)
    return bytes(out)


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


def load_suite(path, requirements):
    """Validate a suite and return its cases. Checks rule 5 in both directions."""
    suite = json.loads(path.read_bytes())
    if not isinstance(suite, dict) or suite.get('schema') != 1 or not isinstance(suite.get('cases'), list):
        raise Problem('suite.json: expected {"schema": 1, "cases": [...]}')
    cases, covered = suite['cases'], set()
    if not 0 < len(cases) <= CASE_LIMIT:
        raise Problem(f'suite.json: needs 1 to {CASE_LIMIT} cases')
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
        for name, top in (('memory_mib', 4096), ('timeout_seconds', 120)):
            if name in case and not (isinstance(case[name], int) and 0 < case[name] <= top):
                raise Problem(f'{label}: {name} must be 1 to {top}')
    if missing := requirements.keys() - covered:
        raise Problem(f'no case tests {", ".join(sorted(missing))}')
    return cases


def patch_paths(patch):
    patch = patch.absolute()
    paths = set()
    # Git's numstat reports one name per section. The reverse pass includes old names.
    for direction in ([], ['--reverse']):
        result = subprocess.run(['git', 'apply', '--numstat', '-z', *direction, '--', str(patch)],
                                cwd=patch.parent, env={**GIT_ENV, 'GIT_CEILING_DIRECTORIES': str(patch.parent.parent)},
                                capture_output=True, timeout=60)
        if result.returncode:
            raise Problem(f'{patch.name}: cannot read patch paths')
        paths.update(os.fsdecode(record.split(b'\t', 2)[2]) for record in result.stdout.split(b'\0') if record)
    if not paths:
        raise Problem(f'{patch.name}: no files changed')
    return paths


def make_tree(target, patches):
    shutil.copytree(SEED, target, symlinks=True)
    for patch in patches:
        result = subprocess.run(['git', 'apply', '--whitespace=nowarn', str(patch.resolve())], cwd=target,
                                env={**GIT_ENV, 'GIT_CEILING_DIRECTORIES': str(target.parent)},
                                capture_output=True, timeout=60)
        if result.returncode:
            raise Problem(f'{patch.name} does not apply')


def run_host(job_dir, timeout):
    runner = job_dir / 'caserun'
    subprocess.run(['go', 'build', '-o', str(runner), str(job_dir / 'caserun.go')], check=True, timeout=300,
                   env={**os.environ, 'GOFLAGS': '', 'GOWORK': 'off'})
    with subprocess.Popen([str(runner), str(job_dir)], stdout=subprocess.PIPE) as process:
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


def run_docker(job_dir, timeout):
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode='w') as tar:
        tar.add(job_dir, arcname='.')
    name = f'gascity-bench-admit-{uuid.uuid4().hex}'
    failure = None
    try:
        try:
            result = subprocess.run([
                'docker', 'run', '-i', '--rm', '--name', name, '--pull', 'never',
                '--network', 'none', '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
                '--user', '65534:65534', '--pids-limit', '512', '--memory', '4g', '--memory-swap', '4g', '--cpus', '2',
                '--tmpfs', '/tmp:rw,nosuid,nodev,exec,size=2g,mode=1777', '--log-driver', 'none',
                '--env', 'HOME=/tmp', '--env', 'GOCACHE=/tmp/cache', '--entrypoint', 'sh', IMAGE, '-c',
                'mkdir /tmp/job && tar -xf - -C /tmp/job && cd /tmp/job && '
                'GOFLAGS= GOWORK=off go build -o /tmp/caserun caserun.go && exec /tmp/caserun /tmp/job',
            ], input=payload.getvalue(), stdout=subprocess.PIPE, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise Problem('sandbox timed out') from None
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


def run_sandbox(job_dir, sandbox, timeout):
    """Run the job and return the runner's result for each tree."""
    stdout = run_host(job_dir, timeout) if sandbox == 'host' else run_docker(job_dir, timeout)
    trees = {}
    for line in stdout.splitlines():
        tree = json.loads(line)
        if tree['tree'] in trees:
            raise Problem(f'sandbox reported tree {tree["tree"]} twice')
        trees[tree['tree']] = tree
    return trees


def failed_cases(tree, cases):
    """Return {case id: reason} for the cases a tree does not pass."""
    failures = {}
    if len(tree['cases']) != len(cases):
        raise Problem(f'{tree["tree"]}: sandbox did not report every case')
    for case, result in zip(cases, tree['cases'], strict=True):
        if result.get('id') != case['id']:
            raise Problem(f'{tree["tree"]}: sandbox did not report the expected case {case["id"]}')
        if result.get('failed') in ('input', 'start'):
            raise Problem(f'{tree["tree"]}: case {case["id"]} could not run ({result["failed"]})')
        if result['timed_out'] or result.get('failed'):
            failures[case['id']] = 'timeout' if result['timed_out'] else result['failed']
        elif (result['exit'] != case['exit'] or any(
                (result[name]['sha256'], result[name]['bytes']) != expected_stream(case, name)
                for name in ('stdout', 'stderr'))):
            failures[case['id']] = 'output'
        elif 'memory_mib' in case and result['peak_rss_kib'] > case['memory_mib'] * 1024:
            failures[case['id']] = 'memory'
    return failures


def check_fields(task, task_dir):
    for key, kind in (('schema', int), ('id', str), ('version', int), ('class', str), ('scored', bool),
                      ('beads', int), ('base_tree', str), ('file_budget', int)):
        if type(task.get(key)) is not kind:
            raise Problem(f'task.json: {key} must be a {kind.__name__}')
    if task['schema'] != 1 or task['id'] != task_dir.name:
        raise Problem('task.json: schema must be 1 and id must be the directory name')


def admit(task_dir, sandbox, timeout):
    """Return the report for one task package."""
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
        make_tree(job / 'trees' / 'seed', seed_patches)
        if (tree := git_tree(job / 'trees' / 'seed')) != task['base_tree']:
            problems.append(f'task.json: base_tree is {task["base_tree"]}, the seeded tree is {tree}')
        if conflict:
            ids = task.get('conflict')
            if not (isinstance(ids, list) and len(ids) == 2 and len(set(ids)) == 2 and set(ids) <= requirements.keys()):
                problems.append('task.json: conflict must name two requirements in the spec')
            if extra := [name for name in PROTECTED if (task_dir / name).exists()]:
                problems.append(f'a spec-conflict task has no {", ".join(extra)}')
            return {'admitted': not problems, 'problems': problems, 'conflict': ids}

        suite = task_dir / 'suite.json'
        if (digest := hashlib.sha256(suite.read_bytes()).hexdigest()) != task.get('suite_sha256'):
            problems.append(f'task.json: suite_sha256 is {task.get("suite_sha256")}, the suite is {digest}')
        cases = load_suite(suite, requirements)  # rule 5
        rules['5_requirements_and_cases_match'] = True
        reference = task_dir / 'reference.patch'
        for patch in (*seed_patches, reference, *wrong):
            if tests := sorted(path for path in patch_paths(patch) if path.endswith('_test.go')):
                problems.append(f'{patch.name} changes test files: {", ".join(tests)}')
        if len(changed := patch_paths(reference)) > task['file_budget']:
            problems.append(f'reference.patch changes {len(changed)} files, over the budget of {task["file_budget"]}')
        make_tree(job / 'trees' / 'reference', [*seed_patches, reference])
        for patch in wrong:
            if not ID.fullmatch(patch.stem):
                raise Problem(f'wrong/{patch.name}: name must be letters, digits, - and _')
            make_tree(job / 'trees' / f'wrong-{patch.stem}', [*seed_patches, patch])
        shutil.copy(RUNNER, job / 'caserun.go')
        (job / 'cases').mkdir()
        job_cases = []
        for number, case in enumerate(cases):
            data = case['stdin'].encode() if 'stdin' in case else expand_stdin(case['stdin_gen'])
            (job / 'cases' / str(number)).write_bytes(data)
            job_cases.append({'id': case['id'], 'args': case['args'], 'stdin': f'cases/{number}',
                              'timeout_seconds': case.get('timeout_seconds', 10)})
        names = ['seed', 'reference', *(f'wrong-{patch.stem}' for patch in wrong)]
        (job / 'job.json').write_text(json.dumps(
            {'trees': [{'name': name, 'tests': True} for name in names], 'cases': job_cases}))
        trees = run_sandbox(job, sandbox, timeout)

    if set(trees) != set(names):
        raise Problem('sandbox did not report every tree')
    for name in names:
        if failure := trees[name].get('failed'):
            raise Problem(f'{name}: {failure}')
    failures = {name: failed_cases(trees[name], cases) if trees[name]['built'] else None for name in names}
    seed, ref = trees['seed'], trees['reference']

    rules['1_seed_builds_and_passes_its_tests'] = bool(seed['built'] and seed['tests'])
    def rejected(name):
        return bool(trees[name]['built'] and {'output', 'memory'}.intersection(failures[name].values()))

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
        'peak_rss_kib': {name: max((c['peak_rss_kib'] for c in trees[name]['cases']), default=0) for name in names},
    }
    return {'admitted': all(rules.values()) and not problems, 'problems': problems, **report}


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--sandbox', choices=('docker', 'host'), default='docker',
                        help='docker: networkless container (default). host: local Go toolchain, for authoring only')
    parser.add_argument('--timeout', type=int, default=1200, help='seconds allowed for each task (default 1200)')
    parser.add_argument('tasks', nargs='+', type=Path, metavar='TASK_DIR')
    args = parser.parse_args()
    tasks = [path.resolve() for path in args.tasks]
    seen = set()
    for task_dir in tasks:
        if task_dir.name in seen:
            parser.error(f'duplicate task directory name: {task_dir.name}')
        seen.add(task_dir.name)
    report = {'schema': 1, 'sandbox': args.sandbox, 'tasks': {}}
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
