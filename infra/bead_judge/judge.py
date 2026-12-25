#!/usr/bin/env python3
"""Decide whether one red or green commit is acceptable for a Catalog plan bead.

Prints one JSON verdict. Exit status 0 is a pass, 10 a quality failure and 3 an
infrastructure failure. Treat any other status, or a missing verdict, as an
infrastructure failure.
"""
import argparse
import contextlib
import ctypes
from dataclasses import dataclass, field, replace
import json
import os
from pathlib import Path
import random
import re
import secrets
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from planner import preflight  # noqa: E402
from planner.scope import protected_path_reason, protected_test_path_reason  # noqa: E402

EXIT = {'pass': 0, 'quality': 10, 'infrastructure': 3}
SHA = re.compile(r'[0-9a-f]{40}')
# The publisher refuses larger or empty objects, and anything but ASCII text.
OBJECT_LIMIT = 8192
# Far more files and directories than a Catalog commit has. One tree listed many times is counted each time.
TREE_LIMIT = 1000
UNPUBLISHABLE = re.compile(rb'[^\t\n\r -~]')
# The publisher runs the suite with these limits.
SUITE_TIMEOUT = '10s'
SUITE_OUTPUT_LIMIT = 256 * 1024
OUTPUT_LIMIT = 1024 * 1024
CLI_OUTPUT_LIMIT = 64 * 1024
# One judgement may take this long in all. The caller's own limit must be longer.
JUDGEMENT_SECONDS = 110
# The command comparison may take this long, unless the parent's program is as slow.
CLI_SECONDS = 30
CLI_SLOWDOWN = 5
DETAIL_LIMIT = 4096
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
PR_SET_CHILD_SUBREAPER = 36
# Set by main() on Linux: processes orphaned below the judge become its children, so run() can stop them.
adopts_orphans = False
# Lines the go command prints when the source itself cannot build. Any other
# line, such as a full disk or a killed compiler, is an infrastructure failure.
SOURCE_ERROR = re.compile(
    r'# |\t|(?:[^\s:]+/)?[^\s:/]+\.go:\d+(?::\d+)?: |found packages |FAIL(?:\t|$)|package \S+$'
    r'|package \S+: build constraints exclude all Go files|runtime\.main_main·f: function main is undeclared')
# The machine ran out of something, or a Go tool was killed. A test that reports
# its own killed child, as in "run: signal: killed", does not match.
RESOURCE_ERROR = re.compile(
    r'no space left on device|cannot allocate memory|resource temporarily unavailable|too many open files'
    r'|text file busy|\b(?:compile|link|asm|vet|cgo): signal: killed')


class Refusal(Exception):
    result = None

    def __init__(self, check, reason, detail=''):
        super().__init__(reason)
        self.check, self.reason, self.detail = check, reason, detail


class Quality(Refusal):
    """The commit breaks a rule."""
    result = 'quality'


class Infrastructure(Refusal):
    """No verdict is possible, or the cause is unclear."""
    result = 'infrastructure'


class TimedOut(Infrastructure):
    pass


class OutputLimit(Infrastructure):
    pass


class Deadline(Infrastructure):
    """The whole judgement ran out of time, whichever command was running."""


def run(command, *, cwd, env, seconds, limit=OUTPUT_LIMIT, stdin=b'', hold_stdin=False, until=None):
    """Run a command in its own process group with bounded time and output.

    hold_stdin leaves stdin open after its content, as a terminal or a waiting
    caller does. until is a time.monotonic() value that no command may outlast.
    """
    label, ended = Path(command[0]).name, False
    late = TimedOut('infra:timeout', f'{label} did not finish within {seconds} seconds')
    deadline = time.monotonic() + seconds
    if until is not None and until < deadline:
        deadline, late = until, Deadline('infra:deadline', f'the judgement ran out of time during {label}')
    if time.monotonic() >= deadline:
        raise late
    with contextlib.ExitStack() as opened:
        if hold_stdin:
            source, held = os.pipe()
            opened.callback(os.close, source)
            opened.callback(os.close, held)
            os.write(held, stdin)  # A few records, far below what a pipe holds.
        else:
            source = opened.enter_context(tempfile.TemporaryFile())
            source.write(stdin)
            source.seek(0)
        child = subprocess.Popen(command, cwd=cwd, env=env, stdin=source, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, start_new_session=True)
        return collect(child, deadline, late, limit, label, ended)


def adopt_orphans():
    """Become the parent of every process orphaned below this one. Only Linux can."""
    global adopts_orphans
    if sys.platform == 'linux':
        adopts_orphans = ctypes.CDLL(None).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) == 0
    return adopts_orphans


def stop_orphans(seconds=5):
    """Kill and reap every child, which includes what a command detached with setsid."""
    children = Path(f'/proc/{os.getpid()}/task/{os.getpid()}/children')
    deadline = time.monotonic() + seconds
    while True:
        for pid in map(int, children.read_text().split()):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            return
        if time.monotonic() > deadline:
            raise Infrastructure('infra:orphans', 'a process left by a command could not be stopped')
        time.sleep(0.01)


def collect(child, deadline, late, limit, label, ended):
    """Return the child's status and output, and leave none of its processes running."""
    def stop():
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):  # macOS reports EPERM for a group of zombies.
            pass
        child.wait()
        if adopts_orphans:
            stop_orphans()  # The group kill misses a process that left the group.

    try:
        buffers = {child.stdout: bytearray(), child.stderr: bytearray()}
        with selectors.DefaultSelector() as selector:
            for stream in buffers:
                selector.register(stream, selectors.EVENT_READ)
            while selector.get_map():
                if time.monotonic() > deadline:
                    raise late
                if not ended and child.poll() is not None:
                    ended = True
                    stop()  # A leftover process may still hold the output open.
                for key, _ in selector.select(0.05):
                    chunk = os.read(key.fileobj.fileno(), 65536)
                    if not chunk:
                        selector.unregister(key.fileobj)
                        continue
                    buffers[key.fileobj].extend(chunk)
                    if len(buffers[key.fileobj]) > limit:
                        raise OutputLimit('infra:output-limit', f'{label} wrote more than {limit} bytes')
        try:
            status = child.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise late from None
        if not ended:
            ended = True
            stop()
        return status, bytes(buffers[child.stdout]), bytes(buffers[child.stderr])
    finally:
        if not ended:
            stop()
        child.stdout.close()
        child.stderr.close()


def text(data):
    return data.decode('utf-8', 'replace')


@dataclass
class Commit:
    owner: str      # 'commit' under judgement, or a trusted 'parent', 'base' or 'test-commit'
    oid: str
    tree: str
    parents: list
    entries: dict = field(default_factory=dict)  # path: (mode, object ID)
    files: dict = field(default_factory=dict)    # path: bytes
    go: dict = field(default_factory=dict)       # path: package name and declared symbols
    functions: dict = field(default_factory=dict)  # path: top-level function names

    def changes(self, other):
        return {path for path in self.entries.keys() | other.entries.keys()
                if self.entries.get(path) != other.entries.get(path)}


class ObjectStore:
    """Read raw objects by hash, so repository config, attributes, hooks, grafts
    and replace refs have no effect."""

    def __init__(self, git_dir, work, until):
        source = Path(git_dir).resolve() / 'objects'
        if not source.is_dir() or '\n' in str(source):
            raise Infrastructure('input:git', 'the Git directory has no objects')
        self.env = {'PATH': os.environ['PATH'], 'HOME': str(work), 'LC_ALL': 'C', 'GIT_CONFIG_NOSYSTEM': '1',
                    'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_ATTR_NOSYSTEM': '1', 'GIT_NO_REPLACE_OBJECTS': '1',
                    'GIT_TERMINAL_PROMPT': '0', 'GIT_NO_LAZY_FETCH': '1'}
        # The reader borrows the target's objects. The checker holds copies whose hashes were checked.
        self.reader, self.checker = work / 'objects.git', work / 'checked.git'
        self.work, self.loaded, self.until = work, {}, until
        for repo in (self.reader, self.checker):
            self.git(work, 'init', '--bare', '--template=', '--object-format=sha1', '-q', str(repo))
        (self.reader / 'objects/info').mkdir(exist_ok=True)
        (self.reader / 'objects/info/alternates').write_text(f'{source}\n')

    def git(self, cwd, *args, stdin=b'', allowed=(0,)):
        status, out, err = run(['git', *args], cwd=cwd, env=self.env, seconds=30, limit=16 * OUTPUT_LIMIT, stdin=stdin,
                               until=self.until)
        if status not in allowed:
            raise Infrastructure('input:git', f'git {args[0]} exited {status}', text(err))
        return status, out, err

    def read(self, kind, oids, refuse):
        """Return {ID: bytes}. An object over the publisher's limit is refused before it is read."""
        wanted = sorted(set(oids) - self.loaded.keys())
        if wanted:
            request = ''.join(f'{oid}\n' for oid in wanted).encode()
            sizes = self.git(self.reader, 'cat-file', '--batch-check', stdin=request)[1].decode().splitlines()
            for oid, line in zip(wanted, sizes, strict=True):
                parts = line.split(' ')
                if parts[:2] != [oid, kind] or len(parts) != 3:
                    raise Infrastructure('input:git', f'{oid} is not a readable {kind}')
                if not 0 < int(parts[2]) <= OBJECT_LIMIT:
                    refuse('object-size', f'{kind} {oid} is {parts[2]} bytes; the limit is 1 to {OBJECT_LIMIT}')
            batch = self.git(self.reader, 'cat-file', '--batch', stdin=request)[1]
            for oid, line in zip(wanted, sizes, strict=True):
                header, _, rest = batch.partition(b'\n')
                size = int(line.split(' ')[2])
                content, batch = rest[:size], rest[size + 1:]
                if header.decode() != line or len(content) != size:
                    raise Infrastructure('input:git', f'{oid} is not a readable {kind}')
                self.loaded[oid] = (kind, content)
            with tempfile.TemporaryDirectory(dir=self.work) as copies:
                paths = [Path(copies, oid) for oid in wanted]
                for path in paths:
                    path.write_bytes(self.loaded[path.name][1])
                stored = self.git(self.checker, 'hash-object', '-w', '--literally', '--no-filters', '-t', kind,
                                  '--stdin-paths', stdin=''.join(f'{path}\n' for path in paths).encode())[1]
            if stored.decode().split() != wanted:
                raise Infrastructure('input:git', 'an object does not match its ID')
        if any(self.loaded[oid][0] != kind for oid in oids):
            raise Infrastructure('input:git', f'an object is not a {kind}')
        return {oid: self.loaded[oid][1] for oid in oids}

    def fsck(self, oid, boundaries):
        """Return Git's strict findings on the loaded objects, or None if there are none."""
        # History before a boundary commit is not loaded, so tell Git to stop there.
        (self.checker / 'shallow').write_text(''.join(f'{name}\n' for name in boundaries if name in self.loaded))
        status, out, err = self.git(self.checker, 'fsck', '--strict', '--no-reflogs', '--no-dangling', oid,
                                    allowed=(0, 1))
        return text(out + err) if status else None


@dataclass
class Suite:
    outcomes: dict     # (package, test): actions in the order reported
    binaries: list     # exit status of each test binary
    status: int
    build_failed: bool
    output: str

    @property
    def timed_out(self):
        return 'panic: test timed out after' in self.output

    def tests(self, action):
        """Top-level tests with an action on themselves or on a subtest."""
        return {(package, name.split('/')[0])
                for (package, name), actions in self.outcomes.items() if action in actions}

    def final(self):
        return {key: set(actions) & {'pass', 'fail', 'skip'} for key, actions in self.outcomes.items()}

    def passed_once(self, key):
        """The publisher refuses a test that reports a second run or pass."""
        return [action for action in self.outcomes.get(key, ()) if action in ('run', 'pass')] == ['run', 'pass']


class Judge:
    def __init__(self, request, work, cache, until):
        self.request, self.work, self.cache, self.until = request, work, cache, until
        self.stage, self.seed = request.stage, request.seed
        self.count = 0
        self.go = shutil.which('go')
        if not self.go or not shutil.which('git'):
            raise Infrastructure('infra:toolchain', 'go and git must be on PATH')

    # Files and commits

    def scratch(self, label):
        self.count += 1
        path = self.work / f'{self.count:02}-{label}'
        path.mkdir()
        return path

    def refuser(self, owner):
        def refuse(rule, reason, detail=''):
            # Only the judged commit is the worker's fault. The others were accepted earlier.
            if owner == 'commit':
                raise Quality(f'{self.stage}:{rule}', reason, detail)
            raise Infrastructure(f'input:{owner}', f'{rule}: {reason}', detail)
        return refuse

    def commit(self, oid, owner):
        refuse = self.refuser(owner)
        raw = self.store.read('commit', [oid], refuse)[oid]
        header = re.match(rb'tree ([0-9a-f]{40})\n((?:parent [0-9a-f]{40}\n)*)author ', raw)
        if not header:
            refuse('git-object', 'malformed commit')
        if UNPUBLISHABLE.search(raw):
            refuse('text', 'the commit message or author is not plain ASCII text')
        commit = Commit(owner, oid, header[1].decode(), [line[7:].decode() for line in header[2].splitlines()])
        pending, walked = [('', commit.tree, 0)], 0
        while pending:
            prefix, tree, depth = pending.pop()
            walked += 1
            if walked + len(commit.entries) > TREE_LIMIT:
                refuse('tree-size', f'the commit has more than {TREE_LIMIT} files and directories')
            raw = self.store.read('tree', [tree], refuse)[tree] if depth <= 16 else b'too deep'
            while raw:
                match = re.match(rb'([0-7]{5,6}) ([^\0/]+)\0(.{20})', raw, re.S)
                if not match:
                    refuse('git-object', f'malformed tree {tree}')
                raw = raw[match.end():]
                # Undecodable bytes stay distinct, and never equal a declared path.
                path = prefix + os.fsdecode(match[2])
                if match[1] == b'40000':
                    pending.append((path + '/', match[3].hex(), depth + 1))
                elif path in commit.entries:
                    refuse('git-object', f'duplicate path {path!r}')
                else:
                    commit.entries[path] = (match[1].decode(), match[3].hex())
        return commit

    def load_files(self, commit):
        """Read the tree's files and refuse anything the publisher would refuse."""
        refuse = self.refuser(commit.owner)
        for path, (mode, _) in sorted(commit.entries.items()):
            if mode != '100644':
                refuse('file-mode', f'{path!r} is not a regular non-executable file (mode {mode})')
            if not re.fullmatch(r'[!-~]+', path):
                refuse('text', f'the path {path!r} is not plain ASCII text')
        blobs = self.store.read('blob', [oid for _, oid in commit.entries.values()], refuse)
        commit.files = {path: blobs[oid] for path, (_, oid) in commit.entries.items()}
        for path, content in sorted(commit.files.items()):
            if UNPUBLISHABLE.search(content):
                refuse('text', f'{path!r} is not plain ASCII text')
        findings = self.store.fsck(commit.oid, {self.base_oid, self.request.parent})
        if findings:
            refuse('git-object', 'git fsck --strict refused the commit', findings)

    def export(self, commit, label, extra=None):
        source = self.scratch(label)
        for path, content in {**commit.files, **(extra or {})}.items():  # Checked against the blob IDs.
            target = source / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, 'xb') as handle:  # Two paths may name one file on some filesystems.
                handle.write(content)
        if self.differences(commit, source, extra):
            raise Infrastructure('infra:export', 'the exported files do not match the commit')
        return source

    @staticmethod
    def differences(commit, source, extra=None):
        """Compare every path and byte on disk with the commit's blobs."""
        expected = {**commit.files, **(extra or {})}
        actual = {}
        for directory, names, files in os.walk(source):
            for name in names + files:
                path = Path(directory, name)
                if path.is_symlink() or not path.is_dir():
                    regular = path.is_file() and not path.is_symlink()
                    actual[path.relative_to(source).as_posix()] = path.read_bytes() if regular else 'not a regular file'
        return sorted(path for path in expected.keys() | actual.keys() if expected.get(path) != actual.get(path))

    # Go

    def environment(self, home, temp):
        return {'PATH': os.environ['PATH'], 'HOME': str(home), 'TMPDIR': str(temp), 'LC_ALL': 'C',
                'GOCACHE': str(self.cache), 'GOTOOLCHAIN': 'local', 'GOENV': 'off', 'GOWORK': 'off',
                'GOPROXY': 'off', 'GOSUMDB': 'off', 'GOFLAGS': '', 'CGO_ENABLED': '0'}

    def tool(self, *command, cwd, seconds=100, stdin=b''):
        """Run a command that does not execute code from a commit."""
        return run([str(part) for part in command], cwd=cwd, env=self.tool_env, seconds=seconds, stdin=stdin,
                   until=self.until)

    def helper(self, command, request):
        status, out, err = self.tool(self.gosource, command, cwd=self.work, stdin=json.dumps(request).encode())
        if status:
            raise Infrastructure('infra:gosource', f'{command} failed', text(err))
        return json.loads(out)

    def compile(self, source, *command):
        """Return compiler output if the source is at fault, or None if it builds."""
        status, out, err = self.tool(self.go, *command, cwd=source)
        if status == 0:
            return None
        output = text(out + err)
        lines = [line for line in output.splitlines() if line]
        explained = lines and all(SOURCE_ERROR.match(line) for line in lines)
        if status != 1 or not explained or RESOURCE_ERROR.search(output):
            raise Infrastructure('infra:build', f'go {command[0]} failed without a source error', output)
        return output

    def compile_tests(self, source):
        # -e lists every error. The suite runs vet. Nothing from the commit runs here.
        return self.compile(source, 'test', '-c', '-vet=off', '-gcflags=-e', '-mod=readonly', '-buildvcs=false',
                            '-o', f'{self.scratch("test-binaries")}/', './...')

    def private_dirs(self):
        root = self.scratch('private')
        home, temp = root / 'home', root / 'tmp'
        home.mkdir()
        temp.mkdir()
        return home, temp

    def suite(self, source, private=None, only=None):
        home, temp = private or self.private_dirs()
        statuses = self.scratch('status') / 'binaries'
        command = [self.go, 'test', '-json', '-count=1', f'-timeout={SUITE_TIMEOUT}', '-mod=readonly',
                   '-buildvcs=false', f'-exec=/bin/sh {Path(__file__).with_name("record-status.sh")} {statuses}']
        if only:
            command.append(f'-run=^({"|".join(only)})$')
        try:
            status, out, err = run([*command, './...'], cwd=source, env=self.environment(home, temp), seconds=100,
                                   limit=SUITE_OUTPUT_LIMIT, until=self.until)
        except OutputLimit as exc:
            raise Quality(f'{self.stage}:test-output', exc.reason) from None
        outcomes, output, build_failed = {}, [text(err)], False
        try:
            for line in out.splitlines():
                event = json.loads(line)
                action = event['Action']
                build_failed = build_failed or action == 'build-fail'
                output.append(event.get('Output', ''))
                if 'Test' in event:
                    outcomes.setdefault((event['Package'], event['Test']), []).append(action)
        except (ValueError, KeyError, TypeError):
            raise Infrastructure('infra:test-events', 'go test wrote something other than events', text(out)) from None
        output = ''.join(output)
        binaries = [int(line) for line in statuses.read_text().split()] if statuses.exists() else []
        if status and (status != 1 or RESOURCE_ERROR.search(output) or max(binaries, default=0) >= 125
                       or not binaries and not build_failed):
            raise Infrastructure('infra:test-run', f'go test exited {status} for an unclear reason', output)
        return Suite(outcomes, binaries, status, build_failed, output)

    def suite_run_twice_if_slow(self, source, private=None, only=None):
        """Run the suite, and once more if it timed out. One slow run could be the machine. Two are the commit."""
        suite = self.suite(source, private, only)
        if suite.timed_out and not self.suite(source, private, only).timed_out:
            raise Infrastructure(f'{self.stage}:suite-unstable', 'the tests timed out once, then finished', suite.output)
        return suite

    def not_passing(self, suite, expected):
        """Return (rule, reason) unless every expected test ran and passed with no skips."""
        if suite.build_failed:
            return 'vet', 'go vet refused the package'
        if skipped := suite.tests('skip'):
            return 'test-skipped', f'skipped: {names(skipped)}'
        if failed := suite.tests('fail'):
            return f'test:{min(failed)[1]}', f'failed: {names(failed)}'
        if missing := {key for key in expected if not suite.passed_once(key)}:
            return 'test-not-run', f'not exactly one run and one pass event: {names(missing)}'
        if suite.status or any(suite.binaries):
            return 'suite', 'the tests passed but the test binary did not'
        return None

    # Rules shared by both stages

    def judge(self):
        request = self.request
        self.store = ObjectStore(request.git_dir, self.work, self.until)
        home, temp = self.private_dirs()
        self.tool_env = self.environment(home, temp)
        self.gosource = self.work / 'gosource'
        status, _, err = self.tool(self.go, 'build', '-o', self.gosource, Path(__file__).with_name('gosource.go'),
                                   cwd=self.work)
        if status:
            raise Infrastructure('infra:gosource', 'cannot build the source helper', text(err))
        self.read_plan()
        self.parent = self.read_parent()
        if self.stage == 'red':
            self.tests = self.commit(request.commit, 'commit')
            self.check_test_commit(self.tests)
            self.red()
        else:
            self.tests = self.commit(request.test_commit, 'test-commit')
            self.check_test_commit(self.tests)
            self.candidate = self.commit(request.commit, 'commit')
            self.check_implementation_commit()
            self.green()

    def read_plan(self):
        # A plan was accepted once already. Checking it again refuses a damaged
        # file or one accepted under other rules.
        try:
            draft, self.plan_sha256 = preflight.read_plan(self.request.plan)
            base = draft['base_commit']
            if not SHA.fullmatch(base):
                raise ValueError('base_commit must be a full Git commit ID')
        except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
            raise Infrastructure('input:plan', f'cannot read the plan: {exc}') from None
        self.base_oid = base
        self.base = self.commit(base, 'base')
        self.load_files(self.base)
        spec = preflight.CATALOG_SPEC
        try:
            plan, _, _ = preflight.preflight_schema2(
                draft, self.export(self.base, 'base'), spec.read_bytes(), plan_sha256=self.plan_sha256,
                input_paths=(spec, self.request.plan))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            raise Infrastructure('input:plan', f'preflight refused the plan: {exc}') from None
        self.beads = plan['beads']
        found = [bead for bead in self.beads if bead['id'] == self.request.bead]
        if len(found) != 1:
            raise Infrastructure('input:bead', f'the plan has no bead {self.request.bead!r}')
        self.bead, = found
        if len(self.bead['cli_changes']) > 1:
            # At red the other lists are not implemented either, so the planned test fails whatever one list answers.
            raise Infrastructure('input:plan', 'the judge checks one changed argument list per bead')
        self.test_file, = self.bead['test_files']
        self.declared = {entry['path'] for entry in self.bead['files']}
        self.module = re.search(rb'(?m)^module[ \t]+"?([^\s"]+)', self.base.files.get('go.mod', b''))
        if not self.module:
            raise Infrastructure('input:base', 'the base commit has no Go module')
        self.module = self.module[1].decode()

    def read_parent(self):
        parent = self.commit(self.request.parent, 'parent')
        # Each earlier bead adds one test commit and one implementation commit.
        ancestor = parent
        for _ in range(2 * (len(self.beads) - 1)):
            if ancestor.oid == self.base.oid or len(ancestor.parents) != 1:
                break
            ancestor = self.commit(ancestor.parents[0], 'parent')
        if ancestor.oid != self.base.oid:
            raise Infrastructure('input:parent', 'the parent is not a short linear chain from the plan base')
        self.load_files(parent)
        self.inspect(parent)
        return parent

    def package(self, path):
        directory = path.rpartition('/')[0]
        return f'{self.module}/{directory}' if directory else self.module

    def inspect(self, commit):
        """Check Go syntax and formatting, and record each file's declarations."""
        refuse = self.refuser(commit.owner)
        paths = sorted(path for path in commit.files if path.endswith('.go'))
        self.findings = self.helper('inspect', {path: commit.files[path].decode('ascii') for path in paths})
        for path in paths:
            if self.findings[path]['error']:
                refuse('syntax', f'{path!r} does not parse', self.findings[path]['error'])
            if not self.findings[path]['formatted']:
                refuse('format', f'{path!r} is not formatted with gofmt')
        commit.functions = {path: self.findings[path]['functions'] for path in paths}
        source = self.export(commit, commit.owner)
        try:
            commit.go = preflight.parse_go({path: {'Path': str(source / path)} for path in paths})
        except (ValueError, OSError) as exc:
            raise Infrastructure('infra:gosource', f'cannot list declarations: {exc}') from None

    @staticmethod
    def declared_tests(commit, path):
        # Go runs only functions, so a type or variable named like a test is not one.
        return [name for name in commit.functions[path] if preflight.go_test_func_name(name)]

    def expected_tests(self, commit):
        return {(self.package(path), name) for path in commit.go if path.endswith('_test.go')
                for name in self.declared_tests(commit, path)}

    def check_test_commit(self, commit):
        refuse = self.refuser(commit.owner)
        if commit.parents != [self.parent.oid]:
            refuse('lineage', f'expected exactly one commit on {self.parent.oid}')
        changed = commit.changes(self.parent)
        if not changed:
            refuse('scope', 'the commit changes no files')
        if reason := protected_test_path_reason(self.test_file):
            raise Infrastructure('input:plan', f'{reason}: {self.test_file!r}')
        if changed != {self.test_file}:
            refuse('scope', f'only {self.test_file!r} may change, not {sorted(changed - {self.test_file})}')
        if self.test_file in self.parent.entries:
            refuse('scope', f'{self.test_file!r} already exists')
        self.load_files(commit)
        self.inspect(commit)
        functions = commit.functions[self.test_file]
        for name in ('TestMain', 'init'):
            if name in functions:
                refuse('test-setup', f'the test file must not define {name}')
        if position := self.findings[self.test_file]['skip']:
            refuse('test-skip', f'{position}: the test file must not call Skip')
        if position := self.findings[self.test_file]['unconditional']:
            refuse('test-unconditional-failure', f'{position}: the test fails whatever the code returns')
        planned = sorted(self.bead['red']['tests'])
        runnable = sorted(name for name in functions
                          if name.startswith(('Benchmark', 'Example', 'Fuzz')) or preflight.go_test_func_name(name))
        if runnable != planned:
            refuse('test-names', f'expected exactly the planned tests {planned}, found {runnable}')
        self.planned = {(self.package(self.test_file), name) for name in planned}

    def check_implementation_commit(self):
        commit = self.candidate
        refuse = self.refuser('commit')
        if commit.parents != [self.tests.oid]:
            refuse('lineage', f'expected exactly one commit on the accepted test commit {self.tests.oid}')
        changed = commit.changes(self.tests)
        if not changed:
            refuse('scope', 'the commit changes no files')
        # Repeat the plan's path rules here, in case a plan was accepted without them.
        for path in sorted(changed):
            if path.endswith('_test.go') and path in self.tests.entries:
                refuse('test-modified', f'accepted test {path!r} changed')
            if reason := protected_path_reason(path, self.bead['protected_path_flags']):
                refuse('protected-path', f'{reason}: {path!r}')
        if extra := changed - self.declared:
            refuse('scope', f'undeclared files changed: {sorted(extra)}')
        if deleted := changed - commit.entries.keys():
            refuse('scope', f'declared files were deleted: {sorted(deleted)}')
        self.load_files(commit)
        self.inspect(commit)

    # Red

    def red(self):
        accepted = self.expected_tests(self.parent)
        suite = self.parent_suite(self.export(self.parent, 'parent-suite'))
        if problem := self.not_passing(suite, accepted):
            raise Infrastructure('red:parent-suite', f'the parent suite is not green: {problem[1]}', suite.output)

        errors = self.compile_tests(self.export(self.tests, 'submission'))
        missing = self.bead['red']['missing_symbols']
        stubs, stubbed = self.stubs()
        if errors:
            self.check_missing_symbols(errors, missing)
            if not stubbed:
                raise Infrastructure('input:plan', 'the plan declares no symbol that is missing')
        elif unused := sorted(stubbed & set(missing)):
            # A test that builds without them can only look at the source text or at older code.
            raise Quality('red:missing-symbol-unused', f'the test uses none of the planned symbols {unused}')
        else:
            self.fails_twice('submission', None, accepted, 'test-passes-early')
        if stubs:
            source = self.export(self.tests, 'stubs', stubs)
            if output := self.compile_tests(source):
                raise Quality('red:build', 'the test does not compile against the planned declarations', output)
            self.fails_twice('stubs', stubs, accepted, 'test-passes-on-stub')
        if self.bead['cli_changes']:
            self.rejects_wrong_commands(stubs)

    def parent_suite(self, source):
        try:
            return self.suite(source)
        except Quality as exc:
            raise Infrastructure('red:parent-suite', exc.reason) from None

    def check_missing_symbols(self, errors, missing):
        test = re.escape(Path(self.test_file).name)
        for line in errors.splitlines():
            if not line or line.startswith(('# ', 'FAIL')):
                continue
            match = re.fullmatch(rf'(?:\S*/)?{test}:\d+:\d+: (?:undefined: (?:\w+\.)?(?P<name>\w+)'
                                 r'|\S+ undefined \(type \*?(?:\w+\.)?(?P<type>\w+)(?:\[.*\])? has no field or method '
                                 r'(?P<method>\w+)(?:, but .*)?\))', line)
            name = match and (match['name'] or f'{match["type"]}.{match["method"]}')
            if not name or name not in missing:
                raise Quality('red:build', f'the build may fail only on the missing symbols {missing}', errors)

    def planned_declarations(self):
        """Return {directory prefix: declarations} for what the bead produces."""
        by_directory = {}
        for item in self.bead['produces']:
            directory = '' if item['package'] == '.' else f'{item["package"]}/'
            by_directory.setdefault(directory, []).append(item['declaration'])
        return by_directory

    @staticmethod
    def package_sources(commit, directory):
        """Return a directory's non-test Go files and its package name."""
        sources = [path for path in commit.go
                   if path.rpartition('/')[0] == directory.rstrip('/') and not path.endswith('_test.go')]
        return sources, commit.go[sources[0]]['package'] if sources else directory.rstrip('/').rpartition('/')[2]

    def planned_file(self, command, commit, directory, declarations, known):
        """Have gosource write a file from declarations, importing what the commit's package imports."""
        sources, name = self.package_sources(commit, directory)
        return self.helper(command, {'package': name, 'declarations': declarations, 'known': known,
                                     'sources': [commit.files[path].decode('ascii') for path in sources]}).encode()

    def stubs(self):
        """Return files with zero-value versions of what the plan adds to the parent, and the symbols in them."""
        stubbed, checks, known = set(), {}, None
        existing = {(self.package(path), name) for path, parsed in self.parent.go.items()
                    if not path.endswith('_test.go') for name in parsed['symbols']}
        # Create the declared files too, so a test cannot pass or fail on their presence alone.
        files = {path: f'package {self.package_sources(self.parent, path.rpartition("/")[0])[1]}\n'.encode()
                 if path.endswith('.go') else b'\n' for path in self.declared - self.parent.entries.keys()}
        for directory, declarations in self.planned_declarations().items():
            symbols = preflight.parse_go({item: {'Declaration': item} for item in declarations})
            new = [item for item in declarations
                   if not all((self.package(directory + 'x'), name) in existing for name in symbols[item]['symbols'])]
            stubbed.update(name for item in new for name in symbols[item]['symbols'])
            if not new:
                continue
            known = known or self.known_packages(self.parent)
            # Stubs go in a file the bead creates, where an implementer would put them, so a test
            # that searches the source text for a declaration finds it and passes on the stub.
            created = sorted(path for path in files if path.endswith('.go') and not path.endswith('_test.go')
                             and path.rpartition('/')[0] == directory.rstrip('/'))
            target = created[0] if created else f'{directory}judge_stub_{secrets.token_hex(8)}.go'
            files[target] = self.planned_file('stubs', self.parent, directory, new, known)
            checks[f'{directory}judge_contract_{secrets.token_hex(8)}.go'] = self.planned_file(
                'contract', self.parent, directory, new, known)
        if files:
            # Stubs that cannot compile alone, or that fail the check green will apply to the
            # implementation, are a plan fault, not a test fault.
            if output := self.compile(self.export(self.parent, 'stub-check', {**files, **checks}), 'build',
                                      '-mod=readonly', '-buildvcs=false', '-o', f'{self.scratch("stub-packages")}/',
                                      './...'):
                raise Infrastructure('input:plan', 'the planned declarations do not compile at the parent', output)
        return files, stubbed

    def known_packages(self, commit):
        source = self.export(commit, 'packages')
        status, out, err = self.tool(self.go, 'list', '-mod=readonly', '-f', '{{.Name}} {{.ImportPath}}',
                                     'std', './...', cwd=source)
        if status:
            raise Infrastructure('infra:build', 'go list failed', text(err))
        known = {}
        for line in text(out).splitlines():
            name, path = line.split(' ')
            private = {'internal', 'vendor'} & set(path.split('/')) and not path.startswith(f'{self.module}/')
            if name != 'main' and not private:
                known.setdefault(name, []).append(path)
        return known

    def fails_twice(self, label, extra, accepted, passing_rule):
        # Both runs share a checkout, TMPDIR and HOME, so a test that only fails
        # the first time it sees a file is caught.
        source, private, final = self.export(self.tests, label, extra), self.private_dirs(), None
        for attempt in (1, 2):
            suite = self.suite_run_twice_if_slow(source, private)
            problem = self.not_failing(suite, accepted, passing_rule)
            if attempt == 2 and (problem or suite.final() != final):
                raise Quality('red:not-repeatable', 'the second run differed: '
                              + (problem[1] if problem else 'other subtests failed'), suite.output)
            if problem:
                raise Quality(f'red:{problem[0]}', problem[1], suite.output)
            if changed := self.differences(self.tests, source, extra):
                raise Quality('red:modifies-checkout', f'the tests changed files in the checkout: {changed}')
            final = suite.final()

    def not_failing(self, suite, accepted, passing_rule):
        """Return (rule, reason) unless exactly the planned tests fail, by assertion."""
        if suite.build_failed:
            return 'vet', 'go vet refused the package'
        if suite.timed_out:
            return 'test-timeout', f'the tests did not finish within {SUITE_TIMEOUT}'
        if skipped := suite.tests('skip'):
            return 'test-skipped', f'skipped: {names(skipped)}'
        if any(status not in (0, 1) for status in suite.binaries):
            return 'panic', 'the test binary crashed; a panic is not a failed assertion'
        failed = suite.tests('fail')
        if regressed := failed - self.planned:
            return 'regression', f'accepted tests failed: {names(regressed)}'
        if missing := self.planned - failed:
            if passed := missing & suite.tests('pass'):
                return passing_rule, f'passed without the implementation: {names(passed)}'
            return 'test-not-run', f'no failed assertion: {names(missing)}'
        if regressed := accepted - suite.tests('pass'):
            return 'regression', f'accepted tests did not pass: {names(regressed)}'
        return None

    def rejects_wrong_commands(self, stubs):
        """Require a planned test to fail on each of three answers no command should give."""
        nonce = secrets.token_hex(16)
        sources = {path: self.parent.files[path].decode('ascii') for path in self.parent.go
                   if '/' not in path and not path.endswith('_test.go')}
        status = secrets.randbelow(50) + 64
        for rule, answer in (('stdout', (0, nonce + '\n', '')), ('stderr', (0, '', nonce + '\n')),
                             ('status', (status, '', ''))):
            probe = self.helper('probe', {'sources': sources, 'suffix': nonce, 'args': self.bead['cli_changes'],
                                          'status': answer[0], 'stdout': answer[1], 'stderr': answer[2]})
            modified = {path: source.encode() for path, source in probe.items()}
            replaced = replace(self.tests, files={**self.tests.files, **modified})
            source = self.export(replaced, f'wrong-{rule}', stubs)
            if output := self.compile_tests(source):
                raise Infrastructure('infra:probe', 'the modified parent does not compile', output)
            suite = self.suite_run_twice_if_slow(source, only=sorted(name for _, name in self.planned))
            if suite.build_failed:
                raise Infrastructure('infra:probe', 'go vet refused the modified parent', suite.output)
            if suite.timed_out:
                raise Quality('red:test-timeout', f'the tests did not finish within {SUITE_TIMEOUT}', suite.output)
            if not suite.tests('fail') & self.planned:
                raise Quality('red:test-accepts-wrong-output',
                              f'no planned test failed when {self.bead["cli_changes"]} gave a wrong {rule}',
                              suite.output)

    # Green

    def green(self):
        expected = self.expected_tests(self.candidate)
        source = self.export(self.candidate, 'candidate')
        if output := self.compile(source, 'build', '-mod=readonly', '-buildvcs=false',
                                  '-o', f'{self.scratch("packages")}/', './...') or self.compile_tests(source):
            raise Quality('green:build', 'the commit does not compile', output)
        self.check_produced()
        suite = self.suite_run_twice_if_slow(source)
        if suite.timed_out:
            raise Quality('green:test-timeout', f'the suite did not finish within {SUITE_TIMEOUT}', suite.output)
        if problem := self.not_passing(suite, expected):
            raise Quality(f'green:{problem[0]}', problem[1], suite.output)
        if changed := self.differences(self.candidate, source):
            raise Quality('green:modifies-checkout', f'the tests changed files in the checkout: {changed}')
        self.check_control(expected)
        self.compare_commands()

    def check_produced(self):
        """Refuse a commit that lacks a planned declaration or gives it another type.

        A later bead's test is written against the plan, so its author would be blamed.
        """
        planned = self.planned_declarations()
        if not planned:
            return
        known = self.known_packages(self.candidate)
        checks = {f'{directory}judge_contract_{secrets.token_hex(8)}.go': self.planned_file(
            'contract', self.candidate, directory, declarations, known) for directory, declarations in planned.items()}
        if output := self.compile(self.export(self.candidate, 'produced', checks), 'build', '-mod=readonly',
                                  '-buildvcs=false', '-o', f'{self.scratch("produced-packages")}/', './...'):
            raise Quality('green:produces', 'a planned declaration is missing or has another type', output)

    def check_control(self, expected):
        """Prove the suite can still report a failure, by adding a test that must fail."""
        nonce, name = secrets.token_hex(16), f'TestJudgeControl{secrets.token_hex(8)}'
        extra, controls = {}, set()
        for path in sorted(self.candidate.go):
            directory = path.rpartition('/')[0]
            package = self.package(path)
            if path.endswith('_test.go') and (package, name) not in controls and any(p == package for p, _ in expected):
                extra[f'{directory + "/" if directory else ""}judge_control_{nonce}_test.go'] = (
                    f'package {self.candidate.go[path]["package"]}\n\nimport "testing"\n\n'
                    f'func {name}(t *testing.T) {{ t.Fatal("{nonce}") }}\n').encode()
                controls.add((package, name))
        suite = self.suite(self.export(self.candidate, 'control', extra))
        if suite.timed_out:
            raise Infrastructure('green:suite-unstable', 'the suite passed, then timed out', suite.output)
        if (not controls or suite.status != 1 or suite.output.count(nonce) < len(controls)
                or suite.tests('fail') != controls or expected - suite.tests('pass')):
            raise Quality('green:control', 'the suite did not report exactly the added failing test', suite.output)

    def compare_commands(self):
        """Compare the program with the parent's on calls the bead does not declare as changed."""
        programs = []
        for commit, label in ((self.parent, 'parent-program'), (self.candidate, 'candidate-program')):
            program = self.scratch(label) / 'program'
            if output := self.compile(self.export(commit, f'{label}-source'), 'build', '-mod=readonly', '-trimpath',
                                      '-buildvcs=false', '-o', str(program), '.'):
                self.refuser(commit.owner)('build', 'the program does not build', output)
            if not program.is_file():
                raise Infrastructure('infra:build', 'go build wrote no program')
            programs.append(program)
        # The parent runs beside the candidate, so a slow machine slows both.
        spent = [0.0, 0.0]

        def both(args, stdin, held):
            results = []
            for index, program in enumerate(programs):
                started = time.monotonic()
                results.append(self.invoke(program, args, stdin, held))
                spent[index] += time.monotonic() - started
            return results

        for args, stdin, held in invocations(self.beads, self.bead, random.Random(self.seed)):
            expected, actual = both(args, stdin, held)
            if spent[1] > max(CLI_SECONDS, CLI_SLOWDOWN * spent[0]):
                raise Quality('green:cli-slow', f'the program took {spent[1]:.0f} seconds on calls that took the '
                              f"parent's {spent[0]:.0f}; the limit is {CLI_SECONDS} seconds or {CLI_SLOWDOWN} times")
            if expected is None:
                if held:
                    continue  # The parent waits for input here, so there is nothing to compare.
                raise Infrastructure('green:cli-parent', f'the parent did not finish for {list(args)!r}')
            if actual == expected:
                continue
            # A parent that changes its answer, or a candidate that matches once, shows nothing about the commit.
            again = both(args, stdin, held)
            if again[0] != expected or again[1] == expected:
                raise Infrastructure('green:cli-unstable', f'results for {list(args)!r} differ between runs')
            waiting = ', with stdin left open' if held else ''
            raise Quality('green:cli-changed', f'undeclared change for arguments {list(args)!r}{waiting}',
                          f'stdin {stdin!r}\n(status, stdout, stderr)\nexpected {expected!r}\nactual   {actual!r}\n')

    def invoke(self, program, args, stdin, held=False):
        """Return status and both streams, or None if the program did not finish."""
        home, temp = self.private_dirs()
        try:
            result = run([str(program), *args], cwd=temp, env=self.environment(home, temp), seconds=5,
                         limit=CLI_OUTPUT_LIMIT, stdin=stdin, hold_stdin=held, until=self.until)
        except (TimedOut, OutputLimit):
            return None
        if result[0] == -signal.SIGKILL:
            raise Infrastructure('infra:test-run', 'the program was killed')
        return result


def names(tests):
    return ', '.join(sorted(name for _, name in tests))


def invocations(beads, bead, rng):
    """Yield (arguments, stdin, held) calls the bead must leave unchanged.

    Flags come from the plan. The rest are generic: codes, common flags and
    aliases a careless implementation might also accept. held leaves stdin
    open after its content, as a terminal does, so a program that newly reads
    all of stdin first is seen to wait.
    """
    def code():
        letters = ''.join(rng.choice('ABCDEFGHIJKLMNOPQRSTUVWXYZ') for _ in range(2))
        return f'{letters}-{rng.randrange(1000):03}'

    planned = [tuple(args) for other in beads for args in other['cli_changes']]
    declared = {tuple(args) for args in bead['cli_changes']}
    valid = [code() for _ in range(12)] + ['AA-000', 'ZZ-999']
    calls = [(), ('',), *((item,) for item in valid)]
    for change in (str.lower, str.capitalize, lambda c: c[:-1], lambda c: c + '0', lambda c: c[1:], lambda c: 'A' + c,
                   lambda c: c.replace('-', ''), lambda c: c.replace('-', '_'), lambda c: ' ' + c, lambda c: c + ' ',
                   lambda c: c + '\n', lambda c: c + '\r\n', lambda c: c[:2] + c[3:] + '-', lambda c: '-' + c,
                   lambda c: c[:3] + '\u0661\u0662\u0663', lambda c: '\u00c5' + c[1:]):
        calls.append((change(code()),))
    word = ''.join(rng.choice('abcdefghijklmnopqrstuvwxyz') for _ in range(6))
    common = ['-h', '--h', '-help', '--help', 'help', '/?', '-?', '?', '/h', '-v', '-version', '--version', 'version',
              '-q', '--quiet', '-', '--', f'-{word}', f'--{word}', word]
    calls += [(flag,) for flag in common]
    calls += [call for flag in common for call in ((flag, code()), (code(), flag))]
    calls += [(code(), code()), (code(), code(), code())]
    for args in planned:
        calls += [args, args + (code(),), (code(),) + args, args + args, args + ('',), ('',) + args]
        calls += [args + other for other in planned]
        for index, arg in enumerate(args):
            bare = arg.lstrip('-')
            near = [arg.upper(), arg.title(), arg[:-1], arg + 'x', ' ' + arg, arg + ' ', '\t' + arg, arg + '\t',
                    arg + '\n', arg + '\r', '-' + arg, arg[1:], bare, '/' + bare, bare[:1], '-' + bare[:1],
                    '--' + bare[:1], arg + '=', arg + '=true', arg + '=false', arg + '=1', arg + '=' + code()]
            calls += [args[:index] + (item,) + args[index + 1:] for item in near]
    mixed = f'{code()}\nbad\n\n{code()}\r\n{code().lower()}\n{code()}'.encode()
    for call in dict.fromkeys(calls):
        if call not in declared:
            yield call, mixed, False
            if call in planned:
                yield from ((call, item, False) for item in (b'', f'{code()}\n{code()}\n'.encode(), b'\n', b'bad'))
    for call in ((), (valid[0],), ('bad',)):
        if call not in declared:
            yield call, mixed, True


def shorten(value, limit):
    data = value.encode('ascii', 'backslashreplace')
    if len(data) > limit:
        data = data[:limit // 2 - 10] + b'\n[...]\n' + data[-(limit // 2 - 10):]
    return data.decode('ascii')


def judge(request, work, cache):
    """Return the verdict for one request. work must be an empty private directory."""
    started = time.monotonic()
    if request.seed is None:
        request.seed = secrets.randbits(48)  # Small enough for JSON readers that use floating point.
    verdict = {'schema': 1, 'stage': request.stage, 'bead': request.bead, 'parent': request.parent,
               'commit': request.commit, 'seed': request.seed}
    if request.test_commit is not None:
        verdict['test_commit'] = request.test_commit
    judging = None
    try:
        for name in ('parent', 'commit', *(('test_commit',) if request.stage == 'green' else ())):
            if not SHA.fullmatch(getattr(request, name) or ''):
                raise Infrastructure('input:arguments', f'{name} must be a full Git commit ID')
        if request.stage == 'red' and request.test_commit is not None:
            raise Infrastructure('input:arguments', 'test_commit applies only to green')
        judging = Judge(request, Path(work).resolve(), Path(cache).resolve(), started + JUDGEMENT_SECONDS)
        judging.judge()
        verdict.update(result='pass', check=f'{request.stage}:pass', reason='every check passed')
    except Refusal as exc:
        verdict.update(result=exc.result, check=exc.check, reason=shorten(exc.reason, 600),
                       detail=shorten(exc.detail, DETAIL_LIMIT))
    except Exception as exc:  # An unexpected error is never the worker's fault.
        verdict.update(result='infrastructure', check='infra:error',
                       reason=shorten(f'{type(exc).__name__}: {exc}', 600))
    if hasattr(judging, 'plan_sha256'):
        verdict['plan_sha256'] = judging.plan_sha256
    verdict['seconds'] = round(time.monotonic() - started, 1)
    return verdict


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise Infrastructure('input:arguments', message)


def interrupted(_signum, _frame):
    for sig in STOP_SIGNALS:
        signal.signal(sig, signal.SIG_IGN)  # A second signal must not interrupt cleanup.
    raise Infrastructure('infra:interrupted', 'stopped by a signal')


def main(argv):
    parser = ArgumentParser(description=__doc__, allow_abbrev=False, add_help=False)
    parser.add_argument('--git-dir', type=Path, required=True, help='repository directory that holds objects/')
    parser.add_argument('--plan', type=Path, required=True, help='accepted schema 2 plan')
    parser.add_argument('--bead', required=True)
    parser.add_argument('--stage', choices=('red', 'green'), required=True)
    parser.add_argument('--parent', required=True, help='accepted commit the bead starts from')
    parser.add_argument('--test-commit', help='accepted red commit (green only, required)')
    parser.add_argument('--commit', required=True, help='commit to judge')
    parser.add_argument('--seed', type=int, help='repeat the command arguments of an earlier verdict')
    for sig in STOP_SIGNALS:
        signal.signal(sig, interrupted)
    try:
        request = parser.parse_args(argv)
        # Nothing else from the caller's environment may reach Go or Git.
        keep = {name: os.environ[name] for name in ('PATH', 'TMPDIR') if name in os.environ}
        os.environ.clear()
        os.environ.update(keep, PATH='/usr/local/go/bin:' + keep.get('PATH', os.defpath))
        adopt_orphans()
        with tempfile.TemporaryDirectory(prefix='bead-judge-', ignore_cleanup_errors=True) as scratch:
            work, cache = Path(scratch) / 'work', Path(scratch) / 'go-build'
            work.mkdir()
            # Workers can write to a shared build cache, so start with an empty one.
            os.environ.update(HOME=scratch, GOCACHE=str(cache))
            verdict = judge(request, work, cache)
    except Refusal as exc:
        verdict = {'schema': 1, 'result': exc.result, 'check': exc.check, 'reason': shorten(exc.reason, 600)}
    except Exception as exc:
        verdict = {'schema': 1, 'result': 'infrastructure', 'check': 'infra:error',
                   'reason': shorten(f'{type(exc).__name__}: {exc}', 600)}
    print(json.dumps(verdict, sort_keys=True), flush=True)
    return EXIT[verdict['result']]


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
