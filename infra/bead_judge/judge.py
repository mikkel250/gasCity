#!/usr/bin/env python3
"""Decide whether one red or green commit is acceptable for a bead of a Catalog or stockroom plan.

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
import unicodedata

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from planner import preflight  # noqa: E402
from planner.scope import protected_path_reason  # noqa: E402

EXIT = {'pass': 0, 'quality': 10, 'infrastructure': 3}
SHA = re.compile(r'[0-9a-f]{40}')
# The publisher refuses larger or empty objects, and anything but ASCII text.
OBJECT_LIMIT = 64 * 1024
# The trusted commits one judgement reads may hold this much in all: more than the publisher lets four commits
# hold. So may the objects that only the judged commit has, and so may the files of one trusted commit, where a
# file listed many times is counted each time. That bounds the judge's memory and the size of each of its exports.
STORE_LIMIT = 8 * 1024 * 1024
# Far more files and directories than a Catalog commit has. One tree listed many times is counted each time.
TREE_LIMIT = 1000
UNPUBLISHABLE = re.compile(rb'[^\t\n\r -~]')
# The publisher runs the suite with these limits. Its output limit holds two runs.
SUITE_TIMEOUT = '10s'  # Whole seconds.
SUITE_OUTPUT_LIMIT = 512 * 1024
OUTPUT_LIMIT = 1024 * 1024
CLI_OUTPUT_LIMIT = 64 * 1024
# One judgement may take this long in all. The caller's own limit must be longer.
JUDGEMENT_SECONDS = 110
# The command comparison may take this long, unless the parent's program is as slow.
CLI_SECONDS = 30
CLI_SLOWDOWN = 5
DETAIL_LIMIT = 4096
# The characters on each side of both ends of 0-9, A-Z and a-z, then a dash and a space.
CODE_EDGES = '/09:@AZ[`az{- '
# The command set of a stockroom plan, for every task alike. It comes from stockroom's README.md and its own tests, never
# from an oracle case. A call that an admitted task's reference changes is dropped for all, and no plan can change the
# set. This log uses each kind of event once or twice, at distinct times, and gives no diagnostic.
STOCKROOM_LOG = b'''\
# stock count, March
2026-03-01T08:00:00Z RECV AB-123 40 W1 ref=po-7
2026-03-01T09:30:00Z RECV CD-456 12 W2 ref=po-8 note="two boxes"
2026-03-01T11:00:00Z MOVE AB-123 15 W1>W2
2026-03-02T09:00:00Z HOLD AB-123 5 W2 id=h1 note="check seal, box 3"
2026-03-02T10:00:00Z ADJUST AB-123 -2 W1 note=recount
2026-03-02T12:00:00Z SHIP CD-456 12 W2 ref=so-1
2026-03-03T09:00:00Z RELEASE AB-123 2 W2 id=h1
2026-03-03T10:00:00Z ADJUST AB-123 +1 W2
'''
# None of these may read standard input. It is empty and stays open, so a program that reads it is seen to wait.
STOCKROOM_WITHOUT_LOG = (
    'help',
    # Options that stockroom doesn't have.
    '--help', '-h', '-help', '--version', '--bogus', 'check --help', 'help --help', 'balance --help', 'history --help',
    'report --help', 'balance --bogus', 'report --bogus',
    # Usage errors. Malformed queries are left out, because D4 changes their messages.
    '', 'stock', 'check now', 'help me', 'balance AB-123', 'balance --sku', 'balance --sku ab-1', 'balance --wh',
    'balance --wh w1', 'balance --wh W1 --wh W2', 'history', 'history AB-123 CD-456', 'history widget', 'find',
    'find --count', 'report --format', 'report --format xml', 'report --format=csv', 'report --format csv --format text')
STOCKROOM_WITH_LOG = (
    'check', 'balance', 'balance --sku AB-123', 'balance --wh W2', 'history AB-123', 'history ZZ-999', 'find kind=RECV',
    'find wh=W2 qty>=12', 'find note~seal', 'find --count sku=AB-123', 'report', 'report --format text')
# (arguments, stdin, held), as invocations() yields them.
STOCKROOM_CALLS = (*((tuple(line.split()), b'', True) for line in STOCKROOM_WITHOUT_LOG),
                   *((tuple(line.split()), STOCKROOM_LOG, False) for line in STOCKROOM_WITH_LOG))
# The names that verdicts give the command sets. Change a name when its calls change.
COMMAND_SETS = {preflight.CATALOG: 'catalog-v1', preflight.STOCKROOM: 'stockroom-v1'}
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
PR_SET_CHILD_SUBREAPER = 36
# Set by main() on Linux: processes orphaned below the judge become its children, so run() can stop them.
adopts_orphans = False
# record-status.py kills a test binary that runs this long. go test's own kill comes a minute
# after the test timeout, which would leave no time to run the tests again.
BINARY_SECONDS = 20
TEST_BUILD = ('test', '-c', '-vet=off', '-gcflags=-e', '-mod=readonly', '-buildvcs=false')
BUILD = ('build', '-mod=readonly', '-buildvcs=false')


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

    Every process of a judgement starts here. run_tool says what a tool's end means, Suite what
    a test run's does, and compare_commands what a program's does.

    hold_stdin leaves stdin open after its content, as a terminal or a waiting
    caller does. until is a time.monotonic() value that no command may outlast.
    """
    label = Path(command[0]).name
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
        return collect(child, deadline, late, limit, label)


def run_tool(command, *, check, refusals=(), **options):
    """Run a command that executes no code from a commit, and say what its end means.

    Return (True, stdout) if it exited 0. Return (False, all it wrote) if it refused its input,
    which takes an exit status in refusals and a stated reason. A signal, any other status and a
    failure that says nothing show nothing about the input, so they are infrastructure failures
    under the given check, and never a success.
    """
    status, out, err = run(command, **options)
    if status == 0:
        return True, out
    said, label = text(out + err), Path(command[0]).name
    if status in refusals and said.strip():
        return False, said
    how = f'signal {-status} killed {label}' if status < 0 else f'{label} exited {status}'
    raise Infrastructure(check, how if said.strip() else f'{how} and said nothing', said)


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


def collect(child, deadline, late, limit, label):
    """Return the child's status and output, and leave none of its processes running."""
    ended = False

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
    source: Path = None                          # export that inspect() parsed, in which nothing has run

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
        self.work, self.loaded, self.size, self.until = work, {}, {False: 0, True: 0}, until
        for repo in (self.reader, self.checker):
            self.git(work, 'init', '--bare', '--template=', '--object-format=sha1', '-q', str(repo))
        (self.reader / 'objects/info').mkdir(exist_ok=True)
        (self.reader / 'objects/info/alternates').write_text(f'{source}\n')

    def git(self, cwd, *args, stdin=b'', refusals=()):
        return run_tool(['git', *args], check='input:git', refusals=refusals, cwd=cwd, env=self.env, seconds=30,
                        limit=16 * OUTPUT_LIMIT, stdin=stdin, until=self.until)

    def read(self, kind, oids, refuse, judged):
        """Return {ID: bytes}. An object over the publisher's limit is refused before it is read.

        The trusted commits are read first, so an object first read for the judged commit is its own.
        Those are counted apart. A shared count would charge the author when a large parent left no room,
        or, were that infrastructure, let the author of a bad commit add objects until nobody was charged.
        """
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
                self.size[judged] += int(parts[2])
            if self.size[judged] > STORE_LIMIT:
                refuse('object-size', f'the commits hold more than {STORE_LIMIT} bytes in all')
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
        sound, findings = self.git(self.checker, 'fsck', '--strict', '--no-reflogs', '--no-dangling', oid,
                                   refusals=(1,))
        return None if sound else findings


@dataclass
class Binary:
    """How one test binary ended, as record-status.py saw it."""
    end: str              # 'exit', 'signal', 'hung', or 'unfinished' when there is no end record
    code: int = 0         # exit status or signal number
    seconds: float = 0.0


@dataclass
class Suite:
    outcomes: dict     # (package, test): actions in the order reported
    binaries: list     # a Binary for each test binary that started
    status: int
    build_failed: bool
    output: str
    lines: list = field(default_factory=list)  # output again, as ((package, test) or None, text)

    @property
    def detail(self):
        """The output for a retry, which has little room: without the tests that passed, if another failed.

        After a hang or a crash nothing is left out: go test can credit the trace to a parallel test that passed.
        No check reads this.
        """
        final = self.final()
        if self.abnormal or self.crashed or not any('fail' in actions for actions in final.values()):
            return self.output
        return ''.join(text for key, text in self.lines if final.get(key) != {'pass'}) or self.output

    @property
    def timed_out(self):
        """A binary hung, or the test timeout stopped it, which is a panic no earlier than the timeout."""
        limit = int(SUITE_TIMEOUT.removesuffix('s'))
        return any(binary.end == 'hung' or (binary.end, binary.code) == ('exit', 2) and binary.seconds >= limit
                   for binary in self.binaries)

    @property
    def abnormal(self):
        """Say what happened if the run ended some other way than by a test binary's own exit."""
        if self.timed_out:
            return f'the tests did not finish within {SUITE_TIMEOUT}'
        for binary in self.binaries:
            if binary.end == 'signal':
                return f'signal {binary.code} killed the test binary'
            if binary.end == 'unfinished':
                return 'the test binary left no record of how it ended'
        if self.status not in (0, 1):
            return f'go test exited {self.status}'
        if self.status and not self.binaries and not self.build_failed:
            return 'go test failed before a test binary started'
        return None

    @property
    def crashed(self):
        """Say so if a test binary chose an exit status that a failed assertion never gives: a panic or os.Exit."""
        if any(binary.code not in (0, 1) for binary in self.binaries):
            return 'the test binary crashed; a panic is not a failed assertion'
        return None

    @property
    def clean(self):
        """go test succeeded, and a test binary started and exited 0."""
        return self.status == 0 and bool(self.binaries) and all(
            (binary.end, binary.code) == ('exit', 0) for binary in self.binaries)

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
        self.commands = no_commands()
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
        raw = self.store.read('commit', [oid], refuse, owner == 'commit')[oid]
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
            raw = self.store.read('tree', [tree], refuse, owner == 'commit')[tree] if depth <= 16 else b'too deep'
            while raw:
                # Counted before each entry is kept, because one tree may list them all.
                if walked + len(pending) + len(commit.entries) >= TREE_LIMIT:
                    refuse('tree-size', f'the commit has more than {TREE_LIMIT} files and directories')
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
            if not preflight.PRINTABLE.fullmatch(path):
                refuse('text', f'the path {path!r} is not plain ASCII text')
        blobs = self.store.read('blob', [oid for _, oid in commit.entries.values()], refuse, commit.owner == 'commit')
        commit.files = {path: blobs[oid] for path, (_, oid) in commit.entries.items()}
        # The judged commit differs from a trusted one only in the bead's few files, so it needs no limit of its own.
        if commit.owner != 'commit' and sum(map(len, commit.files.values())) > STORE_LIMIT:
            refuse('tree-size', f'the files hold more than {STORE_LIMIT} bytes in all')
        for path, content in sorted(commit.files.items()):
            if UNPUBLISHABLE.search(content) and not self.is_base_text(commit, path):
                refuse('text', f'{path!r} is not plain ASCII text')
        findings = self.store.fsck(commit.oid, {self.base_oid, self.request.parent})
        if findings:
            refuse('git-object', 'git fsck --strict refused the commit', findings)

    def is_base_text(self, commit, path):
        """Return whether a file that is not ASCII is text the base already has, in a run that may keep such text.

        Only stockroom's base has any. Go files, Catalog runs and everything a worker writes stay plain ASCII.
        """
        if (self.spec == preflight.CATALOG_SPEC.read_bytes() or path.endswith('.go')
                or self.base.entries.get(path) != commit.entries[path]):
            return False
        try:
            content = commit.files[path].decode('utf-8')
        except UnicodeDecodeError:
            return False
        # Format characters (Cf) can hide or reorder text, so they count as control characters.
        return not any(unicodedata.category(char) in ('Cc', 'Cf') for char in content if char not in '\t\n\r')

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
                    name = path.relative_to(source).as_posix()
                    actual[name] = 'not an expected regular file'
                    if name in expected and path.is_file() and not path.is_symlink():
                        # A test may have left a file of any size. One byte past the expected length shows a difference.
                        with open(path, 'rb') as handle:
                            actual[name] = handle.read(len(expected[name]) + 1)
        return sorted(path for path in expected.keys() | actual.keys() if expected.get(path) != actual.get(path))

    # Go

    def environment(self, home, temp):
        return {'PATH': os.environ['PATH'], 'HOME': str(home), 'TMPDIR': str(temp), 'LC_ALL': 'C',
                'GOCACHE': str(self.cache), 'GOTOOLCHAIN': 'local', 'GOENV': 'off', 'GOWORK': 'off',
                'GOPROXY': 'off', 'GOSUMDB': 'off', 'GOFLAGS': '', 'CGO_ENABLED': '0'}

    def tool(self, *command, check, refusals=(), cwd=None, stdin=b'', modules=True, settings=None):
        """Run a command that does not execute code from a commit. See run_tool for what it returns."""
        # Without modules, a go.mod left above the scratch directory is not read.
        env = {**self.tool_env, **({} if modules else {'GO111MODULE': 'off'}), **(settings or {})}
        return run_tool([str(part) for part in command], check=check, refusals=refusals, cwd=cwd or self.work, env=env,
                        seconds=100, stdin=stdin, until=self.until)

    def helper(self, command, request):
        return json.loads(self.tool(self.gosource, command, check='infra:gosource',
                                    stdin=json.dumps(request).encode())[1])

    def parse_go(self, requests):
        """Parse with preflight's parser."""
        return preflight.parse_go(requests, self.run_for_preflight)

    def run_for_preflight(self, command, stdin='', cwd=None, settings=None):
        """Run a command of preflight's as every other tool is: inside the deadline, and stopped with its group."""
        return self.tool(*command, check='infra:gosource', stdin=stdin.encode(), cwd=cwd, modules=False, settings=settings)[1]

    def compile(self, source, command, packages='./...', program=None):
        """Return the go command's output if the source does not build, or None if it does.

        What the output says never decides whose fault a failure is. It is the
        source's only if the parent then builds with the same command and the
        source fails again. program is where to write a single package's binary.
        """
        def attempt(tree, target=None):
            # The go command exits 1 when the source does not build, and lists the errors. Given a
            # directory to write to, go build would skip every package that no program imports.
            return self.tool(self.go, *command, '-o', target or os.devnull, packages,
                             check='infra:build', refusals=(1,), cwd=tree)

        built, first = attempt(source, program)
        if built:
            return None
        built, output = attempt(self.export(self.parent, 'parent-build'))
        if not built:
            raise Infrastructure('infra:build', f'go {command[0]} fails on the parent too', output)
        built, output = attempt(source)
        if built:
            raise Infrastructure(f'{self.stage}:build-unstable', f'go {command[0]} failed once, then succeeded', first)
        return output

    def compile_tests(self, source):
        # -e lists every error. The suite runs vet. Nothing from the commit runs here.
        return self.compile(source, TEST_BUILD)

    def private_dirs(self):
        root = self.scratch('private')
        home, temp = root / 'home', root / 'tmp'
        home.mkdir()
        temp.mkdir()
        return home, temp

    def suite(self, source, private=None, only=None):
        home, temp = private or self.private_dirs()
        records = self.scratch('status')
        # Go splits this at spaces, outside quotes. A path may hold a space but not a double quote.
        recorder = f'"{sys.executable}" -I "{Path(__file__).with_name("record-status.py")}" "{records}" {BINARY_SECONDS}'
        command = [self.go, 'test', '-json', '-count=1', f'-timeout={SUITE_TIMEOUT}', '-mod=readonly',
                   '-buildvcs=false', f'-exec={recorder}']
        if only:
            command.append(f'-run=^({"|".join(only)})$')
        try:
            status, out, err = run([*command, './...'], cwd=source, env=self.environment(home, temp), seconds=100,
                                   limit=SUITE_OUTPUT_LIMIT, until=self.until)
        except OutputLimit as exc:
            raise Quality(f'{self.stage}:test-output', exc.reason) from None
        outcomes, output, build_failed = {}, [(None, text(err))], False
        try:
            for line in out.splitlines():
                event = json.loads(line)
                action = event['Action']
                build_failed = build_failed or action == 'build-fail'
                key = (event['Package'], event['Test']) if 'Test' in event else None
                output.append((key, event.get('Output', '')))
                if key:
                    outcomes.setdefault(key, []).append(action)
        except (ValueError, KeyError, TypeError):
            raise Infrastructure('infra:test-events', 'go test wrote something other than events', text(out)) from None
        binaries = []
        for record in sorted(records.iterdir()):
            lines = record.read_text().split('\n')
            end = len(lines) == 3 and lines[0] == 'started' and re.fullmatch(
                r'(exit|signal|hung) (\d+) (\d+\.\d+)', lines[1])
            binaries.append(Binary(end[1], int(end[2]), float(end[3])) if end else Binary('unfinished'))
        return Suite(outcomes, binaries, status, build_failed, ''.join(line for _, line in output), output)

    def suite_twice_if_abnormal(self, source, private=None, only=None):
        """Run the suite, and once more if it ended abnormally: by a signal, a hang, a timeout or with no record.

        One such end could be the machine. Two are the commit, if the parent's suite passes afterwards.
        """
        suite = self.suite(source, private, only)
        if suite.abnormal and not self.suite(source, private, only).abnormal:
            raise Infrastructure(f'{self.stage}:suite-unstable',
                                 f'the tests ended abnormally once, then finished: {suite.abnormal}', suite.detail)
        return suite

    def require_parent_suite(self, check, label):
        """Raise an infrastructure failure unless the parent's suite passes now."""
        try:
            suite = self.suite(self.export(self.parent, label))
        except Quality as exc:
            raise Infrastructure(check, f'the parent suite is not green: {exc.reason}') from None
        if problem := self.not_passing(suite, self.expected_tests(self.parent)):
            raise Infrastructure(check, f'the parent suite is not green: {problem[1]}', suite.detail)

    @contextlib.contextmanager
    def charged_after_control(self):
        """Let a charge that rests on a test run stand only if the parent's suite, run afterwards, passes."""
        try:
            yield
        except Quality:
            self.require_parent_suite('infra:control', 'parent-again')
            raise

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
        if not suite.clean:
            return 'suite', 'the tests passed but the test binary did not'
        return None

    # Rules shared by both stages

    def judge(self):
        request = self.request
        self.store = ObjectStore(request.git_dir, self.work, self.until)
        home, temp = self.private_dirs()
        self.tool_env = self.environment(home, temp)
        self.gosource = self.work / 'gosource'
        self.tool(self.go, 'build', '-o', self.gosource, Path(__file__).with_name('gosource.go'),
                  check='infra:gosource', modules=False)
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
        try:
            # The default makes a request that names no spec a Catalog run, which has the stricter rules.
            self.spec = preflight.read_spec(getattr(self.request, 'spec', preflight.CATALOG_SPEC))
        except (OSError, ValueError) as exc:
            raise Infrastructure('input:spec', f'cannot read the spec: {exc}') from None
        self.base_oid = base
        self.base = self.commit(base, 'base')
        self.load_files(self.base)
        try:
            checkout = self.export(self.base, 'base')
            plan, _, _ = preflight.preflight_schema2(
                draft, checkout, self.spec, plan_sha256=self.plan_sha256, input_paths=(self.request.plan,),
                parse=self.parse_go, run_mode=True)
            self.target = preflight.run_target(self.spec, base, checkout)
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            raise Infrastructure('input:plan', f'preflight refused the plan: {exc}') from None
        self.commands['set'] = COMMAND_SETS[self.target]
        self.beads = plan['beads']
        found = [bead for bead in self.beads if bead['id'] == self.request.bead]
        if len(found) != 1:
            raise Infrastructure('input:bead', f'the plan has no bead {self.request.bead!r}')
        self.bead, = found  # preflight.judge_refusal has refused every bead shape the judge cannot judge.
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
        commit.source = self.export(commit, commit.owner)
        try:
            commit.go = self.parse_go({path: {'Path': str(commit.source / path)} for path in paths})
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
        owners = self.planned_owners()
        self.planned = {(self.package(self.test_file), name) for name in planned}
        if taken := sorted(f'{name} ({min(owners[package, name])})'
                           for package, name in (self.test_symbols(commit, self.test_file) - self.planned) & owners.keys()):
            # The file that declares the planned name could not be added beside this one, and its
            # author could not change an accepted test.
            refuse('produces-early', f'the test file declares names the plan gives to other files: {", ".join(taken)}')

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
        self.require_parent_suite('red:parent-suite', 'parent-suite')
        missing = self.bead['red']['missing_symbols']
        owners = self.planned_owners()
        declared = {key for path in self.parent.go for key in self.test_symbols(self.parent, path)}
        if taken := sorted(name for package, name in declared | self.declared_symbols(self.parent) & self.planned
                           if self.bead['id'] in owners.get((package, name), ())):
            # An accepted file took the name, so no commit for this bead can add the declaration or the test.
            raise Infrastructure('input:parent', f'the parent declares the planned names {taken} where this bead cannot')
        stubs, stubbed, present = self.stubs()
        if early := sorted(present & set(missing)):
            # An accepted commit declared it too soon, so no test of it can fail first.
            raise Infrastructure('input:parent', f'the parent already declares the missing symbols {early}')
        errors = self.compile_tests(self.export(self.tests, 'submission'))
        if errors:
            self.check_missing_symbols(errors, missing)
            if not stubbed:
                raise Infrastructure('input:plan', 'the plan declares no symbol that is missing')
        elif unused := sorted(stubbed & set(missing)):
            # A test that builds without them can only look at the source text or at older code.
            raise Quality('red:missing-symbol-unused', f'the test uses none of the planned symbols {unused}')
        else:
            # With no symbol to miss and no command to change, nothing at the parent shows whether
            # the test is weak or an earlier bead already did this work.
            known = missing or self.bead['cli_changes']
            with self.charged_after_control():
                self.fails_twice('submission', None, accepted, 'test-passes-early' if known else 'already-satisfied')
        if stubs:
            source = self.export(self.tests, 'stubs', stubs)
            if output := self.compile_tests(source):
                raise Quality('red:build', 'the test does not compile against the planned declarations', output)
            with self.charged_after_control():
                self.fails_twice('stubs', stubs, accepted, 'test-passes-on-stub')
        if self.bead['cli_changes']:
            with self.charged_after_control():
                self.rejects_wrong_commands(stubs)
        # A red pass rests on failures, and a machine fault can produce those too.
        self.require_parent_suite('infra:control', 'parent-again')

    def check_missing_symbols(self, errors, missing):
        """Refuse a build that fails on anything but the missing symbols, in the test file."""
        place = rf'(?P<line>(?:\S*/)?{re.escape(Path(self.test_file).name)}:\d+):\d+: '
        # go test reports a package without tests on a line of its own, which is not an error.
        lines = [line for line in errors.splitlines() if line and not line.startswith(('# ', 'FAIL'))
                 and not re.fullmatch(r'\?   \t\S+\t\[no test files\]', line)]
        accepted = set()
        for line in lines:
            match = re.fullmatch(place + r'(?:undefined: (?:\w+\.)?(?P<name>\w+)'
                                 r'|.+ undefined \(type \*?(?:\w+\.)?(?P<type>\w+)(?:\[.*\])? has no field or method '
                                 r'(?P<method>\w+)(?:, but .*)?\))', line)
            if match and (match['name'] or f'{match["type"]}.{match["method"]}') in missing:
                accepted.add(match['line'])
        # The compiler reports more on the line of an undefined name, such as "not enough arguments
        # in call to must" with indented detail. For tally.Add it does so at tally, a column before Add,
        # so only the line is compared. The build against the stubs refuses what remains.
        follows = False
        for line in lines:
            if not line.startswith('\t'):
                match = re.match(place, line)
                follows = bool(match) and match['line'] in accepted
            if not follows:
                raise Quality('red:build', f'the build may fail only on the missing symbols {missing}', errors)
        if not accepted:
            raise Quality('red:build', f'the build names none of the missing symbols {missing}', errors)

    @staticmethod
    def planned_declarations(produced):
        """Return {directory prefix: declarations} for items of a bead's produces."""
        by_directory = {}
        for item in produced:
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
        """Return files with zero-value versions of what the plan adds to the parent, the symbols in
        them, and the produced symbols the parent already declares."""
        stubbed, present, checks, known = set(), set(), {}, None
        existing = self.declared_symbols(self.parent)
        # Create the declared files too, so a test cannot pass or fail on their presence alone.
        files = {path: f'package {self.package_sources(self.parent, path.rpartition("/")[0])[1]}\n'.encode()
                 if path.endswith('.go') else b'\n' for path in self.declared - self.parent.entries.keys()}
        for directory, declarations in self.planned_declarations(self.bead['produces']).items():
            symbols = self.parse_go({item: {'Declaration': item} for item in declarations})
            new = [item for item in declarations
                   if not all((self.package(directory + 'x'), name) in existing for name in symbols[item]['symbols'])]
            if not self.package_sources(self.parent, directory)[0] and any(
                    name in self.bead['red']['missing_symbols'] for item in new for name in symbols[item]['symbols']):
                # Preflight requires an earlier bead to create the package. Without it Go reports the
                # import and never the missing name, so no test could pass, and no author is charged.
                raise Infrastructure('input:parent', 'the parent lacks the package of a missing symbol, which an '
                                     f'earlier bead was to create: {directory.rstrip("/")!r}')
            stubbed.update(name for item in new for name in symbols[item]['symbols'])
            present.update(name for item in declarations for name in symbols[item]['symbols']
                           if (self.package(directory + 'x'), name) in existing)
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
            if output := self.compile(self.export(self.parent, 'stub-check', {**files, **checks}), BUILD):
                raise Infrastructure('input:plan', 'the planned declarations do not compile at the parent', output)
        return files, stubbed, present

    def declared_symbols(self, commit):
        """Return {(package, name)} for the commit's non-test declarations."""
        return {(self.package(path), name) for path, parsed in commit.go.items()
                if not path.endswith('_test.go') for name in parsed['symbols']}

    def test_symbols(self, commit, path):
        """Return {(package, name)} for what a test file declares in the package it tests."""
        if not path.endswith('_test.go') or commit.go[path]['package'].endswith('_test'):
            return set()
        return {(self.package(path), name) for name in commit.go[path]['symbols']}

    def planned_owners(self):
        """Return {(package, name): bead ids} for every declaration the plan produces and every test it names.

        A name that Go lets every file declare, such as init, has no owner.
        """
        produced = [(bead['id'], item) for bead in self.beads for item in bead['produces']]
        symbols = self.parse_go({item['declaration']: {'Declaration': item['declaration']} for _, item in produced})
        owners = {}
        tests = [(bead['id'], (self.package(path), name))
                 for bead in self.beads for path in bead['test_files'] for name in bead['red']['tests']]
        for bead, key in tests + [(bead, key) for bead, item in produced for key in self.planned_symbols(item, symbols)]:
            if not preflight.is_repeatable_go_name(key[1]):
                owners.setdefault(key, set()).add(bead)
        return owners

    def planned_symbols(self, item, symbols):
        """Return {(package, name)} for one item of a bead's produces."""
        directory = '' if item['package'] == '.' else f'{item["package"]}/'
        return {(self.package(directory + 'x'), name) for name in symbols[item['declaration']]['symbols']}

    def known_packages(self, commit):
        source = self.export(commit, 'packages')
        _, out = self.tool(self.go, 'list', '-mod=readonly', '-f', '{{.Name}} {{.ImportPath}}', 'std', './...',
                           check='infra:build', cwd=source)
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
            suite = self.suite_twice_if_abnormal(source, private)
            problem = self.not_failing(suite, accepted, passing_rule)
            if attempt == 2 and (problem or suite.final() != final):
                # Named here, because a subtest that passed isn't in the detail.
                now = suite.final()
                changed = sorted({name for package, name in now.keys() | final.keys()
                                  if now.get((package, name)) != final.get((package, name))})
                raise Quality('red:not-repeatable', 'the second run differed: '
                              + (problem[1] if problem else 'other results for ' + ', '.join(changed)), suite.detail)
            if problem:
                raise Quality(f'red:{problem[0]}', problem[1], suite.detail)
            if changed := self.differences(self.tests, source, extra):
                raise Quality('red:modifies-checkout', f'the tests changed files in the checkout: {changed}')
            final = suite.final()

    def not_failing(self, suite, accepted, passing_rule):
        """Return (rule, reason) unless exactly the planned tests fail, by assertion."""
        if suite.build_failed:
            return 'vet', 'go vet refused the package'
        if suite.abnormal:
            return 'test-timeout' if suite.timed_out else 'test-killed', suite.abnormal
        if skipped := suite.tests('skip'):
            return 'test-skipped', f'skipped: {names(skipped)}'
        if suite.crashed:
            return 'panic', suite.crashed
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
        """Require a planned test to run the command and fail, on each of three answers no command should give."""
        nonce = secrets.token_hex(16)
        sources = {path: self.parent.files[path].decode('ascii') for path in self.parent.go
                   if '/' not in path and not path.endswith('_test.go')}
        status = secrets.randbelow(50) + 64
        for rule, answer in (('stdout', (0, nonce + '\n', '')), ('stderr', (0, '', nonce + '\n')),
                             ('status', (status, '', ''))):
            # The modified command creates this file, outside the checkout, when it gives the wrong answer.
            marker = self.scratch(f'ran-{rule}') / 'marker'
            probe = self.helper('probe', {'sources': sources, 'suffix': nonce, 'args': self.bead['cli_changes'],
                                          'marker': str(marker), 'status': answer[0], 'stdout': answer[1],
                                          'stderr': answer[2]})
            modified = {path: source.encode() for path, source in probe.items()}
            replaced = replace(self.tests, files={**self.tests.files, **modified})
            source = self.export(replaced, f'wrong-{rule}', stubs)
            if output := self.compile_tests(source):
                raise Infrastructure('infra:probe', 'the modified parent does not compile', output)
            suite = self.suite_twice_if_abnormal(source, only=sorted(name for _, name in self.planned))
            if suite.build_failed:
                raise Infrastructure('infra:probe', 'go vet refused the modified parent', suite.detail)
            if suite.abnormal:
                # A test that was stopped did not reject the answer, whatever it reported first.
                raise Quality('red:test-timeout' if suite.timed_out else 'red:test-killed', suite.abnormal,
                              suite.detail)
            if suite.crashed:
                # A test that crashes on the answer has not asserted anything about it.
                raise Quality('red:panic', suite.crashed, suite.detail)
            if not marker.exists():
                # Whatever failed, it was not this answer: a search of the source text fails the same way.
                raise Quality('red:command-not-run',
                              f'no planned test ran the command with {self.bead["cli_changes"]}', suite.detail)
            if not suite.tests('fail') & self.planned:
                raise Quality('red:test-accepts-wrong-output',
                              f'no planned test failed when {self.bead["cli_changes"]} gave a wrong {rule}',
                              suite.detail)

    # Green

    def green(self):
        expected = self.expected_tests(self.candidate)
        source = self.export(self.candidate, 'candidate')
        if output := self.compile(source, BUILD) or self.compile_tests(source):
            raise Quality('green:build', 'the commit does not compile', output)
        self.check_produced_early()
        self.check_produced()
        with self.charged_after_control():
            suite = self.suite_twice_if_abnormal(source)
            if suite.abnormal:
                raise Quality('green:test-timeout' if suite.timed_out else 'green:test-killed', suite.abnormal,
                              suite.detail)
            if problem := self.not_passing(suite, expected):
                raise Quality(f'green:{problem[0]}', problem[1], suite.detail)
            if changed := self.differences(self.candidate, source):
                raise Quality('green:modifies-checkout', f'the tests changed files in the checkout: {changed}')
            self.check_control(expected)
        self.compare_commands()

    def check_produced_early(self):
        """Refuse a declaration that the plan gives to another bead and the parent does not have.

        That bead's test could then never fail first, and its author would be blamed.
        """
        added = self.declared_symbols(self.candidate) - self.declared_symbols(self.parent)
        early = sorted(f'{name} ({min(beads)})' for (package, name), beads in self.planned_owners().items()
                       if (package, name) in added and self.bead['id'] not in beads)
        if early:
            raise Quality('green:produces-early',
                          f'the plan gives these declarations to other beads: {", ".join(early)}')

    def check_produced(self):
        """Refuse a commit in which a declaration the plan says exists by now is missing or has another type or kind.

        Those are the bead's own, and every other bead's that the parent declares. Later tests and
        code are written against the plan, so their authors would be blamed. The contract that gosource
        writes compares the types. What compiles against it can still be declared in another way, or only
        in a file that some builds leave out, and then the renderer of a later bead's pack would stop the
        run, so its rule applies here too. A declaration that is already wrong at the parent is not this
        commit's fault.
        """
        others = [item for bead in self.beads if bead is not self.bead for item in bead['produces']]
        symbols = self.parse_go({item['declaration']: {'Declaration': item['declaration']} for item in others})
        existing = self.declared_symbols(self.parent)
        inherited = [item for item in others if self.planned_symbols(item, symbols) <= existing]

        def undeclared(commit, produced):
            packages = preflight.GoPackages(commit.source, commit.entries, self.run_for_preflight)
            plans = self.parse_go({item['declaration']: {'Declaration': item['declaration']} for item in produced})
            for item in produced:
                planned = plans[item['declaration']]
                try:
                    missing = packages.declares(item['package'], planned)[1]
                except ValueError as exc:  # What could not be inspected shows nothing about the commit.
                    raise Infrastructure('infra:gosource', f'cannot tell what package {item["package"]!r} declares: {exc}') from None
                if missing:
                    return (f'package {item["package"]!r} does not declare {planned["kind"]} {min(missing)!r} in a file that '
                            f'workers build, but the plan says {item["declaration"]!r}')
            return None

        def differs(commit, label, produced):
            known = self.known_packages(commit)
            checks = {f'{directory}judge_contract_{secrets.token_hex(8)}.go': self.planned_file(
                'contract', commit, directory, declarations, known)
                for directory, declarations in self.planned_declarations(produced).items()}
            if output := self.compile(self.export(commit, label, checks), BUILD):
                return output
            for directory, declarations in self.planned_declarations(produced).items():
                package = self.package_sources(commit, directory)[1]
                for name, code in self.helper('ranges', {'package': package, 'declarations': declarations}).items():
                    source = self.export(commit, f'{label}-range', {
                        f'{directory}judge_range_{secrets.token_hex(8)}.go': code.encode()})
                    # Only a build that succeeds is charged, so no fault of the machine can be.
                    built, output = self.tool(self.go, *BUILD, '-o', os.devnull, f'./{directory}', check='infra:build',
                                              refusals=(1,), cwd=source)
                    if built:
                        return f'{name} is planned as a struct, but it is a map, a slice or an array'
                    if 'cannot range over' not in output:
                        raise Infrastructure('infra:build', f'go build did not say whether {name} is a struct', output)
            return undeclared(commit, produced)
        if inherited and (output := differs(self.parent, 'inherited', inherited)):
            raise Infrastructure('input:parent', 'a declaration of an earlier bead has another type or kind at the parent',
                                 output)
        if (planned := inherited + self.bead['produces']) and (output := differs(self.candidate, 'produced', planned)):
            raise Quality('green:produces', 'a planned declaration is missing or has another type or kind', output)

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
        if suite.abnormal:
            raise Infrastructure('green:suite-unstable', f'the suite passed, then ended abnormally: {suite.abnormal}',
                                 suite.detail)
        if (not controls or suite.status != 1 or suite.output.count(nonce) < len(controls)
                or suite.tests('fail') != controls or expected - suite.tests('pass')):
            raise Quality('green:control', 'the suite did not report exactly the added failing test', suite.detail)

    def compare_commands(self):
        """Compare the program with the parent's on calls the bead does not declare as changed."""
        programs = []
        for commit, label in ((self.parent, 'parent-program'), (self.candidate, 'candidate-program')):
            program = self.scratch(label) / 'program'
            if output := self.compile(self.export(commit, f'{label}-source'), (*BUILD, '-trimpath'), '.', str(program)):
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

        fixed = self.target == preflight.STOCKROOM
        for args, stdin, held in STOCKROOM_CALLS if fixed else invocations(
                self.beads, self.bead, random.Random(self.seed)):
            expected, actual = both(args, stdin, held)
            if expected is not None and expected[0] < 0:
                # Two killed programs would otherwise compare as equal.
                raise Infrastructure('green:cli-parent', f'signal {-expected[0]} killed the parent for {list(args)!r}')
            if spent[1] > max(CLI_SECONDS, CLI_SLOWDOWN * spent[0]):
                raise Quality('green:cli-slow', f'the program took {spent[1]:.0f} seconds on calls that took the '
                              f"parent's {spent[0]:.0f}; the limit is {CLI_SECONDS} seconds or {CLI_SLOWDOWN} times")
            if expected is None:
                if held and not fixed:
                    continue  # The parent waits for input here, so there is nothing to compare.
                raise Infrastructure('green:cli-parent', f'the parent did not finish for {list(args)!r}')
            self.commands['compared'] += 1
            if actual == expected:
                continue
            # A parent that changes its answer, or a candidate that matches once, shows nothing about the commit.
            again = both(args, stdin, held)
            if again[0] != expected or again[1] == expected:
                raise Infrastructure('green:cli-unstable', f'results for {list(args)!r} differ between runs')
            waiting = ', with stdin left open' if held else ''
            raise Quality('green:cli-changed', f'undeclared change for arguments {list(args)!r}{waiting}',
                          f'stdin {stdin!r}\n(status, stdout, stderr)\nexpected {expected!r}\nactual   {actual!r}\n')
        self.commands['complete'] = True

    def invoke(self, program, args, stdin, held=False):
        """Return status and both streams, or None if the program did not finish.

        A status below zero is a signal. Only compare_commands can say whose fault that is.
        """
        home, temp = self.private_dirs()
        try:
            return run([str(program), *args], cwd=temp, env=self.environment(home, temp), seconds=5,
                       limit=CLI_OUTPUT_LIMIT, stdin=stdin, hold_stdin=held, until=self.until)
        except (TimedOut, OutputLimit):
            return None


def no_commands():
    """What a verdict says of the command comparison before it starts. set is null until the plan is accepted."""
    return {'set': None, 'compared': 0, 'complete': False}


def names(tests):
    return ', '.join(sorted(name for _, name in tests))


def near_codes(valid):
    """Yield every text one character from a code: each position replaced by each edge
    character, each position removed, and each position doubled."""
    for index, char in enumerate(valid):
        yield from (valid[:index] + edge + valid[index + 1:] for edge in CODE_EDGES)
        yield valid[:index] + valid[index + 1:]
        yield valid[:index] + char + valid[index:]


def invocations(beads, bead, rng):
    """Yield (arguments, stdin, held) calls the bead must leave unchanged.

    Flags come from the plan. The rest are generic: codes, common flags and
    aliases a careless implementation might also accept. Invalid codes follow
    near_codes, plus changes to a whole code, whitespace and other alphabets.
    held leaves stdin open after its content, as a terminal does, so a program
    that newly reads all of stdin first is seen to wait.
    """
    def code():
        letters = ''.join(rng.choice('ABCDEFGHIJKLMNOPQRSTUVWXYZ') for _ in range(2))
        return f'{letters}-{rng.randrange(1000):03}'

    planned = [tuple(args) for other in beads for args in other['cli_changes']]
    declared = {tuple(args) for args in bead['cli_changes']}
    valid = [code() for _ in range(12)] + ['AA-000', 'ZZ-999']
    calls = [(), ('',), *((item,) for item in valid), *((item,) for item in near_codes(code()))]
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
    if request.stage == 'green':
        verdict['commands'] = judging.commands if judging else no_commands()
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
    parser.add_argument('--spec', type=Path, default=preflight.CATALOG_SPEC,
                        help='spec of the plan (default: the installed Catalog spec)')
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
        if not adopt_orphans() and sys.platform == 'linux':
            # The group kill misses a process that left the group, and it would outlive the verdict.
            raise Infrastructure('infra:orphans', 'this process may not adopt the processes that a command leaves')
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
