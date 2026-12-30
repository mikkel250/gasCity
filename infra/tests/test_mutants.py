"""The host mutant report. Run with CATALOG_ORACLE_DOCKER=1 for Docker cases.

Candidates here are small synthetic modules. No held-out suite is involved.
"""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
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
'''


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


class Outcomes(unittest.TestCase):
    def test_a_run_is_classified_by_how_its_test_binaries_ended(self):
        def events(*items):
            return b''.join(json.dumps(item).encode() + b'\n' for item in items)

        failed = events({'Action': 'fail', 'Test': 'TestA'}, {'Action': 'fail'})
        hung = events({'Action': 'output', 'Test': 'TestA', 'Output': 'panic: test timed out after 30s\n'})
        for name, args, want in (
            ('passes', (0, False, [0, 0], events({'Action': 'pass'})), 'survived'),
            ('fails a test', (1, False, [0, 1], failed), 'caught'),
            ('panics, which also fails the test', (1, False, [2], failed), 'crash'),
            ('calls os.Exit(1), which fails no test', (1, False, [1], events({'Action': 'fail'})), 'crash'),
            ('is killed by a signal', (1, False, [137], failed), 'crash'),
            ('fails in one package and panics in another', (1, False, [2, 1], failed), 'caught'),
            ('hangs', (1, False, [2], hung), 'timeout'),
            ('outlives the limit on the whole suite', (124, False, [], b''), 'timeout'),
            ('runs out of memory and then fails', (1, True, [1], failed), 'out_of_memory'),
            ('does not build', (1, False, [0], events({'Action': 'build-fail'})), 'not_built'),
            ('writes too much', (141, False, [], b'x' * mutants.SUITE_OUTPUT_LIMIT), 'output_limit'),
            ('writes lines that are not events', (0, False, [0], b'[' * 200000 + b'\n7\n'), 'survived'),
        ):
            with self.subTest(name):
                self.assertEqual(mutants.suite_outcome(*args), want)

    def test_a_run_that_explains_nothing_is_an_infrastructure_failure(self):
        for args, reason in (((1, False, [], b''), 'infra_error'), ((1, False, [0], b''), 'infra_error'),
                             ((0, False, [], b''), 'no_tests')):
            with self.subTest(args=args), self.assertRaises(mutants.Refused) as refusal:
                mutants.suite_outcome(*args)
            self.assertEqual(refusal.exception.reason, reason)

    def test_a_damaged_result_is_an_infrastructure_failure(self):
        body = b'0 0 0\n{"Action":"pass"}\n'
        digest = mutants.hashlib.sha256(body).hexdigest().encode()
        for output, want in (((0, digest + body, False), 'survived'), ((None, b'', False), 'timeout'),
                             ((137, b'', True), 'out_of_memory')):
            sandboxes = mock.Mock(run=mock.Mock(return_value=output))
            self.assertEqual(mutants.run_suite(sandboxes, {}), want)
        for output in ((0, digest + body[:-1], False), (0, b'', False), (1, digest + body, False), (137, b'', False)):
            with self.subTest(output=output), self.assertRaises(mutants.Refused):
                mutants.run_suite(mock.Mock(run=mock.Mock(return_value=output)), {})

    def bead(self, count):
        entry = {'file': 'a.go', 'line': 1, 'column': 1, 'function': 'f', 'operator': 'integer', 'before': '1',
                 'after': '1 + 1', 'source': '1', 'start': 0, 'end': 1, 'replacement': '(1 + 1)'}
        return {'bead': 'C1', 'parent': 'a' * 40, 'commit': 'b' * 40, 'files': ['a.go'], 'files_not_mutated': [],
                'trees': ({}, {'a.go': b'1'}), 'mutants': [dict(entry, line=line) for line in range(count)]}

    def test_infrastructure_failures_are_neither_caught_nor_survived(self):
        errors = iter([mutants.Refused('infra_error'), subprocess.TimeoutExpired('docker', 1), OSError()])
        outcomes = iter(['caught', 'survived'])

        def run_suite(_sandboxes, tree):
            self.assertEqual(tree, {'a.go': b'(1 + 1)'})
            if (error := next(errors, None)) is not None:
                raise error
            return next(outcomes)

        bead = self.bead(5)
        with mock.patch.object(mutants, 'run_suite', run_suite), mock.patch.object(mutants.sys, 'stderr'), \
                mock.patch.object(mutants, 'MUTANTS_AT_ONCE', 1):
            self.assertEqual(mutants.run_mutants(mock.Mock(), [bead]), 3)
        report = mutants.bead_report(bead)
        self.assertEqual((report['mutants'], report['caught'], report['survived'], report['infrastructure_failed']),
                         (5, 1, 1, 3))
        self.assertEqual([entry['reason'] for entry in report['infrastructure_failures']], ['infra_error'] * 3)
        self.assertEqual(len(report['survivors']), 1)

    def test_a_docker_that_keeps_failing_ends_the_report(self):
        run_suite = mock.Mock(side_effect=OSError)
        sandboxes = mock.Mock()
        with mock.patch.object(mutants, 'run_suite', run_suite), mock.patch.object(mutants.sys, 'stderr'), \
                self.assertRaises(mutants.Refused) as refusal:
            mutants.run_mutants(sandboxes, [self.bead(500)])
        self.assertEqual(refusal.exception.reason, 'infra_error')
        self.assertLess(run_suite.call_count, 500)
        sandboxes.stop.assert_called_once()


class Reports(unittest.TestCase):
    def test_arguments_are_refused_with_a_report_that_says_it_is_no_gate(self):
        for args, reason in (((), 'invalid_arguments'), (('missing', 'missing'), 'invalid_chain')):
            rc, report = run_tool(*args)
            self.assertEqual((rc, report['reason'], report['gate']), (3, reason, False))
            self.assertIn('Not a gate', report['note'])

    def test_only_directories_that_go_test_looks_at_are_mutated(self):
        tree = dict.fromkeys(('go.mod', 'tool/go.mod'), b'')
        for path, want in (('a.go', True), ('internal/x/a.go', True), ('testdata/a.go', False), ('x/vendor/a.go', False),
                           ('_old/a.go', False), ('.hidden/a.go', False), ('tool/a.go', False),
                           ('tool/x/a.go', False), ('toolbox/a.go', True)):
            with self.subTest(path=path):
                self.assertEqual(mutants.in_module(path, tree), want)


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
            'limit/testdata/data.go': b'package data\n\nconst N = 1\n',
            'tool/go.mod': GO_MOD, 'tool/tool.go': b'package tool\n\nconst N = 1\n'})
        self.bead('C2', {'limit/limit_test.go': STRONG}, {'limit/limit.go': OVER + b'\n// Over is done.\n'})
        self.bead('C3', {'notes.txt': b'synthetic\n'}, {'limit/limit.go': OVER.replace(b'n > limit', b'limit < n')})
        self.bead('C4', {'limit/not_test.go': NEITHER_TEST}, {'limit/not.go': NEITHER})
        report = self.report()
        self.assertEqual(report['reason'], 'completed')
        weak, comment, strong, neither = report['beads']
        self.assertEqual((weak['bead'], weak['parent'], weak['commit']),
                         ('C1', self.commits[0]['commit'], self.commits[1]['commit']))
        self.assertEqual(weak['files'], ['limit/limit.go'])
        self.assertEqual(weak['files_not_mutated'],
                         ['limit/limit_windows.go', 'limit/testdata/data.go', 'tool/tool.go'])
        # The other mutant deletes the return, which does not build.
        self.assertEqual((weak['mutants'], weak['not_built'], weak['caught'], weak['survived']), (2, 1, 0, 1))
        self.assertEqual(weak['survivors'], [{
            'file': 'limit/limit.go', 'line': 4, 'column': 11, 'function': 'Over', 'operator': 'comparison',
            'before': 'n > limit', 'after': 'n >= limit', 'source': 'return n > limit'}])
        self.assertEqual((comment['files'], comment['mutants']), (['limit/limit.go'], 0))
        self.assertEqual((strong['mutants'], strong['not_built'], strong['caught'], strong['survivors']), (2, 1, 1, []))
        # go vet would reject this one, which says nothing about the tests.
        self.assertIn('n != 1 || n != 2', [entry['after'] for entry in neither['survivors']])
        # The same input gives the same report.
        self.assertEqual(self.report(), report)

    def test_mutants_that_hang_or_use_up_the_memory_leave_the_others_alone(self):
        self.bead('C1', {'limit/fill_test.go': FILL_TEST}, {'limit/fill.go': FILL})
        report = self.report()
        self.assertEqual(report['reason'], 'completed')
        bead, = report['beads']
        self.assertEqual((bead['mutants'], bead['not_built'], bead['caught'], bead['survived']), (5, 1, 2, 0))
        self.assertEqual({(entry['before'], entry['after']): entry['outcome'] for entry in bead['abnormal_mutants']}, {
            ('len(out) < n', 'true'): 'out_of_memory', ("out = append(out, 'x')", ''): 'timeout'})
        self.assertEqual(bead['abnormal'], {'timeout': 1, 'out_of_memory': 1, 'crash': 0, 'output_limit': 0})

    def test_a_failing_unmodified_suite_is_refused(self):
        self.bead('C1', {'limit/limit_test.go': STRONG}, {'limit/limit.go': OVER.replace(b'>', b'<')})
        report = self.report(status=3)
        self.assertEqual((report['reason'], report['bead'], report['unmodified_suite']),
                         ('unmodified_suite_fails', 'C1', 'failed'))
        self.assertNotIn('beads', report)

    def test_code_without_any_test_is_refused(self):
        self.bead('C1', {'notes.txt': b'synthetic\n'}, {'limit/limit.go': OVER})
        self.assertEqual(self.report(status=3)['reason'], 'no_tests')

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
        self.assertEqual((tool.returncode, json.loads(stdout)['reason']), (3, 'interrupted'))
        self.assertEqual(self.left_behind(tool.pid), [[], []])

    def test_every_operator_edits_changed_lines_only(self):
        name = 'limit/step.go'
        bead = {'trees': ({name: OPERATORS_BEFORE}, {name: OPERATORS})}
        with mutants.Sandboxes() as sandboxes:
            sandboxes.fill_cache()
            mutants.list_mutants(sandboxes, [bead])
            self.assertEqual(sandboxes.names, set())  # each container goes as soon as it is done
        self.assertEqual({entry['function'] for entry in bead['mutants']}, {'(*T).Step'})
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
        ])
        edits = [mutants.mutated(bead['trees'][1], entry)[name].splitlines()[entry['line'] - 1].strip().decode()
                 for entry in bead['mutants']]
        self.assertEqual(edits[:6], [
            'if (a <= b && ok) || true {', 'if (a <= b && ok) && false {', 'if a  <  b && ok {', 'if a <= b  ||  ok {',
            'if false { t.n = a+-b }', 't.n = a - -b'])
        self.assertEqual((edits[10], edits[12]), ('case ok || a == (7 + 1):', ''))


if __name__ == '__main__':
    unittest.main()
