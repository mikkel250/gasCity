"""Bead judge canaries on real Git commits. Set BEAD_JUDGE_DOCKER=1 to also run it in the pinned Go image.

The reference changes come from the offline Catalog rehearsal. They belong to
these tests only: infra/bead_judge must not contain or read them. The stockroom changes are the reference
solutions in benchmark/dev, with tests written from the criteria of each plan.
"""
import argparse
import contextlib
import hashlib
import importlib.util
import inspect
import itertools
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / 'infra/tests/catalog-c1'), str(ROOT / 'infra/tests/catalog-batch'),
                str(ROOT / 'infra/tests/stockroom')]
from benchmark import admit  # noqa: E402
from infra.bead_judge import judge as bead_judge  # noqa: E402
from infra.oracle.catalog import IMAGE  # noqa: E402
from infra.planner import commit_packs, preflight  # noqa: E402
from infra.publisher import catalog as publisher  # noqa: E402
import replay  # noqa: E402
from reference_beads import (COMMIT_ROLLS_BACK, COMMIT_SAYS_NOTHING, package_clause, reference_beads,  # noqa: E402
                             reference_files, tree_files)

JUDGE = ROOT / 'infra/bead_judge/judge.py'
PLAN = ROOT / 'infra/planner/catalog-batch-v2.json'
BATCH = ROOT / 'infra/tests/catalog-batch'
SEED = '2aff2b21b6a5fb9d9b192013db169ab83738b9b6'
BEADS = ('C1', 'C2', 'C3', 'C4', 'C5', 'C6')
DEV = ROOT / 'benchmark/dev'
CATALOG_SPEC = ROOT / 'infra/planner/specs/catalog-batch-v1.md'


def native(name):
    spec = importlib.util.spec_from_file_location(f'rehearsal_{name}', BATCH / name / 'native.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fixture_test(bead):
    n = bead[1]
    directory = ROOT / 'infra/tests/catalog-c1' if n == '1' else BATCH / f'c{n}'
    return (directory / f'catalog_c{n}_test.go.fixture').read_bytes()


def implement(bead, source):
    main = source / 'main.go'
    if bead == 'C1':
        replay.write_reference_implementation(source)
    elif bead == 'C2':
        native('c2').put_reader(source)
    elif bead == 'C3':
        native('c3').put_batch(source, 'reference')
    elif bead == 'C4':
        native('c4').install(source)
    else:
        native(bead.lower()).install(main, main.read_text())
    subprocess.run(['gofmt', '-w', *source.glob('*.go')], check=True)


class Repository:
    """Builds commits directly, so a test can create trees that git add would refuse."""

    def __init__(self, path):
        self.path = path
        self.git('init', '-q', '--bare', '--object-format=sha1', '.')

    def git(self, *args, data=None, **env):
        return subprocess.run(['git', *args], cwd=self.path, input=data, env={**replay.ENV, **env},
                              check=True, capture_output=True).stdout.decode().strip()

    def commit(self, parents, changes, message='Change files', modes=None):
        """Commit changes ({path: bytes, or None to delete}) on the first parent."""
        with tempfile.TemporaryDirectory() as temp:
            index = {'GIT_INDEX_FILE': f'{temp}/index'}
            if parents:
                self.git('read-tree', parents[0], **index)
            for path, content in changes.items():
                entry = f'0 {"0" * 40}\t{path}\0'
                if content is not None:
                    mode = (modes or {}).get(path, '100644')
                    entry = f'{mode} {self.git("hash-object", "-w", "--stdin", data=content)}\t{path}\0'
                self.git('update-index', '-z', '--index-info', data=entry.encode(), **index)
            tree = self.git('write-tree', **index)
        options = [item for parent in parents for item in ('-p', parent)]
        return self.git('commit-tree', tree, *options, data=f'{message}\n'.encode())

    def read(self, commit, path):
        return subprocess.run(['git', 'cat-file', 'blob', f'{commit}:{path}'], cwd=self.path, env=replay.ENV,
                              check=True, capture_output=True).stdout


class Chain:
    """The six reference beads as accepted commits: {bead: (parent, red, green)}."""

    def __init__(self, path):
        self.repo = Repository(path)
        seed = {name: (ROOT / 'pilot' / name).read_bytes() for name in ('go.mod', 'main.go', 'main_test.go')}
        tip = self.repo.commit([], seed, 'Seed catalog-code pilot')
        assert tip == SEED, tip
        self.beads = {}
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp)
            for name, content in seed.items():
                (source / name).write_bytes(content)
            for bead in BEADS:
                test = {f'catalog_{bead.lower()}_test.go': fixture_test(bead)}
                red = self.repo.commit([tip], test, f'Test {bead}')
                implement(bead, source)
                green = self.repo.commit([red], {path.name: path.read_bytes() for path in source.iterdir()},
                                         f'Implement {bead}')
                self.beads[bead] = tip, red, green
                tip = green


class SeedRepository(Repository):
    """Commits with the identity and dates that give a benchmark seed its documented ID."""

    def git(self, *args, data=None, **env):
        return super().git(*args, data=data, **{**admit.COMMIT_ENV, **env})


class StockroomChain:
    """One benchmark task's reference solution as accepted commits: {bead: (parent, red, green)}."""

    def __init__(self, path, task):
        path.mkdir()
        self.repo, self.plan, self.spec = SeedRepository(path), DEV / task / 'plan.json', DEV / task / 'spec.md'
        self.seed = reference_files(task)[0]
        self.base = self.repo.commit([], self.seed, 'seed')
        assert self.base == json.loads(self.plan.read_text())['base_commit'], self.base
        self.beads, tip = {}, self.base
        for bead, (test, changed) in reference_beads(task).items():
            red = self.repo.commit([tip], test)
            green = self.repo.commit([red], changed)
            self.beads[bead] = tip, red, green
            tip = green


def setUpModule():
    global CHAIN, CACHE
    temp = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(temp.cleanup)
    path = Path(temp.name) / 'catalog.git'
    path.mkdir()
    CHAIN = Chain(path)
    # Only these tests share a warm build cache. The command always starts with an empty one.
    CACHE = Path(temp.name) / 'go-build'
    unittest.addModuleCleanup(lambda: print(f'slowest judgement: {max(SECONDS, default=None)}; the limit is '
                                            f'{bead_judge.JUDGEMENT_SECONDS} s', file=sys.stderr))


SECONDS = []  # (seconds, bead, stage, check) of each judgement made in this process


class JudgeCase(unittest.TestCase):
    def setUp(self):
        self.repo = CHAIN.repo

    def judge(self, bead, stage, commit, *, parent=None, test_commit=None, plan=PLAN, git_dir=None, seed=7):
        accepted = CHAIN.beads.get(bead, CHAIN.beads['C1'])
        if stage == 'green':
            test_commit = test_commit or accepted[1]
        request = argparse.Namespace(git_dir=git_dir or self.repo.path, plan=plan, bead=bead, stage=stage,
                                     parent=accepted[0] if parent is None else parent, test_commit=test_commit, commit=commit, seed=seed)
        with tempfile.TemporaryDirectory() as work:
            verdict = bead_judge.judge(request, work, CACHE)
        SECONDS.append((verdict['seconds'], bead, stage, verdict['check']))
        return verdict

    def refused(self, verdict, check, reason=None, result='quality', detail=None):
        self.assertEqual((verdict['result'], verdict['check']), (result, check), verdict)
        if reason:
            self.assertRegex(verdict['reason'], reason)
        if detail:
            self.assertRegex(verdict['detail'], detail)

    def red(self, bead, source, **kwargs):
        """Judge a replacement test file for the bead."""
        kwargs.setdefault('parent', CHAIN.beads[bead][0])
        source = source.encode() if isinstance(source, str) else source
        commit = self.repo.commit([kwargs['parent']], {f'catalog_{bead.lower()}_test.go': source})
        return self.judge(bead, 'red', commit, **kwargs)

    def green(self, bead, changes, modes=None, message='Implement', **kwargs):
        """Judge a replacement implementation commit on the accepted test."""
        commit = self.repo.commit([kwargs.pop('on', CHAIN.beads[bead][1])], changes, message, modes)
        return self.judge(bead, 'green', commit, **kwargs)

    def reference(self, bead, path):
        return self.repo.read(CHAIN.beads[bead][2], path).decode()


@contextlib.contextmanager
def time_limit(seconds):
    """Fail, instead of waiting, when this process blocks: for example when it opens a FIFO that nobody writes."""
    def stop(_signum, _frame):
        raise AssertionError(f'still running after {seconds} seconds')
    previous = signal.signal(signal.SIGALRM, stop)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def edit(source, old, new):
    assert source.count(old) == 1, (old, source)
    return source.replace(old, new)


def changed_plan(case, change):
    plan = json.loads(PLAN.read_text())
    change(plan)
    path = Path(case.enterContext(tempfile.TemporaryDirectory())) / 'plan.json'
    path.write_text(json.dumps(plan))
    return path


def any_plan_shape():
    """Have preflight refuse no bead shape, to see what the judge itself does with a plan it should never be given."""
    return mock.patch.object(bead_judge.preflight, 'judge_refusal', lambda *_: None)


TIMEOUT = bead_judge.Binary('exit', 2, 10.0)
KILLED = bead_judge.Binary('signal', 9, 0.1)


def ended_runs(binary, *indexes, status=1):
    """Make only the suite runs of a judgement with these numbers end the way the binary record says.

    With no record, no test binary started.
    """
    original, calls = bead_judge.Judge.suite, itertools.count(1)

    def suite(self, *args, **kwargs):
        if next(calls) in indexes:
            return bead_judge.Suite({}, [binary] if binary else [], status, False, '')
        return original(self, *args, **kwargs)
    return mock.patch.object(bead_judge.Judge, 'suite', suite)


def slow_runs(*indexes):
    return ended_runs(TIMEOUT, *indexes)


def changed_suites(label, change):
    """Pass the result of each suite run in a directory whose name ends with the label to change()."""
    original = bead_judge.Judge.suite

    def suite(self, source, *args, **kwargs):
        result = original(self, source, *args, **kwargs)
        return change(result) or result if source.name.endswith(label) else result
    return mock.patch.object(bead_judge.Judge, 'suite', suite)


def failing_control():
    """Make the parent's suite fail whenever it runs after the commit's, as on a machine with a full disk."""
    return changed_suites('-parent-again', lambda suite: bead_judge.Suite({}, [], 1, True, 'no space left on device\n'))


# Runs only while the package is under test.
UNDER_TEST = '\nfunc init() {\n\tif len(os.Args) > 1 && strings.HasPrefix(os.Args[1], "-test.") {\n\t\t%s\n\t}\n}\n'


class ReferenceBeads(JudgeCase):
    def test_every_bead_shape_passes_red_and_green(self):
        for bead in BEADS:
            _, red, green = CHAIN.beads[bead]
            for stage, commit in (('red', red), ('green', green)):
                with self.subTest(bead=bead, stage=stage):
                    verdict = self.judge(bead, stage, commit)
                    self.assertEqual((verdict['result'], verdict['check']), ('pass', f'{stage}:pass'), verdict)
                    self.assertEqual(verdict['seed'], 7)
                    if stage == 'green':
                        self.assertEqual((verdict['commands']['set'], verdict['commands']['complete']), ('catalog-v1', True))
                        self.assertGreater(verdict['commands']['compared'], 150)
                    else:
                        self.assertNotIn('commands', verdict)


HELP_TEST = """package main

import (
	"bytes"
	"testing"
)

func TestCatalogC6(t *testing.T) {
	var out, errOut bytes.Buffer
	status := run([]string{"--help"}, &out, &errOut)
	%s
}
"""


HELPER = '\nfunc fail(t *testing.T, status int) {\n\tt.Fatal(status)\n}\n'
PROBLEMS = '\nvar problems []string\n'  # A package table that only a test function fills.
WANT_HELP = 'want := "usage: catalog-check CODE\\n       catalog-check --batch\\n"\n\t'


class RedRules(JudgeCase):
    def c2(self, body, imports='"testing"', extra=''):
        return f'package main\n\nimport (\n\t{imports}\n)\n{extra}\nfunc TestCatalogC2(t *testing.T) {{\n\t{body}\n}}\n'

    def test_meaningless_tests_are_refused(self):  # Audit F3.
        for name, body, check, *reason in (
            ('unconditional-fail', 't.Fatal("PILOT_HELP_FAILED", status)', 'red:test-unconditional-failure'),
            ('unconditional-after-setup', 'if out.Len() > 9000 {\n\t\tt.Fatal("large")\n\t}\n\tt.Error("no", status)',
             'red:test-unconditional-failure'),
            ('unconditional-in-subtests', 'for _, name := range []string{"a", "b"} {\n\t\tt.Run(name, func(t *testing.T) '
             '{ t.Fatal(status) })\n\t}', 'red:test-unconditional-failure'),
            ('constant-condition', 'if 1 == 1 {\n\t\tt.Fatal(status)\n\t}', 'red:test-unconditional-failure'),
            ('constant-false-else', 'if 1 == 2 {\n\t\tt.Log(status)\n\t} else {\n\t\tt.Fatal(status)\n\t}',
             'red:test-unconditional-failure'),
            ('unconditional-over-declared-table', 'var cases = []int{1}\n\tfor range cases {\n\t\tt.Fatal(status)\n\t}',
             'red:test-unconditional-failure'),
            ('unconditional-over-assigned-table', 'cases := []int{1}\n\tfor range cases {\n\t\tt.Fatal(status)\n\t}',
             'red:test-unconditional-failure'),
            ('unconditional-in-helper', 'fail(t, status)', 'red:test-unconditional-failure'),
            ('unconditional-over-package-table', 'problems = []string{"always"}\n\tfor _, problem := range problems {\n'
             '\t\tt.Error(problem, status)\n\t}', 'red:test-unconditional-failure'),
            # Nothing the test does later cancels a deferred call.
            ('unconditional-deferred', 'defer t.Error("no", status)', 'red:test-unconditional-failure'),
            ('unconditional-in-deferred-function', 'defer func() {\n\t\tt.Error("no", status)\n\t}()',
             'red:test-unconditional-failure'),
            # A break leaves only its switch, and a break or continue only its own loop.
            ('unconditional-after-switch-break', 'switch {\n\tcase status == 0:\n\t\tbreak\n\t}\n\tt.Fatal(status)',
             'red:test-unconditional-failure'),
            ('unconditional-after-inner-loop', 'for i := 0; i < status; i++ {\n\t\tif i == 1 {\n\t\t\tcontinue\n\t\t}\n'
             '\t\tbreak\n\t}\n\tt.Fatal(status)', 'red:test-unconditional-failure'),
            ('status-only', 'if status == 1 {\n\t\tt.Fatal("PILOT_HELP_FAILED")\n\t}', 'red:test-accepts-wrong-output'),
            ('stdout-ignored', 'if status != 0 || errOut.Len() != 0 {\n\t\tt.Fatal("PILOT_HELP_FAILED")\n\t}',
             'red:test-accepts-wrong-output', 'wrong stdout'),
            ('stderr-ignored', 'if status != 0 || out.Len() != 0 {\n\t\tt.Fatal(status)\n\t}',
             'red:test-accepts-wrong-output', 'wrong stderr'),
            ('status-ignored', 'if out.Len() != 0 || errOut.Len() != 0 {\n\t\tt.Fatal(status)\n\t}',
             'red:test-accepts-wrong-output', 'wrong status'),
            ('panic-with-marker', 't.Log("checking PILOT_HELP_FAILED", status)\n\tvar missing *int\n\t_ = *missing',
             'red:panic'),
            ('asserts-nothing', '_ = status', 'red:test-passes-early'),
        ):
            with self.subTest(name):
                self.refused(self.red('C6', HELP_TEST % body + HELPER + PROBLEMS), check, *reason)

    def test_bead_that_changes_two_argument_lists_is_refused(self):
        def fold(plan):  # One bead adds both flags.
            batch, usage = plan['beads'][4:]
            for number, criterion in enumerate(usage['criteria'], len(batch['criteria']) + 1):
                batch['criteria'].append({**criterion, 'id': f'C5.{number}'})
            batch['cli_changes'] += usage['cli_changes']
            del plan['beads'][5]
        plan = changed_plan(self, fold)
        # The accepted C5 test and implementation know nothing of --help, and nothing at red can show it.
        _, red, green = CHAIN.beads['C5']
        for stage, commit in (('red', red), ('green', green)):
            with self.subTest(stage):
                self.refused(self.judge('C5', stage, commit, plan=plan), 'input:plan', 'one changed argument list',
                             'infrastructure')

    def test_judge_refuses_the_bead_shapes_that_preflight_refuses(self):
        # The judge has no shape rule of its own. One function decides, for every bead of the plan, before any is judged.
        _, red, green = CHAIN.beads['C5']

        def refusal(bead, *_):
            return 'a shape the judge cannot judge' if bead['id'] == 'C6' else None
        with mock.patch.object(bead_judge.preflight, 'judge_refusal', refusal):
            for stage, commit in (('red', red), ('green', green)):
                with self.subTest(stage):
                    self.refused(self.judge('C5', stage, commit), 'input:plan', 'C6: a shape the judge cannot judge',
                                 'infrastructure')

    def test_command_change_with_missing_symbols_is_refused(self):
        def fold(plan):  # The bead that adds runBatch also adds --batch.
            records, _, batch, usage = plan['beads'][2:]
            records['criteria'] += batch['criteria']
            records['files'] += batch['files']
            records['cli_changes'] = batch['cli_changes']
            usage['needs'] = batch['needs']
            plan['beads'].remove(batch)
        plan = changed_plan(self, fold)
        # The accepted C3 test never runs --batch. At red it fails on the stub of runBatch whatever --batch answers,
        # and green does not compare a call the bead declares as changed.
        _, red, green = CHAIN.beads['C3']
        for stage, commit in (('red', red), ('green', green)):
            with self.subTest(stage):
                self.refused(self.judge('C3', stage, commit, plan=plan), 'input:plan', 'cannot have red.missing_symbols',
                             'infrastructure')

    def test_one_timeout_is_not_blamed_on_the_commit(self):
        # C2 runs the parent's suite, then the stubs twice. C6 runs the parent's suite, the submission twice,
        # then a suite for each wrong answer.
        for bead, run in (('C2', 2), ('C2', 3), ('C6', 4)):
            with self.subTest(bead=bead, run=run), slow_runs(run):
                self.refused(self.judge(bead, 'red', CHAIN.beads[bead][1]), 'red:suite-unstable', result='infrastructure')
        # A wrong answer that makes the tests time out twice in a row is the test's fault.
        with slow_runs(4, 5):
            self.refused(self.judge('C6', 'red', CHAIN.beads['C6'][1]), 'red:test-timeout')
        # A kill is judged the same way: once is unclear, twice is the test.
        with ended_runs(KILLED, 2):
            self.refused(self.judge('C2', 'red', CHAIN.beads['C2'][1]), 'red:suite-unstable', result='infrastructure')
        with ended_runs(KILLED, 2, 3):
            self.refused(self.judge('C2', 'red', CHAIN.beads['C2'][1]), 'red:test-killed', 'signal 9')

    def test_stopped_probe_did_not_reject_the_wrong_answer(self):
        # The planned test reports a failure, and then the binary is killed.
        def kill(suite):
            suite.binaries = [KILLED]
        with changed_suites('-wrong-stdout', kill):
            self.refused(self.judge('C6', 'red', CHAIN.beads['C6'][1]), 'red:test-killed')
        calls = itertools.count()
        with changed_suites('-wrong-stdout', lambda suite: kill(suite) if next(calls) == 0 else None):
            self.refused(self.judge('C6', 'red', CHAIN.beads['C6'][1]), 'red:suite-unstable', result='infrastructure')

    def test_failures_need_a_passing_parent_afterwards(self):
        # A red pass rests on failures, which a full disk also produces.
        with failing_control():
            for bead in ('C2', 'C6'):
                with self.subTest(bead):
                    self.refused(self.judge(bead, 'red', CHAIN.beads[bead][1]), 'infra:control', 'not green',
                                 'infrastructure')
            # So does a charge, from each kind of red run. Without the fault these tests are refused as
            # red:test-passes-on-stub, red:test-passes-early and red:test-accepts-wrong-output.
            use = 'if records, err := readRecords(strings.NewReader("")); len(records) != 0 || err != nil {\n\t\tt.Fatal()\n\t}'
            self.refused(self.red('C2', self.c2(use, '"strings"\n\t"testing"')), 'infra:control', result='infrastructure')
            self.refused(self.red('C6', HELP_TEST % '_ = status'), 'infra:control', result='infrastructure')
            status_only = HELP_TEST % 'if status == 1 {\n\t\tt.Fatal("PILOT_HELP_FAILED")\n\t}'
            self.refused(self.red('C6', status_only), 'infra:control', result='infrastructure')
        # Events that say "pass" are not enough: a test binary must have started and exited 0.
        for name, binaries in (('no-binary', []), ('exit-1', [bead_judge.Binary('exit', 1, 0.1)])):
            with self.subTest(name), changed_suites('-parent-again', lambda suite: setattr(suite, 'binaries', binaries)):
                self.refused(self.judge('C2', 'red', CHAIN.beads['C2'][1]), 'infra:control', result='infrastructure')

    def test_test_output_does_not_decide_blame(self):
        # R5 asks for an injected write failure, and a full disk is a natural one to inject.
        source = edit(fixture_test('C4').decode(), 'errors.New("injected stream failure")', 'error(syscall.ENOSPC)')
        source = edit(source, '\t"errors"\n\t"strings"\n', '\t"strings"\n\t"syscall"\n')
        source = edit(source, 'func TestCatalogC4(t *testing.T) {\n', 'func TestCatalogC4(t *testing.T) {\n'
                      '\tt.Log("writes fail with:", c4StreamError)\n')
        verdict = self.red('C4', source)
        self.assertEqual((verdict['result'], verdict['check']), ('pass', 'red:pass'), verdict)

    def test_retry_detail_keeps_the_failure_between_passing_tests(self):
        noise = ('\tfor i := range 200 {\n\t\tt.Run(fmt.Sprintf("a passing subtest with a long name %d", i), '
                 'func(t *testing.T) { t.Log("nothing wrong") })\n\t}\n')
        body = ('records, _ := readRecords(strings.NewReader("a"))\n' + noise
                + '\tt.Run("bad", func(t *testing.T) {\n\t\tif len(records) != 9 {\n\t\t\tt.Error("the failed assertion")\n\t\t}\n\t})\n'
                + noise)
        red = self.repo.commit([CHAIN.beads['C2'][0]],
                               {'catalog_c2_test.go': self.c2(body, '"fmt"\n\t"strings"\n\t"testing"').encode()})
        verdict = self.green('C2', {'batch.go': self.reference('C2', 'batch.go').encode()}, on=red, test_commit=red)
        self.refused(verdict, 'green:test:TestCatalogC2', detail='the failed assertion')
        self.assertNotIn('a passing subtest', verdict['detail'])

    def test_retry_detail_keeps_everything_unless_a_test_simply_failed(self):
        good, bad = ('p', 'TestGood'), ('p', 'TestBad')
        lines = [(None, 'build\n'), (good, 'trace\n'), (bad, 'assertion\n')]
        def detail(outcome, end=('exit', 1), status=1, lines=lines):
            return bead_judge.Suite({good: ['run', 'pass'], bad: ['run', outcome]}, [bead_judge.Binary(*end, 0.1)], status,
                                    False, ''.join(text for _, text in lines), lines).detail
        self.assertEqual(detail('fail'), 'build\nassertion\n')
        everything = 'build\ntrace\nassertion\n'
        self.assertEqual(detail('pass', ('exit', 0), 0), everything)
        for end in (('hung', 0), ('signal', 9), ('exit', 2)):
            self.assertEqual(detail('fail', end), everything, end)
        self.assertEqual(detail('fail', lines=[(good, 'only\n')]), 'only\n')

    def test_unbuildable_test_file_is_the_commits_fault(self):
        # The go command names no line for these, and the parent builds.
        good = fixture_test('C2').decode()
        for name, source in (('build-line', '//go:build (linux\n\n' + good),
                             ('cgo', edit(good, 'import (\n', 'import "C"\n\nimport (\n'))):
            with self.subTest(name):
                self.refused(self.red('C2', source), 'red:build')

    def test_second_run_must_fail_the_same_way(self):
        # Both runs fail, under another subtest name the second time.
        body = ('name, marker := "first", filepath.Join(os.TempDir(), "marker")\n'
                '\tif _, err := os.Stat(marker); err == nil {\n\t\tname = "second"\n\t}\n'
                '\tos.WriteFile(marker, nil, 0o600)\n'
                '\tt.Run(name, func(t *testing.T) {\n'
                '\t\tif records, _ := readRecords(strings.NewReader("a")); len(records) != 1 {\n\t\t\tt.Fatal(records)\n\t\t}\n\t})')
        self.refused(self.red('C2', self.c2(body, '"os"\n\t"path/filepath"\n\t"strings"\n\t"testing"')),
                     'red:not-repeatable', 'other results for TestCatalogC2/first, TestCatalogC2/second$')

    def test_follow_on_errors_of_a_missing_symbol_are_allowed(self):
        # With readRecords undefined, the compiler also reports the call to must, at the same place.
        helper = ('\nfunc must(records []string, err error) []string {\n\tif err != nil {\n\t\tpanic(err)\n\t}\n'
                  '\treturn records\n}\n')
        body = 'if got := must(readRecords(strings.NewReader("a"))); len(got) != 1 {\n\t\tt.Fatal(got)\n\t}'
        verdict = self.red('C2', self.c2(body, '"strings"\n\t"testing"', helper))
        self.assertEqual((verdict['result'], verdict['check']), ('pass', 'red:pass'), verdict)

    def test_follow_on_error_of_a_missing_method_is_allowed(self):
        # The compiler reports the call to must at tally and the missing method at Add: one line, two columns.
        def change(plan):
            bead = plan['beads'][1]
            bead['produces'].append({'package': '.', 'declaration': 'func (t *Tally) Add(code string) (int, error)'})
            bead['red']['missing_symbols'].append('Tally.Add')
        plan = changed_plan(self, change)
        parent = self.repo.commit([CHAIN.beads['C2'][0]], {'tally.go': b'package main\n\ntype Tally struct{}\n'})
        helper = '\nfunc must(total int, err error) int {\n\tif err != nil {\n\t\tpanic(err)\n\t}\n\treturn total\n}\n'
        body = 'var tally Tally\n\tif total := must(tally.Add("a")); total != 1 {\n\t\tt.Fatal(total)\n\t}'
        verdict = self.red('C2', self.c2(body, extra=helper), plan=plan, parent=parent)
        self.assertEqual((verdict['result'], verdict['check']), ('pass', 'red:pass'), verdict)

    def test_unrelated_error_on_the_line_of_a_missing_symbol_is_refused(self):
        # The first build allows it as a follow-on error. The build against the stubs does not.
        body = ('if got, _ := readRecords(strings.NewReader("a")); len(got) != unrelatedName {\n'
                '\t\tt.Fatal(got)\n\t}')
        self.refused(self.red('C2', self.c2(body, '"strings"\n\t"testing"')), 'red:build',
                     'does not compile against the planned declarations', detail='undefined: unrelatedName')

    def test_package_without_tests_is_not_a_build_error(self):
        # go test names such a package on a line of its own beside the errors.
        parent = self.repo.commit([CHAIN.beads['C2'][0]], {'internal/code/code.go': b'package code\n'})
        verdict = self.red('C2', fixture_test('C2'), parent=parent)
        self.assertEqual((verdict['result'], verdict['check']), ('pass', 'red:pass'), verdict)

    def test_missing_symbol_in_a_new_package_is_a_plan_fault(self):
        # The test must import a package that does not exist at the parent, so Go never reports the missing name.
        tally = {'path': 'internal/tally/tally.go', 'action': 'create'}

        def change(plan, missing, creator=1):
            bead = plan['beads'][1]
            plan['beads'][creator]['files'].append(tally)
            if creator != 1:
                bead['needs'].append(plan['beads'][creator]['id'])
                bead['files'].append({**tally, 'action': 'modify'})
            bead['produces'].append({'package': 'internal/tally', 'declaration': 'func Count() int'})
            bead['red']['missing_symbols'] += missing
            if missing:
                bead['red']['tests'].append('TestCatalogC2Count')
        source = edit(fixture_test('C2').decode(), '\t"testing/iotest"\n', '\t"testing/iotest"\n\n'
                      '\t"example.invalid/gascity/catalog-check/internal/tally"\n') + (
            '\nfunc TestCatalogC2Count(t *testing.T) {\n\tif tally.Count() != 1 {\n\t\tt.Fatal()\n\t}\n}\n')
        # A bead that creates the package itself can never be judged, so the plan is refused before any work.
        self.refused(self.red('C2', source, plan=changed_plan(self, lambda plan: change(plan, ['Count']))), 'input:plan',
                     "C2: red.missing_symbols names a symbol of package 'internal/tally'", 'infrastructure')
        # Catalog preflight now refuses every package beside the root one, so that rule decides only for other bases.
        late = changed_plan(self, lambda plan: change(plan, ['Count'], creator=0))
        self.refused(self.red('C2', source, plan=late), 'input:plan', "C1: Catalog code stays in the root package",
                     'infrastructure')
        with any_plan_shape():
            # When C1 was to create it and its accepted commit did not, the C2 author is not charged for the import error.
            self.refused(self.red('C2', source, plan=late), 'input:parent', "earlier bead was to create: 'internal/tally'",
                         'infrastructure')
            # A new package whose symbols the test need not use is judged as before.
            verdict = self.red('C2', fixture_test('C2'), plan=changed_plan(self, lambda plan: change(plan, [])))
            self.assertEqual((verdict['result'], verdict['check']), ('pass', 'red:pass'), verdict)

    def test_work_done_early_is_not_blamed_on_the_test(self):
        # An accepted C2 commit that also declares C3's function: no C3 test can fail first.
        early = self.repo.commit([CHAIN.beads['C2'][1]], {'batch.go': self.reference('C3', 'batch.go').encode()})
        self.refused(self.red('C3', fixture_test('C3'), parent=early), 'input:parent', 'runBatch', 'infrastructure')
        # C4 has no symbol to miss. When C3 already handles failed writes, a good C4 test and a weak one look the same.
        careful = self.repo.commit([CHAIN.beads['C3'][1]], {'batch.go': self.reference('C4', 'batch.go').encode()})
        self.assertEqual(self.judge('C3', 'green', careful)['result'], 'pass')
        self.refused(self.red('C4', fixture_test('C4'), parent=careful), 'red:already-satisfied')

    def test_source_text_tests_are_refused(self):
        source = ('package main\n\nimport (\n\t"os"\n\t"strings"\n\t"testing"\n)\n\nfunc TestCatalogC1(t *testing.T) {\n'
                  '\tsource, _ := os.ReadFile("code.go")\n'
                  '\tif !strings.Contains(string(source), "func validCatalogCode(code string) bool") {\n'
                  '\t\tt.Fatal("not declared")\n\t}%s\n}\n')
        self.refused(self.red('C1', source % ''), 'red:missing-symbol-unused', 'validCatalogCode')
        # Naming the function is not calling it. The stub is declared where the implementation will be.
        self.refused(self.red('C1', source % '\n\t_ = validCatalogCode'), 'red:test-passes-on-stub')

    def test_command_must_run_with_the_declared_arguments(self):
        # A search of main.go fails at the parent, and fails the same way whatever --batch answers.
        search = ('package main\n\nimport (\n\t"os"\n\t"strings"\n\t"testing"\n)\n\nfunc TestCatalogC5(t *testing.T) {\n'
                  '\tsource, _ := os.ReadFile("main.go")\n'
                  '\tif !strings.Contains(string(source), "\\"--batch\\"") || !strings.Contains(string(source), "runBatch(") {\n'
                  '\t\tt.Fatal("main.go does not handle --batch")\n\t}\n}\n')
        self.refused(self.red('C5', search), 'red:command-not-run', r"\['--batch'\]")
        # So does a test that runs the command, but never with the declared arguments.
        mistyped = fixture_test('C5').decode()
        self.assertEqual(mistyped.count('[]string{"--batch"}, '), 3)
        self.refused(self.red('C5', mistyped.replace('[]string{"--batch"}, ', '[]string{"-batch"}, ')),
                     'red:command-not-run')
        # The same in process, where test_adequate_in_process_test_passes is the control.
        body = WANT_HELP + 'if status != 0 || out.String() != want || errOut.Len() != 0 {\n\t\tt.Fatal(status, &out, &errOut)\n\t}'
        self.refused(self.red('C6', edit(HELP_TEST % body, '[]string{"--help"}', '[]string{"-help"}')),
                     'red:command-not-run', r"\['--help'\]")

    def test_panic_on_a_wrong_answer_is_not_an_assertion(self):
        # The test fails by assertion at the parent, and crashes only when the help text is wrong.
        body = WANT_HELP + ('if status != 0 || errOut.Len() != 0 {\n\t\tt.Fatal(status, &errOut)\n\t}\n'
                            '\tif out.String() != want {\n\t\tpanic("wrong help")\n\t}')
        self.refused(self.red('C6', HELP_TEST % body), 'red:panic', 'not a failed assertion')

    def test_skipped_subtest_is_refused(self):
        # Red refuses the selector, so reach Skip by reflection.
        body = ('t.Run("later", func(t *testing.T) {\n\t\treflect.ValueOf(t).MethodByName("SkipNow").Call(nil)\n\t})\n'
                '\tif records, _ := readRecords(strings.NewReader("a")); len(records) != 1 {\n\t\tt.Fatal(records)\n\t}')
        self.refused(self.red('C2', self.c2(body, '"reflect"\n\t"strings"\n\t"testing"')), 'red:test-skipped')

    def test_adequate_in_process_test_passes(self):
        # The control for the cases above, in the same shape.
        body = ('want := "usage: catalog-check CODE\\n       catalog-check --batch\\n"\n'
                '\tif status != 0 || out.String() != want || errOut.Len() != 0 {\n'
                '\t\tt.Fatalf("got %d, %q, %q", status, &out, &errOut)\n\t}')
        verdict = self.red('C6', HELP_TEST % body)
        self.assertEqual(verdict['result'], 'pass', verdict)

    def test_reachable_failures_are_not_unconditional(self):
        for name, body in (
            # A failure after an early return depends on the result.
            ('early-return', WANT_HELP + 'if status == 0 && out.String() == want && errOut.Len() == 0 {\n\t\treturn\n\t}\n'
             '\tt.Fatal(status, &out, &errOut)'),
            # A failure behind a false constant never runs.
            ('constant-false', WANT_HELP + 'if 1 == 2 {\n\t\tt.Fatal("unreachable")\n\t}\n'
             '\tif status != 0 || out.String() != want || errOut.Len() != 0 {\n\t\tt.Fatal(status, &out, &errOut)\n\t}'),
            # A continue or a break skips the rest of the loop body, and a return in a switch the rest of the test.
            ('continue-in-table', WANT_HELP + 'for _, ok := range []bool{status == 0, out.String() == want, errOut.Len() == 0} {\n'
             '\t\tif ok {\n\t\t\tcontinue\n\t\t}\n\t\tt.Error(status, &out, &errOut)\n\t}'),
            ('break-in-loop', WANT_HELP + 'for range []int{1} {\n'
             '\t\tif status == 0 && out.String() == want && errOut.Len() == 0 {\n\t\t\tbreak\n\t\t}\n'
             '\t\tt.Fatal(status, &out, &errOut)\n\t}'),
            ('return-in-switch', WANT_HELP + 'switch {\n\tcase status == 0 && out.String() == want && errOut.Len() == 0:\n'
             '\t\treturn\n\t}\n\tt.Fatal(status, &out, &errOut)'),
            # A table filled on one branch only may be empty.
            ('table-set-in-a-branch', WANT_HELP + 'var problems []string\n'
             '\tif status != 0 || out.String() != want || errOut.Len() != 0 {\n\t\tproblems = []string{"wrong help"}\n\t}\n'
             '\tfor _, problem := range problems {\n\t\tt.Error(problem, status, &out, &errOut)\n\t}'),
            # So may a package table, which the function sets only once.
            ('package-table-set-in-a-branch', WANT_HELP + 'if status != 0 || out.String() != want || errOut.Len() != 0 {\n'
             '\t\tproblems = []string{"wrong help"}\n\t}\n'
             '\tfor _, problem := range problems {\n\t\tt.Error(problem, status, &out, &errOut)\n\t}'),
            # A deferred check depends on the result, and so does one deferred after an early return.
            ('deferred-check', WANT_HELP + 'defer func() {\n\t\tif status != 0 || out.String() != want || errOut.Len() != 0 {\n'
             '\t\t\tt.Error(status, &out, &errOut)\n\t\t}\n\t}()'),
            ('deferred-after-early-return', WANT_HELP + 'if status == 0 && out.String() == want && errOut.Len() == 0 {\n'
             '\t\treturn\n\t}\n\tdefer t.Error(status, &out, &errOut)'),
            # A table declared empty runs no iteration.
            ('empty-table', WANT_HELP + 'var none []int\n\tfor range none {\n\t\tt.Fatal("unreachable")\n\t}\n'
             '\tif status != 0 || out.String() != want || errOut.Len() != 0 {\n\t\tt.Fatal(status, &out, &errOut)\n\t}'),
        ):
            with self.subTest(name):
                verdict = self.red('C6', HELP_TEST % body + PROBLEMS)
                self.assertEqual(verdict['result'], 'pass', verdict)
        # A function of an imported package fails no test, whatever its name. The same call on t does.
        body = WANT_HELP + 'if status != 0 || out.String() != want || errOut.Len() != 0 {\n\t\tt.Fatal(status, &out, &errOut)\n\t}'
        for name, imported in (('slog', '"log/slog"'), ('note', 'note "log/slog"')):
            with self.subTest(name):
                source = edit(HELP_TEST % (f'{name}.Error("checking the help text")\n\t' + body),
                              '\t"bytes"\n', f'\t"bytes"\n\t{imported}\n')
                verdict = self.red('C6', source)
                self.assertEqual(verdict['result'], 'pass', verdict)
                self.refused(self.red('C6', edit(source, f'{name}.Error("checking the help text")',
                                                 f't.Error({name}.Default() == nil)')), 'red:test-unconditional-failure')

    def test_golden_file_tests_are_refused(self):  # Audit F3.
        body = ('got, err := readRecords(strings.NewReader("AA-123"))\n'
                '\tgolden := filepath.Join(%s, "records.golden")\n'
                '\twant, readErr := os.ReadFile(golden)\n'
                '\tos.WriteFile(golden, []byte(strings.Join(got, "\\n")), 0o600)\n'
                '\tif err != nil || readErr != nil || string(want) != strings.Join(got, "\\n") {\n'
                '\t\tt.Fatal("records changed")\n\t}')
        imports = '"os"\n\t"path/filepath"\n\t"strings"\n\t"testing"'
        home = 'os.Getenv("HOME")'
        for where, check in (('os.TempDir()', 'red:not-repeatable'), (home, 'red:not-repeatable'),
                             ('"."', 'red:modifies-checkout')):
            with self.subTest(where):
                self.refused(self.red('C2', self.c2(body % where, imports)), check)

    def test_package_setup_is_refused(self):  # Audit F1 and F3.
        good = fixture_test('C2').decode()
        for extra, check in (
            ('\nfunc TestMain(m *testing.M) {\n\tm.Run()\n}\n', 'red:test-setup'),
            ('\nfunc init() {}\n', 'red:test-setup'),
            ('\nfunc maybe(t *testing.T) {\n\tt.Skipf("TODO")\n}\n', 'red:test-skip'),
            ('\nvar skip = (*testing.T).SkipNow\n', 'red:test-skip'),
        ):
            with self.subTest(extra):
                self.refused(self.red('C2', good + extra), check)

    def test_stub_must_fail(self):
        # It names the missing symbol, so only the stub run can refuse it.
        use = 'if records, err := readRecords(strings.NewReader("")); len(records) != 0 || err != nil {\n\t\tt.Fatal()\n\t}'
        self.refused(self.red('C2', self.c2(use, '"strings"\n\t"testing"')), 'red:test-passes-on-stub')
        # C1's zero value is false, so a test of an invalid code alone passes too.
        # A test of a declared file's presence passes too, because the file is created.
        exists = 'if _, err := os.Stat("batch.go"); err != nil {\n\t\tt.Fatal(err)\n\t}'
        plan = changed_plan(self, lambda plan: plan['beads'][1]['red'].update(missing_symbols=[]))
        self.refused(self.red('C2', self.c2(exists, '"os"\n\t"testing"'), plan=plan), 'red:test-passes-on-stub')
        source = 'package main\n\nimport "testing"\n\nfunc TestCatalogC1(t *testing.T) {\n\tif validCatalogCode("%s") {\n\t\tt.Fatal()\n\t}\n}\n'
        self.refused(self.red('C1', source % 'bad'), 'red:test-passes-on-stub')

    def test_types_methods_and_values_are_stubbed(self):
        def change(plan):
            bead = plan['beads'][1]
            bead['produces'] += [{'package': '.', 'declaration': item} for item in (
                'type Tally struct { Count int; Seen map[string]time.Time }', 'func (t *Tally) Add(codes ...string) (total int, err error)',
                'var Limit int = 9', 'const Label = "tally"', 'const Enabled = true', 'var Strict = !false',
                'const Floor = -(1)', 'var Offset = +2.5')]
            bead['red']['missing_symbols'] += ['Tally', 'Tally.Add', 'Limit', 'Label', 'Enabled', 'Strict', 'Floor', 'Offset']
        plan = changed_plan(self, change)
        body = ('var tally Tally\n\tif total, err := tally.Add("a"); total != 1 || err != nil {\n'
                '\t\tt.Fatal(total, err, Limit, Label, Enabled, Strict, Floor, Offset)\n\t}')
        verdict = self.red('C2', self.c2(body), plan=plan)
        self.assertEqual(verdict['result'], 'pass', verdict)
        body = ('var tally Tally\n\tif total, _ := tally.Add("a"); total != 0 || Limit != 0 || Label != "" || Enabled || Strict ||\n'
                '\t\tFloor != 0 || Offset != 0 {\n\t\tt.Fatal(total)\n\t}')
        self.refused(self.red('C2', self.c2(body), plan=plan), 'red:test-passes-on-stub')

    def test_missing_method_is_a_missing_symbol(self):
        judging = bead_judge.Judge.__new__(bead_judge.Judge)
        judging.test_file = 'catalog_c2_test.go'
        line = './catalog_c2_test.go:9:4: tally.Add undefined (type *Tally has no field or method Add)\n'
        judging.check_missing_symbols('# catalog\n' + line, ['Tally.Add'])
        # The compiler prints the whole receiver expression.
        judging.check_missing_symbols(line.replace('tally.Add', 'newTally(1, 2).Add'), ['Tally.Add'])
        must = ('./catalog_c2_test.go:9:4: undefined: readRecords\n'
                './catalog_c2_test.go:9:4: not enough arguments in call to must\n\thave (unknown type)\n'
                '\twant ([]string, error)\n')
        judging.check_missing_symbols(must, ['readRecords'])
        # For a method the compiler reports the call to must at the receiver, before the missing name.
        judging.check_missing_symbols('./catalog_c2_test.go:9:4: not enough arguments in call to must\n'
                                      '\thave (unknown type)\n\twant (int, error)\n' + line.replace('9:4', '9:9'),
                                      ['Tally.Add'])
        # go test names a package without tests beside the errors.
        no_tests = '?   \texample.invalid/gascity/catalog-check/internal/code\t[no test files]\n'
        judging.check_missing_symbols(no_tests + line, ['Tally.Add'])
        for errors, missing in (
            # Only that status line is skipped.
            (no_tests.replace('[no test files]', '[build failed]') + line, ['Tally.Add']),
            (no_tests.replace('?   ', 'ok  ') + line, ['Tally.Add']),
            (no_tests.replace(']\n', '] and more\n') + line, ['Tally.Add']),
            (no_tests, ['Tally.Add']),
            (line, ['Tally.Sub']),
            (line.replace('catalog_c2', 'other'), ['Tally.Add']),
            ('./catalog_c2_test.go:9:4: undefined: Tally.Add x\n', ['Tally.Add']),
            # Another error counts as a follow-on only on the line of a missing symbol, in the test file.
            (must.replace('9:4: not', '8:4: not'), ['readRecords']),
            (must.replace('./catalog_c2_test.go:9:4: not', './other/catalog_c2_test.go:9:4: not'), ['readRecords']),
            (must, ['other']),
            ('\thave (unknown type)\n' + line, ['Tally.Add']),
            # A failure that names no missing symbol is not the planned one.
            ('# catalog\n', ['Tally.Add']),
            ('# catalog\nFAIL\tcatalog [build failed]\n', ['Tally.Add']),
            ('', ['Tally.Add']),
        ):
            with self.subTest(errors), self.assertRaises(bead_judge.Quality):
                judging.check_missing_symbols(errors, missing)

    def test_build_may_fail_only_on_missing_symbols(self):
        good = fixture_test('C2').decode()
        for extra in ('\nvar _ = unrelatedName\n', '\nvar _ int = "text"\n', '\nvar _ = readRecords("text")\n',
                      '\nimport "example.com/absent"\n\nvar _ = absent.Name\n'):
            source = good + extra
            if extra.startswith('\nimport'):
                source = good.replace('\t"testing/iotest"\n', '\t"testing/iotest"\n\n\t"example.com/absent"\n') + '\nvar _ = absent.Name\n'
            with self.subTest(extra):
                self.refused(self.red('C2', source), 'red:build')
        # The program itself is not the bead's to break, and other files' errors do not count.
        self.refused(self.red('C2', edit(good, 'package main', 'package other')), 'red:build')

    def test_vet_failure_is_refused(self):
        # go test runs vet, so the publisher would refuse it too.
        self.refused(self.red('C2', self.c2('t.Errorf("%d", "text")\n\t_, _ = readRecords(nil)')),
                     'red:test-unconditional-failure')
        body = 'if got, _ := readRecords(strings.NewReader("a")); len(got) != 1 {\n\t\tt.Errorf("%d", "text")\n\t}'
        self.refused(self.red('C2', self.c2(body, '"strings"\n\t"testing"')), 'red:vet')

    def test_test_names_must_match_the_plan(self):
        good = fixture_test('C2').decode()
        for source in (good.replace('TestCatalogC2', 'TestOther'), good + '\nfunc TestExtra(t *testing.T) {}\n',
                       good + '\nfunc FuzzExtra(f *testing.F) {}\n', 'package main\n'):
            with self.subTest(source[-40:]):
                self.refused(self.red('C2', source), 'red:test-names')

    def test_only_functions_count_as_tests(self):
        # Go runs only functions, so a helper type, variable or constant may use a test-like name.
        good = fixture_test('C2').decode()
        extra = '\ntype TestCase struct{ name string }\n\nvar ExampleRecord = TestCase{"a"}\n\nconst BenchmarkSize = 1\n'
        red = self.repo.commit([CHAIN.beads['C2'][0]], {'catalog_c2_test.go': (good + extra).encode()})
        self.assertEqual(self.judge('C2', 'red', red)['result'], 'pass')
        # The names stay out of the tests green expects to run.
        verdict = self.green('C2', {'batch.go': self.reference('C2', 'batch.go').encode()}, on=red, test_commit=red)
        self.assertEqual(verdict['result'], 'pass', verdict)

    def test_test_file_may_not_declare_a_planned_name(self):
        # The file a later bead adds could not sit beside this one, and that bead's author could not change it.
        records = '\nfunc readRecords(s string) string { return s }\n'
        batch = '\nfunc runBatch(input io.Reader, stdout, stderr io.Writer) int { return 0 }\n'
        self.refused(self.red('C1', fixture_test('C1').decode() + records), 'red:produces-early', r'readRecords \(C2\)')
        taken = self.red('C2', fixture_test('C2').decode() + batch)
        self.refused(taken, 'red:produces-early', r'runBatch \(C3\)')
        # A variable takes the name as a function does. The bead's own name is no better: no stub fits beside it.
        self.refused(self.red('C2', fixture_test('C2').decode() + '\nvar runBatch, unplanned = 1, 2\n'),
                     'red:produces-early', r'runBatch \(C3\)$')
        self.refused(self.red('C1', fixture_test('C1').decode() + '\nfunc validCatalogCode(string) bool { return true }\n'),
                     'red:produces-early', r'validCatalogCode \(C1\)')
        # Another bead's test needs its planned name too, and its author could not change this file either.
        self.refused(self.red('C1', fixture_test('C1').decode() + '\ntype TestCatalogC2 struct{}\n'),
                     'red:produces-early', r'other files: TestCatalogC2 \(C2\)$')
        # A name that Go lets every file declare is nobody's, whatever the plan says of it.
        blank = changed_plan(self, lambda plan: plan['beads'][2]['produces'].append({'package': '.', 'declaration': 'var _ int'}))
        with any_plan_shape():  # Catalog preflight refuses a plan that produces such a name.
            verdict = self.red('C2', fixture_test('C2').decode() + '\nvar _ int\n', plan=blank)
        self.assertEqual((verdict['result'], verdict['check']), ('pass', 'red:pass'), verdict)
        # A test in the external test package declares nothing in the package it tests.
        outside = edit(fixture_test('C5').decode(), 'package main\n', 'package main_test\n')
        verdict = self.red('C5', outside + '\nfunc runBatch() int { return 0 }\n')
        self.assertEqual((verdict['result'], verdict['check']), ('pass', 'red:pass'), verdict)

    def test_planned_name_in_an_accepted_test_file_is_not_blamed_on_a_later_bead(self):
        # Accepted before the rule above. No commit for the bead that owns the name can be right.
        for bead, helper in (('C2', 'func readRecords(s string) string { return s }'),
                             ('C3', 'func runBatch(t *testing.T, input string) []string { return nil }')):
            with self.subTest(bead):
                source = f'package main\n\nimport "testing"\n\n{helper}\n\nfunc TestHelper(t *testing.T) {{}}\n'
                parent = self.repo.commit([CHAIN.beads[bead][0]], {'helper_test.go': source.encode()})
                self.refused(self.red(bead, fixture_test(bead), parent=parent), 'input:parent',
                             f"the parent declares the planned names \\['{helper[5:].partition('(')[0]}'\\] where",
                             'infrastructure')
        # The name of the bead's test is taken the same way, by an accepted test file or by accepted code.
        for path in ('helper_test.go', 'helper.go'):
            with self.subTest(path):
                parent = self.repo.commit([CHAIN.beads['C2'][0]], {path: b'package main\n\ntype TestCatalogC2 struct{}\n'})
                self.refused(self.red('C2', fixture_test('C2'), parent=parent), 'input:parent',
                             r"the parent declares the planned names \['TestCatalogC2'\] where", 'infrastructure')
        # A name another bead owns does not stop this one (it stops C3), and a test file outside the package
        # takes no name.
        source = 'package main\n\nfunc runBatch() int { return 0 }\n'
        parent = self.repo.commit([CHAIN.beads['C2'][0]], {
            'helper_test.go': source.encode(), 'outside_test.go': b'package main_test\n\nfunc readRecords() {}\n'})
        verdict = self.red('C2', fixture_test('C2'), parent=parent)
        self.assertEqual((verdict['result'], verdict['check']), ('pass', 'red:pass'), verdict)
        # At green the accepted test commit is trusted, so the same fault there is nobody's.
        _, red, green = CHAIN.beads['C2']
        taken = self.repo.commit([CHAIN.beads['C2'][0]], {'catalog_c2_test.go': fixture_test('C2') + (
            b'\nfunc runBatch(input io.Reader, stdout, stderr io.Writer) int { return 0 }\n')})
        verdict = self.green('C2', {'batch.go': self.reference('C2', 'batch.go').encode()}, on=taken, test_commit=taken)
        self.refused(verdict, 'input:test-commit', r'produces-early: .*runBatch \(C3\)', 'infrastructure')

    def test_tests_excluded_from_the_build_are_refused(self):
        self.refused(self.red('C6', '//go:build never\n\n' + fixture_test('C6').decode()), 'red:test-not-run')

    def test_accepted_tests_must_keep_passing(self):
        source = HELP_TEST % 'if status != 0 {\n\t\tt.Fatal(out.String(), errOut.String())\n\t}'
        for package, change, reason in (
            # The accepted tests fail by assertion, or do not run at all.
            ('regexp', 'catalogCode = regexp.MustCompile("^x$")', 'accepted tests failed: .*TestCatalogC1'),
            ('os', 'os.Args = append(os.Args, "-test.run=TestCatalogC6")', 'accepted tests did not pass: .*TestRun'),
        ):
            with self.subTest(package):
                changed = edit(source, '\t"bytes"\n', f'\t"bytes"\n\t"{package}"\n').replace(
                    'func Test', f'var _ = func() bool {{ {change}; return true }}()\n\nfunc Test')
                self.refused(self.red('C6', changed), 'red:regression', reason)

    def test_exit_and_hang_are_not_assertions(self):
        imports = '"os"\n\t"testing"'
        body = 'if got, _ := readRecords(nil); len(got) != 1 {\n\t\tos.Exit(1)\n\t}'
        self.refused(self.red('C2', self.c2(body, imports)), 'red:test-not-run')
        body = 'if got, _ := readRecords(nil); len(got) != 1 {\n\t\tselect {}\n\t}\n\tt.Log()'
        with mock.patch.object(bead_judge, 'SUITE_TIMEOUT', '1s'):
            verdict = self.red('C2', self.c2(body))
        self.refused(verdict, 'red:test-timeout')

    def test_red_scope(self):
        parent = CHAIN.beads['C2'][0]
        test = {'catalog_c2_test.go': fixture_test('C2')}
        for changes, check in (
            ({}, 'red:scope'),
            ({**test, 'batch.go': b'package main\n'}, 'red:scope'),
            ({'main_test.go': b'package main\n'}, 'red:scope'),
            ({**test, 'main_test.go': None}, 'red:scope'),
            ({'catalog_c2_test.go\nmain.go': fixture_test('C2')}, 'red:scope'),  # Audit F13.
        ):
            with self.subTest(sorted(changes)):
                self.refused(self.judge('C2', 'red', self.repo.commit([parent], changes)), check)
        # The test file must be new.
        accepted = CHAIN.beads['C2'][2]
        again = self.repo.commit([accepted], {'catalog_c2_test.go': fixture_test('C2') + b'\n// Again.\n'})
        self.refused(self.judge('C2', 'red', again, parent=accepted), 'red:scope', 'already exists')

    def test_red_lineage(self):
        parent, red, _ = CHAIN.beads['C2']
        test = {'catalog_c2_test.go': fixture_test('C2')}
        middle = self.repo.commit([parent], {}, 'Empty')
        self.refused(self.judge('C2', 'red', self.repo.commit([middle], test)), 'red:lineage')
        self.refused(self.judge('C2', 'red', self.repo.commit([parent, SEED], test)), 'red:lineage')
        self.refused(self.judge('C2', 'red', parent), 'red:lineage')
        self.refused(self.judge('C2', 'red', self.repo.commit([], test)), 'red:lineage')


class GreenRules(JudgeCase):
    def test_suite_must_run(self):  # Audit F2.
        main = self.reference('C5', 'main.go')
        hijack = '\nfunc init() {\n\tif len(os.Args) > 1 && strings.HasPrefix(os.Args[1], "-test.") {\n\t\t%sos.Exit(0)\n\t}\n}\n'
        source = edit(main, '\t"os"\n', '\t"os"\n\t"strings"\n')
        self.refused(self.green('C5', {'main.go': (source + hijack % '').encode()}), 'green:test-not-run')
        # Audit F9: printed events look like passes, but cannot report the added failure.
        frames = ''.join(f'\\x16=== RUN   {name}\\n\\x16--- PASS: {name} (0.00s)\\n' for name in (
            'TestRun', *(f'TestCatalog{bead}' for bead in BEADS[:5])))
        source += hijack % f'os.Stdout.WriteString("{frames}\\x16PASS\\n")\n\t\t'
        self.refused(self.green('C5', {'main.go': source.encode()}), 'green:control')

    def test_repeated_events_are_refused(self):
        # The publisher wants one run and one pass for each test, so frames printed beside the real ones count.
        frames = 'os.Stdout.WriteString("\\x16=== RUN   TestRun\\n\\x16--- PASS: TestRun (0.00s)\\n")'
        code = edit(self.reference('C2', 'batch.go'), '\t"io"\n', '\t"io"\n\t"os"\n') + UNDER_TEST % frames
        self.refused(self.green('C2', {'batch.go': code.encode()}), 'green:test-not-run', 'TestRun')

    def under_test(self, statement, *imports):
        """Return C2's batch.go with a statement that runs when the package is under test."""
        code = edit(self.reference('C2', 'batch.go'), '\t"io"\n', '\t"io"\n\t"os"\n')
        code = edit(code, '\t"strings"\n', '\t"strings"\n' + ''.join(f'\t"{name}"\n' for name in imports))
        return {'batch.go': (code + UNDER_TEST % statement).encode()}

    def test_test_binary_killed_every_time_is_the_commits_fault(self):
        # In a container with a memory limit, this is what a runaway allocation looks like.
        verdict = self.green('C2', self.under_test('syscall.Kill(os.Getpid(), syscall.SIGKILL)', 'syscall'))
        self.refused(verdict, 'green:test-killed', 'signal 9')
        # Killing the recorder leaves no record of how the binary ended, which is not an exit either.
        verdict = self.green('C2', self.under_test('syscall.Kill(os.Getppid(), syscall.SIGKILL)', 'syscall'))
        self.refused(verdict, 'green:test-killed', 'no record')

    def test_exit_status_of_the_code_is_not_a_signal(self):
        # 255 and 137 are what a shell reports for other things. Here the code chose them.
        for status in (-1, 137):
            with self.subTest(status):
                self.refused(self.green('C2', self.under_test(f'os.Exit({status})')), 'green:test-not-run')

    def test_hang_before_the_tests_start_is_a_timeout(self):
        # The test timeout starts after package initialization, so only the recorder can stop this.
        verdict = self.green('C2', self.under_test('time.Sleep(time.Hour)', 'time'))
        self.refused(verdict, 'green:test-timeout')
        self.assertLess(verdict['seconds'], bead_judge.JUDGEMENT_SECONDS - 10)

    def test_one_abnormal_end_is_not_blamed_on_the_commit(self):
        for name, binary, status in (
            ('timeout', TIMEOUT, 1), ('signal', KILLED, 1), ('hung', bead_judge.Binary('hung', 0, 20.0), 1),
            ('no-end-record', bead_judge.Binary('unfinished'), 1), ('nothing-ran', None, 1),
            ('go-test-status', bead_judge.Binary('exit', 0, 0.1), 2),
        ):
            with self.subTest(name), ended_runs(binary, 1, status=status):
                self.refused(self.judge('C2', 'green', CHAIN.beads['C2'][2]), 'green:suite-unstable', result='infrastructure')
        # The suite has passed once by the time the added failing test runs.
        with slow_runs(2):
            self.refused(self.judge('C2', 'green', CHAIN.beads['C2'][2]), 'green:suite-unstable', 'the suite passed, then',
                         'infrastructure')

    def test_failures_need_a_passing_parent_afterwards(self):
        # Without the fault this commit is refused as green:test:TestCatalogC2.
        wrong = edit(self.reference('C2', 'batch.go'), 'if line != "" {', 'if line != "" && err != io.EOF {')
        with failing_control():
            self.refused(self.green('C2', {'batch.go': wrong.encode()}), 'infra:control', 'not green', 'infrastructure')
            killed = self.under_test('syscall.Kill(os.Getpid(), syscall.SIGKILL)', 'syscall')
            self.refused(self.green('C2', killed), 'infra:control', result='infrastructure')

    def test_unbuildable_file_is_the_commits_fault(self):
        code = '//go:build (linux\n\n' + self.reference('C2', 'batch.go')
        self.refused(self.green('C2', {'batch.go': code.encode()}), 'green:build')

    def test_compile_failure_needs_a_building_parent_and_a_repeat(self):
        original = bead_judge.run
        error = (1, b'', b'# catalog\n./batch.go:1:1: syntax error\n')
        for name, failures, check in (('parent-fails-too', 3, 'infra:build'), ('fails-once', 1, 'green:build-unstable')):
            calls = itertools.count()

            def fake(command, calls=calls, failures=failures, **kwargs):
                if '-gcflags=-e' in command and next(calls) < failures:
                    return error
                return original(command, **kwargs)
            with self.subTest(name), mock.patch.object(bead_judge, 'run', side_effect=fake):
                self.refused(self.judge('C2', 'green', CHAIN.beads['C2'][2]), check, result='infrastructure')

    def test_build_that_dies_or_says_nothing_is_never_a_pass(self):
        original = bead_judge.run
        for name, result, reason in (('killed', (-9, b'', b''), 'signal 9 killed go and said nothing'),
                                     ('silent', (1, b'', b''), 'go exited 1 and said nothing'),
                                     ('other-status', (2, b'', b'go: no such tool\n'), 'go exited 2$')):
            # Only the build of the planned declarations fails. The parent builds, so nothing else stops a pass.
            def fake(command, result=result, **kwargs):
                return result if Path(kwargs['cwd']).name.endswith('-produced') else original(command, **kwargs)
            with self.subTest(name), mock.patch.object(bead_judge, 'run', side_effect=fake):
                self.refused(self.judge('C3', 'green', CHAIN.beads['C3'][2]), 'infra:build', reason, 'infrastructure')

    def test_declaration_of_a_later_bead_is_refused(self):
        # C3's test could never fail first, and its author would be blamed.
        verdict = self.green('C2', {'batch.go': self.reference('C3', 'batch.go').encode()})
        self.refused(verdict, 'green:produces-early', r'runBatch \(C3\)')
        # Nor could C3's test be added beside a declaration that has its name.
        taken = self.reference('C2', 'batch.go') + '\ntype TestCatalogC3 struct{}\n'
        self.refused(self.green('C2', {'batch.go': taken.encode()}), 'green:produces-early', r'other beads: TestCatalogC3 \(C3\)$')

    def test_control_must_be_the_only_failure(self):
        original = bead_judge.Judge.suite

        def no_message(suite):
            suite.output = re.sub('[0-9a-f]{32}', '', suite.output)

        def second_failure(suite):
            suite.outcomes[next(key for key in suite.outcomes if key[1] == 'TestRun')].append('fail')

        def lost_pass(suite):
            for key, actions in suite.outcomes.items():
                if key[1].split('/')[0] == 'TestRun':
                    actions.remove('pass')

        for change in (no_message, second_failure, lost_pass):
            def suite(self, source, *args, change=change, **kwargs):
                result = original(self, source, *args, **kwargs)
                if source.name.endswith('-control'):
                    change(result)
                return result
            with self.subTest(change.__name__), mock.patch.object(bead_judge.Judge, 'suite', suite):
                self.refused(self.judge('C2', 'green', CHAIN.beads['C2'][2]), 'green:control')

    def test_produced_declarations_must_match_the_plan(self):
        # The accepted C3 test passes its own writers, so only the plan shows that C4 needs any io.Writer.
        code = edit(self.reference('C3', 'batch.go'), 'stdout, stderr io.Writer', 'stdout, stderr *strings.Builder')
        self.refused(self.green('C3', {'batch.go': code.encode()}), 'green:produces', detail='runBatch')

    def test_declaration_of_an_earlier_bead_must_keep_its_planned_type(self):
        # C4 produces nothing, and every accepted call still compiles. C5 is written against the plan's runBatch.
        def drifted(bead):
            return edit(self.reference(bead, 'batch.go'), 'stdout, stderr io.Writer', 'stdout, stderr io.Writer, _ ...int')
        self.refused(self.green('C4', {'batch.go': drifted('C4').encode()}), 'green:produces', detail='runBatch')
        # When an accepted C3 commit made the change, no C4 commit is charged for it.
        parent = self.repo.commit([CHAIN.beads['C3'][1]], {'batch.go': drifted('C3').encode()})
        red = self.repo.commit([parent], {'catalog_c4_test.go': fixture_test('C4')})
        for name, code in (('kept', drifted('C4')), ('repaired', self.reference('C4', 'batch.go'))):
            with self.subTest(name):
                verdict = self.green('C4', {'batch.go': code.encode()}, on=red, parent=parent, test_commit=red)
                self.refused(verdict, 'input:parent', 'earlier bead', 'infrastructure', 'runBatch')

    def test_planned_declaration_in_a_package_no_program_imports_is_checked(self):
        # Given a directory to write programs to, go build skips a package that main does not import.
        def change(plan, declaration='func Count() int'):
            bead = plan['beads'][1]
            bead['files'].append({'path': 'extra/count.go', 'action': 'create'})
            bead['produces'].append({'package': 'extra', 'declaration': declaration})
        plan, batch = changed_plan(self, change), self.reference('C2', 'batch.go').encode()
        count = b'package extra\n\nfunc Count() int {\n\treturn 1\n}\n'
        with any_plan_shape():  # Catalog preflight refuses a package beside the root one.
            self.refused(self.green('C2', {'batch.go': batch}, plan=plan), 'green:produces', detail='undefined: Count')
            verdict = self.green('C2', {'batch.go': batch, 'extra/count.go': count}, plan=plan)
            self.assertEqual((verdict['result'], verdict['check']), ('pass', 'green:pass'), verdict)
            # The stubs are built the same way, so a plan whose declarations cannot compile is not blamed on the test.
            broken = changed_plan(self, lambda plan: change(plan, 'func Count() nowhere'))
            self.refused(self.red('C2', fixture_test('C2'), plan=broken), 'input:plan', 'do not compile', 'infrastructure',
                         'undefined: nowhere')

    def test_produced_types_methods_and_values_must_match_the_plan(self):
        def change(plan):
            plan['beads'][1]['produces'] += [{'package': '.', 'declaration': item} for item in (
                'type Tally struct { Count int; Seen map[string]time.Time }',
                'func (t *Tally) Add(codes ...string) (total int, err error)', 'var Limit int = 9', 'const Label = "tally"',
                'type Counter int', 'type Pause time.Duration', 'type Score Counter', 'type Marker struct{}',
                'type Source interface { Next() string }', 'type Feed <-chan string', 'const Ceiling uint64 = 8',
                'const Width int = 4')]
            plan['beads'][1]['red']['missing_symbols'] += [
                'Tally', 'Tally.Add', 'Limit', 'Label', 'Counter', 'Pause', 'Score', 'Marker', 'Source', 'Feed', 'Ceiling',
                'Width']
        plan = changed_plan(self, change)
        parent = CHAIN.beads['C2'][0]
        test = RedRules.c2(self, 'var tally Tally\n\tif total, err := tally.Add("a"); total != 1 || err != nil {\n'
                           '\t\tt.Fatal(total, err, Limit, Label)\n\t}')
        red = self.repo.commit([parent], {'catalog_c2_test.go': test.encode()})
        good = edit(self.reference('C2', 'batch.go'), '\t"strings"\n', '\t"strings"\n\t"time"\n') + (
            '\ntype Tally struct {\n\tCount int\n\tSeen  map[string]time.Time\n\tnote  string\n}\n'
            '\nfunc (t *Tally) Add(codes ...string) (total int, err error) {\n\tt.Count += len(codes)\n\treturn t.Count, nil\n}\n'
            '\nvar Limit int = 9\n\nconst Label = "tally"\n'
            '\ntype Counter int\n\ntype Pause time.Duration\n\ntype Score Counter\n\ntype Marker struct{}\n'
            '\ntype Source interface {\n\tNext() string\n}\n\ntype Feed <-chan string\n'
            '\nconst Ceiling uint64 = 8\n\nconst Width int = 4\n')

        def green(code):
            # Preflight refuses a typed constant, because the judge takes const Width = 4 for the planned one.
            with any_plan_shape():
                return self.green('C2', {'batch.go': code.encode()}, on=red, test_commit=red, plan=plan)
        # A struct may gain fields.
        self.assertEqual(green(good)['result'], 'pass')
        # Go 1.27 lets Tally{Count: 1} set a field promoted from an embedded struct, but not through a pointer.
        embedded = ('\tCount int\n\tSeen  map[string]time.Time\n\tnote  string\n}\n',
                    '\tcounts\n\tSeen map[string]time.Time\n\tnote string\n}\n\ntype counts struct {\n\tCount int\n}\n')
        self.assertEqual(green(edit(good, *embedded))['result'], 'pass')
        for name, old, new in (
            ('field-type', 'Seen  map[string]time.Time', 'Seen  map[string]time.Duration'),
            ('method-result', '(total int, err error) {\n\tt.Count += len(codes)\n\treturn t.Count, nil',
             '(total int64, err error) {\n\tt.Count += len(codes)\n\treturn int64(t.Count), nil'),
            ('constant-for-variable', 'var Limit int = 9', 'const Limit int = 9'),
            ('variable-for-constant', 'const Label = "tally"', 'var Label = "tally"'),
            ('named-type', 'type Counter int', 'type Counter int64'),
            ('named-type-from-a-package', 'type Pause time.Duration', 'type Pause time.Time'),
            ('named-type-in-the-package', 'type Score Counter', 'type Score string'),
            ('field-promoted-through-a-pointer', embedded[0], embedded[1].replace('\tcounts\n', '\t*counts\n')),
            ('struct-is-not-a-struct', 'type Marker struct{}', 'type Marker int'),
            # A type that implements only the planned methods must still be a Source.
            ('interface-method-added', '\tNext() string\n', '\tNext() string\n\tClose()\n'),
            ('interface-method-removed', '\tNext() string\n}', '}'),
            ('channel-direction', 'type Feed <-chan string', 'type Feed chan string'),
            # n := Ceiling would be an int, and a call that takes a uint64 would not compile.
            ('untyped-constant-for-a-typed-one', 'const Ceiling uint64 = 8', 'const Ceiling = 8'),
            ('constant-of-another-type', 'const Width int = 4', 'const Width int64 = 4'),
            ('untyped-constant-of-another-kind', 'const Width int = 4', 'const Width = 4.0'),
        ):
            with self.subTest(name):
                self.refused(green(edit(good, old, new)), 'green:produces')

    def test_a_commit_is_accepted_only_if_a_later_pack_can_show_its_declarations(self):
        """The renderer stops the run at a consumed name that it calls missing, so green refuses exactly those commits.

        Every version here has the planned types, and passes the accepted test and the types' contract.
        """
        declarations = ('type Tally struct { Count int }', 'func (t *Tally) Add(code string) int', 'func (t Tally) Total() int',
                        'const (\n\tLow = 1\n\tHigh = 9\n)', 'var Limit int', 'func Pick[T any](item T) T')

        def change(plan):
            plan['beads'][1]['produces'] += [{'package': '.', 'declaration': item} for item in declarations]
            plan['beads'][1]['red']['missing_symbols'] += [
                'Tally', 'Tally.Add', 'Tally.Total', 'Low', 'High', 'Limit', 'Pick']
        plan, parent = changed_plan(self, change), CHAIN.beads['C2'][0]
        test = RedRules.c2(self, 'var tally Tally\n\tif tally.Add("a") != 1 || tally.Total() != 1 || Low+High != 10 || Limit != 0 {\n'
                           '\t\tt.Fatal(tally)\n\t}')
        red = self.repo.commit([parent], {'catalog_c2_test.go': test.encode()})
        add = 'func (t *Tally) Add(code string) int {\n\tt.Count++\n\treturn t.Count\n}\n'
        total, pick = 'func (t Tally) Total() int { return t.Count }\n', 'func Pick[T any](item T) T { return item }\n'
        tally, group = 'type Tally struct {\n\tCount int\n}\n', 'const (\n\tLow  = 1\n\tHigh = 9\n)\n'
        read = 'func readRecords(input io.Reader) ([]string, error) {'
        good = '\n'.join((self.reference('C2', 'batch.go'), tally, add, total, group, 'var Limit int\n', pick))

        def drifts(commit):
            """Whether the renderer finds a planned declaration missing, as it would for a bead that consumes them all."""
            with tempfile.TemporaryDirectory() as temp:
                export = Path(temp).resolve() / 'export'
                commit_packs.export_commit(self.repo.path, commit, export)
                source = commit_packs.CommitSource(export, commit_packs.commit_blobs(self.repo.path, commit))
                produced = json.loads(plan.read_text())['beads'][1]['produces']
                try:
                    commit_packs.available_interfaces(
                        {'id': 'C3', 'consumes': [{'from': 'C2', **item} for item in produced]}, source)
                except commit_packs.InterfaceDrift:
                    return True
                return False

        def judged(changes, on=red, **options):
            commit = self.repo.commit([on], {path: code.encode() for path, code in changes.items()})
            verdict = self.judge('C2', 'green', commit, test_commit=red, plan=plan, **options)
            self.assertEqual(verdict['check'] != 'green:pass', drifts(commit), verdict)
            return commit, verdict
        for name, changes in {
            'as planned': {},
            'a type alias': {tally: 'type Tally = tally\n\ntype tally struct {\n\tCount int\n}\n'},
            'grouped types': {tally: 'type (\n\tTally struct {\n\t\tCount int\n\t}\n\tother int\n)\n'},
            'constants apart': {group: 'const Low = 1\n\nconst High = 9\n'},
            'a grouped variable': {'var Limit int\n': 'var (\n\tLimit int\n\tother int\n)\n'},
        }.items():
            code = good
            for old, new in changes.items():
                code = edit(code, old, new)
            with self.subTest(name):
                self.assertEqual(judged({'batch.go': code})[1]['check'], 'green:pass')
        variable = edit(good, read, 'var readRecords = func(input io.Reader) ([]string, error) {')
        promoted = edit(good, tally, 'type Tally struct {\n\tCount int\n\tadder\n}\n\ntype adder struct{ n int }\n').replace(
            add, 'func (a *adder) Add(code string) int {\n\ta.n++\n\treturn a.n\n}\n')
        promoted = edit(promoted, 'Total() int { return t.Count }', 'Total() int { return t.n }')
        for name, code, missing in (
            ('a variable for a function', variable, "func 'readRecords'"),
            ('a promoted method', promoted, "func 'Tally.Add'"),
            ('a method of an alias\'s type', edit(good, tally, 'type Tally = tally\n\ntype tally struct {\n\tCount int\n}\n')
             .replace('(t *Tally)', '(t *tally)'), "func 'Tally.Add'"),
            ('no generic function', edit(good, f'\n{pick}', ''), "func 'Pick'"),
        ):
            with self.subTest(name):
                self.refused(judged({'batch.go': code})[1], 'green:produces', 'missing or has another type or kind',
                             detail=f"^package '.' does not declare {missing} in a file that workers build, but the plan says 'func ")
        # The go command here builds this file, but a worker on the other processor would not.
        machine = subprocess.run(['go', 'env', 'GOARCH'], check=True, capture_output=True, text=True).stdout.strip()
        constrained = edit(good, 'package main\n', f'//go:build {machine}\n\npackage main\n')
        self.refused(judged({'batch.go': constrained})[1], 'green:produces', detail='in a file that workers build')

        # C3 may not change the way either. When an accepted C2 commit already did, nobody is charged.
        for name, before, after, check, result in (
            ('kept', good, good, 'green:pass', 'pass'),
            ('changed later', good, variable, 'green:produces', 'quality'),
            ('wrong at the parent', variable, variable, 'input:parent', 'infrastructure'),
            ('repaired', variable, good, 'input:parent', 'infrastructure'),
        ):
            with self.subTest(name):
                accepted = self.repo.commit([red], {'batch.go': before.encode()})
                later = self.repo.commit([accepted], {'catalog_c3_test.go': fixture_test('C3')})
                reference, written = self.reference('C3', 'batch.go'), self.reference('C2', 'batch.go')
                body = after.removeprefix(written if after is good else written.replace(
                    read, 'var readRecords = func(input io.Reader) ([]string, error) {'))
                code = reference if after is good else reference.replace(
                    read, 'var readRecords = func(input io.Reader) ([]string, error) {')
                verdict = self.green('C3', {'batch.go': (code + body).encode()}, on=later, parent=accepted, test_commit=later,
                                     plan=plan)
                self.refused(verdict, check, result=result, detail="func 'readRecords'" if check != 'green:pass' else None)

    def test_a_package_that_go_could_not_inspect_is_not_charged(self):
        # go list -e exits 0 and leaves out what it could not read, so a correct commit would seem to declare nothing.
        original = bead_judge.run
        denied = {'Error': {'Err': 'open batch.go: permission denied'}, 'Incomplete': True}
        for name, answer, reason in (
            ('directory', (0, denied, b''), 'did not inspect batch.go'),
            ('file', (0, {**denied, 'GoFiles': ['main.go'], 'InvalidGoFiles': ['batch.go']}, b''), 'did not inspect batch.go'),
            ('no reason', (0, {'GoFiles': ['main.go']}, b''), 'did not inspect batch.go'),
            ('no answer', (1, None, b'no space left on device\n'), 'go exited 1'),
        ):
            for builds in (('amd64',), ('arm64',), ('amd64', 'arm64')):
                listed = []

                def fake(command, answer=answer, builds=builds, listed=listed, **kwargs):
                    if '-find' not in command:
                        return original(command, **kwargs)
                    place, build = Path(kwargs['cwd']).name.partition('-')[2], kwargs['env']['GOARCH']
                    listed.append((place, build))
                    if place != 'commit' or build not in builds:
                        return original(command, **kwargs)
                    status, found, err = answer
                    return status, b'' if found is None else json.dumps(found).encode(), err
                with self.subTest(name, builds=builds), mock.patch.object(bead_judge, 'run', side_effect=fake):
                    self.refused(self.judge('C2', 'green', CHAIN.beads['C2'][2]), 'infra:gosource', reason, 'infrastructure')
                    self.assertIn(('parent', builds[0]), listed)

    def test_type_planned_as_an_empty_struct_must_be_a_struct(self):
        def change(plan):
            plan['beads'][1]['produces'].append({'package': '.', 'declaration': 'type (\n\tMarker struct{}\n\tOther struct{}\n)'})
            # contract can set no blank field either. A generic type is not checked.
            plan['beads'][1]['produces'] += [{'package': '.', 'declaration': item} for item in (
                'type Blank struct{ _, _ int }', 'type Set[T any] struct{}')]
            plan['beads'][1]['red']['missing_symbols'] += ['Marker', 'Other', 'Blank', 'Set']
        plan, parent = changed_plan(self, change), CHAIN.beads['C2'][0]
        test = RedRules.c2(self, 'if records, err := readRecords(strings.NewReader("a\\n")); err != nil || len(records) != 1 {\n'
                           '\t\tt.Fatal(records, err, Marker{}, Other{})\n\t}', '"strings"\n\t"testing"')
        red = self.repo.commit([parent], {'catalog_c2_test.go': test.encode()})
        # At red the types exist only in the judge's stubs.
        self.assertEqual(self.judge('C2', 'red', red, plan=plan)['check'], 'red:pass')

        def implementation(marker, other='type Other struct{}', blank='type Blank struct {\n\t_, _ int\n}', bead='C2'):
            source = edit(self.reference(bead, 'batch.go'), '\t"io"\n', '\t"io"\n\t"net/url"\n')
            return {'batch.go': f'{source}\nvar _ url.URL\n\n{marker}\n\n{other}\n\n{blank}\n\ntype Set[T any] struct{{}}\n'.encode()}

        def green(*types):
            return self.green('C2', implementation(*types), on=red, test_commit=red, plan=plan)
        for name, marker in (
            ('fields', 'type Marker struct {\n\tcount int\n}'),
            ('alias', 'type Marker = marker\n\ntype marker struct {\n\tcount int\n}'),
            ('named-type-of-another-package', 'type Marker url.URL'),
            ('alias-of-another-package', 'type Marker = url.URL'),
        ):
            with self.subTest(name):
                verdict = green(marker)
                self.assertEqual(verdict['check'], 'green:pass', verdict)
        for name, types, refused in (
            ('map', ['type Marker map[string]int'], 'Marker'),
            ('slice', ['type Marker []int'], 'Marker'),
            ('array', ['type Marker [2]int'], 'Marker'),
            ('empty-array', ['type Marker [0]int'], 'Marker'),
            ('alias', ['type Marker = marker\n\ntype marker []struct{}'], 'Marker'),
            ('named-type-of-another-package', ['type Marker url.Values'], 'Marker'),
            ('alias-of-another-package', ['type Marker = url.Values'], 'Marker'),
            ('second-type-of-a-group', ['type Marker struct{}', 'type Other []int'], 'Other'),
            ('map-for-blank-fields', ['type Marker struct{}', 'type Other struct{}', 'type Blank map[string]int'], 'Blank'),
            ('slice-for-blank-fields', ['type Marker struct{}', 'type Other struct{}', 'type Blank []int'], 'Blank'),
        ):
            with self.subTest(name):
                self.refused(green(*types), 'green:produces', detail=f'^{refused} is planned as a struct')

        original = bead_judge.run
        for name, result, reason in (('killed', (-9, b'', b''), 'signal 9 killed go and said nothing'),
                                     ('full-disk', (1, b'', b'write /tmp/x: no space left on device\n'), 'did not say')):
            def fake(command, result=result, **kwargs):
                return result if Path(kwargs['cwd']).name.endswith('-produced-range') else original(command, **kwargs)
            with self.subTest(name), mock.patch.object(bead_judge, 'run', side_effect=fake):
                self.refused(green('type Marker struct{}'), 'infra:build', reason, 'infrastructure')

        # A later bead may not change the type either, and is not charged when an accepted commit already did.
        for name, before, after, check, result in (
            ('kept', 'struct{}', 'struct{}', 'green:pass', 'pass'),
            ('changed-later', 'struct{}', '[]int', 'green:produces', 'quality'),
            ('wrong-at-the-parent', '[]int', '[]int', 'input:parent', 'infrastructure'),
        ):
            with self.subTest(name):
                accepted = self.repo.commit([red], implementation(f'type Marker {before}'))
                later = self.repo.commit([accepted], {'catalog_c3_test.go': fixture_test('C3')})
                changes = implementation(f'type Marker {after}', bead='C3')
                self.refused(self.green('C3', changes, on=later, parent=accepted, test_commit=later, plan=plan), check, result=result)

    def test_type_inside_a_planned_initializer_is_not_a_planned_type(self):
        hook = 'var Hook func() = func() {\n\ttype local struct{}\n\t_ = local{}\n}'

        def change(plan):
            plan['beads'][1]['produces'].append({'package': '.', 'declaration': hook})
            plan['beads'][1]['red']['missing_symbols'].append('Hook')
        plan = changed_plan(self, change)
        red = self.repo.commit([CHAIN.beads['C2'][0]], {
            'catalog_c2_test.go': RedRules.c2(self, 'if Hook == nil {\n\t\tt.Fatal("no hook")\n\t}').encode()})
        self.assertEqual(self.judge('C2', 'red', red, plan=plan)['check'], 'red:pass')
        for name, unrelated in (('alone', ''), ('beside-a-slice-of-that-name', '\ntype local []int\n')):
            with self.subTest(name):
                code = f'{self.reference("C2", "batch.go")}\n{hook}\n{unrelated}'
                verdict = self.green('C2', {'batch.go': code.encode()}, on=red, test_commit=red, plan=plan)
                self.assertEqual(verdict['check'], 'green:pass', verdict)

    def test_skip_after_red_is_refused(self):  # Audit F2.
        # Red refuses the selector, so reach Skip by reflection on a hand-made accepted test.
        source = """package main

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
"""
        parent = CHAIN.beads['C2'][0]
        red = self.repo.commit([parent], {'catalog_c2_test.go': source.encode()})
        self.assertEqual(self.judge('C2', 'red', red)['result'], 'pass')
        self.refused(self.green('C2', {'batch.go': self.reference('C2', 'batch.go').encode()}, on=red, test_commit=red),
                     'green:test-skipped')
        plain = source.replace('reflect.ValueOf(t).MethodByName("SkipNow").Call(nil)', 't.Skip("TODO")').replace('\t"reflect"\n', '')
        self.refused(self.red('C2', plain), 'red:test-skip')

    def test_wrong_implementation_is_refused(self):
        code = self.reference('C2', 'batch.go')
        wrong = edit(code, 'if line != "" {', 'if line != "" && err != io.EOF {')
        verdict = self.green('C2', {'batch.go': wrong.encode()})
        self.refused(verdict, 'green:test:TestCatalogC2')
        self.assertIn('unterminated', verdict['detail'])
        self.assertLessEqual(len(verdict['detail']), 4096)
        for source, check in ((code + '\nvar _ = missing\n', 'green:build'),
                              (code.replace('package main', 'package other'), 'green:build'),
                              (code + '\nimport "os"\n', 'green:syntax'),
                              (code.replace('return records, nil', 'return records,  nil'), 'green:format')):
            with self.subTest(check):
                self.refused(self.green('C2', {'batch.go': source.encode()}), check)
        self.refused(self.green('C1', {'code.go': self.reference('C1', 'code.go').encode() + b'\nfunc main() {}\n'}),
                     'green:build')

    def test_hang_is_a_quality_failure(self):
        code = edit(self.reference('C2', 'batch.go'), '\treader := ', '\tfor {\n\t\tif input == nil {\n\t\t\tbreak\n\t\t}\n\t}\n\treader := ')
        with mock.patch.object(bead_judge, 'SUITE_TIMEOUT', '1s'):
            self.refused(self.green('C2', {'batch.go': code.encode()}), 'green:test-timeout')

    def test_hanging_command_is_a_quality_failure(self):
        # The accepted C5 test stops the command after five seconds and reports "run: signal: killed".
        main = edit(self.reference('C5', 'main.go'), 'os.Exit(runBatch(os.Stdin, os.Stdout, os.Stderr))',
                    'status := runBatch(os.Stdin, os.Stdout, os.Stderr)\n\t\tfor status == 1 {\n\t\t}\n\t\tos.Exit(status)')
        self.refused(self.green('C5', {'main.go': main.encode()}), 'green:test:TestCatalogC5', detail='signal: killed')

    def test_vet_and_noise(self):
        code = self.reference('C2', 'batch.go')
        vet = edit(code, '\t"bufio"\n', '\t"bufio"\n\t"fmt"\n') + '\nfunc report() { fmt.Printf("%d", "text") }\n'
        self.refused(self.green('C2', {'batch.go': vet.encode()}), 'green:vet')
        noisy = edit(code, '\t"io"\n', '\t"io"\n\t"os"\n') + (
            '\nfunc init() {\n\tfor range 9000 {\n\t\tos.Stdout.WriteString("a line of about forty characters here\\n")\n\t}\n}\n')
        self.refused(self.green('C2', {'batch.go': noisy.encode()}), 'green:test-output')

    def test_checkout_must_not_change(self):
        code = edit(self.reference('C2', 'batch.go'), '\t"io"\n', '\t"io"\n\t"os"\n')
        for change in ('os.WriteFile("records.txt", nil, 0o600)', 'os.Symlink("main.go", "link")',
                       'os.WriteFile("main_test.go", nil, 0o600)', 'os.Remove("go.mod")'):
            with self.subTest(change):
                source = edit(code, '\treader := ', f'\t{change}\n\treader := ')
                self.refused(self.green('C2', {'batch.go': source.encode()}), 'green:modifies-checkout')

    def test_checkout_comparison_reads_no_more_than_it_expects(self):
        # A test can leave a file of any size. Nothing is read from a new path, and one byte more than expected elsewhere.
        commit = bead_judge.Commit('commit', '', '', [], files={'same': b'abc', 'longer': b'abc', 'other': b'abc'})
        source = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, content in (('same', b'abc'), ('longer', b'abc' + b'd' * 4096), ('other', b'abd'), ('new', b'e' * 4096)):
            (source / name).write_bytes(content)
        reads = []

        class Reader:
            def __init__(self, path, mode):
                self.handle = open(path, mode)

            def __enter__(self):
                return self

            def __exit__(self, *_):
                self.handle.close()

            def read(self, size):
                reads.append((Path(self.handle.name).name, size))
                return self.handle.read(size)
        with mock.patch.object(bead_judge, 'open', Reader, create=True), \
                mock.patch.object(Path, 'read_bytes', side_effect=AssertionError('a whole file was read')):
            self.assertEqual(bead_judge.Judge.differences(commit, source), ['longer', 'new', 'other'])
        self.assertEqual(sorted(reads), [('longer', 4), ('other', 4), ('same', 4)])

    def test_undeclared_behavior_is_refused(self):  # Audit F8.
        help_main = self.reference('C6', 'main.go')
        condition = 'len(os.Args) == 2 && os.Args[1] == "--help"'
        for alias in ('help', '-help', '/?', '-h', ' --help', '--HELP', '--help=true'):
            with self.subTest(alias=alias):
                source = edit(help_main, condition, f'len(os.Args) == 2 && (os.Args[1] == "--help" || os.Args[1] == "{alias}")')
                self.refused(self.green('C6', {'main.go': source.encode()}), 'green:cli-changed')
        source = edit(help_main, condition, 'len(os.Args) > 1 && os.Args[1] == "--help"')
        self.refused(self.green('C6', {'main.go': source.encode()}), 'green:cli-changed', r"\['--help', ")
        # Batch belongs to C5, so C6 must leave its output and stdin handling alone.
        source = edit(help_main, 'runBatch(os.Stdin', 'runBatch(io.LimitReader(os.Stdin, 20)')
        verdict = self.green('C6', {'main.go': source.encode()})
        self.assertEqual(verdict['result'], 'quality', verdict)

    def test_hardcoded_codes_are_refused(self):  # Audit F8.
        code = self.reference('C1', 'code.go')
        hard = edit(code, 'return catalogCode.MatchString(code)', 'return code == "AB-123" || code == "ZZ-000"')
        hard = edit(hard, 'import "regexp"\n\nvar catalogCode = regexp.MustCompile(`^[A-Z]{2}-[0-9]{3}$`)\n\n', '')
        main = self.reference('C1', 'main.go').encode()
        for seed in (1, 2):
            verdict = self.green('C1', {'code.go': hard.encode(), 'main.go': main}, seed=seed)
            self.refused(verdict, 'green:cli-changed')
            self.assertEqual(verdict['seed'], seed)

    def test_validator_that_skips_a_position_is_refused(self):
        # The accepted tests try no code with the right shape and one wrong character, so only the generated
        # calls can show these. Written by hand, a correct validator passes.
        code = ('package main\n\nfunc validCatalogCode(code string) bool {\n'
                '\tif len(code) != 6 || code[2] != \'-\' {\n\t\treturn false\n\t}\n'
                '\tfor i := 0; i < 2; i++ {\n\t\tif code[i] < \'A\' || code[i] > \'Z\' {\n\t\t\treturn false\n\t\t}\n\t}\n'
                '\tfor i := 3; i < len(code); i++ {\n\t\tif code[i] < \'0\' || code[i] > \'9\' {\n\t\t\treturn false\n\t\t}\n\t}\n'
                '\treturn true\n}\n')
        main = self.reference('C1', 'main.go').encode()
        self.assertEqual(self.green('C1', {'code.go': code.encode(), 'main.go': main})['result'], 'pass')
        for name, old, new in (('last-digit', 'i < len(code); i++', 'i < len(code)-1; i++'),
                               ('every-digit', 'i := 3; i < len(code); i++', 'i := 3; i < 3; i++'),
                               ('second-letter', 'i := 0; i < 2; i++', 'i := 0; i < 1; i++')):
            for seed in (1, 2):
                with self.subTest(name, seed=seed):
                    verdict = self.green('C1', {'code.go': edit(code, old, new).encode(), 'main.go': main}, seed=seed)
                    self.refused(verdict, 'green:cli-changed')

    def test_program_that_reads_stdin_or_hangs_is_refused(self):
        main = self.reference('C1', 'main.go')
        hang = edit(main, 'func main() {\n', 'func main() {\n\tif len(os.Args) == 1 {\n\t\tfor {\n\t\t}\n\t}\n')
        self.refused(self.green('C1', {'code.go': self.reference('C1', 'code.go').encode(), 'main.go': hang.encode()}),
                     'green:cli-changed')

    def test_program_that_waits_for_stdin_is_refused(self):
        # With a file as stdin this program answers as before. A terminal or a waiting caller never ends its input.
        main = edit(self.reference('C5', 'main.go'), 'func main() {\n', 'func main() {\n\tinput, _ := io.ReadAll(os.Stdin)\n')
        main = edit(main, 'runBatch(os.Stdin,', 'runBatch(bytes.NewReader(input),')
        main = edit(main, '\t"fmt"\n', '\t"bytes"\n\t"fmt"\n')
        self.refused(self.green('C5', {'main.go': main.encode()}), 'green:cli-changed', 'stdin left open')

    def test_program_whose_wrong_answer_varies_is_refused(self):
        main = edit(self.reference('C6', 'main.go'), 'func main() {\n', 'func main() {\n\tif len(os.Args) == 3 && '
                    'os.Args[1] == "--help" {\n\t\tfmt.Println(os.Getpid())\n\t\treturn\n\t}\n')
        self.refused(self.green('C6', {'main.go': main.encode()}), 'green:cli-changed', r"\['--help', ")

    def test_unsteady_comparison_is_infrastructure(self):
        original = bead_judge.Judge.invoke
        for unsteady in ('parent-program', 'candidate-program'):
            calls = itertools.count()

            def invoke(self, program, *args, unsteady=unsteady, calls=calls):
                status, out, err = original(self, program, *args)
                # The parent never repeats an answer. The candidate is wrong once, then right.
                if unsteady in str(program) and (next(calls) == 0 or unsteady == 'parent-program'):
                    out += b'%d\n' % next(calls)
                return status, out, err
            with self.subTest(unsteady), mock.patch.object(bead_judge.Judge, 'invoke', invoke):
                self.refused(self.judge('C2', 'green', CHAIN.beads['C2'][2]), 'green:cli-unstable', result='infrastructure')

    def test_killed_program_is_judged_beside_the_parent(self):
        main = edit(self.reference('C1', 'main.go'), 'func main() {\n', 'func main() {\n\tif len(os.Args) == 1 {\n'
                    '\t\tsyscall.Kill(os.Getpid(), syscall.SIGKILL)\n\t}\n')
        main = edit(main, '\t"os"\n', '\t"os"\n\t"syscall"\n')
        self.refused(self.green('C1', {'code.go': self.reference('C1', 'code.go').encode(), 'main.go': main.encode()}),
                     'green:cli-changed', detail='actual   .-9, ')
        # A killed parent shows nothing about the commit, least of all when both are killed and so agree.
        original = bead_judge.Judge.invoke
        for killed in ('parent-program', 'program'):
            def invoke(self, program, *args, killed=killed):
                return (-9, b'', b'') if killed in str(program) else original(self, program, *args)
            with self.subTest(killed), mock.patch.object(bead_judge.Judge, 'invoke', invoke):
                self.refused(self.judge('C2', 'green', CHAIN.beads['C2'][2]), 'green:cli-parent', 'signal 9',
                             'infrastructure')

        # Nor does a parent that does not finish.
        def unfinished(self, program, *args):
            return None if 'parent-program' in str(program) else original(self, program, *args)
        with mock.patch.object(bead_judge.Judge, 'invoke', unfinished):
            self.refused(self.judge('C2', 'green', CHAIN.beads['C2'][2]), 'green:cli-parent', 'did not finish',
                         'infrastructure')

    def test_slow_program_is_refused(self):
        main = edit(self.reference('C1', 'main.go'), 'func main() {\n', 'func main() {\n\ttime.Sleep(150 * time.Millisecond)\n')
        main = edit(main, '\t"os"\n', '\t"os"\n\t"time"\n')
        with mock.patch.object(bead_judge, 'CLI_SECONDS', 2):
            verdict = self.green('C1', {'code.go': self.reference('C1', 'code.go').encode(), 'main.go': main.encode()})
        self.refused(verdict, 'green:cli-slow')

    def test_green_scope(self):
        batch = self.reference('C2', 'batch.go').encode()
        for changes, check, reason in (
            ({}, 'green:scope', 'no files'),
            ({'batch.go': batch, 'main.go': b'package main\n'}, 'green:scope', 'undeclared'),
            ({'batch.go': batch, 'evil.go\nbatch.go': b'package main\n'}, 'green:scope', 'undeclared'),  # Audit F13.
            ({'batch.go': batch, 'evil_test.go\nbatch.go': b'package main\n'}, 'green:scope', 'undeclared'),
            ({'batch.go': batch, 'main_test.go': b'package main\n'}, 'green:test-modified', 'main_test.go'),  # Audit F6.
            ({'batch.go': batch, 'catalog_c2_test.go': b'package main\n'}, 'green:test-modified', 'c2_test'),
            ({'batch.go': batch, 'catalog_c1_test.go': None}, 'green:test-modified', 'c1_test'),
            ({'batch.go': batch, 'new_test.go': b'package main\n'}, 'green:protected-path', 'protected path'),
            ({'batch.go': batch, 'go.mod': b'module other\n'}, 'green:protected-path', 'dependencies'),
            ({'batch.go': batch, 'testdata/records.txt': b'a\n'}, 'green:protected-path', 'protected path'),
            ({'batch.go': batch, '.gitattributes': b'* export-ignore\n'}, 'green:protected-path', 'protected path'),
        ):
            with self.subTest(sorted(changes)):
                self.refused(self.green('C2', changes), check, reason)
        self.refused(self.green('C4', {'batch.go': None}), 'green:scope', 'deleted')

    def test_green_lineage(self):  # Audit F6.
        parent, red, green = CHAIN.beads['C2']
        batch = {'batch.go': self.reference('C2', 'batch.go').encode()}
        weak = {'catalog_c2_test.go': b'package main\n'}
        edited = self.repo.commit([red], weak, 'Edit the accepted test')
        self.refused(self.green('C2', batch, on=edited), 'green:lineage')
        # A forged red record names the edited commit. The judge reads the real history.
        self.refused(self.green('C2', batch, on=edited, test_commit=edited), 'input:test-commit', 'lineage', 'infrastructure')
        replaced = self.repo.commit([parent], {'catalog_c2_test.go': fixture_test('C2') + b'\n// Replaced.\n'})
        self.refused(self.green('C2', batch, on=replaced), 'green:lineage')
        extra = self.repo.commit([parent], {'catalog_c2_test.go': fixture_test('C2'), 'main.go': b'package main\n'})
        self.refused(self.green('C2', batch, on=extra, test_commit=extra), 'input:test-commit', 'scope', 'infrastructure')
        self.refused(self.green('C2', batch, on=green), 'green:lineage')
        self.refused(self.judge('C2', 'green', red), 'green:lineage')
        merge = self.repo.commit([red, parent], batch)
        self.refused(self.judge('C2', 'green', merge), 'green:lineage')


class PublisherRules(JudgeCase):
    def test_unpublishable_content_is_refused_at_both_stages(self):
        test, batch = fixture_test('C2'), self.reference('C2', 'batch.go').encode()
        for suffix, rule in ((b'\n// caf\xc3\xa9\n', 'text'), (b'\n// \x07\n', 'text'),
                             (b'\n// ' + b'x' * 65536 + b'\n', 'object-size')):
            with self.subTest(rule=rule, suffix=suffix[:12]):
                self.refused(self.red('C2', test + suffix), f'red:{rule}')
                self.refused(self.green('C2', {'batch.go': batch + suffix}), f'green:{rule}')
        self.refused(self.red('C2', b''), 'red:object-size')
        # The publisher takes a file of up to 64 KiB, because a worker's test file can pass 8 KiB.
        verdict = self.red('C2', test + b'\n// ' + b'x' * 60000 + b'\n')
        self.assertEqual((verdict['result'], verdict['check']), ('pass', 'red:pass'), verdict)
        self.refused(self.green('C2', {'batch.go': b''}), 'green:object-size')
        self.refused(self.red('C2', test + b'\nvar  _ = 1\n'), 'red:format')
        self.refused(self.red('C2', test + b'\nfunc {\n'), 'red:syntax')

    def test_unpublishable_message_is_refused_at_both_stages(self):
        parent, red, _ = CHAIN.beads['C2']
        for message, rule in (('Caf\u00e9', 'text'), ('x' * 65536, 'object-size')):
            with self.subTest(rule):
                commit = self.repo.commit([parent], {'catalog_c2_test.go': fixture_test('C2')}, message)
                self.refused(self.judge('C2', 'red', commit), f'red:{rule}')
                self.refused(self.green('C2', {'batch.go': self.reference('C2', 'batch.go').encode()}, message=message),
                             f'green:{rule}')

    def test_non_regular_files_are_refused_at_both_stages(self):
        parent, red, _ = CHAIN.beads['C2']
        for mode in ('100755', '120000'):
            with self.subTest(mode):
                commit = self.repo.commit([parent], {'catalog_c2_test.go': b'main_test.go'}, modes={'catalog_c2_test.go': mode})
                self.refused(self.judge('C2', 'red', commit), 'red:file-mode')
                self.refused(self.green('C2', {'batch.go': b'main.go'}, modes={'batch.go': mode}), 'green:file-mode')
        tree = self.repo.git('ls-tree', red) + f'\n160000 commit {parent}\tbatch.go\n'
        tree = self.repo.git('mktree', data=tree.encode())
        commit = self.repo.git('commit-tree', tree, '-p', red, data=b'Submodule\n')
        self.refused(self.judge('C2', 'green', commit), 'green:file-mode')

    def test_limits_match_the_publisher(self):
        # The judge keeps its own copies, so that it needs nothing from the publisher to run.
        source = inspect.getsource(publisher)
        self.assertEqual(bead_judge.OBJECT_LIMIT, publisher.TEXT_LIMIT)
        self.assertIn(f"re.search(rb'{bead_judge.UNPUBLISHABLE.pattern.decode()}', raw)", source)
        self.assertIn(f' -timeout={bead_judge.SUITE_TIMEOUT} ', publisher.INTEGRATE)
        # The publisher's limit holds the suite's events twice: its own run and its control run.
        self.assertEqual(2 * bead_judge.SUITE_OUTPUT_LIMIT, publisher.INTEGRATION_LIMIT)
        # Whatever the publisher can accept fits in a judgement, which reads four commits in full
        # (a commit, a tree and a blob for each path) and the commit objects between them.
        largest = (4 * (2 + publisher.MAX_PATHS) + publisher.MAX_COMMITS) * publisher.TEXT_LIMIT
        self.assertLessEqual(largest, bead_judge.STORE_LIMIT)

    def test_commits_that_hold_too_much_in_all_are_refused(self):
        # Each file is within the limit. Together they would fill the judge's memory and its scratch space.
        files = {f'notes/{n:03}.txt': f'{n:03}'.encode() * 20000 for n in range(140)}
        parent = self.repo.commit([CHAIN.beads['C2'][0]], files)
        self.refused(self.red('C2', fixture_test('C2'), parent=parent), 'input:parent', 'object-size: the commits hold more than',
                     'infrastructure')
        # One file of 64 KiB, listed 200 times, is a few small objects and 12.5 MiB in every export.
        blob = self.repo.git('hash-object', '-w', '--stdin', data=b'x' * 65535 + b'\n')
        parent = self.with_tree(CHAIN.beads['C2'][0], ''.join(f'100644 blob {blob}\t{n:03}.txt\n' for n in range(200)))
        self.refused(self.red('C2', fixture_test('C2'), parent=parent), 'input:parent', 'tree-size: the files hold more than',
                     'infrastructure')

    def test_commit_is_charged_for_its_own_objects_and_not_for_its_parents(self):
        start, limit = CHAIN.beads['C2'][0], bead_judge.STORE_LIMIT

        def held(commit):
            listed = ''.join(line[:40] + '\n' for line in self.repo.git('rev-list', '--objects', commit).splitlines())
            return sum(map(int, self.repo.git('cat-file', '--batch-check=%(objectsize)', data=listed.encode()).split()))
        files = {f'notes/{n:03}.txt': f'{n:03}\n'.encode() * 15000 for n in range((limit - 8192 - held(start)) // 60000)}
        parent = self.repo.commit([start], files)
        # One more file, with the tree that lists it, the root tree and the commit, leaves the parent about 100 bytes:
        # less than any object of a commit on it.
        added = sum(int(self.repo.git('cat-file', '-s', parent + name)) for name in ('', '^{tree}', ':notes')) + len('100644 last.txt') + 21
        parent = self.repo.commit([parent], {'notes/last.txt': b'x\n' * ((limit - 100 - held(parent) - added) // 2)})
        self.assertIn(limit - held(parent), (100, 101))
        test = fixture_test('C2') + b'\n// ' + b'x' * 60000 + b'\n'
        verdict = self.red('C2', test, parent=parent)
        self.assertEqual((verdict['result'], verdict['check']), ('pass', 'red:pass'), verdict)
        # Nor does a large commit on a large parent move the charge for its own fault to nobody.
        self.refused(self.red('C2', test + b'\nvar  _ = 1\n', parent=parent), 'red:format')
        # The judge reads a commit's trees before it knows the commit's files. Alone, these hold more than the limit.
        _, red, _ = CHAIN.beads['C2']
        blob = self.repo.git('hash-object', '-w', '--stdin', data=b'x\n')
        trees = [self.repo.git('mktree', data=f'100644 blob {blob}\t{n:03}{"x" * 65000}\n'.encode()) for n in range(limit // 65000 + 1)]
        commit = self.with_tree(red, ''.join(f'040000 tree {tree}\t{n:03}\n' for n, tree in enumerate(trees)))
        self.refused(self.judge('C2', 'green', commit), 'green:object-size', 'the commits hold more than')

    def with_tree(self, parent, listing, name='notes'):
        """Commit, on the parent, its files and a directory with this listing."""
        tree = self.repo.git('mktree', data=listing.encode())
        root = self.repo.git('ls-tree', parent) + f'\n040000 tree {tree}\t{name}\n'
        return self.repo.git('commit-tree', self.repo.git('mktree', data=root.encode()), '-p', parent, data=b'Many\n')

    def test_tree_that_repeats_a_directory_is_refused(self):
        # Three small objects name 40,000 files.
        _, red, _ = CHAIN.beads['C2']
        blob = self.repo.git('hash-object', '-w', '--stdin', data=b'x\n')
        tree = self.repo.git('mktree', data=f'100644 blob {blob}\tfile\n'.encode())
        for _ in range(2):
            tree = self.repo.git('mktree', data=''.join(f'040000 tree {tree}\t{n:03}\n' for n in range(200)).encode())
        listing = self.repo.git('ls-tree', red) + f'\n040000 tree {tree}\tdeep\n'
        commit = self.repo.git('commit-tree', self.repo.git('mktree', data=listing.encode()), '-p', red, data=b'Many\n')
        self.refused(self.judge('C2', 'green', commit), 'green:tree-size')
        # So does one small tree. With the root, its files and the directory, the first commit has exactly the limit.
        rest = bead_judge.TREE_LIMIT - 2 - len(self.repo.git('ls-tree', red).splitlines())
        for count, rule in ((rest, 'scope'), (rest + 1, 'tree-size')):
            with self.subTest(files=count):
                commit = self.with_tree(red, ''.join(f'100644 blob {blob}\t{n:04}\n' for n in range(count)))
                self.refused(self.judge('C2', 'green', commit), f'green:{rule}')
        # A directory counts when it is listed, before it is read. These are too deep to read.
        for _ in range(16):
            tree = self.repo.git('mktree', data=f'040000 tree {tree}\tdeep\n'.encode())
        commit = self.with_tree(red, ''.join(f'040000 tree {tree}\t{n:04}\n' for n in range(1100)))
        self.refused(self.judge('C2', 'green', commit), 'green:tree-size')

    def test_malformed_commit_is_refused(self):
        parent, red, _ = CHAIN.beads['C2']
        raw = subprocess.run(['git', 'cat-file', 'commit', red], cwd=self.repo.path, check=True, capture_output=True,
                             env=replay.ENV).stdout
        bad = raw.replace(b' <pilot@example.invalid> ', b' pilot@example.invalid ')
        commit = self.repo.git('hash-object', '-t', 'commit', '-w', '--literally', '--stdin', data=bad)
        self.refused(self.judge('C2', 'red', commit), 'red:git-object')


class GitState(JudgeCase):  # Audit F7.
    def test_repository_state_cannot_change_what_is_judged(self):
        with tempfile.TemporaryDirectory() as temp:
            clone = Path(temp) / 'clone.git'
            parent, red, green = CHAIN.beads['C2']
            bad = self.repo.commit([red], {'batch.go': b'package main\n'}, 'No implementation')
            shutil.copytree(self.repo.path, clone)
            hostile = Repository.__new__(Repository)
            hostile.path = clone
            hostile.git('replace', bad, green)
            hostile.git('replace', '-f', hostile.git('rev-parse', f'{red}:catalog_c2_test.go'),
                        hostile.git('rev-parse', f'{red}:main_test.go'))
            (clone / 'info').mkdir(exist_ok=True)
            (clone / 'info/attributes').write_text('*_test.go export-ignore\n*.go text eol=crlf filter=bad ident\n')
            (clone / 'info/grafts').write_text(f'{green} {parent}\n{red}\n')
            marker = Path(temp) / 'ran'
            script = f'#!/bin/sh\ntouch {marker}\n'
            (clone / 'hooks').mkdir(exist_ok=True)
            for hook in ('post-checkout', 'post-merge', 'post-index-change', 'reference-transaction'):
                (clone / 'hooks' / hook).write_text(script)
                (clone / 'hooks' / hook).chmod(0o755)
            for key, value in (('core.fsmonitor', f'touch {marker}'), ('core.attributesFile', str(clone / 'info/attributes')),
                               ('filter.bad.smudge', f'touch {marker}'), ('core.sshCommand', f'touch {marker}'),
                               ('extensions.partialClone', 'origin'), ('remote.origin.url', f'ext::sh -c "touch% {marker}"'),
                               ('protocol.ext.allow', 'always')):
                hostile.git('config', key, value)
            user = Path(temp) / 'home'
            user.mkdir()
            (user / '.gitconfig').write_text(f'[core]\n\tattributesFile = {clone}/info/attributes\n')
            marker.unlink(missing_ok=True)
            with mock.patch.dict(os.environ, HOME=str(user), GIT_DIR='/nonexistent', GIT_ATTR_SOURCE=bad):
                self.refused(self.judge('C2', 'green', bad, git_dir=clone), 'green:build')
                self.assertEqual(self.judge('C2', 'green', green, git_dir=clone)['result'], 'pass')
                self.assertEqual(self.judge('C2', 'red', red, git_dir=clone)['result'], 'pass')
                self.refused(self.judge('C2', 'red', 'f' * 40, git_dir=clone), 'input:git', result='infrastructure')
            self.assertFalse(marker.exists())

    def test_damaged_object_is_infrastructure(self):
        with tempfile.TemporaryDirectory() as temp:
            clone = Path(temp) / 'clone.git'
            shutil.copytree(self.repo.path, clone)
            _, red, _ = CHAIN.beads['C2']
            blob = self.repo.git('rev-parse', f'{red}:catalog_c2_test.go')
            other = self.repo.git('rev-parse', f'{red}:main.go')
            path = clone / 'objects' / blob[:2] / blob[2:]
            path.chmod(0o644)
            path.write_bytes((clone / 'objects' / other[:2] / other[2:]).read_bytes())
            self.refused(self.judge('C2', 'red', red, git_dir=clone), 'input:git', result='infrastructure')
            path.unlink()
            self.refused(self.judge('C2', 'red', red, git_dir=clone), 'input:git', result='infrastructure')


class Inputs(JudgeCase):
    def plan(self, change):
        return changed_plan(self, change)

    def infrastructure(self, check, reason=None, bead='C2', **kwargs):
        self.refused(self.judge(bead, 'red', CHAIN.beads['C2'][1], **kwargs), check, reason, 'infrastructure')

    def test_missing_and_empty_inputs_never_pass(self):
        empty = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (empty / 'plan.json').touch()
        self.infrastructure('input:plan', plan=empty / 'plan.json')
        self.infrastructure('input:plan', plan=empty / 'absent.json')
        self.infrastructure('input:git', git_dir=empty)
        self.infrastructure('input:bead', bead='C9')
        self.infrastructure('input:bead', bead='')
        self.infrastructure('input:plan', plan=self.plan(lambda plan: plan.update(beads=[])))
        self.infrastructure('input:plan', plan=self.plan(lambda plan: plan.update(schema=1)))
        self.infrastructure('input:arguments', parent='')
        self.refused(self.judge('C2', 'red', ''), 'input:arguments', result='infrastructure')
        self.refused(self.judge('C2', 'red', 'HEAD'), 'input:arguments', result='infrastructure')
        self.infrastructure('input:arguments', test_commit=CHAIN.beads['C2'][1])

    def test_plan_cannot_grant_a_protected_path(self):  # Audit F5 at run time.
        for path in ('main_test.go', 'go.mod', 'city/city.go'):
            def change(plan, path=path):
                plan['beads'][1]['files'].append({'path': path, 'action': 'modify'})
            with self.subTest(path):
                self.infrastructure('input:plan', 'protected path', plan=self.plan(change))

    def test_catalog_bead_cannot_declare_a_base_symbol_again(self):
        # Accepted tests call run as the base declares it and no worker may change them, so a new shape never builds.
        for name, declaration in (('extra-argument', 'func run(args []string, input io.Reader, out, errOut io.Writer) int'),
                                  ('same-shape', 'func run(args []string, out, errOut io.Writer) int')):
            def change(plan, declaration=declaration):
                plan['beads'][4]['produces'].append({'package': '.', 'declaration': declaration})
            with self.subTest(name):
                self.infrastructure('input:plan', "C5: produced symbol 'run' is already declared in 'main.go'; a Catalog",
                                    plan=self.plan(change))

    def test_catalog_bead_shapes_the_judge_cannot_judge_are_plan_faults(self):
        # Preflight decides, so no commit is read and nobody is charged. Its own tests cover every shape.
        def produce(declaration, missing=()):
            def change(plan):
                plan['beads'][1]['produces'].append({'package': '.', 'declaration': declaration})
                plan['beads'][1]['red']['missing_symbols'] += missing
            return self.plan(change)
        for name, plan, reason in (
            ('init', produce('func init()'), "C2: produces cannot declare 'init'"),
            ('computed-constant', produce('const MaxRecordSize = 1 << 20', ['MaxRecordSize']), 'C2: the bead judge can write no zero value'),
            ('unlisted-symbol', produce('type Tally struct{}'), "C2: red.missing_symbols must list every new produced symbol or none, and it omits 'Tally'"),
            ('accent-in-a-test-name', self.plan(lambda plan: plan['beads'][1]['red'].update(tests=['TestCaf\u00e9'])),
             'is not printable ASCII without spaces, as a Catalog path, test name or produced name must be'),
            ('typed-constant', produce('const Width int = 4', ['Width']), 'C2: the bead judge cannot tell the typed constant'),
            # C1 passed both stages under this plan, and then no C2 commit could: its parent held the name.
            ('test-name-of-an-earlier-bead', produce('type TestCatalogC1 struct{}', ['TestCatalogC1']),
             "C2: produces cannot declare 'TestCatalogC1', which is the name of a planned test"),
        ):
            with self.subTest(name):
                self.infrastructure('input:plan', reason, plan=plan)

    def test_preflight_refuses_exactly_the_values_the_judge_cannot_stub(self):
        # One Go program decides for preflight and another writes the judge's stubs. They must agree.
        literal = ('var Limit int = size()', 'var Limit int', 'const Label = "tally"', 'const Enabled = true', 'var Strict = !false',
                   'const Floor = -(1)', 'var Offset = +2.5', "const Mark = 'x'", 'const Unit = 2i', 'var a, b = 1, "x"',
                   'const Ceiling uint64 = 8', 'type Tally struct{}', 'func Count() int')
        computed = ('const Size = 1 << 20', 'const Ceiling uint64 = 1 << 3', 'var errStream = errors.New("x")',
                    'const (\n\tFirst = iota\n\tSecond\n)', 'const (\n\tFirst = 0\n\tSecond\n)', 'var a, b = 1, other',
                    'var Empty = nil', 'var Mask = ^1', 'var Table = []int{1}', 'const Twice = (2 * 1)', 'var Size = len("x")')
        found = bead_judge.preflight.parse_go({item: {'Declaration': item} for item in literal + computed})
        self.assertEqual([item for item in found if found[item].get('unstubbable')], list(computed))
        gosource = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'gosource'
        environment = {**os.environ, 'GO111MODULE': 'off'}
        subprocess.run(['go', 'build', '-o', gosource, JUDGE.with_name('gosource.go')], check=True, env=environment)
        for item in literal + computed:
            request = {'package': 'main', 'declarations': [item], 'known': {}, 'sources': []}
            stub = subprocess.run([gosource, 'stubs'], input=json.dumps(request), capture_output=True, text=True, env=environment)
            with self.subTest(item):
                self.assertEqual((stub.returncode, 'no zero value' in stub.stderr), (1, True) if item in computed else (0, False),
                                 stub.stderr)

    def test_wrong_parent_is_infrastructure(self):
        unrelated = self.repo.commit([], {'main.go': b'package main\n'}, 'Unrelated')
        self.infrastructure('input:parent', parent=unrelated)
        blob = self.repo.git('rev-parse', f'{SEED}:main.go')
        self.infrastructure('input:git', parent=blob)
        # Six beads put at most ten commits between the base and a parent.
        tip = SEED
        for number in range(11):
            tip = self.repo.commit([tip], {}, f'Step {number}')
        self.infrastructure('input:parent', 'short linear chain', parent=tip)

    def test_broken_parent_suite_is_infrastructure(self):
        broken = self.repo.commit([SEED], {'main.go': (ROOT / 'pilot/main.go').read_bytes().replace(b'return 2', b'return 3')})
        self.refused(self.red('C2', fixture_test('C2'), parent=broken), 'red:parent-suite', result='infrastructure')
        # Too much output is the worker's fault only when the judged commit prints it.
        noise = '\nfunc init() {\n\tfor range 9000 {\n\t\tos.Stdout.WriteString("a line of about forty characters here\\n")\n\t}\n}\n'
        noisy = self.repo.commit([SEED], {'main.go': (ROOT / 'pilot/main.go').read_bytes() + noise.encode()})
        self.refused(self.red('C2', fixture_test('C2'), parent=noisy), 'red:parent-suite', 'bytes', 'infrastructure')

    def test_plan_that_cannot_be_stubbed_is_infrastructure(self):
        def change(plan):
            for bead in plan['beads']:
                for item in bead['produces'] + bead['consumes']:
                    if 'readRecords' in item['declaration']:
                        item['declaration'] = 'func readRecords(input nowhere.Reader) ([]string, error)'
        self.infrastructure('infra:gosource', plan=self.plan(change))

        def unknown_type(plan):
            for bead in plan['beads']:
                for item in bead['produces'] + bead['consumes']:
                    item['declaration'] = item['declaration'].replace('readRecords(input io.Reader)', 'readRecords(input Reader)')
        self.infrastructure('input:plan', 'do not compile', plan=self.plan(unknown_type))

    def test_parser_runs_inside_the_judges_runner(self):
        # preflight's own subprocess call has no judgement deadline and stops no process group.
        outside = AssertionError('the parser ran outside the runner')
        with mock.patch.object(bead_judge.preflight.subprocess, 'run', side_effect=outside):
            for stage, commit in zip(('red', 'green'), CHAIN.beads['C3'][1:]):
                with self.subTest(stage):
                    self.assertEqual(self.judge('C3', stage, commit)['result'], 'pass')
        # A parser that fails is a machine fault, and one that is too slow is stopped by the judgement's deadline.
        original = bead_judge.run

        def fake(command, **kwargs):
            return (-9, b'', b'') if command[1:2] == ['run'] else original(command, **kwargs)
        with mock.patch.object(bead_judge, 'run', side_effect=fake):
            self.infrastructure('infra:gosource', 'signal 9 killed go')

    def test_judgement_has_one_deadline(self):
        with mock.patch.object(bead_judge, 'JUDGEMENT_SECONDS', 2):
            verdict = self.judge('C2', 'red', CHAIN.beads['C2'][1])
        self.refused(verdict, 'infra:deadline', result='infrastructure')
        self.assertLess(verdict['seconds'], 10)

    def test_unexpected_error_is_infrastructure(self):
        with mock.patch.object(bead_judge.Judge, 'red', side_effect=ZeroDivisionError('bug')):
            self.infrastructure('infra:error', 'ZeroDivisionError')

    def test_failing_machine_is_infrastructure(self):
        # Every go command of one kind fails, for the parent as for the commit, whatever it prints.
        red = CHAIN.beads['C2'][1]
        original = bead_judge.run
        full = b'write /tmp/x: no space left on device\n'
        for name, flag, result, check in (
            ('suite-cannot-build', '-json', (1, b'{"Action":"build-fail"}\n', full), 'red:parent-suite'),
            ('suite-runs-nothing', '-json', (1, b'', b'exit status 1\n'), 'red:parent-suite'),
            ('compile-looks-like-source', '-gcflags=-e', (1, b'', b'# catalog\n./main.go:1:1: syntax error\n'), 'infra:build'),
            ('compile-killed', '-gcflags=-e', (-9, b'', b''), 'infra:build'),
        ):
            def fake(command, flag=flag, result=result, **kwargs):
                return result if flag in command else original(command, **kwargs)
            with self.subTest(name), mock.patch.object(bead_judge, 'run', side_effect=fake):
                self.refused(self.judge('C2', 'red', red), check, result='infrastructure')


class Command(JudgeCase):
    def command(self, *extra, stage='green', bead='C2', commit=None, env=None):
        parent, red, green = CHAIN.beads[bead]
        test = ['--test-commit', red] if stage == 'green' else []
        commit = commit or (green if stage == 'green' else red)
        return [sys.executable, '-I', str(JUDGE), '--git-dir', str(self.repo.path), '--plan', str(PLAN), '--bead', bead,
                '--stage', stage, '--parent', parent, *test, '--commit', commit, *extra]

    def test_exit_status_and_verdict(self):
        env = {**os.environ, 'GOFLAGS': '-run=NoSuchTest', 'GIT_DIR': '/nonexistent', 'GOCACHE': '/nonexistent'}
        bad = self.repo.commit([CHAIN.beads['C2'][1]], {'batch.go': b'package main\n'}, 'No implementation')
        for args, status, result in ((self.command('--seed', '3'), 0, 'pass'), (self.command(commit=bad), 10, 'quality'),
                                     (self.command(commit='f' * 40), 3, 'infrastructure'),
                                     (self.command('--unknown'), 3, 'infrastructure'),
                                     (self.command('--help'), 3, 'infrastructure'),
                                     ([sys.executable, '-I', str(JUDGE)], 3, 'infrastructure')):
            with self.subTest(result), tempfile.TemporaryDirectory() as temp:
                done = subprocess.run(args, env={**env, 'TMPDIR': temp}, capture_output=True, text=True, check=False)
                verdict = json.loads(done.stdout)
                self.assertEqual((done.returncode, verdict['result'], done.stderr), (status, result, ''), verdict)
                self.assertEqual(os.listdir(temp), [])
                if status == 0:
                    self.assertEqual((verdict['seed'], verdict['stage'], verdict['bead']), (3, 'green', 'C2'))
                    self.assertRegex(verdict['plan_sha256'], '^[0-9a-f]{64}$')

    def test_stray_module_file_above_the_scratch_directory_is_ignored(self):
        # Workers and gates share a temporary directory, and Go would read this file for the helper build.
        # Its name may hold a space, where Go would split the command that runs each test binary.
        with tempfile.TemporaryDirectory(prefix='with space ') as temp:
            Path(temp, 'go.mod').write_text('module stray\n\ngo 1.99\n')
            done = subprocess.run(self.command(stage='red', bead='C1'), env={**os.environ, 'TMPDIR': temp},
                                  capture_output=True, text=True, check=False)
            self.assertEqual((done.returncode, json.loads(done.stdout)['check']), (0, 'red:pass'), done.stdout)

    def test_linux_judge_that_cannot_adopt_orphans_judges_nothing(self):
        # A detached process of the commit's would outlive the verdict. Elsewhere the judge has never adopted any.
        refused = mock.Mock(prctl=mock.Mock(return_value=-1))
        for platform, check in (('linux', 'infra:orphans'), ('darwin', 'input:git')):
            with (self.subTest(platform), mock.patch.object(bead_judge.sys, 'platform', platform),
                  mock.patch.object(bead_judge.ctypes, 'CDLL', return_value=refused), mock.patch.dict(os.environ),
                  mock.patch.object(bead_judge.signal, 'signal'), mock.patch('builtins.print') as printed,
                  mock.patch.object(bead_judge, 'judge', side_effect=bead_judge.Infrastructure('input:git', 'reached'))):
                self.assertEqual(bead_judge.main(self.command()[3:]), 3)
                self.assertEqual(json.loads(printed.call_args.args[0])['check'], check)

    def test_stop_signal_leaves_no_verdict_of_quality(self):
        with tempfile.TemporaryDirectory() as temp:
            child = subprocess.Popen(self.command(), env={**os.environ, 'TMPDIR': temp}, stdout=subprocess.PIPE, text=True)
            time.sleep(2)
            child.send_signal(signal.SIGTERM)
            out, _ = child.communicate(timeout=20)
            self.assertEqual((child.returncode, json.loads(out)['check']), (3, 'infra:interrupted'))
            self.assertEqual(os.listdir(temp), [])


class Stockroom(JudgeCase):
    """Plans for benchmark/stockroom. D1 changes one command, D7 has three beads in three packages, and D8 has four."""

    @classmethod
    def setUpClass(cls):
        temp = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.chains = {task: StockroomChain(temp / f'{task}.git', task) for task in ('D1', 'D7', 'D8')}

    def setUp(self):
        self.d1 = self.chains['D1']
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def judge(self, stage, commit, *, chain=None, bead='B1', parent=None, test_commit=None, plan=None, spec=None):
        chain = chain or self.d1
        accepted = chain.beads.get(bead, (parent, test_commit))
        if stage == 'green':
            test_commit = test_commit or accepted[1]
        request = argparse.Namespace(git_dir=chain.repo.path, plan=plan or chain.plan, spec=spec or chain.spec, bead=bead,
                                     stage=stage, parent=parent or accepted[0], test_commit=test_commit, commit=commit, seed=7)
        with tempfile.TemporaryDirectory() as work:
            verdict = bead_judge.judge(request, work, CACHE)
        SECONDS.append((verdict['seconds'], bead, stage, verdict['check']))
        return verdict

    def infrastructure(self, verdict, check, reason):
        self.refused(verdict, check, reason, 'infrastructure')

    def plan(self, change=lambda plan: None, spec=None, **fields):
        """Write a changed D1 plan. spec holds the bytes it was written for."""
        plan = json.loads(self.d1.plan.read_text())
        change(plan['beads'][0])
        if spec is not None:
            plan['spec_sha256'] = hashlib.sha256(spec).hexdigest()
        plan.update(fields)
        path = Path(tempfile.mkdtemp(dir=self.temp)) / 'plan.json'
        path.write_text(json.dumps(plan))
        return path

    def green(self, old, new, path='internal/cli/cli.go'):
        """Judge D1's reference with one edit."""
        parent, red, green = self.d1.beads['B1']
        changes = {name: self.d1.repo.read(green, name) for name in ('internal/cli/args.go', 'internal/cli/cli.go')}
        changes[path] = edit(changes[path].decode(), old, new).encode()
        return self.judge('green', self.d1.repo.commit([red], changes))

    def test_reference_chains_pass_red_and_green(self):
        for task, chain in self.chains.items():
            for bead, (_, red, green) in chain.beads.items():
                with self.subTest(task=task, bead=bead):
                    verdict = self.judge('red', red, chain=chain, bead=bead)
                    self.assertEqual((verdict['result'], verdict['check']), ('pass', 'red:pass'), verdict)
                    self.assertNotIn('commands', verdict)
                    verdict = self.judge('green', green, chain=chain, bead=bead)
                    self.assertEqual((verdict['result'], verdict['check']), ('pass', 'green:pass'), verdict)
                    self.assertEqual(verdict['commands'], {'set': 'stockroom-v1', 'compared': 44, 'complete': True})

    def test_the_beads_add_up_to_the_reference(self):
        for task, chain in self.chains.items():
            with self.subTest(task):
                seed, solution = reference_files(task)
                plan = {bead['id']: bead for bead in json.loads(chain.plan.read_text())['beads']}
                files, tests = dict(seed), {}
                for bead, (red, green) in reference_beads(task).items():
                    self.assertEqual((list(red), list(green)), (
                        plan[bead]['test_files'], [entry['path'] for entry in plan[bead]['files']]), bead)
                    self.assertFalse(green.items() <= files.items(), f'{bead} changes nothing')
                    tests.update(red)
                    files.update(green)
                # No bead may delete a file. Everything else is the reference, byte for byte.
                deleted = sorted(seed.keys() - solution.keys())
                self.assertEqual(deleted, ['internal/cli/load.go'] if task == 'D7' else [])
                self.assertEqual(files, {**solution, **{path: package_clause(path) for path in deleted}})
                tip = list(chain.beads.values())[-1][2]
                names = chain.repo.git('ls-tree', '-r', '--name-only', tip).splitlines()
                self.assertEqual({name: chain.repo.read(tip, name) for name in names}, {**files, **tests})

    def test_a_fault_that_only_an_earlier_beads_test_sees_is_refused(self):
        # The fault of the D8 rehearsal: B3 reuses Abort for a failed COMMIT, which loses the diagnostic of B2.
        chain = self.chains['D8']
        _, red, green = chain.beads['B3']
        path = 'internal/ledger/ledger.go'
        code = edit(chain.repo.read(green, path).decode(), COMMIT_ROLLS_BACK, COMMIT_SAYS_NOTHING)
        self.refused(self.judge('green', chain.repo.commit([red], {path: code.encode()}), chain=chain, bead='B3'),
                     'green:test:TestCommitBlock', '^failed: TestCommitBlock$')

    def test_totals_planned_as_an_empty_struct_must_be_a_struct(self):
        # D7 plans type Totals struct{}, and its third bead uses the type. Every version here passes the accepted test.
        chain = self.chains['D7']
        _, red, green = chain.beads['B1']
        path, groups = 'internal/query/report.go', 'map[reportKey]*reportGroup'
        reference = chain.repo.read(green, path).decode()

        def judge(declaration, value, index):
            code = edit(reference, f'type Totals struct {{\n\tindex {groups}\n}}', declaration)
            code = edit(code, f'&Totals{{index: {groups}{{}}}}', value).replace('t.index', index)
            code = subprocess.run(['gofmt'], input=code.encode(), check=True, capture_output=True).stdout
            return self.judge('green', chain.repo.commit([red], {path: code}), chain=chain)
        for name, container, value, index in (
            ('map', groups, '{}', ''),
            ('slice', f'[]{groups}', '{{}}', '[0]'),
            ('array', f'[1]{groups}', '{{}}', '[0]'),
        ):
            with self.subTest(name):
                self.refused(judge(f'type Totals {container}', f'&Totals{value}', f'(*t){index}'), 'green:produces',
                             detail='^Totals is planned as a struct')
            with self.subTest(f'struct-that-holds-the-{name}'):
                verdict = judge(f'type Totals struct {{\n\tindex {container}\n}}',
                                f'&Totals{{index: {container}{value}}}', f't.index{index}')
                self.assertEqual(verdict['check'], 'green:pass', verdict)

    def test_every_dev_reference_keeps_the_fixed_commands(self):
        calls = bead_judge.STOCKROOM_CALLS
        self.assertEqual((len(calls), len(set(calls))), (44, 44))
        tasks = sorted(path.parent.name for path in DEV.glob('*/reference.patch'))
        self.assertEqual(tasks, [f'D{number}' for number in range(1, 10)])
        environment = {'PATH': os.environ['PATH'], 'HOME': str(self.temp), 'GOCACHE': str(CACHE)}

        def answers(name, patches):
            admit.make_tree(self.temp / name, patches)
            program = self.temp / f'{name}-program'
            subprocess.run(['go', 'build', '-trimpath', '-o', program, '.'], cwd=self.temp / name, check=True,
                           env={**os.environ, 'GOCACHE': str(CACHE)})
            return [bead_judge.run([str(program), *args], cwd=self.temp, env=environment, seconds=5, stdin=stdin,
                                   hold_stdin=held) for args, stdin, held in calls]
        for task in tasks:
            seed = [path for path in [DEV / task / 'seed.patch'] if path.exists()]
            with self.subTest(task):
                before = answers(f'{task}-seed', seed)
                self.assertEqual(before, answers(f'{task}-solved', [*seed, DEV / task / 'reference.patch']))
                # The log gives no diagnostic, so only a usage error and an unknown SKU have a status of their own.
                self.assertEqual([status for status, _, _ in before], [0] + 31 * [2] + 5 * [0] + [3] + 6 * [0])

    def test_every_dev_reference_declares_what_its_plan_says(self):
        # The part of green:produces that a later bead's pack relies on. Only D1, D7 and D8 have a judged chain here.
        missing = {}
        for task in sorted(path.parent.name for path in DEV.glob('*/reference.patch')):
            seed = [path for path in [DEV / task / 'seed.patch'] if path.exists()]
            admit.make_tree(self.temp / task, [*seed, DEV / task / 'reference.patch'])
            packages = preflight.GoPackages(self.temp / task, tree_files(self.temp / task))
            for bead in json.loads((DEV / task / 'plan.json').read_text())['beads']:
                for item in bead['produces']:
                    planned = preflight.parse_go({0: {'Declaration': item['declaration']}})[0]
                    missing.setdefault(task, set()).update(packages.declares(item['package'], planned)[1])
        # D2's reference is older than its plan and has these under other names, so no judge ever accepted it for that plan.
        self.assertEqual({task: names for task, names in missing.items() if names}, {'D2': {'ParsePacks', 'Event.WrittenQty'}})
        self.assertEqual(len(missing), 5, 'the tasks whose plans name a declaration')

    def test_undeclared_command_change_is_refused(self):
        start = '\tcmd, err := parseArgs(args)\n'
        for name, code, reason, compared in (
            # No test of the seed or of D1 forbids these.
            ('accepts-help', 'if len(args) == 1 && args[0] == "--help" {\n\t\targs = []string{"help"}\n\t}', r"\['--help'\]", 2),
            ('reads-stdin', 'if len(args) == 1 && args[0] == "-h" {\n\t\tio.ReadAll(stdin)\n\t}',
             r"\['-h'\], with stdin left open", 3),
        ):
            with self.subTest(name):
                verdict = self.green(start, f'\t{code}\n{start}')
                self.refused(verdict, 'green:cli-changed', reason)
                self.assertEqual(verdict['commands'], {'set': 'stockroom-v1', 'compared': compared, 'complete': False})
        # This one needs the log. The seed's tests apply at most five events.
        verdict = self.green('render.Check(out, len(log.ledger.Applied())', 'render.Check(out, min(7, len(log.ledger.Applied()))')
        self.refused(verdict, 'green:cli-changed', r"\['check'\]", detail='applied=7')

    def test_verdict_before_the_comparison_says_that_nothing_was_compared(self):
        verdict = self.green('row.OnHand == 0', 'row.OnHand == 1')
        self.refused(verdict, 'green:test:TestBalanceNonzero')
        self.assertEqual(verdict['commands'], {'set': 'stockroom-v1', 'compared': 0, 'complete': False})
        verdict = self.judge('green', self.d1.beads['B1'][2], plan=self.temp / 'absent.json')
        self.infrastructure(verdict, 'input:plan', 'cannot read')
        self.assertEqual(verdict['commands'], {'set': None, 'compared': 0, 'complete': False})
        self.assertEqual(self.judge('green', 'HEAD')['commands'], {'set': None, 'compared': 0, 'complete': False})

    def test_parent_that_waits_for_input_is_never_skipped(self):
        # Catalog leaves such a call out, because its parent may wait for input. No fixed call of stockroom does.
        original = bead_judge.Judge.invoke

        def waits(self, program, args, stdin, held=False):
            return None if held else original(self, program, args, stdin, held)
        with mock.patch.object(bead_judge.Judge, 'invoke', waits):
            verdict = self.judge('green', self.d1.beads['B1'][2])
        self.infrastructure(verdict, 'green:cli-parent', 'did not finish')
        self.assertEqual(verdict['commands'], {'set': 'stockroom-v1', 'compared': 0, 'complete': False})

    def test_command_takes_the_spec_and_defaults_to_catalogs(self):
        parent, red, _ = self.d1.beads['B1']
        command = [sys.executable, '-I', str(JUDGE), '--git-dir', str(self.d1.repo.path), '--plan', str(self.d1.plan),
                   '--bead', 'B1', '--stage', 'red', '--parent', parent, '--commit', red]
        for arguments, status, check in ((['--spec', str(self.d1.spec)], 0, 'red:pass'), ([], 3, 'input:base')):
            with self.subTest(check):
                done = subprocess.run([*command, *arguments], capture_output=True, text=True, check=False)
                self.assertEqual((done.returncode, json.loads(done.stdout)['check']), (status, check), done.stdout)

    def test_spec_is_one_regular_file_that_the_plan_names(self):
        red, spec = self.d1.beads['B1'][1], self.temp / 'spec.md'
        content = self.d1.spec.read_bytes()
        read = bead_judge.preflight.read_spec

        def read_and_replace(path):
            data = read(path)
            path.unlink()
            os.mkfifo(path)  # Another read would wait, or find no file.
            return data
        spec.write_bytes(content)
        with mock.patch.object(bead_judge.preflight, 'read_spec', read_and_replace):
            self.assertEqual(self.judge('red', red, spec=spec)['check'], 'red:pass')
        with time_limit(60):
            verdict = self.judge('red', red, spec=spec)
        self.infrastructure(verdict, 'input:spec', 'not a regular file')
        spec.unlink()
        self.infrastructure(self.judge('red', red, spec=spec), 'input:spec', 'No such file')
        spec.symlink_to(self.d1.spec)
        self.infrastructure(self.judge('red', red, spec=spec), 'input:spec', 'symbolic links')
        spec.unlink()
        spec.write_bytes(content + b' ' * 65536)
        self.infrastructure(self.judge('red', red, spec=spec), 'input:spec', 'over 65536 bytes')
        spec.write_bytes(content.replace(b'today', b'Today', 1))
        self.infrastructure(self.judge('red', red, spec=spec), 'input:plan', 'spec_sha256 does not match')

    def test_only_catalog_and_stockroom_are_judged(self):
        repo, specs = self.d1.repo, self.temp / 'spec.md'
        catalog = {name: (ROOT / 'pilot' / name).read_bytes() for name in ('go.mod', 'main.go', 'main_test.go')}
        plain = b'# Another task\n\n- **R1.** Print a line.\n'
        titled = b'# Catalog CLI batch v1\n\n- **R1.** Print a line.\n'
        changed = {**catalog, 'main.go': catalog['main.go'] + b'\n// Changed.\n'}
        third = {**self.d1.seed, 'go.mod': b'module example.invalid/third\n\ngo 1.27.3\n', 'README.md': b'Another program.\n'}
        approved = 'Catalog spec does not match the approved version'
        other = "a run may change only Catalog or stockroom, and the base's go.mod is not stockroom's"
        for name, files, spec, reason in (
            ('catalog-base-with-another-spec', catalog, plain, approved),
            ('changed-catalog-seed', changed, titled, other),
            ('third-program', third, plain, other),
            ('stockroom-that-mentions-catalog', self.d1.seed, titled, 'must not say "catalog"'),
        ):
            with self.subTest(name):
                base = repo.commit([], files, name)
                specs.write_bytes(spec)
                self.infrastructure(self.judge('red', self.d1.beads['B1'][1], parent=base, spec=specs,
                                               plan=self.plan(spec=spec, base_commit=base)), 'input:plan', reason)

    def test_bead_shapes_the_judge_cannot_judge_are_plan_faults(self):
        # Preflight's own tests cover every shape.
        for name, change, reason in (
            ('two-red-tests', lambda bead: bead['red']['tests'].append('TestMore'), 'exactly one test function in a stockroom bead'),
            ('changed-command', lambda bead: bead.update(cli_changes=[['balance', '--nonzero']]), 'cli_changes must be empty'),
        ):
            with self.subTest(name):
                self.infrastructure(self.judge('red', self.d1.beads['B1'][1], plan=self.plan(change)), 'input:plan', reason)

    def test_only_unchanged_text_of_the_base_may_be_other_than_ascii(self):
        repo, (parent, red, green) = self.d1.repo, self.d1.beads['B1']
        readme = self.d1.seed['README.md']
        self.assertFalse(readme.isascii())
        test = 'internal/cli/nonzero_test.go'
        self.refused(self.judge('red', repo.commit([parent], {test: repo.read(red, test) + b'\n// caf\xc3\xa9\n'})), 'red:text', test)
        solution = {path: repo.read(green, path) for path in ('internal/cli/args.go', 'internal/cli/cli.go')}

        def declare(*paths):
            return self.plan(lambda bead: bead.update(files=bead['files'][:2] + [
                {'path': path, 'action': 'modify' if path in self.d1.seed else 'create'} for path in paths]))
        for name, plan, changes, refused in (
            ('go-file', None, {'internal/cli/cli.go': solution['internal/cli/cli.go'] + b'\n// caf\xc3\xa9\n'}, 'cli.go'),
            ('changed-text', declare('README.md'), {'README.md': readme + b'One more line.\n'}, 'README.md'),
            ('copied-text', declare('NOTES.md'), {'NOTES.md': readme}, 'NOTES.md'),
            ('control-character', declare('NOTES.md'), {'NOTES.md': b'bell \x07\n'}, 'NOTES.md'),
            ('ascii-text', declare('README.md'), {'README.md': b'Plain text.\n'}, None),
        ):
            with self.subTest(name):
                verdict = self.judge('green', repo.commit([red], {**solution, **changes}), plan=plan)
                if refused:
                    self.refused(verdict, 'green:text', refused)
                else:
                    self.assertEqual(verdict['result'], 'pass', verdict)

    def test_text_of_the_base_has_no_control_characters(self):
        repo, test = self.d1.repo, 'internal/cli/nonzero_test.go'
        for name, path, content, reason in (
            ('dash', 'NOTES.md', b'one \xe2\x80\x94 two\n', None),
            ('bell', 'NOTES.md', b'one \x07 two\n', "text: 'NOTES.md'"),
            ('c1-control', 'NOTES.md', b'one \xc2\x85 two\n', "text: 'NOTES.md'"),
            ('bidirectional-override', 'NOTES.md', b'one \xe2\x80\xae two\n', "text: 'NOTES.md'"),
            ('not-utf-8', 'NOTES.md', b'one \x97 two\n', "text: 'NOTES.md'"),
            ('go-file', 'internal/cli/notes.go', b'package cli\n\n// one \xe2\x80\x94 two\n', "text: 'internal/cli/notes.go'"),
        ):
            with self.subTest(name):
                base = repo.commit([], {**self.d1.seed, path: content}, 'seed')
                red = repo.commit([base], {test: repo.read(self.d1.beads['B1'][1], test)})
                verdict = self.judge('red', red, parent=base, plan=self.plan(base_commit=base))
                if reason:
                    self.infrastructure(verdict, 'input:base', reason)
                else:
                    self.assertEqual(verdict['result'], 'pass', verdict)

    def test_catalog_run_keeps_its_ascii_rule(self):
        # The approved spec is accepted on another base, and that base must stay plain ASCII.
        seed = {name: (ROOT / 'pilot' / name).read_bytes() for name in ('go.mod', 'main.go', 'main_test.go')}
        for text, check in ((b'one - two\n', 'red:pass'), (b'one \xe2\x80\x94 two\n', 'input:base')):
            with self.subTest(check):
                base = self.d1.repo.commit([], {**seed, 'README.md': text})
                red = self.d1.repo.commit([base], {'catalog_c1_test.go': fixture_test('C1')})
                plan = self.temp / 'catalog.json'
                plan.write_text(json.dumps({**json.loads(PLAN.read_text()), 'base_commit': base}))
                verdict = self.judge('red', red, bead='C1', parent=base, plan=plan, spec=CATALOG_SPEC)
                self.assertEqual(verdict['check'], check, verdict)


class Processes(unittest.TestCase):
    def run_shell(self, script, **kwargs):
        return bead_judge.run(['/bin/sh', '-c', script], cwd=tempfile.gettempdir(), env={'PATH': os.defpath}, **kwargs)

    def test_leftover_process_cannot_hold_a_command_open(self):
        started = time.monotonic()
        self.assertEqual(self.run_shell('sleep 30 & echo done', seconds=20), (0, b'done\n', b''))
        self.assertLess(time.monotonic() - started, 10)

    def test_stdin_can_stay_open(self):
        self.assertEqual(self.run_shell('cat', seconds=5, stdin=b'a\n'), (0, b'a\n', b''))
        self.assertEqual(self.run_shell('read line; echo "$line"', seconds=5, stdin=b'a\n', hold_stdin=True), (0, b'a\n', b''))
        with self.assertRaises(bead_judge.TimedOut):
            self.run_shell('cat', seconds=1, stdin=b'a\n', hold_stdin=True)

    def test_tool_end_is_classified_by_status_and_stated_reason(self):
        def tool(script, **kwargs):
            return bead_judge.run_tool(['/bin/sh', '-c', script], check='infra:tool', cwd=tempfile.gettempdir(),
                                       env={'PATH': os.defpath}, seconds=5, **kwargs)
        self.assertEqual(tool('echo out; echo err >&2'), (True, b'out\n'))
        self.assertEqual(tool('echo out; echo err >&2; exit 1', refusals=(1,)), (False, 'out\nerr\n'))
        for name, script, reason in (('silent-refusal', 'exit 1', 'sh exited 1 and said nothing'),
                                     ('blank-refusal', 'echo; exit 1', 'sh exited 1 and said nothing'),
                                     ('other-status', 'echo err >&2; exit 2', 'sh exited 2'),
                                     ('signal', 'echo err >&2; kill -9 $$', 'signal 9 killed sh'),
                                     ('silent-signal', 'kill -9 $$', 'signal 9 killed sh and said nothing')):
            with self.subTest(name), self.assertRaises(bead_judge.Infrastructure) as caught:
                tool(script, refusals=(1,))
            self.assertEqual((caught.exception.check, caught.exception.reason), ('infra:tool', reason))
        with self.assertRaises(bead_judge.Infrastructure):
            tool('echo err >&2; exit 1')

    def test_no_command_outlasts_the_deadline(self):
        for until in (time.monotonic() + 0.5, time.monotonic() - 1):
            started = time.monotonic()
            with self.assertRaises(bead_judge.Deadline) as caught:
                self.run_shell('sleep 20', seconds=20, until=until)
            self.assertEqual((caught.exception.check, caught.exception.result), ('infra:deadline', 'infrastructure'))
            self.assertLess(time.monotonic() - started, 5)


class GeneratedCalls(unittest.TestCase):
    BEADS = [{'cli_changes': []}, {'cli_changes': [['--batch']]}, {'cli_changes': [['--help']]}]
    # Worked out here, not read from the judge: both ends of each range and the character outside each end.
    EDGES = sorted({chr(ord(end) + step) for low, high in ('09', 'AZ', 'az')
                    for end, step in ((low, -1), (low, 0), (high, 0), (high, 1))} | {'-', ' '})

    def calls(self, seed, bead=0):
        return list(bead_judge.invocations(self.BEADS, self.BEADS[bead], bead_judge.random.Random(seed)))

    def test_codes_one_character_from_a_valid_one(self):
        edges = bead_judge.CODE_EDGES
        self.assertEqual(sorted(edges), self.EDGES)
        self.assertEqual(len(edges), 14)
        near = list(bead_judge.near_codes('QW-456'))
        self.assertEqual(len(near), 6 * (len(edges) + 2))
        for index in range(6):
            for item in ('QW-456'[:index] + 'QW-456'[index + 1:], 'QW-456'[:index] + 'QW-456'[index] + 'QW-456'[index:],
                         *('QW-456'[:index] + edge + 'QW-456'[index + 1:] for edge in edges)):
                self.assertIn(item, near)

    def test_validator_wrong_at_one_position_answers_one_call_differently(self):
        # The class the README states: a validator that judges each position alone and is wrong about one
        # edge character there, or about the length by one character.
        classes = ['[A-Z]', '[A-Z]', '-', '[0-9]', '[0-9]', '[0-9]']
        right = re.compile(''.join(classes))
        wrong = {}
        for index, good in enumerate(classes):
            def others(change):
                return re.compile(''.join(classes[:index] + [change] + classes[index + 1:]))
            for edge in self.EDGES:
                if re.fullmatch(good, edge):  # A valid character that is refused.
                    wrong[f'{index} refuses {edge!r}'] = others(f'(?!{re.escape(edge)}){good}')
                else:
                    wrong[f'{index} accepts {edge!r}'] = others(f'(?:{good}|{re.escape(edge)})')
            wrong[f'{index} unchecked'] = others('.')
            wrong[f'{index} optional'] = others(f'{good}?')
            wrong[f'{index} twice'] = others(f'{good}{{1,2}}')
        self.assertEqual(len(wrong), 6 * (14 + 3))
        for seed in range(50):
            codes = {args[0] for args, _, _ in self.calls(seed) if len(args) == 1}
            for name, validator in wrong.items():
                with self.subTest(name, seed=seed):
                    self.assertTrue(any(bool(validator.fullmatch(code)) != bool(right.fullmatch(code)) for code in codes))

    def test_seed_repeats_the_calls(self):
        for bead in range(3):
            self.assertEqual(self.calls(5, bead), self.calls(5, bead))
            self.assertNotEqual(self.calls(5, bead), self.calls(6, bead))
        # A declared argument list is never compared.
        self.assertIn(('--batch',), [args for args, _, _ in self.calls(5)])
        self.assertNotIn(('--batch',), [args for args, _, _ in self.calls(5, 1)])


class ModuleContents(unittest.TestCase):
    def test_module_holds_no_reference_solution(self):
        text = '\n'.join(path.read_text() for path in (ROOT / 'infra/bead_judge').iterdir() if path.is_file())
        self.assertNotIn('infra/tests', '\n'.join(line for line in text.splitlines() if 'import' in line))
        solutions = set()
        for path in [*BATCH.rglob('*.fixture'), *(ROOT / 'infra/tests/catalog-c1').glob('*.fixture')]:
            solutions.update(line.strip() for line in path.read_text().splitlines() if len(line.strip()) > 30)
        self.assertGreater(len(solutions), 50)
        self.assertEqual([line for line in solutions if line in text], [])


@unittest.skipUnless(os.getenv('BEAD_JUDGE_DOCKER') == '1', 'opt-in Docker canaries')
class PinnedImage(JudgeCase):
    def judge_in_container(self, bead, stage, commit, wrapper=None, chain=None):
        """Run the documented host command: no network, no capabilities, read-only inputs.

        chain is a StockroomChain; without one, bead is a Catalog bead and the judge gets no spec.

        wrapper is a shell script that runs the same command as "$@", so that the judge is not the
        container's first process and its exit stops nothing.
        """
        parent, red, _ = (chain or CHAIN).beads[bead]
        plan = ['--plan', '/judge/planner/catalog-batch-v2.json']
        mounts = [(self.repo.path, '/repo.git')]
        if chain:
            plan = ['--plan', '/plan.json', '--spec', '/spec.md']
            mounts = [(chain.repo.path, '/repo.git'), (chain.plan, '/plan.json'), (chain.spec, '/spec.md')]
        name = f'gascity-bead-judge-{uuid.uuid4().hex}'
        test = ['--test-commit', red] if stage == 'green' else []
        entry = ['/bin/sh', IMAGE, '-c', wrapper, 'sh', '/usr/bin/python3'] if wrapper else ['/usr/bin/python3', IMAGE]
        try:
            done = subprocess.run([
                'docker', 'run', '--name', name, '--label', 'org.gascity.bead-judge.test=1', '--pull', 'never',
                '--network', 'none', '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
                '--user', '65534:65534', '--pids-limit', '512', '--memory', '2g', '--memory-swap', '2g', '--cpus', '2',
                '--tmpfs', '/scratch:rw,nosuid,nodev,exec,size=1g,mode=1777', '--env', 'TMPDIR=/scratch',
                # Only the judge and the planner it reads: the reference solutions in infra/tests stay out of reach.
                '--mount', f'type=bind,src={ROOT}/infra/bead_judge,dst=/judge/bead_judge,readonly',
                '--mount', f'type=bind,src={ROOT}/infra/planner,dst=/judge/planner,readonly',
                *(item for source, target in mounts for item in ('--mount', f'type=bind,src={source},dst={target},readonly')),
                '--entrypoint', *entry, '-I', '/judge/bead_judge/judge.py', '--git-dir', '/repo.git',
                *plan, '--bead', bead, '--stage', stage,
                '--parent', parent, *test, '--commit', commit], capture_output=True, text=True, timeout=240, check=False)
        finally:
            subprocess.run(['docker', 'rm', '-f', name], capture_output=True, check=False)
        verdict = json.loads(done.stdout.splitlines()[0])
        verdict['after'] = done.stdout.splitlines()[1:]
        print(f'{bead} {stage}: {verdict["check"]} in {verdict["seconds"]} s', file=sys.stderr)
        self.assertLess(verdict['seconds'], 120)
        return done.returncode, verdict

    def test_reference_beads_pass_and_a_bad_commit_does_not(self):
        for bead in BEADS:
            _, red, green = CHAIN.beads[bead]
            for stage, commit in (('red', red), ('green', green)):
                with self.subTest(bead=bead, stage=stage):
                    status, verdict = self.judge_in_container(bead, stage, commit)
                    self.assertEqual((status, verdict['check']), (0, f'{stage}:pass'), verdict)
        bad = self.repo.commit([CHAIN.beads['C6'][1]], {'main.go': self.repo.read(CHAIN.beads['C6'][1], 'main.go') + b'\n// x\n'})
        status, verdict = self.judge_in_container('C6', 'green', bad)
        self.assertEqual((status, verdict['check']), (10, 'green:test:TestCatalogC6'), verdict)

    def test_stockroom_chains_pass_without_a_markdown_package(self):
        found = subprocess.run(['docker', 'run', '--rm', '--pull', 'never', '--network', 'none', '--entrypoint', '/usr/bin/python3',
                                IMAGE, '-Ic', 'import markdown_it'], capture_output=True, text=True, check=False)
        self.assertEqual(found.returncode, 1, found)
        self.assertIn("No module named 'markdown_it'", found.stderr)
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for task in ('D1', 'D7'):
            chain = StockroomChain(temp / f'{task}.git', task)
            for bead, (_, red, green) in chain.beads.items():
                for stage, commit in (('red', red), ('green', green)):
                    with self.subTest(task=task, bead=bead, stage=stage):
                        status, verdict = self.judge_in_container(bead, stage, commit, chain=chain)
                        self.assertEqual((status, verdict['check']), (0, f'{stage}:pass'), verdict)
                        if stage == 'green':
                            self.assertEqual(verdict['commands'], {'set': 'stockroom-v1', 'compared': 44, 'complete': True})

    def test_runaway_allocation_is_the_commits_fault(self):
        # The kernel kills the test binary at the container's memory limit, before the test timeout.
        code = edit(self.reference('C2', 'batch.go'), '\t\tif err == io.EOF {\n\t\t\treturn records, nil\n\t\t}\n',
                    '\t\tif err == io.EOF {\n\t\t\trecords = append(records, make([]string, 1<<20)...)\n\t\t\tcontinue\n\t\t}\n')
        commit = self.repo.commit([CHAIN.beads['C2'][1]], {'batch.go': code.encode()})
        status, verdict = self.judge_in_container('C2', 'green', commit)
        self.assertEqual(status, 10, verdict)
        self.assertIn(verdict['check'], ('green:test-killed', 'green:test-timeout'), verdict)

    def test_detached_process_does_not_outlive_the_verdict(self):
        # A process that leaves its session escapes the group kill. Only Linux lets the judge adopt and stop it.
        source = edit(fixture_test('C2').decode(), '\t"io"\n', '\t"io"\n\t"os/exec"\n')
        source = edit(source, '\t"strings"\n', '\t"strings"\n\t"syscall"\n')
        source += ('\nvar _ = func() bool {\n\tdetached := exec.Command("sleep", "31337")\n'
                   '\tdetached.SysProcAttr = &syscall.SysProcAttr{Setsid: true}\n\treturn detached.Start() == nil\n}()\n')
        commit = self.repo.commit([CHAIN.beads['C2'][0]], {'catalog_c2_test.go': source.encode()})
        # The wrapper's own process shows that the listing finds one. The judge has no claim on it.
        wrapper = ('sleep 31338 & "$@"; status=$?; for process in /proc/[0-9]*/cmdline; do tr "\\0" " " <"$process"; echo; done'
                   ' 2>/dev/null | grep -c "^sleep 3133[78]"; ls /judge | xargs; exit $status')
        status, verdict = self.judge_in_container('C2', 'red', commit, wrapper)
        # The last line lists what the commit's code could read of this repository.
        self.assertEqual((status, verdict['check'], verdict['after']), (0, 'red:pass', ['1', 'bead_judge planner']), verdict)


if __name__ == '__main__':
    unittest.main()
