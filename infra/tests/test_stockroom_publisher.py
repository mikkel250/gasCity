"""Stockroom publication with real Git and the Catalog publisher's offline fakes."""
import dataclasses
import hashlib
import json
from pathlib import Path
import sys
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
with mock.patch.object(sys, 'path', [str(ROOT), str(ROOT / 'infra'), *sys.path]):
    from infra.tests import test_catalog_publisher as catalog
    from publisher import catalog as pub, stockroom


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def packet(name='whole', verdict='no_changes_requested'):
    return dict(name=name, packet_sha256='1' * 64, findings_sha256='2' * 64, status='reviewed', verdict=verdict)


class StockroomTests(catalog.Fixture):
    TARGET = dataclasses.replace(pub.CATALOG, repo='gascity-stockroom-pilot', branch_prefix='stockroom-')

    def seed(self):
        self.commit('earlier main')  # The real base need not be parentless.
        (self.repo / 'README.md').write_text('Stockroom — pilot\n')
        (self.repo / 'go.mod').write_bytes((catalog.ROOT / 'benchmark/stockroom/go.mod').read_bytes())
        (self.repo / 'main.go').write_text(catalog.MAIN)
        (self.repo / 'main_test.go').write_text(catalog.TEST)
        (self.repo / 'internal/cli').mkdir(parents=True)
        (self.repo / 'internal/cli/code.go').write_text('package cli\n')

    def setUp(self):
        super().setUp()
        self.git('reset', '--hard', self.base)
        self.args = ['--repo', str(self.repo), '--base', self.base, '--target', self.target.upstream,
                     '--review', str(self.root / 'review.json')]
        self.exports = {}
        self.enterContext(mock.patch.object(pub, 'sandbox', side_effect=self.sandbox))
        self.enterContext(mock.patch.object(pub, 'oracle_verdict', side_effect=AssertionError))
        self.config = dict(REPOSITORY=self.target.repo, UPSTREAM_ID=self.upstream_id, FORK_ID=self.fork_id)
        self.review = dict(schema=1, outcome='clean', packets=[packet()], packets_expected=1, fix=None,
                           counts=dict(fixed=0, advisory=1, declined=0))

    def sandbox(self, files, image, script, gate):
        if gate == 'bundle':
            return self.exports[files['input.bundle']]
        return catalog.BoundaryTests.gitleaks_pass(self, files, image, script, gate)

    def candidate(self, *, fix=False, secret='', extra=False, changed=False, wrong_seed=False, count=1):
        prefix = 'fix-' if fix else ''
        if wrong_seed:
            (self.repo / 'README.md').write_text('another seed')
            self.commit('changed seed')
        seed = self.git('commit-tree', 'HEAD^{tree}', '-m', 'seed')
        self.git('reset', '--hard', seed)
        plan = dict(schema=2, base_commit=seed, status='ready', spec_sha256='f' * 64, beads=[])
        chain = dict(schema=1, profile='auto-pilot-v1', config_sha256='a' * 64, base=seed, commits=[])
        judged = []
        parent = seed
        token = catalog.synthetic('secret')
        for n in range(count):
            bead = f'B{n + 1}'
            test = f'internal/cli/{prefix}{bead}_test.go'
            code = 'internal/cli/' + (token if secret == 'path' else 'code') + '.go'
            plan['beads'].append(dict(id=bead, needs=[], test_files=[test], files=[dict(path=code)],
                                      red=dict(tests=['TestOne'])))
            for stage in ('red', 'green'):
                if stage == 'red':
                    (self.repo / test).write_text('package cli\n')
                else:
                    comment = token if secret == 'blob' and n == 0 else prefix + bead
                    (self.repo / code).write_text('package cli\n// ' + comment)
                    if extra:
                        (self.repo / 'leak.go').write_text('package main\n')
                    if changed:
                        (self.repo / 'README.md').write_text('changed')
                commit = self.commit(token if secret == 'message' and stage == 'red' else f'{bead} {stage}')
                item = dict(bead=bead, stage=stage, commit=commit)
                chain['commits'].append(item)
                judged.append(dict(item, parent=parent, check=stage + ':pass', seed=1))
                if stage == 'green':
                    judged[-1]['commands'] = dict(set='stockroom-v1', complete=True, compared=44)
                parent = commit
        self.bundle = self.root / (prefix + 'candidate.bundle')
        self.git('bundle', 'create', '--version=2', self.bundle, 'HEAD')
        data = self.bundle.read_bytes()
        self.exports[data] = self.bundle_sandbox({'input.bundle': data}, pub.IMAGE, pub.EXPORT_OBJECTS, 'bundle')
        plan_path = self.root / (prefix + 'plan.json')
        plan_path.write_text(json.dumps(plan))
        chain['plan_sha256'] = digest(plan_path)
        verdict = dict(schema=1, reason='pass', base=seed, candidate=parent, tree=self.git('rev-parse', 'HEAD^{tree}'),
                       judged=len(judged), beads=count, commits=judged, plan_sha256=digest(plan_path),
                       bundle_sha256=digest(self.bundle))
        self.chain = self.root / (prefix + 'chain.json')
        self.chain.write_text(json.dumps(chain))
        self.lineage = self.root / (prefix + 'lineage.json')
        self.lineage.write_text(json.dumps(verdict))
        run = 'run-' + ('fix' if fix else 'original')
        for name, value in [('plan', plan_path), ('chain', self.chain), ('lineage', self.lineage),
                            ('bundle', self.bundle), ('run-id', run)]:
            self.args.extend(['--' + prefix + name, str(value)])
        record = dict(run=run, candidate=parent, plan_sha256=digest(plan_path), bundle_sha256=digest(self.bundle),
                      spec_sha256=plan['spec_sha256'])
        if fix:
            self.review.update(outcome='fixed', packets=[packet(verdict='request_changes')],
                               fix=dict(record, seed=seed, recheck=[packet()], recheck_expected=1))
            self.review['counts'].update(fixed=1, declined=2)
        else:
            self.review.update(record, base=seed)
        return [entry['commit'] for entry in judged]

    def publish(self, *, preview=False, configured=True):
        (self.root / 'review.json').write_text(json.dumps(self.review))
        with mock.patch.multiple(stockroom, **(self.config if configured else dict.fromkeys(self.config))):
            result = stockroom.run([*self.args, '--check-only' if preview else '--publish'])
        for marker in ('test-token', catalog.synthetic('secret'), str(self.root)):
            self.assertNotIn(marker, json.dumps(result))
        return result

    def refused(self, reason, **kwargs):
        result = self.publish(**kwargs)
        self.assertEqual((result['reason'], result['state']), (reason, 'not_published'), result)
        self.token.assert_not_called()
        self.api.assert_not_called()

    def test_preview_and_clean_publish_once(self):
        self.candidate()
        with mock.patch.object(pub, 'sandbox', side_effect=AssertionError):
            self.refused('target_not_configured', configured=False)
        preview = self.publish(preview=True, configured=False)
        self.assertEqual(preview['state'], 'checked', preview)
        self.token.assert_not_called()
        self.api.assert_not_called()
        first = self.publish()
        self.assertEqual(first['state'], 'open_pr', first)
        self.assertEqual(first['branch'], 'stockroom-' + preview['candidate'])
        self.assertEqual(self.posts[0]['body'], preview['body'])
        self.assertIn('no held-out oracle was run', preview['body'])
        self.assertIn('clean', preview['body'])
        self.assertEqual(self.ruleset_checks, [False, True])
        with mock.patch.object(pub, 'run_push') as push:
            self.assertEqual(self.publish(), first | dict(existing=True))
            self.pr_readback['body'] = preview['body'].replace('clean', 'fixed')
            self.assertEqual(self.publish()['reason'], 'provenance_mismatch')
            push.assert_not_called()
        self.assertEqual(len(self.posts), 1)

    def test_fixed_replays_only_the_parents_of_both_chains(self):
        originals = self.candidate(count=8) + self.candidate(fix=True, count=4)
        result = self.publish()
        self.assertEqual(result['state'], 'open_pr', result)
        body = self.posts[0]['body']
        for text in ('run-original', 'run-fix', 'fixed', 'advisory: 1', 'declined: 2'):
            self.assertIn(text, body)
        grafts = self.git('--git-dir', self.fork, 'rev-list', '--reverse', self.base + '..' + result['candidate'])
        parent = self.base
        for original, graft in zip(originals, grafts.splitlines(), strict=True):
            raw = self.git('cat-file', 'commit', original)
            actual = self.git('--git-dir', self.fork, 'cat-file', 'commit', graft)
            self.assertEqual(actual, raw.replace(raw.splitlines()[1], 'parent ' + parent, 1))
            self.assertIn(graft, body)
            parent = graft

    def test_review_must_be_complete_clean_and_bound_to_both_runs(self):
        self.candidate()
        for change in (dict(outcome='needs_person'), dict(extra=1), dict(packets_expected=2),
                       dict(packets=[packet(), packet()], packets_expected=2), dict(packets=[], packets_expected=0),
                       dict(packets=[packet(verdict='request_changes')]),
                       dict(packets=[packet() | dict(status='cannot_review')]),
                       dict(run='another'), dict(candidate='0' * 40), dict(spec_sha256='0' * 64), dict(base=self.base)):
            with self.subTest(change=change), mock.patch.dict(self.review, change):
                self.refused('review_not_passed')
        self.candidate(fix=True)
        for change in (dict(recheck=[]), dict(recheck=[packet(verdict='request_changes')]), dict(candidate='0' * 40)):
            with self.subTest(change=change), mock.patch.dict(self.review['fix'], change):
                self.refused('review_not_passed')
        with mock.patch.dict(self.review, outcome='returned_to_planner'):
            self.refused('review_not_passed')
        with mock.patch.dict(self.review['counts'], fixed=0):
            self.refused('review_not_passed')
        with mock.patch.dict(self.review, outcome='clean', fix=None):
            self.refused('review_not_passed')

    def test_exact_lineage_chain_plan_and_bundle_required(self):
        self.candidate()
        self.candidate(fix=True)
        verdict = json.loads(self.lineage.read_text())
        for change in (dict(reason='green_failed'), dict(tree='0' * 40), dict(judged=0), dict(plan_sha256='0' * 64),
                       dict(bundle_sha256='0' * 64), dict(commits=verdict['commits'][:-1]),
                       dict(commits=[verdict['commits'][0], verdict['commits'][1] | dict(commands={})])):
            with self.subTest(change=change):
                self.lineage.write_text(json.dumps(verdict | change))
                self.refused('lineage_failed' if 'reason' in change else 'lineage_mismatch')
        self.lineage.write_text(json.dumps(verdict))
        self.lineage.unlink()
        self.refused('lineage_failed')
        self.lineage.write_text(json.dumps(verdict))
        chain = json.loads(self.chain.read_text())
        chain['commits'][0]['commit'] = '0' * 40
        self.chain.write_text(json.dumps(chain))
        self.refused('unapproved_history')
        self.bundle.write_bytes(self.bundle.read_bytes() + b'!')
        self.refused('bundle_hash_mismatch')
        plan = self.root / 'plan.json'
        plan.write_bytes(plan.read_bytes() + b' ')
        self.refused('plan_mismatch')

    def test_original_seed_can_already_be_main(self):
        commits = self.candidate()
        seed = self.review['base']
        self.args[self.args.index('--base') + 1] = seed
        self.upstream = self.base = seed
        self.git('push', '-q', self.fork, seed + ':refs/heads/initial')
        self.git('--git-dir', self.fork, 'update-ref', 'refs/heads/main', seed)
        result = self.publish()
        self.assertEqual(result['state'], 'open_pr', result)
        self.assertEqual(result['candidate'], commits[-1])

    def test_wrong_original_seed(self):
        self.candidate(wrong_seed=True)
        self.refused('wrong_base')

    def test_wrong_fix_seed(self):
        self.candidate()
        self.candidate(fix=True, wrong_seed=True)
        self.refused('wrong_base')

    def test_extra_file(self):
        self.candidate(extra=True)
        self.refused('implementation_scope')

    def test_changed_unowned_file(self):
        self.candidate(changed=True)
        self.refused('implementation_scope')

    def test_secret_in_an_earlier_blob(self):
        self.candidate(secret='blob', count=2)
        self.refused('secret_found')

    def test_secret_in_a_path(self):
        self.candidate(secret='path')
        self.refused('secret_found')

    def test_secret_in_a_fix_message(self):
        self.candidate()
        self.candidate(fix=True, secret='message')
        self.refused('secret_found')

    def test_wrong_target_drift_and_missing_rules(self):
        self.candidate()
        self.args[self.args.index('--target') + 1] = 'mikkel250/another'
        self.refused('wrong_target')
        self.args[self.args.index('--target') + 1] = self.target.upstream
        self.upstream = '0' * 40
        self.assertEqual(self.publish()['reason'], 'base_drift')
        self.upstream = self.base
        self.rules = []
        self.assertEqual(self.publish()['reason'], 'ruleset_unverified')
        self.assertEqual(self.fork_refs(), f'{self.base} refs/heads/main')
        self.assertFalse(self.posts)

    def test_merge_requires_explicit_target_even_when_publishing_is_configured(self):
        with mock.patch.object(stockroom, 'MERGEABLE', frozenset()):
            with self.assertRaises(pub.Refused) as refused:
                stockroom.merge_target(self.base, self.target.upstream)
            self.assertEqual(refused.exception.reason, 'wrong_target')
            with self.assertRaises(pub.Refused) as refused:
                stockroom.merge(self.target, {})
            self.assertEqual(refused.exception.reason, 'wrong_target')
        other = 'mikkel250/another'
        with mock.patch.object(stockroom, 'MERGEABLE', {self.target.upstream, other}):
            with self.assertRaises(pub.Refused) as refused:
                stockroom.merge_target(self.base, other)
            self.assertEqual(refused.exception.reason, 'wrong_target')
        with mock.patch.multiple(stockroom, REPOSITORY='gasCity', MERGEABLE={'mikkel250/gasCity'}):
            with self.assertRaises(pub.Refused) as refused:
                stockroom.merge_target(self.base, 'mikkel250/gasCity')
            self.assertEqual(refused.exception.reason, 'wrong_target')
        with mock.patch.object(stockroom, 'FORK_ID', None):
            with self.assertRaises(pub.Refused) as refused:
                stockroom.merge_target(self.base, self.target.upstream)
            self.assertEqual(refused.exception.reason, 'target_not_configured')
        self.token.assert_not_called()

    def open_pr(self):
        self.enterContext(mock.patch.multiple(stockroom, **self.config))
        self.candidate()
        self.receipt = self.publish()
        self.assertEqual(self.receipt['state'], 'open_pr')
        self.head = self.receipt['candidate']
        self.tree = self.receipt['tree']
        self.merged = self.git('--git-dir', self.fork, 'commit-tree', self.tree, '-p', self.base, '-p', self.head,
                               '-m', 'Merge PR 42')
        self.commit_data = dict(sha=self.merged, tree=dict(sha=self.tree), parents=[dict(sha=self.base), dict(sha=self.head)])
        self.pull = self.github('test-token', f'/repos/{self.target.upstream}/pulls/42')
        self.pull.update(draft=False, merge_commit_sha=None)
        self.pull['base']['repo']['full_name'] = self.target.upstream
        self.pull['head']['repo']['full_name'] = self.target.fork
        self.owner = dict(login='mikkel250')
        self.checks = dict(total_count=0, check_runs=[])
        self.status = dict(total_count=0, state='pending', statuses=[], sha=self.head)
        self.fork_checks, self.fork_status = self.checks.copy(), self.status.copy()
        self.writes = []
        self.merge_response = dict(merged=True, sha=self.merged)
        self.fork_data = self.github('test-token', f'/repos/{self.target.fork}')
        self.comparison = 'behind'
        self.token.side_effect = lambda actor=pub.ACTOR: {'mikkel250': 'owner', pub.ACTOR: 'test-token'}[actor]
        self.api.side_effect = self.merge_api
        self.lose_response = self.ignore_sync = False

    def merge_api(self, token, path, body=None, *, method=None):
        upstream, fork = f'/repos/{self.target.upstream}', f'/repos/{self.target.fork}'
        pr = upstream + '/pulls/42'
        if method:
            self.writes.append(method)
            if method == 'PUT':
                self.assertEqual((token, path, body), ('owner', pr + '/merge', dict(sha=self.head, merge_method='merge')))
                self.assertFalse(self.pull['merged'])
                if not self.merge_response['merged']:
                    return self.merge_response
                self.pull.update(state='closed', merged=True, merge_commit_sha=self.merged)
                self.upstream = self.merged
                if self.lose_response:
                    raise pub.Refused('transport_error')
                return self.merge_response
            self.assertEqual((method, token, path, body), ('PATCH', 'test-token', fork + '/git/refs/heads/main',
                                                          dict(sha=self.upstream, force=False)))
            if not self.ignore_sync:
                self.git('--git-dir', self.fork, 'update-ref', 'refs/heads/main', self.upstream, self.base)
            return dict(ref='refs/heads/main', object=dict(type='commit', sha=self.upstream))
        self.assertIsNone(body)
        if path == upstream + f'/compare/{self.merged}...{self.upstream}':
            return dict(status=self.comparison)
        if token == 'test-token' and path == fork:
            return self.fork_data
        if token == 'test-token':
            return self.github(token, path)
        self.assertEqual(token, 'owner')
        if path == '/user':
            return self.owner
        if path == pr:
            return self.pull
        if path == upstream + '/git/commits/' + self.merged:
            return self.commit_data
        for repo, checks, status in ((upstream, self.checks, self.status), (fork, self.fork_checks, self.fork_status)):
            if path == repo + f'/commits/{self.head}/check-runs?filter=all&per_page=100':
                return checks
            if path == repo + f'/commits/{self.head}/status?per_page=100':
                return status
        return self.github('test-token', path)

    def merge_refused(self, reason, *, recover=False, **kwargs):
        with self.assertRaises(pub.Refused) as refused:
            stockroom.merge(self.target, self.receipt, recover=recover, **kwargs)
        self.assertEqual(refused.exception.reason, reason)
        if reason == 'merged_unverified':
            self.assertEqual(refused.exception.commit, self.merged)

    def test_merge_and_fast_forward_with_separate_logins(self):
        self.open_pr()
        self.checks.update(total_count=1, check_runs=[dict(status='completed', conclusion='success', head_sha=self.head)])
        self.fork_checks.update(total_count=1, check_runs=[dict(status='completed', conclusion='skipped',
                                                               head_sha=self.head, app=dict(slug='coderabbitai'))])
        self.status.update(total_count=1, state='success', statuses=[dict(state='success')])
        self.assertEqual(stockroom.merge(self.target, self.receipt), self.merged)
        stockroom.sync_fork(self.target, self.merged)
        stockroom.sync_fork(self.target, self.merged)  # Lost the successful sync response.
        self.assertEqual(self.writes, ['PUT', 'PATCH'])
        self.assertEqual(self.git('--git-dir', self.fork, 'rev-parse', 'main'), self.merged)

    def test_merge_requires_exact_published_pr(self):
        self.open_pr()
        head, base = self.pull['head'], self.pull['base']
        for change in (dict(number=43), dict(draft=True), dict(maintainer_can_modify=True),
                       dict(merged=True), dict(state='closed'), dict(auto_merge={}),
                       dict(state='closed', merged=True, merge_commit_sha=self.merged),
                       dict(base=dict(base, ref='other')), dict(base=dict(base, repo=dict(base['repo'], id=0))),
                       dict(base=dict(base, repo=dict(base['repo'], full_name='mikkel250/gasCity'))),
                       dict(head=dict(head, repo=dict(head['repo'], id=0))),
                       dict(head=dict(head, repo=dict(head['repo'], full_name='other/fork'))),
                       dict(head=dict(head, ref='other')), dict(head=dict(head, sha=self.base))):
            with self.subTest(change=change), mock.patch.dict(self.pull, change):
                self.merge_refused('pr_mismatch')
        for change in (dict(reason='refused'), dict(state='checked'), dict(url='wrong'), dict(upstream='wrong'),
                       dict(base=self.head), dict(fork='wrong'), dict(branch='other'), dict(tree='short'),
                       dict(candidate='short', branch='stockroom-short'),
                       dict(number=True, url=self.receipt['url'].removesuffix('42') + 'True')):
            with self.subTest(change=change), mock.patch.dict(self.receipt, change):
                self.token.reset_mock()
                self.merge_refused('pr_mismatch')
                self.token.assert_not_called()
        with mock.patch.dict(self.owner, login=pub.ACTOR):
            self.merge_refused('wrong_actor')
        self.upstream = '0' * 40
        self.merge_refused('base_drift')
        self.assertFalse(self.writes)

    def test_merge_requires_complete_successful_checks_and_statuses(self):
        self.open_pr()
        success = dict(head_sha=self.head, status='completed', conclusion='success')
        for change in (dict(head_sha=self.base), dict(status='unknown'), dict(conclusion='failure'),
                       dict(conclusion='neutral'), dict(conclusion='cancelled'), dict(conclusion='timed_out'),
                       dict(conclusion='skipped'), dict(conclusion='skipped', app=dict(slug='other')),
                       dict(conclusion='failure', app=dict(slug='coderabbitai'))):
            with self.subTest(change=change), mock.patch.dict(self.checks, total_count=1, check_runs=[success | change]):
                self.merge_refused('checks_not_passed')
        for overall, entry in (('failure', 'failure'), ('error', 'error'), ('failure', 'success'),
                               ('success', 'failure'), ('success', 'pending'), ('pending', 'success')):
            with self.subTest(overall=overall, entry=entry), mock.patch.dict(
                    self.status, total_count=1, state=overall, statuses=[dict(state=entry)]):
                self.merge_refused('checks_not_passed')
        with mock.patch.dict(self.status, sha=self.base):
            self.merge_refused('checks_not_passed')
        for response in (self.checks, self.status, self.fork_checks, self.fork_status):
            for count in (101, False):
                with self.subTest(response=response, count=count), mock.patch.dict(response, total_count=count):
                    self.merge_refused('checks_not_passed')
        self.assertFalse(self.writes)

    def test_merge_waits_only_for_unfinished_checks_and_statuses(self):
        self.open_pr()
        for state, conclusion in (('queued', None), ('in_progress', 'success'), ('pending', None),
                                  ('waiting', None), ('requested', None), ('in_progress', 'skipped')):
            check = dict(head_sha=self.head, status=state, conclusion=conclusion, app=dict(slug='coderabbitai'))
            clock = mock.Mock()
            clock.monotonic.side_effect = [0, 0, 599, 600]
            with self.subTest(check=check), mock.patch.dict(self.checks, total_count=1, check_runs=[check]):
                self.merge_refused('checks_pending', clock=clock)
                self.assertEqual(clock.sleep.call_args_list, [mock.call(15), mock.call(1)])
        self.fork_status.update(total_count=1, state='pending', statuses=[dict(state='pending')])
        self.assertFalse(self.writes)
        clock = mock.Mock()
        clock.monotonic.side_effect = [0, 0]
        clock.sleep.side_effect = lambda _: self.fork_status.update(state='success', statuses=[dict(state='success')])
        self.assertEqual(stockroom.merge(self.target, self.receipt, clock=clock), self.merged)
        clock.sleep.assert_called_once_with(15)
        self.assertEqual(self.writes, ['PUT'])

    def test_merge_recovery_on_open_pr_checks_base_before_one_request(self):
        self.open_pr()
        with mock.patch.dict(self.pull['base'], sha=self.head):
            self.merge_refused('base_drift', recover=True)
        self.upstream = self.merged  # GitHub can update the ref before the PR.
        self.merge_refused('transport_error', recover=True)
        with mock.patch.dict(self.pull['base'], sha=self.merged):
            self.merge_refused('transport_error', recover=True)
        with mock.patch.dict(self.commit_data, tree=dict(sha=self.base)):
            self.merge_refused('base_drift', recover=True)
        self.assertFalse(self.writes)
        self.upstream = self.base
        deny = mock.Mock(side_effect=pub.Refused('limit'))
        self.merge_refused('limit', recover=True, before_request=deny)
        self.assertFalse(self.writes)
        self.assertEqual(stockroom.merge(self.target, self.receipt, recover=True), self.merged)
        self.assertEqual(self.writes, ['PUT'])

    def test_merge_refused_or_unreadable_response(self):
        self.open_pr()
        with mock.patch.dict(self.merge_response, merged=False):
            self.merge_refused('merge_refused')
        with mock.patch.dict(self.merge_response, sha='short'):
            self.merge_refused('transport_error')
        self.commit_data = None
        self.merge_refused('transport_error', recover=True)
        self.assertEqual(self.writes, ['PUT', 'PUT'])

    def test_merge_lost_response_requires_verified_commit_on_main(self):
        self.open_pr()
        self.lose_response = True
        self.merge_refused('transport_error')
        deny = mock.Mock(side_effect=AssertionError('recovery must be read-only'))
        self.assertEqual(stockroom.merge(self.target, self.receipt, recover=True, before_request=deny), self.merged)
        for change in (dict(sha=self.base), dict(tree=dict(sha=self.head)), dict(parents=[dict(sha=self.base)]),
                       dict(parents=[dict(sha=self.tree), dict(sha=self.head)]),
                       dict(parents=[dict(sha=self.base), dict(sha=self.tree)])):
            with self.subTest(change=change), mock.patch.dict(self.commit_data, change):
                self.merge_refused('merged_unverified', recover=True)
        with mock.patch.dict(self.pull, state='open'):
            self.merge_refused('pr_mismatch', recover=True)
        with mock.patch.dict(self.pull, merged=False):
            self.merge_refused('pr_mismatch', recover=True)
        with mock.patch.dict(self.pull['head'], sha=self.base):
            self.merge_refused('pr_mismatch', recover=True)
        self.upstream = self.base  # A delayed read of main must stay retryable once the PR is merged.
        self.merge_refused('transport_error', recover=True)
        self.upstream = self.merged
        self.assertEqual(stockroom.merge(self.target, self.receipt, recover=True), self.merged)
        self.assertEqual(self.writes, ['PUT'])

    def test_merge_lost_response_when_main_advanced_syncs_current_tip(self):
        self.open_pr()
        self.lose_response = True
        self.merge_refused('transport_error')
        self.upstream = self.git('--git-dir', self.fork, 'commit-tree', self.tree, '-p', self.merged, '-m', 'Later')
        for self.comparison in ('diverged', 'behind'):
            self.merge_refused('transport_error', recover=True)
            with self.assertRaises(pub.Refused):
                stockroom.sync_fork(self.target, self.merged)
            self.assertEqual(self.writes, ['PUT'])
        self.comparison = 'ahead'
        self.assertEqual(stockroom.merge(self.target, self.receipt, recover=True), self.merged)
        stockroom.sync_fork(self.target, self.merged)
        self.assertEqual(self.writes, ['PUT', 'PATCH'])
        self.assertEqual(self.git('--git-dir', self.fork, 'rev-parse', 'main'), self.upstream)

    def test_merge_refuses_wrong_bot_or_replaced_fork_before_sync(self):
        self.open_pr()
        stockroom.merge(self.target, self.receipt)
        with mock.patch.dict(self.account, id=1), self.assertRaises(pub.Refused) as refused:
            stockroom.sync_fork(self.target, self.merged)
        self.assertEqual(refused.exception.reason, 'wrong_actor')
        for change in (dict(id=1), dict(full_name='another/fork'), dict(parent=dict(id=1))):
            with self.subTest(change=change), mock.patch.dict(self.fork_data, change):
                with self.assertRaises(pub.Refused) as refused:
                    stockroom.sync_fork(self.target, self.merged)
                self.assertEqual(refused.exception.reason, 'wrong_repository')
        self.assertEqual(self.writes, ['PUT'])

    def test_merge_verifies_result_before_sync_and_reads_back_fork(self):
        self.open_pr()
        with mock.patch.dict(self.commit_data, tree=dict(sha=self.base)):
            self.merge_refused('merged_unverified')
        self.ignore_sync = True
        with self.assertRaises(pub.Refused):
            stockroom.sync_fork(self.target, self.merged)
        self.ignore_sync = False
        stockroom.sync_fork(self.target, self.merged)
        self.assertEqual(self.writes, ['PUT', 'PATCH', 'PATCH'])
