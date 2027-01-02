#!/usr/bin/env python3
"""Check an exported Catalog bundle on the host; optionally open one cross-fork PR.

The publish target is one of two fixed entries, chosen by the seed commit: the
disposable rehearsal repository or the Catalog pilot.
"""
import base64
from collections import namedtuple
from dataclasses import dataclass
import hashlib
import http.client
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
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
import uuid

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oracle.catalog import (  # noqa: E402
    IMAGE, PROXIES, SHA, STOP_SIGNALS, Refused, VerdictParser,
    bounded_output, defer_interrupts, interrupted, open_regular, unique_object,
)
from planner.scope import protected_path_reason, risk  # noqa: E402
from publisher import secret_rules  # noqa: E402

ACTOR, ACTOR_ID = 'mikkel250-alt', 371598472


@dataclass(frozen=True)
class Target:
    """One fixed publish destination, chosen by its seed commit. No option can set or change one."""
    base: str  # Seed commit. Both `main` refs must still point to it.
    repo: str
    upstream_id: int
    fork_id: int | None  # None while a target has no fork yet; --publish is then refused.
    seed_files: frozenset
    # A factory batch takes its files from the accepted plan, and needs a lineage
    # verdict and a branch ruleset on the fork. The rehearsal needs none of these.
    batch: bool
    branch_prefix: str

    @property
    def upstream(self):
        return f'mikkel250/{self.repo}'

    @property
    def fork(self):
        return f'{ACTOR}/{self.repo}'


REHEARSAL = Target('4fd72401957fad4bdd7677ab994d378e644ce267', 'gascity-bootstrap-rehearsal-20261220212555-477a79',
                   1504844954, 1504879255, frozenset({'README.md'}), False, 'synthetic-')
CATALOG = Target('2aff2b21b6a5fb9d9b192013db169ab83738b9b6', 'gascity-catalog-pilot',
                 1504823644, 1516844442, frozenset({'go.mod', 'main.go', 'main_test.go'}), True, 'catalog-batch-')
TARGETS = {target.base: target for target in (REHEARSAL, CATALOG)}
# Which root-level names the outgoing trees may hold. `history`: allowed in any
# tree. `tip`: allowed in the last tree. `required`: the last tree must have
# them. `frozen`: present in every tree with the seed's exact bytes.
Scope = namedtuple('Scope', 'history tip required frozen')
FILES = frozenset({'README.md', 'go.mod', 'main.go', 'main_test.go'})
# `synthetic-canary.txt` is allowed only in earlier trees, for the deletion canary.
REHEARSAL_SCOPE = Scope(FILES | {'synthetic-canary.txt'}, FILES, FILES, frozenset({'README.md'}))
MAX_PATHS = 24  # An 8-bead plan: three seed files, eight test files and room for thirteen more.
NAME_LIMIT = 64
MAX_COMMITS = 16
BUNDLE_LIMIT = 16 * 1024 * 1024
TEXT_LIMIT = 64 * 1024  # Per commit or file. A worker's test file can pass the rehearsal's 8 KiB.
TREE_LIMIT = MAX_PATHS * (28 + NAME_LIMIT)  # Per entry: mode, space, name, NUL and a 20-byte ID.
# At most a commit, a flat tree and one blob per allowed path per revision.
MAX_OBJECTS = (MAX_COMMITS + 1) * (2 + MAX_PATHS)
OBJECT_STREAM_LIMIT = MAX_OBJECTS * (TEXT_LIMIT + 64)  # batch header and trailing LF
PLAN_LIMIT = 256 * 1024
RECORD_LIMIT = 64 * 1024  # Approved chain or lineage verdict.
# A root-level name: no directory, dotfile or leading dash.
NAME = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,%d}' % (NAME_LIMIT - 1))
BEAD = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,31}')
RUN_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}')
PROFILE = re.compile(r'[a-z0-9][a-z0-9-]{0,63}')
DIGEST = re.compile(r'[0-9a-f]{64}')
# The lines of a PR body that say which run and inputs it came from. A rerun must find exactly its own.
PROVENANCE = re.compile(r'(?:Run|Profile|Config SHA-256|Plan SHA-256|Base|Candidate|Held-out oracle) ?:'
                        r'|The oracle ran with --expect-base-pass')
LIST_MARKERS = re.compile(r'(?:(?:[-*+>]|[0-9]+[.)]|\[[ xX]\]) ?)*')  # Bullets, numbers, quotes and task boxes.
CONTROL_TEST = 'publisher_control_test.go'  # Added by the publisher's control run; no plan may use it.
Plan = namedtuple('Plan', 'beads scope risks')  # Bead IDs in plan order, the tree scope and each bead's risk.
SCANNER = 'zricethezav/gitleaks:v8.30.1@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f'


def fork_url(target):
    return f'https://github.com/{target.fork}.git'


def git_env(home):
    return dict(PATH=os.environ['PATH'], HOME=str(home), LC_ALL='C', GIT_CONFIG_NOSYSTEM='1',
                GIT_CONFIG_GLOBAL=os.devnull, GIT_NO_REPLACE_OBJECTS='1', GIT_TERMINAL_PROMPT='0')


def git(repo, *args, reason='invalid_bundle', data=None):
    result = subprocess.run(['git', *args], cwd=repo, env=git_env(repo.parent),
                            stdin=subprocess.DEVNULL if data is None else None, input=data, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, timeout=45)
    if result.returncode:
        raise Refused(reason)
    return result.stdout


def stage_bundle(args, bundle):
    try:
        with open_regular(args.bundle) as source:
            data = source.read(BUNDLE_LIMIT + 1)
    except (ValueError, OSError):
        raise Refused('invalid_bundle') from None
    if not 0 < len(data) <= BUNDLE_LIMIT:
        raise Refused('invalid_bundle')
    if hashlib.sha256(data).hexdigest() != args.bundle_sha256:
        raise Refused('bundle_hash_mismatch')
    bundle.write_bytes(data)
    return data


EXPORT_OBJECTS = r'''
set -eu
export HOME=/tmp GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_NO_REPLACE_OBJECTS=1
cd /tmp
tar -xf -
git init --bare --template= --object-format=sha1 -q repo
cd repo
git bundle unbundle ../input.bundle >/dev/null
exec git cat-file --batch-all-objects --batch
'''


def bundle_objects(data):
    # Export even unreachable objects for the host's strict fsck. Never pass
    # bundle headers, compressed bytes or deltas back to host Git.
    status, batch, _ = sandbox({'input.bundle': data}, IMAGE, EXPORT_OBJECTS, 'bundle')
    if status or not batch:
        raise Refused('invalid_bundle')
    stream = io.BytesIO(batch)
    objects = {}
    while header := stream.readline(64):
        match = re.fullmatch(rb'([0-9a-f]{40}) (commit|tree|blob) ([0-9]{1,5})\n', header)
        if not match or len(objects) >= MAX_OBJECTS or match[1] in objects:
            raise Refused('invalid_bundle')
        size = int(match[3])
        if size > TEXT_LIMIT:
            raise Refused('invalid_bundle')
        content = stream.read(size)
        if stream.read(1) != b'\n':
            raise Refused('invalid_bundle')
        objects[match[1]] = (match[2].decode(), content)
    return objects


def text_object(repo, kind, oid):
    if not 0 < int(git(repo, 'cat-file', '-s', oid)) <= TEXT_LIMIT:
        raise Refused('unsupported_text')
    raw = git(repo, 'cat-file', kind, oid)
    if re.search(rb'[^\t\n\r -~]', raw):
        raise Refused('unsupported_text')
    return raw


def read_tree(repo, tree, allowed):
    # Flat allowlist: even an empty directory, executable bit or Git metadata
    # in an intermediate tree is outside this exercise.
    if int(git(repo, 'cat-file', '-s', tree)) > TREE_LIMIT:
        raise Refused('unsupported_tree')
    files = {}
    for entry in git(repo, 'ls-tree', '-z', tree).split(b'\0')[:-1]:
        match = re.fullmatch(rb'100644 blob ([0-9a-f]{40})\t([A-Za-z0-9_.-]{1,%d})' % NAME_LIMIT, entry)
        if not match or (name := match[2].decode()) not in allowed:
            raise Refused('unsupported_tree')
        files[name] = text_object(repo, 'blob', match[1].decode())
    return files


def read_json(path, limit):
    with open_regular(path) as source:
        raw = source.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('too large')
    return json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object)


def accepted_plan(args, target):
    """Read the operator's accepted plan: the only source of the files a batch may change.

    The digest binds these bytes to the plan the planner's checks accepted. This
    validates only what the publisher uses, and refuses a plan it cannot enforce.
    """
    try:
        with open_regular(args.plan) as source:
            raw = source.read(PLAN_LIMIT + 1)
    except (ValueError, OSError):
        raise Refused('invalid_plan') from None
    if len(raw) > PLAN_LIMIT:
        raise Refused('invalid_plan')
    if hashlib.sha256(raw).hexdigest() != args.plan_sha256:
        raise Refused('plan_mismatch')
    try:
        plan = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object)
        beads = plan['beads']
        if (type(plan['schema']) is not int or plan['schema'] != 2 or plan['status'] != 'ready'
                or plan['base_commit'] != target.base or not isinstance(beads, list) or not 5 <= len(beads) <= 8):
            raise ValueError('not a ready Catalog plan on this base')
        owned, tests = {}, {}
        for bead in beads:
            bead_id = bead['id']
            files = [entry['path'] for entry in bead['files']]
            (test,) = bead['test_files']  # Exactly one new test file per bead.
            # No grant applies here: a protected path is refused even if the plan lists it.
            if (not isinstance(bead_id, str) or not BEAD.fullmatch(bead_id) or bead_id in owned
                    or not files or len(set(files)) != len(files)
                    or not all(isinstance(path, str) and NAME.fullmatch(path) and not protected_path_reason(path)
                               for path in files)
                    or not isinstance(test, str) or not NAME.fullmatch(test) or not test.endswith('_test.go')
                    or test in target.seed_files or test == CONTROL_TEST or test in tests.values()):
                raise ValueError('unsupported bead')
            owned[bead_id], tests[bead_id] = files, test
        paths = {path for files in owned.values() for path in files}
        allowed = target.seed_files | paths | set(tests.values())
        if len(allowed) > MAX_PATHS:
            raise ValueError('too many paths')
        # The planner's risk inputs: a file another bead also owns, and a bead whose
        # declarations another bead consumes or reads. The planner parses the Go
        # declaration; this matches the read symbol by name, so it can only flag more.
        # The planner names a method `Receiver.Method`; the declaration holds only its last part as a word.
        producers = {item['from'] for bead in beads for item in bead.get('consumes', ())}
        for bead in beads:
            for read in bead.get('reads', ()):
                producers.update(
                    other['id'] for other in beads
                    if other is not bead and read['path'] in owned[other['id']] and any(
                        re.search(rf'\b{re.escape(symbol.rpartition(".")[2])}\b', item['declaration'])
                        for symbol in read['symbols'] for item in other.get('produces', ())))
        risks = {bead_id: risk(files, any(path in other for name, other in owned.items() if name != bead_id
                                           for path in files), bead_id in producers)
                 for bead_id, files in owned.items()}
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise Refused('invalid_plan') from None
    required = target.seed_files | set(tests.values())
    return Plan(list(owned), Scope(allowed, allowed, required, target.seed_files - paths), risks)


def approved_chain(args, target, plan):
    """Read the operator's approved chain: red then green for every plan bead, oldest first."""
    try:
        chain = read_json(args.chain, RECORD_LIMIT)
        commits = chain['commits']
        if (chain.keys() != {'schema', 'base', 'plan_sha256', 'profile', 'config_sha256', 'commits'}
                or type(chain['schema']) is not int or chain['schema'] != 1 or chain['base'] != target.base
                or chain['plan_sha256'] != args.plan_sha256
                or not isinstance(chain['profile'], str) or not PROFILE.fullmatch(chain['profile'])
                or not isinstance(chain['config_sha256'], str) or not DIGEST.fullmatch(chain['config_sha256'])
                or not isinstance(commits, list) or len(commits) != 2 * len(plan.beads)):
            raise ValueError('not an approved chain for this plan')
        for entry in commits:
            if (entry.keys() != {'bead', 'stage', 'commit'} or not isinstance(entry['commit'], str)
                    or not SHA.fullmatch(entry['commit'])):
                raise ValueError('invalid commit entry')
        beads = [entry['bead'] for entry in commits[::2]]
        if ([(entry['bead'], entry['stage']) for entry in commits]
                != [(bead, stage) for bead in beads for stage in ('red', 'green')] or set(beads) != set(plan.beads)):
            raise ValueError('not one red then green commit per plan bead')
    except (ValueError, OSError, KeyError, TypeError, AttributeError, RecursionError):
        raise Refused('invalid_approval') from None
    return chain


def lineage_verdict(args, target, commits, tree):
    """Require the host lineage verifier's pass for this bundle, plan, candidate and commit map.

    The publisher does not repeat that commit-by-commit check; it only refuses to proceed without it.
    """
    try:
        verdict = read_json(args.lineage, RECORD_LIMIT)
        if type(verdict['schema']) is not int or verdict['schema'] != 1 or verdict['reason'] != 'pass':
            raise ValueError('not a pass')
        judged = [(entry['bead'], entry['stage'], entry['commit']) for entry in verdict['commits']]
        bound = dict(base=verdict['base'], candidate=verdict['candidate'], plan_sha256=verdict['plan_sha256'],
                     bundle_sha256=verdict['bundle_sha256'], tree=verdict['tree'])
    except (ValueError, OSError, KeyError, TypeError, AttributeError, RecursionError):
        raise Refused('lineage_failed') from None
    if (bound != dict(base=target.base, candidate=args.candidate, plan_sha256=args.plan_sha256,
                      bundle_sha256=args.bundle_sha256, tree=tree)
            or judged != [(entry['bead'], entry['stage'], entry['commit']) for entry in commits]):
        raise Refused('lineage_mismatch')
    return verdict


def import_history(target, scope, approved, candidate, data, repo):
    base = target.base
    objects = bundle_objects(data)
    repo.mkdir()
    git(repo, 'init', '--bare', '--template=', '--object-format=sha1', '-q')
    for oid, (kind, content) in objects.items():
        if git(repo, 'hash-object', '-w', '-t', kind, '--stdin', data=content) != oid + b'\n':
            raise Refused('invalid_bundle')
    for sha in (base, *approved):
        if git(repo, 'cat-file', '-t', sha, reason='sha_mismatch') != b'commit\n':
            raise Refused('sha_mismatch')
    history = git(repo, 'rev-list', '--reverse', '--parents', f'--max-count={MAX_COMMITS + 1}',
                  f'{base}..{candidate}').decode().splitlines()
    parents = [base, *approved[:-1]]
    if history != [f'{sha} {parent}' for sha, parent in zip(approved, parents)]:
        raise Refused('unapproved_history')
    if git(repo, 'fsck', '--strict', '--no-reflogs', '--unreachable', candidate):
        raise Refused('invalid_bundle')
    seed = read_tree(repo, base + '^{tree}', target.seed_files)
    if seed.keys() != target.seed_files:
        raise Refused('wrong_base')
    inputs = []
    # A raw commit names its tree and parent. Only these verified IDs are exempt from the secret rules.
    object_ids = {base.encode(), *(sha.encode() for sha in approved)}
    for sha in approved:
        inputs.append(text_object(repo, 'commit', sha))
        tree = git(repo, 'rev-parse', sha + '^{tree}').decode().strip()
        object_ids.add(tree.encode())
        files = read_tree(repo, tree, scope.history)
        if any(files.get(name) != seed[name] for name in scope.frozen):
            raise Refused('unsupported_tree')
        for name, data in files.items():
            inputs.extend((name.encode(), data))
    if not scope.required <= files.keys() <= scope.tip:
        raise Refused('incomplete_fixture')
    return tree, files, inputs, frozenset(object_ids)


SCAN = r'''
set -eu
cd /tmp
tar -xf -
for file in input-*; do
    gitleaks stdin --no-banner --no-color --redact --ignore-gitleaks-allow \
        --report-format json --report-path - --exit-code 23 < "$file"
done
'''
GO_SETUP = r'''
set -eu
mkdir /tmp/src
cd /tmp/src
tar -xf -
export HOME=/tmp GOTOOLCHAIN=local GOENV=off GOWORK=off GOPROXY=off GOSUMDB=off CGO_ENABLED=0 GOFLAGS=
export GOTMPDIR=/exec
'''
LIST_TESTS = GO_SETUP + 'exec go run list-tests.go\n'
# Two runs in one sandbox: the exact tip, then the tip plus the publisher's control
# test. The script, not the candidate, writes the first line: each run's exit
# status and output size, so neither run's output can pose as the other's.
INTEGRATE = GO_SETUP + r'''
gofmt -l ./*.go > /tmp/unformatted
[ ! -s /tmp/unformatted ]
tip=0
go test -json -count=1 -timeout=10s -mod=readonly -buildvcs=false . > /tmp/tip.json || tip=$?
mv .control ''' + CONTROL_TEST + r'''
control=0
go test -json -count=1 -timeout=10s -mod=readonly -buildvcs=false . > /tmp/control.json || control=$?
echo "$tip $(wc -c < /tmp/tip.json) $control $(wc -c < /tmp/control.json)"
cat /tmp/tip.json /tmp/control.json
'''
INTEGRATION_LIMIT = 1024 * 1024  # Two event streams for up to 256 tests.
# The control test: fails with the nonce and every `test.` flag set in the test binary, as Go quotes them.
CONTROL = '''package main

import (
	publisherFlag "flag"
	"testing"
)

func %s(t *testing.T) {
	set := ""
	publisherFlag.Visit(func(f *publisherFlag.Flag) {
		if len(f.Name) > 5 && f.Name[:5] == "test." {
			set += f.Name + "=" + f.Value.String() + "\\n"
		}
	})
	t.Fatalf("%%s %%q", "%s", set)
}
'''
# What `go test` itself sets for the INTEGRATE command. A flag stays in this list once set, whatever its
# value becomes, so any other entry is the candidate's: it can choose which tests and subtests run.
TEST_FLAGS = r'"test.count=1\ntest.paniconexit0=true\ntest.timeout=10s\ntest.v=test2json\n"'


class CleanupFailed(Refused):
    def __init__(self, helper):
        super().__init__('cleanup_failed')
        self.helper = helper


def sandbox(files, image, script, gate, *, exec_scratch=None, memory='512m'):
    """Run `script` over `files` in a networkless, read-only container and return its bounded output.

    Only the two sizes can vary. The Go gates get 128 MB of executable scratch at
    /exec and the others get none; a caller that names a size gets /exec at that size.
    """
    if exec_scratch is None and gate in ('list_tests', 'integration'):
        exec_scratch = '128m'
    name = f'gascity-publisher-{uuid.uuid4().hex}'
    command = ['docker', 'create', '-i', '--name', name, '--pull', 'never',
               '--label', f'org.gascity.publisher.pid={os.getpid()}',
               '--network', 'none', '--read-only', '--cap-drop', 'ALL',
               '--security-opt', 'no-new-privileges', '--user', '65534:65534',
               '--pids-limit', '128', '--memory', memory, '--memory-swap', memory, '--cpus', '1',
               '--tmpfs', '/tmp:rw,nosuid,nodev,noexec,size=256m,mode=1777', '--log-driver', 'none']
    if exec_scratch is not None:
        command.extend(['--tmpfs', f'/exec:rw,nosuid,nodev,exec,size={exec_scratch},mode=1777'])
    for key in PROXIES:
        command.extend(['--env', f'{key}=', '--env', f'{key.lower()}='])
    command.extend(['--entrypoint', '/bin/sh', image, '-c', script])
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
            limit = {'bundle': OBJECT_STREAM_LIMIT, 'integration': INTEGRATION_LIMIT}.get(gate, 256 * 1024)
            output = bounded_output(['docker', 'start', '-ai', name], source, 100, limit,
                                    (gate + '_timeout', 3), (gate + '_failed', 3))
            state = json.loads(subprocess.check_output(
                ['docker', 'inspect', '--format', '{{json .State}}', name], stderr=subprocess.DEVNULL, timeout=15))
            if (state['Status'] != 'exited' or state['Error'] or state['OOMKilled']
                    or state['ExitCode'] != output[0]):
                raise Refused(gate + '_failed')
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


def scan(inputs, allowed=frozenset()):
    """Refuse a secret in any input and return how many distinct inputs were scanned.

    `allowed` holds the Git object IDs this run verified, as bytes; see secret_rules.
    """
    # Successive trees repeat most paths and blobs. Scan each distinct input once.
    inputs = list(dict.fromkeys(inputs))
    # One stdin invocation per input: no diff filtering, filenames, config or
    # ignore files from the candidate. Check the pinned scanner's byte counts.
    sources = {f'input-{i:04}': data for i, data in enumerate(inputs)}
    status, out, log = sandbox(sources, SCANNER, SCAN, 'scanner')
    if status == 23:
        raise Refused('secret_found')
    lines = log.splitlines()
    if (status or not inputs or out.splitlines() != [b'[]'] * len(inputs)
            or len(lines) != 2 * len(inputs)):
        raise Refused('scanner_failed')
    for data, summary, verdict in zip(inputs, lines[::2], lines[1::2]):
        count = re.fullmatch(rb'\S+ INF scanned ~(\d+) bytes \(.+\) in \S+', summary)
        if (not count or int(count[1]) != len(data)
                or not re.fullmatch(rb'\S+ INF no leaks found', verdict)):
            raise Refused('scanner_failed')
    # The publisher's own rules only add refusals to a complete Gitleaks pass.
    if any(secret_rules.finding(data, allowed) for data in inputs):
        raise Refused('secret_found')
    return len(inputs)


def declared_tests(sources):
    """Return the test names declared across `sources`; every test file must declare at least one."""
    # Only the publisher's parser runs here. Do not include the candidate module.
    parser = Path(__file__).with_name('list-tests.go').read_bytes()
    status, out, _ = sandbox({'list-tests.go': parser, **sources}, IMAGE, LIST_TESTS, 'list_tests')
    lines = [re.fullmatch(rb'(\S+) (Test(?:[A-Z0-9_]\w*)?)', line) for line in out.splitlines()]
    names = [line[2] for line in lines if line]
    if (status or not sources or not 1 <= len(lines) <= 256 or len(names) != len(lines)
            or len(set(names)) != len(names) or b'TestMain' in names
            or {line[1] for line in lines} != {name.encode() for name in sources}):
        raise Refused('integration_failed')
    return {name.decode('ascii') for name in names}


def check_events(out, tests, control=None):
    """Refuse unless every listed test ran and passed; with `control`, also unless that test alone failed.

    `control` is the control test's name and the message it must fail with.
    """
    # Candidate events can veto publication, not establish which tests exist.
    expected = dict.fromkeys(tests, 'run')
    failed = reported = False
    events = [json.loads(line, object_pairs_hook=unique_object) for line in out.splitlines()]
    for event in events:
        action, test = event['Action'], event.get('Test')
        if control and test == control[0]:
            if action in ('pass', 'skip'):
                raise Refused('integration_failed')
            failed = failed or action == 'fail'
            reported = reported or (action == 'output' and control[1] in event.get('Output', ''))
        elif action in ('build-fail', 'skip') or (action == 'fail' and (test is not None or not control)):
            raise Refused('integration_failed')
        elif test in expected and action in ('run', 'pass'):
            if action != expected[test]:
                raise Refused('integration_failed')
            expected[test] = 'pass' if action == 'run' else None
    if (not events or events[-1]['Action'] != ('fail' if control else 'pass') or 'Test' in events[-1]
            or any(expected.values()) or (control and not (failed and reported))):
        raise Refused('integration_failed')


def integrate(files):
    tests = declared_tests({name: data for name, data in files.items() if name.endswith('_test.go')})
    # Audit F9: a candidate that prints its own pass events and exits 0 also hides
    # this test's failure. Its name and message are random, so they cannot be prepared in advance.
    # A candidate that instead gives its own binary -test.skip, -test.run or -test.list (through os.Args
    # or flag.Set) lets this test fail honestly, so the test also reports the flags it ran under.
    name, nonce = 'TestPublisherControl_' + uuid.uuid4().hex, uuid.uuid4().hex
    source = CONTROL % (name, nonce)
    status, out, _ = sandbox(files | {'.control': source.encode()}, IMAGE, INTEGRATE, 'integration')
    header, _, body = out.partition(b'\n')
    sizes = re.fullmatch(rb'(\d{1,3}) (\d{1,7}) (\d{1,3}) (\d{1,7})', header)
    if status or not sizes or int(sizes[2]) + int(sizes[4]) != len(body):
        raise Refused('integration_failed')
    tip, control = body[:int(sizes[2])], body[int(sizes[2]):]
    # go test exits 1 when a test fails; a build failure or timeout is also 1 and is caught by the events.
    if int(sizes[1]) != 0 or int(sizes[3]) != 1:
        raise Refused('integration_failed')
    try:
        check_events(tip, tests)
        check_events(control, tests, (name, f'{nonce} {TEST_FLAGS}\n'))
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise Refused('integration_failed') from None


def oracle_verdict(bundle, suite, base, candidate, suite_sha256, expect_base_pass):
    runner = Path(__file__).resolve().parents[1] / 'oracle/catalog.py'
    command = [sys.executable, '-I', runner, '--suite-sha256', suite_sha256, bundle, suite, base, candidate]
    if expect_base_pass:
        command.append('--expect-base-pass')
    waiting = cancelled = False

    def stop(_signum, _frame):
        # Remember stops during spawn without blocking SIGTERM in the child.
        # A second stop must not interrupt the oracle's Docker cleanup.
        nonlocal cancelled
        if cancelled:
            return
        cancelled = True
        if waiting:
            raise Refused('interrupted')

    with tempfile.TemporaryFile() as output:
        handlers = {sig: signal.signal(sig, stop) for sig in STOP_SIGNALS}
        try:
            child = subprocess.Popen(command, stdout=output, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                     start_new_session=True)
            try:
                waiting = True
                if cancelled:
                    raise Refused('interrupted')
                status = child.wait(timeout=3600)
            except subprocess.TimeoutExpired:
                raise Refused('oracle_timeout') from None
            finally:
                waiting = False
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=60)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait(timeout=5)
        finally:
            for sig, handler in handlers.items():
                signal.signal(sig, handler)
        if cancelled:
            raise Refused('interrupted')
        output.seek(0)
        raw = output.read(65537)
    if status or len(raw) > 65536:
        raise Refused('oracle_failed')
    return json.loads(raw, object_pairs_hook=unique_object)


def check(args, bundle, repo, result):
    if not all(SHA.fullmatch(sha) for sha in (args.base, args.candidate, *(args.approved or ()))):
        raise Refused('invalid_sha')
    target = TARGETS.get(args.base)
    if target is None:
        raise Refused('wrong_base')
    base = target.base
    batch_inputs = (args.plan, args.plan_sha256, args.chain, args.run_id)
    chain = None
    if target.batch:
        # The commit list comes only from the operator's approved chain, never from `--approved` or the bundle.
        if args.approved or None in batch_inputs or not RUN_ID.fullmatch(args.run_id):
            raise Refused('invalid_arguments')
        if args.lineage is None:
            raise Refused('lineage_required')
        plan = accepted_plan(args, target)
        chain = approved_chain(args, target, plan)
        approved, scope = [entry['commit'] for entry in chain['commits']], plan.scope
    else:
        if not args.approved or any(value is not None for value in (*batch_inputs, args.lineage)):
            raise Refused('invalid_arguments')
        approved, scope = args.approved, REHEARSAL_SCOPE
    if args.publish and target.fork_id is None:
        raise Refused('fork_not_provisioned')
    if (len(approved) > MAX_COMMITS or approved[-1] != args.candidate
            or len(set([base, *approved])) != len(approved) + 1):
        raise Refused('invalid_approval')
    result.update(base=base, candidate=args.candidate, approved=approved)
    data = stage_bundle(args, bundle)
    tree, files, inputs, object_ids = import_history(target, scope, approved, args.candidate, data, repo)
    result.update(bundle_sha256=args.bundle_sha256, tree=tree)
    if chain:
        lineage_verdict(args, target, chain['commits'], tree)
        # The operator's own names reach the receipt, title and body, so none is recorded before it is scanned.
        inputs.extend(name.encode() for name in (args.run_id, chain['profile'], *plan.beads))
    scanned = scan(inputs, object_ids)
    if chain:
        commits = chain['commits']
        result.update(run_id=args.run_id, plan_sha256=args.plan_sha256, profile=chain['profile'],
                      config_sha256=chain['config_sha256'], beads=[
                          dict(bead=red['bead'], red=red['commit'], green=green['commit'],
                               risk=plan.risks[red['bead']]['tier'], flags=plan.risks[red['bead']]['flags'])
                          for red, green in zip(commits[::2], commits[1::2])])
    result.update(scanner=SCANNER, scanned=scanned)
    integrate(files)
    result.update(integration=IMAGE)
    verdict = oracle_verdict(bundle, args.suite, base, args.candidate, args.suite_sha256, args.expect_base_pass)
    if (not isinstance(verdict, dict) or verdict.get('reason') != 'pass' or verdict.get('base') != base
            or verdict.get('candidate') != args.candidate or verdict.get('tree') != tree
            or type(verdict.get('total')) is not int or not 0 < verdict['total'] <= 24
            or type(verdict.get('passed')) is not int or verdict['passed'] != verdict['total']
            or verdict.get('suite_sha256') != args.suite_sha256
            or verdict.get('expect_base_pass') is not args.expect_base_pass):
        raise Refused('oracle_failed')
    result.update(oracle_passed=verdict['total'], suite_sha256=args.suite_sha256,
                  expect_base_pass=args.expect_base_pass)
    return target


def publisher_token(actor=ACTOR):
    # Never use an ambient GH_TOKEN, the active account or a Git credential helper.
    token = subprocess.check_output(
        ['gh', 'auth', 'token', '--hostname', 'github.com', '--user', actor],
        env=dict(PATH=os.environ['PATH'], HOME=os.environ['HOME'], GH_PROMPT_DISABLED='1'),
        stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15).decode('ascii').strip()
    if not re.fullmatch(r'[A-Za-z0-9_]+', token):
        raise Refused('credential_error')
    return token


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def api(token, path, body=None, *, method=None):
    request = Request('https://api.github.com' + path, method=method,
                      data=None if body is None else json.dumps(body).encode(),
                      headers={'User-Agent': 'gascity-synthetic-publisher', 'Authorization': 'Bearer ' + token,
                               'Content-Type': 'application/json', 'Accept': 'application/vnd.github+json'})
    opener = build_opener(ProxyHandler({}), NoRedirect())
    limit = 1024 * 1024
    try:
        with opener.open(request, timeout=20) as response:
            if response.status != (201 if request.get_method() == 'POST' else 200):
                raise Refused('transport_error')
            data = response.read(limit + 1)
    except HTTPError as exc:
        exc.close()
        if exc.code == 404 and body is None:
            return None
        raise Refused('transport_error') from None
    if len(data) > limit:
        raise Refused('transport_error')
    return json.loads(data, object_pairs_hook=unique_object)


def verify_actor(user):
    if not user or user.get('login') != ACTOR or user.get('id') != ACTOR_ID:
        raise Refused('wrong_actor')


def verify_ref(token, repository, branch, sha):
    ref = api(token, f'/repos/{repository}/git/ref/heads/{branch}')
    if (not ref or ref['ref'] != f'refs/heads/{branch}' or ref['object']['type'] != 'commit'
            or ref['object']['sha'] != sha):
        raise Refused('base_drift' if branch == 'main' else 'head_mismatch')


def verify_ruleset(token, target, branch):
    """Refuse unless the fork lets `branch` be created but never updated or deleted, by anyone.

    Read from the rules GitHub applies to this branch name, then from each ruleset behind them.
    """
    try:
        rules = api(token, f'/repos/{target.fork}/rules/branches/{branch}?per_page=100')
        if not isinstance(rules, list) or len(rules) >= 100:  # A full page may be incomplete.
            raise ValueError('unreadable rules')
        kinds = {rule['type'] for rule in rules}
        if 'creation' in kinds or not {'update', 'deletion'} <= kinds:
            raise ValueError('creation blocked, or update or deletion allowed')
        rulesets = set()
        for rule in rules:
            if rule['type'] not in ('update', 'deletion'):
                continue
            # A fork-sync exception would let the branch move to match the upstream.
            if (rule['ruleset_source_type'] != 'Repository' or rule['ruleset_source'] != target.fork
                    or type(rule['ruleset_id']) is not int
                    or (rule.get('parameters') or {}).get('update_allows_fetch_and_merge', False) is not False):
                raise ValueError('not a plain rule of this repository')
            rulesets.add(rule['ruleset_id'])
        for ruleset_id in sorted(rulesets):
            ruleset = api(token, f'/repos/{target.fork}/rulesets/{ruleset_id}')
            # GitHub omits the two bypass fields without write access: absent is not verified.
            if (ruleset['id'] != ruleset_id or ruleset['enforcement'] != 'active' or ruleset['target'] != 'branch'
                    or ruleset['source_type'] != 'Repository' or ruleset['source'] != target.fork
                    or ruleset['bypass_actors'] != [] or ruleset['current_user_can_bypass'] != 'never'):
                raise ValueError('inactive or bypassable ruleset')
    except (ValueError, KeyError, TypeError, AttributeError):
        raise Refused('ruleset_unverified') from None


def pull_request(target, result):
    """Title and body for the one PR. Every value was validated by `check`; none is candidate text or a path."""
    if not target.batch:
        return 'Synthetic Catalog publisher rehearsal', 'Disposable integration check. Leave this PR open and unmerged.'
    lines = [f'Factory batch `{result["run_id"]}`, opened by the host-side publisher. The owner reviews and merges.',
             '', f'- Run: `{result["run_id"]}`', f'- Profile: `{result["profile"]}`',
             f'- Config SHA-256: `{result["config_sha256"]}`', f'- Plan SHA-256: `{result["plan_sha256"]}`',
             f'- Base: `{result["base"]}`', f'- Candidate: `{result["candidate"]}`',
             f'- Held-out oracle: {result["oracle_passed"]} of {result["oracle_passed"]} cases passed',
             '', '| Bead | Tests commit | Implementation commit | Risk | Flags |', '| --- | --- | --- | --- | --- |']
    review = []
    for bead in result['beads']:
        flags = ', '.join(bead['flags']) or 'none'
        lines.append(f'| {bead["bead"]} | `{bead["red"]}` | `{bead["green"]}` | {bead["risk"]} | {flags} |')
        if bead['risk'] != 'routine' or bead['flags']:
            review.append(f'- {bead["bead"]}: rated {bead["risk"]} ({flags}).')
    if result['expect_base_pass']:
        review.append('- The oracle ran with `--expect-base-pass`: the seed was allowed to pass the same cases, '
                      'so the count above may not tell this batch from the seed.')
    lines += ['', '## Needs human review', '', *review,
              '- The secret scan does not detect a secret split across strings or lines.',
              "- Test results come from the candidate's own test binary; the held-out oracle count above is the "
              'independent check.',
              '- The scope, lineage and oracle checks passed on the host; they do not judge design or readability.']
    return f'Catalog batch {result["run_id"]}', '\n'.join(lines) + '\n'


def provenance(body):
    """The provenance lines and bead rows of a PR body, without spacing, list markers, outer pipes or backticks.

    GitHub may return CRLF, and other text may be edited or added. A second or reformatted line that
    renders as provenance must not be skipped.
    """
    found = []
    for line in body.splitlines():
        text = ' '.join(line.replace('`', '').split())
        item = text[LIST_MARKERS.match(text).end():]
        cells = [cell.strip() for cell in text.strip('| ').split('|')]
        if PROVENANCE.match(item):
            found.append(item)
        elif len(cells) > 1 and any(SHA.fullmatch(cell) for cell in cells):
            found.append('|'.join(cells))
    return found


def run_push(repo, command, *, env, timeout=45):
    cancelled = False

    def stop(_signum, _frame):
        # Never raise between waitpid reaping Git and Popen recording its exit:
        # the process group ID would no longer be safe to signal.
        nonlocal cancelled
        cancelled = True

    handlers = {sig: signal.signal(sig, stop) for sig in STOP_SIGNALS}
    try:
        child = subprocess.Popen(command, cwd=repo, env=env, start_new_session=True,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + timeout
            while not cancelled:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, timeout)
                try:
                    out, _ = child.communicate(timeout=min(remaining, 0.2))
                    break
                except subprocess.TimeoutExpired:
                    continue
        finally:
            if child.returncode is None:
                # The unreaped leader pins the group ID, including HTTPS helpers.
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                child.stdout.close()
                child.wait(timeout=5)
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
    if cancelled:
        raise Refused('interrupted')
    if child.returncode:
        raise Refused('push_failed')
    return out


def push(repo, token, target, branch, candidate):
    # Use exactly the token just verified against /user. Git reads this scoped
    # header from its private environment, not argv, a helper or a config file.
    url = fork_url(target)
    basic = base64.b64encode(f'{ACTOR}:{token}'.encode()).decode()
    env = dict(git_env(repo.parent), GIT_CONFIG_COUNT='1',
               GIT_CONFIG_KEY_0=f'http.{url}.extraHeader',
               GIT_CONFIG_VALUE_0='Authorization: Basic ' + basic)
    ref = 'refs/heads/' + branch
    command = ['git', '-c', 'credential.helper=', '-c', 'http.followRedirects=false',
               'push', '--porcelain', '--no-follow-tags', '--no-recurse-submodules',
               f'--force-with-lease={ref}:', url, f'{candidate}:{ref}']
    out = run_push(repo, command, env=env)
    if f'*\t{candidate}:{ref}\t[new branch]'.encode() not in out.splitlines():
        raise Refused('creation_unconfirmed')


def certify_pr(token, target, branch, result, number, *, existing=False, pr_text=None):
    """Read PR `number` back and refuse unless it is open, unmerged and exactly this branch at this candidate.

    An `existing` PR must also describe this run: its title and provenance lines are the ones this run would write.
    """
    upstream, base = target.upstream, target.base
    if type(number) is not int or number <= 0:
        raise Refused('pr_mismatch')
    result['number'] = number
    verify_ref(token, upstream, 'main', base)
    verify_ref(token, target.fork, 'main', base)
    pr = api(token, f'/repos/{upstream}/pulls/{number}')
    verify_actor(pr['user'])
    pr_base, head = pr['base'], pr['head']
    if (pr['number'] != number or pr['state'] != 'open' or pr['merged'] is not False
            or pr['auto_merge'] is not None or pr['maintainer_can_modify'] is not False
            or pr_base['repo']['id'] != target.upstream_id or pr_base['ref'] != 'main' or pr_base['sha'] != base
            or head['repo']['id'] != target.fork_id or head['ref'] != branch or head['sha'] != result['candidate']):
        raise Refused('pr_mismatch')
    if existing:
        title, body = pr_text or pull_request(target, result)
        # Stockroom supplies a complete host-written receipt, not Catalog's provenance lines.
        actual = pr['body'] or ''
        matches = actual.replace('\r\n', '\n') == body if pr_text else provenance(actual) == provenance(body)
        if pr['title'].strip() != title or not matches:
            raise Refused('provenance_mismatch')
    result.update(state='open_pr', url=f'https://github.com/{upstream}/pull/{number}')


def earlier_pulls(token, target, branch):
    """Every PR ever opened from `branch`: open, closed or merged, on any base, even if the branch is gone."""
    pulls = api(token, f'/repos/{target.upstream}/pulls?head={ACTOR}:{branch}&state=all&per_page=100')
    if not isinstance(pulls, list):
        raise Refused('pr_history_unverified')
    return pulls


def report_earlier_run(token, target, branch, result, pulls, *, pr_text=None):
    """An earlier run of this batch created `branch`. Certify its one PR, or refuse.

    This pushes nothing, opens nothing and changes nothing: one batch gets at most one branch and one PR.
    """
    result.update(actor=ACTOR, fork=target.fork, upstream=target.upstream, branch=branch, existing=True)
    verify_ref(token, target.fork, branch, result['candidate'])
    # Closed and merged PRs count: a batch whose PR was closed is not published again.
    if not pulls:
        raise Refused('branch_exists')  # The earlier run opened no PR that GitHub lists. The owner reconciles.
    if len(pulls) != 1:
        raise Refused('pr_mismatch')
    certify_pr(token, target, branch, result, pulls[0]['number'], existing=True, pr_text=pr_text)


def publish(target, repo, result, *, pr_text=None):
    upstream, fork, base = target.upstream, target.fork, target.base
    token = publisher_token()
    verify_actor(api(token, '/user'))
    for name, repo_id, is_fork in ((upstream, target.upstream_id, False), (fork, target.fork_id, True)):
        metadata = api(token, f'/repos/{name}')
        if (not metadata or metadata['id'] != repo_id or metadata['full_name'] != name
                or metadata['default_branch'] != 'main' or metadata['fork'] is not is_fork
                or metadata['permissions']['push'] is not is_fork
                or is_fork and metadata['parent']['id'] != target.upstream_id):
            raise Refused('wrong_repository')
    candidate = result['candidate']
    # A batch's branch is named by its candidate, so a second run of the same batch finds the first run's
    # branch instead of creating another. The disposable rehearsal keeps a random name.
    branch = target.branch_prefix + (candidate if target.batch else uuid.uuid4().hex)
    exists = api(token, f'/repos/{fork}/git/ref/heads/{branch}') is not None
    if exists and not target.batch:
        raise Refused('branch_exists')
    verify_ref(token, fork, 'main', base)
    verify_ref(token, upstream, 'main', base)
    pulls = []
    if target.batch:
        verify_ruleset(token, target, branch)
        pulls = earlier_pulls(token, target, branch)
    verify_actor(api(token, '/user'))
    if exists:
        report_earlier_run(token, target, branch, result, pulls, pr_text=pr_text)
        return
    if pulls:
        raise Refused('already_published')  # Its branch was removed since. The owner reconciles.
    result.update(actor=ACTOR, fork=fork, upstream=upstream, branch=branch, state='push_unconfirmed')
    push(repo, token, target, branch, candidate)
    result['state'] = 'branch_created'
    verify_ref(token, fork, branch, candidate)
    verify_ref(token, upstream, 'main', base)
    if target.batch:
        # Again: the PR must not open on a branch that could since be moved.
        verify_ruleset(token, target, branch)
    title, body = pr_text or pull_request(target, result)
    result['state'] = 'pr_unconfirmed'
    created = api(token, f'/repos/{upstream}/pulls', {
        'head': f'{ACTOR}:{branch}', 'base': 'main', 'maintainer_can_modify': False, 'title': title, 'body': body,
    })
    certify_pr(token, target, branch, result, created['number'])


def run(argv):
    parser = VerdictParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--bundle-sha256', required=True)
    parser.add_argument('--suite-sha256', required=True, help='approved suite digest')
    parser.add_argument('--expect-base-pass', action='store_true',
                        help='accept an oracle verdict where the base may pass the suite')
    parser.add_argument('--approved', action='append',
                        help='rehearsal target only: one trusted SHA per commit, oldest first')
    parser.add_argument('--plan', type=Path, help='Catalog target: the accepted schema 2 plan, held by the operator')
    parser.add_argument('--plan-sha256', help='Catalog target: digest of the accepted plan')
    parser.add_argument('--chain', type=Path, help="Catalog target: the operator's approved chain")
    parser.add_argument('--lineage', type=Path, help='Catalog target: the host lineage verdict for this candidate')
    parser.add_argument('--run-id', help='Catalog target: the factory run this batch came from')
    parser.add_argument('--publish', action='store_true', help='create a fork branch and open one PR')
    parser.add_argument('bundle', type=Path)
    parser.add_argument('suite', type=Path, help='private file with public synthetic cases only')
    parser.add_argument('base')
    parser.add_argument('candidate')
    result = dict(schema=1, state='not_published')
    failure = 'infra_error'
    try:
        args = parser.parse_args(argv)
        with tempfile.TemporaryDirectory(prefix='gascity-publisher-') as scratch:
            root = Path(scratch).resolve()
            repo = root / 'repo'
            target = check(args, root / 'input.bundle', repo, result)
            if args.publish:
                failure = 'transport_error'
                publish(target, repo, result)
            else:
                result['state'] = 'checked'
        result['reason'] = 'pass'
    except CleanupFailed as exc:
        result.update(reason=exc.reason, helper=exc.helper)
    except Refused as exc:
        result['reason'] = exc.reason
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError,
            subprocess.SubprocessError, http.client.HTTPException):
        result['reason'] = failure
    return result


def main(argv):
    receipt = run(argv)
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt['reason'] == 'pass' else 3


if __name__ == '__main__':
    for sig in STOP_SIGNALS:
        signal.signal(sig, interrupted)
    raise SystemExit(main(sys.argv[1:]))
