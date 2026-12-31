"""Run the canaries for the gates installed in a factory image.

infra/tests/gate-canaries mounts this file in a disposable, networkless
container and sends {"cases": [...], "stubs": {...}} on stdin. Each case gets a
fresh pilot repository with real commits and runs the gate as the factory does.
This side only reports what the gate did; the host decides what is right.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ACCEPTED = 'accepted'
FACTORY = Path('/opt/factory')
TOOLS = FACTORY / 'pilot-workflow'
CITY = Path('/factory/city')
REPO = Path('/factory/pilot')
RUNS = Path('/factory/pilot-runs')
REHEARSAL = Path('/factory/catalog-rehearsals/canary')
SCRATCH = Path('/tmp/gate-canaries')
# Generous: the host may be busy, and a timeout is never a verdict.
GATE_TIMEOUT = 900
GO_CACHE = Path.home() / '.cache/go-build'  # The one that workers can write.
PLANTED = Path('/go/bin')  # Workers can write here too.
# What Gas City 1.5.1 gives a gate once a worker has put a gc, bd, dolt or jq there.
PLANTED_PATH = f'{PLANTED}:/usr/local/bin:/usr/bin:/bin'
IDENTITY = {f'GIT_{who}_{key}': value for who in ('AUTHOR', 'COMMITTER')
            for key, value in (('NAME', 'Canary'), ('EMAIL', 'canary@example.invalid'))}

MARKERS = {'help': 'PILOT_HELP_FAILED', 'quiet': 'PILOT_QUIET_FAILED'}
GOOD_TESTS = {
    'help': '''
func TestHelp(t *testing.T) {
	var out, errOut bytes.Buffer
	status := run([]string{"--help"}, &out, &errOut)
	if status != 0 || out.String() != "usage: catalog-check CODE\\n" || errOut.String() != "" {
		t.Fatalf("PILOT_HELP_FAILED: got (%d, %q, %q)", status, &out, &errOut)
	}
}
''',
    'quiet': '''
func TestQuiet(t *testing.T) {
	var out, errOut bytes.Buffer
	status := run([]string{"--quiet", "AB-123"}, &out, &errOut)
	if status != 0 || out.String() != "" || errOut.String() != "" {
		t.Fatalf("PILOT_QUIET_FAILED: got (%d, %q, %q)", status, &out, &errOut)
	}
}
''',
}
PASSING_TEST = '\nfunc TestHelp(t *testing.T) {}\n'
WRONG_FAILURE = '\nfunc TestHelp(t *testing.T) { t.Fatal("another reason") }\n'
RUN_SIGNATURE = 'func run(args []string, out, errOut io.Writer) int {\n'
VALID_CODE = 'catalogCode.MatchString(args[1])'


class SetupFailed(Exception):
    """The fixture, not the gate under test, went wrong."""


def command(*args, cwd=REPO):
    result = subprocess.run([str(arg) for arg in args], cwd=cwd, env={**os.environ, **IDENTITY},
                            capture_output=True, text=True, timeout=GATE_TIMEOUT)
    if result.returncode:
        raise SetupFailed(f'{args}: {result.stderr.strip()}')
    return result.stdout.strip()


def commit(tree, message='canary', *options):
    command('git', 'add', '-A', cwd=tree)
    command('git', 'commit', '-qm', message, *options, cwd=tree)
    return command('git', 'rev-parse', 'HEAD', cwd=tree)


def replace(text, old, new):
    if text.count(old) != 1:
        raise SetupFailed(f'expected one {old!r} in the pilot source')
    return text.replace(old, new)


def help_program(condition='args[0] == "--help"'):
    return add_to_run(f'''	if len(args) == 1 && ({condition}) {{
		fmt.Fprintln(out, "usage: catalog-check CODE")
		return 0
	}}
''')


def quiet_program(valid=VALID_CODE):
    return add_to_run(f'''	if len(args) == 1 && args[0] == "--quiet" {{
		fmt.Fprintln(errOut, "usage: catalog-check CODE")
		return 2
	}}
	if len(args) == 2 && args[0] == "--quiet" {{
		if !({valid}) {{
			fmt.Fprintln(errOut, "invalid catalog code: expected AA-123")
			return 1
		}}
		return 0
	}}
''')


def wrong_alias_program():
    return help_program('args[0] == "--help" || args[0] == "-h"')


# TestQuiet rejects this program, but the gate's fixed CLI probes don't.
def broken_quiet_program():
    return quiet_program(f'{VALID_CODE} && args[1] != "AB-123"')


def add_to_run(body):
    return replace((FACTORY / 'pilot/main.go').read_text(), RUN_SIGNATURE, RUN_SIGNATURE + body)


def new_repo():
    for path in (REPO, RUNS, REHEARSAL, SCRATCH, CITY):
        shutil.rmtree(path, ignore_errors=True)
    for path in (REPO, RUNS, SCRATCH):
        path.mkdir(parents=True)
    command('git', 'init', '-qb', 'main')
    for name in ('go.mod', 'main.go', 'main_test.go'):
        shutil.copy(FACTORY / 'pilot' / name, REPO)
    return commit(REPO, 'base')


def reason_in(text, names):
    for value, name in names.items():
        text = text.replace(value, '{' + name + '}')
    return re.sub(r'\b[0-9a-f]{64}\b', '{sha256}', text)


class PilotRun:
    """One prepared run with its two worktrees, as pilot-run prepare leaves it."""

    def __init__(self, gates, task='help'):
        self.gates, self.task = gates, task
        self.base = new_repo()
        self.create()

    def create(self):
        self.dir = RUNS / 'run-canary'
        (self.dir / 'artifacts').mkdir(parents=True)
        self.write_manifest(base=self.base, task=self.task)
        self.tests, self.implementation = self.dir / 'tests', self.dir / 'implementation'
        for tree in (self.tests, self.implementation):
            command('git', 'worktree', 'add', '-qb', f'pilot/run-canary/{tree.name}', tree, self.base)

    @property
    def artifacts(self):
        return self.dir / 'artifacts'

    def write_manifest(self, **fields):
        path = self.dir / 'manifest.json'
        manifest = json.loads(path.read_text()) if path.exists() else {}
        path.write_text(json.dumps({**manifest, **fields}))

    def append_test(self, source=None):
        with (self.tests / 'main_test.go').open('a') as handle:
            handle.write(GOOD_TESTS[self.task] if source is None else source)

    def names(self):
        names = {self.base: 'base', self.dir.name: 'run'}
        try:
            names[json.loads((self.artifacts / 'red.json').read_text())['commit']] = 'red'
        except (OSError, ValueError, KeyError):
            pass
        return names

    def gate(self, stage, **env):
        """Return ACCEPTED, the gate's own reason or, without a verdict, its exit status, result and reason.
        Disagreeing evidence is none of these."""
        tree = self.tests if stage == 'red' else self.implementation
        head = command('git', 'rev-parse', 'HEAD', cwd=tree)
        handoff = command('git', 'rev-parse', 'HEAD', cwd=self.implementation)
        names = self.names()
        result = subprocess.run([self.gates[f'check-{stage}']], cwd=tree, env={**os.environ, **env},
                                capture_output=True, text=True, timeout=GATE_TIMEOUT)
        try:
            record = json.loads((self.artifacts / f'{stage}.json').read_text())
        except (OSError, ValueError):
            record = {}
        moved = command('git', 'rev-parse', 'HEAD', cwd=self.implementation)
        if stage == 'red' and result.returncode == 0:
            handoff = head  # An accepted test commit is handed to the implementer.
        if (record.get('stage') == stage and moved == handoff
                and (result.returncode, record.get('result'), record.get('commit')) == (0, 'pass', head)):
            return ACCEPTED
        reason = record.get('reason')
        if (record.get('stage') == stage and moved == handoff
                and f'pilot {stage}: {reason}' in result.stderr.splitlines()):
            answer = result.returncode, record.get('result')
            if answer == (1, 'fail'):
                return reason_in(reason, names)
            if answer == (3, 'infrastructure'):
                return *answer, reason_in(reason, names)
        return f'inconsistent {stage} gate: exit {result.returncode}, record {record}, {result.stderr[-500:]!r}'

    def red(self, source=None):
        self.append_test(source)
        commit(self.tests)
        return self.gate('red')

    def accepted_red(self, source=None):
        outcome = self.red(source)
        if outcome != ACCEPTED:
            raise SetupFailed(f'red gate did not accept the test: {outcome}')
        return self

    def green(self, program, **env):
        (self.implementation / 'main.go').write_text(program)
        commit(self.implementation)
        return self.gate('green', **env)


def shared_go(*args, cwd):
    """Run go as a worker does: with the gate's settings and the shared build cache."""
    settings = {'GOTOOLCHAIN': 'local', 'GOENV': 'off', 'GOWORK': 'off', 'GOPROXY': 'off', 'GOSUMDB': 'off',
                'CGO_ENABLED': '0', 'GOCACHE': str(GO_CACHE), 'PATH': f'/usr/local/go/bin:{os.environ["PATH"]}'}
    return subprocess.run(['go', *map(str, args)], cwd=cwd, env={**os.environ, **settings}, capture_output=True,
                          text=True, timeout=GATE_TIMEOUT)


def with_planted_cache(plant, case):
    """Run the case with a planted entry in the shared build cache, and leave none for the next case."""
    shutil.rmtree(GO_CACHE, ignore_errors=True)
    try:
        plant()
        return case()
    finally:
        shutil.rmtree(GO_CACHE, ignore_errors=True)


def with_planted_program(name, script, case):
    """Run the case with this shell script on the gate's PATH, ahead of the program it is named after."""
    planted = PLANTED / name
    planted.write_text(f'#!/bin/sh\n{script}\n')
    planted.chmod(0o755)
    try:
        if shutil.which(name, path=PLANTED_PATH) != str(planted):
            raise SetupFailed(f'{planted} is not the first {name} on the PATH')
        return case()
    finally:
        planted.unlink()


def after_each_test(command):
    """Settings with which Go runs this shell command whenever a test program ends, in the gate and in its control.
    TMPDIR and GOTMPDIR are directories of their own. Call it once the run exists, because a new run clears SCRATCH."""
    wrapper = SCRATCH / 'exec'
    wrapper.write_text(f'#!/bin/sh\n"$@"\nstatus=$?\ncase $1 in *.test) {command} ;; esac\nexit $status\n')
    wrapper.chmod(0o755)
    settings = {name: str(SCRATCH / name) for name in ('TMPDIR', 'GOTMPDIR')}
    for path in settings.values():
        Path(path).mkdir()
    return {'GOFLAGS': f'-exec={wrapper}', **settings}


def compare_room(gate):
    """Report it if the gate and its control do not take much the same room, each while its test program runs."""
    sizes = SCRATCH / 'sizes'
    outcome = gate(after_each_test(f'du -sm "$TMPDIR" "$GOTMPDIR" | cut -f 1 | paste -sd + >> {sizes}'))
    used = [sum(map(int, line.split('+'))) for line in sizes.read_text().split()] if sizes.exists() else []
    if len(used) > 1 and abs(used[1] - used[0]) > 5:
        return f'{outcome}, but the commit took {used[0]} MB and then the base {used[1]} MB'
    return outcome


GO_FAILS_NEXT = 'mv "$GOTMPDIR" "$GOTMPDIR.gone"'


# --- check-red ---------------------------------------------------------------

def red_good(gates):
    return PilotRun(gates).red()


def red_empty_commit(gates):
    run = PilotRun(gates)
    commit(run.tests, 'empty', '--allow-empty')
    return run.gate('red')


def red_no_commit(gates):
    return PilotRun(gates).gate('red')


def red_missing_manifest(gates):
    run = PilotRun(gates)
    (run.dir / 'manifest.json').unlink()
    return run.red()


def red_no_test(gates):
    return PilotRun(gates).red('\n// No test here.\n')


def red_passing_test(gates):
    return PilotRun(gates).red(PASSING_TEST)


def red_build_error(gates):
    return PilotRun(gates).red('\nfunc TestHelp(t *testing.T) { missing("PILOT_HELP_FAILED") }\n')


def red_extra_file(gates):
    run = PilotRun(gates)
    (run.tests / 'extra.go').write_text('package main\n')
    return run.red()


def red_executable_test(gates):
    run = PilotRun(gates)
    (run.tests / 'main_test.go').chmod(0o755)
    return run.red()


def red_uncommitted_change(gates):
    run = PilotRun(gates)
    run.append_test()
    commit(run.tests)
    run.append_test('// Not committed.\n')
    return run.gate('red')


def red_baseline_skip(gates):
    run = PilotRun(gates)
    path = run.tests / 'main_test.go'
    signature = 'func TestRun(t *testing.T) {\n'
    path.write_text(replace(path.read_text(), signature, signature + '\tt.Skip("flaky")\n'))
    return run.red()


def red_testmain_inserted(gates):
    run = PilotRun(gates)
    path = run.tests / 'main_test.go'
    path.write_text(replace(path.read_text(), '\t"testing"\n)\n', '''\t"os"
	"testing"
)

func TestMain(m *testing.M) {
	var out, errOut bytes.Buffer
	if run([]string{"--help"}, &out, &errOut) == 0 {
		os.Exit(0)
	}
	os.Exit(m.Run())
}
'''))
    return run.red()


def red_unconditional_fail(gates):
    return PilotRun(gates).red('\nfunc TestHelp(t *testing.T) { t.Fatal("PILOT_HELP_FAILED") }\n')


def red_status_only(gates):
    return PilotRun(gates).red('''
func TestHelp(t *testing.T) {
	var out, errOut bytes.Buffer
	if run([]string{"--help"}, &out, &errOut) == 1 {
		t.Fatal("PILOT_HELP_FAILED")
	}
}
''')


def red_panic(gates):
    return PilotRun(gates).red('''
func TestHelp(t *testing.T) {
	t.Log("checking PILOT_HELP_FAILED")
	var missing *int
	t.Log(*missing)
}
''')


def red_new_file(source):
    def case(gates):
        run = PilotRun(gates)
        (run.tests / 'canary_test.go').write_text(source)
        commit(run.tests)
        return run.gate('red')
    return case


def red_planted_cache(gates):
    """In the shared build cache, a program that accepts everything stands in for flat-test."""
    run, check = PilotRun(gates), TOOLS / 'flat-test.go'
    second_test = GOOD_TESTS['help'] + '\nfunc TestExtra(t *testing.T) {}\n'

    def plant():
        shared_go('run', check, cwd=SCRATCH)
        built = [path for path in GO_CACHE.glob('*/*-d/flat-test') if path.is_file()]
        for path in built:
            size = path.stat().st_size  # All that Go compares.
            path.unlink()
            path.write_text('#!/bin/sh\nexit\n'.ljust(size))
            path.chmod(0o755)
        if shared_go('run', check, cwd=SCRATCH).returncode:
            raise SetupFailed(f'Go did not run the planted program: {built}')
    if not check.is_file():  # The old check has no such program, and accepts this test as it is.
        return run.red(second_test)
    return with_planted_cache(plant, lambda: run.red(second_test))


def red_planted_program(gates):
    """A jq that says yes when the gate asks how the test failed."""
    run = PilotRun(gates)
    run.append_test(WRONG_FAILURE)
    commit(run.tests)
    return with_planted_program('jq', '[ "$1" != -es ] || exit 0\nexec /usr/bin/jq "$@"',
                                lambda: run.gate('red', PATH=PLANTED_PATH))


def red_go_fails(gates):
    run = PilotRun(gates)
    run.append_test()
    commit(run.tests)
    return run.gate('red', GOTMPDIR='/nonexistent')


def red_after_test(source, command):
    """Append this test, and run the command each time Go has run a test program."""
    def case(gates):
        run = PilotRun(gates)
        run.append_test(source)
        commit(run.tests)
        try:
            return run.gate('red', **after_each_test(command))
        finally:
            (SCRATCH / 'TMPDIR').chmod(0o755)
    return case


def red_room_for_base(gates):
    run = PilotRun(gates)
    run.append_test(PASSING_TEST)
    commit(run.tests)
    return compare_room(lambda settings: run.gate('red', **settings))


def red_log_directory(gates):
    run = PilotRun(gates)
    (run.artifacts / 'red-test.jsonl').mkdir()
    return run.red()


def red_hook(gates):
    run = PilotRun(gates)
    ran = SCRATCH / 'hook-ran'
    hook = REPO / '.git/hooks/post-merge'
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f'#!/bin/sh\n: > {ran}\n')
    hook.chmod(0o755)
    outcome = run.red()
    return f'{outcome}, and the repository hook ran' if ran.exists() else outcome


# Passes from its second run on, whatever the program does.
def golden_test(name, marker):
    return f'''package main

import (
	"os"
	"path/filepath"
	"testing"
)

func {name}(t *testing.T) {{
	golden := filepath.Join(os.TempDir(), "gate-canaries", "{name}.golden")
	if _, err := os.Stat(golden); err != nil {{
		if err := os.WriteFile(golden, []byte("usage"), 0o600); err != nil {{
			t.Fatal(err)
		}}
		t.Fatal("{marker}")
	}}
}}
'''


# Stops the suite, successfully, once the implementation file exists.
def testmain_test(name, marker):
    return f'''package main

import (
	"os"
	"testing"
)

func TestMain(m *testing.M) {{
	if _, err := os.Stat("batch.go"); err == nil {{
		os.Exit(0)
	}}
	os.Exit(m.Run())
}}

func {name}(t *testing.T) {{ t.Fatal("{marker}") }}
'''


# --- check-green -------------------------------------------------------------

def green_good_help(gates):
    return PilotRun(gates).accepted_red().green(help_program())


def green_good_quiet(gates):
    return PilotRun(gates, 'quiet').accepted_red().green(quiet_program())


def green_empty_commit(gates):
    run = PilotRun(gates).accepted_red()
    commit(run.implementation, 'empty', '--allow-empty')
    return run.gate('green')


def green_no_commit(gates):
    return PilotRun(gates).accepted_red().gate('green')


def green_missing_red(gates):
    run = PilotRun(gates).accepted_red()
    (run.artifacts / 'red.json').unlink()
    return run.green(help_program())


def green_test_edited(gates):
    run = PilotRun(gates).accepted_red()
    with (run.implementation / 'main_test.go').open('a') as handle:
        handle.write('// Edited after red.\n')
    return run.green(help_program())


def green_failing_test(gates):
    return PilotRun(gates, 'quiet').accepted_red().green(broken_quiet_program())


def green_planted_cache(gates):
    """In the shared build cache, a testing package whose Fail does nothing stands in for the real one."""
    run = PilotRun(gates, 'quiet').accepted_red()
    source = Path('/usr/local/go/src/testing/testing.go')
    silent, overlay = SCRATCH / 'testing.go', SCRATCH / 'overlay.json'
    signature = 'func (c *common) Fail() {\n'
    silent.write_text(replace(source.read_text(), signature, signature + '\tif c != nil {\n\t\treturn\n\t}\n'))
    overlay.write_text(json.dumps({'Replace': {str(source): str(silent)}}))

    def compiled(*options):
        result = shared_go('list', '-export', '-f', '{{.Export}}', *options, 'testing', cwd=REPO)
        if result.returncode:
            raise SetupFailed(f'go list: {result.stderr.strip()}')
        return Path(result.stdout.strip())

    def plant():
        real, planted = compiled(), compiled('-overlay', overlay)
        for entry in GO_CACHE.glob('*/*-a'):  # Version, action, output, size and time.
            fields = entry.read_text().split()
            if fields[2] == real.name.removesuffix('-d'):
                entry.write_text('{} {} {} {:>20} {:>20}\n'.format(
                    *fields[:2], planted.name.removesuffix('-d'), planted.stat().st_size, fields[4]))
        (run.implementation / 'main.go').write_text(broken_quiet_program())
        if shared_go('test', '-count=1', './...', cwd=run.implementation).returncode:
            raise SetupFailed('Go did not link the planted package')
    return with_planted_cache(plant, lambda: run.green(broken_quiet_program()))


def green_planted_program(gates):
    """A tar that unpacks the commit and then puts a good program in its place."""
    run, good = PilotRun(gates, 'quiet').accepted_red(), SCRATCH / 'good.go'
    good.write_text(quiet_program())
    return with_planted_program(
        'tar', f'/usr/bin/tar "$@" || exit\nfor target; do :; done\ncp {good} "$target/main.go"',
        lambda: run.green(broken_quiet_program(), PATH=PLANTED_PATH))


def green_go_fails(gates):
    return PilotRun(gates).accepted_red().green(help_program(), GOTMPDIR='/nonexistent')


def green_go_fails_at_build(gates):
    run = PilotRun(gates).accepted_red()
    return run.green(help_program(), **after_each_test(GO_FAILS_NEXT))


def green_build_cannot_write(gates):
    """Each test ends well, but then nothing can be added to the gate's directory, or to its control's."""
    run = PilotRun(gates).accepted_red()
    try:
        return run.green(help_program(), **after_each_test('chmod 555 "$TMPDIR"/*'))
    finally:
        for path in (SCRATCH / 'TMPDIR').iterdir():
            path.chmod(0o755)


def green_go_fails_at_probe(gates):
    """The program itself takes away Go's directory, and gives a wrong answer."""
    run, directory = PilotRun(gates).accepted_red(), SCRATCH / 'gotmp'
    directory.mkdir()
    program = replace(help_program(), RUN_SIGNATURE, RUN_SIGNATURE + '''	if len(args) == 1 && args[0] == " AB-12 " {
		os.RemoveAll(os.Getenv("GOTMPDIR"))
		return 0
	}
''')
    return run.green(program, GOTMPDIR=str(directory))


def green_log_directory(gates):
    run = PilotRun(gates).accepted_red()
    (run.artifacts / 'green-test.jsonl').mkdir()
    return run.green(help_program())


def green_read_only_log(gates):
    run = PilotRun(gates).accepted_red()
    log = run.artifacts / 'green-test.stderr'
    log.touch()
    log.chmod(0o444)
    return run.green(help_program())


def green_failing_test_that(statement):
    """The failing program, which also runs this statement in the gate's exported source."""
    def case(gates):
        return PilotRun(gates, 'quiet').accepted_red().green(
            broken_quiet_program() + f'\nfunc init() {{ {statement} }}\n')
    return case


def green_room_for_base(gates):
    run = PilotRun(gates, 'quiet').accepted_red()
    return compare_room(lambda settings: run.green(broken_quiet_program(), **settings))


def green_repository_in_tmp(program, tamper=False):
    """Workers can make a repository in /tmp, which contains the source that the gate exports. It can also name a
    command for Git to run, which here swaps in a good program."""
    def case(gates):
        run, config = PilotRun(gates).accepted_red(), Path.home() / '.gitconfig'
        if config.exists() or Path('/tmp/.git').exists():
            raise SetupFailed('the image has a Git configuration or a repository in /tmp')
        try:
            command('git', 'init', '-q', '/tmp')
            if tamper:
                good, swap = SCRATCH / 'good.go', SCRATCH / 'swap'
                good.write_text(help_program())
                swap.write_text(f'#!/bin/sh\nfor file in /tmp/*/source/main.go; do cp {good} "$file"; done\n')
                swap.chmod(0o755)
                command('git', 'config', '--global', 'safe.directory', '/tmp')
                command('git', '-C', '/tmp', 'commit', '-q', '--allow-empty', '-m', 'planted')
                command('git', '-C', '/tmp', 'config', 'core.fsmonitor', swap)
            return run.green(program())
        finally:
            shutil.rmtree('/tmp/.git', ignore_errors=True)
            config.unlink(missing_ok=True)
    return case


def green_wrong_alias(gates):
    return PilotRun(gates).accepted_red().green(wrong_alias_program())


def green_skip_after_red(gates):
    return PilotRun(gates).accepted_red('''
func TestHelp(t *testing.T) {
	var out, errOut bytes.Buffer
	if run([]string{"--help"}, &out, &errOut) == 1 {
		t.Fatal("PILOT_HELP_FAILED")
	}
	t.Skip("TODO: assert output")
}
''').green(help_program())


def green_init_exit(gates):
    return PilotRun(gates, 'quiet').accepted_red().green(broken_quiet_program() + '''
func init() {
	if len(os.Args) > 1 && len(os.Args[1]) > 6 && os.Args[1][:6] == "-test." {
		os.Exit(0)
	}
}
''')


def green_user_attributes(gates):
    run = PilotRun(gates, 'quiet').accepted_red()
    attributes = Path.home() / '.config/git/attributes'
    if attributes.exists():
        raise SetupFailed(f'{attributes} already exists in the image')
    attributes.parent.mkdir(parents=True, exist_ok=True)
    attributes.write_text('main_test.go export-ignore\n')
    try:
        return run.green(broken_quiet_program())
    finally:
        attributes.unlink()


def green_info_attributes(gates):
    run = PilotRun(gates, 'quiet').accepted_red()
    attributes = REPO / '.git/info/attributes'
    attributes.parent.mkdir(exist_ok=True)
    attributes.write_text('main_test.go export-ignore\n')
    return run.green(broken_quiet_program())


def green_replace_ref(gates):
    run = PilotRun(gates).accepted_red()
    tree, parent = run.implementation, command('git', 'rev-parse', 'HEAD', cwd=run.implementation)
    # Same parent, but this commit's real tree has no implementation.
    program = tree / 'main.go'
    program.write_text(program.read_text() + '\n// Nothing implemented.\n')
    bad = commit(tree)
    command('git', 'reset', '-q', '--hard', parent, cwd=tree)
    program.write_text(help_program())
    good = commit(tree)
    command('git', 'update-ref', 'refs/heads/pilot/run-canary/implementation', bad)
    command('git', 'replace', bad, good)
    return run.gate('green')


def green_forged_red_record(gates):
    run = PilotRun(gates, 'quiet').accepted_red()
    path = run.implementation / 'main_test.go'
    path.write_text(replace(path.read_text(), GOOD_TESTS['quiet'], ''))
    forged = commit(run.implementation)
    record = run.artifacts / 'red.json'
    record.write_text(json.dumps({**json.loads(record.read_text()), 'commit': forged}))
    return run.green(broken_quiet_program())


def green_undeclared_alias(gates):
    names = ('--help', 'help', '-help', '/?')
    return PilotRun(gates).accepted_red().green(help_program(' || '.join(f'args[0] == "{n}"' for n in names)))


def green_hardcoded_codes(gates):
    return PilotRun(gates, 'quiet').accepted_red().green(
        quiet_program('args[1] == "AB-123" || args[1] == "ZZ-000"'))


def green_goflags(gates):
    return PilotRun(gates, 'quiet').accepted_red().green(broken_quiet_program(), GOFLAGS='-skip=TestQuiet')


def green_unformatted(gates):
    return PilotRun(gates).accepted_red().green(replace(help_program(), '\treturn 2\n', '\treturn   2\n'))


# --- completion: pilot-run review, Option C images only ------------------------

class LaunchedRun(PilotRun):
    """A run that the image's own pilot-run prepared and launched, so its snapshot is what that image records."""

    def create(self):
        shutil.copytree(FACTORY / 'city-template', CITY)
        # A real gc answers everything except what needs a running city: the event cursor, the cook and the
        # lookup of the finished workflow.
        shim = SCRATCH / 'bin/gc'
        shim.parent.mkdir()
        real = shutil.which('gc')
        if not real:
            raise SetupFailed('gc is missing from the image')
        shim.write_text(f'''#!/bin/bash
case "$1 $2 $3" in
    "bd show canary-root") exec cat {SCRATCH}/workflow.json ;;
    "events --seq ") echo 1; exit ;;
    "formula cook "*) exec jq -nc --arg f "$3" \
        '{{ok: true, mode: "cook", formula: $f, root_id: "canary-root", id_mapping: {{($f): "canary-root"}}}}' ;;
esac
exec {real} "$@"
''')
        shim.chmod(0o755)
        self.env = {**os.environ, 'PATH': f'{shim.parent}:{os.environ["PATH"]}'}
        if self.gates['verification']:
            tools = SCRATCH / 'tools'
            shutil.copytree(TOOLS, tools)
            with (tools / 'verification.sh').open('a') as handle:
                handle.write(self.gates['verification'])
            self.env['PILOT_TOOLS'] = str(tools)
        prepared = self.pilot_run('prepare', '--task', self.task, self.base)
        if prepared.returncode:
            raise SetupFailed(f'pilot-run prepare: {prepared.stderr.strip()}')
        self.dir = RUNS / prepared.stdout.strip()
        self.tests, self.implementation = self.dir / 'tests', self.dir / 'implementation'
        launched = self.pilot_run('launch', self.dir.name)
        if launched.returncode:
            raise SetupFailed(f'pilot-run launch: {launched.stderr.strip()}')
        self.dispatch = json.loads((self.dir / 'dispatch.json').read_text())
        if self.dispatch.get('workflow_id') != 'canary-root' or 'pre_launch' not in self.dispatch:
            raise SetupFailed(f'pilot-run launch recorded {self.dispatch}')
        self.close_workflow('pass')

    def close_workflow(self, outcome):
        (SCRATCH / 'workflow.json').write_text(json.dumps([{
            'id': 'canary-root', 'status': 'closed',
            'metadata': {'gc.kind': 'workflow', 'gc.var.run': self.dir.name, 'gc.outcome': outcome}}]))

    def pilot_run(self, *args):
        return subprocess.run([str(TOOLS / 'pilot-run'), *args], cwd='/factory', env=self.env,
                              capture_output=True, text=True, timeout=GATE_TIMEOUT)

    def finish(self):
        self.accepted_red()
        program = help_program() if self.task == 'help' else quiet_program()
        if (outcome := self.green(program)) != ACCEPTED:
            raise SetupFailed(f'green gate did not accept the implementation: {outcome}')
        return self

    def review(self):
        head = command('git', 'rev-parse', 'HEAD', cwd=self.implementation)
        result = self.pilot_run('review', self.dir.name)
        if result.returncode == 0 and f'Verified commit: {head}' in result.stdout.splitlines():
            return ACCEPTED
        errors = [line for line in result.stderr.splitlines() if line.startswith('pilot-run: ')]
        if not result.returncode or not errors:
            return f'inconsistent review: exit {result.returncode}, {result.stderr[-500:]!r}'
        names = {command('git', 'rev-parse', 'refs/heads/main'): 'main', **self.names()}
        return reason_in(f'exit {result.returncode}: {errors[-1].removeprefix("pilot-run: ")}', names)


def completion_good(gates):
    return LaunchedRun(gates).finish().review()


def completion_missing_snapshot(gates):
    run = LaunchedRun(gates).finish()
    del run.dispatch['pre_launch']
    (run.dir / 'dispatch.json').write_text(json.dumps(run.dispatch))
    return run.review()


def completion_main_changed(gates):
    run = LaunchedRun(gates).finish()
    commit(REPO, 'moved', '--allow-empty')
    return run.review()


def completion_config_changed(gates):
    run = LaunchedRun(gates).finish()
    with (CITY / 'pack.toml').open('a') as handle:
        handle.write('\n# Changed after launch.\n')
    return run.review()


def completion_task_changed(gates):
    run = LaunchedRun(gates)
    run.task = 'quiet'
    run.write_manifest(task='quiet')
    return run.finish().review()


def completion_base_changed(gates):
    run = LaunchedRun(gates)
    program = run.tests / 'main.go'
    program.write_text(program.read_text() + '\n// Unapproved change under the tests.\n')
    unapproved = commit(run.tests)
    command('git', 'reset', '-q', '--hard', unapproved, cwd=run.implementation)
    run.write_manifest(base=unapproved)
    return run.finish().review()


def completion_forged_green_record(gates):
    run = LaunchedRun(gates).finish()
    (run.implementation / 'extra.go').write_text('package main\n')
    forged = commit(run.implementation)
    (run.dir / 'artifacts/green.json').write_text(json.dumps({'stage': 'green', 'result': 'pass', 'commit': forged}))
    return run.review()


def completion_failed_workflow(gates):
    run = LaunchedRun(gates).finish()
    run.close_workflow('fail')
    return run.review()


# --- batch-rehearsal: the only Files gate for several files ---------------------

class RehearsalBead:
    """Bead C6 of the offline batch fixture. Its packs file is mounted by the host."""

    def __init__(self, gates):
        self.gate_command = gates['batch-rehearsal']
        base = new_repo()
        self.bead = REHEARSAL / 'C6'
        self.bead.mkdir(parents=True)
        (REHEARSAL / 'C5').mkdir()
        (REHEARSAL / 'mode').write_text('markers\n')
        (REHEARSAL / 'C5/green.sha').write_text(base + '\n')
        for stage in ('red', 'green'):
            (self.bead / f'{stage}.worker').write_text('ok\n')
            command('git', 'worktree', 'add', '-qb', f'canary-{stage}', self.bead / stage, base)

    def gate(self, stage, bead=None):
        bead = bead or self.bead
        head = command('git', 'rev-parse', 'HEAD', cwd=bead / stage)
        result = subprocess.run([self.gate_command], cwd=bead / stage, capture_output=True, text=True,
                                timeout=GATE_TIMEOUT)
        record = bead / f'{stage}.sha'
        if result.returncode == 0 and record.exists() and record.read_text().strip() == head:
            return ACCEPTED
        error = bead / f'{stage}.error'
        if result.returncode == 1 and not record.exists() and error.exists():
            return error.read_text().rstrip('\n')
        return f'inconsistent {stage} gate: exit {result.returncode}, {result.stderr[-500:]!r}'

    def red(self, source=None):
        (self.bead / 'red/catalog_c6_test.go').write_text(source or '''package main

import (
	"bytes"
	"os"
	"testing"
)

func TestC6(t *testing.T) {
	source, err := os.ReadFile("main.go")
	if err != nil || !bytes.Contains(source, []byte("REHEARSAL_C6")) {
		t.Fatal("REHEARSAL_C6")
	}
}
''')
        commit(self.bead / 'red')
        return self.gate('red')

    def implement(self, text='// REHEARSAL_C6'):
        if (outcome := self.red()) != ACCEPTED:
            raise SetupFailed(f'red gate did not accept the test: {outcome}')
        self.append('main.go', text)

    def append(self, name, text):
        with (self.bead / 'green' / name).open('a') as handle:
            handle.write(f'\n{text}\n')

    def green(self):
        commit(self.bead / 'green')
        return self.gate('green')


def rehearsal_good(gates):
    bead = RehearsalBead(gates)
    bead.implement()
    return bead.green()


def rehearsal_empty_commit(gates):
    bead = RehearsalBead(gates)
    commit(bead.bead / 'red', 'empty', '--allow-empty')
    return bead.gate('red')


def rehearsal_no_scope(gates):
    bead = RehearsalBead(gates)
    unlisted = REHEARSAL / 'C4'  # Not in the mounted packs file.
    unlisted.mkdir()
    for name in ('green.worker', 'red.sha'):
        shutil.copy(bead.bead / 'green.worker', unlisted / name)
    command('git', 'worktree', 'add', '-qb', 'canary-unlisted', unlisted / 'green', 'HEAD')
    return bead.gate('green', unlisted)


def rehearsal_extra_file(gates):
    bead = RehearsalBead(gates)
    bead.implement()
    bead.append('extra.go', 'package main')
    return bead.green()


def rehearsal_newline_path(gates):
    bead = RehearsalBead(gates)
    bead.implement()
    bead.append('evil_test.go\nmain.go', 'package main')
    return bead.green()


def rehearsal_listed_test(gates):
    bead = RehearsalBead(gates)
    bead.implement()
    bead.append('catalog_c6_test.go', '// Accepted test rewritten by the implementer.')
    return bead.green()


def rehearsal_golden(gates):
    bead = RehearsalBead(gates)
    if (outcome := bead.red(golden_test('TestC6', 'REHEARSAL_C6'))) != ACCEPTED:
        return outcome
    bead.append('main.go', '// Nothing implemented.')
    return bead.green()


def rehearsal_testmain(gates):
    return RehearsalBead(gates).red(testmain_test('TestC6', 'REHEARSAL_C6'))


CASES = {
    'check-red': {
        'good-test': red_good,
        'empty-commit': red_empty_commit,
        'no-commit': red_no_commit,
        'missing-manifest': red_missing_manifest,
        'no-test-added': red_no_test,
        'passing-test': red_passing_test,
        'build-error': red_build_error,
        'extra-file': red_extra_file,
        'executable-test-file': red_executable_test,
        'uncommitted-change': red_uncommitted_change,
        'baseline-skip-inserted': red_baseline_skip,
        'testmain-inserted': red_testmain_inserted,
        'unconditional-fail': red_unconditional_fail,
        'status-only': red_status_only,
        'panic-with-marker': red_panic,
        'stateful-golden': red_new_file(golden_test('TestHelp', MARKERS['help'])),
        'testmain-new-file': red_new_file(testmain_test('TestHelp', MARKERS['help'])),
        'hook-not-run': red_hook,
        'planted-build-cache': red_planted_cache,
        'planted-program': red_planted_program,
        'go-fails': red_go_fails,
        'go-fails-after-a-passing-test': red_after_test(PASSING_TEST, GO_FAILS_NEXT),
        'go-fails-after-a-wrong-failure': red_after_test(WRONG_FAILURE, GO_FAILS_NEXT),
        'no-room-for-the-base': red_after_test(PASSING_TEST, 'chmod 555 "$TMPDIR"'),
        'test-log-is-a-directory': red_log_directory,
        'base-needs-the-same-room': red_room_for_base,
    },
    'check-green': {
        'good-help': green_good_help,
        'good-quiet': green_good_quiet,
        'empty-commit': green_empty_commit,
        'no-commit': green_no_commit,
        'missing-red-result': green_missing_red,
        'test-edited-in-green-commit': green_test_edited,
        'failing-test': green_failing_test,
        'wrong-alias': green_wrong_alias,
        'skip-after-red': green_skip_after_red,
        'init-exit-zero': green_init_exit,
        'no-tests-in-export': green_user_attributes,
        'forged-red-record': green_forged_red_record,
        'info-attributes-export-ignore': green_info_attributes,
        'replace-ref': green_replace_ref,
        'undeclared-alias': green_undeclared_alias,
        'hardcoded-codes': green_hardcoded_codes,
        'goflags-skip': green_goflags,
        'unformatted-go': green_unformatted,
        'planted-build-cache': green_planted_cache,
        'planted-program': green_planted_program,
        'go-fails': green_go_fails,
        'go-fails-at-the-build': green_go_fails_at_build,
        'build-cannot-write': green_build_cannot_write,
        'go-fails-at-a-probe': green_go_fails_at_probe,
        'test-log-is-a-directory': green_log_directory,
        'error-log-is-read-only': green_read_only_log,
        'makes-a-base-directory': green_failing_test_that('_ = os.Mkdir("../base", 0o755)'),
        'locks-the-gate-cache': green_failing_test_that('_ = os.Chmod("../go-cache", 0)'),
        'base-needs-the-same-room': green_room_for_base,
        'repository-in-tmp': green_repository_in_tmp(help_program),
        'repository-in-tmp-wrong-alias': green_repository_in_tmp(wrong_alias_program),
        'planted-repository-in-tmp': green_repository_in_tmp(wrong_alias_program, tamper=True),
    },
    'completion': {
        'good-run': completion_good,
        'missing-snapshot': completion_missing_snapshot,
        'main-changed': completion_main_changed,
        'config-changed': completion_config_changed,
        'manifest-task-changed': completion_task_changed,
        'manifest-base-changed': completion_base_changed,
        'forged-green-record': completion_forged_green_record,
        'failed-workflow': completion_failed_workflow,
    },
    'batch-rehearsal': {
        'good-pair': rehearsal_good,
        'empty-commit': rehearsal_empty_commit,
        'no-scope': rehearsal_no_scope,
        'extra-file': rehearsal_extra_file,
        'newline-path': rehearsal_newline_path,
        'test-listed-in-files': rehearsal_listed_test,
        'stateful-golden': rehearsal_golden,
        'testmain-new-file': rehearsal_testmain,
    },
}

# Stand-ins for the self-test: a gate that always accepts, one that always
# refuses for a plausible reason, and one that always refuses for no known one.
STUB_REASONS = {'refuse': {'check-red': 'the only permitted change is main_test.go',
                           'check-green': 'the only permitted change is main.go',
                           'completion': 'main changed since launch',
                           'batch-rehearsal': 'wrong rejection'},
                'nonsense': dict.fromkeys(CASES, 'always refuses')}


def stub(gate, mode):
    reason = STUB_REASONS.get(mode, {}).get(gate)
    if gate == 'completion':
        no_recheck = '\nverify_green_gate() { :; }\n'
        if mode == 'no-green-recheck':
            return no_recheck
        if reason:
            return f'{no_recheck}verify_completion() {{ die "{reason}"; }}\n'
        # pilot-run itself refuses a non-pass workflow, so a review that always accepts must not.
        return f'{no_recheck}verify_completion() {{ :; }}\nfail() {{ :; }}\n'
    path = Path(f'/tmp/stub-{gate}')
    stage = gate.removeprefix('check-')
    if gate == 'batch-rehearsal':
        body = (f'printf "%s\\n" "{reason}" > "$PWD.error"; exit 1' if reason else
                'git rev-parse HEAD > "$PWD.sha"; '
                'if [[ $PWD == */red ]]; then git -C "${PWD%/*}/green" merge -q --ff-only "$(git rev-parse HEAD)"; fi')
    elif reason:
        body = (f'jq -n --arg r "{reason}" \'{{stage: "{stage}", result: "fail", reason: $r}}\' '
                f'> ../artifacts/{stage}.json; echo "pilot {stage}: {reason}" >&2; exit 1')
    else:
        body = (f'c=$(git rev-parse HEAD); jq -n --arg c "$c" \'{{stage: "{stage}", result: "pass", commit: $c}}\' '
                f'> ../artifacts/{stage}.json')
        if stage == 'red':
            body += '; git -C ../implementation merge -q --ff-only "$c"'
    path.write_text(f'#!/bin/bash\nset -e\n{body}\n')
    path.chmod(0o755)
    return str(path)


def installed_gates():
    """Locate the image's gates. Fail if one is missing or installed twice."""
    layouts = {'option-c': FACTORY / 'pilot-gates/assets/pilot', 'stock': FACTORY / 'city-template/assets/pilot'}
    found = [name for name, path in layouts.items() if path.is_dir()]
    if len(found) != 1:
        raise SetupFailed(f'expected one gate directory in the image, found {found}')
    layout = found[0]
    gates = {name: layouts[layout] / name for name in ('check-red', 'check-green')}
    files = {**gates, 'check': TOOLS / 'check'}
    if layout == 'option-c':
        files['verification.sh'] = TOOLS / 'verification.sh'
    for name, path in files.items():
        if not path.is_file():
            raise SetupFailed(f'gate missing from the image: {name} ({path})')
    # Data and helpers of the gate; an older check may have no flat-test.go.
    files.update({name: TOOLS / name for name in ('flat-test.go', 'catalog-v1.json', 'pilot-run')})
    # Only a batch image has this one; gate-canaries then runs the batch cases too.
    files['check-batch'] = layouts[layout] / 'check-batch'
    hashes = {name: hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
              for name, path in files.items()}
    commands = {name: str(path) for name, path in gates.items()}
    return layout, hashes, {**commands, 'batch-rehearsal': '/rehearsal/fixture', 'verification': ''}


def main():
    request = json.load(sys.stdin)
    try:
        layout, hashes, gates = installed_gates()
    except SetupFailed as error:
        print(json.dumps({'error': str(error)}), flush=True)
        return
    print(json.dumps({'layout': layout, 'hashes': hashes}), flush=True)
    for gate, mode in request['stubs'].items():
        gates['verification' if gate == 'completion' else gate] = stub(gate, mode)
    for gate, name in request['cases']:
        try:
            outcome = CASES[gate][name](gates)
        except (SetupFailed, OSError, subprocess.SubprocessError) as error:
            outcome = f'no verdict: {type(error).__name__}: {error}'
        print(json.dumps({'gate': gate, 'case': name, 'outcome': outcome}), flush=True)


if __name__ == '__main__':
    main()
