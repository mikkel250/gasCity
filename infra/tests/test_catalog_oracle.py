"""External Catalog oracle canaries. Run with CATALOG_ORACLE_DOCKER=1 for Docker cases."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[2]
RUNNER = ROOT / 'infra/oracle/catalog.py'
ECHO = 'package main\nimport ("io"; "os")\nfunc main(){io.Copy(os.Stdout, os.Stdin)}\n'
DISCARD = 'package main\nfunc main(){}\n'


def run_oracle(*args, env=None):
    with subprocess.Popen(
        ['python3', str(RUNNER), *map(str, args)], env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as result:
        try:
            stdout, stderr = result.communicate(timeout=150)
        except subprocess.TimeoutExpired:
            result.terminate()
            result.communicate(timeout=20)
            raise
    if os.getenv('CATALOG_ORACLE_DOCKER') == '1':
        containers = subprocess.check_output(
            ['docker', 'ps', '-aq', '--filter', f'label=org.gascity.oracle.pid={result.pid}'],
            env=env, timeout=15,
        )
        if containers:
            raise AssertionError(f'runner left Docker containers: {containers!r}')
    return result.returncode, json.loads(stdout), stderr


def approved(suite):
    return '--suite-sha256', hashlib.sha256(suite.read_bytes()).hexdigest()


class OracleInputs(unittest.TestCase):
    def test_invalid_command_line_has_a_verdict(self):
        shas = 'b' * 40, 'a' * 40
        for args in ((), ('--unknown',), ('missing', 'missing', *shas),
                     ('--suite-sha256', '1' * 64, '--expect-base', 'missing', 'missing', *shas)):
            with self.subTest(args=args):
                rc, verdict, stderr = run_oracle(*args)
                self.assertEqual((rc, verdict['reason'], stderr), (3, 'invalid_arguments', b''))

    def test_invalid_shas_are_refused_before_opening_inputs(self):
        for candidate in ('HEAD', 'a' * 39, 'A' * 40):
            with self.subTest(candidate=candidate):
                rc, verdict, stderr = run_oracle('--suite-sha256', '1' * 64, 'missing', 'missing', 'b' * 40, candidate)
                self.assertEqual((rc, verdict['reason'], stderr), (3, 'invalid_sha', b''))

    def test_empty_or_malformed_suite_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            suite = Path(tmp) / 'suite.json'
            suite.touch(mode=0o600)
            for body in ('[]', '[{}]', '{', '[{"args": [], "args": []}]'):
                with self.subTest(body=body):
                    suite.write_text(body)
                    rc, verdict, stderr = run_oracle(*approved(suite), 'missing', suite, 'b' * 40, 'a' * 40)
                    self.assertEqual((rc, verdict['reason'], stderr), (3, 'invalid_suite', b''))

    def test_private_suite_in_checkout_is_refused(self):
        with tempfile.NamedTemporaryFile(dir=ROOT / 'infra/oracle') as suite:
            suite.write(b'[{"args":[],"stdin":"","exit":0,"stdout":"","stderr":""}]')
            suite.flush()
            path = Path(suite.name)
            alias = ROOT.with_name(ROOT.name.swapcase()) / path.relative_to(ROOT)
            for location in (path, alias) if alias.exists() else (path,):
                rc, verdict, stderr = run_oracle(*approved(path), 'missing', location, 'b' * 40, 'a' * 40)
                self.assertEqual((rc, verdict['reason'], stderr), (3, 'invalid_suite', b''))

    def test_suite_permission_check_precedes_bundle_access(self):
        with tempfile.TemporaryDirectory() as tmp:
            suite = Path(tmp) / 'suite.json'
            suite.write_text('[{"args": [], "stdin": "", "exit": 0, "stdout": "", "stderr": ""}]')
            suite.chmod(0o644)
            rc, verdict, stderr = run_oracle(*approved(suite), 'missing', suite, 'b' * 40, 'a' * 40)
            self.assertEqual((rc, verdict['reason'], stderr), (3, 'invalid_suite', b''))

    def test_wrong_suite_is_refused_before_opening_the_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            suite = Path(tmp) / 'suite.json'
            suite.touch(mode=0o600)
            suite.write_text('[{"args": [], "stdin": "", "exit": 0, "stdout": "", "stderr": ""}]')
            command = 'missing', suite, 'b' * 40, 'a' * 40
            flag, digest = approved(suite)
            for wrong in ('1' * 64, digest.upper(), digest[:-1], ''):
                with self.subTest(wrong=wrong):
                    rc, verdict, stderr = run_oracle(flag, wrong, *command)
                    self.assertEqual((rc, verdict['reason'], stderr), (3, 'suite_mismatch', b''))
                    self.assertEqual((verdict['total'], 'suite_sha256' in verdict), (0, False))
            # The matching digest gets past the suite to the missing bundle.
            rc, verdict, _ = run_oracle(flag, digest, *command)
            self.assertEqual((rc, verdict['reason']), (3, 'invalid_bundle'))
            # An unapproved suite is refused before it is parsed.
            suite.write_text('{')
            for value, reason in ((digest, 'suite_mismatch'), (approved(suite)[1], 'invalid_suite')):
                rc, verdict, _ = run_oracle(flag, value, *command)
                self.assertEqual((rc, verdict['reason']), (3, reason))


@unittest.skipUnless(os.getenv('CATALOG_ORACLE_DOCKER') == '1', 'opt-in Docker canaries')
class DockerCanaries(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.git('init', '-q', '--object-format=sha1')
        (self.repo / 'go.mod').write_text('module catalog\n\ngo 1.23\n')
        self.base = self.commit('seed')
        self.bundle = self.repo / 'candidate.bundle'
        self.suite = self.repo / 'cases.json'
        self.marker = 'synthetic-' + uuid.uuid4().hex
        self.suite.write_text(json.dumps([
            {'args': ['--batch', '', 'a\nb'], 'stdin': self.marker + '\n', 'exit': 0,
             'stdout': self.marker + '\n', 'stderr': ''},
        ]))
        self.suite.chmod(0o600)

    def git(self, *args):
        return subprocess.check_output(
            ['git', '-c', 'user.name=Oracle canary', '-c', 'user.email=canary@example.invalid',
             '-C', str(self.repo), *args], stderr=subprocess.PIPE,
        ).decode().strip()

    def commit(self, message):
        self.git('add', 'go.mod', *(['main.go'] if (self.repo / 'main.go').exists() else []))
        self.git('commit', '-qm', message)
        return self.git('rev-parse', 'HEAD')

    def seed_program(self, code):
        (self.repo / 'main.go').write_text(code)
        self.base = self.commit('base program')

    def docker_shim(self, action):
        # Run `action` in a wrapper around the real client, on this test's PATH only.
        wrapper = self.repo / 'docker'
        wrapper.write_text(f'#!{sys.executable}\nimport os, signal, sys, time\n{action}'
                           f'real = {shutil.which("docker")!r}\n'
                           'os.execv(real, [real, *sys.argv[1:]])\n')
        wrapper.chmod(0o700)
        return dict(os.environ, PATH=f'{self.repo}{os.pathsep}{os.environ["PATH"]}')

    def evaluate(self, code, status, reason, *flags, identity=None, tree=True, env=None):
        (self.repo / 'main.go').write_text(code)
        candidate = self.commit('candidate')
        self.git('bundle', 'create', str(self.bundle), 'HEAD')
        sha = candidate if identity is None else identity
        rc, verdict, stderr = run_oracle(*approved(self.suite), *flags, self.bundle, self.suite, self.base, sha, env=env)
        self.assertEqual((rc, verdict['reason'], stderr), (status, reason, b''), verdict)
        self.assertEqual(verdict['candidate'], sha)
        if tree:
            self.assertEqual(verdict['tree'], self.git('rev-parse', f'{candidate}^{{tree}}'))
        self.assertNotIn(self.marker, json.dumps(verdict))
        return verdict

    def test_reference_passes(self):
        verdict = self.evaluate('package main\nimport ("io"; "os")\n'
                                'func main(){if len(os.Args)!=4 || os.Args[1]!="--batch" || '
                                'os.Args[2]!="" || os.Args[3]!="a\\nb" {os.Exit(2)}; '
                                'io.Copy(os.Stdout, os.Stdin)}\n', 0, 'pass')
        self.assertEqual(verdict['suite_sha256'], hashlib.sha256(self.suite.read_bytes()).hexdigest())
        # The seed has no Go program, so it cannot pass any case.
        self.assertEqual((verdict['base_built'], verdict['base_passed']), (False, 0))

    def test_wrong_output_fails_without_disclosing_case(self):
        self.evaluate('package main\nimport ("io"; "os")\n'
                      'func main(){io.Copy(os.Stderr, os.Stdin)}\n', 1, 'case_mismatch')

    def test_expected_nonzero_exit_and_stderr_can_pass(self):
        self.suite.write_text(json.dumps([
            {'args': [], 'stdin': '', 'exit': 1, 'stdout': '', 'stderr': 'invalid\n'},
        ]))
        self.evaluate('package main\nimport ("os"; "fmt")\n'
                      'func main(){fmt.Fprintln(os.Stderr, "invalid"); os.Exit(1)}\n', 0, 'pass')

    def test_docker_client_proxies_are_not_inherited(self):
        # Preserve the current daemon endpoint without copying the host's Docker config.
        context = subprocess.check_output(['docker', 'context', 'show'], text=True, timeout=15).strip()
        endpoint = os.environ.get('DOCKER_HOST') or subprocess.check_output(
            ['docker', 'context', 'inspect', context, '--format', '{{.Endpoints.docker.Host}}'],
            text=True, timeout=15,
        ).strip()
        config = self.repo / 'docker-config'
        config.mkdir()
        proxies = {name: 'http://proxy.example.invalid:8080' for name in
                   ('httpProxy', 'httpsProxy', 'ftpProxy', 'allProxy', 'noProxy')}
        (config / 'config.json').write_text(json.dumps({'proxies': {'default': proxies}}))
        env = dict(os.environ, DOCKER_CONFIG=str(config), DOCKER_HOST=endpoint)
        env.pop('DOCKER_CONTEXT', None)
        self.suite.write_text(json.dumps([
            {'args': [], 'stdin': '', 'exit': 0, 'stdout': '', 'stderr': ''},
        ]))
        self.evaluate('package main\nimport ("os"; "strings")\n'
                      'func main(){for _, s := range os.Environ(){'
                      'if strings.Contains(s, "proxy.example.invalid") {os.Exit(1)}}}\n',
                      0, 'pass', env=env)

    def test_compile_error_is_not_a_pass(self):
        self.evaluate('package main\nfunc main(){missing()}\n', 1, 'build_failed')
        self.evaluate('package catalog\n', 1, 'build_failed')

    def test_non_terminating_program_is_stopped(self):
        self.evaluate('package main\nfunc main(){for {}}\n', 1, 'case_timeout')

    def test_sighup_during_removal_preserves_cleanup(self):
        env = self.docker_shim('if sys.argv[1] == "rm":\n'
                               '    os.kill(os.getppid(), signal.SIGHUP)\n'
                               '    time.sleep(0.3)\n')
        self.evaluate('package main\nfunc main(){}\n', 3, 'interrupted', tree=False, env=env)

    def test_case_output_is_bounded(self):
        self.evaluate('package main\nimport ("os"; "strings")\n'
                      'func main(){os.Stdout.WriteString(strings.Repeat("a", 65537))}\n',
                      1, 'case_output_limit')

    def test_hash_not_present_is_refused(self):
        self.evaluate('package main\nfunc main(){}\n', 3, 'sha_mismatch', identity='a' * 40,
                      tree=False)

    def test_candidate_must_descend_from_base(self):
        self.git('checkout', '--orphan', 'unrelated')
        # Include both histories in the bundle; the refusal must be ancestry,
        # not merely absence of the base object.
        (self.repo / 'main.go').write_text('package main\nfunc main(){}\n')
        candidate = self.commit('unrelated')
        self.git('bundle', 'create', str(self.bundle), '--all')
        rc, verdict, stderr = run_oracle(*approved(self.suite), self.bundle, self.suite, self.base, candidate)
        self.assertEqual((rc, verdict['reason'], stderr), (3, 'not_descendant', b''))

    def test_candidate_symlink_is_refused(self):
        (self.repo / 'link').symlink_to('go.mod')
        self.git('add', 'link')
        self.evaluate('package main\nfunc main(){}\n', 3, 'unsupported_tree', tree=False)

    def test_base_is_not_a_candidate(self):
        self.evaluate('package main\nfunc main(){}\n', 3, 'no_change', identity=self.base,
                      tree=False)

    def test_control_base_program_fails_the_suite(self):
        self.seed_program(DISCARD)
        verdict = self.evaluate(ECHO, 0, 'pass')
        self.assertEqual((verdict['passed'], verdict['total']), (1, 1))
        self.assertEqual((verdict['base_built'], verdict['base_passed']), (True, 0))
        self.assertIs(verdict['expect_base_pass'], False)

    def test_noop_candidate_is_refused(self):
        self.seed_program(ECHO)
        verdict = self.evaluate(ECHO + '// no behavior change\n', 3, 'suite_not_discriminating')
        self.assertEqual((verdict['passed'], verdict['base_passed'], verdict['total']), (1, 1, 1))
        self.assertIs(verdict['expect_base_pass'], False)

    def test_refactor_passes_only_with_recorded_flag(self):
        self.seed_program(ECHO)
        verdict = self.evaluate(ECHO.replace('func main(){', 'func main(){run()}\nfunc run(){'),
                                0, 'pass', '--expect-base-pass')
        self.assertEqual((verdict['passed'], verdict['base_passed'], verdict['total']), (1, 1, 1))
        self.assertIs(verdict['expect_base_pass'], True)

    def test_flag_does_not_excuse_a_failing_candidate(self):
        self.seed_program(ECHO)
        verdict = self.evaluate(DISCARD, 1, 'case_mismatch', '--expect-base-pass')
        self.assertNotIn('base_passed', verdict)

    def test_base_infrastructure_failure_is_not_a_base_failure(self):
        self.seed_program(DISCARD)
        # Containers start in order: candidate build and case, then base build and case.
        # The client's exit 1 must not read as the base program exiting 1.
        starts = self.repo / 'starts'
        for failing in (3, 4):
            with self.subTest(failing=failing):
                starts.write_text('')
                env = self.docker_shim(f'if sys.argv[1] == "start":\n'
                                       f'    with open({str(starts)!r}, "a") as log: log.write("x")\n'
                                       f'    if os.path.getsize({str(starts)!r}) == {failing}: sys.exit(1)\n')
                verdict = self.evaluate(ECHO + f'// {failing}\n', 3, 'infra_error', env=env)
                self.assertEqual(starts.read_text(), 'x' * failing)
                self.assertNotIn('base_passed', verdict)

    def test_unbuildable_base_program_is_refused(self):
        for name, code in (('compile error', 'package main\nfunc main(){missing()}\n'),
                           ('library', 'package catalog\n')):
            with self.subTest(name=name):
                self.seed_program(code)
                self.assertNotIn('base_passed', self.evaluate(ECHO, 3, 'base_build_failed'))

    def test_base_without_a_wrong_answer_is_inconclusive(self):
        # A timeout can be a slow host; timeout(1) exits 126 if it cannot start the program.
        kill = ('package main\nimport "syscall"\n'
                'func main(){syscall.Kill(syscall.Getpid(), syscall.%s); select {}}\n')
        for name, code in (('timeout', 'package main\nfunc main(){for {}}\n'),
                           ('terminated', kill % 'SIGTERM'), ('interrupted', kill % 'SIGINT'),
                           ('output overrun', 'package main\nimport "os"\n'
                            'func main(){for {os.Stdout.WriteString("aaaaaaaa")}}\n'),
                           ('out of memory', 'package main\nfunc main(){var s [][]byte; for {b := make([]byte, 1<<24); '
                            'for i := range b {b[i] = 1}; s = append(s, b)}}\n'),
                           ('not started', 'package main\nimport "os"\nfunc main(){os.Exit(126)}\n')):
            with self.subTest(name=name):
                self.seed_program(code)
                self.assertNotIn('base_passed', self.evaluate(ECHO, 3, 'base_inconclusive'))

    def test_docker_client_trouble_is_not_a_wrong_base_answer(self):
        self.seed_program(ECHO)
        # The base case is the fourth container start; see the test above. The
        # candidate behaves like the base, so no fault may produce a pass.
        starts = self.repo / 'starts'
        cut = ('import tempfile; data = sys.stdin.buffer.read()[:{}]; f = tempfile.TemporaryFile(); '
               'f.write(data); f.seek(0); os.dup2(f.fileno(), 0)')
        relay = (f'import subprocess; r = subprocess.run([{shutil.which("docker")!r}, *sys.argv[1:]], stdout=-1); '
                 'sys.stdout.buffer.write({}); sys.stdout.flush(); sys.exit(r.returncode)')
        for name, fault, reason in (
                ('client warning', 'sys.stderr.write("warning"); sys.stderr.flush()', 'suite_not_discriminating'),
                ('client overflow', 'sys.stderr.write("x" * 200000); sys.exit(1)', 'infra_error'),
                ('no input', cut.format('0'), 'infra_error'),
                ('arguments cut off', cut.format('67'), 'infra_error'),
                ('stdin cut off', cut.format('-1'), 'infra_error'),
                ('no output', relay.format('b""'), 'infra_error'),
                ('output cut off', relay.format('r.stdout[:-1]'), 'infra_error'),
                ('output added', relay.format('r.stdout + b"x"'), 'infra_error')):
            with self.subTest(name=name):
                starts.write_text('')
                env = self.docker_shim(f'if sys.argv[1] == "start":\n'
                                       f'    with open({str(starts)!r}, "a") as log: log.write("x")\n'
                                       f'    if os.path.getsize({str(starts)!r}) == 4:\n'
                                       f'        {fault}\n')
                verdict = self.evaluate(ECHO + f'// {name}\n', 3, reason, env=env)
                self.assertEqual(starts.read_text(), 'xxxx')
                self.assertEqual(verdict.get('base_passed'), 1 if name == 'client warning' else None)

    def test_damaged_program_transfer_is_an_infrastructure_failure(self):
        self.seed_program(ECHO)
        starts = self.repo / 'starts'
        for start in (1, 3):  # candidate build, base build
            for name, output in (('cut off', 'r.stdout[:-1]'), ('added', 'r.stdout + b"x"')):
                with self.subTest(start=start, name=name):
                    starts.write_text('')
                    env = self.docker_shim(f'if sys.argv[1] == "start":\n'
                                           f'    with open({str(starts)!r}, "a") as log: log.write("x")\n'
                                           f'    if os.path.getsize({str(starts)!r}) == {start}:\n'
                                           f'        import subprocess\n'
                                           f'        r = subprocess.run([{shutil.which("docker")!r}, *sys.argv[1:]], stdout=-1)\n'
                                           f'        sys.stdout.buffer.write({output}); sys.stdout.flush(); sys.exit(r.returncode)\n')
                    self.evaluate(ECHO + f'// {start} {name}\n', 3, 'infra_error', tree=start == 3, env=env)
                    self.assertEqual(starts.read_text(), 'x' * start)

    def test_aborted_candidate_run_has_no_count(self):
        case = dict(args=[], stdin='', exit=0, stdout='', stderr='')
        self.suite.write_text(json.dumps([case, case]))
        starts = self.repo / 'starts'
        starts.write_text('')
        # The first case passes; the client then fails on the second.
        env = self.docker_shim(f'if sys.argv[1] == "start":\n'
                               f'    with open({str(starts)!r}, "a") as log: log.write("x")\n'
                               f'    if os.path.getsize({str(starts)!r}) == 3: sys.exit(1)\n')
        verdict = self.evaluate(DISCARD, 3, 'infra_error', env=env)
        self.assertEqual((verdict['total'], 'passed' in verdict), (2, False))

    def test_flag_does_not_excuse_a_base_that_never_starts(self):
        self.seed_program('package main\nimport "os"\nfunc main(){os.Exit(126)}\n')
        self.assertNotIn('base_passed', self.evaluate(ECHO, 3, 'base_inconclusive', '--expect-base-pass'))

    def test_base_wrong_answer_counts_beside_a_timeout(self):
        cases = [dict(args=[arg], stdin='', exit=0, stdout=arg, stderr='') for arg in ('hang', 'wrong', 'right')]
        self.seed_program('package main\nimport "os"\nfunc main(){for os.Args[1] == "hang" {}; '
                          'if os.Args[1] == "right" {os.Stdout.WriteString("right")}}\n')
        for order in (cases, cases[::-1]):
            self.suite.write_text(json.dumps(order))
            verdict = self.evaluate('package main\nimport "os"\nfunc main(){os.Stdout.WriteString(os.Args[1])}\n'
                                    f'// {order[0]["args"][0]}\n', 0, 'pass')
            self.assertEqual((verdict['passed'], verdict['base_passed'], verdict['total']), (3, 1, 3))

    def test_flag_accepts_a_base_that_times_out(self):
        self.seed_program('package main\nfunc main(){for {}}\n')
        self.evaluate(ECHO, 3, 'base_inconclusive')
        verdict = self.evaluate(ECHO + '// flag\n', 0, 'pass', '--expect-base-pass')
        self.assertEqual((verdict['base_built'], verdict['base_passed']), (True, 0))

    def test_reason_order_without_a_wrong_answer(self):
        cases = [dict(args=[arg], stdin='', exit=0, stdout='', stderr='') for arg in ('hang', 'unstarted')]
        for order in (cases, cases[::-1]):
            self.suite.write_text(json.dumps(order))
            self.evaluate('package main\nimport "os"\nfunc main(){for os.Args[1] == "hang" {}; os.Exit(126)}\n'
                          f'// {order[0]["args"][0]}\n', 1, 'case_timeout')

    def test_large_streams_arrive_intact(self):
        text = 'a\n' * 32767 + '\0z'  # 65,536 bytes, the limit
        self.suite.write_text(json.dumps([dict(args=[], stdin='\0in\n', exit=2, stdout=text, stderr='\0in\n')]))
        self.evaluate('package main\nimport ("io"; "os"; "strings")\n'
                      'func main(){os.Stdout.WriteString(strings.Repeat("a\\n", 32767) + "\\x00z"); '
                      'io.Copy(os.Stderr, os.Stdin); os.Exit(2)}\n', 0, 'pass')
        # Unread input must not turn into a failure.
        self.suite.write_text(json.dumps([dict(args=[], stdin=text, exit=0, stdout='', stderr='')]))
        self.evaluate(DISCARD, 0, 'pass')

    def test_endless_output_is_a_candidate_failure(self):
        self.evaluate('package main\nimport "os"\nfunc main(){for {os.Stdout.WriteString("aaaaaaaa")}}\n',
                      1, 'case_output_limit')

    def test_counts_do_not_reveal_which_case_failed(self):
        def case(arg, stdout):
            return dict(args=[arg], stdin='', exit=0, stdout=stdout, stderr='')

        cases = [case('odd', 'new'), case('b', 'b'), case('c', 'c')]
        program = ('package main\nimport "os"\nfunc main(){s := os.Args[1]; '
                   'if s == "odd" {s = "%s"}; os.Stdout.WriteString(s)}\n')
        verdicts = []
        for order in (cases, cases[::-1]):
            self.suite.write_text(json.dumps(order))
            self.seed_program(program % 'old')
            verdict = self.evaluate(program % 'new', 0, 'pass')
            self.assertEqual((verdict['passed'], verdict['base_passed'], verdict['total']), (3, 2, 3))
            self.assertEqual(set(verdict), {'schema', 'image', 'reason', 'base', 'candidate', 'tree', 'suite_sha256',
                                            'expect_base_pass', 'passed', 'total', 'base_built', 'base_passed'})
            verdict = self.evaluate(program % 'wrong', 1, 'case_mismatch')
            self.assertEqual((verdict['passed'], verdict['total']), (2, 3))
            verdicts.append(set(verdict))
            # Every case fails and is counted, not just the first.
            self.assertEqual(self.evaluate(DISCARD, 1, 'case_mismatch')['passed'], 0)
            # Nor does the reason when cases fail in different ways.
            mixed = (program % 'wrong').replace('os.Stdout', 'if s == "b" {os.Exit(126)}; os.Stdout')
            verdict = self.evaluate(mixed, 1, 'case_mismatch')
            self.assertEqual((verdict['passed'], verdict['total']), (1, 3))
        self.assertEqual(*verdicts)
        self.assertEqual(verdicts[0], {'schema', 'image', 'reason', 'base', 'candidate', 'tree',
                                       'suite_sha256', 'expect_base_pass', 'passed', 'total'})
