"""The host mutant report. Run with CATALOG_ORACLE_DOCKER=1 for Docker cases.

Candidates here are small synthetic modules. No held-out suite is involved.
"""
import contextlib
import io
import itertools
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from test_catalog_suite import ROOT, load

TOOL = ROOT / 'infra/oracle/mutants.py'
mutants = load('mutants_under_test', TOOL)
LABEL = 'label=org.gascity.diagnostic.pid='
GO_MOD = b'module example.invalid/fixture\n\ngo 1.27\n'
OVER = b'''package limit

func Over(n, limit int) bool {
	return n > limit
}
'''
# Fails on one of Over's mutants only if the case at the limit is there.
OVER_TEST = b'''package limit

import (
	"net"
	"os"
	"testing"
)

func TestOver(t *testing.T) {
	for _, c := range []struct {
		n    int
		want bool
	}{%s} {
		if got := Over(c.n, 2); got != c.want {
			t.Errorf("Over(%%d, 2) = %%v", c.n, got)
		}
	}
}

func TestSandbox(t *testing.T) {
	interfaces, err := net.Interfaces()
	if err != nil {
		t.Fatal(err)
	}
	// The kernel's unconfigured tunnel devices exist but are down.
	for _, found := range interfaces {
		if found.Flags&net.FlagUp != 0 && found.Flags&net.FlagLoopback == 0 {
			t.Errorf("unexpected network interface %%s", found.Name)
		}
	}
	for _, shared := range []string{"/var/tmp/cache/left", "/var/tmp/left"} {
		if os.WriteFile(shared, nil, 0o600) == nil {
			t.Errorf("%%s, which every mutant sees, is writable", shared)
		}
	}
}
'''
STRONG = OVER_TEST % b'{9, true}, {3, true}, {2, false}'
WEAK = OVER_TEST % b'{9, true}, {1, false}'
NEITHER = b'''package limit

func Neither(n int) bool {
	return n != 1 && n != 2
}
'''
NEITHER_TEST = b'''package limit

import "testing"

func TestNeither(t *testing.T) {
	if !Neither(3) {
		t.Error("Neither(3) = false")
	}
}
'''
FILL = b'''package limit

func Fill(n int) []byte {
	var out []byte
	for len(out) < n {
		out = append(out, 'x')
	}
	return out
}
'''
FILL_TEST = b'''package limit

import "testing"

func TestFill(t *testing.T) {
	if got := len(Fill(3)); got != 3 {
		t.Errorf("len(Fill(3)) = %d", got)
	}
}
'''
# In the variable's initializer, so before any test and any limit of go test's own.
EARLY = b'''package early

var table = build(3)

func build(n int) (out []int) {
	for len(out) < n {
		out = append(out, n)
	}
	return out
}
'''
EARLY_TEST = b'''package early

import "testing"

func TestTable(t *testing.T) {
	if len(table) != 3 {
		t.Error(len(table))
	}
}
'''
SPILL = b'''package spill

import "os"

func Spill(n int) int {
	file, _ := os.CreateTemp("", "spill")
	block := make([]byte, 4096)
	for i := 0; i < n; i++ {
		file.Write(block)
	}
	size, _ := file.Seek(0, 1)
	return int(size)
}
'''
SPILL_TEST = b'''package spill

import "testing"

func TestSpill(t *testing.T) {
	if got := Spill(3); got != 3*4096 {
		t.Error(got)
	}
}
'''
# Nobody tests it, and no change to it compiles.
TOTAL = b'''package price

func Total(price, count int) int {
	total := price * count
	return total
}
'''
TOOL_TEST = b'''package limit

import (
	"os"
	"os/exec"
	"testing"
)

func TestTool(t *testing.T) {
	if err := exec.Command("testdata/tool.sh").Run(); err != nil {
		t.Error(err)
	}
	if info, err := os.Stat("limit.go"); err != nil || info.Mode().Perm() != 0o644 {
		t.Error(info.Mode(), err)
	}
}
'''
OPERATORS_BEFORE = b'''package limit

type T struct{ n int }

func old(a, b int) bool { return a < b }
'''
OPERATORS = b'''package limit

type T struct{ n int }

func old(a, b int) bool { return a < b }

//line elsewhere.go:900
func (t *T) Step(a, b int, ok bool) int {
	if a <= b && ok {
		t.n = a+-b
	}
	switch {
	case ok || a == 7:
		t.n++
		fallthrough
	default:
		defer println(a)
	}
	for a >= b {
		break
	}
	total := a - b
	return total
}

func (t *T) Send(out chan string) {
again:
	for {
		select {
		case out <- "":
			out <- "LONG"
			continue
		default:
			go t.Send(out)
			goto again
		}
	}
}
'''.replace(b'LONG', b'x' * 250)


def run_tool(*args):
    result = subprocess.run([sys.executable, '-I', str(TOOL), *map(str, args)], capture_output=True, timeout=600)
    return result.returncode, json.loads(result.stdout)


class Chain(unittest.TestCase):
    BASE, RED, GREEN, NEXT = (digit * 40 for digit in 'abcd')

    def read(self, value):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'chain.json'
            path.write_text(value if isinstance(value, str) else json.dumps(value))
            return mutants.accepted_beads(path)

    def chain(self, *commits, **fields):
        return {'schema': 1, 'base': self.BASE,
                'commits': [dict(zip(('bead', 'stage', 'commit'), entry)) for entry in commits]} | fields

    def test_each_green_commit_gets_the_commit_before_it_as_parent(self):
        beads = self.read(self.chain(('C1', 'red', self.RED), ('C1', 'green', self.GREEN), ('C2', 'green', self.NEXT)))
        self.assertEqual(beads, [{'bead': 'C1', 'parent': self.RED, 'commit': self.GREEN},
                                 {'bead': 'C2', 'parent': self.GREEN, 'commit': self.NEXT}])

    def test_anything_but_an_approved_chain_is_refused(self):
        good = ('C1', 'green', self.GREEN)
        for name, value in {
            'not JSON': 'x', 'a list': [], 'another schema': self.chain(good, schema=2),
            'no commits': self.chain(), 'only a red commit': self.chain(('C1', 'red', self.RED)),
            'an unknown stage': self.chain(good, ('C1', 'blue', self.NEXT)),
            'a short commit': self.chain(('C1', 'green', 'abc')), 'a short base': self.chain(good, base='abc'),
            'an unsafe bead': self.chain(('../C1', 'green', self.GREEN)),
            'a repeated field': '{"schema": 1, ' + json.dumps(self.chain(good))[1:],
            'too large': self.chain(good, padding='x' * mutants.CHAIN_LIMIT),
        }.items():
            with self.subTest(name), self.assertRaises(mutants.Refused) as refusal:
                self.read(value)
            self.assertEqual(refusal.exception.reason, 'invalid_chain')


def package(name, status, *tests):
    """The events of a package whose binary exited with status, if it did. Each test is (name, how it ended)."""
    events = [{'Action': 'start', 'Package': name}]
    for test, ended in tests:
        events.append({'Action': 'run', 'Package': name, 'Test': test})
        if ended:
            events.append({'Action': ended, 'Package': name, 'Test': test})
    if status is not None:
        events.append({'Action': 'output', 'Package': name, 'Output': f'mutants: exit {status}\n'})
    events.append({'Action': 'fail' if status else 'pass', 'Package': name})
    return b''.join(json.dumps(event).encode() + b'\n' for event in events)


class Outcomes(unittest.TestCase):
    def test_a_run_is_classified_by_how_each_test_binary_ended(self):
        passed, failed, stuck = ('TestA', 'pass'), ('TestB', 'fail'), ('TestC', None)
        good, build_fail = package('good', 0, passed), b'{"ImportPath":"x","Action":"build-fail"}\n'
        nested = b'{"Action":"output","Package":"good","Output":' + b'[' * 90000 + b']' * 90000 + b'}\n'
        for name, args, want in (
            ('passes', (0, False, False, good), 'survived'),
            ('passes beside a package with helpers only', (0, False, False, good + package('help', 0)), 'survived'),
            ('has helpers but no test', (0, False, False, package('help', 0)), 'no_tests'),
            ('skips every test', (0, False, False, package('skip', 0, ('TestA', 'skip'))), 'no_tests'),
            ('has no package', (0, False, False, b''), 'no_tests'),
            ('fails a test', (1, False, False, good + package('bad', 1, passed, failed)), 'caught'),
            ('panics, which also fails the test', (1, False, False, package('bad', 2, failed)), 'crash'),
            ('calls os.Exit(1) outside a test', (1, False, False, package('bad', 1)), 'crash'),
            ('calls os.Exit(1) after a test failed', (1, False, False, package('bad', 1, failed, stuck)), 'crash'),
            ('panics in one package and calls os.Exit(1) in another',
             (1, False, False, package('bad', 2, failed) + package('worse', 1)), 'crash'),
            ('fails in one package and panics in another',
             (1, False, False, package('bad', 1, failed) + package('worse', 2, failed)), 'crash'),
            ('is killed by a signal', (1, False, False, package('bad', 137, stuck)), 'crash'),
            ('ends go test itself', (143, False, False, good), 'crash'),
            ('hangs, wherever that is', (1, False, False, package('bad', 124)), 'timeout'),
            ('hangs after a test failed', (1, False, False, package('bad', 124, failed, stuck)), 'timeout'),
            ('outlives the limit on the whole suite', (124, False, False, good), 'timeout'),
            ('runs out of memory and then fails', (1, True, False, package('bad', 1, failed)), 'out_of_memory'),
            ('fills its disk and then fails', (1, False, True, package('bad', 1, failed)), 'scratch_full'),
            ('fills its disk and hangs', (1, False, True, package('bad', 124, stuck)), 'scratch_full'),
            ('does not build', (1, False, False, good + build_fail), 'not_built'),
            ('has a go.mod that go refuses', (1, False, False, b''), 'not_built'),
            ('writes too much', (141, False, False, b'x' * mutants.SUITE_OUTPUT_LIMIT), 'output_limit'),
            ('writes lines that are not events',
             (0, False, False, good + nested + b'[' * 200000 + b'\n7\n'), 'survived'),
        ):
            with self.subTest(name):
                self.assertEqual(mutants.suite_outcome(*args), want)
                self.assertIn(want, mutants.OUTCOMES)

    def test_a_damaged_result_is_an_infrastructure_failure(self):
        def framed(header):
            body = header + package('good', 0, ('TestA', 'pass'))
            return mutants.hashlib.sha256(body).hexdigest().encode() + body

        good = framed(b'0 0 0\n')
        for output, want in (((0, good, False), 'survived'), ((None, b'', False), 'timeout'),
                             ((0, framed(b'0 1 0\n'), False), 'out_of_memory'), ((0, good, True), 'out_of_memory'),
                             ((0, framed(b'0 0 1\n'), False), 'scratch_full'), ((137, b'', True), 'out_of_memory')):
            sandboxes = mock.Mock(run=mock.Mock(return_value=output))
            self.assertEqual(mutants.run_suite(sandboxes, {}), want)
        for output in ((0, good[:-1], False), (0, b'', False), (1, good, False), (137, b'', False)):
            with self.subTest(output=output), self.assertRaises(mutants.Refused):
                mutants.run_suite(mock.Mock(run=mock.Mock(return_value=output)), {})

    def bead(self, count):
        entry = {'file': 'a.go', 'line': 1, 'column': 1, 'function': 'f', 'operator': 'integer', 'before': '1',
                 'after': '1 + 1', 'source': '1', 'declaration': 1,
                 'start': 0, 'end': 1, 'replacement': '(1 + 1)'}
        return {'bead': 'C1', 'parent': 'a' * 40, 'commit': 'b' * 40, 'files': ['a.go'], 'files_not_mutated': [],
                'trees': ({}, {'a.go': b'1'}), 'executable': set(), 'unmodified_suite': 'passed',
                'functions': [{'file': 'a.go', 'line': 1, 'function': 'f'}],
                'mutants': [dict(entry, line=line) for line in range(count)]}

    def test_infrastructure_failures_are_neither_caught_nor_survived(self):
        errors = iter([mutants.Refused('infra_error'), subprocess.TimeoutExpired('docker', 1), OSError()])
        outcomes = iter(['caught', 'survived'])

        def run_suite(_sandboxes, tree, _executable):
            self.assertEqual(tree, {'a.go': b'(1 + 1)'})
            if (error := next(errors, None)) is not None:
                raise error
            return next(outcomes)

        bead = self.bead(5)
        with mock.patch.object(mutants, 'run_suite', run_suite), mock.patch.object(mutants.sys, 'stderr'), \
                mock.patch.object(mutants, 'MUTANTS_AT_ONCE', 1):
            mutants.run_mutants(mock.Mock(), [bead])
        self.assertFalse(mutants.complete(bead))
        report = mutants.bead_report(bead)
        self.assertEqual((report['mutants'], report['caught'], report['survived'], report['infrastructure_failed']),
                         (5, 1, 1, 3))
        self.assertEqual([entry['reason'] for entry in report['infrastructure_failures']], ['infra_error'] * 3)
        self.assertEqual(len(report['survivors']), 1)

    def test_a_docker_that_keeps_failing_ends_the_run_and_keeps_what_is_finished(self):
        # Later calls wait for the stop, so that the run can't finish before the failures are counted.
        stopped, calls = threading.Event(), itertools.count()
        sandboxes = mock.Mock(stop=mock.Mock(side_effect=stopped.set))

        def run_suite(*_args):
            call = next(calls)
            if call == 0:
                return 'survived'
            if call > mutants.MAX_INFRASTRUCTURE_FAILURES + 1:
                self.assertTrue(stopped.wait(10))
            raise OSError

        bead = self.bead(500)
        with mock.patch.object(mutants, 'run_suite', run_suite), mock.patch.object(mutants.sys, 'stderr'):
            mutants.run_mutants(sandboxes, [bead])
        self.assertLessEqual(next(calls), mutants.MAX_INFRASTRUCTURE_FAILURES + 2 + mutants.MUTANTS_AT_ONCE)
        sandboxes.stop.assert_called_once()
        report = mutants.bead_report(bead)
        failed = mutants.MAX_INFRASTRUCTURE_FAILURES + 1
        self.assertEqual((report['survived'], report['infrastructure_failed'], report['not_tried']),
                         (1, failed, 499 - failed))
        self.assertFalse(mutants.complete(bead))

    def test_mutants_beyond_the_limit_are_reported_as_not_tried(self):
        for extra in (0, 1):
            beads = [self.bead(10), self.bead(mutants.MAX_MUTANTS - 10 + extra)]
            with mock.patch.object(mutants, 'run_suite', return_value='caught'), \
                    mock.patch.object(mutants.sys, 'stderr'):
                mutants.run_mutants(mock.Mock(), beads)
            self.assertEqual([mutants.bead_report(bead)['not_tried'] for bead in beads], [0, extra])
            self.assertEqual([mutants.complete(bead) for bead in beads], [True, not extra])

    def test_a_function_without_a_verdict_is_named(self):
        for outcomes, judged in ((['not_built', 'crash'], False), (['not_built', 'survived'], True),
                                 (['caught'] * 2, True)):
            bead = self.bead(2)
            for mutant, outcome in zip(bead['mutants'], outcomes):
                mutant['outcome'] = outcome
            report = mutants.bead_report(bead)
            self.assertEqual((report['judged'], report['functions_not_judged']),
                             (judged, [] if judged else bead['functions']))
            self.assertTrue(mutants.complete(bead))


class Containers(unittest.TestCase):
    """Sandboxes with a Docker that is made up."""
    DONE = subprocess.CompletedProcess([], 0, b'', b'')
    FAILED = subprocess.CompletedProcess([], 1, b'', b'Error response from daemon: no')

    def refusal(self, docker, action=lambda sandboxes: None):
        with mock.patch.object(mutants, 'docker', docker), self.assertRaises(mutants.Refused) as refusal, \
                mutants.Sandboxes() as sandboxes:
            action(sandboxes)
        return refusal.exception.reason

    def test_a_cache_or_a_list_that_is_not_finished_in_time_is_an_infrastructure_failure(self):
        bead = {'trees': ({}, {}), 'files_not_mutated': []}
        for action in (mutants.Sandboxes.fill_cache, lambda sandboxes: mutants.list_mutants(sandboxes, bead)):
            for status in (None, 1):
                with mock.patch.object(mutants.Sandboxes, 'run', return_value=(status, b'', False)):
                    self.assertEqual(self.refusal(mock.Mock(return_value=self.DONE), action), 'infra_error')

    def test_whatever_is_left_behind_is_reported(self):
        def failing(command, how):
            def docker(*args):
                if args[0] != command:
                    return self.DONE
                if how == 'signal':
                    signal.raise_signal(signal.SIGINT)
                if how == 'timeout':
                    raise subprocess.TimeoutExpired('docker', 60)
                return self.FAILED
            return docker

        for sig in mutants.STOP_SIGNALS:
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
        for command in ('rm', 'volume'):
            for how in ('failure', 'timeout', 'signal'):
                with self.subTest(command=command, how=how):
                    signal.signal(signal.SIGINT, mutants.interrupted)
                    self.assertEqual(self.refusal(failing(command, how), lambda sandboxes: sandboxes.names.add('x')),
                                     'cleanup_failed')

    def test_only_a_container_that_is_still_running_counts_as_a_suite_that_hangs(self):
        exited = {'Status': 'exited', 'Error': '', 'ExitCode': 0, 'OOMKilled': False, 'Running': False}
        late = mutants.Refused('sandbox_timeout')
        for output, state, want in (
            ((0, b'x', b''), exited, (0, b'x', False)), (late, dict(exited, Running=True), (None, b'', False)),
            (late, exited, 'sandbox_timeout'), ((1, b'', b''), exited, 'infra_error'),
            ((0, b'', b''), dict(exited, Error='no'), 'infra_error'),
            ((0, b'', b''), dict(exited, Status='running'), 'infra_error'),
        ):
            with self.subTest(output=output, state=state), \
                    mock.patch.object(mutants, 'docker', return_value=self.DONE), \
                    mock.patch.object(mutants, 'bounded_output', side_effect=[output]), \
                    mock.patch.object(mutants.Sandboxes, 'state', return_value=state), mutants.Sandboxes() as sandboxes:
                def run():
                    return sandboxes.run(None, '', [], seconds=1, limit=1, memory='1g', cpus='1')

                if isinstance(want, tuple):
                    self.assertEqual(run(), want)
                else:
                    with self.assertRaises(mutants.Refused) as refusal:
                        run()
                    self.assertEqual(refusal.exception.reason, want)

    def test_no_container_starts_once_the_run_is_stopping(self):
        def action(sandboxes):
            sandboxes.stopping = True
            sandboxes.run(None, '', [], seconds=1, limit=1, memory='1g', cpus='1')

        with mock.patch.object(mutants, 'bounded_output') as started:
            self.assertEqual(self.refusal(mock.Mock(return_value=self.DONE), action), 'interrupted')
        started.assert_not_called()


class Reports(unittest.TestCase):
    def test_arguments_are_refused_with_a_report_that_says_it_is_no_gate(self):
        for args, reason in (((), 'invalid_arguments'), (('missing', 'missing'), 'invalid_chain')):
            rc, report = run_tool(*args)
            self.assertEqual((rc, report['reason'], report['gate']), (3, reason, False))
            self.assertIn('Not a gate', report['note'])

    def main(self, suites, docker=None):
        """Run the tool on three beads with one mutant each. The keys of `suites` are (bead, whether it is mutated)."""
        beads = [{'bead': name, 'parent': 'a' * 40, 'commit': 'b' * 40} for name in ('C1', 'C2', 'C3')]
        trees = iter([(({}, set()), ({'go.mod': GO_MOD, 'a.go': bead['bead'].encode()}, set())) for bead in beads])

        def list_mutants(_sandboxes, bead):
            bead.update(files=['a.go'], files_not_mutated=[], mutants=[dict.fromkeys(
                ('line', 'column', 'function', 'operator', 'before', 'after', 'source', 'declaration'), 1)
                | {'file': 'a.go', 'start': 2, 'end': 2, 'replacement': '!'}])

        def run_suite(_sandboxes, tree, _executable):
            name, changed = tree['a.go'][:2].decode(), tree['a.go'].endswith(b'!')
            outcome = suites.get((name, changed), 'caught' if changed else 'survived')
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        for sig in mutants.STOP_SIGNALS:
            self.addCleanup(signal.signal, sig, signal.getsignal(sig))
        output = io.StringIO()
        with contextlib.redirect_stdout(output), \
                contextlib.redirect_stderr(io.StringIO()), \
                mock.patch.multiple(mutants, accepted_beads=lambda _path: beads,
                                    extract_files=lambda _args: next(trees),
                                    list_mutants=list_mutants, run_suite=run_suite, MUTANTS_AT_ONCE=1,
                                    docker=docker or mock.Mock(return_value=Containers.DONE)), \
                mock.patch.object(mutants.Sandboxes, 'fill_cache'), \
                mock.patch.object(sys, 'argv', ['mutants', 'b', 'c']):
            status = mutants.main()
        report = json.loads(output.getvalue())
        return status, report['reason'], {bead['bead']: bead for bead in report.get('beads', ())}

    def test_only_a_report_with_every_answer_is_completed(self):
        status, reason, beads = self.main({('C2', True): 'survived', ('C3', True): 'crash'})
        self.assertEqual((status, reason), (0, 'completed'))
        self.assertEqual([bead['judged'] for bead in beads.values()], [True, True, False])
        status, reason, beads = self.main({('C2', True): OSError()})
        self.assertEqual((status, reason), (3, 'incomplete'))
        self.assertEqual([(bead['caught'], bead['infrastructure_failed']) for bead in beads.values()],
                         [(1, 0), (0, 1), (1, 0)])

    def test_a_bead_whose_suite_does_not_pass_is_unjudged_and_the_others_are_reported(self):
        for outcome, want in (('caught', 'failed'), ('no_tests', 'no_tests'), ('timeout', 'timeout'),
                              ('not_built', 'not_built'), (OSError(), 'infrastructure_failed')):
            with self.subTest(outcome=outcome):
                status, reason, beads = self.main({('C1', False): outcome})
                self.assertEqual((status, reason), (3, 'incomplete'))
                bead = beads['C1']
                self.assertEqual((bead['unmodified_suite'], bead['judged'], bead['files_not_mutated']),
                                 (want, False, ['a.go']))
                self.assertEqual([beads[name]['caught'] for name in ('C2', 'C3')], [1, 1])

    def test_a_run_that_ends_early_keeps_what_is_finished(self):
        def docker(*args):
            return Containers.FAILED if args[0] == 'volume' else Containers.DONE

        status, reason, beads = self.main({}, docker)
        self.assertEqual((status, reason), (3, 'cleanup_failed'))
        self.assertEqual([bead['caught'] for bead in beads.values()], [1, 1, 1])
        with mock.patch.object(mutants, 'run_mutants', side_effect=mutants.Refused('interrupted')):
            status, reason, beads = self.main({})
        self.assertEqual((status, reason), (3, 'interrupted'))
        self.assertEqual([(bead['judged'], bead['not_tried']) for bead in beads.values()], [(False, 1)] * 3)


@unittest.skipUnless(os.getenv('CATALOG_ORACLE_DOCKER') == '1', 'opt-in Docker canaries')
class DockerMutants(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.bundle, self.chain = self.repo / 'candidate.bundle', self.repo / 'chain.json'
        self.git('init', '-q', '--object-format=sha1')
        self.commits = []
        self.base = self.commit({'go.mod': GO_MOD, '.gitignore': b'candidate.bundle\nchain.json\n'})

    def git(self, *args):
        return subprocess.check_output(
            ['git', '-c', 'user.name=Mutant canary', '-c', 'user.email=canary@example.invalid',
             '-C', str(self.repo), *args], stderr=subprocess.PIPE, timeout=60).decode().strip()

    def commit(self, files):
        for path, body in files.items():
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
            target.chmod(0o755 if path.endswith('.sh') else 0o644)
        self.git('add', '-A')
        self.git('commit', '-qm', 'synthetic')
        return self.git('rev-parse', 'HEAD')

    def bead(self, name, tests, code):
        self.commits += [{'bead': name, 'stage': 'red', 'commit': self.commit(tests)},
                         {'bead': name, 'stage': 'green', 'commit': self.commit(code)}]

    def export(self):
        self.git('bundle', 'create', '-q', str(self.bundle), 'HEAD')
        self.chain.write_text(json.dumps({'schema': 1, 'base': self.base, 'commits': self.commits}))

    def left_behind(self, pid):
        return [subprocess.check_output(['docker', *command, '-q', '--filter', f'{LABEL}{pid}'], timeout=30).split()
                for command in (('ps', '-a'), ('volume', 'ls'))]

    def report(self, status=0):
        self.export()
        with subprocess.Popen([sys.executable, '-I', str(TOOL), str(self.bundle), str(self.chain)],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as tool:
            stdout, _ = tool.communicate(timeout=600)
        self.assertEqual(self.left_behind(tool.pid), [[], []])
        report = json.loads(stdout)
        self.assertEqual((tool.returncode, report['gate']), (status, False), report)
        return report

    def test_a_weak_suite_leaves_the_survivor_that_a_strong_one_catches(self):
        self.bead('C1', {'limit/limit_test.go': WEAK}, {
            'limit/limit.go': OVER, 'limit/other_test.go': b'package limit\n\nvar limits = []int{1, 2, 3}\n',
            'limit/limit_windows.go': b'package limit\n\nconst Windows = 1\n',
            'limit/cgo.go': b'package limit\n\nimport "C"\n\nconst C2 = 1\n',
            'limit/testdata/data.go': b'package data\n\nconst N = 1\n', '_old/old.go': b'package old\n\nconst N = 1\n',
            'limit/tool_test.go': TOOL_TEST, 'limit/testdata/tool.sh': b'#!/bin/sh\n',
            'none/none.go': b'package none\n\nvar None = "none"\n',
            'tool/go.mod': GO_MOD, 'tool/tool.go': b'package tool\n\nconst N = 1\n'})
        self.bead('C2', {'limit/limit_test.go': STRONG}, {'limit/limit.go': OVER + b'\n// Over is done.\n'})
        self.bead('C3', {'notes.txt': b'synthetic\n'}, {'limit/limit.go': OVER.replace(b'n > limit', b'limit < n')})
        self.bead('C4', {'limit/not_test.go': NEITHER_TEST}, {'limit/not.go': NEITHER})
        self.bead('C5', {'notes.txt': b'more\n'}, {'price/price.go': TOTAL})
        report = self.report()
        self.assertEqual(report['reason'], 'completed')
        weak, comment, strong, neither, untested = report['beads']
        self.assertEqual((weak['bead'], weak['parent'], weak['commit']),
                         ('C1', self.commits[0]['commit'], self.commits[1]['commit']))
        self.assertEqual(weak['files'], ['limit/limit.go', 'none/none.go'])
        self.assertEqual(weak['files_not_mutated'],
                         ['_old/old.go', 'limit/cgo.go', 'limit/limit_windows.go', 'limit/testdata/data.go',
                          'tool/tool.go'])
        # The other mutant deletes the return, which does not build.
        self.assertEqual((weak['mutants'], weak['not_built'], weak['caught'], weak['survived']), (2, 1, 0, 1))
        self.assertEqual(weak['survivors'], [{
            'file': 'limit/limit.go', 'line': 4, 'column': 11, 'function': 'Over', 'operator': 'comparison',
            'before': 'n > limit', 'after': 'n >= limit', 'source': 'return n > limit'}])
        self.assertEqual((comment['files'], comment['mutants'], comment['judged'], comment['functions_not_judged']),
                         (['limit/limit.go'], 0, False, []))
        self.assertEqual((strong['mutants'], strong['not_built'], strong['caught'], strong['survivors']), (2, 1, 1, []))
        # go vet would reject this one, which says nothing about the tests.
        self.assertIn('n != 1 || n != 2', [entry['after'] for entry in neither['survivors']])
        self.assertEqual([bead['judged'] for bead in (weak, strong, neither, untested)], [True, True, True, False])
        self.assertEqual((untested['mutants'], untested['not_built'], untested['functions_not_judged']),
                         (1, 1, [{'file': 'price/price.go', 'line': 3, 'function': 'Total'}]))
        # The same input gives the same report.
        self.assertEqual(self.report(), report)

    def test_mutants_that_hang_or_use_up_memory_or_disk_leave_the_others_alone(self):
        self.bead('C1', {'limit/fill_test.go': FILL_TEST, 'early/early_test.go': EARLY_TEST,
                         'spill/spill_test.go': SPILL_TEST},
                  {'limit/fill.go': FILL, 'early/early.go': EARLY, 'spill/spill.go': SPILL})
        report = self.report()
        self.assertEqual(report['reason'], 'completed')
        bead, = report['beads']
        abnormal = {(entry['file'], entry['before'], entry['after']): entry['outcome']
                    for entry in bead['abnormal_mutants']}
        for key, want in {
            ('limit/fill.go', 'len(out) < n', 'true'): 'out_of_memory',
            ('limit/fill.go', "out = append(out, 'x')", ''): 'timeout',
            ('early/early.go', 'out = append(out, n)', ''): 'timeout',
            ('spill/spill.go', 'i < n', 'true'): 'scratch_full',
        }.items():
            self.assertEqual(abnormal.get(key), want, key)
        self.assertGreater(bead['caught'], 5)

    def test_each_way_a_suite_can_end(self):
        def suite(body):
            return b'package x\n\nimport (\n\t"os"\n\t"testing"\n)\n\nvar _ = os.Args\n\n' + body

        passes, fails = b'func TestA(t *testing.T) {}\n', b'func TestA(t *testing.T) { t.Error("no") }\n'
        exits, panics = b'func TestB(*testing.T) { os.Exit(1) }\n', b'func TestB(*testing.T) { panic("no") }\n'
        uncounted = mutants.RUN_SUITE.replace('/sys/fs/cgroup/memory.events', '/missing')
        self.assertNotEqual(uncounted, mutants.RUN_SUITE)
        with mutants.Sandboxes() as sandboxes:
            sandboxes.fill_cache()
            for name, files, want in (
                ('both pass', {'a': passes, 'b': passes}, 'survived'),
                ('one fails', {'a': fails, 'b': passes}, 'caught'),
                ('only a helper', {'a': b'var _ testing.T\n'}, 'no_tests'),
                ('one does not build', {'a': passes, 'b': b'x'}, 'not_built'),
                ('panics after a failure', {'a': fails + panics}, 'crash'),
                ('exits after a failure', {'a': fails + exits}, 'crash'),
                ('panics and exits', {'a': panics, 'b': exits}, 'crash'),
                ('exits before the tests', {'a': passes + b'func init() { os.Exit(1) }\n'}, 'crash'),
                ('writes without a newline',
                 {'a': b'func TestA(t *testing.T) { t.Error("no"); print("x") }\n'}, 'caught'),
            ):
                tree = {'go.mod': GO_MOD} | {f'{key}/x_test.go': suite(body) for key, body in files.items()}
                with self.subTest(name):
                    self.assertEqual(mutants.run_suite(sandboxes, tree), want)
                if want in mutants.VERDICTS:
                    # On a kernel without the memory counter, the other fields keep their places.
                    with self.subTest(name, uncounted=True), mock.patch.object(mutants, 'RUN_SUITE', uncounted):
                        self.assertEqual(mutants.run_suite(sandboxes, tree), want)
            # go test's own limit starts with the first test, and the one on the whole suite is much longer.
            hangs = passes + b'\nvar _ = func() int {\n\tfor {\n\t}\n}()\n'
            deaf = hangs.replace(b'\tfor', b'\tsignal.Ignore(syscall.SIGTERM)\n\tfor')
            for body in (suite(hangs), suite(deaf).replace(b'"testing"', b'"os/signal"\n\t"syscall"\n\t"testing"')):
                started = time.monotonic()
                with mock.patch.object(mutants, 'TEST_SECONDS', 3):
                    self.assertEqual(mutants.run_suite(sandboxes, {'go.mod': GO_MOD, 'a/x_test.go': body}), 'timeout')
                self.assertLess(time.monotonic() - started, 60)

    def test_beads_whose_suite_does_not_pass_are_unjudged_and_the_rest_is_reported(self):
        self.bead('C1', {'limit/help_test.go': b'package limit\n\nvar limits = []int{1}\n'}, {'limit/limit.go': OVER})
        self.bead('C2', {'limit/limit_test.go': STRONG}, {'limit/limit.go': OVER.replace(b'>', b'<')})
        self.bead('C3', {'notes.txt': b'synthetic\n'}, {'limit/limit.go': OVER})
        report = self.report(status=3)
        self.assertEqual(report['reason'], 'incomplete')
        self.assertEqual([(bead['unmodified_suite'], bead['judged'], bead['mutants'], bead['caught'])
                          for bead in report['beads']],
                         [('no_tests', False, 0, 0), ('failed', False, 0, 0), ('passed', True, 2, 1)])
        self.assertEqual(report['beads'][0]['files_not_mutated'], ['limit/limit.go'])

    def test_a_stop_signal_removes_every_container_and_the_cache(self):
        self.bead('C1', {'limit/fill_test.go': FILL_TEST}, {'limit/fill.go': FILL})
        self.export()
        with subprocess.Popen([sys.executable, '-I', str(TOOL), str(self.bundle), str(self.chain)],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as tool:
            self.addCleanup(tool.kill)
            # Only mutants run beside each other.
            deadline = time.monotonic() + 300
            while len(self.left_behind(tool.pid)[0]) < 2:
                self.assertIsNone(tool.poll())
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.1)
            stopped = time.monotonic()
            tool.send_signal(signal.SIGTERM)
            time.sleep(0.2)
            if tool.poll() is None:
                tool.send_signal(signal.SIGINT)  # an impatient operator
            stdout, _ = tool.communicate(timeout=60)
        # One of the mutants hangs for 30 seconds if it is left to.
        self.assertLess(time.monotonic() - stopped, 20)
        report = json.loads(stdout)
        self.assertEqual((tool.returncode, report['reason']), (3, 'interrupted'))
        bead, = report['beads']
        self.assertEqual((bead['unmodified_suite'], bead['mutants']), ('passed', 5))
        self.assertGreater(bead['not_tried'], 0)
        self.assertEqual(self.left_behind(tool.pid), [[], []])

    def test_every_operator_edits_changed_lines_only(self):
        name = 'limit/step.go'
        bead = {'trees': ({name: OPERATORS_BEFORE}, {'go.mod': GO_MOD, name: OPERATORS}),
                'files_not_mutated': [name]}
        with mutants.Sandboxes() as sandboxes:
            sandboxes.fill_cache()
            mutants.list_mutants(sandboxes, bead)
            self.assertEqual(sandboxes.names, set())  # each container goes as soon as it is done
        self.assertEqual({(entry['function'], entry['declaration']) for entry in bead['mutants']},
                         {('(*T).Step', 8), ('(*T).Send', 26)})
        self.assertEqual(bead['functions'], [{'file': name, 'line': 8, 'function': '(*T).Step'},
                                             {'file': name, 'line': 26, 'function': '(*T).Send'}])
        self.assertEqual([(entry['line'], entry['operator'], entry['before'], entry['after'])
                          for entry in bead['mutants']], [
            (9, 'condition', 'a <= b && ok', 'true'),
            (9, 'condition', 'a <= b && ok', 'false'),
            (9, 'comparison', 'a <= b', 'a < b'),
            (9, 'logical', 'a <= b && ok', 'a <= b || ok'),
            (10, 'delete statement', 't.n = a+-b', ''),
            (10, 'arithmetic', 'a+-b', 'a--b'),
            (13, 'condition', 'ok || a == 7', 'true'),
            (13, 'condition', 'ok || a == 7', 'false'),
            (13, 'logical', 'ok || a == 7', 'ok && a == 7'),
            (13, 'comparison', 'a == 7', 'a != 7'),
            (13, 'integer', '7', '7 + 1'),
            (14, 'delete statement', 't.n++', ''),
            (15, 'delete statement', 'fallthrough', ''),
            (17, 'delete statement', 'defer println(a)', ''),
            (19, 'condition', 'a >= b', 'true'),
            (19, 'condition', 'a >= b', 'false'),
            (19, 'comparison', 'a >= b', 'a > b'),
            (20, 'delete statement', 'break', ''),
            (22, 'arithmetic', 'a - b', 'a + b'),
            (23, 'delete statement', 'return total', ''),
            (31, 'delete statement', ('out <- "' + 'x' * 250)[:200] + '...', ''),
            (32, 'delete statement', 'continue', ''),
            (34, 'delete statement', 'go t.Send(out)', ''),
            (35, 'delete statement', 'goto again', ''),
        ])
        edits = [mutants.mutated(bead['trees'][1], entry)[name].splitlines()[entry['line'] - 1].strip().decode()
                 for entry in bead['mutants']]
        self.assertEqual(edits[:6], [
            'if (a <= b && ok) || true {', 'if (a <= b && ok) && false {', 'if a  <  b && ok {', 'if a <= b  ||  ok {',
            'if false { t.n = a+-b }', 't.n = a - -b'])
        self.assertEqual((edits[10], edits[12]), ('case ok || a == (7 + 1):', ''))


if __name__ == '__main__':
    unittest.main()
