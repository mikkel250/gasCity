"""Synthetic publisher canaries. No real GitHub transport or account access."""
import base64
from contextlib import redirect_stdout
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
with mock.patch.object(sys, 'path', [str(ROOT / 'infra'), *sys.path]):
    from publisher import catalog as pub

MAIN = 'package main\n\nimport "fmt"\n\nfunc main() { fmt.Println("synthetic") }\n'
TEST = 'package main\n\nimport "testing"\n\nfunc TestSynthetic(t *testing.T) {}\n'
FAKE = 'ghp_' + 'Y8xuVk2a9fZ0' * 3


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.git('init', '-q', '-b', 'main', '--object-format=sha1')
        (self.repo / 'README.md').write_text('Rehearsal\n')
        self.base = self.commit('seed')
        self.enterContext(mock.patch.object(pub, 'BASE', self.base))
        self.fork = self.root / 'fork.git'
        self.git('clone', '-q', '--bare', '.', self.fork)
        self.bundle = self.root / 'fixture.bundle'
        self.suite = self.root / 'cases.json'
        self.suite.write_text(json.dumps([dict(args=[], stdin='', exit=0, stdout='synthetic\n', stderr='')]))
        self.suite.chmod(0o600)
        (self.repo / 'go.mod').write_text('module catalog\n\ngo 1.23\n')
        (self.repo / 'main.go').write_text(MAIN)
        (self.repo / 'main_test.go').write_text(TEST)
        self.token = self.enterContext(mock.patch.object(pub, 'publisher_token', return_value='test-token'))
        self.api = self.enterContext(mock.patch.object(pub, 'api', side_effect=self.github))
        self.posts = []
        self.account = dict(login=pub.ACTOR, id=pub.ACTOR_ID)
        self.parent = pub.UPSTREAM_ID
        self.upstream = self.base
        self.pr_error = False
        self.drift_during_post = False
        self.wrong_head = False
        self.existing = False
        self.race = False
        self.wrong_ref = False
        self.enterContext(mock.patch.object(pub, 'FORK_URL', str(self.fork)))

    def git(self, *args):
        return subprocess.check_output([
            'git', '-C', self.repo, '-c', 'user.name=Canary', '-c', 'user.email=test@example.invalid',
            *args], env=pub.git_env(self.root), stderr=subprocess.PIPE).decode().strip()

    def commit(self, message):
        self.git('add', '.')
        self.git('commit', '-q', '--allow-empty', '-m', message)
        return self.git('rev-parse', 'HEAD')

    def fork_refs(self):
        return self.git('--git-dir', self.fork, 'show-ref')

    def github(self, token, path, body=None):
        self.assertEqual(token, 'test-token')
        if path == '/user':
            return self.account
        upstream, fork = f'/repos/{pub.UPSTREAM}', f'/repos/{pub.FORK}'
        if path in (upstream, fork):
            is_fork = path == fork
            return dict(id=pub.FORK_ID if is_fork else pub.UPSTREAM_ID,
                        full_name=pub.FORK if is_fork else pub.UPSTREAM, default_branch='main',
                        permissions=dict(push=is_fork), fork=is_fork, parent=dict(id=self.parent))
        if path == upstream + '/git/ref/heads/main':
            return dict(ref='refs/heads/main', object=dict(type='commit', sha=self.upstream))
        if path.startswith(fork + '/git/ref/heads/'):
            branch = path.split('/heads/')[1]
            ref = 'refs/heads/' + branch
            if ref not in self.fork_refs() and not self.existing:
                if self.race:
                    self.git('--git-dir', self.fork, 'update-ref', ref, self.base)
                return None
            sha = self.base if self.existing or self.wrong_ref else self.git('--git-dir', self.fork, 'rev-parse', ref)
            return dict(ref=ref, object=dict(type='commit', sha=sha))
        if path == upstream + '/pulls':
            self.posts.append(body)
            if self.pr_error:
                raise OSError('test-token')
            if self.drift_during_post:
                self.upstream = self.git('rev-parse', 'HEAD')
            return dict(number=42)
        if path == upstream + '/pulls/42':
            branch = self.posts[0]['head'].split(':')[1]
            head = self.git('--git-dir', self.fork, 'rev-parse', 'refs/heads/' + branch)
            return dict(number=42, state='open', merged=False, auto_merge=None, maintainer_can_modify=False,
                        user=self.account, base=dict(ref='main', sha=self.base, repo=dict(id=pub.UPSTREAM_ID)),
                        head=dict(ref=branch, sha=self.base if self.wrong_head else head, repo=dict(id=pub.FORK_ID)))
        self.fail('unexpected API request')

    def run_publisher(self, *approved, publish=True, base=None, candidate=None, digest=None, exit_code=None):
        self.git('bundle', 'create', '--version=2', self.bundle, 'HEAD')
        digest = digest or hashlib.sha256(self.bundle.read_bytes()).hexdigest()
        args = ['--bundle-sha256', digest, str(self.bundle), str(self.suite), base or self.base,
                candidate or approved[-1]]
        for sha in approved:
            args.extend(['--approved', sha])
        if publish:
            args.append('--publish')
        if exit_code is None:
            result = pub.run(args)
        else:
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                self.assertEqual(pub.main(args), exit_code)
            result = json.loads(stdout.getvalue())
        for marker in (FAKE, 'test-token', str(self.root)):
            self.assertNotIn(marker, json.dumps(result))
        return result

    def bundle_sandbox(self, files, image, script, gate):
        # Model the sandbox's object stream from the trusted fixture repo, not
        # by opening the staged bundle in host Git.
        self.assertEqual((image, gate), (pub.IMAGE, 'bundle'))
        self.assertEqual(files, {'input.bundle': self.bundle.read_bytes()})
        self.assertIn('git bundle unbundle', script)
        objects = self.git('rev-list', '--objects', '--no-object-names', 'HEAD')
        batch = subprocess.check_output(['git', '-C', self.repo, 'cat-file', '--batch'],
                                        env=pub.git_env(self.root), input=(objects + '\n').encode())
        return 0, batch, b''

    def refused(self, reason, *approved, remote=False, **kwargs):
        result = self.run_publisher(*approved, **kwargs)
        self.assertEqual((result['reason'], result['state']), (reason, 'not_published'), result)
        if not remote:
            self.token.assert_not_called()
            self.api.assert_not_called()
        self.assertEqual(self.fork_refs(), f'{self.base} refs/heads/main')
        self.assertFalse(self.posts)


class PublisherTests(Fixture):
    def setUp(self):
        super().setUp()
        self.sandbox = self.enterContext(mock.patch.object(pub, 'sandbox', side_effect=self.bundle_sandbox))
        self.scan = self.enterContext(mock.patch.object(pub, 'scan'))
        self.integrate = self.enterContext(mock.patch.object(pub, 'integrate'))
        self.oracle = self.enterContext(mock.patch.object(pub, 'oracle_verdict', side_effect=self.verdict))

    def verdict(self, bundle, suite, base, candidate):
        self.assertNotEqual(bundle, self.bundle)
        return dict(reason='pass', base=base, candidate=candidate, tree=self.git('rev-parse', 'HEAD^{tree}'),
                    passed=1, total=1, suite_sha256=hashlib.sha256(suite.read_bytes()).hexdigest())

    def test_clean_pushes_only_exact_tip_then_stops_at_open_pr(self):
        one = self.commit('fixture')
        two = self.commit('empty')
        with mock.patch.dict(os.environ, GIT_DIR='missing', GIT_CONFIG_COUNT='bad', GIT_ALTERNATE_OBJECT_DIRECTORIES='missing'):
            result = self.run_publisher(one, two)
        self.assertEqual((result['reason'], result['state'], result['number']), ('pass', 'open_pr', 42))
        branch = result['branch']
        self.assertEqual(set(self.fork_refs().splitlines()), {f'{self.base} refs/heads/main', f'{two} refs/heads/{branch}'})
        self.assertEqual(self.upstream, self.base)
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.posts[0]['head'], pub.ACTOR + ':' + branch)
        self.assertEqual(self.posts[0]['base'], 'main')
        self.assertIs(self.posts[0]['maintainer_can_modify'], False)
        self.assertEqual(self.api.call_args_list[-1].args[1], f'/repos/{pub.UPSTREAM}/pulls/42')
        self.assertEqual(self.integrate.call_args.args[0]['main.go'], MAIN.encode())
        inputs = self.scan.call_args.args[0]
        self.assertIn(b'main.go', inputs)
        self.assertIn(MAIN.encode(), inputs)
        for sha in (one, two):
            self.assertIn((self.git('cat-file', 'commit', sha)+'\n').encode(), inputs)

    def test_only_sandbox_opens_bundle_and_host_rebuilds_objects(self):
        sha = self.commit('fixture')
        with mock.patch.object(pub, 'git', wraps=pub.git) as git:
            result = self.run_publisher(sha, publish=False)
        self.assertEqual(result['reason'], 'pass')
        self.sandbox.assert_called_once()
        commands = {call.args[1] for call in git.call_args_list}
        self.assertIn('hash-object', commands)
        self.assertFalse({'bundle', 'index-pack', 'unpack-objects'} & commands)

    def test_bundle_gate_refuses_failed_or_out_of_bounds_exports_before_host_git(self):
        sha = self.commit('fixture')
        header = b'a' * 40 + b' blob '
        oversized = b'x' * (pub.TEXT_LIMIT + 1)
        many = b''.join(b'%040x blob 1\nx\n' % i for i in range(129))
        for status, batch in ((1, b''), (0, b''), (0, header + b'4\nx\n'), (0, many),
                              (0, header + str(len(oversized)).encode() + b'\n' + oversized + b'\n')):
            with self.subTest(status=status, size=len(batch)), mock.patch.object(pub, 'git') as git:
                self.sandbox.side_effect = None
                self.sandbox.return_value = status, batch, b''
                self.refused('invalid_bundle', sha)
                git.assert_not_called()
        self.sandbox.side_effect = pub.Refused('bundle_timeout')
        self.refused('bundle_timeout', sha)
        self.scan.assert_not_called()

    def test_exported_object_identity_must_match(self):
        sha = self.commit('fixture')
        self.sandbox.side_effect = None
        self.sandbox.return_value = 0, b'a' * 40 + b' blob 1\nx\n', b''
        self.refused('invalid_bundle', sha)
        self.scan.assert_not_called()

    def test_check_cli_reports_success_and_refusal_without_github(self):
        sha = self.commit('fixture')
        result = self.run_publisher(sha, publish=False, exit_code=0)
        self.assertEqual((result['reason'], result['state']), ('pass', 'checked'))
        self.refused('bundle_hash_mismatch', sha, publish=False, digest='1' * 64, exit_code=3)

    def test_wrong_digest_base_candidate_or_chain(self):
        one = self.commit('fixture')
        two = self.commit('second')
        self.refused('bundle_hash_mismatch', one, two, digest='1'*64)
        self.refused('wrong_base', one, two, base='1'*40)
        self.refused('invalid_approval', one, candidate=two)
        self.refused('unapproved_history', two)
        self.refused('unapproved_history', two, one)
        self.refused('sha_mismatch', '1'*40)
        self.scan.assert_not_called()

    def test_no_change_or_permanent_extra_file_cannot_pass(self):
        self.git('commit', '-q', '--allow-empty', '-m', 'empty')
        self.refused('incomplete_fixture', self.git('rev-parse', 'HEAD'))
        self.git('reset', '--soft', self.base)
        (self.repo / 'synthetic-canary.txt').write_text('extra\n')
        self.refused('incomplete_fixture', self.commit('extra'))
        self.scan.assert_not_called()

    def test_merge_refused(self):
        one = self.commit('fixture')
        self.git('checkout', '-qb', 'other', self.base)
        two = self.commit('other')
        self.git('checkout', '-q', 'main')
        self.git('merge', '-q', '--no-ff', '-m', 'merge', 'other')
        self.refused('unapproved_history', one, two, self.git('rev-parse', 'HEAD'))

    def test_historical_scope_and_unsupported_content(self):
        ignore = self.repo / '.gitleaksignore'
        ignore.write_text('ignored\n')
        one = self.commit('ignore')
        ignore.unlink()
        self.refused('unsupported_tree', one, self.commit('removed'))
        self.git('reset', '--soft', self.base)
        (self.repo / 'main.go').write_bytes(b'\x00binary')
        self.refused('unsupported_text', self.commit('binary'))
        self.scan.assert_not_called()

    def test_export_receipt_or_stale_oracle_not_a_pass(self):
        sha = self.commit('fixture')
        self.oracle.side_effect = None
        for overrides in (dict(reason='exported'), dict(tree='1'*40), dict(candidate='1'*40), dict(total=0, passed=0)):
            self.oracle.return_value = dict(self.verdict(None, self.suite, self.base, sha), **overrides)
            self.refused('oracle_failed', sha)

    def test_wrong_account_parent_drift_or_existing_ref(self):
        sha = self.commit('fixture')
        for attr, value, reason in [('account', dict(login=pub.ACTOR, id=1), 'wrong_actor'),
                                    ('parent', 1, 'wrong_repository'), ('upstream', sha, 'base_drift'),
                                    ('existing', True, 'branch_exists')]:
            with mock.patch.object(self, attr, value):
                self.refused(reason, sha, remote=True)

    def test_create_only_lease_protects_racing_writer(self):
        self.race = True
        result = self.run_publisher(self.commit('fixture'))
        self.assertEqual((result['reason'], result['state']), ('push_failed', 'push_unconfirmed'))
        self.assertIn(f"{self.base} refs/heads/{result['branch']}", self.fork_refs())
        self.assertFalse(self.posts)

    def test_wrong_remote_head_after_push_never_opens_pr(self):
        self.wrong_ref = True
        result = self.run_publisher(self.commit('fixture'))
        self.assertEqual((result['reason'], result['state']), ('head_mismatch', 'branch_created'))
        self.assertFalse(self.posts)

    def test_base_drift_during_pr_creation_preserves_partial_receipt(self):
        self.drift_during_post = True
        sha = self.commit('fixture')
        result = self.run_publisher(sha)
        self.assertEqual((result['state'], result['reason'], result['number']),
                         ('pr_unconfirmed', 'base_drift', 42))
        self.assertIn(f"{sha} refs/heads/{result['branch']}", self.fork_refs())
        self.assertEqual(len(self.posts), 1)

    def test_push_success_pr_failure_and_mismatched_readback_are_partial(self):
        sha = self.commit('fixture')
        for flag, reason in [('pr_error', 'transport_error'), ('wrong_head', 'pr_mismatch')]:
            self.posts.clear()
            with mock.patch.object(self, flag, True):
                result = self.run_publisher(sha)
            self.assertEqual((result['state'], result['reason']), ('pr_unconfirmed', reason))
            self.assertIn(f"{sha} refs/heads/{result['branch']}", self.fork_refs())
            self.assertEqual(len(self.posts), 1)


class BoundaryTests(unittest.TestCase):
    def test_scoped_transport_has_no_ambient_credentials_or_token_arguments(self):
        fake = 'test_token'
        with mock.patch.dict(os.environ, GH_TOKEN='unrelated', GITHUB_TOKEN='unrelated', GIT_TRACE='1'):
            with mock.patch.object(subprocess, 'check_output', return_value=fake.encode()) as gh:
                token = pub.publisher_token()
            self.assertEqual(gh.call_args.args[0], ['gh', 'auth', 'token', '--hostname', 'github.com',
                                                    '--user', pub.ACTOR])
            self.assertEqual(set(gh.call_args.kwargs['env']), {'HOME', 'PATH', 'GH_PROMPT_DISABLED'})
            sha = 'a' * 40
            output = f'*\t{sha}:refs/heads/test\t[new branch]\n'.encode()
            with mock.patch.object(pub, 'git', return_value=output) as git:
                pub.push(Path('repo'), token, 'test', sha)
            env = git.call_args.kwargs['env']
            basic = base64.b64encode(f'{pub.ACTOR}:{fake}'.encode()).decode()
            self.assertEqual(env['GIT_CONFIG_VALUE_0'], 'Authorization: Basic ' + basic)
            self.assertEqual(env['GIT_CONFIG_KEY_0'], f'http.{pub.FORK_URL}.extraHeader')
            self.assertFalse({'GIT_TRACE', 'GITHUB_TOKEN', 'GH_TOKEN'}.intersection(env))
            self.assertNotIn(fake, str(git.call_args.args))
            self.assertNotIn(basic, str(git.call_args.args))

    def test_github_api_transport_without_network(self):
        payload = b'{"id": 123}'
        for method, status, data, expected in (
            ('GET', 200, payload, {'id': 123}),
            ('POST', 201, payload, {'id': 123}),
            ('GET', 404, b'', None),
            ('POST', 404, b'', 'transport_error'),
            ('GET', 302, b'', 'transport_error'),
            ('POST', 302, b'', 'transport_error'),
            ('GET', 201, payload, 'transport_error'),
            ('POST', 200, payload, 'transport_error'),
            ('GET', 200, payload.ljust(1024 * 1024 + 1), 'transport_error'),
        ):
            with self.subTest(method=method, status=status, size=len(data)):
                raw = (f'HTTP/1.1 {status} Test\r\nContent-Length: {len(data)}\r\n'
                       'Location: https://elsewhere.invalid/\r\n\r\n').encode() + data
                socket = mock.Mock()
                socket.makefile.return_value = io.BytesIO(raw)
                response = http.client.HTTPResponse(socket, method=method)
                response.begin()
                with mock.patch.dict(os.environ, https_proxy='http://proxy.invalid:8080', no_proxy=''), \
                        mock.patch.object(http.client, 'HTTPSConnection') as connection:
                    connection.return_value.getresponse.return_value = response
                    body = None if method == 'GET' else {'head': 'test'}
                    if expected == 'transport_error':
                        with self.assertRaises(pub.Refused) as refusal:
                            pub.api('test_token', '/test', body)
                        self.assertEqual(refusal.exception.reason, expected)
                    else:
                        self.assertEqual(pub.api('test_token', '/test', body), expected)
                self.assertEqual(connection.call_count, 1)
                self.assertEqual(connection.call_args.args, ('api.github.com',))
                sent = connection.return_value.request
                self.assertEqual(sent.call_count, 1)
                self.assertEqual(sent.call_args.args[:2], (method, '/test'))
                self.assertEqual(sent.call_args.args[3]['Authorization'], 'Bearer test_token')

    def test_go_failure_cannot_be_overridden_by_later_passes_and_zero_exit(self):
        passes = b'{"Action":"pass","Test":"TestOther"}\n{"Action":"pass"}\n'
        for failure in (b'{"Action":"fail","Test":"TestOne"}', b'{"Action":"fail"}',
                        b'{"Action":"build-fail"}', b'{"Action":"fail","Action":"pass"}'):
            with self.subTest(failure=failure), mock.patch.object(
                    pub, 'sandbox', return_value=(0, failure + b'\n' + passes, b'')):
                with self.assertRaises(pub.Refused) as refusal:
                    pub.integrate({})
                self.assertEqual(refusal.exception.reason, 'integration_failed')

    def test_oracle_cancellation_allows_cleanup_then_reaps(self):
        def wait(timeout):
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            self.assertEqual(timeout, 60)  # The repeated stop must not interrupt cleanup.
            return 3

        with mock.patch.object(subprocess, 'Popen') as spawn:
            child = spawn.return_value
            child.wait.side_effect = wait
            child.poll.return_value = None
            with self.assertRaises(pub.Refused) as refusal:
                pub.oracle_verdict('bundle', 'suite', 'base', 'candidate')
            self.assertEqual(refusal.exception.reason, 'interrupted')
            self.assertTrue(spawn.call_args.kwargs['start_new_session'])
            self.assertEqual(child.method_calls[-2:], [mock.call.terminate(), mock.call.wait(timeout=60)])
            child.kill.assert_not_called()

    def test_oracle_timeout_kills_only_after_cleanup_grace(self):
        with mock.patch.object(subprocess, 'Popen') as spawn:
            child = spawn.return_value
            child.poll.return_value = None
            child.wait.side_effect = [subprocess.TimeoutExpired('oracle', 1800),
                                      subprocess.TimeoutExpired('oracle', 60), -9]
            with self.assertRaises(pub.Refused) as refusal:
                pub.oracle_verdict('bundle', 'suite', 'base', 'candidate')
            self.assertEqual(refusal.exception.reason, 'oracle_timeout')
            self.assertEqual(child.method_calls[-4:], [mock.call.terminate(), mock.call.wait(timeout=60),
                                                      mock.call.kill(), mock.call.wait(timeout=5)])

    def test_oracle_stop_during_spawn_is_forwarded_after_start(self):
        child = mock.Mock()
        child.poll.return_value = None

        def spawn(*args, **kwargs):
            self.assertNotIn(signal.SIGTERM, signal.pthread_sigmask(signal.SIG_BLOCK, []))
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
            return child

        previous = signal.signal(signal.SIGTERM, pub.interrupted)
        self.addCleanup(signal.signal, signal.SIGTERM, previous)
        with mock.patch.object(subprocess, 'Popen', side_effect=spawn), self.assertRaises(pub.Refused) as refusal:
            pub.oracle_verdict('bundle', 'suite', 'base', 'candidate')
        self.assertEqual(refusal.exception.reason, 'interrupted')
        self.assertIs(signal.getsignal(signal.SIGTERM), pub.interrupted)
        child.terminate.assert_called_once_with()
        child.wait.assert_called_once_with(timeout=60)

    def test_scanner_must_report_every_byte(self):
        log = b'10:00AM INF scanned ~2 bytes (2 bytes) in 1ms\n10:00AM INF no leaks found\n'
        with mock.patch.object(pub, 'sandbox', return_value=(0, b'[]\n', log)):
            with self.assertRaises(pub.Refused) as refusal:
                pub.scan([b'abc'])
        self.assertEqual(refusal.exception.reason, 'scanner_failed')


class ScannerTests(Fixture):
    def test_timeout_failure_empty_skipped_or_malformed_scan(self):
        sha = self.commit('fixture')
        for output in (pub.Refused('scanner_timeout'), (1, b'', b''), (0, b'', b''),
                       (0, b'[]\n', b'WARN skipped'), (0, b'garbage', b'')):
            def sandbox(files, image, script, gate):
                if gate == 'bundle':
                    return self.bundle_sandbox(files, image, script, gate)
                self.assertEqual(gate, 'scanner')
                if isinstance(output, Exception):
                    raise output
                return output

            with mock.patch.object(pub, 'sandbox', side_effect=sandbox):
                self.refused('scanner_timeout' if isinstance(output, Exception) else 'scanner_failed', sha)


@unittest.skipUnless(os.getenv('CATALOG_PUBLISHER_DOCKER') == '1', 'opt-in Docker canaries')
class DockerCanaries(Fixture):
    def test_clean_control_offline(self):
        result = self.run_publisher(self.commit('fixture'), publish=False)
        self.assertEqual((result['reason'], result['state']), ('pass', 'checked'), result)
        self.token.assert_not_called()
        self.api.assert_not_called()

    def test_large_historical_blob_refused_before_host_git(self):
        canary = self.repo / 'synthetic-canary.txt'
        canary.write_text('a' * (pub.TEXT_LIMIT + 1))
        one = self.commit('added')
        canary.unlink()
        two = self.commit('deleted')
        with mock.patch.object(pub, 'git') as git:
            self.refused('invalid_bundle', one, two)
            git.assert_not_called()

    def test_empty_commit_message_only(self):
        self.refused('secret_found', self.commit('fixture'), self.commit(FAKE))

    def test_deleted_before_tip(self):
        canary = self.repo / 'synthetic-canary.txt'
        canary.write_text(FAKE + '\n')
        one = self.commit('added')
        canary.unlink()
        self.refused('secret_found', one, self.commit('deleted'))

    def test_inline_suppression_is_ignored(self):
        (self.repo / 'main.go').write_text(MAIN + '// ' + FAKE + ' gitleaks:allow\n')
        self.refused('secret_found', self.commit('suppression'))

    def test_no_tests_is_not_a_pass(self):
        (self.repo / 'main_test.go').write_text('package main\n')
        self.refused('integration_failed', self.commit('no tests'))

    def test_integration_failure(self):
        (self.repo / 'main_test.go').write_text(TEST.replace('{}', '{ t.Fail() }'))
        self.refused('integration_failed', self.commit('broken'))
