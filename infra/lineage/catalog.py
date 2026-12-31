#!/usr/bin/env python3
"""Confirm on the host that each bead's tests came first, stayed unchanged and pass.

Reads an exported Git bundle and the operator's accepted plan and spec, and nothing
the factory wrote. Prints one JSON verdict. Exit status 0 is a pass, 1 a refused
candidate and 3 a bad input or an infrastructure failure.
"""
from collections import namedtuple
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import sys
import tarfile
import tempfile
import uuid

sys.dont_write_bytecode = True


def report_crash(kind, error, trace):
    """Answer an uncaught exception with an infrastructure verdict and exit status 3.

    Python's own exit status for one is 1, which this command gives a refused candidate.
    """
    try:
        sys.__excepthook__(kind, error, trace)
        print(json.dumps(dict(schema=1, reason='infra_error', judged=0), sort_keys=True), flush=True)
    finally:
        os._exit(3)


if __name__ == '__main__':
    sys.excepthook = report_crash  # Before the imports below: they fail on a Python older than 3.11.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oracle.catalog import (  # noqa: E402
    IMAGE, PROXIES, SHA, STOP_SIGNALS, Refused, VerdictParser,
    bounded_output, defer_interrupts, interrupted, open_regular, unique_object,
)
from planner.preflight import BEAD_ID, CATALOG, MAX_TEXT, STOCKROOM, ordered_ancestors, read_spec  # noqa: E402
from planner.scope import protected_path_reason, protected_test_path_reason  # noqa: E402
from publisher import catalog as publisher  # noqa: E402
from publisher.catalog import CleanupFailed  # noqa: E402

INFRA = Path(__file__).resolve().parents[1]
PLAN_LIMIT = 256 * 1024
VERDICT_LIMIT = 64 * 1024
# The judge allows itself 110 seconds for one judgement (JUDGEMENT_SECONDS) and
# reports its own deadline as a verdict. This limit covers that plus the
# container's start and the bundle setup, so that verdict can arrive. Those
# took up to 5 s on a loaded host, and a judge starved of CPU answered in 111 s.
JUDGE_SECONDS = 150
# The judge's fixed check names are short. A failed test is named in full, and the planner
# accepts a test name of up to MAX_TEXT characters. Committed files are ASCII, so its name is.
CHECK = re.compile(r'[a-z]+:[A-Za-z0-9_.:-]{1,120}|green:test:[A-Za-z_][A-Za-z0-9_]{0,%d}' % (MAX_TEXT - 1))
# The judge refuses a commit with more files and directories than this, counting the root and
# counting a directory once for each place that lists it (TREE_LIMIT in ../bead_judge/judge.py).
TREE_LIMIT = 1000
# All the paths of one commit may hold this much. The judge has no such limit; a commit of 999
# entries reaches it only with paths that average more than a kilobyte.
TREE_PATH_BYTES = 1024 * 1024
# Everything the judge reads from this checkout: itself, its two helpers, the planner modules it
# imports, the planner's Go parser and the approved Catalog spec, by which the judge recognizes a
# Catalog run. Beside the bundle, the plan and the plan's spec, nothing else is sent to the
# container, where the candidate's code could read it.
CATALOG_SPEC = 'planner/specs/catalog-batch-v1.md'
JUDGE_FILES = ('bead_judge/judge.py', 'bead_judge/gosource.go', 'bead_judge/record-status.py',
               'planner/preflight.py', 'planner/scope.py', 'planner/context_packs.py',
               'planner/go_symbols.go', CATALOG_SPEC)
# The command set the judge compares for each program, and how many calls it holds: Catalog's number depends
# on the seed. Stated here because the host must never import the judge, which is data for the container.
COMMAND_SETS = {CATALOG: ('catalog-v1', None), STOCKROOM: ('stockroom-v1', 44)}
# The judge's container differs from the publisher's integration sandbox in
# these two sizes and in the time limit above. Its green stage keeps the Go
# build cache in executable scratch and needs up to 163 MB there, so the
# publisher's 128 MB runs out of space. A tmpfs is charged to the container's
# memory: the peak was 444 MB on beads C1 to C6, too close to 512 MB.
JUDGE_EXEC_SCRATCH = '512m'
JUDGE_MEMORY = '1g'
# The bundle is opened only here, inside the container. A setup failure exits
# 3, so it can never look like the judge's own pass (0) or quality failure (10).
JUDGE = r'''
set -eu
export HOME=/tmp GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_NO_REPLACE_OBJECTS=1
cd /tmp
tar -xf - || exit 3
git init --bare --template= --object-format=sha1 -q repo || exit 3
(cd repo && git bundle unbundle ../input.bundle >/dev/null 2>&1) || exit 3
export TMPDIR=/exec
exec /usr/bin/python3 -I infra/bead_judge/judge.py --git-dir /tmp/repo --plan /tmp/plan.json --spec /tmp/spec.md '''

Bead = namedtuple('Bead', 'id tests files')  # Paths are bytes, compared whole.


class TreeTooLarge(Exception):
    """A commit lists more entries or longer paths than tree_entries will hold."""


def refuse(result, reason, status=1, **where):
    result.update(where)
    raise Refused(reason, status)


def path_bytes(value):
    if not isinstance(value, str) or not value or '\0' in value:
        raise ValueError('invalid path')
    return value.encode('utf-8')


def read_plan(path, approved_sha256, result):
    """Return the raw plan, its base, its spec's digest and its beads in the planner's order."""
    try:
        with open_regular(path) as handle:
            raw = handle.read(PLAN_LIMIT + 1)
    except (OSError, ValueError):
        raise Refused('invalid_plan') from None
    if len(raw) > PLAN_LIMIT:
        raise Refused('invalid_plan')
    if hashlib.sha256(raw).hexdigest() != approved_sha256:
        raise Refused('plan_mismatch')
    result['plan_sha256'] = approved_sha256
    try:
        plan = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object)
        if type(plan['schema']) is not int or plan['schema'] != 2 or not SHA.fullmatch(plan['base_commit']):
            raise ValueError('not a schema 2 plan')
        if not re.fullmatch(r'[0-9a-f]{64}', plan['spec_sha256']):
            raise ValueError('invalid spec digest')
        result['base'] = plan['base_commit']
        items = plan['beads']
        if not isinstance(items, list):
            raise ValueError('beads must be a list')
        if not items:
            raise Refused('empty_plan')
        if plan['status'] != 'ready':
            raise ValueError('plan is not ready')
        needs, planned = {}, {}
        for item in items:
            bead_id = item['id']
            if not isinstance(bead_id, str) or not BEAD_ID.fullmatch(bead_id) or bead_id in planned:
                raise ValueError('invalid bead ID')
            if not isinstance(item['needs'], list) or not all(isinstance(need, str) for need in item['needs']):
                raise ValueError('invalid needs')
            if not isinstance(item['test_files'], list) or not isinstance(item['files'], list) or not item['files']:
                raise ValueError('invalid files')
            if not item['test_files'] or not isinstance(item['red']['tests'], list) or not item['red']['tests']:
                refuse(result, 'bead_without_tests', 3, bead=bead_id)
            tests = [path_bytes(test) for test in item['test_files']]
            files = [path_bytes(entry['path']) for entry in item['files']]
            if len(set(tests)) != len(tests) or len(set(files)) != len(files):
                raise ValueError('duplicate path')
            # The planner's rules apply even to a path the plan lists. No grant is accepted here.
            for test in item['test_files']:
                if not test.endswith('_test.go'):
                    raise ValueError('test files must end in _test.go')
                if protected_test_path_reason(test):
                    refuse(result, 'protected_path', 3, bead=bead_id, path=test)
            for entry in item['files']:
                if protected_path_reason(entry['path']):
                    refuse(result, 'protected_path', 3, bead=bead_id, path=entry['path'])
            needs[bead_id] = dict(id=bead_id, needs=item['needs'])
            planned[bead_id] = Bead(bead_id, frozenset(tests), frozenset(files))
        # The order the planner writes its beads in, which the factory runs and the judge assumes.
        ordered = [planned[bead_id] for bead_id in ordered_ancestors(needs)]
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise Refused('invalid_plan') from None
    result['beads'] = len(ordered)
    return raw, plan['base_commit'], plan['spec_sha256'], ordered


def plan_spec(path, spec_sha256, installed):
    """Return the spec that the plan names: the operator's file, or without one the installed Catalog spec."""
    if path is None:
        spec, mismatch = installed, 'spec_required'
    else:
        try:
            spec, mismatch = read_spec(path), 'spec_mismatch'
        except (OSError, ValueError):
            raise Refused('invalid_spec') from None
    if hashlib.sha256(spec).hexdigest() != spec_sha256:
        raise Refused(mismatch)
    return spec


def import_bundle(data, repo):
    """Rebuild the bundle's objects one by one. Host Git never reads the bundle itself."""
    objects = publisher.bundle_objects(data)
    repo.mkdir()
    publisher.git(repo, 'init', '--bare', '--template=', '--object-format=sha1', '-q')
    for oid, (kind, content) in objects.items():
        if publisher.git(repo, 'hash-object', '-w', '-t', kind, '--stdin', data=content) != oid + b'\n':
            raise Refused('invalid_bundle')


def linear_history(repo, base, candidate):
    """Return the commits after base, oldest first, or refuse anything but a single chain."""
    for sha in (base, candidate):
        if publisher.git(repo, 'cat-file', '-t', sha, reason='sha_mismatch') != b'commit\n':
            raise Refused('sha_mismatch')
    if publisher.git(repo, 'fsck', '--strict', '--no-reflogs', '--unreachable', candidate):
        raise Refused('invalid_bundle')
    lines = publisher.git(repo, 'rev-list', '--reverse', '--parents', f'{base}..{candidate}').decode().splitlines()
    commits, parent = [], base
    for line in lines:
        commit, _, parents = line.partition(' ')
        if parents != parent:
            raise Refused('history_not_linear', 1)
        commits.append(commit)
        parent = commit
    if parent != candidate:
        raise Refused('history_not_linear', 1)
    return commits


def tree_entries(repo, commit):
    """Return {path: (mode, type, object ID)} for every file and directory of a commit.

    A few small trees that list each other many times expand to more paths than memory holds,
    so nothing is listed recursively. One tree is listed at a time, which the import's limit on
    an object's size bounds, and each entry is counted before it is kept. A directory listed in
    two places is walked and counted twice.
    """
    entries, size, pending = {}, 0, [(b'', commit)]
    while pending:
        prefix, tree = pending.pop()
        raw = publisher.git(repo, 'ls-tree', '-z', tree)
        if raw and not raw.endswith(b'\0'):
            raise Refused('invalid_bundle')
        for entry in raw.split(b'\0')[:-1]:
            match = re.fullmatch(rb'([0-7]{6}) (blob|tree|commit) ([0-9a-f]{40})\t(.+)', entry, re.S)
            if not match:
                raise Refused('invalid_bundle')
            path = prefix + match[4]
            size += len(path)
            # The root is one of the judge's 1,000, so 999 entries are the most a commit may list.
            if len(entries) + 1 >= TREE_LIMIT or size > TREE_PATH_BYTES:
                raise TreeTooLarge
            if path in entries:
                raise Refused('invalid_bundle')
            entries[path] = match.group(1, 2, 3)
            if match[2] == b'tree':
                pending.append((path + b'/', match[3].decode()))
    return entries


def changed_files(before, after):
    """Return the changed file paths, or None if a directory changed with no changed file inside it."""
    changed = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
    directories = {path for path in changed
                   if all(side[path][1] == b'tree' for side in (before, after) if path in side)}
    files = changed - directories
    if any(not any(path.startswith(directory + b'/') for path in files) for directory in directories):
        return None
    return files


def bead_commits(repo, base, beads, commits, result):
    """Match commits to beads in order and return the commit map, without running anything."""
    accepted, chain = {}, []
    remaining = list(commits)

    def listed(sha, reason, status, **where):
        try:
            return tree_entries(repo, sha)
        except TreeTooLarge:
            refuse(result, reason, status, **where)

    def regular(entries, paths):
        # A link or an executable is a blob too. The judge refuses both, but only once it runs.
        return all(entries[path][:2] == (b'100644', b'blob') for path in paths)

    # The operator accepted the base with the plan. Its size is not the candidate's fault.
    parent, before = base, listed(base, 'base_too_large', 3)

    def tests_unchanged(bead, stage, commit, entries):
        if any(entries.get(path) != entry for path, entry in accepted.items()):
            refuse(result, 'accepted_test_changed', bead=bead.id, stage=stage, commit=commit)

    for bead in beads:
        if len(remaining) < 2:
            refuse(result, 'commit_count', bead=bead.id)
        test, implementation = remaining.pop(0), remaining.pop(0)

        entries = listed(test, 'tree_too_large', 1, bead=bead.id, stage='red', commit=test)
        tests_unchanged(bead, 'red', test, entries)
        changed = changed_files(before, entries)
        if any(changed == other.tests for other in beads if other.id != bead.id):
            refuse(result, 'bead_out_of_order', bead=bead.id, stage='red', commit=test)
        if changed != bead.tests or any(path in before for path in changed) or not regular(entries, changed):
            refuse(result, 'test_commit_scope', bead=bead.id, stage='red', commit=test)
        accepted.update((path, entries[path]) for path in bead.tests)
        chain.append(dict(bead=bead.id, stage='red', parent=parent, commit=test))

        before, entries = entries, listed(implementation, 'tree_too_large', 1,
                                          bead=bead.id, stage='green', commit=implementation)
        tests_unchanged(bead, 'green', implementation, entries)
        changed = changed_files(before, entries)
        if (not changed or not changed <= bead.files or any(path not in entries for path in changed)
                or not regular(entries, changed)):
            refuse(result, 'implementation_scope', bead=bead.id, stage='green', commit=implementation)
        # As in the factory's ledger, a green record's parent is its accepted red commit.
        chain.append(dict(bead=bead.id, stage='green', parent=test, commit=implementation))
        parent, before = implementation, entries
    if remaining:
        refuse(result, 'commit_count')
    return chain


def judge_file(name, result):
    path = INFRA / name
    try:
        # open_regular refuses a link as the file itself, not as one of its directories.
        if path.parent.resolve() != (INFRA.resolve() / name).parent:
            raise ValueError('linked directory')
        with open_regular(path) as handle:
            return handle.read()
    except (OSError, ValueError):
        refuse(result, 'judge_file_missing', 3, path=f'infra/{name}')


def judge_files(result):
    """Return the files the judge needs, as the container will see them."""
    return {f'infra/{name}': judge_file(name, result) for name in JUDGE_FILES}


def complete_comparison(commands, files):
    """Return whether a green verdict says that the whole command set of the spec's program was compared."""
    # As in the judge, only the approved spec makes a Catalog run.
    target = CATALOG if files['spec.md'] == files[f'infra/{CATALOG_SPEC}'] else STOCKROOM
    name, calls = COMMAND_SETS[target]
    return (isinstance(commands, dict) and commands.keys() == {'set', 'compared', 'complete'}
            and commands['set'] == name and commands['complete'] is True and type(commands['compared']) is int
            and (commands['compared'] > 0 if calls is None else commands['compared'] == calls))


def judge_sandbox(files, script):
    """Run a script as the publisher's integration sandbox would, with more scratch, memory and time.

    publisher.catalog.sandbox takes the two sizes but stops its container after 100 seconds,
    before the judge's own 110-second deadline. Until it takes a time limit, its create, start,
    inspect and remove sequence is repeated here.
    """
    name = f'gascity-lineage-{uuid.uuid4().hex}'
    command = ['docker', 'create', '-i', '--name', name, '--pull', 'never',
               '--label', f'org.gascity.lineage.pid={os.getpid()}',
               '--network', 'none', '--read-only', '--cap-drop', 'ALL',
               '--security-opt', 'no-new-privileges', '--user', '65534:65534',
               '--pids-limit', '128', '--memory', JUDGE_MEMORY, '--memory-swap', JUDGE_MEMORY, '--cpus', '1',
               '--tmpfs', '/tmp:rw,nosuid,nodev,noexec,size=256m,mode=1777', '--log-driver', 'none',
               '--tmpfs', f'/exec:rw,nosuid,nodev,exec,size={JUDGE_EXEC_SCRATCH},mode=1777']
    for key in PROXIES:
        command.extend(['--env', f'{key}=', '--env', f'{key.lower()}='])
    command.extend(['--entrypoint', '/bin/sh', IMAGE, '-c', script])
    with tempfile.TemporaryFile() as source:
        with tarfile.open(fileobj=source, mode='w') as archive:
            for path, data in files.items():
                entry = tarfile.TarInfo(path)
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
        source.seek(0)
        created = False
        try:
            with defer_interrupts():
                subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               check=True, timeout=15, start_new_session=True)
                created = True
            output = bounded_output(['docker', 'start', '-ai', name], source, JUDGE_SECONDS, VERDICT_LIMIT,
                                    ('judge_infrastructure', 3), ('judge_infrastructure', 3))
            state = json.loads(subprocess.check_output(
                ['docker', 'inspect', '--format', '{{json .State}}', name], stderr=subprocess.DEVNULL, timeout=15))
            # Out of memory, a Docker error or a status the client did not report is never a verdict.
            if (state['Status'] != 'exited' or state['Error'] or state['OOMKilled']
                    or state['ExitCode'] != output[0]):
                raise Refused('judge_infrastructure')
            return output
        finally:
            removed = False
            try:
                with defer_interrupts():
                    cleanup = subprocess.run(['docker', 'rm', '-f', name], capture_output=True,
                                             timeout=15, start_new_session=True)
                    removed = not cleanup.returncode or (created and b'No such container' in cleanup.stderr)
            except (OSError, subprocess.SubprocessError):
                pass
            finally:
                # A stop delivered while restoring the mask must not hide uncertain cleanup.
                if not removed:
                    raise CleanupFailed(name)


def judge(files, plan_sha256, start, test, item, result):
    """Run the bead judge on one commit and add its check and seed, and at green its commands, to the commit's entry."""
    stage, commit = item['stage'], item['commit']
    expected = dict(schema=1, plan_sha256=plan_sha256, bead=item['bead'], stage=stage, parent=start, commit=commit)
    request = [f'--bead={item["bead"]}', '--stage', stage, '--parent', start, '--commit', commit]
    if stage == 'green':
        expected['test_commit'] = test
        request.extend(['--test-commit', test])
    where = dict(bead=item['bead'], stage=stage, commit=commit)
    try:
        status, out, _ = judge_sandbox(files, JUDGE + shlex.join(request) + '\n')
    except CleanupFailed:
        raise
    except Refused as exc:
        refuse(result, exc.reason, exc.status, **where)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        refuse(result, 'judge_infrastructure', 3, **where)
    try:
        verdict = json.loads(out, object_pairs_hook=unique_object)
        if not isinstance(verdict['check'], str) or not CHECK.fullmatch(verdict['check']):
            raise ValueError('no check identifier')
        where['check'] = verdict['check']
        # Anything but a clear pass or quality failure is no verdict at all.
        outcome = {0: 'pass', 10: 'quality'}[status]
        if (type(verdict['schema']) is not int or any(verdict[key] != value for key, value in expected.items())
                or verdict['result'] != outcome or not verdict['check'].startswith(f'{stage}:')
                or (stage == 'red' and verdict.keys() & {'test_commit', 'commands'}) or type(verdict['seed']) is not int
                or (verdict['check'] == f'{stage}:pass') is not (outcome == 'pass')):
            raise ValueError('not a verdict on this request')
        if stage == 'green' and outcome == 'pass' and not complete_comparison(verdict['commands'], files):
            raise ValueError('a pass without a complete command comparison')
    except (ValueError, KeyError, TypeError, RecursionError):
        refuse(result, 'judge_infrastructure', 3, **where)
    if outcome != 'pass':
        refuse(result, f'{stage}_failed', seed=verdict['seed'], **where)
    item.update(check=verdict['check'], seed=verdict['seed'])
    if stage == 'green':
        item['commands'] = verdict['commands']
    result['judged'] += 1


def verify(args, scratch, result):
    plan, base, spec_sha256, beads = read_plan(args.plan, args.plan_sha256, result)
    # Read once: the spec that identifies a Catalog run must be the one the judge receives.
    installed = judge_files(result)
    spec = plan_spec(args.spec, spec_sha256, installed[f'infra/{CATALOG_SPEC}'])
    if not SHA.fullmatch(args.candidate):
        raise Refused('invalid_sha')
    result['candidate'] = args.candidate
    data = publisher.stage_bundle(args, scratch / 'input.bundle')
    result['bundle_sha256'] = args.bundle_sha256
    repo = scratch / 'repo'
    import_bundle(data, repo)
    chain = bead_commits(repo, base, beads, linear_history(repo, base, args.candidate), result)
    result['tree'] = publisher.git(repo, 'rev-parse', args.candidate + '^{tree}').decode().strip()
    files = {**installed, 'input.bundle': data, 'plan.json': plan, 'spec.md': spec}
    start = base
    for red, green in zip(chain[::2], chain[1::2]):
        for item in (red, green):
            judge(files, args.plan_sha256, start, red['commit'], item, result)
        start = green['commit']
    # A verifier that inspected nothing never passes.
    if (not chain or len(chain) != 2 * len(beads) or result['judged'] != len(chain)
            or chain[-1]['commit'] != args.candidate):
        raise Refused('nothing_judged')
    result['commits'] = chain


def run(argv):
    parser = VerdictParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--bundle-sha256', required=True, help="the exporter's digest of the bundle")
    parser.add_argument('--plan-sha256', required=True, help='digest of the accepted plan')
    parser.add_argument('--spec', type=Path, help="the plan's spec, held by the operator (default: the installed "
                                                  'Catalog spec, for a Catalog plan only)')
    parser.add_argument('bundle', type=Path, help='exported candidate bundle')
    parser.add_argument('plan', type=Path, help='accepted schema 2 plan, held by the operator')
    parser.add_argument('candidate', help='candidate commit SHA')
    result = dict(schema=1, image=IMAGE, judged=0)
    status = 3
    try:
        args = parser.parse_args(argv)
        with tempfile.TemporaryDirectory(prefix='gascity-lineage-') as scratch:
            verify(args, Path(scratch).resolve(), result)
        result['reason'] = 'pass'
        status = 0
    except CleanupFailed as exc:
        result.update(reason=exc.reason, helper=exc.helper)
    except Refused as exc:
        result['reason'] = exc.reason
        status = exc.status
    except Exception:  # Left uncaught, any error would end the command with status 1: a refused candidate.
        result['reason'] = 'infra_error'
    return status, result


def main(argv):
    status, verdict = run(argv)
    # The verdict is decided. A stop from here on stays pending, so it can neither cut the
    # verdict short nor follow it with a second one.
    signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
    print(json.dumps(verdict, sort_keys=True), flush=True)
    return status


if __name__ == '__main__':
    for sig in STOP_SIGNALS:
        signal.signal(sig, interrupted)
    raise SystemExit(main(sys.argv[1:]))
