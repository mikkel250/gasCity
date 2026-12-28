"""Checks on the admission script and on the committed task packages.

Run with `python3 -m unittest benchmark/test_admit.py`. No Docker, no network and no Go build: the sandbox, the
compiler and the oracle's containers are replaced by fakes. The five admission rules against real builds are proved by `admit.py`
itself, and the oracle that judges the cases by infra/tests/test_bench_oracle.py.
"""
import contextlib
from contextlib import redirect_stderr, redirect_stdout
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import admit  # noqa: E402

DEV = admit.BENCHMARK / 'dev'
TASKS = [f'D{number}' for number in range(1, 11)]
SCORED = [f'D{number}' for number in range(2, 10)]


def task_json(name, root=DEV):
    return json.loads((root / name / 'task.json').read_text())


class Packages(unittest.TestCase):
    def test_the_dev_set_is_d1_to_d10_and_d2_to_d9_are_scored(self):
        self.assertEqual(sorted(path.name for path in DEV.iterdir()), sorted(TASKS))
        self.assertEqual([name for name in TASKS if task_json(name)['scored']], SCORED)

    def test_hashes_patches_and_budgets(self):
        for name in TASKS:
            with self.subTest(task=name), tempfile.TemporaryDirectory() as temp:
                directory, task = DEV / name, task_json(name)
                admit.check_fields(task, directory)
                seed_patches = [path for path in [directory / 'seed.patch'] if path.exists()]
                tree = Path(temp) / 'seed'
                admit.make_tree(tree, seed_patches)
                self.assertEqual(admit.git_tree(tree), task['base_tree'])
                if task['class'] == admit.SPEC_CONFLICT:
                    self.assertEqual([path.name for path in sorted(directory.iterdir())], ['spec.md', 'task.json'])
                    continue
                suite = directory / 'suite.json'
                self.assertEqual(hashlib.sha256(suite.read_bytes()).hexdigest(), task['suite_sha256'])
                admit.load_suite(suite, admit.spec_requirements((directory / 'spec.md').read_bytes()))
                wrong = sorted((directory / 'wrong').glob('*.patch'))
                self.assertGreaterEqual(len(wrong), 3)
                reference = directory / 'reference.patch'
                self.assertLessEqual(len(admit.patch_paths(reference)), task['file_budget'])
                for number, patch in enumerate((reference, *wrong)):
                    admit.make_tree(Path(temp) / str(number), [*seed_patches, patch])
                    self.assertFalse([path for path in admit.patch_paths(patch) if path.endswith('_test.go')])


class PatchPaths(unittest.TestCase):
    def test_git_parser_finds_plain_and_quoted_paths_and_both_rename_names(self):
        with tempfile.TemporaryDirectory() as temp:
            patch = Path(temp) / 'mixed.patch'
            patch.write_text(
                'diff --git "a/quoted\\040name.go" "b/quoted\\040name.go"\n'
                '--- "a/quoted\\040name.go"\n+++ "b/quoted\\040name.go"\n@@ -1 +1 @@\n-a\n+b\n'
                '--- /dev/null\n+++ b/plain_test.go\n@@ -0,0 +1 @@\n+package plain\n'
                'diff --git a/old_test.go b/new.go\nsimilarity index 100%\n'
                'rename from old_test.go\nrename to new.go\n')
            self.assertEqual(admit.patch_paths(patch), {'quoted name.go', 'old_test.go', 'new.go', 'plain_test.go'})


class Command(unittest.TestCase):
    def test_duplicate_resolved_task_names_are_refused_before_admission(self):
        with tempfile.TemporaryDirectory() as temp:
            alias = Path(temp) / 'alias'
            alias.symlink_to(DEV / 'D2', target_is_directory=True)
            argv = ['admit.py', str(DEV / 'D2'), str(alias)]
            with mock.patch.object(sys, 'argv', argv), mock.patch.object(admit, 'admit') as check:
                with redirect_stderr(StringIO()) as stderr, self.assertRaises(SystemExit) as exc:
                    admit.main()
                self.assertEqual(exc.exception.code, 2)
                self.assertIn('duplicate task directory name: D2', stderr.getvalue())
                check.assert_not_called()

    def test_a_docker_run_first_removes_what_runs_that_have_ended_left(self):
        for sandbox, order in (('docker', ['sweep', 'D2', 'D3']), ('host', ['D2', 'D3'])):
            did = []

            def check(task_dir, *_args):
                did.append(task_dir.name)
                return {'admitted': True, 'problems': []}

            argv = ['admit.py', '--sandbox', sandbox, str(DEV / 'D2'), str(DEV / 'D3')]
            with self.subTest(sandbox=sandbox), mock.patch.object(sys, 'argv', argv), \
                    mock.patch.object(admit, 'admit', check), \
                    mock.patch.object(admit.bench, 'remove_leftovers', lambda: did.append('sweep')), \
                    redirect_stdout(StringIO()), redirect_stderr(StringIO()):
                self.assertEqual(admit.main(), 0)
            self.assertEqual(did, order)


class Suite(unittest.TestCase):
    CASE = {'id': 'one', 'requirements': ['R1'], 'args': ['check'], 'stdin': '', 'exit': 0, 'stdout': '', 'stderr': ''}

    def load(self, *cases, requirements=('R1',), size=None):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'suite.json'
            body = json.dumps({'schema': 1, 'cases': list(cases)})
            path.write_text(body.ljust(size or 0))
            return admit.load_suite(path, dict.fromkeys(requirements, ''))

    def test_a_suite_larger_than_the_oracle_scores_is_refused(self):
        self.assertEqual(len(self.load(self.CASE, size=admit.bench.SUITE_LIMIT)), 1)
        with self.assertRaisesRegex(admit.Problem, 'suite.json: larger than 16777216 bytes'):
            self.load(self.CASE, size=admit.bench.SUITE_LIMIT + 1)

    def test_requirements_and_cases_must_match_both_ways(self):
        self.assertEqual(len(self.load(self.CASE)), 1)
        with self.assertRaisesRegex(admit.Problem, 'no case tests R2'):
            self.load(self.CASE, requirements=('R1', 'R2'))
        with self.assertRaisesRegex(admit.Problem, 'R9, which the spec does not state'):
            self.load({**self.CASE, 'requirements': ['R1', 'R9']})

    def test_malformed_cases_are_refused(self):
        for change in ({'exit': 126}, {'stdin_gen': {}}, {'memory_mib': 0}, {'surprise': 1}, {'args': 'check'},
                       {'memory_mib': admit.bench.MEMORY_FLOOR_MIB - 1}, {'timeout_seconds': 0},
                       {'args': ['\x01' * 4096] * 43}):
            with self.subTest(change=str(change)[:40]), self.assertRaises(admit.Problem):
                self.load({**self.CASE, **change})
        self.assertTrue(self.load({**self.CASE, 'memory_mib': admit.bench.MEMORY_FLOOR_MIB, 'timeout_seconds': 1}))
        with self.assertRaisesRegex(admit.Problem, 'duplicate'):
            self.load(self.CASE, self.CASE)

    def test_text_and_hash_expectations_cannot_be_combined(self):
        for stream in ('stdout', 'stderr'):
            for field, value in (('sha256', '0' * 64), ('bytes', 0)):
                with self.subTest(stream=stream, field=field), self.assertRaisesRegex(admit.Problem, f'give {stream}, or'):
                    self.load({**self.CASE, f'{stream}_{field}': value})


class Sandbox(unittest.TestCase):
    def test_docker_run_is_networkless_and_removes_its_container_after_timeout(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(admit.subprocess, 'run') as run:
            run.side_effect = [subprocess.TimeoutExpired('docker', 1), mock.Mock(returncode=0)]
            with self.assertRaisesRegex(admit.Problem, 'sandbox timed out'):
                admit.run_sandbox(Path(temp), 'docker', time.monotonic() + 600)
            start, cleanup = (call.args[0] for call in run.call_args_list)
            self.assertEqual(start[start.index('--network') + 1], 'none')
            self.assertIn('--read-only', start)
            self.assertEqual(start[start.index('--cap-drop') + 1], 'ALL')
            self.assertEqual(start[start.index('--security-opt') + 1], 'no-new-privileges')
            self.assertEqual(cleanup, ['docker', 'rm', '-f', start[start.index('--name') + 1]])

    def docker(self, seconds, packing=0, running=0):
        """Run a job in a fake container with `seconds` left of the task's time. Returns the timeout it was given."""
        clock, given = Clock(), []
        self.packed = False

        def run(argv, *, timeout, **_more):
            if argv[1] == 'run':
                given.append(timeout)
                clock.now += running
            return mock.Mock(returncode=0, stdout=b'{"tree": "seed"}\n')

        def add(*_args, **_more):
            self.packed = True
            clock.now += packing

        with tempfile.TemporaryDirectory() as temp, mock.patch.object(admit.time, 'monotonic', clock), \
                mock.patch.object(admit.subprocess, 'run', run), mock.patch.object(admit.tarfile.TarFile, 'add', add):
            try:
                self.assertEqual(admit.run_sandbox(Path(temp), 'docker', clock.now + seconds), {'seed': {'tree': 'seed'}})
            finally:
                self.given = given

    def test_the_docker_sandbox_takes_its_time_from_what_is_left_once_the_job_is_packed(self):
        self.docker(100, packing=40, running=59)
        self.assertEqual(self.given, [60])
        for packing, running, problem, given in ((100, 0, 'timed out before the sandbox started', []),
                                                 (40, 60, 'timed out before the sandbox finished', [60])):
            with self.subTest(problem=problem):
                with self.assertRaisesRegex(admit.Problem, f'^{problem}$'):
                    self.docker(100, packing, running)
                self.assertEqual((self.given, self.packed), (given, True))

    def test_the_docker_sandbox_packs_nothing_after_the_tasks_time(self):
        with self.assertRaisesRegex(admit.Problem, '^timed out before the sandbox started$'):
            self.docker(0)
        self.assertEqual((self.given, self.packed), ([], False))

    def test_a_container_docker_makes_after_its_removal_is_found_by_a_later_sweep(self):
        # Docker takes the request, the client is cut off, and the removal finds nothing. Then the container appears.
        docker, removed = [], []

        def run(argv, **_more):
            if argv[1] == 'run':
                docker.append({'id': 'a' * 64, 'name': argv[argv.index('--name') + 1], 'created': '',
                               'pid': dict(label.split('=') for flag, label in zip(argv, argv[1:]) if flag == '--label')
                               .get('org.gascity.oracle.pid')})
                raise subprocess.TimeoutExpired('docker', 1)
            if argv[1] == 'ps':  # Docker's filter is on the label
                return mock.Mock(stdout=b''.join(json.dumps(one).encode() + b'\n' for one in docker if one['pid']))
            removed.append(argv[-1])
            return mock.Mock(returncode=0, stderr=b'')

        with tempfile.TemporaryDirectory() as temp, mock.patch.object(admit.subprocess, 'run', run), \
                redirect_stderr(StringIO()):
            with self.assertRaisesRegex(admit.Problem, '^sandbox timed out$'):
                admit.run_sandbox(Path(temp), 'docker', time.monotonic() + 600)
            self.assertEqual(removed, [docker[0]['name']])
            admit.bench.remove_leftovers()  # its owner, this process, is there
            self.assertEqual(len(removed), 1)
            with mock.patch.object(admit.bench.os, 'kill', side_effect=ProcessLookupError) as asked:
                admit.bench.remove_leftovers()
        asked.assert_called_once_with(os.getpid(), 0)
        self.assertEqual(removed[1:], ['a' * 64])

    def test_cleanup_failure_preserves_the_primary_docker_failure(self):
        for start, primary in ((subprocess.TimeoutExpired('docker', 1), 'sandbox timed out'),
                               (mock.Mock(returncode=125), 'sandbox failed with status 125'),
                               (mock.Mock(returncode=0), None)):
            for cleanup, diagnostic in ((mock.Mock(returncode=1, stderr=b'daemon offline\n'), 'daemon offline'),
                                        (subprocess.TimeoutExpired('docker rm', 15), 'timed out')):
                with self.subTest(primary=primary, diagnostic=diagnostic), tempfile.TemporaryDirectory() as temp:
                    with mock.patch.object(admit.subprocess, 'run', side_effect=[start, cleanup]) as run:
                        with self.assertRaises(admit.Problem) as exc:
                            admit.run_sandbox(Path(temp), 'docker', time.monotonic() + 600)
                    name = run.call_args.args[0][-1]
                    self.assertRegex(str(exc.exception), f'could not remove sandbox container {name}: {diagnostic}')
                    if primary:
                        self.assertTrue(str(exc.exception).startswith(f'{primary}; '))

    def test_host_timeout_and_interrupt_give_runner_time_to_stop_its_children(self):
        for failure, expected in ((subprocess.TimeoutExpired('caserun', 1), admit.Problem),
                                  (KeyboardInterrupt(), KeyboardInterrupt)):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as temp:
                with mock.patch.object(admit, 'compile_caserun'), \
                        mock.patch.object(admit.subprocess, 'Popen') as popen:
                    process = popen.return_value.__enter__.return_value
                    process.communicate.side_effect = failure
                    with self.assertRaises(expected):
                        admit.run_sandbox(Path(temp), 'host', time.monotonic() + 600)
                    process.terminate.assert_called_once_with()
                    process.wait.assert_called_once_with(timeout=5)
                    process.kill.assert_not_called()

    def host(self, seconds, compiling=0, running=0, status=0):
        """Run a job on the host with `seconds` left of the task's time. Compiling caserun, which ends with
        `status`, and running it take as long as they are said to, or are cut off. Leaves the time each was
        allowed in self.allowed."""
        clock, self.allowed = Clock(), []

        def step(what, takes, allowed):
            self.allowed.append((what, allowed))
            clock.now += min(takes, allowed)
            if takes > allowed:
                raise subprocess.TimeoutExpired(what, allowed)

        def communicate(timeout):
            step('caserun', running, timeout)
            clock.now += self.slow_exit
            return b'{"tree": "seed"}\n', None

        def wait(timeout):
            step('go', compiling, timeout)
            return status

        compiler, caserun = mock.Mock(), mock.MagicMock()
        compiler.wait.side_effect = wait
        process = caserun.__enter__.return_value
        process.communicate.side_effect, process.returncode = communicate, 0
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(admit.time, 'monotonic', clock), \
                mock.patch.object(admit, 'compiler_cleanup_problem', lambda _process: self.compiler_left), \
                mock.patch.object(admit.subprocess, 'Popen', side_effect=[compiler, caserun]):
            return admit.run_sandbox(Path(temp), 'host', clock.now + seconds)

    slow_exit = 0
    compiler_left = None

    def test_a_compiler_error_after_the_tasks_time_is_the_timeout(self):
        with self.assertRaisesRegex(admit.Problem, '^timed out before the sandbox compiled caserun$'):
            self.host(100, compiling=100, status=1)
        with self.assertRaisesRegex(subprocess.CalledProcessError, 'returned non-zero exit status 1'):
            self.host(100, compiling=99, status=1)

    def test_a_compiler_that_may_remain_is_reported_with_the_timeout(self):
        self.compiler_left = 'could not end it'
        with self.assertRaisesRegex(admit.Problem, '^timed out before the sandbox compiled caserun; could not end it$'):
            self.host(100, compiling=101)

    def test_a_compile_that_is_cut_off_leaves_no_process_and_no_scratch_files(self):
        # A compiler as Go's is: a driver that waits for a child, which writes where Go puts its scratch files.
        child = 'echo $$ >> "$PIDS"; while :; do echo work >> "$SCRATCH/object"; sleep 0.02; done'
        driver = ('#!/bin/sh\necho $$ >> "$PIDS"\nexport SCRATCH="${GOTMPDIR:-$TMPDIR}/go-build1"\nmkdir "$SCRATCH"\n'
                  f"/bin/sh -c '{child}' &\nwait\n")
        real_wait = subprocess.Popen.wait
        for failure, expected in ((None, admit.Problem), (KeyboardInterrupt(), KeyboardInterrupt)):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as temp:
                system, pids, tools = (Path(temp) / name for name in ('system', 'pids', 'tools'))
                system.mkdir()
                tools.mkdir()
                pids.touch()
                (tools / 'go').write_text(driver)
                (tools / 'go').chmod(0o700)

                def wait(process, timeout=None):
                    """Cut the compile off once its child is writing."""
                    if timeout is None or timeout < admit.HOST_BUILD_SECONDS - 60:
                        return real_wait(process, timeout)
                    ends = time.monotonic() + 60
                    while not list(Path(temp).glob('**/object')):
                        self.assertLess(time.monotonic(), ends)
                        time.sleep(0.01)
                    if failure:
                        raise failure
                    return real_wait(process, 0.01)

                def stop_all():
                    for pid in pids.read_text().split():
                        with contextlib.suppress(ProcessLookupError):
                            os.kill(int(pid), signal.SIGKILL)

                try:
                    with mock.patch.dict(os.environ, PATH=f'{tools}{os.pathsep}{os.environ["PATH"]}', PIDS=str(pids),
                                         TMPDIR=str(system)), \
                            mock.patch.object(admit.subprocess.Popen, 'wait', wait), self.assertRaises(expected):
                        os.environ.pop('GOTMPDIR', None)
                        with tempfile.TemporaryDirectory(dir=temp) as job:  # the task's own, as admit() makes it
                            admit.run_sandbox(Path(job), 'host', time.monotonic() + 600)
                    started = [int(pid) for pid in pids.read_text().split()]
                    self.assertEqual(len(started), 2)
                    for pid in started:
                        with self.assertRaises(ProcessLookupError):
                            os.kill(pid, 0)
                    self.assertEqual(sorted(path.name for path in Path(temp).rglob('*')), ['go', 'pids', 'system', 'tools'])
                finally:
                    stop_all()

    def test_an_interrupt_ends_the_compilers_children_when_the_compiler_ended_first(self):
        # A real interrupt: Popen.wait then gives the compiler a moment to end, and reaps it if it does.
        with tempfile.TemporaryDirectory() as temp:
            go, child, stop = (Path(temp) / name for name in ('go', 'child', 'stop'))
            go.write_text('#!/bin/sh\nsleep 300 &\necho $! > "$DIR/new" && mv "$DIR/new" "$DIR/child"\n'
                          'while [ ! -e "$DIR/stop" ]; do sleep 0.01; done\n')
            go.chmod(0o700)

            def interrupt():
                ends = time.monotonic() + 60
                while not child.exists() and time.monotonic() < ends:
                    time.sleep(0.01)
                os.kill(os.getpid(), signal.SIGINT)
                time.sleep(0.05)
                stop.touch()

            # A test run started in the background ignores the signal unless told otherwise.
            before = signal.signal(signal.SIGINT, signal.default_int_handler)
            interrupter = threading.Thread(target=interrupt)
            try:
                interrupter.start()
                with self.assertRaises(KeyboardInterrupt):
                    admit.compile_caserun(Path(temp) / 'caserun', Path(temp) / 'caserun.go',
                                          {'PATH': f'{temp}{os.pathsep}{os.environ["PATH"]}', 'DIR': temp},
                                          time.monotonic() + 600)
                with self.assertRaises(ProcessLookupError):
                    os.kill(int(child.read_text()), 0)
            finally:
                interrupter.join()
                signal.signal(signal.SIGINT, before)
                if child.exists():
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(int(child.read_text()), signal.SIGKILL)

    def test_caserun_builds_the_trees_with_the_tasks_own_scratch_directory(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(admit, 'compile_caserun') as compiling, \
                mock.patch.object(admit.subprocess, 'Popen') as popen:
            process = popen.return_value.__enter__.return_value
            process.communicate.return_value, process.returncode = (b'', None), 0
            admit.run_sandbox(Path(temp), 'host', time.monotonic() + 600)
            scratch = popen.call_args.kwargs['env']['GOTMPDIR']
            self.assertEqual(compiling.call_args.args[2]['GOTMPDIR'], scratch)
            self.assertEqual((Path(scratch).parent, Path(scratch).is_dir()), (Path(temp), True))

    def test_the_host_sandbox_takes_its_time_from_what_is_left_of_the_tasks(self):
        self.assertEqual(self.host(100, compiling=40, running=59), {'seed': {'tree': 'seed'}})
        self.assertEqual(self.allowed, [('go', 100), ('caserun', 60)])
        # With more than that left, compiling still gets five minutes at most.
        self.host(1000)
        self.assertEqual(self.allowed, [('go', 300), ('caserun', 1000)])
        with self.assertRaisesRegex(admit.Problem, '^sandbox could not compile caserun in 300 seconds$'):
            self.host(1000, compiling=301)

    def test_the_host_sandbox_starts_nothing_and_takes_no_result_after_the_tasks_time(self):
        for seconds, compiling, running, problem, ran in (
                (0, 0, 0, 'timed out before the sandbox started', []),
                (100, 101, 0, 'timed out before the sandbox compiled caserun', ['go']),
                (100, 100, 0, 'timed out before the sandbox ran caserun', ['go']),
                (100, 40, 61, 'sandbox timed out', ['go', 'caserun'])):
            with self.subTest(problem=problem):
                with self.assertRaisesRegex(admit.Problem, f'^{problem}$'):
                    self.host(seconds, compiling, running)
                self.assertEqual([what for what, _ in self.allowed], ran)
        # A whole result, and the task's time ran out as it came.
        self.slow_exit = 1
        with self.assertRaisesRegex(admit.Problem, '^timed out before the sandbox finished$'):
            self.host(100, compiling=40, running=59)
        self.assertEqual(self.host(101, compiling=40, running=59), {'seed': {'tree': 'seed'}})


class Oracle(unittest.TestCase):
    """run_oracle with real Git and a fake oracle: which commits it asks for, and what it does with the answers."""

    def run_oracle(self, built=('seed', 'reference', 'wrong-a'), refuse=None, no_program=None):
        names, asked = ['seed', 'reference', 'wrong-a'], []
        cases = admit.bench.parse_suite(json.dumps({'schema': 1, 'cases': [
            {'id': 'one', 'requirements': ['R1'], 'args': [], 'stdin': 'in', 'exit': 0, 'stdout': '', 'stderr': ''}]}).encode())

        def build_tree(bundle, base, candidate, target, _hashes, _name, base_reasons, deadline):
            self.assertEqual(deadline, self.deadline)
            # Read the bundle as the oracle would: what each commit holds, and which commit is its parent.
            with tempfile.TemporaryDirectory() as clone:
                def git(*args):
                    return subprocess.run(['git', f'--git-dir={clone}', *args], stdin=bundle, check=True,
                                          capture_output=True, text=True, env=admit.GIT_ENV).stdout.split()

                git('init', '--quiet', '--bare', '--object-format=sha1')
                bundle.seek(0)
                heads = dict(zip(*[iter(git('bundle', 'unbundle', '/dev/stdin'))] * 2))
                label = {sha: f'{ref.removeprefix("refs/heads/")} {git("show", f"{sha}:main.go")[-1]}'
                         for sha, ref in heads.items()}
                parents = sorted(' '.join(label[sha] for sha in git('rev-list', '--parents', '-1', sha))
                                 for sha in heads)
            asked.append((parents, label[target], label[base], label[candidate], base_reasons))
            if refuse == len(asked):
                raise admit.bench.Refused('unsupported_tree')
            return None if no_program == len(asked) else f'program {len(asked)}'.encode()

        def run_cases(program, runner, request, frames, sent, deadline, _retried):
            request.seek(0)
            sent_bytes = request.read()
            self.assertEqual((runner, sent, sent_bytes.count(b'\nin'), frames, deadline),
                             (b'runner', cases, 1, [(0, len(sent_bytes))], self.deadline))
            return ['stdout'], [{'peak_kib': int(program.split()[1])}]

        with tempfile.TemporaryDirectory() as temp:
            for name in names:
                (Path(temp) / name).mkdir()
                (Path(temp) / name / 'main.go').write_text(f'package main // {name}\n')
            trees = {name: {'tree': name, 'built': name in built, 'cases': []} for name in names}
            self.deadline = time.monotonic() + 600

            def build_runner(deadline):
                self.assertEqual(deadline, self.deadline)
                return b'runner'

            with mock.patch.multiple(admit.bench, build_tree=build_tree, run_cases=run_cases, build_runner=build_runner):
                admit.run_oracle(Path(temp), names, trees, cases, self.deadline)
        return trees, asked

    def test_every_built_tree_is_judged_as_a_commit_of_its_own(self):
        trees, asked = self.run_oracle()
        seed, reference, wrong = 'seed seed', 'reference reference', 'wrong-a wrong-a'
        # Each commit holds its own directory, and the seed is the parent of the other two.
        parents = [f'{reference} {seed}', seed, f'{wrong} {seed}']
        # The seed is built as the base of the reference. The others are built as candidates on the seed.
        self.assertEqual(asked, [(parents, seed, seed, reference, True), (parents, reference, seed, reference, False),
                                 (parents, wrong, seed, wrong, False)])
        self.assertEqual({name: (tree['outcomes'], tree['cases']) for name, tree in trees.items()},
                         {name: (['stdout'], [{'peak_kib': number}])
                          for number, name in enumerate(('seed', 'reference', 'wrong-a'), 1)})
        self.assertEqual(admit.failed_cases(trees['seed'], [{'id': 'one'}]), {'one': 'stdout'})

    def test_a_tree_that_did_not_build_is_not_sent_and_a_refusal_is_not_a_verdict(self):
        trees, asked = self.run_oracle(built=('seed', 'reference'))
        self.assertEqual((len(asked), trees['wrong-a']), (2, {'tree': 'wrong-a', 'built': False, 'cases': []}))
        with self.assertRaisesRegex(admit.Problem, r'reference: the oracle gave no result \(unsupported_tree\)'):
            self.run_oracle(refuse=2)
        with self.assertRaisesRegex(admit.Problem, r'seed: the oracle gave no result \(build_failed\)'):
            self.run_oracle(no_program=1)


class Rules(unittest.TestCase):
    """Runs admit() on a real package with a fake sandbox, breaking one rule at a time."""

    def admit(self, name, root=DEV, **broken):
        """broken maps a tree name (or 'wrong' for every wrong solution) to fields that override its result."""
        suite = root / name / 'suite.json'
        cases = json.loads(suite.read_text())['cases'] if suite.exists() else []

        def result(case, passes, override):
            streams = {stream: dict(zip(('sha256', 'bytes'), admit.expected_stream(case, stream)))
                       for stream in ('stdout', 'stderr')}
            for stream in streams:
                streams[stream].update(override.get(stream, {}))
            return {'id': override.get('case_id', case['id']),
                    'timed_out': override.get('timed_out', False), 'failed': override.get('failed'),
                    'exit': case['exit'] if passes else case['exit'] + 1,
                    'peak_kib': override.get('peak_kib', 1), **streams}

        def sandbox(job_dir, _deadline):
            trees = []
            for tree in json.loads((job_dir / 'job.json').read_text())['trees']:
                label = tree['name']
                defaults = broken.get('wrong', {}) if label.startswith('wrong-') else {}
                override = {**defaults, **broken.get(label, {})}
                if override.get('omit'):
                    continue
                outcomes = []
                for case in cases:
                    fields = {**override, **override.get('cases', {}).get(case['id'], {})}
                    if not fields.get('omit'):
                        outcomes.append(result(case, fields.get('passes', label == 'reference'), fields))
                trees.append({'tree': label, 'built': override.get('built', True), 'tests': override.get('tests', True),
                              'cases': outcomes, 'failed': override.get('failed_command')})
            return b''.join(json.dumps(tree).encode() + b'\n' for tree in trees)

        with mock.patch.object(admit, 'run_host', sandbox):
            return admit.admit(root / name, 'host', 600)

    def test_a_sound_package_is_admitted(self):
        report = self.admit('D2')
        self.assertTrue(report['admitted'], report)
        self.assertEqual(len(report['rules']), 5)

    def test_generated_input_is_not_made_after_the_tasks_time(self):
        # D7's input is generated. The clock passes the deadline while that is being done.
        clock, real_expand = Clock(), admit.bench.expand_stdin

        def expand(gen, deadline):
            clock.now += 600
            return real_expand(gen, deadline)

        with mock.patch.object(admit.time, 'monotonic', clock), mock.patch.object(admit.bench, 'expand_stdin', expand), \
                self.assertRaisesRegex(admit.Problem, 'timed out before the case input was made'):
            self.admit('D7')
        # Control: in time, the same package is admitted.
        clock = Clock()
        with mock.patch.object(admit.time, 'monotonic', clock):
            self.assertTrue(self.admit('D7', seed={'passes': True, 'peak_kib': 200 * 1024})['admitted'])

    def test_the_host_sandbox_gets_the_deadline_of_the_whole_task(self):
        clock, given, real_make_tree = Clock(), [], admit.make_tree

        def make_tree(*args):
            clock.now += 10
            real_make_tree(*args)

        def run_host(_job_dir, deadline):
            given.append(deadline)
            raise admit.Problem('stopped here')

        with mock.patch.multiple(admit, make_tree=make_tree, run_host=run_host), \
                mock.patch.object(admit.time, 'monotonic', clock), self.assertRaisesRegex(admit.Problem, 'stopped here'):
            started = clock.now
            admit.admit(DEV / 'D1', 'host', 600)
        self.assertEqual(given, [started + 600])

    def test_a_report_that_came_after_the_tasks_time_does_not_count(self):
        clock = Clock()

        def slow(step, seconds, counts=lambda _args: True):
            def taking(*args, **options):
                done = step(*args, **options)
                if counts(args):
                    clock.now += seconds
                return done
            return taking

        def read_tree(data):
            return isinstance(data[0], bytes) and data[0].startswith(b'{"tree"')

        # The time runs out as the sandbox's answer is read, in the final rules, and as a conflict task is checked.
        for name, module, step, *counts in (('D2', json, 'loads', read_tree), ('D2', admit, 'failed_cases'),
                                            ('D10', admit, 'git_tree')):
            for seconds in (1, 600):
                with self.subTest(step=step, seconds=seconds), mock.patch.object(admit.time, 'monotonic', clock), \
                        mock.patch.object(module, step, slow(getattr(module, step), seconds, *counts)):
                    if seconds == 1:
                        self.assertTrue(self.admit(name)['admitted'])
                    else:
                        with self.assertRaisesRegex(admit.Problem, '^timed out before the rules were checked$'):
                            self.admit(name)

    def test_each_broken_rule_is_refused(self):
        for rule, broken in (
                ('1_seed_builds_and_passes_its_tests', {'seed': {'tests': False}}),
                ('2_oracle_rejects_seed', {'seed': {'passes': True}}),
                ('3_oracle_accepts_reference', {'reference': {'passes': False}}),
                ('4_oracle_rejects_wrong_solutions', {'wrong': {'passes': True}}),
                ('4_oracle_rejects_wrong_solutions', {'wrong': {'tests': False}}),
                ('4_oracle_rejects_wrong_solutions', {'wrong': {'built': False}})):
            with self.subTest(rule=rule, broken=broken):
                report = self.admit('D2', **broken)
                self.assertFalse(report['admitted'])
                self.assertIs(report['rules'][rule], False)

    def test_every_wrong_tree_needs_its_own_output_failure(self):
        wrong = {'wrong-zero-available': 'nonzero-omits-empty-positions', 'wrong-accepts-repeat': 'nonzero-twice',
                 'wrong-drops-earlier-filters': 'nonzero-between-filters',
                 'wrong-consumes-boolean-value': 'nonzero-rejects-value'}
        # Only the named case rejects each respective tree; removing any one rejection must fail rule 4.
        overrides = {tree: {'cases': {case: {'passes': False}}} for tree, case in wrong.items()}
        accepted = self.admit('D1', wrong={'passes': True}, **overrides)
        self.assertTrue(accepted['admitted'], accepted)
        for tree, case in wrong.items():
            with self.subTest(tree=tree, case=case):
                self.assertEqual(accepted['wrong'][tree]['failed_cases'], {case: 'exit'})
                report = self.admit('D1', wrong={'passes': True}, **{**overrides, tree: {}})
                self.assertEqual(report['wrong'][tree]['failed_cases'], {})
                self.assertIs(report['rules']['4_oracle_rejects_wrong_solutions'], False)
                self.assertFalse(report['admitted'])

    def test_go_infrastructure_failure_is_not_a_solution_verdict(self):
        with self.assertRaisesRegex(admit.Problem, 'reference: build: context deadline exceeded'):
            self.admit('D1', reference={'failed_command': 'build: context deadline exceeded'})

    def test_missing_tree_and_case_reports_are_refused(self):
        for override, message in (({'omit': True}, 'did not report every tree'),
                                  ({'cases': {'nonzero-empty-log': {'omit': True}}}, 'did not report every case')):
            with self.subTest(override=override), self.assertRaisesRegex(admit.Problem, message):
                self.admit('D1', reference=override)

    def test_case_ids_must_match_the_sent_cases(self):
        with self.assertRaisesRegex(admit.Problem, 'did not report the expected case'):
            self.admit('D2', reference={'case_id': 'not-the-sent-id'})

    def test_both_stream_hashes_and_lengths_are_checked(self):
        for stream in ('stdout', 'stderr'):
            for change in ({'sha256': '0' * 64}, {'bytes': -1}):
                with self.subTest(stream=stream, change=change):
                    report = self.admit('D2', reference={stream: change})
                    self.assertEqual(set(report['reference_failed_cases'].values()), {stream})
                    self.assertFalse(report['rules']['3_oracle_accepts_reference'])

    def test_timeouts_and_kills_do_not_prove_rejection(self):
        for change in ({'timed_out': True}, {'failed': 'killed'}):
            with self.subTest(change=change):
                report = self.admit('D2', seed=change, reference=change, wrong=change)
                for rule, passed in report['rules'].items():
                    if rule.startswith(('2_', '3_', '4_')):
                        self.assertFalse(passed, rule)
        for failure in ('input', 'start'):
            with self.subTest(failure=failure), self.assertRaisesRegex(admit.Problem, f'could not run \\({failure}\\)'):
                self.admit('D2', wrong={'failed': failure})

    def test_package_refusals(self):
        for field, value, message in (('base_tree', 'wrong', 'base_tree is'),
                                      ('suite_sha256', 'wrong', 'suite_sha256 is'),
                                      ('file_budget', 0, 'over the budget')):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                copy = root / 'D2'
                shutil.copytree(DEV / 'D2', copy)
                (copy / 'task.json').write_text(json.dumps({**task_json('D2'), field: value}))
                report = self.admit('D2', root)
                self.assertFalse(report['admitted'])
                self.assertIn(message, '\n'.join(report['problems']))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            copy = root / 'D2'
            shutil.copytree(DEV / 'D2', copy)
            reference = copy / 'reference.patch'
            with reference.open('a') as patch:
                patch.write('--- /dev/null\n+++ b/plain_test.go\n@@ -0,0 +1 @@\n+package main\n')
            report = self.admit('D2', root)
            self.assertFalse(report['admitted'])
            self.assertIn('changes test files: plain_test.go', '\n'.join(report['problems']))
            wrong = sorted((copy / 'wrong').glob('*.patch'))
            for patch in wrong[2:]:
                patch.unlink()
            self.assertFalse(self.admit('D2', root)['rules']['4_oracle_rejects_wrong_solutions'])

    def test_seed_and_wrong_patches_must_not_change_test_files(self):
        for patch_name in ('seed.patch', 'wrong/accepts-repeat.patch'):
            with self.subTest(patch=patch_name), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                copy = root / 'D1'
                shutil.copytree(DEV / 'D1', copy)
                with (copy / patch_name).open('a') as patch:
                    patch.write('--- /dev/null\n+++ b/plain_test.go\n@@ -0,0 +1 @@\n+package main\n')
                report = self.admit('D1', root)
                self.assertFalse(report['admitted'])
                self.assertIn(f'{Path(patch_name).name} changes test files: plain_test.go', report['problems'])

    def test_the_reference_must_keep_the_seed_tests_green(self):
        report = self.admit('D2', reference={'tests': False})
        self.assertFalse(report['admitted'])
        self.assertIn("the reference fails the seed's own tests", report['problems'])

    def test_memory_limits_are_enforced(self):
        report = self.admit('D7', reference={'peak_kib': 65 * 1024})
        self.assertIn('memory', report['reference_failed_cases'].values())
        self.assertIs(report['rules']['3_oracle_accepts_reference'], False)

    def test_an_output_preserving_seed_must_fail_on_memory_alone(self):
        over = self.admit('D7', seed={'passes': True, 'peak_kib': 200 * 1024})
        self.assertTrue(over['admitted'], over)
        wrong_output = self.admit('D7', seed={'passes': False})
        self.assertIn('preserves_output: the seed must fail on memory alone', wrong_output['problems'])

    def test_a_suite_one_byte_over_the_scored_size_is_refused_with_its_digest_approved(self):
        for extra, problem in ((0, None), (1, 'suite.json: larger than 16777216 bytes')):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as temp:
                copy = Path(temp) / 'D2'
                shutil.copytree(DEV / 'D2', copy)
                padded = (copy / 'suite.json').read_bytes().ljust(admit.bench.SUITE_LIMIT + extra)
                (copy / 'suite.json').write_bytes(padded)
                (copy / 'task.json').write_text(json.dumps(
                    {**task_json('D2'), 'suite_sha256': hashlib.sha256(padded).hexdigest()}))
                if problem:
                    with self.assertRaisesRegex(admit.Problem, problem):
                        self.admit('D2', Path(temp))
                else:
                    self.assertTrue(self.admit('D2', Path(temp))['admitted'])

    def test_a_spec_conflict_task_has_no_answer_files(self):
        with tempfile.TemporaryDirectory() as temp:
            copy = Path(temp) / 'D10'
            shutil.copytree(DEV / 'D10', copy)
            self.assertTrue(admit.admit(copy, 'host', 600)['admitted'])
            task = task_json('D10')
            (copy / 'task.json').write_text(json.dumps({**task, 'id': 'D11'}))
            with self.assertRaisesRegex(admit.Problem, 'id must be the directory name'):
                admit.admit(copy, 'host', 600)
            (copy / 'task.json').write_text(json.dumps({**task, 'conflict': ['R2', 'R99']}))
            report = admit.admit(copy, 'host', 600)
            self.assertFalse(report['admitted'])
            self.assertIn('task.json: conflict must name two requirements in the spec', report['problems'])
            (copy / 'task.json').write_text(json.dumps(task))
            (copy / 'suite.json').write_text('{}')
            self.assertFalse(admit.admit(copy, 'host', 600)['admitted'])


class Clock:
    """Stands in for time.monotonic(). Each fake stage says how long it took."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class DockerAdmission(unittest.TestCase):
    """admit() in its default mode, with Docker replaced: the build-and-test container by `stdout`
    as caserun prints it, the oracle's two builds by the tree's name, and each case container by a
    result as benchrun gives it. Everything between them is the real code."""

    def admit(self, name='D2', timeout=1200, seconds=None, failing=None, **changed):
        """`changed` maps a tree to result fields that replace the right answer in every case
        (`wrong` for every wrong solution). `seconds` maps a stage to how long it takes. `failing`
        maps a tree to what its first case containers raise, one each, or `runner` or `build TREE`
        to what that build raises."""
        suite = admit.bench.parse_suite((DEV / name / 'suite.json').read_bytes())
        last = sorted(f'wrong-{path.stem}' for path in (DEV / name / 'wrong').glob('*.patch'))[-1]
        seconds, clock, failing = dict(seconds or {}), Clock(), dict(failing or {})
        self.sandbox_timeouts, self.built, self.ran, self.deadlines = [], [], {}, set()
        real_make_tree, real_write_request = admit.make_tree, admit.bench.write_request

        def make_tree(target, patches, deadline):
            clock.now += seconds.pop('prepare', 0)  # once, before the first tree is made
            self.deadlines.add(deadline)
            real_make_tree(target, patches, deadline)
            clock.now += seconds.pop('prepared', 0)  # once, after it

        def write_request(cases, out, deadline):
            self.deadlines.add(deadline)
            clock.now += seconds.get('bundle', 0)
            frames = real_write_request(cases, out, deadline)
            clock.now += seconds.get('frames', 0)
            return frames

        def run_docker(job_dir, deadline):
            left = admit.seconds_left(deadline, 'the sandbox started')
            job = json.loads((job_dir / 'job.json').read_text())
            # The cases stay with the oracle: the build-and-test container gets none.
            self.assertEqual((job['cases'], list((job_dir / 'cases').iterdir())), ([], []))
            self.sandbox_timeouts.append(left)
            clock.now += seconds.get('sandbox', 0)
            return ''.join(json.dumps({'tree': tree['name'], 'built': True, 'tests': True, 'cases': []}) + '\n'
                           for tree in job['trees']).encode()

        def build_runner(deadline):
            self.deadlines.add(deadline)
            clock.now += seconds.get('runner', 0)
            if 'runner' in failing:
                raise failing['runner']
            return b'runner'

        def build_tree(bundle, base, candidate, target, _hashes, _name, base_reasons, deadline):
            self.deadlines.add(deadline)
            # Find the tree's name as the oracle would find its program: in the bundle.
            with tempfile.TemporaryDirectory() as clone:
                def git(*args):
                    return subprocess.run(['git', f'--git-dir={clone}', *args], stdin=bundle, check=True,
                                          capture_output=True, text=True, env=admit.GIT_ENV).stdout.split()

                git('init', '--quiet', '--bare', '--object-format=sha1')
                bundle.seek(0)
                heads = dict(zip(*[iter(git('bundle', 'unbundle', '/dev/stdin'))] * 2))
            tree = heads[target].removeprefix('refs/heads/')
            self.assertEqual((heads[base], base_reasons), ('refs/heads/seed', tree == 'seed'))
            self.built.append(tree)
            clock.now += seconds.get(f'build {tree}', 0)
            if f'build {tree}' in failing:
                raise failing[f'build {tree}']
            return tree.encode()

        def case_container(frame, mount, case_timeout, deadline):
            tree = (mount / 'program').read_text()
            self.assertEqual((mount / 'benchrun').read_bytes(), b'runner')
            if failing.get(tree):
                clock.now += seconds.get(f'case {tree}', 0)
                raise failing[tree].pop(0)
            case = suite[self.ran.setdefault(tree, 0)]
            self.ran[tree] += 1
            self.deadlines.add(deadline)
            header = json.loads(frame.readline())
            self.assertEqual((header['args'], header['timeout_seconds'], case_timeout),
                             (case['args'], case['timeout'], case['timeout']))
            clock.now += seconds.get(f'case {tree}', 0)
            if (tree, self.ran[tree]) == (last, len(suite)):
                clock.now += seconds.get('last case', 0)
            right = tree == 'reference'
            result = {'exit': case['exit'] if right else case['exit'] + 1, 'timed_out': False, 'peak_kib': 20 * 1024,
                      **{stream: dict(zip(('sha256', 'bytes'), case[stream])) for stream in ('stdout', 'stderr')}}
            fields = {**(changed.get('wrong', {}) if tree.startswith('wrong-') else {}), **changed.get(tree, {})}
            if fields.pop('right', False):
                result['exit'] = case['exit']
            return {**result, **fields}

        with mock.patch.multiple(admit, run_docker=run_docker, make_tree=make_tree), \
                mock.patch.object(admit.time, 'monotonic', clock), \
                mock.patch.multiple(admit.bench, build_runner=build_runner, build_tree=build_tree,
                                    case_container=case_container, write_request=write_request):
            self.started = clock.now
            return admit.admit(DEV / name, 'docker', timeout)

    def test_the_oracle_judges_every_built_tree_and_its_verdicts_decide_the_rules(self):
        report = self.admit()
        self.assertTrue(report['admitted'], report)
        cases = len(admit.bench.parse_suite((DEV / 'D2' / 'suite.json').read_bytes()))
        wrong = sorted(f'wrong-{path.stem}' for path in (DEV / 'D2' / 'wrong').glob('*.patch'))
        self.assertEqual(self.built, ['seed', 'reference', *wrong])
        self.assertEqual(self.ran, dict.fromkeys(self.built, cases))
        self.assertEqual(report['peak_kib'], dict.fromkeys(self.built, 20 * 1024))
        self.assertEqual(set(report['seed_failed_cases'].values()), {'exit'})
        # One verdict of the oracle's changes one rule, and no other.
        sound = report['rules']
        for changed, rule in (({'seed': {'right': True}}, '2_oracle_rejects_seed'),
                              ({'reference': {'exit': 99}}, '3_oracle_accepts_reference'),
                              ({'reference': {'stdout': {'sha256': '0' * 64, 'bytes': 1}}}, '3_oracle_accepts_reference'),
                              ({wrong[0]: {'right': True}}, '4_oracle_rejects_wrong_solutions')):
            with self.subTest(changed=changed):
                report = self.admit(**changed)
                self.assertFalse(report['admitted'])
                self.assertEqual(report['rules'], {**sound, rule: False})

    def test_a_kill_or_a_timeout_rejects_no_tree_and_a_memory_failure_needs_the_cases_own_peak(self):
        # D7's large cases have a 64 MiB limit and its seed must fail on memory alone.
        under, over = {'peak_kib': 64 * 1024}, {'peak_kib': 64 * 1024 + 1}
        killed, lost, late = ({'failed': 'killed', 'exit': -1}, {'failed': 'lost', 'exit': -1},
                              {'timed_out': True, 'exit': -1})
        wrong = sorted(f'wrong-{path.stem}' for path in (DEV / 'D7' / 'wrong').glob('*.patch'))
        limited = {one['id'] for one in admit.bench.parse_suite((DEV / 'D7' / 'suite.json').read_bytes())
                   if one['memory_kib']}
        # Every tree is killed in every case, and none of them held more than a limit: nothing is shown.
        report = self.admit('D7', seed={**killed, **under}, wrong={**killed, **under})
        self.assertEqual((report['rules']['2_oracle_rejects_seed'],
                          report['rules']['4_oracle_rejects_wrong_solutions']), (False, False))
        self.assertEqual(set(report['seed_failed_cases'].values()), {'killed'})
        # The same kill in a case that did hold more than its limit is that case's memory failure, and no
        # other's. A launcher that went silent and a case that ran out of time reject nothing either.
        report = self.admit('D7', **{'seed': {**killed, **over}, wrong[0]: {**lost, **under}, wrong[1]: {**late, **over}})
        self.assertEqual((report['rules']['2_oracle_rejects_seed'],
                          report['rules']['4_oracle_rejects_wrong_solutions']), (True, False))
        self.assertEqual({name for name, why in report['seed_failed_cases'].items() if why == 'memory'}, limited)
        self.assertEqual({why for name, why in report['seed_failed_cases'].items() if name not in limited}, {'killed'})
        self.assertEqual([set(report['wrong'][name]['failed_cases'].values()) for name in wrong[:2]],
                         [{'killed'}, {'timeout'}])
        # A seed that gives the right output and holds too much is the one D7 admits.
        self.assertTrue(self.admit('D7', seed={'right': True, **over})['admitted'])

    def test_the_report_says_which_docker_call_failed_and_what_was_run_again(self):
        failure = admit.bench.CaseFailure
        self.assertEqual(self.admit()['retried'], {})
        # A container that failed before its program existed is run again by the oracle, and the report says so.
        report = self.admit(failing={'seed': [failure('docker_timeout', 'start', True)],
                                     'reference': [failure('infra_error', 'start', True)]})
        self.assertTrue(report['admitted'], report)
        self.assertEqual(report['retried'], {'seed': ['docker_timeout at start'], 'reference': ['infra_error at start']})
        for failing, problem in (
                ([failure('docker_timeout', 'launch')], 'docker_timeout at launch'),
                ([failure('docker_timeout', 'start', True), failure('infra_error', 'create')],
                 'infra_error at create; retried before that: docker_timeout at start'),
                ([admit.bench.Refused('infra_error')], 'infra_error')):
            with self.subTest(problem=problem):
                with self.assertRaises(admit.Problem) as refused:
                    self.admit(failing={'reference': failing})
                self.assertEqual(str(refused.exception), f'reference: the oracle gave no result ({problem})')

    def test_a_docker_failure_for_a_case_container_is_a_refusal_in_the_report(self):
        # Each of these was an error of Python's own before: a traceback, or a problem that was a whole command line.
        for call, does, problem in (('create', 'sys.exit(1)', 'infra_error at create'),
                                    ('inspect', 'print("{}")', 'infra_error at inspect'),
                                    ('inspect', 'sys.exit(1)', 'infra_error at inspect'),
                                    ('rm', 'sys.exit("in use")', 'cleanup_failed at remove')):
            with self.subTest(call=call, does=does), tempfile.TemporaryDirectory() as temp:
                # A container that says it is ready and ends without a result, so that Docker is asked what became of it.
                (Path(temp) / 'docker').write_text(
                    f'#!{sys.executable}\nimport sys\nif sys.argv[1] == {call!r}:\n    {does}\n'
                    'if sys.argv[1] == "start":\n    sys.stdin.buffer.read()\n'
                    '    print("ready\\nstarting", flush=True)\n    sys.exit(2)\n')
                (Path(temp) / 'docker').chmod(0o700)

                def run_docker(job_dir, _deadline):
                    trees = json.loads((job_dir / 'job.json').read_text())['trees']
                    return ''.join(json.dumps({'tree': tree['name'], 'built': True, 'tests': True, 'cases': []}) + '\n'
                                   for tree in trees).encode()

                with mock.patch.dict(os.environ, PATH=f'{temp}{os.pathsep}{os.environ["PATH"]}'), \
                        mock.patch.object(admit, 'run_docker', run_docker), \
                        mock.patch.multiple(admit.bench, build_runner=lambda _deadline: b'runner',
                                            build_tree=lambda *_args: b'program'), \
                        mock.patch.object(sys, 'argv', ['admit.py', str(DEV / 'D2')]), \
                        redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()):
                    status = admit.main()
                self.assertEqual((status, json.loads(stdout.getvalue())['tasks']), (1, {'D2': {
                    'admitted': False, 'problems': [f'seed: the oracle gave no result ({problem})']}}))

    def test_one_deadline_covers_every_stage_and_each_takes_its_time_from_what_is_left(self):
        # Preparing the trees, the frames, both kinds of build and every case container get the one
        # deadline, and the sandbox what is left of the task's time.
        self.admit(timeout=500, seconds={'prepare': 100, 'sandbox': 100})
        self.assertEqual((self.sandbox_timeouts, self.deadlines), ([400], {self.started + 500}))
        # Past it, nothing more is started: no Git command, no build, and no case container.
        for seconds, problem, built, ran in (
                ({'prepared': 500}, 'timed out before Git had prepared the trees', [], {}),
                ({'sandbox': 500}, 'timed out before the oracle bundled the trees', [], {}),
                ({'bundle': 500}, 'timed out before the oracle framed the cases', [], {}),
                ({'frames': 500}, 'timed out before the oracle built its runner', [], {}),
                ({'runner': 500}, 'timed out before the oracle built seed', [], {}),
                ({'build seed': 500}, 'timed out before the oracle ran seed', ['seed'], {}),
                ({'case seed': 500}, 'timed out before the oracle finished seed', ['seed'], {'seed': 1}),
                ({'build reference': 500}, 'timed out before the oracle ran reference', ['seed', 'reference'], None)):
            with self.subTest(seconds=seconds):
                with self.assertRaisesRegex(admit.Problem, problem):
                    self.admit(timeout=500, seconds=seconds)
                self.assertEqual(self.built, built)
                if ran is not None:
                    self.assertEqual(self.ran, ran)
        with self.assertRaisesRegex(admit.Problem, 'timed out before Git had prepared the trees'):
            self.admit(timeout=500, seconds={'prepare': 500})
        self.assertEqual(self.sandbox_timeouts, [])

    def test_an_answer_that_came_after_the_deadline_does_not_count(self):
        # Every case of every tree ran and gave the answer that admits the task. The last one took too long.
        with self.assertRaisesRegex(admit.Problem, r'timed out before the oracle finished wrong-[a-z-]+$'):
            self.admit(timeout=500, seconds={'last case': 500})
        self.assertEqual(len(set(self.ran.values())), 1)
        # Control: in time, the same run admits the task.
        self.assertTrue(self.admit(timeout=500, seconds={'last case': 400})['admitted'])

    def test_a_container_that_may_remain_is_reported_whatever_the_time(self):
        left, failure = admit.bench.Refused('cleanup_failed'), admit.bench.CaseFailure
        # Each step fails after the task's time has run out, and what it failed with is not the time.
        for failing, late, problem in (
                ({'runner': left}, 'runner', r'the oracle could not build its runner \(cleanup_failed\)'),
                ({'build seed': left}, 'build seed', r'seed: the oracle gave no result \(cleanup_failed\)'),
                ({'seed': [failure('cleanup_failed', 'remove')]}, 'case seed',
                 r'seed: the oracle gave no result \(cleanup_failed at remove\)')):
            with self.subTest(late=late), self.assertRaisesRegex(admit.Problem, problem):
                self.admit(timeout=500, seconds={late: 500}, failing=failing)
        # Control: any other failure that comes after the deadline is the deadline's.
        for failing, late, problem in (
                ({'runner': admit.bench.Refused('build_timeout')}, 'runner', 'timed out before the oracle built its runner'),
                ({'build seed': admit.bench.Refused('docker_timeout')}, 'build seed',
                 'timed out before the oracle finished seed'),
                ({'seed': [failure('docker_timeout', 'client')]}, 'case seed', 'timed out before the oracle finished seed')):
            with self.subTest(late=late), self.assertRaisesRegex(admit.Problem, problem):
                self.admit(timeout=500, seconds={late: 500}, failing=failing)
        # And in time it is what it was.
        with self.assertRaisesRegex(admit.Problem, r'the oracle could not build its runner \(build_timeout\)'):
            self.admit(failing={'runner': admit.bench.Refused('build_timeout')})

    def test_git_gets_a_minute_or_what_is_left_of_the_tasks_time(self):
        asked = []

        def run(command, **options):
            asked.append(options['timeout'])
            return subprocess.CompletedProcess(command, 0, stdout='tree\n', stderr='')

        clock = Clock()
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(admit.time, 'monotonic', clock), \
                mock.patch.object(admit.subprocess, 'run', run):
            admit.git_tree(Path(temp))
            admit.git_tree(Path(temp), clock.now + 600)
            admit.git_tree(Path(temp), clock.now + 7)
            self.assertEqual(asked, [60] * 6 + [7] * 3)
            with self.assertRaisesRegex(admit.Problem, 'timed out before Git had prepared the trees'):
                admit.git_tree(Path(temp), clock.now)
            with self.assertRaisesRegex(admit.Problem, 'timed out before Git had prepared the trees'):
                admit.make_tree(Path(temp) / 'tree', [], clock.now)
            self.assertFalse((Path(temp) / 'tree').exists())
            with self.assertRaisesRegex(admit.Problem, 'timed out before Git had prepared the trees'):
                admit.patch_paths(DEV / 'D2' / 'reference.patch', clock.now)
            self.assertEqual(len(asked), 9)


if __name__ == '__main__':
    unittest.main()
