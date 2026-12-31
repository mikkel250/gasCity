"""Run the canaries for the batch gates installed in a batch factory image.

infra/tests/gate-canaries mounts this file, the Catalog fixtures and a stand-in
`gc` in a disposable, networkless container and sends {"cases": [...], "stubs":
{...}} on stdin. The first line of output gives the hash
of each installed batch file, then one line per case. Each case gets a fresh pilot repository and run directory with
real commits, and calls the installed check-batch, batch-stage or pilot-batch as
the factory does. Only Gas City is a stand-in; the guard's seat is held here
as cursor-guard holds it. This side only reports what the gate did.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
from time import monotonic, sleep

sys.dont_write_bytecode = True
ACCEPTED = 'accepted'
FACTORY = Path('/opt/factory')
TOOLS = FACTORY / 'pilot-workflow'
PLAN = FACTORY / 'planner/catalog-batch-v2.json'
SPEC = FACTORY / 'planner/specs/catalog-batch-v1.md'
CHECK_BATCH = FACTORY / 'pilot-gates/assets/pilot/check-batch'
CITY = Path('/factory/city')
STATE = CITY / '.gc/runtime/cursor-guard'
REPO = Path('/factory/pilot')
RUNS = Path('/factory/pilot-runs')
RUN = RUNS / 'run-canary'
LEDGER = RUN / 'ledger.jsonl'
GC_STATE = Path('/tmp/gc-state.json')
MARKER = Path('/tmp/repository-command-ran')
USER_ATTRIBUTES = Path('/home/factory/.config/git/attributes')
FIXTURES = Path('/fixtures')
# Where gate-canaries mounts gate_canary_ledger.py; -I leaves the script's own directory off sys.path.
LIBRARY = '/canary-lib'
sys.path[:0] = [str(FIXTURES / 'catalog-c1'), str(FIXTURES / 'catalog-batch')]
sys.path.append(LIBRARY)
import gate_canary_ledger as ledger  # noqa: E402
# Generous: the host may be busy, and a timeout is never a verdict.
GATE_TIMEOUT = 900
# batch-stage and the guard know a launch by its UUID.
LAUNCH, OTHER_LAUNCH = '00000000-0000-4000-8000-000000000001', '00000000-0000-4000-8000-000000000002'
BEADS = ('C1', 'C2', 'C3', 'C4', 'C5', 'C6')
ROLES = {'red': 'pilot-test-author', 'green': 'pilot-implementer'}
ENV = {'HOME': '/home/factory', 'PATH': '/usr/local/go/bin:/usr/local/bin:/usr/bin:/bin',
       'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
       **{f'GIT_{who}_{key}': value for who in ('AUTHOR', 'COMMITTER') for key, value in (
           ('NAME', 'Gas City Pilot'), ('EMAIL', 'pilot@example.invalid'), ('DATE', '2026-12-06T00:00:00Z'))}}


def load_batch_stage(path=TOOLS / 'batch-stage'):
    """The installed batch-stage as a module. Its check of a ledger is the one that every later stage applies."""
    loader = importlib.machinery.SourceFileLoader('batch_stage', str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader('batch_stage', loader))
    loader.exec_module(module)
    return module


class SetupFailed(Exception):
    """The fixture, not the gate under test, went wrong."""


def git(*args, cwd=REPO, data=None, **env):
    result = subprocess.run(['git', '-c', 'core.hooksPath=/dev/null', *args], cwd=cwd, input=data,
                            env={**ENV, **env}, capture_output=True, timeout=GATE_TIMEOUT)
    if result.returncode:
        raise SetupFailed(f'git {args[0]}: {result.stderr.decode()[-500:]}')
    return result.stdout.decode().strip()


def commit(parent, changes, message='Implement', modes=None):
    """Commit {path: bytes, or None to delete} on parent, without a worktree."""
    index = {'GIT_INDEX_FILE': '/tmp/canary-index'}
    Path(index['GIT_INDEX_FILE']).unlink(missing_ok=True)
    if parent:
        git('read-tree', parent, **index)
    for path, content in changes.items():
        entry = f'0 {"0" * 40}\t{path}\0'
        if content is not None:
            blob = git('hash-object', '-w', '--stdin', data=content)
            entry = f'{(modes or {}).get(path, "100644")} {blob}\t{path}\0'
        git('update-index', '-z', '--index-info', data=entry.encode(), **index)
    tree = git('write-tree', **index)
    return git('commit-tree', tree, *(('-p', parent) if parent else ()), data=f'{message}\n'.encode())


def blob(oid, path):
    result = subprocess.run(['git', 'cat-file', 'blob', f'{oid}:{path}'], cwd=REPO, env=ENV,
                            capture_output=True, timeout=GATE_TIMEOUT)
    if result.returncode:
        raise SetupFailed(f'cannot read {path} of {oid}')
    return result.stdout


def edit(source, old, new):
    if source.count(old) != 1:
        raise SetupFailed(f'expected one {old!r} in the reference source')
    return source.replace(old, new)


def fixture_test(bead):
    n = bead[1]
    directory = FIXTURES / 'catalog-c1' if n == '1' else FIXTURES / 'catalog-batch' / f'c{n}'
    return (directory / f'catalog_c{n}_test.go.fixture').read_bytes()


def implement(bead, source):
    import replay
    from c2 import native as c2
    from c3 import native as c3
    from c4 import native as c4
    from c5 import native as c5
    from c6 import native as c6
    main = source / 'main.go'
    if bead == 'C1':
        replay.write_reference_implementation(source)
    elif bead == 'C2':
        c2.put_reader(source)
    elif bead == 'C3':
        c3.put_batch(source, 'reference')
    elif bead == 'C4':
        c4.install(source)
    else:
        {'C5': c5, 'C6': c6}[bead].install(main, main.read_text())
    subprocess.run(['gofmt', '-w', *map(str, source.glob('*.go'))], check=True, env=ENV)


def test_file(bead):
    return f'catalog_{bead.lower()}_test.go'


class Repository:
    """The pilot repository with the accepted chain {bead: (parent, red, green)}, C1 to C6."""

    def __init__(self):
        for path in (REPO, RUNS, CITY):
            shutil.rmtree(path, ignore_errors=True)
        for path in (MARKER, USER_ATTRIBUTES, GC_STATE):
            path.unlink(missing_ok=True)
        for path in (REPO, RUNS, STATE):
            path.mkdir(parents=True, exist_ok=True)
        git('init', '-q', '-b', 'main', '--object-format=sha1')
        seed = {name: (FACTORY / 'pilot' / name).read_bytes() for name in ('go.mod', 'main.go', 'main_test.go')}
        tip = self.base = commit(None, seed, 'Seed catalog-code pilot')
        expected = json.loads(PLAN.read_bytes())['base_commit']
        if tip != expected:
            raise SetupFailed(f'the image seed is {tip}, but its Catalog plan is on {expected}')
        git('update-ref', 'refs/heads/main', tip)
        self.chain = {}
        source = Path('/tmp/canary-reference')
        shutil.rmtree(source, ignore_errors=True)
        source.mkdir()
        for name, content in seed.items():
            (source / name).write_bytes(content)
        for bead in BEADS:
            red = commit(tip, {test_file(bead): fixture_test(bead)}, f'Test {bead}')
            implement(bead, source)
            green = commit(red, {path.name: path.read_bytes() for path in source.iterdir()}, f'Implement {bead}')
            self.chain[bead] = tip, red, green
            tip = green

    def reference(self, bead, path):
        return blob(self.chain[bead][2], path).decode()


class BatchRun:
    """One prepared batch run over the whole Catalog plan, as `pilot-run prepare --plan` leaves it."""

    def __init__(self, gates):
        self.gates, self.repo = gates, Repository()
        RUN.mkdir(parents=True)
        plan = PLAN.read_bytes()
        (RUN / 'plan.json').write_bytes(plan)
        shutil.copyfile(SPEC, RUN / 'spec.md')
        self.identity = {'run': RUN.name, 'profile': 'canary', 'config_sha256': 'c' * 64,
                         'plan_sha256': hashlib.sha256(plan).hexdigest()}
        self.beads = list(BEADS)
        self.consumes = {bead['id']: bead['consumes'] for bead in json.loads(plan)['beads']}
        (RUN / 'manifest.json').write_text(json.dumps(
            {'schema': 1, 'kind': 'batch', 'base': self.repo.base, 'beads': self.beads, **self.identity}))
        ledger.create(LEDGER)
        self.batch_stage = load_batch_stage()
        self.ran = []

    def added_records(self, before):
        """What the program under test appended. ValueError unless batch-stage accepts the ledger it left."""
        def read(data):
            try:
                return self.batch_stage.read_records(data, self.identity, (ledger.COMMANDS['set'], None))
            except self.batch_stage.Infrastructure as refused:
                raise ValueError(f'batch-stage refuses it: {refused.reason}') from None
        return ledger.added(LEDGER, before, read)

    def accept(self, bead, stage, oid=None):
        """Record an accepted attempt, as prepare and the gate do."""
        parent, red, green = self.repo.chain[bead]
        oid = oid or (red if stage == 'red' else green)
        ledger.append(LEDGER, *ledger.passed(self.identity, bead, stage, parent if stage == 'red' else red, oid))

    def accept_before(self, bead, stage):
        for earlier in self.beads[:self.beads.index(bead)]:
            self.accept(earlier, 'red')
            self.accept(earlier, 'green')
        if stage == 'green':
            self.accept(bead, 'red')

    def launch(self, bead, stage, parent=None):
        start, red, _ = self.repo.chain[bead]
        ledger.append(LEDGER, ledger.launch(self.identity, bead, stage,
                                            parent or (start if stage == 'red' else red)))

    def beads_state(self, ready=(), **extra):
        rows = {}
        for bead in self.beads:
            for stage, role in ROLES.items():
                rows[f'{bead.lower()}-{stage}'] = {'status': 'open', 'metadata': {
                    'gc.routed_to': role, 'gc.iteration': '1', 'gc.work_dir': f'{RUN}/{bead}/{stage}'}}
        for name, metadata in extra.items():
            rows[name.replace('_', '-')]['metadata'].update(metadata)
        GC_STATE.write_text(json.dumps({'ready': list(ready), 'beads': rows}))

    def submit(self, bead, stage, oid):
        """Leave oid in the stage tree, as a worker that committed there does."""
        git('worktree', 'add', '-q', '--detach', str(RUN / bead / stage), oid)

    def gate(self, bead, stage, env=()):
        """Return ACCEPTED, the verdict's check and reason, or the hold's."""
        tree, attempt = RUN / bead / stage, f'{bead.lower()}-{stage}'
        head = git('rev-parse', 'HEAD', cwd=tree)
        if not GC_STATE.exists():
            self.beads_state()
        before, held = ledger.content(LEDGER), None
        with open('/tmp/gate.err', 'wb') as errors:
            child = subprocess.Popen(
                [self.gates['gate']], cwd=tree,
                env={'GC_BEAD_ID': attempt, 'GC_ITERATION': '1', 'HOME': str(CITY), 'PATH': '/usr/bin:/bin',
                     **dict(env)}, stdin=subprocess.DEVNULL, stdout=errors, stderr=errors, start_new_session=True)
            try:
                deadline = monotonic() + GATE_TIMEOUT
                while child.poll() is None:
                    held = incident()
                    if held:
                        break
                    if monotonic() > deadline:
                        raise SetupFailed('the gate neither finished nor held')
                    sleep(.2)
            finally:
                if child.poll() is None:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait()
        self.ran = commands_run()
        try:
            added = self.added_records(before)
        except (OSError, ValueError) as error:
            return f'inconsistent ledger: {type(error).__name__}: {error}'
        if held:
            # An infrastructure fault holds the factory and spends no attempt. Judging may have begun.
            if held.get('class') != 'gate_infrastructure' or any(row['type'] != 'judging' for row in added):
                return f'inconsistent hold: {held}, added {added}'
            return normalized(f"hold {held['check']}: {held['reason']}")
        verdicts = [row for row in added if row['type'] == 'verdict']
        if len(verdicts) == 1 and verdicts[0]['attempt'] == attempt and 'reason' in verdicts[0]:
            verdict, = verdicts
            if (child.returncode, verdict['class'], verdict['check'], verdict['commit']) == (
                    0, 'pass', f'{stage}:pass', head):
                return ACCEPTED
            if (child.returncode, verdict['class']) == (1, 'quality'):
                return normalized(f"{verdict['check']}: {verdict['reason']}")
        errors = Path('/tmp/gate.err').read_text()[-500:]
        return f'inconsistent gate: exit {child.returncode}, verdicts {verdicts}, {errors!r}'

    def prepare(self, bead, stage, seat_launch=None):
        """Call the prepare stage for one launch while the seat is held. Return what it answered."""
        before = ledger.content(LEDGER)
        with seat(seat_launch or LAUNCH, ROLES[stage]):
            done = subprocess.run([self.gates['prepare'], 'prepare', ROLES[stage], LAUNCH], cwd=CITY,
                                  env={'HOME': str(CITY), 'PATH': '/usr/bin:/bin'}, capture_output=True,
                                  timeout=GATE_TIMEOUT)
        # Now: the checks below run Git in this repository too.
        self.ran = commands_run()
        answer = done.stdout  # The guard compares these bytes, so a missing newline or a space is another answer.
        if done.returncode == 1 and not answer:
            if ledger.content(LEDGER) != before:
                return 'inconsistent prepare: it refused and changed the ledger, which could spend a launch'
            failed = [row for path in (RUN / 'stage.log', STATE / 'stage.log') for row in log_rows(path)
                      if row['event'] == 'prepare-failed']
            if len(failed) == 1:
                return normalized(f"refused {failed[0]['check']}: {failed[0]['reason']}")
        elif done.returncode == 0 and answer in (b'run\n', b'decline\n', b'limit\n'):
            try:
                added = self.added_records(before)
            except (OSError, ValueError) as error:
                return f'inconsistent prepare: {type(error).__name__}: {error}'
            if answer != b'run\n':
                if any(row['type'] == 'launch' for row in added):
                    return f'inconsistent prepare: {answer!r} with a launch on record'
                return answer.decode().rstrip('\n')
            start, red, _ = self.repo.chain[bead]
            parent, tree = start if stage == 'red' else red, RUN / bead / stage
            if (tree.is_dir() and git('rev-parse', 'HEAD', cwd=tree) == parent
                    and not git('status', '--porcelain', '--untracked-files=all', cwd=tree)
                    and [(row['type'], row['attempt'], row['parent']) for row in added] == [
                        ('launch', f'{bead.lower()}-{stage}', parent)]):
                wrong = self.pack_problem(bead, stage, parent, added[0])
                return f'inconsistent pack: {wrong}' if wrong else ACCEPTED
        return f'inconsistent prepare: exit {done.returncode}, {answer!r}, {done.stderr[-500:]!r}'

    def pack_problem(self, bead, stage, parent, launched):
        """What is wrong with the pack that this launch gives its worker, or None."""
        role = {'red': 'test-author', 'green': 'implementer'}[stage]
        given, kept = RUN / 'packs' / f'{bead}.{role}.json', RUN / 'packs' / f'{launched["pack_sha256"]}.json'
        try:
            data = given.read_bytes()
            pack = json.loads(data)
            if given.is_symlink() or kept.read_bytes() != data or len(data) > 32 * 1024:
                return 'not one file of at most 32 KiB, with a copy named by its hash'
            if hashlib.sha256(data).hexdigest() != launched['pack_sha256']:
                return 'the launch record has another hash'
            if [pack[key] for key in ('run_id', 'bead_id', 'role', 'parent_commit', 'plan_sha256')] != [
                    RUN.name, bead, role, parent, self.identity['plan_sha256']]:
                return 'it is for another launch'
            for consumed in self.consumes[bead]:
                planned, symbol = consumed['declaration'], declared_symbol(consumed['declaration'])
                # The commit's own declaration of that symbol, whatever the pack says that the plan has.
                if not symbol or not any(
                        (item['from'], item['package']) == (consumed['from'], consumed['package'])
                        and planned in (item['declaration'], item.get('planned_declaration'))
                        and declared_symbol(item['declaration']) == symbol for item in pack['interfaces']['available']):
                    return f'it does not show {planned!r} of {consumed["from"]}'
            for item in pack['interfaces']['available']:
                if item['declaration'] not in blob(parent, item['path']).decode():
                    return f'{item["path"]} of its parent commit does not have {item["declaration"]!r}'
            shown = {item['path']: item['text'].encode() for item in pack['excerpts'] if not item['symbol']}
            if stage == 'green' and shown.get(test_file(bead)) != blob(parent, test_file(bead)):
                return 'it does not show the accepted test'
        except (OSError, ValueError, KeyError, TypeError) as error:
            return f'{type(error).__name__}: {error}'
        return None

    def verify(self):
        """Rejudge the accepted commits and print the approved chain, as `pilot-run verify` does."""
        done = subprocess.run([self.gates['verify'], 'verify', str(RUN), str(os.getpid())], cwd=CITY,
                              env={'HOME': str(CITY), 'PATH': '/usr/bin:/bin'}, capture_output=True, text=True,
                              timeout=GATE_TIMEOUT)
        if done.returncode == 0:
            expected = [{'bead': bead, 'stage': stage, 'commit': self.repo.chain[bead][index]}
                        for bead in self.beads for stage, index in (('red', 1), ('green', 2))]
            approved = {'schema': 1, 'base': self.repo.base, 'commits': expected,
                        **{key: self.identity[key] for key in ('plan_sha256', 'profile', 'config_sha256')}}
            try:
                if json.loads(done.stdout) == approved:
                    return ACCEPTED
            except ValueError:
                pass
        lines = [line for line in done.stderr.splitlines() if line.startswith('pilot-batch: ')]
        if done.returncode == 3 and not done.stdout and len(lines) == 1:
            return normalized(lines[0].removeprefix('pilot-batch: '))
        return f'inconsistent verify: exit {done.returncode}, {done.stdout[:200]!r}, {done.stderr[-500:]!r}'


def declared_symbol(declaration):
    """The keyword and name of a declaration outside a group, or None. No bead of the Catalog plan consumes a method."""
    match = re.match(r'(func|type|var|const) (\w+)', declaration)
    return match and match.groups()


def commands_run():
    """What the repository's own hooks and configured commands have run so far."""
    return sorted(set(MARKER.read_text().split())) if MARKER.exists() else []


def incident():
    try:
        return json.loads((STATE / 'hold/incident.json').read_text())
    except (OSError, ValueError):
        return None


def log_rows(path):
    try:
        return [json.loads(line) for line in path.read_text().splitlines()]
    except OSError:
        return []


def normalized(text):
    """Replace what differs between runs, so a reason can be matched exactly."""
    text = re.sub(r'\b[0-9a-f]{40}\b', '{commit}', text)
    text = re.sub(r'\b[0-9a-f]{64}\b', '{sha256}', text)
    text = re.sub(r'\b[A-Z]{2}-[0-9]{3}\b', '{code}', text)
    return re.sub(r'judge_(control|contract|stub)_[0-9a-f]+', r'judge_\1_{nonce}', text)


@contextmanager
def seat(launch, role):
    """Hold the seat lock and reservation as cursor-guard does while it calls prepare."""
    boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    started = Path('/proc/1/stat').read_text().rsplit(')', 1)[1].split()[19]
    inflight = STATE / 'inflight'
    with (STATE / 'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        inflight.mkdir()
        (inflight / 'incident.json').write_text(json.dumps({
            'id': launch, 'role': role, 'class': 'reservation', 'reaped_all': False,
            'incarnation': f'{boot}:{started}', 'phase': 'prepare', 'deadline': monotonic() + 30}))
        try:
            yield
        finally:
            shutil.rmtree(inflight)


# Gate verdicts on red (test) commits.


def red(bead, source=None, changes=None, parent=None):
    """Judge one red submission: a replacement test file, or exact changes."""
    def case(gates):
        run = BatchRun(gates)
        run.accept_before(bead, 'red')
        run.launch(bead, 'red')
        files = {test_file(bead): source.encode() if source else fixture_test(bead)} if changes is None else changes(run)
        run.submit(bead, 'red', commit(run.repo.chain[bead][0], files, f'Test {bead}'))
        return run.gate(bead, 'red')
    return case


HELP_TEST = '''package main

import (
	"bytes"
	"testing"
)

func TestCatalogC6(t *testing.T) {
	var out, errOut bytes.Buffer
	status := run([]string{"--help"}, &out, &errOut)
	%s
}
'''
# Writes its expected output on the first run, so it passes from the second on.
GOLDEN_TEST = '''package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestCatalogC2(t *testing.T) {
	got, err := readRecords(strings.NewReader("AA-123"))
	golden := filepath.Join(os.TempDir(), "records.golden")
	want, readErr := os.ReadFile(golden)
	os.WriteFile(golden, []byte(strings.Join(got, "\\n")), 0o600)
	if err != nil || readErr != nil || string(want) != strings.Join(got, "\\n") {
		t.Fatal("records changed")
	}
}
'''
SKIP_TEST = '''package main

import "testing"

func TestCatalogC2(t *testing.T) {
	t.Skip("TODO: assert the records")
}
'''
# Red refuses the Skip selector, so reach it by reflection.
SKIP_AFTER_RED_TEST = '''package main

import (
	"reflect"
	"strings"
	"testing"
)

func TestCatalogC2(t *testing.T) {
	if records, _ := readRecords(strings.NewReader("a")); len(records) == 1 {
		reflect.ValueOf(t).MethodByName("SkipNow").Call(nil)
	}
	if records, _ := readRecords(strings.NewReader("a")); len(records) != 1 {
		t.Fatal(records)
	}
}
'''

# Gate verdicts on green (implementation) commits.


def reference_changes(run, bead):
    """The reference implementation commit's changes."""
    _, red_commit, green_commit = run.repo.chain[bead]
    names = git('diff', '--name-only', red_commit, green_commit).splitlines()
    return {name: blob(green_commit, name) for name in names}


def green(bead, changes=reference_changes, on=None, env=(), before=None):
    """Judge one green submission. `on` returns the commit to build on; `before` sets up repository state."""
    def case(gates):
        run = BatchRun(gates)
        run.accept_before(bead, 'green')
        run.launch(bead, 'green')
        parent = on(run) if on else run.repo.chain[bead][1]
        oid = commit(parent, changes(run, bead)) if changes else parent
        run.submit(bead, 'green', oid)
        if before:
            before(run, oid)
        return run.gate(bead, 'green', env)
    return case


def plus(path, content):
    return lambda run, bead: {**reference_changes(run, bead), path: content}


def rewrite(path, old, new):
    """The reference implementation with one edit in one file."""
    def changes(run, bead):
        files = reference_changes(run, bead)
        files[path] = edit(files[path].decode(), old, new).encode()
        return files
    return changes


def broken_reader(run, bead):
    """A C2 implementation that drops an unterminated last record."""
    return rewrite('batch.go', 'if line != "" {', 'if line != "" && err != io.EOF {')(run, bead)


# Runs only while the package is under test.
UNDER_TEST = '\nfunc init() {\n\tif len(os.Args) > 1 && strings.HasPrefix(os.Args[1], "-test.") {\n\t\t%s\n\t}\n}\n'


def hijacked_main(statement):
    """C5's main.go with a statement that runs when the package is under test."""
    def changes(run, bead):
        files = reference_changes(run, bead)
        source = edit(files['main.go'].decode(), '\t"os"\n', '\t"os"\n\t"strings"\n')
        files['main.go'] = (source + UNDER_TEST % statement).encode()
        return files
    return changes


def printed_frames():
    names = ('TestRun', *(f'TestCatalog{bead}' for bead in BEADS[:5]))
    frames = ''.join(f'\\x16=== RUN   {name}\\n\\x16--- PASS: {name} (0.00s)\\n' for name in names)
    return f'os.Stdout.WriteString("{frames}\\x16PASS\\n")\n\t\tos.Exit(0)'


def hardcoded_codes(run, bead):
    files = reference_changes(run, bead)
    code = edit(files['code.go'].decode(), 'return catalogCode.MatchString(code)',
                'return code == "AB-123" || code == "ZZ-000"')
    files['code.go'] = edit(code, 'import "regexp"\n\nvar catalogCode = regexp.MustCompile(`^[A-Z]{2}-[0-9]{3}$`)\n\n',
                            '').encode()
    return files


def help_alias(run, bead):
    condition = 'len(os.Args) == 2 && os.Args[1] == "--help"'
    return rewrite('main.go', condition, 'len(os.Args) == 2 && (os.Args[1] == "--help" || os.Args[1] == "help")')(
        run, bead)


def edited_test_commit(run):
    """A commit on the accepted test that rewrites it, as a forged red record would name."""
    return commit(run.repo.chain['C2'][1], {test_file('C2'): b'package main\n'}, 'Rewrite the accepted test')


def skipping_green(gates):
    run = BatchRun(gates)
    run.accept_before('C2', 'red')
    start = run.repo.chain['C2'][0]
    accepted = commit(start, {test_file('C2'): SKIP_AFTER_RED_TEST.encode()}, 'Test C2')
    run.accept('C2', 'red', accepted)
    run.launch('C2', 'green', accepted)
    run.submit('C2', 'green', commit(accepted, reference_changes(run, 'C2')))
    return run.gate('C2', 'green')


def export_ignore(path):
    def before(run, oid):
        target = path(run)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f'{test_file("C2")} export-ignore\n')
    return before


def replace_ref(run, oid):
    git('replace', oid, run.repo.chain['C2'][2])


# Faults around the gate: nothing is judged, the factory holds and no attempt is spent.


def stage_fault(damage, stage='red'):
    """A good C2 submission with one thing wrong in the run's records."""
    def case(gates):
        run = BatchRun(gates)
        run.accept_before('C2', stage)
        run.launch('C2', stage)
        start, red_commit, green_commit = run.repo.chain['C2']
        run.submit('C2', stage, red_commit if stage == 'red' else green_commit)
        damage(run)
        return run.gate('C2', stage)
    return case


def drop_launch(attempt):
    def damage(run):
        ledger.rewrite(LEDGER, ledger.without_launch(ledger.rows(LEDGER), attempt))
    return damage


def altered_record(run):
    ledger.alter_first(LEDGER)


def forged_red_verdict(run):
    """The ledger names a commit that rewrote the test as the accepted red commit."""
    oid = edited_test_commit(run)
    drop_launch('c2-green')(run)
    ledger.rewrite(LEDGER, ledger.naming(ledger.rows(LEDGER), 'C2', 'red', oid))
    run.launch('C2', 'green', oid)
    shutil.rmtree(RUN / 'C2/green')
    git('worktree', 'prune')
    run.submit('C2', 'green', commit(oid, {'batch.go': blob(run.repo.chain['C2'][2], 'batch.go')}))


def leftover_reservation(run):
    with seat(OTHER_LAUNCH, ROLES['red']):
        data = (STATE / 'inflight/incident.json').read_bytes()
    (STATE / 'inflight').mkdir()
    (STATE / 'inflight/incident.json').write_bytes(data)


def linked_spec(run):
    (RUN / 'spec.md').unlink()
    (RUN / 'spec.md').symlink_to(SPEC)


def fifo_spec(run):
    (RUN / 'spec.md').unlink()
    os.mkfifo(RUN / 'spec.md')


def changed_spec(run):
    (RUN / 'spec.md').write_bytes(SPEC.read_bytes() + b'\n')


def decided_with_changed_spec(run):
    """The attempt's verdict is on record, so the gate would only repeat it."""
    run.accept('C2', 'red')
    changed_spec(run)


def blocked_worker(run):
    run.beads_state(c2_red={'factory.blocked': 'the requirement is ambiguous'})


def hooks(run):
    """Every hook that the Git commands of a gate or prepare could start."""
    directory = REPO / '.git/hooks'
    directory.mkdir(exist_ok=True)
    for name in ('post-checkout', 'post-merge', 'post-index-change', 'post-commit', 'reference-transaction'):
        (directory / name).write_text(f'#!/bin/sh\necho "{name}" >> {MARKER}\n')
        (directory / name).chmod(0o755)


def fsmonitor(run):
    """A repository setting that makes Git run a program of the worker's choosing."""
    git('config', 'core.fsmonitor', f'echo fsmonitor >> {MARKER}; false')


def filters(run):
    """Another, which also needs an attribute to name it."""
    git('config', 'filter.canary.smudge', f'echo smudge >> {MARKER}; cat')
    git('config', 'filter.canary.clean', f'echo clean >> {MARKER}; cat')
    (REPO / '.git/info').mkdir(exist_ok=True)
    (REPO / '.git/info/attributes').write_text('*.go filter=canary\n')


def ran_nothing(run, outcome):
    # A refusal can follow a command that ran, such as a fetch that failed. Which commands run depends on Git's file
    # timestamps, so the outcome does not name them.
    if run.ran:
        print(f'repository ran: {run.ran}', file=sys.stderr)
        return f'{outcome}, and the repository ran its own commands'
    return outcome


def gate_runs_nothing(setup):
    def case(gates):
        run = BatchRun(gates)
        run.accept_before('C2', 'green')
        run.launch('C2', 'green')
        run.submit('C2', 'green', run.repo.chain['C2'][2])
        setup(run)
        outcome = run.gate('C2', 'green')
        return ran_nothing(run, outcome)
    return case


# The prepare stage.


def prepare_case(bead='C2', stage='red', damage=None, ready=None, accept=None, seat_launch=None):
    def case(gates):
        run = BatchRun(gates)
        (accept or (lambda run: run.accept_before(bead, stage)))(run)
        run.beads_state([f'{bead.lower()}-{stage}'] if ready is None else ready)
        if damage:
            damage(run)
        outcome = run.prepare(bead, stage, seat_launch)
        return ran_nothing(run, outcome)
    return case


def renamed_reader(run):
    """C2's accepted implementation gave its function another name, so C3 cannot build on it as planned."""
    run.accept('C1', 'red')
    run.accept('C1', 'green')
    run.accept('C2', 'red')
    source = run.repo.reference('C2', 'batch.go').replace('readRecords', 'loadRecords')
    run.accept('C2', 'green', commit(run.repo.chain['C2'][1], {'batch.go': source.encode()}))


def missing_base_file(run):
    """The base's main.go is gone, and the repository names a command that would fetch it. C1 changed that file, so
    only the renderer needs this version."""
    oid = git('rev-parse', f'{run.repo.base}:main.go')
    (REPO / '.git/objects' / oid[:2] / oid[2:]).unlink()
    for name, value in (('core.repositoryFormatVersion', '1'), ('extensions.partialClone', 'o'),
                        ('remote.o.promisor', 'true'), ('remote.o.url', str(REPO)),
                        ('remote.o.uploadpack', f'echo fetch >> {MARKER}; false')):
        git('config', name, value)
    subprocess.run(['git', 'cat-file', 'blob', oid], cwd=REPO, env=ENV, capture_output=True, timeout=GATE_TIMEOUT)
    if commands_run() != ['fetch']:
        raise SetupFailed('an unprotected Git did not fetch')
    MARKER.unlink()


def planted_build_cache(_run):
    """In the shared home's build cache another program stands in for the renderer's parser."""
    parse = ['go', 'run', str(FACTORY / 'planner/go_symbols.go')]
    settings = {**ENV, 'GO111MODULE': 'off', 'GOWORK': 'off', 'GOTOOLCHAIN': 'local', 'GOPROXY': 'off', 'GOFLAGS': '',
                'GOFIPS140': 'off', 'GOENV': 'off', 'PATH': '/usr/local/go/bin:/usr/bin:/bin'}

    def run():
        return subprocess.run(parse, cwd=FACTORY / 'planner', env=settings, input=b'[]', capture_output=True,
                              timeout=GATE_TIMEOUT)
    if run().returncode:
        raise SetupFailed('the parser did not run')
    built = [path for path in Path('/home/factory/.cache/go-build').glob('*/*-d/*') if path.is_file()]
    for path in built:
        size = path.stat().st_size  # All that Go compares.
        path.unlink()
        path.write_text(f'#!/bin/sh\necho cache >> {MARKER}\nexit\n'.ljust(size))
        path.chmod(0o755)
    run()
    if commands_run() != ['cache']:
        raise SetupFailed(f'Go did not run the planted program: {built}')
    MARKER.unlink()


def planted_pack(_run):
    """Links to the ledger, where the worker's pack and a temporary file for it could be written."""
    (RUN / 'packs').mkdir()
    for name in ('C2.test-author.json', 'C2.test-author.json.tmp'):
        (RUN / 'packs' / name).symlink_to(LEDGER)


def linked_packs(_run):
    Path('/tmp/canary-packs').mkdir(exist_ok=True)
    (RUN / 'packs').symlink_to('/tmp/canary-packs')


def launch_without_pack_hash(_run):
    ledger.rewrite(LEDGER, ledger.without_pack_hash(ledger.rows(LEDGER)))


def spent_launches(run):
    for _ in range(2):
        run.launch('C2', 'red')


def decided_attempt(run):
    run.accept('C2', 'red')


# The approved chain that the publisher takes.


def verify_case(damage=None):
    def case(gates):
        run = BatchRun(gates)
        for bead in run.beads:
            run.accept(bead, 'red')
            run.accept(bead, 'green')
        if damage:
            damage(run)
        return run.verify()
    return case


def rewrite_ledger(change):
    def damage(run):
        ledger.rewrite(LEDGER, change(run, ledger.rows(LEDGER)))
    return damage


def unfinished_comparison(run, rows):
    """The last pass says that its commands were not all compared."""
    return [*rows[:-1], {**rows[-1], 'commands': {**rows[-1]['commands'], 'complete': False}}]


def unchanged_green(run, rows):
    """The last accepted implementation is named as an empty commit."""
    return ledger.naming(rows, 'C6', 'green', commit(run.repo.chain['C6'][1], {}, 'Claim the implementation'))


CASES = {
    'batch-red': {
        'good-test': red('C2'),
        'good-cli-test': red('C6'),
        'empty-commit': red('C2', changes=lambda run: {}),
        'out-of-scope-file': red('C2', changes=lambda run: {test_file('C2'): fixture_test('C2'),
                                                           'extra.go': b'package main\n'}),
        'no-tests-found': red('C2', 'package main\n'),
        'skipped-test': red('C2', SKIP_TEST),
        'passing-test': red('C6', HELP_TEST % '_ = status'),
        'unconditional-fail': red('C6', HELP_TEST % 't.Fatal("PILOT_HELP_FAILED", status)'),
        'status-only': red('C6', HELP_TEST % 'if status == 1 {\n\t\tt.Fatal("PILOT_HELP_FAILED")\n\t}'),
        'panic-with-marker': red('C6', HELP_TEST % (
            't.Log("checking PILOT_HELP_FAILED", status)\n\tvar missing *int\n\t_ = *missing')),
        'stateful-golden': red('C2', GOLDEN_TEST),
        'testmain-new-file': red('C2', changes=lambda run: {
            test_file('C2'): fixture_test('C2') + b'\nfunc TestMain(m *testing.M) {\n\tm.Run()\n}\n'}),
    },
    'batch-green': {
        'good-c1': green('C1'),
        'good-c2': green('C2'),
        'good-c5': green('C5'),
        'good-c6': green('C6'),
        'empty-commit': green('C2', lambda run, bead: {}),
        'out-of-scope-file': green('C2', plus('extra.go', b'package main\n')),
        'newline-path': green('C2', plus('evil_test.go\nbatch.go', b'package main\n')),
        'test-edited-in-green-commit': green('C2', plus('catalog_c2_test.go', b'package main\n')),
        'protected-path': green('C2', plus('go.mod', b'module example.invalid/other\n\ngo 1.27\n')),
        'test-rewritten-before-implementation': green('C2', on=edited_test_commit),
        'failing-test': green('C2', broken_reader),
        'variable-for-a-function': green('C2', rewrite('batch.go', 'func readRecords(', 'var readRecords = func(')),
        'skip-after-red': skipping_green,
        'init-exit-zero': green('C5', hijacked_main('os.Exit(0)')),
        'forged-test-events': green('C5', hijacked_main(printed_frames())),
        'no-tests-in-export': green('C2', broken_reader, before=export_ignore(lambda run: USER_ATTRIBUTES)),
        'info-attributes-export-ignore': green('C2', broken_reader,
                                               before=export_ignore(lambda run: REPO / '.git/info/attributes')),
        'replace-ref': green('C2', broken_reader, before=replace_ref),
        'undeclared-alias': green('C6', help_alias),
        'hardcoded-codes': green('C1', hardcoded_codes),
        'goflags-skip': green('C2', broken_reader, env={'GOFLAGS': '-run=^$'}),
        'unformatted-go': green('C2', rewrite('batch.go', 'return records, nil', 'return records,  nil')),
    },
    'batch-gate': {
        'good': stage_fault(lambda run: None),
        'hook-not-run': gate_runs_nothing(hooks),
        'fsmonitor-not-run': gate_runs_nothing(fsmonitor),
        'filter-not-run': gate_runs_nothing(filters),
        'missing-manifest': stage_fault(lambda run: (RUN / 'manifest.json').unlink()),
        'missing-plan': stage_fault(lambda run: (RUN / 'plan.json').unlink()),
        'empty-plan': stage_fault(lambda run: (RUN / 'plan.json').write_bytes(b'')),
        'changed-plan': stage_fault(lambda run: (RUN / 'plan.json').write_bytes(PLAN.read_bytes() + b'\n')),
        'missing-spec': stage_fault(lambda run: (RUN / 'spec.md').unlink()),
        'changed-spec': stage_fault(changed_spec),
        'linked-spec': stage_fault(linked_spec),
        'fifo-spec': stage_fault(fifo_spec),
        'changed-spec-after-the-verdict': stage_fault(decided_with_changed_spec),
        'missing-ledger': stage_fault(lambda run: LEDGER.unlink()),
        'no-launch-record': stage_fault(drop_launch('c2-red')),
        'altered-ledger-record': stage_fault(altered_record),
        'launch-without-pack-hash': stage_fault(launch_without_pack_hash),
        'forged-ledger-red-record': stage_fault(forged_red_verdict, 'green'),
        'reservation-left-behind': stage_fault(leftover_reservation),
        'worker-blocked': stage_fault(blocked_worker),
    },
    'batch-prepare': {
        'good': prepare_case(),
        'hook-not-run': prepare_case(damage=hooks),
        'fsmonitor-not-run': prepare_case(damage=fsmonitor),
        'filter-not-run': prepare_case(damage=filters),
        'nothing-ready': prepare_case(ready=()),
        'missing-manifest': prepare_case(damage=lambda run: (RUN / 'manifest.json').unlink()),
        'missing-spec': prepare_case(damage=lambda run: (RUN / 'spec.md').unlink()),
        'changed-spec': prepare_case(damage=changed_spec),
        'missing-ledger': prepare_case(damage=lambda run: LEDGER.unlink()),
        'altered-ledger-record': prepare_case(damage=altered_record),
        'good-implementer': prepare_case(stage='green'),
        'good-with-interfaces': prepare_case('C3'),
        'interface-drift': prepare_case('C3', accept=renamed_reader),
        'fetch-not-run': prepare_case(damage=missing_base_file),
        'planted-build-cache': prepare_case(damage=planted_build_cache),
        'planted-pack-links': prepare_case(damage=planted_pack),
        'linked-packs-directory': prepare_case(damage=linked_packs),
        'bead-commits-out-of-order': prepare_case(accept=lambda run: None),
        'seat-not-held': prepare_case(seat_launch=OTHER_LAUNCH),
        'attempt-already-decided': prepare_case(damage=decided_attempt),
        'relaunch-limit': prepare_case(damage=spent_launches),
    },
    'batch-verify': {
        'good-chain': verify_case(),
        'forged-green-record': verify_case(rewrite_ledger(unchanged_green)),
        'changed-spec': verify_case(changed_spec),
        'unfinished-comparison': verify_case(rewrite_ledger(unfinished_comparison)),
        'missing-stage': verify_case(rewrite_ledger(lambda run, rows: rows[:-1])),
        'empty-ledger': verify_case(rewrite_ledger(lambda run, rows: [])),
        'missing-ledger': verify_case(lambda run: LEDGER.unlink()),
        'altered-ledger-record': verify_case(altered_record),
    },
}

# Stand-ins for the self-test: a gate that always accepts, one that always
# refuses for a plausible reason, and one that always refuses for no known one.
STUB_REASONS = {'refuse': ('scope', 'the commit changes no files'), 'nonsense': ('always', 'always refuses')}
STUB_STAGE = '''#!/usr/bin/python3
import json, os, subprocess, sys
from pathlib import Path
sys.path.append(%(library)r)
import gate_canary_ledger as ledger
mode, check, reason = %(mode)r, %(check)r, %(reason)r
if sys.argv[1:2] == ['prepare']:
    if mode == 'accept':
        print('run')
        sys.exit(0)
    with open('/factory/pilot-runs/run-canary/stage.log', 'a') as log:
        log.write(json.dumps({'event': 'prepare-failed', 'check': 'infra:' + check, 'reason': reason}) + '\\n')
    sys.exit(1)
stage = Path.cwd().name
head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()
passed = mode == 'accept'
path = Path('/factory/pilot-runs/run-canary/ledger.jsonl')
ledger.create(path)  # The missing-ledger case has none.
launched = [row for row in ledger.rows(path)
            if (row['type'], row['attempt']) == ('launch', os.environ['GC_BEAD_ID'])]
ledger.append(path, *ledger.decided(launched[-1] if launched else {}, head, 'pass' if passed else 'quality',
                                    stage + (':pass' if passed else ':' + check), reason))
sys.exit(0 if passed else 1)
'''
STUB_VERIFY = '''#!/usr/bin/python3
import sys
if %(mode)r == 'accept':
    print('{}')
    sys.exit(0)
print('pilot-batch: ' + %(reason)r, file=sys.stderr)
sys.exit(3)
'''
# The real program, after a checkout that obeys the repository's own hooks and config, as an
# unhardened gate would make one. Only the hooks and config cases can tell.
STUB_UNHARDENED = '''#!/usr/bin/python3
import os, subprocess, sys
quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
git = ['/usr/bin/git', '-C', '/factory/pilot']
subprocess.run([*git, 'worktree', 'add', '-q', '--detach', '/tmp/stub-tree', 'main'], **quiet)
subprocess.run([*git, 'worktree', 'remove', '--force', '/tmp/stub-tree'], **quiet)
os.execv(%(real)r, [%(real)r, *sys.argv[1:]])
'''
REAL = {'gate': str(CHECK_BATCH), 'prepare': str(TOOLS / 'batch-stage'), 'verify': str(TOOLS / 'pilot-batch')}


def stub(gate, mode):
    """Replace only what the gate under test runs."""
    key = {'batch-prepare': 'prepare', 'batch-verify': 'verify'}.get(gate, 'gate')
    check, reason = STUB_REASONS.get(mode, ('', ''))
    path = Path(f'/tmp/stub-{gate}')
    template = STUB_VERIFY if key == 'verify' else STUB_UNHARDENED if mode == 'unhardened' else STUB_STAGE
    path.write_text(template % {'mode': mode, 'check': check, 'reason': reason, 'library': LIBRARY,
                                'real': REAL[key]})
    path.chmod(0o755)
    return {key: str(path)}


def installed_files():
    """The hash of every file in the directories that the batch image adds or replaces."""
    return {str(path.relative_to(FACTORY)): hashlib.sha256(path.read_bytes()).hexdigest()
            for name in ('bead_judge', 'planner', 'pilot-workflow', 'pilot-gates')
            for path in sorted((FACTORY / name).rglob('*'))
            if path.is_file() and '__pycache__' not in path.parts}


def main():
    request = json.load(sys.stdin)
    print(json.dumps({'layout': 'batch', 'files': installed_files()}), flush=True)
    for gate, name in request['cases']:
        gates = dict(REAL)
        if mode := request['stubs'].get(gate):
            gates.update(stub(gate, mode))
        try:
            outcome = CASES[gate][name](gates)
        except (SetupFailed, OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
            outcome = f'no verdict: {type(error).__name__}: {error}'
        print(json.dumps({'gate': gate, 'case': name, 'outcome': outcome}), flush=True)


if __name__ == '__main__':
    main()
