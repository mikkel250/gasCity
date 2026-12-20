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


class OracleInputs(unittest.TestCase):
    def test_invalid_command_line_has_a_verdict(self):
        for args in ((), ('--unknown',)):
            with self.subTest(args=args):
                rc, verdict, stderr = run_oracle(*args)
                self.assertEqual((rc, verdict['reason'], stderr), (3, 'invalid_arguments', b''))

    def test_invalid_shas_are_refused_before_opening_inputs(self):
        for candidate in ('HEAD', 'a' * 39, 'A' * 40):
            with self.subTest(candidate=candidate):
                rc, verdict, stderr = run_oracle('missing', 'missing', 'b' * 40, candidate)
                self.assertEqual((rc, verdict['reason'], stderr), (3, 'invalid_sha', b''))

    def test_empty_or_malformed_suite_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            suite = Path(tmp) / 'suite.json'
            suite.touch(mode=0o600)
            for body in ('[]', '[{}]', '{', '[{"args": [], "args": []}]'):
                with self.subTest(body=body):
                    suite.write_text(body)
                    rc, verdict, stderr = run_oracle('missing', suite, 'b' * 40, 'a' * 40)
                    self.assertEqual((rc, verdict['reason'], stderr), (3, 'invalid_suite', b''))

    def test_private_suite_in_checkout_is_refused(self):
        with tempfile.NamedTemporaryFile(dir=ROOT / 'infra/oracle') as suite:
            suite.write(b'[{"args":[],"stdin":"","exit":0,"stdout":"","stderr":""}]')
            suite.flush()
            path = Path(suite.name)
            alias = ROOT.with_name(ROOT.name.swapcase()) / path.relative_to(ROOT)
            for location in (path, alias) if alias.exists() else (path,):
                rc, verdict, stderr = run_oracle('missing', location, 'b' * 40, 'a' * 40)
                self.assertEqual((rc, verdict['reason'], stderr), (3, 'invalid_suite', b''))

    def test_suite_permission_check_precedes_bundle_access(self):
        with tempfile.TemporaryDirectory() as tmp:
            suite = Path(tmp) / 'suite.json'
            suite.write_text('[{"args": [], "stdin": "", "exit": 0, "stdout": "", "stderr": ""}]')
            suite.chmod(0o644)
            rc, verdict, stderr = run_oracle('missing', suite, 'b' * 40, 'a' * 40)
            self.assertEqual((rc, verdict['reason'], stderr), (3, 'invalid_suite', b''))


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

    def evaluate(self, code, status, reason, *, identity=None, tree=True, env=None):
        (self.repo / 'main.go').write_text(code)
        candidate = self.commit('candidate')
        self.git('bundle', 'create', str(self.bundle), 'HEAD')
        sha = candidate if identity is None else identity
        rc, verdict, stderr = run_oracle(self.bundle, self.suite, self.base, sha, env=env)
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

    def test_non_terminating_program_is_stopped(self):
        self.evaluate('package main\nfunc main(){for {}}\n', 1, 'case_timeout')

    def test_sighup_during_removal_preserves_cleanup(self):
        wrapper = self.repo / 'docker'
        wrapper.write_text(f'#!{sys.executable}\nimport os, signal, sys, time\n'
                           'if sys.argv[1] == "rm":\n'
                           '    os.kill(os.getppid(), signal.SIGHUP)\n'
                           '    time.sleep(0.3)\n'
                           f'real = {shutil.which("docker")!r}\n'
                           'os.execv(real, [real, *sys.argv[1:]])\n')
        wrapper.chmod(0o700)
        env = dict(os.environ, PATH=f'{self.repo}{os.pathsep}{os.environ["PATH"]}')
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
        rc, verdict, stderr = run_oracle(self.bundle, self.suite, self.base, candidate)
        self.assertEqual((rc, verdict['reason'], stderr), (3, 'not_descendant', b''))

    def test_candidate_symlink_is_refused(self):
        (self.repo / 'link').symlink_to('go.mod')
        self.git('add', 'link')
        self.evaluate('package main\nfunc main(){}\n', 3, 'unsupported_tree', tree=False)

    def test_base_is_not_a_candidate(self):
        self.evaluate('package main\nfunc main(){}\n', 3, 'no_change', identity=self.base,
                      tree=False)
