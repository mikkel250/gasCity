"""Benchmark oracle canaries. Run with BENCH_ORACLE_DOCKER=1 for the Docker cases.

    python3 -B -m unittest discover -s infra/tests -p test_bench_oracle.py -v

Without Docker, the runner protocol is still tested if Go is installed. Every
suite here is synthetic. A test that needs a suite "inside benchmark/dev"
copies the oracle into a temporary checkout, because bench.py offers no way to
name another directory as the public one.
"""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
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
ORACLE = ROOT / 'infra/oracle'
sys.path[:0] = [str(ROOT), str(ORACLE)]
import bench  # noqa: E402
from infra.reviewer.repro import command_sandbox  # noqa: E402

DOCKER = os.getenv('BENCH_ORACLE_DOCKER') == '1'
# Everything a verdict may hold for a suite outside benchmark/dev.
HASHES = {'schema', 'result', 'image', 'base', 'candidate', 'suite_sha256', 'tree', 'base_tree'}
PROGRAM = r'''package main

import (
	"fmt"
	"io"
	"os"
	"os/exec"
	"strconv"
	"syscall"
	"time"
)

func touch(mib int) []byte {
	block := make([]byte, mib<<20)
	for i := range block {
		block[i] = 1
	}
	return block
}

func main() {
	mode := ""
	if len(os.Args) > 1 {
		mode = os.Args[1]
	}
	switch mode {
	case "tostderr":
		io.Copy(os.Stderr, os.Stdin)
	case "noise":
		io.Copy(os.Stdout, os.Stdin)
		os.Stderr.WriteString("noise\n")
	case "code":
		io.Copy(os.Stdout, os.Stdin)
		os.Exit(1)
	case "slow":
		time.Sleep(time.Hour)
	case "big", "huge":
		size := 96
		if mode == "huge" {
			size = 700
		}
		block := touch(size)
		io.Copy(os.Stdout, os.Stdin)
		os.Stdout.Write(block[:0])
	case "flood":
		block := touch(1)
		for {
			if _, err := os.Stdout.Write(block); err != nil {
				os.Exit(3)
			}
		}
	case "spool": // keeps its input in a file instead of in memory, wherever one can be made
		for _, dir := range []string{"/tmp", "/dev/shm", "/dev/mqueue", "/var/tmp", "/"} {
			if file, err := os.CreateTemp(dir, "spool"); err == nil {
				io.Copy(file, os.Stdin)
				file.Seek(0, 0)
				io.Copy(os.Stdout, file)
				return
			}
		}
		os.Exit(3)
	case "spawn": // leaves a process behind, outside this one's group and pipes
		child := exec.Command("/proc/self/exe", "slow")
		child.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
		if err := child.Start(); err != nil {
			os.Exit(3)
		}
		io.Copy(os.Stdout, os.Stdin)
	case "count": // how many processes there are
		entries, _ := os.ReadDir("/proc")
		count := 0
		for _, entry := range entries {
			if _, err := strconv.Atoi(entry.Name()); err == nil {
				count++
			}
		}
		fmt.Println(count)
	default:
		io.Copy(os.Stdout, os.Stdin)
	}
}
'''
ECHO = 'package main\nimport ("io"; "os")\nfunc main(){io.Copy(os.Stdout, os.Stdin)}\n'


def case(name, mode='echo', requirements=('R1',), **fields):
    return {'id': name, 'requirements': list(requirements), 'args': [mode], 'stdin': 'in\n', 'exit': 0,
            'stdout': 'in\n', 'stderr': '', **fields}


def suite_bytes(*cases):
    return json.dumps({'schema': 1, 'cases': list(cases)}).encode()


def parsed(**fields):
    return bench.parse_suite(suite_bytes(case('one', **fields)))[0]


def result(stdout=b'in\n', stderr=b'', **fields):
    streams = {name: {'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)}
               for name, data in (('stdout', stdout), ('stderr', stderr))}
    return {'exit': 0, 'timed_out': False, 'peak_rss_kib': 1024, **streams, **fields}


def run_bench(*args, runner=ORACLE / 'bench.py', env=None, stdin=None, expect_json=True):
    with subprocess.Popen(['python3', '-I', '-B', str(runner), *map(str, args)], env=env,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        try:
            stdout, stderr = process.communicate(stdin, timeout=600)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.communicate(timeout=30)
            raise
    assert_no_containers(process.pid)
    return process.returncode, json.loads(stdout) if expect_json else stdout, stderr


def assert_no_containers(pid):
    if DOCKER:
        left = subprocess.check_output(
            ['docker', 'ps', '-aq', '--filter', f'label=org.gascity.oracle.pid={pid}'], timeout=15)
        if left:
            raise AssertionError(f'the oracle left Docker containers: {left!r}')


class Generator(unittest.TestCase):
    def test_placeholders(self):
        gen = {'header': 'h\n', 'repeat': 3, 'start': '2026-01-01T23:59:59Z', 'step_seconds': 1,
               'block': ['{t} {i} {i%2} {i%2+1:03}'], 'footer': 'f\n'}
        self.assertEqual(bench.expand_stdin(gen), (b'h\n2026-01-01T23:59:59Z 0 0 001\n'
                                                   b'2026-01-02T00:00:00Z 1 1 002\n'
                                                   b'2026-01-02T00:00:01Z 2 0 001\nf\n'))

    def test_generated_input_is_the_same_in_every_process(self):
        gen = {'header': 'log\n', 'repeat': 2000, 'seed': 7, 'step_seconds': 90,
               'block': ['{t} RECV AB-{r%900+100} {r%50+1} W{i%3+1}', '{t} SHIP AB-{i%900+100:04} {r%9+1} W1']}
        # Pinned: a change to the generator would silently change what every suite tests.
        pinned = 'ebcb4e8f36e07acabe58c25cef53d46343b6041e07f1d441785915aca2095a33'
        program = ('import hashlib, json, sys\nsys.path.insert(0, sys.argv[1])\nimport bench\n'
                   'print(hashlib.sha256(bench.expand_stdin(json.loads(sys.argv[2]))).hexdigest())')
        digests = {subprocess.check_output(
            ['python3', '-I', '-B', '-c', program, str(ORACLE), json.dumps(gen)],
            env={**os.environ, 'PYTHONHASHSEED': seed}, text=True).strip() for seed in ('1', '2', 'random')}
        self.assertEqual(digests, {hashlib.sha256(bench.expand_stdin(gen)).hexdigest()})
        self.assertEqual(digests, {pinned})

    def test_random_values_depend_only_on_the_seed(self):
        gen = {'repeat': 50, 'seed': 7, 'block': ['{r%1000}']}
        self.assertEqual(bench.expand_stdin(gen), bench.expand_stdin(dict(gen)))
        self.assertNotEqual(bench.expand_stdin(gen), bench.expand_stdin({**gen, 'seed': 8}))

    def test_limit_counts_all_utf8_bytes(self):
        gen = {'header': 'h', 'repeat': 1, 'block': ['é'], 'footer': 'f'}
        with mock.patch.object(bench, 'STDIN_LIMIT', 5):
            self.assertEqual(bench.expand_stdin(gen), 'hé\nf'.encode())
            for change in ({'header': 'hhhhh'}, {'footer': 'ff'}, {'block': ['éé']}):
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'more than 64 MiB'):
                    bench.expand_stdin({**gen, **change})

    def test_bad_generators_are_refused(self):
        for gen in ({'repeat': 0, 'block': ['x']}, {'repeat': 1, 'block': []}, {'repeat': 1, 'block': ['x'], 'x': 1},
                    {'repeat': True, 'block': ['x']}, {'repeat': 1_000_000, 'block': ['x' * 100]},
                    {'repeat': 2, 'block': ['{t}'], 'start': '9999-12-31T23:59:59Z'}):
            with self.subTest(gen=str(gen)[:60]), self.assertRaises(ValueError):
                bench.expand_stdin(gen)


class Suites(unittest.TestCase):
    def test_a_sound_suite_is_read(self):
        one = parsed(memory_mib=64, timeout_seconds=30, requirements=['R1', 'R2', 'R1'])
        self.assertEqual((one['memory_kib'], one['timeout'], one['requirements']), (64 * 1024, 30, ('R1', 'R2')))
        self.assertEqual(one['stdout'], (hashlib.sha256(b'in\n').hexdigest(), 3))
        hashed = case('one', stdout_sha256='0' * 64, stdout_bytes=70000)
        del hashed['stdout']
        self.assertEqual(bench.parse_suite(suite_bytes(hashed))[0]['stdout'], ('0' * 64, 70000))
        self.assertEqual(len(bench.parse_suite(suite_bytes(*(case(f'c{n}') for n in range(200))))), 200)
        for name in sorted(path.name for path in bench.DEV.iterdir() if (path / 'suite.json').exists()):
            with self.subTest(task=name):
                self.assertTrue(bench.parse_suite((bench.DEV / name / 'suite.json').read_bytes()))

    def test_an_empty_or_malformed_suite_is_refused_without_quoting_it(self):
        marker = 'secret-' + uuid.uuid4().hex
        bodies = [b'', b'{', b'[]', suite_bytes(), b'{"schema": 1, "cases": [], "cases": []}',
                  json.dumps({'schema': 2, 'cases': [case(marker)]}).encode(),
                  json.dumps({'schema': 1, 'cases': [case(marker)], 'extra': 1}).encode(),
                  suite_bytes(*(case(f'c{n}') for n in range(201))), suite_bytes(case(marker), case(marker))]
        for change in ({'exit': 126}, {'exit': True}, {'stdin_gen': {}}, {'memory_mib': 0}, {'memory_mib': 257},
                       {'timeout_seconds': 121}, {'surprise': 1}, {'args': marker}, {'args': ['a\0b']},
                       {'requirements': []}, {'requirements': ['R 1']}, {'id': marker + ' x'},
                       {'stdout_sha256': '0' * 64}, {'stderr_bytes': 0}, {'stdin': '\ud800'}, {'args': ['x'] * 65}):
            bodies.append(suite_bytes(case(marker, **change)))
        for body in bodies:
            with self.subTest(body=body[:80]), self.assertRaises(ValueError) as refused:
                bench.parse_suite(body)
            self.assertEqual(str(refused.exception), 'invalid suite')
            self.assertIsNone(refused.exception.__context__)

    def test_only_benchmark_dev_is_public(self):
        with tempfile.TemporaryDirectory() as temp:
            outside = Path(temp).resolve() / 'suite.json'
            outside.write_bytes(suite_bytes(case('one')))
            self.assertEqual(bench.locate_suite(outside), ('private', outside))
            self.assertEqual(bench.locate_suite(bench.DEV / 'D1/suite.json')[0], 'dev')
            link = Path(temp) / 'dev'
            link.symlink_to(bench.DEV, target_is_directory=True)
            self.assertEqual(bench.locate_suite(link / 'D1/suite.json')[0], 'dev')
            for inside in (ROOT / 'benchmark/README.md', ROOT / 'infra/oracle/README.md', outside.with_name('missing')):
                with self.subTest(path=inside), self.assertRaises(bench.Refused) as refused:
                    bench.locate_suite(inside)
                self.assertEqual(refused.exception.reason, 'invalid_suite')
            # A link out of the public directory does not make its target public.
            public = Path(temp).resolve() / 'public'
            public.mkdir()
            (public / 'suite.json').symlink_to(outside)
            (public / 'own.json').write_bytes(b'{}')
            with mock.patch.object(bench, 'DEV', public):
                self.assertEqual(bench.locate_suite(public / 'own.json'), ('dev', public / 'own.json'))
                self.assertEqual(bench.locate_suite(public / 'suite.json'), ('private', outside))


class Outcomes(unittest.TestCase):
    def test_each_kind_of_failure_has_its_own_name(self):
        limited = parsed(memory_mib=32)
        for expected, fields, one, oom in (
                ('pass', {}, parsed(), False),
                ('exit', {'exit': 1}, parsed(), False),
                ('exit', {'exit': 1, 'stdout': b'other'}, parsed(), False),
                ('stdout', {'stdout': b'other'}, parsed(), False),
                ('stdout', {'stdout': b'', 'stderr': b'in\n'}, parsed(), False),
                ('stderr', {'stderr': b'noise\n'}, parsed(), False),
                ('timeout', {'timed_out': True, 'exit': -1}, parsed(), False),
                ('output_limit', {'failed': 'output limit'}, parsed(), False),
                ('killed', {'failed': 'killed', 'exit': -1}, parsed(), False),
                ('killed', {'failed': 'killed', 'exit': -1}, parsed(), True),
                ('killed', {'failed': 'killed', 'exit': -1}, limited, False),
                ('memory', {'failed': 'killed', 'exit': -1}, limited, True),
                ('open_pipes', {'failed': 'output pipes'}, parsed(), False),
                ('not_started', {'failed': 'start'}, parsed(), False),
                ('pass', {'peak_rss_kib': 32 * 1024}, limited, False),
                ('memory', {'peak_rss_kib': 32 * 1024 + 1}, limited, False),
                ('pass', {'peak_rss_kib': 10 ** 9}, parsed(), False),
                ('stdout', {'peak_rss_kib': 10 ** 9, 'stdout': b'other'}, limited, False)):
            with self.subTest(expected=expected, fields=fields):
                self.assertEqual(bench.outcome(one, result(**fields), oom), expected)

    def test_a_stream_of_the_right_length_and_wrong_bytes_differs(self):
        self.assertEqual(bench.outcome(parsed(), result(stdout=b'ni\n'), False), 'stdout')
        wrong_size = result()
        wrong_size['stderr']['bytes'] = 1
        self.assertEqual(bench.outcome(parsed(), wrong_size, False), 'stderr')

    def test_a_case_that_did_not_get_its_input_is_not_an_answer(self):
        for failed in ('input', 'execution', 'something new'):
            with self.subTest(failed=failed), self.assertRaises(bench.Refused) as refused:
                bench.outcome(parsed(), result(failed=failed), False)
            self.assertEqual((refused.exception.reason, refused.exception.status), ('infra_error', 3))

    def test_the_reason_does_not_depend_on_case_order(self):
        kinds = ['not_started', 'open_pipes', 'killed', 'timeout', 'output_limit', 'memory', 'stderr']
        reasons = ['case_not_started', 'case_open_pipes', 'case_killed', 'case_timeout', 'case_output_limit',
                   'case_memory_limit', 'case_mismatch']
        for count in range(1, len(kinds) + 1):
            self.assertEqual(bench.reason_for(['pass', *kinds[:count]]), reasons[count - 1])
            self.assertEqual(bench.reason_for([*reversed(kinds[:count]), 'pass']), reasons[count - 1])

    def test_results_that_are_cut_short_or_altered_are_infrastructure_failures(self):
        lines = [json.dumps(result()).encode() + b'\n' for _ in range(3)]
        sound = b''.join(lines) + hashlib.sha256(b''.join(lines)).hexdigest().encode() + b'\n'
        self.assertEqual(len(bench.parse_results(sound, 3)), 3)
        for damaged, count in ((sound, 2), (sound, 4), (sound[:-1], 3), (b''.join(lines), 3), (b'', 0),
                               (sound.replace(b'1024', b'1025', 1), 3), (sound + b'\n', 3)):
            with self.subTest(damaged=damaged[-40:], count=count), self.assertRaises(bench.Refused) as refused:
                bench.parse_results(damaged, count)
            self.assertEqual(refused.exception.reason, 'infra_error')
        for wrong in ({'exit': '0'}, {'timed_out': 0}, {'stdout': {'sha256': 'x'}}, {'surprise': 1}):
            body = json.dumps({**result(), **wrong}).encode() + b'\n'
            with self.subTest(wrong=wrong), self.assertRaises(bench.Refused):
                bench.parse_results(body + hashlib.sha256(body).hexdigest().encode() + b'\n', 1)


class Verdicts(unittest.TestCase):
    """What the command prints when it fails before Docker is needed."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name).resolve()
        self.marker = 'secret-' + uuid.uuid4().hex
        self.suite = self.temp / 'suite.json'
        self.suite.write_bytes(suite_bytes(case(self.marker, requirements=[self.marker], stdout=self.marker)))
        self.suite.chmod(0o600)
        self.shas = 'b' * 40, 'a' * 40

    def digest(self, path=None):
        return hashlib.sha256((path or self.suite).read_bytes()).hexdigest()

    def refused(self, *args, keys=frozenset(), **options):
        status, verdict, stderr = run_bench(*args, **options)
        self.assertEqual((status, verdict['result'], stderr), (3, 'infra', b''), verdict)
        self.assertEqual(set(verdict) - {'base', 'candidate', 'suite_sha256'}, {'schema', 'result', 'image', *keys})
        self.assertNotIn(self.marker, json.dumps(verdict))
        return verdict

    def test_a_private_suite_reveals_nothing_on_any_refusal(self):
        missing = self.temp / 'missing.bundle'
        for args in ((), ('score',), ('score', '--unknown'), ('nonsense', missing, self.suite, *self.shas),
                     ('score', '--reveal', 'all', '--suite-sha256', self.digest(), missing, self.suite, *self.shas),
                     ('score', '--suite-sha256', self.digest(), missing, self.suite, 'HEAD', 'a' * 40),
                     ('score', '--suite-sha256', self.digest(), missing, self.suite, 'a' * 40, 'a' * 40),
                     ('score', '--suite-sha256', '0' * 64, missing, self.suite, *self.shas),
                     ('score', '--suite-sha256', self.digest(), missing, self.suite, *self.shas),
                     ('score', '--reveal', 'dev', '--suite-sha256', self.digest(), missing, self.suite, *self.shas)):
            with self.subTest(args=args[:3]):
                self.refused(*args)

    def test_a_private_suite_must_be_private_and_sound(self):
        missing = self.temp / 'missing.bundle'
        self.suite.chmod(0o644)
        self.refused('score', '--suite-sha256', self.digest(), missing, self.suite, *self.shas)
        self.suite.chmod(0o600)
        for body in (b'', suite_bytes(), suite_bytes(case(self.marker, exit=126)),
                     suite_bytes(case(self.marker, stdin_gen={'repeat': 1, 'block': [self.marker], 'x': 1}))):
            with self.subTest(body=body[:40]):
                self.suite.write_bytes(body)
                self.assertNotIn('suite_sha256', self.refused(
                    'score', '--suite-sha256', self.digest(), missing, self.suite, *self.shas))
        self.suite.write_bytes(suite_bytes(case(self.marker)))
        link = self.temp / 'link.json'
        link.symlink_to(self.suite)
        self.suite.with_name('fifo').touch()
        for suite in (self.temp, self.temp / 'absent.json'):
            self.refused('score', '--suite-sha256', self.digest(), missing, suite, *self.shas)

    def test_a_suite_elsewhere_in_the_checkout_is_refused(self):
        with tempfile.NamedTemporaryFile(dir=ORACLE) as inside:
            inside.write(self.suite.read_bytes())
            inside.flush()
            self.refused('score', '--reveal', 'dev', '--suite-sha256', self.digest(),
                         self.temp / 'missing', inside.name, *self.shas)

    def test_a_dev_suite_gives_its_reason_only_when_asked(self):
        suite = bench.DEV / 'D1/suite.json'
        missing = self.temp / 'missing.bundle'
        self.refused('score', '--suite-sha256', self.digest(suite), missing, suite, *self.shas)
        for reason, args in (('invalid_bundle', ('--suite-sha256', self.digest(suite), missing, suite, *self.shas)),
                             ('suite_mismatch', ('--suite-sha256', '0' * 64, missing, suite, *self.shas)),
                             ('invalid_sha', ('--suite-sha256', self.digest(suite), missing, suite, 'HEAD', 'a' * 40)),
                             ('no_change', ('--suite-sha256', self.digest(suite), missing, suite, 'a' * 40, 'a' * 40))):
            with self.subTest(reason=reason):
                verdict = self.refused('score', '--reveal', 'dev', *args, keys={'reason'})
                self.assertEqual(verdict['reason'], reason)

    def test_no_error_or_signal_can_print_more_than_a_verdict(self):
        def fails(_args, _report):
            raise RuntimeError(self.marker)

        def interrupted(_args, report):
            report.detail['cases'] = {self.marker: 'stdout'}
            try:
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(5)
            finally:
                os.kill(os.getpid(), signal.SIGINT)  # a second signal changes nothing
                time.sleep(0.1)

        def two_at_once(_args, report):
            report.detail['cases'] = {self.marker: 'stdout'}
            # Both are pending when the first handler runs, which is when Python
            # would report the second on stderr if the first had set SIG_IGN.
            with bench.defer_interrupts():
                os.kill(os.getpid(), signal.SIGHUP)
                os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(5)

        handlers = {sig: signal.getsignal(sig) for sig in bench.STOP_SIGNALS}
        self.addCleanup(lambda: [signal.signal(sig, handler) for sig, handler in handlers.items()])
        argv = ['score', '--suite-sha256', '0' * 64, 'bundle', str(self.suite), *self.shas]
        for work in (fails, interrupted, two_at_once):
            with self.subTest(work=work.__name__), mock.patch.object(bench, 'score', work), \
                    contextlib.redirect_stdout(io.StringIO()) as stdout, \
                    contextlib.redirect_stderr(io.StringIO()) as stderr:
                status = bench.main(argv)
            self.assertEqual((status, stderr.getvalue()), (3, ''))
            self.assertEqual(json.loads(stdout.getvalue()), {'schema': 1, 'result': 'infra', 'image': bench.IMAGE})

    def test_a_signal_after_the_work_still_gives_one_verdict(self):
        handlers = {sig: signal.getsignal(sig) for sig in bench.STOP_SIGNALS}
        self.addCleanup(lambda: [signal.signal(sig, handler) for sig, handler in handlers.items()])

        def late():
            try:
                raise bench.Refused('case_mismatch', 1)
            finally:
                signal.signal(signal.SIGTERM, bench.interrupted)
                os.kill(os.getpid(), signal.SIGTERM)

        self.assertEqual(bench.guarded(late), ('infra', 'interrupted'))
        self.assertEqual(bench.guarded(lambda: None), ('pass', 'pass'))
        self.assertEqual(signal.getsignal(signal.SIGTERM), bench.ignore_signal)
        # The signal arrives after the work is done, while the verdict is being prepared.
        real, arrived = signal.signal, []

        def racing(sig, handler):
            if handler is bench.ignore_signal and not arrived:
                arrived.append(sig)
                bench.interrupted(sig, None)
            return real(sig, handler)

        with mock.patch.object(bench.signal, 'signal', racing):
            self.assertEqual(bench.guarded(lambda: None), ('infra', 'interrupted'))
        self.assertTrue(arrived)

    def test_repro_refuses_a_bad_request(self):
        requests = [b'', b'[]', json.dumps({'schema': 1, 'cases': [{'id': 'F1'}]}).encode()]
        entry = {'id': 'F1', 'args': [], 'stdin': '', 'exit': 0, 'stdout': '', 'stderr': ''}
        for change in ({'exit': 256}, {'args': ['x'] * 17}, {'stdout': 'x' * 65537}, {'requirements': ['R1']},
                       {'stdin_gen': {'repeat': 1, 'block': ['x']}}, {'memory_mib': 1}):
            requests.append(json.dumps({'schema': 1, 'cases': [{**entry, **change}]}).encode())
        requests.append(json.dumps({'schema': 1, 'cases': [entry, entry]}).encode())
        for request in requests:
            with self.subTest(request=request[:60]):
                status, verdict, stderr = run_bench('repro', self.temp / 'missing', *self.shas, stdin=request)
                self.assertEqual((status, verdict, stderr),
                                 (3, {'schema': 1, 'result': 'infra', 'reason': 'invalid_request'}, b''))
        status, verdict, _ = run_bench('repro', self.temp / 'missing', *self.shas,
                                       stdin=json.dumps({'schema': 1, 'cases': []}).encode())
        self.assertEqual((status, verdict), (0, {'schema': 1, 'results': {}}))
        status, verdict, _ = run_bench('repro', self.temp / 'missing', *self.shas,
                                       stdin=json.dumps({'schema': 1, 'cases': [entry]}).encode())
        self.assertEqual((status, verdict['reason']), (3, 'invalid_bundle'))


@unittest.skipUnless(shutil.which('go'), 'needs a Go toolchain')
class Runner(unittest.TestCase):
    """benchrun on the host, against shell scripts. The container adds isolation, not protocol."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.runner = Path(cls.temp.name) / 'benchrun'
        subprocess.run(['go', 'build', '-o', str(cls.runner), str(bench.RUNNER_SOURCE)], check=True, timeout=300,
                       env={**os.environ, 'GOFLAGS': '', 'GOWORK': 'off'}, cwd=cls.temp.name)

    def run_cases(self, script, *cases, damage=None):
        # benchrun runs ./program and nothing else.
        directory = Path(self.temp.name) / uuid.uuid4().hex
        directory.mkdir()
        (directory / 'program').write_text('#!/bin/sh\n' + script)
        (directory / 'program').chmod(0o700)
        cases = bench.parse_suite(suite_bytes(*cases))
        request = io.BytesIO()
        bench.write_request(cases, request)
        frames = damage(request.getvalue()) if damage else request.getvalue()
        done = subprocess.run([str(self.runner)], cwd=directory, input=frames, capture_output=True, timeout=120)
        return cases, done

    def outcomes(self, script, *cases):
        cases, done = self.run_cases(script, *cases)
        self.assertEqual((done.returncode, done.stderr), (0, b''))
        results = bench.parse_results(done.stdout, len(cases))
        return [bench.outcome(one, got, False) for one, got in zip(cases, results, strict=True)]

    def test_each_case_is_a_process_with_its_own_arguments_and_input(self):
        script = 'case "$1" in echo) cat;; args) printf "%s|" "$@";; code) exit 7;; esac\n'
        self.assertEqual(self.outcomes(
            script, case('a', stdin='one\n', stdout='one\n'),
            case('b', 'args', args=['args', '', 'two words', 'é\n'], stdout='args||two words|é\n|'),
            case('c', 'code', exit=7, stdout=''), case('d', stdin='four\n', stdout='four\n'),
            case('e', 'code', stdout='')), ['pass', 'pass', 'pass', 'pass', 'exit'])

    def test_input_the_program_did_not_read_does_not_reach_the_next_case(self):
        big = {'repeat': 20000, 'block': ['{i} some input that nothing reads']}
        ignored = case('ignores', 'none', stdin_gen=big, stdout='')
        del ignored['stdin']
        self.assertEqual(self.outcomes('[ "$1" = echo ] && cat\nexit 0\n', ignored,
                                       case('after', stdin='next\n', stdout='next\n')), ['pass', 'pass'])

    def test_generated_input_arrives_whole_on_a_pipe(self):
        gen = {'repeat': 50000, 'seed': 3, 'block': ['{t} RECV AB-{r%900+100} {i}']}
        data = bench.expand_stdin(gen)
        generated = case('generated', stdin_gen=gen, stdout_sha256=hashlib.sha256(data).hexdigest(),
                         stdout_bytes=len(data))
        del generated['stdin'], generated['stdout']
        self.assertGreater(len(data), 1024 * 1024)
        self.assertEqual(self.outcomes('test -p /dev/fd/0 && cat\n', generated), ['pass'])

    def test_timeouts_and_output_limits_end_the_case_and_not_the_run(self):
        script = 'case "$1" in slow) sleep 60;; flood) exec yes;; *) cat;; esac\n'
        started = time.monotonic()
        self.assertEqual(self.outcomes(script, case('slow', 'slow', timeout_seconds=1), case('flood', 'flood'),
                                       case('fine')), ['timeout', 'output_limit', 'pass'])
        self.assertLess(time.monotonic() - started, 60)

    def test_a_program_that_cannot_start_is_reported(self):
        cases = bench.parse_suite(suite_bytes(case('one')))
        request = io.BytesIO()
        bench.write_request(cases, request)
        with tempfile.TemporaryDirectory() as empty:
            done = subprocess.run([str(self.runner)], cwd=empty, input=request.getvalue(),
                                  capture_output=True, timeout=60)
            self.assertEqual(bench.outcome(cases[0], bench.parse_results(done.stdout, 1)[0], False), 'not_started')
            # The program is not something an argument can choose.
            chosen = subprocess.run([str(self.runner), '/bin/cat'], cwd=empty, input=request.getvalue(),
                                    capture_output=True, timeout=60)
            self.assertEqual((chosen.returncode, chosen.stdout), (2, b''))

    def test_damaged_input_is_never_an_answer(self):
        def flip(frames):
            return frames.replace(b'in\n', b'ni\n', 1)

        cases, done = self.run_cases('cat\n', case('one'), case('two'), damage=flip)
        results = bench.parse_results(done.stdout, 2)
        self.assertEqual(results[0]['failed'], 'input')
        self.assertEqual(bench.outcome(cases[1], results[1], False), 'pass')
        for damage in (lambda frames: frames[:-10], lambda frames: frames + b'{"args":[]}\n',
                       lambda frames: frames.replace(b'"stdin_bytes": 3', b'"stdin_bytes": 3, "expect": 0', 1)):
            _, done = self.run_cases('cat\n', case('one'), damage=damage)
            self.assertEqual(done.returncode, 2)
            with self.assertRaises(bench.Refused):
                bench.parse_results(done.stdout, 1)

    def test_only_arguments_and_input_are_sent(self):
        marker = 'expected-' + uuid.uuid4().hex
        secret = case('name-' + marker, requirements=['R-' + marker], stdout=marker, stderr=marker,
                      memory_mib=99, timeout_seconds=77)
        request = io.BytesIO()
        bench.write_request(bench.parse_suite(suite_bytes(secret)), request)
        header, body, digest, end = request.getvalue().split(b'\n')
        self.assertEqual(json.loads(header), {'args': ['echo'], 'timeout_seconds': 77, 'stdin_bytes': 3})
        self.assertEqual((body, end), (b'in', b''))
        self.assertEqual(digest.decode(), hashlib.sha256(header + b'\nin\n').hexdigest())
        self.assertNotIn(marker.encode(), request.getvalue())


@unittest.skipUnless(DOCKER, 'opt-in Docker canaries')
class DockerCanaries(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name).resolve()
        self.repo = self.temp / 'repo'
        self.repo.mkdir()
        self.git('init', '-q', '--object-format=sha1')
        (self.repo / 'go.mod').write_text('module stockroom\n\ngo 1.23\n')
        self.base = self.commit('seed')
        self.bundle = self.temp / 'candidate.bundle'
        # A copy of the oracle in a checkout of its own, whose benchmark/dev holds this test's suite.
        self.checkout = self.temp / 'checkout'
        (self.checkout / 'infra/oracle').mkdir(parents=True)
        for name in ('bench.py', 'catalog.py', 'benchrun.go'):
            shutil.copy(ORACLE / name, self.checkout / 'infra/oracle' / name)
        self.dev = self.checkout / 'benchmark/dev/T1/suite.json'
        self.dev.parent.mkdir(parents=True)
        self.private = self.temp / 'private.json'
        self.marker = 'secret-' + uuid.uuid4().hex

    def git(self, *args):
        return subprocess.check_output(
            ['git', '-c', 'user.name=Oracle canary', '-c', 'user.email=canary@example.invalid',
             '-C', str(self.repo), *args], stderr=subprocess.PIPE).decode().strip()

    def commit(self, message):
        self.git('add', '--all')
        self.git('commit', '-qm', message)
        return self.git('rev-parse', 'HEAD')

    def seed_program(self, code):
        (self.repo / 'main.go').write_text(code)
        self.base = self.commit('base program')

    def candidate(self, code=PROGRAM):
        (self.repo / 'main.go').write_text(code)
        sha = self.commit('candidate')
        self.git('bundle', 'create', str(self.bundle), 'HEAD')
        return sha

    def score(self, cases, candidate, *, reveal=True, env=None):
        """Score against a dev suite with --reveal dev, or against a private suite without."""
        suite = self.dev if reveal else self.private
        suite.write_bytes(suite_bytes(*cases))
        suite.chmod(0o644 if reveal else 0o600)
        flags = ('--reveal', 'dev') if reveal else ()
        runner = (self.checkout if reveal else ROOT) / 'infra/oracle/bench.py'
        status, verdict, stderr = run_bench(
            'score', *flags, '--suite-sha256', hashlib.sha256(suite.read_bytes()).hexdigest(),
            self.bundle, suite, self.base, candidate, runner=runner, env=env)
        self.assertEqual(stderr, b'')
        self.assertEqual(status, {'pass': 0, 'fail': 1, 'infra': 3}[verdict['result']])
        if not reveal:
            self.assertLessEqual(set(verdict), HASHES, verdict)
        return verdict

    def docker_shim(self, action):
        # Run `action` in a wrapper around the real client, on this test's PATH only.
        directory = self.temp / 'shim'
        directory.mkdir(exist_ok=True)
        (directory / 'docker').write_text(
            f'#!{sys.executable}\nimport os, pathlib, signal, sys, time, uuid\n{action}'
            f'real = {shutil.which("docker")!r}\nos.execv(real, [real, *sys.argv[1:]])\n')
        (directory / 'docker').chmod(0o700)
        return dict(os.environ, PATH=f'{directory}{os.pathsep}{os.environ["PATH"]}')

    def test_a_known_good_candidate_passes_with_counts_for_each_requirement(self):
        candidate = self.candidate()
        cases = [case('a'), case('b', requirements=['R1', 'R2']), case('c', requirements=['R2']),
                 case('d', 'code', requirements=['R3'], exit=1)]
        verdict = self.score(cases, candidate)
        self.assertEqual((verdict['result'], verdict['reason'], verdict['total'], verdict['passed']),
                         ('pass', 'pass', 4, 4), verdict)
        self.assertEqual(verdict['requirements'], {'R1': {'passed': 2, 'total': 2}, 'R2': {'passed': 2, 'total': 2},
                                                   'R3': {'passed': 1, 'total': 1}})
        self.assertEqual(verdict['cases'], dict.fromkeys('abcd', 'pass'))
        self.assertEqual(verdict['tree'], self.git('rev-parse', f'{candidate}^{{tree}}'))
        self.assertEqual(verdict['base_tree'], self.git('rev-parse', f'{self.base}^{{tree}}'))
        # The seed has no Go program, so it cannot pass any case.
        self.assertEqual((verdict['base_built'], verdict['base_passed']), (False, 0))
        private = self.score(cases, candidate, reveal=False)
        self.assertEqual(private, {key: verdict[key] for key in HASHES})

    def test_the_last_case_fails_after_earlier_passes_and_every_case_still_runs(self):
        candidate = self.candidate()
        last = self.score([case('a'), case('b'), case('c', requirements=['R2']),
                           case('d', 'code', requirements=['R2'])], candidate)
        self.assertEqual((last['result'], last['reason'], last['passed'], last['total']), ('fail', 'case_mismatch', 3, 4))
        self.assertEqual(last['cases'], {'a': 'pass', 'b': 'pass', 'c': 'pass', 'd': 'exit'})
        self.assertEqual(last['requirements'], {'R1': {'passed': 2, 'total': 2}, 'R2': {'passed': 1, 'total': 2}})
        self.assertNotIn('base_built', last)
        first = self.score([case('a', 'code'), case('b', 'slow', timeout_seconds=1), case('c'), case('d')], candidate)
        self.assertEqual(first['cases'], {'a': 'exit', 'b': 'timeout', 'c': 'pass', 'd': 'pass'})

    def test_each_kind_of_wrong_result_is_reported_as_what_it_is(self):
        candidate = self.candidate()
        cases = [case('ok'), case('wrong-stream', 'tostderr'), case('extra-stderr', 'noise'), case('wrong-exit', 'code'),
                 case('too-slow', 'slow', timeout_seconds=2), case('too-big', 'big', memory_mib=32),
                 case('small-enough', memory_mib=32), case('big-unlimited', 'big'), case('endless', 'flood'),
                 case('past-the-container', 'huge', memory_mib=256), case('ended-by-kernel', 'huge'),
                 case('still-ok')]
        verdict = self.score(cases, candidate)
        self.assertEqual(verdict['cases'], {
            'ok': 'pass', 'wrong-stream': 'stdout', 'extra-stderr': 'stderr', 'wrong-exit': 'exit',
            'too-slow': 'timeout', 'too-big': 'memory', 'small-enough': 'pass', 'big-unlimited': 'pass',
            'endless': 'output_limit', 'past-the-container': 'memory', 'ended-by-kernel': 'killed',
            'still-ok': 'pass'})
        self.assertEqual((verdict['result'], verdict['reason'], verdict['passed']), ('fail', 'case_mismatch', 4))
        for mode, limits, reason in (('slow', {'timeout_seconds': 1}, 'case_timeout'),
                                     ('big', {'memory_mib': 32}, 'case_memory_limit')):
            with self.subTest(reason=reason):
                self.assertEqual(self.score([case('ok'), case('bad', mode, **limits)], candidate)['reason'], reason)

    def test_a_private_suite_gives_one_result_and_hashes_whatever_happens(self):
        secret = {'requirements': ['R-' + self.marker], 'stdin': self.marker + '\n', 'stdout': self.marker + '\n'}
        cases = [case('ok-' + self.marker, **secret), case('bad-' + self.marker, 'code', **secret),
                 case('slow-' + self.marker, 'slow', timeout_seconds=1, **secret),
                 case('big-' + self.marker, 'big', memory_mib=32, **secret)]
        candidate = self.candidate()
        tree = self.git('rev-parse', f'{candidate}^{{tree}}')
        for label, chosen, result_, env in (
                ('pass', cases[:1], 'pass', None), ('fail', cases, 'fail', None),
                ('timeout only', cases[2:3], 'fail', None), ('memory only', cases[3:], 'fail', None),
                ('docker start fails', cases, 'infra', self.docker_shim(
                    'if sys.argv[1] == "start":\n    print("daemon trouble", file=sys.stderr)\n    sys.exit(1)\n')),
                ('runner output cut short', cases, 'infra', self.docker_shim(
                    'if sys.argv[1] == "start" and "gascity-bench-" in sys.argv[-1]:\n'
                    '    print(\'{"exit": 0}\')\n    sys.exit(0)\n'))):
            with self.subTest(label=label):
                verdict = self.score(chosen, candidate, reveal=False, env=env)
                self.assertEqual(verdict['result'], result_)
                self.assertNotIn(self.marker, json.dumps(verdict))
                if result_ != 'infra':
                    self.assertEqual(verdict, {
                        'schema': 1, 'result': result_, 'image': bench.IMAGE, 'base': self.base, 'candidate': candidate,
                        'suite_sha256': hashlib.sha256(self.private.read_bytes()).hexdigest(), 'tree': tree,
                        **({'base_tree': self.git('rev-parse', f'{self.base}^{{tree}}')} if result_ == 'pass' else {})})
        broken = self.candidate('package main\nfunc main(){ ' + self.marker.replace('-', '_') + ' }\n')
        verdict = self.score(cases, broken, reveal=False)
        self.assertEqual((verdict['result'], set(verdict)), ('fail', HASHES - {'base_tree'}))
        # Asking does not help: only the place of the suite decides.
        self.private.write_bytes(suite_bytes(*cases))
        status, verdict, stderr = run_bench(
            'score', '--reveal', 'dev', '--suite-sha256', hashlib.sha256(self.private.read_bytes()).hexdigest(),
            self.bundle, self.private, self.base, broken)
        self.assertEqual((status, stderr, set(verdict)), (3, b'', {'schema', 'result', 'image'}))

    def test_an_interrupt_reveals_nothing_and_leaves_no_container(self):
        candidate = self.candidate()
        self.private.write_bytes(suite_bytes(
            case('ok-' + self.marker, requirements=['R-' + self.marker]),
            case('slow-' + self.marker, 'slow', timeout_seconds=120, stdout=self.marker)))
        self.private.chmod(0o600)
        command = ['python3', '-I', '-B', str(ORACLE / 'bench.py'), 'score', '--suite-sha256',
                   hashlib.sha256(self.private.read_bytes()).hexdigest(), str(self.bundle), str(self.private),
                   self.base, candidate]
        for signals in ((signal.SIGINT, signal.SIGINT), (signal.SIGTERM,), (signal.SIGHUP, signal.SIGTERM)):
            with self.subTest(signals=signals):
                with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE) as process:
                    running = ['docker', 'ps', '-q', '--filter', f'label=org.gascity.oracle.pid={process.pid}',
                               '--filter', 'name=gascity-bench-']
                    deadline = time.monotonic() + 180
                    while not subprocess.check_output(running, timeout=15):
                        self.assertIsNone(process.poll(), 'the oracle ended before its case container started')
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(0.5)
                    time.sleep(1)  # the slow case is now running
                    for sig in signals:
                        process.send_signal(sig)
                    stdout, stderr = process.communicate(timeout=60)
                verdict = json.loads(stdout)
                self.assertEqual((process.returncode, verdict['result'], stderr), (3, 'infra', b''))
                self.assertLessEqual(set(verdict), HASHES)
                self.assertNotIn(self.marker, stdout.decode())
                assert_no_containers(process.pid)

    def test_expected_output_names_and_limits_never_reach_docker(self):
        log = self.temp / 'docker-log'
        log.mkdir()
        # Record every argument and all input given to the Docker client.
        env = self.docker_shim(
            f'entry = pathlib.Path({str(log)!r}) / uuid.uuid4().hex\n'
            'entry.with_suffix(".argv").write_text("\\0".join(sys.argv[1:]))\n'
            'if sys.argv[1] == "start":\n'
            '    entry.with_suffix(".stdin").write_bytes(sys.stdin.buffer.read())\n'
            '    os.dup2(os.open(entry.with_suffix(".stdin"), os.O_RDONLY), 0)\n')
        sent, expected = 'input-' + uuid.uuid4().hex, self.marker
        candidate = self.candidate(
            'package main\nimport ("io"; "os"; "strings")\nfunc main(){data, _ := io.ReadAll(os.Stdin)\n'
            f'os.Stdout.WriteString(strings.ReplaceAll(string(data), "input-", "{expected}-"))}}\n')
        cases = [case(f'name-{expected}-{number}', 'arg-' + sent, requirements=['R-' + expected],
                      stdin=sent + '\n', stdout=f'{expected}-{sent[6:]}\n', memory_mib=199, timeout_seconds=97)
                 for number in range(5)]
        self.assertEqual(self.score(cases, candidate, reveal=False, env=env)['result'], 'pass')
        recorded = b'\0'.join(path.read_bytes() for path in sorted(log.iterdir()))
        creates = [path.read_text().split('\0') for path in log.glob('*.argv')]
        creates = [argv for argv in creates if argv[0] == 'create']
        # Control: the log does hold what enters a container.
        self.assertEqual(recorded.count(sent.encode() + b'\n'), 5)
        self.assertEqual(recorded.count(b'"arg-' + sent.encode()), 5)
        self.assertNotIn(expected.encode(), recorded.replace(self.bundle.read_bytes(), b''))
        self.assertNotIn(hashlib.sha256(f'{expected}-{sent[6:]}\n'.encode()).hexdigest().encode(), recorded)
        # One container runs all five cases as separate processes, and its configuration holds no limit of theirs.
        cases_in = [argv for argv in creates if '/oracle/benchrun' in argv]
        self.assertEqual((len(creates), len(cases_in)), (4, 1), creates)
        argv = cases_in[0]
        for flag in ('--name', '--label', '--mount'):  # the only values that change from run to run
            argv[argv.index(flag) + 1] = '*'
        proxies = [part for key in bench.PROXIES for part in ('--env', f'{key}=', '--env', f'{key.lower()}=')]
        self.assertEqual(argv, [
            'create', '-i', '--name', '*', '--pull', 'never', '--label', '*', '--network', 'none', '--ipc', 'none',
            '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--user', '65534:65534',
            '--pids-limit', '128', '--memory', '512m', '--memory-swap', '512m', '--cpus', '1',
            '--ulimit', 'msgqueue=0', '--log-driver', 'none',
            '--mount', '*', '--workdir', '/oracle', '--entrypoint', '/oracle/benchrun', *proxies, bench.IMAGE])

    def test_a_program_cannot_keep_its_input_in_a_file(self):
        gen = {'repeat': 3000, 'seed': 5, 'block': ['{t} RECV AB-{r%900+100} {i}']}
        data = bench.expand_stdin(gen)
        generated = {'stdin_gen': gen, 'stdout_sha256': hashlib.sha256(data).hexdigest(), 'stdout_bytes': len(data),
                     'memory_mib': 32}
        cases = [case('in-memory', **generated), case('in-a-file', 'spool', **generated)]
        for one in cases:
            del one['stdin'], one['stdout']
        verdict = self.score(cases, self.candidate())
        self.assertEqual(verdict['cases'], {'in-memory': 'pass', 'in-a-file': 'exit'})

    def test_a_process_left_behind_does_not_reach_the_next_case(self):
        verdict = self.score([case('alone', 'count', stdout='2\n'), case('leaves-a-process', 'spawn'),
                              case('alone-again', 'count', stdout='2\n')], self.candidate())
        self.assertEqual(verdict['cases'], {'alone': 'pass', 'leaves-a-process': 'pass', 'alone-again': 'pass'})

    def test_a_suite_the_base_passes_is_refused(self):
        self.seed_program(ECHO)
        candidate = self.candidate(ECHO + '// refactor\n')
        verdict = self.score([case('a'), case('b')], candidate)
        self.assertEqual((verdict['result'], verdict['reason'], verdict['passed']),
                         ('infra', 'suite_not_discriminating', 2))
        self.assertEqual(self.score([case('a'), case('b')], candidate, reveal=False)['result'], 'infra')
        # A base that only times out has not been shown to give a wrong answer.
        self.seed_program('package main\nimport ("io"; "os"; "time")\n'
                          'func main(){if len(os.Args) > 2 {time.Sleep(time.Hour)}; io.Copy(os.Stdout, os.Stdin)}\n')
        candidate = self.candidate(ECHO)
        hangs = case('hangs', args=['echo', 'again'], timeout_seconds=1)
        self.assertEqual(self.score([case('a'), hangs], candidate)['reason'], 'base_inconclusive')
        # One wrong answer from the base is enough, here on a memory limit.
        self.seed_program(PROGRAM)
        candidate = self.candidate(PROGRAM.replace('size := 96', 'size := 1'))
        verdict = self.score([case('a'), case('big', 'big', memory_mib=32)], candidate)
        self.assertEqual((verdict['result'], verdict['base_built'], verdict['base_passed']), ('pass', True, 1))

    def test_bundle_and_build_problems_keep_their_catalog_reasons(self):
        candidate = self.candidate('package main\nfunc main(){ syntax error }\n')
        self.assertEqual(self.score([case('a')], candidate)['reason'], 'build_failed')
        self.assertEqual(self.score([case('a')], 'c' * 40)['reason'], 'sha_mismatch')
        (self.repo / 'link').symlink_to('main.go')
        self.assertEqual(self.score([case('a')], self.candidate())['reason'], 'unsupported_tree')

    def test_the_reviewer_sandbox_interface_is_served(self):
        candidate = self.candidate()
        sandbox = command_sandbox(['python3', '-I', '-B', str(ORACLE / 'bench.py'), 'repro', str(self.bundle),
                                   self.base, candidate])
        claim = {'args': ['echo'], 'stdin': 'in\n', 'exit': 0, 'stdout': 'in\n', 'stderr': ''}
        self.assertEqual(sandbox([
            {'id': 'F1', **claim}, {'id': 'F2', **claim, 'stdout': 'something else\n'},
            {'id': 'F3', **claim, 'args': ['code'], 'exit': 1}, {'id': 'F4', **claim, 'args': ['noise']},
            {'id': 'F5', **claim, 'args': ['slow']},
        ]), {'F1': 'match', 'F2': 'differ', 'F3': 'match', 'F4': 'differ', 'F5': 'differ'})


if __name__ == '__main__':
    unittest.main()
