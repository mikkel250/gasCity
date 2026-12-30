"""Host diagnostics for a Catalog candidate. Run with CATALOG_ORACLE_DOCKER=1 for Docker cases.

Candidates here are built from the public fixtures. No held-out suite is involved.
"""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

from test_catalog_suite import ROOT, implementations, load

TOOL = ROOT / 'infra/oracle/catalog_diagnostics.py'
diagnostics = load('catalog_diagnostics_under_test', TOOL)
STREAM_FAULTS = sorted(set(implementations.FAULTS) - set(implementations.CLI_FAULTS))
NETWORK_TEST = b'''package main

import (
	"net"
	"testing"
)

func TestNetworkIsOff(t *testing.T) {
	interfaces, err := net.Interfaces()
	if err != nil {
		t.Fatal(err)
	}
	// The kernel's unconfigured tunnel devices exist but are down.
	for _, found := range interfaces {
		if found.Flags&net.FlagUp != 0 && found.Flags&net.FlagLoopback == 0 {
			t.Errorf("unexpected network interface %s", found.Name)
		}
	}
}
'''
WEAK_TEST = b'''package main

import (
	"strings"
	"testing"
)

func TestWeak(t *testing.T) {
	var stdout, stderr strings.Builder
	if status := runBatch(strings.NewReader(""), &stdout, &stderr); status != 0 {
		t.Fatalf("empty batch returned %d", status)
	}
}
'''
# Passes only on a program that prints help to stderr, so it rejects the reference.
WRONG_TEST = b'''package main

import (
	"os/exec"
	"path/filepath"
	"testing"
)

func TestWrong(t *testing.T) {
	bin := filepath.Join(t.TempDir(), "catalog-check")
	if out, err := exec.Command("go", "build", "-o", bin, ".").CombinedOutput(); err != nil {
		t.Fatalf("build: %v\\n%s", err, out)
	}
	out, err := exec.Command(bin, "--help").Output()
	if err != nil || len(out) != 0 {
		t.Fatalf("help wrote %q to stdout (%v)", out, err)
	}
}
'''
# Calls run() as the v3 plan's --batch and --help criteria do, without starting a process.
DISPATCH_TEST = b'''package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestHelp(t *testing.T) {
	var out, errOut strings.Builder
	status := run([]string{"--help"}, &out, &errOut)
	want := "usage: catalog-check CODE\\n       catalog-check --batch\\n"
	if status != 0 || out.String() != want || errOut.Len() != 0 {
		t.Fatalf("got (%d, %q, %q)", status, out.String(), errOut.String())
	}
}

func TestBatch(t *testing.T) {
	path := filepath.Join(t.TempDir(), "input")
	if err := os.WriteFile(path, []byte("AA-123\\ninvalid\\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	input, err := os.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	stdin := os.Stdin
	os.Stdin = input
	t.Cleanup(func() {
		os.Stdin = stdin
		input.Close()
	})
	var out, errOut strings.Builder
	status := run([]string{"--batch"}, &out, &errOut)
	if status != 1 || out.String() != "AA-123\\n" || errOut.String() != "line 2: invalid catalog code \\"invalid\\"\\n" {
		t.Fatalf("got (%d, %q, %q)", status, out.String(), errOut.String())
	}
}
'''
FAILING_TEST = b'package main\n\nimport "testing"\n\nfunc Test%s(t *testing.T) { t.Fatal("candidate test ran") }\n'
# Each job gets these three tests. The second hangs where an empty batch fails;
# the third fails if another job shares its temporary directory.
SANDBOX_TESTS = b'''package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestOwnTempDir(t *testing.T) {
	marker, err := os.OpenFile(filepath.Join(os.TempDir(), "catalog-check"), os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
	if err != nil {
		t.Fatal(err)
	}
	marker.Close()
}

func TestEmptyBatch(t *testing.T) {
	var stdout, stderr strings.Builder
	for runBatch(strings.NewReader(""), &stdout, &stderr) != 0 {
		time.Sleep(time.Second)
	}
}

func TestNeverReached(t *testing.T) {}
'''
CRASHING_INIT = b'package main\n\nfunc init() { panic("synthetic crash before any test") }\n'
BROKEN_TEST = b'package main\n\nimport "testing"\n\nfunc TestBroken(t *testing.T) { undefinedHelper(t) }\n'


def run_tool(*args):
    with subprocess.Popen([sys.executable, '-I', str(TOOL), *map(str, args)],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as result:
        try:
            stdout, _ = result.communicate(timeout=220)
        except subprocess.TimeoutExpired:
            result.terminate()
            result.communicate(timeout=20)
            raise
    if os.getenv('CATALOG_ORACLE_DOCKER') == '1':
        containers = subprocess.check_output(
            ['docker', 'ps', '-aq', '--filter', f'label=org.gascity.diagnostic.pid={result.pid}'], timeout=15)
        if containers:
            raise AssertionError(f'diagnostic left Docker containers: {containers!r}')
    return result.returncode, json.loads(stdout)


class Implementations(unittest.TestCase):
    def test_reference_holds_every_bead_and_each_fault_changes_it(self):
        good = implementations.reference()
        self.assertEqual(sorted(good), ['batch.go', 'code.go', 'go.mod', 'main.go', 'main_test.go'])
        self.assertEqual(good['go.mod'], implementations.seed()['go.mod'])
        self.assertEqual(len(implementations.CLI_FAULTS) + len(STREAM_FAULTS), len(implementations.FAULTS))
        self.assertGreaterEqual(len(STREAM_FAULTS), 7)
        trees = [implementations.faulty(name, good) for name in implementations.FAULTS]
        for tree in trees:
            self.assertEqual((sorted(tree), tree['go.mod'], tree['main_test.go']),
                             (sorted(good), good['go.mod'], good['main_test.go']))
        self.assertEqual(len({json.dumps(sorted((k, v.decode()) for k, v in tree.items()))
                              for tree in [good, *trees]}), len(trees) + 1)

    def test_fixture_tests_are_c2_to_c6(self):
        self.assertEqual(sorted(implementations.fixture_tests()), [f'catalog_c{n}_test.go' for n in range(2, 7)])


class Reports(unittest.TestCase):
    def test_arguments_are_refused_with_a_report_that_says_it_is_no_gate(self):
        for args, reason in (
            ((), 'invalid_arguments'),
            (('lineage', 'missing', 'b' * 40, 'a' * 40), 'invalid_arguments'),
            (('test-quality', 'missing', 'HEAD', 'a' * 40), 'invalid_sha'),
            (('public-checks', 'missing', 'b' * 40, 'a' * 40), 'invalid_bundle'),
        ):
            with self.subTest(args=args):
                rc, report = run_tool(*args)
                self.assertEqual((rc, report['reason'], report['gate']), (3, reason, False))
                self.assertIn('Not a gate', report['note'])

    def test_go_test_events_become_one_outcome_per_test(self):
        def events(*pairs):
            return b''.join(json.dumps({'Action': action, 'Test': test} if test else {'Action': action}).encode()
                            + b'\n' for action, test in pairs)

        result = diagnostics.job_result
        self.assertEqual(result(0, 0, events(('run', 'TestA'), ('pass', 'TestA'), ('pass', None))),
                         ('pass', {'TestA': 'pass'}))
        self.assertEqual(result(1, 0, events(('fail', 'TestA/x'), ('fail', 'TestA'), ('skip', 'TestB'))),
                         ('fail', {'TestA/x': 'fail', 'TestA': 'fail', 'TestB': 'skip'}))
        self.assertEqual(result(1, 0, events(('build-output', None), ('build-fail', None))), ('build_failed', None))
        # A package that exits before any test reports, as from TestMain or init.
        self.assertEqual(result(1, 0, events(('fail', None))), ('no_test_results', None))
        self.assertEqual(result(124, 0, events(('pass', 'TestA'))), ('timeout', {'TestA': 'pass'}))
        # go test's own timeout, or a test that ends the process: the test started and never reported.
        self.assertEqual(result(1, 0, events(('run', 'TestA'), ('pass', 'TestA'), ('run', 'TestB'), ('fail', None))),
                         ('fail', {'TestA': 'pass', 'TestB': 'unfinished'}))
        self.assertEqual(result(1, 0, events(('run', 'TestA'), ('fail', None))), ('fail', {'TestA': 'unfinished'}))
        # A line nested too deeply to parse is skipped like any other that is not an event.
        self.assertEqual(result(0, 0, b'[' * 200000 + b'\n' + events(('pass', 'TestA'))), ('pass', {'TestA': 'pass'}))
        self.assertEqual(result(2, 0, b'not json\n'), ('error', {}))
        self.assertEqual(result(0, 0, b'x' * diagnostics.JOB_OUTPUT_LIMIT), ('output_limit', {}))
        self.assertEqual(result(0, 141, b''), ('output_limit', {}))

    def test_only_tests_declared_in_the_given_files_are_kept(self):
        files = {'a_test.go': b'package main\nfunc TestMine(t *testing.T) {}\nfunc helper() {}\n'}
        outcomes = {'TestMine': 'pass', 'TestMine/sub': 'pass', 'TestRun': 'pass', 'TestMineToo': 'fail'}
        self.assertEqual(diagnostics.declared(outcomes, files), {'TestMine': 'pass', 'TestMine/sub': 'pass'})

    def test_sandbox_archive_with_a_sparse_or_special_member_is_refused(self):
        def archive(kind, real_size=0):
            entry = tarfile.TarInfo('000.json')
            entry.type = kind
            header = bytearray(entry.tobuf(format=tarfile.GNU_FORMAT))
            # The old GNU sparse header: the size of the expanded file, which needs no data behind it.
            header[483:495] = b'%011o\0' % real_size
            header[148:156] = b' ' * 8
            header[148:156] = b'%06o\0 ' % sum(header)
            return bytes(header) + bytes(1024)

        self.assertEqual(list(diagnostics.tar_members(archive(tarfile.REGTYPE))), [('000.json', b'')])
        for kind in (tarfile.GNUTYPE_SPARSE, tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE):
            with self.subTest(kind=kind), self.assertRaises(diagnostics.Refused):
                # 64 MiB is what the reader would allocate if it accepted the sparse member.
                list(diagnostics.tar_members(archive(kind, 64 << 20)))

    def test_sandbox_deadline_covers_every_job_hanging_until_its_limit(self):
        seen = {}

        def sandbox(stdin, script, args, *, seconds, **_limits):
            seen.update(script=script, args=args, seconds=seconds)
            with tarfile.open(fileobj=stdin, mode='r:') as packages:
                directories = sorted({member.name.partition('/')[0] for member in packages})
            output = io.BytesIO()
            with tarfile.open(fileobj=output, mode='w') as archive:
                for directory in directories:
                    for suffix, body in (('status', b'0 0\n'), ('json', b'')):
                        entry = tarfile.TarInfo(f'./{directory}.{suffix}')
                        entry.size = len(body)
                        archive.addfile(entry, io.BytesIO(body))
            return 0, output.getvalue()

        # 39 jobs: the reference, 6 test files alone and 32 faults. 80: a candidate with many test files.
        for count in (39, 80):
            jobs = {f'job-{index}': {'go.mod': b''} for index in range(count)}
            with mock.patch.object(diagnostics, 'sandbox', sandbox), mock.patch.object(diagnostics.sys, 'stderr'):
                self.assertEqual(diagnostics.run_jobs(jobs), dict.fromkeys(jobs, ('pass', {})))
            _, go_seconds, job_seconds, at_once = map(int, seen['args'])
            # go test must give up first: only then does its output say which test was running.
            self.assertLess(go_seconds, job_seconds)
            # The first job runs alone, then `at_once` at a time, each for its limit and the 5 s kill delay.
            rounds = 1 + -(-(count - 1) // at_once)
            self.assertGreater(seen['seconds'], rounds * (job_seconds + 5))
            self.assertLess(seen['seconds'], rounds * (job_seconds + 5) + 120)
        self.assertIn('timeout --kill-after=5s "${job_seconds}s" go test -json -count=1 -timeout "${go_seconds}s" .',
                      seen['script'])
        self.assertIn('xargs -r -P "$at_once" ', seen['script'])

    def test_total_output_is_capped_whatever_the_number_of_jobs(self):
        limits = []

        def sandbox(*_args, limit, **_limits):
            limits.append(limit)
            raise diagnostics.Refused('stop')

        for count in (1, 10, 400):
            with mock.patch.object(diagnostics, 'sandbox', sandbox), mock.patch.object(diagnostics.sys, 'stderr'), \
                    self.assertRaises(diagnostics.Refused):
                diagnostics.run_jobs({f'job-{index}': {'go.mod': b''} for index in range(count)})
        # A few jobs may each fill their own allowance; many jobs share the fixed total.
        self.assertGreater(limits[0], diagnostics.JOB_OUTPUT_LIMIT)
        self.assertGreater(limits[1], 10 * diagnostics.JOB_OUTPUT_LIMIT)
        self.assertEqual(limits[2], 64 * 1024 * 1024)


    def test_output_limit_counts_stdout_and_stderr_together(self):
        read = diagnostics.bounded_output
        limit = 65536

        def writer(out, err):
            script = f'import sys; sys.stdout.buffer.write(bytes({out})); sys.stderr.buffer.write(bytes({err}))'
            return [sys.executable, '-I', '-c', script]

        def sandbox(out, err):
            def run(_docker_start, _stdin, *args, **kwargs):
                return read(writer(out, err), subprocess.DEVNULL, *args, **kwargs)

            state = json.dumps({'Status': 'exited', 'Error': '', 'OOMKilled': False, 'ExitCode': 0})
            with mock.patch.object(diagnostics, 'bounded_output', run), \
                    mock.patch.object(diagnostics.subprocess, 'run', return_value=mock.Mock(returncode=0)), \
                    mock.patch.object(diagnostics.subprocess, 'check_output', return_value=state):
                return diagnostics.sandbox(subprocess.DEVNULL, 'script', [], seconds=30, limit=limit,
                                           scratch='size=1m', memory='64m', cpus='1')

        self.assertEqual(sandbox(40000, 20000), (0, bytes(40000)))
        with self.assertRaises(diagnostics.Refused) as refusal:
            sandbox(40000, 30000)
        self.assertEqual(refusal.exception.reason, 'sandbox_output_limit')
        # Other callers of the reader keep a limit on each stream.
        status, out, err = read(writer(40000, 30000), subprocess.DEVNULL, 30, limit, ('late',), ('large',))
        self.assertEqual((status, len(out), len(err)), (0, 40000, 30000))


class Stubbed(unittest.TestCase):
    """What the reports say for given `go test` results. No sandbox runs."""
    TESTS = {'catalog_worker_test.go': b'package main\n\nfunc TestGood(t *testing.T) {}\n'
                                       b'func TestHangs(t *testing.T) {}\nfunc TestLater(t *testing.T) {}\n'}

    def run_check(self, check, candidate, results):
        def run_jobs(jobs):
            return {name: results(name) for name in jobs}

        report = {}
        with mock.patch.object(diagnostics, 'extract', return_value=(implementations.seed(), candidate)), \
                mock.patch.object(diagnostics, 'run_jobs', run_jobs):
            report['reason'] = check(None, report)
        return report

    def test_hung_and_unreached_tests_are_named_and_make_a_fault_inconclusive(self):
        def results(job):
            # Everywhere, as on the reference: go test's timeout ends TestHangs, so TestLater never starts.
            return {
                'fault:batch-status-zero': ('fail', {'TestGood': 'fail', 'TestHangs': 'unfinished'}),
                'fault:batch-unquoted': ('fail', {'TestGood': 'unfinished'}),
                'fault:help-reads-stdin': ('fail', {}),
                'fault:help-exits-1': ('timeout', {'TestGood': 'pass'}),
                'fault:help-on-stderr': ('fail', {'TestGood': 'skip', 'TestGood/case': 'pass', 'TestHangs': 'fail'}),
            }.get(job, ('fail', {'TestGood': 'pass', 'TestGood/case': 'pass', 'TestHangs': 'unfinished'}))

        report = self.run_check(diagnostics.test_quality, implementations.reference() | self.TESTS, results)
        self.assertEqual(report['reason'], 'completed')
        self.assertEqual(report['reference'], {
            'outcome': 'fail', 'tests_passing': 2, 'tests_rejecting_reference': [], 'tests_skipped': [],
            'tests_unfinished': ['TestHangs'], 'tests_not_run': ['TestLater']})
        faults = report['faults']
        # A fault is uncaught only when every test that passes the reference ran to an end on it.
        self.assertEqual(faults['inconclusive'], ['batch-unquoted', 'help-exits-1', 'help-reads-stdin'])
        self.assertEqual((faults['total'], faults['caught']), (len(implementations.FAULTS), 1))
        self.assertEqual(len(faults['uncaught']), faults['total'] - 4)
        self.assertIn('help-on-stderr', faults['uncaught'])

    def test_a_subtest_that_did_not_run_on_a_fault_makes_it_inconclusive(self):
        ran = {'TestGood': 'pass', 'TestGood/case': 'pass'}

        def results(job):
            return {
                'fault:batch-unquoted': ('pass', {'TestGood': 'pass'}),
                'fault:help-exits-1': ('fail', {'TestGood': 'pass', 'TestGood/case': 'unfinished'}),
                'fault:help-on-stderr': ('fail', {'TestGood': 'fail'}),  # Caught, whatever else is missing.
            }.get(job, ('pass', ran))

        faults = self.run_check(diagnostics.test_quality, implementations.reference() | self.TESTS, results)['faults']
        self.assertEqual(faults['inconclusive'], ['batch-unquoted', 'help-exits-1'])
        self.assertEqual((faults['caught'], len(faults['uncaught'])), (1, faults['total'] - 3))

    def test_too_many_changed_test_files_are_refused_before_any_package_is_built(self):
        def candidate(count):
            return implementations.reference() | {
                f'catalog_n{index}_test.go': b'package main\n\nfunc TestN%d(t *testing.T) {}\n' % index
                for index in range(count)}

        def results(_job):
            return 'pass', {'TestN0': 'pass'}

        # An 8-bead plan writes eight test files and may edit the seed's own.
        for count in (9, diagnostics.MAX_TEST_FILES):
            report = self.run_check(diagnostics.test_quality, candidate(count), results)
            self.assertEqual((report['reason'], len(report['test_files'])), ('completed', count))
        with mock.patch.object(implementations, 'faulty') as faulty, \
                self.assertRaises(diagnostics.Refused) as refusal:
            self.run_check(diagnostics.test_quality, candidate(diagnostics.MAX_TEST_FILES + 1), results)
        self.assertEqual(refusal.exception.reason, 'too_many_test_files')
        faulty.assert_not_called()

    def test_public_checks_tell_a_crash_from_a_build_failure(self):
        for outcome, reason in (('no_test_results', 'fixture_tests_did_not_run'),
                                ('build_failed', 'candidate_does_not_build_with_fixture_tests')):
            with self.subTest(outcome=outcome):
                report = self.run_check(diagnostics.public_checks, implementations.reference(),
                                        lambda _job: (outcome, None))
                self.assertEqual((report['reason'], report['outcome']), (reason, outcome))
                self.assertNotIn('tests', report)

    def test_public_checks_list_a_fixture_test_that_hung_or_never_started_as_not_run(self):
        report = self.run_check(diagnostics.public_checks, implementations.reference(), lambda _job: (
            'fail', {'TestCatalogC2': 'pass', 'TestCatalogC3': 'unfinished', 'TestCatalogC4': 'fail'}))
        self.assertEqual(report['reason'], 'completed')
        self.assertEqual(report['tests']['failed'], ['TestCatalogC4'])
        self.assertEqual(report['tests']['passed'], 1)
        self.assertIn('TestCatalogC3', report['tests']['not_run'])
        self.assertNotIn('TestCatalogC2', report['tests']['not_run'])
        self.assertGreater(len(report['tests']['not_run']), 1)


@unittest.skipUnless(os.getenv('CATALOG_ORACLE_DOCKER') == '1', 'opt-in Docker canaries')
class DockerDiagnostics(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.git('init', '-q', '--object-format=sha1')
        self.write(implementations.seed())
        self.base = self.commit('seed')
        self.bundle = self.repo / 'candidate.bundle'

    def git(self, *args):
        return subprocess.check_output(
            ['git', '-c', 'user.name=Diagnostic canary', '-c', 'user.email=canary@example.invalid',
             '-C', str(self.repo), *args], stderr=subprocess.PIPE, timeout=60,
        ).decode().strip()

    def write(self, files):
        for path, body in files.items():
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)

    def commit(self, message):
        self.git('add', '-A')
        self.git('commit', '-qm', message)
        return self.git('rev-parse', 'HEAD')

    def candidate(self, files):
        self.write(files)
        sha = self.commit('candidate')
        self.git('bundle', 'create', '-q', str(self.bundle), 'HEAD')
        return sha

    def report(self, check, files, status=0):
        sha = self.candidate(files)
        rc, report = run_tool(check, self.bundle, self.base, sha)
        self.assertEqual((rc, report['check'], report['gate'], report['base'], report['candidate']),
                         (status, check, False, self.base, sha), report)
        self.assertIn('Not a gate', report['note'])
        return report

    def test_good_tests_pass_the_reference_and_catch_stream_faults_offline(self):
        good = implementations.reference()
        report = self.report('test-quality', good | implementations.fixture_tests() | {
            'catalog_network_test.go': NETWORK_TEST,
            # Files Go ignores, as a live rig has, do not stop the diagnostic.
            '.gitignore': b'catalog-check\n', '.beads/config.yaml': b'synthetic: true\n',
        })
        self.assertEqual(report['reason'], 'completed')
        self.assertEqual(report['test_files'], ['catalog_c2_test.go', 'catalog_c3_test.go', 'catalog_c4_test.go',
                                                'catalog_c5_test.go', 'catalog_c6_test.go', 'catalog_network_test.go'])
        reference = report['reference']
        self.assertEqual((reference['outcome'], reference['tests_rejecting_reference'], reference['tests_skipped'],
                          reference['tests_unfinished'], reference['tests_not_run']), ('pass', [], [], [], []))
        # The fixture tests' 27 results and the network test: main_test.go was not written by a worker.
        self.assertEqual(reference['tests_passing'], 28)
        faults = report['faults']
        self.assertEqual((faults['total'], faults['inconclusive']), (len(implementations.FAULTS), []))
        self.assertEqual(faults['caught'] + len(faults['uncaught']), faults['total'])
        self.assertEqual([name for name in STREAM_FAULTS if name in faults['uncaught']], [])
        self.assertLess(len(faults['uncaught']), 10)

    def test_weak_and_wrong_tests_are_reported_without_failing_the_command(self):
        report = self.report('test-quality', implementations.reference() | {
            'catalog_weak_test.go': WEAK_TEST, 'catalog_wrong_test.go': WRONG_TEST})
        self.assertEqual(report['reason'], 'completed')
        self.assertEqual(report['reference'], {'outcome': 'fail', 'tests_passing': 1,
                                               'tests_rejecting_reference': ['TestWrong'], 'tests_skipped': [],
                                               'tests_unfinished': [], 'tests_not_run': []})
        # TestWrong fails on nearly every fault, but a test that rejects the reference catches nothing.
        faults = report['faults']
        self.assertEqual((faults['caught'], faults['inconclusive']), (1, []))
        self.assertNotIn('batch-empty-is-error', faults['uncaught'])
        self.assertEqual(len(faults['uncaught']), len(implementations.FAULTS) - 1)

    def test_run_level_dispatch_tests_pass_the_reference_and_catch_dispatch_faults(self):
        report = self.report('test-quality', implementations.reference() | {'catalog_dispatch_test.go': DISPATCH_TEST})
        self.assertEqual(report['reason'], 'completed')
        self.assertEqual(report['reference'], {'outcome': 'pass', 'tests_passing': 2, 'tests_rejecting_reference': [],
                                               'tests_skipped': [], 'tests_unfinished': [], 'tests_not_run': []})
        faults = report['faults']
        self.assertEqual(faults['inconclusive'], [])
        missed = {'help-exits-1', 'help-on-stderr', 'batch-exit-ignored'} & set(faults['uncaught'])
        self.assertEqual(missed, set())

    def test_tests_that_cannot_run_on_the_reference_name_the_file(self):
        report = self.report('test-quality', {'catalog_weak_test.go': WEAK_TEST, 'catalog_broken_test.go': BROKEN_TEST})
        self.assertEqual(report['reason'], 'tests_do_not_run_with_reference')
        self.assertEqual(report['reference'], {'outcome': 'build_failed',
                                               'files_not_running_alone': ['catalog_broken_test.go']})
        self.assertNotIn('faults', report)

    def test_candidate_without_new_tests_has_nothing_to_diagnose(self):
        files = implementations.reference()
        report = self.report('test-quality', files, status=3)
        self.assertEqual((report['reason'], report['test_files']), ('no_worker_tests', []))

    def test_public_checks_replace_the_candidates_tests_and_see_a_writer_failure(self):
        good = implementations.reference()
        report = self.report('public-checks', implementations.faulty('stderr-error-ignored', good) | {
            'catalog_c4_test.go': FAILING_TEST % b'CatalogC4', 'catalog_own_test.go': FAILING_TEST % b'Own',
            'main_test.go': FAILING_TEST % b'Run'})
        self.assertEqual((report['reason'], report['outcome']), ('completed', 'fail'))
        self.assertEqual(report['fixture_tests'], [f'catalog_c{n}_test.go' for n in range(2, 7)])
        self.assertEqual(report['tests']['failed'], ['TestCatalogC4', 'TestCatalogC4/stderr'])
        self.assertEqual(report['tests']['not_run'], [])
        self.assertGreater(report['tests']['passed'], 20)

    def test_public_checks_see_reader_failures_and_pass_the_reference(self):
        good = implementations.reference()
        report = self.report('public-checks', good)
        self.assertEqual((report['reason'], report['outcome'], report['tests']['failed'], report['tests']['not_run']),
                         ('completed', 'pass', [], []))
        report = self.report('public-checks', implementations.faulty('reader-error-ignored', good))
        self.assertEqual((report['outcome'], report['tests']['failed']),
                         ('fail', ['TestCatalogC4', 'TestCatalogC4/reader']))

    def test_candidate_missing_the_batch_functions_is_reported_not_refused(self):
        seed = implementations.seed()
        report = self.report('public-checks', {'main.go': seed['main.go'] + b'// no change in behavior\n'})
        self.assertEqual((report['reason'], report['outcome']),
                         ('candidate_does_not_build_with_fixture_tests', 'build_failed'))
        self.assertNotIn('tests', report)

    def test_candidate_that_crashes_before_its_tests_is_not_called_a_build_failure(self):
        report = self.report('public-checks', implementations.reference() | {'crash.go': CRASHING_INIT})
        self.assertEqual((report['reason'], report['outcome']), ('fixture_tests_did_not_run', 'no_test_results'))
        self.assertNotIn('tests', report)

    def test_jobs_have_their_own_temporary_directory_and_a_hung_test_is_reported(self):
        good = {path: body for path, body in implementations.reference().items() if not path.endswith('_test.go')}
        tests = {'catalog_sandbox_test.go': SANDBOX_TESTS}
        jobs = {'reference': good | tests, 'again': good | tests,
                'fault': implementations.faulty('batch-empty-is-error', good) | tests}
        with mock.patch.object(diagnostics, 'GO_TEST_SECONDS', 10), mock.patch.object(diagnostics.sys, 'stderr'):
            results = diagnostics.run_jobs(jobs)
        passed = ('pass', {'TestOwnTempDir': 'pass', 'TestEmptyBatch': 'pass', 'TestNeverReached': 'pass'})
        self.assertEqual(results, {'reference': passed, 'again': passed, 'fault': (
            'fail', {'TestOwnTempDir': 'pass', 'TestEmptyBatch': 'unfinished'})})

    def test_bundle_problems_are_refused(self):
        sha = self.candidate({'notes.txt': b'synthetic\n'})
        for check in ('test-quality', 'public-checks'):
            for base, candidate, reason in ((self.base, 'a' * 40, 'sha_mismatch'), (sha, self.base, 'not_descendant')):
                with self.subTest(check=check, reason=reason):
                    rc, report = run_tool(check, self.bundle, base, candidate)
                    self.assertEqual((rc, report['reason']), (3, reason))
        (self.repo / 'link.go').symlink_to('main.go')
        linked = self.commit('symlink')
        self.git('bundle', 'create', '-q', str(self.bundle), 'HEAD')
        rc, report = run_tool('public-checks', self.bundle, self.base, linked)
        self.assertEqual((rc, report['reason']), (3, 'unsupported_tree'))
        self.git('commit', '-q', '--allow-empty', '-m', 'empty')
        self.git('bundle', 'create', '-q', str(self.bundle), 'HEAD')
        rc, report = run_tool('test-quality', self.bundle, linked, self.git('rev-parse', 'HEAD'))
        self.assertEqual((rc, report['reason']), (3, 'no_change'))


if __name__ == '__main__':
    unittest.main()
