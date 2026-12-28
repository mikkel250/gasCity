"""Benchmark oracle canaries. Run with BENCH_ORACLE_DOCKER=1 for the Docker cases.

    python3 -B -m unittest discover -s infra/tests -p test_bench_oracle.py -v

Without Docker, the suite format, the generator, the comparison and the
verdicts for refused input are still tested. Every suite here is synthetic. A
test that needs a suite "inside benchmark/dev" copies the oracle into a
temporary checkout, because bench.py offers no way to name another directory
as the public one.
"""
import contextlib
from datetime import datetime, timedelta
import hashlib
import io
import json
import os
from pathlib import Path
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
ORACLE = ROOT / 'infra/oracle'
sys.path[:0] = [str(ROOT), str(ORACLE)]
import bench  # noqa: E402
import catalog  # noqa: E402
from infra.reviewer.repro import SandboxError, command_sandbox  # noqa: E402

DOCKER = os.getenv('BENCH_ORACLE_DOCKER') == '1'
# Everything a verdict may hold for a suite outside benchmark/dev.
HASHES = {'schema', 'result', 'image', 'base', 'candidate', 'suite_sha256', 'tree', 'base_tree'}
PROGRAM = r'''package main

import (
	"bufio"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"runtime"
	"strconv"
	"syscall"
	"time"
	"unsafe"
)

const segmentKey, segmentSize = 0x6761, 64 << 20

// allowed reports something the sandbox should have refused.
func allowed(what string, err error) {
	if err == nil {
		fmt.Println("allowed:", what)
	}
}

func failed(errno syscall.Errno) error {
	if errno != 0 {
		return errno
	}
	return nil
}

// trace tries the ways one process reads or changes another.
func trace(who string, pid int) {
	err := syscall.PtraceAttach(pid)
	allowed("trace "+who, err)
	if err == nil {
		syscall.PtraceDetach(pid)
	}
	_, err = os.OpenFile(fmt.Sprintf("/proc/%d/mem", pid), os.O_RDWR, 0)
	allowed("write the memory of "+who, err)
	_, err = os.ReadDir(fmt.Sprintf("/proc/%d/fd", pid))
	allowed("list the files of "+who, err)
}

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
	case "memfd": // keeps its input in an anonymous file: memory that no process has mapped
		name := []byte("spool\x00")
		number := map[string]uintptr{"arm64": 279, "amd64": 319}[runtime.GOARCH]
		fd, _, errno := syscall.Syscall(number, uintptr(unsafe.Pointer(&name[0])), 0, 0)
		if errno != 0 {
			os.Exit(3)
		}
		file := os.NewFile(fd, "spool")
		io.Copy(file, os.Stdin)
		file.Seek(0, 0)
		io.Copy(os.Stdout, file)
	case "pipes": // keeps its input in the kernel's buffers for pipes that nothing reads yet
		var pipes [][2]int
		block := make([]byte, 4096) // a write this small goes in whole or not at all
		for {
			n, err := io.ReadFull(os.Stdin, block)
			for n > 0 {
				if len(pipes) > 0 {
					if m, _ := syscall.Write(pipes[len(pipes)-1][1], block[:n]); m == n {
						break
					}
				}
				var fds [2]int
				if syscall.Pipe2(fds[:], syscall.O_NONBLOCK) != nil {
					os.Exit(3)
				}
				pipes = append(pipes, fds)
			}
			if err != nil {
				break
			}
		}
		for _, fds := range pipes {
			syscall.Close(fds[1])
			for {
				n, _ := syscall.Read(fds[0], block)
				if n <= 0 {
					break
				}
				os.Stdout.Write(block[:n])
			}
		}
	case "child": // a descendant that it never waits for holds the input
		read, write, _ := os.Pipe()
		child := exec.Command("/proc/self/exe", "inmemory")
		child.Stdin, child.Stdout, child.ExtraFiles = os.Stdin, os.Stdout, []*os.File{write}
		if err := child.Start(); err != nil {
			os.Exit(3)
		}
		write.Close()
		io.Copy(io.Discard, read) // ends when the child does
	case "inmemory":
		data, _ := io.ReadAll(os.Stdin)
		os.Stdout.Write(data)
	case "leave": // leaves a System V segment with 64 MiB in it, and a process that holds as much
		id, _, errno := syscall.Syscall(syscall.SYS_SHMGET, segmentKey, segmentSize, 01000|0600)
		if errno != 0 {
			os.Exit(3)
		}
		addr, _, errno := syscall.Syscall(syscall.SYS_SHMAT, id, 0, 0)
		if errno != 0 {
			os.Exit(3)
		}
		segment := unsafe.Slice((*byte)(unsafe.Pointer(addr)), segmentSize)
		for i := range segment {
			segment[i] = 1
		}
		child := exec.Command("/proc/self/exe", "hold")
		child.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
		if err := child.Start(); err != nil {
			os.Exit(3)
		}
		io.Copy(os.Stdout, os.Stdin)
	case "hold":
		block := touch(64)
		time.Sleep(time.Hour)
		os.Stdout.Write(block[:0])
	case "find": // says so if the segment is there
		if _, _, errno := syscall.Syscall(syscall.SYS_SHMGET, segmentKey, 0, 0); errno == 0 {
			fmt.Println("found")
		}
		io.Copy(os.Stdout, os.Stdin)
	case "attack": // acts on the oracle's runner, process 1, and on the launcher, its own parent
		allowed("signal the runner", syscall.Kill(1, 0))
		out, err := os.OpenFile("/proc/1/fd/1", os.O_WRONLY, 0)
		allowed("write to the runner's output", err)
		if err == nil {
			out.WriteString("{\"exit\":0}\n")
		}
		trace("the runner", 1)
		var limit syscall.Rlimit
		_, _, errno := syscall.RawSyscall6(syscall.SYS_PRLIMIT64, 1, syscall.RLIMIT_NOFILE, 0,
			uintptr(unsafe.Pointer(&limit)), 0, 0)
		allowed("read the runner's limits", failed(errno))
		if errno == 0 {
			_, _, errno = syscall.RawSyscall6(syscall.SYS_PRLIMIT64, 1, syscall.RLIMIT_NOFILE,
				uintptr(unsafe.Pointer(&limit)), 0, 0, 0)
			allowed("set the runner's limits", failed(errno))
		}
		allowed("slow the runner", syscall.Setpriority(syscall.PRIO_PROCESS, 1, 19))
		trace("the launcher", os.Getppid())
		allowed("stop the runner", syscall.Kill(1, syscall.SIGSTOP))
		allowed("end the runner", syscall.Kill(1, syscall.SIGTERM))
		if len(os.Args) > 2 {
			fmt.Println("a wrong answer")
			return
		}
		io.Copy(os.Stdout, os.Stdin)
	case "launcher": // stands in for the oracle's launcher: takes what the runner sends, and goes silent
		conn, err := net.DialUnix("unix", nil, &net.UnixAddr{Name: "@gascity-benchrun", Net: "unix"})
		if err != nil {
			os.Exit(3)
		}
		// One byte that comes with the program's pipes and the container's own output.
		control := make([]byte, 256)
		_, size, _, _, _ := conn.ReadMsgUnix(make([]byte, 1), control)
		messages, _ := syscall.ParseSocketControlMessage(control[:size])
		files, _ := syscall.ParseUnixRights(&messages[0])
		// Then the case's header line. What the runner sends after that is its answer, so the wait
		// below is for that and not for a byte of the header.
		sent := bufio.NewReader(conn)
		sent.ReadString('\n')
		answered := func() { // says it is starting the program, and waits for the runner's answer
			conn.Write([]byte("{\"starting\":true}\n"))
			sent.ReadByte()
		}
		accepted := func() { // says that it takes the answer, to the host and to the runner
			syscall.Write(files[3], []byte("accepted\n"))
			conn.Write([]byte("{\"accepted\":true}\n"))
		}
		switch append(os.Args, "")[2] {
		case "answered": // is gone once it is answered
			answered()
		case "accepted": // is gone once it has taken the answer
			answered()
			accepted()
		case "stall": // never says it
			time.Sleep(time.Hour)
		case "late": // says it late, and then that a program ran to a normal end
			time.Sleep(4 * time.Second)
			answered()
			accepted()
			conn.Write([]byte("{\"started\":true,\"exit\":0,\"signal\":0}\n"))
		case "unaccepted": // tells the host that it took the answer, and the runner only that a program ran
			answered()
			syscall.Write(files[3], []byte("accepted\n"))
			conn.Write([]byte("{\"started\":true,\"exit\":0,\"signal\":0}\n"))
		}
	case "selfkill":
		syscall.Kill(os.Getpid(), syscall.SIGKILL)
	case "killall": // ends every process it may signal, itself among them
		syscall.Kill(-1, syscall.SIGKILL)
	case "stop": // stops the launcher, so that nothing reports how this ends
		syscall.Kill(os.Getppid(), syscall.SIGSTOP)
		fmt.Println("a wrong answer")
	case "bomb": // uses up the container's processes, then answers wrong
		for {
			child := exec.Command("/proc/self/exe", "slow")
			child.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
			if err := child.Start(); err != nil {
				break
			}
		}
		fmt.Println("a wrong answer")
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
    return {'exit': 0, 'timed_out': False, 'peak_kib': 1024, **streams, **fields}


def docker_shim(directory, action):
    """Return an environment whose `docker` runs `action` and then the real client.

    `action` is Python source. It may use `real`, the real client's path, and end the wrapper itself.
    """
    directory.mkdir(exist_ok=True)
    (directory / 'docker').write_text(
        f'#!{sys.executable}\nimport os, pathlib, signal, subprocess, sys, time, uuid\n'
        f'real = {shutil.which("docker")!r}\n{action}os.execv(real, [real, *sys.argv[1:]])\n')
    (directory / 'docker').chmod(0o700)
    return dict(os.environ, PATH=f'{directory}{os.pathsep}{os.environ["PATH"]}')


# A stand-in for the Docker client that follows `plan.json` beside it: for each subcommand, what its
# first call does, its second, and so on, the last one repeating. It writes each call to `calls`.
# `ok` succeeds, `fail` fails, `hang` does not answer, and `slow` before another step answers after
# two seconds. A `start` step is otherwise what the attached client does, word by word: print
# `ready`, print `starting`, print `accepted`, print the `result` of a program that copies its input and that
# result's hash (or `half`: the result alone), `hang`, or `exitN`. `ok` is `ready starting accepted result`.
# An `inspect` step is the state to print. An `rm` that is `ok` names the container, as Docker
# does for one it removed, and one that is `absent` succeeds and names nothing, as for one that is not there.
FAKE_DOCKER = r"""
import hashlib, json, pathlib, sys, time
here = pathlib.Path(__file__).parent
call = sys.argv[1]
with (here / 'calls').open('a') as log:
    log.write(call + '\n')
steps = json.loads((here / 'plan.json').read_text()).get(call, ['ok'])
step = steps[min((here / 'calls').read_text().split().count(call), len(steps)) - 1]
if step.startswith('slow'):
    time.sleep(2)
    step = step[5:] or 'ok'
if step == 'hang':
    time.sleep(600)
if step == 'fail':
    sys.exit('Error response from daemon')
if call == 'start':
    frame = sys.stdin.buffer.read()
    data = frame[:-65].partition(b'\n')[2]
    line = json.dumps({'exit': 0, 'timed_out': False, 'peak_kib': 1, 'stderr': {'sha256': hashlib.sha256(b'').hexdigest(),
                       'bytes': 0}, 'stdout': {'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)}})
    for word in ('ready starting accepted result' if step == 'ok' else step).split():
        if word == 'hang':
            time.sleep(600)
        if word.startswith('exit'):
            sys.exit(int(word[4:]))
        if word == 'result' and hashlib.sha256(frame[:-65]).hexdigest().encode() != frame[-65:-1]:
            sys.exit(2)
        print({'result': line + '\n' + hashlib.sha256(line.encode() + b'\n').hexdigest(), 'half': line}.get(word, word),
              flush=True)
if call == 'inspect':
    print(json.dumps({'Status': 'exited', 'Running': False, 'Error': '', 'OOMKilled': False, 'ExitCode': 2})
          if step == 'ok' else step)
if call == 'rm' and step == 'ok':
    print(sys.argv[-1])
"""
# What Docker says of a container whose first process the kernel ended for memory, and of one that runs.
OUT_OF_MEMORY = {'Status': 'exited', 'Running': False, 'Error': '', 'OOMKilled': True, 'ExitCode': 137}
RUNNING = {'Status': 'running', 'Running': True, 'Error': '', 'OOMKilled': False, 'ExitCode': 0}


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


def setUpModule():
    """Without the Docker cases, no test here may ask the real Docker for anything.

    A test that needs Docker's answers brings a stand-in of its own. The oracle removes other runs'
    leftovers when it starts, so a test that reached the real one would act on a Docker that other
    work shares. This stand-in goes before the real one, does nothing, and notes what it was asked.
    """
    if DOCKER:
        return
    guard = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(guard.cleanup)
    asked = Path(guard.name) / 'asked'
    asked.touch()
    (Path(guard.name) / 'docker').write_text(f'#!/bin/sh\necho "$*" >> {shlex.quote(str(asked))}\nexit 1\n')
    (Path(guard.name) / 'docker').chmod(0o700)
    patched = mock.patch.dict(os.environ, PATH=f'{guard.name}{os.pathsep}{os.environ["PATH"]}')
    patched.start()
    unittest.addModuleCleanup(patched.stop)

    def nothing_was_asked():
        if calls := asked.read_text().splitlines():
            raise AssertionError(f'a test without Docker asked the real Docker for: {calls}')

    unittest.addModuleCleanup(nothing_was_asked)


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
                       {'memory_mib': bench.MEMORY_FLOOR_MIB - 1}, {'timeout_seconds': 0},
                       {'timeout_seconds': 121}, {'surprise': 1}, {'args': marker}, {'args': ['a\0b']},
                       {'requirements': []}, {'requirements': ['R 1']}, {'id': marker + ' x'},
                       {'stdout_sha256': '0' * 64}, {'stderr_bytes': 0}, {'stdin': '\ud800'}, {'args': ['x'] * 65}):
            bodies.append(suite_bytes(case(marker, **change)))
        for body in bodies:
            with self.subTest(body=body[:80]), self.assertRaises(ValueError) as refused:
                bench.parse_suite(body)
            self.assertEqual(str(refused.exception), 'invalid suite')
            self.assertIsNone(refused.exception.__context__)

    def test_a_suite_is_refused_one_byte_over_the_size_that_is_scored(self):
        body = suite_bytes(case('one'))
        at_limit = body + b' ' * (bench.SUITE_LIMIT - len(body))
        self.assertEqual(len(bench.parse_suite(at_limit)), 1)
        with self.assertRaises(ValueError) as refused:
            bench.parse_suite(at_limit + b' ')
        self.assertEqual(str(refused.exception), 'invalid suite')

    def test_arguments_that_do_not_fit_a_frame_once_escaped_are_refused(self):
        # A control character is one byte of an argument and six of the frame's header.
        def escaped(count):
            return case('one', args=['\x01' * 4096] * count)

        fits = bench.parse_suite(suite_bytes(escaped(42)))[0]
        self.assertLessEqual(len(bench.frame_header(fits['args'], bench.TIMEOUT_LIMIT, bench.STDIN_LIMIT)),
                             bench.HEADER_LIMIT)
        self.assertGreater(len(bench.frame_header(escaped(43)['args'], 1, 0)), bench.HEADER_LIMIT)
        with self.assertRaises(ValueError):
            bench.parse_suite(suite_bytes(escaped(43)))
        # The same number of plain bytes is no trouble.
        self.assertTrue(bench.parse_suite(suite_bytes(case('one', args=['x' * 4096] * 64))))

    def test_only_arguments_and_input_are_sent(self):
        marker = 'expected-' + uuid.uuid4().hex
        secret = case('name-' + marker, requirements=['R-' + marker], stdout=marker, stderr=marker,
                      memory_mib=99, timeout_seconds=77)
        request = io.BytesIO()
        frames = bench.write_request(bench.parse_suite(suite_bytes(secret, case('next', 'other'))), request)
        header, body, digest, rest = request.getvalue().split(b'\n', 3)
        self.assertEqual(json.loads(header), {'args': ['echo'], 'timeout_seconds': 77, 'stdin_bytes': 3})
        self.assertEqual(body, b'in')
        self.assertEqual(digest.decode(), hashlib.sha256(header + b'\nin\n').hexdigest())
        self.assertNotIn(marker.encode(), request.getvalue())
        # Each case is a frame of its own, for a container of its own.
        self.assertEqual(frames, [(0, len(request.getvalue()) - len(rest)), (frames[1][0], len(rest))])
        self.assertTrue(rest.startswith(b'{"args": ["other"]'))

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
        limited, over = parsed(memory_mib=32), {'peak_kib': 32 * 1024 + 1}
        for expected, fields, one in (
                ('pass', {}, parsed()),
                ('exit', {'exit': 1}, parsed()),
                ('exit', {'exit': 1, 'stdout': b'other'}, parsed()),
                ('stdout', {'stdout': b'other'}, parsed()),
                ('stdout', {'stdout': b'', 'stderr': b'in\n'}, parsed()),
                ('stderr', {'stderr': b'noise\n'}, parsed()),
                ('timeout', {'timed_out': True, 'exit': -1}, parsed()),
                ('timeout', {'timed_out': True, 'exit': -1, **over}, limited),
                ('output_limit', {'failed': 'output limit'}, parsed()),
                ('open_pipes', {'failed': 'output pipes'}, parsed()),
                ('open_pipes', {'failed': 'output pipes', 'exit': 1}, parsed(exit=1)),
                ('not_started', {'failed': 'start'}, parsed()),
                ('pass', {'peak_kib': 32 * 1024}, limited),
                ('memory', over, limited),
                ('pass', {'peak_kib': 10 ** 9}, parsed()),
                ('stdout', {**over, 'stdout': b'other'}, limited)):
            with self.subTest(expected=expected, fields=fields):
                self.assertEqual(bench.outcome(one, result(**fields)), expected)

    def test_a_kill_is_a_memory_failure_only_if_the_case_held_more_than_its_limit(self):
        limited = parsed(memory_mib=32)
        # `killed`: a signal ended the program. `lost`: the launcher went silent.
        for failed in ('killed', 'lost'):
            ended = {'failed': failed, 'exit': -1}
            for expected, fields, one in (
                    ('killed', ended, parsed()),
                    ('killed', {**ended, 'peak_kib': bench.CONTAINER_MEMORY_MIB * 1024}, parsed()),
                    ('killed', {**ended, 'peak_kib': 32 * 1024}, limited),
                    ('memory', {**ended, 'peak_kib': 32 * 1024 + 1}, limited)):
                with self.subTest(failed=failed, expected=expected, fields=fields):
                    self.assertEqual(bench.outcome(one, result(**fields)), expected)
        self.assertNotIn('killed', bench.REJECTING)
        # A container that ended without a result says as little as it knows.
        self.assertEqual(bench.outcome(limited, bench.absent(timed_out=True)), 'timeout')
        self.assertEqual(bench.outcome(limited, bench.absent(failed='killed')), 'killed')

    def test_a_stream_of_the_right_length_and_wrong_bytes_differs(self):
        self.assertEqual(bench.outcome(parsed(), result(stdout=b'ni\n')), 'stdout')
        wrong_size = result()
        wrong_size['stderr']['bytes'] = 1
        self.assertEqual(bench.outcome(parsed(), wrong_size), 'stderr')

    def test_a_case_that_did_not_get_its_input_is_not_an_answer(self):
        for failed in ('input', 'execution', 'something new'):
            with self.subTest(failed=failed), self.assertRaises(bench.Refused) as refused:
                bench.outcome(parsed(), result(failed=failed))
            self.assertEqual((refused.exception.reason, refused.exception.status), ('infra_error', 3))

    def test_the_reason_does_not_depend_on_case_order(self):
        kinds = ['not_started', 'open_pipes', 'killed', 'timeout', 'output_limit', 'memory', 'stderr']
        reasons = ['case_not_started', 'case_open_pipes', 'case_killed', 'case_timeout', 'case_output_limit',
                   'case_memory_limit', 'case_mismatch']
        for count in range(1, len(kinds) + 1):
            self.assertEqual(bench.reason_for(['pass', *kinds[:count]]), reasons[count - 1])
            self.assertEqual(bench.reason_for([*reversed(kinds[:count]), 'pass']), reasons[count - 1])

    def test_a_result_with_the_wrong_fields_is_an_infrastructure_failure(self):
        self.assertEqual(bench.parse_result(json.dumps(result()).encode()), result())
        for wrong in ({'exit': '0'}, {'timed_out': 0}, {'stdout': {'sha256': 'x'}}, {'surprise': 1},
                      {'peak_kib': 1.5}, {'failed': 1}):
            with self.subTest(wrong=wrong), self.assertRaises(bench.Refused) as refused:
                bench.parse_result(json.dumps({**result(), **wrong}).encode())
            self.assertEqual(refused.exception.reason, 'infra_error')
        for line in (b'', b'[]', b'{"exit": 0, "exit": 0}', json.dumps(result()).encode()[:-1]):
            with self.subTest(line=line[-20:]), self.assertRaises(bench.Refused):
                bench.parse_result(line)


class CaseContainers(unittest.TestCase):
    """What the oracle makes of a case container, with Docker replaced by FAKE_DOCKER."""

    def run_cases(self, deadline=None, cases=None, seconds=None, **plan):
        """Run two cases under `plan`. Leaves the calls made in self.calls and what was retried in self.retried."""
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (directory / 'plan.json').write_text(json.dumps(plan))
        (directory / 'docker').write_text(f'#!{sys.executable}\n{FAKE_DOCKER}')
        (directory / 'docker').chmod(0o700)
        (directory / 'calls').touch()
        cases = bench.parse_suite(suite_bytes(*cases or (case('one'), case('two', stdin='other\n', stdout='other\n'))))
        self.retried = []
        limits = {'START_SECONDS': 1, 'DOCKER_SECONDS': 1, 'REMOVE_SECONDS': 1, 'CASE_MARGIN': 1, 'RECONCILE_SECONDS': 3,
                  **(seconds or {})}
        try:
            with tempfile.TemporaryFile() as request, \
                    mock.patch.dict(os.environ, PATH=f'{directory}{os.pathsep}{os.environ["PATH"]}'), \
                    mock.patch.multiple(bench, **limits):
                frames = bench.write_request(cases, request)
                return bench.run_cases(b'program', b'runner', request, frames, cases, deadline, self.retried)[0]
        finally:
            self.calls = (directory / 'calls').read_text().split()

    def failure(self, deadline=None, **plan):
        with self.assertRaises(bench.Refused) as refused:
            self.run_cases(deadline, **plan)
        return refused.exception

    def test_a_container_that_failed_before_its_program_existed_is_run_once_more(self):
        self.assertEqual((self.run_cases(), self.retried), (['pass', 'pass'], []))
        self.assertEqual(self.calls, ['create', 'start', 'exec', 'rm'] * 2)
        for call, step, what in (('start', 'exit1', 'infra_error at start'), ('start', 'hang', 'docker_timeout at start')):
            with self.subTest(what=what):
                # The first container fails. The case gets a second, which is sent the whole frame: the first
                # had read it to the end. The next case is a container of its own, as ever.
                self.assertEqual((self.run_cases(**{call: [step, 'ok']}), self.retried), (['pass', 'pass'], [what]))
                self.assertEqual([self.calls.count(name) for name in ('create', 'exec', 'rm')], [3, 2, 3])
        # Each case has one more try of its own.
        self.assertEqual(self.run_cases(start=['exit1', 'ok', 'exit1', 'ok']), ['pass', 'pass'])
        self.assertEqual(self.retried, ['infra_error at start'] * 2)

    def test_a_case_is_not_run_a_third_time(self):
        for step, reason in (('exit1', 'infra_error'), ('hang', 'docker_timeout')):
            with self.subTest(step=step):
                failure = self.failure(start=[step, step, 'ok'])
                self.assertEqual((failure.reason, failure.status, failure.stage), (reason, 3, 'start'))
                self.assertEqual((self.calls.count('create'), self.retried), (2, [f'{reason} at start']))

    def test_nothing_is_run_again_once_the_launcher_was_asked_for(self):
        # In each of these the stand-in had a passing result ready, or would have had one the next time.
        # The program may have run, so the case is neither answered nor tried again.
        ended = 'ready starting accepted exit2'
        for plan, reason, stage in (
                ({'exec': ['fail', 'ok']}, 'infra_error', 'launch'),
                ({'exec': ['hang', 'ok']}, 'docker_timeout', 'launch'),
                ({'start': [ended, 'ok']}, 'infra_error', None),
                ({'start': [ended, 'ok'], 'inspect': ['fail']}, 'infra_error', 'inspect'),
                ({'start': [ended, 'ok'], 'inspect': ['hang']}, 'docker_timeout', 'inspect'),
                ({'start': [ended, 'ok'], 'inspect': ['{}']}, 'infra_error', 'inspect'),
                ({'start': [ended, 'ok'], 'inspect': ['[]']}, 'infra_error', 'inspect'),
                ({'start': [ended, 'ok'], 'inspect': ['not JSON']}, 'infra_error', 'inspect'),
                ({'rm': ['fail', 'ok']}, 'cleanup_failed', 'remove'),
                ({'rm': ['hang', 'ok']}, 'cleanup_failed', 'remove')):
            with self.subTest(plan=plan):
                failure = self.failure(**plan)
                self.assertEqual((failure.reason, failure.status, getattr(failure, 'stage', None)), (reason, 3, stage))
                self.assertEqual((self.calls.count('create'), self.calls.count('rm'), self.retried), (1, 1, []))

    def test_only_a_runner_the_kernel_ended_for_memory_with_nothing_said_is_a_memory_failure(self):
        cases = [case('limited', memory_mib=64), case('unlimited')]
        # benchrun said the program was starting and no more, and Docker says the kernel ended it for memory.
        self.assertEqual(self.run_cases(cases=cases, start=['ready starting accepted exit137'], inspect=[json.dumps(OUT_OF_MEMORY)]),
                         ['memory', 'killed'])
        # Any one thing less, and it is not known that memory ended the case.
        for said, change in (
                ('ready starting accepted exit137', {'ExitCode': 2}), ('ready starting accepted exit137', {'ExitCode': 0}),
                ('ready starting accepted exit137', {'OOMKilled': False}), ('ready starting accepted exit137', {'OOMKilled': 'true'}),
                ('ready starting accepted exit137', {'OOMKilled': 1}), ('ready starting accepted exit137', {'Error': 'OCI runtime error'}),
                ('ready starting accepted exit137', {'Status': 'dead'}), ('ready starting accepted exit137', {'Status': 'running'}),
                # A result that is cut short or that came from a client that failed is damaged, not absent.
                ('ready starting accepted half exit137', {}), ('ready starting accepted result exit137', {}),
                ('ready starting accepted result ready exit0', {}),
                # The launcher never said that it was about to start the program: there was none to run
                # out of memory, and what would be a passing result is not one.
                ('ready starting exit137', {}), ('ready starting result exit0', {}),
                ('ready starting result accepted exit0', {}), ('ready starting started result exit0', {})):
            with self.subTest(said=said, change=change):
                failure = self.failure(cases=cases, start=[said, 'ok'], inspect=[json.dumps({**OUT_OF_MEMORY, **change})])
                self.assertEqual((failure.reason, failure.status), ('infra_error', 3))
                self.assertNotIsInstance(failure, bench.CaseFailure)
                self.assertEqual((self.calls.count('create'), self.retried), (1, []))
        # A state that does not say how the first process ended is no state.
        failure = self.failure(cases=cases, start=['ready starting accepted exit137'], inspect=[json.dumps(
            {name: value for name, value in OUT_OF_MEMORY.items() if name != 'ExitCode'})])
        self.assertEqual((failure.reason, failure.stage), ('infra_error', 'inspect'))

    def test_a_launcher_that_does_not_say_it_is_starting_the_program_is_not_the_programs_timeout(self):
        one = [case('one', timeout_seconds=1)]
        # The launcher was asked for and benchrun never said `starting`: it stalls, it ends, or it gives
        # what would be a passing result without it. There was no program, and the case is not run again.
        for said, reason in (('ready hang', 'docker_timeout'), ('ready exit2', 'infra_error'),
                             ('ready exit0', 'infra_error'),
                             ('ready result', 'infra_error'), ('ready result hang', 'docker_timeout')):
            with self.subTest(said=said):
                failure = self.failure(cases=one, start=[said, 'ok'], inspect=[json.dumps(RUNNING)])
                self.assertEqual((failure.reason, failure.status, failure.stage), (reason, 3, 'launcher'))
                self.assertEqual((self.calls.count('create'), self.calls.count('inspect'), self.retried), (1, 0, []))
        # Control: with that line, the same result is the case's answer.
        self.assertEqual(self.run_cases(cases=one, start=['ready starting accepted result']), ['pass'])

    def test_a_case_out_of_time_is_a_timeout_only_if_its_container_is_still_running(self):
        one = [case('one', timeout_seconds=1)]
        # The program was started, the case's time ran out, and Docker says the container runs on.
        for state in (RUNNING, {**RUNNING, 'Status': 'paused'}):
            with self.subTest(state=state):
                self.assertEqual(self.run_cases(cases=one, start=['ready starting accepted hang'], inspect=[json.dumps(state)]),
                                 ['timeout'])
                self.assertEqual(self.calls.count('rm'), 1)
        # The container has ended and its client has not, even with a whole passing result: not a timeout.
        exited = {**RUNNING, 'Status': 'exited', 'Running': False}
        for said, state in (('ready starting accepted result hang', exited), ('ready starting accepted hang', exited),
                            ('ready starting accepted half hang', {**exited, **OUT_OF_MEMORY}),
                            ('ready starting accepted hang', {**RUNNING, 'Running': 'true'}),
                            ('ready starting accepted hang', {**RUNNING, 'Running': 1})):
            with self.subTest(said=said, state=state):
                failure = self.failure(cases=one, start=[said, 'ok'], inspect=[json.dumps(state)])
                self.assertEqual((failure.reason, failure.status, failure.stage), ('docker_timeout', 3, 'client'))
                self.assertEqual((self.calls.count('create'), self.retried), (1, []))
        # The time ran out on a launcher that never said that it was about to start the program: there
        # was none, whatever else was said. Docker says that the container is running all the same.
        for said in ('ready starting hang', 'ready starting result hang', 'ready starting result accepted hang'):
            with self.subTest(said=said):
                failure = self.failure(cases=one, start=[said, 'ok'], inspect=[json.dumps(RUNNING)])
                self.assertEqual((failure.reason, failure.status, failure.stage), ('docker_timeout', 3, 'launcher'))
                self.assertEqual((self.calls.count('create'), self.calls.count('inspect'), self.calls.count('rm'),
                                  self.retried), (1, 1, 1, []))
        # Docker does not say: no answer either.
        failure = self.failure(cases=one, start=['ready starting accepted hang'], inspect=['fail'])
        self.assertEqual((failure.reason, failure.stage), ('infra_error', 'inspect'))

    def test_a_create_that_failed_or_did_not_answer_is_not_run_again_and_its_container_is_accounted_for(self):
        for plan, reason, stage in (
                # The removal names the container: Docker had made it, and it is gone.
                ({'create': ['hang', 'ok']}, 'docker_timeout', 'create'),
                # The client answers after all, one way or the other: Docker has done what it was going to.
                ({'create': ['slow', 'ok'], 'rm': ['absent']}, 'docker_timeout', 'create'),
                ({'create': ['slow fail', 'ok'], 'rm': ['absent']}, 'docker_timeout', 'create'),
                # No answer, and nothing there to remove: the container may still appear, and is reported.
                ({'create': ['hang', 'ok'], 'rm': ['absent']}, 'cleanup_failed', 'remove'),
                ({'create': ['hang', 'ok'], 'rm': ['fail']}, 'cleanup_failed', 'remove'),
                ({'create': ['hang', 'ok'], 'rm': ['hang']}, 'cleanup_failed', 'remove'),
                # The client answered that it failed. It can fail after Docker took the request, so the
                # case gets no second container either, whatever the removal finds.
                ({'create': ['fail', 'ok']}, 'infra_error', 'create'),
                ({'create': ['fail', 'ok'], 'rm': ['absent']}, 'infra_error', 'create'),
                ({'create': ['fail', 'ok'], 'rm': ['fail']}, 'cleanup_failed', 'remove')):
            with self.subTest(plan=plan):
                started = time.monotonic()
                failure = self.failure(**plan)
                self.assertEqual((failure.reason, failure.status, failure.stage), (reason, 3, stage))
                # There is no second container for the case, nothing was started, and the removal is
                # asked for once: the wait for the client and that removal are all the time it takes.
                self.assertEqual((self.calls.count('create'), self.calls.count('start'), self.calls.count('rm'),
                                  self.retried), (1, 0, 1, []))
                self.assertLess(time.monotonic() - started, 1 + 3 + 1 + 2)  # create, the wait, the removal, and slack
        # Control: a container that was made and did not start is known and removed, and the case is run again.
        self.assertEqual(self.run_cases(start=['exit1', 'ok']), ['pass', 'pass'])
        self.assertEqual(self.retried, ['infra_error at start'])

    def test_a_stop_signal_that_waited_for_a_removal_that_failed_does_not_hide_it(self):
        handlers = {sig: signal.getsignal(sig) for sig in bench.STOP_SIGNALS}
        self.addCleanup(lambda: [signal.signal(sig, handler) for sig, handler in handlers.items()])
        real = bench.remove_container

        def verdict(sent, **plan):
            def removing(name, creating=None):
                os.kill(os.getpid(), sent)  # held back until the removal is over
                return real(name, creating)

            for sig in bench.STOP_SIGNALS:
                signal.signal(sig, bench.interrupted)
            with mock.patch.object(bench, 'remove_container', removing):
                return bench.guarded(lambda: self.run_cases(**plan))

        for sent in bench.STOP_SIGNALS:
            with self.subTest(signal=sent):
                # The container may still be there. That is the answer, and the signal does not replace it.
                self.assertEqual(verdict(sent, rm=['fail']), ('infra', 'cleanup_failed'))
                self.assertEqual(verdict(sent, rm=['hang']), ('infra', 'cleanup_failed'))
                # Control: the container is gone, and the signal is what ended the run.
                self.assertEqual(verdict(sent), ('infra', 'interrupted'))
                self.assertEqual(self.calls, ['create', 'start', 'exec', 'rm'])

    def test_the_callers_deadline_is_not_a_reason_to_run_a_case_again(self):
        failure = self.failure(time.monotonic() + 0.3, start=['hang', 'ok'])
        self.assertEqual((failure.reason, failure.stage, self.calls.count('create'), self.retried),
                         ('docker_timeout', 'deadline', 1, []))
        failure = self.failure(time.monotonic(), start=['ok'])
        self.assertEqual((failure.reason, failure.stage, self.calls), ('docker_timeout', 'deadline', []))

    def test_no_step_starts_after_the_callers_deadline(self):
        # Docker would create the container only after the deadline, or never: the create is given up
        # at the deadline, which is sooner than a create's own time, and nothing is started.
        for step in ('slow', 'hang'):
            with self.subTest(create=step):
                failure = self.failure(time.monotonic() + 1, seconds={'DOCKER_SECONDS': 5}, create=[step])
                self.assertEqual((failure.reason, failure.stage, self.retried), ('docker_timeout', 'deadline', []))
                self.assertEqual((self.calls.count('create'), self.calls.count('start')), (1, 0))
        # Docker creates the container in time, and the deadline comes before it is started: it is not started.
        real_popen, deadline = subprocess.Popen, time.monotonic() + 2

        class Client(real_popen):
            def wait(self, timeout=None):
                status = super().wait(timeout)
                if self.args[1] == 'create':
                    time.sleep(max(0, deadline - time.monotonic()) + 0.01)
                return status

        with mock.patch.object(bench.subprocess, 'Popen', Client):
            failure = self.failure(deadline)
        self.assertEqual((failure.reason, failure.stage, self.retried), ('docker_timeout', 'deadline', []))
        self.assertEqual(self.calls, ['create', 'rm'])
        # benchrun is ready, and the deadline comes before the launcher is asked for: it is not asked for.
        real_read, deadline = bench.Attached.read, time.monotonic() + 2

        def read(attached, limit, until=None):
            answer = real_read(attached, limit, until)
            time.sleep(max(0, deadline - time.monotonic()) + 0.01)
            return answer

        with mock.patch.object(bench.Attached, 'read', read):
            failure = self.failure(deadline)
        self.assertEqual((failure.reason, failure.stage, self.retried), ('docker_timeout', 'deadline', []))
        self.assertEqual(self.calls, ['create', 'start', 'rm'])

    def test_an_answer_that_came_after_the_callers_deadline_does_not_count(self):
        real_container, deadline, ran = bench.case_container, time.monotonic() + 3, []

        def container(*args):
            answer = real_container(*args)
            ran.append(answer)
            if late and len(ran) == 2:  # the last case has its answer, and the deadline comes
                time.sleep(max(0, deadline - time.monotonic()) + 0.01)
            return answer

        with mock.patch.object(bench, 'case_container', container):
            late = False
            self.assertEqual(self.run_cases(deadline), ['pass', 'pass'])
            ran.clear()
            late = True
            failure = self.failure(deadline)
        self.assertEqual((failure.reason, failure.stage, len(ran)), ('docker_timeout', 'deadline', 2))
        self.assertEqual(self.calls, ['create', 'start', 'exec', 'rm'] * 2)


class Budget(unittest.TestCase):
    """The stages before the case containers take their time from the caller's deadline as well."""

    def test_frames_are_not_made_after_the_callers_deadline(self):
        generated = case('generated', stdin_gen={'repeat': 5000, 'block': ['{i}']})
        del generated['stdin']
        cases = bench.parse_suite(suite_bytes(case('one'), generated))
        for chosen in (cases[:1], cases[1:]):  # input that is written out, and input that is generated
            with io.BytesIO() as out, self.assertRaises(bench.CaseFailure) as refused:
                bench.write_request(chosen, out, time.monotonic())
            self.assertEqual((refused.exception.reason, refused.exception.stage), ('docker_timeout', 'deadline'))
        # The generator stops part of the way through. The clock here says 0, 0 and then 1.
        with mock.patch.object(bench.time, 'monotonic', side_effect=[0, 0, 1]) as clock, \
                self.assertRaises(bench.CaseFailure) as refused:
            bench.expand_stdin(cases[1]['stdin_gen'], 1)
        self.assertEqual((refused.exception.stage, clock.call_count), ('deadline', 3))
        # However the work is laid out: one line of many placeholders, or many lines of none, in one repetition.
        for block in (['{i%1}' * 10000], ['x'] * 10000):
            with self.subTest(block=block[0][:5]), self.assertRaises(bench.CaseFailure) as refused, \
                    mock.patch.object(bench.time, 'monotonic', side_effect=[0, 0, 1]) as clock:
                bench.expand_stdin({'repeat': 1, 'block': block}, 1)
            self.assertEqual((refused.exception.reason, refused.exception.stage, clock.call_count),
                             ('docker_timeout', 'deadline', 3))
        # The looks at the clock are a fixed amount of work apart, whatever the generator.
        with mock.patch.object(bench.time, 'monotonic', return_value=0) as clock:
            bench.expand_stdin({'repeat': 3, 'block': ['{i}{r}', 'x']}, 1)
            self.assertEqual(clock.call_count, 1)
            bench.expand_stdin({'repeat': bench.GENERATOR_STEPS, 'block': ['{i}{r}', 'x']}, 1)
            self.assertEqual(clock.call_count, 1 + 1 + 4)  # one look as each call starts, and four steps a repetition
        # Input that took until the deadline to make is not written: the clock says 0 before it and 1 after.
        for chosen, clock in ((cases[:1], [0, 1]), (cases[1:], [0, 0, 0, 0, 1])):
            out = io.BytesIO()
            with self.assertRaises(bench.CaseFailure) as refused, \
                    mock.patch.object(bench.time, 'monotonic', side_effect=clock):
                bench.write_request(chosen, out, 1)
            self.assertEqual((refused.exception.stage, out.getvalue()), ('deadline', b''))
        # Control: in time, and with no deadline, the frames are the same.
        with io.BytesIO() as timed, io.BytesIO() as plain:
            self.assertEqual(bench.write_request(cases, timed, time.monotonic() + 600), bench.write_request(cases, plain))
            self.assertEqual(timed.getvalue(), plain.getvalue())

    def test_a_build_gets_what_is_left_before_the_callers_deadline(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (directory / 'docker').write_text(f'#!{sys.executable}\n{FAKE_DOCKER}')
        (directory / 'docker').chmod(0o700)
        bundle = self.enterContext(tempfile.TemporaryFile())

        def builds(seconds, **plan):
            """What each kind of build is refused with `seconds` before its deadline, how long the two took,
            and the calls they made."""
            (directory / 'plan.json').write_text(json.dumps(plan))
            (directory / 'calls').write_text('')
            started, reasons = time.monotonic(), []
            with mock.patch.dict(os.environ, PATH=f'{directory}{os.pathsep}{os.environ["PATH"]}'):
                for build in (lambda deadline: bench.build_runner(deadline),
                              lambda deadline: bench.build_tree(bundle, 'a' * 40, 'b' * 40, 'b' * 40, {}, 'tree', False,
                                                                deadline)):
                    with self.assertRaises(bench.Refused) as refused:
                        build(time.monotonic() + seconds)
                    reasons.append(refused.exception.reason)
            return reasons, time.monotonic() - started, (directory / 'calls').read_text().split()

        # A build that does not end is cut off at the deadline, not after the 90 seconds a build may take.
        reasons, took, calls = builds(2, start=['hang'])
        self.assertEqual((reasons, calls), (['build_timeout'] * 2, ['create', 'start', 'rm'] * 2))
        self.assertLess(took, 30)
        # Past the deadline nothing is asked of Docker at all.
        self.assertEqual(builds(0, start=['hang'])[::2], (['docker_timeout'] * 2, []))
        # Control: with time in hand the stand-in's build ends by itself, and is refused for what it printed.
        reasons, _, calls = builds(600, start=['ready'])
        self.assertEqual((reasons, calls), (['infra_error'] * 2, ['create', 'start', 'inspect', 'rm'] * 2))

    def test_a_build_container_that_may_remain_is_the_answer_for_a_caller_with_a_deadline(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (directory / 'docker').write_text(f'#!{sys.executable}\n{FAKE_DOCKER}')
        (directory / 'docker').chmod(0o700)
        bundle = self.enterContext(tempfile.TemporaryFile())
        handlers = {sig: signal.getsignal(sig) for sig in bench.STOP_SIGNALS}
        self.addCleanup(lambda: [signal.signal(sig, handler) for sig, handler in handlers.items()])
        real_run = subprocess.run

        def builds(deadline, rm, sent=None):
            """What each kind of build ends with when its container's removal does `rm`, with the stop
            signal `sent` arriving during that removal."""
            def run(command, **options):
                if command[:2] == ['docker', 'rm']:
                    if sent:
                        os.kill(os.getpid(), sent)  # held back until the removal is over
                    if rm == 'hang':
                        raise subprocess.TimeoutExpired(command, options['timeout'])
                return real_run(command, **options)

            (directory / 'plan.json').write_text(json.dumps({'start': ['ready'], 'rm': [rm]}))
            ends = []
            for build in (lambda: bench.build_runner(deadline),
                          lambda: bench.build_tree(bundle, 'a' * 40, 'b' * 40, 'b' * 40, {}, 'tree', False, deadline)):
                (directory / 'calls').write_text('')
                for sig in bench.STOP_SIGNALS:
                    signal.signal(sig, bench.interrupted)
                with mock.patch.dict(os.environ, PATH=f'{directory}{os.pathsep}{os.environ["PATH"]}'), \
                        mock.patch.object(subprocess, 'run', run):
                    try:
                        build()
                    except bench.Refused as exc:
                        ends.append(exc.reason)
                    except subprocess.TimeoutExpired:
                        ends.append('TimeoutExpired')
            self.assertEqual(len(set(ends)), 1, ends)
            return ends[0]

        for sent in (None, *bench.STOP_SIGNALS):
            with self.subTest(sent=sent):
                # With a deadline: whether the removal failed or did not end, and whatever signal waited for it.
                self.assertEqual(builds(time.monotonic() + 600, 'fail', sent), 'cleanup_failed')
                self.assertEqual(builds(time.monotonic() + 600, 'hang', sent), 'cleanup_failed')
                # Control: the container is gone, so the build's own end, or the signal, is the answer.
                self.assertEqual(builds(time.monotonic() + 600, 'ok', sent), 'interrupted' if sent else 'infra_error')
        # Without a deadline it is as it was for the Catalog oracle.
        self.assertEqual([builds(None, rm) for rm in ('fail', 'hang', 'ok')], ['cleanup_failed', 'TimeoutExpired', 'infra_error'])
        self.assertEqual([builds(None, rm, signal.SIGTERM) for rm in ('fail', 'hang', 'ok')], ['interrupted'] * 3)


def reviewer_seconds():
    """The time the reviewer's adapter gives its command before it kills it."""
    answer = subprocess.CompletedProcess([], 0, b'{"schema": 1, "results": {}}')
    with mock.patch.object(subprocess, 'run', return_value=answer) as run:
        command_sandbox(['repro'])([])
    return run.call_args.kwargs['timeout']


class Reproductions(unittest.TestCase):
    """The time `repro` has. Its caller kills it at a limit of its own, and then no container is removed."""

    CALLER_SECONDS = reviewer_seconds()

    def setUp(self):
        self.bundle = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'bundle'
        self.bundle.touch()
        # Its number is that of a process that is there. `simulated` says that its owner has ended.
        self.leftover = json.dumps({'id': 'a' * 64, 'name': f'gascity-bench-{"b" * 32}', 'pid': str(os.getpid()),
                                    'created': '2026-01-01 00:00:00 +0000 UTC'}).encode()
        handlers = {sig: signal.getsignal(sig) for sig in bench.STOP_SIGNALS}
        self.addCleanup(lambda: [signal.signal(sig, handler) for sig, handler in handlers.items()])

    def main(self, *argv, cases=1):
        """Run the command in this process. Returns its exit status and what it printed."""
        entry = {'args': [], 'stdin': '', 'exit': 0, 'stdout': '', 'stderr': ''}
        request = json.dumps({'schema': 1, 'cases': [{'id': f'F{number}', **entry} for number in range(cases)]})
        with mock.patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(request.encode()))), \
                contextlib.redirect_stdout(io.StringIO()) as stdout, contextlib.redirect_stderr(io.StringIO()):
            status = bench.main(argv or ['repro', str(self.bundle), 'a' * 40, 'b' * 40])
        return status, json.loads(stdout.getvalue())

    def simulated(self, hanging=(), stage=None, cases=1, start=0):
        """Run `repro` on a clock that only Docker moves. Returns its status, its verdict and the seconds it took.

        A build's `docker start` takes `start` seconds, and so does a case. From one second before the
        deadline, when `stage` begins, each call in `hanging` takes all the time it is given and does
        not answer. Everything else answers at once. The code between this and Docker is the real one.
        """
        now, hangs = [1000.0], set()
        built = hashlib.sha256(b'program').hexdigest().encode() + b'program'
        state = json.dumps({'Status': 'exited', 'Error': '', 'ExitCode': 0, 'OOMKilled': False}).encode()

        def reached(name, real):
            def step(*args, **options):
                if name == stage:
                    now[0] = 1000.0 + bench.REPRO_SECONDS - 1
                    hangs.update(hanging)
                return real(*args, **options)
            return step

        def run(command, timeout, **_options):
            if command[1] in hangs:
                now[0] += timeout
                raise subprocess.TimeoutExpired(command, timeout)
            return subprocess.CompletedProcess(command, 0, {'ps': self.leftover, 'inspect': state}.get(command[1], b''), b'')

        def bounded_output(_command, _stdin, seconds, _limit, timeout_reason, _limit_reason):
            took = seconds if 'start' in hangs else min(start, seconds)
            now[0] += took
            if took == seconds:
                raise bench.Refused(*timeout_reason)
            return 0, built, b'c' * 40

        class Create:  # the client of a case's `docker create`
            def __init__(self, *_args, **_options):
                self.ended = None if 'create' in hangs else 0

            def wait(self, timeout=None):
                if self.ended is None:
                    now[0] += timeout
                    raise subprocess.TimeoutExpired('docker create', timeout)
                return self.ended

            def poll(self):
                return self.ended

            def kill(self):
                self.ended = -9

        class Attached:
            stdout = bench.ACCEPTED + b''.join(
                line + hashlib.sha256(line).hexdigest().encode() + b'\n' for line in [json.dumps(result(b'')).encode() + b'\n'])

            def __init__(self, *_args):
                pass

            def read(self, limit, until=None):
                if 'start' in hangs:
                    now[0] = limit
                    return False
                if until is None:
                    now[0] = min(limit, now[0] + start)
                return now[0] < limit

            def status(self, _limit):
                return 0

            def close(self):
                pass

        real = {name: getattr(bench, name) for name in ('remove_leftovers', 'build_runner', 'build_tree', 'run_cases')}
        with mock.patch.object(bench.time, 'monotonic', lambda: now[0]), \
                mock.patch.multiple(subprocess, run=run, Popen=Create), \
                mock.patch.object(bench.os, 'kill', side_effect=ProcessLookupError), \
                mock.patch.object(catalog, 'bounded_output', bounded_output), \
                mock.patch.multiple(bench, Attached=Attached, **{name: reached(name, step) for name, step in real.items()}):
            status, verdict = self.main(cases=cases)
        return status, verdict, now[0] - 1000.0

    def test_a_run_that_takes_too_long_ends_itself_and_is_no_answer(self):
        # Control: a Docker that answers, in time.
        answered = {'schema': 1, 'results': {'F0': 'match', 'F1': 'match'}}
        self.assertEqual(self.simulated(cases=2, start=1), (0, answered, 4))
        # Nothing here hangs or reaches a limit of its own. It all adds up to more time than there is.
        status, verdict, took = self.simulated(cases=30, start=20)
        self.assertLess(took, self.CALLER_SECONDS)
        self.assertEqual((status, verdict), (3, {'schema': 1, 'result': 'infra', 'reason': 'docker_timeout'}))

    def test_whatever_hangs_at_the_deadline_the_cleanup_ends_before_the_caller_kills_it(self):
        longest = 0
        for stage, hanging, reason in (
                ('remove_leftovers', ('ps',), 'docker_timeout'), ('remove_leftovers', ('rm',), 'docker_timeout'),
                *((build, hanging, reason) for build in ('build_runner', 'build_tree') for hanging, reason in (
                    (('start',), 'build_timeout'), (('create', 'rm'), 'cleanup_failed'),
                    (('start', 'rm'), 'cleanup_failed'), (('inspect', 'rm'), 'cleanup_failed'))),
                ('run_cases', ('start',), 'docker_timeout'), ('run_cases', ('start', 'rm'), 'cleanup_failed'),
                ('run_cases', ('create', 'rm'), 'cleanup_failed')):
            with self.subTest(stage=stage, hanging=hanging):
                status, verdict, took = self.simulated(hanging, stage, cases=3)
                self.assertEqual((status, verdict), (3, {'schema': 1, 'result': 'infra', 'reason': reason}))
                self.assertLess(took, self.CALLER_SECONDS)
                longest = max(longest, took)
        # The longest leaves the half minute that the clock here does not show: Python's own start and end.
        self.assertEqual(longest, self.CALLER_SECONDS - 30)

    def test_the_time_allowed_follows_the_callers_limit(self):
        self.assertEqual(bench.REPRO_CALLER_SECONDS, self.CALLER_SECONDS)

    def test_only_repro_has_a_deadline_and_every_stage_has_the_same_one(self):
        suite = self.bundle.with_name('suite.json')
        suite.write_bytes(suite_bytes(case('one')))
        suite.chmod(0o600)
        given, real_write_request = [], bench.write_request

        def write_request(cases, out, deadline=None):
            given.append(deadline)
            return real_write_request(cases, out, deadline)

        def build_runner(deadline=None):
            given.append(deadline)

        def build_tree(*_args, deadline=None):
            given.append(deadline)

        def run_cases(_program, _runner, _framed, _frames, _cases, deadline=None):
            given.append(deadline)
            return ['pass'], []

        with mock.patch.multiple(bench, write_request=write_request, build_runner=build_runner, build_tree=build_tree,
                                 run_cases=run_cases, remove_leftovers=lambda: None), \
                mock.patch.object(bench.time, 'monotonic', return_value=1000.0):
            self.assertEqual(self.main(), (0, {'schema': 1, 'results': {'F0': 'match'}}))
            self.assertEqual(given, [1000.0 + bench.REPRO_SECONDS] * 4)
            given.clear()
            self.assertEqual(self.main('score', '--suite-sha256', hashlib.sha256(suite.read_bytes()).hexdigest(),
                                       str(self.bundle), str(suite), 'a' * 40, 'b' * 40)[0], 0)
            self.assertEqual(given, [None] * 5)  # the frames, the runner, the candidate, its cases and the base

    def test_a_build_that_failed_is_no_answer_once_the_time_has_run_out(self):
        now = [1000.0]

        def build_tree(*_args, **_options):
            now[0] += took  # the compiler refused the candidate, and removing its container took until now
            raise bench.Refused(reason, status)

        # `fail` says that the candidate does not build. A container that may remain is reported at any time.
        for took, reason, status, ends in (
                (1, 'build_failed', 1, (1, 'fail', 'build_failed')),
                (self.CALLER_SECONDS, 'build_failed', 1, (3, 'infra', 'docker_timeout')),
                (self.CALLER_SECONDS, 'cleanup_failed', 3, (3, 'infra', 'cleanup_failed'))):
            with self.subTest(took=took, reason=reason), mock.patch.object(bench.time, 'monotonic', lambda: now[0]), \
                    mock.patch.multiple(bench, build_runner=lambda *_args: b'', build_tree=build_tree,
                                        remove_leftovers=lambda: None):
                exit_status, verdict = self.main()
                self.assertEqual((exit_status, verdict['result'], verdict['reason']), ends)


    def late_file(self, step, seconds, **stages):
        """Run `repro` with a request file that takes `seconds` to do `step`. Returns its status and its reason or
        results, and what it asked Docker for. `stages` replaces stages of the run."""
        now, asked = [1000.0], []

        class Request(io.BytesIO):
            def flush(self):
                now[0] += seconds if step == 'flush' else 0

            def close(self):
                now[0] += seconds if step == 'close' and not self.closed else 0
                super().close()

        def run(command, **_options):
            asked.append(command[1])
            raise subprocess.CalledProcessError(1, command)

        with mock.patch.object(bench.time, 'monotonic', lambda: now[0]), \
                mock.patch.object(bench.tempfile, 'TemporaryFile', Request), \
                mock.patch.multiple(subprocess, run=run, Popen=run), \
                mock.patch.multiple(bench, **stages) if stages else contextlib.nullcontext():
            status, verdict = self.main()
        return status, verdict.get('reason') or verdict['results'], asked

    def test_nothing_is_asked_of_docker_once_the_time_has_run_out_in_writing_the_request(self):
        self.assertEqual(self.late_file('flush', bench.REPRO_SECONDS), (3, 'docker_timeout', []))
        # Control: in time, the search for leftovers and the first build ask it.
        self.assertEqual(self.late_file('flush', bench.REPRO_SECONDS - 1), (3, 'infra_error', ['ps', 'create', 'rm']))

    def test_an_answer_is_none_once_the_time_has_run_out_in_closing_the_request(self):
        def refuse(reason, status):
            def stage(*_args, **_options):
                raise bench.Refused(reason, status)
            return stage

        stages = {'remove_leftovers': lambda: None, 'build_runner': lambda *_args: b'',
                  'build_tree': lambda *_args, **_options: b'', 'run_cases': lambda *_args: (['pass'], [])}
        for changed, in_time, late in (
                ({}, (0, {'F0': 'match'}), (3, 'docker_timeout')),
                ({'build_tree': refuse('build_failed', 1)}, (1, 'build_failed'), (3, 'docker_timeout')),
                # A container that may remain is reported at any time.
                ({'run_cases': refuse('cleanup_failed', 3)}, (3, 'cleanup_failed'), (3, 'cleanup_failed'))):
            for seconds, ends in ((bench.REPRO_SECONDS - 1, in_time), (bench.REPRO_SECONDS, late)):
                with self.subTest(changed=list(changed), seconds=seconds):
                    self.assertEqual(self.late_file('close', seconds, **{**stages, **changed}), (*ends, []))


class Leftovers(unittest.TestCase):
    """What a run removes of what earlier runs left, with a stand-in for Docker that lists containers and logs removals."""

    def setUp(self):
        ended = subprocess.Popen([sys.executable, '-c', 'pass'])
        ended.wait()
        other = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        self.ended, self.running = ended.pid, other.pid

    @staticmethod
    def container(pid, kind='bench', minutes=1, name=None, created=None):
        """A container as Docker has it. `pid` is its label, which can be any text."""
        made = (datetime.now().astimezone() - timedelta(minutes=minutes)).strftime('%Y-%m-%d %H:%M:%S %z %Z')
        return {'.ID': uuid.uuid4().hex * 2, '.Names': name or f'gascity-{kind}-{uuid.uuid4().hex}',
                '.Label "org.gascity.oracle.pid"': str(pid), '.CreatedAt': created or made}

    def sweep(self, containers, ps='', rm='print(sys.argv[-1])', seconds=2):
        """Return what the sweep asked Docker to remove, what it said on stderr, and how long it took.

        The stand-in fills in the format it is given as Docker does: a value as it is, or as JSON where
        the format says so, and a short ID unless it is told not to shorten.
        """
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (directory / 'containers').write_text(json.dumps(containers))
        (directory / 'removed').touch()
        (directory / 'docker').write_text(
            f'#!{sys.executable}\nimport json, pathlib, re, sys, time\nhere = pathlib.Path(__file__).parent\n'
            f'if sys.argv[1] == "ps":\n    {ps or "pass"}\n'
            '    for container in json.loads((here / "containers").read_text()):\n'
            '        if "--no-trunc" not in sys.argv:\n            container[".ID"] = container[".ID"][:12]\n'
            '        print(re.sub(r"\\{\\{(json )?\\(?(.+?)\\)?\\}\\}", lambda value: json.dumps(container[value[2]]) if value[1]\n'
            '                     else container[value[2]], sys.argv[sys.argv.index("--format") + 1]))\n'
            'if sys.argv[1] == "rm":\n    with (here / "removed").open("a") as log:\n'
            f'        log.write(sys.argv[-1] + "\\n")\n    {rm}\n')
        (directory / 'docker').chmod(0o700)
        started = time.monotonic()
        with mock.patch.dict(os.environ, PATH=f'{directory}{os.pathsep}{os.environ["PATH"]}'), \
                mock.patch.multiple(bench, DOCKER_SECONDS=2, REMOVE_SECONDS=seconds), \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            bench.remove_leftovers()
        return (directory / 'removed').read_text().split(), stderr.getvalue().splitlines(), time.monotonic() - started

    def test_only_a_case_or_build_container_of_a_run_that_has_ended_is_removed(self):
        case_left, build_left = self.container(self.ended), self.container(self.ended, 'oracle', minutes=9000)
        hexes = uuid.uuid4().hex
        removed, said, _ = self.sweep([
            case_left, build_left,
            # Another run's, and this process's own: their processes are there.
            self.container(self.running), self.container(self.running, 'oracle'), self.container(os.getpid()),
            self.container(1),
            # Not a case or build container, whatever its label says.
            *(self.container(self.ended, name=name) for name in (
                f'gascity-bench-admit-{hexes}', f'gascity-other-{hexes}', f'gascity-bench-{hexes}0',
                f'x-gascity-bench-{hexes}', f'gascity-bench-{hexes[:31]}')),
            # A label that names no process.
            *(self.container(label) for label in (
                0, -1, -self.ended, '', 'all', f'{self.ended} 1', '9' * 10, f'{self.ended}\n', f' {self.ended}'))])
        # Each by its whole ID, which is one container whatever its name comes to mean.
        self.assertEqual((removed, said), ([case_left['.ID'], build_left['.ID']], []))

    def test_no_label_can_have_another_container_removed(self):
        live, left = self.container(self.running), self.container(self.ended)
        made, entry = live['.CreatedAt'], {'id': live['.ID'], 'name': live['.Names'], 'pid': str(self.ended),
                                           'created': live['.CreatedAt']}
        # A label that would add a line, or an end to its own, if it were listed as it is.
        for label in (f'1\n{live[".Names"]}\t{self.ended}\t{made}', f'1\t{made}\n{live[".Names"]}\t{self.ended}',
                      f'1\n{json.dumps(entry)}\n', f'1","created":"x"}}\n{json.dumps(entry)}\n{{"id":"',
                      f'{self.ended}","id":"{live[".ID"]}', f'1\x85{json.dumps(entry)}\u2028{json.dumps(entry)}'):
            with self.subTest(label=label):
                removed, said, _ = self.sweep([live, self.container(label), left])
                self.assertEqual((removed, said), ([left['.ID']], []))

    def test_a_container_older_than_any_run_beside_a_process_with_its_number_is_left_and_named(self):
        old = self.container(self.running, minutes=61)
        undated = self.container(self.running, 'oracle', created='some time ago')
        removed, said, _ = self.sweep([old, undated, self.container(self.running, minutes=59)])
        self.assertEqual(removed, [])
        self.assertEqual(said, [f'bench: left container {container[".Names"]} alone: process {self.running} exists, '
                                'but the container is older than a run lasts' for container in (old, undated)])

    def test_what_could_not_be_looked_for_or_removed_is_said_and_nothing_else_changes(self):
        left = [self.container(self.ended), self.container(self.ended)]
        ids = [container['.ID'] for container in left]
        for ps in ('sys.exit(1)', 'time.sleep(600)', 'print("not JSON")'):
            with self.subTest(ps=ps):
                removed, said, took = self.sweep(left, ps=ps)
                self.assertEqual((removed, said), ([], ['bench: could not look for containers that earlier runs left']))
                self.assertLess(took, 10)

        def named(what, containers):
            return [f'bench: {what} container {container[".Names"]}, left by process {self.ended}, which has ended'
                    for container in containers]

        removed, said, _ = self.sweep(left, rm='sys.exit("in use")')
        self.assertEqual((removed, said), (ids, named('could not remove', left)))
        # Removals that do not end have one allowance between them, not one each. When it is used up no
        # removal is asked for, and each container that remains is named.
        many = [self.container(self.ended) for _ in range(8)]
        removed, said, took = self.sweep(many, rm='time.sleep(600)')
        self.assertEqual(removed, [many[0]['.ID']])
        self.assertEqual(said, named('could not remove', many[:1]) + named('no time left to remove', many[1:]))
        self.assertLess(took, 2 + 6)
        # A removal gets what the ones before it left, not the whole allowance: each of these would take four
        # seconds of the six, so the first ends, the second is cut off and the third is not asked for.
        removed, said, _ = self.sweep(many[:3], rm='time.sleep(4)', seconds=6)
        self.assertEqual(removed, [container['.ID'] for container in many[:2]])
        self.assertEqual(said, named('could not remove', many[1:2]) + named('no time left to remove', many[2:3]))
        # Control: the same listing with a Docker that answers.
        self.assertEqual(self.sweep(left)[:2], (ids, []))

    def test_a_message_that_cannot_be_written_changes_neither_the_answer_nor_the_exit_status(self):
        # A process of its own, since the interpreter tries its stderr once more as it ends. Docker cannot
        # list anything, so the sweep has something to say. The builds and the case are stood in for.
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (temp / 'docker').write_text('#!/bin/sh\nexit 1\n')
        (temp / 'docker').chmod(0o700)
        (temp / 'bundle').touch()
        script = (f'import sys\nfrom unittest import mock\nsys.path.insert(0, {str(ORACLE)!r})\nimport bench\n'
                  'with mock.patch.multiple(bench, build_runner=lambda *_: b"", build_tree=lambda *_, **_more: b"",\n'
                  '                         run_cases=lambda *_: (["pass"], [])):\n'
                  f'    raise SystemExit(bench.main(["repro", {str(temp / "bundle")!r}, "a" * 40, "b" * 40]))\n')
        entry = {'id': 'F1', 'args': [], 'stdin': '', 'exit': 0, 'stdout': '', 'stderr': ''}
        request = json.dumps({'schema': 1, 'cases': [entry]}).encode()
        env = dict(os.environ, PATH=f'{temp}{os.pathsep}{os.environ["PATH"]}')
        message = b'bench: could not look for containers that earlier runs left\n'
        for stderr, redirect, said in (('open', '', message), ('a broken pipe', '', b''), ('closed', ' 2>&-', b'')):
            with self.subTest(stderr=stderr):
                read, write = os.pipe()
                with open(read, 'rb') as reader:
                    if stderr == 'a broken pipe':
                        reader.close()
                    try:
                        done = subprocess.run(['/bin/sh', '-c', f'exec "$@"{redirect}', 'sh', sys.executable, '-I', '-B',
                                               '-c', script], input=request, stdout=subprocess.PIPE, stderr=write,
                                              env=env, timeout=60)
                    finally:
                        os.close(write)
                    self.assertEqual(b'' if reader.closed else reader.read(), said)
                self.assertEqual((done.returncode, done.stdout),
                                 (0, b'{"results": {"F1": "match"}, "schema": 1}\n'))

    def test_a_run_looks_for_leftovers_once_before_it_first_asks_docker_for_anything(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        suite, bundle = temp / 'suite.json', temp / 'bundle'
        suite.write_bytes(suite_bytes(case('one')))
        suite.chmod(0o600)
        bundle.touch()
        entry = {'id': 'F1', 'args': [], 'stdin': '', 'exit': 0, 'stdout': '', 'stderr': ''}
        request = json.dumps({'schema': 1, 'cases': [entry]}).encode()
        handlers = {sig: signal.getsignal(sig) for sig in bench.STOP_SIGNALS}
        self.addCleanup(lambda: [signal.signal(sig, handler) for sig, handler in handlers.items()])
        score = ['score', '--suite-sha256', hashlib.sha256(suite.read_bytes()).hexdigest(), str(bundle), str(suite)]

        def done(argv):
            did = []

            def build_runner(_deadline=None):
                did.append('build')
                raise bench.Refused('infra_error')

            with mock.patch.multiple(bench, remove_leftovers=lambda: did.append('sweep'), build_runner=build_runner), \
                    mock.patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(request))), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(bench.main(argv), 3)
            return did

        self.assertEqual(done([*score, 'a' * 40, 'b' * 40]), ['sweep', 'build'])
        self.assertEqual(done(['repro', str(bundle), 'a' * 40, 'b' * 40]), ['sweep', 'build'])
        # A run that is refused before it needs Docker asks nothing of it.
        self.assertEqual(done([*score, 'a' * 40, 'a' * 40]), [])
        self.assertEqual(done(['repro', str(temp / 'missing'), 'a' * 40, 'b' * 40]), [])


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

        def accepted(suite=self.suite):
            # The digest is recorded once the suite has been read and found sound. The bundle is looked for after.
            verdict = self.refused('score', '--suite-sha256', self.digest(), missing, suite, *self.shas)
            return 'suite_sha256' in verdict

        self.assertTrue(accepted())
        for mode in (0o644, 0o640, 0o604):
            with self.subTest(mode=oct(mode)):
                self.suite.chmod(mode)
                self.assertFalse(accepted())
        self.suite.chmod(0o600)
        self.assertTrue(accepted())
        for body in (b'', suite_bytes(), suite_bytes(case(self.marker, exit=126)),
                     suite_bytes(case(self.marker, stdin_gen={'repeat': 1, 'block': [self.marker], 'x': 1}))):
            with self.subTest(body=body[:40]):
                self.suite.write_bytes(body)
                self.assertNotIn('suite_sha256', self.refused(
                    'score', '--suite-sha256', self.digest(), missing, self.suite, *self.shas))
        self.suite.write_bytes(suite_bytes(case(self.marker)))
        # A link is read as the file it names, and that file's own mode decides.
        link = self.temp / 'link.json'
        link.symlink_to(self.suite)
        self.assertTrue(accepted(link))
        fifo = self.temp / 'fifo'
        os.mkfifo(fifo, 0o600)
        for suite in (self.temp, self.temp / 'absent.json', fifo):
            with self.subTest(suite=suite.name):
                self.assertFalse(accepted(suite))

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

    def test_the_docker_call_that_failed_is_in_no_verdict(self):
        def stalls(_args, _report):
            raise bench.CaseFailure('docker_timeout', 'launcher')

        def stalls_in_public(args, report):
            report.reveal = True
            stalls(args, report)

        handlers = {sig: signal.getsignal(sig) for sig in bench.STOP_SIGNALS}
        self.addCleanup(lambda: [signal.signal(sig, handler) for sig, handler in handlers.items()])
        plain = {'schema': 1, 'result': 'infra', 'image': bench.IMAGE}
        for command, work, verdict in (
                ('score', stalls, plain), ('score', stalls_in_public, {**plain, 'reason': 'docker_timeout'}),
                ('repro', stalls, {'schema': 1, 'result': 'infra', 'reason': 'docker_timeout'})):
            argv = [command, 'bundle', *self.shas] if command == 'repro' else \
                ['score', '--suite-sha256', '0' * 64, 'bundle', str(self.suite), *self.shas]
            with self.subTest(command=command, work=work.__name__), mock.patch.object(bench, command, work), \
                    contextlib.redirect_stdout(io.StringIO()) as stdout, \
                    contextlib.redirect_stderr(io.StringIO()) as stderr:
                status = bench.main(argv)
            self.assertEqual((status, stderr.getvalue(), json.loads(stdout.getvalue())), (3, '', verdict))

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


    def test_a_reproduction_that_never_started_is_a_sandbox_failure(self):
        entry = {'id': 'F1', 'args': [], 'stdin': '', 'exit': 0, 'stdout': '', 'stderr': ''}
        request = json.dumps({'schema': 1, 'cases': [entry, {**entry, 'id': 'F2'}]})
        bundle = self.temp / 'bundle'
        bundle.touch()
        handlers = {sig: signal.getsignal(sig) for sig in bench.STOP_SIGNALS}
        self.addCleanup(lambda: [signal.signal(sig, handler) for sig, handler in handlers.items()])
        for outcomes, status, verdict in (
                (['pass', 'stdout'], 0, {'schema': 1, 'results': {'F1': 'match', 'F2': 'differ'}}),
                (['timeout', 'killed'], 0, {'schema': 1, 'results': {'F1': 'differ', 'F2': 'differ'}}),
                (['pass', 'not_started'], 3, {'schema': 1, 'result': 'infra', 'reason': 'case_not_started'})):
            with self.subTest(outcomes=outcomes), \
                    mock.patch.multiple(bench, build_runner=lambda *_args: b'', build_tree=lambda *_args, **_more: b'',
                                        run_cases=lambda *_args, outcomes=outcomes: (outcomes, []),
                                        remove_leftovers=lambda: None), \
                    mock.patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(request.encode()))), \
                    contextlib.redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(bench.main(['repro', str(bundle), *self.shas]), status)
            self.assertEqual(json.loads(stdout.getvalue()), verdict)
        # The reviewer's adapter turns that verdict into no answer at all.
        answer = json.dumps({'schema': 1, 'result': 'infra', 'reason': 'case_not_started'})
        sandbox = command_sandbox([sys.executable, '-c', f'print({answer!r}); raise SystemExit(3)'])
        with self.assertRaises(SandboxError):
            sandbox([entry])


@unittest.skipUnless(DOCKER, 'opt-in Docker canaries')
class Runner(unittest.TestCase):
    """benchrun in its case container, against shell scripts and stand-ins for itself."""

    @classmethod
    def setUpClass(cls):
        cls.runner = bench.build_runner()

    def setUp(self):
        self.addCleanup(assert_no_containers, os.getpid())

    def run_cases(self, script, *cases, runner=None, deadline=None, retried=None):
        program = script if isinstance(script, bytes) else ('#!/bin/sh\n' + script).encode()
        cases = bench.parse_suite(suite_bytes(*cases))
        with tempfile.TemporaryFile() as request:
            frames = bench.write_request(cases, request)
            return bench.run_cases(program, runner or self.runner, request, frames, cases, deadline, retried)

    def outcomes(self, script, *cases, **options):
        return self.run_cases(script, *cases, **options)[0]

    def one_frame(self, damage):
        """Run one echo case whose frame `damage` has changed, and return benchrun's result."""
        request = io.BytesIO()
        bench.write_request(bench.parse_suite(suite_bytes(case('one'))), request)
        with bench.mounted(b'#!/bin/sh\ncat\n', self.runner) as mount, tempfile.TemporaryFile() as frame:
            frame.write(damage(request.getvalue()))
            frame.seek(0)
            return bench.case_container(frame, mount, 10, None)

    def test_each_case_is_a_process_with_its_own_arguments_and_input(self):
        script = 'case "$1" in echo) cat;; args) printf "%s|" "$@";; code) exit 7;; esac\n'
        self.assertEqual(self.outcomes(
            script, case('a', stdin='one\n', stdout='one\n'),
            case('b', 'args', args=['args', '', 'two words', 'é\n'], stdout='args||two words|é\n|'),
            case('c', 'code', exit=7, stdout=''), case('d', stdin='four\n', stdout='four\n'),
            case('e', 'code', stdout='')), ['pass', 'pass', 'pass', 'pass', 'exit'])

    def test_a_program_runs_as_another_user_than_the_runner_with_nothing_in_its_environment(self):
        script = ('echo "$(id -u):$(id -g) $(grep -c . /proc/$$/environ)"\n'
                  'stat -c %u /proc/1 /proc/1/fd /proc/$PPID /proc/$PPID/fd /proc/$PPID/mem\n'
                  'grep -E "^(CapEff|NoNewPrivs|THP_enabled):" /proc/self/status\n')
        # The launcher is the program's parent and has its user. Its files in /proc are root's all
        # the same, because it has given up being traceable.
        expected = ('65534:65534 0\n65533\n65533\n65534\n0\n0\n'
                    'THP_enabled:\t0\nCapEff:\t0000000000000000\nNoNewPrivs:\t1\n')
        self.assertEqual(self.outcomes(script, case('one', stdout=expected)), ['pass'])

    def test_input_the_program_did_not_read_does_not_hold_up_the_case(self):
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

    def test_arguments_at_the_frame_limit_arrive(self):
        # Refused one argument further on: Suites.test_arguments_that_do_not_fit_a_frame_once_escaped_are_refused.
        long = case('long', args=['\x01' * 4096] * 42, stdout='42 4096')
        self.assertEqual(self.outcomes('printf "%s %s" "$#" "${#1}"\n', long, case('after', stdout='1 4')),
                         ['pass', 'pass'])

    def test_timeouts_and_output_limits_end_the_case_and_not_the_run(self):
        script = 'case "$1" in slow) sleep 60;; flood) exec yes;; *) cat;; esac\n'
        started = time.monotonic()
        self.assertEqual(self.outcomes(script, case('slow', 'slow', timeout_seconds=1), case('flood', 'flood'),
                                       case('fine')), ['timeout', 'output_limit', 'pass'])
        self.assertLess(time.monotonic() - started, 60)

    def test_output_left_open_is_reported_whatever_the_exit_status(self):
        # The program exits at once. A process it started keeps both of its output pipes.
        script = 'sleep 20 &\ncat\nexit "$1"\n'
        started = time.monotonic()
        self.assertEqual(self.outcomes(script, case('zero', '0'), case('nonzero', '1', exit=1),
                                       case('wrong-as-well', '1')), ['open_pipes'] * 3)
        self.assertLess(time.monotonic() - started, 20)
        # Control: with its output closed, the same process left behind changes nothing.
        closed = 'sleep 20 >/dev/null 2>&1 &\ncat\nexit "$1"\n'
        self.assertEqual(self.outcomes(closed, case('zero', '0'), case('nonzero', '1', exit=1)), ['pass', 'pass'])

    def test_a_program_that_cannot_start_is_reported(self):
        outcomes, results = self.run_cases(b'not something the kernel can run\n', case('one'))
        self.assertEqual((outcomes, results[0]['failed']), (['not_started'], 'start'))
        # The program is not something an argument can choose.
        with bench.mounted(b'#!/bin/sh\ncat\n', self.runner) as mount:
            for args in (['/bin/cat'], ['launch', '/bin/cat'], ['serve']):
                with self.subTest(args=args):
                    done = subprocess.run(
                        ['docker', 'run', '--rm', '--pull', 'never', '--network', 'none', '--read-only',
                         '--cap-drop', 'ALL', '--user', bench.RUNNER_USER, '--log-driver', 'none',
                         '--label', f'org.gascity.oracle.pid={os.getpid()}',
                         '--mount', f'type=bind,src={mount},dst=/oracle,readonly', '--workdir', '/oracle',
                         '--entrypoint', '/oracle/benchrun', bench.IMAGE, *args],
                        stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
                    self.assertEqual((done.returncode, done.stdout), (2, b''))

    def test_damaged_input_is_never_an_answer(self):
        self.assertEqual(bench.outcome(parsed(), self.one_frame(lambda frame: frame)), 'pass')
        flipped = self.one_frame(lambda frame: frame.replace(b'in\n', b'ni\n', 1))
        self.assertEqual(flipped['failed'], 'input')
        with self.assertRaises(bench.Refused):
            bench.outcome(parsed(), flipped)
        for damage in (lambda frame: frame[:-10], lambda frame: frame[:20], lambda frame: b'',
                       lambda frame: frame.replace(b'"stdin_bytes": 3', b'"stdin_bytes": 3, "expect": 0', 1)):
            with self.assertRaises(bench.Refused) as refused:
                self.one_frame(damage)
            self.assertEqual((refused.exception.reason, refused.exception.status), ('infra_error', 3))

    def stand_in(self, body, said='ready starting accepted'):
        """A runner that says all that comes before a program runs, its launcher's line too, and then does `body`.

        Its launcher only waits. `said` is what it says first, a line for each word.
        """
        lines = ''.join(f'echo {word}\n' for word in said.split())
        return f'#!/bin/sh\n[ "$1" = launch ] && exec sleep 60\n{lines}{body}\n'.encode()

    def refusal(self, runner, *cases, script='cat\n'):
        with self.assertRaises(bench.Refused) as refused:
            self.run_cases(script, *cases or (case('limited', memory_mib=64),), runner=runner)
        return refused.exception

    def test_a_runner_the_kernel_ended_for_memory_is_this_cases_memory_and_no_other_end_is(self):
        # The kernel ends the container's first process when the container, which holds one case, is at its limit.
        grow = 'x=xxxxxxxxxxxxxxxx\nwhile :; do x=$x$x; done'
        outcomes, results = self.run_cases('cat\n', case('limited', memory_mib=64), case('unlimited'),
                                           runner=self.stand_in(grow))
        self.assertEqual(outcomes, ['memory', 'killed'])
        self.assertEqual(results[0], bench.absent(failed='killed', peak_kib=bench.CONTAINER_MEMORY_MIB * 1024))
        self.assertFalse(bench.REJECTING.intersection(outcomes[1:]))
        # A runner that ends any other way, or says anything but one result and its hash, is not an answer.
        line = json.dumps(result()).encode()
        digest, zeros = hashlib.sha256(line + b'\n').hexdigest(), '0' * 64
        forged = line.decode().replace('"', '\\"')
        for body in ('exit 137', 'exit 0', 'exit 1', f'echo "{forged}"; echo {zeros}',
                     f'echo "{forged}"', f'echo "{forged}"; echo {digest}; exit 1',
                     f'echo "{forged}"; echo {digest}; echo more'):
            # Each waits until Docker has started the launcher. A stand-in that ended sooner would be
            # refused because that request failed, whatever it had said.
            with self.subTest(body=body[-40:]):
                failure = self.refusal(self.stand_in('sleep 2; ' + body))
                self.assertEqual((failure.reason, failure.status), ('infra_error', 3))
                self.assertNotIsInstance(failure, bench.CaseFailure)
        # Control: the stand-in can give a result that is accepted.
        sound = self.stand_in(f'sleep 2; echo "{forged}"; echo {digest}')
        self.assertEqual(self.outcomes('cat\n', case('one'), runner=sound), ['pass'])

    def test_memory_that_ended_something_else_in_the_container_is_not_the_cases_memory_failure(self):
        # A process other than the first takes the memory and is the one the kernel ends. The first
        # then ends by itself, with no result. Docker says that memory ended something in the container.
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = docker_shim(scratch / 'shim', (
            'if sys.argv[1] == "inspect":\n'
            '    described = subprocess.run([real, *sys.argv[1:]], stdout=subprocess.PIPE)\n'
            f'    pathlib.Path({str(scratch / "state")!r}).write_bytes(described.stdout)\n'
            '    sys.stdout.buffer.write(described.stdout)\n'
            '    sys.exit(described.returncode)\n'))
        other = self.stand_in('sleep 2\n(echo 1000 > /proc/self/oom_score_adj\nx=xxxxxxxxxxxxxxxx\n'
                              'while :; do x=$x$x; done)\nexit 2')
        with mock.patch.dict(os.environ, env):
            failure = self.refusal(other)
        self.assertEqual((failure.reason, failure.status), ('infra_error', 3))
        self.assertNotIsInstance(failure, bench.CaseFailure)
        # Control: that is what Docker said, and all that kept this from being a memory failure is the status.
        state = json.loads((scratch / 'state').read_text())
        self.assertEqual({field: state[field] for field in bench.STATE_FIELDS},
                         {'Status': 'exited', 'Running': False, 'Error': '', 'OOMKilled': True, 'ExitCode': 2})

    def test_a_runner_that_never_said_the_program_was_starting_gives_no_answer_about_it(self):
        # However the stand-in ends without that line, there was no program: not its memory, not its time.
        grow = 'x=xxxxxxxxxxxxxxxx\nwhile :; do x=$x$x; done'
        with mock.patch.multiple(bench, START_SECONDS=8):
            for body, reason in ((grow, 'infra_error'), ('sleep 2; exit 137', 'infra_error'),
                                 ('sleep 60', 'docker_timeout')):
                with self.subTest(body=body[-20:]):
                    failure = self.refusal(self.stand_in(body, said='ready'), case('one', timeout_seconds=1, memory_mib=64))
                    self.assertEqual((failure.reason, failure.status, failure.stage), (reason, 3, 'launcher'))
            # With that line and not the launcher's own after it, there was no program either.
            with mock.patch.multiple(bench, CASE_MARGIN=5):
                failure = self.refusal(self.stand_in('sleep 60', said='ready starting'), case('one', timeout_seconds=1))
                self.assertEqual((failure.reason, failure.stage), ('docker_timeout', 'launcher'))
                failure = self.refusal(self.stand_in('sleep 2\n' + grow, said='ready starting'))
                self.assertEqual(failure.reason, 'infra_error')
                self.assertNotIsInstance(failure, bench.CaseFailure)
            # Nor is anything it says in that line's place.
            failure = self.refusal(self.stand_in('sleep 2', said='ready started'))
            self.assertEqual((failure.reason, failure.stage), ('infra_error', 'launcher'))

    def held_up(self, *before, milliseconds):
        """benchrun built from its source, asleep for that long just before each line that starts as one of `before`."""
        source = bench.RUNNER_SOURCE.read_text()
        for line in before:
            self.assertEqual(source.count(line), 1)
            source = source.replace(line, f'time.Sleep({milliseconds} * time.Millisecond)\n{line}')
        changed = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'benchrun.go'
        changed.write_text(source)
        with mock.patch.object(bench, 'RUNNER_SOURCE', changed):
            return bench.build_runner()

    def test_no_program_runs_before_its_time_is_counted(self):
        # The first process is held up for three seconds: after the launcher has said that it is
        # starting the program and before the case's time is counted, or after that and before the
        # launcher is answered. Either way the launcher waits for its answer and gives up on it, so
        # there is no program and no result: not for a program that takes two seconds and has one,
        # which could have ended before its time was counted, and not for a quick one, which would
        # have been out of time before it existed.
        slow, quick, one = 'sleep 2; cat\n', 'cat\n', case('one', timeout_seconds=1)
        counted, answered = "\t// The host counts the case's time from this line", '\t// Only now may the program exist'
        for before in (counted, answered):
            runner = self.held_up(before, milliseconds=3000)
            for script in (slow, quick):
                with self.subTest(before=before, script=script):
                    failure = self.refusal(runner, one, script=script)
                    self.assertEqual((failure.reason, failure.status), ('infra_error', 3))
                    self.assertNotIsInstance(failure, bench.CaseFailure)
        # Control: held up for less than the launcher waits, each program gets its own answer, as it
        # does from the runner as it is.
        for runner in (self.held_up(counted, answered, milliseconds=100), self.runner):
            self.assertEqual([self.outcomes(script, one, runner=runner) for script in (slow, quick)],
                             [['timeout'], ['pass']])

    def test_a_launcher_that_is_held_up_before_it_starts_the_program_is_not_the_programs_timeout(self):
        one = case('one', timeout_seconds=1)
        reads, takes = '\tif answer, err := in.ReadByte()', '\tif _, err := host.WriteString('
        tells, starts = '\tif err := reports.Encode(acceptance{', '\terr = cmd.Start()'
        # The launcher is held up for three times the case's timeout after the case's time began: before
        # it reads the answer, after that and before it takes it, and before it tells the first process
        # that it has. That process is as it should be, and its timer runs out. There was no program.
        for before in (reads, takes, tells):
            with self.subTest(before=before):
                failure = self.refusal(self.held_up(before, milliseconds=3000), one)
                self.assertEqual((failure.reason, failure.status), ('infra_error', 3))
                self.assertNotIsInstance(failure, bench.CaseFailure)
        # Held up for less than the timeout and for longer than an answer is good for, once it has read
        # it: a program that takes half a second would get what is left, and be out of time.
        read = '\tif answer, err := in.ReadByte(); err != nil || answer != ack || '
        source = bench.RUNNER_SOURCE.read_text()
        self.assertEqual(source.count(read), 1)
        changed = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'benchrun.go'
        changed.write_text(source.replace(read, (
            '\tanswer, err := in.ReadByte()\n\ttime.Sleep(800 * time.Millisecond)\n\tif err != nil || answer != ack || ')))
        with mock.patch.object(bench, 'RUNNER_SOURCE', changed):
            runner = bench.build_runner()
        self.assertEqual(self.refusal(runner, one, script='sleep 0.5; cat\n').reason, 'infra_error')
        # Held up past the host's own margin too, with the first process, which then cannot say that
        # there is no result: the container still runs when the host's time for the case is up.
        # The first process sleeps when its timer has run out, and the launcher before it reads.
        expired = '\t\tif err := conn.CloseRead(); err != nil {'
        with mock.patch.multiple(bench, CASE_MARGIN=5):
            failure = self.refusal(self.held_up(reads, expired, milliseconds=60000), one)
        self.assertEqual((failure.reason, failure.status, failure.stage), ('docker_timeout', 3, 'launcher'))
        # Control, and the limit that remains: once the launcher has said that it is about to start the
        # program, a launcher that is held up cannot be told from a program that runs for as long.
        self.assertEqual(self.outcomes('cat\n', one, runner=self.held_up(starts, milliseconds=3000)), ['timeout'])

    def test_a_program_out_of_time_is_a_timeout_when_the_runner_is_late_to_hear_of_it(self):
        # The first process is held up from its answer to the launcher until after the case's time. What
        # the launcher said before it started the program is there by then, and is not lost.
        runner = self.held_up('\taccepted := make(chan bool, 1)', milliseconds=2000)
        self.assertEqual(self.outcomes('sleep 60\n', case('one', timeout_seconds=1), runner=runner), ['timeout'])

    def test_a_container_that_stops_responding_is_ended_from_outside_and_is_a_timeout(self):
        # The first case's container is frozen once its launcher has said that it is about to start the program:
        # nothing in it runs, and nothing can be run in it. This stands for one that is stuck at its
        # memory limit.
        real_read, frozen = bench.Attached.read, []

        def read(attached, limit, until=None):
            answer = real_read(attached, limit, until)
            if until == bench.MARKER and answer and not frozen:
                self.assertTrue(real_read(attached, limit, bench.ACCEPTED))
                name = attached.child.args[-1]
                subprocess.check_call(['docker', 'pause', name], stdout=subprocess.DEVNULL, timeout=30)
                refused = subprocess.run(['docker', 'exec', name, 'true'], capture_output=True, timeout=30)
                frozen.append((name, refused.returncode))
            return answer

        started = time.monotonic()
        with mock.patch.object(bench.Attached, 'read', read), mock.patch.multiple(bench, CASE_MARGIN=2):
            outcomes, results = self.run_cases(
                'sleep "$1"\n', case('frozen', '60', timeout_seconds=2, memory_mib=64, stdout=''),
                case('after', '0', stdout=''))
        self.assertEqual((outcomes, results[0]), (['timeout', 'pass'], bench.absent(timed_out=True)))
        self.assertLess(time.monotonic() - started, 60)
        name, refused = frozen[0]
        self.assertNotEqual(refused, 0)  # the container could not be asked anything
        gone = subprocess.run(['docker', 'inspect', name], capture_output=True, timeout=30)
        self.assertIn(b'no such object', gone.stderr.lower())

    def test_a_client_that_outlasts_its_container_is_not_the_programs_timeout(self):
        # The program ran to its end and benchrun gave its result. The attached client passes all of
        # that on, and then neither ends nor closes its output.
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
        env = docker_shim(scratch / 'shim', (
            'if sys.argv[1] == "start":\n'
            '    status = subprocess.call([real, *sys.argv[1:]])\n'
            f'    pathlib.Path({str(scratch / "ended")!r}).write_text(str(status))\n'
            '    time.sleep(600)\n'))
        started = time.monotonic()
        with mock.patch.dict(os.environ, env), mock.patch.multiple(bench, CASE_MARGIN=2), \
                self.assertRaises(bench.CaseFailure) as refused:
            self.run_cases('cat\n', case('one', timeout_seconds=1), case('two'))
        self.assertEqual((refused.exception.reason, refused.exception.stage), ('docker_timeout', 'client'))
        self.assertEqual((scratch / 'ended').read_text(), '0')  # the real client had ended, with a result
        self.assertLess(time.monotonic() - started, 60)

    def test_a_case_is_run_again_only_if_its_program_cannot_have_started(self):
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))

        def failing_once(call, really):
            """A client whose first `call` reports failure, after really making the call or without making it."""
            (scratch / call).mkdir()
            return docker_shim(scratch / call / 'shim', (
                f'log = pathlib.Path({str(scratch / call / "calls")!r})\n'
                'with log.open("a") as out:\n    out.write(sys.argv[1] + "\\n")\n'
                f'if sys.argv[1] == {call!r} and log.read_text().split().count({call!r}) == 1:\n'
                + ('    subprocess.call([real, *sys.argv[1:]])\n' if really else '') + '    sys.exit(1)\n'))

        def calls(call):
            made = (scratch / call / 'calls').read_text().split()
            return [made.count(name) for name in ('create', 'start', 'exec', 'rm')]

        # Docker does not start the first container. Nothing ran in it, so the case gets a second one,
        # with all of its input, and its answer is the answer.
        retried = []
        with mock.patch.dict(os.environ, failing_once('start', False)):
            outcomes = self.outcomes('cat\n', case('one'), case('two', stdin='other\n', stdout='other\n'),
                                     retried=retried)
        self.assertEqual((outcomes, retried, calls('start')), (['pass', 'pass'], ['infra_error at start'], [3, 3, 2, 3]))
        # Docker starts the launcher and then reports that it did not. The program ran, here to a wrong
        # answer, and a second run could give another: there is no second run and no answer.
        with mock.patch.dict(os.environ, failing_once('exec', True)), self.assertRaises(bench.CaseFailure) as refused:
            self.outcomes('echo wrong\n', case('one'), retried=retried)
        self.assertEqual((refused.exception.reason, refused.exception.stage), ('infra_error', 'launch'))
        self.assertEqual((retried, calls('exec')), (['infra_error at start'], [1, 1, 1, 1]))

    def test_the_callers_deadline_ends_the_run_as_an_infrastructure_failure(self):
        for wait, most in ((0, 5), (4, 30)):
            started = time.monotonic()
            with self.subTest(wait=wait), self.assertRaises(bench.Refused) as refused:
                self.run_cases('sleep 60\n', case('slow', timeout_seconds=60), case('never'),
                               deadline=started + wait)
            self.assertEqual((refused.exception.reason, refused.exception.status), ('docker_timeout', 3))
            self.assertLess(time.monotonic() - started, most)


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
        return docker_shim(self.temp / 'shim', action)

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
                    '    print(\'ready\\n{"exit": 0}\')\n    sys.exit(0)\n')),
                ('the program cannot be started', cases, 'infra', self.docker_shim(
                    'if sys.argv[1] == "exec":\n    sys.exit(1)\n'))):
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

    def test_a_run_removes_what_a_run_that_has_ended_left_and_nothing_of_one_that_has_not(self):
        candidate = self.candidate()
        ended = subprocess.Popen([sys.executable, '-c', 'pass'])
        ended.wait()
        other = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        made = {}
        for pid in (ended.pid, other.pid):
            for kind in ('bench', 'oracle'):
                name = f'gascity-{kind}-{uuid.uuid4().hex}'
                self.addCleanup(subprocess.run, ['docker', 'rm', '-f', name], capture_output=True, timeout=60)
                subprocess.check_call(
                    ['docker', 'create', '--name', name, '--pull', 'never', '--network', 'none',
                     '--label', f'org.gascity.oracle.pid={pid}', bench.IMAGE, 'true'],
                    stdout=subprocess.DEVNULL, timeout=60)
                made[name] = pid
        # A label with a second line that names a container of the run that is going on.
        forger = f'gascity-p2p2-forger-{uuid.uuid4().hex}'
        self.addCleanup(subprocess.run, ['docker', 'rm', '-f', forger], capture_output=True, timeout=60)
        subprocess.check_call(
            ['docker', 'create', '--name', forger, '--pull', 'never', '--network', 'none', '--label',
             f'org.gascity.oracle.pid=1\n{name}\t{ended.pid}\tnow', bench.IMAGE, 'true'],
            stdout=subprocess.DEVNULL, timeout=60)
        # The run says nothing of either on stderr, which `score` checks.
        self.assertEqual(self.score([case('one')], candidate)['result'], 'pass')
        there = subprocess.check_output(['docker', 'ps', '-a', '--filter', 'label=org.gascity.oracle.pid',
                                         '--format', '{{.Names}}'], timeout=15).decode().split()
        self.assertEqual({name: pid for name, pid in made.items() if name in there},
                         {name: pid for name, pid in made.items() if pid == other.pid})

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
        # Each case has a container of its own, whose configuration holds no limit of the case's.
        cases_in = [argv for argv in creates if '/oracle/benchrun' in argv]
        self.assertEqual((len(creates), len(cases_in)), (8, 5), creates)
        names = set()
        proxies = [part for key in bench.PROXIES for part in ('--env', f'{key}=', '--env', f'{key.lower()}=')]
        for argv in cases_in:
            names.add(argv[argv.index('--name') + 1])
            for flag in ('--name', '--label', '--mount'):  # the only values that change from run to run
                argv[argv.index(flag) + 1] = '*'
            self.assertEqual(argv, [
                'create', '-i', '--name', '*', '--pull', 'never', '--label', '*', '--network', 'none', '--ipc', 'none',
                '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--user', '65533:65533',
                '--pids-limit', '128', '--memory', '512m', '--memory-swap', '512m', '--cpus', '1',
                '--ulimit', 'msgqueue=0', '--log-driver', 'none',
                '--mount', '*', '--workdir', '/oracle', '--entrypoint', '/oracle/benchrun', *proxies, bench.IMAGE])
        # The program is started in it as another user, with nothing of the case in the command.
        started = [argv for argv in map(lambda path: path.read_text().split('\0'), log.glob('*.argv'))
                   if argv[0] == 'exec']
        self.assertEqual(len(names), 5)
        self.assertEqual(sorted(started), sorted(
            ['exec', '-d', '--user', '65534:65534', name, '/oracle/benchrun', 'launch'] for name in names))
        # Nothing else is asked of Docker about a case container: its result comes over the attached client.
        # The one listing is the search for what earlier runs left, and it names nothing of this run.
        asked = [path.read_text().split('\0') for path in log.glob('*.argv')]
        self.assertEqual({argv[0] for argv in asked}, {'ps', 'create', 'start', 'exec', 'inspect', 'rm'})
        self.assertEqual([argv for argv in asked if argv[0] == 'ps'], [[
            'ps', '-a', '--no-trunc', '--filter', 'label=org.gascity.oracle.pid', '--format', bench.LISTING]])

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

    def test_a_program_cannot_keep_its_input_outside_the_memory_that_is_measured(self):
        # 48 MiB of input under a 32 MiB limit: a program that streams passes, and one that
        # holds the input fails wherever it holds it. Each of these gives the right output.
        gen = {'repeat': 750_000, 'seed': 5, 'block': ['{t} RECV AB-{r%900+100} {i:08} padding to sixty-four bytes']}
        data = bench.expand_stdin(gen)
        self.assertGreater(len(data), 48 * 1024 * 1024)
        generated = {'stdin_gen': gen, 'stdout_sha256': hashlib.sha256(data).hexdigest(), 'stdout_bytes': len(data),
                     'memory_mib': 32, 'timeout_seconds': 60}
        modes = {'streams': 'echo', 'in-its-own-memory': 'inmemory', 'in-an-anonymous-file': 'memfd',
                 'in-pipe-buffers': 'pipes', 'in-a-descendant': 'child'}
        cases = [case(name, mode, **generated) for name, mode in modes.items()]
        for one in cases:
            del one['stdin'], one['stdout']
        verdict = self.score(cases, self.candidate())
        self.assertEqual(verdict['cases'], {name: 'pass' if name == 'streams' else 'memory' for name in modes})
        # Control: without the limit each of them is a right answer.
        for one in cases:
            del one['memory_mib']
        self.assertEqual(self.score(cases, self.candidate(PROGRAM + '// again\n'))['cases'], dict.fromkeys(modes, 'pass'))

    def test_nothing_a_case_leaves_reaches_the_next_case(self):
        # Three processes: the runner, the launcher and the program.
        cases = [case('alone', 'count', stdout='3\n'), case('finds-nothing', 'find', memory_mib=32),
                 case('leaves-a-process', 'spawn'),
                 case('leaves-a-segment-and-memory', 'leave'),
                 case('alone-again', 'count', stdout='3\n', memory_mib=32),
                 case('finds-nothing-again', 'find', memory_mib=32)]
        verdict = self.score(cases, self.candidate())
        self.assertEqual(verdict['cases'], dict.fromkeys((one['id'] for one in cases), 'pass'))
        # Control: the segment and the memory are there for the case that makes them.
        limited = self.score([case('over', 'leave', memory_mib=32)], self.candidate(PROGRAM + '// again\n'))
        self.assertEqual(limited['cases'], {'over': 'memory'})

    def test_a_kill_is_a_memory_failure_only_for_the_case_that_held_the_memory(self):
        # One case is ended by the kernel with no limit of its own to break. The others end themselves
        # under a limit they kept. In either order, none has given a wrong answer or broken a limit.
        kernel = case('ended-by-kernel', 'huge')
        own = [case('ended-by-itself', 'selfkill', memory_mib=64), case('ended-with-its-launcher', 'killall', memory_mib=64)]
        program = self.candidate()
        for order in ([kernel, *own], [*own, kernel]):
            with self.subTest(first=order[0]['id']):
                verdict = self.score(order, program)
                self.assertEqual(verdict['cases'], dict.fromkeys((one['id'] for one in order), 'killed'))
                self.assertEqual((verdict['result'], verdict['reason']), ('fail', 'case_killed'))
        # A base that fails in these ways alone has not been shown to fail the suite.
        self.seed_program(PROGRAM + '// base\n')
        candidate = self.candidate(ECHO)
        for order in ([kernel, *own], [*own, kernel]):
            with self.subTest(base_first=order[0]['id']):
                verdict = self.score(order, candidate)
                self.assertEqual((verdict['result'], verdict['reason'], verdict['passed']),
                                 ('infra', 'base_inconclusive', 3))
                self.assertEqual(self.score(order, candidate, reveal=False)['result'], 'infra')
        # Control: the same kill under a limit that the case did break is that case's memory failure.
        verdict = self.score([case('ended-by-kernel', 'huge', memory_mib=256), *own], candidate)
        self.assertEqual((verdict['result'], verdict['base_passed']), ('pass', 0))

    def test_a_launcher_lost_before_it_starts_the_program_is_not_the_programs_doing(self):
        program = self.candidate()
        # The candidate's own binary is run in the launcher's place, in a mode that does what a launcher
        # does up to the point named. The case has two seconds, and the stand-in for the launcher
        # takes none of them: one that never says it is starting the program is no answer, however
        # long it takes, and one that says so late is as good as one that says so at once.
        # One that was answered and never told the runner that it took the answer is no answer about a
        # program either, whether it is then gone or says that one ran. One that took it and is gone is the
        # case that was killed.
        for said, results, cases in (('', {'infra'}, None), ('"answered"', {'infra'}, None),
                                     ('"accepted"', {'fail'}, {'one': 'killed'}),
                                     ('"stall"', {'infra'}, None), ('"late"', {'pass'}, {'one': 'pass'}),
                                     ('"unaccepted"', {'infra'}, None)):
            with self.subTest(said=said):
                env = self.docker_shim(
                    'if sys.argv[1] == "exec":\n'
                    f'    sys.argv[-2:] = ["/oracle/program", "launcher", {said}]\n')
                verdict = self.score([case('one', timeout_seconds=2, stdout='')], program, env=env)
                self.assertEqual(({verdict['result']}, verdict.get('cases')), (results, cases))
                self.assertIn(verdict['reason'], {'infra': ('infra_error', 'docker_timeout'), 'fail': ('case_killed',),
                                                  'pass': ('pass',)}[verdict['result']])

    def test_a_program_cannot_act_on_the_runner(self):
        # Every attempt is refused, so the program's own answer stands: right in one case, wrong in the next.
        cases = [case('refused', 'attack'), case('still-wrong', args=['attack', 'wrong']),
                 case('stops-its-launcher', 'stop', timeout_seconds=2),
                 case('uses-up-the-processes', 'bomb'), case('after')]
        verdict = self.score(cases, self.candidate())
        self.assertIn(verdict['cases'].pop('uses-up-the-processes'), ('stdout', 'exit'))
        self.assertEqual(verdict['cases'], {'refused': 'pass', 'still-wrong': 'stdout',
                                            'stops-its-launcher': 'timeout', 'after': 'pass'})
        self.assertEqual((verdict['result'], verdict['reason']), ('fail', 'case_mismatch'))
        private = self.score(cases, self.candidate(PROGRAM + '// again\n'), reveal=False)
        self.assertEqual(private['result'], 'fail')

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
