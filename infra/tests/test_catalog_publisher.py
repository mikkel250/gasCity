"""Synthetic publisher canaries. No real GitHub transport or account access."""
import base64
from contextlib import redirect_stdout
import dataclasses
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
with mock.patch.object(sys, 'path', [str(ROOT / 'infra'), *sys.path]):
    from publisher import catalog as pub

MAIN = 'package main\n\nimport "fmt"\n\nfunc main() { fmt.Println("synthetic") }\n'
TEST = 'package main\n\nimport "testing"\n\nfunc TestSynthetic(t *testing.T) {}\n'
FAKE = 'ghp_' + 'Y8xuVk2a9fZ0' * 3
# Shaped like a GitHub token, but made of words, which the publisher's opaque-string rule allows.
WORDY_TOKEN = 'ghp_' + 'catalogRecordsReaderServiceProductio'
REAL_SANDBOX = pub.sandbox


def synthetic(label):
    """Hex digits that only look secret. Derived at run time, so the repository's own scan stays clean;
    fixed, so the opaque-string rule judges the same value in every run."""
    return hashlib.sha256(f'publisher test: {label}'.encode()).hexdigest()


def synthetic_token(label):
    """32 fixed base62 characters, shaped like an unlabelled API token."""
    digest = hashlib.sha512(f'publisher test: {label}'.encode()).digest()
    return re.sub('[+/=]', '', base64.b64encode(digest).decode())[:32]


class Fixture(unittest.TestCase):
    TARGET = pub.REHEARSAL

    def seed(self):
        (self.repo / 'README.md').write_text('Rehearsal\n')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.git('init', '-q', '-b', 'main', '--object-format=sha1')
        self.seed()
        self.base = self.commit('seed')
        # The fixed targets, with a local repository standing in for one of them.
        self.target = dataclasses.replace(self.TARGET, base=self.base, fork_id=pub.REHEARSAL.fork_id)
        self.enterContext(mock.patch.dict(pub.TARGETS, {self.base: self.target}, clear=True))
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
        # The fork's branch rules as GitHub reports them: no update or deletion, creation allowed, no bypass.
        self.rules = [dict(type=kind, ruleset_source_type='Repository', ruleset_source=self.target.fork, ruleset_id=7)
                      for kind in ('update', 'deletion')]
        self.rulesets = {7: dict(id=7, enforcement='active', target='branch', source_type='Repository',
                                 source=self.target.fork, bypass_actors=[], current_user_can_bypass='never')}
        self.ruleset_checks = []  # For each read of the branch rules: did the branch exist yet?
        self.parent = self.target.upstream_id
        self.upstream_id = self.target.upstream_id
        self.fork_id = self.target.fork_id
        self.upstream = self.base
        self.pr_error = False
        self.drift_during_post = False
        self.wrong_head = False
        self.pr_readback = {}
        self.listed = None  # What GitHub lists as the PRs of a branch; by default, the PRs this test opened.
        self.existing = False
        self.race = False
        self.wrong_ref = False
        self.enterContext(mock.patch.object(pub, 'fork_url', return_value=str(self.fork)))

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
        upstream, fork = f'/repos/{self.target.upstream}', f'/repos/{self.target.fork}'
        if path in (upstream, fork):
            is_fork = path == fork
            return dict(id=self.fork_id if is_fork else self.upstream_id,
                        full_name=self.target.fork if is_fork else self.target.upstream, default_branch='main',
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
        if path.startswith(fork + '/rules/branches/'):
            branch = path.removeprefix(fork + '/rules/branches/').removesuffix('?per_page=100')
            self.ruleset_checks.append('refs/heads/' + branch in self.fork_refs())
            return self.rules(len(self.ruleset_checks)) if callable(self.rules) else self.rules
        if path.startswith(fork + '/rulesets/'):
            return self.rulesets.get(int(path.removeprefix(fork + '/rulesets/')))
        if path.startswith(upstream + '/pulls?'):
            head = path.removeprefix(upstream + '/pulls?head=').removesuffix('&state=all&per_page=100')
            self.assertRegex(head, rf'^{pub.ACTOR}:[A-Za-z0-9-]+$')
            opened = [dict(number=42) for post in self.posts if post['head'] == head]
            return opened if self.listed is None else self.listed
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
            return dict(number=42, title=self.posts[0].get('title'), body=self.posts[0].get('body'),
                        state='open', merged=False, auto_merge=None, maintainer_can_modify=False,
                        user=self.account, base=dict(ref='main', sha=self.base, repo=dict(id=self.target.upstream_id)),
                        head=dict(ref=branch, sha=self.base if self.wrong_head else head,
                                  repo=dict(id=self.target.fork_id))) | self.pr_readback
        self.fail('unexpected API request')

    def run_publisher(self, *approved, publish=True, base=None, candidate=None, digest=None, suite_digest=None,
                      expect_base_pass=False, exit_code=None):
        self.git('bundle', 'create', '--version=2', self.bundle, 'HEAD')
        digest = digest or hashlib.sha256(self.bundle.read_bytes()).hexdigest()
        suite_digest = suite_digest or hashlib.sha256(self.suite.read_bytes()).hexdigest()
        args = ['--bundle-sha256', digest, '--suite-sha256', suite_digest, str(self.bundle), str(self.suite), base or self.base,
                candidate or approved[-1]]
        for sha in approved:
            args.extend(['--approved', sha])
        if publish:
            args.append('--publish')
        if expect_base_pass:
            args.append('--expect-base-pass')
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
        self.scan = self.enterContext(mock.patch.object(pub, 'scan', return_value=1))
        self.integrate = self.enterContext(mock.patch.object(pub, 'integrate'))
        self.oracle = self.enterContext(mock.patch.object(pub, 'oracle_verdict', side_effect=self.verdict))

    def verdict(self, bundle, suite, base, candidate, suite_sha256, expect_base_pass):
        self.assertNotEqual(bundle, self.bundle)
        return dict(reason='pass', base=base, candidate=candidate, tree=self.git('rev-parse', 'HEAD^{tree}'),
                    passed=1, total=1, suite_sha256=suite_sha256, expect_base_pass=expect_base_pass)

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
        self.assertEqual(self.api.call_args_list[-1].args[1], f'/repos/{self.target.upstream}/pulls/42')
        self.assertEqual(self.integrate.call_args.args[0]['main.go'], MAIN.encode())
        inputs = self.scan.call_args.args[0]
        self.assertIn(b'main.go', inputs)
        self.assertIn(MAIN.encode(), inputs)
        for sha in (one, two):
            self.assertIn((self.git('cat-file', 'commit', sha)+'\n').encode(), inputs)
        trees = {self.git('rev-parse', sha + '^{tree}') for sha in (one, two)}
        self.assertEqual(self.scan.call_args.args[1], {sha.encode() for sha in (self.base, one, two, *trees)})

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
        many = b''.join(b'%040x blob 1\nx\n' % i for i in range(pub.MAX_OBJECTS + 1))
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

    def test_file_of_exactly_the_size_limit_is_accepted(self):
        (self.repo / 'main.go').write_text(MAIN + '//' + 'x' * (pub.TEXT_LIMIT - len(MAIN) - 3) + '\n')
        self.assertEqual((self.repo / 'main.go').stat().st_size, pub.TEXT_LIMIT)
        result = self.run_publisher(self.commit('fixture'), publish=False)
        self.assertEqual((result['reason'], result['state']), ('pass', 'checked'), result)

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
        digest = hashlib.sha256(self.suite.read_bytes()).hexdigest()
        for overrides in (dict(reason='exported'), dict(tree='1'*40), dict(candidate='1'*40), dict(total=0, passed=0),
                          dict(suite_sha256='1'*64), dict(suite_sha256=None),
                          dict(expect_base_pass=True), dict(expect_base_pass=None)):
            with self.subTest(overrides=overrides):
                self.oracle.return_value = dict(self.verdict(None, self.suite, self.base, sha, digest, False), **overrides)
                self.refused('oracle_failed', sha)
        # The operator's flag must match in the other direction too.
        self.oracle.return_value = self.verdict(None, self.suite, self.base, sha, digest, False)
        result = self.run_publisher(sha, publish=False, expect_base_pass=True)
        self.assertEqual(result['reason'], 'oracle_failed')

    def test_operator_suite_digest_and_flag_reach_oracle_and_receipt(self):
        sha = self.commit('fixture')
        for flag in (False, True):
            with self.subTest(flag=flag):
                result = self.run_publisher(sha, publish=False, suite_digest='2'*64, expect_base_pass=flag)
                self.assertEqual(self.oracle.call_args.args[-2:], ('2'*64, flag))
                self.assertEqual((result['reason'], result['suite_sha256'], result['expect_base_pass']),
                                 ('pass', '2'*64, flag))

    def test_suite_digest_is_required(self):
        result = pub.run(['--bundle-sha256', '1'*64, '--approved', '1'*40, 'bundle', 'suite', self.base, '1'*40])
        self.assertEqual((result['reason'], result['state']), ('invalid_arguments', 'not_published'))

    def test_wrong_account_parent_drift_or_existing_ref(self):
        sha = self.commit('fixture')
        for attr, value, reason in [('account', dict(login=pub.ACTOR, id=1), 'wrong_actor'),
                                    ('parent', 1, 'wrong_repository'), ('upstream', sha, 'base_drift'),
                                    ('existing', True, 'branch_exists')]:
            with mock.patch.object(self, attr, value):
                self.refused(reason, sha, remote=True)

    def test_wrong_repository_ids_refused_before_publication(self):
        sha = self.commit('fixture')
        for field in ('upstream_id', 'fork_id'):
            with self.subTest(field=field), mock.patch.object(self, field, 1):
                self.refused('wrong_repository', sha, remote=True)

    def test_create_only_lease_protects_racing_writer(self):
        self.race = True
        result = self.run_publisher(self.commit('fixture'))
        self.assertEqual((result['reason'], result['state']), ('push_failed', 'push_unconfirmed'))
        self.assertIn(f"{self.base} refs/heads/{result['branch']}", self.fork_refs())
        self.assertFalse(self.posts)

    def test_aborted_push_preserves_partial_receipt(self):
        sha = self.commit('fixture')
        for error, reason in ((subprocess.TimeoutExpired('git', 45), 'transport_error'),
                              (pub.Refused('interrupted'), 'interrupted')):
            with self.subTest(reason=reason), mock.patch.object(pub, 'run_push', side_effect=error):
                result = self.run_publisher(sha)
                self.assertEqual((result['state'], result['reason']), ('push_unconfirmed', reason))
                self.assertEqual(result['candidate'], sha)
                self.assertTrue(result['branch'].startswith('synthetic-'))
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

    def test_pr_lifecycle_readback_refuses_certification(self):
        sha = self.commit('fixture')
        for field, value in [('state', 'closed'), ('merged', True),
                             ('auto_merge', {}), ('maintainer_can_modify', True)]:
            with self.subTest(field=field), mock.patch.object(self, 'pr_readback', {field: value}):
                self.posts.clear()
                result = self.run_publisher(sha)
                self.assertEqual((result['state'], result['reason'], result['number']),
                                 ('pr_unconfirmed', 'pr_mismatch', 42))
                self.assertEqual(len(self.posts), 1)

    def test_uncertain_sandbox_cleanup_reports_exact_helper_without_publication(self):
        sha = self.commit('fixture')
        real_run = subprocess.run
        absent = subprocess.CompletedProcess([], 1, stderr=b'No such container')
        previous = signal.signal(signal.SIGTERM, pub.interrupted)
        self.addCleanup(signal.signal, signal.SIGTERM, previous)
        for create, cleanup in [('timeout', absent), ('ok', 'timeout'), ('ok', 'stop')]:
            with self.subTest(create=create, cleanup=cleanup):
                calls = []

                def docker_or_run(command, *args, **kwargs):
                    if command[0] != 'docker':
                        return real_run(command, *args, **kwargs)
                    calls.append(command)
                    outcome = create if command[1] == 'create' else cleanup
                    if outcome == 'stop':
                        signal.raise_signal(signal.SIGTERM)
                    if outcome in ('timeout', 'stop'):
                        raise subprocess.TimeoutExpired(command, 15)
                    return subprocess.CompletedProcess(command, 0) if outcome == 'ok' else outcome

                with (mock.patch.object(subprocess, 'run', side_effect=docker_or_run),
                      mock.patch.object(pub, 'sandbox', new=REAL_SANDBOX),
                      mock.patch.object(pub, 'bounded_output', side_effect=pub.Refused('bundle_failed'))):
                    result = self.run_publisher(sha)
                name = calls[0][calls[0].index('--name') + 1]
                self.assertEqual(calls[-1], ['docker', 'rm', '-f', name])
                self.assertEqual((result['reason'], result['state'], result.get('helper')),
                                 ('cleanup_failed', 'not_published', name))
                self.token.assert_not_called()
                self.api.assert_not_called()


class CatalogFixture(Fixture):
    """A five-bead factory batch on a local stand-in for the Catalog pilot, with the operator's records."""
    TARGET = pub.CATALOG

    def seed(self):
        (self.repo / 'go.mod').write_text('module catalog\n\ngo 1.23\n')
        (self.repo / 'main.go').write_text(MAIN)
        (self.repo / 'main_test.go').write_text(TEST)

    def setUp(self):
        super().setUp()
        self.plan = dict(schema=2, status='ready', base_commit=self.base, beads=[
            dict(id=f'B{n}', files=[dict(path=f'b{n}.go', action='create')], test_files=[f'b{n}_test.go'])
            for n in range(1, 6)])
        self.commits = []
        for n in range(1, 6):
            (self.repo / f'b{n}_test.go').write_text(TEST.replace('Synthetic', f'B{n}'))
            self.commits.append(dict(bead=f'B{n}', stage='red', commit=self.commit(f'B{n} tests')))
            (self.repo / f'b{n}.go').write_text(f'package main\n\nvar b{n} = {n}\n')
            self.commits.append(dict(bead=f'B{n}', stage='green', commit=self.commit(f'B{n} code')))

    def run_batch(self, *extra, plan=None, chain=None, verdict=None, omit=(), run_id='run-1', publish=False,
                  suite_digest=None):
        """Run the publisher on the fixture batch. `chain` and `verdict` override fields of the operator's files."""
        self.git('bundle', 'create', '--version=2', self.bundle, 'HEAD')
        digest = hashlib.sha256(self.bundle.read_bytes()).hexdigest()
        raw_plan = json.dumps(self.plan if plan is None else plan).encode()
        plan_digest = hashlib.sha256(raw_plan).hexdigest()
        candidate = self.git('rev-parse', 'HEAD')
        chain = dict(schema=1, base=self.base, plan_sha256=plan_digest, profile='catalog-batch-v1',
                     config_sha256='c' * 64, commits=self.commits) | (chain or {})
        verdict = dict(schema=1, reason='pass', base=self.base, candidate=candidate, plan_sha256=plan_digest,
                       bundle_sha256=digest, tree=self.git('rev-parse', 'HEAD^{tree}'), judged=len(self.commits),
                       commits=[entry | dict(check=entry['stage'] + ':pass', seed=1) for entry in self.commits],
                       ) | (verdict or {})
        options = {'--plan-sha256': plan_digest, '--run-id': run_id}
        for option, content in (('--plan', raw_plan), ('--chain', json.dumps(chain).encode()),
                                ('--lineage', json.dumps(verdict).encode())):
            path = self.root / (option[2:] + '.json')
            path.write_bytes(content)
            options[option] = str(path)
        args = ['--bundle-sha256', digest,
                '--suite-sha256', suite_digest or hashlib.sha256(self.suite.read_bytes()).hexdigest()]
        for option, value in options.items():
            if option not in omit:
                args.extend([option, value])
        result = pub.run([*args, *extra, *(['--publish'] if publish else []),
                          str(self.bundle), str(self.suite), self.base, candidate])
        self.assertNotIn(str(self.root), json.dumps(result))
        return result


class CatalogTests(CatalogFixture):
    def setUp(self):
        super().setUp()
        self.sandbox = self.enterContext(mock.patch.object(pub, 'sandbox', side_effect=self.bundle_sandbox))
        self.scan = self.enterContext(mock.patch.object(pub, 'scan', return_value=1))
        self.integrate = self.enterContext(mock.patch.object(pub, 'integrate'))
        self.oracle = self.enterContext(mock.patch.object(
            pub, 'oracle_verdict', side_effect=lambda *args: PublisherTests.verdict(self, *args)))

    def refused_batch(self, reason, *extra, **kwargs):
        result = self.run_batch(*extra, **kwargs)
        self.assertEqual((result['reason'], result['state']), (reason, 'not_published'), result)
        self.token.assert_not_called()
        self.api.assert_not_called()
        self.oracle.assert_not_called()

    def test_checked_batch_reports_the_operators_chain_and_plan(self):
        result = self.run_batch()
        self.assertEqual((result['reason'], result['state']), ('pass', 'checked'), result)
        self.assertEqual(result['approved'], [entry['commit'] for entry in self.commits])
        self.assertEqual((result['run_id'], result['profile'], result['config_sha256']),
                         ('run-1', 'catalog-batch-v1', 'c' * 64))
        self.assertEqual(result['beads'], [
            dict(bead=red['bead'], red=red['commit'], green=green['commit'], risk='routine', flags=[])
            for red, green in zip(self.commits[::2], self.commits[1::2])])
        tip = self.integrate.call_args.args[0]
        self.assertEqual(set(tip), {'go.mod', 'main.go', 'main_test.go'}
                         | {f'b{n}{suffix}.go' for n in range(1, 6) for suffix in ('', '_test')})

    def test_catalog_needs_every_operator_input_and_no_approved_list(self):
        for option in ('--plan', '--plan-sha256', '--chain', '--run-id'):
            with self.subTest(option=option):
                self.refused_batch('invalid_arguments', omit=(option,))
        self.refused_batch('lineage_required', omit=('--lineage',))
        self.refused_batch('invalid_arguments', '--approved', self.commits[-1]['commit'])
        self.refused_batch('invalid_arguments', run_id='../run')
        self.sandbox.assert_not_called()

    def test_plan_must_match_its_digest_and_be_one_the_publisher_can_enforce(self):
        self.refused_batch('plan_mismatch', '--plan-sha256', '1' * 64)
        bead, *rest = self.plan['beads']

        def many(count):
            return [dict(path='b1.go'), *(dict(path=f'x{n}.go') for n in range(count - 1))]

        for name, change in (
                ('not ready', dict(status='blocked')), ('schema 1', dict(schema=1)), ('other base', dict(base_commit='1' * 40)),
                ('four beads', dict(beads=self.plan['beads'][:4])),
                ('nine beads', dict(beads=self.plan['beads'] + [dict(bead, id=f'X{n}', test_files=[f'x{n}_test.go'])
                                                              for n in range(4)])),
                ('duplicate bead', dict(beads=self.plan['beads'] + [bead])),
                ('nested path', dict(beads=[dict(bead, files=[dict(path='pkg/b1.go')]), *self.plan['beads'][1:]])),
                ('protected path', dict(beads=[dict(bead, files=[dict(path='go.mod')]), *self.plan['beads'][1:]])),
                ('test as implementation', dict(beads=[dict(bead, files=[dict(path='main_test.go')]),
                                                       *self.plan['beads'][1:]])),
                ('two test files', dict(beads=[dict(bead, test_files=['b1_test.go', 'x_test.go']),
                                               *self.plan['beads'][1:]])),
                ('seed test file', dict(beads=[dict(bead, test_files=['main_test.go']), *self.plan['beads'][1:]])),
                ('control test name', dict(beads=[dict(bead, test_files=[pub.CONTROL_TEST]),
                                                  *self.plan['beads'][1:]])),
                ('test file without the suffix', dict(beads=[dict(bead, test_files=['b1_checks.go']), *rest])),
                ('bead ID with other characters', dict(beads=[dict(bead, id='B1 | x'), *rest])),
                ('test file of another bead', dict(beads=[bead, dict(rest[0], test_files=['b1_test.go']), *rest[1:]])),
                ('no files', dict(beads=[dict(bead, files=[]), *rest])),
                ('file listed twice', dict(beads=[dict(bead, files=[dict(path='b1.go'), dict(path='b1.go')]), *rest])),
                ('one path too many', dict(beads=[dict(bead, files=many(pub.MAX_PATHS - 11)), *rest]))):
            with self.subTest(name=name):
                self.refused_batch('invalid_plan', plan=self.plan | change)
        self.sandbox.assert_not_called()
        # Three seed files, five test files and b2.go to b5.go leave room for twelve more paths.
        at_limit = self.plan | dict(beads=[dict(bead, files=many(pub.MAX_PATHS - 12)), *rest])
        self.assertEqual(self.run_batch(plan=at_limit)['reason'], 'pass')

    def test_plan_larger_than_the_limit_is_refused_whatever_its_digest(self):
        size = len(json.dumps(self.plan).encode())
        with mock.patch.object(pub, 'PLAN_LIMIT', size - 1):
            self.refused_batch('invalid_plan')
        self.sandbox.assert_not_called()
        with mock.patch.object(pub, 'PLAN_LIMIT', size):
            self.assertEqual(self.run_batch()['reason'], 'pass')

    def test_chain_or_verdict_larger_than_the_limit_is_refused(self):
        self.assertEqual(self.run_batch()['reason'], 'pass')
        chain, verdict = ((self.root / name).stat().st_size for name in ('chain.json', 'lineage.json'))
        self.assertLess(chain, verdict)
        for limit, reason in ((chain - 1, 'invalid_approval'), (verdict - 1, 'lineage_failed'), (verdict, 'pass')):
            with self.subTest(reason=reason), mock.patch.object(pub, 'RECORD_LIMIT', limit):
                self.assertEqual(self.run_batch()['reason'], reason)

    def test_real_catalog_plan_is_one_the_publisher_can_enforce(self):
        path = ROOT / 'infra/planner/catalog-batch-v2.json'
        args = mock.Mock(plan=path, plan_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        plan = pub.accepted_plan(args, pub.CATALOG)
        self.assertEqual(plan.beads, [f'C{n}' for n in range(1, 7)])
        self.assertEqual(plan.scope.frozen, {'go.mod', 'main_test.go'})
        self.assertEqual(plan.scope.required, pub.CATALOG.seed_files | {f'catalog_c{n}_test.go' for n in range(1, 7)})
        # The flags the planner's own checks give this plan.
        linked = ['public-interface', 'shared-files']
        self.assertEqual({bead: risk['flags'] for bead, risk in plan.risks.items()}, {
            'C1': ['multiple-files', *linked], 'C2': linked, 'C3': linked,
            'C4': ['shared-files'], 'C5': ['shared-files'], 'C6': ['shared-files']})
        self.assertEqual({risk['tier'] for risk in plan.risks.values()}, {'complex'})

    def test_risk_flags_follow_the_plans_links(self):
        first, second, *rest = self.plan['beads']
        function = dict(package='.', declaration='func readRecord() error')
        # The planner names a method by its receiver: `recordReader.Next`.
        method = dict(package='.', declaration='func (r *recordReader) Next() (string, error)')
        for name, produced, link, flags in (
                ('consumed', function, dict(consumes=[dict(function) | {'from': 'B1'}]), ['public-interface']),
                ('symbol read', function, dict(reads=[dict(path='b1.go', symbols=['readRecord'])]),
                 ['public-interface']),
                ('method read', method, dict(reads=[dict(path='b1.go', symbols=['recordReader.Next'])]),
                 ['public-interface']),
                ('another symbol read', function, dict(reads=[dict(path='b1.go', symbols=['Record'])]), []),
                ('another method read', method, dict(reads=[dict(path='b1.go', symbols=['recordReader.Close'])]), []),
                ('file read', function, dict(reads=[dict(path='b1.go', symbols=[])]), []),
                ('shared file', function, dict(files=[dict(path='b1.go', action='modify')]), ['shared-files'])):
            with self.subTest(name=name):
                plan = self.plan | dict(beads=[first | dict(produces=[produced]), second | link, *rest])
                raw = json.dumps(plan).encode()
                (self.root / 'plan.json').write_bytes(raw)
                args = mock.Mock(plan=self.root / 'plan.json', plan_sha256=hashlib.sha256(raw).hexdigest())
                risks = pub.accepted_plan(args, self.target).risks
                self.assertEqual(risks['B1']['flags'], flags)
                self.assertEqual(risks['B3'], dict(tier='routine', flags=[]))

    def test_approved_chain_is_checked_and_never_inferred(self):
        swapped = [self.commits[1], self.commits[0], *self.commits[2:]]
        relabelled = [dict(self.commits[0], bead='B2'), dict(self.commits[1], bead='B2'), *self.commits[2:]]
        for name, change in (
                ('other plan', dict(plan_sha256='1' * 64)), ('other base', dict(base='1' * 40)),
                ('schema', dict(schema=2)), ('profile', dict(profile='../x')), ('config hash', dict(config_sha256='c' * 63)),
                ('extra key', dict(note='x')), ('missing bead', dict(commits=self.commits[:-2])),
                ('green first', dict(commits=swapped)), ('bead twice', dict(commits=relabelled)),
                ('extra entry key', dict(commits=[dict(self.commits[0], note='x'), *self.commits[1:]])),
                ('short SHA', dict(commits=[dict(self.commits[0], commit='abc'), *self.commits[1:]]))):
            with self.subTest(name=name):
                self.refused_batch('invalid_approval', chain=change)
        self.sandbox.assert_not_called()
        # A well-formed chain that is not the bundle's history is refused by the import, as before.
        wrong = [dict(self.commits[0], commit=self.commits[1]['commit']),
                 dict(self.commits[1], commit=self.commits[0]['commit']), *self.commits[2:]]
        self.refused_batch('unapproved_history', chain=dict(commits=wrong))

    def test_lineage_verdict_must_pass_for_this_bundle_plan_and_commits(self):
        for name, change in (('failed', dict(reason='red_failed')), ('schema', dict(schema=2)),
                             ('no commits', dict(commits=None))):
            with self.subTest(name=name):
                self.refused_batch('lineage_failed', verdict=change)
        other = [dict(self.commits[0], stage='green'), *self.commits[1:]]
        for name, change in (('candidate', dict(candidate='1' * 40)), ('base', dict(base='1' * 40)),
                             ('plan', dict(plan_sha256='1' * 64)), ('bundle', dict(bundle_sha256='1' * 64)),
                             ('tree', dict(tree='1' * 40)), ('commits', dict(commits=other)),
                             ('fewer commits', dict(commits=self.commits[:-1]))):
            with self.subTest(name=name):
                self.refused_batch('lineage_mismatch', verdict=change)
        self.scan.assert_not_called()

    def test_trees_hold_only_planned_files_and_leave_unowned_seed_files_alone(self):
        def amend(path, text, reason):
            with self.subTest(path=path):
                saved = self.git('rev-parse', 'HEAD')
                (self.repo / path).write_text(text)
                self.commits[-1]['commit'] = self.commit('amended')
                self.git('reset', '-q', '--soft', saved)  # Keep one commit per entry: fold the change into the tip.
                self.git('commit', '-q', '--amend', '--no-edit')
                self.commits[-1]['commit'] = self.git('rev-parse', 'HEAD')
                self.refused_batch(reason)
                self.git('reset', '-q', '--hard', saved)
                self.commits[-1]['commit'] = saved

        amend('notes.txt', 'outside the plan\n', 'unsupported_tree')
        amend('go.mod', 'module other\n\ngo 1.23\n', 'unsupported_tree')
        amend('main_test.go', TEST.replace('Synthetic', 'Rewritten'), 'unsupported_tree')
        self.scan.assert_not_called()

    def test_tip_needs_every_beads_test_file(self):
        # The last bead's commits never add its test file; the plan still names it.
        self.git('reset', '-q', '--hard', self.commits[7]['commit'])
        self.commits[8:] = []
        for stage in ('red', 'green'):
            (self.repo / 'b5.go').write_text(f'package main\n\nvar b5 = "{stage}"\n')
            self.commits.append(dict(bead='B5', stage=stage, commit=self.commit(f'B5 {stage}')))
        self.refused_batch('incomplete_fixture')
        self.scan.assert_not_called()

    def test_suite_is_passed_by_path_and_never_opened(self):
        # A held-out suite: only the oracle reads it. Here nothing may.
        self.suite.chmod(0)
        digest = 'd' * 64
        with mock.patch.object(pub, 'open_regular', wraps=pub.open_regular) as opened:
            result = self.run_batch(suite_digest=digest)
        self.assertEqual((result['reason'], result['state'], result['suite_sha256']), ('pass', 'checked', digest), result)
        self.assertEqual(self.oracle.call_args.args[1:5:3], (self.suite, digest))
        self.assertNotIn(self.suite, [call.args[0] for call in opened.call_args_list])
        self.assertNotIn('synthetic', json.dumps(result))

    def test_published_batch_checks_the_ruleset_twice_and_describes_the_run(self):
        result = self.run_batch(publish=True)
        self.assertEqual((result['reason'], result['state']), ('pass', 'open_pr'), result)
        self.assertTrue(result['branch'].startswith('catalog-batch-'))
        self.assertEqual(self.ruleset_checks, [False, True])  # Before the push, then before the PR.
        (post,) = self.posts
        self.assertEqual(post['title'], 'Catalog batch run-1')
        body = post['body']
        for value in ('run-1', 'catalog-batch-v1', 'c' * 64, result['plan_sha256'], self.base, result['candidate'],
                      '1 of 1 cases passed', '## Needs human review', *(entry['commit'] for entry in self.commits)):
            self.assertIn(value, body)
        self.assertIn(f"| B1 | `{self.commits[0]['commit']}` | `{self.commits[1]['commit']}` | routine | none |", body)
        for private in (str(self.root), str(Path.home()), tempfile.gettempdir(), 'test-token', 'suite'):
            self.assertNotIn(private, body)

    def test_pr_body_lists_risk_flags_as_review_items(self):
        result = dict(run_id='run-1', profile='p', config_sha256='c' * 64, plan_sha256='d' * 64, base='a' * 40,
                      candidate='b' * 40, oracle_passed=24, expect_base_pass=False, beads=[
                          dict(bead='B1', red='1' * 40, green='2' * 40, risk='complex', flags=['shared-files']),
                          dict(bead='B2', red='3' * 40, green='4' * 40, risk='routine', flags=[])])
        _, body = pub.pull_request(self.target, result)
        self.assertIn('| B1 | `' + '1' * 40 + '` | `' + '2' * 40 + '` | complex | shared-files |', body)
        self.assertIn('- B1: rated complex (shared-files).', body)
        self.assertNotIn('- B2:', body)
        self.assertIn('24 of 24 cases passed', body)
        # The owner must be told when the oracle count cannot tell the batch from the seed.
        waiver = '- The oracle ran with `--expect-base-pass`'
        self.assertNotIn(waiver, body)
        _, body = pub.pull_request(self.target, result | dict(expect_base_pass=True))
        review = body[body.index('## Needs human review'):]
        self.assertIn(waiver, review)

    def test_ruleset_that_cannot_be_verified_refuses_before_the_push(self):
        rule, ruleset, refs = self.rules[0], self.rulesets[7], self.fork_refs()
        full_page = [dict(self.rules[n % 2]) for n in range(100)]
        for name, rules, rulesets in (
                ('unreadable rules', None, None), ('no rules', [], None), ('not a list', dict(rules=self.rules), None),
                ('deletion allowed', self.rules[:1], None), ('update allowed', self.rules[1:], None),
                ('creation blocked', [*self.rules, dict(rule, type='creation')], None), ('full page', full_page, None),
                ('organisation rule', [dict(rule, ruleset_source_type='Organization'), self.rules[1]], None),
                ('another repository', [dict(rule, ruleset_source='someone/else'), self.rules[1]], None),
                ('ruleset ID is not a number', [dict(rule, ruleset_id='7/../8'), self.rules[1]], None),
                ('fork sync may update', [dict(rule, parameters=dict(update_allows_fetch_and_merge=True)),
                                          self.rules[1]], None),
                ('second ruleset unreadable', [rule, dict(self.rules[1], ruleset_id=8)], None),
                ('unreadable ruleset', None, {}), ('other ruleset', None, {7: dict(ruleset, id=8)}),
                ('not enforced', None, {7: dict(ruleset, enforcement='evaluate')}),
                ('disabled', None, {7: dict(ruleset, enforcement='disabled')}),
                ('tag ruleset', None, {7: dict(ruleset, target='tag')}),
                ('inherited', None, {7: dict(ruleset, source_type='Organization')}),
                ('bypass actor', None, {7: dict(ruleset, bypass_actors=[dict(actor_type='RepositoryRole')])}),
                ('bypass list hidden', None, {7: {k: v for k, v in ruleset.items() if k != 'bypass_actors'}}),
                ('publisher can bypass', None, {7: dict(ruleset, current_user_can_bypass='always')}),
                ('bypass status hidden', None, {7: {k: v for k, v in ruleset.items()
                                                    if k != 'current_user_can_bypass'}})):
            # A case changes either the branch rules or the rulesets behind them.
            with self.subTest(name=name), mock.patch.multiple(
                    self, rules=rules if rulesets is None else self.rules,
                    rulesets=self.rulesets if rulesets is None else rulesets, ruleset_checks=[]):
                result = self.run_batch(publish=True)
                self.assertEqual((result['reason'], result['state']), ('ruleset_unverified', 'not_published'), result)
                self.assertEqual((self.ruleset_checks, self.posts, self.fork_refs()), ([False], [], refs))
                self.assertNotIn('branch', result)
        # An ID that is text is refused even when a ruleset answers to it: it would be put into a request path.
        with mock.patch.multiple(self, rules=[dict(entry, ruleset_id='7') for entry in self.rules],
                                 rulesets={7: dict(ruleset, id='7')}, ruleset_checks=[]):
            result = self.run_batch(publish=True)
            self.assertEqual((result['reason'], result['state']), ('ruleset_unverified', 'not_published'), result)
            self.assertEqual(self.ruleset_checks, [False])

    def test_ruleset_accepts_an_update_rule_that_states_no_fork_sync(self):
        update, deletion = self.rules
        for parameters in (None, {}, dict(update_allows_fetch_and_merge=False)):
            with self.subTest(parameters=parameters):
                self.rules = [dict(update, parameters=parameters), deletion]
                pub.verify_ruleset('test-token', self.target, 'catalog-batch-example')

    def test_ruleset_is_verified_again_before_the_pr(self):
        good = self.rules
        self.rules = lambda check: good if check == 1 else good[:1]
        result = self.run_batch(publish=True)
        self.assertEqual((result['reason'], result['state']), ('ruleset_unverified', 'branch_created'), result)
        self.assertEqual((self.ruleset_checks, self.posts), ([False, True], []))
        self.assertIn('refs/heads/' + result['branch'], self.fork_refs())

    def test_second_run_of_a_batch_reports_the_first_runs_pr_and_writes_nothing(self):
        first = self.run_batch(publish=True)
        self.assertEqual((first['reason'], first['state']), ('pass', 'open_pr'), first)
        # The branch is named by the candidate, so any run of this batch looks for the same one.
        self.assertEqual(first['branch'], 'catalog-batch-' + first['candidate'])
        self.assertNotIn('existing', first)
        refs, self.ruleset_checks = self.fork_refs(), []
        self.api.reset_mock()
        with mock.patch.object(pub, 'run_push') as push:
            second = self.run_batch(publish=True)
        self.assertEqual(second, first | dict(existing=True))
        push.assert_not_called()
        self.assertEqual((len(self.posts), self.fork_refs(), self.ruleset_checks), (1, refs, [True]))
        self.assertFalse([call for call in self.api.call_args_list if call.args[2:] or call.kwargs])  # Reads only.

    def test_second_run_refuses_an_earlier_branch_or_pr_it_cannot_certify(self):
        candidate = self.git('rev-parse', 'HEAD')
        branch = 'refs/heads/catalog-batch-' + candidate
        closed = dict(pr_readback=dict(state='closed'))
        for name, sha, opened, changes, reason in (
                ('the earlier run opened no PR', candidate, False, {}, 'branch_exists'),
                ('the PR list is unreadable', candidate, True, dict(listed=dict(number=42)), 'pr_history_unverified'),
                ('the branch is another commit', self.base, True, {}, 'head_mismatch'),
                ('the PR was closed', candidate, True, closed, 'pr_mismatch'),
                ('the PR was merged', candidate, True, dict(pr_readback=dict(merged=True)), 'pr_mismatch'),
                ('the PR is on another commit', candidate, True, dict(wrong_head=True), 'pr_mismatch'),
                ('two PRs', candidate, True, dict(listed=[dict(number=42), dict(number=43)]), 'pr_mismatch'),
                ('the PR number is not a number', candidate, True, dict(listed=[dict(number='42')]), 'pr_mismatch'),
                ('the ruleset no longer holds', candidate, True, dict(rules=self.rules[:1]), 'ruleset_unverified'),
                ('main moved', candidate, True, dict(upstream=candidate), 'base_drift')):
            self.git('push', '-q', '--force', str(self.fork), f'{sha}:{branch}')
            refs = self.fork_refs()
            # As an earlier run left it: the PR it opened, if any.
            posts = [dict(head=f'{pub.ACTOR}:catalog-batch-{candidate}')] if opened else []
            with self.subTest(name=name), mock.patch.multiple(self, posts=list(posts), **changes), \
                    mock.patch.object(pub, 'run_push') as push:
                result = self.run_batch(publish=True)
                self.assertEqual((result['reason'], result['state']), (reason, 'not_published'), result)
                push.assert_not_called()
                self.assertEqual((self.posts, self.fork_refs()), (posts, refs))
                self.assertNotIn('url', result)
                # The receipt says the branch was there before this run, once the publisher has looked at it.
                self.assertIs(result.get('existing', False), reason in ('branch_exists', 'head_mismatch', 'pr_mismatch'))

    def test_published_batch_whose_branch_was_removed_is_never_published_again(self):
        first = self.run_batch(publish=True)
        self.assertEqual((first['reason'], first['state']), ('pass', 'open_pr'), first)
        self.git('--git-dir', self.fork, 'update-ref', '-d', 'refs/heads/' + first['branch'])
        refs = self.fork_refs()
        self.assertNotIn(first['branch'], refs)
        for name, listed, reason in (('one earlier PR', None, 'already_published'),
                                     ('two earlier PRs', [dict(number=42), dict(number=43)], 'already_published'),
                                     ('unreadable history', dict(number=42), 'pr_history_unverified')):
            with self.subTest(name=name), mock.patch.object(self, 'listed', listed), \
                    mock.patch.object(pub, 'run_push') as push:
                self.api.reset_mock()
                result = self.run_batch(publish=True)
                self.assertEqual((result['reason'], result['state']), (reason, 'not_published'), result)
                push.assert_not_called()
                self.assertEqual((len(self.posts), self.fork_refs()), (1, refs))
                self.assertFalse([call for call in self.api.call_args_list if call.args[2:] or call.kwargs])

    def test_second_run_must_describe_the_pr_that_exists(self):
        first = self.run_batch(publish=True)
        self.assertEqual((first['reason'], first['state']), ('pass', 'open_pr'), first)
        body = self.posts[0]['body']
        same, other = ('pass', 'open_pr'), ('provenance_mismatch', 'not_published')
        red, green = self.commits[0]['commit'], self.commits[1]['commit']
        for name, options, readback, expected in (
                ('CRLF newlines', {}, dict(body=body.replace('\n', '\r\n')), same),
                ('final newline dropped', {}, dict(body=body.strip()), same),
                ('text edited and added', {}, dict(body='Reviewed on Monday.\n\n' + body.replace(
                    'The owner reviews and merges.', 'Merging tomorrow.') + '\n## Summary by an app\n\n- New: b1.go\n'), same),
                ('another run ID', dict(run_id='run-2'), {}, other),
                ('another profile', dict(chain=dict(profile='catalog-batch-v2')), {}, other),
                ('another config', dict(chain=dict(config_sha256='d' * 64)), {}, other),
                ('base allowed to pass', dict(extra=['--expect-base-pass']), {}, other),
                ('title names another run', {}, dict(title='Catalog batch run-2'), other),
                ('a provenance line removed', {}, dict(body=body.replace('- Run: `run-1`\n', '')), other),
                ('a second run line', {}, dict(body=body + '- Run: `run-2`\n'), other),
                ('a bead row changed', {}, dict(body=body.replace(red, '1' * 40)), other),
                ('reformatted', {}, dict(body=body.replace('`', '').replace('- ', '*   ').replace(' | ', '  |')), same),
                *((f'{label} changed', {}, dict(body=re.sub(rf'(?m)^- {label}: .*$', f'- {label}: changed', body)),
                   other) for label in ('Plan SHA-256', 'Base', 'Candidate', 'Held-out oracle')),
                *((f'added {line!r}', {}, dict(body=f'{body}\n{line}\n'), other) for line in (
                    '-  Run: `run-2`', '* Run: run-2', '+ Run : run-2', '1. Run: run-2', '> - Run: run-2',
                    '- [x] Run: run-2', '  Run:run-2', '- `Run`: run-2', '- Run: run-2 | checked',
                    '- Run: `run-1`',  # The same line twice.
                    f'| B1 | {red} | {green} | routine | none |', f'B9|`{red}`|{green}|routine|none')),
                ('no body', {}, dict(body=None), other)):
            with self.subTest(name=name), mock.patch.object(self, 'pr_readback', readback), \
                    mock.patch.object(pub, 'run_push') as push:
                result = self.run_batch(*options.pop('extra', ()), publish=True, **options)
                self.assertEqual((result['reason'], result['state'], result['existing']), (*expected, True), result)
                self.assertEqual('url' in result, expected == same)
                push.assert_not_called()
                self.assertEqual(len(self.posts), 1)

    def test_operator_names_are_scanned_before_they_are_recorded(self):
        def scan(inputs, allowed):
            if any(pub.secret_rules.finding(data, allowed) for data in inputs):
                raise pub.Refused('secret_found')
            return len(inputs)

        self.scan.side_effect = scan
        self.assertEqual(self.run_batch()['reason'], 'pass')
        inputs = self.scan.call_args.args[0]
        for name in (b'run-1', b'catalog-batch-v1', b'B1', b'B5'):
            self.assertIn(name, inputs)
        self.oracle.reset_mock()
        secret = synthetic('operator metadata')[:40]
        for options in (dict(run_id=secret), dict(chain=dict(profile=secret))):
            with self.subTest(option=list(options)):
                result = self.run_batch(publish=True, **options)
                self.assertEqual((result['reason'], result['state']), ('secret_found', 'not_published'), result)
                self.assertNotIn(secret, json.dumps(result))
                self.oracle.assert_not_called()
                self.api.assert_not_called()
                self.token.assert_not_called()

    def test_unprovisioned_fork_refuses_publication_before_any_credential(self):
        self.assertEqual(pub.CATALOG.fork_id, 1516844442)
        with mock.patch.dict(pub.TARGETS, {self.base: dataclasses.replace(self.target, fork_id=None)}):
            self.refused_batch('fork_not_provisioned', publish=True)
        self.sandbox.assert_not_called()

    def test_batch_options_are_refused_on_the_rehearsal_target(self):
        options, tip = ('--plan', '--plan-sha256', '--chain', '--lineage', '--run-id'), self.commits[-1]['commit']
        with mock.patch.dict(pub.TARGETS, {self.base: dataclasses.replace(self.target, batch=False)}):
            self.refused_batch('invalid_arguments', '--approved', tip)
            for option in options:
                with self.subTest(option=option):
                    self.refused_batch('invalid_arguments', '--approved', tip,
                                       omit=[other for other in options if other != option])
            self.sandbox.assert_not_called()
            # With none of them the call passes the argument check; this batch is not the rehearsal's one commit.
            self.refused_batch('unapproved_history', '--approved', tip, omit=options)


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
            with mock.patch.object(pub, 'run_push', return_value=output) as git:
                pub.push(Path('repo'), token, pub.REHEARSAL, 'test', sha)
            env = git.call_args.kwargs['env']
            basic = base64.b64encode(f'{pub.ACTOR}:{fake}'.encode()).decode()
            self.assertEqual(env['GIT_CONFIG_VALUE_0'], 'Authorization: Basic ' + basic)
            self.assertEqual(env['GIT_CONFIG_KEY_0'], f'http.{pub.fork_url(pub.REHEARSAL)}.extraHeader')
            self.assertFalse({'GIT_TRACE', 'GITHUB_TOKEN', 'GH_TOKEN'}.intersection(env))
            self.assertNotIn(fake, str(git.call_args.args))
            self.assertNotIn(basic, str(git.call_args.args))

    def test_run_push_cleans_up_group_before_reaping_on_stop_or_timeout(self):
        previous = signal.getsignal(signal.SIGTERM)
        for when in ('spawn', 'communicate', 'timeout'):
            child = mock.Mock(pid=123, returncode=None)
            actions = []

            def stop():
                signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)

            def spawn(*args, **kwargs):
                self.assertTrue(kwargs['start_new_session'])
                if when == 'spawn':
                    stop()
                actions.append('spawned')
                return child

            def communicate(timeout):
                self.assertNotEqual(when, 'spawn')
                if when == 'communicate':
                    stop()
                raise subprocess.TimeoutExpired('git', timeout)

            def killpg(pid, sig):
                self.assertEqual((pid, sig), (child.pid, signal.SIGKILL))
                actions.append('killpg')
                stop()  # A repeated stop must not interrupt cleanup.
                raise ProcessLookupError

            child.communicate.side_effect = communicate
            child.wait.side_effect = lambda timeout: actions.append('wait')
            error = subprocess.TimeoutExpired if when == 'timeout' else pub.Refused
            with self.subTest(when=when), mock.patch.object(subprocess, 'Popen', side_effect=spawn), \
                    mock.patch.object(os, 'killpg', side_effect=killpg), \
                    mock.patch.object(time, 'monotonic', side_effect=[0, 0, 45]):
                with self.assertRaises(error) as refusal:
                    pub.run_push(Path('.'), ['git'], env={})
                if when != 'timeout':
                    self.assertEqual(refusal.exception.reason, 'interrupted')
                self.assertEqual(actions, ['spawned', 'killpg', 'wait'])
                child.stdout.close.assert_called_once()
                self.assertIs(signal.getsignal(signal.SIGTERM), previous)

    def test_run_push_never_signals_reaped_leader(self):
        for status, reason in ((0, None), (1, 'push_failed'), (0, 'interrupted')):
            with self.subTest(status=status, reason=reason), mock.patch.object(subprocess, 'Popen') as spawn, \
                    mock.patch.object(os, 'killpg') as killpg:
                child = spawn.return_value
                child.returncode = None

                def communicate(timeout):
                    if reason == 'interrupted':
                        signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
                    child.returncode = status
                    return b'result', None

                child.communicate.side_effect = communicate
                if reason:
                    with self.assertRaises(pub.Refused) as refusal:
                        pub.run_push(Path('.'), ['git'], env={})
                    self.assertEqual(refusal.exception.reason, reason)
                else:
                    self.assertEqual(pub.run_push(Path('.'), ['git'], env={}), b'result')
                killpg.assert_not_called()

    def test_run_push_timeout_stops_real_local_helper(self):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            command = ['/bin/sh', '-c', 'sleep 6 & echo $$ $! > started; wait']
            with self.assertRaises(subprocess.TimeoutExpired):
                pub.run_push(root, command, env=pub.git_env(root), timeout=0.5)
            group, helper = map(int, (root / 'started').read_text().split())
            self.assertNotEqual(group, os.getpgrp())
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                try:
                    os.killpg(group, 0)
                except ProcessLookupError:
                    return
                time.sleep(0.02)
            self.fail(f'push process group {group} with helper {helper} survived timeout')

    def test_github_api_transport_without_network(self):
        payload = b'{"id": 123}'
        for method, status, data, expected in (
            ('GET', 200, payload, {'id': 123}),
            ('POST', 201, payload, {'id': 123}),
            ('PUT', 200, payload, {'id': 123}),
            ('PATCH', 200, payload, {'id': 123}),
            ('PUT', 201, payload, 'transport_error'),
            ('PATCH', 422, payload, 'transport_error'),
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
                    options = {'method': method} if method in ('PUT', 'PATCH') else {}
                    if expected == 'transport_error':
                        with self.assertRaises(pub.Refused) as refusal:
                            pub.api('test_token', '/test', body, **options)
                        self.assertEqual(refusal.exception.reason, expected)
                    else:
                        self.assertEqual(pub.api('test_token', '/test', body, **options), expected)
                self.assertEqual(connection.call_count, 1)
                self.assertEqual(connection.call_args.args, ('api.github.com',))
                sent = connection.return_value.request
                self.assertEqual(sent.call_count, 1)
                self.assertEqual(sent.call_args.args[:2], (method, '/test'))
                self.assertEqual(sent.call_args.args[3]['Authorization'], 'Bearer test_token')

    @staticmethod
    def events(*tests, control=None, forged=False, flags=pub.TEST_FLAGS):
        """Event stream for one `go test -json` run. `forged`: the candidate printed its own passes and exited 0.
        `flags`: the set flags the control test reports, as Go quotes them."""
        lines = [dict(Action=action, Test=test) for test in tests for action in ('run', 'pass')]
        if control and not forged:
            name, nonce = control
            lines += [dict(Action='run', Test=name),
                      dict(Action='output', Test=name, Output=f'    x.go:5: {nonce} {flags}\n'),
                      dict(Action='fail', Test=name)]
        lines.append(dict(Action='fail' if control and not forged else 'pass'))
        return b''.join(json.dumps(line).encode() + b'\n' for line in lines)

    def integration(self, tip=None, control=None, statuses=(0, 1), tests=('TestOne', 'TestOther'), header=None):
        """Stand in for the integration sandbox. `tip` and `control` build each run's output from the control test."""
        def sandbox(files, image, script, gate):
            self.assertEqual((image, script, gate), (pub.IMAGE, pub.INTEGRATE, 'integration'))
            source = files['.control'].decode()
            name, nonce = re.search(r'func (\w+)\(', source)[1], re.search(r'Fatalf\("%s %q", "(\w+)", set\)', source)[1]
            self.assertNotIn(pub.CONTROL_TEST, files)
            first = self.events(*tests) if tip is None else tip(name, nonce)
            second = self.events(*tests, control=(name, nonce)) if control is None else control(name, nonce)
            line = b'%d %d %d %d\n' % (statuses[0], len(first), statuses[1], len(second))
            return 0, (line if header is None else header(first, second)) + first + second, b''
        return sandbox

    def integrate(self, listing=(0, b'main_test.go TestOne\nmain_test.go TestOther\n', b''), **kwargs):
        files = {'main.go': MAIN.encode(), 'main_test.go': TEST.encode(), 'go.mod': b'module catalog\n'}
        run = self.integration(**kwargs)
        with mock.patch.object(pub, 'sandbox', side_effect=lambda *args: listing if args[3] == 'list_tests'
                               else run(*args)) as sandbox:
            try:
                pub.integrate(files)
            except pub.Refused as refusal:
                return refusal.reason, sandbox
        return 'pass', sandbox

    def test_integrate_lists_every_test_file_separately_before_running_candidate(self):
        files = {'main.go': MAIN.encode(), 'main_test.go': TEST.encode(), 'extra_test.go': TEST.encode(),
                 'go.mod': b'module catalog\n'}
        listed = (0, b'extra_test.go TestOther\nmain_test.go TestOne\n', b'')
        run = self.integration()
        with mock.patch.object(pub, 'sandbox', side_effect=lambda *args: listed if args[3] == 'list_tests'
                               else run(*args)) as sandbox:
            pub.integrate(files)
        listing, integration = sandbox.call_args_list
        self.assertEqual(listing.args[0], {'main_test.go': TEST.encode(), 'extra_test.go': TEST.encode(),
                                          'list-tests.go': (ROOT / 'infra/publisher/list-tests.go').read_bytes()})
        self.assertEqual(listing.args[1:], (pub.IMAGE, pub.LIST_TESTS, 'list_tests'))
        self.assertEqual(integration.args[0].keys(), files.keys() | {'.control'})
        self.assertIn('gofmt -l ./*.go', pub.INTEGRATE)

    def test_integrate_refuses_invalid_test_list_before_execution(self):
        too_many = b''.join(b'main_test.go Test%d\n' % i for i in range(257))
        for status, names in ((1, b'main_test.go TestOne\n'), (0, b''), (0, b'main_test.go TestMain\n'),
                              (0, b'main_test.go TestOne\nmain_test.go TestOne\n'), (0, too_many),
                              (0, b'TestOne\n'), (0, b'main_test.go not a test\n'), (0, b'main_test.go Testing\n'),
                              (0, b'main_test.go TestOne/child\n'), (0, b'other_test.go TestOne\n'),
                              (0, b'main_test.go TestOne\nother_test.go TestTwo\n')):
            with self.subTest(names=names):
                reason, sandbox = self.integrate(listing=(status, names, b''))
                self.assertEqual(reason, 'integration_failed')
                sandbox.assert_called_once()

    def test_integrate_needs_a_listed_test_in_every_test_file(self):
        files = {'main_test.go': TEST.encode(), 'quiet_test.go': b'package main\n'}
        with mock.patch.object(pub, 'sandbox', return_value=(0, b'main_test.go TestOne\n', b'')) as sandbox:
            with self.assertRaises(pub.Refused) as refusal:
                pub.integrate(files)
        self.assertEqual(refusal.exception.reason, 'integration_failed')
        sandbox.assert_called_once()

    def test_integrate_requires_run_then_pass_for_every_listed_test(self):
        self.assertEqual(self.integrate()[0], 'pass')
        run = b'{"Action":"run","Test":"TestOne"}\n'
        passed = b'{"Action":"pass","Test":"TestOne"}\n'
        other = b'{"Action":"run","Test":"TestOther"}\n{"Action":"pass","Test":"TestOther"}\n'
        package = b'{"Action":"pass"}\n'
        complete = run + passed + other + package
        for events in (other + package, run + other + package, complete.replace(b'TestOne', b'TestUndeclared'),
                       passed + other + package, passed + run + other + package, run + passed + other,
                       b'not JSON\n' + complete, b'[]\n' + complete, b'{"Action":"fail","Action":"pass"}\n' + complete,
                       b'{"Action":"fail","Test":"TestOne"}\n' + complete, b'{"Action":"fail"}\n' + complete,
                       b'{"Action":"build-fail"}\n' + complete, b'{"Action":"skip","Test":"TestOne"}\n' + complete):
            with self.subTest(events=events):
                self.assertEqual(self.integrate(tip=lambda name, nonce: events)[0], 'integration_failed')
        self.assertEqual(self.integrate(statuses=(1, 1))[0], 'integration_failed')

    def test_integrate_refuses_forged_passes_because_the_control_test_must_fail(self):
        tests = ('TestOne', 'TestOther')
        # Audit F9: the candidate prints its own events and exits 0 in both runs.
        self.assertEqual(self.integrate(
            statuses=(0, 0), control=lambda name, nonce: self.events(*tests, control=(name, nonce), forged=True))[0],
            'integration_failed')
        for name, control in (
                ('forged stream, failing status', lambda name, nonce: self.events(*tests, control=(name, nonce), forged=True)),
                ('another nonce', lambda name, nonce: self.events(*tests, control=(name, 'f' * 32))),
                ('another test fails', lambda name, nonce: self.events(*tests, control=('TestOne', nonce))),
                ('control passes', lambda name, nonce: self.events(*tests, name)),
                ('control reports and never fails', lambda name, nonce: self.events(*tests, control=(name, nonce)).replace(
                    json.dumps(dict(Action='fail', Test=name)).encode() + b'\n', b'')),
                ('control skipped', lambda name, nonce: json.dumps(dict(Action='skip', Test=name)).encode() + b'\n'
                 + self.events(*tests, control=(name, nonce))),
                ('a listed test is missing', lambda name, nonce: self.events('TestOne', control=(name, nonce))),
                ('a listed test fails too', lambda name, nonce: b'{"Action":"fail","Test":"TestOther"}\n'
                 + self.events(*tests, control=(name, nonce))),
                ('build failure', lambda name, nonce: b'{"Action":"build-fail"}\n{"Action":"fail"}\n')):
            with self.subTest(name=name):
                self.assertEqual(self.integrate(control=control)[0], 'integration_failed')
        for status in (0, 2):
            with self.subTest(status=status):
                self.assertEqual(self.integrate(statuses=(0, status))[0], 'integration_failed')

    def test_integrate_refuses_a_test_binary_that_ran_with_flags_go_test_did_not_set(self):
        # The candidate gave its own binary a flag: its failing test never runs, it prints the passes itself
        # and the control test fails honestly. Both streams are otherwise what a clean batch produces.
        tests, ours = ('TestOne', 'TestOther'), pub.TEST_FLAGS
        self.assertEqual(ours, r'"test.count=1\ntest.paniconexit0=true\ntest.timeout=10s\ntest.v=test2json\n"')
        for name, flags in (('skip', ours.replace('test.timeout', r'test.skip=^TestOne$\ntest.timeout')),
                            ('run', ours.replace('test.timeout', r'test.run=^TestPublisherControl_\ntest.timeout')),
                            ('list', ours.replace('test.paniconexit0', r'test.list=x\ntest.paniconexit0')),
                            ('short', ours.replace('test.timeout', r'test.short=true\ntest.timeout')),
                            ('a flag set back to its default', ours.replace('test.timeout', r'test.skip=\ntest.timeout')),
                            ('first', r'"test.bench=x\n' + ours[1:]), ('last', ours[:-1] + r'test.vet=off\n"'),
                            ('another count', ours.replace('count=1', 'count=2')),
                            ('one missing', ours.replace(r'test.paniconexit0=true\n', '')),
                            ('none reported', '""'), ('not quoted', ours.strip('"')),
                            # The whole list as the value of one flag is quoted again, so it never matches.
                            ('the list inside a value', '"test.skip=' + ours.replace('\\', '\\\\').replace('"', '\\"') + r'\n"')):
            with self.subTest(name=name):
                self.assertEqual(self.integrate(
                    control=lambda name, nonce: self.events(*tests, control=(name, nonce), flags=flags))[0],
                    'integration_failed')
        # The report is the end of one output line of the control test, not text spread over several.
        split = lambda name, nonce: self.events(*tests, control=(name, nonce), flags=f'\n    x.go:6: {ours}')
        self.assertEqual(self.integrate(control=split)[0], 'integration_failed')
        source = pub.CONTROL % ('TestPublisherControl_x', 'nonce')
        self.assertIn('publisherFlag.Visit(', source)
        self.assertIn('t.Fatalf("%s %q", "nonce", set)', source)

    def test_integrate_refuses_output_that_does_not_match_the_run_sizes(self):
        for name, header in (('no header', lambda tip, control: b''),
                             ('short', lambda tip, control: b'0 %d 1 %d\n' % (len(tip), len(control) - 1)),
                             ('long', lambda tip, control: b'0 %d 1 %d\n' % (len(tip), len(control) + 1)),
                             ('signed', lambda tip, control: b'0 %d 1 +%d\n' % (len(tip), len(control))),
                             # The whole of both streams presented as the tip run.
                             ('one run', lambda tip, control: b'0 %d 1 0\n' % (len(tip) + len(control)))):
            with self.subTest(name=name):
                self.assertEqual(self.integrate(header=header)[0], 'integration_failed')

    def test_oracle_command_carries_digest_and_flag_only_when_given(self):
        for flag in (False, True):
            with self.subTest(flag=flag), mock.patch.object(subprocess, 'Popen') as spawn:
                spawn.return_value.wait.return_value = 1
                with self.assertRaises(pub.Refused):
                    pub.oracle_verdict('bundle', 'suite', 'base', 'candidate', 'digest', flag)
                command = spawn.call_args.args[0]
                self.assertEqual(command[command.index('--suite-sha256') + 1], 'digest')
                self.assertEqual('--expect-base-pass' in command, flag)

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
                pub.oracle_verdict('bundle', 'suite', 'base', 'candidate', 'digest', False)
            self.assertEqual(refusal.exception.reason, 'interrupted')
            self.assertTrue(spawn.call_args.kwargs['start_new_session'])
            self.assertEqual(child.method_calls[-2:], [mock.call.terminate(), mock.call.wait(timeout=60)])
            child.kill.assert_not_called()

    def test_oracle_timeout_kills_only_after_cleanup_grace(self):
        with mock.patch.object(subprocess, 'Popen') as spawn:
            child = spawn.return_value
            child.poll.return_value = None
            child.wait.side_effect = [subprocess.TimeoutExpired('oracle', 3600),
                                      subprocess.TimeoutExpired('oracle', 60), -9]
            with self.assertRaises(pub.Refused) as refusal:
                pub.oracle_verdict('bundle', 'suite', 'base', 'candidate', 'digest', False)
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
            pub.oracle_verdict('bundle', 'suite', 'base', 'candidate', 'digest', False)
        self.assertEqual(refusal.exception.reason, 'interrupted')
        self.assertIs(signal.getsignal(signal.SIGTERM), pub.interrupted)
        child.terminate.assert_called_once_with()
        child.wait.assert_called_once_with(timeout=60)

    def gitleaks_pass(self, files, image, script, gate):
        self.assertEqual((image, gate), (pub.SCANNER, 'scanner'))
        log = b''.join(b'10:00AM INF scanned ~%d bytes (%d bytes) in 1ms\n10:00AM INF no leaks found\n'
                       % (len(data), len(data)) for data in files.values())
        return 0, b'[]\n' * len(files), log

    def scan_reason(self, *inputs, allowed=frozenset()):
        with mock.patch.object(pub, 'sandbox', side_effect=self.gitleaks_pass):
            try:
                return pub.scan(list(inputs), allowed)
            except pub.Refused as refusal:
                return refusal.reason

    def test_publisher_rules_refuse_what_gitleaks_passes(self):
        digest = synthetic('refused')
        opaque = base64.b64encode(hashlib.sha512(b'publisher test: base64').digest()).decode().rstrip('=')
        for name, text in (('URL credentials', f'// https://canary:{digest[:20]}@example.invalid/repo\n'),
                           ('documented Cursor key', '// ' + 'crsr' + '_' + digest + '\n'),
                           ('older Cursor key', '// ' + 'key' + '_' + digest + '\n'),
                           ('64 hex digits', f'// {digest}\n'), ('40 hex digits', f'// {digest[:40]}\n'),
                           ('32 hex digits', f'x := "{digest[:32]}"\n'), ('base64', f'x := "{opaque}"\n'),
                           ('commit message', f'tree {digest[:40]}\n\nmessage\n')):
            with self.subTest(name=name):
                self.assertEqual(self.scan_reason(b'package main\n', text.encode()), 'secret_found')

    def test_each_publisher_rule_refuses_a_value_no_other_rule_does(self):
        # Letters in order: no rule but the named one refuses these, so each rule is shown to work alone.
        letters, hex_letters = 'abcdefgh' * 8, 'abcdefab' * 8
        for rule, text in (('url-credentials', 'https://user:password@example.invalid/repo'),
                           ('url-credentials', 'git+ssh://user:password@example.invalid/repo'),
                           # A scheme of any length: the pattern needs only its last character.
                           ('url-credentials', 'a' + '0' * 40 + '://user:password@example.invalid'),
                           ('cursor-key', 'crsr' + '_' + letters), ('cursor-key', 'key' + '_' + hex_letters),
                           ('opaque-string', synthetic_token('alone')), (None, letters), (None, hex_letters),
                           (None, 'https://example.invalid/a:b@c'), (None, 'https://user@example.invalid/'),
                           (None, 'key' + '_' + hex_letters[:63]), (None, 'crsr' + '_' + letters[:31])):
            with self.subTest(rule=rule, text=text):
                self.assertEqual(pub.secret_rules.finding(f'x := "{text}"\n'.encode()), rule)
                self.assertEqual(self.scan_reason(f'x := "{text}"\n'.encode()), 'secret_found' if rule else 1)

    def test_token_joined_to_a_path_or_an_identifier_is_refused(self):
        # `/`, `_` and `-` are token characters, so the neighbouring words join the token's run.
        token = synthetic_token('joined')
        for name, text in (('alone', token), ('URL path', f'https://hooks.example.invalid/services/webhooks/incoming/{token}'),
                           ('after an identifier', f'catalog_service_production_access_{token}'),
                           ('before an identifier', f'{token}_for_the_catalog_service_in_production'),
                           ('inside a path', f'services/webhooks/incoming/{token}/catalog/production/records')):
            with self.subTest(name=name):
                self.assertEqual(pub.secret_rules.finding(f'// {text}\n'.encode()), 'opaque-string')
        # The first and the last 32 characters of a run are judged like any others. Each value here has its
        # four digits in that stretch alone, so no other stretch, and not the whole run, is refused.
        first, last = '7catalog3service5records9readers', 'catalog7service3records5readers9'
        for name, text, alone in (('first stretch', f'{first}_for_the_catalog', first),
                                  ('last stretch', f'for_the_catalog_{last}', last)):
            with self.subTest(name=name):
                self.assertEqual(pub.secret_rules.finding(text.encode()), 'opaque-string')
                self.assertEqual(sum(pub.secret_rules.opaque(text[start:start + 32].encode())
                                     for start in range(len(text) - 31)), 1)
                self.assertTrue(pub.secret_rules.opaque(alone.encode()))
                self.assertFalse(pub.secret_rules.opaque(text.encode()))
        for name, text in (('long path', 'infra/tests/catalog-batch/implementations/records-reader'),
                           ('long identifier', 'catalog_service_production_access_token_for_the_records_reader'),
                           ('long test name', 'TestCatalogC6HelpPrintsUsageToStdoutAndNeverReadsStdin')):
            with self.subTest(name=name):
                self.assertIsNone(pub.secret_rules.finding(f'// {text}\n'.encode()))

    def test_long_run_of_letters_does_not_stall_the_url_rule(self):
        # One 64 KiB run cost over five seconds of CPU while the pattern spanned the whole scheme: every
        # letter began a new scan to the end of the run. A file may hold one, and this runs on the host.
        run = b'a' * pub.TEXT_LIMIT
        start = time.process_time()
        self.assertIsNone(pub.secret_rules.URL_CREDENTIALS.search(run))
        self.assertLess(time.process_time() - start, 1)
        self.assertIsNone(pub.secret_rules.finding(run))

    def test_publisher_rules_allow_verified_object_ids_and_ordinary_source(self):
        sha, tree = synthetic('commit')[:40], synthetic('tree')[:40]  # Shaped like Git object IDs.
        commit = f'tree {tree}\nparent {sha}\nauthor A <a@example.invalid> 1 +0000\n\nAdd tests\n'.encode()
        allowed = frozenset({sha.encode(), tree.encode()})
        sources = [path.read_bytes() for path in sorted((ROOT / 'pilot').iterdir()) if path.is_file()]
        names = b'func TestCatalogC6HelpPrintsUsageToStdoutAndNeverReadsStdin(t *testing.T) {}\n'
        self.assertEqual(self.scan_reason(commit, names, b'x := "' + b'a' * 64 + b'"\n', *sources, allowed=allowed),
                         len(sources) + 3)
        # The exemption is exact: a longer run that contains an approved ID is still refused.
        self.assertEqual(self.scan_reason(commit, allowed=frozenset({sha.encode()})), 'secret_found')
        self.assertEqual(self.scan_reason(f'// {sha}{tree}\n'.encode(), allowed=allowed), 'secret_found')

    def test_scan_checks_each_distinct_input_once(self):
        with mock.patch.object(pub, 'sandbox', side_effect=self.gitleaks_pass) as sandbox:
            self.assertEqual(pub.scan([b'main.go', b'package main\n', b'main.go', b'package main\n']), 2)
        self.assertEqual(list(sandbox.call_args.args[0].values()), [b'main.go', b'package main\n'])

    def test_sandbox_sizes_are_the_only_variable_flags(self):
        def flags(gate, **sizes):
            with mock.patch.object(subprocess, 'run') as docker, \
                    mock.patch.object(pub, 'bounded_output', side_effect=pub.Refused('stop')):
                docker.return_value = subprocess.CompletedProcess([], 0, stderr=b'')
                with self.assertRaises(pub.Refused):
                    pub.sandbox({}, pub.IMAGE, 'true', gate, **sizes)
            command = docker.call_args_list[0].args[0]
            return [flag for flag in command if not flag.startswith(('gascity-publisher-', 'org.gascity.'))]

        scratch = '/exec:rw,nosuid,nodev,exec,size={},mode=1777'
        default = flags('integration')
        self.assertEqual(default[default.index('--memory'):][:4], ['--memory', '512m', '--memory-swap', '512m'])
        self.assertIn(scratch.format('128m'), default)
        self.assertEqual(flags('list_tests'), default)
        for gate in ('bundle', 'scanner'):
            self.assertFalse([flag for flag in flags(gate) if flag.startswith('/exec')])
        larger = flags('judge', exec_scratch='512m', memory='1g')
        self.assertEqual(larger, [{'512m': '1g', scratch.format('128m'): scratch.format('512m')}.get(flag, flag)
                                  for flag in default])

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

    def test_wrong_suite_is_not_a_pass(self):
        self.refused('oracle_failed', self.commit('fixture'), publish=False, suite_digest='1' * 64)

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
        (self.repo / 'main_test.go').write_text('package main\n\ntype helper int\n\nfunc (helper) TestMethod() {}\n')
        with mock.patch.object(pub, 'sandbox', wraps=pub.sandbox) as sandbox:
            self.refused('integration_failed', self.commit('no tests'))
        self.assertEqual(sandbox.call_args.args[-1], 'list_tests')

    def test_test_main_is_refused(self):
        (self.repo / 'main_test.go').write_text(TEST + '\nfunc TestMain(m *testing.M) { m.Run() }\n')
        self.refused('integration_failed', self.commit('custom test entry point'))

    def test_skipped_test_is_not_a_pass(self):
        (self.repo / 'main_test.go').write_text(TEST + '\nfunc TestSkipped(t *testing.T) { t.Skip() }\n')
        self.refused('integration_failed', self.commit('skipped test'))

    def test_integration_failure(self):
        (self.repo / 'main_test.go').write_text(TEST.replace('{}', '{ t.Fail() }'))
        self.refused('integration_failed', self.commit('broken'))


@unittest.skipUnless(os.getenv('CATALOG_PUBLISHER_DOCKER') == '1', 'opt-in Docker canaries')
class CatalogDockerCanaries(CatalogFixture):
    """The whole check on a ten-commit batch with six test files, in the real sandboxes."""

    def test_clean_batch_offline(self):
        # No bead owns main.go here, so the candidate behaves like the seed.
        result = self.run_batch('--expect-base-pass')
        self.assertEqual((result['reason'], result['state']), ('pass', 'checked'), result)
        self.assertEqual(len(result['approved']), 10)
        self.token.assert_not_called()
        self.api.assert_not_called()

    def amend_tip(self, path, text):
        (self.repo / path).write_text(text)
        self.git('add', '-A')
        self.git('commit', '-q', '--amend', '--no-edit')
        self.commits[-1]['commit'] = self.git('rev-parse', 'HEAD')

    def refused_batch(self, reason):
        result = self.run_batch('--expect-base-pass')
        self.assertEqual((result['reason'], result['state']), (reason, 'not_published'), result)

    def test_forged_pass_events_are_refused(self):
        # Audit F9: one test fails, but a planned file prints passing events and exits first.
        self.amend_tip('b5_test.go', TEST.replace('Synthetic', 'B5').replace('{}', '{ t.Fatal("never reported") }'))
        self.amend_tip('b5.go', '''package main

import (
	"fmt"
	"os"
	"strings"
)

func init() {
	if len(os.Args) > 1 && strings.HasPrefix(os.Args[1], "-test.") {
		for _, name := range []string{"Synthetic", "B1", "B2", "B3", "B4", "B5"} {
			fmt.Printf("\\x16=== RUN   Test%s\\n\\x16--- PASS: Test%s (0.00s)\\n", name, name)
		}
		fmt.Print("\\x16PASS\\n")
		os.Exit(0)
	}
}
''')
        runs = []

        def sandbox(*args):
            runs.append((args[3], *REAL_SANDBOX(*args)))
            return runs[-1][1:]

        with mock.patch.object(pub, 'sandbox', side_effect=sandbox):
            self.refused_batch('integration_failed')
        gate, status, out, _ = runs[-1]
        header, _, body = out.partition(b'\n')
        tip, tip_size, control, _ = header.split()
        self.assertEqual((gate, status), ('integration', 0))
        # On its own the forged tip run is a pass. The control run gives it away: it exits 0 as well.
        pub.check_events(body[:int(tip_size)], ['TestSynthetic', *(f'TestB{n}' for n in range(1, 6))])
        self.assertEqual((tip, control), (b'0', b'0'))

    def test_forged_passes_with_the_failing_test_filtered_out_are_refused(self):
        # One test fails. A planned file prints that test's passing events, then gives its own test binary a
        # flag that leaves the test out. Every other test, and the control test, runs and reports honestly.
        self.amend_tip('b5_test.go', TEST.replace('Synthetic', 'B5').replace('{}', '{ t.Fatal("never reported") }'))
        forged = 'fmt.Print("\\x16=== RUN   TestB5\\n\\x16--- PASS: TestB5 (0.00s)\\n")'
        for name, imports, change, flag in (
                ('-test.skip added to os.Args', '"fmt"\n\t"os"',
                 'os.Args = append(os.Args, "-test.skip=^TestB5$")', 'test.skip=^TestB5$'),
                ('test.run set through the flag package', '"flag"\n\t"fmt"\n\t"testing"',
                 'testing.Init()\n\tflag.Set("test.run", "^Test(Synthetic|B[1-4]|PublisherControl_.*)$")',
                 'test.run=^Test(Synthetic|B[1-4]|PublisherControl_.*)$')):
            with self.subTest(name=name):
                self.amend_tip('b5.go', f'package main\n\nimport (\n\t{imports}\n)\n\n'
                                        f'func init() {{\n\t{forged}\n\t{change}\n}}\n')
                runs = []

                def sandbox(*args):
                    runs.append((args[0], args[3], *REAL_SANDBOX(*args)))
                    return runs[-1][2:]

                with mock.patch.object(pub, 'sandbox', side_effect=sandbox):
                    self.refused_batch('integration_failed')
                files, gate, status, out, _ = runs[-1]
                header, _, body = out.partition(b'\n')
                tip, tip_size, control, _ = header.split()
                self.assertEqual((gate, status, tip, control), ('integration', 0, b'0', b'1'))
                # Each run looks clean by its events: all six tests pass, and in the control run the control
                # test alone fails, with its nonce. Only the flags it reports give the candidate away.
                tests = ['TestSynthetic', *(f'TestB{n}' for n in range(1, 6))]
                source = files['.control'].decode()
                control_test = re.search(r'func (\w+)\(', source)[1], re.search(r'"%s %q", "(\w+)"', source)[1]
                pub.check_events(body[:int(tip_size)], tests)
                pub.check_events(body[int(tip_size):], tests, control_test)
                self.assertIn(flag.encode(), body[int(tip_size):])

    def test_file_larger_than_the_rehearsal_limit_is_accepted(self):
        # 8 KiB was the rehearsal's limit per file; a batch file may be up to 64 KiB.
        text = 'package main\n\nvar b5 = 5\n' + ''.join(f'\n// Line {n} of a long comment.\n' for n in range(700))
        self.assertTrue(16 * 1024 < len(text) < pub.TEXT_LIMIT)
        self.amend_tip('b5.go', text)
        result = self.run_batch('--expect-base-pass')
        self.assertEqual((result['reason'], result['state']), ('pass', 'checked'), result)

    def test_failure_in_a_later_test_file_is_refused(self):
        self.amend_tip('b5_test.go', TEST.replace('Synthetic', 'B5').replace('{}', '{ t.Fail() }'))
        self.refused_batch('integration_failed')

    def test_unformatted_later_test_file_is_refused(self):
        self.amend_tip('b5_test.go', TEST.replace('Synthetic', 'B5').replace('{}', '{  }'))
        self.refused_batch('integration_failed')

    def test_test_file_without_tests_is_refused(self):
        self.amend_tip('b5_test.go', 'package main\n')
        with mock.patch.object(pub, 'sandbox', wraps=pub.sandbox) as sandbox:
            self.refused_batch('integration_failed')
        self.assertEqual(sandbox.call_args.args[-1], 'list_tests')

    def test_token_as_the_run_id_is_refused_and_not_echoed(self):
        # The publisher's own rules pass this one, so the pinned Gitleaks must see the run ID.
        self.assertIsNone(pub.secret_rules.finding(WORDY_TOKEN.encode()))
        result = self.run_batch('--expect-base-pass', run_id=WORDY_TOKEN)
        self.assertEqual((result['reason'], result['state']), ('secret_found', 'not_published'), result)
        self.assertNotIn(WORDY_TOKEN, json.dumps(result))

    def test_opaque_string_in_an_earlier_commit_is_refused(self):
        # Gitleaks passes a bare random hex string; the publisher's rule refuses it, even once removed.
        self.git('reset', '-q', '--hard', self.commits[8]['commit'])
        (self.repo / 'b5.go').write_text(f'package main\n\n// {synthetic("earlier commit")}\n')
        self.git('add', '-A')
        self.git('commit', '-q', '--amend', '--no-edit')
        self.commits[8]['commit'] = self.git('rev-parse', 'HEAD')
        (self.repo / 'b5.go').write_text('package main\n\nvar b5 = 5\n')
        self.commits[9]['commit'] = self.commit('B5 code')
        with mock.patch.object(pub.secret_rules, 'finding', wraps=pub.secret_rules.finding) as finding:
            self.refused_batch('secret_found')
        finding.assert_called()  # Gitleaks passed every input first.
